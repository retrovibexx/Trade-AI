"""Bitcoin news intelligence: RSS ingestion, optional LLM analysis, and outcome-learning utilities."""
import hashlib
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/", "crypto"),
    ("Cointelegraph", "https://cointelegraph.com/rss", "crypto"),
    ("Bitcoin Magazine", "https://bitcoinmagazine.com/.rss/full/", "crypto"),
    ("Federal Reserve", "https://www.federalreserve.gov/feeds/press_all.xml", "macro"),
    ("SEC", "https://www.sec.gov/news/pressreleases.rss", "regulation"),
]
ALLOWED_HOSTS = {"coindesk.com", "www.coindesk.com", "cointelegraph.com", "www.cointelegraph.com",
                 "bitcoinmagazine.com", "www.bitcoinmagazine.com", "federalreserve.gov",
                 "www.federalreserve.gov", "sec.gov", "www.sec.gov"}

class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(); self.parts=[]; self.skip=0
    def handle_starttag(self, tag, attrs):
        if tag in ("script","style","noscript","svg"): self.skip += 1
    def handle_endtag(self, tag):
        if tag in ("script","style","noscript","svg") and self.skip: self.skip -= 1
        elif tag in ("p","br","div","article","h1","h2","li"): self.parts.append(" ")
    def handle_data(self, data):
        if not self.skip: self.parts.append(data)

def clean_text(value):
    value = html.unescape(re.sub(r"<[^>]+>", " ", value or ""))
    return re.sub(r"\s+", " ", value).strip()

def safe_article_url(url):
    parsed = urllib.parse.urlparse(url or "")
    return parsed.scheme == "https" and parsed.hostname in ALLOWED_HOSTS

def fetch_article_text(url):
    if not safe_article_url(url): return ""
    req=urllib.request.Request(url,headers={"User-Agent":"TradeAI/1.0 (news research bot)","Accept":"text/html"})
    try:
        with urllib.request.urlopen(req,timeout=8) as response:
            raw=response.read(1_500_000)
            charset=response.headers.get_content_charset() or "utf-8"
        parser=TextExtractor(); parser.feed(raw.decode(charset,errors="replace"))
        return re.sub(r"\s+"," "," ".join(parser.parts)).strip()[:14000]
    except Exception:
        return ""

def parse_date(value):
    try:
        dt=parsedate_to_datetime(value)
        if dt.tzinfo is None: dt=dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:
        return int(time.time())

def fetch_news(limit=20):
    items=[]
    for source,url,category in FEEDS:
        try:
            req=urllib.request.Request(url,headers={"User-Agent":"TradeAI/1.0"})
            with urllib.request.urlopen(req,timeout=8) as response: root=ET.fromstring(response.read(1_000_000))
            nodes=root.findall(".//item")
            if not nodes: nodes=root.findall(".//{http://www.w3.org/2005/Atom}entry")
            for node in nodes[:12]:
                def value(*paths):
                    for path in paths:
                        found=node.find(path)
                        if found is not None:
                            val=found.text or found.attrib.get("href","")
                            if val: return val.strip()
                    return ""
                title=clean_text(value("title","{http://www.w3.org/2005/Atom}title"))
                link=value("link")
                if not link:
                    link=value("{http://www.w3.org/2005/Atom}link")
                if not link and node.find("{http://www.w3.org/2005/Atom}link") is not None:
                    link=node.find("{http://www.w3.org/2005/Atom}link").attrib.get("href","")
                summary=clean_text(value("description","summary","{http://www.w3.org/2005/Atom}summary","{http://www.w3.org/2005/Atom}content"))
                published=value("pubDate","published","updated","{http://www.w3.org/2005/Atom}published","{http://www.w3.org/2005/Atom}updated")
                if not title or not link: continue
                if not safe_article_url(link): continue
                published_ts=parse_date(published)
                uid=hashlib.sha256((link or title).encode()).hexdigest()
                items.append({"id":uid,"title":title,"url":link,"source":source,"category":category,
                              "summary":summary[:3000],"published":published_ts})
        except Exception as exc:
            print("News feed unavailable",source,str(exc)[:200])
    unique={x["id"]:x for x in items}
    return sorted(unique.values(),key=lambda x:x["published"],reverse=True)[:limit]

def heuristic_analysis(article):
    text=(article.get("title","")+" "+article.get("summary","")).lower()
    bullish=("etf inflow","approval","adoption","reserve","institutional demand","accumulation","rate cut","dovish")
    bearish=("hack","exploit","lawsuit","ban","outflow","liquidation","crash","bankruptcy","selloff","fraud","rate hike","hawkish")
    pos=sum(term in text for term in bullish); neg=sum(term in text for term in bearish)
    direction="BULLISH" if pos>neg else "BEARISH" if neg>pos else "NEUTRAL"
    return {"direction":direction,"impact":"LOW","confidence":0.25,"event_type":article.get("category","unknown"),
            "confirmed_status":"UNVERIFIED","summary":article.get("summary") or article.get("title",""),
            "market_mechanism":"Keyword-only fallback; no causal conclusion is available.",
            "bullish_factors":[],"bearish_factors":[],"what_to_watch":[],"invalidation":"Wait for price and volume confirmation.",
            "analysis_mode":"HEURISTIC_FALLBACK","model":"none"}

