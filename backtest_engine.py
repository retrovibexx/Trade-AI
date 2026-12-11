"""Historical YM breakout/retest backtester. Simulation only; never sends orders."""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from strategy_engine import StrategyConfig, find_breakout_retest, size_ym_position, YM_DOLLARS_PER_POINT


def _day_key(bar: Dict[str, Any], index: int) -> str:
    value = bar.get("time") or bar.get("timestamp")
    if value is None:
        return f"bar-day-{index // 78}"
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(float(value), tz=timezone.utc).date().isoformat()
        return str(value)[:10]
    except (ValueError, TypeError, OSError):
        return f"bar-day-{index // 78}"


def run_ym_backtest(
    bars: List[Dict[str, Any]],
    strategy_config: Optional[StrategyConfig] = None,
    risk_budget: float = 75.0,
    max_contracts: int = 1,
    round_turn_cost_per_contract: float = 5.0,
) -> Dict[str, Any]:
    """Enter at the signal candle close; evaluate stop/target only on later bars.

    If a later candle touches both stop and target, assume stop first (conservative).
    Any open trade is marked to the final close at the end of the sample.
    """
    cfg = strategy_config or StrategyConfig()
    if len(bars) < 35:
        return {"status": "INSUFFICIENT_DATA", "reason": "At least 35 completed candles are required.", "trades": []}
    position = None
    trades = []
    seen_signals = set()

    for i in range(30, len(bars)):
        bar = bars[i]
        high, low, close = float(bar["high"]), float(bar["low"]), float(bar["close"])

        if position is not None:
            stop_hit = low <= position["stop"] if position["side"] == "LONG" else high >= position["stop"]
            target_hit = high >= position["target"] if position["side"] == "LONG" else low <= position["target"]
            exit_price = None
            exit_reason = None
            if stop_hit:
                exit_price, exit_reason = position["stop"], "STOP"
            elif target_hit:
                exit_price, exit_reason = position["target"], "TARGET"
            if exit_price is not None:
                direction = 1 if position["side"] == "LONG" else -1
                gross = (exit_price - position["entry"]) * direction * YM_DOLLARS_PER_POINT * position["contracts"]
                net = gross - round_turn_cost_per_contract * position["contracts"]
                trades.append({**position, "exit": round(exit_price, 2), "exit_index": i,
                               "exit_time": bar.get("time"), "exit_reason": exit_reason,
                               "gross_pnl": round(gross, 2), "fees": round(round_turn_cost_per_contract * position["contracts"], 2),
                               "net_pnl": round(net, 2), "day": position["day"]})
                position = None

        if position is not None:
            continue

        signal = find_breakout_retest(bars[:i + 1], cfg)
        if signal.get("status") != "SIGNAL":
            continue
        identity = (signal.get("side"), signal.get("level"), signal.get("rejection_index"))
        if identity in seen_signals:
            continue
        seen_signals.add(identity)
        entry = close
        stop = float(signal["stop_reference"])
        sizing = size_ym_position(entry, stop, risk_budget, max_contracts, round_turn_cost_per_contract)
        contracts = int(sizing["contracts"])
        if contracts < 1:
            continue
        position = {
            "side": signal["side"], "entry": round(entry, 2), "stop": round(stop, 2),
            "target": round(float(signal["target_reference"]), 2), "contracts": contracts,
            "entry_index": i, "entry_time": bar.get("time"), "day": _day_key(bar, i),
            "level": signal["level"], "risk_points": round(abs(entry - stop), 2),
        }

    if position is not None:
        final_bar = bars[-1]
        exit_price = float(final_bar["close"])
        direction = 1 if position["side"] == "LONG" else -1
        gross = (exit_price - position["entry"]) * direction * YM_DOLLARS_PER_POINT * position["contracts"]
        fees = round_turn_cost_per_contract * position["contracts"]
        net = gross - fees
        trades.append({**position, "exit": round(exit_price, 2), "exit_index": len(bars) - 1,
                       "exit_time": final_bar.get("time"), "exit_reason": "END_OF_DATA",
                       "gross_pnl": round(gross, 2), "fees": round(fees, 2),
                       "net_pnl": round(net, 2), "day": position["day"]})

    net_values = [t["net_pnl"] for t in trades]
    equity, peak, max_drawdown = 0.0, 0.0, 0.0
    for value in net_values:
        equity += value
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)
    winners = sum(1 for value in net_values if value > 0)
    total = len(trades)
    daily = {}
    for trade in trades:
        daily[trade["day"]] = round(daily.get(trade["day"], 0.0) + trade["net_pnl"], 2)
    return {
        "status": "OK", "mode": "HISTORICAL_SIMULATION_ONLY", "symbol": "YM",
        "timeframe": cfg.timeframe, "bars_tested": len(bars), "trades_count": total,
        "wins": winners, "losses": total - winners,
        "win_rate_pct": round(winners / total * 100, 2) if total else 0.0,
        "gross_pnl": round(sum(t["gross_pnl"] for t in trades), 2),
        "fees": round(sum(t["fees"] for t in trades), 2),
        "net_pnl": round(sum(net_values), 2), "max_drawdown": round(max_drawdown, 2),
        "daily_net_pnl": daily, "trades": trades,
        "assumptions": {
            "entry": "Signal candle close; no intrabar look-ahead.",
            "same_bar_stop_and_target": "Stop assumed first.",
            "end_of_sample": "Open trade marked to final candle close.",
            "ym_value_per_point_per_contract": YM_DOLLARS_PER_POINT,
            "round_turn_cost_per_contract": round_turn_cost_per_contract,
            "risk_budget_per_trade": risk_budget,
            "max_contracts": max_contracts,
            "slippage": "Not modeled; results may be optimistic.",
        },
    }
