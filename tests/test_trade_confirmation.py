from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pytoniq import WalletV5R1
from pytoniq_core import MessageAny, begin_cell
from pytoniq_core.tlb.transaction import ExternalOutMsgInfo

from dex_handler import asset_cell
from gas_estimator import raw_address
from trade_confirmation import confirmed_fill, normalized_message_hash
from test_gas_estimator import OWNER, JETTON, POOL, NATIVE, MASTER


class ConfirmationTests(unittest.TestCase):
    def fixture(self, kind):
        decoded = {}
        external = WalletV5R1.create_external_msg(dest=OWNER, body=begin_cell().store_uint(123, 32).end_cell())
        amount_in, amount_out = (100000000, 2000000000) if kind == 'buy' else (1000000000, 400000000)
        asset_in, asset_out = (None, MASTER) if kind == 'buy' else (MASTER, None)
        event_body = (begin_cell().store_uint(0x9C610DE3, 32)
                      .store_cell(asset_cell(asset_in)).store_cell(asset_cell(asset_out))
                      .store_coins(amount_in).store_coins(amount_out)
                      .store_ref(begin_cell().store_address(OWNER).end_cell()).end_cell())
        event = MessageAny(ExternalOutMsgInfo(POOL, None, 0, 0), None, event_body)
        pool_message = WalletV5R1.create_internal_msg(dest=POOL, src=OWNER, value=150000000)
        if kind == 'buy':
            transfer = begin_cell().store_uint(0x178D4519, 32).store_uint(0, 64).store_coins(amount_out).end_cell()
            payout = WalletV5R1.create_internal_msg(dest=JETTON, src=POOL, value=1000000, body=transfer)
        else:
            payout = WalletV5R1.create_internal_msg(dest=OWNER, src=NATIVE, value=amount_out)
        to_vault = WalletV5R1.create_internal_msg(dest=NATIVE, src=POOL, value=10000000)

        def node(index, account, incoming, outgoing, children):
            decoded[index] = SimpleNamespace(
                account_addr_hex=account.hash_part.hex(), in_msg=incoming, out_msgs=outgoing,
                total_fees=SimpleNamespace(grams=100))
            return {'emulated': False, 'transaction': {
                'hash': 'a' * 64, 'account': {'address': raw_address(account)},
                'raw': begin_cell().store_uint(index, 8).end_cell().to_boc().hex(),
                'success': True, 'aborted': False,
            }, 'children': children}

        receiver = node(4, JETTON if kind == 'buy' else OWNER, payout, [], [])
        if kind == 'buy':
            pool = node(2, POOL, pool_message, [event, payout], [receiver])
        else:
            native = node(3, NATIVE, to_vault, [payout], [receiver])
            pool = node(2, POOL, pool_message, [event, to_vault], [native])
        trace = node(1, OWNER, external, [pool_message], [pool])
        record = {
            'owner': OWNER.to_str(), 'message_hash': normalized_message_hash(OWNER, external.body),
            'type': kind, 'pool_address': POOL.to_str(), 'native_vault': NATIVE.to_str(),
            'jetton_wallet': JETTON.to_str(), 'token_master': MASTER,
            'input_raw': amount_in, 'minimum_output_raw': amount_out - 1,
        }
        return trace, record, decoded

    def confirm(self, trace, record, decoded):
        with patch('trade_confirmation.Transaction.deserialize', side_effect=lambda data: decoded[data.load_uint(8)]):
            return confirmed_fill(trace, record)

    def test_sell_uses_trace_cash_flows_and_network_fees(self):
        trace, record, decoded = self.fixture('sell')
        fill = self.confirm(trace, record, decoded)
        self.assertEqual(fill['status'], 'confirmed')
        self.assertEqual(fill['input_raw'], 1000000000)
        self.assertEqual(fill['wallet_delta_nano'], 249999800)
        self.assertEqual(fill['network_fee_nano'], 400)

    def test_buy_requires_delivered_jettons(self):
        trace, record, decoded = self.fixture('buy')
        fill = self.confirm(trace, record, decoded)
        self.assertEqual(fill['output_raw'], 2000000000)
        self.assertEqual(fill['wallet_delta_nano'], -150000100)
        decoded[4].in_msg.body = begin_cell().end_cell()
        with self.assertRaisesRegex(ValueError, 'delivery'):
            self.confirm(trace, record, decoded)

    def test_emulated_or_partial_trace_stays_pending(self):
        trace, record, decoded = self.fixture('sell')
        trace['emulated'] = True
        self.assertIsNone(self.confirm(trace, record, decoded))
        trace['emulated'] = False
        trace['children'] = []
        self.assertIsNone(self.confirm(trace, record, decoded))

    def test_mismatched_hash_or_amount_is_rejected(self):
        trace, record, decoded = self.fixture('sell')
        bad = dict(record, message_hash='0' * 64)
        with self.assertRaisesRegex(ValueError, 'hash'):
            self.confirm(trace, bad, decoded)
        bad = dict(record, input_raw=1)
        with self.assertRaisesRegex(ValueError, 'amounts'):
            self.confirm(trace, bad, decoded)

    def test_failed_swap_preserves_fees_without_recording_a_fill(self):
        trace, record, decoded = self.fixture('sell')
        trace['children'][0]['transaction']['success'] = False
        result = self.confirm(trace, record, decoded)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['network_fee_nano'], 400)
        self.assertNotIn('output_raw', result)
