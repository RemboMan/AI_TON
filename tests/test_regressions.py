import json
from decimal import Decimal
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.error import HTTPError

import config
from ai_trader import AITrader
from dex_handler import DEXHandler, asset_cell, swap_payload, units, JETTON_SWAP, NATIVE_SWAP
from pytoniq_core import Address, begin_cell

OWNER = Address('0:' + '11' * 32)
POOL = Address('0:' + '22' * 32)
VAULT = Address('0:' + '33' * 32)
MASTER = config.TOKENS['STON']


def addr_slice(address):
    return begin_cell().store_address(address).end_cell().begin_parse()


class PayloadTests(unittest.TestCase):
    def test_sell_matches_jetton_vault_tlb(self):
        data = swap_payload(POOL.to_str(), OWNER, 12345).begin_parse()
        self.assertEqual(data.load_uint(32), JETTON_SWAP)
        self.assertEqual(data.load_address(), POOL)
        self.assertEqual(data.load_uint(1), 0)
        self.assertEqual(data.load_coins(), 12345)
        self.assertEqual(data.load_uint(1), 0)
        params = data.load_ref().begin_parse()
        self.assertGreater(params.load_uint(32), 0)
        self.assertEqual(params.load_address(), OWNER)
        self.assertIsNone(params.load_address())
        self.assertEqual(params.load_uint(2), 0)
        self.assertEqual(data.remaining_bits, 0)
        self.assertEqual(data.remaining_refs, 0)
        self.assertEqual(params.remaining_bits, 0)
        self.assertEqual(params.remaining_refs, 0)

    def test_native_payload_keeps_query_and_amount(self):
        data = swap_payload(POOL.to_str(), OWNER, 12345, 600000000).begin_parse()
        self.assertEqual(data.load_uint(32), NATIVE_SWAP)
        self.assertEqual(data.load_uint(64), 0)
        self.assertEqual(data.load_coins(), 600000000)
        self.assertEqual(data.load_address(), POOL)

    def test_asset_encoding(self):
        self.assertEqual(asset_cell().begin_parse().load_uint(4), 0)
        data = asset_cell(MASTER).begin_parse()
        self.assertEqual(data.load_uint(4), 1)
        self.assertEqual(data.load_int(8), Address(MASTER).wc)
        self.assertEqual(data.load_bytes(32), Address(MASTER).hash_part)

    def test_amount_conversion(self):
        self.assertEqual(units('0.100001', 6), 100001)
        self.assertEqual(units('1.000000000000000001', 18), 1000000000000000001)
        for value in (0, -1, 'NaN', 'Infinity', '0.0000001'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                units(value, 6)


class SellTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.wallet = SimpleNamespace(
            wallet=SimpleNamespace(address=OWNER),
            client=SimpleNamespace(run_get_method=AsyncMock(), get_account_state=AsyncMock()),
            send_transaction=AsyncMock(),
            estimate_sale_gas=AsyncMock(return_value=SimpleNamespace(
                attached_nano=35_000_000, forward_nano=20_000_000,
                wallet_fee_nano=2_000_000, trace_fee_nano=8_000_000)),
        )
        self.dex = DEXHandler(self.wallet)
        self.dex.get_dedust_vault = AsyncMock(return_value=VAULT.to_str())

    async def test_vault_is_resolved_from_factory(self):
        self.dex.get_dedust_vault = DEXHandler.get_dedust_vault.__get__(self.dex, DEXHandler)
        self.wallet.client.run_get_method.return_value = [addr_slice(VAULT)]
        self.wallet.client.get_account_state.return_value = SimpleNamespace(state=SimpleNamespace(type_='active'))
        self.assertEqual(await self.dex.get_dedust_jetton_vault(MASTER), VAULT.to_str())
        call = self.wallet.client.run_get_method.call_args.kwargs
        self.assertEqual(call['address'], config.DEDUST_FACTORY)
        self.assertEqual(call['method'], 'get_vault_address')
        self.assertEqual(call['stack'][0].to_cell().hash, asset_cell(MASTER).hash)

    async def test_quote_checks_output_asset_and_slippage(self):
        self.wallet.client.run_get_method.return_value = [asset_cell().begin_parse(), 100000, 30]
        with patch.object(config, 'SLIPPAGE_BPS', 100):
            self.assertEqual(await self.dex.minimum_output(POOL, MASTER, None, 1000), 99000)
        self.wallet.client.run_get_method.return_value = [asset_cell(MASTER).begin_parse(), 100000, 30]
        with self.assertRaises(ValueError):
            await self.dex.minimum_output(POOL, MASTER, None, 1000)

    async def test_sell_sends_correct_transfer_to_user_jetton_wallet(self):
        self.dex.get_dedust_pool_address = AsyncMock(return_value=POOL.to_str())
        self.dex.get_dedust_jetton_vault = AsyncMock(return_value=VAULT.to_str())
        jetton_wallet = Address('0:' + '44' * 32).to_str()
        self.dex.get_jetton_wallet_address = AsyncMock(return_value=jetton_wallet)
        self.wallet.client.run_get_method.side_effect = [
            [2000000000, addr_slice(OWNER), addr_slice(Address(MASTER))],
            [asset_cell().begin_parse(), 300000000, 0],
        ]
        with patch.object(config, 'ENABLE_REAL_TRADING', True):
            self.assertTrue(await self.dex.sell_token_dedust('TON/STON', 1))
        call = self.wallet.send_transaction.call_args.kwargs
        self.assertEqual(call['destination'], jetton_wallet)
        data = call['payload'].begin_parse()
        self.assertEqual(data.load_uint(32), 0x0F8A7EA5)
        data.load_uint(64)
        self.assertEqual(data.load_coins(), 1000000000)
        self.assertEqual(data.load_address(), VAULT)
        self.assertEqual(data.load_address(), OWNER)
        self.assertEqual(data.load_uint(1), 0)
        self.assertEqual(data.load_coins(), 20_000_000)
        self.assertEqual(call['amount'], Decimal('0.035'))
        self.assertIs(call['gas_estimate'], self.wallet.estimate_sale_gas.return_value)
        self.assertEqual(data.load_uint(1), 1)
        self.assertEqual(data.load_ref().begin_parse().load_uint(32), JETTON_SWAP)

    async def test_quote_failure_never_sends(self):
        self.dex.get_dedust_pool_address = AsyncMock(return_value=POOL.to_str())
        self.dex.get_dedust_jetton_vault = AsyncMock(return_value=VAULT.to_str())
        self.dex.get_jetton_wallet_address = AsyncMock(return_value=VAULT.to_str())
        self.wallet.client.run_get_method.return_value = [2000000000, addr_slice(OWNER), addr_slice(Address(MASTER))]
        self.dex.minimum_output = AsyncMock(side_effect=RuntimeError('quote unavailable'))
        with patch.object(config, 'ENABLE_REAL_TRADING', True):
            self.assertFalse(await self.dex.sell_token_dedust('TON/STON', 1))
        self.wallet.send_transaction.assert_not_awaited()

    async def test_wrong_owner_and_insufficient_balance_never_send(self):
        self.dex.get_dedust_pool_address = AsyncMock(return_value=POOL.to_str())
        self.dex.get_dedust_jetton_vault = AsyncMock(return_value=VAULT.to_str())
        self.dex.get_jetton_wallet_address = AsyncMock(return_value=VAULT.to_str())
        for balance, owner in ((0, OWNER), (2000000000, VAULT)):
            self.wallet.client.run_get_method.return_value = [balance, addr_slice(owner), addr_slice(Address(MASTER))]
            with patch.object(config, 'ENABLE_REAL_TRADING', True):
                self.assertFalse(await self.dex.sell_token_dedust('TON/STON', 1))
        self.wallet.send_transaction.assert_not_awaited()

    async def test_simulation_and_bad_decisions_never_send(self):
        with patch.object(config, 'ENABLE_REAL_TRADING', False):
            self.assertTrue(await self.dex.sell_token_dedust('TON/STON', 1))
        self.assertFalse(await self.dex.execute_trade({'action': 'trade', 'dex': 'dedust', 'type': 'bogus'}))
        with patch.object(config, 'ENABLE_REAL_TRADING', True):
            for amount in (float('nan'), -1, 0, config.MAX_TRADE_AMOUNT + 1):
                self.assertFalse(await self.dex.sell_token_dedust('TON/STON', amount))
        self.wallet.send_transaction.assert_not_awaited()
        self.wallet.client.run_get_method.assert_not_awaited()


class GeminiTests(unittest.TestCase):
    def test_request_and_response(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({
            'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': '{"action":"hold","reasoning":"No signal"}'}]}}]
        }).encode()
        with patch('ai_trader.urlopen', return_value=response) as http, patch.object(config, 'GEMINI_API_KEY', 'test-key'):
            trader = AITrader()
            self.assertEqual(trader.make_decision(1, {})['action'], 'hold')
        request = http.call_args.args[0]
        self.assertIn('generativelanguage.googleapis.com', request.full_url)
        self.assertNotIn('test-key', request.full_url)
        self.assertEqual(request.get_header('X-goog-api-key'), 'test-key')
        self.assertEqual(json.loads(request.data)['generationConfig']['responseMimeType'], 'application/json')

    def test_api_error_fails_closed_without_key(self):
        error = HTTPError('https://example.test', 403, 'Forbidden', {}, None)
        with patch('ai_trader.urlopen', side_effect=error), patch.object(config, 'GEMINI_API_KEY', 'test-key'):
            decision = AITrader().make_decision(1, {})
        self.assertEqual(decision['action'], 'hold')
        self.assertTrue(decision['ai_failed'])
        self.assertNotIn('test-key', decision['reasoning'])

    def test_bad_json_and_truncated_candidates_fail_closed(self):
        bodies = [
            b'not-json',
            json.dumps({'candidates': [{'finishReason': 'MAX_TOKENS'}]}).encode(),
            json.dumps({'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': '[]'}]}}]}).encode(),
            json.dumps({'candidates': []}).encode(),
        ]
        for body in bodies:
            response = MagicMock()
            response.__enter__.return_value.read.return_value = body
            with self.subTest(body=body), patch('ai_trader.urlopen', return_value=response):
                result = AITrader().make_decision(1, {})
                self.assertEqual(result['action'], 'hold')
                self.assertTrue(result['ai_failed'])

    def test_submitted_trade_does_not_invent_holdings(self):
        trader = AITrader()
        trader.holdings = {'STON': 2}
        trader.record_trade({'type': 'buy', 'token_pair': 'TON/STON', 'amount': 1})
        self.assertEqual(trader.holdings, {'STON': 2})
