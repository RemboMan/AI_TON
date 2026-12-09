"""Estimate DeDust jetton-sale funding using unsigned W5 external messages."""
import asyncio
from dataclasses import dataclass
from decimal import Decimal
import time

import aiohttp
from pytoniq import WalletV5R1
from pytoniq_core import Address, Cell, Transaction, begin_cell
import config


class GasEstimationError(RuntimeError):
    pass


@dataclass(frozen=True)
class GasEstimate:
    attached_nano: int
    forward_nano: int
    wallet_fee_nano: int
    trace_fee_nano: int
    seqno: int
    expires_at: int
    destination: str
    body_hash: str


def jetton_transfer_body(owner, amount, vault, forward, payload):
    return (begin_cell().store_uint(0x0F8A7EA5, 32).store_uint(0, 64)
            .store_coins(amount).store_address(Address(vault)).store_address(owner)
            .store_bit(0).store_coins(forward).store_bit(1).store_ref(payload).end_cell())


def unsigned_w5_message(owner, wallet_id, seqno, valid_until, destination, amount, body):
    message = WalletV5R1.create_wallet_internal_message(
        destination=Address(destination), value=amount, body=body)
    # W5R1 places its 512-bit signature at the end. No key is read or used here.
    signing = (begin_cell().store_uint(0x7369676E, 32).store_uint(wallet_id, 32)
               .store_uint(valid_until if seqno else 2**32 - 1, 32).store_uint(seqno, 32)
               .store_cell(WalletV5R1.pack_actions([message])).store_bytes(bytes(64)).end_cell())
    return WalletV5R1.create_external_msg(dest=owner, body=signing).serialize()


def padded(value):
    return (value * (10000 + config.GAS_MARGIN_BPS) + 9999) // 10000


def raw_address(value):
    if isinstance(value, dict):
        value = value.get("address")
    return Address(value).to_str(is_user_friendly=False)


def event_asset(data):
    kind = data.load_uint(4)
    if kind == 0:
        return None
    if kind != 1:
        raise ValueError("Unsupported swap asset")
    wc = data.load_int(8)
    return f"{wc}:{data.load_bytes(32).hex()}"


def inspect_trace(trace, owner, pool, master, amount, minimum, native_vault):
    """Require a complete successful trace, a matching swap event and TON payout."""
    owner, pool, master, native_vault = map(raw_address, (owner, pool, master, native_vault))
    if raw_address(trace["transaction"]["account"]) != owner:
        raise GasEstimationError("Emulated trace belongs to another wallet")
    stack = [trace]
    fees = 0
    root_fee = 0
    nodes = 0
    swapped = paid = False
    while stack:
        node = stack.pop()
        nodes += 1
        if nodes > 256:
            raise GasEstimationError("Emulated trace is too large")
        tx = node["transaction"]
        if tx.get("success") is not True or tx.get("aborted") is not False:
            return None
        compute = tx.get("compute_phase", {})
        action = tx.get("action_phase", {})
        if compute.get("success") is False or action.get("success") is False or action.get("skipped_actions", 0):
            return None
        children = node.get("children", [])
        # TonAPI omits internal messages from out_msgs when represented by children.
        # Read the raw transaction so a missing subtree cannot look like success.
        decoded = Transaction.deserialize(Cell.one_from_boc(bytes.fromhex(tx["raw"])).begin_parse())
        messages = decoded.out_msgs
        internal = [msg for msg in messages if msg.is_internal]
        outgoing = {msg.serialize().hash for msg in internal}
        incoming = {
            Transaction.deserialize(Cell.one_from_boc(bytes.fromhex(child["transaction"]["raw"]))
                                    .begin_parse()).in_msg.serialize().hash
            for child in children}
        if outgoing != incoming or len(incoming) != len(children):
            return None
        # Include remaining forwarding fees in addition to transaction-collected fees.
        node_fees = int(decoded.total_fees.grams) + sum(
            msg.info.fwd_fee + msg.info.ihr_fee for msg in internal)
        if node_fees < 0:
            raise GasEstimationError("Emulator returned negative fees")
        fees += node_fees
        if node is trace:
            root_fee = node_fees
        account = raw_address(tx["account"])
        if account != f"{Address(tx['account']['address']).wc}:{decoded.account_addr_hex}":
            raise GasEstimationError("Trace account does not match the raw transaction")
        for msg in messages:
            if account == pool and msg.is_external_out:
                body = msg.body.begin_parse()
                if body.remaining_bits >= 32 and body.load_uint(32) == 0x9C610DE3:
                    asset_in, asset_out = event_asset(body), event_asset(body)
                    amount_in, amount_out = body.load_coins(), body.load_coins()
                    sender = raw_address(body.load_ref().begin_parse().load_address())
                    swapped |= (asset_in == master and asset_out is None
                                and sender == owner and amount_in == amount and amount_out >= minimum)
            if (account == native_vault and msg.is_internal
                    and raw_address(msg.info.dest) == owner
                    and msg.info.value_coins >= minimum and msg.info.bounced is False):
                paid = True
        stack.extend(children)
    if not swapped or not paid:
        return None
    if root_fee <= 0 or fees <= 0:
        raise GasEstimationError("Emulator returned no measurable fees")
    return root_fee, fees


