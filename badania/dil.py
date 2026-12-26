import sys, time, collections
sys.path.insert(0, ".")
import swing_scanner_v13 as sc
t0 = time.time()
MISS = ['GOOGL', 'GOOG', 'SPCX', 'ANT', 'TSM', 'JPM', 'ASML', 'NVS', 'HSBC', 'GOOGL', 'GOOG', 'SPCX', 'ANT', 'JPM', 'WFC', 'GS', 'TMUS', 'T']
sc.PRO["m"] = {}; sc.load_universe()
A, B = "2026-02-01", "2026-03-15"
def ask(q, a=A, b=B, **k):
    return (sc.sec_get(sc.EFTS, {"forms": sc.AN_FORMS, "dateRange": "custom", "startdt": a, "enddt": b, "q": q, **k}) or {})["hits"]
for n, q in (("teraz", sc.AN_BASE), ("shell", '"registrant is a shell company"'), ("pieczec", '"annual report under section 13"'), ("12b", '"securities registered pursuant to section 12(b)"')):
    try: print("WYNIK baza", n, ask(q)["total"], flush=True)
    except Exception as e: print("WYNIK baza", n, repr(e)[:100])
cik = sc.pro_cik(); print("WYNIK cik", len(cik), round(time.time() - t0), flush=True)
for t in MISS:
    c = cik.get(t)
    if not c: print("WYNIK", t, "brak numeru"); continue
    try:
        s = sc.sec_get(f"https://data.sec.gov/submissions/CIK{c[0]:010d}.json")["filings"]["recent"]
        F = [(f, d, a) for f, d, a in zip(s["form"], s["filingDate"], s["accessionNumber"]) if f[:4] in ("10-K", "20-F", "40-F")][:2]
        r = {}
        for n, q in (("teraz", sc.AN_BASE), ("shell", '"registrant is a shell company"'), ("ryzyko", '"risk factors"')):
            h = ask(q, "2025-01-01", "2026-12-26", ciks=f"{c[0]:010d}"); r[n] = [(x["_source"]["file_type"], x["_source"]["file_date"]) for x in h["hits"][:3]]
        print("WYNIK", t, c[0], F, r, flush=True)
    except Exception as e: print("WYNIK", t, repr(e)[:120], flush=True)
who = {v[0]: t for t, v in cik.items()}
for k in "KL":
    H = sc.efts_all(sc.AN_FORMS, A, B, 3000, sc.AN_Q[k]); T = list(dict.fromkeys(who[int(c)] for h in H for c in h["_source"]["ciks"] if int(c) in who and h["_source"]["file_type"][:4] in ("10-K", "20-F")))
    print("WYNIK", k, len(H), len(T), " ".join(T)[:380], flush=True)
print("CZAS", round(time.time() - t0))
