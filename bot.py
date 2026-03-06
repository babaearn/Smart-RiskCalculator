"""
Root entrypoint wrapper.

Runs the maintained bot implementation in ./bybit_risk_bot/bot.py so users can
start the app from repository root with:
    python bot.py
"""

import sys
from pathlib import Path


def main() -> None:
    app_dir = Path(__file__).resolve().parent / "bybit_risk_bot"
    sys.path.insert(0, str(app_dir))

    from bot import main as app_main

    app_main()


if __name__ == "__main__":
    main()
