import asyncio, json, os, sqlite3, time, smtplib, threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import yfinance as yf
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from strategy_engine import StrategyConfig, find_breakout_retest, public_defaults
from btc_spot_engine import analyze_btc_spot
from news_intelligence import fetch_news, fetch_article_text, ai_analyze, train_outcome_model, predict_outcome_model
from backtest_engine import run_ym_backtest
from projectx_readonly import ProjectXReadOnly, ProjectXError
from dotenv import load_dotenv

load_dotenv()  # Load local .env; .env is gitignored and must never be committed.

BASE=Path(__file__).parent
DB=os.getenv('DATABASE_PATH','trade_ai.db')
SYMBOLS=[x.strip() for x in os.getenv('SCAN_SYMBOLS','BTC-USD').split(',') if x.strip()]
INTERVALS=[x.strip() for x in os.getenv('SCAN_INTERVALS','15m,1h,4h,1d').split(',') if x.strip()]
SCAN_SECONDS=max(30,int(os.getenv('SCAN_SECONDS','300')))
VAPID_PUBLIC=os.getenv('VAPID_PUBLIC_KEY','')
VAPID_PRIVATE=os.getenv('VAPID_PRIVATE_KEY','')
VAPID_EMAIL=os.getenv('VAPID_CLAIMS_EMAIL','mailto:admin@example.com')
PX_CLIENT=None


def projectx_client():
    global PX_CLIENT
    if not os.getenv('PROJECTX_USERNAME') or not os.getenv('PROJECTX_API_KEY'):
        return None
    if PX_CLIENT is None:
        PX_CLIENT=ProjectXReadOnly(live=False)
        PX_CLIENT.login()
    return PX_CLIENT


def get_projectx_ym_history():
    client=projectx_client()
    if client is None:
        return None, None
    contracts=client.search_ym_contracts()
    active=[c for c in contracts if c.get('activeContract') and str(c.get('name','')).startswith('YM')]
    if len(active)!=1:
        raise ProjectXError(f'Expected exactly one active YM mini contract; found {len(active)}. Refusing ambiguous contract selection.')
    contract=active[0]
    bars=client.retrieve_5m_bars(contract['id'],limit=2000)
    if not bars:
        raise ProjectXError('ProjectX returned no completed YM 5-minute bars.')
    frame=pd.DataFrame([{'Open':float(b['o']),'High':float(b['h']),'Low':float(b['l']),'Close':float(b['c']),'Volume':float(b.get('v',0))} for b in bars],
                       index=pd.to_datetime([b['t'] for b in bars],utc=True))
    return frame.sort_index(), contract


class BTCPositionInput(BaseModel):
    side: str
    entry: float
    stop_loss: Optional[float] = None
    take_profit_1: Optional[float] = None
    take_profit_2: Optional[float] = None
    interval: str = '4h'


def db():
    con=sqlite3.connect(DB)
    con.execute('CREATE TABLE IF NOT EXISTS signals (symbol TEXT, interval TEXT, side TEXT, candle_time INTEGER, close REAL, created_at INTEGER, PRIMARY KEY(symbol,interval,candle_time))')
    con.execute('CREATE TABLE IF NOT EXISTS subscriptions (endpoint TEXT PRIMARY KEY, data TEXT NOT NULL)')
    con.execute('CREATE TABLE IF NOT EXISTS btc_position (id INTEGER PRIMARY KEY CHECK(id=1), side TEXT NOT NULL, entry REAL NOT NULL, stop REAL, tp1 REAL, tp2 REAL, interval TEXT, opened_at INTEGER NOT NULL, status TEXT NOT NULL)')
    con.execute('CREATE TABLE IF NOT EXISTS position_alert_state (id INTEGER PRIMARY KEY CHECK(id=1), alert TEXT NOT NULL)')
    con.execute('''CREATE TABLE IF NOT EXISTS btc_news (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL, source TEXT NOT NULL,
        category TEXT, summary TEXT, article_text TEXT, published INTEGER, fetched_at INTEGER,
        baseline_price REAL, analysis_json TEXT, outcome_1h REAL, outcome_4h REAL,
        outcome_24h REAL, outcome_7d REAL, label_24h TEXT)''')
    con.commit()
    return con


# Shared in-process cache: analysis, chart, market stats, and position checks reuse
# the same downloaded candles instead of repeatedly hitting Yahoo Finance.
_HISTORY_CACHE = {}
_HISTORY_LOCK = threading.RLock()
_HISTORY_TTL = {'1m':30, '2m':30, '5m':45, '15m':60, '30m':90, '60m':120,
                '1h':120, '4h':240, '90m':120, '1d':600}
_YAHOO_BACKOFF_UNTIL = 0.0
_YAHOO_BACKOFF_SECONDS = 60

