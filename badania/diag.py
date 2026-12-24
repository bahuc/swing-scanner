"""Jednorazowe: co zarabiało, gdy S&P 500 był pod średnią z 200 dni (do zakładki na bessę). Kupno albo krótka sprzedaż na otwarciu następnej sesji.
Uwaga: spółki, które upadły, nie są w danych, więc wyniki kupna są zawyżone, a krótkiej sprzedaży zaniżone. Niczego nie zapisuje w bazie."""
import random, sys, time
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import swing_scanner_v13 as sc
t0 = time.time()
ET = ["SH", "PSQ", "GLD", "TLT", "IEF", "UUP", "DBC", "XLU", "XLP", "XLV", "XLE", "BIL"]
names = sorted(sc.load_universe()); random.Random(5).shuffle(names)
px = sc.download_prices(["SPY"] + ET + names[:2600], period="20y", track=False)
nt = lambda i: i.tz_localize(None) if i.tz else i
sp = px.pop("SPY").dropna(subset=["Close"]).astype(float); sp.index = nt(sp.index); spy = sp.Close
def rsi2(c):
    dl = c.diff(); return 100 - 100 / (1 + dl.clip(lower=0).ewm(alpha=.5, adjust=False).mean() / (-dl.clip(upper=0)).ewm(alpha=.5, adjust=False).mean())
bear = spy < spy.rolling(200).mean(); b50 = spy < spy.rolling(50).mean(); sr = rsi2(spy); bd = set(spy.index[bear]); H = (5, 10, 20)
E = {e: px.pop(e).dropna(subset=["Close"]).astype(float) for e in ET if e in px}
for z in E.values(): z.index = nt(z.index)
F = []
for t in list(px):
    df = px.pop(t).dropna(subset=["Open", "High", "Low", "Close", "Volume"]).astype(float)
    if len(df) < 320: continue
    df.index = nt(df.index); o, h, l, c, v = (df[k] for k in ("Open", "High", "Low", "Close", "Volume")); pc = c.shift(1)
    dv = (c * v).rolling(20).mean(); ok = (c > 5) & (dv > 1e7) & df.index.isin(bd)
    if ok.sum() < 5: continue
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1); atr, N = tr.ewm(alpha=1/14, adjust=False).mean(), tr.ewm(alpha=1/20, adjust=False).mean()
    m50, m200 = c.rolling(50).mean(), c.rolling(200).mean(); r = c / pc - 1
    f = pd.DataFrame({"atrp": atr / c, "s50": c / m50 - 1, "s200": c / m200 - 1, "s5200": m50 / m200 - 1, "rsi2": rsi2(c), "r5a": (c - c.shift(5)) / atr, "mom": c.shift(21) / c.shift(252) - 1, "r60": c / c.shift(60) - 1, "dv": dv,
        "h252": c / h.rolling(252).max(), "l252": c / l.rolling(252).min(), "d20": (l.rolling(20).min().shift(1) - c) / atr, "d55": (l.rolling(55).min().shift(1) - c) / atr, "u20": (c - h.rolling(20).max().shift(1)) / atr, "vr": v / v.rolling(50).mean().shift(1)}).astype("float32")
    e = o.shift(-1)
    for s, nm in ((1, "L"), (-1, "S")):
        up, dn = e + 2 * N, e - 2 * N; res = pd.Series(0, index=df.index, dtype="int8")
        for k in range(1, 21):
            bad, good = ((l.shift(-k) <= dn), (h.shift(-k) >= up)) if s > 0 else ((h.shift(-k) >= up), (l.shift(-k) <= dn)); hit = (res == 0) & bad; res[hit] = -1; res[(res == 0) & good] = 1
        f["r" + nm] = res
    for k in H: f[f"f{k}"] = (c.shift(-k) / e - 1).astype("float32")
    f["t"], f["d"] = t, df.index
    F.append(f[ok & m200.notna() & f.mom.notna() & (f.atrp.between(.005, .2)) & c.shift(-20).notna()])
