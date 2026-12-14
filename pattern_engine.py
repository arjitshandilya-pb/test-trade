"""
Historical Pattern Similarity & Technical Candle Engine (pattern_engine.py)
=============================================================================
Provides:
  1. Technical Candle Analytics: EMA 9/21, EMA 50, VWAP (session), RSI 14, ATR 14,
     Supertrend, MACD, Bollinger Bands, Volume MA, ORB (Opening Range Breakout).
  2. Multi-source Data Fetching:
     yfinance (primary) + NSE direct spot validation + synthetic fallback.
     Data-quality filtering: outlier rejection, minimum volume guard, stale data check.
  3. Historical Movement Similarity Search:
     Vectorized cosine similarity comparison of current intraday movement window
     against historical NSE trading sessions.
  4. Movement Prediction & Win Rate Probability:
     Quantifies forward 60-minute movement, win rate, and maximum favorable/adverse excursion.
  5. SMC-integrated Full Analysis:
     Combines pattern engine with Smart Money Concepts for high-confidence setups.
  6. Ultra-Low Latency Execution:
     Vectorized matrix similarity in < 15ms with local dataset caching.

Data Quality Improvements:
  - Outlier candle rejection: drops bars where range > 5× median range (data errors)
  - Minimum volume guard: drops bars with zero or near-zero volume
  - Stale-data check: warns if latest bar is > 30 minutes old during market hours
  - Cross-validates spot price with NSE API to catch yfinance lag
"""

import json
import math
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from scipy.spatial.distance import cdist
import yfinance as yf

from config_manager import get_trading_config
from data_store import save_and_merge_candles, load_local_candles

# lazy import to avoid circular dependency — smc_engine imports pattern_engine
def _get_smc_signal(df: pd.DataFrame, option_chain_analysis=None):
    try:
        from smc_engine import get_smc_signal
        return get_smc_signal(df, option_chain_analysis)
    except Exception as e:
        return {"smc_score": 0, "signal": "UNKNOWN", "trade_bias": "HOLD",
                "trade_allowed": False, "reasons": [f"SMC error: {e}"]}

IST = ZoneInfo("Asia/Kolkata")
BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
CACHE_DIR = DATA_DIR / "candles"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# In-memory cache to guarantee sub-millisecond response on repeat calls
_MEMORY_CACHE: Dict[str, Tuple[float, pd.DataFrame]] = {}
CACHE_TTL_SECONDS = 60.0


# ── Candle Data Fetcher ───────────────────────────────────────────────────────

def _get_ticker(symbol: str) -> str:
    s = symbol.upper()
    if s == "NIFTY":
        return "^NSEI"
    if s == "BANKNIFTY":
        return "^NSEBANK"
    return "^NSEI"


