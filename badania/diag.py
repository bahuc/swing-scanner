"""Jednorazowe: czy wejścia w sektorze, który danego dnia rośnie, wypadały lepiej. Na bazie badania 4: czym różniły się wejścia, które zarobiły 2N, od tych, które najpierw spadły o 2N (stop Żółwi), w ciągu 10 sesji.
Kupno na otwarciu następnej sesji. Połowa do 06.2024 służy do szukania, od 07.2024 do sprawdzenia. Niczego nie zapisuje w bazie."""
import random, sys, time
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import swing_scanner_v13 as sc
t0 = time.time()
names = sorted(sc.load_universe()); random.Random(7).shuffle(names)
px = sc.download_prices(["SPY"] + list(sc.SECTOR_ETFS) + names[:2600], period="6y", track=False)
nt = lambda i: i.tz_localize(None) if i.tz else i
spy = px.pop("SPY").dropna(subset=["Close"]).Close; spy.index = nt(spy.index)
E = {e: px.pop(e).Close.dropna().astype(float) for e in list(sc.SECTOR_ETFS) if e in px}
for z in E.values(): z.index = nt(z.index)
E = pd.DataFrame(E).reindex(spy.index); E1 = E.pct_change(fill_method=None); XR = E1.sub(spy.pct_change(), axis=0); E5, E20 = E / E.shift(5) - 1, E / E.shift(20) - 1; S1, S5, S20 = (spy / spy.shift(n) - 1 for n in (1, 5, 20))
K, F = 10, []
for t, df in px.items():
    df = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).astype(float)
    if len(df) < 300: continue
    df.index = nt(df.index); o, h, l, c, v = (df[k] for k in ("Open", "High", "Low", "Close", "Volume")); pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    atr, N = tr.ewm(alpha=1/14, adjust=False).mean(), tr.ewm(alpha=1/20, adjust=False).mean()
    s20, s50, s200 = (c.rolling(n).mean() for n in (20, 50, 200)); dl = c.diff()
    rsi = lambda n: 100 - 100 / (1 + dl.clip(lower=0).ewm(alpha=1/n, adjust=False).mean() / (-dl.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean())
    h20 = h.rolling(20).max().shift(1)
    f = pd.DataFrame({"c": c, "atrp": atr / c, "s20": c / s20 - 1, "s50": c / s50 - 1, "s200": c / s200 - 1, "rsi2": rsi(2), "rsi": rsi(14), "r1": c / pc - 1,
        "r5a": (c - c.shift(5)) / atr, "r5": c / c.shift(5) - 1, "r20": c / c.shift(20) - 1, "r60": c / c.shift(60) - 1, "mom": c.shift(21) / c.shift(252) - 1,
        "vr": v / v.rolling(20).mean().shift(1), "vr3": v.rolling(3).mean() / v.rolling(20).mean().shift(3), "av": v.rolling(20).mean(), "v": v, "dv": (c * v).rolling(20).mean(),
        "gap": o / pc - 1, "p20d": (c - h20) / atr, "brk": h > h20, "h252": c / h.rolling(252).max(), "clv": (c - l) / (h - l).replace(0, np.nan),
        "base": (h.rolling(20).max() - l.rolling(20).min()).shift(1) / atr}).astype("float32")
    e = o.shift(-1); up, dn = e + 2 * N, e - 2 * N; res = pd.Series(0, index=df.index, dtype="int8")
    for k in range(1, K + 1):
        op = res == 0; hit = op & (l.shift(-k) <= dn); res[hit] = -1; res[(res == 0) & (h.shift(-k) >= up)] = 1
    f["res"] = res; f["f"] = (c.shift(-K) / e - 1).astype("float32"); f["t"], f["d"] = t, df.index
    q = c.pct_change().sub(spy.pct_change().reindex(c.index)); co = XR.reindex(c.index).corrwith(q)      # sektor = ETF, z którym spółka najmocniej chodzi (po odjęciu rynku)
    if co.isna().all() or co.max() < .15: continue
    b = co.idxmax()
    for k, z in (("se1", E1[b]), ("sx1", E1[b] - S1), ("sx5", E5[b] - S5), ("sx20", E20[b] - S20)): f[k] = z.reindex(f.index).astype("float32")
    F.append(f[(c > 2) & (f.dv > 2e6) & s200.notna() & (f.atrp.between(.008, .15)) & c.shift(-K).notna()])
D = pd.concat(F, ignore_index=True); del F
D.loc[D.f.abs() > 1.5, "f"] = np.nan
D["x"] = D.f - D.groupby("d").f.transform("mean"); G = D.groupby("d")
D["rs"] = (.5 * G.r20.rank(pct=True) + .5 * G.r60.rank(pct=True)); D["mr"] = G.mom.rank(pct=True)
s50, s200 = (spy > spy.rolling(n).mean() for n in (50, 200)); D["m50"] = D.d.map(s50).fillna(False).astype(bool); D["m200"] = D.d.map(s200).fillna(False).astype(bool); D["m5"] = D.d.map(spy / spy.shift(5) - 1)
D["br"] = G.s50.transform(lambda z: (z > 0).mean())
half = pd.Timestamp("2024-07-01"); D["o"] = D.d >= half
calm = (D.r5 <= .25) & ~((D.gap > .05) & (D.vr > 3) & (D.clv > .6)) & (D.r5a <= 3)
MF = (D.vr >= 1.5) & (D.av > 5e5) & (D.v > 5e5); B = D.brk > 0
SET = {"WSZYSTKIE": D.c > 0, "ok-zolw": B & D.p20d.between(0, .5) & calm, "ok-mf": MF & (D.s50 > 0) & calm, "dip": (D.mr > .8) & (D.rsi2 < 10), "za-pozno": (D.r5 > .25) | (B & (D.p20d > 1))}
SET = {"rynek": D.c > 5, "wybicie blisko (dobry/najlepszy czas)": B & D.p20d.between(0, .5) & calm & (D.s50 > 0), "Moj filtr nad SMA50": MF & (D.s50 > 0) & calm}
C = {"sektor dzis rosnie": D.se1 > 0, "sektor dzis > +1%": D.se1 > .01, "sektor dzis lepszy niz S&P": D.sx1 > 0, "sektor dzis lepszy o 0,5%": D.sx1 > .005, "sektor 5 dni lepszy": D.sx5 > 0, "sektor 20 dni lepszy": D.sx20 > 0}
def st(z):
    w, q = (z.res == 1).sum(), (z.res == -1).sum(); return f"n{len(z):7d} w{100 * w / max(1, w + q):5.1f}% x{100 * z.x.mean():+5.2f}%"
print("LEK spolek", D.t.nunique(), "wierszy", len(D), round(time.time() - t0), "s")
for sn, m in SET.items():
    S = D[m]; print(f"LEK == {sn}")
    for cn, cm in C.items():
        k = cm[m]; g = S.assign(k=k, w=S.d.dt.to_period("2W")).groupby(["w", "k"]).x.mean().unstack(); g = (g[True] - g[False]).dropna(); tt = g.mean() / (g.std() / len(g) ** .5)
        print(f"LEK {cn:<27} A tak {st(S[k & ~S.o])} nie {st(S[~k & ~S.o])} | B tak {st(S[k & S.o])} nie {st(S[~k & S.o])} t{tt:+4.1f}", flush=True)
