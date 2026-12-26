"""Jednorazowe badanie: jakie dokumenty i liczby o emisjach daje SEC. Nic nie zapisuje do bazy."""
import base64, gzip, json, sys, time
sys.path.insert(0, ".")
import requests
import swing_scanner_v13 as sc
DB = "https://skaner-dc6ea-default-rtdb.firebaseio.com/swing/"
T = "CNSP RIME AMPG FLUX GPRO UUUU PLUG SOUN NVDA MU IONQ BBAI RGTI HOLO JPM LAES TLRY ABAT CRML MP MARA AGLT EOSE JUNS AAPL OPEN CMRC HUT NVAX XNDU".split()
cik = requests.get(DB + "cik.json", timeout=60).json()
FORM = ("S-3", "F-3", "S-1", "F-1", "424B", "EFFECT", "RW", "POS AM", "S-8", "FWP", "D", "PRE 14A", "DEF 14A", "10-K", "10-Q", "20-F", "40-F", "1-A", "N-2", "PRER14A")
out = {}
for t in T:
    if t not in cik:
        print("BRAK CIK", t); continue
    try:
        j = sc.sec_get(f"https://data.sec.gov/submissions/CIK{cik[t]:010d}.json"); r = j["filings"]["recent"]
        k = [i for i, f in enumerate(r["form"]) if f.startswith(FORM) or (f == "8-K" and any(x in r["items"][i] for x in ("3.02", "1.01", "8.01", "5.03", "3.01")))]
        f = sc.sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik[t]:010d}.json") or {}
        fx = f.get("facts") or {}
        W = {n: [(x["end"], x["val"], x.get("form"), x.get("filed")) for u in v["units"].values() for x in u][-8:] for ns in fx for n, v in fx[ns].items() if any(w in n for w in ("SharesAuthorized", "SharesOutstanding", "PublicFloat", "WarrantOrRight", "SharesIssued", "ProceedsFromIssuance", "SharesReserved", "StockIssuedDuringPeriodShares", "ProceedsFromWarrant", "SubstantialDoubt"))}
        out[t] = {"sic": j.get("sic"), "cat": j.get("category"), "n": len(r["form"]), "first": r["filingDate"][-1], "F": [[r["form"][i], r["filingDate"][i], r["items"][i], r.get("primaryDocDescription", [""] * len(r["form"]))[i], r.get("fileNumber", [""] * len(r["form"]))[i], r["accessionNumber"][i], r["primaryDocument"][i]] for i in k], "W": W}
        h = {}
        for n, q in (("atm", '"at the market offering"'), ("agr", '"sales agreement"'), ("doubt", '"substantial doubt"'), ("baby", '"General Instruction I.B.6"')):
            z = sc.sec_get(sc.EFTS, {"q": q, "ciks": f"{cik[t]:010d}", "dateRange": "custom", "startdt": "2023-12-26", "enddt": "2026-12-26"}) or {}
            h[n] = [[x["_source"].get("form"), x["_source"].get("file_date"), x["_id"]] for x in (z.get("hits") or {}).get("hits") or []][:40]
        out[t]["h"] = h
        print(t, len(k), len(W), {n: len(v) for n, v in h.items()})
    except Exception as e:
        print("BLAD", t, e.__class__.__name__, str(e)[:150])
x = base64.b64encode(gzip.compress(json.dumps(out).encode())).decode(); print("PACZKA", len(x) // 1024)
for i in range(0, len(x), 6000): print("B64:" + x[i:i + 6000])
