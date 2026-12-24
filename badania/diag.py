# Jednorazowo: co dzieje się po nagłych skokach u całego rynku (bez progów ceny i wartości)
import sys, time, glob, importlib.util, warnings; warnings.filterwarnings("ignore")
import numpy as np, pandas as pd
sp = importlib.util.spec_from_file_location("sc", "swing_scanner_v13.py"); sc = importlib.util.module_from_spec(sp); sp.loader.exec_module(sc)
t0 = time.time(); names = sc.load_universe(); T = sorted(names); print("spolek na liscie", len(T))
q = {}
for i in range(0, len(T), 200):
    try:
        for x in sc.yahoo_quotes(T[i:i + 200]): q[x["symbol"]] = x
    except Exception as e: print("quote", repr(e)[:100])
print("notowania", len(q), round(time.time() - t0, 1), "s", sorted(q.get("GPRO", {}))[:90])
k = ("regularMarketPrice", "regularMarketChangePercent", "regularMarketVolume", "averageDailyVolume3Month", "averageDailyVolume10Day", "marketCap", "regularMarketTime", "sharesOutstanding", "floatShares")
print({x: q.get("GPRO", {}).get(x) for x in k})
def now_rows(lo, vr, dol):
    r = []
    for t, x in q.items():
        p, c, v, a = x.get("regularMarketPrice"), (x.get("regularMarketChangePercent") or 0) / 100, x.get("regularMarketVolume") or 0, x.get("averageDailyVolume3Month") or 0
        if p and a and c >= lo and v / a >= vr and p * v >= dol: r.append((t, round(c, 2), round(v / a, 1), p, round((x.get("marketCap") or 0) / 1e6)))
    return sorted(r, key=lambda z: -z[1])
for a in ((.1, 3, 5e5), (.2, 3, 5e5), (.3, 3, 5e5)): z = now_rows(*a); print("dzis", a, len(z), z[:25])
z = [r for r in now_rows(-.1, 5, 5e5) if r[1] < .1]; print("dzis wolumen 5x, kurs stoi", len(z), sorted(z, key=lambda r: -r[2])[:25])
px = sc.download_prices(T, period="1y", track=False); print("ceny", len(px), round(time.time() - t0), "s")
ev = []
for t, df in px.items():
    if df is None: continue
    d = df.dropna(subset=["Close", "Volume"]).astype(float)
    if len(d) < 30: continue
    o, h, l, c, v = (d[x].to_numpy() for x in ("Open", "High", "Low", "Close", "Volume"))
    av = pd.Series(v).shift(1).rolling(20).mean().to_numpy(); m = (q.get(t) or {}).get("marketCap") or 0
    last = -99
    for i in range(22, len(d)):
        if not av[i] or c[i - 1] <= 0 or o[i] <= 0: continue
        ch, vr, dol = c[i] / c[i - 1] - 1, v[i] / av[i], c[i] * v[i]
        if dol < 5e5 or vr < 3 or ch < -.1 or ch > 20: continue
        small = c[i] < 5 or 0 < m < 2e9
        if not small: continue
        kind = "wolumen5" if vr >= 5 and ch < .1 else "10-30" if .1 <= ch < .3 else "30+" if ch >= .3 else None
        if not kind or i - last < 10: continue
        last = i
        # wejscie w sesji: pierwszy raz +10% (cena = poziom +10% albo otwarcie, gdy luka)
        hit = max(o[i], c[i - 1] * 1.1) if h[i] >= c[i - 1] * 1.1 else None
        f = lambda n: c[i + n] / c[i] - 1 if i + n < len(d) else np.nan
        up = h[i + 1:i + 11].max() / c[i] - 1 if i + 10 < len(d) else np.nan; dn = l[i + 1:i + 11].min() / c[i] - 1 if i + 10 < len(d) else np.nan
        ev.append((kind, str(d.index[i].date()), t, ch, vr, c[i], m, f(1), f(5), f(10), up, dn))
E = pd.DataFrame(ev, columns="kind d t ch vr p m r1 r5 r10 up dn".split()); nd = E.d.nunique(); print("zdarzen", len(E), "dni", nd, "na dzien", round(len(E) / nd, 1))
E["grp"] = np.where(E.p < 1, "p<1", np.where(E.m < 1e8, "m<100M", np.where(E.m < 5e8, "m<500M", "m<2B")))
def show(n, g):
    s = lambda c: f"med {g[c].median()*100:+.1f}% sr {g[c].clip(upper=5).mean()*100:+.1f}% plus {(g[c].dropna()>0).mean()*100:.0f}%"
    print(f"{n:22} n={len(g):5} /dzien {len(g)/nd:.1f} | 1s {s('r1')} | 5s {s('r5')} | 10s {s('r10')} | szczyt+30% {(g.up.dropna()>=.3).mean()*100:.0f}% dolek-30% {(g.dn.dropna()<=-.3).mean()*100:.0f}%")
for k, g in E.groupby("kind"):
    show(k, g)
    for a, b in g.groupby("grp"): show("  " + a, b)
g = E[E.kind != "wolumen5"]
for a in (3, 5, 10, 30): show(f"skok, wol>={a}x", g[g.vr >= a])
print("ostatnie", E[E.d >= "2026-12-21"].sort_values("d").to_string(max_rows=60))
# lapanie w trakcie dnia: pierwszy moment +10%/+15%/+20% przy dziennych danych (kupno po tym poziomie), wynik na zamkniecie tego dnia i po 5 sesjach
for th in (.1, .15, .2, .3):
    a = []
    for t, df in px.items():
        if df is None: continue
        d = df.dropna(subset=["Close", "Volume"]).astype(float)
        if len(d) < 30: continue
        o, h, c, v = (d[x].to_numpy() for x in ("Open", "High", "Close", "Volume")); av = pd.Series(v).shift(1).rolling(20).mean().to_numpy(); m = (q.get(t) or {}).get("marketCap") or 0
        pc = np.r_[np.nan, c[:-1]]; ok = (h >= pc * (1 + th)) & (v >= 3 * av) & (c * v >= 5e5) & ((c < 5) | (0 < m < 2e9)); idx = np.where(ok)[0]; last = -99
        for i in idx:
            if i < 22 or i - last < 10 or c[i] / pc[i] > 20: continue
            last = i; e = max(o[i], pc[i] * (1 + th)); a.append((c[i] / e - 1, h[i] / e - 1, c[i + 5] / e - 1 if i + 5 < len(d) else np.nan))
    a = np.array(a); print(f"wejscie w sesji przy +{th*100:.0f}%: n={len(a)} zamkniecie med {np.nanmedian(a[:,0])*100:+.1f}% plus {np.mean(a[:,0]>0)*100:.0f}%, szczyt dnia med {np.nanmedian(a[:,1])*100:+.1f}%, po 5 sesjach med {np.nanmedian(a[:,2])*100:+.1f}% sr {np.nanmean(np.clip(a[:,2],-1,5))*100:+.1f}% plus {np.mean(a[:,2][~np.isnan(a[:,2])]>0)*100:.0f}%")
print("razem", round(time.time() - t0), "s")