class TonAPIEmulator:
    def __init__(self):
        self.last_request = 0.0

    async def emulate(self, session, message):
        pause = config.GAS_REQUEST_INTERVAL - (time.monotonic() - self.last_request)
        if pause > 0:
            await asyncio.sleep(pause)
        self.last_request = time.monotonic()
        headers = {}
        if config.TONAPI_API_KEY:
            headers["Authorization"] = f"Bearer {config.TONAPI_API_KEY}"
        # This endpoint emulates only. The message has an invalid zero signature.
        url = config.TONAPI_BASE_URL.rstrip("/") + "/traces/emulate"
        async with session.post(
            url, params={"ignore_signature_check": "true"}, headers=headers,
            json={"boc": message.to_boc().hex()},
            timeout=aiohttp.ClientTimeout(total=config.TONAPI_TIMEOUT),
        ) as response:
            if response.status != 200:
                raise GasEstimationError(f"TonAPI emulation HTTP {response.status}; no transaction sent")
            return await response.json()


async def estimate_jetton_sale(wallet, balance_nano, jetton_wallet, amount, vault,
                               payload, pool, master, minimum, native_vault, emulator=None):
    if not 0 <= config.GAS_MARGIN_BPS <= 10000 or not 1 <= config.GAS_SEARCH_STEPS <= 8:
        raise GasEstimationError("Invalid gas margin/search configuration")
    if not 10 <= config.GAS_ESTIMATE_TTL <= config.SWAP_DEADLINE_SECONDS:
        raise GasEstimationError("Gas estimate TTL must fit within the swap deadline")
    if not isinstance(wallet, WalletV5R1):
        raise GasEstimationError("Gas estimation requires a WalletV5R1 wallet")
    cap_value = Decimal(config.GAS_MAX_BUDGET_TON) * 1_000_000_000
    if not cap_value.is_finite() or cap_value <= 0 or cap_value != cap_value.to_integral_value():
        raise GasEstimationError("Invalid GAS_MAX_BUDGET_TON")
    ceiling = min(int(cap_value), balance_nano * 9 // 10)
    if ceiling < 2:
        raise GasEstimationError("Not enough TON for gas discovery")
    seqno = await wallet.get_seqno()
    expires = int(time.time()) + config.GAS_ESTIMATE_TTL
    emulator = emulator or TonAPIEmulator()
    async with aiohttp.ClientSession() as session:
        async def probe(attached, forward):
            if time.time() >= expires:
                raise GasEstimationError("Gas estimation expired; retry with a fresh quote")
            body = jetton_transfer_body(wallet.address, amount, vault, forward, payload)
            message = unsigned_w5_message(wallet.address, wallet.wallet_id, seqno, expires,
                                          jetton_wallet, attached, body)
            trace = await emulator.emulate(session, message)
            return inspect_trace(trace, wallet.address, pool, master, amount, minimum, native_vault)

        # Initial candidates discover a working funding envelope within balance/cap.
        # They are never used as a fallback if emulation fails.
        forward = 0
        for numerator in (1, 2, 3):
            candidate = ceiling * numerator // 4
            if await probe(ceiling, candidate):
                forward = candidate
                break
        if not forward:
            raise GasEstimationError("No successful swap emulation within the gas budget")
        low, high = 0, forward
        for _ in range(config.GAS_SEARCH_STEPS):
            mid = (low + high) // 2
            if await probe(ceiling, mid):
                high = mid
            else:
                low = mid
        forward = padded(high)
        if forward >= ceiling or not await probe(ceiling, forward):
            raise GasEstimationError("No successful emulation with gas margin")
        low, high = forward, ceiling
        for _ in range(config.GAS_SEARCH_STEPS):
            mid = (low + high) // 2
            if await probe(mid, forward):
                high = mid
            else:
                low = mid
        attached = forward + padded(high - forward)
        if attached > ceiling:
            raise GasEstimationError("Gas margin exceeds budget; raise GAS_MAX_BUDGET_TON")
        result = await probe(attached, forward)
        if result is None:
            raise GasEstimationError("Final funded swap did not pass emulation")
        root_fee, trace_fee = result
        root_fee = padded(root_fee)
        if attached + root_fee > balance_nano:
            raise GasEstimationError("Insufficient balance for estimated funding and wallet fees")
        body = jetton_transfer_body(wallet.address, amount, vault, forward, payload)
        return GasEstimate(attached, forward, root_fee, trace_fee, seqno, expires,
                           raw_address(jetton_wallet), body.hash.hex())