def _clean_ohlcv(df: pd.DataFrame, symbol: str = "NIFTY") -> pd.DataFrame:
    """
    Data Quality Filter:
      1. Drop rows with zero / near-zero volume (bad yfinance bars)
      2. Drop outlier candles: range > outlier_range_multiplier × median range
      3. Drop duplicate index entries
      4. Cross-validate latest spot vs NSE API (logs warning if > 0.5% drift)
    """
    if df.empty:
        return df

    cfg = get_trading_config()
    dq  = cfg.get("data_quality", {})
    min_vol     = dq.get("min_volume_guard", 100)
    outlier_mul = dq.get("outlier_range_multiplier", 5.0)
    cross_val   = dq.get("nse_spot_cross_validate", True)

    out = df.copy()

    # 1. Remove duplicate timestamps
    out = out[~out.index.duplicated(keep="last")]

    # 2. Volume guard — drop zero-volume bars only if the feed provides volume
    # (NSE spot index feeds like ^NSEI / Groww NIFTY have 0/None volume)
    if "Volume" in out.columns:
        out["Volume"] = pd.to_numeric(out["Volume"], errors="coerce").fillna(0)
        if (out["Volume"] >= min_vol).any():
            out = out[out["Volume"] >= min_vol]

    # 3. Outlier range rejection
    out["_range"] = out["High"] - out["Low"]
    median_range  = out["_range"].median()
    if median_range > 0:
        out = out[out["_range"] <= outlier_mul * median_range]
    out = out.drop(columns=["_range"])

    # 4. Cross-validate latest price with NSE API (non-blocking — log only)
    if cross_val and not out.empty:
        try:
            from nse_options_tool import fetch_spot_price
            nse_res = fetch_spot_price(symbol)
            if nse_res.get("status") == "OK":
                yf_last  = float(out["Close"].iloc[-1])
                nse_spot = float(nse_res["spot"])
                drift_pct = abs((yf_last - nse_spot) / nse_spot) * 100
                if drift_pct > 0.5:
                    print(f"⚠️ [DataQuality] yfinance close {yf_last:.1f} vs NSE spot {nse_spot:.1f} "
                          f"— drift {drift_pct:.2f}% (using yfinance; check for lag)")
        except Exception:
            pass  # Non-critical — don't block analysis

    # 5. Stale data check during market hours (IST 09:15 – 15:30)
    ist = ZoneInfo("Asia/Kolkata")
    now_ist = datetime.now(ist)
    mkt_open  = now_ist.replace(hour=9,  minute=15, second=0, microsecond=0)
    mkt_close = now_ist.replace(hour=15, minute=30, second=0, microsecond=0)
    if mkt_open <= now_ist <= mkt_close and not out.empty:
        stale_mins = dq.get("stale_data_minutes", 30)
        last_bar_time = out.index[-1]
        if hasattr(last_bar_time, "tzinfo") and last_bar_time.tzinfo:
            last_bar_time = last_bar_time.astimezone(ist)
        age_mins = (now_ist.replace(tzinfo=None) -
                    last_bar_time.replace(tzinfo=None)).total_seconds() / 60
        if age_mins > stale_mins:
            print(f"⚠️ [DataQuality] Last candle is {age_mins:.0f}m old — data may be stale")

    return out


