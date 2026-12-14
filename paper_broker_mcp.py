"""
Paper Broker MCP Server
=======================
FastMCP-based virtual broker for NSE Index Options paper trading.
Capital: ₹5,00,000 | DB: paper_trading.db

Run with:  python paper_broker_mcp.py
"""

import sqlite3
import json
import math
import datetime
import os
from pathlib import Path
from typing import Optional
try:
    from fastmcp import FastMCP
except ImportError:
    class FastMCP:  # fallback when fastmcp is not installed (direct Python import mode)
        def __init__(self, name: str = "", instructions: str = ""):
            self.name = name
            self.instructions = instructions
        def tool(self):
            def decorator(fn):
                return fn
            return decorator
        def run(self):
            raise RuntimeError("fastmcp is not installed; install it with `pip install fastmcp` to run as MCP server.")

# ── Constants ────────────────────────────────────────────────────────────────
DB_PATH = Path(__file__).parent / "paper_trading.db"
INITIAL_CAPITAL = 100_000.0            # Default ₹1,00,000 (configurable via trading_config.json)
DAILY_MAX_DRAWDOWN = 2_000.0           # Default 2% of capital (configurable)
ORDER_BROKERAGE = 20.0                 # flat ₹20 per order
SLIPPAGE_PCT = 0.0005                  # 0.05 %
STT_BUY_OPT = 0.0                      # 0.0% on buy side
STT_SELL_OPT = 0.0010                  # 0.10% on sell side (revised Oct 1, 2024)
EXCHANGE_TXN = 0.0003503               # 0.03503% uniform "True to Label" rate
SEBI_CHARGE = 0.000001                 # ₹10 per crore (0.0001%)
STAMP_DUTY = 0.00003                   # 0.003% (buy side only)
GST_RATE = 0.18                        # 18% on (Brokerage + Exchange + SEBI)

LOT_SIZES = {"NIFTY": 75, "BANKNIFTY": 30, "FINNIFTY": 40}

# ── MCP server ────────────────────────────────────────────────────────────────
mcp = FastMCP(
    name="PaperBroker",
    instructions="Virtual NSE options paper broker with ₹5L capital",
)

# ── DB helpers ────────────────────────────────────────────────────────────────

def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def _init_db(initial_capital: float = None):
    if initial_capital is None:
        try:
            from config_manager import get_trading_config
            initial_capital = get_trading_config().get("virtual_capital", 100000.0)
        except Exception:
            initial_capital = 100000.0

    with _get_conn() as conn:
        conn.executescript(f"""
        CREATE TABLE IF NOT EXISTS account (
            id          INTEGER PRIMARY KEY CHECK(id = 1),
            cash        REAL    NOT NULL DEFAULT {initial_capital},
            margin_used REAL    NOT NULL DEFAULT 0.0,
            realized_pnl REAL   NOT NULL DEFAULT 0.0,
            day_start_equity REAL NOT NULL DEFAULT {initial_capital},
            trading_halted INTEGER NOT NULL DEFAULT 0,
            created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
        );

        INSERT OR IGNORE INTO account(id, cash, margin_used, realized_pnl, day_start_equity, trading_halted)
        VALUES (1, {initial_capital}, 0.0, 0.0, {initial_capital}, 0);

        CREATE TABLE IF NOT EXISTS positions (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol          TEXT    NOT NULL,
            expiry          TEXT    NOT NULL,
            strike          REAL    NOT NULL,
            option_type     TEXT    NOT NULL CHECK(option_type IN ('CE','PE')),
            side            TEXT    NOT NULL CHECK(side IN ('BUY','SELL')),
            lots            INTEGER NOT NULL,
            qty             INTEGER NOT NULL,
            entry_price     REAL    NOT NULL,
            current_ltp     REAL    NOT NULL DEFAULT 0.0,
            stop_loss       REAL,
            target          REAL,
            status          TEXT    NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN','CLOSED')),
            entry_time      TEXT    NOT NULL DEFAULT (datetime('now')),
            exit_time       TEXT,
            exit_price      REAL,
            realized_pnl    REAL    DEFAULT 0.0,
            reason          TEXT,
            strategy_tag    TEXT
        );

        CREATE TABLE IF NOT EXISTS trades (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            position_id INTEGER,
            action      TEXT    NOT NULL,
            price       REAL    NOT NULL,
            qty         INTEGER NOT NULL,
            charges     REAL    NOT NULL DEFAULT 0.0,
            timestamp   TEXT    NOT NULL DEFAULT (datetime('now')),
            notes       TEXT
        );

        CREATE TABLE IF NOT EXISTS daily_reports (
            day_number  INTEGER PRIMARY KEY,
            report_json TEXT,
            created_at  TEXT DEFAULT (datetime('now'))
        );
        """)


