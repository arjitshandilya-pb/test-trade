"""
AI Decision & Logic Logger (logic_logger.py)
=============================================
Records full quantitative reasoning traces into:
  - data/decision_logic.jsonl (structured JSON lines for dashboard parsing)
  - logs/decision_logic_feed.md (human-readable live decision stream)

Captures:
  1. Market Pulse & Technical Indicators (EMA 9/21, VWAP, RSI, ATR)
  2. Historical Pattern Similarity Match & Probability
  3. Friction & Net Profit Gatekeeper Analysis (Brokerage, STT, Edge/Fee ratio)
  4. NotebookLM Playbook Rule Verification
  5. Final Action (ENTER / HOLD / VETO) and quantitative reasoning
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = BASE_DIR / "logs"

JSONL_FILE = DATA_DIR / "decision_logic.jsonl"
FEED_MD_FILE = LOGS_DIR / "decision_logic_feed.md"


def log_decision_trace(
    symbol: str,
    action: str,  # "ENTER", "HOLD", "VETO"
    strategy_proposed: Optional[str],
    spot: float,
    indicators: Dict,
    pattern_analysis: Dict,
    friction_evaluation: Optional[Dict],
    playbook_validation: Optional[Dict],
    verdict_summary: str,
    day_number: int = 1,
) -> Dict:
    """
    Log an end-to-end quantitative decision record with full transparency.
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    record = {
        "timestamp": now_ist,
        "day": day_number,
        "symbol": symbol.upper(),
        "action": action.upper(),
        "strategy": strategy_proposed,
        "spot": spot,
        "indicators": indicators or {},
        "pattern": {
            "prediction": pattern_analysis.get("pattern_prediction", "N/A"),
            "confidence": pattern_analysis.get("confidence", "N/A"),
            "win_rate_pct": pattern_analysis.get("historical_win_rate_pct", 0),
            "passes_gate": pattern_analysis.get("passes_pattern_gate", False),
            "avg_move_pts": pattern_analysis.get("avg_expected_move_pts", 0),
            "similar_matches": pattern_analysis.get("top_similar_matches", []),
            "latency_ms": pattern_analysis.get("latency_ms", 0),
        } if pattern_analysis else {},
        "friction": {
            "approved": friction_evaluation.get("approved", False) if friction_evaluation else True,
            "target_profit": friction_evaluation.get("expected_target_profit", 0) if friction_evaluation else 0,
            "stop_loss": friction_evaluation.get("expected_stop_loss", 0) if friction_evaluation else 0,
            "total_friction": friction_evaluation.get("total_roundtrip_friction", 0) if friction_evaluation else 0,
            "edge_to_fee_ratio": friction_evaluation.get("edge_to_friction_ratio", 0) if friction_evaluation else 0,
            "reasons": friction_evaluation.get("rejection_reasons", []) if friction_evaluation else [],
        } if friction_evaluation else {},
        "playbook": {
            "status": playbook_validation.get("status", "N/A") if playbook_validation else "N/A",
            "approved": playbook_validation.get("approved", True) if playbook_validation else True,
            "reason": playbook_validation.get("reason", "") if playbook_validation else "",
            "source": playbook_validation.get("source", "") if playbook_validation else "",
        } if playbook_validation else {},
        "verdict": verdict_summary,
    }

    # 1. Append to JSONL
    with open(JSONL_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")

    # 2. Append markdown entry to decision feed
    status_emoji = {"ENTER": "🟢 ENTER", "HOLD": "🟡 HOLD / WAIT", "VETO": "🔴 VETO / PROTECT"}.get(action.upper(), "⚪")
    md_entry = f"""
### {status_emoji} [{symbol}] — {now_ist}
- **Strategy:** `{strategy_proposed or 'None'}` | **Spot:** ₹{spot:,.2f}
- **Market Pulse:** EMA Trend: `{indicators.get('trend', 'N/A')}` | RSI: `{indicators.get('rsi14', 'N/A')}` | VWAP: ₹{indicators.get('vwap', 'N/A')}
- **Historical Pattern Match:** Prediction: `{record['pattern'].get('prediction')}` (Conf: {record['pattern'].get('confidence')}, Win Rate: {record['pattern'].get('win_rate_pct')}%) | Match Latency: `{record['pattern'].get('latency_ms')}ms`
- **Friction Guard:** Round-trip Fees: ₹{record['friction'].get('total_friction')} | Edge/Fee: `{record['friction'].get('edge_to_fee_ratio')}x` | Net Profit Approved: `{record['friction'].get('approved')}`
- **Playbook Guard:** `{record['playbook'].get('status')}` ({record['playbook'].get('source')})
- **Reasoning:** {verdict_summary}

---
"""
    with open(FEED_MD_FILE, "a", encoding="utf-8") as f:
        f.write(md_entry)

    return record


def get_recent_decisions(limit: int = 20) -> List[Dict]:
    """Retrieve the most recent decision logs for the dashboard."""
    if not JSONL_FILE.exists():
        return []

    lines = []
    try:
        with open(JSONL_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    lines.append(json.loads(line))
        return list(reversed(lines[-limit:]))
    except Exception:
        return []

