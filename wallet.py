import asyncio
import time
from decimal import Decimal
from pytoniq import LiteBalancer, WalletV5R1
from pytoniq_core import Address
import config
from gas_estimator import estimate_jetton_sale, raw_address
from trade_confirmation import normalized_message_hash


class TonWallet:
    def __init__(self):
        self.mnemonic = config.WALLET_MNEMONIC.split()
        self.wallet = None
        self.client = None
        self.on_submission = None
        self.trade_context = {}
        self.last_submission = None

    async def connect(self):
        """Connect to TON network and initialize wallet"""
        # Try connecting with retries
        max_retries = 3
        for attempt in range(max_retries):
            try:
                self.client = LiteBalancer.from_mainnet_config(trust_level=2)
                await self.client.start_up()

                # Create wallet from mnemonic (WalletV5R1 for TonKeeper)
                self.wallet = await WalletV5R1.from_mnemonic(
                    self.client,
                    self.mnemonic,
                    network_global_id=-239,  # Mainnet
                )

                # Load wallet state from blockchain
                try:
                    account_state = await self.client.get_account_state(
                        self.wallet.address
                    )
                    balance = account_state.balance / 1e9

                    if account_state.state.type_ == "active":
                        print(f"[OK] Wallet connected: {self.wallet.address.to_str()}")
                    elif balance > 0:
                        print(
                            f"[!] Wallet has balance but not deployed: {self.wallet.address.to_str()}"
                        )
                        print(
                            f"    Balance: {balance:.4f} TON - Send a transaction to deploy it"
                        )
                    else:
                        print(
                            f"[!] Wallet not deployed: {self.wallet.address.to_str()}"
                        )
                        print("    Send some TON to this address to deploy it")
                except Exception as e:
                    print(f"[!] Could not verify wallet state: {e}")

                return  # Success

            except Exception as e:
                if attempt < max_retries - 1:
                    print(f"[!] Connection attempt {attempt + 1} failed, retrying...")
                    await asyncio.sleep(2)
                else:
                    print(f"[X] Failed to connect after {max_retries} attempts: {e}")
                    raise

    async def connect_readonly(self, address):
        """Load a public W5 wallet without deriving or using signing keys."""
        self.client = LiteBalancer.from_mainnet_config(trust_level=2)
        await self.client.start_up()
        self.wallet = await WalletV5R1.from_address(self.client, Address(address))

    async def get_balance(self):
        """Get current TON balance"""
        if not self.wallet:
            await self.connect()

        max_retries = 3
        for attempt in range(max_retries):
            try:
                # Get account state directly from blockchain
                account_state = await self.client.get_account_state(self.wallet.address)
                balance = account_state.balance
                return balance / 1e9  # Convert from nanotons
            except Exception as e:
                if attempt < max_retries - 1:
                    await asyncio.sleep(1)
                else:
                    print(f"[!] Error getting balance: {e}")
                    return 0.0

    async def get_jetton_balance(
        self, jetton_master: str, token_name: str = None
    ) -> float:
        """Get balance of a specific jetton"""
        try:
            from pytoniq_core import begin_cell

            # Get jetton wallet address for this user
            payload = begin_cell().store_address(self.wallet.address).end_cell()

            result = await self.client.run_get_method(
                address=jetton_master,
                method="get_wallet_address",
                stack=[payload.begin_parse()],
            )

            jetton_wallet_address = result[0].load_address()

            # Get balance from jetton wallet
            balance_result = await self.client.run_get_method(
                address=jetton_wallet_address.to_str(),
                method="get_wallet_data",
                stack=[],
            )

            # get_wallet_data returns: balance, owner, jetton_master, jetton_wallet_code
            balance = balance_result[0]

            # Adjust for token decimals
            if token_name == "USDT":
                return int(balance) / 1e6  # USDT has 6 decimals
            elif token_name == "GOMINING":
                return int(balance) / 1e18  # GOMINING has 18 decimals
            else:
                return int(balance) / 1e9  # Most tokens have 9 decimals

        except Exception:
            # Token not found or no balance
            return 0.0

    async def get_all_balances(self):
        """Get TON and all jetton balances"""
        balances = {}

        # Get TON balance
        ton_balance = await self.get_balance()
        balances["TON"] = ton_balance

        # Get jetton balances
        for token_name, token_address in config.TOKENS.items():
            if token_name != "TON":
                try:
                    balance = await self.get_jetton_balance(token_address, token_name)
                    if balance > 0:
                        balances[token_name] = balance
                except:
                    pass

        return balances

    async def get_jetton_balance_raw(self, master):
        from pytoniq_core import begin_cell
        result = await self.client.run_get_method(
            address=master, method="get_wallet_address",
            stack=[begin_cell().store_address(self.wallet.address).end_cell().begin_parse()])
        address = result[0].load_address()
        state = await self.client.get_account_state(address)
        if state.state.type_ == "uninit":
            return 0
        if state.state.type_ != "active":
            raise ValueError("Jetton balance unavailable: account is not active")
        data = await self.client.run_get_method(address=address, method="get_wallet_data", stack=[])
        if data[1].load_address() != self.wallet.address or data[2].load_address() != Address(master):
            raise ValueError("Jetton balance owner/master mismatch")
        return int(data[0])

    async def deploy_wallet(self):
        """Deploy wallet contract if not deployed"""
        if not self.wallet:
            await self.connect()

        account_state = await self.client.get_account_state(self.wallet.address)

        if account_state.state.type_ == "active":
            print("[OK] Wallet already deployed")
            return True

        balance = account_state.balance / 1e9
        if balance < 0.05:
            raise Exception(
                f"Insufficient balance to deploy: {balance:.4f} TON (need at least 0.05 TON)"
            )

        print("[!] Deploying WalletV5R1 contract...")

        try:
            # Use deploy_via_external for V5 wallets
            await self.wallet.deploy_via_external()
            print("[OK] Deployment transaction sent!")

            # Wait for deployment to complete
            print("    Waiting for confirmation...")
            await asyncio.sleep(5)

            # Verify deployment
            account_state = await self.client.get_account_state(self.wallet.address)
            if account_state.state.type_ == "active":
                print("[OK] Wallet deployed successfully!")
                return True
            else:
                print("[!] Wallet deployment pending, waiting longer...")
                await asyncio.sleep(5)
                account_state = await self.client.get_account_state(self.wallet.address)
                if account_state.state.type_ == "active":
                    print("[OK] Wallet deployed successfully!")
                    return True
                else:
                    raise Exception("Wallet deployment timed out")

        except Exception as e:
            raise Exception(f"Failed to deploy wallet: {e}")

    async def estimate_sale_gas(self, jetton_wallet, amount, vault, payload,
                                pool, master, minimum, native_vault):
        state = await self.client.get_account_state(self.wallet.address)
        if state.state.type_ != "active":
            raise ValueError("Gas estimation requires an active wallet")
        return await estimate_jetton_sale(
            self.wallet, int(state.balance), jetton_wallet, amount, vault, payload,
            pool, master, minimum, native_vault)

    async def send_transaction(self, destination: str, amount: float, payload=None, gas_estimate=None):
        """Send TON transaction"""
        if not self.wallet:
            await self.connect()

        # Check if wallet is deployed, deploy if needed
        account_state = await self.client.get_account_state(self.wallet.address)
        if account_state.state.type_ != "active":
            if gas_estimate is not None:
                raise ValueError("Wallet state changed since gas estimation")
            print("[!] Wallet not deployed, deploying first...")
            await self.deploy_wallet()
            # Refresh account state after deployment
            account_state = await self.client.get_account_state(self.wallet.address)

        raw_amount = Decimal(str(amount)) * 1_000_000_000
        if not raw_amount.is_finite() or raw_amount <= 0 or raw_amount != raw_amount.to_integral_value():
            raise ValueError("Transaction amount must be positive and representable in nanotons")
        amount_nano = int(raw_amount)
        dest_address = Address(destination)

        reserve_nano = gas_estimate.wallet_fee_nano if gas_estimate is not None else 50_000_000
        required_nano = amount_nano + reserve_nano
        if int(account_state.balance) < required_nano:
            raise ValueError(
                f"Insufficient balance: {account_state.balance / 1e9:.9f} TON "
                f"(need {required_nano / 1e9:.9f} TON)")
        if gas_estimate is not None:
            if (time.time() >= gas_estimate.expires_at or amount_nano != gas_estimate.attached_nano
                    or raw_address(destination) != gas_estimate.destination
                    or payload is None or payload.hash.hex() != gas_estimate.body_hash):
                raise ValueError("Gas estimate expired or does not match the transaction")
            if await self.wallet.get_seqno() != gas_estimate.seqno:
                raise ValueError("Wallet seqno changed; repeat gas estimation")
            if time.time() >= gas_estimate.expires_at:
                raise ValueError("Gas estimate expired while checking wallet seqno")
            message = self.wallet.create_wallet_internal_message(
                destination=dest_address, value=amount_nano, body=payload)
            signed = self.wallet.raw_create_transfer_msg(
                private_key=self.wallet.private_key, seqno=gas_estimate.seqno,
                wallet_id=self.wallet.wallet_id, messages=[message], valid_until=gas_estimate.expires_at)
            expires = gas_estimate.expires_at
        else:
            seqno = await self.wallet.get_seqno()
            expires = int(time.time()) + 60
            message = self.wallet.create_wallet_internal_message(
                destination=dest_address, value=amount_nano, body=payload)
            signed = self.wallet.raw_create_transfer_msg(
                private_key=self.wallet.private_key, seqno=seqno,
                wallet_id=self.wallet.wallet_id, messages=[message], valid_until=expires)
        receipt = dict(self.trade_context, owner=self.wallet.address.to_str(),
                       message_hash=normalized_message_hash(self.wallet.address, signed),
                       expires_at=expires)
        if self.on_submission is not None and receipt.get('token_master'):
            receipt['token_balance_before_raw'] = await self.get_jetton_balance_raw(receipt['token_master'])
        if time.time() >= expires:
            raise ValueError("Transaction expired before broadcast")
        self.last_submission = receipt
        # Journal the identifier before broadcast so a timeout cannot cause a blind retry.
        if self.on_submission is not None:
            self.on_submission(receipt)
        await self.wallet.send_external(body=signed)
        print(f"[OK] Submitted {amount} TON to {destination}; message={receipt['message_hash']}")
        return receipt

    async def close(self):
        """Close connection"""
        if self.client:
            await self.client.close_all()
