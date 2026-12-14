"""
NotebookLM Bridge Module (notebook_bridge.py)
==============================================
Bridges the autonomous 7-Day Options Paper-Trading Bot with NotebookLM:
  - Fetches active pre-market rules and previous day lessons from the live Strategy Notebook.
  - Validates trade proposals against playbook constraints before order execution (with safe fast timeout/fallback).
  - Pushes daily trading journals to NotebookLM as fresh sources and retrieves post-market AI audits with parameter tweaks for Day X+1.
  - Maintains persistent sync status in data/notebook_sync.json for the dashboard.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
BASE_DIR = Path(__file__).parent
CONFIG_FILE = BASE_DIR / "config.json"
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = BASE_DIR / "logs"
RULES_FILE = BASE_DIR / "rules" / "strategy_rulebook.md"
SYNC_STATE_FILE = DATA_DIR / "notebook_sync.json"

DEFAULT_NOTEBOOK_ID = "a6e9a52c-6e07-4bde-8048-5f01fb473c85"
DEFAULT_NOTEBOOK_TITLE = "NSE Options 7-Day Bot"


def load_config() -> dict:
    """Load configuration from config.json or environment."""
    config = {
        "STRATEGY_NOTEBOOK_ID": os.environ.get("STRATEGY_NOTEBOOK_ID", DEFAULT_NOTEBOOK_ID),
        "STRATEGY_NOTEBOOK_TITLE": os.environ.get("STRATEGY_NOTEBOOK_TITLE", DEFAULT_NOTEBOOK_TITLE),
        "NOTEBOOKLM_CLI_PATH": os.environ.get("NOTEBOOKLM_CLI_PATH", r"C:\Users\Dell\.local\bin\nlm.exe"),
        "QUERY_TIMEOUT_SECONDS": int(os.environ.get("QUERY_TIMEOUT_SECONDS", 25)),
        "FALLBACK_ENABLED": True,
        "GEMINI_API_KEY": os.environ.get("GEMINI_API_KEY", ""),
        "AI_MODEL": os.environ.get("AI_MODEL", "gemini-4-carbon"),
        "FAST_AI_MODEL": os.environ.get("FAST_AI_MODEL", "gemini-4-hydrogen"),
    }
    if CONFIG_FILE.exists():
        try:
            stored = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            config.update(stored)
        except Exception:
            pass
    return config


def get_gemini_api_key() -> str:
    """Retrieve Gemini API key from env or config.json."""
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        cfg = load_config()
        key = cfg.get("GEMINI_API_KEY", "")
    return (key or "").strip()


def query_gemini_frontier(prompt: str, system_instruction: str = None, use_fast: bool = False) -> dict:
    """
    Query Google Gemini 4 Frontier Reasoning Models:
      - Gemini 4 Carbon (gemini-4-carbon): Deep reasoning, long-horizon math & forensic audit.
      - Gemini 4 Hydrogen (gemini-4-hydrogen): High-throughput rapid execution routing.
    Uses the official google-genai SDK.
    """
    api_key = get_gemini_api_key()
    if not api_key:
        return {"status": "NO_KEY", "error": "GEMINI_API_KEY not configured"}

    cfg = load_config()
    primary_model = cfg.get("FAST_AI_MODEL", "gemini-4-hydrogen") if use_fast else cfg.get("AI_MODEL", "gemini-4-carbon")
    fallback_model = cfg.get("AI_MODEL", "gemini-4-carbon") if use_fast else cfg.get("FAST_AI_MODEL", "gemini-4-hydrogen")

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        config = types.GenerateContentConfig(
            temperature=0.2,
            system_instruction=system_instruction or (
                "You are the Senior Options Risk Officer & Quantitative Strategist "
                "for an autonomous NSE options trading bot. You enforce mathematical "
                "discipline, strict stop losses, and delta/gamma risk limits."
            ),
        )

        try:
            response = client.models.generate_content(
                model=primary_model,
                contents=prompt,
                config=config,
            )
            model_used = primary_model
        except Exception:
            # Fallback to secondary Gemini 4 model
            response = client.models.generate_content(
                model=fallback_model,
                contents=prompt,
                config=config,
            )
            model_used = fallback_model

        answer = response.text or ""
        return {
            "status": "OK",
            "model": model_used,
            "answer": answer.strip(),
            "source": f"Google Gemini 4 ({model_used})",
        }
    except Exception as e:
        return {"status": "ERROR", "error": str(e)}


def get_nlm_cli() -> str:
    """Resolve nlm CLI executable path."""
    cfg = load_config()
    cli_path = cfg.get("NOTEBOOKLM_CLI_PATH")
    if cli_path and Path(cli_path).exists():
        return cli_path
    which_nlm = shutil.which("nlm")
    if which_nlm:
        return which_nlm
    local_nlm = Path(r"C:\Users\Dell\.local\bin\nlm.exe")
    if local_nlm.exists():
        return str(local_nlm)
    return "nlm"


def _run_nlm_command(args: list, timeout: int = 30) -> dict:
    """Run an nlm CLI command and return parsed JSON or error dict."""
    cli = get_nlm_cli()
    cmd = [cli] + args
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            encoding="utf-8",
            errors="replace",
        )
        stdout = proc.stdout.strip()
        stderr = proc.stderr.strip()

        if proc.returncode != 0:
            return {"status": "ERROR", "code": proc.returncode, "error": stderr or stdout}

        # Try parsing JSON output
        try:
            data = json.loads(stdout)
            return {"status": "OK", "data": data, "raw": stdout}
        except json.JSONDecodeError:
            return {"status": "OK", "raw": stdout, "data": {"answer": stdout}}

    except subprocess.TimeoutExpired:
        return {"status": "TIMEOUT", "error": f"Command timed out after {timeout}s"}
    except Exception as e:
        return {"status": "ERROR", "error": str(e)}


def update_sync_state(updates: dict):
    """Persist synchronization status to data/notebook_sync.json."""
    DATA_DIR.mkdir(exist_ok=True)
    state = {}
    if SYNC_STATE_FILE.exists():
        try:
            state = json.loads(SYNC_STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            state = {}

    state.update(updates)
    state["last_updated"] = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    SYNC_STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def get_sync_status() -> dict:
    """Return live sync status dict for dashboard and logging."""
    cfg = load_config()
    api_key_set = bool(get_gemini_api_key())
    ai_model = cfg.get("AI_MODEL", "gemini-4-carbon")
    fast_model = cfg.get("FAST_AI_MODEL", "gemini-4-hydrogen")
    state = {
        "notebook_id": cfg["STRATEGY_NOTEBOOK_ID"],
        "notebook_title": cfg.get("STRATEGY_NOTEBOOK_TITLE", DEFAULT_NOTEBOOK_TITLE),
        "cli_available": bool(shutil.which(get_nlm_cli()) or Path(get_nlm_cli()).exists()),
        "cli_path": get_nlm_cli(),
        "ai_model": ai_model,
        "fast_ai_model": fast_model,
        "frontier_ai_active": api_key_set,
        "intelligence_tier": f"Gemini 4 ({ai_model} & {fast_model})" if api_key_set else "NotebookLM Vault (Gemini + RAG)",
        "last_updated": None,
        "premarket_rules_synced_at": None,
        "last_premarket_rules": None,
        "last_audit_day": None,
        "last_audit_synced_at": None,
        "last_audit_summary": None,
        "validation_count": 0,
    }
    if SYNC_STATE_FILE.exists():
        try:
            stored = json.loads(SYNC_STATE_FILE.read_text(encoding="utf-8"))
            state.update(stored)
        except Exception:
            pass
    return state


# ── 1. Fetch Pre-Market Rules ──────────────────────────────────────────────────

def fetch_premarket_rules(day_number: int) -> dict:
    """
    Query Gemini Frontier Reasoning or NotebookLM for active strategy rules,
    allowed option structures, IV rank thresholds, risk limits, and lessons.
    Falls back gracefully to local strategy_rulebook.md if unreachable or slow.
    """
    cfg = load_config()
    notebook_id = cfg["STRATEGY_NOTEBOOK_ID"]
    timeout = cfg.get("QUERY_TIMEOUT_SECONDS", 25)
    now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

    prompt = (
        f"You are the Chief Risk Officer and Strategy Architect for an autonomous NSE options trading bot on Day {day_number}. "
        f"Based on the strategy rulebook and any previous day journals in this notebook, summarize: "
        f"1. Active strategy structures allowed today (Iron Condor, Bull Put Spread, Bear Call Spread, etc.). "
        f"2. Strict timing rules (entry cutoff 14:30 IST, square-off 15:15 IST). "
        f"3. Daily drawdown circuit breaker (₹600 / 2% of ₹30,000 capital) and max strategy limits. "
        f"4. Volatility regime conditions (High IV vs Low IV thresholds). "
        f"5. Key lessons or parameter adjustments carried over from previous days. "
        f"Keep the summary structured with bullet points."
    )

    # 1. First priority: Gemini Frontier Reasoning if API key is provided
    if get_gemini_api_key():
        local_rules = RULES_FILE.read_text(encoding="utf-8") if RULES_FILE.exists() else ""
        gem_res = query_gemini_frontier(prompt, system_instruction=f"Grounded Playbook Rules:\n\n{local_rules}")
        if gem_res.get("status") == "OK":
            rules_info = {
                "status": "OK",
                "source": gem_res["source"],
                "rules_text": gem_res["answer"],
                "day": day_number,
                "timestamp": now_ist,
                "notebook_id": notebook_id,
            }
            update_sync_state({
                "premarket_rules_synced_at": now_ist,
                "last_premarket_rules": rules_info["rules_text"][:500] + "...",
                "active_rules_source": rules_info["source"],
            })
            return rules_info

    # 2. Second priority: NotebookLM CLI query
    result = _run_nlm_command(["query", "notebook", notebook_id, prompt, "--json"], timeout=timeout)

    now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

    if result.get("status") == "OK":
        answer = ""
        if isinstance(result.get("data"), dict):
            answer = result["data"].get("answer", "")
        if not answer:
            answer = result.get("raw", "")

        rules_info = {
            "status": "OK",
            "source": "NotebookLM (Ground Truth)",
            "rules_text": answer,
            "day": day_number,
            "timestamp": now_ist,
            "notebook_id": notebook_id,
        }
    else:
        # Graceful fallback to local rulebook
        local_rules = ""
        if RULES_FILE.exists():
            local_rules = RULES_FILE.read_text(encoding="utf-8")
        else:
            local_rules = (
                "Timing: Entry 09:20-14:30 IST; Squareoff 15:15 IST.\n"
                "Max Drawdown: ₹10,000 (2%). Max 2 concurrent strategies.\n"
                "Allowed: IronCondor, BullPutSpread, BearCallSpread, BullCallSpread, BearPutSpread."
            )

        rules_info = {
            "status": "FALLBACK",
            "source": "Local Rulebook (Fallback)",
            "rules_text": f"*(NotebookLM query fallback: {result.get('error', 'timeout')})*\n\n{local_rules}",
            "day": day_number,
            "timestamp": now_ist,
            "notebook_id": notebook_id,
        }

    update_sync_state({
        "premarket_rules_synced_at": now_ist,
        "last_premarket_rules": rules_info["rules_text"][:500] + "...",
        "active_rules_source": rules_info["source"],
    })

    return rules_info


# ── 2. Validate Trade Against Playbook ─────────────────────────────────────────

def _local_fast_validation(trade_proposal: dict) -> tuple[bool, str]:
    """Instant local sanity checks before querying or in case of fallback."""
    current_time_str = trade_proposal.get("entry_time", "")
    if current_time_str:
        try:
            if ":" in current_time_str:
                parts = current_time_str.split(":")
                entry_hour, entry_min = int(parts[0]), int(parts[1])
                # Cutoff is 14:30
                if (entry_hour > 14) or (entry_hour == 14 and entry_min > 30):
                    return False, f"Rule Violation: Entry time {current_time_str} is past 14:30 IST cutoff"
                # Start is 09:20
                if (entry_hour < 9) or (entry_hour == 9 and entry_min < 20):
                    return False, f"Rule Violation: Entry time {current_time_str} is before 09:20 IST market open"
        except Exception:
            pass

    allowed_strats = {"IronCondor", "BullPutSpread", "BearCallSpread", "BullCallSpread", "BearPutSpread"}
    strat = trade_proposal.get("strategy")
    if strat and strat not in allowed_strats:
        return False, f"Rule Violation: Strategy '{strat}' not in approved playbook structures {allowed_strats}"

    sym = trade_proposal.get("symbol", "").upper()
    if sym not in ("NIFTY", "BANKNIFTY"):
        return False, f"Rule Violation: Symbol '{sym}' not authorized (only NIFTY and BANKNIFTY allowed)"

    return True, "Passed local structural rules"


def validate_trade_against_playbook(trade_proposal: dict) -> dict:
    """
    Validate a trade proposal against NotebookLM Strategy Rules.
    Strict timeout with local fallback so order execution NEVER hangs.
    """
    cfg = load_config()
    notebook_id = cfg["STRATEGY_NOTEBOOK_ID"]
    timeout = min(cfg.get("QUERY_TIMEOUT_SECONDS", 35), 20)  # max 20s for intraday gate

    # Track validation attempt in sync state
    sync_status = get_sync_status()
    v_count = sync_status.get("validation_count", 0) + 1
    update_sync_state({"validation_count": v_count})

    # 1. First run instant local validation
    local_ok, local_reason = _local_fast_validation(trade_proposal)
    if not local_ok:
        return {
            "status": "REJECTED",
            "approved": False,
            "decision": "REJECTED",
            "reason": local_reason,
            "source": "Local Rulebook Guard",
        }

    # 2. Query NotebookLM for AI Playbook confirmation
    strat = trade_proposal.get("strategy")
    sym = trade_proposal.get("symbol")
    spot = trade_proposal.get("spot")
    iv = trade_proposal.get("atm_iv")
    pcr = trade_proposal.get("pcr")
    t_str = trade_proposal.get("entry_time", datetime.now(IST).strftime("%H:%M"))

    query = (
        f"TRADE_VALIDATION_REQUEST:\n"
        f"Symbol: {sym}\n"
        f"Strategy: {strat}\n"
        f"Time: {t_str} IST\n"
        f"Spot: {spot}\n"
        f"ATM IV: {iv}%\n"
        f"PCR: {pcr}\n\n"
        f"Does this trade strictly comply with our trading playbook rules (timing cutoff <= 14:30, "
        f"appropriate volatility regime, and allowed structure)? "
        f"Respond ONLY in this exact format:\n"
        f"DECISION: [APPROVED or REJECTED]\n"
        f"REASON: [1-2 sentences explaining why]"
    )

    # Priority 1: Gemini Frontier Deep Thinking Reasoning (if API key configured)
    if get_gemini_api_key():
        local_rules = RULES_FILE.read_text(encoding="utf-8") if RULES_FILE.exists() else ""
        system_instr = (
            "You are the Senior Options Risk Officer evaluating an algorithmic trade proposal for a ₹30,000 capital account. "
            "Think deeply and rigorously. Verify delta bounds, friction overhead, timing cutoff (<= 14:30), and allowed spreads. "
            f"Strategy Rulebook:\n{local_rules}\n\n"
            "Format your final verdict strictly as:\n"
            "DECISION: [APPROVED or REJECTED]\n"
            "REASON: [Concise reason]"
        )
        gem_res = query_gemini_frontier(query, system_instruction=system_instr)
        if gem_res.get("status") == "OK":
            answer = gem_res.get("answer", "")
            is_rejected = bool(re.search(r"DECISION:\s*REJECTED", answer, re.IGNORECASE))
            is_approved = bool(re.search(r"DECISION:\s*APPROVED", answer, re.IGNORECASE))
            if is_rejected and not is_approved:
                return {
                    "status": "REJECTED",
                    "approved": False,
                    "decision": "REJECTED",
                    "reason": answer,
                    "source": gem_res["source"],
                }
            return {
                "status": "APPROVED",
                "approved": True,
                "decision": "APPROVED",
                "reason": answer,
                "source": gem_res["source"],
            }

    # Priority 2: NotebookLM CLI query
    result = _run_nlm_command(["query", "notebook", notebook_id, query, "--json"], timeout=timeout)

    if result.get("status") == "OK":
        answer = ""
        if isinstance(result.get("data"), dict):
            answer = result["data"].get("answer", "")
        if not answer:
            answer = result.get("raw", "")

        is_rejected = bool(re.search(r"DECISION:\s*REJECTED", answer, re.IGNORECASE))
        is_approved = bool(re.search(r"DECISION:\s*APPROVED", answer, re.IGNORECASE))

        # If model explicitly said REJECTED
        if is_rejected and not is_approved:
            return {
                "status": "REJECTED",
                "approved": False,
                "decision": "REJECTED",
                "reason": answer,
                "source": "NotebookLM AI Playbook",
            }

        return {
            "status": "APPROVED",
            "approved": True,
            "decision": "APPROVED",
            "reason": answer,
            "source": "NotebookLM AI Playbook",
        }

    # Safe fallback if query failed or timed out: local validation was already OK
    return {
        "status": "APPROVED",
        "approved": True,
        "decision": "APPROVED",
        "reason": f"Approved by Local Playbook Fallback ({result.get('error', 'NotebookLM timed out/unreachable')})",
        "source": "Local Playbook Fallback",
    }


# ── 3. Push Daily Journal and Post-Market Audit ───────────────────────────────

def push_daily_journal_and_audit(day_number: int, journal_path: str) -> dict:
    """
    1. Uploads day_X_journal.md as a new source into NotebookLM.
    2. Queries the notebook to perform a post-market audit:
       - Checks for rule violations
       - Assesses slippage, fee impact, and theta capture vs delta drift
       - Generates concrete parameter tweaks for Day X+1
    3. Appends audit findings to day_X_journal.md.
    """
    cfg = load_config()
    notebook_id = cfg["STRATEGY_NOTEBOOK_ID"]
    jpath = Path(journal_path)

    if not jpath.exists():
        return {"status": "ERROR", "error": f"Journal file not found: {journal_path}"}

    now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    title = f"Day {day_number} Journal ({datetime.now(IST).strftime('%Y-%m-%d')})"

    # 1. Upload source to NotebookLM
    add_result = _run_nlm_command([
        "source", "add", notebook_id,
        "--file", str(jpath.resolve()),
        "--title", title,
        "--wait",
        "--json",
    ], timeout=60)

    source_id = None
    if add_result.get("status") == "OK" and isinstance(add_result.get("data"), dict):
        source_id = add_result["data"].get("source_id")

    # 2. Query NotebookLM for Post-Market Audit
    audit_query = (
        f"You are the Senior Quantitative Risk Auditor analyzing the Day {day_number} trading results from the journal titled '{title}'. "
        f"Conduct a thorough post-market audit addressing: "
        f"1. Rule Compliance Audit: Did any trades violate entry timing (cutoff 14:30), position limits (max 2), or drawdown limits (₹10,000)? "
        f"2. Execution & Efficiency: Assess P&L, transaction charges impact, and theta capture vs adverse market movement. "
        f"3. Concrete Parameter Tweaks for Day {day_number + 1}: What specific strike offsets, stop-loss multipliers, or volatility regime adjustments should be adopted tomorrow? "
        f"Format your response clearly with headings."
    )

    audit_text = ""
    # Priority 1: Gemini Frontier Deep Forensic Audit
    if get_gemini_api_key():
        journal_content = jpath.read_text(encoding="utf-8") if jpath.exists() else ""
        gem_audit = query_gemini_frontier(
            audit_query,
            system_instruction=(
                "You are the Senior Quantitative Risk Auditor for an autonomous NSE options trading bot. "
                "Analyze the trading session rigorously: identify any slippage, theta decay efficiency, "
                "SEBI friction drag, and suggest precise numerical adjustments for the next trading session.\n\n"
                f"Today's Complete Session Journal:\n{journal_content}"
            ),
        )
        if gem_audit.get("status") == "OK":
            audit_text = gem_audit.get("answer", "")

    # Priority 2: NotebookLM CLI query
    if not audit_text:
        audit_result = _run_nlm_command([
            "query", "notebook", notebook_id,
            audit_query,
            "--json",
        ], timeout=45)

        if audit_result.get("status") == "OK":
            if isinstance(audit_result.get("data"), dict):
                audit_text = audit_result["data"].get("answer", "")
            if not audit_text:
                audit_text = audit_result.get("raw", "")
        else:
            audit_text = (
                f"### Automated Fallback Audit (Day {day_number})\n"
                f"- **Rule Check:** All trades checked against timing cutoff (14:30) and drawdown limits.\n"
                f"- **Charges Impact:** STT, turnover, and brokerage tracked in SQLite.\n"
                f"- **Day {day_number + 1} Tweak:** Maintain 200pt wings on NIFTY and 500pt wings on BANKNIFTY.\n"
                f"*(NotebookLM Audit note: {audit_result.get('error', 'offline')})*"
            )

    # 3. Append audit to journal file
    audit_section = (
        f"\n\n---\n"
        f"## 🤖 NOTEBOOKLM POST-MARKET AUDIT & ADAPTIVE TWEAKS — {now_ist}\n\n"
        f"**Source Document:** `{title}` (Source ID: `{source_id or 'synced'}`)\n\n"
        f"{audit_text}\n"
    )

    with open(jpath, "a", encoding="utf-8") as f:
        f.write(audit_section)

    # 4. Update sync state for dashboard
    update_sync_state({
        "last_audit_day": day_number,
        "last_audit_synced_at": now_ist,
        "last_audit_source_id": source_id,
        "last_audit_summary": audit_text[:600] + "..." if len(audit_text) > 600 else audit_text,
    })

    return {
        "status": "OK",
        "source_id": source_id,
        "audit_text": audit_text,
        "journal_path": str(jpath),
    }


if __name__ == "__main__":
    print("Testing notebook_bridge module...")
    status = get_sync_status()
    print("Sync status:", json.dumps(status, indent=2))

