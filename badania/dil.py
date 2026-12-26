"""Jednorazowe badanie: otwarte źródła rentowności obligacji i wielkość list prospektów. Nic nie zapisuje do bazy."""
import datetime as dt, sys, time
sys.path.insert(0, ".")
import requests
import swing_scanner_v13 as sc
U = {"nyfed cmdi": "https://www.newyorkfed.org/medialibrary/research/interactives/data/cmdi/cmdi.csv", "nyfed cmdi strona": "https://www.newyorkfed.org/research/policy/cmdi",
     "treasury": "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/2026/all?type=daily_treasury_yield_curve&field_tdr_date_value=2026&page&_format=csv",
     "fiscaldata": "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/avg_interest_rates?page[size]=2&sort=-record_date",
     "finra grupy": "https://api.finra.org/data/group/fixedIncomeMarket/name/corporateMarketSentiment?limit=2", "finra bony": "https://api.finra.org/data/group/fixedIncomeMarket/name/corporatesAndAgenciesCappedVolume?limit=2",
     "dbnomics": "https://api.db.nomics.world/v22/search?q=corporate%20bond%20yield%20BBB&limit=8", "ecb": "https://data-api.ecb.europa.eu/service/data/FM/M.U2.EUR.4F.KR.MRR_FR.LEV?lastNObservations=1&format=csvdata"}
for n, u in U.items():
    t0 = time.time()
    try:
        r = requests.get(u, headers=sc.SEC_UA, timeout=12); print("ZR", n, r.status_code, len(r.content), round(time.time() - t0, 1), r.text[:260].replace("\n", " | "))
        if "strona" in n:
            import re
            print("   LINKI", sorted(set(re.findall(r'[^"\s]+\.(?:csv|xlsx|json)', r.text)))[:12])
    except Exception as e:
        print("ZR", n, e.__class__.__name__, str(e)[:100])
import yfinance as yf
for t in ("HYG", "LQD", "JNK", "ANGL", "USHY", "VCIT", "BBBY", "XBB", "XB", "XCCC", "IEF", "TLT", "^TNX", "CONV", "CWB"):
    try:
        k = yf.Ticker(t); h = k.history(period="5y", interval="1d", auto_adjust=False); i = k.info
        d = h["Dividends"][h["Dividends"] > 0] if "Dividends" in h else []
        print("YF", t, len(h), round(float(h["Close"].iloc[-1]), 2), "dyw", len(d), [round(float(x), 3) for x in list(d)[-3:]], "yield", i.get("yield"), i.get("longName"))
    except Exception as e:
        print("YF", t, e.__class__.__name__, str(e)[:80])
for q in ("at the market offering", "sales agreement", "distribution agreement", "aggregate offering price of up to", "notes due", "net tangible book value"):
    t0 = time.time(); N = []
    for a, b in (("2023-12-26", "2024-06-30"), ("2026-07-01", "2026-12-26")):
        z = sc.sec_get(sc.EFTS, {"q": f'"{q}"', "forms": "424B5", "dateRange": "custom", "startdt": a, "enddt": b}) or {}
        N.append(((z.get("hits") or {}).get("total") or {}).get("value"))
    print("EFTS", q, N, round(time.time() - t0, 1))
