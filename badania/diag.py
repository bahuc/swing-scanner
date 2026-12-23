import sys,json; from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import swing_scanner_v13 as sc
db={}
sc.fb_get=lambda p: db.get(p); sc.fb_put=lambda p,o,critical=False: db.__setitem__(p,json.loads(json.dumps(sc.clean(o),default=str))) or True
ape=sc.fetch_apewisdom()
out=sc.run_buzz(ape, full=True)
R=db["swing/buzz"]["rows"]
print("RAZEM",len(R),"male",sum(r.get("small") or 0 for r in R),"rozmiar",len(json.dumps(db["swing/buzz"])),"track",len(db.get("swing/buzz_track") or {}))
for r in R:
    if r.get("small"): print("ROW",r["ticker"],r["m"],r["prev"],"up",r.get("up"),"$",r["price"],"1d",r.get("ret_1d"),"5d",r.get("ret_5d"),"live",(r.get("live") or {}).get("chg"),"mc",r.get("mcap"),"sh",r.get("short"),"news",r.get("news"),r.get("about"),r.get("tags"),"K",r.get("k"),"R",r.get("risk"),"H",r.get("heat"))
for r in R:
    if r.get("tags"): print("TAG",r["ticker"],r["tags"],r["heads"][:3])
