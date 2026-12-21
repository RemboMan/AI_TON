"""Open the panel with sample trades and no wallet connection."""
import asyncio
import argparse
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from cycle_journal import CycleJournal

from trade_logger import TradeLogger
from web_panel import serve_panel


def demo_state(history_path, incident=False):
    history = TradeLogger(history_path)
    current_time = datetime.now().astimezone()
    now = current_time.isoformat()
    samples = (
        ("buy", 0, 400_000_000, 1_000_000_000, -410_000_000, "0.4"),
        ("sell", 1_000_000_000, 400_000_000, 200_000_000, 181_000_000, "0.4"),
    )
    for kind, before, input_raw, output_raw, wallet_delta, amount in samples:
        record = history.log_trade({
            "type": kind, "token_pair": "TON/STON", "amount": amount,
            "dex": "dedust", "timestamp": now, "token_balance_before_raw": before,
            "reasoning": "Учебный пример покупки." if kind == "buy" else "Учебный пример частичной продажи.",
        })
        history.update_trade(record["id"], {
            "status": "confirmed", "input_raw": input_raw, "output_raw": output_raw,
            "wallet_delta_nano": wallet_delta, "network_fee_nano": 8_000_000,
        })
    journal = CycleJournal(Path(history_path).with_name("cycles.json"))
    journal.append({"timestamp": now, "stage": "gemini", "action": "hold",
                    "reasoning": "Учебный пример: ждём обновления котировки.",
                    "result": "Gemini решил удерживать позицию"})
    checks = {}
    if incident:
        history.log_trade({
            "type": "sell", "token_pair": "TON/STON", "amount": "0.1",
            "dex": "dedust", "timestamp": (current_time - timedelta(minutes=6)).isoformat(),
            "status": "submitted", "message_hash": "demo-order",
            "expires_at": int((current_time - timedelta(minutes=2)).timestamp()),
        })
        journal.append({"timestamp": now, "stage": "balance",
                        "result": "Не удалось получить баланс кошелька"})
        checks["demo-order"] = {"checked_at": now, "result": "error"}
        history.trades[-1]["logged_at"] = (current_time - timedelta(minutes=6)).isoformat()
    return SimpleNamespace(
        running=False, trade_logger=history, balances={"TON": 1.271, "STON": 0.6},
        balances_at=(current_time - timedelta(minutes=7)).isoformat() if incident else now,
        balances_unavailable=incident, market_pools={}, cycle_journal=journal,
        confirmation_checks=checks, cycle_active=False, last_cycle=None,
        last_result="Учебный сбой RPC и ожидание сделки" if incident else "Пример данных журнала",
    )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--incident", action="store_true", help="Show a simulated RPC failure and pending order")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="ai-ton-demo-") as directory:
        await serve_panel(demo_state(Path(directory) / "trades.json", args.incident), demo=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
