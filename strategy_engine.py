"""Deterministic YM breakout/retest engine and Topstep Combine safety checks.

This module is deliberately signal-only. It does not connect to a broker or place orders.
All price bars must be completed candles, in chronological order.
"""
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional


@dataclass
class StrategyConfig:
    symbol: str = "YM"
    timeframe: str = "5m"
    pivot_left: int = 3
    pivot_right: int = 3
    level_lookback: int = 120
    breakout_buffer_points: float = 2.0
    retest_tolerance_points: float = 8.0
    max_bars_after_breakout: int = 8
    min_rejection_body_points: float = 2.0
    min_wick_to_body_ratio: float = 1.0
    max_entry_chase_points: float = 6.0
    stop_buffer_points: float = 3.0
    target_r_multiple: float = 2.0


@dataclass
class CombineConfig:
    account_size: float = 50000.0
    profit_target: float = 3000.0
    max_loss_limit: float = 2000.0
    max_minis: int = 5
    consistency_fraction: float = 0.55
    best_day_recommendation: float = 1650.0
    # Bot safety limits are intentionally stricter than the firm's maximums.
    max_trades_per_day: int = 3
    max_consecutive_losses: int = 2
    daily_loss_stop: float = 200.0
    risk_per_trade: float = 75.0
    max_contracts: int = 1
    flatten_hour_ct: int = 15
    flatten_minute_ct: int = 8


YM_DOLLARS_PER_POINT = 5.0
YM_TICK_SIZE = 1.0


def _valid_bar(bar: Dict[str, Any]) -> bool:
    try:
        o, h, l, c = (float(bar[k]) for k in ("open", "high", "low", "close"))
        return all(map(lambda x: x == x and abs(x) != float("inf"), (o, h, l, c))) and h >= max(o, c) and l <= min(o, c) and h >= l
    except (KeyError, TypeError, ValueError):
        return False


def _pivot_levels(bars: List[Dict[str, Any]], left: int, right: int, lookback: int):
    """Return confirmed swing highs/lows; future bars are never used to confirm a live pivot."""
    start = max(left, len(bars) - lookback)
    highs, lows = [], []
    for i in range(start, len(bars) - right):
        hi = float(bars[i]["high"])
        lo = float(bars[i]["low"])
        window = bars[i-left:i+right+1]
        if hi == max(float(x["high"]) for x in window):
            highs.append((i, hi))
        if lo == min(float(x["low"]) for x in window):
            lows.append((i, lo))
    return highs, lows


def _candle_rejection(bar: Dict[str, Any], side: str, cfg: StrategyConfig) -> bool:
    o, h, l, c = (float(bar[k]) for k in ("open", "high", "low", "close"))
    body = max(abs(c-o), 0.25)
    if abs(c-o) < cfg.min_rejection_body_points:
        return False
    if side == "LONG":
        lower_wick = min(o, c) - l
        return c > o and c > (h + l) / 2 and lower_wick >= body * cfg.min_wick_to_body_ratio
    upper_wick = h - max(o, c)
    return c < o and c < (h + l) / 2 and upper_wick >= body * cfg.min_wick_to_body_ratio


def find_breakout_retest(bars: List[Dict[str, Any]], cfg: Optional[StrategyConfig] = None):
    """Find only a fully confirmed breakout -> retest -> rejection -> trigger sequence."""
    cfg = cfg or StrategyConfig()
    if len(bars) < max(30, cfg.pivot_left + cfg.pivot_right + 10):
        return {"status": "WAIT", "reason": "Not enough completed candles to establish reliable swing levels."}
    if not all(_valid_bar(b) for b in bars):
        return {"status": "BLOCKED", "reason": "Malformed OHLC candle data."}

    highs, lows = _pivot_levels(bars[:-1], cfg.pivot_left, cfg.pivot_right, cfg.level_lookback)
    # Use only levels confirmed before the latest bar.
    candidates = []
    for i, level in highs:
        candidates.append(("SHORT", i, level))
    for i, level in lows:
        candidates.append(("LONG", i, level))
    if not candidates:
        return {"status": "WAIT", "reason": "No confirmed swing levels yet."}

    # Search recent structure first, but require a breakout candle after its level formed.
    last_i = len(bars) - 1
    for side, pivot_i, level in reversed(candidates):
        breakout_i = None
        for j in range(max(pivot_i + cfg.pivot_right + 1, last_i - cfg.max_bars_after_breakout - 4), last_i):
            close = float(bars[j]["close"])
            crossed = close > level + cfg.breakout_buffer_points if side == "LONG" else close < level - cfg.breakout_buffer_points
            prior = float(bars[j-1]["close"])
            was_not_beyond = prior <= level if side == "LONG" else prior >= level
            if crossed and was_not_beyond:
                breakout_i = j
        if breakout_i is None:
            continue
        age = last_i - breakout_i
        if age < 1 or age > cfg.max_bars_after_breakout:
            continue

        # Find first retest after breakout. A failed retest is not a valid entry.
        retest_i = None
        rejection_i = None
        for j in range(breakout_i + 1, last_i + 1):
            b = bars[j]
            touched = (float(b["low"]) <= level + cfg.retest_tolerance_points and
                       float(b["high"]) >= level - cfg.retest_tolerance_points)
            if touched:
                retest_i = j
                held = float(b["close"]) > level if side == "LONG" else float(b["close"]) < level
                if not held:
                    return {"status": "FAILED", "side": side, "level": level,
                            "reason": "Retest closed back through the breakout level; setup invalidated."}
                # Allow the retest candle or the immediately following candle to show rejection.
                for k in range(j, min(last_i + 1, j + 3)):
                    candidate = bars[k]
                    candidate_holds = float(candidate["close"]) > level if side == "LONG" else float(candidate["close"]) < level
                    if candidate_holds and _candle_rejection(candidate, side, cfg):
                        rejection_i = k
                        break
                break
        if retest_i is None:
            continue
        if rejection_i is None:
            return {"status": "WAIT", "side": side, "level": level,
                    "reason": "Level was retested and held, but no rejection candle has confirmed yet."}

        rejection = bars[rejection_i]
        trigger = float(rejection["high"] if side == "LONG" else rejection["low"])
        current = bars[-1]
        current_price = float(current["close"])
        triggered = current_price > trigger if side == "LONG" else current_price < trigger
        if not triggered:
            return {"status": "WAIT", "side": side, "level": level, "rejection_trigger": trigger,
                    "reason": "Valid retest rejection; waiting for price to break the rejection candle trigger."}
        entry = current_price
        chase = entry - trigger if side == "LONG" else trigger - entry
        if chase > cfg.max_entry_chase_points:
            return {"status": "MISSED", "side": side, "level": level, "trigger": trigger,
                    "reason": "Confirmation already triggered but price is extended. Do not chase."}
        stop = float(rejection["low"]) - cfg.stop_buffer_points if side == "LONG" else float(rejection["high"]) + cfg.stop_buffer_points
        risk_points = abs(entry - stop)
        target = entry + cfg.target_r_multiple * risk_points if side == "LONG" else entry - cfg.target_r_multiple * risk_points
        return {"status": "SIGNAL", "symbol": cfg.symbol, "timeframe": cfg.timeframe, "side": side,
                "level": round(level, 2), "breakout_index": breakout_i, "retest_index": retest_i,
                "rejection_index": rejection_i, "entry_reference": round(entry, 2),
                "stop_reference": round(stop, 2), "target_reference": round(target, 2),
                "risk_points": round(risk_points, 2), "reward_risk": cfg.target_r_multiple,
                "reason": "Completed breakout, level retest, directional rejection, and trigger confirmation."}
    return {"status": "WAIT", "reason": "No complete breakout/retest sequence."}


