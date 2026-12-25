"""Jednorazowa próba źródeł do Terminala Pro. Tylko czyta, niczego nie zapisuje do bazy."""
import json, sys, time
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, ".")
import requests
import swing_scanner_v13 as sc
UA = {"User-Agent": "swing-scanner hobby project", "Accept-Encoding": "gzip, deflate"}
def short(o, n=3, d=0):
    if isinstance(o, dict): return {k: short(v, n, d + 1) for k, v in o.items() if k != "maxAge"}
    if isinstance(o, list): return [len(o)] + [short(v, n, d + 1) for v in o[:n]]
    return o[:90] if isinstance(o, str) else o
def frame(c, p, u="USD"):
    r = requests.get(f"https://data.sec.gov/api/xbrl/frames/us-gaap/{c}/{u}/{p}.json", headers=UA, timeout=20)
    if r.status_code != 200: return c, p, r.status_code
    j = r.json(); return c, p, len(j["data"]), len(r.content) // 1024, [x for x in j["data"] if x["cik"] in (1045810, 1385849)][:2]
def frames():
    out = []
    for c, p, u in [("Assets", "CY2026Q3I", "USD"), ("Assets", "CY2026Q2I", "USD"), ("Revenues", "CY2026Q3", "USD"), ("RevenueFromContractWithCustomerExcludingAssessedTax", "CY2026Q3", "USD"), ("NetIncomeLoss", "CY2026Q3", "USD"), ("NetIncomeLoss", "CY2025", "USD"), ("NetIncomeLoss", "CY2025Q4", "USD"), ("EarningsPerShareDiluted", "CY2026Q3", "USD-per-shares"), ("NetCashProvidedByUsedInOperatingActivities", "CY2026Q3", "USD"), ("NetCashProvidedByUsedInOperatingActivities", "CY2025", "USD"), ("NetCashProvidedByUsedInOperatingActivities", "CY2026Q1", "USD")]:
        out.append(frame(c, p, u)); time.sleep(.15)
    return out
def tick():
    r = requests.get("https://www.sec.gov/include/ticker.txt", headers=UA, timeout=15); r2 = requests.get("https://www.sec.gov/files/company_tickers_exchange.json", headers=UA, timeout=15); return r.status_code, r.text[:80], r2.status_code, r2.text[:120]
def qs(t, m):
    j = sc.yahoo_get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{t}", {"modules": m, "formatted": "false"}).json()["quoteSummary"]["result"][0]; return short(j, 2), len(json.dumps(j)) // 1024
def opt(t):
    j = sc.yahoo_get(f"https://query2.finance.yahoo.com/v7/finance/options/{t}", {}).json()["optionChain"]["result"][0]; return len(j["expirationDates"]), len(j["strikes"]), short(j["options"][0], 1)
def ts(t):
    k = "quarterlyTotalAssets,quarterlyTotalRevenue,annualTotalRevenue,quarterlyFreeCashFlow,quarterlyInventory"
    j = sc.yahoo_get(f"https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{t}", {"symbol": t, "type": k, "period1": 1262304000, "period2": int(time.time())}).json()["timeseries"]["result"]; return [(x["meta"]["type"][0], [(y["asOfDate"], y["reportedValue"]["raw"]) for y in x.get(x["meta"]["type"][0]) or [] if y]) for x in j]
def quotes():
    s = "BZ=F RB=F HO=F PL=F PA=F LE=F GF=F HE=F ZC=F ZW=F ZS=F ZR=F KC=F CC=F SB=F CT=F ^FTSE ^GDAXI ^FCHI ^STOXX50E ^N225 ^HSI 000001.SS ^KS11 WIG20.WA ^WIG20 ^BVSP ^NSEI ^FVX ^TYX ^IRX ^VIX9D ^VVIX ^SKEW SPY SOL-USD YM=F RTY=F EURPLN=X JPY=X".split()
    q = {x["symbol"]: x for x in sc.yahoo_quotes(s)}; x = sc.yahoo_quotes(["NVDA"])[0]; return {k: (q[k].get("shortName"), q[k].get("regularMarketPrice"), q[k].get("regularMarketChangePercent")) if k in q else None for k in s}, sorted(x)
