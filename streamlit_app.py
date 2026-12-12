"""Streamlit edition of Trade-AI. Reuses the same signal, data, news and position engines."""
import asyncio
import json
import os
import time
from datetime import datetime, timezone

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

# Streamlit Community Cloud secrets are exposed through st.secrets, while the
# shared Trade-AI engines read configuration from environment variables.
try:
    for secret_name, secret_value in st.secrets.items():
        if isinstance(secret_value, (str, int, float)):
            os.environ.setdefault(secret_name, str(secret_value))
except Exception:
    pass

import main as core
from btc_spot_engine import analyze_btc_spot
from strategy_engine import StrategyConfig, find_breakout_retest
from backtest_engine import run_ym_backtest

st.set_page_config(page_title="Trade-AI", page_icon="₿", layout="wide")
st.markdown("""
<style>
.stApp {background:#0b1220;color:#e6edf8}
[data-testid="stMetric"] {background:#111a2e;border:1px solid #263653;padding:12px;border-radius:12px}
section[data-testid="stSidebar"] {background:#111a2e}
div[data-testid="stAlert"] {border-radius:10px}
</style>
""", unsafe_allow_html=True)

INTERVALS = ["15m", "1h", "4h", "1d"]
USD = lambda n: "—" if n is None else f"${float(n):,.2f}"
PCT = lambda n: "—" if n is None else f"{float(n):+.2f}%"

def load_btc(interval):
    df = core.get_history("BTC-USD", interval)
    if df is None or df.empty:
        return df, {"status":"UNAVAILABLE","reason":"No completed BTC/USD candles returned by Coinbase.","execution_enabled":False}
    a = analyze_btc_spot(df, interval)
    a["data_source"] = "Coinbase Exchange BTC-USD candles"
    durations = {"15m":900,"1h":3600,"4h":14400,"1d":86400}
    grace = {"15m":300,"1h":900,"4h":1800,"1d":7200}
    opened = int(df.index[-1].timestamp())
    closed = opened + durations[interval]
    age = max(0, int(time.time()) - closed)
    a.update(last_candle_time=opened, last_candle_close_time=closed,
             candle_age_minutes=round(age/60,1),
             max_candle_age_minutes=grace[interval]/60,
             data_status="FRESH" if age <= grace[interval] else "DELAYED")
    if a["data_status"] == "DELAYED":
        a["status"] = "WAIT"
        a["reason"] = f"DATA DELAYED: latest completed {interval} candle is {a['candle_age_minutes']} minutes past its close. Waiting for fresh data."
        for field in ("entry","trigger_price","stop_loss","take_profit_1","take_profit_2","risk_pct"):
            a[field] = None
    return df, a

def live_quote():
    import urllib.request
    req=urllib.request.Request("https://api.coinbase.com/v2/prices/BTC-USD/spot",headers={"User-Agent":"TradeAI/1.0"})
    with urllib.request.urlopen(req,timeout=8) as response:
        return float(json.loads(response.read().decode())["data"]["amount"])

def scan_once():
    """One five-minute scan pass across all BTC timeframes; alerts are deduplicated in SQLite."""
    found=[]
    for interval in INTERVALS:
        try:
            df, a = load_btc(interval)
            if df is None or df.empty or a.get("data_status") != "FRESH" or a.get("status") not in ("BUY","SHORT"):
                continue
            sig={"side":a["status"],"time":int(df.index[-1].timestamp()),"close":float(df["Close"].iloc[-1])}
            freshness={"15m":1200,"1h":4200,"4h":15600,"1d":93600}[interval]
            if int(time.time())-sig["time"] > freshness or not core.store_signal("BTC-USD",interval,sig):
                continue
            side="BUY" if sig["side"]=="BUY" else "SELL"
            details=f"{interval}: Entry {a.get('entry')} · SL {a.get('stop_loss')} · TP1 {a.get('take_profit_1')} · TP2 {a.get('take_profit_2')}"
            payload={"title":f"{side} · BTC/USD","body":details,"tag":f"BTC-USD-{interval}-{sig['time']}","url":"/"}
            core.send_push(payload)
            core.send_email_alert(f"{side} · Bitcoin ({interval})",details+"\n"+a.get("reason","")+"\nTrade-AI is signal-only; no order was placed.")
            found.append({"time":sig["time"],"interval":interval,"side":side,"close":sig["close"],"details":details})
        except Exception as exc:
            print("Streamlit BTC scan failed",interval,exc)
    if time.time()-st.session_state.get("last_news_refresh",0) >= 900:
        try:
            core.update_news_outcomes()
            core.ingest_bitcoin_news(limit=8)
            core.update_news_outcomes()
            st.session_state.last_news_refresh=time.time()
        except Exception as exc:
            print("Streamlit scheduled news refresh failed",exc)
    try:
        p=core.bitcoin_position()
        if p.get("open"):
            con=core.db()
            prev=con.execute("SELECT alert FROM position_alert_state WHERE id=1").fetchone()
            alert=p.get("alert","HOLD")
            last=prev[0] if prev else None
            if alert != last:
                con.execute("INSERT OR REPLACE INTO position_alert_state(id,alert) VALUES(1,?)",(alert,))
                con.commit()
                if alert in ("SL HIT","TP HIT","WARNING!","CAUTION!"):
                    msg=f'{p.get("side","")} BTC position: {alert} · {p.get("reason","")}'
                    core.send_push({"title":alert+" · BTC position","body":msg,"tag":"btc-position-"+alert,"url":"/"})
                    core.send_email_alert(alert+" · BTC position",msg+"\nTrade-AI does not execute orders.")
            con.close()
    except Exception as exc:
        print("Streamlit position monitor failed",exc)
    return found

