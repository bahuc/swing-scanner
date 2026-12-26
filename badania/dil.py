"""Jednorazowe badanie: jak odróżnić emisję akcji od obligacji i policzyć przyrost akcji mimo splitów. Nic nie zapisuje do bazy."""
import base64, gzip, json, sys, time
sys.path.insert(0, ".")
import requests
import swing_scanner_v13 as sc
DB = "https://skaner-dc6ea-default-rtdb.firebaseio.com/swing/"
T = "CNSP RIME AMPG FLUX GPRO UUUU PLUG SOUN NVDA MU IONQ BBAI RGTI HOLO JPM LAES TLRY ABAT CRML MP MARA AGLT EOSE JUNS AAPL OPEN CMRC HUT NVAX XNDU IREN RIVN XOM F T PFE SMCI MSTR LUNR ACHR".split()
cik = requests.get(DB + "cik.json", timeout=60).json()
Q = {"ntbv": '"net tangible book value"', "atm": '"at the market offering"', "agr": '"sales agreement"', "eda": '"distribution agreement"', "upto": '"aggregate offering price of up to"', "agent": '"placement agent"', "uw": '"underwriting discounts"', "notes": '"notes due"', "sell": '"selling stockholders"', "sell2": '"selling shareholders"', "cs": '"shares of common stock offered"', "atmamt": '"through or to"'}
TAGS = ("EntityCommonStockSharesOutstanding", "CommonStockSharesOutstanding", "SharesOutstanding", "CommonStockSharesAuthorized", "EntityPublicFloat", "WeightedAverageNumberOfSharesOutstandingBasic", "WeightedAverageNumberOfShareOutstandingBasicAndDiluted", "WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageShares", "StockholdersEquityNoteStockSplitConversionRatio1", "ClassOfWarrantOrRightOutstanding")
out, t0 = {}, time.time()
for t in T:
    if t not in cik:
        print("BRAK CIK", t); continue
    try:
        j = sc.sec_get(f"https://data.sec.gov/submissions/CIK{cik[t]:010d}.json"); r = j["filings"]["recent"]
        k = [i for i, d in enumerate(r["filingDate"]) if d >= "2023-06-01" and not (r["form"][i].startswith(("424B2", "FWP")) and t == "JPM") and r["form"][i] not in ("4", "3", "144", "SC 13G", "SC 13G/A", "UPLOAD", "CORRESP")]
        fx = (sc.sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik[t]:010d}.json") or {}).get("facts") or {}
        W = {ns: {n: {"units": {u: [x for x in L if x.get("filed", "") >= "2022-06-01"] for u, L in v["units"].items()}} for n, v in fx[ns].items() if n in TAGS} for ns in fx}
        h = {}
        if t != "JPM":
            for n, q in Q.items():
                z = sc.sec_get(sc.EFTS, {"q": q, "forms": "424B5,424B4,424B3,424B1,424B7,S-3,S-3ASR,F-3,F-3ASR,S-1,F-1", "ciks": f"{cik[t]:010d}", "dateRange": "custom", "startdt": "2023-12-26", "enddt": "2026-12-26"}) or {}
                h[n] = sorted({x["_id"].split(":")[0] for x in (z.get("hits") or {}).get("hits") or []})
        out[t] = {"cik": cik[t], "R": {c: [r[c][i] for i in k] for c in ("form", "filingDate", "items", "fileNumber", "accessionNumber", "primaryDocument")}, "W": W, "h": h}
    except Exception as e:
        print("BLAD", t, e.__class__.__name__, str(e)[:150])
print("CZAS", round(time.time() - t0), len(out))
x = base64.b64encode(gzip.compress(json.dumps(out).encode())).decode(); print("PACZKA", len(x) // 1024)
for i in range(0, len(x), 6000): print("B64:" + x[i:i + 6000])
