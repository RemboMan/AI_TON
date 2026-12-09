"""One manually initiated STON sale using the bot's DeDust implementation."""
import argparse
import asyncio
from decimal import Decimal

import config
from dex_handler import DEXHandler
from wallet import TonWallet


async def sell_once(amount, execute, preview=False, address=None):
    wallet = TonWallet()
    dex = DEXHandler(wallet)
    dex.validate_trade("TON/STON", amount, "sell")
    if not execute and not preview:
        print(f"Validated sale amount: {amount} STON. No transaction sent.")
        print("Use --preview to estimate gas, or --execute to submit one real sale.")
        return

    try:
        if preview:
            if not address:
                raise ValueError("Set WALLET_ADDRESS or supply --address for unsigned preview")
            await wallet.connect_readonly(address)
            await dex.prepare_sell("TON/STON", amount)
            print("PREVIEW ONLY: no transaction signed or sent.")
            return
        config.ENABLE_REAL_TRADING = True
        await wallet.connect()
        print("BEFORE:", await wallet.get_all_balances(), flush=True)
        submitted = await dex.sell_token_dedust("TON/STON", amount)
        if not submitted:
            raise RuntimeError("Sale was not submitted successfully; inspect diagnostics.")
        print("SUBMITTED: swap outcome is not confirmed. Waiting 45 seconds...", flush=True)
        await asyncio.sleep(45)
        print("AFTER:", await wallet.get_all_balances(), flush=True)
        print("Verify the transaction trace to confirm completion and fees.")
    finally:
        await wallet.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--amount", type=Decimal, default=Decimal("0.1"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true", help="Submit one real STON sale")
    mode.add_argument("--preview", action="store_true", help="Emulate sale and estimate gas without keys")
    parser.add_argument("--address", default=config.WALLET_ADDRESS, help="Public wallet address for preview")
    args = parser.parse_args()
    asyncio.run(sell_once(args.amount, args.execute, args.preview, args.address))


if __name__ == "__main__":
    main()
