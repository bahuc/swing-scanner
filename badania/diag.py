import sys,json,time,collections; from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import requests, swing_scanner_v13 as sc
D="https://skaner-dc6ea-default-rtdb.firebaseio.com/swing"; g=lambda p: requests.get(f"{D}/{p}.json",timeout=30).json()
db={}
def put(p,o,critical=False,merge=False):
    o=json.loads(json.dumps(sc.clean(o),default=str)); db.setdefault(p,{}).update(o) if merge else db.__setitem__(p,o); print("ZAPIS",p,len(json.dumps(o))//1024,"KB"); return True
sc.fb_put=put; sc.fb_get=lambda p: db.get(p)
R=g("latest")["results"]; B=g("buzz/rows"); T=sorted({r["ticker"] for r in R}|{r["ticker"] for r in B}); print("DIAG spolek",len(T))
t=time.time(); px=sc.download_prices(T+["SPY"],period="1y",track=False); print("DIAG dzienne",round(time.time()-t),"s"); print("DIAG zapisane",sc.charts_daily_save(px,T,full=True))
t=time.time(); q=sc.live_quotes(T); print("DIAG live 5d",len(q),round(time.time()-t),"s"); t=time.time(); sc.charts_intraday_save(); print("DIAG budowa 5min",round(time.time()-t,1),"s")
c=db["swing/chart"]; c5=db["swing/chart5"]; print("DIAG brak dziennych",[x for x in T if x not in c][:9],"brak 5min",[x for x in T if x not in c5][:9],"dni",collections.Counter(len(v["t"]) for v in c.values()).most_common(3),"m5",collections.Counter(len(v["m5"]["t"]) for v in c5.values()).most_common(3),"h1",collections.Counter(len(v["h1"]["t"]) for v in c5.values()).most_common(3))
sc.now_eastern(); mk=sc.fetch_market_context(None); print("DIAG SPY",{k:mk["indices"]["SPY"].get(k) for k in("above_sma50","ret_5d")})
M={x:sc.tech_metrics(px[x]) for x in T if px.get(x) is not None}; n=collections.Counter()
for r in R:
    m=M.get(r["ticker"])
    if not m: continue
    r["lf"]=sc.lesson_flags(m,mk,None); r["live"]=dict(r.get("live") or {}); k,w=sc.live_moment(r); L=sc.lessons_for(k,w,r["lf"]); n[k]+=1
    if k in("ok","dip"): print("DIAG",r["ticker"],round(r["score"]),k,w[:40],L)
print("DIAG",n); A=sc.moment_alerts(R,set()); print("DIAG alerty",len(A)); print("DIAG "+A[0][1].replace("\n"," | ") if A else "DIAG -")
sc.PREV["latest"]={"results":R}; print("DIAG sygnaly",sc.signals_add([a[0] for a in A[:5]]+["buzz:NUAI"],R+B)); print("DIAG",list(db["swing/signals"].items())[:2])
for e in sc.signals().values(): e["d"]="2026-12-10"; e["ts"]-=13*86400
sc.signals_update(px,px["SPY"]); print("DIAG po",[(e["t"],e.get("day"),e.get("r"),e.get("hi"),e.get("lo"),e.get("hit"),e.get("x")) for e in db["swing/signals"].values()])
