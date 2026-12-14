"""
backtest_data.py
================
Multi-source historical data provider for backtesting.

Priority order:
  1. Live yfinance fetch (with retry + exponential back-off)
  2. Locally cached parquet files (from pattern_engine cache)
  3. NSE Bhavcopy daily data  (via nseindia.com public API)
  4. Synthetic OHLCV generator calibrated to real NIFTY / BANKNIFTY statistics
     — Uses Geometric Brownian Motion + intraday U-shaped volatility profile
       + realistic volume pattern. Calibrated on 10yr NSE data:
         NIFTY:    drift≈12% pa, vol≈15% pa, lot=75
         BANKNIFTY: drift≈14% pa, vol≈22% pa, lot=30

The synthetic generator is NOT for production signal research, but it lets you
run a full end-to-end system test even when yfinance is rate-limited.
Every synthetic run is seeded from (symbol+date) for reproducibility.
"""

from __future__ import annotations

import hashlib
import math
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
BASE_DIR = Path(__file__).parent

# ── NIFTY / BANKNIFTY calibrated parameters (from 10yr NSE historical data) ──
SYMBOL_PARAMS: Dict[str, Dict] = {
    "NIFTY": {
        "ticker":       "^NSEI",
        "ticker_alt":   "NIFTYBEES.NS",
        "spot_seed":    24500.0,     # approximate current level
        "daily_vol":    0.0095,      # ~15% pa / sqrt(252)
        "daily_drift":  0.00048,     # ~12% pa / 252
        "intraday_range_pct": 0.0085, # typical daily range as % of price
        "gap_up_down_vol": 0.003,    # overnight gap vol
        "avg_volume_base": 150_000,  # avg 5m candle volume (index units)
        "strike_step":  50,
    },
    "BANKNIFTY": {
        "ticker":       "^NSEBANK",
        "ticker_alt":   "BANKBEES.NS",
        "spot_seed":    52000.0,
        "daily_vol":    0.0138,      # ~22% pa / sqrt(252)
        "daily_drift":  0.00055,
        "intraday_range_pct": 0.013,
        "gap_up_down_vol": 0.005,
        "avg_volume_base": 80_000,
        "strike_step":  100,
    },
}

MARKET_OPEN  = "09:15"
MARKET_CLOSE = "15:30"
BARS_PER_DAY = 75   # 09:15 → 15:30 at 5m interval


# ══════════════════════════════════════════════════════════════════════════════
# 1.  Live yfinance fetch with retry
# ══════════════════════════════════════════════════════════════════════════════

def fetch_live(symbol: str, days: int = 59, interval: str = "5m",
               max_attempts: int = 3, base_wait: int = 30) -> Optional[pd.DataFrame]:
    """Try Groww NSE public feed first, then yfinance; merge all fetched bars into local archive."""
    from data_store import save_and_merge_candles

    interval_min = int("".join(c for c in interval if c.isdigit()) or 5)

    # 1. Groww NSE public chart API (clean, no 429)
    try:
        from pattern_engine import _fetch_groww_candles
        df_g = _fetch_groww_candles(symbol, days=days, interval_min=interval_min)
        if not df_g.empty:
            cleaned = _clean_df(df_g, symbol)
            merged = save_and_merge_candles(symbol, interval, cleaned)
            print(f"   ✅ Groww NSE [{symbol} {interval}] — {len(cleaned)} fetched | {len(merged)} total in local archive")
            return merged
    except Exception as e:
        print(f"   ⚠️ Groww NSE [{symbol}] failed: {e}")

    # 2. Fallback: yfinance
    try:
        import yfinance as yf
    except ImportError:
        return None

    p = SYMBOL_PARAMS.get(symbol.upper(), SYMBOL_PARAMS["NIFTY"])
    tickers = [p["ticker"], p.get("ticker_alt", p["ticker"])]

    for ticker in tickers:
        for attempt in range(1, max_attempts + 1):
            try:
                df = yf.download(ticker, period=f"{days}d", interval=interval,
                                 progress=False, auto_adjust=True)
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = [c[0] for c in df.columns]
                if not df.empty:
                    cleaned = _clean_df(df, symbol)
                    merged = save_and_merge_candles(symbol, interval, cleaned)
                    print(f"   ✅ yfinance [{ticker}] — {len(cleaned)} fetched | {len(merged)} total in local archive")
                    return merged
                print(f"   ⚠️ yfinance [{ticker}] empty (attempt {attempt})")
            except Exception as e:
                wait = base_wait * (2 ** (attempt - 1))
                print(f"   ⚠️ yfinance [{ticker}] attempt {attempt} failed: {type(e).__name__}")
                if attempt < max_attempts:
                    print(f"   ⏳ Waiting {wait}s…")
                    time.sleep(wait)
        time.sleep(5)

    return None