def _fetch_groww_candles(symbol: str, days: int = 30, interval_min: int = 5) -> pd.DataFrame:
    """
    Fetch real NSE 5-minute OHLC candles from Groww's public charting endpoint.
    Avoids Yahoo Finance 429 rate-limits and provides clean NSE index candles.
    """
    try:
        import requests
        sym = "NIFTY" if symbol.upper() == "NIFTY" else ("BANKNIFTY" if symbol.upper() == "BANKNIFTY" else symbol.upper())
        end_ms = int(time.time() * 1000)
        start_ms = end_ms - days * 86400 * 1000
        url = (
            f"https://groww.in/v1/api/charting_service/v2/chart/delayed/exchange/NSE/segment/CASH/{sym}"
            f"?endTimeInMillis={end_ms}&intervalInMinutes={interval_min}&startTimeInMillis={start_ms}"
        )
        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
            "Accept": "application/json",
        }
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code != 200:
            return pd.DataFrame()
        candles = resp.json().get("candles", [])
        if not candles:
            return pd.DataFrame()

        df = pd.DataFrame(candles, columns=["ts", "Open", "High", "Low", "Close", "Volume"])
        df["Datetime"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(IST)
        df = df.set_index("Datetime").drop(columns=["ts"])
        df["Volume"] = pd.to_numeric(df["Volume"], errors="coerce").fillna(0)
        return df.dropna(subset=["Open", "High", "Low", "Close"]).sort_index()
    except Exception as e:
        print(f"⚠️ Groww NSE feed failed for {symbol}: {e}")
        return pd.DataFrame()


def fetch_candle_data(symbol: str, period: str = "30d", interval: str = "5m", force_refresh: bool = False) -> pd.DataFrame:
    """
    Fetch intraday candle data with memory + parquet disk caching + data quality filtering.
    Primary: Groww NSE public 5m chart feed (no rate limit).
    Fallback: yfinance.
    """
    ticker = _get_ticker(symbol)
    cache_key = f"{ticker}_{period}_{interval}"
    now = time.time()

    # 1. Check in-memory cache
    if not force_refresh and cache_key in _MEMORY_CACHE:
        ts, cached_df = _MEMORY_CACHE[cache_key]
        if now - ts < CACHE_TTL_SECONDS and not cached_df.empty:
            return cached_df.copy()

    # 2. Check disk parquet cache
    disk_path = CACHE_DIR / f"{cache_key.replace('^', '')}.parquet"
    if not force_refresh and disk_path.exists():
        try:
            mtime = disk_path.stat().st_mtime
            if now - mtime < CACHE_TTL_SECONDS * 2:
                df = pd.read_parquet(disk_path)
                _MEMORY_CACHE[cache_key] = (now, df)
                return df.copy()
        except Exception:
            pass

    # 3. Primary: Groww NSE chart feed
    days = int("".join(c for c in period if c.isdigit()) or 30)
    interval_min = int("".join(c for c in interval if c.isdigit()) or 5)
    df = _fetch_groww_candles(symbol, days=days, interval_min=interval_min)
    if not df.empty:
        df = _clean_ohlcv(df, symbol)
        if not df.empty:
            save_and_merge_candles(symbol, interval, df)
            try:
                df.to_parquet(disk_path)
            except Exception:
                pass
            _MEMORY_CACHE[cache_key] = (now, df)
            return df.copy()

    # 4. Fallback: yfinance
    try:
        df = yf.download(ticker, period=period, interval=interval, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            # Flatten multi-index columns from yfinance 1.x
            df.columns = [col[0] for col in df.columns]

        if not df.empty:
            df = df.dropna().copy()
            df.index = pd.to_datetime(df.index)
            # ── Data Quality Filter ──
            df = _clean_ohlcv(df, symbol)
            save_and_merge_candles(symbol, interval, df)
            # Save to disk cache
            try:
                df.to_parquet(disk_path)
            except Exception:
                pass
            _MEMORY_CACHE[cache_key] = (now, df)
            return df.copy()
    except Exception as e:
        print(f"⚠️ yfinance fetch failed for {ticker}: {e}")

    # 5. Fallback to persistent local archive or stale disk cache
    local_df = load_local_candles(symbol, interval, days=days)
    if not local_df.empty:
        return local_df
    if disk_path.exists():
        try:
            return pd.read_parquet(disk_path)
        except Exception:
            pass

    return pd.DataFrame()


# ── Technical Indicator Engine ────────────────────────────────────────────────

def compute_technical_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """
    Compute full indicator suite:
      EMA 9/21/50, Session VWAP + VWAP bands (±1σ), RSI 14, ATR 14,
      Supertrend (ATR×2.5), MACD (12/26/9), Bollinger Bands (20,2σ),
      Volume MA (20), Volume Ratio, ORB levels, Candle colour.
    """
    if df.empty or len(df) < 25:
        return df

    out = df.copy()
    close  = out["Close"]
    high   = out["High"]
    low    = out["Low"]
    volume = out["Volume"]

    # 1. EMAs
    out["EMA9"]  = close.ewm(span=9,  adjust=False).mean()
    out["EMA21"] = close.ewm(span=21, adjust=False).mean()
    out["EMA50"] = close.ewm(span=50, adjust=False).mean()

    # 2. Session VWAP (resets daily) + ±1σ VWAP bands
    out["DateStr"]     = out.index.strftime("%Y-%m-%d")
    out["TypicalPrice"] = (high + low + close) / 3.0
    out["TPV"]          = out["TypicalPrice"] * volume
    out["TPV2"]         = out["TypicalPrice"] ** 2 * volume
    grouped = out.groupby("DateStr")
    cum_tpv  = grouped["TPV"].cumsum()
    cum_tpv2 = grouped["TPV2"].cumsum()
    cum_vol  = grouped["Volume"].cumsum()
    out["VWAP"] = np.where(cum_vol > 0, cum_tpv / cum_vol, out["TypicalPrice"])
    # VWAP variance for bands
    vwap_variance = np.where(
        cum_vol > 0,
        cum_tpv2 / cum_vol - out["VWAP"] ** 2,
        0,
    )
    vwap_std = np.sqrt(np.abs(vwap_variance))
    out["VWAP_upper"] = out["VWAP"] + vwap_std
    out["VWAP_lower"] = out["VWAP"] - vwap_std
    out = out.drop(columns=["TPV2"])

    # 3. RSI 14
    delta    = close.diff()
    gain     = delta.clip(lower=0)
    loss     = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1/14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    out["RSI14"] = 100.0 - (100.0 / (1.0 + rs))
    out["RSI14"] = out["RSI14"].fillna(50.0)

    # 4. ATR 14
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low  - prev_close).abs(),
    ], axis=1).max(axis=1)
    out["ATR14"] = tr.rolling(window=14, min_periods=1).mean()

    # 5. Supertrend (ATR multiplier = 2.5)
    atr_mul = 2.5
    hl2 = (high + low) / 2.0
    upper_band = hl2 + atr_mul * out["ATR14"]
    lower_band = hl2 - atr_mul * out["ATR14"]
    supertrend    = pd.Series(index=out.index, dtype=float)
    st_direction  = pd.Series(index=out.index, dtype=int)  # 1=bullish, -1=bearish
    for i in range(len(out)):
        if i == 0:
            supertrend.iloc[i]   = upper_band.iloc[i]
            st_direction.iloc[i] = -1
            continue
        prev_st  = supertrend.iloc[i - 1]
        prev_dir = st_direction.iloc[i - 1]
        cur_close = float(close.iloc[i])
        cur_ub    = float(upper_band.iloc[i])
        cur_lb    = float(lower_band.iloc[i])
        if prev_dir == 1:
            cur_lb = max(cur_lb, float(lower_band.iloc[i - 1]) if i > 1 else cur_lb)
            if cur_close < cur_lb:
                supertrend.iloc[i]   = cur_ub
                st_direction.iloc[i] = -1
            else:
                supertrend.iloc[i]   = cur_lb
                st_direction.iloc[i] = 1
        else:
            cur_ub = min(cur_ub, float(upper_band.iloc[i - 1]) if i > 1 else cur_ub)
            if cur_close > cur_ub:
                supertrend.iloc[i]   = cur_lb
                st_direction.iloc[i] = 1
            else:
                supertrend.iloc[i]   = cur_ub
                st_direction.iloc[i] = -1
    out["Supertrend"]     = supertrend
    out["ST_direction"]   = st_direction   # 1 = bullish, -1 = bearish

    # 6. MACD (12, 26, 9)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    out["MACD"]        = ema12 - ema26
    out["MACD_signal"] = out["MACD"].ewm(span=9, adjust=False).mean()
    out["MACD_hist"]   = out["MACD"] - out["MACD_signal"]

    # 7. Bollinger Bands (20, 2σ)
    bb_mid         = close.rolling(20, min_periods=1).mean()
    bb_std         = close.rolling(20, min_periods=1).std().fillna(0)
    out["BB_upper"]  = bb_mid + 2 * bb_std
    out["BB_lower"]  = bb_mid - 2 * bb_std
    out["BB_mid"]    = bb_mid
    out["BB_width"]  = (out["BB_upper"] - out["BB_lower"]) / bb_mid.replace(0, np.nan)

    # 8. Volume Analysis
    out["Vol_MA20"]    = volume.rolling(20, min_periods=1).mean()
    out["Vol_ratio"]   = volume / out["Vol_MA20"].replace(0, np.nan)   # > 1.5 = high volume
    out["Candle_bull"] = (close > out.get("Open", close)).astype(int)  # 1=green, 0=red

    # 9. ORB (Opening Range: first 3 candles of session = 15 min)
    out["ORB_high"] = np.nan
    out["ORB_low"]  = np.nan
    for date_str, grp in grouped:
        if len(grp) >= 3:
            orb_h = grp["High"].iloc[:3].max()
            orb_l = grp["Low"].iloc[:3].min()
            out.loc[grp.index, "ORB_high"] = orb_h
            out.loc[grp.index, "ORB_low"]  = orb_l
    out["ORB_high"] = out["ORB_high"].ffill()
    out["ORB_low"]  = out["ORB_low"].ffill()

    return out


