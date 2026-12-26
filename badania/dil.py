"""Próba: co da się wyczytać o raportach rocznych (10-K) z otwartych danych SEC."""
import sys, time, json, collections, gzip, base64
sys.path.insert(0, ".")
import requests
import swing_scanner_v13 as sc
t0 = time.time()
sc.PRO["m"] = {}; sc.load_universe()
cik = sc.pro_cik()
who = {v[0]: t for t, v in cik.items()}
Q = {"going": '"substantial doubt about our ability to continue as a going concern" OR "substantial doubt about the Company\'s ability to continue as a going concern"',
     "slabosc": '"identified a material weakness" OR "identified material weaknesses"',
     "nieskut": '"internal control over financial reporting was not effective"',
     "klient": '"one customer accounted for" OR "two customers accounted for" OR "largest customer accounted for"',
     "wezw": '"received a subpoena" OR "Wells notice"',
     "delist": '"minimum bid price requirement"',
     "chiny": '"export controls" "China"',
     "cla": '"tariffs"',
     "ai": '"dependent on a limited number of suppliers" OR "sole source suppliers" OR "single source suppliers"',
     "cyber": '"experienced a cybersecurity incident" OR "ransomware attack"'}
A, B = "2025-12-20", "2026-12-26"
out = {}
for k, q in Q.items():
    a = time.time()
    try:
        h = (sc.sec_get(sc.EFTS, {"forms": "10-K", "dateRange": "custom", "startdt": A, "enddt": B, "q": q}) or {})["hits"]
        L = h["hits"]
        print("WYNIK", k, h["total"], round(time.time() - a, 1), "s", [(L[0]["_id"], L[0]["_source"].get("file_type"), L[0]["_source"].get("file_date"))] if L else "", "podpowiedź", list(L[0]) if L else "", flush=True)
    except Exception as e:
        print("WYNIK", k, repr(e)[:200], flush=True)
# pytanie o jedną spółkę: czy wyszukiwarka odpowiada dla konkretnego CIK
for t in ("GPRO", "ORCL", "IREN", "PLUG", "NVDA"):
    r = {}
    for k, q in Q.items():
        try:
            h = (sc.sec_get(sc.EFTS, {"forms": "10-K", "ciks": f"{cik[t][0]:010d}", "dateRange": "custom", "startdt": A, "enddt": B, "q": q}) or {})["hits"]
            r[k] = h["total"]["value"]
        except Exception as e:
            r[k] = repr(e)[:60]
    print("WYNIK", t, r, flush=True)
# jedno zwykłe pytanie o sam dokument, żeby zobaczyć, co SEC odpowiada i czego wymaga
s = sc.sec_get(f"https://data.sec.gov/submissions/CIK{cik['GPRO'][0]:010d}.json")["filings"]["recent"]
i = s["form"].index("10-K")
u = f"https://www.sec.gov/Archives/edgar/data/{cik['GPRO'][0]}/{s['accessionNumber'][i].replace('-', '')}/{s['primaryDocument'][i]}"
r = requests.get(u, headers=sc.SEC_UA, timeout=30)
import re
print("WYNIK dokument", r.status_code, len(r.text), re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text))[:900], flush=True)
print("CZAS", round(time.time() - t0))
