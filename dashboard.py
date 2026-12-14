"""
Options Trading Dashboard
=========================
Streamlit dashboard for the 7-Day NSE Options Paper Trading Bot.

Shows:
  - 7-day equity curve
  - Active option legs with Greeks
  - Net portfolio Greeks (Delta, Theta, Vega)
  - Live AI decision log
  - Per-day P&L summary table

Run:  streamlit run dashboard.py
"""

import json
import sqlite3
import datetime
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

try:
    from notebook_bridge import get_sync_status
except Exception:
    def get_sync_status():
        return {
            "notebook_id": "a6e9a52c-6e07-4bde-8048-5f01fb473c85",
            "notebook_title": "NSE Options 7-Day Bot",
            "cli_available": True,
            "premarket_rules_synced_at": None,
            "last_premarket_rules": None,
            "last_audit_synced_at": None,
            "last_audit_summary": None,
            "validation_count": 0,
        }

try:
    from config_manager import get_trading_config, save_trading_config
    from pattern_engine import find_similar_historical_patterns
    from friction_guard import calculate_strategy_friction, evaluate_net_expectancy
    from logic_logger import get_recent_decisions
    from paper_broker_mcp import reset_account_capital
    from smc_engine import get_smc_signal
    MODULES_AVAILABLE = True
except Exception as e:
    MODULES_AVAILABLE = False

# ── Page config ───────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="🏦 NSE Options Paper Trader",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Paths ─────────────────────────────────────────────────────────────────────
BASE_DIR  = Path(__file__).parent
DB_PATH   = BASE_DIR / "paper_trading.db"
LOGS_DIR  = BASE_DIR / "logs"
DATA_DIR  = BASE_DIR / "data"
STATE_FILE = BASE_DIR / "7day_state.json"

IST = ZoneInfo("Asia/Kolkata")


# ── Custom CSS (Modern Web Standards: Dark Mode, Fluid Typography & Responsive Tables) ──
st.markdown("""
<style>
  :root {
    color-scheme: light dark;
    --card-bg: #1e2130;
    --card-border: #2d3748;
    --text-primary: #f3f4f6;
    --accent-emerald: #4CAF50;
    --accent-blue: #2196F3;
    --accent-rose: #f44336;
    scrollbar-color: #6b6b6b #1a1e2e;
  }

  @supports not (scrollbar-color: auto) {
    ::-webkit-scrollbar { width: 8px; height: 8px; }
    ::-webkit-scrollbar-thumb { background: #6b6b6b; border-radius: 4px; }
    ::-webkit-scrollbar-track { background: #1a1e2e; }
  }

  .metric-card {
    background: var(--card-bg);
    border-radius: 12px;
    padding: clamp(0.75rem, 0.5rem + 1vw, 1.25rem) clamp(1rem, 0.8rem + 1vw, 1.5rem);
    border-left: 4px solid var(--accent-emerald);
    border-top: 1px solid var(--card-border);
    border-right: 1px solid var(--card-border);
    border-bottom: 1px solid var(--card-border);
    margin-bottom: 0.5rem;
  }
  .negative { border-left-color: var(--accent-rose) !important; }
  .neutral  { border-left-color: var(--accent-blue) !important; }

  /* Fluid typography complying with WCAG 1.4.4 (max <= 2.5x min) */
  h1 {
    font-size: clamp(1.6rem, 1.2rem + 1.5vw, 2.4rem);
    color: #E8F5E9;
    font-weight: 700;
  }
  h2 {
    font-size: clamp(1.3rem, 1rem + 1vw, 1.8rem);
    color: #B2DFDB;
    font-weight: 600;
  }
  h3 {
    font-size: clamp(1.1rem, 0.9rem + 0.6vw, 1.4rem);
    color: #80CBC4;
    font-weight: 600;
  }

  /* Responsive Table Container Semantics */
  .table-wrapper {
    overflow: auto;
    max-inline-size: 100%;
    max-block-size: min(520px, 80dvh);
    container-type: inline-size;
    border-radius: 8px;
    border: 1px solid var(--card-border);
    background: #141724;
  }
  .table-wrapper table {
    border-collapse: separate;
    border-spacing: 0;
    width: 100%;
  }
  .table-wrapper thead {
    position: sticky;
    inset-block-start: 0;
    z-index: 2;
    background: #1a1e2e;
  }

  .stDataFrame { font-size: 13px; }
  .stAlert    { border-radius: 8px; }
</style>
""", unsafe_allow_html=True)


# ── DB helpers ────────────────────────────────────────────────────────────────

@st.cache_data(ttl=5)
def get_db_data():
    """Read all dashboard data from SQLite (cached 5s)."""
    if not DB_PATH.exists():
        return None

    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
    except Exception:
        pass

    try:
        acct = dict(conn.execute("SELECT * FROM account WHERE id=1").fetchone())
    except Exception:
        conn.close()
        return None

    positions = [dict(r) for r in conn.execute(
        "SELECT * FROM positions ORDER BY entry_time DESC LIMIT 50"
    ).fetchall()]

    trades = [dict(r) for r in conn.execute(
        "SELECT t.*, p.symbol, p.strike, p.option_type, p.side as pos_side "
        "FROM trades t LEFT JOIN positions p ON t.position_id=p.id "
        "ORDER BY t.timestamp DESC LIMIT 100"
    ).fetchall()]

    reports = [dict(r) for r in conn.execute(
        "SELECT * FROM daily_reports ORDER BY day_number"
    ).fetchall()]

    conn.close()

    # Compute unrealized MTM & market value
    open_pos = [p for p in positions if p["status"] == "OPEN"]
    total_unrealized = 0.0
    market_value = 0.0
    for p in open_pos:
        sign = 1 if p["side"] == "BUY" else -1
        total_unrealized += sign * (p["current_ltp"] - p["entry_price"]) * p["qty"]
        market_value += sign * p["current_ltp"] * p["qty"]

    acct["unrealized_pnl"]  = round(total_unrealized, 2)
    acct["total_equity"]    = round(acct["cash"] + market_value, 2)
    acct["day_pnl"]         = round(acct["total_equity"] - acct["day_start_equity"], 2)

    return {
        "account": acct,
        "positions": positions,
        "open_positions": open_pos,
        "trades": trades,
        "reports": reports,
    }


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"current_day": 1, "completed_days": [], "total_days": 7}


