import sys,time,random; from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import swing_scanner_v13 as sc
n=sorted(sc.load_universe()); random.Random(3).shuffle(n)
T=["AMZN","GM","SKYD","SHOP","SPY","APP","^VIX"]+n[:600]
a=time.time(); p=sc.download_prices(T,period="6mo"); print("czas",round(time.time()-a),"s",sc.SOURCE_STATUS,sc.LAST_BAR)
for t in T[:7]:
    x=p[t]; m=sc.tech_metrics(x); print(t,[(str(i.date()),round(float(r.Close),2),int(r.Volume)) for i,r in x.dropna(subset=["Close"]).tail(3).iterrows()],m and (round(m["ret_1d"],4),round(m["vol_ratio_1d"],2)))
ok=[t for t in T if t in p and (m:=sc.tech_metrics(p[t])) and m["avg_dollar_vol"]>3e6]
print("plynnych",len(ok),"z sesja 22.12:",sum(str(p[t].dropna(subset=["Close"]).index[-1].date())=="2026-12-22" for t in ok))
