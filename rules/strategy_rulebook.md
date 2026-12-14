# 📘 NSE Options 7-Day Bot — Strategy Rulebook & Trading Playbook

## 1. Core Philosophy & Governance
- **Asset Classes:** NSE Index Options on NIFTY 50 and BANKNIFTY.
- **Account Capital:** Configurable via `trading_config.json` (Default ₹1,00,000 baseline).
- **Trading Mode:** 100% Autonomous quantitative paper trading with multi-gate pre-trade screening.
- **Net-Profit Focus:** Zero-tolerance for transaction friction bleed; all trades must pass the 3.0x Edge-to-Friction multiple.

---

## 2. Market Timing & Anti-Churn Rules
- **09:00 IST (Pre-Market):** Pull market breadth, index spot prices, option chain Greeks, PCR, and Max Pain. Formulate daily outlook and risk budget.
- **09:25 IST (Intraday Start):** First 5-minute decision evaluation cycle begins.
- **14:30 IST (Entry Cutoff):** **STRICT RULE**: Absolutely no new strategy entries permitted after 14:30 IST. Only position management, trailing SLs, and target profit-taking allowed.
- **15:15 IST (Auto Square-off):** **MANDATORY**: Auto square-off all open intraday legs. Zero overnight gap risk permitted.
- **Anti-Overtrading Caps:**
  - Maximum **3 strategy entries per day** (hard anti-churn cap).
  - Minimum **30-minute cooldown** between exits and new entries to prevent revenge-trading and commission drag.

---

## 3. Strict Risk Limits & Quantitative Gates
- **Daily Max Drawdown:** **2.0% of virtual capital** (e.g. ₹2,000 on ₹1,00,000 capital).
  - If cumulative MTM + realized P&L hits -2.0% at any point, ALL positions are instantly squared off and trading is locked for the remainder of the session.
- **Historical Pattern Similarity Gate:**
  - Current intraday normalized price action is compared against rolling historical 30-day index sessions.
  - Requires a minimum **60% historical directional win rate** and clear movement prediction (Bullish or Bearish Expansion).
  - If pattern matches indicate sideways chop or conflict with EMA trend, the bot **HOLDS CASH**.
- **Friction & Brokerage Gatekeeper (Oct 2024 SEBI/NSE Revised Tariff):**
  - Evaluates full round-trip costs: Brokerage ₹20/order, STT 0.10% on sell premium, Exchange txn 0.03503%, SEBI turnover, GST 18%, and slippage.
  - Requires **Edge-to-Friction Ratio >= 3.0x** (Expected target profit must cover total round-trip fees at least 3-fold).
  - Net Expected Payoff after all regulatory charges must be strictly positive ($E > 0$).
- **Strategy Concurrency Limit:** Maximum **2 active strategies** at any time.
- **Capital Safety Floor:** Maintain at least 15% unencumbered free cash. Block new entries if free cash drops below this threshold.
- **Position Sizing:** Scaled by `lot_size_multiplier` (Default 1 lot per leg: NIFTY 75, BANKNIFTY 30).
- **Legged Execution Protection:** If any leg of a multi-leg spread fails or is rejected, companion legs placed in that cycle must be immediately unwound.

---

## 4. Strategy Selection Matrix

### A. High Volatility Regime (ATM Implied Volatility > 18%)
*Premium Selling & Credit Capture Focus:*
1. **Bull Put Spread:**
   - *Condition:* PCR > 1.1 (Bullish sentiment) AND Spot < Max Pain strike.
   - *Structure:* SELL OTM Put (ATM - spread width) + BUY OTM Put (ATM - 2x spread width).
   - *Exit:* Target = 50% credit captured; SL = Short leg premium doubles.
2. **Bear Call Spread:**
   - *Condition:* PCR < 0.9 (Bearish sentiment) AND Spot > Max Pain strike.
   - *Structure:* SELL OTM Call (ATM + spread width) + BUY OTM Call (ATM + 2x spread width).
   - *Exit:* Target = 50% credit captured; SL = Short leg premium doubles.
3. **Iron Condor:**
   - *Condition:* 0.9 <= PCR <= 1.2 (Neutral / Range-bound).
   - *Structure:* Bull Put Spread + Bear Call Spread combined.
   - *Exit:* Target = 50% total net credit; SL = 2x total credit collected.

### B. Low Volatility Regime (ATM Implied Volatility <= 18%)
*Defined-Risk Debit Spreads / Directional Moves Focus:*
1. **Bull Call Spread:**
   - *Condition:* PCR > 1.1 (Bullish bias).
   - *Structure:* BUY ATM Call + SELL OTM Call (ATM + spread width).
   - *Exit:* Target = 2x net debit paid; SL = 50% of net debit lost.
2. **Bear Put Spread:**
   - *Condition:* PCR <= 1.1 (Bearish / Neutral bias).
   - *Structure:* BUY ATM Put + SELL OTM Put (ATM - spread width).
   - *Exit:* Target = 2x net debit paid; SL = 50% of net debit lost.

---

## 5. Strike & Spread Specifications
- **NIFTY 50:**
  - Strike Step: 50 points
  - Spread Width: 200 points
  - Wing Offset: 200 points
- **BANKNIFTY:**
  - Strike Step: 100 points
  - Spread Width: 500 points
  - Wing Offset: 500 points

---

## 6. Audit & Continuous Learning Protocol
- Every post-market session uploads the complete day's trade journal into NotebookLM.
- The auditor analyzes:
  1. Did any trade enter after 14:30 IST? (Violation)
  2. Was the daily drawdown respected? (Pass/Fail)
  3. Was theta decay captured effectively versus gamma risk?
  4. What specific strike distance or SL adjustment should be applied on Day X+1?

