"""
Friction Guard (friction_guard.py)
==================================
Net-Profit and Brokerage Gatekeeper for NSE Index Options.
Implements the revised October 1, 2024 NSE regulatory tariff:
  - Brokerage: ₹20 per executed leg
  - STT: 0.10% on sell-side options premium turnover
  - Exchange Txn Charges: 0.03503% on both buy & sell premium turnover
  - SEBI Turnover Charges: ₹10 per crore (0.0001%)
  - Stamp Duty: 0.003% on buy-side premium turnover
  - GST: 18% on (Brokerage + Exchange Txn + SEBI)
  - Slippage: 0.05% of traded premium

Strictly evaluates trade proposals to guarantee net profitability after all fees.
Vetoes any trade where:
  1. Net Expected Profit <= 0
  2. Edge-to-Friction Ratio < min_edge_to_friction_ratio (default 3.0x)
"""

from typing import Dict, List, Tuple
from config_manager import get_trading_config

# ── October 2024 Revised NSE Options Tariff ────────────────────────────────────
BROKERAGE_PER_ORDER = 20.0        # ₹20 flat per executed order
STT_SELL_OPTION = 0.0010          # 0.10% on sell premium (raised Oct 1, 2024)
STT_BUY_OPTION = 0.0              # 0.0% on buy side
EXCHANGE_TXN_RATE = 0.0003503     # 0.03503% uniform "True to Label" rate
SEBI_TURNOVER_RATE = 0.000001     # ₹10 per crore (0.0001%)
STAMP_DUTY_BUY = 0.00003          # 0.003% on buy side only
GST_RATE = 0.18                   # 18% on (Brokerage + Exchange + SEBI)
DEFAULT_SLIPPAGE = 0.0005         # 0.05% simulated execution slippage


def compute_leg_roundtrip_friction(
    premium: float,
    qty: int,
    side: str,  # "BUY" or "SELL" at entry
    brokerage_override: float = None,
    slippage_override: float = None,
) -> Dict[str, float]:
    """
    Compute total round-trip transaction costs for a single option leg
    (Entry order + Exit order).
    """
    cfg = get_trading_config()
    brokerage = brokerage_override if brokerage_override is not None else cfg.get("brokerage_per_order", BROKERAGE_PER_ORDER)
    slip_rate = (slippage_override if slippage_override is not None else cfg.get("slippage_pct", 0.05)) / 100.0

    notional = premium * qty

    # 1. Brokerage (Entry + Exit = 2 orders per leg)
    total_brokerage = brokerage * 2.0

    # 2. STT: Levied once on the sell side (either entry sell, or exit sell of a bought leg)
    stt = notional * STT_SELL_OPTION

    # 3. Exchange transaction charges (both entry and exit)
    exchange_charges = notional * 2.0 * EXCHANGE_TXN_RATE

    # 4. SEBI turnover fee (both entry and exit)
    sebi_charges = notional * 2.0 * SEBI_TURNOVER_RATE

    # 5. Stamp duty (applied on the buy side once)
    stamp_duty = notional * STAMP_DUTY_BUY

    # 6. GST: 18% on (Brokerage + Exchange + SEBI)
    gst = (total_brokerage + exchange_charges + sebi_charges) * GST_RATE

    # 7. Slippage on entry and exit
    slippage = notional * 2.0 * slip_rate

    total_friction = total_brokerage + stt + exchange_charges + sebi_charges + stamp_duty + gst + slippage

    return {
        "brokerage": round(total_brokerage, 2),
        "stt": round(stt, 2),
        "exchange_charges": round(exchange_charges, 2),
        "sebi_charges": round(sebi_charges, 2),
        "stamp_duty": round(stamp_duty, 2),
        "gst": round(gst, 2),
        "slippage": round(slippage, 2),
        "total_roundtrip_friction": round(total_friction, 2),
    }