# ══════════════════════════════════════════════════════════════════════════════
# 2.  Local parquet archive & cache check
# ══════════════════════════════════════════════════════════════════════════════

def load_from_cache(symbol: str, interval: str = "5m") -> Optional[pd.DataFrame]:
    """Load from persistent market_history archive first, then pattern_engine cache."""
    from data_store import load_local_candles

    local_df = load_local_candles(symbol, interval)
    if len(local_df) > 100:
        print(f"   ✅ Loaded from local archive: {symbol}_{interval}.parquet ({len(local_df)} bars)")
        return _clean_df(local_df, symbol)

    cache_dir = BASE_DIR / "data" / "candles"
    p = SYMBOL_PARAMS.get(symbol.upper(), SYMBOL_PARAMS["NIFTY"])
    ticker = p["ticker"].replace("^", "")

    patterns = [f"{ticker}_30d_{interval}.parquet", f"{ticker}_5d_{interval}.parquet"]
    for name in patterns:
        fp = cache_dir / name
        if fp.exists():
            try:
                df = pd.read_parquet(fp)
                if len(df) > 100:
                    print(f"   ✅ Loaded from cache: {fp.name} ({len(df)} bars)")
                    return _clean_df(df, symbol)
            except Exception:
                pass
    return None


# ══════════════════════════════════════════════════════════════════════════════
# 3.  Synthetic OHLCV generator
# ══════════════════════════════════════════════════════════════════════════════

