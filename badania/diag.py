import sys; from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import yfinance as yf, pandas as pd, swing_scanner_v13 as sc
T=["AMZN","GM","SKYD","SHOP","SPY","APP"]
print("teraz", sc.now_eastern(), "sesja", sc.session_in_progress())
for per in ("5d","6mo","1y","6y"):
    d=yf.download(T,period=per,interval="1d",group_by="ticker",auto_adjust=True,threads=True,progress=False)
    print("==",per,d.index.tz,[str(x) for x in d.index[-4:]])
    for t in T[:3]: print(t,d[t][["Open","Close","Volume"]].tail(4).round(2).values.tolist())
for per in ("6mo","1y"):
    p=sc.download_prices(T,period=per); print("download_prices",per,{t:(str(x.dropna(subset=["Close"]).index[-1].date()),round(float(x.Close.dropna().iloc[-1]),2)) for t,x in p.items()},sc.LAST_BAR)
h=yf.Ticker("AMZN").history(period="5d",interval="1d"); print("history",h[["Close","Volume"]].tail(4))
i=yf.download(["AMZN"],period="5d",interval="5m",group_by="ticker",progress=False,auto_adjust=True)["AMZN"]; i=i.tz_convert("America/New_York").between_time("09:30","15:59"); print("z 5 min",i.groupby(i.index.date).agg({"Open":"first","High":"max","Low":"min","Close":"last","Volume":"sum"}))
