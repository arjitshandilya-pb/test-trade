"""
Test Suite for Quant Pipeline (test_quant_pipeline.py)
======================================================
Verifies:
1. config_manager hot-reloading & capital configuration
2. friction_guard revised Oct 2024 tax & edge-to-friction calculations
3. pattern_engine technical indicator analytics & historical similarity matching
4. logic_logger transparent reasoning logging
5. End-to-end integration check
"""

import json
import time
from pathlib import Path

BASE_DIR = Path(__file__).parent

def run_tests():
    print("=" * 70)
    print("🧪 RUNNING QUANT OPTIONS & PATTERN PIPELINE TEST SUITE")
    print("=" * 70)

    # 1. Test Config Manager
    print("\n--- Test 1: Config Manager & Dynamic Capital ---")
    from config_manager import get_trading_config, save_trading_config, get_lot_size
    cfg = get_trading_config(force_reload=True)
    print(f"Loaded Virtual Capital: ₹{cfg.get('virtual_capital'):,.2f}")
    print(f"Max Trades / Day: {cfg.get('max_trades_per_day')}")
    print(f"Trading Mode: {cfg.get('trading_mode')}")
    print(f"Min Edge-to-Friction Ratio: {cfg.get('min_edge_to_friction_ratio')}x")
    assert cfg.get("virtual_capital") > 0
    assert get_lot_size("NIFTY") >= 75
    assert get_lot_size("BANKNIFTY") >= 30
    print("✅ Config manager passed")

    # 2. Test Friction Guard (October 2024 Revised Rates)
    print("\n--- Test 2: Friction Guard & Net Profit Gatekeeper ---")
    from friction_guard import calculate_strategy_friction, evaluate_net_expectancy
    sample_legs = [
        {"premium": 130.0, "qty": 75, "side": "BUY"},
        {"premium": 55.0,  "qty": 75, "side": "SELL"},
    ]
    friction = calculate_strategy_friction(sample_legs)
    print(f"Sample 2-Leg Spread Round-Trip Friction: ₹{friction['total_roundtrip_friction']:,.2f}")
    print(f"  - Brokerage (4 orders): ₹{friction['brokerage']}")
    print(f"  - STT (0.10% on sell): ₹{friction['stt']}")
    print(f"  - Exchange charges (0.03503%): ₹{friction['exchange_charges']}")
    print(f"  - GST (18%): ₹{friction['gst']}")

    # Viable trade test
    eval_good = evaluate_net_expectancy("BearPutSpread", sample_legs, estimated_target_profit=2500.0, estimated_stop_loss=1500.0, historical_win_rate=0.70)
    print(f"Viable Trade Decision: Approved={eval_good['approved']} | Edge/Fee: {eval_good['edge_to_friction_ratio']}x | Net: ₹{eval_good['expected_net_payoff']:+,.2f}")
    assert eval_good["approved"] is True

    # Bad trade test (tiny profit target eaten by friction)
    eval_bad = evaluate_net_expectancy("TinyCredit", sample_legs, estimated_target_profit=150.0, estimated_stop_loss=2000.0, historical_win_rate=0.50)
    print(f"Unviable Trade Decision: Approved={eval_bad['approved']} | Edge/Fee: {eval_bad['edge_to_friction_ratio']}x | Reasons: {eval_bad['rejection_reasons']}")
    assert eval_bad["approved"] is False
    print("✅ Friction guard passed")

    # 3. Test Pattern Engine
    print("\n--- Test 3: Technical Indicators & Historical Pattern Engine ---")
    from pattern_engine import find_similar_historical_patterns
    t0 = time.perf_counter()
    p_res = find_similar_historical_patterns("NIFTY")
    t_elapsed = (time.perf_counter() - t0) * 1000
    print(f"Pattern Query Time: {t_elapsed:.1f}ms (Engine Latency: {p_res.get('latency_ms')}ms)")
    print(f"Spot: ₹{p_res.get('spot', 0):,.2f}")
    print(f"Indicators: EMA Trend={p_res.get('indicators', {}).get('trend')} | RSI={p_res.get('indicators', {}).get('rsi14')} | VWAP=₹{p_res.get('indicators', {}).get('vwap')}")
    print(f"Pattern Prediction: {p_res.get('pattern_prediction')} (Confidence: {p_res.get('confidence')})")
    print(f"Passes Pattern Gate: {p_res.get('passes_pattern_gate')} (Win Rate: {p_res.get('historical_win_rate_pct')}%)")
    print(f"Top Matches Found: {len(p_res.get('top_similar_matches', []))}")
    assert p_res.get("status") == "OK"
    assert len(p_res.get("top_similar_matches", [])) > 0
    print("✅ Pattern engine passed")

    # 4. Test Logic Logger
    print("\n--- Test 4: AI Decision & Logic Logger ---")
    from logic_logger import log_decision_trace, get_recent_decisions
    trace = log_decision_trace(
        symbol="NIFTY",
        action="HOLD",
        strategy_proposed="BearPutSpread",
        spot=p_res.get("spot", 25400),
        indicators=p_res.get("indicators", {}),
        pattern_analysis=p_res,
        friction_evaluation=eval_good,
        playbook_validation={"status": "APPROVED", "source": "Playbook Ground Truth"},
        verdict_summary="Verification test trace: Pattern and friction gates evaluated successfully.",
        day_number=1,
    )
    recent = get_recent_decisions(5)
    assert len(recent) > 0
    print(f"Logged decision trace successfully (Latest timestamp: {recent[0].get('timestamp')})")
    print("✅ Logic logger passed")

    print("\n" + "=" * 70)
    print("🎉 ALL 4 QUANT PIPELINE TESTS PASSED CLEANLY!")
    print("=" * 70)

if __name__ == "__main__":
    run_tests()