def _compute_charges(premium: float, qty: int, side: str) -> float:
    """Realistic transaction cost (Oct 2024 revised): brokerage + STT + exchange + SEBI + stamp + GST + slippage."""
    notional = premium * qty
    brokerage = ORDER_BROKERAGE
    stt = notional * (STT_BUY_OPT if side == "BUY" else STT_SELL_OPT)
    exchange = notional * EXCHANGE_TXN
    sebi = notional * SEBI_CHARGE
    stamp = notional * STAMP_DUTY if side == "BUY" else 0.0
    gst = (brokerage + exchange + sebi) * GST_RATE
    slippage = notional * SLIPPAGE_PCT
    return round(brokerage + stt + exchange + sebi + stamp + gst + slippage, 2)


def _span_margin(symbol: str, strike: float, premium: float, lots: int, option_type: str, strategy_tag: Optional[str] = None) -> float:
    """Margin for short options:
    - Debit spreads (BullCallSpread, BearPutSpread): short OTM leg is covered by the long ATM leg
      (max loss is already paid as net debit), so no extra SPAN margin is locked.
    - Credit spreads (BullPutSpread, BearCallSpread, IronCondor): defined-risk margin = spread_width * qty.
    - Naked short: 10% SPAN + 3% Exposure of notional underlying value.
    """
    lot_size = LOT_SIZES.get(symbol.upper(), 50)
    qty = lots * lot_size
    if strategy_tag in ("BullCallSpread", "BearPutSpread"):
        return 0.0
    if strategy_tag in ("BullPutSpread", "BearCallSpread", "IronCondor"):
        spread_width = 500.0 if symbol.upper() == "BANKNIFTY" else 200.0
        return round(spread_width * qty, 2)
    span = strike * qty * 0.10          # 10% of notional
    exposure = strike * qty * 0.03      # 3% exposure
    return round(span + exposure, 2)


# ── MCP Tools ─────────────────────────────────────────────────────────────────

@mcp.tool()
def get_portfolio_state() -> dict:
    """
    Returns the full portfolio state: cash, margin used, active positions
    with live LTP / unrealized MTM, and total realized P&L.
    """
    with _get_conn() as conn:
        acct = dict(conn.execute("SELECT * FROM account WHERE id=1").fetchone())
        rows = conn.execute(
            "SELECT * FROM positions WHERE status='OPEN' ORDER BY entry_time"
        ).fetchall()

    positions = []
    total_unrealized = 0.0
    market_value = 0.0
    for r in rows:
        lot_size = LOT_SIZES.get(r["symbol"].upper(), 50)
        sign = 1 if r["side"] == "BUY" else -1
        unrealized = sign * (r["current_ltp"] - r["entry_price"]) * r["qty"]
        total_unrealized += unrealized
        market_value += sign * r["current_ltp"] * r["qty"]
        positions.append({
            "id": r["id"],
            "symbol": r["symbol"],
            "expiry": r["expiry"],
            "strike": r["strike"],
            "option_type": r["option_type"],
            "side": r["side"],
            "lots": r["lots"],
            "qty": r["qty"],
            "entry_price": r["entry_price"],
            "current_ltp": r["current_ltp"],
            "unrealized_pnl": round(unrealized, 2),
            "stop_loss": r["stop_loss"],
            "target": r["target"],
            "strategy_tag": r["strategy_tag"],
        })

    equity = acct["cash"] + market_value
    available_capital = max(0.0, acct["cash"] - acct["margin_used"])
    return {
        "cash": round(acct["cash"], 2),
        "margin_used": round(acct["margin_used"], 2),
        "available_capital": round(available_capital, 2),
        "trading_halted": bool(acct.get("trading_halted", 0)),
        "realized_pnl": round(acct["realized_pnl"], 2),
        "unrealized_pnl": round(total_unrealized, 2),
        "total_equity": round(equity, 2),
        "day_start_equity": round(acct["day_start_equity"], 2),
        "day_pnl": round(equity - acct["day_start_equity"], 2),
        "positions": positions,
    }


