"""Open the panel with sample trades and no wallet connection."""
import asyncio
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trade_logger import TradeLogger
from web_panel import serve_panel


def demo_state(history_path):
    history = TradeLogger(history_path)
    now = datetime.now().astimezone().isoformat()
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
    return SimpleNamespace(
        running=False, trade_logger=history, balances={"TON": 1.271, "STON": 0.6},
        balances_at=now, balances_unavailable=False, market_pools={},
        cycle_active=False, last_cycle=None, last_result="Пример данных журнала",
    )


async def main():
    with TemporaryDirectory(prefix="ai-ton-demo-") as directory:
        await serve_panel(demo_state(Path(directory) / "trades.json"), demo=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
