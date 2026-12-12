# Trade AI

A starter web app for multi-market charts and candle-close alerts.

## Included
- Mobile candlestick chart with zoom/pan and timeframe selector.
- UT Bot-style ATR trailing stop (Key Value 1, ATR 10, Heikin Ashi off).
- Independent technical confirmation: EMA 20 direction plus RSI 14 regime. This is a rule-based filter, **not a trained AI/ML model**.
- Server-side scanner, SQLite signal de-duplication, PWA manifest, service worker and Web Push endpoint.

## Data and trading limitations
The adapter uses Yahoo Finance via yfinance. It is not a guaranteed real-time feed; futures, forex and intraday coverage can be delayed, limited or unavailable. The 4-hour timeframe is aggregated from hourly candles. Validate timestamps and feed quality before relying on alerts. TradingView data subscriptions do not automatically license data for this app.

Signals are evaluated on completed candles only. The scanner polls at the configured interval, so notification delivery is not instantaneous at the exact candle close. No broker order execution is included. This is an alerting/analysis starter, not financial advice.

## Deploy on Render
1. Sign in to Render and choose New → Blueprint.
2. Connect GitHub repository retrovibexx/Trade-AI and select main.
3. Review and deploy. The blueprint uses a paid Starter web service because a sleeping free service is unsuitable for an always-running scanner.
4. Set VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY, and VAPID_CLAIMS_EMAIL in the service environment. Use valid Web Push VAPID credentials and keep the private key secret. Without these keys, the app loads but push notifications will not send.
5. Check /api/health for ok: true.

For persistence, attach a Render persistent disk at /var/data and set DATABASE_PATH=/var/data/trade_ai.db. Without this, SQLite data may be lost on redeploy/restart. Do not run multiple scanner instances against the same SQLite database.

## Configure markets
Set SCAN_SYMBOLS to comma-separated Yahoo Finance symbols, e.g. SPY,QQQ,YM=F,ES=F,GC=F,EURUSD=X. Set SCAN_INTERVALS to values such as 15m,1h,4h,1d. Yahoo Finance interval and retention limits apply. SCAN_SECONDS controls polling frequency (minimum 30 seconds).

## iPhone notifications
1. Deploy over HTTPS.
2. Open the deployed URL in Safari.
3. Use Share → Add to Home Screen.
4. Launch Trade AI from the Home Screen.
5. Tap Enable notifications and allow permission.

Push requires valid VAPID keys and a persistent backend. iOS/browser support and notification settings can vary by device and OS version.

## Local run
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload

Open http://127.0.0.1:8000.


## YM Breakout + Retest development mode

The repository now includes `strategy_engine.py`, a deterministic, signal-only YM breakout/retest engine:
- Uses confirmed swing highs/lows as levels.
- Requires a completed candle close beyond the level.
- Waits for a retest, a hold, a directional rejection candle, and a later break of that candle's high/low.
- Marks invalid retests as failed and extended confirmations as missed rather than chasing.
- Calculates YM size using $5 per index point per contract and a user-defined risk budget.
- Includes fail-closed Topstep Combine guard checks for fresh account balance, live MLL floor, unrealized P&L, daily loss, trade count, consecutive losses, consistency, open orders/positions, and the 3:08 PM CT entry cutoff.

Read-only endpoints:
- `GET /api/strategy/ym` — analyzes completed 5-minute YM candles.
- `GET /api/strategy/config` — returns current strategy and risk defaults.

**Important limitations:** The strategy endpoint currently uses Yahoo Finance's `YM=F` data, which is not a guaranteed real-time execution feed. This endpoint is for development and visual review only. No broker adapter, ProjectX authentication, order placement, order cancellation, or live account-state synchronization is connected. The UI explicitly reports execution as disabled. Do not use these signals to place live trades.

