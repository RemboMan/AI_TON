import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from backtest import Candle, Settings, run_backtest


class BacktestTests(unittest.TestCase):
    def test_orders_execute_at_next_open_and_costs_reduce_pnl(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        candles = [
            Candle(start, Decimal(1), Decimal(1), "buy"),
            Candle(start + timedelta(hours=1), Decimal(2), Decimal(1), "sell"),
            Candle(start + timedelta(hours=2), Decimal(4), Decimal(10), "buy"),
        ]
        free = run_backtest(candles, Settings(Decimal(10), Decimal(2), 0, 0, Decimal(0)), True)
        paid = run_backtest(candles, Settings(Decimal(10), Decimal(2), 30, 100, Decimal("0.02")), True)
        self.assertEqual([x["price"] for x in free["fills"]], [Decimal(2), Decimal(4)])
        self.assertEqual(free["realized_pnl_ton"], Decimal(2))
        self.assertLess(paid["realized_pnl_ton"], free["realized_pnl_ton"])
        self.assertEqual(paid["network_fees_ton"], Decimal("0.04"))
        self.assertGreater(paid["slippage_cost_ton"], 0)
        self.assertEqual(paid["unfilled_last_signal"], "buy")
        self.assertEqual(len(paid["fills"]), 2)
