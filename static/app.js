const $=id=>document.getElementById(id);let chart,candles,levels,latestAnalysis=null;
const money=n=>Number.isFinite(Number(n))?'$'+Number(n).toLocaleString('en-US',{maximumFractionDigits:2}):'—';
const pct=n=>Number.isFinite(Number(n))?(Number(n)>0?'+':'')+Number(n).toFixed(2)+'%':'—';
function initChart(){const el=$('chart');chart=LightweightCharts.createChart(el,{layout:{background:{color:'#111a2e'},textColor:'#c6d1e5'},grid:{vertLines:{color:'#202d46'},horzLines:{color:'#202d46'}},rightPriceScale:{borderColor:'#34425e'},timeScale:{borderColor:'#34425e',timeVisible:true,secondsVisible:false},crosshair:{mode:0}});candles=chart.addCandlestickSeries({upColor:'#27bd8b',downColor:'#ef6572',borderUpColor:'#27bd8b',borderDownColor:'#ef6572',wickUpColor:'#27bd8b',wickDownColor:'#ef6572'});levels=chart.addLineSeries({color:'#e3b34e',lineWidth:1,priceLineVisible:false});new ResizeObserver(()=>chart.applyOptions({width:el.clientWidth})).observe(el)}
async function getJSON(url){const r=await fetch(url);if(!r.ok)throw Error((await r.json().catch(()=>({}))).detail||'Data request failed');return r.json()}
async function loadMarket(){try{const m=await getJSON('/api/bitcoin/market');$('btcPrice').textContent=money(m.price);$('btcChange').textContent='24h '+pct(m.change_24h_pct);$('btcChange').className='muted '+(m.change_24h_pct>=0?'buy':'sell');$('change7d').textContent=pct(m.change_7d_pct);$('change30d').textContent=pct(m.change_30d_pct);$('dayHigh').textContent=money(m.day_high);$('dayLow').textContent=money(m.day_low);$('dailyRsi').textContent=m.rsi14??'—';$('dailyEma').textContent=[m.ema20,m.ema50,m.ema200].map(x=>money(x)).join(' / ')}catch(e){$('btcPrice').textContent='Unavailable';$('btcChange').textContent=e.message}}
async function loadSentiment(){try{const s=await getJSON('/api/bitcoin/sentiment');$('fearGreed').textContent=s.fear_greed?(s.fear_greed.value+' · '+s.fear_greed.classification):'Unavailable';$('dominance').textContent=s.btc_dominance_pct!=null?s.btc_dominance_pct+'%':'Unavailable'}catch(e){$('fearGreed').textContent='Unavailable';$('dominance').textContent='Unavailable'}}
async function loadAnalysis(){const interval=$('interval').value;$('connection').textContent='Updating';$('signalTimeframe').textContent=interval.toUpperCase()+' ANALYSIS';try{const [a,c,history]=await Promise.all([getJSON('/api/bitcoin/analysis?interval='+interval),getJSON('/api/candles?symbol=BTC-USD&interval='+interval),getJSON('/api/signals?symbol=BTC-USD&interval='+interval)]);if(c.error)throw Error(c.error);candles.setData(c.candles||[]);levels.setData([]);if(c.candles?.length){$('lastbar').textContent='Last completed candle: '+new Date(c.candles.at(-1).time*1000).toLocaleString();chart.timeScale().fitContent()}latestAnalysis=a;const status=a.status||'WAIT';$('signalStatus').textContent=status;$('signalStatus').className='status '+(status==='BUY'?'buy':status==='SHORT'?'sell':'wait');if(a.entry&&!$('actualEntry').value)$('actualEntry').value=a.entry;$('enteredTrade').disabled=!['BUY','SHORT'].includes(status);$('signalReason').textContent=a.reason||'No analysis details available.';$('entry').textContent=a.entry?money(a.entry):'—';$('stop').textContent=a.stop_loss?money(a.stop_loss):'—';$('tp1').textContent=a.take_profit_1?money(a.take_profit_1):'—';$('tp2').textContent=a.take_profit_2?money(a.take_profit_2):'—';$('risk').textContent=a.risk_pct!=null?a.risk_pct+'%':'—';$('rsi').textContent=a.rsi14??'—';$('volume').textContent=a.volume_ratio!=null?a.volume_ratio+'×':'—';$('trend').textContent=a.ema50&&a.ema200?(a.ema50>a.ema200?'Bullish':'Bearish'):'—';$('signalSource').textContent=(a.data_source||'BTC market feed')+' · Completed candles only · '+(a.last_candle_time?new Date(a.last_candle_time*1000).toLocaleString():'');const marks=(history.signals||[]).map(x=>({time:x.time,position:x.side==='BUY'?'belowBar':'aboveBar',color:x.side==='BUY'?'#27bd8b':'#ef6572',shape:x.side==='BUY'?'arrowUp':'arrowDown',text:x.side}));candles.setMarkers(marks);$('signals').innerHTML=marks.length?marks.slice().reverse().slice(0,10).map(x=>'<div class="row"><b class="'+x.text.toLowerCase()+'">'+x.text+'</b><span class="muted">'+new Date(x.time*1000).toLocaleString()+'</span></div>').join(''):'No confirmed BTC alerts for this timeframe.';$('connection').textContent='BTC feed connected'}catch(e){$('connection').textContent='Data unavailable';$('signalReason').textContent=e.message}}

