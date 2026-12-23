"""Jednorazowe badanie: czy układy wejścia mają przewagę nad zwykłym zakupem. Niczego nie zapisuje w bazie."""
import random, sys, time
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import swing_scanner_v13 as sc

t0 = time.time()
names = sorted(sc.load_universe()); random.Random(7).shuffle(names)
px = sc.download_prices(["SPY"] + names[:2600], period="6y", track=False)
print("pobrano", len(px), round(time.time() - t0), "s")
spy = px.pop("SPY").dropna(subset=["Close"])
spy_ok = (spy.Close > spy.Close.rolling(50).mean())
spy_ok.index = spy_ok.index.tz_localize(None) if spy_ok.index.tz else spy_ok.index

F, ARR = [], {}
for t, df in px.items():
    df = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).astype(float)
    if len(df) < 200: continue
    if df.index.tz: df.index = df.index.tz_localize(None)
    o, h, l, c, v = (df[k] for k in ("Open", "High", "Low", "Close", "Volume"))
    pc = c.shift(1)
    atr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1).ewm(alpha=1/14, adjust=False).mean()
    s20, s50 = c.rolling(20).mean(), c.rolling(50).mean()
    f = pd.DataFrame({"d": df.index, "i": np.arange(len(df)), "t": t, "c": c.values, "atr": atr.values}, index=df.index)
    f["ok"] = (c > 5) & ((c * v).rolling(20).mean() > 10e6) & (f.i >= 80) & (atr / c < .12) & (atr / c > .01)
    f["up"] = (c > s50) & (s20 > s50) & (s50 > s50.shift(10))
    p20 = h.rolling(20).max().shift(1); f["p20"] = p20
    f["brk"] = (c > p20) & (pc <= p20.shift(1))
    f["rng_prev"] = (h.rolling(10).max() - l.rolling(10).min()).shift(1) / atr.shift(1)
    f["rng"] = (h.rolling(10).max() - l.rolling(10).min()) / atr
    f["vr"] = v / v.rolling(20).mean().shift(1)
    f["dry"] = v.rolling(3).mean() / v.rolling(20).mean().shift(3)
    f["hi20"] = h.rolling(20).max(); f["lo10"] = l.rolling(10).min(); f["lo10p"] = l.rolling(10).min().shift(1); f["lo3"] = l.rolling(3).min(); f["h"] = h
    f["ext"] = (c - s20) / atr; f["r60"] = c / c.shift(60) - 1
    f["hi_ago"] = (f.hi20 - c) / atr
    f["clv"] = (c - l) / (h - l).replace(0, np.nan)
    F.append(f[f.ok]); ARR[t] = (o.values, h.values, l.values, c.values)
D = pd.concat(F, ignore_index=True)
D["rs"] = D.groupby("d").r60.rank(pct=True) * 99
D["mkt"] = D.d.map(spy_ok).fillna(False).astype(bool)
print("spółek", D.t.nunique(), "dni-spółek", len(D), D.d.min().date(), D.d.max().date(), round(time.time() - t0), "s")

def fwd(H):                                           # średni wynik rynku skanera od otwarcia następnej sesji
    r = np.full(len(D), np.nan)
    for t, g in D.groupby("t", sort=False):
        o, _, _, c = ARR[t]; i = g.i.values; ok = i + H < len(c); r[g.index.values[ok]] = c[i[ok] + H] / o[i[ok] + 1] - 1
    s = pd.Series(r); s[s.abs() > 1.5] = np.nan
    return s.groupby(D.d).mean()
MK = {10: fwd(10), 20: fwd(20)}
half = pd.Timestamp("2024-07-01")

def sim(name, mask, trig=None, stop=None, wait=5, H=10):
    """trig=None: kupno na otwarciu następnej sesji; inaczej zlecenie stop ważne `wait` sesji. Koszt 0,1% na stronę."""
    S = D[mask]; T = None if trig is None else trig[mask].values; P = stop[mask].values
    out, last = [], {}
    for k, (t, i, d) in enumerate(zip(S.t.values, S.i.values, S.d.values)):
        if last.get(t, -1) >= i: continue
        o, h, l, c = ARR[t]; n = len(c); e = None; st = P[k]
        for j in range(i + 1, min(i + 1 + (1 if T is None else wait), n)):
            if T is None: e = o[j]
            elif h[j] > T[k]: e = max(o[j], T[k])
            if e: break
            if T is not None and c[j] < st: break
        if not e or j + H - 1 >= n or not st < e or (e - st) / e < .005: continue
        x, m = c[j + H - 1], j + H - 1
        for q in range(j, j + H):
            if l[q] <= st and (q > j or T is None or c[q] <= st):
                x, m = (min(o[q], st) if q > j else st), q; break
        net = x / e * .998 - 1; last[t] = m
        out.append((d, net, net * e / (e - st), (c[j + H - 1] / e * .998 - 1) - MK[H].get(pd.Timestamp(d), np.nan)))
    if len(out) < 40: print(f"{name:<46} n={len(out)}"); return
    R = pd.DataFrame(out, columns=["d", "r", "R", "x"]); R["d"] = pd.to_datetime(R.d); R.R = R.R.clip(-3, 10)
    s = f"{name:<46}"
    for g in (R[R.d < half], R[R.d >= half]):
        w = g.groupby(g.d.dt.to_period("W")).x.mean()          # błąd liczony na tygodniach, bo sygnały z tego samego dnia są zależne
        t = w.mean() / (w.std() / len(w) ** .5) if len(w) > 5 else float("nan")
        s += f" | n={len(g):>6} traf={100*(g.r>0).mean():4.1f}% śr={100*g.r.mean():+5.2f}% R={g.R.mean():+5.2f} vs rynek={100*g.x.mean():+5.2f}% t={t:+4.1f}"
    print(s, flush=True)

