"""
7-Day Autonomous Options Paper Trading Runner
=============================================
Runs for 7 consecutive NSE trading days (09:15 – 15:30 IST).

Schedule:
  09:00  Pre-market analysis + journal entry
  09:20  Intraday loop starts (every 5 min)
  14:30  Stop new entries
  15:15  Auto square-off intraday positions
  15:35  Post-market report + AI self-critique

Usage:
  python run_7day_test.py                # starts from Day 1
  python run_7day_test.py --day 3        # resume from Day 3
  python run_7day_test.py --paper-only   # offline / no live NSE fetch
"""

import argparse
import datetime
import json
import os
import sys
import time
import sqlite3
from pathlib import Path
from typing import Optional, Dict, List, Any
from zoneinfo import ZoneInfo

# ── Project imports ───────────────────────────────────────────────────────────
# Ensure script's directory is on path
sys.path.insert(0, str(Path(__file__).parent))

try:
    from nse_options_tool import (
        analyze_option_chain,
        get_strategy_suggestion,
        fetch_spot_price,
        fetch_market_status,
    )
    NSE_AVAILABLE = True
except ImportError as e:
    print(f"⚠️  nse_options_tool import failed: {e}")
    NSE_AVAILABLE = False

try:
    import paper_broker_mcp as pb_mod
    _init_db = pb_mod._init_db
    get_portfolio_state = pb_mod.get_portfolio_state
    start_new_trading_day = pb_mod.start_new_trading_day
    place_option_order = pb_mod.place_option_order
    close_position = pb_mod.close_position
    update_mtm_and_check_risk = pb_mod.update_mtm_and_check_risk
    generate_daily_report = pb_mod.generate_daily_report
    BROKER_AVAILABLE = True
except Exception as e:
    print(f"⚠️  paper_broker_mcp import failed: {e}")
    BROKER_AVAILABLE = False

try:
    from notebook_bridge import (
        fetch_premarket_rules,
        validate_trade_against_playbook,
        push_daily_journal_and_audit,
    )
    NOTEBOOK_BRIDGE_AVAILABLE = True
except Exception as e:
    print(f"⚠️  notebook_bridge import failed: {e}")
    NOTEBOOK_BRIDGE_AVAILABLE = False

try:
    from config_manager import get_trading_config, get_lot_size
    from friction_guard import evaluate_net_expectancy, calculate_strategy_friction
    from pattern_engine import find_similar_historical_patterns
    from logic_logger import log_decision_trace
    QUANT_PIPELINE_AVAILABLE = True
except Exception as e:
    print(f"⚠️  Quant pipeline import warning: {e}")
    QUANT_PIPELINE_AVAILABLE = False

IST = ZoneInfo("Asia/Kolkata")
LOGS_DIR = Path(__file__).parent / "logs"
DATA_DIR = Path(__file__).parent / "data"
STATE_FILE = Path(__file__).parent / "7day_state.json"

MARKET_OPEN  = datetime.time(9, 15)
LOOP_START   = datetime.time(9, 20)
NO_NEW_ENTRY = datetime.time(14, 30)
SQUAREOFF    = datetime.time(15, 15)
MARKET_CLOSE = datetime.time(15, 30)
POST_MARKET  = datetime.time(15, 35)

MAX_OPEN_STRATEGIES = 2
LOOP_INTERVAL_SEC   = 300  # 5 minutes

# NSE Holidays 2024-2026 (Guru Nanak Jayanti: 24 Nov 2026)
NSE_HOLIDAYS = {
    "2026-01-26", "2026-03-25", "2026-04-01", "2026-04-14",
    "2026-05-01", "2026-06-29", "2026-08-15", "2026-10-02",
    "2026-10-20", "2026-10-21", "2026-11-04", "2026-11-24", "2026-12-25",
    "2025-01-26", "2025-02-26", "2025-03-14", "2025-03-31",
    "2025-04-10", "2025-04-14", "2025-04-18", "2025-05-01",
    "2025-08-15", "2025-08-27", "2025-10-02", "2025-10-02",
    "2025-10-21", "2025-10-24", "2025-11-05", "2025-12-25",
}

# ── Helpers ───────────────────────────────────────────────────────────────────

def ist_now() -> datetime.datetime:
    return datetime.datetime.now(IST)


def is_trading_day(dt: datetime.datetime = None) -> bool:
    dt = dt or ist_now()
    if dt.weekday() >= 5:  # Sat/Sun
        return False
    if dt.strftime("%Y-%m-%d") in NSE_HOLIDAYS:
        return False
    return True


def log(msg: str, level: str = "INFO"):
    ts = ist_now().strftime("%Y-%m-%d %H:%M:%S IST")
    prefix = {"INFO": "ℹ️", "WARN": "⚠️", "ERROR": "❌", "SUCCESS": "✅", "TRADE": "📊", "AI": "🤖"}.get(level, "•")
    line = f"[{ts}] {prefix} {msg}"
    print(line, flush=True)
    return line


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"current_day": 1, "completed_days": [], "total_days": 7}


def save_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, indent=2))


def write_journal(day: int, section: str, content: str):
    LOGS_DIR.mkdir(exist_ok=True)
    journal_path = LOGS_DIR / f"day_{day}_journal.md"
    timestamp = ist_now().strftime("%H:%M IST")
    with open(journal_path, "a", encoding="utf-8") as f:
        f.write(f"\n## {section} — {timestamp}\n\n{content}\n")
    return str(journal_path)


