"""DeDust v2 swaps. Contract layouts: https://hub.dedust.io/contracts/v2/reference/core/common/"""
from decimal import Decimal
import time
from typing import Dict

from pytoniq_core import Address, begin_cell, Cell
import config
from gas_estimator import jetton_transfer_body

NATIVE_SWAP = 0xEA06185D
JETTON_SWAP = 0xE3A0D482


def asset_cell(token_address=None):
    builder = begin_cell()
    if token_address is None:
        return builder.store_uint(0, 4).end_cell()
    address = Address(token_address)
    return (builder.store_uint(1, 4).store_int(address.wc, 8)
            .store_bytes(address.hash_part).end_cell())


def units(amount, decimals):
    value = Decimal(str(amount)) * (10 ** decimals)
    if not value.is_finite() or value <= 0 or value != value.to_integral_value():
        raise ValueError("Amount must be positive, finite, and representable in token units")
    return int(value)


def swap_params(recipient):
    return (begin_cell().store_uint(int(time.time()) + config.SWAP_DEADLINE_SECONDS, 32)
            .store_address(recipient).store_address(None)
            .store_bit(0).store_bit(0).end_cell())


def swap_payload(pool, recipient, minimum, native_amount=None):
    builder = begin_cell()
    if native_amount is None:
        # Jetton amount/query_id belong to the outer TEP-74 transfer only.
        builder.store_uint(JETTON_SWAP, 32)
    else:
        builder.store_uint(NATIVE_SWAP, 32).store_uint(0, 64).store_coins(native_amount)
    return (builder.store_address(Address(pool)).store_bit(0).store_coins(minimum)
            .store_bit(0).store_ref(swap_params(recipient)).end_cell())


