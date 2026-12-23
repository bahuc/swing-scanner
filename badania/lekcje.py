"""Badanie 4: czym różniły się wejścia, które zarobiły 2N, od tych, które najpierw spadły o 2N (stop Żółwi), w ciągu 10 sesji.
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
C = {"nad SMA200": D.s200 > 0, "nad SMA50": D.s50 > 0, "RS top 30%": D.rs > .7, "RS dol 30%": D.rs < .3, "mom12 top 20%": D.mr > .8, "mom12 dol 30%": D.mr < .3,
 "wol >=1.5": D.vr >= 1.5, "wol >=3": D.vr >= 3, "wol <1": D.vr < 1, "wol3d >=1.5": D.vr3 >= 1.5, "RSI>70": D.rsi > 70, "RSI<50": D.rsi < 50, "zmiennosc <2.5%": D.atrp < .025, "zmiennosc >5%": D.atrp > .05,
 "cena <10": D.c < 10, "cena <5": D.c < 5, "obrot >100M": D.dv > 1e8, "obrot <10M": D.dv < 1e7, "rynek>SMA50": D.m50, "rynek>SMA200": D.m200, "rynek 5d<-2%": D.m5 < -.02, "szerokosc>60%": D.br > .6, "szerokosc<40%": D.br < .4,
 "blisko szczytu roku": D.h252 > .95, "30%+ pod szczytem": D.h252 < .7, "mocne zamkniecie": D.clv > .8, "slabe zamkniecie": D.clv < .4, "luka >2%": D.gap > .02, "dzien spadku": D.r1 < 0, "5d >2 ATR": D.r5a > 2, "20d >20%": D.r20 > .2, "20d <-10%": D.r20 < -.1,
 "ciasna baza <5 ATR": D.base < 5, "szeroka baza >9 ATR": D.base > 9, "15%+ nad SMA50": D.s50 > .15}
def st(z):
    w = (z.res == 1).sum(); q = (z.res == -1).sum()
    return f"{len(z):7d} {100*w/max(1,len(z)):4.1f}/{100*q/max(1,len(z)):4.1f} w{100*w/max(1,w+q):5.1f} x{100*z.x.mean():+5.2f}"
print("LEK spółek", D.t.nunique(), "wierszy", len(D), D.d.min().date(), D.d.max().date(), round(time.time() - t0), "s")
for sn, m in SET.items():
    S = D[m]; print(f"LEK == {sn:<20} A {st(S[~S.o])} | B {st(S[S.o])}")
    for cn, cm in C.items():
        k = cm[m]; a, b = S[k & ~S.o], S[k & S.o]
        if len(a) < 300 or len(b) < 300 or len(S) - len(a) - len(b) < 600: continue
        wr = lambda z: (z.res == 1).sum() / max(1, (z.res != 0).sum()); na, nb = S[~k & ~S.o], S[~k & S.o]
        da, db = 100 * (wr(a) - wr(na)), 100 * (wr(b) - wr(nb)); xa, xb = 100 * (a.x.mean() - na.x.mean()), 100 * (b.x.mean() - nb.x.mean())
        # istotność z tygodni: różnica średnich x w tygodniu
        g = S.assign(k=k, w=S.d.dt.to_period("2W")).groupby(["w", "k"]).x.mean().unstack(); g = (g[True] - g[False]).dropna() if True in g and False in g else pd.Series(dtype=float); tt = g.mean() / (g.std() / len(g) ** .5) if len(g) > 10 else 0
        print(f"LEK {cn:<21} A {st(a)} dw{da:+5.1f} dx{xa:+5.2f} | B {st(b)} dw{db:+5.1f} dx{xb:+5.2f} t{tt:+4.1f} {'***' if da*db>0 and xa*xb>0 and da*xa>0 and abs(tt)>2 else ''}", flush=True)
print("LEK koniec", round(time.time() - t0), "s")
