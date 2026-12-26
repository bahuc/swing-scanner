"""Jednorazowa próba: nowe obligacje i nagłówki. Nic nie zapisuje do bazy."""
import base64, gzip, json, sys, time
sys.path.insert(0, ".")
import requests
import swing_scanner_v13 as sc
DB = "https://skaner-dc6ea-default-rtdb.firebaseio.com/swing/"; get = lambda p: requests.get(f"{DB}{p}.json", timeout=60).json()
C = json.loads(get("pro/cik")); OUT = {}
def put(p, v, critical=True, merge=False): OUT.setdefault(p, {}).update(v); return True
sc.fb_put = put; sc.fb_get = get
sc.PRO["m"] = {"cik": C, "names": get("term_idx")}
r = sc.pro_newdebt(sc.now_eastern().date(), budget=int(sys.argv[1]) if len(sys.argv) > 1 else 330)
print("CZAS firm", len(r), r["_"], "rows", sum(len(v) for k, v in r.items() if k != "_"))
nd = {t: json.loads(j) for t, j in OUT.get("swing/nd", {}).items()}
for t in "ORCL CRWV IREN CIFR GDDY WMT GOOGL APG WULF META NBIS SNOW XYL MSTR FOXA RGEN TEL".split(): print("WYNIK", t, [x[:4] for x in nd.get(t, [])])
for t in list(nd)[::12][:25]: print("WYNIK", t, [x[:4] + [x[4][-30:]] for x in nd[t][:5]])
N = {}
for t in ("ORCL", "CRWV", "IREN", "T", "PLUG", "RIVN"):
    try: N[t] = sc.debt_news(t); print("NEWS", t, len(N[t]), [x["t"][:80] for x in N[t][:5]])
    except Exception as e: print("NEWS", t, repr(e)[:200])
x = base64.b64encode(gzip.compress(json.dumps({"nd": nd, "nh": N}).encode())).decode(); print("PACZKA", len(x) // 1024)
for i in range(0, len(x), 6000): print("B64:" + x[i:i + 6000])
# proba 3
