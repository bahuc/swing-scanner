"""Jednorazowa próba poprawek na prawdziwych danych. Nic nie zapisuje do bazy."""
import base64, gzip, json, sys, time
sys.path.insert(0, ".")
import requests
import swing_scanner_v13 as sc
DB = "https://skaner-dc6ea-default-rtdb.firebaseio.com/"
get = lambda p: requests.get(f"{DB}{p}.json", timeout=60).json()
OUT = {}
def put(p, v, critical=True, merge=False):
    if merge and isinstance(OUT.get(p), dict): OUT[p].update(v)
    else: OUT[p] = v
    return True
sc.fb_get, sc.fb_put = get, put
P = get("swing/pro"); sc.PRO["m"] = {"cik": json.loads(P["cik"]), "meta": get("swing/meta") or {}}
day = sc.now_eastern().date(); C = sc.PRO["m"]["cik"]; print("YLD", sc.pro_yields(day))
pump = [r["t"] for r in sorted((get("swing/pump/rows") or {}).values(), key=lambda r: r.get("d") or "", reverse=True) if r.get("t")]
T = [t for t in dict.fromkeys("ORCL IREN CRWV CNSP RIME AMPG UUUU PLUG SOUN NVDA AAPL JPM IONQ BBAI HOLO MARA JUNS OPEN GPRO MSTR CIFR NBIS SMCI RIVN".split() + pump[:60]) if t in C]
who = {C[t][0] for t in T}; t0 = time.time()
D = sc.cap_docs(day, 365, who); sc.PRO["m"]["docs"] = D; print("DOCS", len(D), round(time.time() - t0), "s")
t0 = time.time(); n = sc.pro_capital(T); print("KAP", n, "z", len(T), round(time.time() - t0, 1), "s")
M = json.loads(OUT["swing/kapm"]["j"])
for t in T:
    r = json.loads(OUT["swing/kap"].get(t) or "null") or {}; d = r.get("dlg") or {}
    print("WYNIK", t, M.get(t), r.get("why"), "sh", (r.get("sh") or [])[-1:], "c", (d.get("c") or [])[-5:], "d", (d.get("d") or [])[-3:], (d.get("e") or [])[-2:], "cash", r.get("cash"), r.get("burn"))
x = base64.b64encode(gzip.compress(json.dumps({"kap": OUT["swing/kap"], "kapm": OUT["swing/kapm"], "yld": OUT["swing/yld"]}).encode())).decode(); print("PACZKA", len(x) // 1024)
for i in range(0, len(x), 6000): print("B64:" + x[i:i + 6000])
