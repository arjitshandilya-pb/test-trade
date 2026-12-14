"""
Reset Environment to Day 1 with Pristine ₹30,000 Capital (reset_environment.py)
"""
import json
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).parent
DB_PATH = BASE_DIR / "paper_trading.db"
STATE_FILE = BASE_DIR / "7day_state.json"
SYNC_FILE = BASE_DIR / "data" / "notebook_sync.json"
LOGIC_FILE = BASE_DIR / "data" / "decision_logic.jsonl"
FEED_FILE = BASE_DIR / "logs" / "decision_logic_feed.md"

CAPITAL = 30000.0

def reset_all():
    print(f"🔄 Resetting environment for live 7-day run with ₹{CAPITAL:,.2f} capital...")

    # 1. Reset SQLite database
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("DELETE FROM positions;")
    conn.execute("DELETE FROM trades;")
    conn.execute("DELETE FROM daily_reports;")
    conn.execute(
        "UPDATE account SET cash=?, margin_used=0.0, realized_pnl=0.0, day_start_equity=?, trading_halted=0 WHERE id=1;",
        (CAPITAL, CAPITAL)
    )
    conn.commit()
    conn.close()
    print("✅ SQLite database cleared: positions, trades, daily_reports cleared. Account cash reset to ₹30,000.")

    # 2. Reset 7day_state.json
    state = {
        "current_day": 1,
        "completed_days": [],
        "total_days": 7
    }
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    print("✅ 7day_state.json reset: current_day=1, total_days=7, completed_days=[]")

    # 3. Clean decision logs
    LOGIC_FILE.parent.mkdir(parents=True, exist_ok=True)
    LOGIC_FILE.write_text("", encoding="utf-8")
    FEED_FILE.parent.mkdir(parents=True, exist_ok=True)
    FEED_FILE.write_text("# 🧠 Live AI Decision & Logic Feed\n*Awaiting Day 1 trading session...*\n\n", encoding="utf-8")
    print("✅ Decision logic files refreshed.")

    # 4. Clean sync state
    if SYNC_FILE.exists():
        try:
            sync_data = json.loads(SYNC_FILE.read_text(encoding="utf-8"))
            sync_data["validation_count"] = 0
            sync_data["last_audit_day"] = None
            sync_data["last_audit_synced_at"] = None
            sync_data["last_audit_summary"] = None
            SYNC_FILE.write_text(json.dumps(sync_data, indent=2), encoding="utf-8")
            print("✅ Sync state reset.")
        except Exception:
            pass

    print("🎉 Environment is 100% clean, initialized to Day 1 with ₹30,000 capital!")

if __name__ == "__main__":
    reset_all()

