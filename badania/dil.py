"""Jednorazowa próba: nowe obligacje i nagłówki. Nic nie zapisuje do bazy."""
import base64, gzip, json, sys, time
sys.path.insert(0, ".")
import requests
import swing_scanner_v13 as sc
DB = "https://skaner-dc6ea-default-rtdb.firebaseio.com/swing/"; get = lambda p: requests.get(f"{DB}{p}.json", timeout=60).json()
C = json.loads(get("pro/cik")); OUT = {}
def put(p, v, critical=True, merge=False): OUT.setdefault(p, {}).update(v); return True
sc.fb_put = put; sc.fb_get = get
W = "ORCL CRWV IREN CIFR GDDY WMT GOOGL APG WULF META NBIS SNOW XYL MSTR FOXA RGEN TEL MARA PLUG RIVN T NVDA UUUU RGTI".split(); C = {t: C[t] for t in W if t in C}
sc.PRO["m"] = {"cik": C, "names": get("term_idx")}
names = {v[0]: t for t, v in C.items()}; nd = {}
def chk(c, q, a, b):
    try: h = sc.sec_get(sc.EFTS, {"q": q, "ciks": f"{c:010d}", "dateRange": "custom", "startdt": a, "enddt": b})
    except Exception: return False
    return (((h or {}).get("hits") or {}).get("total") or {}).get("value", 0) > 0
for a, b in (("2026-05-01", "2026-05-31"), ("2026-10-01", "2026-10-31")):
    D, Y = sc.nd_scan(a, b, set(names))
    for c, K in D.items():
        nd.setdefault(names[c], []).extend(sc.nd_rows(c, K, Y, lambda c, q, d0=a, d1=b: chk(c, q, d0, d1)))
for t in W: print("WYNIK", t, nd.get(t, [])[:8])
N = {}
for t in ("ORCL", "CRWV", "IREN", "T", "PLUG", "RIVN"):
    try: N[t] = sc.debt_news(t); print("NEWS", t, len(N[t]), [x["t"][:80] for x in N[t][:5]])
    except Exception as e: print("NEWS", t, repr(e)[:200])
x = base64.b64encode(gzip.compress(json.dumps({"nd": nd, "nh": N}).encode())).decode(); print("PACZKA", len(x) // 1024)
for i in range(0, len(x), 6000): print("B64:" + x[i:i + 6000])
# proba 3