def ai_analyze(article, body=""):
    key=os.getenv("OPENAI_API_KEY","").strip()
    if not key: return heuristic_analysis(article)
    model=os.getenv("NEWS_AI_MODEL","gpt-4o-mini")
    prompt = """Analyze this news item for its potential effect on Bitcoin (BTC), not as a trade instruction.
Use only supplied article facts. Distinguish confirmed facts from claims/speculation. If source text is insufficient, say so.
Assess directness, likely transmission mechanism, time horizon, bullish/bearish factors, and what market evidence would confirm or invalidate the thesis.
Return ONLY valid JSON with keys: direction (BULLISH/BEARISH/NEUTRAL/MIXED), impact (LOW/MEDIUM/HIGH/CRITICAL),
confidence (0..1), event_type, confirmed_status (CONFIRMED/REPORTED/UNVERIFIED), summary,
market_mechanism, bullish_factors (array), bearish_factors (array), what_to_watch (array),
invalidation, time_horizon (IMMEDIATE/SHORT_TERM/MEDIUM_TERM/UNCLEAR). Do not invent facts."""
    payload={"model":model,"temperature":0.1,"response_format":{"type":"json_object"},
             "messages":[{"role":"system","content":prompt},
                         {"role":"user","content":json.dumps({"title":article.get("title"),"source":article.get("source"),
                           "published":article.get("published"),"feed_summary":article.get("summary",""),
                           "article_text":(body or "")[:10000]},ensure_ascii=False)}]}
    req=urllib.request.Request("https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload).encode(),headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=35) as response: result=json.loads(response.read().decode())
        content=result["choices"][0]["message"]["content"]
        parsed=json.loads(content)
        parsed["analysis_mode"]="LLM_ANALYSIS"; parsed["model"]=model
        parsed["confidence"]=max(0,min(1,float(parsed.get("confidence",0.5))))
        if parsed.get("direction") not in ("BULLISH","BEARISH","NEUTRAL","MIXED"): parsed["direction"]="NEUTRAL"
        return parsed
    except Exception as exc:
        fallback=heuristic_analysis(article)
        fallback["analysis_error"]=str(exc)[:300]
        return fallback

def train_outcome_model(samples, model_path):
    """Train a text classifier and report a held-out validation score."""
    try:
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.linear_model import LogisticRegression
        from sklearn.pipeline import Pipeline
        from sklearn.model_selection import train_test_split
        from sklearn.metrics import accuracy_score, balanced_accuracy_score
        import joblib
        usable=[s for s in samples if s.get("label") in ("BULLISH","BEARISH","NEUTRAL") and s.get("text")]
        labels={s["label"] for s in usable}
        counts={label:sum(1 for item in usable if item["label"]==label) for label in labels}
        if len(usable)<30 or len(labels)<2 or min(counts.values(),default=0)<2:
            return {"trained":False,"samples":len(usable),"labels":sorted(labels),
                    "reason":"Need at least 30 matured outcomes, two outcome classes, and at least two samples in each class."}
        texts=[s["text"] for s in usable]; targets=[s["label"] for s in usable]
        train_x,test_x,train_y,test_y=train_test_split(texts,targets,test_size=0.2,random_state=42,stratify=targets)
        def build():
            return Pipeline([("tfidf",TfidfVectorizer(max_features=12000,ngram_range=(1,2),min_df=1,sublinear_tf=True)),
                             ("classifier",LogisticRegression(max_iter=1000,class_weight="balanced"))])
        validation=build(); validation.fit(train_x,train_y)
        predicted=validation.predict(test_x)
        metrics={"holdout_accuracy":round(float(accuracy_score(test_y,predicted)),3),
                 "holdout_balanced_accuracy":round(float(balanced_accuracy_score(test_y,predicted)),3),
                 "holdout_samples":len(test_y),"class_counts":counts}
        final_model=build(); final_model.fit(texts,targets)
        os.makedirs(os.path.dirname(model_path) or ".",exist_ok=True)
        joblib.dump({"pipeline":final_model,"metrics":metrics,"samples":len(usable),
                     "trained_at":int(time.time()),"labels":sorted(labels)},model_path)
        return {"trained":True,"samples":len(usable),"labels":sorted(labels),"metrics":metrics,"model_path":model_path}
    except Exception as exc:
        return {"trained":False,"reason":"Training unavailable: "+str(exc)[:300]}

def predict_outcome_model(text, model_path):
    try:
        import joblib
        if not os.path.exists(model_path): return None
        saved=joblib.load(model_path)
        model=saved.get("pipeline") if isinstance(saved,dict) else saved
        probs=model.predict_proba([text])[0]
        return {"prediction":str(model.classes_[int(probs.argmax())]),
                "probabilities":{str(label):round(float(prob),3) for label,prob in zip(model.classes_,probs)},
                "validation":saved.get("metrics") if isinstance(saved,dict) else None}
    except Exception:
        return None
