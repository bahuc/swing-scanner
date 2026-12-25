"""Jednorazowa próba źródeł zdarzeń spółek. Tylko czyta, niczego nie zapisuje do bazy."""
import collections, datetime as dt, json, sys, time
sys.path.insert(0, ".")
import requests
import swing_scanner_v13 as sc
D = dt.date(2026, 12, 25)
def T(n, f):
    t = time.time()
    try: print("WYNIK", n, f"[{time.time()-t:.1f}s]", str(f())[:1500], flush=True)
    except Exception as e: print("WYNIK", n, "BLAD", e.__class__.__name__, str(e)[:200], flush=True)
import yfinance as yf
def cal(name, a, b, **k):
    c = yf.Calendars(start=(D + dt.timedelta(days=a)).isoformat(), end=(D + dt.timedelta(days=b)).isoformat())
    df = getattr(c, name)(limit=100, **k); return len(df), list(df.columns), df.head(6).reset_index().astype(str).values.tolist()
T("splity +30", lambda: cal("get_splits_calendar", 0, 30)); T("splity -14", lambda: cal("get_splits_calendar", -14, 0))
T("ipo +30", lambda: cal("get_ipo_info_calendar", 0, 30)); T("ipo -14", lambda: cal("get_ipo_info_calendar", -14, 0)); T("makro +10", lambda: cal("get_economic_events_calendar", 0, 10))
q = {x["symbol"]: x for x in sc.yahoo_quotes(["AAPL", "KO", "O", "GPRO", "MSFT"])}
T("quote dywidenda", lambda: {s: {k: v for k, v in x.items() if "ivid" in k.lower() or "split" in k.lower() or "corporate" in k.lower()} for s, x in q.items()})
def mods(t):
    r = sc.yahoo_get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{t}", {"modules": "calendarEvents,secFilings,defaultKeyStatistics,summaryDetail,upgradeDowngradeHistory,insiderTransactions", "formatted": "false"}).json()["quoteSummary"]["result"][0]
    k = r["defaultKeyStatistics"]; f = (r.get("secFilings") or {}).get("filings") or []; u = (r.get("upgradeDowngradeHistory") or {}).get("history") or []; i = (r.get("insiderTransactions") or {}).get("transactions") or []
    return {"cal": {a: b for a, b in r["calendarEvents"].items() if a != "earnings"}, "split": [k.get("lastSplitFactor"), k.get("lastSplitDate")], "sec": [len(f), collections.Counter(x["type"] for x in f).most_common(8), [{a: b for a, b in x.items() if a != "exhibits"} for x in f[:2]]], "oceny": u[:2], "insider": i[:1]}
for t in ("KO", "UUUU", "GPRO"): T("moduly " + t, lambda: mods(t))
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36", "Accept": "application/json"}
def nas(p):
    r = requests.get("https://api.nasdaq.com/api/" + p, headers=UA, timeout=12); d = r.json().get("data") or {}; return r.status_code, json.dumps(d)[:900]
T("nasdaq dyw", lambda: nas("calendar/dividends?date=2026-12-29")); T("nasdaq split", lambda: nas("calendar/splits?date=2026-12-29")); T("nasdaq ipo", lambda: nas("ipo/calendar?date=2026-12"))
SU = {"User-Agent": "swing-scanner hobby project", "Accept-Encoding": "gzip"}
def sec(u):
    r = requests.get(u, headers=SU, timeout=15); return r.status_code, len(r.content), r.text[:900].replace("\n", " ")
T("sec atom 8-K", lambda: sec("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&count=100&output=atom"))
T("sec atom 424B5", lambda: sec("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=424B5&count=100&output=atom"))
T("sec tickers", lambda: sec("https://www.sec.gov/files/company_tickers.json"))
T("sec efts", lambda: sec("https://efts.sec.gov/LATEST/search-index?forms=8-K&dateRange=custom&startdt=2026-12-24&enddt=2026-12-24"))
T("sec submissions", lambda: sec("https://data.sec.gov/submissions/CIK0001385849.json"))