def mention(n):
    j = requests.get("https://efts.sec.gov/LATEST/search-index", params={"q": f'"{n}"', "forms": "10-K", "dateRange": "custom", "startdt": "2025-12-25", "enddt": "2026-12-25"}, headers=UA, timeout=25); d = j.json()
    return j.headers.get("access-control-allow-origin"), d["hits"]["total"], [(b["key"], b["doc_count"]) for b in d["aggregations"]["entity_filter"]["buckets"][:12]], [x["_source"]["display_names"] for x in d["hits"]["hits"][:5]]
def efts0():
    d = requests.get("https://efts.sec.gov/LATEST/search-index?forms=8-K&dateRange=custom&startdt=2026-12-21&enddt=2026-12-24&from=100", headers=UA, timeout=25).json(); return d["hits"]["total"], len(d["hits"]["hits"])
def cors():
    o = {"Origin": "https://bahuc.github.io"[:0] or "https://example.com"}; return {u[:60]: (r.status_code, r.headers.get("access-control-allow-origin")) for u in ("https://data.sec.gov/submissions/CIK0001045810.json", "https://api.alternative.me/fng/", "https://query1.finance.yahoo.com/v8/finance/chart/NVDA") for r in [requests.get(u, headers={**UA, **o}, timeout=15)]}
def kal():
    j = requests.get("https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=KXFEDDECISION&status=open&limit=100", headers=UA, timeout=15).json()["markets"]; m = sorted(j, key=lambda x: x["close_time"]); return [(x["event_ticker"], x["yes_sub_title"], x["yes_bid_dollars"], x["yes_ask_dollars"], x["last_price_dollars"], x["close_time"]) for x in m[:7]]
def deep():
    import yfinance as yf; d = yf.Ticker("NVDA").history(period="max", interval="1wk"); return len(d), str(d.index[0]), len(yf.Ticker("NVDA").history(period="5y"))
def finra():
    b = {"limit": 5000, "compareFilters": [{"fieldName": "settlementDate", "fieldValue": "2026-12-15", "compareType": "EQUAL"}]}
    r = requests.post("https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest", json=b, headers={**UA, "Accept": "application/json"}, timeout=30); return r.status_code, len(r.content), r.text[:700]
def f4():
    h = requests.get("https://data.sec.gov/submissions/CIK0001500435.json", headers=UA, timeout=20).json()["filings"]["recent"]; i = h["form"].index("4"); a = h["accessionNumber"][i].replace("-", ""); u = f"https://www.sec.gov/Archives/edgar/data/1500435/{a}/{h['primaryDocument'][i].split('/')[-1]}"
    k = next(n for n in range(len(h["form"])) if h["form"][n] == "8-K"); v = f"https://www.sec.gov/Archives/edgar/data/1500435/{h['accessionNumber'][k].replace('-', '')}/{h['primaryDocument'][k]}"
    return [(r.status_code, u2, r.text[:200]) for u2 in (u, v) for r in [requests.get(u2, headers=UA, timeout=15)]]
J = {"ramki SEC": frames, "tickery SEC": tick, "prognozy": lambda: qs("NVDA", "earningsTrend,earningsHistory"), "właściciele": lambda: qs("NVDA", "institutionOwnership,fundOwnership,majorHoldersBreakdown"), "firma": lambda: qs("UUUU", "assetProfile,insiderTransactions,netSharePurchaseActivity,summaryDetail,price"), "opcje": lambda: opt("NVDA"), "szereg": lambda: ts("NVDA"), "notowania": quotes, "wzmianki": lambda: mention("NVIDIA"), "strony efts": efts0, "cors": cors, "kalshi": kal, "historia": deep, "finra": finra, "sec dokument": f4}
def one(k):
    t = time.time()
    try: v = J[k]()
    except Exception as e: v = ("BLAD", e.__class__.__name__, str(e)[:200])
    return k, time.time() - t, v
sc.yahoo_quotes(["AAPL"])
with ThreadPoolExecutor(6) as ex:
    for k, t, v in ex.map(one, J): print("WYNIK", k, f"[{t:.1f}s]", str(v)[:3800], flush=True)