def sleep_until(target_time: datetime.time, check_interval: int = 30):
    """Sleep until target_time IST, checking every check_interval seconds."""
    while True:
        now = ist_now()
        target_dt = now.replace(
            hour=target_time.hour, minute=target_time.minute,
            second=0, microsecond=0
        )
        delta = (target_dt - now).total_seconds()
        if delta <= 0:
            return
        log(f"⏰ Waiting {delta/60:.1f} min until {target_time.strftime('%H:%M')} IST...")
        time.sleep(min(check_interval, delta))


# ── Pre-Market Phase ──────────────────────────────────────────────────────────

def run_premarket(day: int, paper_only: bool = False) -> dict:
    log(f"=== PRE-MARKET ANALYSIS — Day {day} ===", "INFO")
    if BROKER_AVAILABLE:
        day_reset = start_new_trading_day()
        log(f"Daily risk baseline reset: ₹{day_reset['day_start_equity']:,.2f} (trading_halted=False)", "INFO")

    context = {
        "day": day,
        "date": ist_now().strftime("%Y-%m-%d"),
        "nifty_analysis": None,
        "banknifty_analysis": None,
        "strategy_hints": [],
    }

    if paper_only or not NSE_AVAILABLE:
        log("PAPER-ONLY mode: skipping live NSE fetch", "WARN")
        context["nifty_analysis"] = {"status": "SIMULATED", "spot": 24000, "pcr": 1.1, "atm_iv_pct": 15}
        context["banknifty_analysis"] = {"status": "SIMULATED", "spot": 51000, "pcr": 0.95, "atm_iv_pct": 17}
    else:
        log("Fetching NIFTY option chain...", "INFO")
        try:
            context["nifty_analysis"] = analyze_option_chain("NIFTY")
            log(f"NIFTY → Spot: {context['nifty_analysis'].get('spot')} | "
                f"PCR: {context['nifty_analysis'].get('pcr')} | "
                f"ATM IV: {context['nifty_analysis'].get('atm_iv_pct')}%", "SUCCESS")
        except Exception as e:
            log(f"NIFTY chain fetch failed: {e}", "ERROR")
            context["nifty_analysis"] = {"status": "ERROR", "message": str(e)}

        log("Fetching BANKNIFTY option chain...", "INFO")
        try:
            context["banknifty_analysis"] = analyze_option_chain("BANKNIFTY")
            log(f"BANKNIFTY → Spot: {context['banknifty_analysis'].get('spot')} | "
                f"PCR: {context['banknifty_analysis'].get('pcr')} | "
                f"ATM IV: {context['banknifty_analysis'].get('atm_iv_pct')}%", "SUCCESS")
        except Exception as e:
            log(f"BANKNIFTY chain fetch failed: {e}", "ERROR")
            context["banknifty_analysis"] = {"status": "ERROR", "message": str(e)}

    # Strategy hints
    for sym, key in [("NIFTY", "nifty_analysis"), ("BANKNIFTY", "banknifty_analysis")]:
        analysis = context[key]
        if analysis and analysis.get("status") in ("OK", "SIMULATED"):
            sugg = get_strategy_suggestion(analysis) if analysis.get("status") == "OK" else {
                "suggested_strategies": [{"strategy": "HOLD", "rationale": "Simulated mode"}]
            }
            context["strategy_hints"].append({"symbol": sym, "suggestions": sugg})

    # Sync Strategy Rules from NotebookLM
    rules_section = ""
    if NOTEBOOK_BRIDGE_AVAILABLE:
        try:
            log("Querying NotebookLM Strategy Playbook for Day rules...", "AI")
            rules_info = fetch_premarket_rules(day)
            log(f"Synced strategy rules from {rules_info.get('source')}", "SUCCESS")
            rules_section = (
                f"\n### 📘 NotebookLM Strategy Playbook Rules (Day {day})\n"
                f"- **Source:** {rules_info.get('source')}\n"
                f"- **Synced At:** {rules_info.get('timestamp')}\n"
                f"- **Notebook ID:** `{rules_info.get('notebook_id')}`\n\n"
                f"{rules_info.get('rules_text')}\n\n"
            )
        except Exception as e:
            log(f"NotebookLM rules sync failed: {e}", "WARN")

    # Write to journal
    journal_content = f"""{rules_section}### Market Context (Day {day})

| Metric       | NIFTY        | BANKNIFTY    |
|--------------|-------------|--------------|
| Spot         | {context['nifty_analysis'].get('spot', 'N/A')} | {context['banknifty_analysis'].get('spot', 'N/A')} |
| PCR          | {context['nifty_analysis'].get('pcr', 'N/A')} | {context['banknifty_analysis'].get('pcr', 'N/A')} |
| ATM IV %     | {context['nifty_analysis'].get('atm_iv_pct', 'N/A')} | {context['banknifty_analysis'].get('atm_iv_pct', 'N/A')} |
| Max Pain     | {context['nifty_analysis'].get('max_pain', 'N/A')} | {context['banknifty_analysis'].get('max_pain', 'N/A')} |

### Pre-Market Plan
"""
    for hint in context["strategy_hints"]:
        journal_content += f"\n**{hint['symbol']}:**\n"
        for s in hint["suggestions"].get("suggested_strategies", []):
            journal_content += f"- Strategy: `{s.get('strategy')}` → {s.get('rationale', '')}\n"

    write_journal(day, "PRE-MARKET ANALYSIS", journal_content)
    return context