A2 = D.c - 2 * D.atr
rs, up, mk = D.rs >= 70, D.up, D.mkt
tb, tn = D.rng_prev <= 3.5, D.rng <= 3.5
brkstop = np.maximum(D.lo10p, D.p20 - 1.5 * D.atr)
basestop = np.maximum(D.lo10, D.hi20 - 2 * D.atr)
pull = up & D.hi_ago.between(1.5, 5) & D.ext.between(-1, .75) & (D.r60 > 0)
pstop = np.maximum(D.lo3 - .1 * D.atr, D.h - 2 * D.atr)
base = up & tn & D.hi_ago.between(0, 1.5) & ~D.brk
print("\nzakresy rng (ATR):", D.rng.quantile([.1, .25, .5, .75]).round(2).tolist())
for H in (10, 20):
    print(f"\n=== wyjście po {H} sesjach albo na stopie | lewa: do 06.2024, prawa: od 07.2024")
    go = lambda *a, **k: sim(*a, H=H, **k)
    go("PUNKT ODNIESIENIA: dowolny dzień", (D.i % 10 == 0), stop=A2)
    go("trend w górę, dowolny dzień", up & (D.i % 10 == 0), stop=A2)
    go("trend + RS>=70", up & rs & (D.i % 10 == 0), stop=A2)
    go("RS>=90", (D.rs >= 90) & (D.i % 10 == 0), stop=A2)
    go("wybicie 20d", D.brk, stop=brkstop)
    go("wybicie 20d + wolumen>=1.5", D.brk & (D.vr >= 1.5), stop=brkstop)
    go("wybicie 20d + ciasno", D.brk & tb, stop=brkstop)
    go("wybicie 20d + ciasno + wolumen", D.brk & tb & (D.vr >= 1.5), stop=brkstop)
    go("wybicie + ciasno + wolumen + trend + RS", D.brk & tb & (D.vr >= 1.5) & up & rs, stop=brkstop)
    go("  j.w. + rynek ok", D.brk & tb & (D.vr >= 1.5) & up & rs & mk, stop=brkstop)
    go("  j.w. + zamknięcie przy szczycie dnia", D.brk & tb & (D.vr >= 1.5) & up & rs & mk & (D.clv > .7), stop=brkstop)
    go("konsolidacja, zlecenie nad szczytem", base, trig=D.hi20, stop=basestop)
    go("konsolidacja + RS", base & rs, trig=D.hi20, stop=basestop)
    go("konsolidacja + RS + suchy wolumen", base & rs & (D.dry < .85), trig=D.hi20, stop=basestop)
    go("konsolidacja + RS + rynek ok", base & rs & mk, trig=D.hi20, stop=basestop)
    go("cofnięcie, zlecenie nad maks. dnia", pull, trig=D.h, stop=pstop, wait=3)
    go("cofnięcie + RS", pull & rs, trig=D.h, stop=pstop, wait=3)
    go("cofnięcie + RS + suchy wolumen", pull & rs & (D.dry < .85), trig=D.h, stop=pstop, wait=3)
    go("cofnięcie + RS + rynek ok", pull & rs & mk, trig=D.h, stop=pstop, wait=3)
    go("cofnięcie + RS + rynek słaby", pull & rs & ~mk, trig=D.h, stop=pstop, wait=3)
    go("ZA PÓŹNO: >3 ATR nad SMA20", D.ext > 3, stop=A2)
    go("ZA PÓŹNO: >4 ATR nad SMA20", D.ext > 4, stop=A2)
    go("rynek słaby, dowolny dzień", ~mk & (D.i % 10 == 0), stop=A2)
    go("rynek ok, dowolny dzień", mk & (D.i % 10 == 0), stop=A2)

print("\n=== daty wyników z Yahoo", round(time.time() - t0), "s")
import yfinance as yf
for t in ["AAPL", "NVDA", "GM", "SHOP", "AMZN", "NKE", "MU", "PLTR"]:
    a = time.time()
    try: print(t, yf.Ticker(t).calendar.get("Earnings Date"), f"{time.time()-a:.1f}s")
    except Exception as e: print(t, type(e).__name__, str(e)[:120])
    try: i = yf.Ticker(t).info; print("   info:", {k: i.get(k) for k in ("sector", "earningsTimestamp", "earningsTimestampStart", "isEarningsDateEstimate")})
    except Exception as e: print("   info", type(e).__name__, str(e)[:120])
print("koniec", round(time.time() - t0), "s")
