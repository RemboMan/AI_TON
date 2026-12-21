import asyncio
from datetime import datetime
from cycle_journal import CycleJournal
from wallet import TonWallet
from market_data import MarketData
from ai_trader import AITrader
from dex_handler import DEXHandler
from trade_logger import TradeLogger, ton
from trade_confirmation import fetch_confirmation
from web_panel import serve_panel
import config


class TonAIBot:
    def __init__(self):
        self.wallet = TonWallet()
        self.market_data = MarketData()
        self.ai_trader = AITrader()
        self.dex_handler = None
        self.trade_logger = TradeLogger()
        self.cycle_journal = CycleJournal()
        self.confirmation_checks = {}
        self.running = False
        self.balances = {}
        self.balances_at = None
        self.balances_unavailable = False
        self.market_pools = {}
        self.last_cycle = None
        self.cycle_active = False
        self.last_result = None

    async def initialize(self):
        """Initialize all components"""
        print("Initializing TON AI Trading Bot...")
        print(f"API: {config.GEMINI_BASE_URL}")
        print(f"Model: {config.GEMINI_MODEL}")
        print(
            f"Real Trading: {'ENABLED' if config.ENABLE_REAL_TRADING else 'DISABLED (Simulation)'}"
        )
        await self.wallet.connect()
        await self.market_data.init_session()
        self.dex_handler = DEXHandler(self.wallet)
        print("[OK] Bot initialized successfully\n")

    async def run_cycle(self):
        entry = {"timestamp": datetime.now().astimezone().isoformat(), "stage": "confirmation"}
        try:
            result = await self._run_cycle(entry)
        except asyncio.CancelledError:
            entry["result"] = "Цикл прерван при остановке"
            raise
        else:
            entry["result"] = result
            return result
        finally:
            if hasattr(self, "cycle_journal"):
                self.cycle_journal.append(entry)

    async def _run_cycle(self, entry):
        """Run one trading cycle"""
        print(f"\n{'=' * 60}")
        print(f"[CYCLE] Started at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"{'=' * 60}")

        try:
            await self.reconcile_pending()
            if self.trade_logger.pending():
                print("[WAIT] Previous transaction is still unconfirmed; skipping new orders")
                return "Ожидается подтверждение транзакции"
            entry["stage"] = "balance"
            try:
                all_balances = await self.wallet.get_all_balances()
            except Exception as exc:
                self.balances_unavailable = True
                print(f"[!] Wallet balance check failed: {exc}")
                return "Не удалось получить баланс кошелька"
            self.balances = all_balances
            self.balances_at = datetime.now().astimezone().isoformat()
            self.balances_unavailable = False
            ton_balance = all_balances.get("TON", 0)

            print(f"[BALANCE] TON: {ton_balance:.4f}")

            # Show jetton balances if any
            jetton_balances = {
                k: v for k, v in all_balances.items() if k != "TON" and v > 0
            }
            if jetton_balances:
                for token, balance in jetton_balances.items():
                    print(f"          {token}: {balance:.4f}")

            self.ai_trader.holdings = dict(jetton_balances)
            self.ai_trader.profit_context = self.trade_logger.profit_context(
                jetton_balances, owner=self.wallet.wallet.address.to_str())

            # Check if balance is valid
            if ton_balance <= 0:
                print("[!] TON balance is zero, skipping cycle")
                return "Нулевой баланс TON"

            # Show current holdings
            if self.ai_trader.holdings:
                print(f"[HOLDINGS] Current tokens: {self.ai_trader.holdings}")

            # Get market data
            print("[MARKET] Fetching market data...")
            entry["stage"] = "market"
            market_overview = await self.market_data.get_market_overview()
            self.market_pools = {
                name: market["pools_count"]
                for name, market in market_overview.items()
            }

            # AI makes decision (pass all balances)
            print("[AI] Analyzing market...")
            entry["stage"] = "gemini"
            decision = await asyncio.get_running_loop().run_in_executor(
                None, self.ai_trader.make_decision, ton_balance, market_overview, jetton_balances
            )

            if decision.get("ai_failed"):
                print("[X] AI failed to make decision, skipping cycle")
                return "Gemini не вернул торговое решение"

            for key in ("action", "type", "token_pair", "amount", "reasoning"):
                value = decision.get(key)
                if value is not None:
                    entry[key] = str(value)[:1000]

            # Execute decision
            if decision["action"] == "trade":
                entry["stage"] = "execution"
                print("\n[TRADE] Executing trade...")
                trade_record = {
                    "timestamp": datetime.now().isoformat(),
                    "action": decision["action"],
                    "type": decision.get("type", "buy"),
                    "dex": decision.get("dex"),
                    "token_pair": decision.get("token_pair"),
                    "amount": str(decision.get("amount", 0)),
                    "balance_before": ton_balance,
                    "reasoning": decision.get("reasoning", ""),
                }
                def journal(receipt):
                    record = self.trade_logger.log_trade(dict(trade_record, **receipt, status='submitted'))
                    self.ai_trader.record_trade(record)

                self.wallet.last_submission = None
                self.wallet.trade_context = {}
                self.wallet.on_submission = journal
                try:
                    success = await self.dex_handler.execute_trade(decision)
                finally:
                    self.wallet.on_submission = None
                if self.wallet.last_submission is not None:
                    print("[PENDING] Tracking submitted message; waiting for on-chain confirmation")
                    return "Транзакция отправлена и ожидает подтверждения"
                elif success and not config.ENABLE_REAL_TRADING:
                    self.trade_logger.log_trade(dict(trade_record, status='simulated'))
                    print("[OK] Trade simulated")
                    return "Сделка симулирована"
                else:
                    entry["detail"] = getattr(self.dex_handler, "last_rejection", None)
                    self.trade_logger.log_trade(dict(trade_record, status='failed'))
                    print("[X] Trade failed")
                    return "Сделка завершилась ошибкой"
            elif decision["action"] == "hold":
                print("[HOLD] AI decided to hold position")
                return "Gemini решил удерживать позицию"
            else:
                print("[ANALYZE] AI analyzing, no action taken")
                return "Анализ завершён без сделки"

        except Exception as e:
            print(f"[X] Cycle error: {e}")
            print("[!] Skipping this cycle, will retry next time")
            return "Ошибка цикла. Подробности в терминале"

    async def reconcile_pending(self):
        if not hasattr(self, "confirmation_checks"):
            self.confirmation_checks = {}
        for record in self.trade_logger.pending():
            message_hash = record["message_hash"]
            checked_at = datetime.now().astimezone().isoformat()
            try:
                fill = await fetch_confirmation(record)
                if fill is None:
                    self.confirmation_checks[message_hash] = {"checked_at": checked_at, "result": "pending"}
                    continue
                updated = self.trade_logger.update_trade(record['id'], fill)
                self.confirmation_checks.pop(message_hash, None)
                print(f"[CHAIN] {fill['status']}: {fill['transaction_hash']}")
                if fill['status'] == 'confirmed':
                    pnl = updated.get('realized_pnl_nano')
                    if record['type'] == 'sell':
                        print(f"[PNL] {ton(pnl) + ' TON' if pnl is not None else 'unknown acquisition cost'}")
            except Exception as exc:
                self.confirmation_checks[message_hash] = {"checked_at": checked_at, "result": "error"}
                print(f"[WAIT] Cannot confirm previous transaction: {exc}")

    async def run(self):
        """Main bot loop"""
        self.resume_event = asyncio.Event()
        self.resume_event.set()
        try:
            await self.initialize()
            self.running = True
            print(f"\n[BOT] Running. Checking every {config.CHECK_INTERVAL} seconds.")
            print("Press Ctrl+C to stop.\n")
            while self.running:
                if self.resume_event.is_set():
                    self.last_cycle = datetime.now().astimezone().isoformat()
                    self.cycle_active = True
                    try:
                        self.last_result = await self.run_cycle()
                    finally:
                        self.cycle_active = False
                    print(f"\n[WAIT] Waiting {config.CHECK_INTERVAL} seconds until next cycle...")
                    await asyncio.sleep(config.CHECK_INTERVAL)
                else:
                    await self.reconcile_pending()
                    try:
                        await asyncio.wait_for(self.resume_event.wait(), config.CHECK_INTERVAL)
                    except asyncio.TimeoutError:
                        pass

        except asyncio.CancelledError:
            print("\n\n[STOP] Stopping bot...")
            raise
        finally:
            self.running = False
            await self.cleanup()

    async def cleanup(self):
        """Cleanup resources"""
        for label, close in (("market data", self.market_data.close_session), ("wallet", self.wallet.close)):
            try:
                await close()
            except Exception as exc:
                print(f"[X] Could not close {label}: {exc}")

        # Print final statistics
        print("\n" + "=" * 60)
        print("[STATS] Final Trading Statistics")
        print("=" * 60)
        self.trade_logger.print_stats()
        print("=" * 60)

        print("\n[OK] Bot stopped successfully")


async def main():
    bot = TonAIBot()
    await serve_panel(bot)


def run_cli():
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    run_cli()
