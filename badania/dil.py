"""Jednorazowa próba nowej części silnika na prawdziwych danych. Nic nie zapisuje do bazy."""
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
P = get("swing/pro")
sc.PRO["m"] = {k: json.loads(P[k]) for k in ("cik", "fin", "short") if P.get(k)}
sc.PRO["m"]["meta"] = get("swing/meta") or {}
day = sc.now_eastern().date(); print("DZIEŃ", day, "cik", len(sc.PRO["m"]["cik"]))
t0 = time.time(); print("YLD", sc.pro_yields(day), round(time.time() - t0, 1), "s")
Y = json.loads(OUT["swing/yld"]["j"]); print("YLD ostatnie", Y["d"][-1], Y["g"][-1], [(f[0], f[2][-1], len([x for x in f[2] if x])) for f in Y["f"]])
c = sc.PRO["m"]["cik"]["ORCL"][0]
F = sc.sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{c:010d}.json")["facts"]["us-gaap"]
print("ORCL", [(n, [(x["end"], x["val"] // 10**6) for x in v["units"]["USD"][-2:]]) for n, v in F.items() if "USD" in v["units"] and v["units"]["USD"][-1]["end"] >= "2026-08-01" and v["units"]["USD"][-1]["val"] > 6e10 and "start" not in v["units"]["USD"][-1]])
t0 = time.time(); D = sc.pro_docs(day); sc.PRO["m"]["docs"] = D
print("DOCS", len(D), round(time.time() - t0), "s", len(json.dumps(D)) // 1024, "KB")
t0 = time.time(); n = sc.pro_capital([])          # same świeże emisje
print("ŚWIEŻE", n, round(time.time() - t0), "s")
T = "ORCL IREN CRWV CNSP RIME AMPG UUUU PLUG SOUN NVDA AAPL JPM IONQ BBAI RGTI HOLO LAES TLRY MARA JUNS OPEN GPRO NBIS TSM RIVN T F AXNX CIFR MSTR".split()
sc.PRO["m"]["kapm"] = {}
t0 = time.time(); R = {t: sc.pro_cap(t) for t in T if t in sc.PRO["m"]["cik"]}; print("KAP", len(R), round(time.time() - t0, 1), "s")
for t in R:
    r = R[t]; d = (r or {}).get("dlg") or {}
    print("WYNIK", t, sc.PRO["m"]["kapm"].get(t), r and r["why"], r and r["shf"][:1] and r["shf"][0]["x"], r and r["iss"], "c", (d.get("c") or [])[-5:], "d", (d.get("d") or [])[-3:], "f", (d.get("f") or [])[-2:], "cov", d.get("cov"))
x = base64.b64encode(gzip.compress(json.dumps(sc.clean({"kap": R, "yld": OUT["swing/yld"], "swieze": OUT.get("swing/kap") or {}, "kapm": json.loads((OUT.get("swing/kapm") or {}).get("j") or "{}")})).encode())).decode(); print("PACZKA", len(x) // 1024)
for i in range(0, len(x), 6000): print("B64:" + x[i:i + 6000])
