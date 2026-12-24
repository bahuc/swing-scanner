"""Jednorazowe: jaki codzienny ranking „top 10” spółek wypadał najlepiej (do zakładki Top typy). Kupno na otwarciu następnej sesji, wynik po 10 i 20 sesjach.
Połowa do 06.2024 służy do szukania, od 07.2024 do sprawdzenia. Niczego nie zapisuje w bazie."""
import random, sys, time
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import swing_scanner_v13 as sc
t0 = time.time()
names = sorted(sc.load_universe()); random.Random(11).shuffle(names)
px = sc.download_prices(["SPY"] + names[:3600], period="6y", track=False)
nt = lambda i: i.tz_localize(None) if i.tz else i
sp = px.pop("SPY").dropna(subset=["Close"]); sp.index = nt(sp.index); spy, spo = sp.Close.astype(float), sp.Open.astype(float)
F = []
for t in list(px):
    df = px.pop(t).dropna(subset=["Open", "High", "Low", "Close", "Volume"]).astype(float)
    if len(df) < 300: continue
    df.index = nt(df.index); o, h, l, c, v = (df[k] for k in ("Open", "High", "Low", "Close", "Volume")); pc = c.shift(1)
    dv = (c * v).rolling(20).mean(); ok = (c > 5) & (dv > 2e7)
    if ok.sum() < 20: continue
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    atr, N = tr.ewm(alpha=1/14, adjust=False).mean(), tr.ewm(alpha=1/20, adjust=False).mean(); dl = c.diff()
    s20, s50, s200 = (c.rolling(n).mean() for n in (20, 50, 200)); h20 = h.rolling(20).max().shift(1); va = v.rolling(20).mean()
    rsi2 = 100 - 100 / (1 + dl.clip(lower=0).ewm(alpha=.5, adjust=False).mean() / (-dl.clip(upper=0)).ewm(alpha=.5, adjust=False).mean())
    f = pd.DataFrame({"atrp": atr / c, "s20": c / s20 - 1, "s50": c / s50 - 1, "s200": c / s200 - 1, "s5200": s50 / s200 - 1, "rsi2": rsi2, "r5a": (c - c.shift(5)) / atr, "r5": c / c.shift(5) - 1,
        "r20": c / c.shift(20) - 1, "r60": c / c.shift(60) - 1, "mom": c.shift(21) / c.shift(252) - 1, "vr": v / va.shift(1), "vr3": v.rolling(3).mean() / va.shift(3), "dv": dv,
        "p20d": (c - h20) / atr, "h252": c / h.rolling(252).max(), "up5": (v > va.shift(5)).rolling(5).sum()}).astype("float32")
    e = o.shift(-1); up, dn = e + 2 * N, e - 2 * N; res = pd.Series(0, index=df.index, dtype="int8")
    for k in range(1, 11):
        hit = (res == 0) & (l.shift(-k) <= dn); res[hit] = -1; res[(res == 0) & (h.shift(-k) >= up)] = 1
    f["res"] = res
    for k in (5, 10, 20): f[f"f{k}"] = (c.shift(-k) / e - 1).astype("float32")
    f["t"], f["d"] = t, df.index
    F.append(f[ok & s200.notna() & f.mom.notna() & (f.atrp.between(.005, .15)) & c.shift(-10).notna()])