def load_journal(day: int) -> str:
    path = LOGS_DIR / f"day_{day}_journal.md"
    if path.exists():
        return path.read_text(encoding="utf-8")
    return f"_Journal for Day {day} not yet created._"


# ── Greek aggregation ─────────────────────────────────────────────────────────

@st.cache_data(ttl=60)
def get_spot_for_symbol(symbol: str) -> float:
    try:
        from nse_options_tool import fetch_spot_price
        res = fetch_spot_price(symbol)
        if res.get("status") == "OK" and res.get("spot", 0) > 0:
            return float(res["spot"])
    except Exception:
        pass
    return 63100.0 if symbol.upper() == "BANKNIFTY" else 25450.0


def compute_net_greeks(open_positions: list) -> dict:
    """Accurate portfolio-level Greeks computed using Black-Scholes model with real spot moneyness."""
    from nse_options_tool import bs_greeks
    net = {"delta": 0.0, "theta": 0.0, "vega": 0.0, "gamma": 0.0}
    today = datetime.date.today()
    for p in open_positions:
        sign = 1 if p["side"] == "BUY" else -1
        strike = float(p.get("strike", 25000))
        spot = get_spot_for_symbol(p.get("symbol", "NIFTY"))
        try:
            exp_dt = datetime.datetime.strptime(p.get("expiry", ""), "%d-%b-%Y").date()
            T = max((exp_dt - today).days, 1) / 365.0
        except Exception:
            T = 4.0 / 365.0
        g = bs_greeks(spot, strike, 0.065, T, 0.15, p.get("option_type", "CE"))
        qty = p.get("qty", 75)
        net["delta"] += sign * g["delta"] * qty
        net["theta"] += sign * g["theta"] * qty
        net["vega"]  += sign * g["vega"] * qty
        net["gamma"] += sign * g["gamma"] * qty
    return {k: round(v, 2) for k, v in net.items()}


# ── Main Dashboard ────────────────────────────────────────────────────────────