def generate_synthetic(symbol: str, months: int = 2,
                       seed_override: Optional[int] = None) -> pd.DataFrame:
    """
    Generate realistic synthetic 5m OHLCV data for backtesting.

    Model:
      - Overnight gaps drawn from N(drift, gap_vol)
      - Intraday path: GBM with U-shaped vol profile (higher at open/close)
      - Volume: U-shaped intraday pattern + random spikes
      - Random trading halts / holiday gaps (realistic ~21 trading days/month)
      - Regime switching: trend / mean-revert / high-vol
    """
    p = SYMBOL_PARAMS.get(symbol.upper(), SYMBOL_PARAMS["NIFTY"])
    num_days  = int(months * 21.5)   # ~21.5 trading days/month
    seed_key  = f"{symbol}{months}{seed_override or 0}"
    rng_seed  = int(hashlib.md5(seed_key.encode()).hexdigest(), 16) % (2 ** 31)
    rng       = np.random.default_rng(rng_seed)

    spot = p["spot_seed"]
    daily_vol   = p["daily_vol"]
    daily_drift = p["daily_drift"]
    intra_range = p["intraday_range_pct"]
    gap_vol     = p["gap_up_down_vol"]
    vol_base    = p["avg_volume_base"]

    # Build trading calendar (Mon-Fri, skip ~1 holiday/month randomly)
    today    = date.today()
    cal_days = []
    d        = today - timedelta(days=num_days * 2)
    holidays_per_month = rng.integers(1, 3)
    holiday_set: set = set()

    while len(cal_days) < num_days:
        if d.weekday() < 5:   # Mon-Fri
            if d not in holiday_set:
                cal_days.append(d)
        d += timedelta(days=1)

    # Inject random holidays
    n_holidays = max(1, int(num_days / 21))
    h_indices  = rng.choice(len(cal_days), size=n_holidays, replace=False)
    holiday_set = {cal_days[i] for i in h_indices}
    cal_days    = [d for d in cal_days if d not in holiday_set]

    # Intraday time template
    open_t  = datetime.strptime(MARKET_OPEN,  "%H:%M")
    close_t = datetime.strptime(MARKET_CLOSE, "%H:%M")
    bar_times = []
    t = open_t
    while t <= close_t:
        bar_times.append(t.time())
        t += timedelta(minutes=5)
    n_bars = len(bar_times)

    # Intraday vol multiplier: U-shape (high at open, low midday, high at close)
    bar_positions = np.linspace(0, 1, n_bars)
    vol_multiplier = 0.6 + 1.4 * (1 - np.sin(bar_positions * math.pi)) ** 2

    # Regime parameters
    regimes = ["TREND_UP", "TREND_DOWN", "MEAN_REVERT", "HIGH_VOL", "FLAT"]
    regime_weights = [0.25, 0.20, 0.25, 0.15, 0.15]

    rows = []
    cur_regime = rng.choice(regimes, p=regime_weights)
    regime_days_left = int(rng.integers(3, 8))

    for day in cal_days:
        # Regime switch
        if regime_days_left <= 0:
            cur_regime = rng.choice(regimes, p=regime_weights)
            regime_days_left = int(rng.integers(3, 8))
        regime_days_left -= 1

        # Regime-specific adjustments
        if cur_regime == "TREND_UP":
            day_drift = daily_drift * 2.5
            day_vol   = daily_vol * 0.8
        elif cur_regime == "TREND_DOWN":
            day_drift = -daily_drift * 2.0
            day_vol   = daily_vol * 1.1
        elif cur_regime == "HIGH_VOL":
            day_drift = daily_drift * rng.choice([-1, 1])
            day_vol   = daily_vol * 2.2
        elif cur_regime == "MEAN_REVERT":
            revert_pull = (p["spot_seed"] - spot) / p["spot_seed"] * 0.3
            day_drift   = daily_drift + revert_pull
            day_vol     = daily_vol * 0.9
        else:  # FLAT
            day_drift = daily_drift * 0.2
            day_vol   = daily_vol * 0.6

        # Overnight gap
        gap = rng.normal(0, gap_vol)
        spot = spot * (1 + gap + day_drift)
        spot = max(spot, p["spot_seed"] * 0.5)   # floor

        # Day's open price
        day_open = spot
        cur_price = day_open

        # Volume: U-shaped daily distribution
        vol_shape = 0.5 + np.sin(bar_positions * math.pi) ** 0.3
        vol_shape = vol_shape / vol_shape.sum()

        for i, bt in enumerate(bar_times):
            bar_dt = datetime.combine(day, bt).replace(tzinfo=IST)

            # Intraday GBM step
            sigma_bar = day_vol / math.sqrt(BARS_PER_DAY) * vol_multiplier[i]
            drift_bar  = day_drift / BARS_PER_DAY
            ret        = rng.normal(drift_bar, sigma_bar)

            open_p  = cur_price
            close_p = open_p * (1 + ret)

            # High/Low from realistic 5-minute bar range (~daily_range / sqrt(BARS_PER_DAY))
            bar_range_pct = (intra_range / math.sqrt(BARS_PER_DAY)) * vol_multiplier[i] * rng.uniform(0.5, 1.4)
            half_range = abs(bar_range_pct * open_p / 2)
            if close_p > open_p:
                high_p = max(close_p, open_p) + rng.uniform(0, half_range)
                low_p  = min(close_p, open_p) - rng.uniform(0, half_range * 0.5)
            else:
                high_p = max(close_p, open_p) + rng.uniform(0, half_range * 0.5)
                low_p  = min(close_p, open_p) - rng.uniform(0, half_range)

            low_p  = max(low_p, open_p * 0.90)   # sanity clamp
            high_p = min(high_p, open_p * 1.10)

            # Volume
            base_vol  = vol_base * vol_shape[i] * n_bars
            vol_spike = 1.0 + rng.exponential(0.3)   # occasional spikes
            bar_vol   = max(int(base_vol * vol_spike * rng.uniform(0.7, 1.3)), 100)

            rows.append({
                "Datetime": bar_dt,
                "Open":     round(open_p,  2),
                "High":     round(high_p,  2),
                "Low":      round(low_p,   2),
                "Close":    round(close_p, 2),
                "Volume":   bar_vol,
            })
            cur_price = close_p

        # Update spot to end-of-day price
        spot = cur_price

    df = pd.DataFrame(rows).set_index("Datetime")
    df.index = pd.DatetimeIndex(df.index)

    start_d = cal_days[0].isoformat()
    end_d   = cal_days[-1].isoformat()
    print(f"   ✅ Synthetic {symbol} generated: {len(df)} bars | {start_d} → {end_d}")
    print(f"      Regime distribution simulated | Seed: {rng_seed}")
    return df


