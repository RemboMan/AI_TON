import os
from dotenv import load_dotenv

load_dotenv()

# Wallet settings
WALLET_MNEMONIC = os.getenv("WALLET_MNEMONIC", "")
WALLET_ADDRESS = os.getenv("WALLET_ADDRESS", "")

# AI settings
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_TIMEOUT = float(os.getenv("GEMINI_TIMEOUT", "30"))

# Trading settings
MIN_TRADE_AMOUNT = float(os.getenv("MIN_TRADE_AMOUNT", "0.1"))
MAX_TRADE_AMOUNT = float(os.getenv("MAX_TRADE_AMOUNT", "1.0"))
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "60"))
ENABLE_REAL_TRADING = os.getenv("ENABLE_REAL_TRADING", "false").lower() == "true"

# Only DeDust is supported (STON.fi removed from codebase)
FORCE_DEDUST = True
DEDUST_FACTORY = os.getenv("DEDUST_FACTORY", "EQBfBWT7X2BHg9tXAxzhz2aKiNTU1tpt5NsiK0uSDW_YAJ67")
SLIPPAGE_BPS = int(os.getenv("SLIPPAGE_BPS", "100"))
SWAP_DEADLINE_SECONDS = int(os.getenv("SWAP_DEADLINE_SECONDS", "300"))
BUY_GAS = "0.3"
SELL_GAS = "0.5"
FORWARD_GAS = 300_000_000
TOKEN_DECIMALS = {"USDT": 6, "STON": 9, "DUST": 9, "wsTON": 9, "GOMINING": 18}

# DEX endpoints
DEDUST_API = "https://api.dedust.io/v2"
STONFI_API = "https://api.ston.fi/v1"

# Known token addresses (TON mainnet)
# IMPORTANT: These must be JETTON MASTER addresses, not pool addresses!
TOKENS = {
    "TON": "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c",
    "USDT": "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs",  # Tether USD
    "STON": "EQA2kCVNwVsil2EM2mB0SkXytxCqQjS4mttjDpnXmwG9T6bO",  # STON token
    "DUST": "EQBlqsm144Dq6SjbPI4jjZvA1hqTIP3CvHovbIfW_t-SCALE",  # DUST token
    "wsTON": "EQB0SoxuGDx5qjVt0P_bPICFeWdFLBmVopHhjgfs0q-wsTON",  # Ton Whales liquid staking
    "GOMINING": "EQD0laik0FgHV8aNfRhebi8GDG2rpDyKGXem0MBfya_Ew1-8",  # GoMining token
}