def main():
    st.title("📈 NSE Options Paper Trading Bot — 7-Day Dashboard")
    st.caption(f"🕐 IST: {datetime.datetime.now(IST).strftime('%A, %d %b %Y  %H:%M:%S')}")

    # Auto-refresh
    with st.sidebar:
        st.header("⚙️ Controls")
        auto_refresh = st.checkbox("Auto-refresh (15s)", value=True)
        refresh_interval = st.slider("Refresh interval (s)", 5, 60, 15)
        if auto_refresh:
            st.empty()
            import time
            st.info(f"Next refresh in {refresh_interval}s")

        st.divider()
        st.header("📅 Navigation")
        state = load_state()
        total_days = state.get("total_days", 7)
        current_day = state.get("current_day", 1)
        selected_day = st.selectbox(
            "View Journal for Day:",
            list(range(1, total_days + 1)),
            index=min(current_day - 1, total_days - 1),
        )

        st.divider()
        st.header("🔗 System Status")
        db_ok = DB_PATH.exists()
        st.write(f"{'✅' if db_ok else '❌'} Database: {'Connected' if db_ok else 'Not found'}")
        st.write(f"📁 Logs: {len(list(LOGS_DIR.glob('*.md')))} journals" if LOGS_DIR.exists() else "📁 Logs: none yet")
        st.write(f"📊 Reports: {len(list(DATA_DIR.glob('*.json')))} files" if DATA_DIR.exists() else "📊 Reports: none yet")

        st.divider()
        st.header("⚙️ Capital & Risk Allocation")
        if MODULES_AVAILABLE:
            cfg = get_trading_config()
            new_capital = st.number_input(
                "Virtual Capital (₹)",
                min_value=10000.0,
                max_value=5000000.0,
                value=float(cfg.get("virtual_capital", 100000.0)),
                step=10000.0,
                help="Adjust virtual money baseline"
            )
            new_max_trades = st.slider(
                "Max Trades / Day", 1, 10,
                int(cfg.get("max_trades_per_day", 3)),
                help="Anti-churn limit: prevents hyperactive order execution"
            )
            mode_options = ["CONSERVATIVE", "MODERATE", "AGGRESSIVE", "PAUSED"]
            current_mode = cfg.get("trading_mode", "CONSERVATIVE")
            mode_idx = mode_options.index(current_mode) if current_mode in mode_options else 0
            new_mode = st.selectbox("Trading Mode", mode_options, index=mode_idx)

            new_min_ratio = st.slider(
                "Min Edge-to-Friction", 1.5, 6.0,
                float(cfg.get("min_edge_to_friction_ratio", 3.0)),
                step=0.5,
                help="Expected profit must be at least this multiple of round-trip brokerage & taxes"
            )
            new_lots = st.slider("Lot Multiplier", 1, 5, int(cfg.get("lot_size_multiplier", 1)))

            col_btn1, col_btn2 = st.columns(2)
            with col_btn1:
                if st.button("💾 Save Config", use_container_width=True):
                    save_trading_config({
                        "virtual_capital": new_capital,
                        "max_trades_per_day": new_max_trades,
                        "trading_mode": new_mode,
                        "min_edge_to_friction_ratio": new_min_ratio,
                        "lot_size_multiplier": new_lots,
                    })
                    st.success("✅ Configuration updated!")
            with col_btn2:
                if st.button("🔄 Reset Capital", use_container_width=True, help="Reset database cash to this capital amount"):
                    reset_account_capital(new_capital)
                    st.success(f"Ledger reset to ₹{new_capital:,.0f}!")
                    st.rerun()

    data = get_db_data()

    if data is None:
        st.warning("⚠️ Database not found. Start the trading runner first:\n\n```\npython run_7day_test.py --paper-only\n```")
        st.stop()

    acct = data["account"]
    open_pos = data["open_positions"]
    reports = data["reports"]

    # ── Top KPIs ──────────────────────────────────────────────────────────────
    col1, col2, col3, col4, col5 = st.columns(5)

    day_pnl = acct["day_pnl"]
    pnl_color = "normal" if day_pnl >= 0 else "inverse"

    col1.metric("💰 Total Equity",   f"₹{acct['total_equity']:,.0f}",
                f"₹{day_pnl:+,.0f} today", delta_color=pnl_color)
    col2.metric("🏦 Free Cash",      f"₹{acct['cash']:,.0f}")
    col3.metric("📌 Margin Used",    f"₹{acct['margin_used']:,.0f}")
    col4.metric("✅ Realized P&L",   f"₹{acct['realized_pnl']:+,.0f}",
                delta_color="normal" if acct["realized_pnl"] >= 0 else "inverse")
    col5.metric("📊 Open Positions", len(open_pos))

    st.divider()

    # ── AI Strategy Sync & Playbook Vault ─────────────────────────────────────
    sync = get_sync_status()
    with st.expander("🧠 Gemini 4 Frontier AI & Grounded Strategy Playbook Vault", expanded=True):
        tier_label = sync.get('intelligence_tier', 'Gemini 4 Carbon & Hydrogen')
        model_name = sync.get('ai_model', 'gemini-4-carbon')
        fast_model = sync.get('fast_ai_model', 'gemini-4-hydrogen')
        has_frontier = sync.get('frontier_ai_active', False)

        st.markdown(
            f"""
            <div style="background-color: #1a1e2e; border: 1px solid #2d3748; border-radius: 8px; padding: 14px 18px; margin-bottom: 12px;">
                <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;">
                    <div>
                        <strong style="color: #64B5F6; font-size: 1.05rem;">🤖 Frontier AI Models:</strong>
                        <span style="margin-left: 8px; font-size: 0.82rem; color: #81C784; background: #132e1b; border: 1px solid #2e7d32; padding: 3px 8px; border-radius: 4px; font-family: monospace;">Deep Reasoning: {model_name}</span>
                        <span style="margin-left: 6px; font-size: 0.82rem; color: #4fc3f7; background: #0d2137; border: 1px solid #0288d1; padding: 3px 8px; border-radius: 4px; font-family: monospace;">Fast Execution: {fast_model}</span>
                    </div>
                    <div>
                        <span style="font-size: 0.85rem; color: #90CAF9;">📘 Strategy Vault: <strong>{sync.get('notebook_title', 'NSE Options 7-Day Bot')}</strong></span>
                        <a href="https://notebook.google.com/notebook/{sync.get('notebook_id')}" target="_blank" style="margin-left: 12px; color: #81C784; text-decoration: none; font-size: 0.85rem; font-weight: 500;">🔗 Open in NotebookLM ↗</a>
                    </div>
                </div>
            </div>
            """,
            unsafe_allow_html=True
        )

        c1, c2, c3, c4 = st.columns(4)
        c1.metric(
            "🧠 AI Architecture",
            "Gemini 4 Dual-Engine",
            help="Gemini 4 Carbon for deep trade reasoning & Gemini 4 Hydrogen for fast execution gating"
        )
        c2.metric(
            "📋 Pre-Market Rule Sync",
            sync.get("premarket_rules_synced_at") or "Pending 09:00 IST",
            help="Timestamp of today's pre-market rules queried from NotebookLM"
        )
        c3.metric(
            "🛡️ Playbook Trade Checks",
            f"{sync.get('validation_count', 0)} evaluated",
            help="Count of trade proposals evaluated against the playbook"
        )
        c4.metric(
            "📊 Post-Market Audit Sync",
            sync.get("last_audit_synced_at") or "Pending 15:35 IST",
            help="Timestamp of the latest post-market audit from NotebookLM"
        )

        sc_left, sc_right = st.columns(2)
        with sc_left:
            st.markdown("**📜 Active Strategy Rules Loaded Today:**")
            if sync.get("last_premarket_rules"):
                st.info(sync.get("last_premarket_rules"))
            else:
                st.info("Active strategy rules (Iron Condor, Bull Put Spread, Bear Call Spread) are queried from the Strategy Vault during the 09:00 IST pre-market phase.")

        with sc_right:
            st.markdown("**🔍 Latest Post-Market Audit Summary:**")
            if sync.get("last_audit_summary"):
                st.success(sync.get("last_audit_summary"))
            else:
                st.info("Post-market AI audit and Day X+1 parameter tweaks will appear here once Day 1 completes at 15:35 IST.")

    st.divider()

    # ── Main tabs ─────────────────────────────────────────────────────────────
    tab1, tab_pattern, tab2, tab3, tab4, tab5, tab6 = st.tabs([
        "📈 Equity Curve", "🔬 AI Reasoning & Pattern Lab", "🧾 Active Positions", "⚗️ Greeks", "📋 Reports", "📓 Journal", "🧠 Strategy Playbook"
    ])

    # ── Tab 1: Equity Curve ───────────────────────────────────────────────────
    with tab1:
        st.subheader("7-Day Equity Curve")

        if reports:
            rdf = pd.DataFrame(reports)
            rdf["report_data"] = rdf["report_json"].apply(
                lambda x: json.loads(x) if isinstance(x, str) else {}
            )
            equity_data = []
            for _, row in rdf.iterrows():
                rd = row["report_data"]
                equity_data.append({
                    "Day": f"Day {rd.get('day_number', '?')} ({rd.get('date', '')})",
                    "Equity": rd.get("closing_equity", 500000),
                    "Day P&L": rd.get("day_pnl", 0),
                    "Win Rate %": rd.get("win_rate_pct", 0),
                })
            eq_df = pd.DataFrame(equity_data)

            col_a, col_b = st.columns([2, 1])
            with col_a:
                st.line_chart(eq_df.set_index("Day")[["Equity"]], color="#4CAF50")
            with col_b:
                st.bar_chart(eq_df.set_index("Day")[["Day P&L"]], color="#2196F3")

            st.dataframe(eq_df, use_container_width=True, hide_index=True)
        else:
            st.info("📊 Equity curve will appear after the first trading day completes.")

            # Show initial capital line
            placeholder_df = pd.DataFrame({
                "Day": [f"Day {i}" for i in range(1, 8)],
                "Equity": [500000] * 7,
            })
            st.line_chart(placeholder_df.set_index("Day")[["Equity"]], color="#4CAF50")

    # ── Tab: AI Reasoning & Pattern Lab ───────────────────────────────────────
    with tab_pattern:
        st.subheader("🔬 AI Reasoning, SMC Analysis, Movement Prediction & Pattern Lab")
        st.caption("Full-stack quantitative pre-trade analysis: Technical Indicators · Smart Money Concepts · Historical Pattern Similarity · Greeks Filter · R:R Gate.")

        # 1. Market Selection & Technical Pulse
        lab_sym = st.radio("Select Underlying for Analysis:", ["NIFTY", "BANKNIFTY"], horizontal=True)
        if MODULES_AVAILABLE:
            with st.spinner(f"Running full SMC + pattern analysis on {lab_sym} 5m candles…"):
                pattern_info = find_similar_historical_patterns(lab_sym)

            p_ind = pattern_info.get("indicators", {})

            # ── Row 1: Core price metrics ──────────────────────────────────────
            m1, m2, m3, m4, m5, m6 = st.columns(6)
            m1.metric("Spot Price", f"₹{pattern_info.get('spot', 0):,.2f}")
            trend_label = p_ind.get("trend", "N/A")
            trend_color = "normal" if trend_label == "BULLISH" else "inverse"
            m2.metric("EMA Trend (9/21)", trend_label,
                      delta=f"EMA9: {p_ind.get('ema9')} | EMA21: {p_ind.get('ema21')}",
                      delta_color=trend_color)
            m3.metric("Session VWAP", f"₹{p_ind.get('vwap', 0):,.2f}",
                      f"{p_ind.get('price_to_vwap_pct', 0):+.2f}%")
            m4.metric("RSI (14)", f"{p_ind.get('rsi14', 50):.1f}",
                      delta=("Overbought" if p_ind.get("rsi14", 50) > 70 else
                             "Oversold"   if p_ind.get("rsi14", 50) < 30 else "Neutral"))
            m5.metric("ATR (14)", f"±{p_ind.get('atr14', 0):.1f} pts")
            m6.metric("Match Latency", f"{pattern_info.get('latency_ms', 0):.1f} ms",
                      help="Full SMC + pattern engine query time")

            # ── Row 2: Extended indicators ─────────────────────────────────────
            st.markdown("---")
            st.markdown("##### 📊 Extended Technical Indicators")
            e1, e2, e3, e4, e5, e6 = st.columns(6)
            st_dir     = p_ind.get("supertrend", "N/A")
            macd_cross = p_ind.get("macd_cross", "N/A")
            bb_pos     = p_ind.get("price_vs_bb", "N/A")
            vol_rat    = p_ind.get("volume_ratio", 1.0)
            confluence = p_ind.get("confluence_label", "N/A")
            conf_score = p_ind.get("bull_confluence", 3)

            e1.metric("Supertrend",    st_dir,
                      delta_color="normal" if st_dir == "BULLISH" else "inverse")
            e2.metric("MACD Cross",    macd_cross,
                      delta=f"Hist: {p_ind.get('macd_histogram', 0):.2f}",
                      delta_color="normal" if macd_cross == "BULLISH" else "inverse")
            e3.metric("Bollinger",     bb_pos,
                      delta=f"Width: {p_ind.get('bb_width_pct', 0):.2f}%")
            e4.metric("Volume Ratio",  f"{vol_rat:.2f}×",
                      delta=("🔥 High Vol" if vol_rat > 1.5 else "Normal"),
                      delta_color="normal" if vol_rat > 1.5 else "off")
            e5.metric("Confluence",    confluence,
                      delta=f"{conf_score}/6 signals bullish")
            e6.metric("EMA 50",        f"₹{p_ind.get('ema50', 0):,.2f}",
                      delta=("Above" if pattern_info.get('spot', 0) > p_ind.get('ema50', 0) else "Below"),
                      delta_color="normal" if pattern_info.get('spot', 0) > p_ind.get('ema50', 0) else "inverse")

            # ── SMC Dashboard ──────────────────────────────────────────────────
            st.markdown("---")
            st.markdown("##### 🏗️ Smart Money Concepts (SMC) Analysis")

            smc = pattern_info.get("smc", {})
            smc_score  = smc.get("smc_score", 0)
            smc_signal = smc.get("signal", "UNKNOWN")
            smc_bias   = smc.get("trade_bias", "HOLD")
            smc_allowed = smc.get("trade_allowed", False)

            smc_col1, smc_col2, smc_col3, smc_col4 = st.columns(4)
            smc_color = "🟢" if smc_score >= 3 else ("🔴" if smc_score <= -3 else "🟡")
            smc_col1.metric("SMC Score",  f"{smc_color} {smc_score} / 10",
                            delta=smc_signal)
            smc_col2.metric("Trade Bias", smc_bias,
                            delta="✅ Trade Allowed" if smc_allowed else "⏸️ No Trade",
                            delta_color="normal" if smc_allowed else "off")

            pd_z = smc.get("premium_discount", {})
            vp   = smc.get("volume_profile", {})
            smc_col3.metric("Price Zone",  pd_z.get("zone", "N/A"),
                            delta=f"{pd_z.get('pct_in_range', 0):.1f}% of range | ORB: {pd_z.get('orb_breakout','?')}")
            smc_col4.metric("Volume POC",  f"₹{vp.get('poc', 0):,.2f}",
                            delta=f"{'Above' if vp.get('above_poc') else 'Below'} POC | VAH: {vp.get('vah',0):.0f} VAL: {vp.get('val',0):.0f}")

            # SMC reasons
            smc_reasons = smc.get("reasons", [])
            if smc_reasons:
                with st.expander("🔍 SMC Signal Breakdown (All Gates)", expanded=True):
                    for reason in smc_reasons:
                        st.markdown(f"- {reason}")

            # Order Blocks
            obs = smc.get("order_blocks", {})
            bull_obs = obs.get("bullish_obs", [])
            bear_obs = obs.get("bearish_obs", [])
            fvgs = smc.get("fair_value_gaps", {})
            bull_fvgs = fvgs.get("bullish_fvgs", [])
            bear_fvgs = fvgs.get("bearish_fvgs", [])

            ob_col, fvg_col = st.columns(2)
            with ob_col:
                st.markdown("**📦 Active Order Blocks**")
                if bull_obs or bear_obs:
                    ob_rows = []
                    for ob in bull_obs:
                        ob_rows.append({"Type": "🟢 Bullish OB", "Zone": f"{ob['ob_low']}–{ob['ob_high']}",
                                        "Mid": ob['ob_mid'], "Inside?": "✅ YES" if ob.get('price_inside') else "No",
                                        "Dist %": f"{ob.get('distance_pct', 0):+.2f}%"})
                    for ob in bear_obs:
                        ob_rows.append({"Type": "🔴 Bearish OB", "Zone": f"{ob['ob_low']}–{ob['ob_high']}",
                                        "Mid": ob['ob_mid'], "Inside?": "✅ YES" if ob.get('price_inside') else "No",
                                        "Dist %": f"{ob.get('distance_pct', 0):+.2f}%"})
                    st.dataframe(pd.DataFrame(ob_rows), use_container_width=True, hide_index=True)
                else:
                    st.info("No unmitigated order blocks found.")

            with fvg_col:
                st.markdown("**🕳️ Unfilled Fair Value Gaps (FVGs)**")
                if bull_fvgs or bear_fvgs:
                    fvg_rows = []
                    for fvg in bull_fvgs:
                        fvg_rows.append({"Type": "🟢 Bullish FVG", "Zone": f"{fvg['fvg_low']}–{fvg['fvg_high']}",
                                         "Mid": fvg['fvg_mid'], "Dist %": f"{fvg.get('distance_pct', 0):+.2f}%"})
                    for fvg in bear_fvgs:
                        fvg_rows.append({"Type": "🔴 Bearish FVG", "Zone": f"{fvg['fvg_low']}–{fvg['fvg_high']}",
                                         "Mid": fvg['fvg_mid'], "Dist %": f"{fvg.get('distance_pct', 0):+.2f}%"})
                    st.dataframe(pd.DataFrame(fvg_rows), use_container_width=True, hide_index=True)
                else:
                    st.info("No unfilled FVGs found.")

            # Liquidity sweeps + Volume Delta
            liq = smc.get("liquidity_sweeps", {})
            vd  = smc.get("volume_delta", {})
            liq_col, vd_col = st.columns(2)
            with liq_col:
                last_sweep = liq.get("last_sweep")
                if last_sweep:
                    sweep_type = last_sweep.get("type", "")
                    icon = "🟢" if "SELL_SIDE" in sweep_type else "🔴"
                    st.metric("Last Liquidity Sweep",
                              f"{icon} {sweep_type.replace('_', ' ')}",
                              delta=f"Level: {last_sweep.get('swept_level', 0):,.1f} | {last_sweep.get('signal', '')}")
                else:
                    st.metric("Last Liquidity Sweep", "None detected", delta="Market mid-range")

            with vd_col:
                delta_signal = vd.get("delta_signal", "N/A")
                bs_ratio     = vd.get("buy_sell_ratio", 1.0)
                st.metric("Volume Delta Signal",
                          delta_signal,
                          delta=f"B/S Ratio: {bs_ratio:.2f} | Cum Δ: {vd.get('cumulative_delta', 0):+,.0f}",
                          delta_color="normal" if bs_ratio >= 1.0 else "inverse")

            # R:R Recommendation
            rr = pattern_info.get("rr_recommendation", {})
            final_gate = pattern_info.get("final_trade_gate", {})
            st.markdown("---")
            st.markdown("##### 💰 Risk : Reward Gate")
            rr_col1, rr_col2, rr_col3, rr_col4 = st.columns(4)
            rr_col1.metric("R:R Ratio", f"1 : {rr.get('rr_ratio', 0)}",
                           delta="✅ OK" if rr.get("rr_ok") else f"❌ Below min {rr.get('min_rr_required')}",
                           delta_color="normal" if rr.get("rr_ok") else "inverse")
            rr_col2.metric("Stop Loss",   f"−{rr.get('sl_pts', 0)} pts",   delta="1.5× ATR")
            rr_col3.metric("Target",      f"+{rr.get('target_pts', 0)} pts", delta="3.5× ATR")
            rr_col4.metric("ATR (5m)",    f"±{p_ind.get('atr14', 0):.1f} pts")

            # ── Combined Trade Gate ────────────────────────────────────────────
            st.markdown("---")
            st.markdown("##### 🚦 Combined Trade Entry Gate")
            g1, g2, g3 = st.columns(3)
            g1.metric("Pattern Gate",
                      "✅ PASS" if final_gate.get("pattern_gate") else "❌ FAIL",
                      delta=f"Win Rate: {pattern_info.get('historical_win_rate_pct', 0)}%",
                      delta_color="normal" if final_gate.get("pattern_gate") else "inverse")
            g2.metric("SMC Gate",
                      "✅ PASS" if final_gate.get("smc_gate") else "❌ FAIL",
                      delta=f"Score: {final_gate.get('smc_score', 0)} | {final_gate.get('smc_signal', '')}",
                      delta_color="normal" if final_gate.get("smc_gate") else "inverse")
            g3.metric("R:R Gate",
                      "✅ PASS" if final_gate.get("rr_gate") else "❌ FAIL",
                      delta=f"1:{rr.get('rr_ratio', 0)}",
                      delta_color="normal" if final_gate.get("rr_gate") else "inverse")

            if final_gate.get("approved"):
                st.success(f"🟢 **ALL GATES PASSED** — {final_gate.get('smc_trade_bias')} setup confirmed. "
                           f"SMC Score: {final_gate.get('smc_score')}/10 | "
                           f"Pattern Win Rate: {pattern_info.get('historical_win_rate_pct')}% | "
                           f"R:R: 1:{rr.get('rr_ratio')}")
            else:
                failed = [k.replace("_gate", "").upper()
                          for k in ["pattern_gate", "smc_gate", "rr_gate"]
                          if not final_gate.get(k)]
                st.warning(f"⏸️ **TRADE VETOED** — Failed gates: {', '.join(failed)}. "
                           f"Holding cash until all 3 gates pass.")

            st.divider()

            # 2. Movement Prediction & Historical Pattern Similarity
            col_p1, col_p2 = st.columns([1.2, 2])
            with col_p1:
                st.markdown("#### 🎯 Movement Prediction")
                prediction = pattern_info.get("pattern_prediction", "CHOP")
                conf       = pattern_info.get("confidence", "LOW")
                win_rate   = pattern_info.get("historical_win_rate_pct", 50.0)
                passes_gate = pattern_info.get("passes_pattern_gate", False)

                if passes_gate:
                    st.success(f"**Predicted Movement:** `{prediction}`  \n**Historical Win Rate:** `{win_rate}%` | **Confidence:** `{conf}`  \n**Gate Status:** ✅ Passed (Clear Directional Setup)")
                else:
                    st.warning(f"**Predicted Movement:** `{prediction}`  \n**Historical Win Rate:** `{win_rate}%` | **Confidence:** `{conf}`  \n**Gate Status:** ⏸️ Vetoed / Holding Cash (Awaiting clear breakout)")

                st.markdown(f"""
                - **Probability UP:** `{pattern_info.get('prob_up_pct', 50)}%`
                - **Probability DOWN:** `{pattern_info.get('prob_down_pct', 50)}%`
                - **Average Expected Move:** `{pattern_info.get('avg_expected_move_pts', 0):+.1f} pts`
                - **Threshold Required:** `{pattern_info.get('min_win_rate_required', 65)}% win rate`
                """)

            with col_p2:
                st.markdown("#### 🔍 Top Similar Historical Market Windows")
                similar_matches = pattern_info.get("top_similar_matches", [])
                if similar_matches:
                    match_df = pd.DataFrame(similar_matches)
                    match_df.rename(columns={
                        "historical_time":  "Historical Date & Time",
                        "similarity_score": "Similarity %",
                        "forward_60m_pts":  "Forward 60m Move (pts)",
                        "forward_60m_pct":  "Move %",
                        "direction":        "Outcome",
                    }, inplace=True)
                    match_df["Similarity %"] = match_df["Similarity %"].apply(lambda x: f"{x*100:.1f}%")
                    st.dataframe(match_df, use_container_width=True, hide_index=True)
                else:
                    st.info("No historical pattern matches found.")

            st.divider()

            # 3. Friction & Net Profit Gatekeeper Analysis
            st.markdown("#### 💰 Net Profit & Brokerage Gatekeeper (Oct 2024 Revised Rates)")
            f_col1, f_col2, f_col3, f_col4 = st.columns(4)
            sample_spread_legs = [
                {"premium": 120.0, "qty": 75 if lab_sym == "NIFTY" else 30, "side": "BUY"},
                {"premium": 50.0,  "qty": 75 if lab_sym == "NIFTY" else 30, "side": "SELL"},
            ]
            f_eval      = evaluate_net_expectancy("SampleSpread", sample_spread_legs,
                                                   estimated_target_profit=1800.0,
                                                   estimated_stop_loss=1200.0,
                                                   historical_win_rate=win_rate / 100.0)
            f_breakdown = f_eval.get("fee_breakdown", {})

            f_col1.metric("Total Round-Trip Friction", f"₹{f_eval.get('total_roundtrip_friction'):,.2f}",
                          help="Brokerage (4 orders) + STT (0.10%) + Exchange (0.03503%) + GST (18%) + Slippage")
            f_col2.metric("Expected Net Payoff",       f"₹{f_eval.get('expected_net_payoff'):+,.2f}",
                          delta="Net of all fees")
            f_col3.metric("Edge-to-Friction Ratio",    f"{f_eval.get('edge_to_friction_ratio')}x",
                          delta="Req: >= 4.0x")
            f_col4.metric("Risk / Reward",             f"1 : {f_eval.get('risk_reward_ratio')}")

            with st.expander("🧾 Exact Regulatory Tax & Brokerage Breakdown (Per Spread)"):
                st.json(f_breakdown)

            st.divider()

            # 4. Live Decision Feed & Reasoning Audit Log
            st.markdown("#### 🧠 Live Quantitative Decision Stream (Audit Trail)")
            decisions = get_recent_decisions(12)
            if decisions:
                for dec in decisions:
                    d_act = dec.get("action", "HOLD")
                    badge = "🟢 ENTER" if d_act == "ENTER" else ("🔴 VETO" if d_act == "VETO" else "🟡 HOLD")
                    with st.expander(f"{badge} [{dec.get('symbol')}] — {dec.get('timestamp')} | Strategy: {dec.get('strategy') or 'None'}"):
                        c_a, c_b = st.columns(2)
                        with c_a:
                            st.write(f"**Spot:** ₹{dec.get('spot', 0):,.2f}")
                            st.write(f"**Pattern Prediction:** `{dec.get('pattern', {}).get('prediction')}` (Conf: `{dec.get('pattern', {}).get('confidence')}`, Win Rate: `{dec.get('pattern', {}).get('win_rate_pct')}%`)")
                            st.write(f"**Pattern Gate:** `{'✅ Passed' if dec.get('pattern', {}).get('passes_gate') else '⏸️ Vetoed'}`")
                        with c_b:
                            st.write(f"**Round-Trip Fees:** ₹{dec.get('friction', {}).get('total_friction', 0):,.2f}")
                            st.write(f"**Edge/Fee Multiple:** `{dec.get('friction', {}).get('edge_to_fee_ratio', 0)}x`")
                            st.write(f"**Playbook Status:** `{dec.get('playbook', {}).get('status')}` ({dec.get('playbook', {}).get('source')})")
                        st.info(f"**Quantitative Rationale:** {dec.get('verdict')}")
            else:
                st.info("Decision logs will stream here as the intraday decision engine evaluates market cycles.")
        else:
            st.warning("Advanced analytics modules not loaded.")

    # ── Tab 2: Active Positions ───────────────────────────────────────────────
    with tab2:
        st.subheader("Active Option Legs")

        if open_pos:
            pos_data = []
            for p in open_pos:
                sign = 1 if p["side"] == "BUY" else -1
                unreal = sign * (p["current_ltp"] - p["entry_price"]) * p["qty"]
                pnl_pct = (unreal / (p["entry_price"] * p["qty"])) * 100 if p["entry_price"] > 0 else 0

                pos_data.append({
                    "ID": p["id"],
                    "Symbol": p["symbol"],
                    "Strike": f"{p['strike']:.0f}{p['option_type']}",
                    "Expiry": p["expiry"],
                    "Side": p["side"],
                    "Lots": p["lots"],
                    "Entry ₹": f"{p['entry_price']:.1f}",
                    "LTP ₹": f"{p['current_ltp']:.1f}",
                    "Unreal P&L": f"₹{unreal:+,.0f}",
                    "P&L %": f"{pnl_pct:+.1f}%",
                    "SL": p.get("stop_loss") or "—",
                    "Target": p.get("target") or "—",
                    "Strategy": p.get("strategy_tag") or "—",
                })

            pos_df = pd.DataFrame(pos_data)
            st.dataframe(pos_df, use_container_width=True, hide_index=True)
        else:
            st.info("🏖️ No open positions currently. The bot is in cash.")

        # All positions (closed + open)
        st.subheader("All Positions (Recent 50)")
        all_pos = data["positions"]
        if all_pos:
            df = pd.DataFrame([{
                "ID": p["id"],
                "Symbol": f"{p['symbol']} {p['strike']:.0f}{p['option_type']}",
                "Side": p["side"],
                "Lots": p["lots"],
                "Entry ₹": p["entry_price"],
                "Exit ₹": p.get("exit_price") or "—",
                "P&L": f"₹{p.get('realized_pnl', 0):+,.0f}" if p["status"] == "CLOSED" else "Open",
                "Status": p["status"],
                "Reason": p.get("reason") or "—",
                "Strategy": p.get("strategy_tag") or "—",
                "Entry Time": p["entry_time"],
            } for p in all_pos])
            st.dataframe(df, use_container_width=True, hide_index=True)

    # ── Tab 3: Greeks ─────────────────────────────────────────────────────────
    with tab3:
        st.subheader("Portfolio Greeks Exposure")

        greeks = compute_net_greeks(open_pos)

        g1, g2, g3, g4 = st.columns(4)
        g1.metric("Δ Net Delta",  f"{greeks['delta']:+.1f}",
                  help="Positive = bullish bias, Negative = bearish bias")
        g2.metric("Θ Net Theta",  f"{greeks['theta']:+.1f} ₹/day",
                  help="Positive = earning time decay, Negative = paying for time")
        g3.metric("ν Net Vega",   f"{greeks['vega']:+.1f}",
                  help="Positive = benefits from IV increase")
        g4.metric("Γ Net Gamma",  f"{greeks['gamma']:+.4f}",
                  help="Rate of delta change")

        if greeks["theta"] > 0:
            st.success(f"✅ Positive theta: earning ₹{greeks['theta']:+.1f}/day from time decay")
        elif greeks["theta"] < 0:
            st.warning(f"⚠️ Negative theta: paying ₹{abs(greeks['theta']):.1f}/day for time")

        if abs(greeks["delta"]) < 10:
            st.info("📐 Portfolio is approximately delta-neutral")
        elif greeks["delta"] > 10:
            st.info(f"📈 Net long bias: Δ = {greeks['delta']:+.1f}")
        else:
            st.info(f"📉 Net short bias: Δ = {greeks['delta']:+.1f}")

        st.divider()
        st.subheader("Per-Leg Greeks (Black-Scholes Model)")
        if open_pos:
            from nse_options_tool import bs_greeks
            today = datetime.date.today()
            leg_data = []
            for p in open_pos:
                sign = 1 if p["side"] == "BUY" else -1
                strike = float(p.get("strike", 25000))
                spot = get_spot_for_symbol(p.get("symbol", "NIFTY"))
                try:
                    exp_dt = datetime.datetime.strptime(p.get("expiry", ""), "%d-%b-%Y").date()
                    T = max((exp_dt - today).days, 1) / 365.0
                except Exception:
                    T = 4.0 / 365.0
                g = bs_greeks(spot, strike, 0.065, T, 0.15, p.get("option_type", "CE"))
                qty = p.get("qty", 75)
                leg_data.append({
                    "Symbol": f"{p['symbol']} {p['strike']:.0f}{p['option_type']}",
                    "Side": p["side"],
                    "Delta (Δ)": round(sign * g["delta"] * qty, 1),
                    "Theta (Θ ₹/day)": round(sign * g["theta"] * qty, 1),
                    "Vega (ν)": round(sign * g["vega"] * qty, 2),
                    "Gamma (Γ)": round(sign * g["gamma"] * qty, 4),
                })
            st.dataframe(pd.DataFrame(leg_data), use_container_width=True, hide_index=True)
            st.caption("✅ Greeks calculated dynamically using Black-Scholes model & current parameters.")

    # ── Tab 4: Daily Reports ──────────────────────────────────────────────────
    with tab4:
        st.subheader("Daily Performance Reports")

        if reports:
            for r in reversed(reports):
                rd = json.loads(r["report_json"]) if isinstance(r["report_json"], str) else {}
                day_n = rd.get("day_number", r["day_number"])
                day_pnl = rd.get("day_pnl", 0)

                with st.expander(f"Day {day_n} — {rd.get('date', '')} | P&L: ₹{day_pnl:+,.0f}",
                                 expanded=(day_n == current_day - 1)):
                    c1, c2, c3, c4 = st.columns(4)
                    c1.metric("Day P&L", f"₹{day_pnl:+,.0f}")
                    c2.metric("Win Rate", f"{rd.get('win_rate_pct', 0):.1f}%")
                    c3.metric("Trades", rd.get("total_trades", 0))
                    c4.metric("Charges", f"₹{rd.get('total_charges', 0):,.0f}")

                    mc1, mc2 = st.columns(2)
                    mc1.metric("Avg Win", f"₹{rd.get('avg_win', 0):,.0f}")
                    mc2.metric("Avg Loss", f"₹{rd.get('avg_loss', 0):,.0f}")
                    st.metric("Expectancy", f"₹{rd.get('expectancy', 0):,.0f}")
        else:
            st.info("📋 No daily reports yet. Reports are generated at 15:35 IST each trading day.")

    # ── Tab 5: Journal ────────────────────────────────────────────────────────
    with tab5:
        st.subheader(f"📓 Trading Journal — Day {selected_day}")
        journal_text = load_journal(selected_day)
        st.markdown(journal_text)

    # ── Tab 6: Strategy Playbook ──────────────────────────────────────────────
    with tab6:
        st.subheader("📘 Strategy Playbook & Governance")
        st.caption(f"Ground Truth Document: rules/strategy_rulebook.md | Synced to NotebookLM ID: {sync.get('notebook_id')}")
        rulebook_path = BASE_DIR / "rules" / "strategy_rulebook.md"
        if rulebook_path.exists():
            st.markdown(rulebook_path.read_text(encoding="utf-8"))
        else:
            st.info("Rulebook file not found.")

    # ── Auto refresh (non-blocking) ──────────────────────────────────────────
    if auto_refresh:
        st.markdown(
            f'<meta http-equiv="refresh" content="{refresh_interval}">',
            unsafe_allow_html=True
        )


if __name__ == "__main__":
    main()

