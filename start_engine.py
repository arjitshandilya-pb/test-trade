#!/usr/bin/env python3
"""
start_engine.py
===============
Master launcher: runs backtest first, shows results, then starts the live
paper-trading stack.

Usage:
    python3 start_engine.py                        # backtest NIFTY 2m then start
    python3 start_engine.py --skip-backtest        # jump straight to live
    python3 start_engine.py --symbol BANKNIFTY
"""
import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).parent
VENV_PYTHON = BASE / ".venv" / "bin" / "python"
PY_EXEC = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable


def run_backtest_phase(symbol: str, months: int, capital: float) -> bool:
    print("\n" + "═" * 65)
    print("  PHASE 1 — BACKTEST")
    print("═" * 65)
    print(f"  Running {months}-month backtest on {symbol} before going live…")
    print("  This validates that the strategy has positive expectancy.")
    print("═" * 65 + "\n")

    ret = subprocess.call(
        [PY_EXEC, str(BASE / "run_backtest.py"),
         "--symbol", symbol,
         "--months", str(months),
         "--capital", str(capital)],
        cwd=str(BASE),
    )

    if ret != 0:
        print("\n⚠️  Backtest exited with errors. Check output above.")
        answer = input("Continue to live trading anyway? [y/N] ").strip().lower()
        if answer != "y":
            print("❌ Aborting. Fix backtest issues first.")
            return False

    print("\n✅ Backtest complete. Review the results above.")
    input("\nPress ENTER to start the live paper-trading engine…")
    return True


def start_live_stack():
    print("\n" + "═" * 65)
    print("  PHASE 2 — LIVE PAPER-TRADING ENGINE")
    print("═" * 65)

    stack_script = BASE / "start_market_stack.py"
    if stack_script.exists():
        print(f"  Launching: {stack_script} (Python: {PY_EXEC})")
        subprocess.call([PY_EXEC, str(stack_script)], cwd=str(BASE))
    else:
        print("  ⚠️  start_market_stack.py not found.")
        print("  You can manually start:")
        print(f"    cd {BASE}")
        print("    python3 paper_broker_mcp.py &")
        print("    streamlit run dashboard.py")


def start_dashboard_only():
    print("\n🚀 Launching Streamlit dashboard…")
    subprocess.call(
        [sys.executable, "-m", "streamlit", "run", str(BASE / "dashboard.py"),
         "--server.headless", "false"],
        cwd=str(BASE),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NSE Options Bot — Backtest then Go Live")
    parser.add_argument("--symbol",         default="NIFTY", choices=["NIFTY", "BANKNIFTY"])
    parser.add_argument("--months",         default=2, type=int, help="Backtest months (1-2)")
    parser.add_argument("--capital",        default=30_000.0, type=float)
    parser.add_argument("--skip-backtest",  action="store_true", help="Skip backtest, go live immediately")
    parser.add_argument("--dashboard-only", action="store_true", help="Just open the main dashboard")
    parser.add_argument("--backtest-dashboard", action="store_true", help="Open backtest dashboard only")
    args = parser.parse_args()

    if args.dashboard_only:
        start_dashboard_only()
        sys.exit(0)

    if args.backtest_dashboard:
        subprocess.call(
            [sys.executable, "-m", "streamlit", "run", str(BASE / "backtest_dashboard.py")],
            cwd=str(BASE),
        )
        sys.exit(0)

    print("""
╔══════════════════════════════════════════════════════════════╗
║          NSE OPTIONS PAPER-TRADING BOT                      ║
║          SMC + Pattern Engine + Greeks Filter               ║
╚══════════════════════════════════════════════════════════════╝
    """)

    if not args.skip_backtest:
        ok = run_backtest_phase(args.symbol, min(args.months, 2), args.capital)
        if not ok:
            sys.exit(1)

    start_live_stack()
