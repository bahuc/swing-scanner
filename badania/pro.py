"""Jednorazowa próba silnika Terminala Pro na sucho: prawdziwe źródła, zapisy tylko do słownika, wynik w dzienniku jako base64."""
import base64, gzip, io, json, sys, tarfile, time
sys.path.insert(0, ".")
import requests
import swing_scanner_v13 as sc
DB = "https://skaner-dc6ea-default-rtdb.firebaseio.com/"
put = {}
def fput(path, obj, critical=True, merge=False):
    print("ZAPIS", path, len(json.dumps(sc.clean(obj), default=str)) // 1024, "KB"); put.setdefault(path, {}).update(sc.clean(obj)) if merge and isinstance(obj, dict) else put.__setitem__(path, sc.clean(obj)); return True
sc.FB["url"] = "x"; sc.fb_put = fput; sc.fb_get = lambda p: requests.get(DB + p + ".json", timeout=60).json()
sc.print = print
t0 = time.time()
sc.pro_update("quick"); print("CZAS", round(time.time() - t0))
raw = {}
def step(n, f):
    t = time.time()
    try: raw[n] = f(); print("OK", n, round(time.time() - t, 1), len(json.dumps(raw[n], default=str)) // 1024, "KB")
    except Exception as e: print("BLAD", n, e.__class__.__name__, str(e)[:200])
step("hist", lambda: (sc.pro_hist(["NVDA", "UUUU", "GPRO", "MU"], 10), put.pop("swing/hist"))[1])
day = sc.now_eastern().date().isoformat()
step("fund", lambda: {t: sc.fund_row(sc.quote_summary(t), day) for t in ("NVDA", "UUUU", "GPRO", "MU", "JPM")})
def web(u, **p):
    r = requests.get(u, params=p or None, headers={**sc.SEC_UA, "Origin": "https://example.com"}, timeout=40); print("HTTP", u[:70], r.status_code, r.headers.get("access-control-allow-origin"), len(r.content) // 1024, "KB"); return r.json()
for t, c in (("NVDA", 1045810), ("UUUU", 1385849), ("JPM", 19617)):
    step("facts_" + t, lambda: web(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{c:010d}.json"))
for t, c in (("NVDA", 1045810), ("UUUU", 1385849)): step("sub_" + t, lambda: web(f"https://data.sec.gov/submissions/CIK{c:010d}.json"))
step("men_NVDA", lambda: web("https://efts.sec.gov/LATEST/search-index", q='"NVIDIA"', forms="10-K", dateRange="custom", startdt="2025-12-25", enddt="2026-12-25"))
step("men_UUUU", lambda: web("https://efts.sec.gov/LATEST/search-index", q='"Energy Fuels"', forms="10-K", dateRange="custom", startdt="2025-12-25", enddt="2026-12-25"))
KEEP = {"Assets", "AssetsCurrent", "CashAndCashEquivalentsAtCarryingValue"}
b = io.BytesIO()
with tarfile.open(fileobj=b, mode="w:gz") as tf:
    for n, o in {**{k.replace("/", "_"): v for k, v in put.items()}, **raw}.items():
        d = json.dumps(o, default=str).encode(); i = tarfile.TarInfo(n + ".json"); i.size = len(d); tf.addfile(i, io.BytesIO(d))
x = base64.b64encode(b.getvalue()).decode(); print("PACZKA", len(x) // 1024, "KB")
for i in range(0, len(x), 6000): print("B64:" + x[i:i + 6000])
