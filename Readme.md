# 🏦 Autonomous 7-Day NSE Options Paper-Trading Bot (NIFTY & BANKNIFTY)

A modular, autonomous AI decision-making paper trading bot built for live market hours (09:15 to 15:30 IST) on the National Stock Exchange of India (NSE).

---

## 🏗️ System Architecture

```
                    ┌─────────────────────────────────────┐
                    │  🌐 NSE Public Market JSON APIs     │
                    │  (AllIndices, Option Chain v3)      │
                    └──────────────────┬──────────────────┘
                                       │ curl_cffi session
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│ 📦 nse_options_tool.py                                                          │
│  - Black-Scholes Engine: Pricing & Greeks (Δ, Γ, Θ, ν, ρ)                      │
│  - Volatility Model: Newton-Raphson IV & Volatility Smile/Skew                 │
│  - Market Indicators: PCR (OI-weighted), Max Pain Strike, ATM Straddle          │
│  - Strategy Generator: IV Regime + PCR + Support/Resistance Rules              │
└──────────────────────────────────────┬──────────────────────────────────────────┘
                                       │ live chain quotes & analytics
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│ 🤖 run_7day_test.py (7-Day Autonomous Scheduler)                                │
│  - 09:00 IST: Pre-Market Analysis & Day Plan -> logs/day_X_journal.md            │
│  - 09:20–15:15 IST: 5-minute Intraday Loop                                     │
│     * Live MTM update on all active legs                                        │
│     * Daily Drawdown Circuit Breaker (-₹10,000 / 2% hard stop)                  │
│     * Rule-based AI Decision Engine (Max 2 concurrent strategies)               │
│     * Soft entry cutoff at 14:30 IST                                            │
│  - 15:15 IST: Automatic Intraday Square-off                                     │
│  - 15:35 IST: Post-Market Report -> data/day_X_report.json & AI Self-Critique   │
└──────────────────────────────────────┬──────────────────────────────────────────┘
                                       │ execution calls & MTM updates
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│ 🏦 paper_broker_mcp.py (FastMCP Virtual Broker Server)                          │
│  - Virtual Capital: ₹5,00,000 in paper_trading.db (SQLite with WAL mode)        │
│  - SPAN Margin Relief: Capped by spread width for defined-risk spreads          │
│  - Realistic Charges: ₹20 brokerage + STT + exchange + SEBI + 0.05% slippage   │
│  - Strict Ledger: Total Equity = Cash + Long Market Value - Short Liability     │
│  - Tools: get_portfolio_state, place_option_order, close_position,              │
│           update_mtm_and_check_risk, generate_daily_report                      │
└──────────────────────────────────────┬──────────────────────────────────────────┘
                                       │ SQLite queries (cached 5s)
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│ 📊 dashboard.py (Streamlit Web Dashboard)                                       │
│  - Tab 1: 7-Day Equity Curve & Daily P&L Bars                                   │
│  - Tab 2: Active Option Legs & 50 Most Recent Trades                            │
│  - Tab 3: Dynamic Black-Scholes Portfolio Greeks (Net Δ, Θ, ν, Γ)               │
│  - Tab 4: Comprehensive Daily Performance Reports & Win-Loss Metrics            │
│  - Tab 5: Interactive Trading Journal & AI Reasoning Audit Trail                │
└─────────────────────────────────────────────────────────────────────────────────┘
```

---

## 📁 Project Structure

```
trading/
│
├── paper_broker_mcp.py      # FastMCP virtual broker with SQLite persistence
├── nse_options_tool.py      # Black-Scholes Greeks, PCR, Max Pain & NSE fetcher
├── run_7day_test.py         # Autonomous 7-day scheduler and decision engine
├── dashboard.py             # Streamlit live monitoring web dashboard
├── mcp_config.json          # MCP server client configuration
├── paper_trading.db         # SQLite database (auto-created)
├── 7day_state.json          # Persistent state tracker across 7 days
│
├── logs/                    # Daily markdown trading journals
│   ├── day_1_journal.md
│   ├── day_2_journal.md
│   └── ...
│
└── data/                    # Daily JSON performance reports
    ├── day_1_report.json
    ├── day_2_report.json
    └── ...
```

---

## ⚡ Quick Start & CLI Commands

### 1. Verify Dependencies
Dependencies are installed in the workspace environment:
```bash
python -c "import fastmcp, curl_cffi, pandas, scipy, streamlit, rich; print('Environment ready!')"
```

### 2. Run the 7-Day Autonomous Test Runner

#### Option A: Full Live Market Hours (09:15 to 15:30 IST)
Runs automatically across 7 consecutive trading days according to the official NSE market calendar:
```bash
python run_7day_test.py
```

#### Option B: Fast Simulated Test (Recommended for smoke tests & verification)
Executes all 7 trading days end-to-end with simulated time progression in ~30 seconds:
```bash
python run_7day_test.py --fast
```

#### Option C: Resume from Specific Day
```bash
python run_7day_test.py --day 3
```

### 3. Launch the Live Streamlit Dashboard
Start the dashboard in a separate terminal:
```bash
streamlit run dashboard.py
```
Open **`http://localhost:8501`** in your browser.

---

## ⚙️ Strategy Selection Rules

The AI Decision Engine evaluates market conditions every 5 minutes:

| Regime | Condition | Strategy | Implementation |
|---|---|---|---|
| **High IV (>18%)** | PCR > 1.1 & Spot < MaxPain | **Bull Put Spread** | Sell OTM Put + Buy lower OTM Put |
| **High IV (>18%)** | PCR < 0.9 & Spot > MaxPain | **Bear Call Spread** | Sell OTM Call + Buy higher OTM Call |
| **High IV (>18%)** | 0.9 ≤ PCR ≤ 1.2 | **Iron Condor** | Sell OTM Call Spread + Sell OTM Put Spread |
| **Low IV (≤18%)** | PCR > 1.1 | **Bull Call Spread** | Buy ATM Call + Sell OTM Call |
| **Low IV (≤18%)** | PCR ≤ 1.1 | **Bear Put Spread** | Buy ATM Put + Sell OTM Put |

### Risk Limits Enforced:
- **Maximum 2 Open Strategies** simultaneously.
- **No new entries after 14:30 IST**.
- **Auto Square-off at 15:15 IST** (no overnight gap risk).
- **Hard Daily Max Drawdown of 2% (₹10,000)**: Immediate circuit breaker squares off all positions and halts trading for the remainder of the day.

---

## 🧪 Paper Broker Ledger & Margin Model

- **Initial Capital:** ₹5,00,000 virtual cash.
- **Long Option Legs:** Full premium debited from cash.
- **Short Option Legs (Defined-Risk Spreads):** SPAN relief applied ($\text{Spread Width} \times \text{Lot Size} \times 1.25$).
- **Realistic Transaction Costs:**
  - Brokerage: ₹20 flat per executed order
  - STT: 0.0125% buy premium / 0.0625% sell premium
  - Exchange Turnover: 0.053%
  - SEBI Charges: ₹10 / crore
  - Stamp Duty: 0.003% (buy side)
  - Slippage: 0.05% on execution price
- **Accounting Invariant:**
  $$\text{Total Equity} = \text{Cash} + \sum (\text{Long Option Value}) - \sum (\text{Short Option Liability})$$

#   T r a d i n g - b o t  
 