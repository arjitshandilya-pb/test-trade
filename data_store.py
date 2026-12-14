"""
Local Market History Store (data_store.py)
==========================================
Maintains a clean, persistent, deduplicated local OHLCV archive in:
    data/market_history/{SYMBOL}_{INTERVAL}.parquet

Every time the live bot or backtester fetches candles (3m, 5m, 15m, 1h, etc.),
new bars are merged chronologically into the local archive so your dataset grows
over time and can be reused for multi-timeframe resampling and backtesting.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
BASE_DIR = Path(__file__).parent
MARKET_HISTORY_DIR = BASE_DIR / "data" / "market_history"
MARKET_HISTORY_DIR.mkdir(parents=True, exist_ok=True)

_RESAMPLE_RULE_MAP = {
    "1m": "1min",
    "3m": "3min",
    "5m": "5min",
    "15m": "15min",
    "30m": "30min",
    "1h": "1h",
    "60m": "1h",
    "1d": "1D",
}


def _archive_path(symbol: str, interval: str) -> Path:
    safe_sym = symbol.upper().replace("^", "").strip()
    safe_iv = interval.lower().strip()
    return MARKET_HISTORY_DIR / f"{safe_sym}_{safe_iv}.parquet"


def _normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Ensure standard OHLCV columns, IST DatetimeIndex, sorted and deduplicated."""
    if df is None or df.empty:
        return pd.DataFrame()

    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = [c[0] for c in out.columns]

    required = ["Open", "High", "Low", "Close"]
    if not all(col in out.columns for col in required):
        return pd.DataFrame()

    if "Volume" not in out.columns:
        out["Volume"] = 0

    cols = ["Open", "High", "Low", "Close", "Volume"]
    out = out[cols].copy()
    for col in cols:
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=required)

    out.index = pd.to_datetime(out.index)
    if out.index.tzinfo is None:
        out.index = out.index.tz_localize(IST)
    else:
        out.index = out.index.tz_convert(IST)

    out.index.name = "Datetime"
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out


def load_local_candles(
    symbol: str,
    interval: str = "5m",
    days: Optional[int] = None,
) -> pd.DataFrame:
    """Load locally archived candles for (symbol, interval), optionally sliced to last `days`."""
    path = _archive_path(symbol, interval)
    if not path.exists():
        return pd.DataFrame()

    try:
        df = pd.read_parquet(path)
        df = _normalize_ohlcv(df)
        if df.empty or days is None:
            return df
        cutoff = datetime.now(IST) - timedelta(days=days)
        return df[df.index >= cutoff].copy()
    except Exception as e:
        print(f"⚠️ Failed loading local archive {path.name}: {e}")
        return pd.DataFrame()


def save_and_merge_candles(
    symbol: str,
    interval: str,
    new_df: pd.DataFrame,
) -> pd.DataFrame:
    """
    Merge `new_df` into `data/market_history/{SYMBOL}_{INTERVAL}.parquet`.
    Keeps existing historical bars, updates overlapping/latest bars, sorts, and saves atomically.
    Returns the full merged DataFrame.
    """
    clean_new = _normalize_ohlcv(new_df)
    if clean_new.empty:
        return load_local_candles(symbol, interval)

    existing = load_local_candles(symbol, interval)
    if existing.empty:
        merged = clean_new
    else:
        merged = pd.concat([existing, clean_new])
        merged = merged[~merged.index.duplicated(keep="last")].sort_index()

    path = _archive_path(symbol, interval)
    tmp_path = path.with_suffix(".parquet.tmp")
    try:
        merged.to_parquet(tmp_path)
        tmp_path.replace(path)
    except Exception as e:
        print(f"⚠️ Failed saving local archive {path.name}: {e}")
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    return merged


def resample_ohlcv(df: pd.DataFrame, target_interval: str = "1h") -> pd.DataFrame:
    """
    Resample lower-timeframe OHLCV (e.g. 3m or 5m) into a higher timeframe (e.g. 15m, 1h, 1d).
    Drops empty off-market intervals.
    """
    clean = _normalize_ohlcv(df)
    if clean.empty:
        return clean

    rule = _RESAMPLE_RULE_MAP.get(target_interval.lower().strip(), target_interval)
    resampled = clean.resample(rule, origin="start_day").agg({
        "Open": "first",
        "High": "max",
        "Low": "min",
        "Close": "last",
        "Volume": "sum",
    })
    return resampled.dropna(subset=["Open", "High", "Low", "Close"]).copy()


def get_store_summary() -> List[Dict]:
    """Return inventory of all locally stored symbol/timeframe archives."""
    summary: List[Dict] = []
    for fp in sorted(MARKET_HISTORY_DIR.glob("*.parquet")):
        try:
            df = pd.read_parquet(fp)
            if df.empty:
                continue
            summary.append({
                "file": fp.name,
                "bars": len(df),
                "start": str(df.index[0]),
                "end": str(df.index[-1]),
                "size_kb": round(fp.stat().st_size / 1024, 1),
            })
        except Exception:
            pass
    return summary


if __name__ == "__main__":
    import json
    print("📦 Local Market History Store:")
    print(json.dumps(get_store_summary(), indent=2))
