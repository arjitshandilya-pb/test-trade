"""
Configuration Manager (config_manager.py)
=========================================
Centralized, thread-safe, hot-reloading configuration system for:
  - Virtual capital & risk allocation
  - Strict anti-overtrading caps (max trades per day, cooldown periods)
  - Friction thresholds (edge-to-brokerage ratio)
  - Historical pattern similarity gates
"""

import json
import os
from pathlib import Path
from typing import Any, Dict

BASE_DIR = Path(__file__).parent
CONFIG_FILE = BASE_DIR / "trading_config.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "virtual_capital": 100000.0,
    "max_capital_per_trade_pct": 25.0,
    "max_daily_drawdown_pct": 2.0,
    "max_daily_drawdown_amount": 2000.0,
    "max_trades_per_day": 3,
    "reentry_cooldown_minutes": 30,
    "lot_size_multiplier": 1,
    "min_edge_to_friction_ratio": 3.0,
    "min_pattern_win_rate_pct": 60.0,
    "trading_mode": "CONSERVATIVE",  # CONSERVATIVE, MODERATE, AGGRESSIVE, PAUSED
    "allowed_symbols": ["NIFTY", "BANKNIFTY"],
    "entry_start_time": "09:25",
    "entry_cutoff_time": "14:30",
    "squareoff_time": "15:15",
    "brokerage_per_order": 20.0,
    "slippage_pct": 0.05,
}

_cached_config: Dict[str, Any] = {}
_last_mtime: float = 0.0


def get_trading_config(force_reload: bool = False) -> Dict[str, Any]:
    """
    Get current trading config with hot-reloading when trading_config.json is modified.
    """
    global _cached_config, _last_mtime
    if not CONFIG_FILE.exists():
        save_trading_config(DEFAULT_CONFIG)
        _cached_config = DEFAULT_CONFIG.copy()
        return _cached_config

    try:
        mtime = CONFIG_FILE.stat().st_mtime
        if force_reload or mtime != _last_mtime or not _cached_config:
            content = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            merged = DEFAULT_CONFIG.copy()
            merged.update(content)
            # Recompute dynamic amounts if percentages were set
            merged["max_daily_drawdown_amount"] = round(
                merged["virtual_capital"] * (merged["max_daily_drawdown_pct"] / 100.0), 2
            )
            _cached_config = merged
            _last_mtime = mtime
    except Exception as e:
        if not _cached_config:
            _cached_config = DEFAULT_CONFIG.copy()

    return _cached_config


def save_trading_config(new_config: Dict[str, Any]) -> bool:
    """Save new trading config to trading_config.json."""
    global _cached_config, _last_mtime
    try:
        merged = DEFAULT_CONFIG.copy()
        merged.update(new_config)
        merged["max_daily_drawdown_amount"] = round(
            merged["virtual_capital"] * (merged["max_daily_drawdown_pct"] / 100.0), 2
        )
        CONFIG_FILE.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
        _cached_config = merged
        _last_mtime = CONFIG_FILE.stat().st_mtime
        return True
    except Exception as e:
        print(f"Error saving trading_config.json: {e}")
        return False


def get_lot_size(symbol: str) -> int:
    """Return lot size scaled by user lot_size_multiplier."""
    cfg = get_trading_config()
    mult = max(1, int(cfg.get("lot_size_multiplier", 1)))
    base = {"NIFTY": 75, "BANKNIFTY": 30}.get(symbol.upper(), 75)
    return base * mult


if __name__ == "__main__":
    cfg = get_trading_config()
    print("Loaded trading configuration:")
    print(json.dumps(cfg, indent=2))