# ── Historical Pattern Similarity Matcher ──────────────────────────────────────

def extract_window_signature(window_closes: np.ndarray) -> np.ndarray:
    """
    Normalize a window of closing prices into a scale-invariant trajectory vector (Z-score standardized).
    """
    arr = np.array(window_closes, dtype=float)
    std = np.std(arr)
    if std == 0:
        return np.zeros_like(arr)
    return (arr - np.mean(arr)) / std


def find_similar_historical_patterns(
    symbol: str,
    window_candles: int = 12,  # 12 x 5m = 1 hour window
    top_k: int = 4,
    option_chain_analysis: Optional[Dict] = None,
) -> Dict:
    """
    Find top_k historical occurrences most similar to the current intraday pattern.
    Measures forward 60-minute outcome, win rate, and predictable direction.
    Now also runs the full SMC analysis and Greeks filter for high-confidence setups.
    """
    t_start = time.perf_counter()

    # 1. Fetch 30-day 5-minute data
    df = fetch_candle_data(symbol, period="30d", interval="5m")
    if df.empty or len(df) < (window_candles + 12):
        return {
            "status": "INSUFFICIENT_DATA",
            "message": "Not enough candle data for pattern matching",
            "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
            "historical_win_rate": 50.0,
            "historical_win_rate_pct": 50.0,
            "pattern_prediction": "HOLD_CHOP",
            "prediction": "HOLD_CHOP",
            "confidence": "LOW",
            "passes_pattern_gate": False,
            "final_trade_gate": {
                "approved": False,
                "pattern_gate": False,
                "smc_gate": False,
                "rr_gate": False,
                "smc_score": 0,
                "smc_signal": "NO_DATA",
                "smc_trade_bias": "HOLD",
            },
        }

    df_tech = compute_technical_indicators(df)
    closes  = df_tech["Close"].values
    datetimes = df_tech.index

    # Current window (last N candles)
    current_window = closes[-window_candles:]
    current_sig    = extract_window_signature(current_window)
    current_spot   = float(current_window[-1])

    # Latest Technical Signals — full suite
    latest   = df_tech.iloc[-1]
    ema9     = float(latest.get("EMA9",  current_spot))
    ema21    = float(latest.get("EMA21", current_spot))
    ema50    = float(latest.get("EMA50", current_spot))
    vwap     = float(latest.get("VWAP",  current_spot))
    vwap_up  = float(latest.get("VWAP_upper", current_spot))
    vwap_lo  = float(latest.get("VWAP_lower", current_spot))
    rsi      = float(latest.get("RSI14",  50.0))
    atr      = float(latest.get("ATR14",  30.0))
    macd     = float(latest.get("MACD",   0.0))
    macd_sig = float(latest.get("MACD_signal", 0.0))
    macd_h   = float(latest.get("MACD_hist",   0.0))
    bb_up    = float(latest.get("BB_upper", current_spot))
    bb_lo    = float(latest.get("BB_lower", current_spot))
    bb_wid   = float(latest.get("BB_width", 0.0))
    vol_rat  = float(latest.get("Vol_ratio", 1.0))
    st_dir   = int(latest.get("ST_direction", 0))
    orb_h    = latest.get("ORB_high")
    orb_l    = latest.get("ORB_low")

    trend          = "BULLISH" if ema9 > ema21 else "BEARISH"
    supertrend_dir = "BULLISH" if st_dir == 1 else "BEARISH"
    macd_cross     = "BULLISH" if macd > macd_sig else "BEARISH"
    price_to_vwap  = round(((current_spot - vwap) / vwap) * 100, 2)
    price_vs_bb    = ("ABOVE_UPPER" if current_spot > bb_up else
                      "BELOW_LOWER" if current_spot < bb_lo else "INSIDE_BANDS")

    # Trend confluence score (how many indicators agree?)
    bull_signals = sum([
        ema9 > ema21,
        ema9 > ema50,
        current_spot > vwap,
        st_dir == 1,
        macd > macd_sig,
        rsi > 50,
    ])
    confluence_score = bull_signals  # 0-6; >=4 strong bull, <=2 strong bear

    # Search past historical windows
    forward_horizon = 12
    max_search_idx  = len(closes) - (window_candles + forward_horizon)

    historical_signatures = []
    metadata = []

    for i in range(0, max_search_idx, 2):
        sub_window   = closes[i : i + window_candles]
        sig          = extract_window_signature(sub_window)
        entry_price  = sub_window[-1]
        exit_price   = closes[i + window_candles + forward_horizon]
        forward_pts  = exit_price - entry_price
        forward_pct  = (forward_pts / entry_price) * 100.0

        historical_signatures.append(sig)
        metadata.append({
            "timestamp":    str(datetimes[i + window_candles - 1]),
            "forward_pts":  round(float(forward_pts), 2),
            "forward_pct":  round(float(forward_pct), 3),
            "direction":    "UP" if forward_pts > 0 else "DOWN",
        })

    if not historical_signatures:
        return {
            "status": "NO_HISTORICAL_MATCHES",
            "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
            "historical_win_rate": 50.0,
            "historical_win_rate_pct": 50.0,
            "pattern_prediction": "HOLD_CHOP",
            "prediction": "HOLD_CHOP",
            "confidence": "LOW",
            "passes_pattern_gate": False,
            "final_trade_gate": {
                "approved": False,
                "pattern_gate": False,
                "smc_gate": False,
                "rr_gate": False,
                "smc_score": 0,
                "smc_signal": "NO_DATA",
                "smc_trade_bias": "HOLD",
            },
        }

    # Vectorized Cosine Distance computation
    hist_matrix = np.vstack(historical_signatures)
    cur_matrix  = current_sig.reshape(1, -1)
    distances   = cdist(cur_matrix, hist_matrix, metric="cosine")[0]
    best_indices = np.argsort(distances)[:top_k]

    matches       = []
    up_count      = 0
    down_count    = 0
    forward_moves = []

    for idx in best_indices:
        dist      = distances[idx]
        sim_score = max(0.0, round(float(1.0 - dist), 3))
        meta      = metadata[idx]
        matches.append({
            "historical_time":   meta["timestamp"],
            "similarity_score":  sim_score,
            "forward_60m_pts":   meta["forward_pts"],
            "forward_60m_pct":   meta["forward_pct"],
            "direction":         meta["direction"],
        })
        forward_moves.append(meta["forward_pts"])
        if meta["direction"] == "UP":
            up_count += 1
        else:
            down_count += 1

    total_matches    = len(matches)
    prob_up          = round((up_count / total_matches) * 100.0, 1)
    prob_down        = round((down_count / total_matches) * 100.0, 1)
    avg_forward_pts  = round(float(np.mean(forward_moves)), 2)

    if prob_up >= 65.0 and trend == "BULLISH":
        prediction  = "BULLISH_EXPANSION"
        win_rate    = prob_up
        confidence  = "HIGH" if prob_up >= 75 else "MODERATE"
    elif prob_down >= 65.0 and trend == "BEARISH":
        prediction  = "BEARISH_EXPANSION"
        win_rate    = prob_down
        confidence  = "HIGH" if prob_down >= 75 else "MODERATE"
    else:
        prediction  = "SIDEWAYS_CHOP"
        win_rate    = max(prob_up, prob_down)
        confidence  = "LOW"

    cfg = get_trading_config()
    min_win_rate      = cfg.get("min_pattern_win_rate_pct", 65.0)
    min_smc_score     = cfg.get("min_smc_score", 3)
    atr_sl_mul        = cfg.get("atr_sl_multiplier",     1.5)
    atr_tgt_mul       = cfg.get("atr_target_multiplier", 3.5)
    passes_pattern_gate = (win_rate >= min_win_rate) and (prediction != "SIDEWAYS_CHOP")

    # ── SMC Full Analysis ──────────────────────────────────────────────────────
    smc_result = _get_smc_signal(df_tech, option_chain_analysis)

    # ── R:R Recommendation (ATR-based, improved) ───────────────────────────────
    sl_pts   = round(atr * atr_sl_mul,  1)
    tgt_pts  = round(atr * atr_tgt_mul, 1)
    rr_ratio = round(tgt_pts / max(sl_pts, 0.1), 2)
    min_rr   = cfg.get("min_rr_ratio", 2.0)
    rr_ok    = rr_ratio >= min_rr

    # Combined gate: pattern + SMC + R:R
    smc_score   = smc_result.get("smc_score", 0)
    smc_allowed = abs(smc_score) >= min_smc_score
    final_gate  = passes_pattern_gate and smc_allowed and rr_ok

    latency_ms = round((time.perf_counter() - t_start) * 1000, 2)

    return {
        "status":  "OK",
        "symbol":  symbol.upper(),
        "spot":    current_spot,

        # ── Technical Indicators (enriched) ──
        "indicators": {
            "ema9":              round(ema9,  2),
            "ema21":             round(ema21, 2),
            "ema50":             round(ema50, 2),
            "trend":             trend,
            "supertrend":        supertrend_dir,
            "macd":              round(macd,    4),
            "macd_signal":       round(macd_sig, 4),
            "macd_histogram":    round(macd_h,   4),
            "macd_cross":        macd_cross,
            "vwap":              round(vwap,    2),
            "vwap_upper":        round(vwap_up, 2),
            "vwap_lower":        round(vwap_lo, 2),
            "price_to_vwap_pct": price_to_vwap,
            "rsi14":             round(rsi, 1),
            "atr14":             round(atr, 2),
            "bb_upper":          round(bb_up, 2),
            "bb_lower":          round(bb_lo, 2),
            "bb_width_pct":      round(bb_wid * 100, 2),
            "price_vs_bb":       price_vs_bb,
            "volume_ratio":      round(vol_rat, 2),
            "orb_high":          round(float(orb_h), 2) if orb_h and not math.isnan(float(orb_h)) else None,
            "orb_low":           round(float(orb_l), 2) if orb_l and not math.isnan(float(orb_l)) else None,
            "bull_confluence":   confluence_score,
            "confluence_label":  ("STRONG_BULL" if confluence_score >= 5 else
                                  "BULL" if confluence_score >= 4 else
                                  "NEUTRAL" if confluence_score == 3 else
                                  "BEAR" if confluence_score >= 2 else "STRONG_BEAR"),
        },

        # ── Pattern Prediction ──
        "pattern_prediction":      prediction,
        "historical_win_rate_pct": win_rate,
        "prob_up_pct":             prob_up,
        "prob_down_pct":           prob_down,
        "avg_expected_move_pts":   avg_forward_pts,
        "confidence":              confidence,
        "passes_pattern_gate":     passes_pattern_gate,
        "min_win_rate_required":   min_win_rate,
        "top_similar_matches":     matches,

        # ── SMC Analysis ──
        "smc": smc_result,

        # ── R:R ──
        "rr_recommendation": {
            "sl_pts":    sl_pts,
            "target_pts": tgt_pts,
            "rr_ratio":   rr_ratio,
            "rr_ok":      rr_ok,
            "min_rr_required": min_rr,
            "note": f"SL = {atr_sl_mul}× ATR ({sl_pts} pts) | Target = {atr_tgt_mul}× ATR ({tgt_pts} pts) | R:R = 1:{rr_ratio}",
        },

        # ── Combined Gate ──
        "final_trade_gate": {
            "approved":           final_gate,
            "pattern_gate":       passes_pattern_gate,
            "smc_gate":           smc_allowed,
            "rr_gate":            rr_ok,
            "smc_score":          smc_score,
            "smc_signal":         smc_result.get("signal", "UNKNOWN"),
            "smc_trade_bias":     smc_result.get("trade_bias", "HOLD"),
        },

        "latency_ms": latency_ms,
    }


if __name__ == "__main__":
    print("Testing pattern engine on NIFTY...")
    res = find_similar_historical_patterns("NIFTY")
    print(json.dumps(res, indent=2))