The standard $50K Topstep Trading Combine defaults are documented as $3,000 profit target, $2,000 trailing Maximum Loss Limit, 55% consistency target, and 5 minis maximum. Product-specific parameters can differ. The bot's daily loss, trade count, consecutive-loss, and per-trade risk settings are stricter personal guardrails, not Topstep's universal rule set. Before enabling any execution, configure the exact account's current rules and test in a Topstep Practice account.

Run unit tests with:
```bash
python -m unittest discover -s tests
```


## ProjectX / TopstepX data connection (local computer only)

A read-only adapter is included in `projectx_readonly.py`. It supports API-key login, active account discovery, active YM contract lookup, and completed 5-minute historical bars. It deliberately has no order-placement method.

1. Subscribe to TopstepX API Access if you choose to use it.
2. On your personal computer, set `PROJECTX_USERNAME` to your TopstepX platform username (not email) and `PROJECTX_API_KEY` to your API key.
3. Run the adapter locally from a trusted environment. Do not paste the key into chat, commit it to GitHub, or put it in Render environment variables.
4. Use a Practice account for all initial API and strategy testing.

The API session token lasts 24 hours. The adapter uses the simulated data subscription by default (`live=False`). Account selection and contract rollover must be explicitly verified before any later execution work. The adapter is read-only by design.

Official setup references:
- TopstepX API access: https://help.topstep.com/en/articles/11187768-topstepx-api-access
- ProjectX authentication: https://gateway.docs.projectx.com/docs/getting-started/authenticate/authenticate-api-key/
- ProjectX historical bars: https://gateway.docs.projectx.com/docs/api-reference/market-data/retrieve-bars/

## YM historical backtest (simulation only)

The dashboard includes a **Run 60-day backtest** control. It evaluates the completed 5-minute YM breakout/retest candles and reports trade count, win rate, gross/net P&L, estimated round-turn costs, and trade-close drawdown. The simulation enters at the confirmed signal candle close, assumes the stop is hit first when a later candle touches both stop and target, and marks any open trade to the final candle close. Slippage is not modeled, so results can be optimistic. Yahoo Finance 5-minute history may be delayed or incomplete; this is research data, not an execution feed.

The backtest does not place orders. Keep testing in simulation and use a Topstep Practice account for any future API market-data checks. No live execution is implemented or enabled.


## Bitcoin spot swing mode

The main dashboard is now configured for BTC/USD spot analysis only. The Render scanner monitors BTC-USD on completed 1-hour, 4-hour, and daily candles.

- BUY is long-only spot: requires a resistance breakout, a retest that holds, bullish rejection wick, a later close above the rejection candle high, EMA50 above EMA200, EMA20 above EMA50, RSI confirmation, and volume confirmation.
- A BUY includes a reference entry, structural stop, and 2R / 3R take-profit levels.
- SELL means a completed-candle support breakdown warning for spot holders to review exposure. It is not a short-selling instruction.
- WAIT means no fully confirmed setup. The system does not chase extended candles.
- The market overview includes daily price change, 7-day / 30-day change, high/low, RSI, EMA20/50/200, Alternative.me Fear & Greed, and CoinGecko BTC dominance when those public endpoints are available.
- API endpoints: GET /api/bitcoin/analysis?interval=4h, GET /api/bitcoin/market, and GET /api/bitcoin/sentiment.

**Data limitations:** BTC candles currently come from Yahoo Finance (BTC-USD) and are not a guaranteed real-time exchange feed. Validate feed freshness and candle completeness. Public sentiment/dominance endpoints can rate-limit or fail independently. The scanner sends push notifications only when valid VAPID keys are configured. No exchange connection, wallet access, order placement, or automated execution is implemented. Paper-test and validate signals before risking funds.


### Alert delivery

Push alerts require VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY. Optional email alerts use SMTP_HOST, SMTP_PORT (default 587), SMTP_USER, SMTP_PASSWORD, ALERT_EMAIL_FROM, and ALERT_EMAIL_TO. Set these values in Render Environment; never commit credentials. The service sends alerts only for newly detected completed-candle BUY or SELL signals.


