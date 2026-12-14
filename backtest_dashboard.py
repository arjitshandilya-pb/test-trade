"""
Backtest Dashboard (backtest_dashboard.py)
==========================================
Standalone Streamlit page for running backtests and viewing results.

Run:  streamlit run backtest_dashboard.py
"""

import json
import sys
import time
from pathlib import Path
from datetime import datetime

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).parent))

st.set_page_config(
    page_title="📉 Backtest Dashboard",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

RESULTS_DIR = Path(__file__).parent / "data" / "backtest_results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)


# ── Helpers ───────────────────────────────────────────────────────────────────

def load_latest_result(symbol: str = None) -> dict | None:
    files = sorted(RESULTS_DIR.glob("backtest_*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
    if symbol:
        files = [f for f in files if f"_{symbol.upper()}_" in f.name]
    if not files:
        return None
    return json.loads(files[0].read_text())


def load_all_results() -> list[dict]:
    files = sorted(RESULTS_DIR.glob("backtest_*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
    results = []
    for f in files[:10]:   # last 10
        try:
            d = json.loads(f.read_text())
            d["_filename"] = f.name
            results.append(d)
        except Exception:
            pass
    return results


# ── Sidebar ───────────────────────────────────────────────────────────────────

with st.sidebar:
    st.markdown("## ⚙️ Backtest Settings")
    sym    = st.selectbox("Symbol",   ["NIFTY", "BANKNIFTY"])
    months = st.selectbox("Period",   [1, 2], index=1,
                          format_func=lambda x: f"{x} Month{'s' if x > 1 else ''}")
    cap    = st.number_input("Starting Capital (₹)", min_value=10_000, max_value=5_00_000,
                             value=30_000, step=5_000)
    run_btn = st.button("🚀 Run Backtest", type="primary", use_container_width=True)

    st.divider()
    st.markdown("### 📂 Saved Results")
    all_res = load_all_results()
    if all_res:
        for r in all_res[:5]:
            s = r.get("summary", {})
            ret = s.get("total_return_pct", 0)
            icon = "🟢" if ret >= 0 else "🔴"
            st.caption(f"{icon} {s.get('symbol','?')} | {s.get('period_start','')} → {s.get('period_end','')} | {ret:+.1f}%")
    else:
        st.caption("No saved results yet. Run a backtest above.")


# ── Main Page ─────────────────────────────────────────────────────────────────

st.title("📊 Strategy Backtester — NSE Options")
st.caption("Walk-forward simulation with SMC + Pattern Engine signal stack on 5-minute OHLCV data.")

# ── Run Backtest ──────────────────────────────────────────────────────────────

if run_btn:
    st.info(f"⏳ Running backtest on **{sym}** for **{months} month(s)** from ₹{cap:,.0f} capital…  \n"
            f"This fetches historical data and simulates every 5-minute bar. May take 1-3 minutes.")

    progress  = st.progress(0, text="Fetching historical data…")
    log_box   = st.empty()
    log_lines = []

    # Redirect stdout to capture backtest prints
    import io
    old_stdout = sys.stdout
    sys.stdout = buffer = io.StringIO()

    try:
        from backtest_engine import run_backtest
        progress.progress(10, text="Data fetched. Running simulation…")
        report = run_backtest(symbol=sym, months=months, capital=float(cap), save=True)
        progress.progress(100, text="✅ Backtest complete!")
        sys.stdout = old_stdout
        log_lines = buffer.getvalue().split("\n")
        st.session_state["bt_report"] = report
        st.success("✅ Backtest finished! Scroll down to see results.")
    except Exception as e:
        sys.stdout = old_stdout
        st.error(f"❌ Backtest failed: {e}")
        st.code(buffer.getvalue())

    with st.expander("📋 Backtest Log"):
        st.code("\n".join(log_lines))

# ── Show Results ──────────────────────────────────────────────────────────────

report = st.session_state.get("bt_report") or load_latest_result()

if not report:
    st.info("👆 Configure settings in the sidebar and click **Run Backtest** to start.")
    st.stop()

s  = report.get("summary", {})
ts = report.get("trade_stats", {})
eq = report.get("equity_curve", [])
trades_raw = report.get("trades", [])

st.divider()
st.subheader(f"📈 Results — {s.get('symbol')} | {s.get('period_start')} → {s.get('period_end')}")

# ── KPI Row 1 ─────────────────────────────────────────────────────────────────
k1, k2, k3, k4, k5, k6 = st.columns(6)
ret_pct = s.get("total_return_pct", 0)
k1.metric("Starting Capital",  f"₹{s.get('initial_capital', 0):,.0f}")
k2.metric("Final Capital",     f"₹{s.get('final_capital', 0):,.0f}",
          delta=f"₹{s.get('total_net_pnl', 0):+,.0f}",
          delta_color="normal" if ret_pct >= 0 else "inverse")
k3.metric("Total Return",      f"{ret_pct:+.2f}%",
          delta_color="normal" if ret_pct >= 0 else "inverse")
k4.metric("Win Rate",          f"{ts.get('win_rate_pct', 0):.1f}%")
k5.metric("Profit Factor",     f"{ts.get('profit_factor', 0):.2f}x")
k6.metric("Sharpe Ratio",      f"{ts.get('sharpe_ratio', 0):.2f}")

# ── KPI Row 2 ─────────────────────────────────────────────────────────────────
k7, k8, k9, k10, k11, k12 = st.columns(6)
k7.metric("Total Trades",    ts.get("total_trades", 0))
k8.metric("Avg Win",         f"₹{ts.get('avg_win', 0):+,.0f}")
k9.metric("Avg Loss",        f"₹{ts.get('avg_loss', 0):+,.0f}",
          delta_color="inverse")
k10.metric("Max Drawdown",   f"₹{ts.get('max_drawdown', 0):,.0f}  ({ts.get('max_dd_pct', 0):.1f}%)",
           delta_color="inverse")
k11.metric("Avg R:R",        f"1:{ts.get('avg_rr_ratio', 0):.2f}")
k12.metric("Total Charges",  f"₹{s.get('total_charges', 0):,.0f}")

st.divider()

# ── Equity Curve ──────────────────────────────────────────────────────────────
col_eq, col_dd = st.columns([2, 1])

with col_eq:
    st.markdown("#### 📈 Equity Curve")
    if eq:
        eq_df = pd.DataFrame(eq).set_index("date")
        st.line_chart(eq_df[["equity"]], color=["#4CAF50"])

with col_dd:
    st.markdown("#### 📉 Daily Drawdown")
    if eq:
        eq_df = pd.DataFrame(eq)
        eq_df["date"] = pd.to_datetime(eq_df["date"])
        eq_df = eq_df.set_index("date")
        st.area_chart(eq_df[["drawdown"]], color=["#f44336"])

st.divider()

# ── Directional breakdown ──────────────────────────────────────────────────────
col_b, col_bear, col_exit = st.columns(3)

with col_b:
    st.markdown("#### ↑ Bullish Trades")
    st.metric("Count",    ts.get("bullish_trades", 0))
    st.metric("Win Rate", f"{ts.get('bullish_win_rate', 0):.1f}%",
              delta_color="normal" if ts.get("bullish_win_rate", 0) >= 50 else "inverse")

with col_bear:
    st.markdown("#### ↓ Bearish Trades")
    st.metric("Count",    ts.get("bearish_trades", 0))
    st.metric("Win Rate", f"{ts.get("bearish_win_rate", 0):.1f}%",
              delta_color="normal" if ts.get("bearish_win_rate", 0) >= 50 else "inverse")

with col_exit:
    st.markdown("#### 🚪 Exit Reasons")
    exit_reasons = ts.get("exit_reasons", {})
    if exit_reasons:
        er_df = pd.DataFrame([
            {"Reason": k, "Count": v}
            for k, v in exit_reasons.items()
        ])
        st.dataframe(er_df, use_container_width=True, hide_index=True)

st.divider()

# ── Monthly P&L Breakdown ──────────────────────────────────────────────────────
st.markdown("#### 📅 Monthly P&L Summary")
if eq:
    eq_df = pd.DataFrame(eq)
    eq_df["date"]  = pd.to_datetime(eq_df["date"])
    eq_df["month"] = eq_df["date"].dt.to_period("M").astype(str)
    monthly = eq_df.groupby("month")["day_pnl"].agg(
        Days="count", Total_PnL="sum", Avg_Daily="mean",
        Best_Day="max", Worst_Day="min"
    ).reset_index()
    monthly.columns = ["Month", "Trading Days", "Total P&L (₹)", "Avg Daily (₹)", "Best Day (₹)", "Worst Day (₹)"]
    monthly["Total P&L (₹)"] = monthly["Total P&L (₹)"].round(0)
    monthly["Avg Daily (₹)"] = monthly["Avg Daily (₹)"].round(0)

    def color_pnl(val):
        try:
            color = "color: #4CAF50" if float(val) >= 0 else "color: #f44336"
        except Exception:
            color = ""
        return color

    styled = monthly.style.applymap(color_pnl, subset=["Total P&L (₹)", "Avg Daily (₹)"])
    st.dataframe(styled, use_container_width=True, hide_index=True)

st.divider()

# ── Daily P&L Bar Chart ────────────────────────────────────────────────────────
st.markdown("#### 📊 Daily P&L")
if eq:
    eq_df = pd.DataFrame(eq)
    eq_df["date"] = pd.to_datetime(eq_df["date"])
    eq_df = eq_df.set_index("date")
    st.bar_chart(eq_df["day_pnl"], color="#2196F3")

st.divider()

# ── Trade Log ─────────────────────────────────────────────────────────────────
st.markdown("#### 🗒️ Full Trade Log")
if trades_raw:
    tdf = pd.DataFrame(trades_raw)
    # Select and rename columns
    display_cols = {
        "date":          "Date",
        "entry_time":    "Entry",
        "exit_time":     "Exit",
        "direction":     "Dir",
        "option_type":   "Type",
        "strike":        "Strike",
        "spot_at_entry": "Spot",
        "entry_premium": "Entry ₹",
        "exit_premium":  "Exit ₹",
        "qty":           "Qty",
        "net_pnl":       "Net P&L",
        "exit_reason":   "Reason",
        "smc_score":     "SMC",
        "rr_ratio":      "R:R",
        "atr_at_entry":  "ATR",
    }
    avail = {k: v for k, v in display_cols.items() if k in tdf.columns}
    tdf_display = tdf[list(avail.keys())].rename(columns=avail)

    def row_color(row):
        base = "background-color: rgba(76,175,80,0.08)" if row.get("Net P&L", 0) > 0 \
               else "background-color: rgba(244,67,54,0.08)"
        return [base] * len(row)

    styled_trades = tdf_display.style.apply(row_color, axis=1)
    st.dataframe(styled_trades, use_container_width=True, hide_index=True)

    # Download CSV
    csv = tdf_display.to_csv(index=False)
    st.download_button("⬇️ Download Trade Log (CSV)", csv,
                       file_name=f"backtest_{s.get('symbol')}_{s.get('period_start')}.csv",
                       mime="text/csv")

st.divider()

# ── Config Used ───────────────────────────────────────────────────────────────
with st.expander("⚙️ Backtest Configuration Used"):
    st.json(report.get("config", {}))
