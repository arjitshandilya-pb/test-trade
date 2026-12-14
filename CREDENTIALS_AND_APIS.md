# 🔑 Credentials, APIs & Production Readiness Audit

This document provides a transparent breakdown of all active tools, data feeds, and API credentials used by the autonomous NSE Options Trading Bot system, along with optional credentials you can add when you wish to transition from autonomous paper-trading to live-broker execution.

---

## 1. Current Active System Status (Zero-Cost / No API Key Needed)

The bot is currently **100% functional, autonomous, and free of paid API requirements**:

| Capability | Source / Engine | Credential Status |
| :--- | :--- | :--- |
| **Live Option Chain & Greeks** | `nse_options_tool.py` via official NSE session cookies | ✅ **Active & Zero-Cost** (No API key needed) |
| **Intraday 5m Candles & Technicals** | `yfinance` (`^NSEI`, `^NSEBANK`) | ✅ **Active & Zero-Cost** (Yahoo Finance real-time feed) |
| **Historical Pattern Similarity Matcher** | `pattern_engine.py` using NumPy/SciPy vector search | ✅ **Active & Zero-Cost** (Local matrix computation < 15ms) |
| **Net-Profit & Friction Gatekeeper** | `friction_guard.py` (Oct 2024 SEBI/NSE revised tariff) | ✅ **Active & Built-in** (Exact STT, GST, Exchange charges) |
| **Paper-Broker Ledger** | SQLite `paper_trading.db` | ✅ **Active & Local** (Safe sandbox) |
| **Strategy Playbook & EOD Audit** | NotebookLM MCP (`notebooklm-mcp`) | ✅ **Active & Authenticated** (Account: `nomansland552@gmail.com`, Notebook: `a6e9a52c-6e07-4bde-8048-5f01fb473c85`) |

---

## 2. Optional APIs You Can Add If Desired

If you want to transition from autonomous paper-trading to live capital trading or add multi-model AI agent swarms, you can populate `.env` with any of the following optional credentials:

### A. Live Broker Execution (Real Cash Orders)

If and when you want the bot to place real orders directly on the NSE exchange instead of virtual paper trading:

```env
# Choose ONE broker provider:

# 1. Zerodha Kite Connect (₹2,000/mo API subscription)
ZERODHA_API_KEY=your_kite_api_key_here
ZERODHA_API_SECRET=your_kite_api_secret_here
ZERODHA_ACCESS_TOKEN=your_daily_request_token_here

# 2. Angel One SmartAPI (Free API)
ANGEL_CLIENT_CODE=your_client_code
ANGEL_API_KEY=your_smartapi_key
ANGEL_PIN=your_mpin
ANGEL_TOTP_SECRET=your_totp_secret_key

# 3. Dhan HQ (Free API for traders)
DHAN_CLIENT_ID=your_dhan_client_id
DHAN_ACCESS_TOKEN=your_dhan_access_token
```

### B. Direct LLM Swarm APIs (Optional Speed Boost)

Currently, strategic rules and audits run through your authenticated NotebookLM MCP vault. If you also want direct sub-second LLM reasoning for the intraday 5-minute loop:

```env
# Google Gemini API (For ultra-fast Gemini 2.0 Flash / Pro decisions)
GEMINI_API_KEY=your_gemini_api_key_here

# Groq Cloud API (For ultra-low latency < 200ms Llama-3 inference)
GROQ_API_KEY=your_groq_api_key_here
```

---

## 3. How to Check & Apply Your Configuration

All capital, risk parameters, and anti-churn limits are dynamically configured in:
[`trading_config.json`](file:///c:/Users/Dell/Desktop/projects/trading/trading_config.json)

```json
{
  "virtual_capital": 100000.0,
  "max_capital_per_trade_pct": 25.0,
  "max_daily_drawdown_pct": 2.0,
  "max_daily_drawdown_amount": 2000.0,
  "max_trades_per_day": 3,
  "reentry_cooldown_minutes": 30,
  "lot_size_multiplier": 1,
  "min_edge_to_friction_ratio": 3.0,
  "min_pattern_win_rate_pct": 60.0,
  "trading_mode": "CONSERVATIVE"
}
```

You can change these values:
1. Directly in `trading_config.json`.
2. Through the interactive **"⚙️ Capital & Risk Allocation"** settings panel in the Streamlit Dashboard sidebar.

