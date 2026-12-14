"""
run_backtest.py
===============
One-command launcher for the NSE Options backtester.

Data sources (tried in order):
  1. Live yfinance   — real 5m OHLCV, up to 60 days
  2. Local parquet   — cached data from previous pattern_engine runs
  3. Synthetic       — GBM-based generator calibrated to NIFTY / BANKNIFTY stats

Usage:
    python3 run_backtest.py                            # NIFTY, 2 months, auto data
    python3 run_backtest.py --symbol BANKNIFTY         # BankNifty, 2 months
    python3 run_backtest.py --months 1                 # 1 month only
    python3 run_backtest.py --synthetic                # force synthetic data
    python3 run_backtest.py --symbol NIFTY --months 2 --capital 50000
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from backtest_engine import run_backtest

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run NSE Options Strategy Backtest")
    parser.add_argument("--symbol",    default="NIFTY", choices=["NIFTY", "BANKNIFTY"],
                        help="Index to backtest (default: NIFTY)")
    parser.add_argument("--months",    default=2, type=int,
                        help="Number of months of history (1 or 2, default: 2)")
    parser.add_argument("--capital",   default=None, type=float,
                        help="Starting virtual capital (default: from trading_config.json)")
    parser.add_argument("--synthetic", action="store_true",
                        help="Force synthetic data (skip yfinance)")
    parser.add_argument("--no-save",   action="store_true",
                        help="Skip saving JSON report to disk")
    args = parser.parse_args()

    cap = args.capital or 30_000.0
    run_backtest(
        symbol=args.symbol,
        months=min(args.months, 2),
        capital=cap,
        save=not args.no_save,
        force_synthetic=args.synthetic,
    )