@mcp.tool()
def place_option_order(
    symbol: str,
    expiry: str,
    strike: float,
    option_type: str,
    side: str,
    lots: int,
    order_type: str = "MARKET",
    stop_loss: Optional[float] = None,
    target: Optional[float] = None,
    strategy_tag: Optional[str] = None,
    premium_override: Optional[float] = None,
) -> dict:
    """
    Place a paper option order.

    Args:
        symbol: NIFTY | BANKNIFTY | FINNIFTY
        expiry: 'YYYY-MM-DD'
        strike: Strike price (e.g. 24500.0)
        option_type: CE | PE
        side: BUY | SELL
        lots: Number of lots
        order_type: MARKET (default) | LIMIT
        stop_loss: Optional SL premium level
        target: Optional target premium level
        strategy_tag: Label for the strategy (e.g. 'BullPutSpread')
        premium_override: If provided, use this as the execution premium
    """
    symbol = symbol.upper()
    option_type = option_type.upper()
    side = side.upper()

    lot_size = LOT_SIZES.get(symbol, 50)
    qty = lots * lot_size

    # Validation
    if option_type not in ("CE", "PE"):
        return {"status": "ERROR", "message": "option_type must be CE or PE"}
    if side not in ("BUY", "SELL"):
        return {"status": "ERROR", "message": "side must be BUY or SELL"}
    if lots < 1:
        return {"status": "ERROR", "message": "lots must be >= 1"}

    # Use override premium or simulate ATM price (placeholder — real data via NSE tool)
    if premium_override is not None:
        exec_price = round(premium_override * (1 + SLIPPAGE_PCT if side == "BUY" else 1 - SLIPPAGE_PCT), 2)
    else:
        return {"status": "ERROR", "message": "premium_override required (fetch live premium from NSE option chain tool first)"}

    charges = _compute_charges(exec_price, qty, side)

    with _get_conn() as conn:
        acct = dict(conn.execute("SELECT * FROM account WHERE id=1").fetchone())

        if acct.get("trading_halted", 0):
            return {"status": "ERROR", "message": "Trading is HALTED due to daily max drawdown breach"}

        available_capital = max(0.0, acct["cash"] - acct["margin_used"])

        if side == "BUY":
            cost = exec_price * qty + charges
            if cost > available_capital:
                return {"status": "ERROR", "message": f"Insufficient available capital. Need ₹{cost:.0f}, have ₹{available_capital:.0f}"}
            new_cash = acct["cash"] - cost
            new_margin = acct["margin_used"]
        else:
            margin_req = _span_margin(symbol, strike, exec_price, lots, option_type, strategy_tag)
            if margin_req > available_capital:
                return {"status": "ERROR", "message": f"Insufficient available margin. Need ₹{margin_req:.0f}, have ₹{available_capital:.0f}"}
            new_cash = acct["cash"] - charges + exec_price * qty  # collect premium
            new_margin = acct["margin_used"] + margin_req

        # Insert position
        cur = conn.execute(
            """INSERT INTO positions
               (symbol, expiry, strike, option_type, side, lots, qty,
                entry_price, current_ltp, stop_loss, target, strategy_tag)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (symbol, expiry, strike, option_type, side, lots, qty,
             exec_price, exec_price, stop_loss, target, strategy_tag),
        )
        pos_id = cur.lastrowid

        # Log trade
        conn.execute(
            "INSERT INTO trades (position_id, action, price, qty, charges, notes) VALUES (?,?,?,?,?,?)",
            (pos_id, f"OPEN_{side}", exec_price, qty, charges, f"order_type={order_type}"),
        )

        # Update account
        conn.execute(
            "UPDATE account SET cash=?, margin_used=? WHERE id=1",
            (new_cash, new_margin),
        )

    return {
        "status": "OK",
        "position_id": pos_id,
        "symbol": symbol,
        "expiry": expiry,
        "strike": strike,
        "option_type": option_type,
        "side": side,
        "lots": lots,
        "qty": qty,
        "exec_price": exec_price,
        "charges": charges,
        "message": f"Order placed: {side} {lots}L {symbol} {expiry} {strike}{option_type} @ ₹{exec_price}",
    }


@mcp.tool()
def close_position(position_id: int, reason: str = "MANUAL", current_premium: Optional[float] = None) -> dict:
    """
    Close an open position at current market price.

    Args:
        position_id: ID from positions table
        reason: MANUAL | SL_HIT | TARGET_HIT | EOD_SQUAREOFF | RISK_LIMIT
        current_premium: Current market premium (required)
    """
    if current_premium is None:
        return {"status": "ERROR", "message": "current_premium is required"}

    with _get_conn() as conn:
        pos = conn.execute("SELECT * FROM positions WHERE id=? AND status='OPEN'", (position_id,)).fetchone()
        if not pos:
            return {"status": "ERROR", "message": f"No open position with id={position_id}"}

        pos = dict(pos)
        lot_size = LOT_SIZES.get(pos["symbol"].upper(), 50)
        qty = pos["qty"]
        close_side = "SELL" if pos["side"] == "BUY" else "BUY"

        # Slippage on close
        exec_price = round(
            current_premium * (1 - SLIPPAGE_PCT if close_side == "SELL" else 1 + SLIPPAGE_PCT), 2
        )
        charges = _compute_charges(exec_price, qty, close_side)

        # P&L
        if pos["side"] == "BUY":
            pnl = (exec_price - pos["entry_price"]) * qty - charges
        else:
            # Sold option: profit = entry_price - exit_price (buy back cheaper)
            margin_returned = _span_margin(pos["symbol"], pos["strike"], pos["entry_price"], pos["lots"], pos["option_type"])
            pnl = (pos["entry_price"] - exec_price) * qty - charges

        acct = dict(conn.execute("SELECT * FROM account WHERE id=1").fetchone())

        if pos["side"] == "SELL":
            # Return margin, deduct buy-back cost
            margin_freed = _span_margin(
                pos["symbol"], pos["strike"], pos["entry_price"], pos["lots"], pos["option_type"], pos.get("strategy_tag")
            )
            new_cash = acct["cash"] - exec_price * qty - charges
            new_margin = max(0.0, acct["margin_used"] - margin_freed)
        else:
            new_cash = acct["cash"] + exec_price * qty - charges
            new_margin = acct["margin_used"]

        new_realized = acct["realized_pnl"] + pnl

        conn.execute(
            """UPDATE positions SET status='CLOSED', exit_time=datetime('now'),
               exit_price=?, realized_pnl=?, reason=? WHERE id=?""",
            (exec_price, round(pnl, 2), reason, position_id),
        )
        conn.execute(
            "INSERT INTO trades (position_id, action, price, qty, charges, notes) VALUES (?,?,?,?,?,?)",
            (position_id, f"CLOSE_{close_side}", exec_price, qty, charges, reason),
        )
        conn.execute(
            "UPDATE account SET cash=?, margin_used=?, realized_pnl=? WHERE id=1",
            (new_cash, new_margin, new_realized),
        )

    return {
        "status": "OK",
        "position_id": position_id,
        "exit_price": exec_price,
        "realized_pnl": round(pnl, 2),
        "charges": charges,
        "reason": reason,
        "message": f"Position {position_id} closed @ ₹{exec_price} | P&L: ₹{pnl:.0f}",
    }


@mcp.tool()
def update_mtm_and_check_risk(position_updates: list[dict]) -> dict:
    """
    Update LTP for open positions, trigger SL/Target exits, enforce daily drawdown.

    Args:
        position_updates: List of {position_id, current_premium}
    """
    triggered = []
    alerts = []

    with _get_conn() as conn:
        for upd in position_updates:
            pid = upd.get("position_id")
            ltp = upd.get("current_premium")
            if pid is None or ltp is None:
                continue
            conn.execute(
                "UPDATE positions SET current_ltp=? WHERE id=? AND status='OPEN'",
                (ltp, pid),
            )
            pos = conn.execute("SELECT * FROM positions WHERE id=?", (pid,)).fetchone()
            if not pos:
                continue
            pos = dict(pos)

            # SL check (for BUY: exit if LTP drops below SL; for SELL: exit if LTP rises above SL)
            sl = pos.get("stop_loss")
            tgt = pos.get("target")

            if pos["side"] == "BUY":
                if sl and ltp <= sl:
                    triggered.append({"position_id": pid, "trigger": "SL_HIT", "price": ltp})
                elif tgt and ltp >= tgt:
                    triggered.append({"position_id": pid, "trigger": "TARGET_HIT", "price": ltp})
            else:  # SELL
                if sl and ltp >= sl:
                    triggered.append({"position_id": pid, "trigger": "SL_HIT", "price": ltp})
                elif tgt and ltp <= tgt:
                    triggered.append({"position_id": pid, "trigger": "TARGET_HIT", "price": ltp})

        acct = dict(conn.execute("SELECT * FROM account WHERE id=1").fetchone())

    # Auto-execute triggered exits
    for t in triggered:
        close_position(t["position_id"], t["trigger"], t["price"])

    # Drawdown check (dynamically read from trading_config.json)
    try:
        from config_manager import get_trading_config
        max_dd = get_trading_config().get("max_daily_drawdown_amount", DAILY_MAX_DRAWDOWN)
    except Exception:
        max_dd = DAILY_MAX_DRAWDOWN

    state = get_portfolio_state()
    day_pnl = state["day_pnl"]
    if day_pnl <= -max_dd:
        with _get_conn() as conn:
            conn.execute("UPDATE account SET trading_halted=1 WHERE id=1")
        # Close all open positions
        for p in state["positions"]:
            close_position(p["id"], "RISK_LIMIT", p["current_ltp"])
        alerts.append(f"🚨 DAILY MAX DRAWDOWN HIT (₹{day_pnl:.0f} <= -₹{max_dd:.0f}). All positions squared off. Trading halted for the day.")

    return {
        "status": "OK",
        "triggered_exits": triggered,
        "alerts": alerts,
        "portfolio": get_portfolio_state(),
    }


@mcp.tool()
def start_new_trading_day() -> dict:
    """Reset day_start_equity to current equity and clear trading_halted for a new trading day."""
    state = get_portfolio_state()
    equity = round(state["total_equity"], 2)
    with _get_conn() as conn:
        conn.execute(
            "UPDATE account SET day_start_equity=?, trading_halted=0 WHERE id=1",
            (equity,),
        )
        conn.commit()
    return {"status": "OK", "day_start_equity": equity, "trading_halted": False}


@mcp.tool()
def reset_account_capital(new_capital: float = None) -> dict:
    """Reset virtual account cash and clear open positions to a new capital baseline."""
    if new_capital is None:
        try:
            from config_manager import get_trading_config
            new_capital = get_trading_config().get("virtual_capital", 100000.0)
        except Exception:
            new_capital = 100000.0

    with _get_conn() as conn:
        conn.execute(
            "UPDATE account SET cash=?, margin_used=0.0, realized_pnl=0.0, day_start_equity=?, trading_halted=0 WHERE id=1",
            (new_capital, new_capital),
        )
        conn.execute("DELETE FROM positions WHERE status='OPEN'")
        conn.commit()
    return {"status": "OK", "message": f"Account reset to ₹{new_capital:,.2f} virtual capital", "capital": new_capital}


@mcp.tool()
def generate_daily_report(day_number: int) -> dict:
    """
    Generate a comprehensive daily trading report with metrics and AI audit.
    """
    with _get_conn() as conn:
        trades = conn.execute(
            "SELECT * FROM trades WHERE date(timestamp) = date('now') ORDER BY timestamp"
        ).fetchall()
        positions = conn.execute(
            "SELECT * FROM positions WHERE date(entry_time) = date('now') ORDER BY entry_time"
        ).fetchall()
        acct = dict(conn.execute("SELECT * FROM account WHERE id=1").fetchone())

    trades = [dict(t) for t in trades]
    positions = [dict(p) for p in positions]

    # Metrics
    closed = [p for p in positions if p["status"] == "CLOSED"]
    winners = [p for p in closed if (p["realized_pnl"] or 0) > 0]
    losers  = [p for p in closed if (p["realized_pnl"] or 0) <= 0]
    total_pnl = sum(p["realized_pnl"] or 0 for p in closed)
    total_charges = sum(t["charges"] for t in trades)
    win_rate = len(winners) / len(closed) * 100 if closed else 0

    # Expectancy
    avg_win  = sum(p["realized_pnl"] for p in winners) / len(winners) if winners else 0
    avg_loss = sum(p["realized_pnl"] for p in losers)  / len(losers)  if losers  else 0
    expectancy = (win_rate/100 * avg_win) + ((1 - win_rate/100) * avg_loss)

    market_value = sum(
        (p["current_ltp"] * p["qty"]) if p["side"] == "BUY" else (-p["current_ltp"] * p["qty"])
        for p in positions if p["status"] == "OPEN"
    )
    equity = acct["cash"] + market_value

    report = {
        "day_number": day_number,
        "date": datetime.date.today().isoformat(),
        "opening_equity": acct["day_start_equity"],
        "closing_equity": round(equity, 2),
        "day_pnl": round(equity - acct["day_start_equity"], 2),
        "realized_pnl": round(total_pnl, 2),
        "total_charges": round(total_charges, 2),
        "total_trades": len(closed),
        "winners": len(winners),
        "losers": len(losers),
        "win_rate_pct": round(win_rate, 1),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "expectancy": round(expectancy, 2),
        "open_positions": len([p for p in positions if p["status"] == "OPEN"]),
    }

    with _get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO daily_reports(day_number, report_json) VALUES (?,?)",
            (day_number, json.dumps(report)),
        )
        # Reset day_start_equity and trading_halted for next day
        conn.execute("UPDATE account SET day_start_equity=?, trading_halted=0 WHERE id=1", (round(equity, 2),))

    return report


@mcp.tool()
def reset_account() -> dict:
    """Reset account to initial ₹5L capital (use only for testing)."""
    with _get_conn() as conn:
        conn.execute(
            "UPDATE account SET cash=500000.0, margin_used=0.0, realized_pnl=0.0, day_start_equity=500000.0, trading_halted=0 WHERE id=1"
        )
        conn.execute("UPDATE positions SET status='CLOSED', reason='RESET' WHERE status='OPEN'")
    return {"status": "OK", "message": "Account reset to ₹5,00,000"}


@mcp.tool()
def get_trade_history(limit: int = 50) -> list:
    """Return recent trade history from the trades log."""
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT t.*, p.symbol, p.strike, p.option_type FROM trades t "
            "LEFT JOIN positions p ON t.position_id = p.id "
            "ORDER BY t.timestamp DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    _init_db()
    print(f"✅ Paper Broker DB initialized at {DB_PATH}")
    print("🚀 Starting Paper Broker MCP Server on stdio transport...")
    mcp.run()

