import time, json, requests, yfinance as yf
from yfinance.data import YfData
U = "https://query1.finance.yahoo.com/v1/finance/"
UA = {"User-Agent": "Mozilla/5.0"}
for name, url, p in (("trending", U + "trending/US", {"count": 50}), ("screener", U + "screener/predefined/saved", {"scrIds": "day_gainers", "count": 50})):
    try:
        r = requests.get(url, params=p, headers=UA, timeout=15); print("requests", name, r.status_code, r.text[:80].replace("\n", " "))
    except Exception as e: print("requests", name, repr(e)[:150])
    for host in ("query1", "query2"):
        try:
            r = YfData().get(url.replace("query1", host), params=p); q = r.json()["finance"]["result"][0]["quotes"]
            print("yfdata", host, name, r.status_code, len(q), [x["symbol"] for x in q][:12])
        except Exception as e: print("yfdata", host, name, repr(e)[:200])
T = "AAPL NVDA TSLA AMZN META GE CSCO TLN SHOP V KODK MOS SPCX NUAI VZ NYT HAWK RDDT BB DIS ALM MP CMPS UUUU GPRO FTNT CDNA EHGO".split()
t0 = time.time(); n = [0, 0, 0]
for t in T:
    try:
        i = yf.Ticker(t).info or {}; v = [i.get("marketCap"), i.get("floatShares"), i.get("shortPercentOfFloat")]
        n = [a + (b is not None) for a, b in zip(n, v)]; print(t, v)
    except Exception as e: print(t, repr(e)[:120])
print("info", len(T), "spolek", round(time.time() - t0, 1), "s; wartosc/float/short:", n)
from pytrends.request import TrendReq
t0 = time.time(); ok = bad = 0
try:
    py = TrendReq(hl="en-US", tz=0)
    for t in T[:20]:
        try:
            py.build_payload([f"{t} stock"], timeframe="today 1-m"); d = py.interest_over_time(); s = d.iloc[:, 0].astype(float) if d is not None and not d.empty else None
            ok += 1; print("trends", t, None if s is None else [round(float(s.tail(3).mean()), 1), round(float(s.iloc[-17:-3].mean()), 1)])
        except Exception as e: bad += 1; print("trends", t, repr(e)[:160])
        time.sleep(2)
except Exception as e: print("trends start", repr(e)[:200])
print("trends ok", ok, "bledy", bad, round(time.time() - t0, 1), "s")
