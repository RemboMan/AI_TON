import asyncio
import contextlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from trade_logger import TradeLogger
from main import TonAIBot, run_cli
from cycle_journal import CycleJournal
from pytoniq_core import Address, begin_cell
from wallet import TonWallet


class AccountingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'trades.json'
        self.logger = TradeLogger(self.path)

    def fill(self, kind, before, input_raw, output_raw, wallet_delta, fees=1000000):
        record = self.logger.log_trade({
            'type': kind, 'dex': 'dedust', 'token_pair': 'TON/STON',
            'amount': '1', 'status': 'submitted', 'message_hash': 'test',
            'token_balance_before_raw': before,
        })
        return self.logger.update_trade(record['id'], {
            'status': 'confirmed', 'input_raw': input_raw, 'output_raw': output_raw,
            'wallet_delta_nano': wallet_delta, 'network_fee_nano': fees,
        })

    def test_partial_sales_allocate_full_buy_cost_and_sell_expenses(self):
        self.fill('buy', 0, 600000000, 2000000000, -610000000)
        first = self.fill('sell', 2000000000, 1000000000, 340000000, 320000000)
        self.assertEqual(first['cost_basis_nano'], 305000000)
        self.assertEqual(first['realized_pnl_nano'], 15000000)
        second = self.fill('sell', 1000000000, 1000000000, 280000000, 260000000)
        self.assertEqual(second['realized_pnl_nano'], -45000000)
        stats = self.logger.get_stats()
        self.assertEqual(stats['realized_pnl_nano'], -30000000)
        self.assertEqual(stats['wallet_costs_nano'], 50000000)
        self.assertEqual(self.logger.positions[('', 'STON')], {'quantity_raw': 0, 'cost_nano': 0})

    def test_incoming_tokens_with_unknown_cost_never_become_profit(self):
        record = self.fill('sell', 2000000000, 1000000000, 340000000, 320000000)
        self.assertIsNone(record['realized_pnl_nano'])
        stats = self.logger.get_stats()
        self.assertIsNone(stats['realized_pnl_nano'])
        self.assertEqual(stats['unknown_pnl_sales'], 1)

    def test_external_balance_change_invalidates_cost_basis(self):
        self.fill('buy', 0, 600000000, 2000000000, -610000000)
        record = self.fill('sell', 3000000000, 1000000000, 340000000, 320000000)
        self.assertIsNone(record['realized_pnl_nano'])

    def test_weighted_average_cost_and_rounding_remainder(self):
        self.fill('buy', 0, 100000000, 3, -100000003)
        self.fill('buy', 3, 100000000, 2, -100000004)
        first = self.fill('sell', 5, 2, 100000000, 90000000)
        second = self.fill('sell', 3, 3, 120000000, 110000000)
        self.assertEqual(first['cost_basis_nano'] + second['cost_basis_nano'], 200000007)
        self.assertEqual(self.logger.get_stats()['realized_pnl_nano'], -7)

    def test_volumes_keep_units_and_ton_turnover_uses_confirmed_gross(self):
        self.fill('buy', 0, 600000000, 2000000000, -610000000)
        self.fill('sell', 2000000000, 1000000000, 340000000, 320000000)
        stats = self.logger.get_stats()
        self.assertEqual(stats['input_volumes'], {'TON': '0.6', 'STON': '1'})
        self.assertEqual(stats['ton_turnover_nano'], 940000000)

    def test_legacy_simulated_pending_and_failed_are_separate(self):
        self.logger.log_trade({'type': 'sell', 'token_pair': 'TON/STON', 'amount': 10})
        self.logger.log_trade({'status': 'simulated', 'amount': 20})
        self.logger.log_trade({'status': 'submitted', 'message_hash': 'abc', 'amount': 30})
        self.logger.log_trade({'status': 'failed', 'amount': 40})
        stats = self.logger.get_stats()
        self.assertEqual(stats['statuses'], dict(confirmed=0, submitted=1, simulated=1, failed=1, legacy=1))
        self.assertEqual(stats['ton_turnover_nano'], 0)
        self.assertEqual(len(self.logger.pending()), 1)

    def test_history_survives_restart_but_session_counts_reset(self):
        self.fill('buy', 0, 600000000, 2000000000, -610000000)
        restarted = TradeLogger(self.path)
        self.assertEqual(restarted.get_stats()['total_trades'], 1)
        self.assertEqual(restarted.get_stats(session=True)['total_records'], 0)
        self.assertEqual(restarted.profit_context({'STON': 2})['STON']['cost_basis_ton'], '0.61')
        self.assertIsNone(restarted.profit_context({'STON': 3})['STON']['cost_basis_ton'])

    def test_failed_chain_fees_are_not_hidden(self):
        record = self.logger.log_trade({'status': 'submitted', 'message_hash': 'abc'})
        self.logger.update_trade(record['id'], {'status': 'failed', 'wallet_delta_nano': -5000000, 'network_fee_nano': 3000000})
        stats = self.logger.get_stats()
        self.assertEqual(stats['failed_costs_nano'], 5000000)
        self.assertEqual(stats['network_fees_nano'], 3000000)
        self.assertEqual(stats['total_trades'], 0)

    def test_invalid_history_is_preserved(self):
        self.path.write_text('{broken', encoding='utf-8')
        with self.assertRaises(json.JSONDecodeError):
            TradeLogger(self.path)
        self.assertEqual(self.path.read_text(), '{broken')

    def test_cli_prints_sell_amount_in_token_units(self):
        self.logger.log_trade({'type': 'sell', 'token_pair': 'TON/STON', 'amount': '1.25'})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.logger.print_history()
        self.assertIn('1.25 STON', output.getvalue())
        self.assertNotIn('1.25 TON', output.getvalue())


class ShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_bot_cleans_up_and_propagates_cancellation(self):
        bot = object.__new__(TonAIBot)
        bot.initialize = AsyncMock()
        bot.run_cycle = AsyncMock(side_effect=asyncio.CancelledError)
        bot.cleanup = AsyncMock()
        with self.assertRaises(asyncio.CancelledError):
            await bot.run()
        bot.cleanup.assert_awaited_once()
        self.assertFalse(bot.running)

    async def test_initialization_failure_also_cleans_up(self):
        bot = object.__new__(TonAIBot)
        bot.initialize = AsyncMock(side_effect=RuntimeError('connection failed'))
        bot.cleanup = AsyncMock()
        with self.assertRaises(RuntimeError):
            await bot.run()
        bot.cleanup.assert_awaited_once()


class EntryPointTests(unittest.TestCase):
    def test_ctrl_c_at_entry_does_not_print_traceback(self):
        with patch('main.main', new=lambda: None), patch('main.asyncio.run', side_effect=KeyboardInterrupt):
            run_cli()


class WalletSnapshotTests(unittest.IsolatedAsyncioTestCase):
    async def test_uninitialized_jetton_is_empty_but_rpc_failure_is_not(self):
        wallet = TonWallet()
        address = Address('0:' + '01' * 32)
        wallet.wallet = SimpleNamespace(address=address)
        wallet.client = SimpleNamespace(
            get_account_state=AsyncMock(side_effect=[
                SimpleNamespace(balance=1_000_000_000),
                SimpleNamespace(state=SimpleNamespace(type_='uninitialized')),
                SimpleNamespace(balance=1_000_000_000),
                OSError('jetton RPC unavailable'),
            ]),
            run_get_method=AsyncMock(side_effect=lambda **kwargs: [
                begin_cell().store_address(address).end_cell().begin_parse()
            ]),
        )
        with patch('wallet.config.TOKEN_DECIMALS', {'STON': 9}):
            self.assertEqual(await wallet.get_all_balances(), {'TON': 1})
            with self.assertRaisesRegex(OSError, 'jetton RPC unavailable'):
                await wallet.get_all_balances()

    async def test_ton_rpc_failure_does_not_return_zero_in_snapshot(self):
        wallet = TonWallet()
        wallet.wallet = SimpleNamespace(address='owner')
        wallet.client = SimpleNamespace(get_account_state=AsyncMock(side_effect=OSError('TON RPC unavailable')))
        with patch('wallet.asyncio.sleep', new=AsyncMock()):
            with self.assertRaisesRegex(OSError, 'TON RPC unavailable'):
                await wallet.get_all_balances()


class BotTrackingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.bot = object.__new__(TonAIBot)
        self.bot.trade_logger = TradeLogger(Path(directory.name) / 'trades.json')
        self.bot.cycle_journal = CycleJournal(Path(directory.name) / 'cycles.json')
        self.bot.wallet = SimpleNamespace(
            wallet=SimpleNamespace(address=SimpleNamespace(to_str=lambda: 'test-owner')),
            get_all_balances=AsyncMock(return_value={'TON': 1, 'STON': 1}))
        self.bot.market_data = SimpleNamespace(get_market_overview=AsyncMock(return_value={}))
        self.bot.ai_trader = SimpleNamespace(
            holdings={}, record_trade=MagicMock(), make_decision=MagicMock(return_value={
                'action': 'trade', 'type': 'sell', 'dex': 'dedust',
                'token_pair': 'TON/STON', 'amount': 1, 'reasoning': 'sell',
            }))
        self.bot.dex_handler = SimpleNamespace(execute_trade=AsyncMock())

    async def test_unconfirmed_order_blocks_new_trades(self):
        self.bot.trade_logger.log_trade({'status': 'submitted', 'message_hash': 'abc'})
        with patch('main.fetch_confirmation', new=AsyncMock(return_value=None)):
            await self.bot.run_cycle()
        self.bot.wallet.get_all_balances.assert_not_awaited()
        self.bot.dex_handler.execute_trade.assert_not_awaited()
        self.assertEqual(self.bot.cycle_journal.entries[-1]['stage'], 'confirmation')

    async def test_hold_is_recorded_separately_from_trade_history(self):
        self.bot.ai_trader.make_decision.return_value = {"action": "hold", "reasoning": "Wait"}
        await self.bot.run_cycle()
        entries = CycleJournal(self.bot.cycle_journal.path).entries
        self.assertEqual(entries[-1]["action"], "hold")
        self.assertEqual(entries[-1]["reasoning"], "Wait")
        self.assertFalse(self.bot.trade_logger.trades)

    async def test_rpc_failure_keeps_snapshot_and_successful_zero_replaces_it(self):
        self.bot.balances = {'TON': 1, 'STON': 1}
        self.bot.balances_at = 'last good read'
        self.bot.wallet.get_all_balances.side_effect = [OSError('RPC unavailable'), {'TON': 0}]

        await self.bot.run_cycle()
        self.assertEqual(self.bot.balances, {'TON': 1, 'STON': 1})
        self.assertEqual(self.bot.balances_at, 'last good read')
        self.assertTrue(self.bot.balances_unavailable)

        await self.bot.run_cycle()
        self.assertEqual(self.bot.balances, {'TON': 0})
        self.assertNotEqual(self.bot.balances_at, 'last good read')
        self.assertFalse(self.bot.balances_unavailable)
        self.bot.dex_handler.execute_trade.assert_not_awaited()

    async def test_paused_bot_confirms_pending_order_without_running_trading_cycle(self):
        record = self.bot.trade_logger.log_trade({'status': 'submitted', 'message_hash': 'abc'})
        confirmed = asyncio.Event()
        self.bot.cleanup = AsyncMock()

        async def initialize():
            self.bot.resume_event.clear()

        async def fetch(pending):
            self.assertEqual(pending['id'], record['id'])
            self.bot.running = False
            confirmed.set()
            return {'status': 'failed', 'transaction_hash': 'on-chain'}

        self.bot.initialize = initialize
        with patch('main.fetch_confirmation', side_effect=fetch), patch('main.config.CHECK_INTERVAL', 0.01):
            await asyncio.wait_for(self.bot.run(), timeout=1)

        self.assertTrue(confirmed.is_set())
        self.assertFalse(self.bot.trade_logger.pending())
        self.bot.wallet.get_all_balances.assert_not_awaited()
        self.bot.dex_handler.execute_trade.assert_not_awaited()

    async def test_broadcast_timeout_keeps_durable_order_for_reconciliation(self):
        async def submit(decision):
            receipt = {'message_hash': 'abc', 'token_balance_before_raw': 1000000000}
            self.bot.wallet.last_submission = receipt
            self.bot.wallet.on_submission(receipt)
            return False
        self.bot.dex_handler.execute_trade.side_effect = submit
        with patch('main.config.ENABLE_REAL_TRADING', True):
            await self.bot.run_cycle()
        self.assertEqual(len(self.bot.trade_logger.pending()), 1)
        restarted = TradeLogger(self.bot.trade_logger.log_file)
        self.assertEqual(len(restarted.pending()), 1)
        self.assertEqual(restarted.get_stats()['total_trades'], 0)
        self.assertIsNone(self.bot.wallet.on_submission)
