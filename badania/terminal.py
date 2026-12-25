"""Jednorazowy podgląd Terminala na prawdziwych danych. Nic nie zapisuje do bazy: wynik trafia do logu."""
import base64, collections, gzip, json, sys, time
sys.path.insert(0, ".")
import swing_scanner_v13 as sc
DB = {}
def get(p):
    n = DB
    for k in p.split("/"):
        n = n.get(k) if isinstance(n, dict) else None
    return n
def put(p, o, critical=True, merge=False):
    o = json.loads(json.dumps(sc.clean(o), default=str)); *a, k = p.split("/"); n = DB
    for x in a: n = n.setdefault(x, {})
    if merge: n.setdefault(k, {}).update(o)
    else: n[k] = o
    return True
sc.fb_get, sc.fb_put, sc.FB["url"] = get, put, "x"
sc.load_universe()
for mode in ("full", "ext", "closed"):
    t = time.time(); sc.TERM["news_ts"] = 0; sc.term_update(mode); print("PRZEBIEG", mode, round(time.time() - t, 1), "s", sc.SOURCE_STATUS, flush=True)
w = DB["swing"]; print({k: (len(v), len(json.dumps(v)) // 1024) for k, v in w.items()})
print("źródła", collections.Counter((r["s"], r["l"]) for r in w["tnews"]["r"]).most_common(40)); print("tematy", collections.Counter(k for r in w["tnews"]["r"] for k in r.get("k") or []))
print("fund z kwartałami", sum(bool(f.get("q")) for f in w["fund"].values()), "z celem", sum(bool(f.get("tg")) for f in w["fund"].values()), "newsy puste", sum(not c.get("r") for c in w["cnews"].values()))
pick = [t for t in "MU NVDA UUUU IREN RKLB BEP GME AAPL MP AGLT".split()] + [r["t"] for r in w["term"]["mv"]["up"][:3]]
out = {k: w[k] for k in ("term", "tnews", "term_idx")} | {k: {t: w[k][t] for t in pick if t in w.get(k, {})} for k in ("co", "fund", "cnews")}
b = base64.b64encode(gzip.compress(json.dumps(out).encode())).decode()
for i in range(0, len(b), 4000): print("DANE:" + b[i:i + 4000])
