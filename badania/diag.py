"""Jednorazowa próba Żółwia 2 na prawdziwych cenach. Nic nie zapisuje do bazy."""
import json, sys, time
sys.path.insert(0, ".")
import swing_scanner_v13 as m
out = {}
m.fb_put = lambda path, obj, **k: out.update({path: m.clean(obj)})
t = time.time()
m.turtle2_update()
r = out["swing/turtle2"]
print("czas", round(time.time() - t), "s")
for k in ("stk1", "stk2", "fut1", "fut2"):
    b = r[k]
    print(k, b["eq"][0], b["eq"][-1], "obsuniecie", b["dd"], b["sum"], "rynkow", len(b["plan"]) + len(b["open"]))
print("DANE " + json.dumps(r, ensure_ascii=False))
# proba 2: poprawiona porcja ponad limit