def get_coinbase_history(interval:str):
    """Fetch completed BTC-USD candles from Coinbase Exchange public market data."""
    import urllib.parse, urllib.request
    durations={'15m':900,'1h':3600,'4h':14400,'1d':86400}
    if interval not in durations:
        raise ValueError(f'Unsupported Coinbase BTC interval: {interval}')
    now=int(time.time())
    cache_key=('COINBASE','BTC-USD',interval)
    with _HISTORY_LOCK:
        cached=_HISTORY_CACHE.get(cache_key)
        if cached and time.monotonic()-cached['fetched_at'] < 60:
            return cached['data'].copy()

    # Coinbase offers 15m, 1h and 1d candles. Build 4h bars from 1h bars.
    source_granularity=3600 if interval=='4h' else durations[interval]
    required=900 if interval=='4h' else 300
    end_ts=(now//source_granularity)*source_granularity
    start_ts=end_ts-required*source_granularity
    rows=[]
    cursor=start_ts
    while cursor < end_ts:
        chunk_end=min(end_ts,cursor+299*source_granularity)
        params=urllib.parse.urlencode({
            'granularity':source_granularity,
            'start':datetime.fromtimestamp(cursor,timezone.utc).isoformat().replace('+00:00','Z'),
            'end':datetime.fromtimestamp(chunk_end,timezone.utc).isoformat().replace('+00:00','Z')
        })
        url='https://api.exchange.coinbase.com/products/BTC-USD/candles?'+params
        req=urllib.request.Request(url,headers={'Accept':'application/json','User-Agent':'TradeAI/1.0'})
        with urllib.request.urlopen(req,timeout=12) as response:
            batch=json.loads(response.read().decode())
        if not isinstance(batch,list):
            raise ValueError('Coinbase returned an invalid candle response.')
        rows.extend(batch)
        cursor=chunk_end

    if not rows:
        if cached:
            return cached['data'].copy()
        return pd.DataFrame()
    frame=pd.DataFrame(rows,columns=['time','Low','High','Open','Close','Volume'])
    frame=frame.drop_duplicates(subset=['time']).sort_values('time')
    frame.index=pd.to_datetime(frame.pop('time'),unit='s',utc=True)
    frame=frame.astype(float)
    # Exclude the currently forming source candle.
    frame=frame[frame.index.astype('int64')//10**9 + source_granularity <= now]
    if interval=='4h':
        frame=frame.resample('4h',label='left',closed='left').agg({
            'Open':'first','High':'max','Low':'min','Close':'last','Volume':'sum'
        }).dropna(subset=['Open','High','Low','Close'])
        frame=frame[frame.index.astype('int64')//10**9 + 14400 <= now]
    frame=frame.dropna(subset=['Open','High','Low','Close']).tail(300)
    with _HISTORY_LOCK:
        _HISTORY_CACHE[cache_key]={'data':frame.copy(),'fetched_at':time.monotonic()}
    return frame.copy()


def get_history(symbol:str, interval:str, period:Optional[str]=None):
    if symbol == 'BTC-USD' and interval in ('15m','1h','4h','1d'):
        return get_coinbase_history(interval)
    global _YAHOO_BACKOFF_UNTIL, _YAHOO_BACKOFF_SECONDS
    requested_period = period
    periods={'1m':'5d','2m':'5d','5m':'60d','15m':'60d','30m':'60d','60m':'60d','1h':'60d','4h':'180d','90m':'60d','1d':'2y'}
    actual_period = requested_period or periods.get(interval,'60d')
    key=(symbol,interval,actual_period)
    now_mono=time.monotonic()
    ttl=_HISTORY_TTL.get(interval,120)
    with _HISTORY_LOCK:
        cached=_HISTORY_CACHE.get(key)
        if cached and now_mono-cached['fetched_at'] < ttl:
            return cached['data'].copy()
        if now_mono < _YAHOO_BACKOFF_UNTIL:
            if cached:
                print(f"Yahoo Finance cooldown active; serving cached {symbol} {interval} candles.")
                return cached['data'].copy()
            print(f"Yahoo Finance cooldown active; no cached {symbol} {interval} candles available. Returning empty data without failing the app.")
            return pd.DataFrame()
        try:
            base_interval='60m' if interval in ('1h','4h') else interval
            ticker=yf.Ticker(symbol)
            df=ticker.history(period=actual_period,interval=base_interval,auto_adjust=False)
            if df is None or df.empty:
                if cached: return cached['data'].copy()
                return pd.DataFrame()
            df=df.dropna(subset=['Open','High','Low','Close']).copy()
            now=pd.Timestamp.now(tz='UTC')
            df.index=pd.to_datetime(df.index,utc=True)
            if interval=='4h':
                df=df.resample('4h',label='left',closed='left').agg({'Open':'first','High':'max','Low':'min','Close':'last','Volume':'sum'}).dropna(subset=['Open','High','Low','Close'])
            durations={'1m':60,'2m':120,'5m':300,'15m':900,'30m':1800,'60m':3600,'1h':3600,'4h':14400,'90m':5400,'1d':86400}
            dur=durations.get(interval,3600)
            if interval!='1d': df=df[df.index + pd.to_timedelta(dur,unit='s') <= now]
            else: df=df[df.index.date < now.date()]
            _HISTORY_CACHE[key]={'data':df.copy(),'fetched_at':time.monotonic()}
            _YAHOO_BACKOFF_SECONDS=60
            _YAHOO_BACKOFF_UNTIL=0.0
            return df
        except Exception as exc:
            message=str(exc).lower()
            if any(term in message for term in ('rate limit','too many requests','429')):
                delay = _YAHOO_BACKOFF_SECONDS
                _YAHOO_BACKOFF_UNTIL=time.monotonic()+delay
                _YAHOO_BACKOFF_SECONDS=min(_YAHOO_BACKOFF_SECONDS*2,900)
                print(f"Yahoo Finance rate limit detected; pausing requests for {delay} seconds.")
                if cached:
                    print(f"Serving stale cached {symbol} {interval} candles during Yahoo cooldown.")
                    return cached['data'].copy()
                print(f"No cached {symbol} {interval} candles available; returning empty data without failing the app.")
                return pd.DataFrame()
            if cached:
                print(f"Yahoo Finance request failed; serving stale cached {symbol} {interval} candles: {exc}")
                return cached['data'].copy()
            raise


def utbot(df:pd.DataFrame,key=1.0,atr_period=10):
    if len(df)<atr_period+3: return [],[]
    high,low,close=df.High,df.Low,df.Close
    prev=close.shift(1)
    tr=pd.concat([(high-low),(high-prev).abs(),(low-prev).abs()],axis=1).max(axis=1)
    atr=tr.ewm(alpha=1/atr_period,adjust=False,min_periods=atr_period).mean()
    loss=key*atr; stop=[]; pos=0; last=0.0; signals=[]; stops=[]
    values=close.to_numpy(); losses=loss.to_numpy(); times=(df.index.view('int64')//10**9).to_numpy()
    for i,src in enumerate(values):
        nloss=losses[i]
        if not np.isfinite(nloss): stop.append(np.nan); continue
        prevsrc=values[i-1] if i else src
        if src>last and prevsrc>last: last=max(last,src-nloss)
        elif src<last and prevsrc<last: last=min(last,src+nloss)
        else: last=src-nloss if src>last else src+nloss
        oldpos=pos
        if i and values[i-1] < (stop[i-1] if i-1<len(stop) and np.isfinite(stop[i-1]) else 0) and src>last: pos=1
        elif i and values[i-1] > (stop[i-1] if i-1<len(stop) and np.isfinite(stop[i-1]) else 0) and src<last: pos=-1
        stop.append(last)
        if i and np.isfinite(stop[i-1]):
            buy=(src>last and values[i-1]<=stop[i-1])
            sell=(src<last and values[i-1]>=stop[i-1])
            if buy or sell:
                side='BUY' if buy else 'SELL'
                # Independent confirmation: 20 EMA slope/direction and RSI regime.
                ema=close.ewm(span=20,adjust=False).mean()
                rsi_series=_rsi(close,14)
                e=float(ema.iloc[i]); eprev=float(ema.iloc[i-1]); r=float(rsi_series.iloc[i])
                confirmed=(src>e and e>eprev and r>=50) if buy else (src<e and e<eprev and r<=50)
                if confirmed: signals.append({'side':side,'time':int(times[i]),'close':float(src),'confirmation':'EMA20 trend + RSI14'})
        stops.append({'time':int(times[i]),'value':float(last)})
    return signals,stops


def _rsi(close,period=14):
    delta=close.diff(); gain=delta.clip(lower=0).ewm(alpha=1/period,adjust=False,min_periods=period).mean(); loss=(-delta.clip(upper=0)).ewm(alpha=1/period,adjust=False,min_periods=period).mean(); rs=gain/loss.replace(0,np.nan); return 100-(100/(1+rs))


def store_signal(symbol,interval,sig):
    con=db(); cur=con.execute('INSERT OR IGNORE INTO signals VALUES (?,?,?,?,?,?)',(symbol,interval,sig['side'],sig['time'],sig['close'],int(time.time()))); con.commit(); added=cur.rowcount==1; con.close(); return added


def send_push(payload):
    if not (VAPID_PUBLIC and VAPID_PRIVATE): return
    try:
        from pywebpush import webpush, WebPushException
        con=db(); rows=con.execute('SELECT endpoint,data FROM subscriptions').fetchall(); con.close()
        for endpoint,data in rows:
            try: webpush(subscription_info=json.loads(data),data=json.dumps(payload),vapid_private_key=VAPID_PRIVATE,vapid_claims={'sub':VAPID_EMAIL})
            except Exception as exc:
                if '410' in str(exc) or '404' in str(exc):
                    con=db(); con.execute('DELETE FROM subscriptions WHERE endpoint=?',(endpoint,)); con.commit(); con.close()
    except Exception as exc: print('Push delivery error:',exc)


def send_email_alert(subject: str, body: str):
    recipient=os.getenv('ALERT_EMAIL_TO','')
    sender=os.getenv('ALERT_EMAIL_FROM','')
    host=os.getenv('SMTP_HOST','')
    username=os.getenv('SMTP_USER','')
    password=os.getenv('SMTP_PASSWORD','')
    if not all((recipient,sender,host,username,password)):
        return
    try:
        message=EmailMessage()
        message['Subject']=subject
        message['From']=sender
        message['To']=recipient
        message.set_content(body)
        port=int(os.getenv('SMTP_PORT','587'))
        with smtplib.SMTP(host,port,timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(username,password)
            server.send_message(message)
    except Exception as exc:
        print('Email alert delivery error:',exc)


async def scan_loop():
    while True:
        for symbol in SYMBOLS:
            for interval in INTERVALS:
                try:
                    df=await asyncio.to_thread(get_history,symbol,interval)
                    if symbol == 'BTC-USD':
                        analysis=analyze_btc_spot(df, interval)
                        if analysis.get('status') in ('BUY','SHORT'):
                            sig={'side':analysis['status'],'time':int(df.index[-1].timestamp()),'close':float(df['Close'].iloc[-1])}
                            freshness={'15m':1800,'1h':7200,'4h':28800,'1d':172800}.get(interval,28800)
                            if int(time.time())-sig['time'] <= freshness and store_signal(symbol,interval,sig):
                                if sig['side']=='BUY':
                                    details="Entry {:.2f}, SL {:.2f}, TP1 {:.2f}, TP2 {:.2f}".format(analysis['entry'],analysis['stop_loss'],analysis['take_profit_1'],analysis['take_profit_2'])
                                else:
                                    details="Confirmed bearish breakdown/retest short setup. Entry {:.2f}, SL {:.2f}, TP1 {:.2f}, TP2 {:.2f}".format(analysis['entry'],analysis['stop_loss'],analysis['take_profit_1'],analysis['take_profit_2'])
                                send_push({'title':('LONG' if sig['side']=='BUY' else 'SHORT')+' · BTC/USD','body':interval+': '+details,'tag':symbol+'-'+interval+'-'+str(sig['time']),'url':'/?symbol=BTC-USD&interval='+interval})
                                send_email_alert(('LONG' if sig['side']=='BUY' else 'SHORT')+' · Bitcoin ('+interval+')', details+'\n\n'+analysis.get('reason','')+'\n\nTrade-AI is signal-only; no order was placed.')
                    else:
                        signals,_=utbot(df)
                        if signals:
                            sig=signals[-1]
                            freshness={'15m':1800,'1h':7200,'4h':28800,'1d':172800}.get(interval,7200)
                            if int(time.time())-sig['time'] <= freshness and store_signal(symbol,interval,sig):
                                send_push({'title':f"{sig['side']} · {symbol}",'body':f"{interval} candle closed at {sig['close']:.5f}. UT Bot + EMA/RSI confirmation.",'tag':f"{symbol}-{interval}-{sig['time']}",'url':f"/?symbol={symbol}&interval={interval}"})
                except Exception as exc: print(f'Scan failed {symbol} {interval}:',exc)
        try:
            await asyncio.to_thread(update_news_outcomes)
            global _last_news_scan
            if int(time.time())-_last_news_scan >= 900:
                try:
                    con=db()
                    existing_news=con.execute('SELECT COUNT(*) FROM btc_news').fetchone()[0]
                    con.close()
                    # First run imports a larger RSS sample for historical 24h outcome backfill.
                    await asyncio.to_thread(ingest_bitcoin_news,limit=25 if existing_news==0 else 8)
                    await asyncio.to_thread(update_news_outcomes)
                except Exception as news_exc: print('News intelligence scan failed:',news_exc)
                _last_news_scan=int(time.time())
        except Exception as news_exc:
            print('News outcome update failed:',news_exc)
        try:
            position=bitcoin_position()
            if position.get('open'):
                alert=position.get('alert','HOLD')
                con=db()
                previous=con.execute('SELECT alert FROM position_alert_state WHERE id=1').fetchone()
                last=previous[0] if previous else None
                if alert != last:
                    con.execute('INSERT OR REPLACE INTO position_alert_state(id,alert) VALUES(1,?)',(alert,))
                    con.commit()
                    if alert in ('SL HIT','TP HIT','WARNING!','CAUTION!'):
                        message=position.get('side','')+' BTC position: '+alert+' · '+position.get('reason','')
                        send_push({'title':alert+' · BTC position','body':message,'tag':'btc-position-'+alert,'url':'/'})
                        send_email_alert(alert+' · BTC position',message+'\n\nTrade-AI does not close or execute orders.')
                con.close()
        except Exception as exc:
            print('BTC position monitor failed:',exc)
        await asyncio.sleep(SCAN_SECONDS)

ENABLE_BACKGROUND_SCAN=os.getenv('ENABLE_BACKGROUND_SCAN','true').lower() in ('1','true','yes')

@asynccontextmanager
async def lifespan(app:FastAPI):
    task = asyncio.create_task(scan_loop()) if ENABLE_BACKGROUND_SCAN else None
    if task is None:
        print('Background market scanner disabled; on-demand analysis remains available.')
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

app=FastAPI(title='Trade AI',lifespan=lifespan)
app.mount('/static',StaticFiles(directory=BASE/'static'),name='static')

@app.get('/')
def home(): return FileResponse(BASE/'static'/'index.html')
@app.get('/sw.js')
def service_worker(): return FileResponse(BASE/'static'/'sw.js',media_type='application/javascript',headers={'Service-Worker-Allowed':'/'})
@app.get('/manifest.webmanifest')
def manifest(): return FileResponse(BASE/'static'/'manifest.webmanifest',media_type='application/manifest+json')
@app.get('/icon.svg')
def icon(): return FileResponse(BASE/'static'/'icon.svg',media_type='image/svg+xml')
@app.get('/api/health')
def health(): return {'ok':True,'symbols':SYMBOLS,'intervals':INTERVALS,'push_configured':bool(VAPID_PUBLIC and VAPID_PRIVATE),'email_configured':bool(os.getenv('ALERT_EMAIL_TO') and os.getenv('ALERT_EMAIL_FROM') and os.getenv('SMTP_HOST') and os.getenv('SMTP_USER') and os.getenv('SMTP_PASSWORD'))}
@app.get('/api/candles')
def candles(symbol:str='SPY',interval:str='15m'):
    try:
        if symbol=='YM=F' and interval=='5m' and projectx_client() is not None:
            df, _ = get_projectx_ym_history()
        else:
            df=get_history(symbol,interval)
        if df.empty: return {'candles':[],'stops':[],'error':'No completed candles returned by Yahoo Finance for this symbol/interval.'}
        _,stops=utbot(df) if symbol != 'BTC-USD' else ([],[])
        data=[{'time':int(i.timestamp()),'open':float(r.Open),'high':float(r.High),'low':float(r.Low),'close':float(r.Close),'volume':float(r.Volume) if pd.notna(r.Volume) else 0.0} for i,r in df.tail(500).iterrows()]
        return {'candles':data,'stops':[x for x in stops if x['time']>=data[0]['time']]}
    except Exception as exc: raise HTTPException(502,str(exc))
@app.get('/api/signals')
def signals(symbol:str='SPY',interval:str='15m'):
    con=db(); rows=con.execute('SELECT side,candle_time,close FROM signals WHERE symbol=? AND interval=? ORDER BY candle_time DESC LIMIT 30',(symbol,interval)).fetchall(); con.close()
    return {'signals':[{'side':r[0],'time':r[1],'close':r[2]} for r in rows]}
@app.get('/api/push/public-key')
def push_key(): return {'publicKey':VAPID_PUBLIC or None}
@app.post('/api/push/subscribe')
async def subscribe(request:Request):
    data=await request.json(); endpoint=data.get('endpoint')
    if not endpoint: raise HTTPException(400,'Invalid push subscription')
    con=db(); con.execute('INSERT OR REPLACE INTO subscriptions(endpoint,data) VALUES (?,?)',(endpoint,json.dumps(data))); con.commit(); con.close(); return {'ok':True}


@app.get('/api/strategy/ym')
def ym_strategy():
    """Read-only YM breakout/retest analysis from completed 5-minute candles."""
    try:
        projectx = projectx_client()
        if projectx is not None:
            df, contract = get_projectx_ym_history()
            source = 'ProjectX TopstepX API · simulated data'
        else:
            df = get_history('YM=F', '5m')
            contract = None
            source = 'Yahoo Finance · delayed/coverage not guaranteed'
        if df is None or df.empty:
            return {'status': 'UNAVAILABLE', 'reason': 'No completed YM 5-minute candles returned by the configured data provider.', 'execution_enabled': False}
        bars = [{'open': float(r.Open), 'high': float(r.High), 'low': float(r.Low), 'close': float(r.Close)}
                for _, r in df.tail(250).iterrows()]
        result = find_breakout_retest(bars, StrategyConfig(symbol='YM', timeframe='5m'))
        result['data_source'] = source
        if contract:
            result['contract'] = {'name': contract.get('name'), 'id': contract.get('id'), 'tickSize': contract.get('tickSize'), 'tickValue': contract.get('tickValue')}
        result['execution_enabled'] = False
        return result
    except Exception as exc:
        raise HTTPException(502, f'YM strategy analysis unavailable: {exc}')


@app.get('/api/strategy/config')
def strategy_config():
    return public_defaults()


@app.get('/api/projectx/status')
def projectx_status():
    """Local read-only connection check; never returns credentials or session tokens."""
    if not os.getenv('PROJECTX_USERNAME') or not os.getenv('PROJECTX_API_KEY'):
        return {'configured': False, 'message': 'ProjectX credentials are not configured on this computer.'}
    try:
        client=projectx_client()
        data=client.connection_check()
        return {'configured': True, **data}
    except Exception as exc:
        return {'configured': True, 'authenticated': False, 'error': str(exc)}


@app.get('/api/backtest/ym')
def ym_backtest(days: int = 60):
    """Historical YM breakout/retest backtest. Simulation only; no order routes."""
    if days < 5 or days > 60:
        raise HTTPException(400, 'days must be between 5 and 60; 5-minute Yahoo history is limited')
    try:
        if projectx_client() is not None:
            df, _ = get_projectx_ym_history()
            source = 'ProjectX TopstepX API · simulated data'
        else:
            df = get_history('YM=F', '5m', period='60d')
            source = 'Yahoo Finance · delayed/coverage not guaranteed'
        if df is None or df.empty:
            return {'status': 'UNAVAILABLE', 'reason': 'No completed YM candles available.', 'execution_enabled': False}
        df = df.tail(min(days * 78, 10000))
        bars = [{'time': int(i.timestamp()), 'open': float(r.Open), 'high': float(r.High),
                 'low': float(r.Low), 'close': float(r.Close)} for i, r in df.iterrows()]
        result = run_ym_backtest(bars, StrategyConfig(symbol='YM', timeframe='5m'))
        result['data_source'] = source
        result['execution_enabled'] = False
        return result
    except Exception as exc:
        raise HTTPException(502, f'YM backtest unavailable: {exc}')



@app.get('/api/bitcoin/position')
def bitcoin_position():
    con=db()
    row=con.execute("SELECT side,entry,stop,tp1,tp2,interval,opened_at,status FROM btc_position WHERE id=1").fetchone()
    if not row or row[7] != 'OPEN':
        con.close()
        return {'open':False}
    side,entry,stop,tp1,tp2,interval,opened_at,status=row
    try:
        hourly=get_history('BTC-USD','1h',period='5d')
        price=float(hourly['Close'].iloc[-1]) if not hourly.empty else entry
    except Exception:
        price=entry
    pnl_pct=((price-entry)/entry*100) if side=='LONG' else ((entry-price)/entry*100)
    alert='HOLD'
    reason='Position is open. Continue monitoring your stop-loss and take-profit.'

    # Reached risk/target levels take priority over signal warnings.
    stop_hit=stop is not None and ((side=='LONG' and price<=stop) or (side=='SHORT' and price>=stop))
    tp_hit=((tp1 is not None and ((side=='LONG' and price>=tp1) or (side=='SHORT' and price<=tp1))) or
            (tp2 is not None and ((side=='LONG' and price>=tp2) or (side=='SHORT' and price<=tp2))))
    if stop_hit:
        alert='SL HIT'
        reason='Your recorded stop-loss level has been reached or crossed. Review your position manually.'
    elif tp_hit:
        alert='TP HIT'
        reason='A recorded take-profit target has been reached. Review your position and planned exit manually.'
    else:
        # Opposing confirmed breakout/retest warns the trader; it does not close anything.
        try:
            signal_interval=interval if interval in ('15m','1h','4h','1d') else '4h'
            signal_df=get_history('BTC-USD',signal_interval)
            opposing=analyze_btc_spot(signal_df,signal_interval) if signal_df is not None and not signal_df.empty else {'status':'WAIT'}
            opposite_confirmed=(side=='LONG' and opposing.get('status')=='SHORT') or (side=='SHORT' and opposing.get('status')=='BUY')
            if opposite_confirmed:
                alert='WARNING!'
                reason='A confirmed opposite breakout-and-retest signal appeared on your position timeframe. Review the trade; no order was placed.'
        except Exception as exc:
            print('Opposing BTC signal check failed:',exc)

        # CAUTION is based only on proximity to the recorded stop.
        if alert=='HOLD' and stop is not None and abs(price-stop)/price <= 0.04:
            alert='CAUTION!'
            reason='Current price is within 4% of your recorded stop-loss.'

    con.close()
    return {'open':True,'side':side,'entry':entry,'stop_loss':stop,'take_profit_1':tp1,'take_profit_2':tp2,
            'interval':interval,'opened_at':opened_at,'price':round(price,2),'pnl_pct':round(pnl_pct,2),
            'alert':alert,'reason':reason,'execution_enabled':False}


@app.post('/api/bitcoin/position')
def open_bitcoin_position(payload: BTCPositionInput):
    side=payload.side.upper()
    if side not in ('LONG','SHORT'):
        raise HTTPException(400,'side must be LONG or SHORT')
    if payload.entry <= 0:
        raise HTTPException(400,'entry must be greater than zero')
    if side=='LONG':
        if payload.stop_loss is not None and payload.stop_loss >= payload.entry:
            raise HTTPException(400,'For a LONG, stop loss must be below entry.')
        if payload.take_profit_1 is not None and payload.take_profit_1 <= payload.entry:
            raise HTTPException(400,'For a LONG, take profit must be above entry.')
    else:
        if payload.stop_loss is not None and payload.stop_loss <= payload.entry:
            raise HTTPException(400,'For a SHORT, stop loss must be above entry.')
        if payload.take_profit_1 is not None and payload.take_profit_1 >= payload.entry:
            raise HTTPException(400,'For a SHORT, take profit must be below entry.')
    con=db()
    con.execute("INSERT OR REPLACE INTO btc_position(id,side,entry,stop,tp1,tp2,interval,opened_at,status) VALUES(1,?,?,?,?,?,?,?,'OPEN')",
                (side,payload.entry,payload.stop_loss,payload.take_profit_1,payload.take_profit_2,payload.interval,int(time.time())))
    con.commit()
    con.close()
    return {'ok':True,'message':'Position recorded. Trade-AI will monitor it; no order was placed.'}


@app.post('/api/bitcoin/position/close')
def close_bitcoin_position():
    con=db()
    con.execute("UPDATE btc_position SET status='CLOSED' WHERE id=1 AND status='OPEN'")
    con.commit()
    con.close()
    return {'ok':True,'message':'Position tracking closed. This does not close an exchange position.'}


NEWS_MODEL_PATH=os.getenv('NEWS_MODEL_PATH','/var/data/btc_news_model.joblib' if DB.startswith('/var/data/') else str(BASE/'data'/'btc_news_model.joblib'))
_last_news_scan=0

def current_btc_price():
    frame=get_history('BTC-USD','1h',period='5d')
    if frame is None or frame.empty: return None
    return float(frame['Close'].iloc[-1])

def historical_hourly_close(frame, target_ts, mode='before'):
    """Return the last completed hourly close before target, or first close at/after target."""
    if frame is None or frame.empty: return None
    # Hourly index is candle-open time; a candle is complete one hour after its index.
    target_open = float(target_ts) - 3600
    if mode == 'before':
        pos = int(frame.index.searchsorted(pd.Timestamp(target_open, unit='s', tz='UTC'), side='right')) - 1
    else:
        pos = int(frame.index.searchsorted(pd.Timestamp(target_open, unit='s', tz='UTC'), side='left'))
    if pos < 0 or pos >= len(frame): return None
    candle_open = frame.index[pos].timestamp()
    candle_close = candle_open + 3600
    if mode == 'before' and candle_close > target_ts + 1: return None
    if mode != 'before' and candle_close < target_ts: return None
    return float(frame['Close'].iloc[pos])

def ingest_bitcoin_news(limit=8):
    try: hourly=get_history('BTC-USD','1h',period='60d')
    except Exception: hourly=None
    found=fetch_news(limit=limit)
    con=db(); inserted=0
    for article in found:
        if con.execute('SELECT 1 FROM btc_news WHERE id=?',(article['id'],)).fetchone(): continue
        published=int(article['published'])
        baseline=historical_hourly_close(hourly,published,'before')
        body=fetch_article_text(article['url'])
        analysis=ai_analyze(article,body)
        model_prediction=predict_outcome_model((article.get('title','')+' '+body)[:12000],NEWS_MODEL_PATH)
        if model_prediction: analysis['historical_model']=model_prediction
        con.execute('''INSERT OR IGNORE INTO btc_news
            (id,title,url,source,category,summary,article_text,published,fetched_at,baseline_price,analysis_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
            (article['id'],article['title'],article['url'],article['source'],article.get('category'),
             article.get('summary',''),body,published,int(time.time()),baseline,
             json.dumps(analysis,ensure_ascii=False)))
        inserted+=1
    con.commit(); con.close()
    return {'fetched':len(found),'inserted':inserted,'ai_configured':bool(os.getenv('OPENAI_API_KEY'))}

def update_news_outcomes(price=None):
    """Backfill actual BTC returns from the last completed candle before publication to each horizon."""
    try: hourly=get_history('BTC-USD','1h',period='60d')
    except Exception: return 0
    if hourly is None or hourly.empty: return 0
    horizons={'outcome_1h':3600,'outcome_4h':14400,'outcome_24h':86400,'outcome_7d':604800}
    con=db()
    rows=con.execute('SELECT id,published,baseline_price,outcome_1h,outcome_4h,outcome_24h,outcome_7d FROM btc_news').fetchall()
    updated=0
    for row in rows:
        article_id,published,baseline,*values=row
        if not published: continue
        if not baseline:
            baseline=historical_hourly_close(hourly,published,'before')
            if baseline:
                con.execute('UPDATE btc_news SET baseline_price=? WHERE id=?',(baseline,article_id))
        if not baseline or baseline<=0: continue
        changes={}
        for (column,seconds),existing in zip(horizons.items(),values):
            if existing is not None: continue
            target=int(published)+seconds
            if target>int(time.time()): continue
            outcome_price=historical_hourly_close(hourly,target,'after')
            if outcome_price is not None:
                changes[column]=round((outcome_price/baseline-1)*100,5)
        if changes:
            assignments=','.join(f'{key}=?' for key in changes); params=list(changes.values())
            if 'outcome_24h' in changes:
                change=changes['outcome_24h']
                label='BULLISH' if change>=0.5 else 'BEARISH' if change<=-0.5 else 'NEUTRAL'
                assignments+=',label_24h=?'; params.append(label)
            con.execute(f'UPDATE btc_news SET {assignments} WHERE id=?',(*params,article_id)); updated+=1
    con.commit(); con.close(); return updated

def news_status_payload():
    con=db()
    total=con.execute('SELECT COUNT(*) FROM btc_news').fetchone()[0]
    matured=con.execute("SELECT COUNT(*) FROM btc_news WHERE label_24h IS NOT NULL").fetchone()[0]
    labels=con.execute("SELECT label_24h,COUNT(*) FROM btc_news WHERE label_24h IS NOT NULL GROUP BY label_24h").fetchall()
    latest=con.execute('SELECT MAX(fetched_at) FROM btc_news').fetchone()[0]
    con.close()
    return {'ai_configured':bool(os.getenv('OPENAI_API_KEY')),'model':os.getenv('NEWS_AI_MODEL','gpt-4o-mini'),
            'article_count':total,'matured_outcomes':matured,'outcome_labels':{r[0]:r[1] for r in labels},
            'trained_model_exists':Path(NEWS_MODEL_PATH).exists(),
            'training_requirement':'At least 30 matured 24-hour outcomes and two outcome classes.'}

@app.get('/api/bitcoin/news')
def bitcoin_news():
    try:
        update_news_outcomes()
        ingest=ingest_bitcoin_news()
        con=db()
        rows=con.execute('SELECT id,title,url,source,category,summary,published,analysis_json,baseline_price,outcome_1h,outcome_4h,outcome_24h,outcome_7d,label_24h FROM btc_news ORDER BY published DESC LIMIT 30').fetchall()
        con.close(); items=[]
        for r in rows:
            analysis=json.loads(r[7] or '{}')
            items.append({'id':r[0],'title':r[1],'link':r[2],'source':r[3],'category':r[4],
                'summary':r[5],'published':datetime.fromtimestamp(r[6],timezone.utc).isoformat(),
                'sentiment':analysis.get('direction','NEUTRAL'),'impact':analysis.get('impact','LOW'),
                'confidence':analysis.get('confidence',0),'confirmed_status':analysis.get('confirmed_status','UNVERIFIED'),
                'ai_summary':analysis.get('summary',''),'market_mechanism':analysis.get('market_mechanism',''),
                'bullish_factors':analysis.get('bullish_factors',[]),'bearish_factors':analysis.get('bearish_factors',[]),
                'what_to_watch':analysis.get('what_to_watch',[]),'invalidation':analysis.get('invalidation',''),
                'analysis_mode':analysis.get('analysis_mode','HEURISTIC_FALLBACK'),
                'historical_model':analysis.get('historical_model'),
                'outcomes':{'1h_pct':r[9],'4h_pct':r[10],'24h_pct':r[11],'7d_pct':r[12]},
                'outcome_label_24h':r[13]})
        return {'items':items,'count':len(items),'ingestion':ingest,
                'classification':'AI-assisted article analysis when configured; otherwise explicitly labeled heuristic fallback.',
                'status':news_status_payload()}
    except Exception as exc:
        raise HTTPException(502,f'Bitcoin news intelligence unavailable: {exc}')

@app.get('/api/bitcoin/news/status')
def bitcoin_news_status():
    return news_status_payload()

@app.post('/api/bitcoin/news/refresh')
def refresh_bitcoin_news():
    try:
        update_news_outcomes()
        return {'ok':True,**ingest_bitcoin_news(limit=12),'status':news_status_payload()}
    except Exception as exc:
        raise HTTPException(502,f'News refresh failed: {exc}')

@app.post('/api/bitcoin/news/train')
def train_bitcoin_news_model():
    con=db()
    rows=con.execute("SELECT title,summary,article_text,label_24h FROM btc_news WHERE label_24h IS NOT NULL").fetchall()
    con.close()
    samples=[{'text':' '.join([r[0] or '',r[1] or '',r[2] or '']),'label':r[3]} for r in rows]
    result=train_outcome_model(samples,NEWS_MODEL_PATH)
    return {'ok':bool(result.get('trained')),**result,'status':news_status_payload()}


@app.get('/api/bitcoin/analysis')
def bitcoin_analysis(interval: str = '4h'):
    if interval not in ('15m','1h','4h','1d'):
        raise HTTPException(400, 'Bitcoin intervals are 15m, 1h, 4h, or 1d.')
    try:
        df = get_history('BTC-USD', interval)
        if df.empty:
            return {'status':'UNAVAILABLE','reason':'No completed BTC/USD candles returned by Yahoo Finance.','execution_enabled':False}
        result = analyze_btc_spot(df, interval)
        result['data_source'] = 'Yahoo Finance BTC-USD; delayed or incomplete data is possible'
        # Candle index is its opening time. Report age from the expected close,
        # and suppress actionable signals when the provider is too far behind.
        durations = {'15m': 900, '1h': 3600, '4h': 14400, '1d': 86400}
        grace = {'15m': 300, '1h': 900, '4h': 1800, '1d': 7200}
        candle_open = int(df.index[-1].timestamp())
        candle_close = candle_open + durations[interval]
        now_ts = int(time.time())
        age_seconds = max(0, now_ts - candle_close)
        max_age_seconds = grace[interval]
        result['last_candle_time'] = candle_open
        result['last_candle_close_time'] = candle_close
        result['candle_age_minutes'] = round(age_seconds / 60, 1)
        result['max_candle_age_minutes'] = round(max_age_seconds / 60, 1)
        result['data_status'] = 'FRESH' if age_seconds <= max_age_seconds else 'DELAYED'
        if result['data_status'] == 'DELAYED':
            result['status'] = 'WAIT'
            result['reason'] = (f'DATA DELAYED: latest completed {interval} candle is '
                                f'{result["candle_age_minutes"]} minutes past its close. '
                                'Waiting for fresh candle data; no BUY/SELL setup is being issued.')
            for field in ('entry', 'trigger_price', 'stop_loss', 'take_profit_1',
                          'take_profit_2', 'risk_pct'):
                result[field] = None
        return result
    except Exception as exc:
        raise HTTPException(502, f'Bitcoin analysis unavailable: {exc}')


@app.get('/api/bitcoin/quote')
def bitcoin_quote():
    """Current public Coinbase spot quote for the live price display only."""
    import urllib.request
    try:
        req=urllib.request.Request('https://api.coinbase.com/v2/prices/BTC-USD/spot',
                                   headers={'User-Agent':'TradeAI/1.0'})
        with urllib.request.urlopen(req,timeout=8) as response:
            payload=json.loads(response.read().decode())
        data=payload.get('data') or {}
        price=float(data['amount'])
        if price <= 0: raise ValueError('Coinbase returned an invalid BTC spot price.')
        return {'symbol':'BTC-USD','price':round(price,2),'currency':data.get('currency','USD'),
                'data_source':'Coinbase public spot price','updated_at':datetime.now(timezone.utc).isoformat()}
    except Exception as exc:
        raise HTTPException(502, f'Live Bitcoin quote unavailable: {exc}')


@app.get('/api/bitcoin/market')
def bitcoin_market():
    try:
        df = get_history('BTC-USD', '1d', period='1y')
        if df.empty:
            raise ValueError('No completed BTC daily candles returned.')
        close = df['Close']
        hourly = get_history('BTC-USD', '1h', period='5d')
        latest = float(hourly['Close'].iloc[-1]) if not hourly.empty else float(close.iloc[-1])
        prev = float(hourly['Close'].iloc[-25]) if len(hourly) >= 25 else float(close.iloc[-2])
        change_24h = (latest / prev - 1) * 100 if prev else 0
        week_ago = float(close.iloc[-8]) if len(close) >= 8 else float(close.iloc[-2])
        month_ago = float(close.iloc[-31]) if len(close) >= 31 else float(close.iloc[-2])
        high_24h = float(hourly['High'].tail(24).max()) if not hourly.empty else float(df['High'].iloc[-1])
        low_24h = float(hourly['Low'].tail(24).min()) if not hourly.empty else float(df['Low'].iloc[-1])
        delta=close.diff()
        gains=delta.clip(lower=0).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
        losses=(-delta.clip(upper=0)).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
        rs=gains/losses.replace(0,float('nan'))
        rsi=100-(100/(1+rs))
        result = {'symbol':'BTC-USD','price':round(latest,2),'change_24h_pct':round(change_24h,2),
                  'change_7d_pct':round((latest/week_ago-1)*100,2) if week_ago else None,
                  'change_30d_pct':round((latest/month_ago-1)*100,2) if month_ago else None,
                  'day_high':round(high_24h,2),'day_low':round(low_24h,2),
                  'volume':round(float(df['Volume'].iloc[-1])),'rsi14':round(float(rsi.iloc[-1]),1) if pd.notna(rsi.iloc[-1]) else None,
                  'ema20':round(float(close.ewm(span=20,adjust=False).mean().iloc[-1]),2),
                  'ema50':round(float(close.ewm(span=50,adjust=False).mean().iloc[-1]),2),
                  'ema200':round(float(close.ewm(span=200,adjust=False).mean().iloc[-1]),2),
                  'data_source':'Yahoo Finance BTC-USD','updated_at':datetime.now(timezone.utc).isoformat()}
        return result
    except Exception as exc:
        raise HTTPException(502, f'Bitcoin market data unavailable: {exc}')


@app.get('/api/bitcoin/sentiment')
def bitcoin_sentiment():
    import urllib.request
    result = {'fear_greed':None,'btc_dominance_pct':None,'sources':[]}
    try:
        req=urllib.request.Request('https://api.alternative.me/fng/?limit=1',headers={'User-Agent':'TradeAI/1.0'})
        with urllib.request.urlopen(req,timeout=8) as response:
            payload=json.loads(response.read().decode())
        item=payload.get('data',[{}])[0]
        result['fear_greed']={'value':int(item['value']),'classification':item['value_classification'],'timestamp':item['timestamp']}
        result['sources'].append('Alternative.me Fear & Greed Index')
    except Exception as exc:
        result['fear_greed_error']=str(exc)
    try:
        req=urllib.request.Request('https://api.coingecko.com/api/v3/global',headers={'User-Agent':'TradeAI/1.0'})
        with urllib.request.urlopen(req,timeout=8) as response:
            payload=json.loads(response.read().decode())
        result['btc_dominance_pct']=round(float(payload['data']['market_cap_percentage']['btc']),2)
        result['sources'].append('CoinGecko global market data')
    except Exception as exc:
        result['dominance_error']=str(exc)
    return result