def chart_for(df, analysis):
    d=df.tail(240).copy()
    fig=go.Figure()
    fig.add_trace(go.Candlestick(x=d.index,open=d.Open,high=d.High,low=d.Low,close=d.Close,name="BTC/USD"))
    for period,color in [(20,"#f0c46c"),(50,"#63a8ff"),(200,"#c28cff")]:
        fig.add_trace(go.Scatter(x=d.index,y=d.Close.ewm(span=period,adjust=False).mean(),name=f"EMA {period}",line={"width":1,"color":color}))
    if analysis.get("support") is not None:
        fig.add_hline(y=analysis["support"],line_dash="dot",line_color="#27bd8b",annotation_text="Support")
    if analysis.get("resistance") is not None:
        fig.add_hline(y=analysis["resistance"],line_dash="dot",line_color="#ef6572",annotation_text="Resistance")
    if analysis.get("trigger_price") is not None:
        fig.add_hline(y=analysis["trigger_price"],line_dash="dash",line_color="#f0c46c",annotation_text="Rejection trigger")
    fig.update_layout(template="plotly_dark",paper_bgcolor="#0b1220",plot_bgcolor="#111a2e",height=560,
                      margin=dict(l=10,r=10,t=30,b=10),xaxis_rangeslider_visible=False,
                      legend=dict(orientation="h",y=1.02))
    return fig

def show_btc_dashboard():
    st.title("₿ Trade-AI")
    st.caption("BTC/USD · Breakout + retest · Completed-candle signals · Manual execution only")
    c1,c2,c3=st.columns([1,1,2])
    interval=c1.selectbox("Analysis timeframe",INTERVALS,index=0,key="btc_interval")
    auto=c2.toggle("Automatic scan",value=True,key="btc_auto")
    c3.caption("When enabled, checks every 5 minutes while this Streamlit session is active.")
    if "last_scan" not in st.session_state: st.session_state.last_scan=0
    if auto and time.time()-st.session_state.last_scan >= 300:
        hits=scan_once()
        st.session_state.last_scan=time.time()
        if hits:
            for h in hits: st.toast(f'{h["side"]} BTC/USD · {h["interval"]} confirmed')
    try:
        quote=live_quote()
    except Exception:
        quote=None
    try:
        market=core.bitcoin_market()
    except Exception:
        market={}
    m1,m2,m3,m4,m5=st.columns(5)
    m1.metric("Live BTC price",USD(quote))
    m2.metric("24h change",PCT(market.get("change_24h_pct")))
    m3.metric("7d change",PCT(market.get("change_7d_pct")))
    m4.metric("24h high",USD(market.get("day_high")))
    m5.metric("24h low",USD(market.get("day_low")))
    df,a=load_btc(interval)
    status=a.get("status","WAIT")
    shown="SELL" if status=="SHORT" else status
    color={"BUY":"green","SELL":"red","WAIT":"orange","UNAVAILABLE":"gray"}.get(shown,"gray")
    st.markdown(f"### Signal: :{color}[{shown}]")
    st.write(a.get("reason","No analysis details available."))
    if a.get("last_candle_close_time"):
        stamp=datetime.fromtimestamp(a["last_candle_close_time"],timezone.utc).astimezone().strftime("%b %d, %Y %I:%M:%S %p")
        st.caption(f'{a.get("data_source")} · Candle closed {stamp} · {a.get("candle_age_minutes")} min old · DATA {a.get("data_status")}')
    if df is None or df.empty:
        st.warning("No candle data available right now.")
        return
    st.plotly_chart(chart_for(df,a),use_container_width=True,config={"displaylogo":False})
    k1,k2,k3,k4,k5=st.columns(5)
    k1.metric("Entry / trigger",USD(a.get("trigger_price") or a.get("entry")))
    k2.metric("Stop loss",USD(a.get("stop_loss")))
    k3.metric("Take profit 1",USD(a.get("take_profit_1")))
    k4.metric("Take profit 2",USD(a.get("take_profit_2")))
    k5.metric("Risk",f'{a.get("risk_pct","—")}%')
    q1,q2,q3,q4=st.columns(4)
    q1.metric("RSI 14",a.get("rsi14","—"))
    q2.metric("Volume ratio",f'{a.get("volume_ratio","—")}×')
    q3.metric("EMA trend","Bullish" if a.get("ema50",0)>a.get("ema200",0) else "Bearish")
    q4.metric("Support / resistance",f'{USD(a.get("support"))} / {USD(a.get("resistance"))}')
    st.subheader("Live continuation trigger")
    if status=="BUY":
        st.info(f'Wait for live price to break ABOVE the rejection candle high: {USD(a.get("trigger_price"))}.')
    elif status=="SHORT":
        st.info(f'Wait for live price to break BELOW the rejection candle low: {USD(a.get("trigger_price"))}.')
    else:
        st.caption("No confirmed rejection setup. Wait for a completed candle; do not anticipate.")
    with st.expander("Recent confirmed signals",expanded=False):
        con=core.db()
        rows=con.execute("SELECT side,interval,candle_time,close FROM signals WHERE symbol='BTC-USD' ORDER BY candle_time DESC LIMIT 20").fetchall()
        con.close()
        if rows:
            st.dataframe(pd.DataFrame(rows,columns=["Side","Timeframe","Candle time","Close"]),use_container_width=True,hide_index=True)
        else: st.write("No stored signals yet.")
    st.divider()
    show_position(a,interval)

