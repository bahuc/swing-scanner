"""Jednorazowe: zasady znanych traderów i badań naukowych jako codzienny ranking „top 10” (do zakładki Top typy). Kupno na otwarciu następnej sesji.
Pierwsza połowa (do 06.2023) służy do szukania, druga (od 07.2023) do sprawdzenia. Niczego nie zapisuje w bazie."""
import random, sys, time
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import swing_scanner_v13 as sc
t0 = time.time()
names = sorted(sc.load_universe()); random.Random(23).shuffle(names)
px = sc.download_prices(["SPY"] + names[:3600], period="8y", track=False)
nt = lambda i: i.tz_localize(None) if i.tz else i
sp = px.pop("SPY").dropna(subset=["Close"]); sp.index = nt(sp.index); spy, spo = sp.Close.astype(float), sp.Open.astype(float)
F, H = [], (5, 10, 20, 40)
for t in list(px):
    df = px.pop(t).dropna(subset=["Open", "High", "Low", "Close", "Volume"]).astype(float)
    if len(df) < 320: continue
    df.index = nt(df.index); o, h, l, c, v = (df[k] for k in ("Open", "High", "Low", "Close", "Volume")); pc = c.shift(1)
    dv = (c * v).rolling(20).mean(); ok = (c > 5) & (dv > 2e7)
    if ok.sum() < 20: continue
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1); r = c / pc - 1
    atr, N = tr.ewm(alpha=1/14, adjust=False).mean(), tr.ewm(alpha=1/20, adjust=False).mean(); dl = c.diff()
    m10, m20, m50, m100, m150, m200 = (c.rolling(n).mean() for n in (10, 20, 50, 100, 150, 200)); h20, h55 = h.rolling(20).max().shift(1), h.rolling(55).max().shift(1); va = v.rolling(50).mean().shift(1)
    rsi2 = 100 - 100 / (1 + dl.clip(lower=0).ewm(alpha=.5, adjust=False).mean() / (-dl.clip(upper=0)).ewm(alpha=.5, adjust=False).mean())
    y, x = np.log(c), pd.Series(np.arange(len(c), dtype=float), index=c.index); cr = y.rolling(90).corr(x); sl = cr * y.rolling(90).std() / x.rolling(90).std()
    hh, ll = h.rolling(252).max(), l.rolling(252).min()
    f = pd.DataFrame({"atrp": atr / c, "s20": c / m20 - 1, "s50": c / m50 - 1, "s100": c / m100 - 1, "s200": c / m200 - 1, "rsi2": rsi2, "r5a": (c - c.shift(5)) / atr, "r5": c / c.shift(5) - 1,
        "r21": c / c.shift(21) - 1, "r63": c / c.shift(63) - 1, "r126": c / c.shift(126) - 1, "mom": c.shift(21) / c.shift(252) - 1, "rsw": .4 * (c / c.shift(63)) + .2 * (c / c.shift(126)) + .2 * (c / c.shift(189)) + .2 * (c / c.shift(252)),
        "h252": c / hh, "l252": c / ll, "vr": v / va, "dv": dv, "p20d": (c - h20) / atr, "p55d": (c - h55) / atr, "clen": (np.exp(sl * 252) - 1).clip(-1, 20) * cr ** 2,
        "smooth": (np.sign(r) * 1.0).rolling(231).mean().shift(21), "max21": r.rolling(21).max(), "gap90": r.abs().rolling(90).max(), "tight": (h.rolling(10).max() - l.rolling(10).min()) / atr,
        "big10": ((r > .05) & (v > 2 * va)).rolling(40).sum() - ((r > .05) & (v > 2 * va)).rolling(5).sum()}).astype("float32")
    f["mini"] = (c > m150) & (m150 > m200) & (m200 > m200.shift(21)) & (m50 > m150) & (c > m50) & (c >= 1.3 * ll) & (c >= .75 * hh)
    f["st2"] = (c > m150) & (m150 > m150.shift(21)); f["ma"] = (c > m10) & (m10 > m20)
    e = o.shift(-1); up, dn = e + 2 * N, e - 2 * N; res = pd.Series(0, index=df.index, dtype="int8")
    for k in range(1, 21):
        hit = (res == 0) & (l.shift(-k) <= dn); res[hit] = -1; res[(res == 0) & (h.shift(-k) >= up)] = 1
    f["res"] = res
    for k in H: f[f"f{k}"] = (c.shift(-k) / e - 1).astype("float32")
    f["t"], f["d"] = t, df.index
    F.append(f[ok & m200.notna() & f.mom.notna() & (f.atrp.between(.005, .15)) & c.shift(-20).notna()])
