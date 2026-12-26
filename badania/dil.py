"""Jednorazowa próba: czy da się odczytać oprocentowanie nowych pożyczek. Nic nie zapisuje do bazy."""
import json, re, sys, time
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, ".")
import swing_scanner_v13 as sc
CIK = {"ORCL": 1341439, "IREN": 1878848, "CRWV": 1769628}
A, B = "2026-09-26", "2026-12-26"
def q(text, a=A, b=B, **k):
    h = (sc.sec_get(sc.EFTS, {"q": text, "dateRange": "custom", "startdt": a, "enddt": b, **k}) or {}).get("hits") or {}
    return (h.get("total") or {}).get("value"), h.get("hits") or []
def show(h): s = h["_source"]; return (s.get("file_date"), s.get("form") or s.get("root_forms"), s.get("file_type"), (s.get("display_names") or [""])[0][:40], h["_id"])
for t, c in CIK.items():
    for p in ('"notes due"', '"yield to maturity"', '"interest rate" "aggregate principal amount"'):
        n, H = q(p, "2025-12-26", B, ciks=f"{c:010d}", forms="8-K,6-K,424B2,424B5,FWP")
        print("FIRMA", t, p, n, [show(h) for h in H[:5]])
for r in ("5.250%", "7.125%", "9.250%", "0.25%", "0.00%"):
    for w in ("{} notes due", "{} senior notes due", "{} convertible senior notes due"):
        n, H = q('"' + w.format(r) + '"', forms="8-K,6-K,424B2,424B5,FWP")
        print("RATA", w.format(r), n, [show(h)[:4] for h in H[:3]])
for t, c in CIK.items():
    F = (sc.sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{c:010d}.json") or {}).get("facts") or {}
    for k in ("DebtInstrumentInterestRateStatedPercentage", "DebtInstrumentInterestRateEffectivePercentage", "DebtWeightedAverageInterestRate", "LongTermDebtWeightedAverageInterestRate"):
        x = ((F.get("us-gaap") or {}).get(k) or {}).get("units", {}).get("pure") or []
        print("XBRL", t, k, [(v["end"], v["val"]) for v in x[-6:]])
for t, n in (("ORCL", "Oracle"), ("IREN", "IREN"), ("CRWV", "CoreWeave")):
    for p in (f'"{n}" prices notes offering when:365d', f'"{n}" bonds yield OR coupon OR "% notes" when:90d'):
        try:
            s, b = sc.rss_get(sc.GNEWS, {"q": p, "hl": "en-US", "gl": "US", "ceid": "US:en"})
            L = re.findall(r"<item><title>(.*?)</title>.*?<pubDate>(.*?)</pubDate>", b.decode(), re.S)
            print("NEWS", t, p, s, len(L)); [print("   ", d[5:16], x[:170]) for x, d in L if "%" in x or re.search(r"pric|yield|coupon", x, re.I)][:0]
        except Exception as e: print("NEWS", t, repr(e)[:150])