def show_position(analysis,interval):
    st.subheader("Position monitor")
    p=core.bitcoin_position()
    if p.get("open"):
        alert=p.get("alert","HOLD")
        st.markdown(f'**{alert}** · {p.get("side")} · Entry {USD(p.get("entry"))} · Current {USD(p.get("price"))} · P/L {PCT(p.get("pnl_pct"))}')
        st.write(f'Stop {USD(p.get("stop_loss"))} · TP1 {USD(p.get("take_profit_1"))} · TP2 {USD(p.get("take_profit_2"))}')
        st.caption(p.get("reason",""))
        if st.button("Stop tracking position",type="secondary"):
            core.close_bitcoin_position()
            st.success("Tracking stopped. This does not close the exchange position.")
            st.rerun()
    else:
        st.write("No open position recorded.")
        if analysis.get("status") in ("BUY","SHORT"):
            with st.form("record_btc_position"):
                side="LONG" if analysis["status"]=="BUY" else "SHORT"
                st.write(f"Record this manually entered {side} trade.")
                fill=st.number_input("Your actual fill price (USD)",min_value=0.01,value=float(analysis.get("entry") or analysis.get("trigger_price") or 1),step=10.0)
                submitted=st.form_submit_button("I entered this trade")
                if submitted:
                    payload=core.BTCPositionInput(side=side,entry=fill,stop_loss=analysis.get("stop_loss"),
                        take_profit_1=analysis.get("take_profit_1"),take_profit_2=analysis.get("take_profit_2"),interval=interval)
                    core.open_bitcoin_position(payload)
                    st.success("Position recorded. Trade-AI will monitor it; no order was placed.")
                    st.rerun()

