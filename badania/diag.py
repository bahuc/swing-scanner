"""Jednorazowe: ostateczny sprawdzian Top typów i Bessy tym samym kodem co w skanerze (sys_table, sys_pick), na wszystkich spółkach.
Jak w dzienniku: kupno na otwarciu następnej sesji, ta sama spółka drugi raz dopiero po zakończeniu poprzedniej pozycji. Niczego nie zapisuje w bazie."""
import random, sys, time
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import swing_scanner_v13 as sc
t0 = time.time()
names = sorted(sc.load_universe()); a, b = names[:], names[:]; random.Random(11).shuffle(a); random.Random(23).shuffle(b)
px = sc.download_prices(["SPY"] + names, period="20y", track=False)
nt = lambda i: i.tz_localize(None) if i.tz else i
sp = px.pop("SPY").dropna(subset=["Close"]).astype(float); sp.index = nt(sp.index); spy = sp.Close; bear = set(spy.index[spy < spy.rolling(200).mean()])
F, OUT = [], {}
for t in list(px):
    df = px.pop(t); df.index = nt(df.index)
    f = sc.sys_table(df)
    if f is None: continue
    f = f[(f.c > 5) & (f.dv > 2e7) & ((f.index >= "2019-06-01") | f.index.isin(bear))]
    if f.empty: continue
    OUT[t] = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"])[["Open", "High", "Low", "Close"]].astype("float32")
    f = f.drop(columns=["o"]); fl = f.select_dtypes("float").columns; f[fl] = f[fl].astype("float32"); f["t"], f["d"] = t, f.index; F.append(f)
D = pd.concat(F, ignore_index=True); del F
print("LEK spolek", D.t.nunique(), "wierszy", len(D), round(time.time() - t0), "s", flush=True)
P = sc.sys_pick(D, spy); base = D.groupby("d").size(); last = spy.index[-1]
spos = {d: i for i, d in enumerate(spy.index)}; so, scl = sp.Open.values, spy.values
for key, H in sc.SYS_H.items():
    s = -1 if key == "bs" else 1; R, act = [], {}
    q = P[key]; q = q[q.d >= ("2019-12-01" if key in ("dip", "mom") else "2007-06-01")]
    for d, g in q.groupby("d"):
        for t, n in zip(g.t, g.n):
            x = OUT[t]; i = x.index.get_loc(d)
            if act.get(t, -1) >= i or i + H >= len(x): continue
            act[t] = i + H; e = float(x.Open.iloc[i + 1]); w = x.iloc[i + 1:i + H + 1]; j = spos.get(d)
            if not e > 0 or j is None or j + H >= len(scl): continue
            r = s * (float(w.Close.iloc[-1]) / e - 1); st = e - s * 2 * n; rs = r; hit = 0
            for oo, hh, ll in zip(w.Open, w.High, w.Low):
                if (s > 0 and ll <= st) or (s < 0 and hh >= st): rs = s * ((min(oo, st) if s > 0 else max(oo, st)) / e - 1); hit = 1; break
            pk = s * (float(w.High.max() if s > 0 else w.Low.min()) / e - 1)
            R.append((d, t, r, rs, hit, scl[j + H] / so[j + 1] - 1, pk))
    R = pd.DataFrame(R, columns=["d", "t", "r", "rs", "hit", "spy", "pk"]); R = R[R.r.abs() < 1.5]
    if R.empty: print("LEK", key, "brak"); continue
    g = R.groupby(R.d.dt.to_period("2W" if H <= 10 else "M")).apply(lambda z: (z.r - (s * z.spy if s > 0 else 0)).mean()); tt = g.mean() / (g.std() / len(g) ** .5)
    st = lambda z: f"n{len(z):5d} sr {100 * z.r.mean():+5.2f} med {100 * z.r.median():+5.2f} plus {100 * (z.r > 0).mean():4.1f}% SPY {100 * z.spy.mean():+5.2f} | stop2N: sr {100 * z.rs.mean():+5.2f} plus {100 * (z.rs > 0).mean():4.1f}% stop {100 * z.hit.mean():4.1f}% | zle10% {100 * z.r.quantile(.1):+5.1f} dobre10% {100 * z.r.quantile(.9):+5.1f} szczyt {100 * z.pk.median():+4.1f}"
    new = set((a if key != "mom" else b)[3600:])
    print(f"LEK {key:<4} {H} sesji, dni z typami {q.d.nunique()}, srednio na dzien {len(q) / max(1, q.d.nunique()):.1f}, t{tt:+4.1f} {st(R)}"); print(f"LEK {key:<4} spolki spoza wczesniejszych testow: {st(R[R.t.isin(new)])}")
    for y, z in R.groupby(R.d.dt.year): print(f"LEK    {y} {st(z)}", flush=True)
print("LEK koniec", round(time.time() - t0), "s")
