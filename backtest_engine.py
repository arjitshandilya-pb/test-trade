"""
Backtest Engine (backtest_engine.py)
=====================================
Event-driven vectorised backtester for the NSE Options strategy.

Architecture:
  1. Data Layer   — Fetches historical 5m OHLCV for NIFTY / BANKNIFTY via yfinance
                    (60d is the max yfinance allows for 5m; we also fetch daily for 2m period).
  2. Signal Layer — Runs pattern_engine + smc_engine on a rolling lookback window
                    at each 5-minute bar (walk-forward simulation, no lookahead).
  3. Trade Layer  — Simulates option premium using ATM Black-Scholes, applies
                    realistic brokerage / STT / slippage (Oct 2024 rates).
  4. Risk Layer   — Enforces max trades/day, cooldown, daily drawdown, entry window.
  5. Report Layer — Produces a full metrics report + per-trade log.

Usage:
    python backtest_engine.py --symbol NIFTY --months 2
    python backtest_engine.py --symbol BANKNIFTY --months 1 --capital 50000
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

# ── Project imports ────────────────────────────────────────────────────────────
sys.path.insert(0, str(Path(__file__).parent))
from pattern_engine import fetch_candle_data, compute_technical_indicators
from smc_engine import get_smc_signal
from friction_guard import compute_leg_roundtrip_friction

IST = ZoneInfo("Asia/Kolkata")

# ── Constants ──────────────────────────────────────────────────────────────────
LOT_SIZES   = {"NIFTY": 75, "BANKNIFTY": 30, "FINNIFTY": 40}
RISK_FREE_R = 0.065          # 6.5% annualised
MIN_WINDOW  = 60             # minimum bars needed before first signal (5h of data)

# Oct 2024 NSE tariff
BROKERAGE   = 20.0
STT_SELL    = 0.0010
EXCH_TXN    = 0.0003503
SEBI        = 0.000001
STAMP       = 0.00003
GST_RATE    = 0.18
SLIPPAGE    = 0.0005


# ══════════════════════════════════════════════════════════════════════════════
# Data Models
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class BacktestConfig:
    symbol:               str   = "NIFTY"
    months:               int   = 2
    initial_capital:      float = 30_000.0
    max_trades_per_day:   int   = 2
    reentry_cooldown_min: int   = 45
    min_smc_score:        int   = 3
    min_win_rate_pct:     float = 65.0
    atr_sl_multiplier:    float = 1.5
    atr_tgt_multiplier:   float = 3.5
    min_rr_ratio:         float = 2.0
    max_daily_dd_pct:     float = 2.0
    entry_start:          str   = "09:30"
    entry_cutoff:         str   = "14:00"
    squareoff:            str   = "15:15"
    lot_multiplier:       int   = 1


@dataclass
class Trade:
    trade_id:      int
    date:          str
    entry_time:    str
    exit_time:     str        = ""
    symbol:        str        = ""
    direction:     str        = ""   # BULLISH / BEARISH
    option_type:   str        = ""   # CE / PE
    strike:        float      = 0.0
    spot_at_entry: float      = 0.0
    entry_premium: float      = 0.0
    exit_premium:  float      = 0.0
    qty:           int        = 0
    gross_pnl:     float      = 0.0
    charges:       float      = 0.0
    net_pnl:       float      = 0.0
    exit_reason:   str        = ""   # TARGET / SL / SQUAREOFF / EOD
    smc_score:     int        = 0
    rr_ratio:      float      = 0.0
    sl_pts:        float      = 0.0
    target_pts:    float      = 0.0
    atr_at_entry:  float      = 0.0
    win:           bool       = False


# ══════════════════════════════════════════════════════════════════════════════
# Option Premium Simulator  (Black-Scholes ATM approximation)
# ══════════════════════════════════════════════════════════════════════════════

def _bs_atm_premium(spot: float, atr: float, dte_days: float, iv_override: float = None) -> float:
    """
    ATM option premium using simplified Black-Scholes.
    IV is estimated from ATR as a proxy (ATR/spot × sqrt(252/num_5m_per_day)).
    """
    if spot <= 0 or dte_days <= 0:
        return max(spot * 0.005, 20.0)
    T    = max(dte_days / 365.0, 1 / 365.0)
    # Annualise the intraday ATR into IV
    iv   = iv_override or min(max((atr / spot) * math.sqrt(252 * 75), 0.08), 0.50)
    prem = spot * iv * math.sqrt(T / (2 * math.pi))   # simplified ATM formula
    return round(max(prem, 15.0), 2)


def _days_to_weekly_expiry(ref_date: date) -> int:
    """Days to next Thursday (weekly NSE expiry)."""
    days_ahead = (3 - ref_date.weekday()) % 7   # 3 = Thursday
    if days_ahead == 0:
        days_ahead = 7
    return days_ahead


def _simulate_charges(premium: float, qty: int, side: str) -> float:
    notional = premium * qty
    brok     = BROKERAGE
    stt      = notional * STT_SELL if side == "SELL" else 0.0
    exch     = notional * EXCH_TXN
    sebi_c   = notional * SEBI
    stamp    = notional * STAMP if side == "BUY" else 0.0
    gst      = (brok + exch + sebi_c) * GST_RATE
    slip     = notional * SLIPPAGE
    return round(brok + stt + exch + sebi_c + stamp + gst + slip, 2)


# ══════════════════════════════════════════════════════════════════════════════
# Signal Generator  (walk-forward, no lookahead)
# ══════════════════════════════════════════════════════════════════════════════

def generate_signal_at(df_hist: pd.DataFrame, cfg: BacktestConfig) -> Optional[Dict]:
    """
    Given a historical slice ending at the current bar, run pattern + SMC engine
    and return a trade signal dict or None.

    df_hist: DataFrame with at least MIN_WINDOW bars, ending at "now".
    """
    if len(df_hist) < MIN_WINDOW:
        return None

    # Compute indicators on the slice
    try:
        df_tech = compute_technical_indicators(df_hist)
    except Exception:
        return None

    latest = df_tech.iloc[-1]
    atr    = float(latest.get("ATR14", 0) or 0)
    if atr <= 0:
        return None

    rsi     = float(latest.get("RSI14", 50) or 50)
    ema9    = float(latest.get("EMA9",  0) or 0)
    ema21   = float(latest.get("EMA21", 0) or 0)
    vwap    = float(latest.get("VWAP",  0) or 0)
    spot    = float(df_tech["Close"].iloc[-1])

    # SMC analysis on this slice
    try:
        smc = get_smc_signal(df_tech, option_chain_analysis=None)
    except Exception as e:
        return None

    smc_score  = smc.get("smc_score", 0)
    trade_bias = smc.get("trade_bias", "HOLD")

    # Gate 1: SMC score
    if abs(smc_score) < cfg.min_smc_score:
        return None

    # Gate 2: trend alignment
    if trade_bias == "BULLISH" and ema9 <= ema21:
        return None
    if trade_bias == "BEARISH" and ema9 >= ema21:
        return None
    if trade_bias == "HOLD":
        return None

    # Gate 3: VWAP alignment
    if trade_bias == "BULLISH" and spot < vwap * 0.998:
        return None
    if trade_bias == "BEARISH" and spot > vwap * 1.002:
        return None

    # Gate 4: RSI not extreme against direction
    if trade_bias == "BULLISH" and rsi > 72:
        return None   # already overbought
    if trade_bias == "BEARISH" and rsi < 28:
        return None   # already oversold

    # R:R computation
    sl_pts  = round(atr * cfg.atr_sl_multiplier, 1)
    tgt_pts = round(atr * cfg.atr_tgt_multiplier, 1)
    rr      = round(tgt_pts / max(sl_pts, 0.1), 2)

    if rr < cfg.min_rr_ratio:
        return None

    return {
        "direction":  trade_bias,
        "smc_score":  smc_score,
        "smc_signal": smc.get("signal", ""),
        "spot":       round(spot, 2),
        "atr":        round(atr, 2),
        "rsi":        round(rsi, 1),
        "vwap":       round(vwap, 2),
        "sl_pts":     sl_pts,
        "tgt_pts":    tgt_pts,
        "rr_ratio":   rr,
    }


# ══════════════════════════════════════════════════════════════════════════════
# Core Backtester
# ══════════════════════════════════════════════════════════════════════════════

class Backtester:
    def __init__(self, df: pd.DataFrame, cfg: BacktestConfig):
        self.df      = df.copy()
        self.cfg     = cfg
        self.lot_size = LOT_SIZES.get(cfg.symbol.upper(), 75) * cfg.lot_multiplier

        self.capital      = cfg.initial_capital
        self.peak_capital = cfg.initial_capital
        self.trades:   List[Trade]  = []
        self.equity_curve: List[Dict] = []
        self._trade_id = 0

    # ── helpers ──────────────────────────────────────────────────────────────

    def _time_ok(self, ts: pd.Timestamp) -> bool:
        t = ts.time()
        s = datetime.strptime(self.cfg.entry_start,  "%H:%M").time()
        e = datetime.strptime(self.cfg.entry_cutoff, "%H:%M").time()
        return s <= t <= e

    def _squareoff_time(self, ts: pd.Timestamp) -> bool:
        sq = datetime.strptime(self.cfg.squareoff, "%H:%M").time()
        return ts.time() >= sq

    def _charges(self, premium: float, qty: int) -> float:
        """Round-trip charges: entry BUY + exit SELL."""
        entry_c = _simulate_charges(premium, qty, "BUY")
        exit_c  = _simulate_charges(premium, qty, "SELL")
        return round(entry_c + exit_c, 2)

    # ── main loop ─────────────────────────────────────────────────────────────

    def run(self) -> Dict:
        dates = sorted(self.df.index.normalize().unique())
        print(f"\n🚀 Backtesting {self.cfg.symbol} | "
              f"{dates[0].date()} → {dates[-1].date()} | "
              f"Capital: ₹{self.cfg.initial_capital:,.0f}")
        print("─" * 70)

        for day in dates:
            day_str    = day.strftime("%Y-%m-%d")
            day_df     = self.df[self.df.index.normalize() == day]
            if len(day_df) < 15:
                continue

            day_start_cap   = self.capital
            trades_today    = 0
            last_trade_time = None
            open_trade      = None     # one open position at a time

            for i, (ts, row) in enumerate(day_df.iterrows()):
                # ── 1. Square off any open position at squareoff time ──────
                if open_trade and self._squareoff_time(ts):
                    cur_spot = float(row["Close"])
                    exit_premium = max(
                        open_trade["entry_premium"] + (cur_spot - open_trade["spot_entry"]) * open_trade["delta"],
                        0.5,
                    )
                    t = self._close_trade(open_trade, exit_premium, str(ts), "SQUAREOFF")
                    self.trades.append(t)
                    # Add back exit proceeds (premium received − exit charges)
                    self.capital += t.exit_premium * t.qty - _simulate_charges(t.exit_premium, t.qty, "SELL")
                    open_trade = None
                    continue

                # ── 2. Check SL / Target for open trade ───────────────────
                if open_trade:
                    cur_spot      = float(row["Close"])
                    spot_move     = cur_spot - open_trade["spot_entry"]
                    prem_move_est = spot_move * open_trade["delta"]
                    cur_premium   = max(open_trade["entry_premium"] + prem_move_est, 0.5)

                    pnl_pts = cur_premium - open_trade["entry_premium"]  # positive = profit for BUY

                    if pnl_pts <= -open_trade["sl_premium"]:
                        sl_exit_prem = max(open_trade["entry_premium"] - open_trade["sl_premium"], 0.5)
                        t = self._close_trade(open_trade, sl_exit_prem, str(ts), "SL_HIT")
                        self.trades.append(t)
                        self.capital += t.exit_premium * t.qty - _simulate_charges(t.exit_premium, t.qty, "SELL")
                        open_trade = None
                        continue

                    if pnl_pts >= open_trade["target_premium"]:
                        tgt_exit_prem = open_trade["entry_premium"] + open_trade["target_premium"]
                        t = self._close_trade(open_trade, tgt_exit_prem, str(ts), "TARGET_HIT")
                        self.trades.append(t)
                        self.capital += t.exit_premium * t.qty - _simulate_charges(t.exit_premium, t.qty, "SELL")
                        open_trade = None
                        continue

                # ── 3. Skip if already have open trade ────────────────────
                if open_trade:
                    continue

                # ── 4. Time / trade-count guards ──────────────────────────
                if not self._time_ok(ts):
                    continue
                if trades_today >= self.cfg.max_trades_per_day:
                    continue
                if last_trade_time:
                    gap = (ts - last_trade_time).total_seconds() / 60
                    if gap < self.cfg.reentry_cooldown_min:
                        continue

                # ── 5. Daily drawdown guard ───────────────────────────────
                dd_pct = (day_start_cap - self.capital) / max(day_start_cap, 1) * 100
                if dd_pct >= self.cfg.max_daily_dd_pct:
                    break   # stop trading for the day

                # ── 6. Generate signal from rolling window ─────────────────
                lookback = i + 1
                window   = max(lookback, MIN_WINDOW)
                # all data up to and including bar i  (walk-forward — no future)
                all_today_up_to_i = self.df[self.df.index <= ts].tail(window)

                sig = generate_signal_at(all_today_up_to_i, self.cfg)
                if sig is None:
                    continue

                # ── 7. Size the trade ──────────────────────────────────────
                direction   = sig["direction"]
                spot        = sig["spot"]
                atr         = sig["atr"]
                ref_date    = ts.date()
                dte         = _days_to_weekly_expiry(ref_date)
                opt_type    = "CE" if direction == "BULLISH" else "PE"

                entry_premium = _bs_atm_premium(spot, atr, dte)

                # Hard cap: premium ≤ 2% of spot (realistic ATM bound for NSE options)
                entry_premium = min(entry_premium, spot * 0.02)
                entry_premium = max(entry_premium, 15.0)

                # Risk-based lot sizing: risk at most 5% of capital on SL
                # Risk per lot = sl_premium_pts × lot_size (in premium terms via delta)
                sl_premium_pts = round(sig["sl_pts"] * 0.50, 2)   # delta ≈ 0.50 ATM
                risk_per_lot   = sl_premium_pts * LOT_SIZES.get(self.cfg.symbol.upper(), 75)
                max_risk       = self.capital * 0.05               # max 5% capital at risk

                if risk_per_lot > 0:
                    max_lots = max(1, int(max_risk / risk_per_lot))
                else:
                    max_lots = 1

                qty = min(max_lots, self.cfg.lot_multiplier) * LOT_SIZES.get(self.cfg.symbol.upper(), 75)

                # Capital check: total cost must be < 20% of available capital
                total_cost = entry_premium * qty + _simulate_charges(entry_premium, qty, "BUY")
                if total_cost > self.capital * 0.20:
                    # Scale down
                    qty = max(
                        LOT_SIZES.get(self.cfg.symbol.upper(), 75),
                        int((self.capital * 0.18) / max(entry_premium + 5, 1))
                    )
                    total_cost = entry_premium * qty + _simulate_charges(entry_premium, qty, "BUY")

                if total_cost > self.capital * 0.95 or qty <= 0:
                    continue   # not enough capital

                # Delta estimate: 0.50 for ATM
                delta_est = 0.50 if direction == "BULLISH" else -0.50

                # SL and Target in premium terms (approximated via delta)
                sl_premium  = round(sig["sl_pts"]  * abs(delta_est), 2)
                tgt_premium = round(sig["tgt_pts"] * abs(delta_est), 2)

                # ── 8. Record open trade ───────────────────────────────────
                self._trade_id += 1
                open_trade = {
                    "trade_id":      self._trade_id,
                    "date":          day_str,
                    "entry_time":    str(ts),
                    "symbol":        self.cfg.symbol,
                    "direction":     direction,
                    "option_type":   opt_type,
                    "spot_entry":    spot,
                    "entry_premium": entry_premium,
                    "strike":        round(spot / (50 if self.cfg.symbol == "NIFTY" else 100)) * (50 if self.cfg.symbol == "NIFTY" else 100),
                    "qty":           qty,
                    "delta":         delta_est,
                    "side":          "BUY",
                    "sl_premium":    sl_premium,
                    "target_premium": tgt_premium,
                    "sl_pts":        sig["sl_pts"],
                    "tgt_pts":       sig["tgt_pts"],
                    "rr_ratio":      sig["rr_ratio"],
                    "smc_score":     sig["smc_score"],
                    "atr_entry":     atr,
                    # prem_ratio: how premium moves as a fraction of spot (for squareoff est)
                    "prem_ratio":    entry_premium / max(spot, 1),
                }

                trades_today   += 1
                last_trade_time = ts
                # Deduct ONLY the entry cost (premium × qty + entry charges)
                entry_cost = entry_premium * qty + _simulate_charges(entry_premium, qty, "BUY")
                self.capital  -= entry_cost

            # ── EOD: force-close any open position ──────────────────────────
            if open_trade:
                last_row     = day_df.iloc[-1]
                cur_spot     = float(last_row["Close"])
                exit_premium = max(
                    open_trade["entry_premium"] + (cur_spot - open_trade["spot_entry"]) * open_trade["delta"],
                    0.5,
                )
                t = self._close_trade(open_trade, exit_premium, str(day_df.index[-1]), "EOD_CLOSE")
                self.trades.append(t)
                self.capital += t.exit_premium * t.qty - _simulate_charges(t.exit_premium, t.qty, "SELL")
                open_trade = None

            # ── Equity curve snapshot ──────────────────────────────────────
            self.peak_capital = max(self.peak_capital, self.capital)
            day_pnl = self.capital - day_start_cap
            self.equity_curve.append({
                "date":        day_str,
                "equity":      round(self.capital, 2),
                "day_pnl":     round(day_pnl, 2),
                "peak":        round(self.peak_capital, 2),
                "drawdown":    round(self.capital - self.peak_capital, 2),
            })

            status = "🟢" if day_pnl >= 0 else "🔴"
            day_trades = [t for t in self.trades if t.date == day_str]
            print(f"  {status} {day_str} | P&L: ₹{day_pnl:+,.0f} | "
                  f"Equity: ₹{self.capital:,.0f} | Trades: {len(day_trades)}")

        return self._build_report()

    # ── trade closer ──────────────────────────────────────────────────────────

    def _close_trade(self, ot: Dict, exit_premium: float, exit_time: str, reason: str) -> Trade:
        ep    = float(ot["entry_premium"])
        xp    = round(float(exit_premium), 2)
        qty   = int(ot["qty"])

        # Net P&L = (exit - entry) × qty − round-trip charges
        gross_pnl = (xp - ep) * qty          # positive = profit for BUY
        entry_charges = _simulate_charges(ep, qty, "BUY")
        exit_charges  = _simulate_charges(xp, qty, "SELL")
        total_charges = entry_charges + exit_charges
        net_pnl       = round(gross_pnl - total_charges, 2)

        return Trade(
            trade_id      = ot["trade_id"],
            date          = ot["date"],
            entry_time    = ot["entry_time"],
            exit_time     = exit_time,
            symbol        = ot["symbol"],
            direction     = ot["direction"],
            option_type   = ot["option_type"],
            strike        = ot["strike"],
            spot_at_entry = ot["spot_entry"],
            entry_premium = ep,
            exit_premium  = xp,
            qty           = qty,
            gross_pnl     = round(gross_pnl, 2),
            charges       = round(total_charges, 2),
            net_pnl       = net_pnl,
            exit_reason   = reason,
            smc_score     = ot["smc_score"],
            rr_ratio      = ot["rr_ratio"],
            sl_pts        = ot["sl_pts"],
            target_pts    = ot["tgt_pts"],
            atr_at_entry  = ot["atr_entry"],
            win           = net_pnl > 0,
        )

    # ── report builder ────────────────────────────────────────────────────────

    def _build_report(self) -> Dict:
        trades  = self.trades
        closed  = [t for t in trades]
        winners = [t for t in closed if t.win]
        losers  = [t for t in closed if not t.win]

        total_pnl    = sum(t.net_pnl for t in closed)
        total_charges = sum(t.charges for t in closed)
        win_rate     = len(winners) / len(closed) * 100 if closed else 0
        avg_win      = sum(t.net_pnl for t in winners) / len(winners) if winners else 0
        avg_loss     = sum(t.net_pnl for t in losers)  / len(losers)  if losers  else 0
        profit_factor = abs(sum(t.net_pnl for t in winners)) / max(abs(sum(t.net_pnl for t in losers)), 1)
        expectancy   = (win_rate / 100 * avg_win) + ((1 - win_rate / 100) * avg_loss)

        # Drawdown
        equities = [e["equity"] for e in self.equity_curve]
        peak     = self.cfg.initial_capital
        max_dd   = 0.0
        max_dd_pct = 0.0
        for eq in equities:
            peak   = max(peak, eq)
            dd     = eq - peak
            dd_pct = dd / peak * 100
            if dd < max_dd:
                max_dd     = dd
                max_dd_pct = dd_pct

        # Sharpe (daily returns)
        day_pnls = [e["day_pnl"] for e in self.equity_curve]
        if len(day_pnls) > 1:
            daily_ret = np.array(day_pnls) / self.cfg.initial_capital
            sharpe    = round(float(daily_ret.mean() / (daily_ret.std() + 1e-10) * math.sqrt(252)), 2)
        else:
            sharpe = 0.0

        # By exit reason
        reason_counts = {}
        for t in closed:
            reason_counts[t.exit_reason] = reason_counts.get(t.exit_reason, 0) + 1

        # By direction
        bull_trades = [t for t in closed if t.direction == "BULLISH"]
        bear_trades = [t for t in closed if t.direction == "BEARISH"]
        bull_win = sum(1 for t in bull_trades if t.win)
        bear_win = sum(1 for t in bear_trades if t.win)

        return {
            "summary": {
                "symbol":           self.cfg.symbol,
                "period_start":     self.equity_curve[0]["date"]  if self.equity_curve else "",
                "period_end":       self.equity_curve[-1]["date"] if self.equity_curve else "",
                "trading_days":     len(self.equity_curve),
                "initial_capital":  self.cfg.initial_capital,
                "final_capital":    round(self.capital, 2),
                "total_net_pnl":    round(total_pnl, 2),
                "total_return_pct": round((self.capital - self.cfg.initial_capital) / self.cfg.initial_capital * 100, 2),
                "total_charges":    round(total_charges, 2),
            },
            "trade_stats": {
                "total_trades":    len(closed),
                "winners":         len(winners),
                "losers":          len(losers),
                "win_rate_pct":    round(win_rate, 1),
                "avg_win":         round(avg_win, 2),
                "avg_loss":        round(avg_loss, 2),
                "profit_factor":   round(profit_factor, 2),
                "expectancy":      round(expectancy, 2),
                "sharpe_ratio":    sharpe,
                "max_drawdown":    round(max_dd, 2),
                "max_dd_pct":      round(max_dd_pct, 2),
                "exit_reasons":    reason_counts,
                "bullish_trades":  len(bull_trades),
                "bullish_win_rate": round(bull_win / max(len(bull_trades), 1) * 100, 1),
                "bearish_trades":  len(bear_trades),
                "bearish_win_rate": round(bear_win / max(len(bear_trades), 1) * 100, 1),
                "avg_smc_score":   round(sum(abs(t.smc_score) for t in closed) / max(len(closed), 1), 1),
                "avg_rr_ratio":    round(sum(t.rr_ratio for t in closed) / max(len(closed), 1), 2),
            },
            "config":       asdict(self.cfg),
            "equity_curve": self.equity_curve,
            "trades":       [asdict(t) for t in closed],
        }


# ══════════════════════════════════════════════════════════════════════════════
# CLI Runner
# ══════════════════════════════════════════════════════════════════════════════

def print_report(report: Dict):
    s  = report["summary"]
    ts = report["trade_stats"]
    print("\n" + "═" * 70)
    print(f"  BACKTEST RESULTS — {s['symbol']}  |  {s['period_start']} → {s['period_end']}")
    print("═" * 70)
    print(f"\n  💰 Capital:     ₹{s['initial_capital']:>10,.2f}  →  ₹{s['final_capital']:>10,.2f}")
    print(f"  📈 Net P&L:     ₹{s['total_net_pnl']:>+10,.2f}  ({s['total_return_pct']:+.2f}%)")
    print(f"  🏦 Charges:     ₹{s['total_charges']:>10,.2f}")
    print(f"\n  📊 Trades:       {ts['total_trades']}  |  Wins: {ts['winners']}  |  Losses: {ts['losers']}")
    print(f"  🎯 Win Rate:     {ts['win_rate_pct']:.1f}%")
    print(f"  💵 Avg Win:      ₹{ts['avg_win']:+,.2f}  |  Avg Loss: ₹{ts['avg_loss']:+,.2f}")
    print(f"  📐 Profit Factor: {ts['profit_factor']:.2f}x")
    print(f"  📉 Max Drawdown: ₹{ts['max_drawdown']:,.2f} ({ts['max_dd_pct']:.1f}%)")
    print(f"  📊 Sharpe Ratio: {ts['sharpe_ratio']:.2f}")
    print(f"  🏗️  Avg SMC Score: {ts['avg_smc_score']:.1f}")
    print(f"  ⚖️  Avg R:R:       1:{ts['avg_rr_ratio']:.2f}")
    print(f"\n  ↑ Bullish: {ts['bullish_trades']} trades, win rate {ts['bullish_win_rate']}%")
    print(f"  ↓ Bearish: {ts['bearish_trades']} trades, win rate {ts['bearish_win_rate']}%")
    print(f"\n  Exit Reasons: {ts['exit_reasons']}")
    print("═" * 70)


def run_backtest(symbol: str = "NIFTY", months: int = 2,
                 capital: float = 30_000.0, save: bool = True,
                 force_synthetic: bool = False) -> Dict:
    """Main entry point. Returns full report dict."""
    cfg = BacktestConfig(symbol=symbol.upper(), months=months, initial_capital=capital)

    # Try to load config from trading_config.json
    cfg_path = Path(__file__).parent / "trading_config.json"
    if cfg_path.exists():
        try:
            tc = json.loads(cfg_path.read_text())
            cfg.max_trades_per_day   = tc.get("max_trades_per_day", cfg.max_trades_per_day)
            cfg.reentry_cooldown_min = tc.get("reentry_cooldown_minutes", cfg.reentry_cooldown_min)
            cfg.min_smc_score        = tc.get("min_smc_score", cfg.min_smc_score)
            cfg.min_win_rate_pct     = tc.get("min_pattern_win_rate_pct", cfg.min_win_rate_pct)
            cfg.atr_sl_multiplier    = tc.get("atr_sl_multiplier", cfg.atr_sl_multiplier)
            cfg.atr_tgt_multiplier   = tc.get("atr_target_multiplier", cfg.atr_tgt_multiplier)
            cfg.min_rr_ratio         = tc.get("min_rr_ratio", cfg.min_rr_ratio)
            cfg.max_daily_dd_pct     = tc.get("max_daily_drawdown_pct", cfg.max_daily_dd_pct)
            cfg.entry_start          = tc.get("entry_start_time", cfg.entry_start)
            cfg.entry_cutoff         = tc.get("entry_cutoff_time", cfg.entry_cutoff)
            cfg.squareoff            = tc.get("squareoff_time", cfg.squareoff)
            cfg.lot_multiplier       = tc.get("lot_size_multiplier", cfg.lot_multiplier)
            cfg.initial_capital      = tc.get("virtual_capital", capital)
        except Exception as e:
            print(f"⚠️ Could not read trading_config.json: {e}")

    # Fetch data via multi-source provider
    from backtest_data import get_backtest_data
    df, data_source = get_backtest_data(symbol, months, force_synthetic=force_synthetic)

    if df.empty or len(df) < 100:
        raise RuntimeError("Insufficient data to run backtest (< 100 bars).")

    print(f"\n📊 Data source: {data_source}")
    if data_source == "SYNTHETIC":
        print("   ⚠️  SYNTHETIC DATA — Use for system testing only, not strategy research.")
        print("   ⚠️  Run again when yfinance rate-limit clears for real results.\n")

    # Run backtest
    bt     = Backtester(df, cfg)
    report = bt.run()
    report["data_source"] = data_source

    # Save results
    if save:
        out_dir = Path(__file__).parent / "data" / "backtest_results"
        out_dir.mkdir(parents=True, exist_ok=True)
        ts_str  = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = out_dir / f"backtest_{symbol}_{months}m_{data_source[:4]}_{ts_str}.json"
        out_path.write_text(json.dumps(report, indent=2, default=str))
        print(f"\n💾 Report saved → {out_path}")

    print_report(report)
    return report


# ══════════════════════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NSE Options Strategy Backtester")
    parser.add_argument("--symbol",  default="NIFTY",    help="NIFTY or BANKNIFTY")
    parser.add_argument("--months",  default=2, type=int, help="Months of history to backtest")
    parser.add_argument("--capital", default=30000.0, type=float, help="Starting capital")
    parser.add_argument("--no-save", action="store_true", help="Don't save results to disk")
    args = parser.parse_args()

    run_backtest(symbol=args.symbol, months=args.months,
                 capital=args.capital, save=not args.no_save)