def show_news():
    st.subheader("Bitcoin news intelligence")
    st.caption("RSS headlines and article analysis. AI article analysis requires OPENAI_API_KEY; otherwise the engine labels heuristic fallback.")
    if st.button("Refresh news",key="refresh_news"):
        with st.spinner("Refreshing feeds and updating outcomes..."):
            try:
                core.update_news_outcomes()
                core.ingest_bitcoin_news(limit=12)
                st.success("News refreshed.")
            except Exception as exc: st.error(str(exc))
    con=core.db()
    rows=con.execute("SELECT title,url,source,category,summary,published,analysis_json,baseline_price,outcome_1h,outcome_4h,outcome_24h,outcome_7d,label_24h FROM btc_news ORDER BY published DESC LIMIT 25").fetchall()
    con.close()
    if not rows:
        st.info("No saved news yet. Tap Refresh news to load articles.")
        return
    for row in rows:
        title,url,source,category,summary,published,raw,baseline,*outcomes=row
        try: analysis=json.loads(raw or "{}")
        except Exception: analysis={}
        with st.expander(f'{analysis.get("direction","NEUTRAL")} · {title}'):
            st.caption(f'{source} · {category or "news"} · {datetime.fromtimestamp(published,timezone.utc).astimezone().strftime("%b %d %I:%M %p") if published else "date unavailable"}')
            st.write(analysis.get("summary") or summary or "No summary.")
            st.write("Impact:",analysis.get("impact","—"),"· Confidence:",analysis.get("confidence","—"),"· Status:",analysis.get("confirmed_status","UNVERIFIED"))
            if analysis.get("market_mechanism"): st.write(analysis["market_mechanism"])
            for label,key in [("Bullish factors","bullish_factors"),("Bearish factors","bearish_factors"),("What to watch","what_to_watch")]:
                vals=analysis.get(key) or []
                if vals: st.write(label+": "+" · ".join(vals))
            if analysis.get("invalidation"): st.write("Invalidation:",analysis["invalidation"])
            st.link_button("Open article",url)
            st.caption(f'Outcomes (price reaction): 1h {PCT(outcomes[0])} · 4h {PCT(outcomes[1])} · 24h {PCT(outcomes[2])} · 7d {PCT(outcomes[3])} · 24h label {outcomes[4] or "pending"}')

def show_ym():
    st.subheader("YM breakout + retest (read-only)")
    st.caption("Market data may be delayed. No order execution.")
    try:
        if core.projectx_client() is not None:
            df,contract=core.get_projectx_ym_history()
            source="ProjectX simulated data"
        else:
            df=core.get_history("YM=F","5m")
            contract=None
            source="Yahoo Finance · delayed/coverage not guaranteed"
        if df is None or df.empty:
            st.warning("No YM candles available.")
            return
        bars=[{"open":float(r.Open),"high":float(r.High),"low":float(r.Low),"close":float(r.Close)} for _,r in df.tail(250).iterrows()]
        result=find_breakout_retest(bars,StrategyConfig(symbol="YM",timeframe="5m"))
        result["data_source"]=source
        st.write(result.get("reason",""))
        st.json(result)
        if contract: st.caption("Active contract: "+str(contract.get("name")))
        if st.button("Run 60-day YM backtest"):
            with st.spinner("Running historical simulation..."):
                bars2=[{"time":int(i.timestamp()),"open":float(r.Open),"high":float(r.High),"low":float(r.Low),"close":float(r.Close)} for i,r in df.tail(60*78).iterrows()]
                bt=run_ym_backtest(bars2,StrategyConfig(symbol="YM",timeframe="5m"))
                st.json(bt)
    except Exception as exc:
        st.error(f"YM analysis unavailable: {exc}")

def show_market_context():
    st.subheader("Market sentiment")
    try:
        sentiment=core.bitcoin_sentiment()
        fg=sentiment.get("fear_greed")
        x,y=st.columns(2)
        x.metric("Fear & Greed",f'{fg.get("value")} · {fg.get("classification")}' if fg else "Unavailable")
        y.metric("BTC dominance",f'{sentiment.get("btc_dominance_pct")}% ' if sentiment.get("btc_dominance_pct") is not None else "Unavailable")
    except Exception as exc: st.warning(f"Sentiment unavailable: {exc}")
    try:
        status=core.news_status_payload()
        st.caption(f'News records: {status["article_count"]} · Matured 24h outcomes: {status["matured_outcomes"]} · OpenAI configured: {status["ai_configured"]} · Trained outcome model: {status["trained_model_exists"]}')
        if st.button("Train news outcome model"):
            with st.spinner("Training from matured historical outcomes..."):
                con=core.db()
                rows=con.execute("SELECT title,summary,article_text,label_24h FROM btc_news WHERE label_24h IS NOT NULL").fetchall()
                con.close()
                samples=[{"text":" ".join([r[0] or "",r[1] or "",r[2] or ""]),"label":r[3]} for r in rows]
                st.json(core.train_outcome_model(samples,core.NEWS_MODEL_PATH))
    except Exception as exc: st.warning(f"News model status unavailable: {exc}")

@st.fragment(run_every="60s")
def btc_dashboard_fragment():
    show_btc_dashboard()

tabs=st.tabs(["Bitcoin dashboard","News intelligence","Market sentiment","YM tools"])
with tabs[0]:
    btc_dashboard_fragment()
with tabs[1]:
    show_news()
with tabs[2]:
    show_market_context()
with tabs[3]:
    show_ym()
