"""Jednorazowa próba: nowe obligacje z całego rynku. Nic nie zapisuje do bazy."""
import base64, gzip, json, sys, time
sys.path.insert(0, ".")
import requests
import swing_scanner_v13 as sc
P = requests.get("https://skaner-dc6ea-default-rtdb.firebaseio.com/swing/pro/cik.json", timeout=60).json(); C = json.loads(P); inv = {}
for t, v in C.items(): inv.setdefault(v[0], []).append(t)
who = {v[0] for v in C.values() if not (6000 <= (v[1] or 0) < 6300 and v[1] != 6199)}
n = [0]; g = sc.sec_get
def cnt(*a, **k): n[0] += 1; return g(*a, **k)
sc.sec_get = cnt
print("STAWEK", len(sc.nd_rates()), sc.nd_query(5.25, 0)[:200])
for a in (sys.argv[1:] or ["2026-12-12", "2026-06-26"]):
    t0 = time.time(); n[0] = 0; D, Y = sc.nd_scan(a, "2026-12-26", who)
    print("CZAS", a, round(time.time() - t0), "s, zapytań", n[0], "firm", len(D), "par", sum(map(len, D.values())))
for t in ("ORCL", "CRWV", "IREN", "CIFR", "GDDY", "WMT", "GOOGL", "APG", "WULF", "META", "NBIS", "SNOW", "XYL", "MSTR"):
    c = C.get(t, [0])[0]
    for k, d in sorted(D.get(c, {}).items()):
        L = sorted(d.values()); print("WYNIK", t, k, [(x[0], x[1], sorted(Y.get(x[2], []))) for x in L[:5]], len(L))
x = base64.b64encode(gzip.compress(json.dumps({inv[c][0]: [[r, v, sorted(d.values())[:12]] for (r, v), d in K.items()] for c, K in D.items()} | {"_Y": {k: sorted(v) for k, v in Y.items()}}).encode())).decode(); print("PACZKA", len(x) // 1024)
for i in range(0, len(x), 6000): print("B64:" + x[i:i + 6000])