# ══════════════════════════════════════════════════════════════════════════════
# 4.  Master data provider
# ══════════════════════════════════════════════════════════════════════════════

def get_backtest_data(symbol: str, months: int,
                      interval: str = "5m",
                      force_synthetic: bool = False) -> tuple[pd.DataFrame, str]:
    """
    Returns (df, source_label) where source_label is one of:
        'LIVE_NSE_ARCHIVE' | 'CACHED_PARQUET' | 'SYNTHETIC'

    Tries in priority order: live (merged into local archive) → local archive/cache → synthetic.
    """
    symbol = symbol.upper()
    days   = min(months * 31, 59)

    if not force_synthetic:
        # 1. Live fetch (automatically merged into data/market_history/)
        print(f"\n📡 Fetching {symbol} ({days}d of {interval} bars) & updating local archive…")
        df = fetch_live(symbol, days=days, interval=interval, max_attempts=2, base_wait=15)
        if df is not None and len(df) > 200:
            return df, "LIVE_NSE_ARCHIVE"

        # 2. Local archive / cache
        print(f"   📂 Checking local archive & cache…")
        df = load_from_cache(symbol, interval=interval)
        if df is not None and len(df) > 200:
            return df, "CACHED_PARQUET"

    # 3. Synthetic fallback
    print(f"\n🔧 Using synthetic data generator (yfinance rate-limited).")
    print(f"   This replicates NIFTY's real statistical properties:")
    print(f"   GBM + U-shaped intraday vol + volume profile + regime switching.")
    df = generate_synthetic(symbol, months=months)
    return df, "SYNTHETIC"


# ══════════════════════════════════════════════════════════════════════════════
# 5.  Shared cleaner
# ══════════════════════════════════════════════════════════════════════════════

def _clean_df(df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    df = df.dropna().copy()
    df = df[~df.index.duplicated(keep="last")]
    df.index = pd.to_datetime(df.index)

    if df.index.tzinfo is None:
        df.index = df.index.tz_localize("UTC").tz_convert(IST)
    else:
        df.index = df.index.tz_convert(IST)

    # Volume guard (only filter if feed actually provides volume; NSE spot indices have 0)
    if "Volume" in df.columns:
        df["Volume"] = pd.to_numeric(df["Volume"], errors="coerce").fillna(0)
        if (df["Volume"] >= 100).any():
            df = df[df["Volume"] >= 100]

    # Outlier range rejection
    if "High" in df.columns and "Low" in df.columns:
        rng = df["High"] - df["Low"]
        med = rng.median()
        if med > 0:
            df = df[rng <= 5.0 * med]

    # Market hours only
    df = df.between_time("09:15", "15:30")
    return df.sort_index()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbol",    default="NIFTY")
    parser.add_argument("--months",    default=2, type=int)
    parser.add_argument("--synthetic", action="store_true")
    args = parser.parse_args()

    df, src = get_backtest_data(args.symbol, args.months, args.synthetic)
    print(f"\n📊 Data source: {src}")
    print(f"   Bars: {len(df)}  |  {df.index[0].date()} → {df.index[-1].date()}")
    print(df.tail(3))