def calculate_strategy_friction(legs: List[Dict]) -> Dict[str, float]:
    """
    Calculate full round-trip friction for a multi-leg spread strategy.
    legs: list of dicts with keys: 'premium', 'qty', 'side'
    """
    totals = {
        "brokerage": 0.0,
        "stt": 0.0,
        "exchange_charges": 0.0,
        "sebi_charges": 0.0,
        "stamp_duty": 0.0,
        "gst": 0.0,
        "slippage": 0.0,
        "total_roundtrip_friction": 0.0,
        "num_orders": len(legs) * 2,
    }

    for leg in legs:
        prem = float(leg.get("premium", 50.0))
        qty = int(leg.get("qty", 75))
        side = leg.get("side", "BUY").upper()
        res = compute_leg_roundtrip_friction(prem, qty, side)
        for k in ["brokerage", "stt", "exchange_charges", "sebi_charges", "stamp_duty", "gst", "slippage", "total_roundtrip_friction"]:
            totals[k] = round(totals[k] + res[k], 2)

    return totals


def evaluate_net_expectancy(
    strategy_name: str,
    legs: List[Dict],
    estimated_target_profit: float,
    estimated_stop_loss: float,
    historical_win_rate: float = 0.65,
) -> Dict:
    """
    Evaluate expected net profitability after all brokerage, STT, and exchange taxes.
    Enforces minimum Edge-to-Friction ratio threshold.
    """
    cfg = get_trading_config()
    min_ratio = cfg.get("min_edge_to_friction_ratio", 3.0)

    friction_breakdown = calculate_strategy_friction(legs)
    total_friction = friction_breakdown["total_roundtrip_friction"]

    win_rate = max(0.1, min(0.9, historical_win_rate))
    loss_rate = 1.0 - win_rate

    # Mathematical Expectancy: E = (P_win * Target) - (P_loss * SL) - Friction
    expected_gross_reward = estimated_target_profit
    expected_gross_loss = estimated_stop_loss
    expected_gross_payoff = (win_rate * expected_gross_reward) - (loss_rate * expected_gross_loss)
    expected_net_payoff = expected_gross_payoff - total_friction

    # Edge to Friction ratio: How many times does target reward cover transaction friction?
    edge_to_friction_ratio = round(expected_gross_reward / max(1.0, total_friction), 2)
    risk_reward_ratio = round(expected_gross_reward / max(1.0, expected_gross_loss), 2)

    # Decision Gates
    approved = True
    rejection_reasons = []

    if expected_net_payoff <= 0:
        approved = False
        rejection_reasons.append(
            f"Negative Net Expectancy (-₹{abs(expected_net_payoff):.1f}). "
            f"Gross expected payoff ₹{expected_gross_payoff:.1f} is wiped out by ₹{total_friction:.1f} transaction friction."
        )

    if edge_to_friction_ratio < min_ratio:
        approved = False
        rejection_reasons.append(
            f"Insufficient Edge-to-Friction Ratio: {edge_to_friction_ratio}x < {min_ratio}x minimum. "
            f"Expected target (₹{expected_gross_reward:.1f}) must be at least {min_ratio}x round-trip fees (₹{total_friction:.1f})."
        )

    return {
        "approved": approved,
        "strategy": strategy_name,
        "expected_target_profit": round(expected_gross_reward, 2),
        "expected_stop_loss": round(expected_gross_loss, 2),
        "total_roundtrip_friction": total_friction,
        "expected_net_payoff": round(expected_net_payoff, 2),
        "edge_to_friction_ratio": edge_to_friction_ratio,
        "risk_reward_ratio": risk_reward_ratio,
        "min_ratio_required": min_ratio,
        "rejection_reasons": rejection_reasons,
        "fee_breakdown": friction_breakdown,
    }


if __name__ == "__main__":
    # Test a 2-leg NIFTY Bear Put Spread
    sample_legs = [
        {"premium": 130.0, "qty": 75, "side": "BUY"},
        {"premium": 55.0,  "qty": 75, "side": "SELL"},
    ]
    eval_result = evaluate_net_expectancy(
        strategy_name="BearPutSpread",
        legs=sample_legs,
        estimated_target_profit=1800.0,
        estimated_stop_loss=1200.0,
        historical_win_rate=0.65,
    )
    import json
    print("Friction Guard Evaluation:")
    print(json.dumps(eval_result, indent=2))