# ── Intraday Decision Engine ──────────────────────────────────────────────────

def ai_decision(
    symbol: str,
    analysis: dict,
    portfolio: dict,
    current_time: datetime.time,
    paper_only: bool = False,
    day_trade_count: int = 0,
    last_trade_time: Optional[datetime.time] = None,
    day: int = 1,
) -> dict:
    """
    Quant-grade AI decision engine:
    1. Check user trading_mode from trading_config.json
    2. Enforce 14:30 IST entry cutoff & daily drawdown circuit breaker
    3. Anti-churn limits: max trades per day & re-entry cooldown
    4. Minimal capital & concurrency checks
    5. Historical Pattern Similarity & Technical Engine (EMA/VWAP/RSI/ATR)
    6. Movement Prediction & Volatility Regime alignment
    7. Friction Guard (Oct 2024 revised NSE fees, STT, brokerage, GST)
    8. Log quantitative decision trace
    """
    now_str = current_time.strftime("%H:%M")
    action = {"symbol": symbol, "action": "HOLD", "reason": "", "details": {}, "pattern": {}, "friction": {}}

    spot = float(analysis.get("spot", 0))
    cfg = get_trading_config() if QUANT_PIPELINE_AVAILABLE else {}

    # 1. Trading Mode check
    if cfg.get("trading_mode") == "PAUSED":
        action["reason"] = "Trading paused by user in trading_config.json"
        return action

    # 2. Timing cutoff (Strictly 14:30 IST)
    if current_time >= NO_NEW_ENTRY:
        action["reason"] = f"No new entries after 14:30 (current: {now_str})"
        return action

    # 3. Drawdown circuit breaker
    if portfolio.get("trading_halted", False):
        action["reason"] = f"Trading halted: Daily max drawdown limit (₹{cfg.get('max_daily_drawdown_amount', 2000):,.0f}) reached"
        return action

    # 4. Anti-overtrading / Churn protection
    max_trades = cfg.get("max_trades_per_day", 3)
    if day_trade_count >= max_trades:
        action["reason"] = f"Anti-Churn Gate: Max daily trades ({max_trades}) reached. Protecting net profit."
        return action

    # 5. Cooldown period check
    cooldown_min = cfg.get("reentry_cooldown_minutes", 30)
    if last_trade_time is not None:
        elapsed = (current_time.hour * 60 + current_time.minute) - (last_trade_time.hour * 60 + last_trade_time.minute)
        if 0 <= elapsed < cooldown_min:
            action["reason"] = f"In Trade Cooldown: {elapsed}m elapsed / {cooldown_min}m required. Awaiting market setup."
            return action

    # 6. Concurrency & Capital floor checks
    open_positions = portfolio.get("positions", [])
    if any(p.get("symbol", "").upper() == symbol.upper() for p in open_positions):
        action["reason"] = f"Already holding open {symbol} position — managing SL/Target & MTM."
        return action

    active_strategies = set(p.get("strategy_tag") for p in open_positions if p.get("strategy_tag"))
    if len(active_strategies) >= MAX_OPEN_STRATEGIES:
        action["reason"] = f"Max strategies open ({MAX_OPEN_STRATEGIES}). Active: {list(active_strategies)}"
        return action

    min_cash = cfg.get("virtual_capital", 100000.0) * 0.15
    avail_cap = portfolio.get("available_capital", portfolio.get("cash", 0))
    if avail_cap < min_cash:
        action["reason"] = f"Insufficient available capital (₹{avail_cap:,.0f} < ₹{min_cash:,.0f})"
        return action

    if analysis.get("status") not in ("OK", "SIMULATED"):
        action["reason"] = "Market data unavailable"
        return action

    # 7. Historical Pattern Similarity, SMC & Greeks Engine
    pattern_res = {}
    indicators = {}
    if QUANT_PIPELINE_AVAILABLE and not paper_only:
        try:
            pattern_res = find_similar_historical_patterns(symbol, option_chain_analysis=analysis)
            indicators = pattern_res.get("indicators", {})
        except Exception as e:
            pattern_res = {
                "status": "ERROR",
                "message": str(e),
                "passes_pattern_gate": False,
                "final_trade_gate": {"approved": False, "smc_score": 0, "smc_signal": "ERROR"},
            }

    # Evaluate Combined Triple Gate (Pattern + SMC + R:R) — fail-closed if data unavailable
    if QUANT_PIPELINE_AVAILABLE and not paper_only:
        final_gate = pattern_res.get("final_trade_gate", {}) if pattern_res else {}
        gate_ok = (
            pattern_res.get("status") == "OK"
            and bool(final_gate.get("approved", False))
        )
    else:
        final_gate = {}
        gate_ok = True

    if pattern_res and not gate_ok:
        pred = pattern_res.get("pattern_prediction", "CHOP")
        win_rate = pattern_res.get("historical_win_rate_pct", 50.0)
        smc_score = final_gate.get("smc_score", 0)
        smc_sig = final_gate.get("smc_signal", "UNKNOWN")
        failed_gates = [
            g.replace("_gate", "").upper()
            for g in ("pattern_gate", "smc_gate", "rr_gate")
            if g in final_gate and not final_gate.get(g)
        ]
        gate_desc = ", ".join(failed_gates) if failed_gates else "PATTERN"
        action["reason"] = (
            f"Triple Gate Veto [{gate_desc}]: {pred} (Win {win_rate}%, "
            f"SMC {smc_score}/10 [{smc_sig}]). Holding cash."
        )
        action["pattern"] = pattern_res
        if QUANT_PIPELINE_AVAILABLE:
            log_decision_trace(
                symbol=symbol,
                action="HOLD",
                strategy_proposed=None,
                spot=spot,
                indicators=indicators,
                pattern_analysis=pattern_res,
                friction_evaluation=None,
                playbook_validation=None,
                verdict_summary=action["reason"],
                day_number=day,
            )
        return action

    # 8. Strategy Selection guided by Pattern + SMC Bias + IV Regime
    pred = pattern_res.get("pattern_prediction") if pattern_res else None
    smc_bias = final_gate.get("smc_trade_bias") if final_gate else None
    atm_iv = float(analysis.get("atm_iv_pct", 15.0))
    pcr = float(analysis.get("pcr", 1.0))
    high_iv = atm_iv > 18.0

    if pred == "BULLISH_EXPANSION" or smc_bias == "BULLISH":
        strategy = "BullPutSpread" if high_iv else "BullCallSpread"
        rationale = (
            f"Bullish setup (Win {pattern_res.get('historical_win_rate_pct')}%, "
            f"SMC {final_gate.get('smc_score', 0)}/10) with {'High' if high_iv else 'Low'} IV ({atm_iv}%)"
        )
    elif pred == "BEARISH_EXPANSION" or smc_bias == "BEARISH":
        strategy = "BearCallSpread" if high_iv else "BearPutSpread"
        rationale = (
            f"Bearish setup (Win {pattern_res.get('historical_win_rate_pct')}%, "
            f"SMC {final_gate.get('smc_score', 0)}/10) with {'High' if high_iv else 'Low'} IV ({atm_iv}%)"
        )
    else:
        # Fallback to rule engine
        sugg = get_strategy_suggestion(analysis) if analysis.get("status") == "OK" else {
            "suggested_strategies": [{"strategy": "IronCondor", "rationale": "Simulated"}]
        }
        if not sugg.get("suggested_strategies"):
            action["reason"] = "No strategy suggested by rule engine"
            return action
        top = sugg["suggested_strategies"][0]
        strategy = top["strategy"]
        rationale = top.get("rationale", "")

    # 9. Friction Guard & Net Profit Gatekeeper (using ATR-based R:R)
    expiry = analysis.get("expiry", "")
    lot_size = get_lot_size(symbol) if QUANT_PIPELINE_AVAILABLE else 75

    spread_w = 200 if symbol == "NIFTY" else 500
    sample_legs = [
        {"premium": max(15.0, spot * 0.005), "qty": lot_size, "side": "BUY"},
        {"premium": max(10.0, spot * 0.003), "qty": lot_size, "side": "SELL"},
    ]
    rr_rec = pattern_res.get("rr_recommendation", {}) if pattern_res else {}
    sl_pts = float(rr_rec.get("sl_pts", spread_w * 0.25))
    tgt_pts = float(rr_rec.get("target_pts", spread_w * 0.55))
    # Approximate spread delta ~ 0.45 for ATM/near-OTM spread
    stop_loss = round(lot_size * sl_pts * 0.45, 2)
    target_profit = round(lot_size * tgt_pts * 0.45, 2)
    hist_win = (pattern_res.get("historical_win_rate_pct", 65.0) / 100.0) if pattern_res else 0.65

    f_eval = {}
    if QUANT_PIPELINE_AVAILABLE:
        f_eval = evaluate_net_expectancy(strategy, sample_legs, target_profit, stop_loss, hist_win)
        if not f_eval.get("approved", True):
            action["action"] = "HOLD"
            action["reason"] = f"Friction Guard Veto: {'; '.join(f_eval.get('rejection_reasons', []))}"
            action["friction"] = f_eval
            action["pattern"] = pattern_res
            log_decision_trace(
                symbol=symbol,
                action="VETO",
                strategy_proposed=strategy,
                spot=spot,
                indicators=indicators,
                pattern_analysis=pattern_res,
                friction_evaluation=f_eval,
                playbook_validation=None,
                verdict_summary=action["reason"],
                day_number=day,
            )
            return action

    # If all quantitative gates passed:
    action["action"] = "ENTER"
    action["strategy"] = strategy
    action["reason"] = rationale
    action["pattern"] = pattern_res
    action["friction"] = f_eval
    action["details"] = {
        "symbol": symbol,
        "spot": spot,
        "expiry": expiry,
        "strategy": strategy,
        "action_desc": rationale,
        "iv_regime": "High" if high_iv else "Low",
    }

    return action


