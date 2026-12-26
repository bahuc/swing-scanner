import sys, time, json, collections, gzip, base64
sys.path.insert(0, ".")
import swing_scanner_v13 as sc
t0 = time.time()
sc.PRO["m"] = {}; sc.load_universe()
cik = sc.pro_cik(); who = {v[0]: t for t, v in cik.items()}
print("WYNIK cik", len(who), round(time.time() - t0), flush=True)
R = {}
for a, b in (("2024-12-26", "2025-12-31"), ("2026-01-01", "2026-12-26")):
    t1 = time.time()
    try:
        z = sc.an_scan(a, b, who)
        R.update(z)
        print("WYNIK", a, len(z), "raportów", round(time.time() - t1), "s", dict(sorted(collections.Counter(x for v in z.values() for x in v[4]).items())), flush=True)
    except Exception as e:
        print("WYNIK", a, repr(e)[:300], flush=True)
b = base64.b64encode(gzip.compress(json.dumps({"R": {k: [who[v[0]], *v] for k, v in R.items()}}).encode())).decode()
for i in range(0, len(b), 3000):
    print("B64:" + b[i:i + 3000])
print("CZAS", round(time.time() - t0))
