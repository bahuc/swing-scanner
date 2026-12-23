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
        "av": v.rolling(20).mean(), "v": v, "gap": o / pc - 1, "h55": c > h.rolling(55).max().shift(1), "h252": c / h.rolling(252).max(), "clv": (c - l) / (h - l).replace(0, np.nan)}).astype("float32")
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
Q = {"trend długi (nad SMA200)": up2, "pod SMA200": ~up2,
 "RSI2<10 nad SMA200": up2 & (D.rsi2 < 10), "RSI2<5 nad SMA200": up2 & (D.rsi2 < 5), "RSI2<10 pod SMA200": ~up2 & (D.rsi2 < 10),
 "RSI2>90 nad SMA200": up2 & (D.rsi2 > 90), "3 dni spadku nad SMA200": up2 & (D.dn3 > 0),
 "1,5 ATR pod SMA20, nad SMA200": up2 & (D.ext < -1.5), "2,5 ATR pod SMA20, nad SMA200": up2 & (D.ext < -2.5),
 "spadek 5d > 2 ATR nad SMA200": up2 & (D.r5a < -2), "wzrost 5d > 2 ATR": D.r5a > 2, "wzrost 5d > 3 ATR": D.r5a > 3, "+25% w 5 dni": D.r5 > .25,
 "3 ATR nad SMA20": D.ext > 3, "4 ATR nad SMA20": D.ext > 4,
 "RSI2<10 nad SMA200, rynek ok": up2 & (D.rsi2 < 10) & D.mk, "RSI2<10 nad SMA200, rynek słaby": up2 & (D.rsi2 < 10) & ~D.mk,
 "momentum 12-1 top 10%": D.mr > .9, "momentum 12-1 dół 10%": D.mr < .1, "momentum top 20% + RSI2<10": (D.mr > .8) & (D.rsi2 < 10),
 "momentum top 20% + 1 ATR pod SMA20": (D.mr > .8) & (D.ext < -1), "zwrot 20d top 10%": D.r20r > .9,
 "MÓJ FILTR (Finviz)": MF, "MÓJ FILTR, dzień wzrostu": MF & (D.r1 > .02), "MÓJ FILTR, dzień spadku": MF & (D.r1 < -.02), "MÓJ FILTR nad SMA50": MF & up5,
 "wolumen 3 dni >= 2x": D.vr3 >= 2, "wybicie 55 dni": D.h55 > 0, "wybicie 55 dni + wolumen 1.5": (D.h55 > 0) & (D.vr >= 1.5), "przy rocznym szczycie (<3%)": D.h252 > .97,
 "luka +5%, wolumen 3x, mocne zamknięcie": (D.gap > .05) & (D.vr > 3) & (D.clv > .6), "luka -5%, wolumen 3x": (D.gap < -.05) & (D.vr > 3),
 "zmienność < 2%": D.atrp < .02, "zmienność 2-4%": D.atrp.between(.02, .04), "zmienność 4-6%": D.atrp.between(.04, .06), "zmienność > 6%": D.atrp > .06}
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
