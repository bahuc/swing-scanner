"""Jednorazowe: skąd wziąć ruchy poza sesją (noc, premarket, po sesji) dla wielu spółek."""
import sys, time, json, datetime as dt
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import swing_scanner_v13 as sc
import yfinance as yf
print("yfinance", yf.__version__, sc.now_eastern(), sc.us_session())
for k in ("day_gainers", "day_losers", "most_actives", "small_cap_gainers"):
    t0 = time.time()
    try:
        q = yf.screen(k, count=250)["quotes"]
        print("SCREEN", k, len(q), round(time.time() - t0, 1), "s", [(x["symbol"], round(x.get("regularMarketChangePercent") or 0, 1)) for x in q[:6]], q[-1]["symbol"])
    except Exception as e:
        print("SCREEN", k, "BLAD", type(e).__name__, str(e)[:200])
from yfinance.data import YfData
D = YfData()
def quote(syms, **kw):
    r = D.get("https://query2.finance.yahoo.com/v7/finance/quote", params={"symbols": ",".join(syms), "formatted": "false", **kw})
    return r.json()["quoteResponse"]["result"]
for kw in ({}, {"overnightPrice": "true"}):
    try:
        for x in quote(["MP", "GPRO", "NVDA"], **kw):
            print("QUOTE", kw, json.dumps({k: v for k, v in x.items() if any(s in k.lower() for s in ("overnight", "premarket", "postmarket", "extended", "marketstate", "regularmarketprice", "regularmarkettime", "regularmarketvolume", "averagedaily"))}))
    except Exception as e:
        print("QUOTE", kw, "BLAD", type(e).__name__, str(e)[:200])
U = sorted(sc.load_universe())
print("UNIWERSUM", len(U))
t0, got, bad = time.time(), {}, 0
for i in range(0, len(U), 200):
    try:
        for x in quote(U[i:i + 200], overnightPrice="true"):
            got[x["symbol"]] = x
    except Exception as e:
        bad += 1; print("  paczka", i, type(e).__name__, str(e)[:120])
print("CALY RYNEK quote:", len(got), "spolek w", round(time.time() - t0, 1), "s, bledy", bad)
for f in ("overnightMarketPrice", "preMarketPrice", "postMarketPrice", "averageDailyVolume3Month"):
    print("  pole", f, sum(1 for x in got.values() if x.get(f) is not None))
big = [x for x in got.values() if (x.get("averageDailyVolume3Month") or 0) * (x.get("regularMarketPrice") or 0) >= 3e6]
print("  obrot >= 3 mln $:", len(big))
for f in ("overnight", "preMarket", "postMarket"):
    key = f + ("MarketChangePercent" if f == "overnight" else "ChangePercent")
    v = [(x["symbol"], round(x[key], 1), x.get(f + "MarketTime" if f == "overnight" else f + "Time")) for x in big if x.get(key) is not None]
    print("  ruch", key, len(v), ">=2%:", sum(abs(a[1]) >= 2 for a in v), ">=5%:", sum(abs(a[1]) >= 5 for a in v), sorted(v, key=lambda a: -abs(a[1]))[:12])
d = sc.yf_download_intraday(["MP", "NVDA", "GPRO", "USAR"], "5d")
for t in ("MP", "NVDA", "GPRO", "USAR"):
    x = d[t].dropna(subset=["Close"]); x.index = x.index.tz_convert("America/New_York")
    y = x[x.index.date == dt.date(2026, 12, 23)]
    print("SWIECE", t, "godz ET: (liczba, wolumen)", {int(h): (len(g), int(g["Volume"].sum())) for h, g in x.groupby(x.index.hour)})
    print("   23.12 po 15:50:", [(i.strftime("%H:%M"), round(float(r.Close), 2), int(r.Volume)) for i, r in y[y.index.hour * 60 + y.index.minute >= 950].head(8).iterrows()])
