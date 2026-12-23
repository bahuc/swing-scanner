"""Jednorazowe: czy wejście spełniające wszystkie warunki naraz wypadało lepiej. Na bazie badania 4: czym różniły się wejścia, które zarobiły 2N, od tych, które najpierw spadły o 2N (stop Żółwi), w ciągu 10 sesji.
Kupno na otwarciu następnej sesji. Połowa do 06.2024 służy do szukania, od 07.2024 do sprawdzenia. Niczego nie zapisuje w bazie."""
import random, sys, time
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import swing_scanner_v13 as sc
t0 = time.time()
names = sorted(sc.load_universe()); random.Random(7).shuffle(names)
px = sc.download_prices(["SPY"] + names[:2600], period="6y", track=False)
nt = lambda i: i.tz_localize(None) if i.tz else i
spy = px.pop("SPY").dropna(subset=["Close"]).Close; spy.index = nt(spy.index)
K, F = 10, []
for t, df in px.items():
    df = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).astype(float)
    if len(df) < 300: continue
    df.index = nt(df.index); o, h, l, c, v = (df[k] for k in ("Open", "High", "Low", "Close", "Volume")); pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    atr, N = tr.ewm(alpha=1/14, adjust=False).mean(), tr.ewm(alpha=1/20, adjust=False).mean()
    s20, s50, s200 = (c.rolling(n).mean() for n in (20, 50, 200)); dl = c.diff()
    rsi = lambda n: 100 - 100 / (1 + dl.clip(lower=0).ewm(alpha=1/n, adjust=False).mean() / (-dl.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean())
    h20 = h.rolling(20).max().shift(1); h55 = h.rolling(55).max().shift(1)
    f = pd.DataFrame({"c": c, "atrp": atr / c, "s20": c / s20 - 1, "s50": c / s50 - 1, "s200": c / s200 - 1, "rsi2": rsi(2), "rsi": rsi(14), "r1": c / pc - 1,
        "r5a": (c - c.shift(5)) / atr, "r5": c / c.shift(5) - 1, "r20": c / c.shift(20) - 1, "r60": c / c.shift(60) - 1, "mom": c.shift(21) / c.shift(252) - 1,
        "vr": v / v.rolling(20).mean().shift(1), "vr3": v.rolling(3).mean() / v.rolling(20).mean().shift(3), "av": v.rolling(20).mean(), "v": v, "dv": (c * v).rolling(20).mean(),
        "gap": o / pc - 1, "p20d": (c - h20) / atr, "brk": h > h20, "b55": h > h55, "h252": c / h.rolling(252).max(), "clv": (c - l) / (h - l).replace(0, np.nan),
        "base": (h.rolling(20).max() - l.rolling(20).min()).shift(1) / atr}).astype("float32")
    e = o.shift(-1); up, dn = e + 2 * N, e - 2 * N; res = pd.Series(0, index=df.index, dtype="int8")
    for k in range(1, K + 1):
        op = res == 0; hit = op & (l.shift(-k) <= dn); res[hit] = -1; res[(res == 0) & (h.shift(-k) >= up)] = 1
    f["res"] = res; f["f"] = (c.shift(-K) / e - 1).astype("float32"); f["t"], f["d"] = t, df.index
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

near = B & D.p20d.between(0, .5) & calm & (D.s50 > 0) & (D.c > 5)
big, low, rs, mom, hi = D.dv > 1e8, D.atrp < .05, D.rs > .8, D.mr > .8, D.h252 > .95
days = {o: D[D.o == o].d.nunique() for o in (False, True)}
SET = {"rynek (wszystko)": D.c > 5, "wybicie blisko": near, "+Moj filtr": near & MF, "+MF +obrot100": near & MF & big, "+MF +obrot +spokojna": near & MF & big & low,
 "+MF +obrot +spok +rynek>50": near & MF & big & low & D.m50, "WSZYSTKO rs80": near & MF & big & low & D.m50 & rs, "WSZYSTKO mom80": near & MF & big & low & D.m50 & mom,
 "WSZYSTKO rs80+szczyt": near & MF & big & low & D.m50 & rs & hi, "WSZYSTKO rs70": near & MF & big & low & D.m50 & (D.rs > .7), "WSZYSTKO rs70 55dni": near & MF & big & low & D.m50 & (D.rs > .7) & D.b55,
 "bez MF: obrot spok rynek rs80": near & big & low & D.m50 & rs, "bez MF mom80": near & big & low & D.m50 & mom, "bez obrotu100: MF spok rynek rs80": near & MF & low & D.m50 & rs}
def st(z, n):
    w, q = (z.res == 1).sum(), (z.res == -1).sum(); g = z.groupby(z.d.dt.to_period("2W")).x.mean(); t = g.mean() / (g.std() / len(g) ** .5) if len(g) > 5 else 0
    return f"{len(z):7d} ({len(z) / max(1, n):6.2f}/dzien) 2N przed stopem {100 * w / max(1, w + q):5.1f}% sredni {100 * z.f.mean():+5.2f}% vs rynek {100 * z.x.mean():+5.2f}% t{t:+4.1f}"
print("LEK spolek", D.t.nunique(), "wierszy", len(D), round(time.time() - t0), "s")
for sn, m in SET.items():
    z = D[m]; print(f"LEK {sn:<34} A {st(z[~z.o], days[False])} | B {st(z[z.o], days[True])}", flush=True)
