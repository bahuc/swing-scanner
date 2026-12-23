"""Badanie 2: warunki spółki w dniu sygnału a wynik po 5/10/20 sesjach WZGLĘDEM średniej wszystkich spółek z tego samego dnia
(kupno na otwarciu następnej sesji, bez stopów i kosztów). Niczego nie zapisuje w bazie."""
import random, sys, time
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import swing_scanner_v13 as sc
t0 = time.time()
names = sorted(sc.load_universe()); random.Random(7).shuffle(names)
px = sc.download_prices(["SPY"] + names[:2600], period="6y", track=False)
spy = px.pop("SPY").dropna(subset=["Close"])
nt = lambda i: i.tz_localize(None) if i.tz else i
sok = spy.Close > spy.Close.rolling(50).mean(); sok.index = nt(sok.index)
H, F = (5, 10, 20), []
for t, df in px.items():
    df = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).astype(float)
    if len(df) < 300: continue
    df.index = nt(df.index); o, h, l, c, v = (df[k] for k in ("Open", "High", "Low", "Close", "Volume")); pc = c.shift(1)
    atr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1).ewm(alpha=1/14, adjust=False).mean()
    s20, s50, s200 = (c.rolling(n).mean() for n in (20, 50, 200))
    dl = c.diff(); rsi = lambda n: 100 - 100 / (1 + dl.clip(lower=0).ewm(alpha=1/n, adjust=False).mean() / (-dl.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean())
    f = pd.DataFrame({"c": c, "atrp": atr / c, "ext": (c - s20) / atr, "up2": c > s200, "up5": c > s50, "rsi2": rsi(2), "rsi14": rsi(14),
        "dn3": (dl < 0).rolling(3).sum() == 3, "r1": c / pc - 1, "r5a": (c - c.shift(5)) / atr, "r5": c / c.shift(5) - 1, "r20": c / c.shift(20) - 1,
        "mom": c.shift(21) / c.shift(252) - 1, "vr": v / v.rolling(20).mean().shift(1), "vr3": v.rolling(3).mean() / v.rolling(20).mean().shift(3),
        "av": v.rolling(20).mean(), "v": v, "gap": o / pc - 1, "h55": c > h.rolling(55).max().shift(1), "p20d": (c - h.rolling(20).max().shift(1)) / atr, "brk": h > h.rolling(20).max().shift(1), "near": (h.rolling(20).max() - c) / atr, "h252": c / h.rolling(252).max(), "clv": (c - l) / (h - l).replace(0, np.nan)}).astype("float32")
    ent = o.shift(-1)
    for n in H: f[f"f{n}"] = (c.shift(-n) / ent - 1).astype("float32")
    f["t"], f["d"] = t, df.index
    ok = (c > 5) & ((c * v).rolling(20).mean() > 10e6) & s200.notna() & (atr / c).between(.01, .12)
    F.append(f[ok])
D = pd.concat(F, ignore_index=True); del F
for n in H:
    D.loc[D[f"f{n}"].abs() > 1.5, f"f{n}"] = np.nan
    D[f"x{n}"] = D[f"f{n}"] - D.groupby("d")[f"f{n}"].transform("mean")
D["mr"] = D.groupby("d").mom.rank(pct=True); D["r20r"] = D.groupby("d").r20.rank(pct=True)
D["mk"] = D.d.map(sok).fillna(False).astype(bool); D["wk"] = D.d.dt.to_period("W")
print("spółek", D.t.nunique(), "dni-spółek", len(D), D.d.min().date(), D.d.max().date(), round(time.time() - t0), "s")
half = pd.Timestamp("2024-07-01"); up2, up5 = D.up2 > 0, D.up5 > 0
MF = (D.vr >= 1.5) & (D.av > 5e5) & (D.v > 5e5)
late = (D.r5 > .25) | ((D.gap > .05) & (D.vr > 3) & (D.clv > .6)); calm = ~late & (D.r5a <= 3); B = D.brk > 0; nb = ~B & (D.near <= .5)
Q = {"zolw: kazde wybicie 20/55": B, "zolw OK: 0..0,5 ATR nad poziomem, spokojnie": B & D.p20d.between(0, .5) & calm,
 "zolw OK + nad SMA50": B & D.p20d.between(0, .5) & calm & up5, "zolw OK + RS top 30%": B & D.p20d.between(0, .5) & calm & (D.r20r > .7),
 "zolw: wrocila pod poziom": B & (D.p20d < 0), "zolw za daleko: > 0,5 ATR": B & (D.p20d > .5), "zolw za daleko: > 1 ATR": B & (D.p20d > 1),
 "zolw + wzrost 5d > 3 ATR": B & (D.r5a > 3), "zolw + za pozno": B & late, "blisko wybicia": nb,
 "MF OK: nad SMA50, spokojnie": MF & up5 & calm, "MF OK + dzien wzrostu": MF & up5 & calm & (D.r1 > 0), "MF za pozno lub 5d>3 ATR": MF & ~calm, "MF pod SMA50": MF & ~up5,
 "RAZEM OK (zolw lub MF)": (B & D.p20d.between(0, .5) & calm) | (MF & up5 & calm), "RAZEM nie-OK": (B | MF) & ~((B & D.p20d.between(0, .5) & calm) | (MF & up5 & calm))}
print("lewa: do 06.2024, prawa: od 07.2024; x = śr. przewaga nad rynkiem w %, lepsze = % przypadków lepszych od rynku, t z tygodni")
for q, m in Q.items():
    S = D[m]; s = f"{q:<40}"
    for g in (S[S.d < half], S[S.d >= half]):
        s += f" | n={len(g):>6}"
        for n in H:
            z = g[f"x{n}"].dropna(); w = z.groupby(g.wk).mean()
            k = max(1, n // 5); w = w.groupby(np.arange(len(w)) // k).mean()         # zachodzące okresy łączymy
            s += f" {n}d:{100*z.mean():+5.2f} t{w.mean()/(w.std()/len(w)**.5):+4.1f}" + (f" lepsze {100*(z>0).mean():.0f}%" if n == 10 else "")
    print(s, flush=True)
print("koniec", round(time.time() - t0), "s")
