"""Jednorazowe badanie: dług i odsetki z SEC, rentowności obligacji firm z FRED. Nic nie zapisuje do bazy."""
import base64, gzip, json, re, sys, time
sys.path.insert(0, ".")
import requests
import swing_scanner_v13 as sc
DB = "https://skaner-dc6ea-default-rtdb.firebaseio.com/swing/"
T = "ORCL IREN CRWV NBIS CIFR AAPL NVDA F T UUUU PLUG MSTR MARA GPRO RIVN JPM TSM SMCI XOM CNSP".split()
cik = requests.get(DB + "cik.json", timeout=60).json()
out = {"fred": {}, "sec": {}}
for s in ("BAMLC0A4CBBBEY", "BAMLC0A0CMEY", "BAMLH0A0HYM2EY", "BAMLH0A1HYBBEY", "BAMLH0A2HYBEY", "BAMLH0A3HYCEY", "DGS10", "DGS5"):
    try:
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": s, "cosd": "2021-01-01"}, headers=sc.SEC_UA, timeout=40)
        L = r.text.strip().splitlines(); print("FRED", s, r.status_code, len(L), L[0][:60], L[1][:40], L[-1][:40]); out["fred"][s] = L[1:]
    except Exception as e:
        print("FRED BLAD", s, e.__class__.__name__, str(e)[:100])
for t in T:
    try:
        fx = (sc.sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik[t]:010d}.json") or {}).get("facts") or {}
        W = {}
        for ns in fx:
            for n, v in fx[ns].items():
                if re.search(r"Interest(Expense|Paid|Cost)|Debt|Borrowing|NotesPayable|Notes(Current|Noncurrent)|ConvertibleNotes|FinanceCosts|Maturities", n) and not re.search(r"DeferredTax|AvailableForSale|HeldToMaturity|TradingSec|Securities(Gain|Loss)|IncomeTax|FairValueInputs", n):
                    u = {k: [x for x in L if x.get("filed", "") >= "2021-06-01"] for k, L in v["units"].items()}
                    if any(L and L[-1]["end"] >= "2026-03-01" for L in u.values()):
                        W[n] = u
        out["sec"][t] = W; print(t, len(W), [n for n in W if n.startswith(("InterestE", "LongTermDebt", "DebtInstrumentI", "DebtW", "DebtL"))][:16])
    except Exception as e:
        print("BLAD", t, e.__class__.__name__, str(e)[:150])
x = base64.b64encode(gzip.compress(json.dumps(out).encode())).decode(); print("PACZKA", len(x) // 1024)
for i in range(0, len(x), 6000): print("B64:" + x[i:i + 6000])