## BTC swing signals, position tracking, and news monitor

The BTC analysis supports both directions:
- **BUY / LONG:** breakout above resistance, retest hold, bullish rejection wick, and a later completed-candle close above the rejection high, with EMA, RSI, and volume filters.
- **SHORT:** breakdown below support, failed retest from underneath, bearish rejection wick, and a later completed-candle close below the rejection low, with bearish EMA, RSI, and volume filters.
- **WAIT:** no confirmed setup. All signals are generated from completed candles and are references, not orders.

After manually placing a trade at your exchange, enter your actual fill price and tap **I entered this trade**. Trade-AI stores one open BTC position at a time and monitors its current price against your recorded stop and targets. It can show HOLD, CAUTION, or EXIT and send configured push/email alerts when the monitoring state changes. **EXIT is an instruction to review/close the position manually; Trade-AI does not place or close orders.** The close-tracking button only stops app tracking and does not close the exchange position.

The Bitcoin news panel polls public RSS feeds from CoinDesk, Cointelegraph, and Bitcoin Magazine and tags headlines BULLISH / BEARISH / NEUTRAL using simple keyword matching. This is a rough headline classifier, not a fact-check, sentiment model, or causal prediction. News availability and RSS formats may change.

Position state and alert state use the SQLite database. Configure a persistent Render disk if position tracking must survive service restarts/redeploys. The current app stores one shared BTC position for the service; do not use this single-user position tracker as a private multi-user account system.


## Bitcoin News Intelligence and outcome learning

Set OPENAI_API_KEY in Render to enable full-article LLM analysis (default NEWS_AI_MODEL=gpt-4o-mini). Trade-AI ingests crypto, Federal Reserve, and SEC RSS stories, stores unique articles, distinguishes reported facts from speculation, and reports direction, impact, confidence, market mechanism, factors, confirmation status, and invalidation. Publisher blocks may limit article extraction; failed LLM calls are labeled as heuristic fallback rather than presented as AI analysis.

For every new story, the app records a BTC reference price and measures 1h, 4h, 24h, and 7d reactions. At least 30 matured 24-hour outcomes and two outcome classes are required before the **Train from outcomes** button fits a TF-IDF/logistic-regression classifier. It learns associations from this app's collected sample; it is not causal proof or a reliable probability of future returns. Historical training starts cold and must collect sufficient data before it can train. Model persistence uses NEWS_MODEL_PATH on the Render disk.

Endpoints: GET /api/bitcoin/news, GET /api/bitcoin/news/status, POST /api/bitcoin/news/refresh, and POST /api/bitcoin/news/train. No order execution is added.


## Streamlit edition

A separate Streamlit interface is included in `streamlit_app.py`. It reuses the same BTC breakout/retest engine, Coinbase candle source, EMA/RSI/volume filters, support/resistance calculations, position monitor, news intelligence, sentiment checks, and read-only YM strategy/backtest modules. The original FastAPI/PWA app remains unchanged.

### Run locally
```bash
pip install -r requirements.txt
streamlit run streamlit_app.py
```

### Deploy on Streamlit Community Cloud
1. Create a new app at https://share.streamlit.io/.
2. Select repository `retrovibexx/Trade-AI`, branch `main`.
3. Set the main file path to `streamlit_app.py`.
4. Deploy.

### Streamlit scanning and alerts
The dashboard refreshes in the active browser session and checks BTC timeframes every 5 minutes. Streamlit's periodic refresh runs while the session is active; it is not a guaranteed always-on background worker when nobody has the app open or when the hosting platform sleeps/restarts the app. Email alerts require the same SMTP environment variables documented above. The FastAPI/PWA version remains the better option for its existing browser push-notification workflow; Streamlit does not automatically inherit its service-worker push subscription UI. No exchange orders are placed by either version.
