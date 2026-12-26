"""Jednorazowe badanie: dokładne zasady wybić na dziennych notowaniach z 5 lat. Tylko czyta dane i wypisuje wynik w logu."""
import datetime as dt, sys, time
import numpy as np, pandas as pd, yfinance as yf
Z = np.load("badania/cechy.npz"); T = [str(t) for t in Z["T"]]; ti = {t: i for i, t in enumerate(T)}; mon = np.array([dt.datetime.strptime(str(x), "%Y%m%d").toordinal() for x in Z["W"]])
if len(sys.argv) > 1: T = T[::int(sys.argv[1])]
px = {}
for i in range(0, len(T), 200):
    try:
        d = yf.download(T[i:i + 200], period="5y", interval="1d", group_by="ticker", auto_adjust=True, threads=True, progress=False)
        for t in T[i:i + 200]:
            if t in d.columns.get_level_values(0):
                x = d[t].dropna(subset=["Close"])
                if len(x) > 80: px[t] = x
    except Exception as e: print("paczka", i, e.__class__.__name__)
    time.sleep(1)
print("spolek", len(px), "dni", max(map(len, px.values())))
rows = []
for t, x in px.items():
    h, l, c, o, v = (x[k].astype(float).values for k in ("High", "Low", "Close", "Open", "Volume")); n = len(c); od = np.array([d.toordinal() for d in x.index.date])
    tr = np.fmax(h[1:] - l[1:], np.fmax(abs(h[1:] - c[:-1]), abs(l[1:] - c[:-1]))); N = np.full(n, np.nan); N[20] = tr[:20].mean()
    for j in range(21, n): N[j] = (19 * N[j - 1] + tr[j - 1]) / 20
    dv = pd.Series(c * v).rolling(20).median().shift(1).values
    for s, b in ((20, 10), (55, 20)):
        top = pd.Series(h).rolling(s).max().shift(1).values; low = {q: pd.Series(l).rolling(q).min().shift(1).values for q in (b, 2 * b, 4 * b)}; j = s + 1
        while j < n - 1:
            u = N[j - 1]
            if not (h[j] > top[j] and u > 0 and c[j - 1] >= 2 and dv[j] >= 3e6): j += 1; continue
            p = max(top[j], o[j]); st = p - 2 * u; res = []
            for q in (b, 2 * b, 4 * b):
                k = j; e = st if c[j] <= st else None
                while e is None and k < n - 1:
                    k += 1; y = max(st, low[q][k])
                    if l[k] <= y: e = min(y, o[k])
                res += [min(20, max(-3, ((e if e is not None else c[k]) - p) / (2 * u))), k - j]
                if q == b: k0 = k; pct = (e if e is not None else c[k]) / p - 1
            rows.append((t, s, od[j], pct, *res)); j = k0 + 1
d = pd.DataFrame(rows, columns=["t", "s", "o", "p", "R", "k", "R2", "k2", "R4", "k4"]); d["w"] = np.searchsorted(mon, d.o, "right") - 2; d = d[d.w >= 0]; d["y"] = [dt.date.fromordinal(x).year for x in d.o]
for f in ("firma", "vol", "maly_dodruk", "zysk", "marza", "sprzedaz", "sektor"): d[f] = Z[f][[ti[t] for t in d.t], d.w]
for s, g in d.groupby("s"):
    print(f"\n=== wybicia {s} dni: {len(g)}, sr. R {g.R.mean():+.3f}, plus {(g.p > 0).mean():.0%}, rocznie", g.groupby("y").R.mean().round(2).to_dict())
    for a, b in (("R", "k"), ("R2", "k2"), ("R4", "k4")): print(f"  wyjscie {a}: sr. {g[a].mean():+.3f}R, dni {g[b].mean():.0f}, na 10 sesji {10 * g[a].sum() / g[b].sum():+.3f}R", g.groupby("y")[a].mean().round(2).to_dict())
    for f in ("firma", "vol", "maly_dodruk", "zysk", "marza", "sprzedaz", "sektor"):
        e = g[(g[f] >= 0) & (g.w >= (20 if f in ("sektor", "vol") else 78))].copy()
        for a in ("R", "R4"): e["x" + a] = e[a] - e.groupby("w")[a].transform("mean")
        for q in (0, 1, 2, 3, 4) if f in ("firma", "vol") else (0, 4):
            k = e[e[f] == q]
            if len(k) < 100: continue
            z = k.groupby(k.w // 4).xR.agg(["sum", "count"]); mu = k.xR.mean(); se = np.sqrt(((z["sum"] - mu * z["count"]) ** 2).sum()) / z["count"].sum()
            print(f"  {f:12} {q}: {mu:+.3f}R t{mu / se:+.1f} n={len(k)} surowe {k.R.mean():+.3f} plus {(k.p > 0).mean():.0%} R4 {k.xR4.mean():+.3f}", k.groupby("y").xR.mean().round(2).to_dict())
