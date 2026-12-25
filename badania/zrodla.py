"""Jednorazowa próba darmowych, publicznych źródeł do Terminala. Tylko czyta, niczego nie zapisuje do bazy."""
import json, sys, time
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, ".")
import requests
UA = {"User-Agent": "swing-scanner hobby project", "Accept-Encoding": "gzip, deflate"}
def g(u, n=700, tail=0, **k):
    r = requests.request(k.pop("method", "GET"), u, headers={**UA, **k.pop("h", {})}, timeout=20, **k); t = r.text
    return r.status_code, len(r.content), t[:n].replace("\n", " | ").replace("\r", ""), ("... " + t[-tail:].replace("\n", " | ")) if tail else ""
E = "https://efts.sec.gov/LATEST/search-index?dateRange=custom&startdt=2026-12-22&enddt=2026-12-24&forms="
def efts(f):
    j = requests.get(E + f, headers=UA, timeout=20).json(); h = j["hits"]["hits"]
    return j["hits"]["total"], [{k: x["_source"].get(k) for k in ("display_names", "file_date", "form", "items", "adsh", "ciks", "file_description")} | {"id": x["_id"]} for x in h[:3]], sum("(CIK" in str(x["_source"].get("display_names")) and str(x["_source"].get("display_names")).count("(") > 1 for x in h), len(h)
def sub():
    r = requests.get("https://data.sec.gov/submissions/CIK0001500435.json", headers=UA, timeout=20).json()["filings"]["recent"]
    return [(r["filingDate"][i], r["form"][i], r["items"][i], r["primaryDocument"][i], r["accessionNumber"][i]) for i in range(12)]
def finra_si():
    b = {"limit": 3, "compareFilters": [{"fieldName": "symbolCode", "fieldValue": "GPRO", "compareType": "EQUAL"}], "sortFields": ["-settlementDate"]}
    return g("https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest", 1200, method="POST", json=b, h={"Accept": "application/json"})
def splits_us():
    import datetime as dt, yfinance as yf, swing_scanner_v13 as sc
    sc.load_universe(); out = []
    for off in range(0, 600, 100):
        df = yf.Calendars(start="2026-12-15", end="2027-01-31").get_splits_calendar(limit=100, offset=off)
        out += [[t] + [str(v) for v in r] for t, r in zip(df.index, df.values.tolist())]
        if len(df) < 100: break
    return len(out), [x for x in out if x[0] in sc.EXCH][:15]
def eco():
    import yfinance as yf
    out = []
    for off in range(0, 500, 100):
        df = yf.Calendars(start="2026-12-25", end="2027-01-09").get_economic_events_calendar(limit=100, offset=off).reset_index()
        out += df.astype(str).values.tolist()
        if len(df) < 100: break
    return len(out), [x for x in out if x[1] == "US"][:14]
JOBS = {
 "efts 8-K": lambda: efts("8-K"), "efts 424B5": lambda: efts("424B5"), "efts S-3": lambda: efts("S-3"), "efts 25-NSE": lambda: efts("25-NSE"), "efts SC TO-T": lambda: efts("SC TO-T"), "efts DEFM14A": lambda: efts("DEFM14A"), "efts 425": lambda: efts("425"), "efts 13D": lambda: efts("SCHEDULE 13D"), "efts 4": lambda: efts("4"),
 "sec GPRO": sub, "finra short interest": finra_si,
 "finra short volume": lambda: g("https://cdn.finra.org/equity/regsho/daily/CNMSshvol20261224.txt", 300, 100),
 "halty": lambda: g("https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts", 1500), "regsho": lambda: g("https://www.nasdaqtrader.com/dynamic/symdir/regsho/nasdaqth20261224.txt", 400, 150),
 "cboe put/call": lambda: g("https://cdn.cboe.com/data/us/options/market_statistics/daily/2026-12-24_daily_options", 700),
 "krypto strach": lambda: g("https://api.alternative.me/fng/?limit=3", 500), "cftc cot": lambda: g("https://publicreporting.cftc.gov/resource/gpe5-46if.json?$limit=1&$order=report_date_as_yyyy_mm_dd%20DESC", 700),
 "skarb usa": lambda: g("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month=202612", 300, 900),
 "fred": lambda: g("https://fred.stlouisfed.org/graph/fredgraph.csv?id=T10Y2Y&cosd=2026-12-01", 200, 100),
 "kontrakty rządowe": lambda: g("https://api.usaspending.gov/api/v2/search/spending_by_award/", 900, method="POST", json={"filters": {"time_period": [{"start_date": "2026-12-10", "end_date": "2026-12-24"}], "award_type_codes": ["A", "B", "C", "D"], "award_amounts": [{"lower_bound": 100000000}]}, "fields": ["Recipient Name", "Award Amount", "Awarding Agency", "Start Date", "Description"], "limit": 5, "sort": "Award Amount", "order": "desc"}),
 "fda": lambda: g("https://api.fda.gov/drug/drugsfda.json?search=submissions.submission_status_date:[20261215+TO+20261225]&limit=1", 500), "badania kliniczne": lambda: g("https://clinicaltrials.gov/api/v2/studies?query.spons=Moderna&pageSize=1&fields=BriefTitle,OverallStatus,PrimaryCompletionDate,Phase", 500),
 "kongres house": lambda: g("https://house-stock-watcher-data.s3-us-west-2.amazonaws.com/data/all_transactions.json", 200), "kongres senat": lambda: g("https://senate-stock-watcher-data.s3-us-west-2.amazonaws.com/aggregate/all_transactions.json", 200),
 "polymarket fed": lambda: g("https://gamma-api.polymarket.com/public-search?q=fed%20decision&limit_per_type=2&events_status=active", 900), "kalshi fed": lambda: g("https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=KXFEDDECISION&status=open&limit=6", 900),
 "wikipedia": lambda: g("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/GoPro/daily/20261218/20261224", 400), "gdelt": lambda: g("https://api.gdeltproject.org/api/v2/doc/doc?query=%22Micron%20Technology%22&mode=artlist&maxrecords=3&format=json", 500),
 "nyse halty": lambda: g("https://www.nyse.com/api/trade-halts/current/download", 300), "splity usa": splits_us, "makro usa": eco}
def one(k):
    t = time.time()
    try: v = JOBS[k]()
    except Exception as e: v = ("BLAD", e.__class__.__name__, str(e)[:160])
    return k, time.time() - t, v
with ThreadPoolExecutor(8) as ex:
    for k, t, v in ex.map(one, JOBS): print("WYNIK", k, f"[{t:.1f}s]", str(v)[:1700], flush=True)