def size_ym_position(entry: float, stop: float, risk_budget: float,
                     max_contracts: int = 1, estimated_round_turn_cost: float = 0.0):
    """Conservative whole-contract sizing; includes estimated round-turn costs."""
    stop_points = abs(float(entry) - float(stop))
    if stop_points <= 0 or risk_budget <= estimated_round_turn_cost:
        return {"contracts": 0, "estimated_risk": 0.0, "reason": "Invalid stop or risk budget."}
    per_contract = stop_points * YM_DOLLARS_PER_POINT + estimated_round_turn_cost
    contracts = min(int(risk_budget // per_contract), int(max_contracts))
    return {"contracts": max(0, contracts), "estimated_risk": round(contracts * per_contract, 2),
            "per_contract_risk": round(per_contract, 2),
            "reason": "Risk budget cannot support even one YM contract." if contracts == 0 else "Position sized within configured risk budget."}


def check_combine_guard(state: Dict[str, Any], cfg: Optional[CombineConfig] = None):
    """Fail-closed guard. Caller must provide fresh account state before any order."""
    cfg = cfg or CombineConfig()
    required = ("account_balance", "max_loss_floor", "unrealized_pnl", "realized_day_pnl",
                "trades_today", "consecutive_losses", "best_day_profit", "total_profit",
                "open_positions", "pending_orders", "clock_ct_hour", "clock_ct_minute")
    missing = [k for k in required if k not in state]
    if missing:
        return {"allowed": False, "reason": "Missing live account/risk fields: " + ", ".join(missing)}
    try:
        balance = float(state["account_balance"])
        floor = float(state["max_loss_floor"])
        unrealized = float(state["unrealized_pnl"])
        day_pnl = float(state["realized_day_pnl"]) + unrealized
        trades = int(state["trades_today"])
        losses = int(state["consecutive_losses"])
        best = float(state["best_day_profit"])
        total = float(state["total_profit"])
        hour, minute = int(state["clock_ct_hour"]), int(state["clock_ct_minute"])
        if balance + unrealized <= floor:
            return {"allowed": False, "reason": "Account is at or below the live Maximum Loss Limit."}
        if day_pnl <= -abs(cfg.daily_loss_stop):
            return {"allowed": False, "reason": "Bot daily loss stop reached."}
        if trades >= cfg.max_trades_per_day:
            return {"allowed": False, "reason": "Maximum trades per day reached."}
        if losses >= cfg.max_consecutive_losses:
            return {"allowed": False, "reason": "Consecutive-loss lockout reached."}
        if hour > cfg.flatten_hour_ct or (hour == cfg.flatten_hour_ct and minute >= cfg.flatten_minute_ct):
            return {"allowed": False, "reason": "New entries disabled near Topstep's 3:10 PM CT flat deadline."}
        if int(state["open_positions"]) > 0 or int(state["pending_orders"]) > 0:
            return {"allowed": False, "reason": "Existing position or pending order; duplicate entry blocked."}
        if total > 0 and best / total > cfg.consistency_fraction:
            return {"allowed": False, "reason": "Consistency objective requires recalculating the remaining profit target."}
        if best >= cfg.best_day_recommendation:
            return {"allowed": False, "reason": "Best-day safety threshold reached; no additional entries today."}
        return {"allowed": True, "reason": "Risk checks passed. This is not broker authorization."}
    except (TypeError, ValueError):
        return {"allowed": False, "reason": "Invalid account state; fail-closed."}


def public_defaults():
    return {"strategy": asdict(StrategyConfig()), "combine": asdict(CombineConfig()),
            "ym_dollars_per_point": YM_DOLLARS_PER_POINT,
            "ym_tick_size": YM_TICK_SIZE,
            "execution_enabled": False,
            "note": "Signal-only development mode. No live order execution is enabled."}