D = pd.concat(F, ignore_index=True); del F
for k in H: D.loc[D[f"f{k}"].abs() > 1.5, f"f{k}"] = np.nan
D["t"] = D.t.astype("category"); G = D.groupby("d"); D["mr"] = G.mom.rank(pct=True); D["q6"] = G.r60.rank(pct=True); D["lv"] = G.atrp.rank(pct=True); D["ra"] = (D.mom / D.atrp).groupby(D.d).rank(pct=True); D["liq"] = G.dv.rank(pct=True)
for k in H: D[f"x{k}"] = D[f"f{k}"] - G[f"f{k}"].transform("mean")
D["sr"] = D.d.map(sr); D["b50"] = D.d.map(b50); big = D.liq > .5; al = D.dv > 0
EP = [("2007-09", "2007", "2009"), ("2010-12", "2010", "2012"), ("2015-16", "2015", "2016"), ("2018-19", "2018", "2019"), ("2020", "2020", "2020"), ("2022-23", "2022", "2023"), ("2025-26", "2025", "2026")]
print("LEK spolek", D.t.nunique(), "wierszy", len(D), "dni bessy", D.d.nunique(), {n: D.d[D.d.dt.year.between(int(a), int(b))].nunique() for n, a, b in EP}, round(time.time() - t0), "s", flush=True)
dip = (D.rsi2 < 10); dn = (D.s50 < 0) & (D.s5200 < 0)
V = {"L wszystkie spolki": (1, al, pd.Series(np.random.default_rng(1).random(len(D)), index=D.index)),
     "L korekta silnej, duzy obrot, nad SMA200": (1, dip & (D.mr > .8) & big & (D.s200 > 0), D.ra), "L korekta silnej, nad SMA200, zmiennosc nizsza": (1, dip & (D.mr > .8) & big & (D.s200 > 0) & (D.atrp < .05), D.ra),
     "L korekta silnej, gdy S&P RSI2<10": (1, dip & (D.mr > .8) & big & (D.s200 > 0) & (D.sr < 10), D.ra), "L korekta silnej, gdy S&P RSI2>50": (1, dip & (D.mr > .8) & big & (D.s200 > 0) & (D.sr > 50), D.ra),
     "L liderzy przy szczycie roku": (1, (D.h252 > .95) & (D.s200 > 0) & big & (D.r5a < 3), D.ra), "L najspokojniejsze": (1, big, -D.atrp), "L najspokojniejsze nad SMA200": (1, big & (D.s200 > 0) & (D.s50 > 0), -D.atrp), "L wybicie 20 dni w gore, lider": (1, (D.u20.between(0, .5)) & (D.s200 > 0) & (D.mr > .8) & big, D.ra),
     "L przecenione mocno (RSI2<5), najslabsze": (1, (D.rsi2 < 5) & (D.mr < .2) & big, -D.mom),
     "S wszystkie spolki": (-1, al, pd.Series(np.random.default_rng(2).random(len(D)), index=D.index)), "S wybicie dolka 20 dni": (-1, D.d20.between(0, .5) & dn & big, -D.ra), "S wybicie dolka 55 dni (Zolw)": (-1, D.d55.between(0, .5) & dn & big, -D.ra), "S dolek 55 dni, najslabsze": (-1, D.d55.between(0, 1) & dn & big & (D.mr < .3), -D.mom),
     "S odbicie slabej (RSI2>90) pod SMA200": (-1, (D.rsi2 > 90) & (D.mr < .2) & (D.s200 < 0) & big, -D.ra), "S odbicie slabej, S&P pod SMA50": (-1, (D.rsi2 > 90) & (D.mr < .2) & (D.s200 < 0) & big & D.b50.astype(bool), -D.ra), "S odbicie slabej, S&P RSI2>90": (-1, (D.rsi2 > 90) & (D.mr < .2) & (D.s200 < 0) & big & (D.sr > 90), -D.ra),
     "S odbicie slabej, zmiennosc<6%": (-1, (D.rsi2 > 90) & (D.mr < .3) & (D.s200 < 0) & big & (D.atrp < .06), -D.ra), "S wczoraj silne, pekaja (pod SMA50, bylo gora)": (-1, (D.mr > .7) & (D.s50 < 0) & D.d20.between(0, 1) & big, D.atrp), "S odbicie do SMA50 od dolu": (-1, (D.s50.between(-.02, .01)) & (D.s5200 < 0) & (D.s200 < 0) & (D.r5a > 1.5) & big, -D.ra), "S najbardziej zmienne": (-1, big, D.atrp), "S najbardziej zmienne po odbiciu": (-1, big & (D.rsi2 > 90) & (D.s200 < 0), D.atrp)}