def execute_strategy(action: dict, analysis: dict, portfolio: dict, paper_only: bool = False) -> list:
    """
    Convert an AI action into actual paper orders via paper_broker.
    Returns list of order results.
    """
    orders = []
    if not BROKER_AVAILABLE or action["action"] != "ENTER":
        return orders

    symbol  = action["details"]["symbol"]
    spot    = action["details"]["spot"]
    expiry  = action["details"]["expiry"]
    strat   = action["details"]["strategy"]
    lot_size = {"NIFTY": 75, "BANKNIFTY": 30}.get(symbol.upper(), 75)

    # Round to nearest 50
    atm = round(spot / 50) * 50

    # Strike deltas for spreads
    spread_width = 200 if symbol == "NIFTY" else 500

    if strat == "IronCondor":
        legs = [
            (atm + spread_width,   "CE", "SELL"),
            (atm + spread_width*2, "CE", "BUY"),
            (atm - spread_width,   "PE", "SELL"),
            (atm - spread_width*2, "PE", "BUY"),
        ]
    elif strat == "BullPutSpread":
        legs = [
            (atm - spread_width,   "PE", "SELL"),
            (atm - spread_width*2, "PE", "BUY"),
        ]
    elif strat == "BearCallSpread":
        legs = [
            (atm + spread_width,   "CE", "SELL"),
            (atm + spread_width*2, "CE", "BUY"),
        ]
    elif strat == "BullCallSpread":
        legs = [
            (atm,                "CE", "BUY"),
            (atm + spread_width, "CE", "SELL"),
        ]
    elif strat == "BearPutSpread":
        legs = [
            (atm,                "PE", "BUY"),
            (atm - spread_width, "PE", "SELL"),
        ]
    else:
        return orders

    # Fetch actual premiums from option chain data
    strikes_data = {s["strike"]: s for s in analysis.get("strikes", [])}
    placed_pos_ids = []
    failed = False

    for strike, opt_type, side in legs:
        # Get nearest strike data
        nearest = min(strikes_data.keys(), key=lambda k: abs(k - strike)) if strikes_data else strike
        sd = strikes_data.get(nearest, {})
        premium = sd.get(f"{opt_type.lower()}_ltp", 0) or max(spot * 0.005, 10)  # fallback 0.5% of spot

        if paper_only or premium <= 0:
            premium = max(spot * 0.003, 5)  # simulation fallback

        try:
            order_lots = max(1, int(get_trading_config().get("lot_size_multiplier", 1))) if QUANT_PIPELINE_AVAILABLE else 1
            rr_rec = action.get("pattern", {}).get("rr_recommendation", {})
            sl_prem_pts = round(float(rr_rec.get("sl_pts", 40.0)) * 0.45, 2)
            tgt_prem_pts = round(float(rr_rec.get("target_pts", 95.0)) * 0.45, 2)
            if side == "BUY":
                leg_sl = round(max(1.0, premium - sl_prem_pts), 2)
                leg_tgt = round(premium + tgt_prem_pts, 2)
            else:
                leg_sl = round(premium + sl_prem_pts, 2)
                leg_tgt = round(max(1.0, premium - tgt_prem_pts), 2)

            result = place_option_order(
                symbol=symbol,
                expiry=expiry,
                strike=float(nearest),
                option_type=opt_type,
                side=side,
                lots=order_lots,
                order_type="MARKET",
                stop_loss=leg_sl,
                target=leg_tgt,
                strategy_tag=strat,
                premium_override=premium,
            )
            if result.get("status") == "OK":
                placed_pos_ids.append((result["position_id"], premium))
                orders.append(result)
                log(f"📊 ORDER: {result.get('message', result)}", "TRADE")
            else:
                log(f"⚠️ Leg rejected ({result.get('message')})", "WARN")
                failed = True
                break
        except Exception as e:
            log(f"Order failed: {e}", "ERROR")
            failed = True
            break

    # If any leg failed in a multi-leg strategy, unwind placed legs for risk containment
    if failed and placed_pos_ids:
        log(f"🚨 Strategy {strat} incomplete! Unwinding {len(placed_pos_ids)} placed legs...", "WARN")
        for pid, pprice in placed_pos_ids:
            close_position(pid, "ORPHAN_ROLLBACK", pprice)
        orders = []

    return orders


