"""Read confirmed DeDust fills; no signing or broadcast operations."""
import aiohttp
from pytoniq_core import Cell, Transaction, begin_cell
import config
from gas_estimator import event_asset, raw_address


def normalized_message_hash(owner, body):
    return (begin_cell().store_uint(2, 2).store_uint(0, 2).store_address(owner)
            .store_uint(0, 4).store_bit(0).store_bit(1).store_ref(body).end_cell().hash.hex())


def confirmed_fill(trace, record):
    owner = raw_address(record['owner'])
    root = Transaction.deserialize(Cell.one_from_boc(bytes.fromhex(trace['transaction']['raw'])).begin_parse())
    if not root.in_msg.is_external:
        raise ValueError('Confirmation root is not an external message')
    if normalized_message_hash(root.in_msg.info.dest, root.in_msg.body) != record['message_hash']:
        raise ValueError('Confirmation message hash mismatch')
    if raw_address(root.in_msg.info.dest) != owner:
        raise ValueError('Confirmation owner mismatch')
    stack = [trace]
    decoded_nodes = []
    failed = False
    while stack:
        node = stack.pop()
        if len(decoded_nodes) >= 256:
            raise ValueError('Confirmation trace is too large')
        if node.get('emulated') is not False:
            return None
        tx = node['transaction']
        raw = Transaction.deserialize(Cell.one_from_boc(bytes.fromhex(tx['raw'])).begin_parse())
        address = raw_address(tx['account'])
        if address.split(':')[1] != raw.account_addr_hex:
            raise ValueError('Confirmation raw account mismatch')
        children = node.get('children', [])
        outgoing = {m.serialize().hash for m in raw.out_msgs if m.is_internal}
        incoming = {Transaction.deserialize(Cell.one_from_boc(bytes.fromhex(c['transaction']['raw']))
                                            .begin_parse()).in_msg.serialize().hash for c in children}
        if outgoing != incoming or len(children) != len(incoming):
            return None
        failed |= (tx.get('success') is not True or tx.get('aborted') is not False
                   or tx.get('action_phase', {}).get('skipped_actions', 0) > 0)
        decoded_nodes.append((address, raw))
        stack.extend(children)
    wallet_delta = fees = 0
    swaps = []
    delivered = False
    for account, raw in decoded_nodes:
        internal = [m for m in raw.out_msgs if m.is_internal]
        fee = int(raw.total_fees.grams) + sum(m.info.fwd_fee + m.info.ihr_fee for m in internal)
        fees += fee
        if account == owner:
            received = raw.in_msg.info.value_coins if raw.in_msg.is_internal else 0
            wallet_delta += received - sum(m.info.value_coins for m in internal) - fee
        if record['type'] == 'buy' and account == raw_address(record['jetton_wallet']):
            body = raw.in_msg.body.begin_parse()
            if body.remaining_bits >= 96 and body.load_uint(32) == 0x178D4519:
                body.load_uint(64)
                delivered = body.load_coins()
        for message in raw.out_msgs:
            if account == raw_address(record['pool_address']) and message.is_external_out:
                body = message.body.begin_parse()
                if body.remaining_bits >= 32 and body.load_uint(32) == 0x9C610DE3:
                    asset_in, asset_out = event_asset(body), event_asset(body)
                    amount_in, amount_out = body.load_coins(), body.load_coins()
                    sender = raw_address(body.load_ref().begin_parse().load_address())
                    master = raw_address(record['token_master'])
                    expected = (None, master) if record['type'] == 'buy' else (master, None)
                    if (asset_in, asset_out) == expected and sender == owner:
                        swaps.append((amount_in, amount_out))
            if record['type'] == 'sell' and account == raw_address(record['native_vault']) and message.is_internal:
                if raw_address(message.info.dest) == owner and not message.info.bounced:
                    delivered = message.info.value_coins
    if failed or len(swaps) != 1:
        return {'status': 'failed', 'transaction_hash': trace['transaction']['hash'],
                'wallet_delta_nano': wallet_delta, 'network_fee_nano': fees}
    input_raw, output_raw = swaps[0]
    expected_input = int(record['input_raw'])
    if input_raw != expected_input or output_raw < int(record['minimum_output_raw']):
        raise ValueError('Confirmed swap amounts do not match the submitted order')
    if not delivered or delivered < output_raw:
        raise ValueError('Swap output delivery not confirmed')
    return {'status': 'confirmed', 'transaction_hash': trace['transaction']['hash'],
            'input_raw': input_raw, 'output_raw': output_raw,
            'wallet_delta_nano': wallet_delta, 'network_fee_nano': fees}


async def fetch_confirmation(record):
    headers = {'Authorization': f'Bearer {config.TONAPI_API_KEY}'} if config.TONAPI_API_KEY else {}
    url = config.TONAPI_BASE_URL.rstrip('/') + '/traces/' + record['message_hash']
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=config.TONAPI_TIMEOUT)) as session:
        async with session.get(url, headers=headers) as response:
            if response.status == 404:
                return None
            if response.status != 200:
                raise RuntimeError(f'Confirmation API HTTP {response.status}')
            return confirmed_fill(await response.json(), record)