class DEXHandler:
    rejection_messages = {
        "Insufficient jetton balance": "Недостаточно токенов для продажи",
        "Amount outside configured trading limits": "Сумма за пределами торговых лимитов",
        "Unsupported jetton": "Токен не поддерживается",
        "Pair must be TON/<jetton>": "Неверная торговая пара",
        "Pool quote has no positive minimum output": "Котировка не дала положительный минимальный выход",
        "Jetton wallet owner/master mismatch": "Адрес jetton-кошелька не прошёл проверку",
    }

    def __init__(self, wallet):
        self.wallet = wallet
        self.last_rejection = None

    async def get_jetton_wallet_address(self, jetton_master, owner_address):
        result = await self.wallet.client.run_get_method(
            address=jetton_master, method="get_wallet_address",
            stack=[begin_cell().store_address(Address(owner_address)).end_cell().begin_parse()],
        )
        return result[0].load_address().to_str()

    async def require_active(self, address):
        state = await self.wallet.client.get_account_state(Address(address))
        if state.state.type_ != "active":
            raise ValueError("Swap contract is not active")

    async def get_dedust_vault(self, token_address=None):
        result = await self.wallet.client.run_get_method(
            address=config.DEDUST_FACTORY, method="get_vault_address",
            stack=[asset_cell(token_address).begin_parse()],
        )
        address = result[0].load_address().to_str()
        await self.require_active(address)
        return address

    async def get_dedust_jetton_vault(self, token_address):
        return await self.get_dedust_vault(token_address)

    async def get_dedust_pool_address(self, token_address):
        result = await self.wallet.client.run_get_method(
            address=config.DEDUST_FACTORY, method="get_pool_address",
            stack=[0, asset_cell().begin_parse(), asset_cell(token_address).begin_parse()],
        )
        address = result[0].load_address().to_str()
        await self.require_active(address)
        return address

    async def minimum_output(self, pool, input_token, output_token, amount):
        if not 0 <= config.SLIPPAGE_BPS < 10000:
            raise ValueError("SLIPPAGE_BPS must be between 0 and 9999")
        result = await self.wallet.client.run_get_method(
            address=pool, method="estimate_swap_out",
            stack=[asset_cell(input_token).begin_parse(), amount],
        )
        # The pool supplies its own fee calculation and asset ordering.
        output_asset = result[0]
        expected = asset_cell(output_token).begin_parse()
        if output_asset.to_cell().hash != expected.to_cell().hash:
            raise ValueError("Pool quote returned an unexpected output asset")
        minimum = int(result[1]) * (10000 - config.SLIPPAGE_BPS) // 10000
        if minimum <= 0:
            raise ValueError("Pool quote has no positive minimum output")
        return minimum

    async def send_jetton_transfer(self, jetton_wallet, amount, destination,
                                   forward_amount, forward_payload: Cell, gas_estimate):
        payload = jetton_transfer_body(self.wallet.wallet.address, amount, destination,
                                      forward_amount, forward_payload)
        await self.wallet.send_transaction(
            destination=jetton_wallet, amount=Decimal(gas_estimate.attached_nano) / 1_000_000_000,
            payload=payload, gas_estimate=gas_estimate)
        return True

    def validate_trade(self, pair, amount, trade_type):
        if trade_type not in ("buy", "sell"):
            raise ValueError("Trade type must be buy or sell")
        parts = pair.split("/")
        if len(parts) != 2 or parts[0] != "TON" or parts[1] == "TON":
            raise ValueError("Pair must be TON/<jetton>")
        token = parts[1]
        if token not in config.TOKENS or token not in config.TOKEN_DECIMALS:
            raise ValueError("Unsupported jetton")
        Address(config.TOKENS[token])
        decimals = 9 if trade_type == "buy" else config.TOKEN_DECIMALS[token]
        raw = units(amount, decimals)
        if not Decimal(str(config.MIN_TRADE_AMOUNT)) <= Decimal(str(amount)) <= Decimal(str(config.MAX_TRADE_AMOUNT)):
            raise ValueError("Amount outside configured trading limits")
        return token, raw

    async def execute_trade_dedust(self, token_pair, amount):
        stage = "Пара или сумма покупки не прошла проверку"
        try:
            token, raw = self.validate_trade(token_pair, amount, "buy")
            if not config.ENABLE_REAL_TRADING:
                print("[SIMULATION] Buy validated; no transaction sent")
                return True
            stage = "Не удалось получить котировку или проверить контракты DeDust"
            master = config.TOKENS[token]
            pool = await self.get_dedust_pool_address(master)
            vault = await self.get_dedust_vault()
            minimum = await self.minimum_output(pool, None, master, raw)
            payload = swap_payload(pool, self.wallet.wallet.address, minimum, raw)
            self.wallet.trade_context = {
                'pool_address': pool, 'token_master': master, 'native_vault': vault,
                'input_raw': raw, 'minimum_output_raw': minimum,
                'jetton_wallet': await self.get_jetton_wallet_address(master, self.wallet.wallet.address.to_str()),
            }
            stage = "Кошелёк отклонил отправку или сеть не ответила"
            await self.wallet.send_transaction(
                destination=vault, amount=float(Decimal(str(amount)) + Decimal(config.BUY_GAS)),
                payload=payload)
            print("[OK] Buy submitted; on-chain swap not confirmed")
            return True
        except Exception as exc:
            self.last_rejection = self.rejection_messages.get(str(exc), stage)
            print(f"[X] DeDust buy not completed: {exc}")
            return False

    async def sell_token_dedust(self, token_pair, token_amount):
        stage = "Пара или сумма продажи не прошла проверку"
        try:
            if not config.ENABLE_REAL_TRADING:
                self.validate_trade(token_pair, token_amount, "sell")
                print("[SIMULATION] Sell validated; no transaction sent")
                return True
            self.validate_trade(token_pair, token_amount, "sell")
            stage = "Не прошла проверка jetton-баланса, котировки или газа продажи"
            jetton_wallet, raw, vault, payload, estimate = await self.prepare_sell(token_pair, token_amount)
            stage = "Кошелёк отклонил отправку или сеть не ответила"
            await self.send_jetton_transfer(
                jetton_wallet, raw, vault, estimate.forward_nano, payload, estimate)
            print("[OK] Sell submitted; on-chain swap not confirmed")
            return True
        except Exception as exc:
            self.last_rejection = self.rejection_messages.get(str(exc), stage)
            print(f"[X] DeDust sell not completed: {exc}")
            return False

    async def prepare_sell(self, token_pair, token_amount):
        """Quote and emulate a sale without signing or broadcasting it."""
        token, raw = self.validate_trade(token_pair, token_amount, "sell")
        master = config.TOKENS[token]
        pool = await self.get_dedust_pool_address(master)
        vault = await self.get_dedust_jetton_vault(master)
        jetton_wallet = await self.get_jetton_wallet_address(
            master, self.wallet.wallet.address.to_str())
        data = await self.wallet.client.run_get_method(
            address=jetton_wallet, method="get_wallet_data", stack=[])
        owner, returned_master = data[1].load_address(), data[2].load_address()
        if owner != self.wallet.wallet.address or returned_master != Address(master):
            raise ValueError("Jetton wallet owner/master mismatch")
        if int(data[0]) < raw:
            raise ValueError("Insufficient jetton balance")
        minimum = await self.minimum_output(pool, master, None, raw)
        payload = swap_payload(pool, self.wallet.wallet.address, minimum)
        native_vault = await self.get_dedust_vault()
        self.wallet.trade_context = {
            'pool_address': pool, 'token_master': master, 'native_vault': native_vault,
            'jetton_wallet': jetton_wallet, 'input_raw': raw, 'minimum_output_raw': minimum,
        }
        estimate = await self.wallet.estimate_sale_gas(
            jetton_wallet, raw, vault, payload, pool, master, minimum, native_vault)
        print(f"[GAS] Attach: {estimate.attached_nano / 1e9:.9f} TON; "
              f"forward: {estimate.forward_nano / 1e9:.9f} TON; "
              f"wallet fee reserve: {estimate.wallet_fee_nano / 1e9:.9f} TON; "
              f"trace fee estimate: {estimate.trace_fee_nano / 1e9:.9f} TON")
        return jetton_wallet, raw, vault, payload, estimate

    async def execute_trade(self, decision: Dict):
        self.last_rejection = None
        if decision.get("action") != "trade" or decision.get("dex") != "dedust":
            self.last_rejection = "Неподдерживаемое действие или DEX"
            print("[X] Invalid trade action or DEX")
            return False
        kind = decision.get("type")
        if kind == "buy":
            return await self.execute_trade_dedust(decision.get("token_pair", ""), decision.get("amount", 0))
        if kind == "sell":
            return await self.sell_token_dedust(decision.get("token_pair", ""), decision.get("amount", 0))
        print("[X] Invalid trade type")
        self.last_rejection = "Неподдерживаемый тип сделки"
        return False