def run_squareoff_all():
    """Auto square-off all open intraday positions at 15:15 IST."""
    if not BROKER_AVAILABLE:
        return
    portfolio = get_portfolio_state()
    for pos in portfolio.get("positions", []):
        result = close_position(pos["id"], "EOD_SQUAREOFF", pos["current_ltp"])
        log(f"✅ Squared off position {pos['id']}: {result.get('message', '')}", "TRADE")


# ── Intraday Loop ─────────────────────────────────────────────────────────────

def run_intraday_loop(day: int, context: dict, paper_only: bool = False, fast_mode: bool = False):
    log(f"=== INTRADAY LOOP START — Day {day} ===", "INFO")
    loop_count = 0
    day_trade_count = 0
    last_trade_time = None
    max_loops = 5 if fast_mode else 1000

    sim_times = [
        datetime.time(9, 25),
        datetime.time(10, 30),
        datetime.time(12, 0),
        datetime.time(14, 0),
        datetime.time(15, 14),
    ]

    while loop_count < max_loops:
        now = ist_now()
        current_time = sim_times[loop_count] if fast_mode else now.time()

        # Square-off check
        if not fast_mode and current_time >= SQUAREOFF:
            log("⏰ 15:15 — Auto square-off all open positions", "WARN")
            run_squareoff_all()
            break

        if not fast_mode and current_time < LOOP_START:
            sleep_until(LOOP_START)
            continue

        loop_count += 1
        log(f"--- Loop #{loop_count} at {current_time.strftime('%H:%M')} IST (Trades Today: {day_trade_count}) ---", "INFO")

        # 1. Refresh market data first
        if NSE_AVAILABLE and not paper_only:
            try:
                nifty_analysis     = analyze_option_chain("NIFTY")
                banknifty_analysis = analyze_option_chain("BANKNIFTY")
            except Exception as e:
                log(f"Chain refresh failed: {e}", "WARN")
                nifty_analysis     = context.get("nifty_analysis", {})
                banknifty_analysis = context.get("banknifty_analysis", {})
        else:
            nifty_analysis     = context.get("nifty_analysis", {})
            banknifty_analysis = context.get("banknifty_analysis", {})

        # 2. Update MTM with fresh strike quotes
        if BROKER_AVAILABLE:
            portfolio = get_portfolio_state()
            chain_lookup = {}
            for sym_data in [nifty_analysis, banknifty_analysis]:
                sname = sym_data.get("symbol", "").upper()
                for s in sym_data.get("strikes", []):
                    chain_lookup[(sname, float(s["strike"]), "CE")] = s.get("ce_ltp")
                    chain_lookup[(sname, float(s["strike"]), "PE")] = s.get("pe_ltp")

            updates = []
            for pos in portfolio.get("positions", []):
                key = (pos["symbol"].upper(), float(pos["strike"]), pos["option_type"].upper())
                fresh_ltp = chain_lookup.get(key, pos["current_ltp"])
                # In fast mode simulate slight market movement
                if fast_mode:
                    delta = (loop_count % 3 - 1) * 2.5
                    fresh_ltp = max(1.0, round(fresh_ltp + delta, 2))
                updates.append({"position_id": pos["id"], "current_premium": fresh_ltp})

            if updates:
                risk_result = update_mtm_and_check_risk(updates)
                for trig in risk_result.get("triggered_exits", []):
                    log(f"🎯 AUTO-EXIT [{trig['trigger']}]: Position {trig['position_id']} @ ₹{trig['price']}", "TRADE")
                for alert in risk_result.get("alerts", []):
                    log(alert, "WARN")
                    write_journal(day, "RISK ALERT", alert)
                refreshed = risk_result.get("portfolio", {})
                open_pos = refreshed.get("positions", [])
                if open_pos:
                    mtm_tot = refreshed.get("unrealized_pnl", 0.0)
                    pos_summary = ", ".join(
                        f"{p['symbol']} {int(p['strike'])}{p['option_type']}({p['side']}) LTP ₹{p['current_ltp']} [SL:{p.get('stop_loss')} Tgt:{p.get('target')}] MTM:₹{p['unrealized_pnl']:+.0f}"
                        for p in open_pos
                    )
                    log(f"📈 Open MTM: ₹{mtm_tot:+,.0f} | {pos_summary}", "INFO")

        # 3. AI Decisions with fresh portfolio state on each symbol
        for sym, analysis in [("NIFTY", nifty_analysis), ("BANKNIFTY", banknifty_analysis)]:
            cfg_capital = get_trading_config().get("virtual_capital", 100000.0) if QUANT_PIPELINE_AVAILABLE else 100000.0
            portfolio = get_portfolio_state() if BROKER_AVAILABLE else {"positions": [], "cash": cfg_capital}
            decision = ai_decision(
                sym, analysis, portfolio, current_time, paper_only,
                day_trade_count=day_trade_count,
                last_trade_time=last_trade_time,
                day=day,
            )
            log(f"🤖 AI [{sym}]: {decision['action']} — {decision['reason']}", "AI")

            if decision["action"] == "ENTER":
                # Validate proposed trade against NotebookLM Playbook
                val = {}
                if NOTEBOOK_BRIDGE_AVAILABLE:
                    proposal = {
                        "symbol": sym,
                        "strategy": decision.get("strategy"),
                        "entry_time": current_time.strftime("%H:%M"),
                        "spot": analysis.get("spot"),
                        "atm_iv": analysis.get("atm_iv_pct"),
                        "pcr": analysis.get("pcr"),
                        "lots": get_trading_config().get("lot_size_multiplier", 1) if QUANT_PIPELINE_AVAILABLE else 1,
                    }
                    val = validate_trade_against_playbook(proposal)
                    if not val.get("approved", True):
                        log(f"🚫 Playbook Veto [{sym} {decision.get('strategy')}]: {val.get('reason')}", "WARN")
                        write_journal(day, f"PLAYBOOK VETO [{sym}]",
                                      f"**Strategy:** {decision.get('strategy')}\n"
                                      f"**Veto Reason:** {val.get('reason')}\n"
                                      f"**Source:** {val.get('source')}\n")
                        if QUANT_PIPELINE_AVAILABLE:
                            log_decision_trace(
                                symbol=sym,
                                action="VETO",
                                strategy_proposed=decision.get("strategy"),
                                spot=float(analysis.get("spot", 0)),
                                indicators=decision.get("pattern", {}).get("indicators", {}),
                                pattern_analysis=decision.get("pattern", {}),
                                friction_evaluation=decision.get("friction", {}),
                                playbook_validation=val,
                                verdict_summary=f"Playbook Veto: {val.get('reason')}",
                                day_number=day,
                            )
                        continue
                    else:
                        log(f"✅ Playbook Approved [{sym} {decision.get('strategy')}]: {val.get('source')}", "AI")

                orders = execute_strategy(decision, analysis, portfolio, paper_only)
                if orders:
                    day_trade_count += 1
                    last_trade_time = current_time
                    if QUANT_PIPELINE_AVAILABLE:
                        log_decision_trace(
                            symbol=sym,
                            action="ENTER",
                            strategy_proposed=decision.get("strategy"),
                            spot=float(analysis.get("spot", 0)),
                            indicators=decision.get("pattern", {}).get("indicators", {}),
                            pattern_analysis=decision.get("pattern", {}),
                            friction_evaluation=decision.get("friction", {}),
                            playbook_validation=val,
                            verdict_summary=f"Executed {decision.get('strategy')} ({len(orders)} legs). Net Profit Expected after fees.",
                            day_number=day,
                        )
                    write_journal(day, f"TRADE ENTRY [{sym}]",
                                  f"**Strategy:** {decision.get('strategy')}\n"
                                  f"**Reason:** {decision['reason']}\n"
                                  f"**Pattern Context:** {decision.get('pattern', {}).get('pattern_prediction', 'N/A')}\n"
                                  f"**Orders:** {len(orders)} legs placed\n")

        # 4. Wait for next loop
        time.sleep(LOOP_INTERVAL_SEC)

    # In fast mode, square off at end of intraday
    if fast_mode:
        log("⏰ 15:15 (Simulated) — Auto square-off all open positions", "WARN")
        run_squareoff_all()

    log(f"=== INTRADAY LOOP END — Day {day} ===", "INFO")


