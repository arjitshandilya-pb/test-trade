"""
Smart Money Concepts Engine (smc_engine.py)
===========================================
Implements institutional-grade SMC analysis on 5-minute NSE OHLCV data:

  1. Market Structure  — Higher Highs / Higher Lows / Lower Highs / Lower Lows
  2. Break of Structure (BOS) — Bullish / Bearish momentum confirmation
  3. Change of Character (CHoCH) — Early reversal signal
  4. Order Blocks (OB)   — Last bearish candle before bullish BOS, and vice-versa
  5. Fair Value Gaps (FVG) — 3-candle imbalance zones (bullish & bearish)
  6. Liquidity Sweeps    — Wick raids above swing highs / below swing lows
  7. Premium / Discount Zones — Above or below 50% of the dealing range
  8. Volume Profile       — Point of Control (POC), Value Area High/Low
  9. Delta / Volume Analysis — Candle-level buying vs. selling pressure proxy
 10. Greeks-aware entry filter — Plugs into NSE option chain data for entry validation

All functions are stateless, vectorised, and work on a standard pandas OHLCV DataFrame.
No external paid APIs required.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


# ══════════════════════════════════════════════════════════════════════════════
# 1.  UTILITY HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def _pivot_highs(high: np.ndarray, left: int = 3, right: int = 3) -> np.ndarray:
    """Return boolean array — True where index is a confirmed swing high."""
    n = len(high)
    result = np.zeros(n, dtype=bool)
    for i in range(left, n - right):
        window = high[i - left : i + right + 1]
        if high[i] == window.max():
            result[i] = True
    return result


def _pivot_lows(low: np.ndarray, left: int = 3, right: int = 3) -> np.ndarray:
    """Return boolean array — True where index is a confirmed swing low."""
    n = len(low)
    result = np.zeros(n, dtype=bool)
    for i in range(left, n - right):
        window = low[i - left : i + right + 1]
        if low[i] == window.min():
            result[i] = True
    return result


# ══════════════════════════════════════════════════════════════════════════════
# 2.  MARKET STRUCTURE  (BOS / CHoCH)
# ══════════════════════════════════════════════════════════════════════════════

def analyze_market_structure(df: pd.DataFrame, pivot_left: int = 3, pivot_right: int = 3) -> Dict:
    """
    Identify:
      - Swing highs & lows
      - Break of Structure (BOS): current close breaks last confirmed swing H/L
      - Change of Character (CHoCH): first break in the opposite direction of trend
      - Overall structure: BULLISH | BEARISH | RANGING

    Returns a dict with keys:
        structure, last_bos, last_choch, swing_highs, swing_lows,
        last_swing_high, last_swing_low
    """
    if df.empty or len(df) < (pivot_left + pivot_right + 5):
        return {
            "structure": "UNKNOWN",
            "last_bos": None,
            "last_choch": None,
            "swing_highs": [],
            "swing_lows": [],
            "last_swing_high": None,
            "last_swing_low": None,
        }

    high  = df["High"].values
    low   = df["Low"].values
    close = df["Close"].values
    times = df.index

    ph_mask = _pivot_highs(high, pivot_left, pivot_right)
    pl_mask = _pivot_lows(low,  pivot_left, pivot_right)

    swing_highs = [(str(times[i]), round(float(high[i]), 2)) for i in np.where(ph_mask)[0]]
    swing_lows  = [(str(times[i]), round(float(low[i]),  2)) for i in np.where(pl_mask)[0]]

    last_sh = swing_highs[-1] if swing_highs else None
    last_sl = swing_lows[-1]  if swing_lows  else None

    current_close = float(close[-1])

    # BOS / CHoCH detection
    bos   = None
    choch = None

    # Determine prior trend from last two swing highs vs swing lows sequence
    all_pivots = []
    for t, v in swing_highs:
        all_pivots.append((t, v, "H"))
    for t, v in swing_lows:
        all_pivots.append((t, v, "L"))
    all_pivots.sort(key=lambda x: x[0])

    # Simplified structure detection: last 4 pivots
    hh = hl = lh = ll = 0
    prev_h = prev_l = None
    for t, v, kind in all_pivots[-8:]:
        if kind == "H":
            if prev_h is not None:
                if v > prev_h:
                    hh += 1
                else:
                    lh += 1
            prev_h = v
        else:
            if prev_l is not None:
                if v > prev_l:
                    hl += 1
                else:
                    ll += 1
            prev_l = v

    if hh >= 1 and hl >= 1:
        structure = "BULLISH"
    elif lh >= 1 and ll >= 1:
        structure = "BEARISH"
    else:
        structure = "RANGING"

    # BOS: price breaks last swing high (bullish BOS) or last swing low (bearish BOS)
    if last_sh and current_close > last_sh[1]:
        bos = {"type": "BULLISH_BOS", "broken_level": last_sh[1], "at": str(times[-1])}
    elif last_sl and current_close < last_sl[1]:
        bos = {"type": "BEARISH_BOS", "broken_level": last_sl[1], "at": str(times[-1])}

    # CHoCH: BOS in opposite direction of current structure
    if bos:
        if structure == "BULLISH" and bos["type"] == "BEARISH_BOS":
            choch = {**bos, "type": "BEARISH_CHoCH"}
            bos = None
        elif structure == "BEARISH" and bos["type"] == "BULLISH_BOS":
            choch = {**bos, "type": "BULLISH_CHoCH"}
            bos = None

    return {
        "structure": structure,
        "last_bos": bos,
        "last_choch": choch,
        "swing_highs": swing_highs[-5:],  # last 5
        "swing_lows":  swing_lows[-5:],
        "last_swing_high": last_sh,
        "last_swing_low":  last_sl,
        "hh_count": hh,
        "hl_count": hl,
        "lh_count": lh,
        "ll_count": ll,
    }


# ══════════════════════════════════════════════════════════════════════════════
# 3.  ORDER BLOCKS
# ══════════════════════════════════════════════════════════════════════════════

def find_order_blocks(df: pd.DataFrame, lookback: int = 50) -> Dict:
    """
    Order Block = last opposing candle before a strong impulsive move.

    Bullish OB  — last bearish (red) candle just before a series of bullish candles
                  that break a prior swing high.
    Bearish OB  — last bullish (green) candle just before a series of bearish candles
                  that break a prior swing low.

    Returns list of active (unmitigated) order blocks.
    """
    if len(df) < lookback + 5:
        return {"bullish_obs": [], "bearish_obs": []}

    df_w = df.tail(lookback + 10).copy()
    opens  = df_w["Open"].values
    highs  = df_w["High"].values
    lows   = df_w["Low"].values
    closes = df_w["Close"].values
    times  = df_w.index

    bull_obs: List[Dict] = []
    bear_obs: List[Dict] = []

    for i in range(2, len(df_w) - 3):
        # Bullish impulse: 3 consecutive bullish candles after index i
        if (closes[i] < opens[i] and          # candle i is bearish
                closes[i+1] > opens[i+1] and  # next 3 bullish
                closes[i+2] > opens[i+2]):
            ob = {
                "type": "BULLISH_OB",
                "time": str(times[i]),
                "ob_high": round(float(highs[i]),  2),
                "ob_low":  round(float(lows[i]),   2),
                "ob_mid":  round((highs[i] + lows[i]) / 2, 2),
                "mitigated": False,
            }
            # Check mitigation: price returned into the OB zone later
            for j in range(i + 1, len(df_w)):
                if lows[j] <= ob["ob_high"] and closes[j] < ob["ob_low"]:
                    ob["mitigated"] = True
                    break
            if not ob["mitigated"]:
                bull_obs.append(ob)

        # Bearish impulse: 3 consecutive bearish candles after bullish candle i
        if (closes[i] > opens[i] and          # candle i is bullish
                closes[i+1] < opens[i+1] and  # next 3 bearish
                closes[i+2] < opens[i+2]):
            ob = {
                "type": "BEARISH_OB",
                "time": str(times[i]),
                "ob_high": round(float(highs[i]),  2),
                "ob_low":  round(float(lows[i]),   2),
                "ob_mid":  round((highs[i] + lows[i]) / 2, 2),
                "mitigated": False,
            }
            for j in range(i + 1, len(df_w)):
                if highs[j] >= ob["ob_low"] and closes[j] > ob["ob_high"]:
                    ob["mitigated"] = True
                    break
            if not ob["mitigated"]:
                bear_obs.append(ob)

    # Keep the most recent 3 unmitigated OBs of each type
    current_price = float(closes[-1])
    bull_obs = sorted(bull_obs, key=lambda x: x["time"])[-3:]
    bear_obs = sorted(bear_obs, key=lambda x: x["time"])[-3:]

    # Tag proximity: is price inside or near (within 0.3%) the OB?
    for ob in bull_obs + bear_obs:
        ob_range = ob["ob_high"] - ob["ob_low"]
        buffer   = max(ob_range * 0.3, current_price * 0.001)
        ob["price_inside"] = ob["ob_low"] - buffer <= current_price <= ob["ob_high"] + buffer
        ob["distance_pct"] = round(((current_price - ob["ob_mid"]) / ob["ob_mid"]) * 100, 2)

    return {
        "bullish_obs": bull_obs,
        "bearish_obs": bear_obs,
        "current_price": round(current_price, 2),
    }


# ══════════════════════════════════════════════════════════════════════════════
# 4.  FAIR VALUE GAPS (FVG)
# ══════════════════════════════════════════════════════════════════════════════

def find_fair_value_gaps(df: pd.DataFrame, lookback: int = 60) -> Dict:
    """
    FVG = 3-candle imbalance:
      Bullish FVG: low[i+2] > high[i]  — gap between candle i's high and candle i+2's low
      Bearish FVG: high[i+2] < low[i]  — gap between candle i's low and candle i+2's high

    Active (unfilled) FVGs act as magnets for price.
    """
    if len(df) < 10:
        return {"bullish_fvgs": [], "bearish_fvgs": []}

    df_w = df.tail(lookback + 5).copy()
    highs  = df_w["High"].values
    lows   = df_w["Low"].values
    closes = df_w["Close"].values
    times  = df_w.index

    bull_fvgs: List[Dict] = []
    bear_fvgs: List[Dict] = []
    current_price = float(closes[-1])

    for i in range(len(df_w) - 2):
        gap_top = lows[i + 2]
        gap_bot = highs[i]

        # Bullish FVG
        if gap_top > gap_bot:
            fvg = {
                "type": "BULLISH_FVG",
                "time": str(times[i + 1]),
                "fvg_high": round(float(gap_top), 2),
                "fvg_low":  round(float(gap_bot), 2),
                "fvg_mid":  round((gap_top + gap_bot) / 2, 2),
                "filled": False,
            }
            # Check if filled (price traded back inside)
            for j in range(i + 2, len(df_w)):
                if lows[j] <= fvg["fvg_low"]:
                    fvg["filled"] = True
                    break
            if not fvg["filled"]:
                fvg["distance_pct"] = round(((current_price - fvg["fvg_mid"]) / fvg["fvg_mid"]) * 100, 2)
                bull_fvgs.append(fvg)

        # Bearish FVG
        gap_bot2 = lows[i]
        gap_top2 = highs[i + 2]
        if gap_top2 < gap_bot2:
            fvg = {
                "type": "BEARISH_FVG",
                "time": str(times[i + 1]),
                "fvg_high": round(float(gap_bot2), 2),
                "fvg_low":  round(float(gap_top2), 2),
                "fvg_mid":  round((gap_bot2 + gap_top2) / 2, 2),
                "filled": False,
            }
            for j in range(i + 2, len(df_w)):
                if highs[j] >= fvg["fvg_high"]:
                    fvg["filled"] = True
                    break
            if not fvg["filled"]:
                fvg["distance_pct"] = round(((current_price - fvg["fvg_mid"]) / fvg["fvg_mid"]) * 100, 2)
                bear_fvgs.append(fvg)

    # Return the 3 most recent unfilled FVGs
    bull_fvgs = sorted(bull_fvgs, key=lambda x: x["time"])[-3:]
    bear_fvgs = sorted(bear_fvgs, key=lambda x: x["time"])[-3:]

    return {
        "bullish_fvgs": bull_fvgs,
        "bearish_fvgs": bear_fvgs,
        "current_price": round(current_price, 2),
    }


# ══════════════════════════════════════════════════════════════════════════════
# 5.  LIQUIDITY SWEEPS
# ══════════════════════════════════════════════════════════════════════════════

def detect_liquidity_sweeps(df: pd.DataFrame, lookback: int = 40, swing_lookback: int = 10) -> Dict:
    """
    Detect when price wicked above a prior swing high (buy-side liquidity sweep)
    or below a prior swing low (sell-side liquidity sweep) and then reversed.

    A sweep is confirmed when:
      - The wick broke the swing level
      - The candle closed back on the other side (rejection)
    """
    if len(df) < lookback + swing_lookback:
        return {"buy_side_sweeps": [], "sell_side_sweeps": [], "last_sweep": None}

    df_w = df.tail(lookback + swing_lookback).copy()
    highs  = df_w["High"].values
    lows   = df_w["Low"].values
    opens  = df_w["Open"].values
    closes = df_w["Close"].values
    times  = df_w.index

    buy_sweeps:  List[Dict] = []
    sell_sweeps: List[Dict] = []

    for i in range(swing_lookback, len(df_w)):
        # Recent swing high before i
        prior_sh = highs[i - swing_lookback : i].max()
        prior_sl = lows[i - swing_lookback : i].min()

        candle_body_top = max(opens[i], closes[i])
        candle_body_bot = min(opens[i], closes[i])

        # Buy-side sweep: wick above swing high but close below it (rejection wick)
        if highs[i] > prior_sh and closes[i] < prior_sh:
            sweep = {
                "type": "BUY_SIDE_SWEEP",
                "time": str(times[i]),
                "swept_level": round(float(prior_sh), 2),
                "wick_high": round(float(highs[i]), 2),
                "close": round(float(closes[i]), 2),
                "wick_pct": round(((highs[i] - prior_sh) / prior_sh) * 100, 3),
                "signal": "BEARISH_REVERSAL_LIKELY",
            }
            buy_sweeps.append(sweep)

        # Sell-side sweep: wick below swing low but close above it (rejection wick)
        if lows[i] < prior_sl and closes[i] > prior_sl:
            sweep = {
                "type": "SELL_SIDE_SWEEP",
                "time": str(times[i]),
                "swept_level": round(float(prior_sl), 2),
                "wick_low": round(float(lows[i]), 2),
                "close": round(float(closes[i]), 2),
                "wick_pct": round(((prior_sl - lows[i]) / prior_sl) * 100, 3),
                "signal": "BULLISH_REVERSAL_LIKELY",
            }
            sell_sweeps.append(sweep)

    # Most recent sweeps
    buy_sweeps  = buy_sweeps[-3:]
    sell_sweeps = sell_sweeps[-3:]
    last_sweep  = None
    all_sweeps  = buy_sweeps + sell_sweeps
    if all_sweeps:
        last_sweep = max(all_sweeps, key=lambda x: x["time"])

    return {
        "buy_side_sweeps":  buy_sweeps,
        "sell_side_sweeps": sell_sweeps,
        "last_sweep": last_sweep,
    }


# ══════════════════════════════════════════════════════════════════════════════
# 6.  PREMIUM / DISCOUNT ZONES + DEALING RANGE
# ══════════════════════════════════════════════════════════════════════════════

def compute_premium_discount(df: pd.DataFrame, range_bars: int = 50) -> Dict:
    """
    Dealing Range = highest high to lowest low over `range_bars` candles.
    - 50% (equilibrium): neutral zone
    - Above 75%: Premium — favour short / sell setups
    - Below 25%: Discount — favour long / buy setups
    - 50-75%:    Slight premium
    - 25-50%:    Slight discount

    Also flags the ORB (Opening Range Breakout) zone for intraday setups.
    """
    if len(df) < range_bars:
        return {}

    df_w = df.tail(range_bars)
    rng_high = float(df_w["High"].max())
    rng_low  = float(df_w["Low"].min())
    rng_size = rng_high - rng_low

    current = float(df["Close"].iloc[-1])
    pct_in_range = ((current - rng_low) / rng_size * 100) if rng_size > 0 else 50.0

    if pct_in_range >= 75:
        zone = "PREMIUM"
        bias = "BEARISH — Look for shorts / sell OTM calls"
    elif pct_in_range >= 50:
        zone = "SLIGHT_PREMIUM"
        bias = "NEUTRAL-BEARISH — Wait for retracement or sell spreads"
    elif pct_in_range >= 25:
        zone = "SLIGHT_DISCOUNT"
        bias = "NEUTRAL-BULLISH — Wait for bounce or buy spreads"
    else:
        zone = "DISCOUNT"
        bias = "BULLISH — Look for longs / sell OTM puts"

    equilibrium = round(rng_low + rng_size * 0.5,  2)
    premium_75  = round(rng_low + rng_size * 0.75, 2)
    discount_25 = round(rng_low + rng_size * 0.25, 2)

    # ORB (first 15 minutes = 3 x 5m candles from session open)
    today_str = df.index[-1].strftime("%Y-%m-%d")
    today_df  = df[df.index.strftime("%Y-%m-%d") == today_str]
    orb_high = orb_low = None
    if len(today_df) >= 3:
        orb_high = round(float(today_df["High"].iloc[:3].max()), 2)
        orb_low  = round(float(today_df["Low"].iloc[:3].min()),  2)

    return {
        "range_high": round(rng_high, 2),
        "range_low":  round(rng_low,  2),
        "range_size": round(rng_size, 2),
        "current_price": round(current, 2),
        "pct_in_range": round(pct_in_range, 1),
        "zone": zone,
        "directional_bias": bias,
        "equilibrium": equilibrium,
        "premium_zone_75pct": premium_75,
        "discount_zone_25pct": discount_25,
        "orb_high": orb_high,
        "orb_low":  orb_low,
        "orb_breakout": (
            "BULLISH_BREAKOUT" if (orb_high and current > orb_high) else
            "BEARISH_BREAKDOWN" if (orb_low and current < orb_low) else
            "INSIDE_ORB"
        ) if orb_high else "NO_ORB_DATA",
    }


# ══════════════════════════════════════════════════════════════════════════════
# 7.  VOLUME PROFILE  (POC + Value Area)
# ══════════════════════════════════════════════════════════════════════════════

def compute_volume_profile(df: pd.DataFrame, bins: int = 30) -> Dict:
    """
    Session Volume Profile:
      - Point of Control (POC): price level with highest volume
      - Value Area High (VAH): upper boundary of 70% volume region
      - Value Area Low (VAL):  lower boundary of 70% volume region
      - LVNS (Low Volume Nodes): thin areas — price moves fast through these
      - HVNS (High Volume Nodes): thick areas — price stalls / reverses here
    """
    if df.empty or "Volume" not in df.columns:
        return {}

    # Use only today's session for intraday profile
    today_str = df.index[-1].strftime("%Y-%m-%d")
    today_df  = df[df.index.strftime("%Y-%m-%d") == today_str]

    if today_df.empty or today_df["Volume"].sum() == 0:
        today_df = df.tail(60)   # fallback: last 60 candles

    price_range = today_df["High"].max() - today_df["Low"].min()
    if price_range == 0:
        return {}

    # Bin prices (typical price) weighted by volume
    typical = (today_df["High"] + today_df["Low"] + today_df["Close"]) / 3
    volumes = today_df["Volume"].values

    bin_edges  = np.linspace(today_df["Low"].min(), today_df["High"].max(), bins + 1)
    bin_vols   = np.zeros(bins)

    for tp, vol in zip(typical.values, volumes):
        idx = np.searchsorted(bin_edges[1:], tp, side="right")
        idx = min(idx, bins - 1)
        bin_vols[idx] += vol

    bin_centers = (bin_edges[:-1] + bin_edges[1:]) / 2
    total_vol   = bin_vols.sum()

    # POC = bin with max volume
    poc_idx = int(np.argmax(bin_vols))
    poc     = round(float(bin_centers[poc_idx]), 2)

    # Value Area: 70% of total volume centred around POC
    va_vol_target = total_vol * 0.70
    va_indices    = [poc_idx]
    va_vol        = bin_vols[poc_idx]
    lo, hi        = poc_idx, poc_idx

    while va_vol < va_vol_target and (lo > 0 or hi < bins - 1):
        expand_up   = bin_vols[hi + 1] if hi < bins - 1 else 0
        expand_down = bin_vols[lo - 1] if lo > 0 else 0
        if expand_up >= expand_down and hi < bins - 1:
            hi += 1
            va_vol += bin_vols[hi]
        elif lo > 0:
            lo -= 1
            va_vol += bin_vols[lo]
        else:
            hi += 1
            va_vol += bin_vols[hi]

    vah = round(float(bin_centers[hi]), 2)
    val = round(float(bin_centers[lo]), 2)

    # LVN / HVN: nodes outside value area
    mean_vol  = np.mean(bin_vols)
    lvn_zones = [round(float(bin_centers[i]), 2) for i in range(bins) if bin_vols[i] < mean_vol * 0.4]
    hvn_zones = [round(float(bin_centers[i]), 2) for i in range(bins) if bin_vols[i] > mean_vol * 1.8]

    current = float(today_df["Close"].iloc[-1])
    relative_to_poc = round(((current - poc) / poc) * 100, 2) if poc > 0 else 0

    return {
        "poc": poc,
        "vah": vah,
        "val": val,
        "current_price": round(current, 2),
        "above_poc": current > poc,
        "relative_to_poc_pct": relative_to_poc,
        "lvn_zones": lvn_zones[:5],
        "hvn_zones": hvn_zones[:5],
        "total_volume": int(total_vol),
        "value_area_pct": 70,
    }


# ══════════════════════════════════════════════════════════════════════════════
# 8.  VOLUME DELTA (buying vs selling pressure)
# ══════════════════════════════════════════════════════════════════════════════

def compute_volume_delta(df: pd.DataFrame, lookback: int = 20) -> Dict:
    """
    Approximate volume delta per candle using the close position within the range:
      - Bullish delta: close near high → buying pressure dominates
      - Bearish delta: close near low  → selling pressure dominates

    Cumulative delta trend reveals institutional accumulation / distribution.
    """
    if df.empty or "Volume" not in df.columns or len(df) < 5:
        return {}

    df_w = df.tail(lookback).copy()
    high   = df_w["High"].values
    low    = df_w["Low"].values
    close  = df_w["Close"].values
    volume = df_w["Volume"].values

    rng = high - low
    rng = np.where(rng == 0, 0.0001, rng)                   # avoid div/0

    # Buying ratio: 0 = all selling, 1 = all buying
    buy_ratio  = (close - low) / rng
    sell_ratio = 1.0 - buy_ratio

    buy_vol  = buy_ratio  * volume
    sell_vol = sell_ratio * volume
    delta    = buy_vol - sell_vol

    cum_delta   = np.cumsum(delta)
    last_delta  = round(float(delta[-1]),  0)
    total_delta = round(float(cum_delta[-1]), 0)

    # Recent trend: 5-bar delta slope
    recent_delta = delta[-5:]
    delta_slope  = float(np.polyfit(range(5), recent_delta, 1)[0])

    if delta_slope > 0 and total_delta > 0:
        delta_signal = "ACCUMULATION — Buyers in control"
    elif delta_slope < 0 and total_delta < 0:
        delta_signal = "DISTRIBUTION — Sellers in control"
    elif delta_slope > 0:
        delta_signal = "BUYING_PRESSURE_BUILDING"
    else:
        delta_signal = "SELLING_PRESSURE_BUILDING"

    return {
        "last_candle_delta": last_delta,
        "cumulative_delta": total_delta,
        "delta_signal": delta_signal,
        "delta_slope": round(delta_slope, 1),
        "recent_buy_volume": round(float(buy_vol[-5:].sum()), 0),
        "recent_sell_volume": round(float(sell_vol[-5:].sum()), 0),
        "buy_sell_ratio": round(float(buy_vol[-5:].sum() / max(sell_vol[-5:].sum(), 1)), 3),
    }


# ══════════════════════════════════════════════════════════════════════════════
# 9.  GREEKS-AWARE ENTRY FILTER
# ══════════════════════════════════════════════════════════════════════════════

def filter_entry_by_greeks(
    option_chain_analysis: Dict,
    direction: str,              # "BULLISH" | "BEARISH"
    min_delta: float = 0.35,
    max_delta: float = 0.65,
    max_iv_pct: float = 30.0,
    min_iv_pct: float = 8.0,
    min_dte: int = 1,
) -> Dict:
    """
    Filter option entries based on Greeks from live NSE option chain data.

    Rules:
      - Delta in [min_delta, max_delta] — avoid deep ITM or far OTM
      - IV not too extreme (avoid buying into IV spikes; avoid selling into IV crush)
      - DTE >= min_dte (avoid gamma risk on 0DTE unless intentional)
      - For BULLISH: prefer CE with delta 0.35-0.65, or PE sell OTM
      - For BEARISH: prefer PE with delta 0.35-0.65, or CE sell OTM
      - Theta ratio: target < -0.5% per day on bought options

    Returns approved strikes and reasoning.
    """
    if not option_chain_analysis or option_chain_analysis.get("status") != "OK":
        return {"approved": False, "reason": "No valid option chain data", "strikes": []}

    spot      = option_chain_analysis.get("spot", 0)
    dte       = option_chain_analysis.get("days_to_expiry", 0)
    atm_iv    = option_chain_analysis.get("atm_iv_pct", 15.0)
    pcr       = option_chain_analysis.get("pcr", 1.0)
    all_strikes = option_chain_analysis.get("strikes", [])

    reasons = []
    warnings = []

    # DTE gate
    if dte < min_dte:
        return {"approved": False, "reason": f"DTE={dte} < minimum {min_dte} days", "strikes": []}

    # IV regime
    iv_regime = "HIGH" if atm_iv > 20 else "NORMAL" if atm_iv > 12 else "LOW"
    if atm_iv > max_iv_pct:
        warnings.append(f"⚠️ IV very high ({atm_iv}%) — prefer selling premium, not buying")
    if atm_iv < min_iv_pct:
        warnings.append(f"⚠️ IV very low ({atm_iv}%) — debit spreads cheap; credit spreads risky")

    # PCR alignment
    pcr_aligned = (direction == "BULLISH" and pcr >= 1.0) or (direction == "BEARISH" and pcr <= 1.0)
    if not pcr_aligned:
        warnings.append(f"⚠️ PCR={pcr} not aligned with {direction} direction")

    # Find suitable strikes
    suitable = []
    opt_type = "CE" if direction == "BULLISH" else "PE"

    for s in all_strikes:
        greeks_key = f"{opt_type.lower()}_greeks"
        greeks     = s.get(greeks_key, {})
        delta      = abs(greeks.get("delta", 0))
        theta      = greeks.get("theta", 0)
        iv         = s.get(f"{opt_type.lower()}_iv", atm_iv)
        ltp        = s.get(f"{opt_type.lower()}_ltp", 0)
        strike     = s.get("strike", 0)

        if not (min_delta <= delta <= max_delta):
            continue
        if ltp < 10:
            continue  # Too cheap — wide spread

        theta_pct = (theta / max(ltp, 1)) * 100  # theta as % of premium per day

        suitable.append({
            "strike":     strike,
            "option_type": opt_type,
            "ltp":        ltp,
            "delta":      round(delta, 3),
            "theta":      round(theta, 2),
            "theta_pct_per_day": round(theta_pct, 2),
            "iv_pct":     iv,
            "moneyness":  round(((strike - spot) / spot) * 100, 2) if direction == "BULLISH"
                          else round(((spot - strike) / spot) * 100, 2),
        })

    # Sort by delta closest to 0.50 (balanced entry)
    suitable.sort(key=lambda x: abs(x["delta"] - 0.50))

    approved = len(suitable) > 0

    return {
        "approved": approved,
        "direction": direction,
        "iv_regime": iv_regime,
        "atm_iv_pct": atm_iv,
        "pcr": pcr,
        "pcr_aligned": pcr_aligned,
        "dte": dte,
        "suitable_strikes": suitable[:4],      # top 4 candidates
        "best_strike": suitable[0] if suitable else None,
        "warnings": warnings,
        "reasons": reasons,
    }


# ══════════════════════════════════════════════════════════════════════════════
# 10.  MASTER SMC SIGNAL AGGREGATOR
# ══════════════════════════════════════════════════════════════════════════════

def get_smc_signal(df: pd.DataFrame, option_chain_analysis: Optional[Dict] = None) -> Dict:
    """
    Master function: runs all SMC modules and produces a single composite signal.

    Signal Scoring (each gate gives +1 for bullish / -1 for bearish / 0 neutral):
      1. Market Structure
      2. BOS / CHoCH
      3. Order Block proximity
      4. FVG (price approaching unfilled gap)
      5. Liquidity sweep direction
      6. Premium/Discount zone
      7. Volume Delta
      8. Volume Profile (above/below POC)
      9. Greeks alignment (if option data available)
      10. ORB direction

    Final Score: -10 to +10
      >= +4  → STRONG_BULLISH
      +2/+3  → BULLISH
      -1/+1  → NEUTRAL / HOLD
      -2/-3  → BEARISH
      <= -4  → STRONG_BEARISH
    """
    ms   = analyze_market_structure(df)
    obs  = find_order_blocks(df)
    fvgs = find_fair_value_gaps(df)
    liq  = detect_liquidity_sweeps(df)
    pd_z = compute_premium_discount(df)
    vp   = compute_volume_profile(df)
    vd   = compute_volume_delta(df)

    score   = 0
    reasons = []
    current = float(df["Close"].iloc[-1]) if not df.empty else 0

    # ── 1. Market Structure ──
    if ms["structure"] == "BULLISH":
        score += 1; reasons.append("✅ Bullish market structure (HH-HL)")
    elif ms["structure"] == "BEARISH":
        score -= 1; reasons.append("🔴 Bearish market structure (LL-LH)")
    else:
        reasons.append("⚪ Ranging / no clear structure")

    # ── 2. BOS / CHoCH ──
    if ms.get("last_bos"):
        bos_type = ms["last_bos"]["type"]
        if bos_type == "BULLISH_BOS":
            score += 2; reasons.append(f"✅ Bullish BOS confirmed @ {ms['last_bos']['broken_level']}")
        elif bos_type == "BEARISH_BOS":
            score -= 2; reasons.append(f"🔴 Bearish BOS confirmed @ {ms['last_bos']['broken_level']}")
    if ms.get("last_choch"):
        choch_type = ms["last_choch"]["type"]
        if choch_type == "BULLISH_CHoCH":
            score += 1; reasons.append("✅ Bullish CHoCH — potential reversal signal")
        elif choch_type == "BEARISH_CHoCH":
            score -= 1; reasons.append("🔴 Bearish CHoCH — potential reversal signal")

    # ── 3. Order Block proximity ──
    for ob in obs.get("bullish_obs", []):
        if ob.get("price_inside"):
            score += 2; reasons.append(f"✅ Price inside Bullish OB @ {ob['ob_low']}-{ob['ob_high']}")
    for ob in obs.get("bearish_obs", []):
        if ob.get("price_inside"):
            score -= 2; reasons.append(f"🔴 Price inside Bearish OB @ {ob['ob_low']}-{ob['ob_high']}")

    # ── 4. FVG ──
    for fvg in fvgs.get("bullish_fvgs", []):
        dist = abs(fvg.get("distance_pct", 100))
        if dist < 0.5:
            score += 1; reasons.append(f"✅ Price approaching Bullish FVG {fvg['fvg_low']}-{fvg['fvg_high']}")
    for fvg in fvgs.get("bearish_fvgs", []):
        dist = abs(fvg.get("distance_pct", 100))
        if dist < 0.5:
            score -= 1; reasons.append(f"🔴 Price approaching Bearish FVG {fvg['fvg_low']}-{fvg['fvg_high']}")

    # ── 5. Liquidity Sweep ──
    last_sweep = liq.get("last_sweep")
    if last_sweep:
        if last_sweep["type"] == "SELL_SIDE_SWEEP":
            score += 1; reasons.append(f"✅ Sell-side liquidity swept @ {last_sweep['swept_level']} — bullish reversal")
        elif last_sweep["type"] == "BUY_SIDE_SWEEP":
            score -= 1; reasons.append(f"🔴 Buy-side liquidity swept @ {last_sweep['swept_level']} — bearish reversal")

    # ── 6. Premium / Discount ──
    zone = pd_z.get("zone", "")
    if zone == "DISCOUNT":
        score += 1; reasons.append(f"✅ Price in DISCOUNT zone ({pd_z.get('pct_in_range', 0):.1f}% of range) — bullish bias")
    elif zone == "PREMIUM":
        score -= 1; reasons.append(f"🔴 Price in PREMIUM zone ({pd_z.get('pct_in_range', 0):.1f}% of range) — bearish bias")

    # ── 7. Volume Delta ──
    delta_signal = vd.get("delta_signal", "")
    if "ACCUMULATION" in delta_signal or "BUYING" in delta_signal:
        score += 1; reasons.append(f"✅ Volume Delta: {delta_signal}")
    elif "DISTRIBUTION" in delta_signal or "SELLING" in delta_signal:
        score -= 1; reasons.append(f"🔴 Volume Delta: {delta_signal}")

    # ── 8. Volume Profile POC ──
    if vp.get("above_poc"):
        score += 1; reasons.append(f"✅ Price above POC @ {vp.get('poc')} — bullish value")
    else:
        score -= 1; reasons.append(f"🔴 Price below POC @ {vp.get('poc')} — bearish value")

    # ── 9. ORB ──
    orb_signal = pd_z.get("orb_breakout", "INSIDE_ORB")
    if orb_signal == "BULLISH_BREAKOUT":
        score += 1; reasons.append(f"✅ ORB Bullish breakout above {pd_z.get('orb_high')}")
    elif orb_signal == "BEARISH_BREAKDOWN":
        score -= 1; reasons.append(f"🔴 ORB Bearish breakdown below {pd_z.get('orb_low')}")

    # ── 10. Greeks (optional) ──
    greeks_filter = None
    if option_chain_analysis:
        direction_for_greeks = "BULLISH" if score >= 0 else "BEARISH"
        greeks_filter = filter_entry_by_greeks(option_chain_analysis, direction_for_greeks)
        if greeks_filter.get("approved") and greeks_filter.get("pcr_aligned"):
            score += 1; reasons.append(f"✅ Greeks aligned: best strike {greeks_filter.get('best_strike', {}).get('strike')} "
                                       f"Δ={greeks_filter.get('best_strike', {}).get('delta')}")
        elif not greeks_filter.get("pcr_aligned"):
            score = int(score * 0.75)  # dampen signal when PCR disagrees
            reasons.append(f"⚠️ Greeks PCR not aligned — score dampened")

    # ── Composite Signal ──
    if score >= 4:
        signal = "STRONG_BULLISH"
        trade_bias = "BULLISH"
    elif score >= 2:
        signal = "BULLISH"
        trade_bias = "BULLISH"
    elif score <= -4:
        signal = "STRONG_BEARISH"
        trade_bias = "BEARISH"
    elif score <= -2:
        signal = "BEARISH"
        trade_bias = "BEARISH"
    else:
        signal = "NEUTRAL"
        trade_bias = "HOLD"

    # ── R:R Recommendation ──
    # Only enter when SMC score is strong (>= ±3) for minimum 1:2.5 R:R
    rr_recommendation = None
    atr_val = None
    if "ATR14" in df.columns:
        atr_val = round(float(df["ATR14"].iloc[-1]), 2)
    if atr_val and trade_bias != "HOLD":
        sl_pts  = round(atr_val * 1.5, 1)      # SL = 1.5 ATR
        tgt_pts = round(atr_val * 3.5, 1)      # Target = 3.5 ATR  → R:R = 1:2.33
        rr_ratio = round(tgt_pts / sl_pts, 2)
        rr_recommendation = {
            "sl_pts":    sl_pts,
            "target_pts": tgt_pts,
            "rr_ratio":   rr_ratio,
            "note": f"SL = 1.5× ATR ({sl_pts}pts) | Target = 3.5× ATR ({tgt_pts}pts) | R:R = 1:{rr_ratio}",
        }

    return {
        "smc_score":         score,
        "signal":            signal,
        "trade_bias":        trade_bias,
        "reasons":           reasons,
        "market_structure":  ms,
        "order_blocks":      obs,
        "fair_value_gaps":   fvgs,
        "liquidity_sweeps":  liq,
        "premium_discount":  pd_z,
        "volume_profile":    vp,
        "volume_delta":      vd,
        "greeks_filter":     greeks_filter,
        "rr_recommendation": rr_recommendation,
        "current_price":     round(current, 2),
        "min_score_to_trade": 3,
        "trade_allowed":     abs(score) >= 3,
    }


if __name__ == "__main__":
    import json
    from pattern_engine import fetch_candle_data, compute_technical_indicators

    print("🧪 Testing SMC Engine on NIFTY (5m data)...")
    df = fetch_candle_data("NIFTY", period="5d", interval="5m")
    if not df.empty:
        df = compute_technical_indicators(df)
        result = get_smc_signal(df)
        print(f"\n📊 SMC Score: {result['smc_score']} | Signal: {result['signal']}")
        print(f"   Trade Bias: {result['trade_bias']} | Trade Allowed: {result['trade_allowed']}")
        print(f"\n📋 Reasons:")
        for r in result["reasons"]:
            print(f"   {r}")
        if result.get("rr_recommendation"):
            print(f"\n💰 {result['rr_recommendation']['note']}")
        print("\n🏗️  Order Blocks:")
        print(json.dumps(result["order_blocks"], indent=2))
        print("\n📈 Volume Profile:")
        print(json.dumps(result["volume_profile"], indent=2))
    else:
        print("❌ Could not fetch data")
