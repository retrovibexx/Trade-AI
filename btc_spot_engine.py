"""BTC swing signal engine: confirmed long and short breakout/retest setups."""
from typing import Any, Dict
import pandas as pd


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss.replace(0, float("nan"))
    return 100 - 100 / (1 + rs)


def analyze_btc_spot(df: pd.DataFrame, interval: str = "4h") -> Dict[str, Any]:
    """Return BUY, SHORT, or WAIT with reference risk levels. Signal-only; no execution."""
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
    prior_high = float(high.iloc[max(0, i - 30):i].max())
    prior_low = float(low.iloc[max(0, i - 30):i].min())
    trend_up = float(ema50.iloc[i]) > float(ema200.iloc[i])
    trend_down = float(ema50.iloc[i]) < float(ema200.iloc[i])
    fast_up = float(ema20.iloc[i]) > float(ema50.iloc[i])
    fast_down = float(ema20.iloc[i]) < float(ema50.iloc[i])
    momentum = float(rsi.iloc[i]) if pd.notna(rsi.iloc[i]) else 50.0
    vol_ratio = float(volume.iloc[i] / vol_avg.iloc[i]) if pd.notna(vol_avg.iloc[i]) and vol_avg.iloc[i] > 0 else 0.0

    long_setup = short_setup = None
    # Long: close above resistance, retest holds, lower-wick rejection, then close above its high.
    for breakout in range(max(30, i - 8), i - 1):
        level = float(high.iloc[max(0, breakout - 30):breakout].max())
        if float(close.iloc[breakout]) <= level:
            continue
        for retest in range(breakout + 1, min(i, breakout + 5) + 1):
            touched = float(low.iloc[retest]) <= level * 1.006 and float(high.iloc[retest]) >= level * 0.994
            if not touched:
                continue
            if float(close.iloc[retest]) <= level:
                break
            o, h, l, c = map(float, (d["Open"].iloc[retest], high.iloc[retest], low.iloc[retest], close.iloc[retest]))
            body = max(abs(c - o), price * 0.0001)
            if c > o and c > (h + l) / 2 and min(o, c) - l >= body:
                if price > h and (price - h) / h <= 0.008:
                    stop = l * 0.997
                    if price > stop:
                        long_setup = {"entry": price, "stop": stop, "risk": price - stop}
            break
        if long_setup:
            break

    # Short: close below support, retest fails from underneath, upper-wick rejection,
    # then a later completed candle closes below the rejection candle low.
    for breakdown in range(max(30, i - 8), i - 1):
        level = float(low.iloc[max(0, breakdown - 30):breakdown].min())
        if float(close.iloc[breakdown]) >= level:
            continue
        for retest in range(breakdown + 1, min(i, breakdown + 5) + 1):
            touched = float(high.iloc[retest]) >= level * 0.994 and float(low.iloc[retest]) <= level * 1.006
            if not touched:
                continue
            if float(close.iloc[retest]) >= level:
                break
            o, h, l, c = map(float, (d["Open"].iloc[retest], high.iloc[retest], low.iloc[retest], close.iloc[retest]))
            body = max(abs(c - o), price * 0.0001)
            if c < o and c < (h + l) / 2 and h - max(o, c) >= body:
                if price < l and (l - price) / l <= 0.008:
                    stop = h * 1.003
                    if stop > price:
                        short_setup = {"entry": price, "stop": stop, "risk": stop - price}
            break
        if short_setup:
            break

    common = {"symbol": "BTC-USD", "interval": interval, "price": round(price, 2),
              "support": round(prior_low, 2), "resistance": round(prior_high, 2),
              "ema20": round(float(ema20.iloc[i]), 2), "ema50": round(float(ema50.iloc[i]), 2),
              "ema200": round(float(ema200.iloc[i]), 2), "rsi14": round(momentum, 1),
              "volume_ratio": round(vol_ratio, 2), "execution_enabled": False}
    if long_setup and trend_up and fast_up and 50 <= momentum <= 72 and vol_ratio >= 0.8:
        e, s, risk = long_setup["entry"], long_setup["stop"], long_setup["risk"]
        return {**common, "status": "BUY", "side": "LONG", "entry": round(e, 2),
                "stop_loss": round(s, 2), "take_profit_1": round(e + 2*risk, 2),
                "take_profit_2": round(e + 3*risk, 2), "risk_pct": round(risk/e*100, 2),
                "reason": "Resistance breakout, successful retest, bullish rejection wick, later confirmation close above rejection high, bullish EMA alignment, RSI and volume filters passed."}
    if short_setup and trend_down and fast_down and 28 <= momentum <= 50 and vol_ratio >= 0.8:
        e, s, risk = short_setup["entry"], short_setup["stop"], short_setup["risk"]
        return {**common, "status": "SHORT", "side": "SHORT", "entry": round(e, 2),
                "stop_loss": round(s, 2), "take_profit_1": round(e - 2*risk, 2),
                "take_profit_2": round(e - 3*risk, 2), "risk_pct": round(risk/e*100, 2),
                "reason": "Support breakdown, failed retest from below, bearish rejection wick, later confirmation close below rejection low, bearish EMA alignment, RSI and volume filters passed."}
    reason = "No fully confirmed breakout/retest setup. Wait for the level break, retest, rejection wick, and later confirmation close."
    if not trend_up and not trend_down: reason += " EMA trend is mixed."
    if momentum > 72 or momentum < 28: reason += " RSI is extended; avoid chasing."
    if vol_ratio and vol_ratio < 0.8: reason += " Volume confirmation is weak."
    return {**common, "status": "WAIT", "side": "WAIT", "reason": reason}
