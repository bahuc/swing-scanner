import sys,json,time,collections; from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import requests, datetime as dt, swing_scanner_v13 as sc
D="https://skaner-dc6ea-default-rtdb.firebaseio.com/swing"; g=lambda p: requests.get(f"{D}/{p}.json",timeout=30).json()
db={}
def put(p,o,critical=False,merge=False):
    o=json.loads(json.dumps(sc.clean(o),default=str)); db[p]=o; print("ZAPIS",p,len(json.dumps(o))//1024,"KB"); return True
sc.fb_put=put; sc.fb_get=lambda p: db.get(p)
T=sorted({r["ticker"] for r in g("latest")["results"]}|{r["ticker"] for r in g("buzz/rows")}); print("DIAG spolek",len(T))
t=time.time(); print("DIAG minuty",sc.charts_minute_save(T),round(time.time()-t),"s")
t=time.time(); print("DIAG dlugie",sc.charts_long_save(T,True),round(time.time()-t),"s")
t=time.time(); sc.live_quotes(T); sc.charts_intraday_save(); print("DIAG 5min",round(time.time()-t),"s")
C=collections.Counter; a,b,c=db["swing/chart1"],db["swing/chartl"],db["swing/chart5"]
print("DIAG brak",[x for x in T if x not in a][:9],[x for x in T if x not in b][:9]); print("DIAG n1",C(len(v["t"]) for v in a.values()).most_common(5)); print("DIAG w5",C(len(v.get("w5",{}).get("t",[])) for v in b.values()).most_common(5)); print("DIAG h1",C(len(v.get("h1",{}).get("t",[])) for v in b.values()).most_common(4)); print("DIAG m30",C(len(v["m30"]["t"]) for v in c.values()).most_common(4),"pc",sum("pc" in v for v in c.values()))
for x in("NVDA","SPCX","KODK"):
    if x in b: print("DIAG",x,b[x]["w5"]["t"][0],b[x]["w5"]["c"][0],b[x]["w5"]["t"][-2:],b[x]["w5"]["c"][-2:],"h1",dt.datetime.utcfromtimestamp(b[x]["h1"]["t"][0]*300),b[x]["h1"]["c"][-1],"m1",dt.datetime.utcfromtimestamp(a[x]["t"][0]*60),dt.datetime.utcfromtimestamp(a[x]["t"][-1]*60),a[x]["c"][-1],"m5",c[x]["m5"]["c"][-1],"pc",c[x].get("pc"))