D = pd.concat(F, ignore_index=True); del F
for k in (5, 10, 20): D.loc[D[f"f{k}"].abs() > 1.5, f"f{k}"] = np.nan
D["t"] = D.t.astype("category"); G = D.groupby("d")
for k in (5, 10, 20): D[f"x{k}"] = D[f"f{k}"] - G[f"f{k}"].transform("mean"); D[f"m{k}"] = D[f"f{k}"] - D.d.map(spy.shift(-k) / spo.shift(-1) - 1)
D["mr"] = G.mom.rank(pct=True); D["rs"] = .5 * G.r20.rank(pct=True) + .5 * G.r60.rank(pct=True); D["lv"] = G.atrp.rank(pct=True, ascending=False); D["liq"] = G.dv.rank(pct=True); D["ra"] = (D.mom / D.atrp).groupby(D.d).rank(pct=True)
half = pd.Timestamp("2024-07-01"); D["o"] = D.d >= half
print("LEK spolek", D.t.nunique(), "wierszy", len(D), "dni", D.d.nunique(), round(time.time() - t0), "s", flush=True)
cl = lambda z, a, b: ((z - a) / (b - a)).clip(0, 1)
late = (D.r5 > .25) | (D.r5a > 3) | (D.p20d > 1)
up = (D.s50 > 0) & (D.s5200 > 0); big = D.dv > 1e8; dip = (D.mr > .8) & (D.rsi2 < 10); brk = D.p20d.between(0, .5)
vs = .45 * cl(D.vr3, 1, 3) + .3 * D.up5 / 5 + .15 * cl(D.vr, 1, 3); ts = .35 * cl(D.r5, -.02, .06) + .35 * cl(D.s50, 0, .1) + .3 * (D.p20d > 0)
pts = 25 * D.mr + 15 * D.ra + 15 * cl(D.h252, .7, 1) + 15 * D.liq + 10 * D.lv + 10 * (100 - D.rsi2) / 100 + 10 * up
V = {"losowe 10 z rynku": (D.dv > 0, pd.Series(np.random.default_rng(1).random(len(D)), index=D.index)),
     "obecny score (wolumen+trend)": (D.dv > 0, vs + ts), "obecny score bez spoznionych": (~late, vs + ts),
     "najsilniejszy rok": (D.dv > 0, D.mom), "najsilniejszy rok, trend, nie pozno": (up & ~late, D.mom), "sila / zmiennosc, trend, nie pozno": (up & ~late, D.ra),
     "sila / zmiennosc, blisko szczytu": (up & ~late & (D.h252 > .85), D.ra),
     "korekta silnej: najsilniejsze": (dip & ~late, D.mr), "korekta silnej: duzy obrot": (dip & big & ~late, D.mr), "korekta silnej: duzy obrot, trend": (dip & big & ~late & (D.s200 > 0), D.ra), "korekta silnej: najglebsza": (dip & big & (D.s200 > 0), -D.rsi2),
     "korekta silnej: duzy, zmiennosc<5%": (dip & big & (D.s200 > 0) & (D.atrp < .05), D.mr),
     "wybicie blisko, duzy obrot, spokojne": (brk & big & up & (D.atrp < .05) & ~late, D.mr), "wybicie blisko, silny rok": (brk & big & up & (D.mr > .8) & ~late, D.ra),
     "punkty 100": (~late, pts), "punkty 100, trend": (up & ~late, pts), "punkty 100, trend, duzy obrot": (up & big & ~late, pts), "punkty 100, trend, duzy, silny rok": (up & big & ~late & (D.mr > .8), pts),
     "silny rok, trend, duzy, RSI2 rosnaco": (up & big & ~late & (D.mr > .8), -D.rsi2), "silny rok, nad SMA200, duzy, RSI2 rosnaco": ((D.s200 > 0) & big & ~late & (D.mr > .8), -D.rsi2),
     "to samo, zmiennosc<5%": ((D.s200 > 0) & big & ~late & (D.mr > .8) & (D.atrp < .05), -D.rsi2), "to samo, blisko szczytu": ((D.s200 > 0) & big & ~late & (D.mr > .8) & (D.h252 > .8), -D.rsi2)}
reg = D.d.map(spy > spy.rolling(200).mean()).fillna(False).astype(bool)
def tt(z, k):
    g = z.groupby(z.d.dt.to_period("W" if k == 5 else "2W" if k == 10 else "M"))[f"x{k}"].mean().dropna(); return g.mean() / (g.std() / len(g) ** .5)
def st(z):
    w, q = (z.res == 1).sum(), (z.res == -1).sum(); return f"x10 {100 * z.x10.mean():+5.2f} x20 {100 * z.x20.mean():+5.2f} spy10 {100 * z.m10.mean():+5.2f} plus {100 * (z.f10 > 0).mean():4.1f}% 2N {100 * w / max(1, w + q):4.1f}%"
P = {}
for n, (m, r) in V.items():
    z = D[m].assign(r=r[m]); z = z.sort_values(["d", "r"], ascending=[True, False]).groupby("d").head(10); P[n] = z
    print(f"LEK {n:<42} na dzien {len(z) / D.d.nunique():4.1f} | A {st(z[~z.o])} | B {st(z[z.o])} | t10 {tt(z, 10):+4.1f} t20 {tt(z, 20):+4.1f} x5 {100 * z.x5.mean():+5.2f} med10 {100 * z.f10.median():+5.2f} zle10% {100 * z.f10.quantile(.1):+5.1f}", flush=True)
print("LEK == lata, x10 / spy10")
for n, z in P.items(): print(f"LEK {n:<42}", " ".join(f"{y}:{100 * q.x10.mean():+5.2f}/{100 * q.m10.mean():+5.2f}" for y, q in z.groupby(z.d.dt.year)), "| rynek nad SMA200", f"{100 * z.x10[reg[z.index]].mean():+5.2f}", "pod", f"{100 * z.x10[~reg[z.index]].mean():+5.2f}", flush=True)
print("LEK koniec", round(time.time() - t0), "s")