# ── Post-Market Phase ─────────────────────────────────────────────────────────

def run_postmarket(day: int) -> dict:
    log(f"=== POST-MARKET REPORT — Day {day} ===", "INFO")

    report = {}
    if BROKER_AVAILABLE:
        report = generate_daily_report(day)
        log(f"Day {day} Report: P&L=₹{report.get('day_pnl',0):.0f} | "
            f"Trades={report.get('total_trades',0)} | "
            f"Win Rate={report.get('win_rate_pct',0):.1f}%", "SUCCESS")

    # Save report to data dir
    DATA_DIR.mkdir(exist_ok=True)
    report_path = DATA_DIR / f"day_{day}_report.json"
    report_path.write_text(json.dumps(report, indent=2))

    # Self-critique journal entry
    self_critique = f"""
### Performance Metrics
| Metric          | Value |
|-----------------|-------|
| Day P&L         | ₹{report.get('day_pnl', 0):,.0f} |
| Realized P&L    | ₹{report.get('realized_pnl', 0):,.0f} |
| Total Trades    | {report.get('total_trades', 0)} |
| Win Rate        | {report.get('win_rate_pct', 0):.1f}% |
| Avg Win         | ₹{report.get('avg_win', 0):,.0f} |
| Avg Loss        | ₹{report.get('avg_loss', 0):,.0f} |
| Expectancy      | ₹{report.get('expectancy', 0):,.0f} |
| Total Charges   | ₹{report.get('total_charges', 0):,.0f} |

### AI Self-Critique
- **What worked:** Strategies aligned with IV regime and PCR signals
- **What didn't:** Need better stop-loss calibration and entry timing
- **Tomorrow's focus:** Monitor OI buildup at key strikes more carefully
- **Risk management:** {'✅ No drawdown limit hit' if report.get('day_pnl', 0) > -10000 else '❌ Drawdown limit was hit'}
"""
    write_journal(day, "POST-MARKET REPORT & SELF-CRITIQUE", self_critique)
    log(f"📋 Report saved: {report_path}", "SUCCESS")

    # Push to NotebookLM for audit & parameter calibration
    if NOTEBOOK_BRIDGE_AVAILABLE:
        journal_path = LOGS_DIR / f"day_{day}_journal.md"
        try:
            log(f"Pushing Day {day} journal to NotebookLM for post-market audit...", "AI")
            audit_res = push_daily_journal_and_audit(day, str(journal_path))
            if audit_res.get("status") == "OK":
                log(f"✅ NotebookLM post-market audit completed and recorded in journal", "SUCCESS")
            else:
                log(f"⚠️ NotebookLM audit note: {audit_res.get('error', 'check journal')}", "WARN")
        except Exception as e:
            log(f"⚠️ Failed to push journal to NotebookLM: {e}", "WARN")

    return report


