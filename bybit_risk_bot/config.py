import os
from dotenv import load_dotenv

load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
BYBIT_API_KEY = os.getenv("BYBIT_API_KEY")
BYBIT_API_SECRET = os.getenv("BYBIT_API_SECRET")
BYBIT_TESTNET = os.getenv("BYBIT_TESTNET", "true").lower() == "true"
ALLOWED_USER_ID = int(os.getenv("ALLOWED_USER_ID", "0"))
MINIAPP_URL = os.getenv("MINIAPP_URL", "").strip()

STORAGE_FILE = "storage.json"

DEFAULT_SETTINGS = {
    "account_size": 1000.0,
    "account_mode": "account",  # account or margin
    "risk_pct": 1.0,
    "risk_usd": 10.0,
    "risk_mode": "pct",  # pct or usd
    "mode": "futures",  # spot or futures
    "max_leverage": 25,
}