def tt(z, s, k):
    g = z.groupby(z.d.dt.to_period("M"))[f"f{k}"].mean().dropna() * s; return g.mean() / (g.std() / len(g) ** .5)
for n, (s, m, r) in V.items():
    z = D[m].assign(r=r[m]); z = z.sort_values(["d", "r"], ascending=[True, False]).groupby("d").head(10); R = z.rL if s > 0 else z.rS; w, q = (R == 1).sum(), (R == -1).sum()
    print(f"LEK {n:<48} {len(z) / D.d.nunique():4.1f}/d zysk5 {100 * s * z.f5.mean():+5.2f} zysk10 {100 * s * z.f10.mean():+5.2f} zysk20 {100 * s * z.f20.mean():+5.2f} ponad rynek10 {100 * s * z.x10.mean():+5.2f} plus10 {100 * (s * z.f10 > 0).mean():4.1f}% 2N {100 * w / max(1, w + q):4.1f}% t10 {tt(z, s, 10):+4.1f} zle10% {100 * (s * z.f10).quantile(.1):+5.1f} |",
          " ".join(f"{e}:{100 * s * q2.f10.mean():+5.2f}({100 * s * q2.x10.mean():+5.2f})" for e, a, b in EP for q2 in [z[z.d.dt.year.between(int(a), int(b))]] if len(q2) > 20), flush=True)
print("LEK == ETF w dniach bessy: srednio po 20 sesjach, na plusie")
C = pd.DataFrame({k: v.Close for k, v in E.items()}).reindex(spy.index); O = pd.DataFrame({k: v.Open for k, v in E.items()}).reindex(spy.index); R20 = C.shift(-20) / O.shift(-1) - 1; R60 = C / C.shift(60) - 1; m = bear.reindex(C.index).fillna(False)
for k in C:
    z = R20[k][m].dropna(); u = R20[k][m & (R60[k] > 0)].dropna()
    print(f"LEK {k:<4} n{len(z):5d} {100 * z.mean():+5.2f}% plus {100 * (z > 0).mean():4.1f}% | gdy rosl 60 dni: n{len(u):5d} {100 * u.mean():+5.2f}% |", " ".join(f"{e}:{100 * z[(z.index.year >= int(a)) & (z.index.year <= int(b))].mean():+5.2f}" for e, a, b in EP), flush=True)
q = R60.drop(columns=["BIL"]).where(R60.drop(columns=["BIL"]) > 0).rank(axis=1, ascending=False); z = R20.drop(columns=["BIL"]).where(q <= 3)[m].stack(); print(f"LEK ETF top 3 wg 60 dni: {100 * z.mean():+5.2f}% plus {100 * (z > 0).mean():4.1f}% |", " ".join(f"{e}:{100 * z[(z.index.get_level_values(0).year >= int(a)) & (z.index.get_level_values(0).year <= int(b))].mean():+5.2f}" for e, a, b in EP))
z = (spy.shift(-20) / sp.Open.shift(-1) - 1)[m].dropna(); print(f"LEK SPY w bessie 20 sesji {100 * z.mean():+5.2f}% |", " ".join(f"{e}:{100 * z[(z.index.year >= int(a)) & (z.index.year <= int(b))].mean():+5.2f}" for e, a, b in EP)); print("LEK koniec", round(time.time() - t0), "s")
