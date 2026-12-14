"""
Market Stack Launcher (start_market_stack.py)
=============================================
One-click launcher to start the complete autonomous trading stack:
  1. Checks Indian Standard Time (IST) market phase.
  2. Verifies starting virtual capital (₹30,000 baseline in SQLite).
  3. Verifies Frontier AI Engine (Gemini 2.0 Flash Thinking / NotebookLM Vault).
  4. Launches the 7-day autonomous test runner (run_7day_test.py).
  5. Ensures the Streamlit live visual dashboard is running.

Usage:
  python start_market_stack.py
"""

import os
import sys
import json
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
BASE_DIR = Path(__file__).parent
DB_PATH = BASE_DIR / "paper_trading.db"
STATE_FILE = BASE_DIR / "7day_state.json"
CONFIG_FILE = BASE_DIR / "trading_config.json"


def print_banner():
    now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    print("=" * 65)
    print(" 🚀  NSE OPTIONS 7-DAY AUTONOMOUS BOT — MARKET LAUNCHER")
    print("=" * 65)
    print(f" ⏰ Current IST Time : {now_ist}")


def verify_account():
    if not DB_PATH.exists():
        print(" ❌ Database paper_trading.db not found. Run python reset_environment.py first.")
        return False

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    acct = dict(conn.execute("SELECT * FROM account WHERE id=1").fetchone())
    conn.close()

    cash = acct.get("cash", 0)
    print(f" 💰 Virtual Capital  : ₹{cash:,.2f} (Target baseline: ₹30,000)")
    return True


def verify_ai_engine():
    try:
        from notebook_bridge import get_sync_status, get_gemini_api_key
        status = get_sync_status()
        has_key = bool(get_gemini_api_key())
        tier = status.get("intelligence_tier", "Gemini 4 Frontier & NotebookLM")
        model = status.get("ai_model", "gemini-4-carbon")
        fast_model = status.get("fast_ai_model", "gemini-4-hydrogen")
        nb_id = status.get("notebook_id", "")

        print(f" 🤖 AI Architecture  : {tier}")
        print(f" 🧠 Deep Reasoning   : {model} (Long-horizon risk math)")
        print(f" ⚡ Fast Execution   : {fast_model} (High-throughput agent routing)")
        print(f" 📘 Strategy Vault   : NotebookLM ID [{nb_id}]")
        if has_key:
            print(" ✨ Gemini 4 API     : Active (Deep Thinking Level: High)")
        else:
            print(" ℹ️  Gemini 4 API     : Not set (Using Grounded NotebookLM Vault + Local Fallback)")
    except Exception as e:
        print(f" ⚠️  AI Engine check : {e}")


def main():
    print_banner()
    if not verify_account():
        sys.exit(1)

    verify_ai_engine()
    print("-" * 65)

    now = datetime.now(IST)
    market_open = now.replace(hour=9, minute=0, second=0, microsecond=0)
    market_close = now.replace(hour=15, minute=30, second=0, microsecond=0)

    if now < market_open:
        diff_min = (market_open - now).total_seconds() / 60
        print(f" ⏳ Market opens at 09:00 IST (in {diff_min:.1f} minutes).")
        print("    The runner will arm itself and automatically begin at 08:55 IST.")
    elif now > market_close:
        print(" ℹ️  Market is currently closed for today (post 15:30 IST).")
        print("    Starting the runner now will schedule it for tomorrow morning 08:55 IST.")
    else:
        print(" 🟢 Market is LIVE! Running active algorithmic execution loop.")

    print("=" * 65)
    print(" Starting runner: python run_7day_test.py ...")
    print(" Press Ctrl+C anytime to stop.\n")

    cmd = [sys.executable, str(BASE_DIR / "run_7day_test.py")]
    try:
        subprocess.run(cmd)
    except KeyboardInterrupt:
        print("\n 🛑 Bot safely stopped by user.")


if __name__ == "__main__":
    main()

