"""Replay a single TON/token market from a chronological candle CSV."""

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json


ZERO = Decimal(0)
BPS = Decimal(10_000)
ACTIONS = {"buy", "sell", "hold"}


@dataclass(frozen=True)
class Candle:
    timestamp: datetime
    open: Decimal
    close: Decimal
    signal: str = "hold"


@dataclass(frozen=True)
class Settings:
    initial_ton: Decimal
    order_ton: Decimal
    fee_bps: int
    slippage_bps: int
    network_fee_ton: Decimal
    buy_drop_bps: int = 200
    take_profit_bps: int = 300


def read_candles(path, replay_signals=False):
    candles = []
    with open(path, encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        required = {"timestamp", "open", "close"}
        if replay_signals:
            required.add("signal")
        if not required.issubset(rows.fieldnames or []):
            raise ValueError(f"CSV требует колонки: {', '.join(sorted(required))}")
        for line, row in enumerate(rows, start=2):
            try:
                date = datetime.fromisoformat(row["timestamp"])
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                open_price, close = Decimal(row["open"]), Decimal(row["close"])
                signal = row["signal"].strip().lower() if replay_signals else "hold"
                if not all(price.is_finite() and price > 0 for price in (open_price, close)):
                    raise ValueError("цена должна быть положительной и конечной")
                if candles and date <= candles[-1].timestamp:
                    raise ValueError("время должно строго возрастать")
                if signal not in ACTIONS:
                    raise ValueError("signal должен быть buy, sell или hold")
            except (TypeError, ValueError, InvalidOperation) as exc:
                raise ValueError(f"Строка {line}: {exc}") from exc
            candles.append(Candle(date, open_price, close, signal))
    if len(candles) < 2:
        raise ValueError("Нужно минимум две свечи")
    return candles


def run_backtest(candles, settings, replay_signals=False):
    if len(candles) < 2:
        raise ValueError("Нужно минимум две свечи")
    amounts = (settings.initial_ton, settings.order_ton, settings.network_fee_ton)
    if any(not value.is_finite() or value < 0 for value in amounts) or not all(amounts[:2]):
        raise ValueError("Начальный баланс и размер покупки должны быть положительными, комиссия сети — неотрицательной")
    rates = (settings.fee_bps, settings.slippage_bps, settings.buy_drop_bps, settings.take_profit_bps)
    if any(not 0 <= rate < BPS for rate in rates):
        raise ValueError("Параметры в базисных пунктах должны лежать в диапазоне 0–9999")

    fee = Decimal(settings.fee_bps) / BPS
    slippage = Decimal(settings.slippage_bps) / BPS
    cash, tokens, cost = settings.initial_ton, ZERO, ZERO
    protocol_fees = network_fees = slippage_cost = realized_pnl = ZERO
    peak, drawdown = cash, ZERO
    last_close = None
    order, fills, skipped = "hold", [], 0

    for candle in candles:
        # A close produces the signal for the following candle's open.
        if order == "buy" and not tokens:
            outlay = settings.order_ton + settings.network_fee_ton
            if cash >= outlay:
                dex_fee = settings.order_ton * fee
                price = candle.open * (1 + slippage)
                tokens = (settings.order_ton - dex_fee) / price
                cost = outlay
                cash -= outlay
                protocol_fees += dex_fee
                network_fees += settings.network_fee_ton
                slippage_cost += tokens * (price - candle.open)
                fills.append({"timestamp": candle.timestamp.isoformat(), "side": order, "price": price,
                              "tokens": tokens, "net_ton": -outlay})
            else:
                skipped += 1
        elif order == "sell" and tokens:
            price = candle.open * (1 - slippage)
            gross = tokens * price
            dex_fee = gross * fee
            received = gross - dex_fee - settings.network_fee_ton
            if cash >= settings.network_fee_ton and received > 0:
                cash += received
                realized_pnl += received - cost
                protocol_fees += dex_fee
                network_fees += settings.network_fee_ton
                slippage_cost += tokens * (candle.open - price)
                fills.append({"timestamp": candle.timestamp.isoformat(), "side": order, "price": price,
                              "tokens": tokens, "net_ton": received})
                tokens = cost = ZERO
            else:
                skipped += 1
        elif order != "hold":
            skipped += 1

        equity = cash + tokens * candle.close
        peak = max(peak, equity)
        drawdown = max(drawdown, (peak - equity) / peak)
        order = candle.signal if replay_signals else "hold"
        if not replay_signals:
            net_estimate = tokens * candle.close * (1 - slippage) * (1 - fee) - settings.network_fee_ton
            if tokens and net_estimate >= cost * (1 + Decimal(settings.take_profit_bps) / BPS):
                order = "sell"
            elif not tokens and last_close is not None and candle.close <= last_close * (1 - Decimal(settings.buy_drop_bps) / BPS):
                order = "buy"
        last_close = candle.close

    return {
        "strategy": "replay" if replay_signals else "dip_and_profit",
        "candles": len(candles), "initial_ton": settings.initial_ton,
        "final_cash_ton": cash, "open_tokens": tokens, "final_equity_ton": equity,
        "pnl_ton_at_last_close": equity - settings.initial_ton, "realized_pnl_ton": realized_pnl,
        "max_drawdown_percent": drawdown * 100, "dex_fees_ton": protocol_fees,
        "network_fees_ton": network_fees, "slippage_cost_ton": slippage_cost,
        "skipped_orders": skipped, "unfilled_last_signal": order, "fills": fills,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv")
    parser.add_argument("--signals", action="store_true", help="Replay recorded buy/sell/hold signals")
    parser.add_argument("--initial-ton", type=Decimal, default=Decimal("10"))
    parser.add_argument("--order-ton", type=Decimal, default=Decimal("1"))
    parser.add_argument("--fee-bps", type=int, required=True)
    parser.add_argument("--slippage-bps", type=int, required=True)
    parser.add_argument("--network-fee-ton", type=Decimal, required=True)
    parser.add_argument("--buy-drop-bps", type=int, default=200)
    parser.add_argument("--take-profit-bps", type=int, default=300)
    args = parser.parse_args()
    try:
        settings = Settings(args.initial_ton, args.order_ton, args.fee_bps, args.slippage_bps,
                            args.network_fee_ton, args.buy_drop_bps, args.take_profit_bps)
        result = run_backtest(read_candles(args.csv, args.signals), settings, args.signals)
    except (OSError, ValueError, InvalidOperation) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
