import sys,time; from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import requests, yfinance as yf, swing_scanner_v13 as sc
for f in ("all-stocks","wallstreetbets","pennystocks","Shortsqueeze","SPACs","stocks","smallstreetbets","WallStreetbetsELITE","Wallstreetbetsnew"):
    try:
        r=requests.get(f"https://apewisdom.io/api/v1.0/filter/{f}/page/1",headers=sc.UA,timeout=15); d=r.json(); x=d.get("results") or []
        print("APE",f,r.status_code,d.get("count"),d.get("pages"),[(i["ticker"],i["mentions"],i.get("mentions_24h_ago"),i.get("upvotes")) for i in x[:4]],"min",x[-1]["mentions"] if x else None)
    except Exception as e: print("APE",f,type(e).__name__,str(e)[:80])
u=sc.load_universe(); a=sc.fetch_apewisdom(pages=10); h={t:v for t,v in a.items() if t in u}
print("tickery",len(a),"akcje",len(h),"mentions>=3:",sum(v["mentions"]>=3 for v in h.values()),">=5:",sum(v["mentions"]>=5 for v in h.values()),">=10:",sum(v["mentions"]>=10 for v in h.values()))
g=sorted((t for t,v in h.items() if v["mentions"]>=5),key=lambda t:-(h[t]["mentions"]+3)/((h[t].get("mentions_24h") or 0)+3)); print("rosnace",[(t,h[t]["mentions"],h[t].get("mentions_24h")) for t in g[:25]])
s=time.time()
for t in g[:12]+["GME","BYND"]:
    try: i=yf.Ticker(t).info; print("INFO",t,{k:i.get(k) for k in("marketCap","floatShares","shortPercentOfFloat","sharesPercentSharesOut","averageVolume","currentPrice","sector")}, "news",sc.yahoo_news(t))
    except Exception as e: print("INFO",t,type(e).__name__,str(e)[:90])
print("czas",round(time.time()-s,1))