D = pd.concat(F, ignore_index=True); del F
for k in H: D.loc[D[f"f{k}"].abs() > 2, f"f{k}"] = np.nan
D["t"] = D.t.astype("category"); G = D.groupby("d")
for k in H: D[f"x{k}"] = D[f"f{k}"] - G[f"f{k}"].transform("mean"); D[f"m{k}"] = D[f"f{k}"] - D.d.map(spy.shift(-k) / spo.shift(-1) - 1)
R = {k: G[k].rank(pct=True) for k in ("mom", "rsw", "h252", "clen", "smooth", "max21", "atrp", "dv", "r21", "r63", "r126", "tight")}
half = pd.Timestamp("2023-07-01"); D["o"] = D.d >= half
print("LEK spolek", D.t.nunique(), "wierszy", len(D), "dni", D.d.nunique(), D.d.min().date(), D.d.max().date(), round(time.time() - t0), "s", flush=True)
late = (D.r5 > .25) | (D.r5a > 3) | (D.p20d > 1); mid = D.dv > 5e7; big = D.dv > 1e8; brk = D.p20d.between(0, .5); al = D.dv > 0; mini = D.mini.astype(bool) & (R["rsw"] >= .7)
frog = (R["mom"] > .8); own = (R["mom"] + R["clen"] + R["h252"] + R["smooth"] + (1 - R["max21"])) / 5; pull = 1 - D.rsi2 / 100
V = {"losowe 10": (al, pd.Series(np.random.default_rng(1).random(len(D)), index=D.index)),
     "Minervini: szablon trendu, najsilniejsze": (mini, D.rsw), "Minervini, nie pozno": (mini & ~late, D.rsw), "Minervini + wybicie 20 dni, wolumen 1,5x": (mini & brk & (D.vr > 1.5), D.rsw), "Minervini + ciasno (VCP)": (mini & ~late, -D.tight),
     "Weinstein: faza 2, wybicie 55 dni": (D.st2.astype(bool) & (D.p55d.between(0, 1)) & (D.vr > 1.5), D.rsw), "O'Neil: blisko szczytu, RS>80, wolumen": ((D.h252 > .9) & (R["rsw"] > .8) & (D.vr > 1.5) & (D.p20d > 0) & ~late, D.vr),
     "George-Hwang: najblizej 52-tyg. szczytu": (al, D.h252), "Clenow: slope x R2": ((D.s100 > 0) & (D.gap90 < .15), D.clen), "Clenow, duzy obrot, nie pozno": ((D.s100 > 0) & (D.gap90 < .15) & big & ~late, D.clen),
     "Zaba: silny rok, najgladszy": (frog, D.smooth), "Zaba, trend, nie pozno": (frog & mini & ~late, D.smooth), "Zaba, mala loteria": (frog & (R["max21"] < .5) & ~late, D.smooth),
     "Qullamaggie: top 1/3/6 mies., ciasno": (((R["r21"] > .96) | (R["r63"] > .96) | (R["r126"] > .96)) & D.ma.astype(bool) & (D.tight < 4), -D.tight), "Qullamaggie + wybicie": (((R["r63"] > .95) | (R["r126"] > .95)) & brk & (D.vr > 1.5), D.r63),
     "Connors: RSI2<10 nad SMA200": ((D.s200 > 0) & (D.rsi2 < 10), -D.rsi2), "Connors + silny rok": ((D.s200 > 0) & (D.rsi2 < 10) & frog, -D.rsi2), "Connors + Minervini": (mini & (D.rsi2 < 15), D.rsw), "Connors + Zaba": ((D.s200 > 0) & (D.rsi2 < 15) & frog, D.smooth), "Connors + Clenow": ((D.s200 > 0) & (D.rsi2 < 15) & (D.gap90 < .15), D.clen),
     "po duzym dniu (jak PEAD), trend": (mini & (D.big10 > 0) & ~late, D.rsw), "po duzym dniu + korekta": ((D.s50 > 0) & (D.big10 > 0) & (D.rsi2 < 20), D.rsw),
     "MOJ: sila+gladko+szczyt": (mid & ~late & (D.s200 > 0), own), "MOJ + korekta 30%": (mid & ~late & (D.s200 > 0), .7 * own + .3 * pull), "MOJ + korekta 50%": (mid & ~late & (D.s200 > 0), .5 * own + .5 * pull),
     "MOJ, najlepsza 1/5 i RSI2 rosnaco": (mid & ~late & (D.s200 > 0) & (own > .75), pull), "MOJ, 1/5, RSI2 rosnaco, zmiennosc>2%": (mid & ~late & (D.s200 > 0) & (own > .7) & (D.atrp > .02), pull), "MOJ, duzy obrot, 1/5, RSI2": (big & ~late & (D.s200 > 0) & (own > .75), pull),
     "Mom+szczyt, bez loterii, RSI2 rosnaco": (mid & ~late & (D.s200 > 0) & frog & (D.h252 > .8) & (R["max21"] < .7), pull), "Silny rok (10%), RSI2 rosnaco": (mid & ~late & (D.s200 > 0) & (R["mom"] > .9), pull), "Silny rok (10%), Clenow gora, RSI2": (mid & ~late & (D.s200 > 0) & (R["mom"] > .85) & (R["clen"] > .7), pull)}
