import copy
from decimal import Decimal
import importlib
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from pytoniq import WalletV5R1
from pytoniq_core import Address, Cell, MessageAny, begin_cell
from pytoniq_core.tlb.transaction import ExternalOutMsgInfo

import config
from dex_handler import asset_cell
from gas_estimator import (
    GasEstimate, GasEstimationError, estimate_jetton_sale, inspect_trace,
    jetton_transfer_body, raw_address, unsigned_w5_message,
)
from wallet import TonWallet

OWNER = Address('0:' + '11' * 32)
JETTON = Address('0:' + '22' * 32)
VAULT = Address('0:' + '33' * 32)
POOL = Address('0:' + '44' * 32)
NATIVE = Address('0:' + '55' * 32)
MASTER = config.TOKENS['STON']
PAYLOAD = begin_cell().store_uint(0xE3A0D482, 32).end_cell()


def read_candidate(message):
    external = MessageAny.deserialize(message.begin_parse())
    data = external.body.begin_parse()
    data.skip_bits(32 * 4)
    assert data.load_bit() == 1
    actions = data.load_ref().begin_parse()
    actions.load_ref()
    assert actions.load_uint(32) == 0x0EC3C86D
    assert actions.load_uint(8) == 3
    internal = MessageAny.deserialize(actions.load_ref().begin_parse())
    transfer = internal.body.begin_parse()
    transfer.skip_bits(32 + 64)
    transfer.load_coins()
    transfer.load_address()
    transfer.load_address()
    assert transfer.load_bit() == 0
    return internal.info.value_coins, transfer.load_coins()


class UnsignedMessageTests(unittest.TestCase):
    def test_matches_sdk_layout_with_zero_signature(self):
        sdk = object.__new__(WalletV5R1)
        body = jetton_transfer_body(OWNER, 100000000, VAULT, 20000000, PAYLOAD)
        internal = sdk.create_wallet_internal_message(destination=JETTON, value=40000000, body=body)
        module = importlib.import_module(WalletV5R1.__module__)
        with patch.object(module, 'sign_message', return_value=bytes(64)):
            expected_body = sdk.raw_create_transfer_msg(
                private_key=b'never-used', seqno=10, wallet_id=1234,
                messages=[internal], valid_until=1234567890)
        expected = sdk.create_external_msg(dest=OWNER, body=expected_body).serialize()
        actual = unsigned_w5_message(OWNER, 1234, 10, 1234567890, JETTON, 40000000, body)
        self.assertEqual(actual.hash, expected.hash)
        self.assertEqual(read_candidate(actual), (40000000, 20000000))


class SearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.wallet = MagicMock(spec=WalletV5R1)
        self.wallet.address = OWNER
        self.wallet.wallet_id = 1234
        self.wallet.get_seqno = AsyncMock(return_value=10)

    async def estimate(self, emulator):
        return await estimate_jetton_sale(
            self.wallet, 422395175, JETTON, 100000000, VAULT, PAYLOAD,
            POOL, MASTER, 1000000, NATIVE, emulator=emulator)

    async def test_search_measures_both_funding_values_and_rechecks_final(self):
        candidates = []

        async def emulate(session, message):
            attached, forward = read_candidate(message)
            candidates.append((attached, forward))
            return {'ok': forward >= 10000000 and attached >= forward + 15000000}

        emulator = SimpleNamespace(emulate=emulate)
        with patch('gas_estimator.inspect_trace', side_effect=lambda trace, *args: (2000000, 8000000) if trace['ok'] else None):
            result = await self.estimate(emulator)
        self.assertLess(result.attached_nano, 300000000)
        self.assertGreaterEqual(result.forward_nano, 12000000)
        self.assertGreaterEqual(result.attached_nano - result.forward_nano, 18000000)
        self.assertEqual(result.wallet_fee_nano, 2400000)
        self.assertEqual(candidates[-1], (result.attached_nano, result.forward_nano))
        self.assertLessEqual(result.attached_nano + result.wallet_fee_nano, 422395175)
        self.assertEqual(result.destination, raw_address(JETTON))
        self.assertEqual(result.body_hash, jetton_transfer_body(
            OWNER, 100000000, VAULT, result.forward_nano, PAYLOAD).hash.hex())

    async def test_no_successful_swap_fails_closed(self):
        emulator = SimpleNamespace(emulate=AsyncMock(return_value={}))
        with patch('gas_estimator.inspect_trace', return_value=None):
            with self.assertRaisesRegex(GasEstimationError, 'No successful swap'):
                await self.estimate(emulator)

    async def test_network_failure_has_no_fixed_funding_fallback(self):
        emulator = SimpleNamespace(emulate=AsyncMock(side_effect=TimeoutError('API unavailable')))
        with self.assertRaises(TimeoutError):
            await self.estimate(emulator)


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.decoded = {}
        payout = WalletV5R1.create_internal_msg(dest=OWNER, value=2000000,
                                             src=NATIVE, body=begin_cell().end_cell())
        to_vault = WalletV5R1.create_internal_msg(dest=NATIVE, value=2000000,
                                                src=POOL, body=begin_cell().end_cell())
        to_pool = WalletV5R1.create_internal_msg(dest=POOL, value=2000000,
                                               src=OWNER, body=begin_cell().end_cell())
        sender = begin_cell().store_address(OWNER).end_cell()
        event_body = (begin_cell().store_uint(0x9C610DE3, 32)
                      .store_cell(asset_cell(MASTER)).store_cell(asset_cell())
                      .store_coins(100000000).store_coins(2000000)
                      .store_ref(sender).end_cell())
        event = MessageAny(ExternalOutMsgInfo(POOL, None, 0, 0), None, event_body)

        def node(index, account, incoming, outgoing, children):
            self.decoded[index] = SimpleNamespace(
                total_fees=SimpleNamespace(grams=100), out_msgs=outgoing,
                in_msg=incoming, account_addr_hex=account.hash_part.hex())
            return {'transaction': {
                'raw': begin_cell().store_uint(index, 8).end_cell().to_boc().hex(),
                'success': True, 'aborted': False,
                'account': {'address': raw_address(account)},
                'action_phase': {'success': True, 'skipped_actions': 0},
                'out_msgs': [],
            }, 'children': children}

        receiver = node(4, OWNER, payout, [], [])
        native = node(3, NATIVE, to_vault, [payout], [receiver])
        pool = node(2, POOL, to_pool, [to_vault, event], [native])
        self.trace = node(1, OWNER, None, [to_pool], [pool])

    def inspect(self, trace):
        with patch('gas_estimator.Transaction.deserialize', side_effect=lambda data: self.decoded[data.load_uint(8)]):
            return inspect_trace(trace, OWNER, POOL, MASTER, 100000000, 1000000, NATIVE)

    def test_success_requires_swap_event_and_ton_payout(self):
        self.assertEqual(self.inspect(self.trace), (100, 400))
        self.decoded[2].out_msgs.pop()
        self.assertIsNone(self.inspect(self.trace))

    def test_missing_subtree_is_rejected(self):
        self.trace['children'] = []
        self.assertIsNone(self.inspect(self.trace))

    def test_failed_or_skipped_action_is_rejected(self):
        trace = copy.deepcopy(self.trace)
        trace['children'][0]['transaction']['action_phase']['skipped_actions'] = 1
        self.assertIsNone(self.inspect(trace))
        trace = copy.deepcopy(self.trace)
        trace['children'][0]['transaction']['success'] = False
        self.assertIsNone(self.inspect(trace))

    def test_wrong_amount_or_recipient_does_not_count_as_swap(self):
        self.decoded[3].out_msgs[0].info.dest = JETTON
        self.assertIsNone(self.inspect(self.trace))


class WalletFundingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.wallet = TonWallet()
        self.wallet.client = SimpleNamespace(get_account_state=AsyncMock(return_value=SimpleNamespace(
            balance=422395175, state=SimpleNamespace(type_='active'))))
        self.wallet.wallet = MagicMock(spec=WalletV5R1)
        self.wallet.wallet.address = OWNER
        self.wallet.wallet.wallet_id = 1234
        self.wallet.wallet.private_key = b'never-used'
        self.wallet.wallet.get_seqno = AsyncMock(return_value=10)
        self.wallet.wallet.send_external = AsyncMock()
        self.wallet.wallet.raw_create_transfer_msg.return_value = begin_cell().end_cell()
        self.body = jetton_transfer_body(OWNER, 100000000, VAULT, 20000000, PAYLOAD)
        self.estimate = GasEstimate(40000000, 20000000, 2000000, 8000000,
                                    10, 2000000000, raw_address(JETTON), self.body.hash.hex())

    async def send(self, estimate=None, payload=None):
        await self.wallet.send_transaction(
            JETTON, Decimal('0.04'), self.body if payload is None else payload,
            gas_estimate=self.estimate if estimate is None else estimate)

    async def test_uses_estimated_reserve_and_exact_seqno_and_expiry(self):
        await self.send()
        args = self.wallet.wallet.raw_create_transfer_msg.call_args.kwargs
        self.assertEqual(args['seqno'], 10)
        self.assertEqual(args['valid_until'], self.estimate.expires_at)
        self.wallet.wallet.send_external.assert_awaited_once()

    async def test_expired_or_changed_payload_never_signs(self):
        with patch('wallet.time.time', return_value=2000000001), self.assertRaisesRegex(ValueError, 'expired'):
            await self.send()
        with self.assertRaisesRegex(ValueError, 'match'):
            await self.send(payload=begin_cell().end_cell())
        self.wallet.wallet.raw_create_transfer_msg.assert_not_called()
        self.wallet.wallet.send_external.assert_not_awaited()

    async def test_changed_seqno_never_signs(self):
        self.wallet.wallet.get_seqno.return_value = 11
        with self.assertRaisesRegex(ValueError, 'seqno'):
            await self.send()
        self.wallet.wallet.raw_create_transfer_msg.assert_not_called()
        self.wallet.wallet.send_external.assert_not_awaited()

    async def test_insufficient_actual_balance_never_signs(self):
        self.wallet.client.get_account_state.return_value.balance = 41999999
        with self.assertRaisesRegex(ValueError, 'Insufficient balance'):
            await self.send()
        self.wallet.wallet.raw_create_transfer_msg.assert_not_called()
        self.wallet.wallet.send_external.assert_not_awaited()

    async def test_journal_is_written_before_broadcast(self):
        events = []
        self.wallet.on_submission = lambda receipt: events.append('journal')
        async def broadcast(**kwargs):
            events.append('broadcast')
        self.wallet.wallet.send_external.side_effect = broadcast
        await self.send()
        self.assertEqual(events, ['journal', 'broadcast'])

    async def test_failed_journal_prevents_broadcast(self):
        def fail(receipt):
            raise OSError('disk unavailable')
        self.wallet.on_submission = fail
        with self.assertRaises(OSError):
            await self.send()
        self.wallet.wallet.send_external.assert_not_awaited()
