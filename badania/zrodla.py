"""Jednorazowe sprawdzenie: dane finansowe spółki jednym zapytaniem i tempo Google News."""
import json, time, concurrent.futures as cf, requests
import yfinance as yf
from yfinance.data import YfData
M = "financialData,defaultKeyStatistics,earnings,summaryProfile,recommendationTrend,calendarEvents,earningsHistory"
def qs(t):
    r = YfData().get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{t}", params={"modules": M, "corsDomain": "finance.yahoo.com", "formatted": "false", "symbol": t})
    return r.status_code, r.json()["quoteSummary"]["result"][0]
for t in ("MU", "UUUU"):
    try:
        c, x = qs(t); x["summaryProfile"]["longBusinessSummary"] = (x["summaryProfile"].get("longBusinessSummary") or "")[:200]; x["summaryProfile"].pop("companyOfficers", None)
        print(t, c, json.dumps(x)[:6500])
    except Exception as e: print(t, type(e).__name__, str(e)[:300])
T = "AAPL MSFT NVDA AMZN GOOG META TSLA AVGO JPM V WMT XOM UNH MA ORCL HD PG COST JNJ NFLX BAC KO PEP CSCO WFC AMD IBM GE CAT DIS QCOM TXN INTC PFE T VZ C GS MS UBER PLTR SHOP CRM NOW ADBE MRK LLY ABBV TMO ABT".split()
for w in (1, 4):
    t0 = time.time(); ok = 0; err = {}
    def f(t):
        try: return qs(t)[0]
        except Exception as e: return type(e).__name__
    with cf.ThreadPoolExecutor(w) as ex: R = list(ex.map(f, T if w == 4 else T[:15]))
    print("quoteSummary wątki", w, len(R), "ok", R.count(200), {str(x): R.count(x) for x in set(R)}, f"{time.time()-t0:.1f}s")
def g(t):
    r = requests.get("https://news.google.com/rss/search", params={"q": f"{t} stock when:3d", "hl": "en-US", "gl": "US", "ceid": "US:en"}, headers={"User-Agent": "Mozilla/5.0 (compatible; rss-reader/1.0)"}, timeout=12); return r.status_code
t0 = time.time()
with cf.ThreadPoolExecutor(5) as ex: R = list(ex.map(g, T * 3))
print("google news", len(R), {x: R.count(x) for x in set(R)}, f"{time.time()-t0:.1f}s")
r = requests.get("https://news.google.com/rss/search", params={"q": "\"Micron\" stock when:3d", "hl": "en-US", "gl": "US", "ceid": "US:en"}, timeout=12); print(r.text[600:2200])
r = requests.get("https://www.investing.com/rss/news_25.rss", headers={"User-Agent": "Mozilla/5.0 (compatible; rss-reader/1.0)"}, timeout=12); print(r.text[:1300])
r = requests.get("https://seekingalpha.com/api/sa/combined/MU.xml", headers={"User-Agent": "Mozilla/5.0 (compatible; rss-reader/1.0)"}, timeout=12); print(r.text[:1800])
