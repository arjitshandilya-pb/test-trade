"""
Verification Script for NotebookLM Integration (test_notebook_integration.py)
=============================================================================
Verifies:
1. STRATEGY_NOTEBOOK_ID binding in NotebookLM.
2. fetch_premarket_rules() querying live strategy constraints.
3. validate_trade_against_playbook() approving compliant trades and rejecting violations.
4. push_daily_journal_and_audit() uploading a test journal and obtaining an AI post-market audit.
5. Persistent sync status for the Streamlit dashboard in data/notebook_sync.json.
"""

import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent
LOGS_DIR = BASE_DIR / "logs"
LOGS_DIR.mkdir(exist_ok=True)

from notebook_bridge import (
    load_config,
    get_sync_status,
    fetch_premarket_rules,
    validate_trade_against_playbook,
    push_daily_journal_and_audit,
    _run_nlm_command,
)

def run_tests():
    print("=" * 70)
    print("🧪 STARTING NOTEBOOKLM MCP INTEGRATION VERIFICATION")
    print("=" * 70)

    # Test 1: Verify notebook binding
    print("\n--- Test 1: Confirm Bound Notebook ID ---")
    cfg = load_config()
    target_id = cfg["STRATEGY_NOTEBOOK_ID"]
    print(f"Target Notebook ID: {target_id}")

    list_res = _run_nlm_command(["notebook", "list", "--json"], timeout=30)
    assert list_res.get("status") == "OK", f"Failed to list notebooks: {list_res}"
    raw_data = list_res.get("data")
    if isinstance(raw_data, list):
        notebooks = raw_data
    elif isinstance(raw_data, dict):
        notebooks = raw_data.get("notebooks", [])
    else:
        notebooks = []
    matched = [nb for nb in notebooks if (nb.get("id") == target_id or nb.get("notebook_id") == target_id)]
    assert len(matched) > 0, f"Target notebook {target_id} not found in user's notebooks!"
    nb_obj = matched[0]
    print(f"✅ Notebook verified: '{nb_obj.get('title')}' (ID: {nb_obj.get('id') or nb_obj.get('notebook_id')}, Sources: {nb_obj.get('source_count')})")

    # Test 2: Fetch Pre-Market Rules
    print("\n--- Test 2: Fetch Pre-Market Strategy Rules ---")
    rules = fetch_premarket_rules(1)
    print(f"Status: {rules.get('status')} | Source: {rules.get('source')}")
    assert rules.get("rules_text"), "Pre-market rules text is empty!"
    print(f"Rules Preview:\n{rules['rules_text'][:350]}...\n")
    print("✅ Pre-market rules fetched successfully")

    # Test 3: Validate Trades against Playbook
    print("\n--- Test 3: Validate Trades Against Playbook ---")
    # 3a. Compliant trade
    valid_trade = {
        "symbol": "NIFTY",
        "strategy": "IronCondor",
        "entry_time": "10:30",
        "spot": 25450,
        "atm_iv": 19.5,
        "pcr": 1.05,
    }
    print(f"Evaluating compliant trade proposal (10:30 IST IronCondor)...")
    val_valid = validate_trade_against_playbook(valid_trade)
    print(f"Result: {val_valid.get('decision')} | Approved: {val_valid.get('approved')} | Source: {val_valid.get('source')}")
    assert val_valid.get("approved") is True, f"Expected compliant trade to be approved, got: {val_valid}"
    print("✅ Compliant trade approved")

    # 3b. Non-compliant trade (entered at 14:45 IST, after 14:30 cutoff)
    invalid_trade = {
        "symbol": "NIFTY",
        "strategy": "BullPutSpread",
        "entry_time": "14:45",
        "spot": 25450,
        "atm_iv": 16.0,
        "pcr": 1.15,
    }
    print(f"\nEvaluating violating trade proposal (14:45 IST, past cutoff)...")
    val_invalid = validate_trade_against_playbook(invalid_trade)
    print(f"Result: {val_invalid.get('decision')} | Approved: {val_invalid.get('approved')} | Reason: {val_invalid.get('reason')}")
    assert val_invalid.get("approved") is False, f"Expected late trade to be rejected, got: {val_invalid}"
    print("✅ Late trade successfully vetoed by playbook rules")

    # Test 4: Push Test Journal & Receive Post-Market Audit
    print("\n--- Test 4: Push Test Journal & Obtain Post-Market Audit ---")
    test_journal = LOGS_DIR / "day_0_test_journal.md"
    test_journal.write_text(
        "# Trading Journal — Day 0 (Test Verification)\n"
        "**Date:** Monday, 23 Nov 2026\n"
        "**Mode:** Integration Verification\n\n"
        "## PRE-MARKET ANALYSIS — 09:00 IST\n"
        "- NIFTY Spot: 25,450 | PCR: 1.05 | ATM IV: 14.8%\n"
        "- Outlook: Range-bound neutral regime; target Iron Condor or defined debit spreads.\n\n"
        "## TRADE ENTRY [NIFTY] — 10:15 IST\n"
        "- **Strategy:** IronCondor\n"
        "- **Legs:** SELL 25650 CE, BUY 25850 CE, SELL 25250 PE, BUY 25050 PE\n"
        "- **Status:** Executed cleanly, SPAN margin applied, brokerage ₹80\n\n"
        "## POST-MARKET REPORT & SELF-CRITIQUE — 15:35 IST\n"
        "- Realized P&L: +₹3,250\n"
        "- Drawdown: None (0.0%)\n"
        "- Theta captured: ₹1,420\n"
        "- Rule Compliance: All entries before 14:30 IST, squared off at 15:15 IST.\n",
        encoding="utf-8"
    )

    audit_res = push_daily_journal_and_audit(0, str(test_journal))
    print(f"Audit Status: {audit_res.get('status')}")
    print(f"Source ID in NotebookLM: {audit_res.get('source_id')}")
    print(f"Audit Excerpt:\n{audit_res.get('audit_text')[:400]}...\n")
    assert audit_res.get("status") == "OK", f"Audit failed: {audit_res}"
    assert "NOTEBOOKLM POST-MARKET AUDIT" in test_journal.read_text(encoding="utf-8"), "Audit not appended to journal!"
    print("✅ Journal uploaded and post-market audit appended successfully")

    # Test 5: Verify Sync State for Dashboard
    print("\n--- Test 5: Verify Sync State for Dashboard ---")
    status = get_sync_status()
    print(f"Dashboard Sync Status: {json.dumps(status, indent=2)}")
    assert status.get("notebook_id") == target_id
    assert status.get("premarket_rules_synced_at") is not None
    assert status.get("last_audit_synced_at") is not None
    assert status.get("validation_count") >= 2
    print("✅ Dashboard sync state verified")

    print("\n" + "=" * 70)
    print("🎉 ALL 5 NOTEBOOKLM INTEGRATION TESTS PASSED PERFECTLY!")
    print("=" * 70)

if __name__ == "__main__":
    run_tests()