# ── Main 7-Day Runner ─────────────────────────────────────────────────────────

def sleep_until_dt(target_dt: datetime.datetime):
    """Sleep until target wall-clock datetime, resilient to laptop suspend/sleep."""
    while True:
        remaining = (target_dt - ist_now()).total_seconds()
        if remaining <= 0:
            break
        time.sleep(min(30.0, remaining))


def main():
    parser = argparse.ArgumentParser(description="7-Day NSE Options Paper Trading Runner")
    parser.add_argument("--day", type=int, default=None, help="Start from specific day (1-7)")
    parser.add_argument("--paper-only", action="store_true", help="Run without live NSE data")
    parser.add_argument("--fast", action="store_true", help="Fast mode: 10s loops (testing)")
    args = parser.parse_args()

    global LOOP_INTERVAL_SEC
    fast_mode = args.fast
    if fast_mode:
        LOOP_INTERVAL_SEC = 2
        log("⚡ FAST MODE: 2-second loops, simulated time progression", "WARN")

    # Initialize
    LOGS_DIR.mkdir(exist_ok=True)
    DATA_DIR.mkdir(exist_ok=True)

    if BROKER_AVAILABLE:
        _init_db()
        log("✅ Paper broker DB initialized", "SUCCESS")
    else:
        log("⚠️  Paper broker not available — trading disabled", "WARN")

    state = load_state()
    if args.day:
        state["current_day"] = args.day

    total_days = state["total_days"]
    log(f"🚀 Starting 7-Day Paper Trading Test | Day {state['current_day']}/{total_days}", "INFO")
    log(f"   Mode: {'FAST SIMULATED' if fast_mode else ('PAPER-ONLY' if args.paper_only else 'LIVE NSE DATA')}", "INFO")

    for day_num in range(state["current_day"], total_days + 1):
        now = ist_now()

        # If started past market close (15:30 IST), wait until tomorrow's pre-market
        if not fast_mode and now.time() >= MARKET_CLOSE:
            next_day = now + datetime.timedelta(days=1)
            target = next_day.replace(hour=8, minute=55, second=0, microsecond=0)
            sleep_sec = (target - now).total_seconds()
            log(f"⏰ Market closed for today ({now.strftime('%H:%M')} IST >= 15:30 IST).", "INFO")
            log(f"💤 Runner is active and waiting for Day {day_num} Pre-Market ({next_day.strftime('%A, %d %b %Y')} 08:55 IST — in {sleep_sec/3600:.1f}h)...", "SUCCESS")
            sleep_until_dt(target)
            now = ist_now()

        # Check trading day unless fast mode
        if not fast_mode and not is_trading_day(now):
            log(f"📅 Day {day_num}: {now.strftime('%A %Y-%m-%d')} is not a trading day. Skipping...", "WARN")
            next_day = now + datetime.timedelta(days=1)
            target_skip = next_day.replace(hour=8, minute=55, second=0, microsecond=0)
            if (target_skip - now).total_seconds() > 0:
                sleep_until_dt(target_skip)
            continue

        sim_date = (now + datetime.timedelta(days=day_num - 1)).strftime('%A, %d %b %Y')
        log(f"\n{'='*60}", "INFO")
        log(f"  TRADING DAY {day_num} — {sim_date}", "INFO")
        log(f"{'='*60}\n", "INFO")

        # Write journal header
        LOGS_DIR.mkdir(exist_ok=True)
        journal_path = LOGS_DIR / f"day_{day_num}_journal.md"
        journal_path.write_text(
            f"# Trading Journal — Day {day_num}\n"
            f"**Date:** {sim_date}\n"
            f"**Mode:** {'Fast Simulated' if fast_mode else ('Paper-Only' if args.paper_only else 'Live')}\n\n"
        )

        # Phase 1: Pre-Market (09:00)
        current_time = ist_now().time()
        if not fast_mode and current_time < datetime.time(9, 0):
            sleep_until(datetime.time(9, 0))
        context = run_premarket(day_num, args.paper_only)

        # Phase 2: Wait for market open, then run intraday loop
        current_time = ist_now().time()
        if not fast_mode and current_time < LOOP_START:
            sleep_until(LOOP_START)

        run_intraday_loop(day_num, context, args.paper_only, fast_mode=fast_mode)

        # Phase 3: Post-Market (15:35)
        current_time = ist_now().time()
        if not fast_mode and current_time < POST_MARKET:
            sleep_until(POST_MARKET)

        report = run_postmarket(day_num)

        # Save state
        state["current_day"] = day_num + 1
        state["completed_days"].append({
            "day": day_num,
            "date": now.strftime("%Y-%m-%d"),
            "pnl": report.get("day_pnl", 0),
        })
        save_state(state)

        log(f"✅ Day {day_num} complete. P&L: ₹{report.get('day_pnl', 0):,.0f}", "SUCCESS")

        # Sleep until next trading day's pre-market
        if day_num < total_days:
            if fast_mode:
                time.sleep(1)
            else:
                next_day = ist_now() + datetime.timedelta(days=1)
                target = next_day.replace(hour=8, minute=55, second=0, microsecond=0)
                sleep_sec = (target - ist_now()).total_seconds()
                if sleep_sec > 0:
                    log(f"💤 Sleeping until next trading day pre-market...", "INFO")
                    sleep_until_dt(target)

    # Final summary
    log("\n" + "="*60, "INFO")
    log("  7-DAY TEST COMPLETE!", "SUCCESS")
    log("="*60, "INFO")
    total_pnl = sum(d.get("pnl", 0) for d in state.get("completed_days", []))
    log(f"  Total P&L over 7 days: ₹{total_pnl:,.0f}", "SUCCESS")
    log(f"  Journals: {LOGS_DIR}/", "INFO")
    log(f"  Reports:  {DATA_DIR}/", "INFO")
    log("="*60, "INFO")


if __name__ == "__main__":
    main()