async function loadPosition(){try{const p=await getJSON('/api/bitcoin/position');if(!p.open){$('positionDetails').textContent='No open position recorded.';return}const cls=['SL HIT','WARNING!'].includes(p.alert)?'sell':['CAUTION!'].includes(p.alert)?'wait':['TP HIT'].includes(p.alert)?'buy':'buy';$('positionDetails').innerHTML='<b class="'+cls+'">'+p.alert+'</b> · '+p.side+' · Entry '+money(p.entry)+' · Current '+money(p.price)+' · P/L '+pct(p.pnl_pct)+'<br>Stop '+money(p.stop_loss)+' · TP1 '+money(p.take_profit_1)+' · TP2 '+money(p.take_profit_2)+'<br>'+p.reason}catch(e){$('positionDetails').textContent='Position status unavailable: '+e.message}}
async function recordTrade(){try{if(!latestAnalysis||!['BUY','SHORT'].includes(latestAnalysis.status))throw Error('There is no confirmed BUY or SHORT signal to record.');const fill=Number($('actualEntry').value||latestAnalysis.entry);if(!Number.isFinite(fill)||fill<=0)throw Error('Enter your actual fill price.');const payload={side:latestAnalysis.status==='BUY'?'LONG':'SHORT',entry:fill,stop_loss:latestAnalysis.stop_loss,take_profit_1:latestAnalysis.take_profit_1,take_profit_2:latestAnalysis.take_profit_2,interval:$('interval').value};const r=await fetch('/api/bitcoin/position',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});const data=await r.json();if(!r.ok)throw Error(data.detail||'Could not record position');$('positionSaveMsg').textContent='Trade recorded. Trade-AI is now monitoring the position; it did not place an order.';await loadPosition()}catch(e){$('positionSaveMsg').textContent=e.message}}
async function stopTracking(){if(!confirm('Stop tracking this position in Trade-AI? This does not close your broker/exchange trade.'))return;try{await fetch('/api/bitcoin/position/close',{method:'POST'});await loadPosition()}catch(e){$('positionDetails').textContent=e.message}}
function appendNewsLine(root,label,value){
 const line=document.createElement('div');line.className='muted';line.style.marginTop='4px';
 const strong=document.createElement('b');strong.textContent=label+' ';line.append(strong,document.createTextNode(value||'—'));root.append(line);
}
async function loadNews(){
 try{
  const n=await getJSON('/api/bitcoin/news');const root=$('newsItems');root.replaceChildren();
  if(!n.items||!n.items.length){root.textContent='No articles returned from configured feeds.';await loadNewsStatus(n.status);return}
  n.items.slice(0,18).forEach(x=>{
   const card=document.createElement('article');card.style.padding='11px 0';card.style.borderBottom='1px solid #24314d';
   const heading=document.createElement('div');heading.style.display='flex';heading.style.gap='8px';heading.style.flexWrap='wrap';heading.style.alignItems='center';
   const tag=document.createElement('b');tag.className=x.sentiment==='BULLISH'?'buy':x.sentiment==='BEARISH'?'sell':'wait';tag.textContent=x.sentiment||'NEUTRAL';
   const impact=document.createElement('span');impact.className='pill';impact.textContent=(x.impact||'LOW')+' impact';
   const mode=document.createElement('span');mode.className='pill';mode.textContent=x.analysis_mode==='LLM_ANALYSIS'?'AI ANALYSIS':'FALLBACK';
   const link=document.createElement('a');link.href=x.link;link.target='_blank';link.rel='noopener';link.textContent=x.title;link.style.color='#e8edf7';link.style.fontWeight='700';link.style.flexBasis='100%';
   heading.append(tag,impact,mode,link);card.append(heading);
   appendNewsLine(card,'Source:',x.source+' · '+new Date(x.published).toLocaleString());
   appendNewsLine(card,'Confidence:',Math.round((x.confidence||0)*100)+'% · '+(x.confirmed_status||'UNVERIFIED'));
   appendNewsLine(card,'AI assessment:',x.ai_summary||x.summary);
   appendNewsLine(card,'Why it may matter:',x.market_mechanism);
   if(x.bullish_factors?.length)appendNewsLine(card,'Bullish factors:',x.bullish_factors.join(' · '));
   if(x.bearish_factors?.length)appendNewsLine(card,'Bearish factors:',x.bearish_factors.join(' · '));
   if(x.what_to_watch?.length)appendNewsLine(card,'Watch for:',x.what_to_watch.join(' · '));
   if(x.invalidation)appendNewsLine(card,'Invalidation:',x.invalidation);
   const outcomes=x.outcomes||{};const measured=['1h_pct','4h_pct','24h_pct','7d_pct'].filter(k=>outcomes[k]!=null);
   if(measured.length)appendNewsLine(card,'BTC reaction:',measured.map(k=>k.replace('_pct','')+' '+pct(outcomes[k])).join(' · '));
   if(x.historical_model)appendNewsLine(card,'Learned model:',x.historical_model.prediction+' · '+JSON.stringify(x.historical_model.probabilities));
   root.append(card);
  });
  await loadNewsStatus(n.status);
 }catch(e){$('newsItems').textContent='News unavailable: '+e.message;$('newsStatus').textContent='News intelligence status unavailable.'}
}
async function loadNewsStatus(existing){
 try{
  const s=existing||await getJSON('/api/bitcoin/news/status');
  const ai=s.ai_configured?'AI provider connected ('+s.model+')':'AI provider not configured — using clearly labeled fallback analysis';
  $('newsStatus').textContent=ai+' · '+s.article_count+' articles collected · '+s.matured_outcomes+' 24h outcomes labeled · '+(s.trained_model_exists?'historical outcome model trained':'historical model not trained yet')+'. '+s.training_requirement;
  $('trainNews').disabled=!(s.matured_outcomes>=30);
 }catch(e){$('newsStatus').textContent='News model status unavailable: '+e.message}
}
async function refreshNewsNow(){
 $('refreshNews').disabled=true;$('newsStatus').textContent='Refreshing feeds and analyzing new articles…';
 try{const r=await fetch('/api/bitcoin/news/refresh',{method:'POST'});const d=await r.json();if(!r.ok)throw Error(d.detail||'Refresh failed');await loadNews();}catch(e){$('newsStatus').textContent=e.message}finally{$('refreshNews').disabled=false}
}
async function trainNewsModel(){
 $('trainNews').disabled=true;$('newsStatus').textContent='Training the historical BTC reaction model…';
 try{const r=await fetch('/api/bitcoin/news/train',{method:'POST'});const d=await r.json();if(!r.ok)throw Error(d.detail||'Training failed');$('newsStatus').textContent=d.trained?'Historical model trained on '+d.samples+' outcomes. Holdout accuracy: '+(d.metrics?.holdout_accuracy??'—')+' · balanced accuracy: '+(d.metrics?.holdout_balanced_accuracy??'—')+'.':'Model not trained: '+(d.reason||'More labeled data is needed.');await loadNewsStatus(d.status)}catch(e){$('newsStatus').textContent=e.message}finally{$('trainNews').disabled=false}
}
async function refresh(){await Promise.all([loadMarket(),loadSentiment(),loadAnalysis(),loadPosition(),loadNews()])}
async function enablePush(){try{if(!('serviceWorker'in navigator)||!('PushManager'in window))throw Error('Push notifications are not supported in this browser context.');const key=await getJSON('/api/push/public-key');if(!key.publicKey)throw Error('Push is not configured on the server yet. The app needs VAPID keys.');const reg=await navigator.serviceWorker.register('/sw.js');const permission=await Notification.requestPermission();if(permission!=='granted')throw Error('Notification permission was not granted.');const appKey=Uint8Array.from(atob(key.publicKey.replace(/-/g,'+').replace(/_/g,'/')),c=>c.charCodeAt(0));const sub=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:appKey});const saved=await fetch('/api/push/subscribe',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(sub)});if(!saved.ok)throw Error('Could not save this device subscription.');alert('Bitcoin spot alerts enabled on this device.')}catch(e){alert(e.message)}}
initChart();refresh();$('refresh').onclick=refresh;$('interval').onchange=loadAnalysis;$('notify').onclick=enablePush;$('enteredTrade').onclick=recordTrade;$('closeTracking').onclick=stopTracking;$('refreshNews').onclick=refreshNewsNow;$('trainNews').onclick=trainNewsModel;if('serviceWorker'in navigator)navigator.serviceWorker.register('/sw.js').catch(()=>{});setInterval(refresh,300000);