reg = D.d.map(spy > spy.rolling(200).mean()).fillna(False).astype(bool)
def tt(z, k):
    g = z.groupby(z.d.dt.to_period("2W" if k == 10 else "M"))[f"x{k}"].mean().dropna(); return g.mean() / (g.std() / len(g) ** .5)
def st(z):
    w, q = (z.res == 1).sum(), (z.res == -1).sum(); return f"x10 {100 * z.x10.mean():+5.2f} x20 {100 * z.x20.mean():+5.2f} spy20 {100 * z.m20.mean():+5.2f} plus20 {100 * (z.f20 > 0).mean():4.1f}% 2N {100 * w / max(1, w + q):4.1f}%"
P = {}
for n, (m, r) in V.items():
    z = D[m].assign(r=r[m]); z = z.sort_values(["d", "r"], ascending=[True, False]).groupby("d").head(10); P[n] = z
    print(f"LEK {n:<42} {len(z) / D.d.nunique():4.1f}/d | A {st(z[~z.o])} | B {st(z[z.o])} | t10 {tt(z, 10):+4.1f} t20 {tt(z, 20):+4.1f} x5 {100 * z.x5.mean():+5.2f} x40 {100 * z.x40.mean():+5.2f} med20 {100 * z.f20.median():+5.2f} zle10% {100 * z.f20.quantile(.1):+5.1f} atr {100 * z.atrp.median():3.1f}", flush=True)
print("LEK == lata x20/spy20")
for n, z in P.items(): print(f"LEK {n:<42}", " ".join(f"{str(y)[2:]}:{100 * q.x20.mean():+5.2f}/{100 * q.m20.mean():+5.2f}" for y, q in z.groupby(z.d.dt.year)), "| nad SMA200", f"{100 * z.f20[reg[z.index]].mean():+5.2f}", "pod", f"{100 * z.f20[~reg[z.index]].mean():+5.2f}", flush=True)
print("LEK koniec", round(time.time() - t0), "s")
