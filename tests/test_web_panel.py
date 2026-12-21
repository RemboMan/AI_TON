import csv
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from aiohttp.test_utils import TestClient, TestServer

from demo_panel import demo_state
from web_panel import make_app


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    async def test_incident_exposes_cached_balance_pending_status_and_cycles(self):
        with TemporaryDirectory() as directory:
            bot = demo_state(Path(directory) / "trades.json", incident=True)
            async with TestClient(TestServer(make_app(bot, 3000, demo=True))) as client:
                async with client.get("/api/status", headers={"Host": "127.0.0.1:3000"}) as response:
                    self.assertEqual(response.status, 200)
                    data = await response.json()
            self.assertTrue(data["balances_unavailable"])
            self.assertEqual(data["balances"]["TON"], 1.271)
            order = data["pending_orders"][0]
            self.assertTrue(order["expired"])
            self.assertTrue(order["needs_review"])
            self.assertGreaterEqual(order["age_seconds"], 300)
            self.assertEqual(order["check_result"], "error")
            self.assertIsNone(order["message_hash"])
            self.assertEqual([row["stage"] for row in data["cycles"]], ["balance", "gemini"])

    async def test_demo_shows_confirmed_amounts_costs_and_session(self):
        with TemporaryDirectory() as directory:
            bot = demo_state(Path(directory) / "trades.json")
            server = TestServer(make_app(bot, 3000, demo=True))
            async with TestClient(server) as client:
                headers = {"Host": "127.0.0.1:3000"}
                async with client.get("/api/status?scope=session", headers=headers) as response:
                    self.assertEqual(response.status, 200)
                    data = await response.json()
                self.assertEqual(data["state"], "demo")
                self.assertFalse(data["real_trading"])
                self.assertEqual(data["stats"]["scope"], "session")
                self.assertEqual(data["stats"]["wallet_costs_ton"], "0.029")
                self.assertEqual(data["trades"][0]["output"], "0.2")
                self.assertEqual(data["trades"][0]["output_unit"], "TON")
                async with client.post("/api/resume", headers={**headers, "X-Panel-Request": "1"}) as response:
                    self.assertEqual(response.status, 409)

    async def test_csv_quotes_reasoning_and_neutralizes_spreadsheet_formulas(self):
        with TemporaryDirectory() as directory:
            bot = demo_state(Path(directory) / "trades.json")
            bot.trade_logger.log_trade({"status": "simulated", "reasoning": "=1+1, test\nsecond line"})
            server = TestServer(make_app(bot, 3000, demo=True))
            async with TestClient(server) as client:
                async with client.get("/api/journal.csv", headers={"Host": "localhost:3000"}) as response:
                    self.assertEqual(response.status, 200)
                    self.assertIn("attachment", response.headers["Content-Disposition"])
                    rows = list(csv.DictReader(io.StringIO((await response.text()).lstrip("\ufeff"))))
                self.assertEqual(len(rows), 3)
                self.assertEqual(rows[-1]["reasoning"], "'=1+1, test\nsecond line")
                self.assertEqual(rows[1]["pnl_ton"], "0.017")
