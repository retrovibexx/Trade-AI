"""Long-only BTC spot breakout/retest signal engine. Completed candles only."""
from typing import Any, Dict, List
import pandas as pd


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss.replace(0, float("nan"))
    return 100 - 100 / (1 + rs)


def analyze_btc_spot(df: pd.DataFrame, interval: str = "4h") -> Dict[str, Any]:
    """Return BUY, SELL (exit/avoid spot), or WAIT with risk levels."""
    if df is None or len(df) < 220:
        return {"status": "WAIT", "side": "WAIT", "reason": "Need at least 220 completed candles for the long-term trend filter.", "execution_enabled": False}
    d = df.copy().dropna(subset=["Open", "High", "Low", "Close"])
    if len(d) < 220:
        return {"status": "WAIT", "side": "WAIT", "reason": "Not enough clean completed candles.", "execution_enabled": False}
    close, high, low = d["Close"], d["High"], d["Low"]
    ema20 = close.ewm(span=20, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()
    ema200 = close.ewm(span=200, adjust=False).mean()
    rsi = _rsi(close)
    volume = d["Volume"].fillna(0)
    vol_avg = volume.rolling(20).mean()
    i = len(d) - 1
    price = float(close.iloc[i])
    # Levels are computed from earlier candles only, preventing current-bar look-ahead.
    prior_high = float(high.iloc[max(0, i - 30):i].max())
    prior_low = float(low.iloc[max(0, i - 30):i].min())
    trend_up = float(ema50.iloc[i]) > float(ema200.iloc[i])
    fast_up = float(ema20.iloc[i]) > float(ema50.iloc[i])
    momentum = float(rsi.iloc[i]) if pd.notna(rsi.iloc[i]) else 50.0
    vol_ratio = float(volume.iloc[i] / vol_avg.iloc[i]) if pd.notna(vol_avg.iloc[i]) and vol_avg.iloc[i] > 0 else 0.0

    # Find a recent close above resistance followed by a pullback that holds it
    # and a bullish rejection candle. Trigger on a later close above rejection high.
    buy_setup = None
    for breakout in range(max(30, i - 8), i - 1):
        if float(close.iloc[breakout]) <= float(high.iloc[max(0, breakout - 30):breakout].max()):
            continue
        level = float(high.iloc[max(0, breakout - 30):breakout].max())
        for retest in range(breakout + 1, min(i, breakout + 5) + 1):
            touched = float(low.iloc[retest]) <= level * 1.006 and float(high.iloc[retest]) >= level * 0.994
            if not touched:
                continue
            held = float(close.iloc[retest]) > level
            if not held:
                break
            o, h, l, c = map(float, (d["Open"].iloc[retest], high.iloc[retest], low.iloc[retest], close.iloc[retest]))
            body = max(abs(c - o), price * 0.0001)
            lower_wick = min(o, c) - l
            bullish_rejection = c > o and c > (h + l) / 2 and lower_wick >= body
            if not bullish_rejection:
                continue
            trigger = h
            if price > trigger and (price - trigger) / trigger <= 0.008:
                stop = l * 0.997
                risk = price - stop
                if risk > 0:
                    buy_setup = {"level": level, "entry": price, "stop": stop, "risk": risk, "trigger": trigger}
            break
        if buy_setup:
            break

    # A bearish close below recent support is an exit/avoid warning for spot holders.
    support_break = price < prior_low * 0.997 and float(close.iloc[i - 1]) >= prior_low * 0.997
    if buy_setup and trend_up and fast_up and 50 <= momentum <= 72 and vol_ratio >= 0.8:
        e, s, r = buy_setup["entry"], buy_setup["stop"], buy_setup["risk"]
        return {
            "status": "BUY", "side": "BUY", "symbol": "BTC-USD", "interval": interval,
            "entry": round(e, 2), "stop_loss": round(s, 2),
            "take_profit_1": round(e + r * 2, 2), "take_profit_2": round(e + r * 3, 2),
            "risk_pct": round(r / e * 100, 2), "reward_risk_tp1": 2.0, "reward_risk_tp2": 3.0,
            "support": round(prior_low, 2), "resistance": round(prior_high, 2),
            "ema20": round(float(ema20.iloc[i]), 2), "ema50": round(float(ema50.iloc[i]), 2),
            "ema200": round(float(ema200.iloc[i]), 2), "rsi14": round(momentum, 1),
            "volume_ratio": round(vol_ratio, 2),
            "reason": "Breakout close, successful retest, bullish rejection, trigger break, bullish EMA trend, RSI and volume filters passed.",
            "execution_enabled": False,
        }
    if support_break:
        return {"status": "SELL", "side": "SELL", "symbol": "BTC-USD", "interval": interval,
                "price": round(price, 2), "support": round(prior_low, 2),
                "reason": "Completed candle closed below recent support. Spot holders may consider reducing/exiting; this is not a short signal.",
                "ema20": round(float(ema20.iloc[i]), 2), "ema50": round(float(ema50.iloc[i]), 2),
                "ema200": round(float(ema200.iloc[i]), 2), "rsi14": round(momentum, 1),
                "execution_enabled": False}
    reason = "No confirmed breakout/retest entry. Wait for a close above resistance, a retest that holds, bullish rejection, and trigger break."
    if not trend_up: reason += " Higher-timeframe EMA50 is not above EMA200."
    if momentum > 72: reason += " RSI is extended; avoid chasing."
    if vol_ratio and vol_ratio < 0.8: reason += " Volume confirmation is weak."
    return {"status": "WAIT", "side": "WAIT", "symbol": "BTC-USD", "interval": interval,
            "price": round(price, 2), "support": round(prior_low, 2), "resistance": round(prior_high, 2),
            "ema20": round(float(ema20.iloc[i]), 2), "ema50": round(float(ema50.iloc[i]), 2),
            "ema200": round(float(ema200.iloc[i]), 2), "rsi14": round(momentum, 1),
            "volume_ratio": round(vol_ratio, 2), "reason": reason, "execution_enabled": False}
