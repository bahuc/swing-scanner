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
print("PRZYKLAD EKO", [e[:4] for e in json.loads(put["swing/ev"]["j"])["eco"]][:60], "BENCH", len(put.get("swing/bench", {})))
def step(n, f):
    t = time.time()
    try: raw[n] = f(); print("OK", n, round(time.time() - t, 1), len(json.dumps(raw[n], default=str)) // 1024, "KB")
    except Exception as e: print("BLAD", n, e.__class__.__name__, str(e)[:200])
T5 = ("NVDA", "UUUU", "GPRO", "MU", "JPM", "TSM", "AAPL")
step("fund", lambda: {t: sc.fund_row(sc.quote_summary(t), sc.now_eastern().date().isoformat()) for t in T5})
sc.PRO["m"]["meta"].update({t: sc.fund_meta(r) for t, r in raw.get("fund", {}).items()})
step("fin", lambda: {t: sc.pro_facts(t) for t in T5})
step("men", lambda: {t: sc.pro_mentions(t, sc.RAWQ["q"][t].get("longName")) for t in T5})
print("PRZYKLAD", {t: {k: v[0][-5:] for k, v in (r or {}).get("r", {}).items() if k in ("rev", "eps", "cfo", "sh")} for t, r in raw["fin"].items()}, {t: (m["q"], m["n"], m["r"][:6]) for t, m in raw["men"].items()})
step("hist", lambda: (sc.pro_hist(["NVDA", "UUUU", "GPRO", "MU"], 10), put.pop("swing/hist"))[1])
step("sub_NVDA", lambda: requests.get("https://data.sec.gov/submissions/CIK0001045810.json", headers=sc.SEC_UA, timeout=40).json())
put = {k: v for k, v in put.items() if k != "swing/pro"}
KEEP = {"Assets", "AssetsCurrent", "CashAndCashEquivalentsAtCarryingValue"}
b = io.BytesIO()
with tarfile.open(fileobj=b, mode="w:gz") as tf:
    for n, o in {**{k.replace("/", "_"): v for k, v in put.items()}, **raw}.items():
        d = json.dumps(o, default=str).encode(); i = tarfile.TarInfo(n + ".json"); i.size = len(d); tf.addfile(i, io.BytesIO(d))
x = base64.b64encode(b.getvalue()).decode(); print("PACZKA", len(x) // 1024, "KB")
for i in range(0, len(x), 6000): print("B64:" + x[i:i + 6000])
