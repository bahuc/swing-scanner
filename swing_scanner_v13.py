#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Swing Scanner v13
================
Skanuje rynek USA w poszukiwaniu spółek, które od kilku dni mają:
  * rosnący wolumen (i zdrową strukturę trendu),
  * rosnące zainteresowanie w social media / mediach
    (Reddit przez ApeWisdom, StockTwits, Yahoo trending + newsy, Google Trends,
     opcjonalnie X przez oficjalne API).

Wynik: results.json, results.csv oraz samodzielny raport HTML (swing_report.html).

Uruchomienie (po zamknięciu sesji USA, żeby ostatnia świeca była kompletna):
    pip install yfinance pandas requests pytrends
    python swing_scanner_v13.py                       # cały rynek USA (jednorazowo)
    python swing_scanner_v13.py --serve               # strona na żywo: localhost + przycisk Odśwież + auto
    python swing_scanner_v13.py --tickers PBF,MXL,OSS # tylko Twoja lista
    python swing_scanner_v13.py --finviz-csv export.csv      # uniwersum z screenera Finviz (CSV)
    python swing_scanner_v13.py --finviz-url "<URL screenera>"  # Finviz Elite (FINVIZ_API_KEY)
    python swing_scanner_v13.py --firebase --mode quick   # chmura (GitHub Actions): zapis wyników do Firebase
    python swing_scanner_v13.py --firebase --mode ext     # poza sesją USA: after-hours, noc, premarket
    python swing_scanner_v13.py --firebase --mode auto    # chmura: sam wybiera quick / ext / pomija przerwę
    python swing_scanner_v13.py --firebase --mode auto --loop-minutes 50   # pętla: ceny na żywo co minutę
    python swing_scanner_v13.py --demo                # podgląd na danych syntetycznych

Opcjonalnie X (płatne API): ustaw zmienną środowiskową X_BEARER_TOKEN.

To narzędzie jest skanerem/filtrem, nie doradztwem inwestycyjnym.
"""
import argparse
import bisect
import csv
import datetime as dt
import glob
import html
import io
import json
import math
import os
import random
import re
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, urlencode
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

VERSION = "v25.44"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}

# Wagi filarów w wyniku końcowym (suma = 1.0). Zmieniaj do woli.
WEIGHTS = {"vol": 0.30, "trend": 0.25, "social": 0.30, "media": 0.15}

SOURCE_STATUS = {}   # nazwa źródła -> "ok" / "brak" / "zablokowane" / "pominięte"
STATE = {"state": "idle", "message": "", "started": None, "finished": None}   # tryb --serve
LAST_BAR = {"date": None}


def log(msg):
    print(msg)
    if STATE.get("state") == "running":
        STATE["message"] = re.sub(r"^\[\d/\d\]\s*", "", msg).strip()


def now_eastern():
    """Aktualny czas giełdy USA (Nowy Jork)."""
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/New_York"))
    except Exception:       # np. Windows bez pakietu tzdata – przybliżenie czasu zimowego
        return dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)


# Dni ze skróconą sesją (koniec o 13:00 ET, after-hours do 17:00)
US_EARLY_CLOSE = {"2026-11-27", "2026-12-24", "2027-11-26"}


def session_close(d, plus_min=0):
    """Godzina końca sesji głównej w dniu d (16:00, a w dni skrócone 13:00), opcjonalnie + minuty."""
    h = 13 if d.isoformat() in US_EARLY_CLOSE else 16
    return dt.time(h + plus_min // 60, plus_min % 60)


def session_in_progress():
    """True, gdy trwa sesja USA (dzisiejsza świeca dzienna jest jeszcze niepełna)."""
    n = now_eastern()
    return n.weekday() < 5 and dt.time(9, 30) <= n.time() < session_close(n.date(), 10)


# --------------------------------------------------------------------------- #
# Narzędzia pomocnicze
# --------------------------------------------------------------------------- #
def scale(x, lo, hi):
    """Liniowo mapuje x z [lo, hi] na [0, 1]; None/NaN -> None."""
    if x is None:
        return None
    try:
        if math.isnan(x):
            return None
    except TypeError:
        return None
    return max(0.0, min(1.0, (x - lo) / (hi - lo)))


def nz(x, default=0.0):
    return default if x is None else x


def mean_available(parts):
    """parts: lista (wartość|None, waga). Średnia ważona z dostępnych."""
    vals = [(v, w) for v, w in parts if v is not None]
    if not vals:
        return None
    return sum(v * w for v, w in vals) / sum(w for _, w in vals)


def get_json(url, params=None, headers=None, timeout=15, source=None):
    h = dict(UA)
    if headers:
        h.update(headers)
    try:
        r = requests.get(url, params=params, headers=h, timeout=timeout)
        if r.status_code in (403, 429):
            if source:
                SOURCE_STATUS[source] = "zablokowane"
            return None
        r.raise_for_status()
        return r.json()
    except Exception:
        if source and SOURCE_STATUS.get(source) != "zablokowane":
            SOURCE_STATUS.setdefault(source, "brak")
        return None


def clean(o):
    """Rekurencyjnie zamienia NaN/inf na None, żeby JSON zawsze był poprawny."""
    if isinstance(o, float):
        return None if (math.isnan(o) or math.isinf(o)) else o
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    return o


def sv(x):
    """Bezpiecznie zamienia wartość z pandas (może być NaN/None) na tekst; brak -> ''."""
    return x.strip() if isinstance(x, str) else ""


def r2(x, nd=2):
    if x is None:
        return None
    try:
        if math.isnan(x) or math.isinf(x):
            return None
    except TypeError:
        return x
    return round(float(x), nd)


def rp(x):
    """Cena do zapisu: poniżej 1 $ cztery miejsca po przecinku, bo 0,16 zamiast 0,1634 to już 2% różnicy."""
    return r2(x, 4 if x is not None and abs(x) < 1 else 2)


# --------------------------------------------------------------------------- #
# Uniwersum spółek (NASDAQ Trader – darmowe listy symboli)
# --------------------------------------------------------------------------- #
BAD_NAME = re.compile(r"warrant|\brights?\b|\bunits?\b|preferred|depositary|notes due|% notes|trust preferred|"
                      r"acquisition corp|etn\b|fund\b", re.I)
ADR_NAME = re.compile(r"[\s,(-]*(?:sponsored\s+)?(?:american depositary|\bADSs?\b|\bADRs?\b).*", re.I)          # firma zagraniczna notowana w USA (Alibaba, Arm, Sony)


def bad_name(name):
    """Czy to nie jest zwykła akcja: warrant, prawo, „unit” spółki-wydmuszki, akcja uprzywilejowana, obligacja. United… i ADR to spółki."""
    m = ADR_NAME.search(name)
    if not m:
        return bool(BAD_NAME.search(name))
    return bool(BAD_NAME.search(name[:m.start()]) or re.search(r"%|\bseries\b.*\bprefer|warrant|\brights?\b", m[0], re.I))


# --------------------------------------------------------------------------- #
# „Mój filtr" – odpowiednik screenera Finviz użytkownika (zmień liczby tutaj, jeśli chcesz)
# --------------------------------------------------------------------------- #
MY_FILTER = {
    "exchanges": ("NASDAQ", "NYSE"),   # giełdy
    "min_price": 5.0,                  # cena powyżej $5
    "min_avg_vol": 500_000,            # średni wolumen (20 sesji) powyżej 500 tys. akcji
    "min_avg_dollar": 10_000_000,      # średni obrót powyżej $10 mln dziennie
    "min_rel_vol": 1.5,                # wolumen ostatniej sesji ≥ 1,5× średniej
    "min_last_vol": 500_000,           # wolumen ostatniej sesji powyżej 500 tys. akcji
    "max_add": 150,                    # ile spółek z filtra najwyżej dorzucić do pełnego skanu
}
TURTLE_MAX = 80                        # ile spółek z setupem Żółwia najwyżej dorzucić do pełnego skanu
EXCH = {}                              # ticker -> giełda (z list NASDAQ Trader)
EXCH_CODES = {"N": "NYSE", "A": "NYSE American", "P": "NYSE Arca", "Z": "Cboe", "V": "IEX"}


def my_filter_ok(t, m):
    f = MY_FILTER
    return bool(m) and EXCH.get(t) in f["exchanges"] and m["price"] > f["min_price"] \
        and (m.get("avg_vol20") or 0) > f["min_avg_vol"] and m["avg_dollar_vol"] > f["min_avg_dollar"] \
        and m["vol_ratio_1d"] >= f["min_rel_vol"] and (m.get("vol_last") or 0) > f["min_last_vol"]


FUNDS = set()          # ETF-y i inne fundusze z list giełdowych: nigdy nie wchodzą do skanera
FUND_NAME = re.compile(r"\betfs?\b|\betns?\b|\bfund\b|\b(?:allocation|municipal|muni|duration|high income|term|credit|bond)\b.*\btrust\b", re.I)


def drop_funds(names, keep=()):
    """Zostawia same spółki. Trendy z Reddita, StockTwits i Yahoo podsuwają też ETF-y (SPY, QQQ, SOXL). ★ i pozycje (keep) zostają."""
    if not EXCH:
        try:
            load_universe()
        except Exception as e:
            print(f"  ! lista funduszy: {e}")
    return {t: n for t, n in names.items() if t in keep or not (t in FUNDS or FUND_NAME.search(sv(n)))}


def load_universe():
    urls = {
        "nasdaq": "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
        "other": "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt",
    }
    rows = {}
    for kind, url in urls.items():
        try:
            txt = requests.get(url, headers=UA, timeout=30).text
        except Exception as e:
            print(f"  ! nie pobrano listy {kind}: {e}")
            continue
        df = pd.read_csv(io.StringIO(txt), sep="|", dtype=str)
        df = df[~df.iloc[:, 0].str.startswith("File Creation", na=False)]
        sym_col = "Symbol" if kind == "nasdaq" else "ACT Symbol"
        for _, r in df.iterrows():
            sym = sv(r.get(sym_col))
            name = sv(r.get("Security Name"))
            if not re.fullmatch(r"[A-Z]{1,5}", sym):
                continue
            if sv(r.get("ETF")) == "Y" or FUND_NAME.search(name):
                FUNDS.add(sym)
                continue
            if sv(r.get("Test Issue")) == "Y":
                continue
            if bad_name(name):
                continue
            rows[sym] = (ADR_NAME.sub("", name) or name).split(" - ")[0][:60]
            EXCH[sym] = "NASDAQ" if kind == "nasdaq" else EXCH_CODES.get(sv(r.get("Exchange")), sv(r.get("Exchange")))
    SOURCE_STATUS["lista_symboli"] = "ok" if rows else "brak"
    return rows


# --------------------------------------------------------------------------- #
# Finviz (oficjalny eksport CSV z Finviz Elite albo plik CSV ze screenera)
# --------------------------------------------------------------------------- #
def parse_abbrev(x):
    """'1.23B' -> 1.23e9, '45.6M' -> 4.56e7, '12.3%' -> 12.3, '-' -> None."""
    if x is None:
        return None
    x = str(x).strip().replace(",", "")
    if x.lower() in ("", "-", "n/a", "nan", "none"):
        return None
    mult = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}
    try:
        if x[-1] in mult:
            return float(x[:-1]) * mult[x[-1]]
        return float(x.rstrip("%"))
    except ValueError:
        return None


def parse_earnings_days(txt, today):
    """'Jan 28 AMC' / 'Jan 28/a' / '01/28/2026 ...' -> liczba dni do wyników (lub None)."""
    if not txt or str(txt).strip() in ("-", ""):
        return None
    t = str(txt)
    d0 = dt.date.fromisoformat(today)
    try:
        m = re.search(r"([A-Z][a-z]{2})\s+(\d{1,2})(?:,?\s+(\d{4}))?", t)
        if m:
            mon = dt.datetime.strptime(m.group(1), "%b").month
            yr = int(m.group(3)) if m.group(3) else d0.year
            d = dt.date(yr, mon, int(m.group(2)))
            if not m.group(3) and (d - d0).days < -30:
                d = dt.date(yr + 1, mon, int(m.group(2)))
            return (d - d0).days
        m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", t)
        if m:
            return (dt.date(int(m.group(3)), int(m.group(1)), int(m.group(2))) - d0).days
    except ValueError:
        return None
    return None


FV_MAP = {  # nagłówek CSV (małymi literami) -> klucz
    "ticker": "ticker", "company": "company", "sector": "sector", "industry": "industry",
    "country": "country", "market cap": "mcap", "float": "float", "short float": "short_float",
    "relative volume": "rel_vol", "rel volume": "rel_vol", "average volume": "avg_vol",
    "avg volume": "avg_vol", "earnings": "earnings", "earnings date": "earnings",
}


def finviz_rows_from_csv_text(text, today):
    df = pd.read_csv(io.StringIO(text), dtype=str)
    cols = {c: FV_MAP.get(c.strip().lower()) for c in df.columns}
    if "ticker" not in cols.values():
        raise ValueError("Plik nie wygląda na eksport z Finviza (brak kolumny Ticker).")
    out = {}
    for _, r in df.iterrows():
        row = {cols[c]: r[c] for c in df.columns if cols[c]}
        t = sv(row.get("ticker")).upper()
        if not re.fullmatch(r"[A-Z]{1,5}", t):
            continue
        out[t] = {
            "company": sv(row.get("company"))[:60],
            "sector": sv(row.get("sector")) or None,
            "industry": sv(row.get("industry")) or None,
            "mcap": parse_abbrev(row.get("mcap")),
            "float": parse_abbrev(row.get("float")),
            "short_float": parse_abbrev(row.get("short_float")),
            "rel_vol": parse_abbrev(row.get("rel_vol")),
            "earnings_days": parse_earnings_days(sv(row.get("earnings")), today),
        }
    return out


def load_finviz(csv_path, url, today):
    """Zwraca {ticker: dane Finviza}. Dwa tryby: plik CSV albo eksport Elite (token w FINVIZ_API_KEY)."""
    try:
        if csv_path:
            text = Path(csv_path).read_text(encoding="utf-8-sig")
            src = "plik CSV"
        else:
            token = os.environ.get("FINVIZ_API_KEY")
            if not token:
                sys.exit("Ustaw zmienną środowiskową FINVIZ_API_KEY (token z konta Finviz Elite).")
            q = parse_qs(urlparse(url).query)
            q.pop("auth", None)
            q.pop("r", None)           # paginacja – eksport zwraca całość
            q["auth"] = [token]
            export = "https://elite.finviz.com/export.ashx?" + urlencode(q, doseq=True, safe=",")
            resp = requests.get(export, headers=UA, timeout=60)
            text = resp.text
            src = "eksport Elite"
            if resp.status_code != 200 or "ticker" not in text[:300].lower():
                raise ValueError(f"Finviz nie zwrócił CSV (HTTP {resp.status_code}). Sprawdź token "
                                 "i czy konto ma plan Elite.")
        data = finviz_rows_from_csv_text(text, today)
        SOURCE_STATUS["finviz"] = f"ok ({src}, {len(data)} spółek)"
        return data
    except SystemExit:
        raise
    except Exception as e:
        msg = str(e)
        token = os.environ.get("FINVIZ_API_KEY")
        if token:
            msg = msg.replace(token, "***")
        SOURCE_STATUS["finviz"] = "brak"
        sys.exit(f"Finviz: {msg}")


# --------------------------------------------------------------------------- #
# Dane cenowe + metryki techniczne
# --------------------------------------------------------------------------- #
def s1_breaks(H, L, O, NN, end):
    """Kolejne wybicia 20 dni na historii, w górę (side 1) i w dół (−1), z wynikiem, jaki dałyby po zasadach systemu 1.
    Przegrane = ruch 2N przeciw pozycji, zanim wyjście na 10 dniach dało zysk. res None = pozycja nadal byłaby otwarta."""
    out, i, n = [], 21, len(H)
    while i < end:
        hh, ll = H[i - 20:i].max(), L[i - 20:i].min()
        side = 1 if H[i] > hh else -1 if L[i] < ll else 0
        if not side:
            i += 1
            continue
        entry = max(hh, O[i]) if side > 0 else min(ll, O[i])
        stop = entry - side * 2 * NN[i - 1]
        hit = (lambda k: L[k] <= stop) if side > 0 else (lambda k: H[k] >= stop)
        res, j = ("loss" if hit(i) else None), i
        while res is None and j + 1 < n:
            j += 1
            if hit(j):
                res = "loss"
                break
            ex = L[j - 10:j].min() if side > 0 else H[j - 10:j].max()
            if (L[j] < ex) if side > 0 else (H[j] > ex):
                res = "win" if side * (ex - entry) > 0 else "loss"
                break
        out.append({"i": i, "side": side, "entry": float(entry), "res": res})
        if res is None:
            break
        flip = j > i and ((L[j] < L[j - 20:j].min()) if side > 0 else (H[j] > H[j - 20:j].max()))
        i = j if flip else j + 1                     # tego samego dnia mogło paść wybicie w drugą stronę
    return out


def turtle_info(df):
    """System w stylu Żółwi (własna implementacja ogólnie znanych zasad):
    N = 20-dniowa średnia (Wildera) zakresu prawdziwego; S1 = wybicie 20 dni / wyjście 10 dni;
    S2 = wybicie 55 dni / wyjście 20 dni; stop 2N; dokładki co 0,5N. Zwraca dict albo None."""
    if len(df) < 60:
        return None
    h, lo, c = df["High"].astype(float), df["Low"].astype(float), df["Close"].astype(float)
    o = df["Open"].astype(float) if "Open" in df else c
    pc = c.shift(1)
    tr = pd.concat([h - lo, (h - pc).abs(), (lo - pc).abs()], axis=1).max(axis=1)
    seed = tr.copy()                                 # pierwsze N to zwykła średnia z 20 dni, dalej (19 × N + TR) / 20
    seed.iloc[:19] = float("nan")
    seed.iloc[19] = tr.iloc[:20].mean()
    nser = seed.ewm(alpha=1 / 20, adjust=False).mean()
    N = float(nser.iloc[-1])
    if not N or N <= 0:
        return None
    H, L, C, O, NN = h.values, lo.values, c.values, o.values, nser.values
    n = len(H)
    last_res, since = None, None                     # wynik ostatniego zakończonego wybicia i od ilu sesji trwa obecne
    for b in s1_breaks(H, L, O, NN, n - 1):
        if b["res"] is None:                         # pozycja z tego wybicia nadal byłaby otwarta
            since = n - 1 - b["i"] if b["side"] > 0 else None
        else:
            last_res = b["res"]
    prior20, prior55 = float(H[-21:-1].max()), float(H[-56:-1].max())
    hi20, hi55 = float(H[-20:].max()), float(H[-55:].max())
    last = float(C[-1])
    if H[-1] > prior55:
        st = "s2"
    elif H[-1] > prior20:
        st = "s1"
    elif since is not None:
        st = "trend"
    elif (hi20 - last) <= 0.5 * N:
        st = "near"
    else:
        st = "none"
    return {"n": N, "hi20": hi20, "hi55": hi55, "lo10": float(L[-10:].min()), "lo20": float(L[-20:].min()),
            "prior20": prior20, "prior55": prior55, "st": st, "dist": (hi20 - last) / N, "since": since,
            "s1_last": last_res, "last": last}


def tech_metrics(df, light=False):
    """df: kolumny Open/High/Low/Close/Volume (dzienne). Zwraca dict lub None.
    light=True pomija wykresiki (szybsze – używane w teście historycznym)."""
    df = df.dropna(subset=["Close", "Volume"])
    if len(df) < 60:
        return None
    c = df["Close"].astype(float)
    v = df["Volume"].astype(float)
    h = df["High"].astype(float)
    lo = df["Low"].astype(float)
    last = float(c.iloc[-1])
    if last <= 0:
        return None

    dv20 = float((c * v).tail(20).mean())
    base_v = float(v.iloc[-23:-3].mean())          # 20 dni przed ostatnimi 3
    base5 = float(v.iloc[-25:-5].mean())           # 20 dni przed ostatnimi 5
    base1 = float(v.iloc[-21:-1].mean())
    if base_v <= 0 or base5 <= 0 or base1 <= 0:
        return None

    vol_ratio_3d = float(v.tail(3).mean() / base_v)
    vol_ratio_1d = float(v.iloc[-1] / base1)
    days_up = int((v.tail(5) > base5).sum())
    streak = 0
    for i in range(len(v) - 1, 0, -1):
        if v.iloc[i] > v.iloc[i - 1] and streak < 5:
            streak += 1
        else:
            break

    delta = c.diff()
    up = delta.clip(lower=0)
    down = -delta.clip(upper=0)
    rs = up.ewm(alpha=1 / 14, adjust=False).mean() / down.ewm(alpha=1 / 14, adjust=False).mean()
    rsi = float((100 - 100 / (1 + rs)).fillna(50).iloc[-1])
    rs2 = up.ewm(alpha=1 / 2, adjust=False).mean().iloc[-1] / max(down.ewm(alpha=1 / 2, adjust=False).mean().iloc[-1], 1e-12)
    day_rng = float(h.iloc[-1] - lo.iloc[-1])

    pc = c.shift(1)
    tr = pd.concat([h - lo, (h - pc).abs(), (lo - pc).abs()], axis=1).max(axis=1)
    atr = float(tr.ewm(alpha=1 / 14, adjust=False).mean().iloc[-1])

    sma20 = float(c.tail(20).mean())
    sma50 = float(c.tail(50).mean())
    high20 = float(h.tail(20).max())
    # wybicia w stylu Żółwi: zamknięcie powyżej maksimum z poprzednich 20 / 55 sesji
    prior20 = float(h.iloc[-21:-1].max())
    prior55 = float(h.iloc[-56:-1].max()) if len(h) >= 57 else None

    n = 30
    cl = [] if light else c.tail(n).tolist()
    vl = [] if light else v.tail(n).tolist()
    return {
        "price": last,
        "avg_dollar_vol": dv20,
        "avg_vol20": base1, "vol_last": float(v.iloc[-1]), "pin": pinned(df),
        "vol_ratio_3d": vol_ratio_3d,
        "vol_ratio_1d": vol_ratio_1d,
        "days_vol_up": days_up,
        "vol_streak": streak,
        "ret_1d": float(c.iloc[-1] / c.iloc[-2] - 1),
        "ret_5d": float(c.iloc[-1] / c.iloc[-6] - 1),
        "ret_20d": float(c.iloc[-1] / c.iloc[-21] - 1),
        "ret_60d": float(c.iloc[-1] / c.iloc[-61] - 1) if len(c) > 61 else None,
        "brk20": bool(last > prior20), "brk55": bool(prior55 is not None and last > prior55),
        "low10": float(lo.tail(10).min()), "low20": float(lo.tail(20).min()),
        "rsi": rsi,
        "rsi2": float(100 - 100 / (1 + rs2)),
        "gap": float(df["Open"].iloc[-1] / c.iloc[-2] - 1) if "Open" in df else 0.0,
        "clv": float((last - lo.iloc[-1]) / day_rng) if day_rng > 0 else 0.5,      # 1 = zamknięcie na szczycie dnia
        "h252": float(c.iloc[-1] / h.tail(252).max()) if len(h) >= 200 else None,
        "mom12": float(c.iloc[-22] / c.iloc[max(-253, -len(c))] - 1) if len(c) >= 245 else None,   # rok bez ostatniego miesiąca
        "atr": atr,
        "turtle": turtle_info(df) if not light else None,
        "atr_pct": atr / last,
        "sma20_dist": last / sma20 - 1,
        "sma50_dist": last / sma50 - 1,
        "dist_high20": last / high20 - 1,
        "spark_close": [round(x, 4) for x in cl],
        "spark_vol": [int(x) for x in vl],
    }


def vol_score(m):
    return (0.45 * scale(m["vol_ratio_3d"], 1.0, 3.0)
            + 0.30 * (m["days_vol_up"] / 5.0)
            + 0.15 * scale(m["vol_ratio_1d"], 1.0, 3.0)
            + 0.10 * (m["vol_streak"] / 5.0))


def trend_score(m):
    s_ret = scale(m["ret_5d"], -0.02, 0.06) * (1 - scale(m["ret_5d"], 0.15, 0.35))
    s_rsi = scale(m["rsi"], 45, 60) * (1 - scale(m["rsi"], 72, 88))
    s_high = 1 - scale(-m["dist_high20"], 0.0, 0.12)
    return (0.20 * (1.0 if m["sma20_dist"] > 0 else 0.0)
            + 0.20 * (1.0 if m["sma50_dist"] > 0 else 0.0)
            + 0.25 * s_ret + 0.20 * s_rsi + 0.15 * s_high)


def yf_download_hourly(part):
    import yfinance as yf
    return yf.download(part, period="5d", interval="60m", prepost=False, group_by="ticker",
                       auto_adjust=True, threads=True, progress=False)


def hourly_days(part):
    """Ostatnie sesje złożone z godzinowych świec Yahoo: ticker -> DataFrame (indeks = data)."""
    data = yf_download_hourly(part)
    if data is None or data.empty:
        return {}
    if not isinstance(data.columns, pd.MultiIndex):
        data = pd.concat({part[0]: data}, axis=1)
    out = {}
    for t in set(data.columns.get_level_values(0)) & set(part):
        df = data[t].dropna(subset=["Close"])
        if df.empty:
            continue
        idx = df.index if df.index.tz is not None else df.index.tz_localize("UTC")
        df = df.set_axis(idx.tz_convert("America/New_York")).between_time("09:30", "15:59")
        out[t] = df.groupby(df.index.date).agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"})
    return out


def fill_missing_sessions(out, drop_today=False, chunk=300, min_dollar=1.5e6):
    """Yahoo potrafi zgubić całą sesję w danych dziennych (tak było z 22.12.2026), choć ma ją w godzinowych.
    Wtedy wskaźniki byłyby o dzień stare, więc brakujący dzień odtwarzamy. Wolumen godzinowy jest zaniżony
    (bez aukcji), dlatego skalujemy go stosunkiem z sąsiednich dni. Zwraca listę uzupełnionych dat."""
    today = now_eastern().date()
    days = {t: set(df.dropna(subset=["Close"]).index.date) for t, df in out.items() if df is not None and not df.empty}
    if not days:
        return []
    try:
        ref = hourly_days(["SPY"]).get("SPY")
    except Exception as e:
        print(f"  ! kontrola brakujących sesji: {e}")
        return []
    if ref is None:
        return []
    closed = [d for d in ref.index if d < today or (d == today and not drop_today and not session_in_progress()
                                                    and now_eastern().hour >= 16)]
    gaps = [d for d in closed if any(d not in s for s in days.values())]          # wystarczy jedna spółka: 24.12 brak dnia u mniej niż połowy dał fałszywy sygnał GPRO
    if not gaps:
        return []
    need = []
    for t in days:
        x = out[t].dropna(subset=["Close", "Volume"]).tail(20)
        if any(d not in days[t] for d in gaps) and (t.startswith("^") or float((x["Close"] * x["Volume"]).mean()) >= min_dollar):
            need.append(t)
    print(f"  Yahoo nie ma sesji {', '.join(map(str, gaps))} w danych dziennych - odtwarzam z godzinowych ({len(need)} spółek)...")
    done = 0
    for i in range(0, len(need), chunk):
        try:
            hrs = hourly_days(need[i:i + chunk])
        except Exception as e:
            print(f"  ! dane godzinowe: {e}")
            continue
        for t, h in hrs.items():
            df = out[t].dropna(subset=["Close"])
            by = {x.date(): k for k, x in enumerate(df.index)}
            both = [d for d in h.index if d in by and d < today]
            add = [d for d in gaps if d not in by and d in h.index]
            if not both or not add:
                continue
            px = [float(df["Close"].iloc[by[d]]) / float(h.at[d, "Close"]) for d in both]
            if abs(float(np.median(px)) - 1) > 0.03:                    # inna skala cen (np. split) - nie mieszamy
                continue
            vr = [float(df["Volume"].iloc[by[d]]) / float(h.at[d, "Volume"]) for d in both if h.at[d, "Volume"] > 0]
            rows = h.loc[add].astype(float)
            rows["Volume"] = (rows["Volume"] * (float(np.median(vr)) if vr else 1.0)).round()
            rows.index = pd.DatetimeIndex([pd.Timestamp(d, tz=df.index.tz) for d in add])
            out[t] = pd.concat([df, rows]).sort_index()
            done += 1
    return gaps if done else []


PRICE_PARTS, PRICE_PART_PAUSE = 3, 300              # duży skan: ceny w 3 porcjach co 5 minut, żeby Yahoo nie dostało wszystkiego naraz


def download_prices(tickers, chunk=300, period="6mo", drop_today=False, track=True, parts=1):
    """Notowania dzienne z Yahoo. Niepełną dzisiejszą świecę odrzucamy w trakcie sesji USA
    (albo zawsze, gdy drop_today=True – tryb premarket). track=False: nie zmieniaj statusów źródeł."""
    import yfinance as yf
    out = {}
    total = len(tickers)
    for i in range(0, total, chunk):
        part = tickers[i:i + chunk]
        if i and i * parts // total != (i - chunk) * parts // total:
            print(f"\n  Przerwa {PRICE_PART_PAUSE // 60} min przed następną porcją cen.")
            time.sleep(PRICE_PART_PAUSE)
        print(f"  ceny: {min(i + chunk, total)}/{total}", end="\r", flush=True)
        try:
            data = yf.download(part, period=period, interval="1d", group_by="ticker",
                               auto_adjust=True, threads=True, progress=False)
        except Exception as e:
            print(f"\n  ! błąd pobierania paczki: {e}")
            continue
        if data is None or data.empty:
            continue
        if isinstance(data.columns, pd.MultiIndex):
            top = set(data.columns.get_level_values(0))
        else:                                   # pojedynczy ticker – kolumny bez poziomu tickera
            top = set()
            if len(part) == 1:
                data = pd.concat({part[0]: data}, axis=1)
                top = {part[0]}
        for t in part:
            if t in top:
                df = data[t]
                if df is not None and not df.empty and (session_in_progress() or drop_today) \
                        and df.index[-1].date() == now_eastern().date():
                    df = df.iloc[:-1]            # niepełna dzisiejsza świeca – pomijamy
                out[t] = df
        time.sleep(0.8)
    print()
    filled = fill_missing_sessions(out, drop_today)
    if track:
        for df in out.values():
            if df is not None and not df.dropna(subset=["Close"]).empty:
                d = df.dropna(subset=["Close"]).index[-1].date().isoformat()
                if LAST_BAR["date"] is None or d > LAST_BAR["date"]:
                    LAST_BAR["date"] = d
        SOURCE_STATUS["yfinance_ceny"] = ("ok" + (f" (odtworzono sesję {', '.join(d.strftime('%d.%m') for d in filled)})" if filled else "")) if out else "brak"
    return out


# --------------------------------------------------------------------------- #
# Źródła social / media
# --------------------------------------------------------------------------- #
def fetch_apewisdom(pages=6, sub="all-stocks"):
    """Reddit (WSB, r/stocks itd.) – agregat ApeWisdom, darmowe API. sub: 'all-stocks' albo nazwa jednego subreddita."""
    res = {}
    for p in range(1, pages + 1):
        j = get_json(f"https://apewisdom.io/api/v1.0/filter/{sub}/page/{p}", source="apewisdom")
        if not j or "results" not in j:
            break
        for r in j["results"]:
            try:
                res[r["ticker"]] = {
                    "rank": int(r.get("rank") or 0),
                    "rank_24h": int(r.get("rank_24h_ago") or 0) or None,
                    "mentions": int(r.get("mentions") or 0),
                    "mentions_24h": int(r.get("mentions_24h_ago") or 0),
                    "upvotes": int(r.get("upvotes") or 0),
                    "name": html.unescape(sv(r.get("name")))[:60],
                }
            except (TypeError, ValueError):
                continue
        if p >= int(j.get("pages") or 1):
            break
        time.sleep(0.5)
    if sub != "all-stocks":
        return res
    SOURCE_STATUS["reddit_apewisdom"] = "ok" if res else SOURCE_STATUS.get("apewisdom", "brak")
    return res


def fetch_stocktwits_trending():
    j = get_json("https://api.stocktwits.com/api/2/trending/symbols.json", source="stocktwits")
    if not j or "symbols" not in j:
        return {}
    return {s["symbol"]: i + 1 for i, s in enumerate(j["symbols"])}


def fetch_stocktwits_symbol(sym):
    j = get_json(f"https://api.stocktwits.com/api/2/streams/symbol/{sym}.json", source="stocktwits")
    if not j or "messages" not in j:
        return None
    msgs = j["messages"]
    if not msgs:
        return {"msgs_day": 0.0, "bull": None, "watchers": (j.get("symbol") or {}).get("watchlist_count")}
    now = dt.datetime.now(dt.timezone.utc)
    ts = []
    bull = bear = 0
    for m in msgs:
        try:
            ts.append(dt.datetime.strptime(m["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc))
        except Exception:
            pass
        s = ((m.get("entities") or {}).get("sentiment") or {}).get("basic")
        if s == "Bullish":
            bull += 1
        elif s == "Bearish":
            bear += 1
    span_h = max(0.5, (now - min(ts)).total_seconds() / 3600) if ts else 24
    return {
        "msgs_day": len(msgs) / span_h * 24,
        "bull": bull / (bull + bear) if (bull + bear) >= 5 else None,
        "watchers": (j.get("symbol") or {}).get("watchlist_count"),
    }


class YahooRest(Exception):
    """Nie pytamy Yahoo, bo trwa przerwa po odmowie."""


YSES_REST = 300                                    # s: w sesji po odmowie notowań tyle nie pytamy
YSES = {"n": 0, "base": 0, "fail": 0, "ts": 0.0, "rest": 0.0, "lock": threading.Lock()}          # odnowienia sesji Yahoo w tym uruchomieniu
YSES_MAX, YSES_PAUSE = 5, 900                      # po 5 nieudanych odnowieniach kwadrans przerwy i od nowa (przebieg trwa kilka godzin, blokada za liczbę zapytań mija)


SETTLE_AFTER, SETTLE_PAUSES = 1000, (120, 240)          # po tylu spółkach Yahoo przez chwilę nie daje klucza: tyle czekamy (s), drugi raz po odmowie


def yahoo_settle(n):
    """Po pobraniu tysięcy cen Yahoo odmawia klucza (28.12 i 29.12 w każdym wieczornym skanie, 3–4 min po starcie). W dużym skanie czekamy,
    zanim zapytamy o resztę, a po odmowie jeszcze raz. Sama ta próba nie liczy się jako brak danych (nie wywołuje awaryjnego skanu)."""
    fails = YSES["fail"]
    for pause in SETTLE_PAUSES if n > SETTLE_AFTER else (0,):
        if pause:
            print(f"  Czekam {pause // 60} min, zanim zapytam Yahoo o resztę danych.")
            time.sleep(pause)
        try:
            yahoo_quotes(["AAPL"])
            break
        except Exception as e:
            print(f"  ! sesja Yahoo: {e.__class__.__name__}: {str(e)[:120]}")
    YSES["fail"] = fails


def yahoo_reset(seen):
    """Nowe ciasteczko i klucz (crumb). Po jednej odmowie yfinance zapamiętuje zły klucz i do końca pracy dostaje „Invalid Crumb”.
    seen = numer sesji, na której padło zapytanie: gdy inny wątek już ją odnowił, wystarczy powtórzyć. False = limit wyczerpany."""
    with YSES["lock"]:
        if YSES["n"] != seen:
            return True
        if YSES["n"] - YSES["base"] >= YSES_MAX:
            if time.time() - YSES["ts"] < YSES_PAUSE:
                return False
            YSES["base"] = YSES["n"]
        YSES.update(n=YSES["n"] + 1, ts=time.time())
        from yfinance import cache
        from yfinance.data import YfData
        time.sleep(min(20, 2 * (YSES["n"] - YSES["base"]) ** 2))
        y = YfData()
        with y._cookie_lock:
            cache.get_cookie_cache().store("curlCffi", None)
            y._session.cookies.clear()
            y._cookie = y._crumb = None
            y._cookie_strategy = "basic"
        print(f"  Yahoo odrzuciło klucz sesji: odnowiony ({YSES['n']}. raz).")
        return True


def yahoo_get(url, params):
    """Zapytanie do Yahoo wspólnym połączeniem yfinance; po odmowie 401 odnawia sesję i próbuje jeszcze raz."""
    from yfinance.data import YfData
    for i in range(3):
        seen = YSES["n"]
        r = YfData().get(url, params=params)
        if getattr(r, "status_code", 200) != 401 or i == 2:
            return r
        try:
            if not yahoo_reset(seen):
                return r
        except Exception as e:
            print(f"  ! sesja Yahoo: {e.__class__.__name__}: {str(e)[:120]}")
            return r


def yahoo_json(path, params, source):
    """Dane z Yahoo tym samym połączeniem co ceny (udaje przeglądarkę), bo zwykłe zapytania z serwerów GitHuba Yahoo często blokuje. Zapas: zwykłe zapytanie."""
    try:
        return yahoo_get("https://query2.finance.yahoo.com" + path, params).json()
    except Exception:
        return get_json("https://query1.finance.yahoo.com" + path, params=params, source=source)


def fetch_yahoo_trending():
    j = yahoo_json("/v1/finance/trending/US", {"count": 50}, "yahoo_trending")
    try:
        quotes = j["finance"]["result"][0]["quotes"]
        return {q["symbol"]: i + 1 for i, q in enumerate(quotes)}
    except Exception:
        return {}


def yahoo_news(sym):
    """Liczba newsów z ostatnich 3 dni + 3 nagłówki (yfinance)."""
    try:
        import yfinance as yf
        items = yf.Ticker(sym).news or []
    except Exception:
        return None
    now = time.time()
    cnt = 0
    heads = []
    for it in items:
        c = it.get("content") or {}
        ts = it.get("providerPublishTime")
        if ts is None and c.get("pubDate"):
            try:
                ts = dt.datetime.strptime(c["pubDate"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp()
            except Exception:
                ts = None
        title = c.get("title") or it.get("title")
        if ts and now - ts <= 3 * 86400:
            cnt += 1
            if title:
                heads.append(title[:140])
    return {"count": cnt, "headlines": heads[:3], "titles": heads[:12]}


def google_trends(symbols, sleep=2.0):
    """Stosunek zainteresowania z ostatnich 3 dni do poprzednich 14 dni."""
    try:
        from pytrends.request import TrendReq
    except ImportError:
        SOURCE_STATUS["google_trends"] = "pominięte (brak pytrends)"
        return {}
    try:
        py = TrendReq(hl="en-US", tz=0)          # już tutaj łączy się z Google
    except Exception:
        SOURCE_STATUS["google_trends"] = "zablokowane"
        return {}
    out, fails = {}, 0
    for s in symbols:
        try:
            py.build_payload([f"{s} stock"], timeframe="today 1-m")
            d = py.interest_over_time()
            if d is None or d.empty:
                continue
            ser = d.iloc[:, 0].astype(float)
            base = ser.iloc[-17:-3].mean()
            if base > 0:
                out[s] = r2(float(ser.tail(3).mean() / base))
        except Exception:
            fails += 1
            if fails >= 3:
                SOURCE_STATUS["google_trends"] = "zablokowane"
                break
        time.sleep(sleep)
    if out:
        SOURCE_STATUS["google_trends"] = "ok"
    return out


def x_counts(sym, token):
    """Liczba tweetów z cashtagiem ($TICKER) – oficjalne API X (płatne)."""
    j = get_json("https://api.twitter.com/2/tweets/counts/recent",
                 params={"query": f"${sym} -is:retweet lang:en", "granularity": "day"},
                 headers={"Authorization": f"Bearer {token}"}, source="x_api")
    try:
        c = [d["tweet_count"] for d in j["data"]]
    except Exception:
        return None
    if len(c) < 5:
        return None
    recent = np.mean(c[-3:])
    base = np.mean(c[:-3])
    return {"count_7d": int(sum(c)), "ratio": float(recent / base) if base > 0 else None}


# --------------------------------------------------------------------------- #
# Historia (do liczenia wzrostu zainteresowania między dniami)
# --------------------------------------------------------------------------- #
def load_history(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}


def history_baseline(hist, today, ticker, key, min_days=2, max_days=10):
    for d in sorted(hist.keys(), reverse=True):
        try:
            age = (dt.date.fromisoformat(today) - dt.date.fromisoformat(d)).days
        except ValueError:
            continue
        if min_days <= age <= max_days:
            v = (hist[d].get(ticker) or {}).get(key)
            if v is not None:
                return v
    return None


# --------------------------------------------------------------------------- #
# Scoring + flagi + sygnały tekstowe
# --------------------------------------------------------------------------- #
# Moment wejścia: tylko to, co przeszło badanie z 23.12.2026 (1644 spółki, 10.2021-12.2026, kupno na otwarciu
# następnej sesji, wynik po 10 sesjach względem średniej wszystkich spółek; do 06.2024 / od 07.2024):
#   wzrost > 25% w 5 dni: -2,1% / -2,0%;  luka > 5% na wolumenie > 3x z mocnym zamknięciem: -1,0% / -3,4%;
#   silna spółka (top 20% rocznego wzrostu) z RSI(2) < 10: +0,6% / +0,6% (słaba przewaga, przed kosztami).
#   wybicie i cena > 1 ATR nad poziomem: -0,4% / -0,7%;  wybicie albo Mój filtr i wzrost > 3 ATR w 5 dni: ok. -0,2..-0,5%;
#   wybicie i cena do 0,5 ATR nad poziomem: 0,0% / 0,0% (jak rynek);  Mój filtr nad SMA50 bez pogoni: 0,0% / +0,3%.
# Czyli "ok" znaczy "jeszcze nie za późno", a nie "będzie rosło". Te same progi liczy na żywo strona (moment() w index.html).
DIP_MAX = 25


def in_study_universe(m):
    return m["price"] > 5 and m["avg_dollar_vol"] > 10e6 and 0.01 <= m["atr_pct"] <= 0.12


# Wnioski z badania 23.12.2026: 2220 spółek, 10.2021–12.2026, kupno na otwarciu następnej sesji, 10 sesji.
# Weszły tylko cechy, które działały w tę samą stronę do 06.2024 i od 07.2024. Liczby: [wynik vs rynek w % do 06.2024, od 07.2024].
# base: [ile % wejść doszło do zysku 2N przed stopem 2N, w obu okresach; wynik vs rynek w obu okresach; liczba przypadków]
LESSONS = {
    "base": {"dip": [53.6, 56.2, 0.54, 0.38, 40128], "brk": [49.3, 50.2, 0.03, -0.06, 61228], "mf": [50.6, 52.9, 0.07, 0.30, 51501],
             "late": [49.8, 48.9, -1.40, -1.72, 28783]},
    "dip": {"big": [1, "duży obrót (ponad 100 mln $ dziennie)", 0.80, 1.04], "mkt5": [1, "cały rynek spadł w 5 dni o ponad 2%", 0.94, 1.37]},
    "brk": {"big": [1, "duży obrót (ponad 100 mln $ dziennie)", 0.38, 0.12], "hivol": [-1, "duże dzienne wahania (ponad 5%)", -1.07, -0.85],
            "small": [-1, "mały obrót (poniżej 10 mln $ dziennie)", -0.29, -0.44], "mktdn": [-1, "S&P 500 poniżej średniej z 50 dni", -0.39, -0.42]},
    "mf": {"weak12": [-1, "słaby ostatni rok na tle rynku (dolne 30%)", -0.33, -0.23]},
    "late": {"hivol": [-1, "duże dzienne wahania (ponad 5%)", -2.93, -3.10], "vol3": [-1, "wolumen ponad 3× normy", -2.86, -3.75],
             "deep": [-1, "ponad 30% poniżej szczytu z roku", -1.98, -4.19], "nearhi": [1, "blisko szczytu z roku (strata była mniejsza)", -0.34, -0.23]},
}


def lesson_flags(m, market=None, mom_low=None):
    """Cechy spółki, o których badanie coś mówi (klucze z LESSONS)."""
    spy = (((market or {}).get("indices") or {}).get("SPY") or {})
    dv, a, h = m.get("avg_dollar_vol") or 0, m.get("atr_pct") or 0, m.get("h252")
    f = {"big": dv > 1e8, "small": 0 < dv < 1e7, "hivol": a > 0.05, "vol3": (m.get("vol_ratio_1d") or 0) >= 3,
         "deep": h is not None and h < 0.7, "nearhi": h is not None and h > 0.95,
         "weak12": mom_low is not None and m.get("mom12") is not None and m["mom12"] < mom_low,
         "mktdn": spy.get("above_sma50") is False, "mkt5": (spy.get("ret_5d") or 0) < -0.02}
    return [k for k, v in f.items() if v]


def lesson_kind(moment, why=""):
    return {"dip": "dip", "far": "late", "late": "late"}.get(moment) or (("brk" if (why or "").startswith("wybicie") else "mf") if moment in ("ok", "earn") else None)


def lessons_for(moment, why, flags):
    """[(+1 pomagało / -1 szkodziło, opis)] dla spółki w danym momencie."""
    L = LESSONS.get(lesson_kind(moment, why)) or {}
    return [(L[k][0], L[k][1]) for k in flags or [] if k in L]


def mom_low_limit(metrics):
    xs = sorted(m["mom12"] for m in metrics.values() if m.get("mom12") is not None and in_study_universe(m))
    return xs[int(len(xs) * 0.3)] if len(xs) >= 200 else None


def strong_tickers(metrics):
    """Spółki z najwyższych 20% rocznego wzrostu (bez ostatniego miesiąca): ticker -> percentyl 80-99."""
    xs = sorted((m["mom12"], t) for t, m in metrics.items() if m.get("mom12") is not None and in_study_universe(m))
    n = len(xs)
    if n < 50:
        return {}
    return {t: min(99, int(100 * (i + 1) / n)) for i, (_, t) in enumerate(xs) if (i + 1) / n > 0.8}


PIN_FLAG = "kurs stoi: pewnie wykup"
PIN_WHY = "kurs od 10 sesji stoi w miejscu, pewnie trwa wykup spółki po ustalonej cenie, więc nie ma już na czym zarobić"


def pinned(df):
    """Spółka w trakcie wykupu: przez 10 sesji cały ruch (od dołka do szczytu) poniżej 2%. Zwykłe akcje nigdy tak nie stoją:
    na 3063 wykresach z 28.12.2026 wychodziły prawie same spółki z ogłoszonym przejęciem (np. BILL po 63,25 $, PTC)."""
    x = df.dropna(subset=["High", "Low"]).tail(10)
    return len(x) == 10 and float(x["Low"].min()) > 0 and float(x["High"].max()) / float(x["Low"].min()) - 1 < 0.02


def entry_moment(m, strong=None, mf=False, earn_days=None):
    """(etykieta, wyjaśnienie) po ostatniej pełnej sesji: late | far = za późno, dip = korekta silnej spółki,
    ok = jeszcze dobry czas, earn = byłoby ok/dip, ale zaraz wyniki, wait = blisko wybicia, None."""
    if m.get("pin"):
        return None, PIN_WHY
    if m["ret_5d"] > 0.25:
        return "late", f"wzrost {m['ret_5d'] * 100:.0f}% w 5 dni"
    if m.get("gap", 0) > 0.05 and m["vol_ratio_1d"] > 3 and m.get("clv", 0) > 0.6:
        return "late", f"luka +{m['gap'] * 100:.0f}% na wolumenie {m['vol_ratio_1d']:.1f}×"
    t, atr, p = m.get("turtle") or {}, m.get("atr") or 0, m["price"]
    brk = t.get("st") in ("s1", "s2")
    over = (p - t["prior20"]) / atr if brk and atr else None
    rise = (p - p / (1 + m["ret_5d"])) / atr if atr else 0
    if over is not None and over > 1:
        return "far", f"cena jest {over:.1f} ATR nad poziomem wybicia"
    if (brk or mf) and rise > 3:
        return "far", f"wzrost o {rise:.1f} ATR w 5 dni"
    good = None
    if strong and m.get("rsi2", 50) < 10 and in_study_universe(m):
        good = "dip", f"roczny wzrost lepszy niż u {strong}% spółek, a RSI(2) spadło do {m['rsi2']:.0f}"
    elif over is not None and 0 <= over <= 0.5 and not (t["st"] == "s1" and t.get("s1_last") == "win"):
        good = "ok", f"wybicie, a cena jest tylko {over:.1f} ATR nad poziomem {t['prior20']:.2f}"
    elif mf and m.get("sma50_dist", 0) > 0:
        good = "ok", "spełnia Mój filtr, jest nad średnią z 50 dni i nie uciekła"
    if good:
        return ("earn", good[1]) if earn_days is not None and 0 <= earn_days <= 7 else good
    if t.get("st") == "near":
        return "wait", f"blisko wybicia, poziom {t['hi20']:.2f}"
    return None, None


def build_record(sym, name, m, social, hist, today, fv=None, ctx=None):
    s_vol = vol_score(m)
    s_trend = trend_score(m)

    ape = social.get("ape") or {}
    mentions = ape.get("mentions")
    base = history_baseline(hist, today, sym, "ape")
    if base is None and ape:
        base = ape.get("mentions_24h")
    reddit_growth = None
    if mentions is not None and base is not None:
        reddit_growth = (mentions + 1) / (base + 1)
    s_reddit = None
    if mentions is not None and mentions >= 3:
        s_reddit = 0.7 * nz(scale(reddit_growth, 1.0, 4.0)) + 0.3 * scale(math.log10(mentions), 0.5, 2.5)
    elif ape:
        s_reddit = 0.0

    st = social.get("st") or {}
    st_base = history_baseline(hist, today, sym, "st")
    st_growth = None
    if st.get("msgs_day") is not None and st_base:
        st_growth = (st["msgs_day"] + 1) / (st_base + 1)
    s_st = None
    if st:
        s_st = (0.40 * nz(scale(math.log10(st["msgs_day"] + 1), 0.5, 2.5))
                + 0.25 * (1.0 if social.get("st_rank") else 0.0)
                + 0.15 * nz(scale(st.get("bull"), 0.5, 0.8))
                + 0.20 * nz(scale(st_growth, 1.0, 3.0)))

    x = social.get("x") or {}
    s_x = None
    if x:
        s_x = 0.7 * nz(scale(x.get("ratio"), 1.0, 3.0)) + 0.3 * scale(math.log10(x["count_7d"] + 1), 1.0, 4.0)

    s_social = mean_available([(s_reddit, 1.0), (s_st, 0.8), (s_x, 1.0)])

    news = social.get("news") or {}
    s_news = scale(news.get("count"), 0, 6) if news else None
    s_yt = 1.0 if social.get("yahoo_rank") else (0.0 if social.get("yahoo_checked") else None)
    s_media = mean_available([(s_news, 1.0), (s_yt, 0.7)])          # bez Google Trends: znamy je tylko dla 20 spółek, więc zaniżałyby im wynik wobec reszty

    w = WEIGHTS
    score = 100 * (w["vol"] * s_vol + w["trend"] * s_trend
                   + w["social"] * nz(s_social) + w["media"] * nz(s_media))
    pillars = sum(1 for p in (s_vol, s_trend, s_social, s_media) if p is not None and p >= 0.5)

    flags = []
    if m["ret_5d"] > 0.25 or m["rsi"] > 80:
        flags.append("rozciągnięta")
    if m["ret_5d"] > 0.40 or (m["price"] < 2 and m["ret_5d"] > 0.20):
        flags.append("ryzyko pump")
    if m.get("pin"):
        flags.append(PIN_FLAG)
    if m["avg_dollar_vol"] < 3e6:
        flags.append("niska płynność")
    if m["sma50_dist"] < 0:
        flags.append("pod SMA50")
    if m["atr_pct"] > 0.08:
        flags.append("wysoka zmienność")

    fv = fv or {}
    if fv.get("float") and fv["float"] < 20e6 and m["ret_5d"] > 0.15:
        flags.append("mały float")
    if fv.get("short_float") and fv["short_float"] >= 20:
        flags.append("wysoki short")
    earn_date = (((ctx or {}).get("earnings") or {}).get(sym) or {}).get("d")
    earn_days = fv.get("earnings_days")
    if earn_date and earn_date != "-":              # data z Yahoo (bez konta Finviz)
        earn_days = (dt.date.fromisoformat(earn_date) - now_eastern().date()).days
        if earn_days < 0:
            earn_date = earn_days = None
    else:
        earn_date = None
    if earn_days is not None and 0 <= earn_days <= 7:
        flags.append({0: "wyniki dziś", 1: "wyniki jutro"}.get(earn_days, f"wyniki za {earn_days} d"))

    # --- siła względna i sektor (ctx pochodzi z fetch_market_context / cache sektorów)
    ctx = ctx or {}
    bench = ctx.get("bench") or {}
    rs20 = (m["ret_20d"] - bench["ret_20d"]) if bench.get("ret_20d") is not None else None
    rs60 = (m["ret_60d"] - bench["ret_60d"]) if (bench.get("ret_60d") is not None and m.get("ret_60d") is not None) else None
    rs_rank = rs_percentile(rs_composite(m), ctx.get("rs_breaks"))
    sector = sv(fv.get("sector")) or sv((ctx.get("sector_of") or {}).get(sym))
    if sector == "-":
        sector = ""
    etf = sector_etf(sector)
    sec_rs20 = (ctx.get("sector_rs") or {}).get(etf) if etf else None
    if rs_rank is not None and rs_rank < 30:
        flags.append("słabszy od rynku")
    if sec_rs20 is not None and sec_rs20 < -0.03:
        flags.append("słaby sektor")

    moment, moment_why = entry_moment(m, (ctx.get("strong") or {}).get(sym), my_filter_ok(sym, m), earn_days)
    sig = []
    if m.get("brk55"):
        sig.append("Wybicie ponad 55-dniowe maksimum (styl Żółwi)")
    elif m.get("brk20"):
        sig.append("Wybicie ponad 20-dniowe maksimum (styl Żółwi)")
    if rs_rank is not None and rs_rank >= 80:
        sig.append(f"Siła względna: lepsza niż {rs_rank}% rynku (20–60 dni)")
    if sec_rs20 is not None and sec_rs20 > 0.01 and (rs20 or 0) > 0:
        sig.append(f"Sektor {SECTOR_ETFS.get(etf, sector)} prowadzi rynek ({sec_rs20 * 100:+.1f}% vs S&P 500, 20 dni)")
    if fv.get("rel_vol") and fv["rel_vol"] >= 2:
        sig.append(f"Finviz: wolumen względny {fv['rel_vol']:.1f}×")
    if m["vol_ratio_3d"] >= 1.5:
        sig.append(f"Wolumen z 3 dni = {m['vol_ratio_3d']:.1f}× normy")
    if m["days_vol_up"] >= 4:
        sig.append(f"{m['days_vol_up']}/5 ostatnich dni z podwyższonym wolumenem")
    if m["vol_streak"] >= 3:
        sig.append(f"Wolumen rośnie {m['vol_streak']} dni z rzędu")
    if m["sma20_dist"] > 0 and m["sma50_dist"] > 0:
        sig.append("Cena powyżej SMA20 i SMA50")
    if m["dist_high20"] > -0.03:
        sig.append("Blisko 20-dniowego szczytu")
    if mentions and mentions >= 10 and reddit_growth and reddit_growth >= 1.5:
        sig.append(f"Reddit: {mentions} wzmianek, ×{reddit_growth:.1f} vs wcześniej")
    if social.get("st_rank"):
        sig.append(f"StockTwits trending (#{social['st_rank']})")
    if st.get("bull") is not None and st["bull"] >= 0.65:
        sig.append(f"StockTwits: {st['bull'] * 100:.0f}% bycze wpisy")
    if social.get("yahoo_rank"):
        sig.append(f"Yahoo Finance trending (#{social['yahoo_rank']})")
    if social.get("trends") and social["trends"] >= 1.5:
        sig.append(f"Google Trends ×{social['trends']:.1f}")
    if x.get("ratio") and x["ratio"] >= 1.5:
        sig.append(f"X: ×{x['ratio']:.1f} wzmianek $cashtag")
    if news.get("count", 0) >= 3:
        sig.append(f"{news['count']} newsów w 3 dni")

    rec = {
        "ticker": sym, "name": name,
        "price": rp(m["price"]), "avg_dollar_vol": r2(m["avg_dollar_vol"], 0),
        "exch": EXCH.get(sym, ""), "avg_vol": r2(m.get("avg_vol20"), 0), "vol_last": r2(m.get("vol_last"), 0),
        "mf": 1 if my_filter_ok(sym, m) else 0,
        "turtle": ({k: (r2(v, 4) if isinstance(v, float) else v) for k, v in m["turtle"].items()} if m.get("turtle") else None),
        "vol_ratio_3d": r2(m["vol_ratio_3d"]), "vol_ratio_1d": r2(m["vol_ratio_1d"]),
        "days_vol_up": m["days_vol_up"], "vol_streak": m["vol_streak"],
        "ret_1d": r2(m["ret_1d"], 4), "ret_5d": r2(m["ret_5d"], 4), "ret_20d": r2(m["ret_20d"], 4),
        "rsi": r2(m["rsi"], 1), "atr": r2(m["atr"], 3), "atr_pct": r2(m["atr_pct"], 4),
        "sma20_dist": r2(m["sma20_dist"], 4), "sma50_dist": r2(m["sma50_dist"], 4),
        "dist_high20": r2(m["dist_high20"], 4),
        "reddit_mentions": mentions, "reddit_growth": r2(reddit_growth),
        "reddit_rank": ape.get("rank"),
        "st_msgs_day": r2(st.get("msgs_day"), 1) if st else None,
        "st_bull": r2(st.get("bull")) if st else None,
        "st_trending": social.get("st_rank"),
        "yahoo_trending": social.get("yahoo_rank"),
        "news_3d": news.get("count") if news else None,
        "headlines": news.get("headlines", []) if news else [],
        "trends_ratio": r2(social.get("trends")),
        "x_ratio": r2(x.get("ratio")) if x else None,
        "x_count_7d": x.get("count_7d") if x else None,
        "scores": {"vol": r2(s_vol), "trend": r2(s_trend),
                   "social": r2(s_social) if s_social is not None else None,
                   "media": r2(s_media) if s_media is not None else None},
        "score": r2(score, 1), "pillars": pillars,
        "flags": flags, "signals": sig,
        "spark_close": m["spark_close"], "spark_vol": m["spark_vol"],
        "sector": sector or None, "industry": fv.get("industry"),
        "rs20": r2(rs20, 4), "rs60": r2(rs60, 4), "rs_rank": rs_rank,
        "sector_etf": etf, "sector_rs20": r2(sec_rs20, 4), "ret_60d": r2(m.get("ret_60d"), 4),
        "brk20": 1 if m.get("brk20") else 0, "brk55": 1 if m.get("brk55") else 0,
        "low10": r2(m.get("low10")), "low20": r2(m.get("low20")),
        "mcap": r2(fv.get("mcap"), 0), "float": r2(fv.get("float"), 0),
        "short_float": r2(fv.get("short_float"), 1), "fv_rel_vol": r2(fv.get("rel_vol")),
        "earnings_days": earn_days, "earnings_date": earn_date,
        "moment": moment, "moment_why": moment_why,
    }
    return rec


# --------------------------------------------------------------------------- #
# Kontekst rynku, siła względna (RS) i sektory
# --------------------------------------------------------------------------- #
INDEX_ETFS = [("SPY", "S&P 500"), ("QQQ", "Nasdaq 100"), ("IWM", "Russell 2000")]
SECTOR_ETFS = {"XLK": "Technologia", "XLF": "Finanse", "XLE": "Energia", "XLV": "Ochrona zdrowia",
               "XLY": "Konsumpcja cykliczna", "XLP": "Konsumpcja podstawowa", "XLI": "Przemysł",
               "XLB": "Surowce", "XLU": "Użyteczność publiczna", "XLRE": "Nieruchomości",
               "XLC": "Komunikacja"}
SECTOR_MAP = {   # nazwa sektora (Yahoo / Finviz, małymi literami) -> ETF sektorowy
    "technology": "XLK", "financial services": "XLF", "financial": "XLF", "financials": "XLF",
    "energy": "XLE", "healthcare": "XLV", "health care": "XLV", "consumer cyclical": "XLY",
    "consumer discretionary": "XLY", "consumer defensive": "XLP", "consumer staples": "XLP",
    "industrials": "XLI", "basic materials": "XLB", "materials": "XLB", "utilities": "XLU",
    "real estate": "XLRE", "communication services": "XLC", "communications": "XLC",
}
EXTRA = {}          # wyniki dodatkowe skanu: market, backtest, snapshots, rs_breaks, sectors
MKT_PX = {}         # notowania ETF-ów rynkowych (SPY itd.) z ostatniego pobrania
PREV = {"latest": None, "loaded": False}


def sector_etf(sector):
    return SECTOR_MAP.get(sv(sector).lower()) if sector else None


def etf_stats(df):
    """Podstawowe statystyki indeksu/ETF-a z dziennych notowań."""
    df = df.dropna(subset=["Close"])
    c = df["Close"].astype(float)
    if len(c) < 25:
        return None
    last = float(c.iloc[-1])

    def ret(n):
        return float(last / c.iloc[-1 - n] - 1) if len(c) > n else None

    def sma(n):
        return float(c.tail(n).mean()) if len(c) >= n else None
    s20, s50, s200 = sma(20), sma(50), sma(200)
    return {"price": last, "ret_1d": ret(1), "ret_5d": ret(5), "ret_20d": ret(20), "ret_60d": ret(60),
            "above_sma20": (last > s20) if s20 else None, "above_sma50": (last > s50) if s50 else None,
            "above_sma200": (last > s200) if s200 else None,
            "sma20_gt_sma50": (s20 > s50) if (s20 and s50) else None}


def build_regime(idx, vix, breadth):
    """Prosty, jawny model „pogody rynkowej" 0–100 (reguły widać w polu reasons)."""
    pts = mx = 0
    reasons = []

    def add(w, ok, yes, no):
        nonlocal pts, mx
        if ok is None:
            return
        mx += w
        if ok:
            pts += w
            reasons.append("+ " + yes)
        else:
            reasons.append("− " + no)
    spy, qqq = idx.get("SPY") or {}, idx.get("QQQ") or {}
    add(25, spy.get("above_sma50"), "S&P 500 powyżej SMA50", "S&P 500 poniżej SMA50")
    add(15, spy.get("above_sma200"), "S&P 500 powyżej SMA200", "S&P 500 poniżej SMA200")
    add(10, spy.get("sma20_gt_sma50"), "SMA20 > SMA50 na S&P 500", "SMA20 < SMA50 na S&P 500")
    add(10, qqq.get("above_sma50"), "Nasdaq 100 powyżej SMA50", "Nasdaq 100 poniżej SMA50")
    if vix and vix.get("level") is not None:
        lv = vix["level"]
        mx += 20
        if lv < 20:
            pts += 20
            reasons.append(f"+ VIX niski ({lv:.1f})")
        elif lv < 25:
            pts += 10
            reasons.append(f"~ VIX podwyższony ({lv:.1f})")
        else:
            reasons.append(f"− VIX wysoki ({lv:.1f})")
    if breadth and breadth.get("pct_above_sma50") is not None:
        b = breadth["pct_above_sma50"]
        mx += 20
        if b >= 0.5:
            pts += 20
            reasons.append(f"+ {b * 100:.0f}% spółek powyżej SMA50")
        elif b >= 0.4:
            pts += 10
            reasons.append(f"~ tylko {b * 100:.0f}% spółek powyżej SMA50")
        else:
            reasons.append(f"− tylko {b * 100:.0f}% spółek powyżej SMA50")
    if not mx:
        return None
    score = round(100 * pts / mx)
    label = "sprzyjający" if score >= 70 else ("neutralny" if score >= 45 else "ostrożnie")
    return {"score": score, "label": label, "reasons": reasons}


def breadth_from_metrics(metrics):
    n = len(metrics)
    if n < 200:
        return None
    return {"n": n,
            "pct_above_sma20": round(sum(1 for m in metrics.values() if m["sma20_dist"] > 0) / n, 3),
            "pct_above_sma50": round(sum(1 for m in metrics.values() if m["sma50_dist"] > 0) / n, 3),
            "pct_up_5d": round(sum(1 for m in metrics.values() if m["ret_5d"] > 0) / n, 3)}


def fetch_market_context(breadth=None):
    """Indeksy, VIX i sektory (ETF-y) z Yahoo + ocena „pogody rynkowej". Zwraca dict lub None."""
    syms = [s for s, _ in INDEX_ETFS] + list(SECTOR_ETFS) + ["^VIX"]
    px = download_prices(syms, chunk=40, period="1y", track=False)
    MKT_PX.update(px)
    idx = {}
    for sym, nm in INDEX_ETFS:
        st = etf_stats(px[sym]) if sym in px else None
        if st:
            idx[sym] = dict(st, name=nm)
    if "SPY" not in idx:
        SOURCE_STATUS["kontekst_rynku"] = "brak"
        return None
    vix = None
    if "^VIX" in px:
        c = px["^VIX"].dropna(subset=["Close"])["Close"].astype(float)
        if len(c) >= 6:
            vix = {"level": float(c.iloc[-1]), "chg_1d": float(c.iloc[-1] / c.iloc[-2] - 1),
                   "chg_5d": float(c.iloc[-1] / c.iloc[-6] - 1)}
    spy = idx["SPY"]
    sectors = []
    for etf, nm in SECTOR_ETFS.items():
        st = etf_stats(px[etf]) if etf in px else None
        if not st:
            continue
        sectors.append({"etf": etf, "name": nm, "ret_1d": st["ret_1d"], "ret_5d": st["ret_5d"], "ret_20d": st["ret_20d"],
                        "rs_20d": (st["ret_20d"] - spy["ret_20d"]) if (st["ret_20d"] is not None and spy["ret_20d"] is not None) else None,
                        "rs_5d": (st["ret_5d"] - spy["ret_5d"]) if (st["ret_5d"] is not None and spy["ret_5d"] is not None) else None})
    sectors.sort(key=lambda x: -(x["rs_20d"] if x["rs_20d"] is not None else -9))
    SOURCE_STATUS["kontekst_rynku"] = "ok"
    return clean({"indices": idx, "vix": vix, "sectors": sectors, "breadth": breadth,
                  "bench": {"ret_20d": spy["ret_20d"], "ret_60d": spy["ret_60d"]},
                  "regime": build_regime(idx, vix, breadth)})


def rs_composite(m):
    r20, r60 = m.get("ret_20d"), m.get("ret_60d")
    if r20 is None:
        return None
    return 0.5 * r20 + 0.5 * r60 if r60 is not None else r20


def rs_breakpoints(metrics):
    vals = [x for x in (rs_composite(m) for m in metrics.values()) if x is not None]
    if len(vals) < 200:
        return None
    return [round(float(np.percentile(vals, p)), 4) for p in range(0, 101)]


def rs_percentile(x, breaks):
    """Który percentyl rynku zajmuje wartość x (0–99); breaks = 101 punktów podziału."""
    if x is None or not breaks:
        return None
    import bisect
    return int(max(0, min(99, bisect.bisect_right(breaks, x) - 1)))


def quote_earn(q, day):
    """Data najbliższych wyników z notowania Yahoo; None, gdy brak albo już minęła (Yahoo zostawia przy części spółek stare daty)."""
    ts = (q or {}).get("earningsTimestampStart") or (q or {}).get("earningsTimestamp")
    d = dt.datetime.fromtimestamp(ts, dt.timezone.utc).date().isoformat() if ts else None
    return d if d and d >= day else None


def fetch_earnings(tickers, cache, budget_s=90, quotes=None):
    """Daty najbliższych wyników kwartalnych z Yahoo. cache: ticker -> {d: data albo '-', c: dzień sprawdzenia}.
    Pytamy ponownie, gdy data minęła albo wpis jest starszy niż 3 dni, a bez daty 1 dzień (Yahoo często zmienia daty szacunkowe)."""
    import yfinance as yf
    today = now_eastern().date()

    def stale(e):
        try:
            return (today - dt.date.fromisoformat(e["c"])).days >= (1 if e["d"] == "-" else 3) or (e["d"] != "-" and e["d"] < today.isoformat())
        except (KeyError, TypeError, ValueError):
            return True
    t0, added, fails = time.time(), 0, 0
    for t in tickers:                                       # data z notowań całego rynku nie wymaga pytania o każdą spółkę osobno
        d = quote_earn((RAWQ["q"] if quotes is None else quotes).get(t), today.isoformat())
        if d and cache.get(t) != {"d": d, "c": today.isoformat()}:
            cache[t] = {"d": d, "c": today.isoformat()}
            added += 1
    for t in tickers:
        if not stale(cache.get(t)):
            continue
        if time.time() - t0 > budget_s:
            break
        try:
            ds = (yf.Ticker(t).calendar or {}).get("Earnings Date") or []
            ds = sorted(d.isoformat()[:10] for d in (ds if isinstance(ds, (list, tuple)) else [ds]))
            was = (cache.get(t) or {}).get("d", "-")
            cache[t] = {"d": next((d for d in ds if d >= today.isoformat()), was if was >= today.isoformat() else "-"), "c": today.isoformat()}          # pusta odpowiedź nie kasuje znanej daty
            added, fails = added + 1, 0
        except Exception:
            fails += 1
            if fails >= 6:
                SOURCE_STATUS["daty_wynikow"] = "zablokowane"
                break
        time.sleep(0.1)
    known = sum(1 for t in tickers if (cache.get(t) or {}).get("d", "-") != "-")
    SOURCE_STATUS.setdefault("daty_wynikow", f"ok ({known} spółek)" if known else "brak")
    return added


def yf_info(t):
    """Dane spółki z Yahoo. Gdy Yahoo odmawia, yfinance oddaje prawie pusty słownik zamiast błędu: to awaria, a nie „brak danych”."""
    import yfinance as yf
    i = yf.Ticker(t).info or {}
    if not (i.get("quoteType") or i.get("marketCap") or i.get("sector")):
        raise ValueError("pusta odpowiedź Yahoo")
    return i


def fetch_sectors(tickers, cache, limit=60):
    """Sektory spółek z Yahoo (wolne, więc z limitem na uruchomienie; wynik trafia do cache).
    cache: dict ticker -> sektor ('-' = nieznany). Zwraca liczbę nowych wpisów."""
    todo = sorted((t for t in tickers if cache.get(t, "-") == "-"), key=lambda t: t in cache)[:limit]      # najpierw nowe, potem dotąd nieznane
    added = fails = 0
    try:
        known = (PRO["m"].get("meta") or fb_get("swing/fmeta") or {}) if todo else {}
    except Exception:
        known = {}
    for t in [t for t in todo if (known.get(t) or {}).get("s")]:           # sektor, który zna już Terminal
        cache[t] = known[t]["s"]
        added += 1
        todo.remove(t)
    for t in todo:
        try:
            sec = sv(yf_info(t).get("sector")) or "-"
            added += cache.get(t) != sec
            cache[t] = sec
            fails = 0
        except Exception:
            fails += 1
            if fails >= 6:
                SOURCE_STATUS["sektory"] = "zablokowane"
                break
        time.sleep(0.3)
    if added:
        SOURCE_STATUS.setdefault("sektory", "ok")
    return added


FACTS_DAYS = 7                                     # float i short zmieniają się rzadko (short giełda podaje 2 razy w miesiącu)


def fetch_facts(tickers, cache, budget_s):
    """Wartość spółki, float i % sprzedanych na krótko z Yahoo. cache: {ticker: {c: dzień, m, f, s}}. Zwraca nowe wpisy."""
    today = now_eastern().date()
    old, t0, new, fails = (today - dt.timedelta(days=FACTS_DAYS)).isoformat(), time.time(), {}, 0
    for t in tickers:
        c = cache.get(t) or {}
        if c.get("c", "") > old and (c.get("m") or c.get("f")):      # wpis bez żadnej liczby sprawdzamy ponownie
            continue
        if fails >= 6 or time.time() - t0 > budget_s:
            break
        try:
            i = yf_info(t)
            new[t] = {"c": today.isoformat(), "m": i.get("marketCap"), "f": i.get("floatShares"), "s": r2(i.get("shortPercentOfFloat"), 4)}
            fails = 0
        except Exception:
            fails += 1
        time.sleep(0.05)
    cache.update(new)
    n = sum(1 for t in tickers if (cache.get(t) or {}).get("f"))
    SOURCE_STATUS["float_short"] = f"ok ({n} z {len(tickers)} spółek)" if n else "brak"
    return new


def facts_fill(facts, tickers):
    """Gdy Yahoo nie dało floatu albo shortów (np. po blokadzie), float bierzemy z kart Terminala, a akcje sprzedane na krótko z raportu FINRA.
    Uzupełnia tylko w pamięci, do tego skanu; następna udana odpowiedź Yahoo ma pierwszeństwo. Zwraca liczbę uzupełnionych."""
    need = [t for t in tickers if (facts.get(t) or {}).get("s") is None or not (facts.get(t) or {}).get("f")]
    if not need:
        return 0
    try:
        meta = (PRO["m"] or {}).get("meta") or fb_get("swing/fmeta") or {}
        short = ((PRO["m"] or {}).get("short") or json.loads(fb_get("swing/pro/short") or "{}")).get("r") or {}
    except Exception as e:
        print(f"  ! float i short z drugiego źródła: {e.__class__.__name__}: {str(e)[:100]}")
        return 0
    n = 0
    for t in need:
        e = dict(facts.get(t) or {})
        if not e.get("f") and (meta.get(t) or {}).get("f"):
            e["f"] = meta[t]["f"]
        z = short.get(t)
        if e.get("s") is None and e.get("f") and z and z[0]:
            s = z[0] / e["f"]
            if s <= .6:                                     # jak w Terminalu: więcej to zwykle zła liczba akcji w obrocie
                e["s"] = r2(s, 4)
        if e != (facts.get(t) or {}):
            facts[t], n = e, n + 1
    return n


def facts_fv(e):
    """Wpis z cache w układzie danych Finviz (short w procentach)."""
    e = e or {}
    return {k: v for k, v in (("mcap", e.get("m")), ("float", e.get("f")), ("short_float", e["s"] * 100 if e.get("s") is not None else None)) if v is not None}


# --------------------------------------------------------------------------- #
# Premarket (04:00–09:30 czasu Nowego Jorku): gap + wolumen przed otwarciem
# --------------------------------------------------------------------------- #
# Handel 23/5 (od 6.12.2026): noc 21:00–04:00 ET, premarket 04:00–09:30, sesja 09:30–16:00,
# after-hours 16:00–20:00, przerwa 20:00–21:00. Tydzień: niedziela 21:00 → piątek 20:00 ET.
SESSION_PL = {"night": "sesja nocna", "pre": "premarket", "regular": "sesja główna",
              "after": "po sesji (after-hours)", "closed": "przerwa"}


# Dni bez handlu na NYSE/Nasdaq (2026–2027). Sesja nocna przed takim dniem też jest zamknięta.
US_HOLIDAYS = {"2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26",
               "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"}


def us_session(n=None):
    n = n or now_eastern()
    wd, t = n.weekday(), n.time()
    trade_day = n.date() + dt.timedelta(days=1) if t >= dt.time(21, 0) else n.date()
    if trade_day.isoformat() in US_HOLIDAYS or (t >= dt.time(4, 0) and n.date().isoformat() in US_HOLIDAYS):
        return "closed"
    if wd == 5:
        return "closed"
    if wd == 6:
        return "night" if t >= dt.time(21, 0) else "closed"
    if t < dt.time(4, 0):
        return "night"
    if t < dt.time(9, 30):
        return "pre"
    end = session_close(n.date())
    if t < end:
        return "regular"
    if t < dt.time(end.hour + 4, 0):
        return "after"
    if t < dt.time(21, 0):
        return "closed"
    return "night" if wd <= 3 else "closed"


def premarket_hours_now():
    return us_session() == "pre"


def yf_download_intraday(part, period="5d"):
    """Świece 5-minutowe z rozszerzonych godzin (osobna funkcja, żeby dało się ją podmienić w testach)."""
    import yfinance as yf
    return yf.download(part, period=period, interval="5m", prepost=True, group_by="ticker",
                       auto_adjust=False, threads=True, progress=False)


def ext_metrics(df, sess_now, today):
    """Ruch od zamknięcia ostatniej sesji głównej, z podziałem na after-hours / noc / premarket.
    df = świece 5-min (czas ET). Zwraca dict albo None."""
    if sess_now == "regular":                       # w trakcie sesji: pokazujemy to, co było przed dzisiejszym otwarciem
        cut = pd.Timestamp(dt.datetime.combine(today, dt.time(9, 30)), tz="America/New_York")
        df = df[df.index < cut]
    if df.empty:
        return None
    lab = [us_session(ts.to_pydatetime()) for ts in df.index]
    lab = pd.Series(lab, index=df.index)
    reg = df[lab == "regular"]
    if reg.empty:
        return None
    ref_ts = reg.index[-1]
    ref_close = float(reg["Close"].iloc[-1])
    ext = df[df.index > ref_ts]
    if ext.empty or ref_close <= 0:
        return None
    el = lab[ext.index]
    ses = {}
    for k in ("after", "night", "pre"):
        part = ext[el == k]
        if not part.empty:
            ses[k] = {"v": float(part["Volume"].fillna(0).sum()), "p": float(part["Close"].iloc[-1]),
                      "n": int(len(part))}
    last_ts = ext.index[-1]
    return {"pm_price": float(ext["Close"].iloc[-1]), "pm_vol": float(ext["Volume"].fillna(0).sum()),
            "pm_high": float(ext["High"].max()), "pm_low": float(ext["Low"].min()), "bars": int(len(ext)),
            "ref_close": ref_close, "ref_date": ref_ts.date().isoformat(), "ses": ses,
            "reg_high": float(reg[reg.index.date == ref_ts.date()]["High"].max()),
            "last_et": last_ts.strftime("%d.%m %H:%M"), "last_ts": float(last_ts.timestamp()) + 300}


def fetch_premarket(tickers, daily, chunk=80):
    """Ruch poza sesją główną (after-hours, noc, premarket) z 5-minutowych świec Yahoo."""
    out = {}
    now = now_eastern()
    sess_now, today = us_session(now), now.date()
    failed = 0
    for i in range(0, len(tickers), chunk):
        part = tickers[i:i + chunk]
        print(f"  poza sesją: {min(i + chunk, len(tickers))}/{len(tickers)}", end="\r", flush=True)
        try:
            data = yf_download_intraday(part)
        except Exception as e:
            failed += 1
            print(f"\n  ! błąd pobierania paczki (intraday): {e}")
            continue
        if data is None or data.empty:
            continue
        if not isinstance(data.columns, pd.MultiIndex):
            if len(part) != 1:
                continue
            data = pd.concat({part[0]: data}, axis=1)
        top = set(data.columns.get_level_values(0))
        for t in part:
            if t not in top:
                continue
            df = data[t].dropna(subset=["Close"])
            if df.empty:
                continue
            try:
                idx = df.index
                idx = idx.tz_localize("UTC") if idx.tz is None else idx
                df = df.copy()
                df.index = idx.tz_convert("America/New_York")
                m = ext_metrics(df, sess_now, today)
            except Exception:
                continue
            if m:
                out[t] = m
        time.sleep(0.8)
    print()
    SOURCE_STATUS["yfinance_poza_sesja"] = "ok" if out else ("brak" if failed else "ok (brak ruchu poza sesją)")
    if sess_now in ("night", "pre") and out:
        has_night = sum(1 for m in out.values() if "night" in m["ses"])
        SOURCE_STATUS["yahoo_noc"] = (f"ok ({has_night} spółek z handlem nocnym)" if has_night
                                      else "brak danych z sesji nocnej w Yahoo")
    if failed and not out and failed * chunk >= len(tickers):
        sys.exit("Poza sesją: nie udało się pobrać żadnych danych intraday z Yahoo.")
    return out


# Typowy rozkład wolumenu w ciągu sesji USA (krzywa "U"): ułamek dziennego wolumenu po N minutach od 9:30.
VOL_PROFILE = [(0, 0.0), (15, 0.08), (30, 0.13), (60, 0.21), (90, 0.28), (120, 0.34), (150, 0.40), (180, 0.455),
               (210, 0.51), (240, 0.565), (270, 0.62), (300, 0.68), (330, 0.75), (360, 0.84), (390, 1.0)]


def vol_frac(minutes):
    m = max(0.0, min(390.0, minutes))
    for (a, fa), (b, fb) in zip(VOL_PROFILE, VOL_PROFILE[1:]):
        if m <= b:
            return max(0.03, fa + (fb - fa) * (m - a) / (b - a))
    return 1.0


LIVE_EVERY = 60            # s: co ile odświeżać ceny w trakcie sesji
LIVE_FALLBACK = 5 * 60     # s: wolniejsze tempo, gdy Yahoo przestaje odpowiadać
LIVE_FULL_EVERY = 5 * 60   # s: co ile zapisywać też pełne wyniki (swing/latest); częściej tylko małe swing/live
LIVE = {"base": None, "full_ts": 0.0, "ok": True}     # wyniki trzymane w pamięci między odświeżeniami
PREV_CLOSE = {"date": None, "px": {}, "off": {}, "try": 0.0}                 # wczorajsze zamknięcia: potem wystarczy pobierać sam dzisiejszy dzień


# --------------------------------------------------------------------------- #
# Wykresy po dotknięciu spółki: chart = dzienne z roku, chart5 = 5 sesji (5, 30 i 60 min),
# chart1 = ostatnie 2 godziny co minutę, chartl = starsze godziny i 5 lat po tygodniu
# --------------------------------------------------------------------------- #
CHARTL = {}                     # spółka -> dzień pobrania długiego wykresu
INTRA, CHARTED = {}, {}         # świece 5-min z sesji głównej; ostatni zapisany dzień wykresu dziennego


def intra_add(t, reg):
    """Dokłada świeże świece sesji głównej (w ET) i trzyma ostatnie 5 sesji."""
    if reg.empty:
        return
    old = INTRA.get(t)
    if old is not None:
        reg = pd.concat([old[old.index.date < reg.index[0].date()], reg])
    INTRA[t] = reg[reg.index.date >= sorted(set(reg.index.date))[-5:][0]]


def _bars(df, times):
    """Kolumny świec: czas, otwarcie, maksimum, minimum, zamknięcie, wolumen."""
    nd = 4 if float(df["Close"].iloc[-1]) < 1 else 2
    out = {"t": times}
    for k, col in (("o", "Open"), ("h", "High"), ("l", "Low"), ("c", "Close")):
        out[k] = [round(float(x), nd) for x in df[col]]
    out["v"] = [int(x) if x == x else 0 for x in df["Volume"]]
    return out


def chart_daily(df, n=260):
    df = df.dropna(subset=["Open", "High", "Low", "Close"]).tail(n)
    return _bars(df, [int(f"{x:%Y%m%d}") for x in df.index]) if len(df) >= 2 else None


def chart_intraday(df):
    """t = numer pięciominutówki (czas UNIX / 300). m5: ostatnia sesja, m30 i h1: pięć sesji liczone od 9:30, pc: zamknięcie dzień wcześniej."""
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    if df.empty:
        return None
    tm = lambda i: [int(x.timestamp()) // 300 for x in i]
    last = df[df.index.date == df.index[-1].date()]
    out = {"m5": _bars(last, tm(last.index))}
    for k, step in (("m30", 30), ("h1", 60)):
        g = df.groupby([df.index.date, (df.index.hour * 60 + df.index.minute - 570) // step])
        h = g.agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"})
        h.index = [x.index[0] for _, x in g]
        out[k] = _bars(h, tm(h.index))
    old = df[df.index.date < df.index[-1].date()]
    if not old.empty:
        out["pc"] = round(float(old["Close"].iloc[-1]), 4)
    return out


def yf_download_bars(part, period, interval):
    """Świece o dowolnym odstępie, tylko sesja główna (osobna funkcja, żeby dało się ją podmienić w testach)."""
    import yfinance as yf
    return yf.download(part, period=period, interval=interval, prepost=False, group_by="ticker",
                       auto_adjust=interval == "1wk", threads=True, progress=False)


def fetch_bars(tickers, period, interval, chunk=100):
    out = {}
    for i in range(0, len(tickers), chunk):
        part = tickers[i:i + chunk]
        try:
            data = yf_download_bars(part, period, interval)
        except Exception as e:
            print(f"  ! wykres {interval}: {e.__class__.__name__}")
            continue
        if data is None or data.empty:
            continue
        if not isinstance(data.columns, pd.MultiIndex):
            data = pd.concat({part[0]: data}, axis=1)
        for t in set(part) & set(data.columns.get_level_values(0)):
            df = data[t].dropna(subset=["Open", "High", "Low", "Close"])
            if len(df) < 2:
                continue
            if interval != "1wk":
                df = df.set_axis((df.index.tz_localize("UTC") if df.index.tz is None else df.index).tz_convert("America/New_York"))
                df = df.between_time("09:30", "15:59")
            if len(df) >= 2:
                out[t] = df
        time.sleep(0.5)
    return out


def charts_minute_save(tickers):
    """Ostatnie 120 świec 1-minutowych. t = czas UNIX / 60."""
    out = {}
    for t, df in fetch_bars(sorted(tickers), "1d", "1m").items():
        df = df.tail(120)
        out[t] = _bars(df, [int(x.timestamp()) // 60 for x in df.index])
    if out:
        fb_put("swing/chart1", out, critical=False)
    return len(out)


def charts_long_save(tickers, full=False):
    """Raz dziennie na spółkę: 5 lat po tygodniu (w5, t = rrrrmmdd) i godziny z ok. 15 sesji (h1, t = czas UNIX / 300)."""
    day = now_eastern().date().isoformat()
    todo = sorted(t for t in tickers if re.fullmatch(r"[A-Z]{1,5}", t) and (full or CHARTL.get(t) != day))
    if not todo:
        return 0
    out = {}
    for t, df in fetch_bars(todo, "5y", "1wk").items():
        out.setdefault(t, {})["w5"] = _bars(df, [int(f"{x:%Y%m%d}") for x in df.index])
    for t, df in fetch_bars(todo, "1mo", "60m").items():
        df = df[df.index.date >= sorted(set(df.index.date))[-15:][0]]
        out.setdefault(t, {})["h1"] = _bars(df, [int(x.timestamp()) // 300 for x in df.index])
    enough = len(out) >= len(todo) / 2                       # Yahoo nie odpowiedziało: nie kasuj wczorajszych wykresów
    if out and fb_put("swing/chartl", out, critical=False, merge=not (full and enough)):
        CHARTL.update({t: day for t in out})
    return len(out)


RAP_PX = {}                                                 # {ticker: (dni RRRRMMDD, zamknięcia)} z ostatniego pełnego skanu, do reakcji kursu na raport


def charts_daily_save(prices, tickers, full=False):
    """Pełny skan zapisuje komplet od nowa, pozostałe tylko dopisują spółki, których jeszcze nie ma."""
    if full:
        CHARTED.clear()
    new = {}
    for t in tickers:
        df = prices.get(t)
        if df is None or not re.fullmatch(r"[A-Z]{1,5}", t):
            continue
        b = chart_daily(df)
        if b and full:
            RAP_PX[t] = (b["t"], b["c"])
        if b and CHARTED.get(t) != b["t"][-1]:
            new[t] = b
    keys = list(new)
    for i in range(0, len(keys), 300):                     # paczki, bo cały rynek to kilkanaście MB
        part = {t: new[t] for t in keys[i:i + 300]}
        if fb_put("swing/chart", part, critical=False, merge=not full or i > 0):
            CHARTED.update({t: b["t"][-1] for t, b in part.items()})
    return len(new)


def liquid_tickers(prices):
    """Spółki, które mają kartę w Terminalu: średni obrót z 20 sesji co najmniej TERM_DV."""
    out = []
    for t, df in prices.items():
        if re.fullmatch(r"[A-Z]{1,5}", t) and t not in FUNDS and t in EXCH and len(df) >= 2:
            z = df.tail(20)
            if float((z["Close"] * z["Volume"]).mean()) >= TERM_DV:
                out.append(t)
    return out


def charts_intraday_save():
    out = {t: c for t, c in ((t, chart_intraday(df)) for t, df in INTRA.items()) if c}
    for t, c in out.items():                                                   # dzisiejszy wykres: to samo zamknięcie co przy cenie
        if c.get("pc") and PREV_CLOSE["date"] and INTRA[t].index[-1].date() == PREV_CLOSE["date"] and prev_close(t):
            c["pc"] = round(prev_close(t), 4)
    if out:
        fb_put("swing/chart5", out, critical=False)


def official_prev(tickers):
    """Oficjalne zamknięcia poprzedniej sesji, raz dziennie na spółkę. Ostatnia świeca 5-min nie zna aukcji na zamknięcie i myliła się nawet o 2% (MP 24.12)."""
    need = [t for t in tickers if t not in PREV_CLOSE["off"]]
    if not need or time.time() - PREV_CLOSE["try"] < 600:
        return
    PREV_CLOSE["try"] = time.time()
    try:
        for i in range(0, len(need), 200):
            for x in yahoo_quotes(need[i:i + 200]):
                v, ts = x.get("regularMarketPreviousClose"), x.get("regularMarketTime")
                if v and ts and dt.datetime.fromtimestamp(ts, now_eastern().tzinfo).date() == now_eastern().date():          # bez dzisiejszej transakcji to jeszcze zamknięcie sprzed dwóch sesji
                    PREV_CLOSE["off"][x["symbol"]] = float(v)
    except Exception as e:
        print(f"  ! oficjalne zamknięcia: {e.__class__.__name__}: {str(e)[:100]}")


def prev_close(t):
    """Zamknięcie poprzedniej sesji: oficjalne, a gdy go brak albo bardzo się różni (split), z ostatniej świecy."""
    px, off = PREV_CLOSE["px"].get(t), PREV_CLOSE["off"].get(t)
    return off if px and off and abs(off / px - 1) < 0.15 else px


def live_quotes(tickers, chunk=80):
    """Bieżąca sesja główna z 5-min świec Yahoo: cena, zmiana od poprzedniego zamknięcia, wolumen dzisiaj."""
    out = {}
    now = now_eastern()
    today = now.date()
    if PREV_CLOSE["date"] != today:
        PREV_CLOSE.update(date=today, px={}, off={}, **{"try": 0.0})
    official_prev(tickers)
    known = [t for t in tickers if t in PREV_CLOSE["px"]]
    fresh = [t for t in tickers if t not in PREV_CLOSE["px"]]
    parts = [(p[i:i + chunk], period) for p, period in ((known, "1d"), (fresh, "5d")) for i in range(0, len(p), chunk)]
    for part, period in parts:
        try:
            data = yf_download_intraday(part, period)
        except Exception as e:
            print(f"  ! ceny na żywo: {e}")
            continue
        if data is None or data.empty:
            continue
        if not isinstance(data.columns, pd.MultiIndex):
            if len(part) != 1:
                continue
            data = pd.concat({part[0]: data}, axis=1)
        top = set(data.columns.get_level_values(0))
        for t in part:
            if t not in top:
                continue
            try:
                df = data[t].dropna(subset=["Close"])
                if df.empty:
                    continue
                idx = df.index
                idx = idx.tz_localize("UTC") if idx.tz is None else idx
                df = df.copy()
                df.index = idx.tz_convert("America/New_York")
                reg = df.between_time("09:30", "15:59")
                reg = reg[[ts.time() < session_close(ts.date()) for ts in reg.index]]    # dni skrócone
                intra_add(t, reg)
                cur = reg[reg.index.date == today]
                old = reg[reg.index.date < today]
                if not old.empty:
                    PREV_CLOSE["px"][t] = float(old["Close"].iloc[-1])
                prev = prev_close(t)
                if cur.empty or prev is None:
                    continue
                last = cur.index[-1]
                out[t] = {"p": float(cur["Close"].iloc[-1]), "prev": prev,
                          "vol": float(cur["Volume"].fillna(0).sum()), "hi": float(cur["High"].max()),
                          "lo": float(cur["Low"].min()), "open": float(cur["Open"].iloc[0]),
                          "ts": min(float(last.timestamp()) + 300, time.time())}
            except Exception:
                continue
        time.sleep(0.5)
    SOURCE_STATUS["ceny_na_zywo"] = f"ok ({len(out)} spółek)" if out else "brak"
    return out


def apply_live(recs, quotes):
    """Dopisuje do rekordów dane z bieżącej sesji i 'Mój filtr' liczony na żywo."""
    now = now_eastern()
    mins = (now - now.replace(hour=9, minute=30, second=0, microsecond=0)).total_seconds() / 60
    frac = vol_frac(mins * 6.5 / (session_close(now.date()).hour - 9.5))     # sesja skrócona = krzywa ściśnięta
    f = MY_FILTER
    for r in recs:
        q = quotes.get(r["ticker"])
        if not q:
            r.pop("live", None)
            r["mf_live"] = None
            continue
        avg = r.get("avg_vol") or 0
        rvol = q["vol"] / (avg * frac) if avg else None
        r["live"] = {"p": rp(q["p"]), "chg": r2(q["p"] / q["prev"] - 1, 4) if q["prev"] else None,
                     "vol": int(q["vol"]), "rvol": r2(rvol), "hi": rp(q["hi"]), "lo": rp(q["lo"]),
                     "prev": rp(q["prev"]), "ts": q["ts"]}
        if q.get("open"):                              # otwarcie: od niego liczy się wynik Top typów i sprzedaż w symulatorach po luce w dół
            r["live"]["open"] = r2(q["open"], 4)
        r["mf_live"] = 1 if (r.get("exch") in f["exchanges"] and q["p"] > f["min_price"]
                             and avg > f["min_avg_vol"] and (r.get("avg_dollar_vol") or 0) > f["min_avg_dollar"]
                             and (rvol or 0) >= f["min_rel_vol"] and q["vol"] > f["min_last_vol"]) else 0
    return recs


HIST_LIVE_MAX = 200


def history_tickers():
    """Spółki z historii Mojego filtra i otwarte sygnały Żółwi: też dostają cenę na żywo, choć wypadły z listy (najnowsze najpierw)."""
    if LIVE.get("hist") is None:
        rows = fb_get("swing/backtest/track/rows") if FB["url"] else None
        rows = [r for r in (rows.values() if isinstance(rows, dict) else rows or []) if isinstance(r, dict) and r.get("t")]
        day = {r["t"]: max((r.get("mfp") or {}).get("d") or "", (r.get("tt") or {}).get("sig_d") or "")
               for r in rows if r.get("mfp") or (r.get("tt") or {}).get("st") in ("open", "pending")}
        LIVE["hist"] = sorted(day, key=lambda t: day[t], reverse=True)[:HIST_LIVE_MAX]
    return set(LIVE["hist"])


def live_refresh(args):
    """Szybkie odświeżenie (ok. 10 s): tylko ceny i wolumen bieżącej sesji dla spółek z ostatniego skanu.
    Co minutę zapisuje małe swing/live, a co LIVE_FULL_EVERY także pełne swing/latest."""
    base = LIVE["base"] or load_prev_latest()
    if not base or not base.get("results"):
        return False
    recs = base["results"]
    if LIVE["base"] is None:
        for r in recs:
            for k in ("flags", "signals", "headlines"):
                v = r.get(k)
                r[k] = list(v.values()) if isinstance(v, dict) else (v or [])
        LIVE["base"] = base
    log(f"Ceny na żywo dla {len(recs)} spółek...")
    have = {r["ticker"] for r in recs}
    extra = [r for r in BUZZ["rows"] if r["ticker"] not in have]
    seen_t = have | {r["ticker"] for r in extra}
    extra += [{"ticker": t} for t in sorted(live_extra() - seen_t)]           # wysłane sygnały, najnowsze z Pump & dump i trwające typy: ceny co minutę
    only_px = history_tickers() - seen_t - live_extra()      # tylko cena, bez wykresów
    extra += [{"ticker": t} for t in sorted(only_px)]
    seen_t |= only_px
    sect = {"SPY", "QQQ", "IWM", *SECTOR_ETFS}
    quotes = live_quotes(sorted(have | {r["ticker"] for r in extra} | sect))
    if LIVE.get("sec") is None:
        LIVE["sec"] = fb_get("swing/live/sec") or {}
    LIVE["sec"] = {**LIVE["sec"], **{t: {"chg": r2(quotes[t]["p"] / quotes[t]["prev"] - 1, 4), "ts": quotes[t]["ts"]} for t in sect if t in quotes}}
    for t in sect - seen_t:                        # sektory: potrzebna tylko zmiana dnia, bez wykresów
        quotes.pop(t, None)
        INTRA.pop(t, None)
    LIVE["ok"] = sum(t in quotes for t in have) >= len(recs) / 2
    if not quotes:
        print("  brak danych bieżącej sesji – pomijam")
        return True
    before = {r["ticker"]: (r.get("live"), r.get("mf_live")) for r in recs}
    apply_live(recs, quotes)
    for r in recs:                                  # chwilowy brak odpowiedzi: zostaje ostatnia znana cena (z jej godziną)
        if r["ticker"] not in quotes and before[r["ticker"]][0]:
            r["live"], r["mf_live"] = before[r["ticker"]]
    apply_live(extra, quotes)
    for t in only_px:
        INTRA.pop(t, None)
    ts = base["live_ts"] = time.time()
    base["sources"] = dict(base.get("sources") or {}, ceny_na_zywo=SOURCE_STATUS.get("ceny_na_zywo", ""))
    small = {r["ticker"]: dict(r["live"], mf=r.get("mf_live")) for r in recs + extra if r.get("live")}
    if LIVE.get("q") is None:
        LIVE["q"] = fb_get("swing/live/q") or {}
    old = {t: q for t, q in LIVE["q"].items() if t in seen_t | live_extra() and ts - (q.get("ts") or 0) < 4 * 86400}
    small = LIVE["q"] = {**old, **small}              # chwilowy brak odpowiedzi Yahoo nie usuwa spółki z listy cen
    saved = fb_put("swing/live", {"ts": ts, "q": small, "sec": LIVE["sec"]}, critical=False)
    if ts - LIVE["full_ts"] >= LIVE_FULL_EVERY - 10:
        fb_upload(base)
        LIVE["full_ts"] = ts
        try:
            charts_intraday_save()
            charts_minute_save([t for t in quotes if t not in only_px])
        except Exception as e:
            print(f"  ! wykresy 5-min pominięte: {e.__class__.__name__}: {e}")
    elif saved:
        fb_put("swing/meta/live_ts", ts, critical=False)      # znacznik na końcu: strona wie, że są nowe ceny
    if not args.no_alerts:
        run_alerts("live", base)
    print(f"Ceny na żywo zapisane ({len(quotes)} spółek).")
    return True


def fetch_yahoo_screener(kind, count=40):
    """Opcjonalnie: listy 'day_gainers' / 'most_actives' z Yahoo (może być zablokowane – wtedy pomijamy)."""
    d = yahoo_json("/v1/finance/screener/predefined/saved",
                   {"formatted": "false", "lang": "en-US", "region": "US", "scrIds": kind, "count": count}, "yahoo_screener")
    try:
        quotes = d["finance"]["result"][0]["quotes"]
        return {q["symbol"]: sv(q.get("shortName") or q.get("longName")) for q in quotes
                if re.fullmatch(r"[A-Z]{1,5}", q.get("symbol", ""))}
    except Exception:
        return {}


EXT_FIELDS = (("after", "postMarketPrice", "postMarketTime"), ("night", "overnightMarketPrice", "overnightMarketTime"),
              ("pre", "preMarketPrice", "preMarketTime"))
EXT_MOVE, EXT_WIDE, EXT_ROWS = 0.015, 300, 200     # z całego rynku dochodzą spółki z ruchem ≥ 1,5%, najwyżej 300; na stronie 200


def yahoo_quotes(syms):
    """Notowania z Yahoo (v7/quote), 200 spółek na zapytanie. Osobna funkcja, żeby dało się ją podmienić w testach.
    W sesji po odmowie 5 minut ciszy: 30.12 skaner pytał co minutę także w czasie blokady. Ceny co minutę idą inną drogą i nie czekają."""
    ses = us_session() == "regular"
    if ses and time.time() < YSES["rest"]:
        raise YahooRest(f"przerwa po odmowie, jeszcze {YSES['rest'] - time.time():.0f} s")
    r = yahoo_get("https://query2.finance.yahoo.com/v7/finance/quote",
                  params={"symbols": ",".join(syms), "formatted": "false", "overnightPrice": "true"})
    try:
        return r.json()["quoteResponse"]["result"]
    except Exception:
        YSES["fail"] += 1                                    # wieczorny skan z takimi brakami robimy drugi raz
        if ses:
            YSES["rest"] = time.time() + YSES_REST
        raise


def ext_check(base, price):
    """Nasze warunki dla spółki z ruchem poza sesją, według ostatniego skanu: (spełnione, niespełnione, czy warto napisać).
    Trzy pierwsze są konieczne, a z pozostałych czterech muszą się zgadzać co najmniej dwa. Spółka spoza listy skanera nie ma punktów, więc odpada."""
    t, sma = base.get("turtle") or {}, base.get("sma50_dist")
    sma50 = base["price"] / (1 + sma) if sma is not None and base.get("price") else None
    must = [(f"co najmniej {ALERT_OK_SCORE} punktów", (base.get("score") or 0) >= ALERT_OK_SCORE),
            ("bez ryzyka pump & dump", bool(base) and "ryzyko pump" not in (base.get("flags") or [])),
            ("nie jest za późno", bool(base) and base.get("moment") != "late")]
    more = [("Mój filtr", bool(base.get("mf"))), ("silniejsza niż 70% rynku", (base.get("rs_rank") or 0) >= 70),
            ("cena nad średnią z 50 dni", bool(sma50) and price > sma50), ("wybicie szczytu z 20 dni", bool(t.get("hi20")) and price > t["hi20"])]
    return [n for n, ok in must + more if ok], [n for n, ok in must + more if not ok], all(ok for _, ok in must) and sum(ok for _, ok in more) >= 2 and PIN_FLAG not in (base.get("flags") or [])          # w trakcie wykupu: bez wiadomości


CAPS = {}                                          # wartość spółek sprawdzona w tym uruchomieniu


def market_caps(tickers):
    """{ticker: wartość spółki w $ albo None, gdy Yahoo jej nie zna}. Po awarii tickera tu nie ma i następnym razem pytamy znowu."""
    need = [t for t in tickers if t not in CAPS]
    for i in range(0, len(need), 200):
        try:
            got = {x["symbol"]: x.get("marketCap") for x in yahoo_quotes(need[i:i + 200])}
            CAPS.update({t: got.get(t) for t in need[i:i + 200]})
        except Exception as e:
            print(f"  ! wartość spółek: {e.__class__.__name__}: {str(e)[:120]}")
    return {t: CAPS[t] for t in tickers if t in CAPS}


RAWQ = {"ts": 0.0, "q": {}}                         # ostatnie notowania całego rynku


def market_quotes(max_age=240):
    """{ticker: notowanie} wszystkich spółek z giełd USA, bez progów ceny i wielkości (ok. 5 tys., kilka sekund). Po awarii {}."""
    if time.time() - RAWQ["ts"] > max_age:
        if not EXCH:
            load_universe()
        q, bad, t = {}, 0, sorted(set(EXCH) | co_keep())
        for i in range(0, len(t), 200):
            try:
                q.update({x["symbol"]: x for x in yahoo_quotes(t[i:i + 200])})
            except Exception as e:
                bad += 1
                print(f"  ! notowania całego rynku: {e.__class__.__name__}: {str(e)[:120]}")
                if bad >= 3:
                    break
        if q:
            RAWQ.update(ts=time.time(), q=q)
    return RAWQ["q"] if time.time() - RAWQ["ts"] <= max_age + 60 else {}


def ext_quotes(tickers, chunk=200):
    """Cały rynek poza sesją w kilka sekund: {ticker: {p, ts, ref, ref_ts, chg, dollar, name, ses}}. Bez wolumenu (Yahoo go tu nie podaje)."""
    out, bad, raw = {}, 0, {}
    for i in range(0, len(tickers), chunk):
        try:
            res = yahoo_quotes(tickers[i:i + chunk])
            raw.update({x["symbol"]: x for x in res})
        except Exception as e:
            bad += 1
            print(f"  ! notowania całego rynku: {e.__class__.__name__}: {str(e)[:120]}")
            if bad >= 3:
                break
            continue
        for x in res:
            ref, rts = x.get("regularMarketPrice"), x.get("regularMarketTime") or 0
            ses = {k: {"p": float(x[p]), "ts": float(x[t])} for k, p, t in EXT_FIELDS if x.get(p) and (x.get(t) or 0) > rts}
            if ref and ses:
                last = max(ses.values(), key=lambda v: v["ts"])
                out[x["symbol"]] = {"p": last["p"], "ts": last["ts"], "ref": float(ref), "ref_ts": float(rts), "chg": last["p"] / ref - 1, "ses": ses,
                                    "dollar": ref * (x.get("averageDailyVolume3Month") or 0), "name": sv(x.get("longName") or x.get("shortName"))}
    if raw:
        RAWQ.update(ts=time.time(), q=raw)
    SOURCE_STATUS["yahoo_caly_rynek"] = f"ok ({len(out)} spółek z ceną poza sesją)" if out else "brak"
    return out


EXT_ALL_DV = 3e6                                   # przy ilu $ średniego obrotu spółka dostaje cenę poza sesją także spoza naszych list


def ext_all(quotes, listed):
    """Ceny poza sesją dla wszystkich zakładek: {ticker: {p: cena, r: zamknięcie, t: czas, a/n/e: zmiana po sesji, w nocy, przed otwarciem}}.
    Zapisujemy cały płynny rynek i nasze listy, więc z publicznej bazy nie widać, które spółki są obserwowane (★)."""
    if FB["url"]:
        pump_load()
        sys_load()
    mine = set(listed) | live_extra() | {e["t"] for e in signals().values()} | {e["t"] for e in (PUMP["rows"] or {}).values()} | {r["ticker"] for r in BUZZ["rows"]}
    return {t: {"p": r2(q["p"], 4), "r": r2(q["ref"], 4), "t": int(q["ts"]), **{k: r2(q["ses"][s]["p"] / q["ref"] - 1, 4) for k, s in (("a", "after"), ("n", "night"), ("e", "pre")) if s in q["ses"]}}
            for t, q in quotes.items() if re.fullmatch(r"[A-Z]{1,5}", t) and (t in mine or q["dollar"] >= EXT_ALL_DV)}


def nq_pre_vol(d, day):
    """Liczba akcji sprzed otwarcia z odpowiedzi Nasdaq. Bez potwierdzonej dzisiejszej daty zwraca None, bo to może być wczorajszy handel."""
    d = d.get("data") if isinstance(d, dict) else None
    rows = ((d or {}).get("infoTable") or {}).get("rows") or []
    txt = json.dumps(d)
    if not rows or not any(x in txt for x in (f"{day:%b} {day.day}, {day.year}", f"{day:%b} {day:%d}, {day.year}", f"{day:%m/%d/%Y}", day.isoformat())):
        return None
    v = next((re.sub(r"[^\d]", "", str(x)) for k, x in rows[0].items() if "vol" in k.lower()), "")
    return int(v) if v and int(v) > 0 else None


def pre_volume(rows, extra=(), cap=150):
    """Yahoo nie podaje wolumenu przed otwarciem, więc pytamy Nasdaq o spółki z największym ruchem i z naszych publicznych list.
    Wynik trafia tylko na stronę (extq → pv), nie zmienia punktów ani powiadomień."""
    from concurrent.futures import ThreadPoolExecutor
    xq, day = EXTRA.get("extq") or {}, now_eastern().date()
    tick = [t for t in dict.fromkeys([*sorted(extra), *(r["ticker"] for r in sorted(rows, key=lambda r: -abs(r["gap"] or 0)))]) if t in xq][:cap]
    if us_session() != "pre" or not tick:
        return
    end = time.time() + 45

    def one(t):
        if time.time() > end:
            return None
        r = requests.get(f"https://api.nasdaq.com/api/quote/{t}/extended-trading", params={"markettype": "pre", "assetclass": "stocks"},
                         headers={**SEC_UA, "Accept": "application/json"}, timeout=10)
        r.raise_for_status()
        return r.json()

    def safe(t):
        try:
            return nq_pre_vol(one(t), day)
        except Exception:
            return None
    try:
        first = one(tick[0])                                   # najpierw jedno pytanie: gdy strona odmawia, nie pytamy dalej
    except Exception as e:
        SOURCE_STATUS["nasdaq_wolumen_przed_otwarciem"] = f"brak ({e.__class__.__name__})"
        return
    d = first.get("data") if isinstance(first, dict) else None
    print(f"      Nasdaq, układ odpowiedzi: {json.dumps(d)[:600]}")
    got = {tick[0]: nq_pre_vol(first, day)}
    with ThreadPoolExecutor(4) as ex:
        got.update(zip(tick[1:], ex.map(safe, tick[1:])))
    for t, v in got.items():
        if v:
            xq[t]["pv"] = v
    n = sum(bool(v) for v in got.values())
    SOURCE_STATUS["nasdaq_wolumen_przed_otwarciem"] = f"ok ({n} z {len(tick)} spółek)" if n else "brak danych"


def ext_breakout(df, p):
    """Wybicie poza sesją: czy cena jest już powyżej najwyższego szczytu z ostatnich 20 albo 55 sesji (razem z ostatnią,
    więc na zamknięciu jeszcze tam nie była). brk = 55, 20 albo 0. Gdy brakuje szczytu z ostatniej sesji, nic nie twierdzimy."""
    ref, H = p.get("ref_date"), df["High"].astype(float).dropna()
    days = [d.date().isoformat() for d in H.index]
    H = [float(v) for d, v in zip(days, H) if ref and d <= ref]
    if H and max(d for d in days if d <= ref) < ref:          # dzienne świece bez ostatniej sesji: jej szczyt bierzemy ze świec 5-min
        H = H + [p["reg_high"]] if p.get("reg_high") else []
    if len(H) < 20:
        return {}
    hi20, hi55, price = max(H[-20:]), max(H[-55:]) if len(H) >= 55 else None, p["pm_price"]
    return {"hi20": rp(hi20), "hi55": rp(hi55) if hi55 else None,
            "brk": 55 if hi55 and price > hi55 else 20 if price > hi20 else 0}


def ext_merge(m, q):
    """Uzupełnia ruch ze świec (m, może być None) o świeższe notowanie; zamknięcie z notowania jest oficjalne (po aukcji)."""
    et = lambda ts: pd.Timestamp(ts, unit="s", tz="UTC").tz_convert("America/New_York")
    day = et(q["ref_ts"]).date().isoformat()
    if m is None:
        m = {"pm_vol": 0.0, "bars": 0, "ses": {}, "pm_high": q["p"], "pm_low": q["p"], "pm_price": q["p"], "last_ts": 0.0, "ref_date": day}
    elif m.get("ref_date") != day:
        return m
    m["ref_close"] = q["ref"]
    for k, v in q["ses"].items():
        m["ses"].setdefault(k, {"v": 0.0, "n": 0})["p"] = v["p"]
    if q["ts"] >= m["last_ts"] - 300:
        m.update(pm_price=q["p"], last_ts=q["ts"], last_et=et(q["ts"]).strftime("%d.%m %H:%M"),
                 pm_high=max(m["pm_high"], q["p"]), pm_low=min(m["pm_low"], q["p"]))
    return m


def run_premarket(args, out_dir, today):
    t0 = time.time()
    log("[1/4] Poza sesją: buduję listę spółek do sprawdzenia...")
    prev = load_prev_latest()
    prev_res = {r["ticker"]: r for r in (prev or {}).get("results", []) if r.get("ticker")}
    user = USER_STATE
    watch = set(user.get("watch", [])) | {x["t"] for x in user.get("open_trades", [])}
    names = {t: sv(r.get("name")) for t, r in prev_res.items()}
    ape = EXTRA["ape"] = fetch_apewisdom(pages=6) if not args.no_social else {}
    st_tr = fetch_stocktwits_trending() if not args.no_social else {}
    yh_tr = fetch_yahoo_trending() if not args.no_social else {}
    for t in sorted(ape, key=lambda x: -ape[x].get("mentions", 0))[:100]:
        names.setdefault(t, ape[t].get("name", ""))
    for t in list(st_tr) + list(yh_tr):
        names.setdefault(t, "")
    scr = {}
    for kind in ("day_gainers", "most_actives"):
        for t, nm in fetch_yahoo_screener(kind).items():
            scr[t] = nm
            names.setdefault(t, nm)
    if scr:
        SOURCE_STATUS["yahoo_screener"] = "ok"
    for t in watch:
        names.setdefault(t, "")
    names = drop_funds(names, watch)
    quotes, wide, checked, moved = {}, set(), 0, None
    PUMP["ext"] = {}
    if not args.tickers and us_session() != "regular":           # cały rynek: kto naprawdę się rusza
        quotes = ext_quotes(sorted(set(EXCH) | set(names)))
        liquid = {t: q for t, q in quotes.items() if q["ref"] >= args.min_price and q["dollar"] >= args.min_dollar_vol}
        checked, moved = len(liquid), sum(abs(q["chg"]) >= EXT_MOVE for q in liquid.values())
        try:
            EXTRA["extq"] = ext_all(quotes, prev_res)
        except Exception as e:
            print(f"  ! ceny poza sesją dla zakładek pominięte: {e.__class__.__name__}: {e}")
        for t in sorted((t for t in liquid if abs(liquid[t]["chg"]) >= EXT_MOVE and t not in names), key=lambda t: -abs(liquid[t]["chg"]))[:EXT_WIDE]:
            wide.add(t)
            names[t] = liquid[t]["name"]
        for t in pump_ext(quotes):                                # ryzykowne spółki z dużym ruchem: sprawdzamy wolumen dla zakładki Pump & dump
            names.setdefault(t, quotes[t]["name"])
        print(f"      cały rynek: {checked} spółek z ceną poza sesją, dochodzi {len(wide)} z ruchem ≥ {EXT_MOVE * 100:.1f}%")
    tick = sorted(t for t in names if re.fullmatch(r"[A-Z]{1,5}", t))
    if args.tickers:
        tick = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
        names.update({t: names.get(t, "") for t in tick})
    print(f"      {len(tick)} tickerów do sprawdzenia (poprzedni wynik, trendy social, ★ i pozycje)")
    if not tick:
        sys.exit("Poza sesją: brak tickerów do sprawdzenia – najpierw uruchom pełny skan.")

    log("[2/4] Pobieram zamknięcia i średnie wolumeny (dzienne)...")
    daily = download_prices(tick, period="3mo", drop_today=True, track=False)
    log(f"[3/4] Pobieram świece 5-minutowe (teraz: {SESSION_PL.get(us_session(), '')})...")
    pm = fetch_premarket(sorted(daily), daily)
    for t in quotes:
        if t in daily:
            pm[t] = ext_merge(pm.get(t), quotes[t])
    nights = sum("night" in q["ses"] for q in quotes.values())
    if nights:
        SOURCE_STATUS["yahoo_noc"] = f"ok ({nights} spółek z handlem nocnym)"

    log("[4/4] Liczę zmianę od zamknięcia i wolumen poza sesją...")
    sess_now = us_session()
    rows = []
    for t, p in pm.items():
        df = daily[t].dropna(subset=["Close", "Volume"])
        if len(df) < 21:
            continue
        prev_close = p.get("ref_close") or float(df["Close"].iloc[-1])
        avg_vol = float(df["Volume"].astype(float).tail(20).mean())
        if prev_close > 0 and avg_vol > 0 and p["pm_price"] / prev_close - 1 >= PUMP_MOVE and p["pm_vol"] * p["pm_price"] >= PUMP_EXT_DOLLAR:
            PUMP["ext"][t] = {"chg": p["pm_price"] / prev_close - 1, "rv": p["pm_vol"] / avg_vol, "p": p["pm_price"]}
        if prev_close <= 0 or avg_vol <= 0 or prev_close < args.min_price:
            continue
        if float(df["Close"].tail(20).mean()) * avg_vol < args.min_dollar_vol and t not in watch:
            continue                                   # za mała płynność – szum
        gap = p["pm_price"] / prev_close - 1
        ratio = p["pm_vol"] / avg_vol
        dollar = p["pm_vol"] * p["pm_price"]
        base = prev_res.get(t) or {}
        s_gap = scale(abs(gap), 0.01, 0.12)
        s_vol = scale(ratio, 0.01, 0.25) * min(1.0, abs(gap) / 0.02)      # sam wolumen bez ruchu (np. aukcja na zamknięciu) to nie jest ruch
        s_base = (base.get("score") or 0) / 100.0
        pm_score = 100 * (0.45 * s_gap + 0.35 * s_vol + 0.20 * s_base)
        flags, sig = [], []
        if 0 < dollar < 1e5:                           # 0 = Yahoo nie podało wolumenu, a nie brak handlu
            flags.append("mały obrót")
        if abs(gap) >= 0.10:
            flags.append("duży gap")
        if t not in prev_res:
            flags.append("poza listą skanera")
        if t in watch:
            flags.append("★ / pozycja")
        ses = {}
        for k, v in (p.get("ses") or {}).items():
            ses[k] = {"chg": r2(v["p"] / prev_close - 1, 4), "vr": r2(v["v"] / avg_vol, 4), "p": rp(v["p"])}
        if abs(gap) >= 0.02:
            sig.append(f"Zmiana {gap * 100:+.1f}% od zamknięcia sesji {p.get('ref_date', '')} ({prev_close:.2f} → {p['pm_price']:.2f})")
        steps = [f"{lbl} {ses[k]['chg'] * 100:+.1f}%" for k, lbl in (("after", "po sesji"), ("night", "noc"), ("pre", "premarket")) if k in ses]
        if len(steps) > 1:
            sig.append("Przebieg (od zamknięcia): " + " → ".join(steps))
        if ratio >= 0.05:
            sig.append(f"Wolumen poza sesją = {ratio * 100:.0f}% normalnej całej sesji")
        if "night" in ses and ses["night"]["vr"] and ses["night"]["vr"] >= 0.02 and abs(ses["night"]["chg"] or 0) >= 0.03:
            sig.append("Ruch zaczął się już w sesji nocnej")
        if sess_now != "regular" and now_eastern().timestamp() - p.get("last_ts", now_eastern().timestamp()) > 3 * 3600:
            flags.append("stara cena")
        for f in base.get("flags", []):
            if f in ("ryzyko pump", "rozciągnięta", "niska płynność"):
                flags.append(f)
        rows.append({"ticker": t, "name": names.get(t, ""), "prev_close": rp(prev_close),
                     "pm_price": rp(p["pm_price"]), "gap": r2(gap, 4), "pm_vol": int(p["pm_vol"]),
                     "pm_vol_ratio": r2(ratio, 4) if dollar else None, "pm_dollar": int(dollar) if dollar else None, "wide": 1 if t in wide else 0,
                     "pm_high": rp(p["pm_high"]), "pm_low": rp(p["pm_low"]), "bars": p["bars"],
                     "base_score": base.get("score"), "pm_score": r2(pm_score, 1),
                     "ref_date": p.get("ref_date"), "ses": ses, "last_et": p.get("last_et"), "last_ts": p.get("last_ts"),
                     "vol_ratio_3d": base.get("vol_ratio_3d"), "ret_5d": base.get("ret_5d"),
                     "flags": flags, "signals": sig, "headlines": [], "watch": t in watch, "cond": dict(zip(("ok", "no", "send"), ext_check(base, p["pm_price"]))),
                     **ext_breakout(df, p)})
    rows.sort(key=lambda r: -(r["pm_score"] or 0))
    rows, more = rows[:EXT_ROWS], [r for r in rows[EXT_ROWS:] if r.get("brk") and r["gap"] >= EXT_MOVE]     # wybicia spoza czołówki tylko na stronę
    if not args.no_social:
        try:
            pre_volume(rows, {e["t"] for e in signals().values()})
        except Exception as e:
            print(f"  ! wolumen przed otwarciem pominięty: {e.__class__.__name__}: {e}")
    if not args.no_social:                                # nagłówki wyjaśniające ruch – tylko dla czołówki
        for r in rows[:15]:
            try:
                nw = yahoo_news(r["ticker"]) or {}
                r["headlines"] = nw.get("headlines", [])[:3]
            except Exception:
                pass
            time.sleep(0.2)
    et = now_eastern()
    sess = us_session(et)
    payload = {"version": VERSION, "kind": "ext", "session": sess, "session_pl": SESSION_PL.get(sess, sess),
               "date": et.date().isoformat(),
               "et_time": et.strftime("%H:%M"), "generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
               "generated_ts": time.time(), "live_ts": LAST_PAYLOAD.get("live_ts"), "universe": max(len(tick), checked), "with_premarket": len(pm) if moved is None else moved, "move_min": None if moved is None else EXT_MOVE,
               "count": len(rows), "sources": SOURCE_STATUS, "results": rows, "more": more}
    return payload, time.time() - t0


# --------------------------------------------------------------------------- #
# Backtest sygnałów: (A) historyczny test techniczny, (B) śledzenie wyników skanera na żywo
# --------------------------------------------------------------------------- #
BT_HORIZONS = (1, 3, 5, 10)


def _stats(vals):
    a = np.array([v for v in vals if v is not None and not (isinstance(v, float) and math.isnan(v))], dtype=float)
    if len(a) == 0:
        return {"n": 0}
    return {"n": int(len(a)), "avg": round(float(a.mean()), 4), "med": round(float(np.median(a)), 4),
            "win": round(float((a > 0).mean()), 3)}


def fwd_returns(df, d_iso, horizons=BT_HORIZONS):
    """Zwroty od zamknięcia świecy z dnia d_iso po h sesjach (tylko te, które już minęły)."""
    c = df["Close"].dropna()
    dates = [x.date().isoformat() for x in c.index]
    if d_iso not in dates:
        return {}
    i = dates.index(d_iso)
    base = float(c.iloc[i])
    if base <= 0:
        return {}
    return {h: float(c.iloc[i + h] / base - 1) for h in horizons if i + h < len(c)}


def hist_backtest(prices, tickers, max_tickers=300, step=4, seed=1, budget_s=240, min_price=2.0, min_dollar_vol=3e6):
    """Test historyczny CZĘŚCI TECHNICZNEJ scoringu (wolumen + trend) na ostatnim roku notowań:
    dla wielu spółek i dni liczy „tech score" tak jak skaner i sprawdza, co było po 3/5/10 sesjach."""
    rnd = random.Random(seed)
    pool = [t for t in tickers if t in prices and len(prices[t].dropna(subset=["Close"])) >= 140]
    if len(pool) > max_tickers:
        pool = rnd.sample(pool, max_tickers)
    H = (3, 5, 10)
    t0 = time.time()
    S = []        # próbki: dict
    used = 0
    for t in pool:
        if time.time() - t0 > budget_s:
            break
        df = prices[t].dropna(subset=["Close", "Volume"])
        n = len(df)
        close = df["Close"].astype(float).to_numpy()
        used += 1
        for i in range(70, n - max(H), step):
            try:
                m = tech_metrics(df.iloc[:i + 1], light=True)
            except Exception:
                continue
            if not m or m["price"] < min_price or m["avg_dollar_vol"] < min_dollar_vol:
                continue
            tech = 100 * (0.30 * vol_score(m) + 0.25 * trend_score(m)) / 0.55
            S.append({"tech": tech, "vr3": m["vol_ratio_3d"], "dvu": m["days_vol_up"], "st": m["vol_streak"],
                      "r5": m["ret_5d"], "rsi": m["rsi"], "s50": m["sma50_dist"], "dh": m["dist_high20"],
                      "b20": 1 if m["brk20"] else 0, "b55": 1 if m["brk55"] else 0,
                      **{f"f{h}": float(close[i + h] / close[i] - 1) for h in H}})
    if len(S) < 200:
        return None
    df = pd.DataFrame(S)

    def row(mask):
        sub = df[mask]
        d = {"n": int(len(sub))}
        for h in H:
            st = _stats(sub[f"f{h}"].tolist())
            d[f"h{h}"] = {k: st.get(k) for k in ("avg", "med", "win")}
        return d
    allm = pd.Series(True, index=df.index)
    base = row(allm)
    buckets = []
    for lab, lo, hi in (("< 40", -1, 40), ("40–55", 40, 55), ("55–70", 55, 70), ("≥ 70", 70, 101)):
        buckets.append(dict(label=lab, **row((df["tech"] >= lo) & (df["tech"] < hi))))
    conds = []
    for lab, mask in (("Wolumen 3 dni ≥ 2× normy", df["vr3"] >= 2),
                      ("Wolumen rośnie ≥ 3 dni z rzędu", df["st"] >= 3),
                      ("≥ 4 z 5 dni z podwyższonym wolumenem", df["dvu"] >= 4),
                      ("Blisko 20-dniowego szczytu (< 3%)", df["dh"] > -0.03),
                      ("Wybicie ponad 20-dniowe maksimum (styl Żółwi)", df["b20"] == 1),
                      ("Wybicie ponad 55-dniowe maksimum (styl Żółwi)", df["b55"] == 1),
                      ("Wybicie 20d i wolumen ≥ 2×", (df["b20"] == 1) & (df["vr3"] >= 2)),
                      ("Cena powyżej SMA50", df["s50"] > 0),
                      ("Cena poniżej SMA50", df["s50"] < 0),
                      ("Rozciągnięta: +25% w 5 dni", df["r5"] > 0.25),
                      ("RSI > 75", df["rsi"] > 75),
                      ("Wolumen ≥ 2× i cena powyżej SMA50", (df["vr3"] >= 2) & (df["s50"] > 0))):
        conds.append(dict(label=lab, **row(mask)))
    return {"samples": int(len(df)), "tickers": used, "horizons": list(H), "baseline": base,
            "buckets": buckets, "conditions": conds, "step_days": step,
            "generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M")}


def make_snapshot(recs, limit=40):
    """Co zapamiętujemy po każdym pełnym skanie, żeby później sprawdzić, co się stało ze spółkami."""
    ordered = sorted(recs, key=lambda r: -r["score"])
    pick = ordered[:limit] + [r for r in ordered[limit:] if r["pillars"] >= 3][:20]
    return {r["ticker"]: {"s": r["score"], "p": r["price"], "pl": r["pillars"],
                          "pump": 1 if ("ryzyko pump" in r["flags"] or "rozciągnięta" in r["flags"]) else 0}
            for r in pick}


def evaluate_live(snaps, prices, spy_df=None):
    """snaps: {data: {ticker: {s,p,pl,pump}}}. Liczy, co dalej działo się ze spółkami z wysokim wynikiem."""
    rows = []
    for d, items in sorted((snaps or {}).items()):
        if not isinstance(items, dict):
            continue
        spy = fwd_returns(spy_df, d) if spy_df is not None else {}
        for t, it in items.items():
            if t not in prices or not isinstance(it, dict):
                continue
            fr = fwd_returns(prices[t], d)
            if not fr:
                continue
            rows.append({"d": d, "t": t, "s": it.get("s"), "pl": it.get("pl"), "pump": it.get("pump", 0),
                         **{f"r{h}": fr.get(h) for h in BT_HORIZONS},
                         **{f"x{h}": (fr[h] - spy[h]) if (h in fr and h in spy) else None for h in BT_HORIZONS}})
    if not rows:
        return {"snapshots": len(snaps or {}), "rows": [], "stats": {}, "first": min(snaps) if snaps else None}

    def group(sel):
        out = {}
        sub = [r for r in rows if sel(r)]
        for h in BT_HORIZONS:
            st = _stats([r[f"r{h}"] for r in sub])
            xs = _stats([r[f"x{h}"] for r in sub])
            if st.get("n"):
                out[f"h{h}"] = {"n": st["n"], "avg": st["avg"], "win": st["win"],
                                "exc": xs.get("avg") if xs.get("n") else None}
        return out
    stats = {"all": group(lambda r: True),
             "s70": group(lambda r: (r["s"] or 0) >= 70),
             "s55": group(lambda r: 55 <= (r["s"] or 0) < 70),
             "s_low": group(lambda r: (r["s"] or 0) < 55),
             "p3": group(lambda r: (r["pl"] or 0) >= 3),
             "nopump": group(lambda r: not r["pump"])}
    last = sorted(rows, key=lambda r: (r["d"], r["s"] or 0), reverse=True)[:40]
    return {"snapshots": len(snaps), "first": min(snaps), "n": len(rows), "stats": stats, "rows": last,
            "generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M")}


# --------------------------------------------------------------------------- #
# Śledzenie wszystkich spółek, które kiedykolwiek trafiły na listę
# --------------------------------------------------------------------------- #
TRACK_DAYS = 183                   # jak długo śledzić spółkę od ostatniego pojawienia się na liście
TRACK_H = (1, 3, 5, 10, 20)
TRACK_GROUPS = [("all", "Wszystkie śledzone"), ("top", "Wysoki score (top listy)"), ("mf", "Mój filtr"),
                ("s2", "Żółw: wybicie 55 dni"), ("s1", "Żółw: wybicie 20 dni"), ("near", "Żółw: blisko wybicia"),
                ("best", "Najlepszy czas (60+ pkt i zasady Żółwi)"), ("ok", "Dobry czas"), ("dip", "Korekta silnej spółki"),
                ("far", "Za późno: uciekła od wybicia"), ("late", "Za późno: po dużym skoku"),
                ("social", "Silne social"), ("watch", "★ obserwowane")]


def record_tags(r, top_set):
    tags = []
    if r["ticker"] in top_set:
        tags.append("top")
    if r.get("mf"):
        tags.append("mf")
    st = (r.get("turtle") or {}).get("st")
    if st in ("s1", "s2", "near"):
        tags.append(st)
    if (r.get("scores") or {}).get("social") is not None and (r["scores"]["social"] or 0) >= 0.5:
        tags.append("social")
    if r.get("moment") in ("dip", "ok", "far", "late"):
        tags.append(r["moment"])
        if is_best(r, r["moment"], r.get("moment_why")):
            tags.append("best")
    if r.get("watch"):
        tags.append("watch")
    return tags


def turtle_plan_from(r, d):
    t = r.get("turtle") or {}
    st = t.get("st")
    if st not in ("s1", "s2", "near") or not t.get("n"):
        return None
    sys_ = "S2" if st == "s2" else "S1"
    broke = st in ("s1", "s2")
    # wybicie: poziom to maksimum SPRZED dnia sygnału (hi20/hi55 zawiera już szczyt tego dnia); cenę otwarcia uwzględnia _sim_turtle
    lvl = t[("prior55" if broke else "hi55") if sys_ == "S2" else ("prior20" if broke else "hi20")]
    entry = lvl if broke else lvl + 0.01
    return {"d": d, "sys": sys_, "lvl": r2(lvl), "n": r2(t["n"], 4), "entry": r2(entry), "broke": 1 if broke else 0}


def tracker_update(tr, recs, d, top_set):
    for r in recs:
        t = r["ticker"]
        tags = record_tags(r, top_set)
        e = tr.get(t)
        if not e:
            tr[t] = e = {"d": d, "p": r["price"], "s": r["score"], "g0": tags, "g": tags, "n": 0, "last": d, "gd": {}}
        e["n"] = int(e.get("n", 0)) + (1 if e.get("last") != d or e["n"] == 0 else 0)
        e["last"] = d
        e["g"] = sorted(set(e.get("g") or []) | set(tags))
        gd = e.setdefault("gd", {})
        for g in tags:                 # dzień, w którym spółka pierwszy raz trafiła do danej grupy
            gd.setdefault(g, d)
        if not e.get("tp"):
            tp = turtle_plan_from(r, d)
            if tp:
                e["tp"] = tp
    cut = (dt.date.fromisoformat(d) - dt.timedelta(days=TRACK_DAYS)).isoformat()
    for t in [t for t, e in tr.items() if (e.get("last") or "") < cut]:
        tr.pop(t, None)
    return tr


def seed_tracker_from_snaps(tr, snaps):
    """Pierwsze uruchomienie v11: wcześniejsze 'zdjęcia' skanów (od v6) trafiają do śledzenia."""
    for d in sorted(snaps or {}):
        items = snaps[d]
        if not isinstance(items, dict):
            continue
        for t, it in items.items():
            if not isinstance(it, dict):
                continue
            e = tr.get(t)
            if not e:
                tr[t] = {"d": d, "p": it.get("p"), "s": it.get("s"), "g0": ["top"], "g": ["top"], "n": 1, "last": d, "gd": {"top": d}}
            elif d > (e.get("last") or ""):
                e["last"], e["n"] = d, int(e.get("n", 1)) + 1
    return tr


def _sim_turtle(df, tp):
    """Symulacja transakcji Żółwia od dnia sygnału: czy wejście się wypełniło, stop 2N, wyjście na minimum 10/20 dni.
    Zwraca też daty, ceny i zmianę w %, żeby na stronie było widać przebieg krok po kroku."""
    dates = [x.date().isoformat() for x in df.index]
    if tp["d"] not in dates:
        return None
    i = dates.index(tp["d"])
    H, L, C, O = (df[k].astype(float).values for k in ("High", "Low", "Close", "Open"))
    N, entry, look = float(tp["n"]), float(tp["entry"]), (20 if tp["sys"] == "S2" else 10)
    last, w = float(C[-1]), 55 if tp["sys"] == "S2" else 20
    if tp.get("broke") and i >= w:                  # zlecenie czeka na poziomie wybicia; luka w górę = kupno po cenie otwarcia
        entry = max(float(H[i - w:i].max()), float(O[i]))
    base = {"sig_d": tp["d"], "entry_lvl": r2(entry), "now": r2(last), "stop0": None}
    if tp.get("broke"):
        fill, jf = entry, i
    else:
        fill = None
        for j in range(i + 1, min(i + 11, len(H))):
            if H[j] >= entry:
                fill, jf = max(entry, O[j]), j
                break
        if fill is None:
            near = (entry - last) / N if N else None
            return dict(base, st="pending" if len(H) - 1 - i < 10 else "nofill",
                        to_entry=r2((entry / last - 1), 4) if last else None, to_entry_n=r2(near, 2))
    stop = fill - 2 * N
    base.update(fill=r2(fill), fill_d=dates[jf], stop0=r2(stop))
    hi = fill
    for k in range(jf + 1, len(H)):
        if L[k] <= stop:
            ex = min(stop, O[k])                    # luka w dół poniżej stopu: realne wyjście po cenie otwarcia
            return dict(base, st="stop", exit=r2(ex), exit_d=dates[k], R=r2((ex - fill) / (2 * N)), pct=r2(ex / fill - 1, 4),
                        days=k - jf, mfe=r2(hi / fill - 1, 4))
        lvl = float(L[max(0, k - look):k].min())
        if L[k] < lvl:
            ex = min(lvl, O[k]) if O[k] < lvl else lvl
            return dict(base, st="exit", exit=r2(ex), exit_d=dates[k], R=r2((ex - fill) / (2 * N)),
                        pct=r2(ex / fill - 1, 4), days=k - jf, mfe=r2(max(hi, H[k]) / fill - 1, 4))
        hi = max(hi, H[k])
    exit_now = float(L[max(0, len(L) - look):].min())
    return dict(base, st="open", R=r2((last - fill) / (2 * N)), pct=r2(last / fill - 1, 4), days=len(H) - 1 - jf,
                mfe=r2(hi / fill - 1, 4), exit_lvl=r2(exit_now))


def _perf_full(df, d):
    """Od dnia d: cena wtedy, teraz, zmiana, największy wzrost i spadek po drodze, liczba sesji."""
    dates = [x.date().isoformat() for x in df.index]
    later = [k for k, x in enumerate(dates) if x >= d]
    if not later:
        return None
    i0 = later[0]
    c, h, lo = (df[k].astype(float).values for k in ("Close", "High", "Low"))
    p0 = float(c[i0])
    if p0 <= 0:
        return None
    days = len(c) - 1 - i0
    return {"d": dates[i0], "p0": r2(p0), "ret": r2(c[-1] / p0 - 1, 4), "days": days,
            "mfe": r2(h[i0 + 1:].max() / p0 - 1, 4) if days > 0 else None,
            "mae": r2(lo[i0 + 1:].min() / p0 - 1, 4) if days > 0 else None}


def _perf(df, d, spy_c, spy_dates):
    """Wynik od zamknięcia z dnia d (albo pierwszej sesji po nim): od tamtej pory i po 5/10/20 sesjach, też względem SPY."""
    dates = [x.date().isoformat() for x in df.index]
    later = [k for k, x in enumerate(dates) if x >= d]
    if not later:
        return None
    i0 = later[0]
    c = df["Close"].astype(float).values
    p0 = float(c[i0])
    if p0 <= 0 or len(c) - 1 - i0 < 1:
        return None
    out = {"ret": float(c[-1] / p0 - 1)}
    j = spy_dates.index(dates[i0]) if spy_c is not None and dates[i0] in spy_dates else None
    if j is not None:
        out["xret"] = out["ret"] - (float(spy_c.iloc[-1]) / float(spy_c.iloc[j]) - 1)
    for hz in (5, 10, 20):
        if i0 + hz < len(c):
            out[f"r{hz}"] = float(c[i0 + hz] / p0 - 1)
            if j is not None and j + hz < len(spy_c):
                out[f"x{hz}"] = out[f"r{hz}"] - (float(spy_c.iloc[j + hz]) / float(spy_c.iloc[j]) - 1)
    return out


# --------------------------------------------------------------------------- #
# Zakładka „Głośno”: małe spółki, o których nagle więcej piszą na Reddicie i w newsach
# --------------------------------------------------------------------------- #
BUZZ = {"rows": [], "ts": 0.0}  # ostatnia lista (dla cen na żywo co minutę) i czas jej zrobienia
BUZZ_MAX, BUZZ_NEWS, BUZZ_DAYS, BUZZ_EVERY, BUZZ_UP = 130, 60, 14, 10 * 60, 5
WORDS = set("A AA AI ALL AN AND ANY ARE AS AT BE BIG BY CAN CAR CASH CEO DD DO EU EV FOR FUN GO GOOD HAS HE HOLD HOPE IT KEY LIFE "
            "LOVE LOW MAN ME MOM MOVE NEXT NICE NOW OI ON ONE OPEN OR OUT PAY PLAY PR REAL RUN SAFE SEE SHE SO TELL THE TRUE TWO UP USA "
            "VERY WAY WELL YOU PUMP CC CD "
            "WTI OIL GAS GOLD DTE ATM ITM OTM IV RSI EPS IPO FDA SEC CPI GDP IRS CIA API ASIC TP SL PT PM AH EOD".split())
#                                                          tickery, które są zwykłymi słowami albo skrótami (WTI = ropa): licznik wpisów bywa zawyżony


def buzz_pick(n, sub=()):
    """Które spółki pokazać: od 2 wpisów, a z jednym tylko gdy ma co najmniej BUZZ_UP plusów. Zwykłe słowa (NOW, IT) od 3 wpisów.
    Etykiety i Telegram i tak wymagają 5 wpisów. sub = spółki z r/pennystocks i r/Shortsqueeze."""
    ok = lambda t, v: v["mentions"] >= 3 or (v["mentions"] == 2 and (t in sub or t not in WORDS)) or (v["mentions"] == 1 and v["upvotes"] >= BUZZ_UP and t not in WORDS)
    return sorted((t for t, v in n.items() if ok(t, v)), key=lambda t: (-n[t]["mentions"], -n[t]["upvotes"]))[:BUZZ_MAX]


def buzz_growth(m, prev):
    """Wzrost liczby wpisów doba do doby; +3 tłumi szum przy pojedynczych wpisach."""
    return (m + 3) / ((prev or 0) + 3)


# Proste słowa kluczowe w nagłówkach newsów (po angielsku): etykieta, czy ostrzeżenie, wzorzec. To dopasowanie słów, nie rozumienie tekstu.
NEWS_TAGS = [
    ("emisja akcji", 1, r"(public|direct|registered|stock|share|private|secondary)\s+(offering|placement)|at-the-market|\bATM (program|offering)|dilut|prices .*offering|million share (plan|sale)"),
    ("reverse split", 1, r"reverse (stock )?split"),
    ("bankructwo", 1, r"bankrupt|chapter 11|going concern|insolven|default(s|ed)? on"),
    ("groźba wycofania z giełdy", 1, r"delist|nasdaq (notice|notification|deficiency)|non-?compliance|minimum bid"),
    ("pozew / śledztwo", 1, r"lawsuit|class action|investigat|fraud|subpoena|\bprobe\b|SEC charges|short[- ]seller|short report"),
    ("zwolnienia", 1, r"layoffs?|job cuts|slash(es|ed)? .*jobs|jobs are slashed"),
    ("FDA / badania leku", 0, r"\bFDA\b|phase (1|2|3|i{1,3})\b|clinical trial|topline|clearance|breakthrough (therapy|designation)|regulatory filing"),
    ("przejęcie / fuzja", 0, r"acqui(re|res|red|sition)|merger|buyout|takeover|go(ing)? private|tender offer|to be bought"),
    ("kontrakt / umowa", 0, r"contract|agreement|partner(s|ed|ship)?\b|\bdeal\b|\blease\b|purchase order|awarded|collaborat"),
    ("wyniki / prognoza", 0, r"(beats?|tops?|miss(es)?|raises?|cuts?|lowers?) .*(estimates|guidance|forecast|expectations)|record (revenue|sales)|quarter(ly)? results|\bQ[1-4]\b .*(results|earnings|revenue)"),
]
NEWS_TAGS = [(n, w, re.compile(p, re.I)) for n, w, p in NEWS_TAGS]
GENERIC = {"the", "new", "american", "first", "united", "global", "national", "general", "advanced", "digital", "us", "u.s."}
# nazwy firm, które są zwykłymi słowami z gazety: samo słowo w tytule to za mało
COMMON = set("bill box block gap target match unity root snap square ally progressive principal chart post ball best dollar energy critical rare trade travel discover "
             "service super power applied old southern western eastern northern public universal international world real general live planet clear bright open "
             "key gold silver capital credit industrial health medical home life street state star sun summit premier standard core data digital smart micro texas california "
             "southwest alliance enterprise community royal precision strategic diversified select quantum nuclear solar oil gas water steel".split())
NICK = {"SPCX": "SpaceX", "GOOG": "Google", "GOOGL": "Google", "META": "Facebook"}          # firma znana pod inną nazwą niż w rejestrze
CO_SUFFIX = re.compile(r"Inc|Incorporated|Corp|Corporation|Holdings?|Co|Company|Group|Ltd|Limited|PLC|plc")


def about_company(title, sym, name):
    """Czy nagłówek jest o tej spółce, a nie tylko podpięty pod jej ticker (Yahoo często tak robi)."""
    if re.search(rf"(?<![A-Za-z]){re.escape(sym)}(?![A-Za-z])", title):
        return True
    if NICK.get(sym) and NICK[sym].lower() in title.lower():
        return True
    w = re.findall(r"[A-Za-z0-9.&'-]+", name or "")
    if w and w[0].lower() in COMMON and (len(w) < 2 or CO_SUFFIX.fullmatch(w[1])):          # Bill, Box, Target: zwykłe słowo, więc musi być widać, że chodzi o firmę
        return bool(re.search(rf"\b(?:{re.escape(w[0])}|{re.escape(w[0].capitalize())})(?:'s|’s)?,? (?:{CO_SUFFIX.pattern}|[Ss]tock|[Ss]hares?|CEO|[Ee]arnings)\b", title))
    key = " ".join(w[:2] if w and w[0].lower() in GENERIC | COMMON else w[:1])
    return len(key) >= 3 and bool(re.search(rf"(?<![a-z0-9]){re.escape(key.lower())}(?:a|u|em|ie|owi|s)?(?![a-z0-9])", title.lower()))          # także „Microsoftu”, „Intela”


def news_tags(titles, sym, name):
    """Tematy ważnych newsów o spółce: [(etykieta, 1 = ostrzeżenie)]"""
    out = {}
    for t in titles or []:
        if about_company(t, sym, name):
            for n, warn, rx in NEWS_TAGS:
                if rx.search(t):
                    out.setdefault(n, warn)
    return sorted(out.items(), key=lambda x: -x[1])


def buzz_moves(r):
    """(zmiana 1 dzień, zmiana 5 dni) razem z trwającą sesją."""
    r1, r5, live = r.get("ret_1d") or 0, r.get("ret_5d") or 0, r.get("live") or {}
    if live.get("chg") is not None and r.get("base5"):
        return live["chg"], live["p"] / r["base5"] - 1
    return r1, r5


def pump_risk(r):
    """(0 niskie | 1 średnie | 2 wysokie, powody). Punkty za typowe cechy pump & dump."""
    r1, r5 = buzz_moves(r)
    price, mcap = (r.get("live") or {}).get("p") or r.get("price") or 99, r.get("mcap") or 1e12
    tags = r.get("tags") or []
    pts, why = 0, []

    def add(cond, n, text):
        nonlocal pts
        if cond:
            pts += n
            why.append(text)
    add(price < 1 or mcap < 5e7, 2, "bardzo mała spółka albo cena poniżej 1 $")
    add(not (price < 1 or mcap < 5e7) and (price < 5 or mcap < 3e8), 1, "mała spółka albo cena poniżej 5 $")
    add(r5 > 0.30 or r1 > 0.20, 2, "gwałtowny wzrost kursu")
    add(buzz_growth(r["m"], r.get("prev")) >= 2.5, 1, "nagły skok liczby wpisów")
    add(r.get("news") is not None and not any(not w for _, w in tags), 1, "brak ważnego newsa, który by to tłumaczył")
    add(any(n in ("emisja akcji", "reverse split", "groźba wycofania z giełdy") for n, _ in tags), 1, "news o emisji akcji, splicie lub delistingu")
    add(r["m"] >= 5 and r.get("up") is not None and r["up"] / r["m"] < 1, 1, "dużo wpisów, a prawie bez plusów (może spam)")
    add((r.get("avg_dollar_vol") or 0) < 2e6, 1, "mały obrót, łatwo poruszyć kursem")
    return (2 if pts >= 5 else 1 if pts >= 3 else 0), why


def buzz_kind(r):
    """Sytuacja: pump (ryzyko pump & dump) | flew (już wystrzeliła) | squeeze (możliwy) | early (szum rośnie, kurs stoi) | None"""
    r1, r5 = buzz_moves(r)
    up = buzz_growth(r["m"], r.get("prev"))
    if (r5 > 0.30 or r1 > 0.20) and r.get("risk") == 2:
        return "pump"
    if r5 > 0.25 or r1 > 0.15:
        return "flew"
    if (r.get("short") or 0) >= 0.20 and up >= 1.5 and r["m"] >= 5:
        return "squeeze"
    if up >= 1.5 and r["m"] >= 5 and abs(r5) < 0.10:
        return "early"
    return None


def buzz_info(tickers, cache, budget_s=60):
    """Wielkość spółki, akcje w obrocie i % sprzedanych na krótko (Yahoo), raz dziennie na spółkę."""
    import yfinance as yf
    today, t0, fails = now_eastern().date().isoformat(), time.time(), 0
    for t in tickers:
        if (cache.get(t) or {}).get("c") == today:
            continue
        if fails >= 6 or time.time() - t0 > budget_s:
            break
        try:
            i = yf.Ticker(t).info or {}
            cache[t] = {"c": today, "mcap": i.get("marketCap"), "float": i.get("floatShares"), "short": i.get("shortPercentOfFloat")}
            fails = 0
        except Exception:
            fails += 1
        time.sleep(0.05)
    return cache


def buzz_track(tr, rows, d):
    """Zapamiętuje dzień, w którym mała spółka pierwszy raz dostała daną etykietę (ponownie najwcześniej po 30 dniach)."""
    for r in rows:
        if not r.get("k") or not r.get("price") or not r.get("small"):
            continue
        key = f"{r['ticker']}_{r['k']}"
        old = tr.get(key)
        if not old or (dt.date.fromisoformat(d) - dt.date.fromisoformat(old["d"])).days > 30:
            tr[key] = {"t": r["ticker"], "k": r["k"], "d": d, "p": r["price"]}
    cut = (dt.date.fromisoformat(d) - dt.timedelta(days=150)).isoformat()
    return {k: e for k, e in tr.items() if e.get("d", "") >= cut}


def buzz_eval(tr, prices, spy_df):
    """Co działo się potem: średnia i mediana po 5/10 sesjach, też względem S&P 500."""
    spy_c = spy_df["Close"].dropna() if spy_df is not None and not spy_df.empty else None
    spy_dates = [x.date().isoformat() for x in spy_c.index] if spy_c is not None else []
    out = {}
    for k in ("early", "squeeze", "flew", "pump"):
        E = [e for e in tr.values() if e["k"] == k]
        P = [p for p in (_perf(prices[e["t"]].dropna(subset=["Close"]), e["d"], spy_c, spy_dates) for e in E if prices.get(e["t"]) is not None) if p]
        out[k] = {"n": len(E)}
        for hz in (5, 10):
            st = _stats([p.get(f"r{hz}") for p in P if p.get(f"r{hz}") is not None])
            xs = [p[f"x{hz}"] for p in P if p.get(f"x{hz}") is not None]
            if st.get("n"):
                out[k][f"h{hz}"] = dict(st, exc=float(np.mean(xs)) if xs else None)
    return out


def run_buzz(ape, full=False):
    """Buduje i zapisuje swing/buzz. Awaria nie może zepsuć głównego skanu (wywołanie w try)."""
    t0 = time.time()
    if not EXCH:
        load_universe()
    penny, sq = fetch_apewisdom(2, "pennystocks"), fetch_apewisdom(1, "Shortsqueeze")
    n = {}
    for src in (ape, penny, sq):
        for t, v in src.items():
            if t in EXCH and v["mentions"] > n.get(t, {"mentions": -1})["mentions"]:
                n[t] = v
    pick = buzz_pick(n, {*penny, *sq})
    if not pick:
        return None
    log(f"Głośno na Reddicie: {len(pick)} spółek...")
    hist = fb_get("swing/buzz_hist") or {}
    today = now_eastern().date().isoformat()
    past = {d: h for d, h in sorted(hist.items()) if d < today and isinstance(h, dict)}
    info = buzz_info(pick, fb_get("swing/buzz_info") or {})
    prices = download_prices(pick + ["SPY"], period="1y", track=False)
    rows, last = [], max((df.dropna(subset=["Close"]).index[-1].date() for df in prices.values() if df is not None and not df.dropna(subset=["Close"]).empty), default=None)
    for t in pick:
        df = prices.get(t)
        df = df.dropna(subset=["Close", "Volume"]) if df is not None else None
        if df is None or len(df) < 22:
            continue
        c, v, i, a = df["Close"].astype(float), df["Volume"].astype(float), info.get(t) or {}, n[t]
        pc = c.shift(1)
        N = pd.concat([df["High"] - df["Low"], (df["High"] - pc).abs(), (df["Low"] - pc).abs()], axis=1).max(axis=1).ewm(alpha=1 / 20, adjust=False).mean()
        avg = float(v.iloc[-21:-1].mean())
        price, mcap = float(c.iloc[-1]), i.get("mcap")
        days = [((past[d].get(t) or {}).get("m") or 0) for d in list(past)[-9:]]
        rows.append({"ticker": t, "name": a.get("name") or "", "exch": EXCH.get(t, ""), "m": a["mentions"], "prev": a.get("mentions_24h") or 0,
                     "up": a.get("upvotes"), "penny": (penny.get(t) or {}).get("mentions"), "sq": (sq.get(t) or {}).get("mentions"),
                     "hist": days + [a["mentions"]], "price": r2(price, 4 if price < 1 else 2), "ret_1d": r2(price / float(c.iloc[-2]) - 1, 4),
                     "ret_5d": r2(price / float(c.iloc[-6]) - 1, 4), "ret_20d": r2(price / float(c.iloc[-21]) - 1, 4),
                     "vr": r2(float(v.iloc[-1]) / avg) if avg else None, "avg_vol": r2(avg, 0), "avg_dollar_vol": r2(float((c * v).tail(20).mean()), 0),
                     "n": r2(float(N.iloc[-1]), 4), "base5": r2(float(c.iloc[-5]), 4), "mcap": mcap, "float": i.get("float"), "short": r2(i.get("short"), 4),
                     "small": 1 if price < 5 or (mcap or 1e12) < 2e9 else 0, "word": 1 if t in WORDS else 0, "stale": 1 if df.index[-1].date() < last else 0})
    if not rows:
        return None
    # newsy: najpierw małe spółki z największym wzrostem liczby wpisów
    rows.sort(key=lambda r: (-r["small"], -buzz_growth(r["m"], r["prev"])))
    yday = past[max(past)] if past else {}
    for r in rows[:BUZZ_NEWS]:
        nw = yahoo_news(r["ticker"])
        if nw:
            mine = [x for x in nw["titles"] if about_company(x, r["ticker"], r["name"])]
            mine.sort(key=lambda x: not news_tags([x], r["ticker"], r["name"]))         # najpierw te, z których są etykiety
            r.update(news=nw["count"], heads=(mine + [x for x in nw["titles"] if x not in mine])[:4], about=len(mine),
                     tags=news_tags(nw["titles"], r["ticker"], r["name"]), news_prev=(yday.get(r["ticker"]) or {}).get("n"))
    if us_session() == "regular":
        apply_live(rows, live_quotes(sorted(r["ticker"] for r in rows)))
    for r in rows:
        g = buzz_growth(r["m"], r["prev"])
        r["risk"], r["risk_why"] = pump_risk(r)
        r["k"] = None if r["stale"] else buzz_kind(r)          # bez ostatniej sesji nie wiadomo, czy kurs stoi
        r["heat"] = r2(50 * scale(math.log2(g), 0, 3) + 20 * scale(math.log10(r["m"]), 0.4, 2)
                       + 15 * scale((r.get("up") or 0) / r["m"], 1, 10) + 15 * nz(scale(r.get("news"), 0, 8)), 0)
    rows.sort(key=lambda r: -r["heat"])
    past[today] = {r["ticker"]: {"m": r["m"], "n": r.get("news")} for r in rows}
    out = {"generated_ts": time.time(), "generated": now_eastern().strftime("%Y-%m-%d %H:%M"), "rows": rows}
    if full:
        tr = buzz_track(fb_get("swing/buzz_track") or {}, rows, LAST_BAR["date"] or today)
        miss = sorted({e["t"] for e in tr.values()} - set(prices))
        if miss:
            prices.update(download_prices(miss, period="6mo", track=False))
        out["stats"] = buzz_eval(tr, prices, prices.get("SPY"))
        fb_put("swing/buzz_track", tr, critical=False)
    else:
        out["stats"] = fb_get("swing/buzz/stats")
    fb_put("swing/buzz", out, critical=False)
    fb_put("swing/buzz_hist", {d: past[d] for d in sorted(past)[-BUZZ_DAYS:]}, critical=False)
    fb_put("swing/buzz_info", {t: info[t] for t in pick if t in info}, critical=False)
    BUZZ.update(rows=rows, ts=time.time())
    charts_daily_save(prices, [r["ticker"] for r in rows])
    print(f"Głośno: zapisano {len(rows)} spółek, w tym małych {sum(r['small'] for r in rows)} ({time.time() - t0:.0f} s).")
    return out


# --------------------------------------------------------------------------- #
# Zakładka „Sygnały”: co stało się ze spółkami wysłanymi na Telegram (obserwacja przez SIG_DAYS sesji)
# Baza jest publiczna, więc alertów o ★ i Twoich pozycjach tu nie zapisujemy.
# --------------------------------------------------------------------------- #
SIGS = {"rows": None}
SIG_DAYS, SIG_KEEP = 10, 200


# 23.12.2026: wiadomości sprzed zakładki Sygnały miały cenę przybliżoną. Tu cena, stop i godzina (UTC) z samych wiadomości na Telegramie.
MSG_PRICES = {"CDNA_ok": (80.88, 71.27, "17:27"), "SPCX_ok": (157.10, 142.31, "17:27"), "KODK_ok": (10.45, 9.28, "17:27"),
              "MOS_ok": (22.58, 20.76, "17:27"), "FTNT_ok": (198.87, 180.55, "17:27"), "NUAI_buzz": (5.51, 4.29, "17:36"),
              "VZ_ok": (50.83, 48.76, "17:51"), "NYT_ok": (78.36, 73.92, "18:05"), "HAWK_ok": (21.68, 19.18, "18:24"),
              "RDDT_ok": (114.97, 102.90, "18:35"), "BB_ok": (13.01, 11.65, "19:15")}


def fix_msg_prices(rows):
    """Raz: przybliżone ceny (a = 1) zamienia na ceny z wiadomości. Zwraca poprawione wpisy."""
    out = {}
    for k, (p, stop, hm) in MSG_PRICES.items():
        e = rows.get(f"2026-12-23_{k}")
        if e and e.get("a"):
            e.pop("a")
            e.update(p=p, stop=stop, ts=dt.datetime.fromisoformat(f"2026-12-23T{hm}:00+00:00").timestamp())
            if k == "KODK_ok":
                e["lk"] = "mf"
            out[f"2026-12-23_{k}"] = e
    return out


SIG_BAD = {"2026-12-24_EHGO_pm",                    # malutka spółka po skoku o 122%, wysłana, zanim powstał próg wartości spółki
           "2026-12-23_GPRO_buzz"}                  # wiadomość z ceną z poprzedniego dnia (0,468 $), gdy kurs był już na 0,73 $


def signals():
    if SIGS["rows"] is None:
        d = fb_get("swing/signals") if FB["url"] else None
        rows = {k: v for k, v in d.items() if isinstance(v, dict) and v.get("t")} if isinstance(d, dict) else {}
        bad = [k for k, v in rows.items() if v.get("k") == "dip" or k in SIG_BAD]      # „korekta” nie jest już sygnałem: 23.12 wysłała spółki bez warunków
        if bad and fb_put("swing/signals", {k: None for k in bad}, critical=False, merge=True):
            print(f"Sygnały: usunięto {len(bad)} wysłanych bez spełnienia warunków ({', '.join(rows[k]['t'] for k in bad)})")
        SIGS["rows"] = {k: v for k, v in rows.items() if k not in bad}
        fixed = fix_msg_prices(SIGS["rows"])
        if fixed and fb_put("swing/signals", fixed, critical=False, merge=True):
            print(f"Sygnały: poprawiono {len(fixed)} cen na te z wiadomości")
    return SIGS["rows"]


def signals_active():
    return {e["t"] for e in signals().values() if not e.get("end") or sim_open(e)}


def sig_off(e):
    """Wiadomość przyszła poza sesją z ceną zamknięcia. Po tej cenie nie dało się już kupić, więc symulatory kupują na otwarciu następnej sesji.
    „pm” ma cenę z handlu poza sesją, a tam kupić się da."""
    sent = dt.datetime.fromtimestamp(e["ts"], now_eastern().tzinfo)
    if not e.get("a") and sent.date().isoformat() == e["d"] and sent.time() < dt.time(9, 30):
        e["pr"] = 1                                      # wysłana przed sesją: strona liczy cały ten dzień, tak jak wieczorny skan
    if e.get("k") == "pm" or e.get("a"):
        return False
    if e.get("o") is None:
        e["o"] = int(us_session(sent) != "regular")
    return bool(e["o"])


def buy_stop(e, buy):
    """Stop 2N od ceny, po której naprawdę kupiono (jak u Żółwi). Gdy kupno było w cenie z wiadomości, to stop z wiadomości."""
    n = e.get("n")
    return buy - 2 * n if n and buy and buy > 2 * n else None


def sim_open(e):
    return (e.get("sim") or {}).get("st", "open") == "open"


TOP_SCORE = 60


def is_best(r, k, why):
    """„Najlepszy czas”: co najmniej 60 pkt i komplet zasad Żółwi, tak samo jak isBest() na stronie.
    „ok” po wybiciu znaczy już: cena nad szczytem z 20 albo 55 dni, nie dalej niż 0,5N, S1 nie po zyskownym wybiciu, bez wyników w 7 dni."""
    return k == "ok" and (why or "").startswith("wybicie") and (r.get("score") or 0) >= TOP_SCORE and "ryzyko pump" not in (r.get("flags") or [])


def alert_moment(r):
    """Moment wejścia na żywo; „ok” z kompletem warunków staje się „best”."""
    k, why = live_moment(r)
    return ("best" if is_best(r, k, why) else k), why


def alert_ok(r, k):
    """Moment wart alertu: „dobry” albo „najlepszy czas” i co najmniej ALERT_OK_SCORE punktów. ★ sprawdza moment_alerts."""
    return k in ("ok", "best") and (r.get("score") or 0) >= ALERT_OK_SCORE


def signal_kind(key, r, min_score):
    """Rodzaj sygnału albo None, gdy alert dotyczy tylko ★ lub Twojej pozycji."""
    p = key.split(":")
    if p[0] == "moment":
        return p[1] if alert_ok(r, p[1]) else None
    if p[0] in ("buzz", "new"):
        return p[0]
    if p[0] == "pmnew" or (p[0] == "pm" and (r.get("base_score") or 0) >= min_score):
        return "pm"
    return None


def signals_add(keys, results, min_score=70, approx=None):
    """Zapisuje wysłane alerty z ceną z chwili wysłania. approx = data dla alertów sprzed wprowadzenia zakładki."""
    recs = {r["ticker"]: r for r in results or []}
    base = {r["ticker"]: r for r in (PREV.get("latest") or {}).get("results") or [] if r.get("ticker")}
    now, new = now_eastern(), {}
    private = watch_tickers() if approx else set()
    for key in keys:
        t = key.split(":")[-1]
        r = recs.get(t)
        k = signal_kind(key, r, min_score) if r else None
        if r and not k and approx and key.startswith(("moment:ok:", "moment:best:")) and t not in private:
            k = key.split(":")[1]                          # score mógł spaść od wysłania; ★ i pozycji nie ujawniamy
        off = r.get("off") if r else None
        p = r and (off or r.get("pm_price") or (r.get("live") or {}).get("p") or r.get("price"))
        if not k or not p or any(e["t"] == t and e["k"] == k and not e.get("end") for e in signals().values()):
            continue
        b = base.get(t) or {}
        n = r.get("n") or (r.get("turtle") or b.get("turtle") or {}).get("n") or r.get("atr") or b.get("atr")
        d = (approx or {}).get(key) or now.date().isoformat()
        e = {"t": t, "k": k, "d": d, "ts": time.time(), "p": p, "name": sv(r.get("name"))[:40], "s": r.get("score") or r.get("base_score"),
             "stop": r2(p - 2 * n, 4 if p < 1 else 2) if n and p > 2 * n else None, "n": r2(n, 4),
             "m": r.get("m"), "mp": r.get("prev"), "sh": r.get("short"), "lf": r.get("lf") or b.get("lf"),
             "lk": lesson_kind(*live_moment(r)) if key.startswith("moment:") else None}
        if approx:
            e["a"] = 1
        if off:                                            # kupione od razu po cenie spoza sesji
            e["xh"], e["o"] = 1, 0
        sig_off(e)
        new[f"{d}_{t}_{k}"] = e
    if new:
        signals().update(new)
        fb_put("swing/signals", new, critical=False, merge=True)
    return len(new)


def signal_sessions(e, df):
    """(daty, numery sesji po wysłaniu, czy wysłany przed sesją). Po splicie przelicza też dawną cenę i stop sygnału."""
    dates = [x.date().isoformat() for x in df.index]
    sent = dt.datetime.fromtimestamp(e["ts"], dt.timezone.utc).astimezone(now_eastern().tzinfo)
    pre = not e.get("a") and sent.date().isoformat() == e["d"] and sent.time() < dt.time(9, 30)     # przed sesją: liczy się cały dzień
    i0 = next((i for i in reversed(range(len(dates))) if dates[i] <= e["d"]), None)
    if i0 is not None:                                   # split lub dywidenda zmienia dawne ceny: skalujemy cenę sygnału
        ref = float(df["Close"].iloc[i0])
        if e.get("c0") and e.get("c0d") == dates[i0]:
            f = ref / e["c0"]
            if abs(f - 1) > 1e-3:
                for k in ("p", "stop", "n", "last"):
                    if e.get(k):
                        e[k] = r2(e[k] * f, 4)
        e["c0"], e["c0d"] = ref, dates[i0]
    return dates, [i for i, x in enumerate(dates) if x > e["d"] or (pre and x == e["d"])], pre


SIM_WEEK = 5


def sim_eval(e, df, spy=None):
    """Symulator: kupno w cenie z wiadomości, sprzedaż według Żółwi, czyli na stopie 2N albo pod minimum z 10 sesji
    (20, gdy przy sygnale było wybicie 55 dni). Luka w dół: sprzedaż po cenie otwarcia. w = wynik po tygodniu na tych samych zasadach."""
    if not sim_open(e):
        return e
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    dates, after, pre = signal_sessions(e, df)
    O, H, L, C = (df[k].astype(float).to_numpy() for k in ("Open", "High", "Low", "Close"))
    p, old = e["p"], e.get("sim") or {}
    stop = buy_stop(e, p)
    first = after[0] if after else len(dates)
    if not first:
        return e
    win = old.get("win") or (20 if first > 55 and H[first - 1] > H[first - 56:first - 1].max() else 10)
    level = lambda i: max(L[max(0, i - win):i].min(), stop or 0)                  # poziom wyjścia obowiązujący w sesji i
    s = {"win": win, "st": "open", "n": len(after)}
    off = sig_off(e)
    if off and after:                                    # kupno na otwarciu pierwszej sesji po wiadomości; stop zostaje taki, jak w wiadomości
        p = float(O[first])
        stop = buy_stop(e, p)
        s.update(b=r2(p, 4), bd=dates[first], stop=None if stop is None else r2(stop, 4))
    if stop and not off and not pre and not e.get("xh") and dates[first - 1] == e["d"] and C[first - 1] <= stop:   # już w dniu sygnału zamknięcie pod stopem
        s.update(st="stop", x=r2(stop, 4), xd=e["d"], n=0, w=r2(stop / p - 1, 4), r=r2(stop / p - 1, 4))
    else:
        for k, i in enumerate(after, 1):
            lv = level(i)
            if L[i] < lv or (stop and L[i] <= stop):
                x = min(O[i], lv)
                s.update(st="stop" if stop and lv <= stop else "low", x=r2(x, 4), xd=dates[i], n=k, r=r2(x / p - 1, 4))          # r: wynik na stałe, późniejszy split go nie zmieni
                s.setdefault("w", r2(x / p - 1, 4))
                break
            if k == SIM_WEEK:
                s["w"] = r2(C[i] / p - 1, 4)
    if s["st"] == "open":
        s.update(lv=r2(level(len(dates)), 4), ld=dates[-1], p=r2(C[-1], 4))
    if spy is not None and len(spy) and after and s["n"]:
        sd = [x.date().isoformat() for x in spy.index]
        a = [i for i, x in enumerate(sd) if (x < e["d"] if pre else x <= e["d"])]
        b = [i for i, x in enumerate(sd) if x <= (s.get("xd") or dates[-1])]
        if a and b:
            s["sp"] = r2(float(spy.iloc[b[-1]]) / float(spy.iloc[a[-1]]) - 1, 4)
    e["sim"] = s
    return e


def signal_eval(e, df, spy=None):
    """Droga ceny od wysłania: wynik, najwyżej, najniżej i czy najpierw był stop 2N (dn), czy zysk 2N (up)."""
    df = df.dropna(subset=["High", "Low", "Close"])
    dates, after, pre = signal_sessions(e, df)
    after = after[:SIG_DAYS]
    p, n = e["p"], e.get("n")
    e["day"] = len(after)
    if not after:
        return e
    H, L, C = (df[k].astype(float).iloc[after] for k in ("High", "Low", "Close"))
    e.update(last=r2(C.iloc[-1], 4 if p < 1 else 2), r=r2(C.iloc[-1] / p - 1, 4), hi=r2(H.max() / p - 1, 4), lo=r2(L.min() / p - 1, 4),
             c=[r2(x / p - 1, 4) for x in C])
    if n and not e.get("hit"):
        for x, h, lo in zip(H.index, H, L):
            hit = "dn" if lo <= p - 2 * n else "up" if h >= p + 2 * n else None
            if hit:
                e["hit"], e["hit_d"] = hit, x.date().isoformat()
                break
    if spy is not None and len(spy):
        sd = [x.date().isoformat() for x in spy.index]
        a = [i for i, x in enumerate(sd) if (x < e["d"] if pre else x <= e["d"])]
        b = [i for i, x in enumerate(sd) if x <= dates[after[-1]]]
        if a and b:
            e["x"] = r2(e["r"] - (float(spy.iloc[b[-1]]) / float(spy.iloc[a[-1]]) - 1), 4)
    if len(after) >= SIG_DAYS:
        e["end"] = 1
    return e


def signals_update(prices, spy_df=None):
    """Po wieczornym pełnym skanie: przelicza wszystkie obserwowane sygnały."""
    S = signals()
    act = {k: e for k, e in S.items() if not e.get("end") or sim_open(e)}
    miss = sorted({e["t"] for e in act.values()} - set(prices))
    if miss:
        prices.update(download_prices(miss, period="1y", track=False))
    spy = spy_df["Close"].dropna() if spy_df is not None and not spy_df.empty else None
    for e in act.values():
        df = prices.get(e["t"])
        if df is not None and not df.dropna(subset=["Close"]).empty:
            if not e.get("end"):
                signal_eval(e, df, spy)
            sim_eval(e, df, spy)
    cut = (now_eastern().date() - dt.timedelta(days=SIG_KEEP)).isoformat()
    SIGS["rows"] = {k: e for k, e in S.items() if e["d"] >= cut}
    if S:
        fb_put("swing/signals", SIGS["rows"], critical=False)


# ===================== Symulator 2: te same spółki, prowadzone do końca według Żółwi =====================
S2_START, S2_CAP, S2_STEP = 1000, 1000, 0.5                                   # pierwsza porcja jak w Symulatorze 1, kapitał konta Żółwi, dokupienie co 0,5N
S2_LIM = {"t": 4, "s": 6, "g": 10, "d": 12}                                    # porcje: jedna spółka, ten sam sektor, pokrewne sektory, razem
SECTOR_GROUP = {"Technology": 1, "Communication Services": 1, "Consumer Cyclical": 1, "Industrials": 2, "Basic Materials": 2, "Energy": 2,
                "Financial Services": 3, "Financial": 3, "Real Estate": 3, "Healthcare": 4, "Utilities": 4, "Consumer Defensive": 4}


def s2_walk(pos, path, floor, day, allow, ref=None):
    """Prowadzi pozycję po drodze ceny jednej sesji. path = kolejne punkty (otwarcie, szczyt i dołek w prawdopodobnej kolejności, zamknięcie).
    W górę: dokupienie co 0,5N od ostatniego zakupu (najwyżej 4 porcje), a stop całości idzie na 2N pod ostatni zakup.
    W dół: sprzedaż wszystkiego na stopie albo pod minimum z 10/20 sesji (floor). Luka: transakcja po cenie otwarcia.
    ref = poprzednie zamknięcie. Porcja, na którą nie było miejsca w limicie, przepada, dopóki cena znowu nie przejdzie przez jej poziom."""
    n = pos["n"]
    prev = None
    for v in path:
        lv = max(pos["stop"], floor or 0)
        if v <= pos["stop"] or (floor and v < floor):
            x = v if prev is None else lv                                      # prev None = otwarcie z luką
            pos.update(st="stop" if lv <= pos["stop"] else "low", x=x, xd=day)
            return pos
        while len(pos["u"]) < S2_LIM["t"]:
            nx = pos["u"][-1][1] + S2_STEP * n
            if v < nx or (ref is not None and ref >= nx) or not allow(pos):
                break
            px = v if prev is None else nx
            pos["u"].append([day, px])
            pos["stop"] = px - 2 * n
        prev = ref = v
    return pos


def s2_bar(o, h, lo, c):
    """Kolejność szczytu i dołka w sesji nie jest znana z dziennej świecy: przyjmujemy, że pierwszy był ten bliżej otwarcia."""
    return [o, h, lo, c] if h - o <= o - lo else [o, lo, h, c]


def s2_book(sigs, prices, sectors, strict=False, cap=S2_CAP):
    """Odtwarza Symulator 2 od pierwszego sygnału. strict=False: każda spółka z Symulatora 1, pierwsza porcja za 1000 $, bez limitów.
    strict=True: jedno konto Żółwi: tylko prawdziwe wybicia, porcja = 1% kapitału na ruch o 1N, limity 4/6/10/12 porcji,
    a po stracie 10% kwota do obliczeń mniejsza o 20%. Zwraca (pozycje, pominięte, historia konta)."""
    data, sess = {}, set()
    for e in sigs:
        df = prices.get(e["t"])
        df = df.dropna(subset=["Open", "High", "Low", "Close"]) if df is not None else None
        if df is None or df.empty or not e.get("n") or e["p"] <= 2 * e["n"]:
            continue
        e = dict(e)                                                            # kopia: przeliczenie po splicie nie zmienia Symulatora 1
        dates, after, pre = signal_sessions(e, df)
        A = {k: df[k].astype(float).to_numpy() for k in ("Open", "High", "Low", "Close")}
        data[e["id"]] = (e, dates, A, after[0] if after else len(dates))
        e["bd"] = (dates[after[0]] if after else None) if sig_off(e) else e["d"]                     # dzień kupna: wiadomość po sesji = otwarcie następnej
        sess |= {d for d in dates if d >= e["d"]}
    book, skip, hist = {}, [], []
    cash = base = acc = float(cap)
    need, year, top = cap * 0.1, None, 0.0
    held = lambda: [p for p in book.values() if p["st"] == "open"]
    units = lambda f: sum(len(p["u"]) for p in held() if f(p))
    grp = lambda p: SECTOR_GROUP.get(p["sec"]) or p["sec"]

    def room(sec):
        if units(lambda p: True) >= S2_LIM["d"]:
            return "limit 12 porcji razem"
        if units(lambda p: p["sec"] == sec) >= S2_LIM["s"]:
            return "limit 6 porcji w jednym sektorze"
        if units(lambda p: grp(p) == (SECTOR_GROUP.get(sec) or sec)) >= S2_LIM["g"]:
            return "limit 10 porcji w pokrewnych sektorach"
        return None
    allow = (lambda p: room(p["sec"]) is None) if strict else (lambda p: True)
    for day in sorted(sess):
        for p in held():                                                       # najpierw to, co już trzymamy
            e, dates, A, _ = data[p["id"]]
            if day not in dates or day <= p["d"]:
                continue
            i = dates.index(day)
            s2_walk(p, s2_bar(*(A[k][i] for k in ("Open", "High", "Low", "Close"))), A["Low"][max(0, i - p["win"]):i].min(), day, allow, A["Close"][i - 1] if i else None)
        for e, dates, A, first in sorted((x for x in data.values() if x[0]["bd"] == day or (x[0]["bd"] and x[0]["bd"] not in x[1] and x[3] < len(x[1]) and x[1][x[3]] == day)), key=lambda x: x[0]["ts"]):
            if any(p["t"] == e["t"] and (p["st"] == "open" or p["xd"] >= e["d"]) for p in book.values()):
                continue                                                       # jedna pozycja na spółkę, jak w Symulatorze 1
            sec = sectors.get(e["t"]) or "-"
            why = None if not strict else "to nie było wybicie" if e.get("lk") != "brk" else room(sec if sec != "-" else "?" + e["t"])
            if why:
                skip.append([e["id"], why])
                continue
            win = (e.get("sim") or {}).get("win") or 10
            buy = float(A["Open"][dates.index(day)]) if sig_off(e) else e["p"]
            p = {"id": e["id"], "t": e["t"], "d": e["d"], "n": e["n"], "win": win, "u": [[e["bd"], buy]], "stop": buy - 2 * e["n"], "st": "open",
                 "sec": sec if sec != "-" else "?" + e["t"], "q": base * RISK_1N / 100 / e["n"] if strict else S2_START / buy}
            book[e["id"]] = p
            sent = dt.datetime.fromtimestamp(e["ts"], dt.timezone.utc).astimezone(now_eastern().tzinfo)
            if day in dates:
                i = dates.index(day)
                if e["d"] != day or sent.time() < dt.time(9, 30):              # wysłany przed sesją: liczy się cały dzień
                    s2_walk(p, s2_bar(*(A[k][i] for k in ("Open", "High", "Low", "Close"))), A["Low"][max(0, i - win):i].min() if i else 0, day, allow)
                elif sent.time() < session_close(sent.date()):                 # w trakcie sesji: pewna jest tylko droga od ceny z wiadomości do zamknięcia
                    prev = p["u"][0][1]
                    c = A["Close"][i]
                    if c > prev:
                        s2_walk(p, [prev, c], 0, day, allow)
                    elif c <= p["stop"]:
                        p.update(st="stop", x=p["stop"], xd=day)
        px = lambda p: p["x"] if p["st"] != "open" else next((data[p["id"]][2]["Close"][j] for j in reversed(range(len(data[p["id"]][1]))) if data[p["id"]][1][j] <= day), p["u"][0][1])
        eq = cap + sum(p["q"] * sum(px(p) - u for _, u in p["u"]) for p in book.values())
        used = sum(p["q"] * sum(u for _, u in p["u"]) for p in held())
        top = max(top, used)
        if strict:                                                             # nowy rok: nowy kapitał wyjściowy; strata 10% → kwota do obliczeń × 0,8
            if year and day[:4] != year:
                acc = base = eq
                need = acc * 0.1
            year = day[:4]
            if eq >= acc:
                base, need = acc, acc * 0.1
            while acc - eq >= need - 1e-9 and base > acc * 0.05:
                base *= 0.8
                need += base * 0.1
        hist.append([day, r2(eq, 2), r2(used, 0)])
    for e, *_ in data.values():                                                 # wiadomość po ostatniej sesji: czeka na otwarcie
        if not strict and not e["bd"] and not any(p["t"] == e["t"] and (p["st"] == "open" or p["xd"] >= e["d"]) for p in book.values()):
            book[e["id"]] = {"id": e["id"], "t": e["t"], "d": e["d"], "n": e["n"], "win": (e.get("sim") or {}).get("win") or 10, "u": [[e["d"], e["p"]]], "o": 1,
                             "stop": e["p"] - 2 * e["n"], "st": "open", "sec": sectors.get(e["t"]) or "?" + e["t"], "q": S2_START / e["p"]}
    for p in book.values():
        e, dates, A, _ = data[p["id"]]
        if p["st"] == "open":
            j = len(dates)
            floor = float(A["Low"][max(0, j - p["win"]):j].min())
            if p.get("o"):
                p["fl"] = r2(floor, 4)                                 # czeka na otwarcie: stop policzy strona od ceny kupna, a to jest minimum z 10/20 sesji
            p.update(p=r2(A["Close"][-1], 4), ld=dates[-1], lv=r2(max(floor, p["stop"]), 4), nx=r2(p["u"][-1][1] + S2_STEP * p["n"], 4) if len(p["u"]) < S2_LIM["t"] else None)
        else:
            p["x"] = r2(p["x"], 4)
        p.update(q=r2(p["q"], 5), stop=r2(p["stop"], 4), n=r2(p["n"], 4), u=[[d, r2(u, 4)] for d, u in p["u"]], brk=1 if e.get("lk") == "brk" else 0)

    return list(book.values()), skip, {"eq": hist, "base": r2(base, 2), "top": r2(top, 0), "cap": cap}


def sim2_update(prices):
    """Wieczorem, po Symulatorze 1: odtwarza Symulator 2 od pierwszego sygnału i zapisuje swing/sim2 (a = te same spółki, b = konto ze wszystkimi limitami)."""
    sigs = [dict(e, id=k) for k, e in signals().items()]
    if not sigs:
        return
    tick = sorted({e["t"] for e in sigs})
    miss = [t for t in tick if t not in prices]
    if miss:
        prices.update(download_prices(miss, period="1y", track=False))
    sec = EXTRA.get("sectors") or fb_get("swing/sectors") or {}
    if any(t not in sec for t in tick) and fetch_sectors(tick, sec, limit=30):
        fb_put("swing/sectors", sec, critical=False)
    pos, _, ha = s2_book(sigs, prices, sec)
    known = {p["id"] for p in pos}
    old = ((fb_get("swing/sim2") or {}).get("a") or {}).get("pos") or []
    ids = {e["id"] for e in sigs}                                              # sygnał usunięty z bazy znika też stąd
    pos += [p for p in old if p and p["id"] in ids and p["id"] not in known and p["t"] not in prices]          # spółka zniknęła z Yahoo: zostaje ostatni stan
    bpos, skip, hb = s2_book(sigs, prices, sec, strict=True)
    fb_put("swing/sim2", {"v": 1, "ts": time.time(), "a": dict(ha, pos=pos), "b": dict(hb, pos=bpos, skip=skip)}, critical=False)
    print(f"Symulator 2: {len(pos)} spółek, porcji {sum(len(p['u']) for p in pos)}; konto Żółwi: {len(bpos)} spółek, {hb['eq'][-1][1] if hb['eq'] else S2_CAP} $")


# --------------------------------------------------------------------------- #
# Żółw 2: komplet zasad Żółwi. Oba systemy, zakupy i shorty, limity, stopy osobno dla porcji, mniejsze porcje po stratach
# --------------------------------------------------------------------------- #
T2_START = "2026-01-01"                                                        # konto liczone od tej daty, zawsze tak samo (wynik nie zależy od dnia skanu)
T2_LIM = {"t": 4, "s": 6, "g": 10, "d": 12}                                    # porcje w jedną stronę: rynek, mocno powiązane, luźno powiązane, razem
# Rynki z oryginalnej listy Żółwi, które Yahoo podaje jako kontrakty: ticker → (nazwa, grupa mocno powiązana, grupa luźno powiązana)
T2_FUT = {"GC=F": ("Złoto", "złoto i srebro", "metale"), "SI=F": ("Srebro", "złoto i srebro", "metale"), "HG=F": ("Miedź", "miedź", "metale"),
          "CL=F": ("Ropa", "paliwa", "paliwa"), "HO=F": ("Olej opałowy", "paliwa", "paliwa"), "RB=F": ("Benzyna", "paliwa", "paliwa"),
          "KC=F": ("Kawa", "kawa", "kawa"), "CC=F": ("Kakao", "kakao", "kakao"), "SB=F": ("Cukier", "cukier", "cukier"), "CT=F": ("Bawełna", "bawełna", "bawełna"),
          "ZB=F": ("Obligacje USA 30 lat", "obligacje", "obligacje"), "ZN=F": ("Obligacje USA 10 lat", "obligacje", "obligacje"),
          "6E=F": ("Euro", "euro i frank", "waluty"), "6S=F": ("Frank szwajcarski", "euro i frank", "waluty"), "6B=F": ("Funt", "funt", "waluty"),
          "6J=F": ("Jen", "jen", "waluty"), "6C=F": ("Dolar kanadyjski", "dolar kanadyjski", "waluty"), "ES=F": ("Indeks S&P 500", "S&P 500", "S&P 500")}
# Stała lista dużych spółek: nie dobieramy ich po tym, co już urosło
T2_STK = {"Technology": "AAPL MSFT NVDA AVGO ORCL CRM ADBE AMD CSCO ACN IBM INTC QCOM TXN INTU", "Communication Services": "GOOGL META NFLX DIS CMCSA T VZ TMUS",
          "Consumer Cyclical": "AMZN TSLA HD MCD NKE LOW SBUX BKNG TGT GM", "Industrials": "GE CAT HON UNP UPS BA RTX LMT DE MMM", "Basic Materials": "LIN FCX NEM NUE",
          "Energy": "XOM CVX COP SLB EOG", "Financial Services": "JPM BAC WFC GS MS C AXP V MA BLK SCHW", "Real Estate": "AMT SPG PLD",
          "Healthcare": "LLY UNH JNJ ABBV MRK PFE TMO ABT AMGN MDT BMY GILD CVS", "Utilities": "NEE SO DUK", "Consumer Defensive": "WMT COST PG KO PEP PM MO MDLZ CL"}


def t2_num(x):
    """Zaokrąglenie do 6 cyfr znaczących: jen kosztuje 0,0068 $, a indeks 6000 $."""
    return None if x is None else float(f"{float(x):.6g}")


def turtle_n(H, L, C):
    """N Żółwi: pierwsze to średnia z 20 dni zakresu prawdziwego, dalej (19 × N + TR) / 20."""
    pc = np.r_[np.nan, C[:-1]]
    tr = np.fmax(np.fmax(H - L, np.abs(H - pc)), np.abs(L - pc))
    out = np.full(len(tr), np.nan)
    if len(tr) >= 20:
        out[19] = tr[:20].mean()
        for i in range(20, len(tr)):
            out[i] = (19 * out[i - 1] + tr[i]) / 20
    return out


def t2_walk(pos, path, floor, day, room, ref=None):
    """Prowadzi pozycję po drodze ceny jednej sesji. s = 1 zakup, −1 short; short to lustrzane odbicie, więc liczymy na cenach razy s.
    Porcje co 0,5N od ostatniej. Każda porcja ma własny stop 2N, a nowa podnosi stopy wcześniejszych o 0,5N.
    Wyjście systemu (dołek/szczyt z 10 albo 20 sesji) zamyka wszystko. Luka: transakcja po cenie otwarcia.
    ref = poprzednie zamknięcie. Porcja, na którą nie było miejsca w limicie, przepada, dopóki cena znowu nie przejdzie przez jej poziom."""
    s, n, prev = pos["s"], pos["n"], None
    for v in path:
        w = v * s
        if floor is not None and w < floor * s:
            pos["why"] = "exit" if any(u[3] is None and floor * s > u[2] * s for u in pos["u"]) else "stop"
            for u in pos["u"]:
                if u[3] is None:
                    lv = max(floor * s, u[2] * s)                              # po drodze w dół najpierw pada wyższy z poziomów
                    u[3], u[4] = (v if prev is None else lv * s), day
        else:
            for u in pos["u"]:
                if u[3] is None and w <= u[2] * s:
                    u[3], u[4] = (v if prev is None else u[2]), day
        live = [u for u in pos["u"] if u[3] is None]
        if not live:
            pos.update(st="closed", xd=day, why=pos.get("why") or "stop")
            return pos
        while len(pos["u"]) < T2_LIM["t"] and len(live) == len(pos["u"]):      # po stopie na części porcji już nie dokładamy
            nx = pos["u"][-1][1] * s + 0.5 * n
            if w < nx or (ref is not None and ref * s >= nx) or not room(pos):
                break
            px = w if prev is None else nx
            for u in pos["u"]:
                u[2] = (u[2] * s + 0.5 * n) * s
            pos["u"].append([day, px * s, (px - 2 * n) * s, None, None])
            live = pos["u"]
        prev = ref = v
    return pos


def t2_pl(pos, px):
    return pos["q"] * sum(pos["s"] * ((px if u[3] is None else u[3]) - u[1]) for u in pos["u"])


def t2_book(prices, info, system, cap=S2_CAP, start=T2_START):
    """Jedno konto prowadzone jak u Żółwi. info: ticker → (nazwa, grupa mocna, grupa luźna). system 1: wejście 20 dni, wyjście 10 dni,
    a po zyskownym wybiciu następne jest pomijane (wtedy liczy się dopiero wybicie z 55 dni). system 2: wejście 55 dni, wyjście 20 dni."""
    ent, out = (20, 10) if system == 1 else (55, 20)
    data, days = {}, set()
    for t in info:
        df = prices.get(t)
        df = df.dropna(subset=["Open", "High", "Low", "Close"]) if df is not None else None
        if df is None or len(df) < 80:
            continue
        O, H, L, C = (df[k].astype(float).to_numpy() for k in ("Open", "High", "Low", "Close"))
        N, d = turtle_n(H, L, C), [x.date().isoformat() for x in df.index]
        first, last, opn = {}, None, None                                      # dzień wybicia 20 dni → (kierunek, wynik poprzedniego wybicia)
        for b in s1_breaks(H, L, O, N, len(H)):
            first[b["i"]] = (b["side"], last)
            last, opn = b["res"] or last, b if b["res"] is None else None
        data[t] = {"O": O, "H": H, "L": L, "C": C, "N": N, "d": d, "ix": {x: i for i, x in enumerate(d)}, "first": first, "last": last, "opn": opn}
        days |= {x for x in d if x >= start}
    held, done, skip, hist = {}, [], [], []
    acc = base = float(cap)
    need, year, real, peak, dd = cap * 0.1, None, 0.0, float(cap), 0.0
    n_open = lambda p: sum(u[3] is None for u in p["u"])

    def full(side, t):
        """Który limit blokuje kolejną porcję w tę stronę (None = można)."""
        same = [p for p in held.values() if p["s"] == side]
        g1, g2 = info[t][1], info[t][2]
        if sum(map(n_open, same)) >= T2_LIM["d"]:
            return "12 porcji w jedną stronę"
        if sum(n_open(p) for p in same if info[p["t"]][1] == g1) >= T2_LIM["s"]:
            return "6 porcji na mocno powiązanych rynkach"
        if sum(n_open(p) for p in same if info[p["t"]][2] == g2) >= T2_LIM["g"]:
            return "10 porcji na luźno powiązanych rynkach"
        return None
    room = lambda p: full(p["s"], p["t"]) is None

    def floor(x, i, side):
        return float(x["L"][i - out:i].min() if side > 0 else x["H"][i - out:i].max())

    def close(p):
        nonlocal real
        p["pl"] = t2_pl(p, 0)
        real += p["pl"]
        done.append(p)
        held.pop(p["t"], None)
    mark = {}
    for day in sorted(days):
        shut = {}                                                              # zamknięte dziś: tego samego dnia można wejść tylko w drugą stronę
        for p in list(held.values()):                                          # najpierw to, co już trzymamy
            x = data[p["t"]]
            i = x["ix"].get(day)
            if i is not None and t2_walk(p, s2_bar(x["O"][i], x["H"][i], x["L"][i], x["C"][i]), floor(x, i, p["s"]), day, room, x["C"][i - 1])["st"] == "closed":
                close(p)
                shut[p["t"]] = p["s"]
        cand = []
        for t, x in data.items():
            i = x["ix"].get(day)
            if t in held or i is None or i < 65 or not x["N"][i - 1] > 0:
                continue
            for side in (1, -1):
                if shut.get(t) == side:
                    continue
                E = x["H"] if side > 0 else x["L"]
                l20, l55 = (float(E[i - k:i].max() if side > 0 else E[i - k:i].min()) for k in (20, 55))
                hit55, hit20 = side * E[i] > side * l55, side * E[i] > side * l20
                th = x["first"].get(i)
                fresh = system == 1 and hit20 and th and th[0] == side
                if not hit55 and not fresh:
                    continue
                force = (x["C"][i - 1] - x["C"][i - 64]) / x["N"][i - 1]       # siła: zmiana z 3 miesięcy w N
                win = fresh and th[1] == "win"
                if win and not hit55:
                    skip.append([day, t, side, "poprzednie wybicie dało zysk"])
                    continue
                k = 55 if system == 2 or win or not fresh else 20
                cand.append((-side * force, t, side, k, l20 if k == 20 else l55, i))
        new = set()
        for _, t, side, k, level, i in sorted(cand):                           # kupujemy najsilniejsze, shortujemy najsłabsze
            if t in new:
                continue
            why = full(side, t)
            if why:
                skip.append([day, t, side, "limit: " + why])
                continue
            x = data[t]
            n, path = float(x["N"][i - 1]), s2_bar(x["O"][i], x["H"][i], x["L"][i], x["C"][i])
            j = next(j for j, v in enumerate(path) if side * v > side * level)
            px = path[0] if j == 0 else level
            p = {"t": t, "s": side, "sys": k, "d": day, "n": n, "q": base * RISK_1N / 100 / n, "st": "open", "u": [[day, px, px - side * 2 * n, None, None]]}
            held[t] = p
            new.add(t)
            # dalsza droga tej sesji; pierwszy punkt nie jest już luką
            if t2_walk(p, ([px] if j else []) + path[j:], None, day, room)["st"] == "closed":
                close(p)
        for t in held:
            if day in data[t]["ix"]:
                mark[t] = float(data[t]["C"][data[t]["ix"][day]])
        eq = cap + real + sum(t2_pl(p, mark[p["t"]]) for p in held.values())
        peak = max(peak, eq)
        dd = max(dd, 1 - eq / peak)
        if year and day[:4] != year:                                           # nowy rok: nowa kwota wyjściowa
            acc = base = eq
            need = acc * 0.1
        year = day[:4]
        if eq >= acc:
            base, need = acc, acc * 0.1
        while acc - eq >= need - 1e-9 and base > acc * 0.05:                   # każde 10% straty: porcje mniejsze o 20%
            base *= 0.8
            need += base * 0.1
        hist.append([day, r2(eq, 2)])
    sides = {}
    for side, key in ((1, "l"), (-1, "s")):
        a, h = [p for p in done if p["s"] == side], [p for p in held.values() if p["s"] == side]
        sides[key] = {"n": len(a), "w": int(sum(p["pl"] > 0 for p in a)), "pl": r2(sum(p["pl"] for p in a), 2), "o": len(h), "ou": sum(map(n_open, h)),
                      "opl": r2(sum(t2_pl(p, float(data[p["t"]]["C"][-1])) for p in h), 2)}

    def slim(p):
        x = data[p["t"]]
        o = {"t": p["t"], "s": p["s"], "sys": p["sys"], "d": p["d"], "n": t2_num(p["n"]), "q": t2_num(p["q"]),
             "u": [[u[0], t2_num(u[1]), t2_num(u[2])] + ([t2_num(u[3]), u[4]] if u[3] is not None else []) for u in p["u"]]}
        if p["st"] == "closed":
            return dict(o, xd=p["xd"], why=p["why"], pl=r2(p["pl"], 2))
        c = float(x["C"][-1])
        can = len(p["u"]) < T2_LIM["t"] and n_open(p) == len(p["u"])
        return dict(o, p=t2_num(c), pl=r2(t2_pl(p, c), 2), ex=t2_num(floor(x, len(x["C"]), p["s"])),
                    nx=t2_num(p["u"][-1][1] + p["s"] * 0.5 * p["n"]) if can else None)
    plan = []
    for t, x in data.items():                                                  # zlecenia na następną sesję dla rynków bez pozycji
        if t in held:
            continue
        H, L, c, n = x["H"], x["L"], float(x["C"][-1]), float(x["N"][-1])
        ku = kd = ent
        if system == 1:                                                        # po zyskownym wybiciu (albo gdy ruch z 20 dni już trwa) czeka się na 55 dni
            o = x["opn"]
            would = None if not o else "win" if o["side"] * (floor(x, len(H), o["side"]) - o["entry"]) > 0 else "loss"
            last = would or x["last"]
            ku = 55 if last == "win" or (o and o["side"] > 0) else 20
            kd = 55 if last == "win" or (o and o["side"] < 0) else 20
        up, dn = float(H[-ku:].max()), float(L[-kd:].min())
        plan.append({"t": t, "ku": ku, "kd": kd, "up": t2_num(up), "dn": t2_num(dn), "p": t2_num(c), "n": t2_num(n), "q": t2_num(base * RISK_1N / 100 / n),
                     "a": r2((up - c) / n, 2), "b": r2((c - dn) / n, 2), "f": r2((c - float(x["C"][-64])) / n, 1), "lu": full(1, t), "ld": full(-1, t)})
    return {"cap": cap, "base": r2(base, 2), "eq": hist, "dd": r2(dd, 4), "sum": sides, "open": [slim(p) for p in held.values()],
            "done": [slim(p) for p in done[-60:]][::-1], "skip": skip[-40:][::-1], "plan": sorted(plan, key=lambda z: min(z["a"], z["b"]))}


def turtle2_update():
    """Wieczorem: cztery konta (akcje i rynki Żółwi, każde systemem 1 i 2) odtworzone od T2_START → swing/turtle2."""
    stk = {t: ("", sec, f"g{SECTOR_GROUP[sec]}") for sec, a in T2_STK.items() for t in a.split()}
    prices = download_prices([*stk, *T2_FUT], period="2y", track=False)
    res = {"v": 1, "ts": time.time(), "start": T2_START, "names": {k.replace("=F", ""): v[0] for k, v in T2_FUT.items()}}
    for key, info in (("stk", stk), ("fut", T2_FUT)):
        for system in (1, 2):
            b = res[f"{key}{system}"] = t2_book(prices, info, system)
            print(f"Żółw 2 {key} S{system}: konto {b['eq'][-1][1] if b['eq'] else '–'} $, otwarte {len(b['open'])}, zamknięte {b['sum']['l']['n']} long i {b['sum']['s']['n']} short")
    fb_put("swing/turtle2", res, critical=False)


# ===================== Pump & dump: ryzykowne spółki, u których nagle coś się dzieje =====================
# Bez progów ceny i wartości spółki. Tylko na stronie: nic stąd nie idzie na Telegram, do Sygnałów ani do symulatorów.
PUMP = {"rows": None, "ts": 0.0, "ext": {}}
PUMP_EVERY, PUMP_SES, PUMP_KEEP, PUMP_MAX = 10 * 60, 10, 30, 700        # co ile s, ile sesji śledzimy, ile dni trzymamy, ile wpisów najwyżej
PUMP_MOVE, PUMP_JUMP, PUMP_VOL, PUMP_VOL_STILL = 0.10, 0.30, 3, 5       # wzrost, mocny skok, wolumen przy wzroście i przy stojącym kursie (× normy)
PUMP_DOLLAR, PUMP_DOLLAR_STILL, PUMP_EXT_DOLLAR = 5e5, 1e6, 1e5         # prawdziwy handel: obrót w $ w sesji i poza nią
PUMP_LIVE, PUMP_NEWS = 40, 25                                           # ceny co minutę dla najnowszych; newsy dla tylu nowych na przebieg
PUMP_RANK = {"vol": 0, "early": 0, "squeeze": 1, "move": 2, "jump": 3}


def pump_small(p, mcap):
    return p < 5 or 0 < (mcap or 0) < 2e9


def quote_now(x):
    """(cena, czas) z najświeższego handlu: z sesji głównej albo spoza niej."""
    best = (x.get("regularMarketPrice"), x.get("regularMarketTime") or 0)
    for _, p, t in EXT_FIELDS:
        if x.get(p) and (x.get(t) or 0) > best[1]:
            best = (x[p], x[t])
    return best


def pump_ext(quotes, limit=60):
    """Małe spółki z ruchem co najmniej +10% poza sesją. Notowanie nie ma wolumenu, więc prawdziwy handel sprawdzają dopiero świece."""
    t = [t for t, q in quotes.items() if q["chg"] >= PUMP_MOVE and pump_small(q["ref"], (RAWQ["q"].get(t) or {}).get("marketCap"))]
    return sorted(t, key=lambda t: -quotes[t]["chg"])[:limit]


def pump_hits(quotes):
    """{ticker: {k, chg, rv}} z dzisiejszej sesji: rusza (+10%), wystrzeliła (+30%) albo wolumen rośnie, a kurs stoi."""
    now, live, out = now_eastern(), session_in_progress(), {}
    mins = (now - now.replace(hour=9, minute=30, second=0, microsecond=0)).total_seconds() / 60
    frac = vol_frac(mins * 6.5 / (session_close(now.date()).hour - 9.5)) if live else 1.0
    for t, x in quotes.items():
        p, ts, v, a, chg = (x.get(k) or 0 for k in ("regularMarketPrice", "regularMarketTime", "regularMarketVolume", "averageDailyVolume3Month", "regularMarketChangePercent"))
        if not p or not a or t not in EXCH or not pump_small(p, x.get("marketCap")) or (live and time.time() - ts > 1800):
            continue
        if dt.datetime.fromtimestamp(ts, now.tzinfo).date() != now.date():
            continue
        chg, rv, usd = chg / 100, v / a / frac, p * v
        if chg >= PUMP_MOVE and rv >= PUMP_VOL and usd >= PUMP_DOLLAR:
            out[t] = {"k": "jump" if chg >= PUMP_JUMP else "move", "chg": chg, "rv": rv}
        elif -0.03 <= chg < PUMP_MOVE and rv >= PUMP_VOL_STILL and usd >= PUMP_DOLLAR_STILL and p <= 1.3 * (x.get("fiftyDayAverage") or p):          # po dawnym skoku kurs już nie „stoi”
            out[t] = {"k": "vol", "chg": chg, "rv": rv}
    return out


def pump_split(e, f):
    """Split albo scalenie akcji: przelicza zapamiętane ceny, żeby wynik nie był sztuczny."""
    for k in ("p", "hi", "lo", "h0", "l0", "lp", "c0", "rc"):
        if e.get(k):
            e[k] = r2(e[k] * f, 4)


def pump_track(e, x):
    """Bieżąca cena oraz szczyt i dołek od złapania."""
    p, ts = quote_now(x)
    if not p or ts < e["ts"] - 3600 or ts <= (e.get("lts") or 0):
        return
    prev, day = x.get("regularMarketPreviousClose"), dt.datetime.fromtimestamp(ts, now_eastern().tzinfo).date().isoformat()
    if e.get("rc") and e.get("rd", day) < day and prev and abs(prev / e["rc"] - 1) > 0.4 and x.get("regularMarketTime", 0) > e["lts"]:
        pump_split(e, prev / e["rc"])
    e.update(lp=r2(p, 4), lts=ts, hi=r2(max(e.get("hi") or p, p), 4), lo=r2(min(e.get("lo") or p, p), 4))
    if day == e["d"]:                                            # szczyt i dołek z dnia złapania (dzienna świeca obejmuje też godziny przed złapaniem)
        e.update(h0=e["hi"], l0=e["lo"])
    if x.get("regularMarketPrice") and x.get("regularMarketTime"):
        e.update(rc=r2(x["regularMarketPrice"], 4), rd=dt.datetime.fromtimestamp(x["regularMarketTime"], now_eastern().tzinfo).date().isoformat())


def pump_eval(e, df):
    """Po wieczornym skanie: wynik po 1, 5 i 10 sesjach oraz szczyt i dołek z całych sesji po złapaniu."""
    df = df.dropna(subset=["Close"])
    day = [x.date().isoformat() for x in df.index]
    if e["d"] in day:
        c = float(df["Close"].iloc[day.index(e["d"])])
        if e.get("c0") and abs(c / e["c0"] - 1) > 0.03:
            pump_split(e, c / e["c0"])
        e["c0"] = r2(c, 4)
    after = df[[d >= e["d"] if e.get("pre") else d > e["d"] for d in day]].head(PUMP_SES)          # pre: złapana przed otwarciem, więc liczy się też sesja z tego dnia
    e["n"] = len(after)
    for h in (1, 5, 10):
        if len(after) >= h:
            e[f"h{h}"] = r2(float(after["Close"].iloc[h - 1]) / e["p"] - 1, 4)
    if len(after):
        e.update(hi=r2(max(e.get("h0") or e["p"], float(after["High"].max())), 4), lo=r2(min(e.get("l0") or e["p"], float(after["Low"].min())), 4))
    if len(after) >= PUMP_SES:
        e.update(end=1, lp=r2(float(after["Close"].iloc[-1]), 4))


def pump_live():
    """Najnowsze spółki z zakładki: dostają cenę co minutę i wykresy."""
    a = sorted((e for e in (PUMP["rows"] or {}).values() if not e.get("end")), key=lambda e: -e["ts"])[:PUMP_LIVE]
    return {e["t"] for e in a}


def pump_load():
    """Zapisane wpisy albo None, gdy baza nie odpowiada (wtedy niczego nie nadpisujemy)."""
    if PUMP["rows"] is None:
        d = fb_get("swing/pump/rows")
        if d is None and fb_get("swing/meta") is None:
            return None
        PUMP["rows"] = {k: e for k, e in (d or {}).items() if isinstance(e, dict) and e.get("t") and e.get("p")}
    return PUMP["rows"]


def pump_update(mode):
    rows, q = pump_load(), market_quotes(max_age=TERM_MV_EVERY - 60)          # to samo pobranie co tabela całego rynku
    if rows is None or not q:
        return None
    now, sess, t0 = now_eastern(), us_session(), time.time()
    today, act = now.date().isoformat(), {e["t"]: e for e in rows.values() if not e.get("end")}
    hits = pump_hits(q)
    for t, h in PUMP["ext"].items():
        if t in q and t not in hits:
            hits[t] = {"k": "jump" if h["chg"] >= PUMP_JUMP else "move", "chg": h["chg"], "rv": h["rv"], "p": h["p"], "ext": sess}
    PUMP["ext"] = {}
    buzz = {r["ticker"]: r for r in BUZZ["rows"]} if time.time() - BUZZ["ts"] < 1800 else {}
    for t, r in buzz.items():
        k = {"flew": "jump", "pump": "jump"}.get(r.get("k"), r.get("k"))
        if k and r.get("small") and t in q and not r.get("word") and PUMP_RANK[k] > PUMP_RANK.get((hits.get(t) or {}).get("k"), -1):
            hits[t] = {"k": k, "chg": buzz_moves(r)[0], "rv": (r.get("live") or {}).get("rvol") or r.get("vr"), "m": r.get("m"), "mp": r.get("prev") or 0}
    new = []
    for t, h in sorted(hits.items(), key=lambda z: -z[1]["chg"]):
        e, x = act.get(t), q[t]
        if e:
            if PUMP_RANK[h["k"]] > PUMP_RANK.get(e.get("k"), -1):
                e["k"] = h["k"]
            continue
        p = h.get("p") or quote_now(x)[0]
        if not p or f"{today}_{t}" in rows:
            continue
        e = rows[f"{today}_{t}"] = act[t] = {
            "t": t, "name": sv(x.get("longName") or x.get("shortName"))[:40], "d": today, "ts": t0, "p": r2(p, 4), "k": h["k"], "k0": h["k"], "chg": r2(h["chg"], 4),
            "rv": r2(h["rv"], 1), "ses": h.get("ext"), "pre": 1 if now.time() < dt.time(9, 30) else None, "mc": x.get("marketCap"), "hi": r2(p, 4), "lo": r2(p, 4)}
        if h.get("m"):                                   # Reddit w chwili złapania: strona pokazuje, dlaczego spółka tu trafiła
            e.update(m0=h["m"], mp0=h["mp"])
        if not h.get("ext") and not session_in_progress() and x.get("regularMarketPrice"):
            e["gx"] = r2(p / x["regularMarketPrice"] - 1, 4)          # złapana już po sesji: o ile zdążyła odjechać od zamknięcia
        new.append(e)
    for e in act.values():
        if "gx" not in e and e.get("c0") and not e.get("ses") and not e.get("pre"):
            w = dt.datetime.fromtimestamp(e["ts"], now.tzinfo)
            e["gx"] = r2(e["p"] / e["c0"] - 1, 4) if w.time() >= session_close(w.date()) else 0
        if e["t"] in q:
            pump_track(e, q[e["t"]])
        b, a = buzz.get(e["t"]), (EXTRA.get("ape") or {}).get(e["t"])
        if b or a:
            e.update(m=b["m"] if b else a.get("mentions"), mp=(b.get("prev") if b else a.get("mentions_24h")) or 0)
    todo = sorted((e for e in act.values() if "nw" not in e), key=lambda e: -abs(e.get("chg") or 0))[:PUMP_NEWS]      # skąd ten ruch: newsy, float i short
    if todo:
        cache = fb_get("swing/facts") or {}
        fresh = fetch_facts([e["t"] for e in todo], cache, 30)
        if fresh:
            fb_put("swing/facts", fresh, critical=False, merge=True)
        for e in todo:
            f, nw = cache.get(e["t"]) or {}, yahoo_news(e["t"]) or {}
            mine = [x for x in nw.get("titles") or [] if about_company(x, e["t"], e["name"])]
            e.update(nw=nw.get("count") or 0, heads=[x[:110] for x in mine[:2]], tags=news_tags(nw.get("titles") or [], e["t"], e["name"]), fl=f.get("f"), sh=f.get("s"), mc=e.get("mc") or f.get("m"))
            x = q.get(e["t"]) or {}
            e["risk"], e["why"] = pump_risk({"price": e["p"], "mcap": e.get("mc"), "ret_1d": e.get("chg"), "m": e.get("m") or 0, "prev": e.get("mp"), "news": e["nw"], "tags": e["tags"],
                                             "avg_dollar_vol": e["p"] * (x.get("averageDailyVolume3Month") or 0)})
    daily = EXTRA.get("prices") or {} if mode == "full" else {}
    if mode == "full":
        miss = sorted(t for t in act if t not in daily)
        if miss:
            daily = {**daily, **download_prices(miss, period="6mo", track=False)}
        for e in act.values():
            if daily.get(e["t"]) is not None and len(daily[e["t"]]):
                pump_eval(e, daily[e["t"]])
    cut = (now.date() - dt.timedelta(days=PUMP_KEEP)).isoformat()
    PUMP["rows"] = dict(sorted(((k, e) for k, e in rows.items() if e["d"] >= cut), key=lambda z: -z[1]["ts"])[:PUMP_MAX])
    fb_put("swing/pump", {"ts": time.time(), "rows": PUMP["rows"]}, critical=False)
    want = sorted({e["t"] for e in new} | (set(act) if mode == "full" else set()))          # wykres dzienny dla nowych, po pełnym skanie dla wszystkich
    if want:
        charts_daily_save(daily if mode == "full" else download_prices(want, period="1y", track=False), want)
    print(f"Pump & dump: nowych {len(new)}, śledzonych {len(act)} ({time.time() - t0:.0f} s).")
    return new


def pump_safe(mode):
    """mode: full/quick po skanie; live i ext najwyżej co PUMP_EVERY sekund. Awaria nie może zepsuć skanu."""
    try:
        if not FB["url"] or (mode == "live" and time.time() - PUMP["ts"] < PUMP_EVERY - 20):
            return
        PUMP["ts"] = time.time()
        pump_update(mode)
    except Exception as e:
        print(f"  ! zakładka Pump & dump pominięta: {e.__class__.__name__}: {e}")


# ===================== Top typy i Bessa: codzienny ranking całego rynku według sprawdzonych zasad =====================
# Zasady wybrane w badaniu 24.12.2026 (ok. 60 rankingów, także zasady znanych traderów). sys_table i sys_pick liczą to samo w badaniu i w skanerze.
SYS_PRICE, SYS_DV, SYS_TOP = 5, 2e7, 10            # cena, średni dzienny obrót w $, ile spółek na liście
SYS_H = {"dip": 10, "mom": 40, "bl": 10, "bs": 5}  # ile sesji trzymamy pozycję


def rsi2_of(c):
    d = c.diff()
    return 100 - 100 / (1 + d.clip(lower=0).ewm(alpha=0.5, adjust=False).mean() / (-d.clip(upper=0)).ewm(alpha=0.5, adjust=False).mean())


def sys_table(df):
    """Cechy spółki dzień po dniu (skaner bierze tylko ostatni wiersz). None, gdy notowania są za krótkie."""
    df = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).astype(float)
    if len(df) < 245:
        return None
    o, h, lo, c, v = (df[k] for k in ("Open", "High", "Low", "Close", "Volume"))
    pc = c.shift(1)
    tr = pd.concat([h - lo, (h - pc).abs(), (lo - pc).abs()], axis=1).max(axis=1)
    atr, r = tr.ewm(alpha=1 / 14, adjust=False).mean(), c / pc - 1
    y, x = np.log(c), pd.Series(np.arange(len(c), dtype=float), index=c.index)
    cr = y.rolling(90).corr(x)                                      # wzrost z 90 dni przeliczony na rok × R² (jak równo rosła)
    slope = cr * y.rolling(90).std() / x.rolling(90).std()
    r5 = c / c.shift(5) - 1
    return pd.DataFrame({
        "c": c, "o": o, "n": tr.ewm(alpha=1 / 20, adjust=False).mean(), "atrp": atr / c, "dv": (c * v).rolling(20).mean(),
        "s100": c / c.rolling(100).mean() - 1, "s200": c / c.rolling(200).mean() - 1, "rsi2": rsi2_of(c),
        "late": (r5 > 0.25) | ((c - c.shift(5)) / atr > 3) | ((c - h.rolling(20).max().shift(1)) / atr > 1),
        "mom": c.shift(21) / c.shift(min(252, len(c) - 1)) - 1,    # rok bez ostatniego miesiąca
        "clen": (np.exp(slope * 252) - 1).clip(-1, 20) * cr ** 2, "r90": c / c.shift(90) - 1, "gap90": r.abs().rolling(90).max(),
        "h252": c / h.rolling(252, min_periods=200).max()})


def sys_pick(D, spy):
    """D: wiersze sys_table wielu spółek z kolumnami t (ticker) i d (dzień). spy: zamknięcia S&P 500. Zwraca {system: wiersze od najlepszego}."""
    D = D[(D.c > SYS_PRICE) & (D.dv > SYS_DV) & D.s200.notna() & D.mom.notna() & D.atrp.between(0.005, 0.15)].copy()
    G = D.groupby("d")
    D["mr"], D["liq"] = G.mom.rank(pct=True), G.dv.rank(pct=True)
    D["ra"] = (D.mom / D.atrp).groupby(D.d).rank(pct=True)
    up, sr = D.d.map(spy > spy.rolling(200).mean()).fillna(True).astype(bool), D.d.map(rsi2_of(spy))
    late, big = D.late.astype(bool), D.dv > 1e8
    dip = (D.mr > 0.8) & (D.rsi2 < 10) & (D.s200 > 0) & ~late
    rules = {"dip": (dip & big, D.ra),
             "mom": (up & (D.s100 > 0) & (D.gap90 < 0.15) & big & ~late, D.clen),
             "bl": (~up & (sr < 10) & dip & (D.liq > 0.5), D.ra),
             "bs": (~up & (sr > 90) & (D.mr < 0.2) & (D.rsi2 > 90) & (D.s200 < 0) & (D.liq > 0.5), -D.ra)}
    return {k: D[m].assign(k=s[m]).sort_values(["d", "k"], ascending=[True, False]).groupby("d").head(SYS_TOP) for k, (m, s) in rules.items()}


SYSD = {"log": None}                               # dziennik typów: {"system_dzień_ticker": wpis}
SYS_KEEP, SYS_MAX, SYS_LIVE = 400, 2000, 60        # ile dni i wpisów trzymamy, dla ilu trwających pozycji cena co minutę


def sys_load():
    """Dziennik typów albo None, gdy baza nie odpowiada (wtedy niczego nie nadpisujemy)."""
    if SYSD["log"] is None:
        d = fb_get("swing/top/log")
        if d is None and fb_get("swing/meta") is None:
            return None
        SYSD["log"] = {k: e for k, e in (d or {}).items() if isinstance(e, dict) and e.get("t") and e.get("s") in SYS_H}
    return SYSD["log"]


def sys_live():
    """Trwające typy: cena co minutę i wykresy."""
    a = sorted((e for e in (SYSD["log"] or {}).values() if not e.get("end")), key=lambda e: e["d"], reverse=True)[:SYS_LIVE]
    return {e["t"] for e in a}


def live_extra():
    """Spółki spoza listy skanera, które dostają cenę co minutę i wykresy: wysłane sygnały, najnowsze z Pump & dump i trwające typy."""
    return signals_active() | pump_live() | sys_live()


# --------------------------------------------------------------------------- #
# Zakładka „Terminal”: rynek, największe ruchy i newsy z wielu serwisów na jednym ekranie oraz karta każdej płynnej spółki.
# swing/term = kafelki rynku, ruchy i giganci; swing/tnews = newsy; swing/term_idx = {ticker: nazwa} do wyszukiwarki;
# na spółkę: swing/co = notowanie, swing/fund = wyniki i analitycy, swing/cnews = newsy. Dodatek: awaria nie psuje skanu.
# --------------------------------------------------------------------------- #
TERM_SYMS = {"spx": "^GSPC", "ndq": "^IXIC", "dow": "^DJI", "rut": "^RUT", "vix": "^VIX", "vix9": "^VIX9D", "vvix": "^VVIX", "skew": "^SKEW", "es": "ES=F", "nq": "NQ=F", "tnx": "^TNX",
             "oil": "CL=F", "gas": "NG=F", "gold": "GC=F", "silver": "SI=F", "copper": "HG=F", "brent": "BZ=F", "gasoline": "RB=F", "heating": "HO=F", "platinum": "PL=F", "palladium": "PA=F", "corn": "ZC=F", "wheat": "ZW=F", "soy": "ZS=F", "coffee": "KC=F", "cocoa": "CC=F", "sugar": "SB=F", "cotton": "CT=F", "cattle": "LE=F", "hogs": "HE=F", "alum": "ALI=F", "oj": "OJ=F", "lumber": "LBR=F",
             "irx": "^IRX", "fvx": "^FVX", "tyx": "^TYX", "ftse": "^FTSE", "dax": "^GDAXI", "cac": "^FCHI", "stoxx": "^STOXX50E", "wig20": "WIG20.WA", "nikkei": "^N225", "hsi": "^HSI", "china": "000001.SS", "kospi": "^KS11", "india": "^NSEI", "brazil": "^BVSP",
             "dxy": "DX-Y.NYB", "eurusd": "EURUSD=X", "gbpusd": "GBPUSD=X", "usdpln": "USDPLN=X", "gbppln": "GBPPLN=X", "jpy": "JPY=X", "eurpln": "EURPLN=X", "chfpln": "CHFPLN=X", "eurgbp": "EURGBP=X", "chf": "CHF=X", "cad": "CAD=X", "aud": "AUDUSD=X", "cny": "CNY=X", "btc": "BTC-USD", "eth": "ETH-USD", "sol": "SOL-USD"}
MK_FX = "dxy eurusd gbpusd usdpln gbppln jpy eurpln chfpln eurgbp chf cad aud cny".split()          # waluty; w bazie obok nich surowce i krypto (swing/mk)
MK_KEYS = "oil brent gas gasoline heating gold silver copper platinum palladium alum corn wheat soy coffee cocoa sugar cotton cattle hogs oj lumber btc eth sol".split() + MK_FX + "spx ndq dow rut vix es nq tnx".split()          # na końcu to, co na Pulpicie
GNEWS = "https://news.google.com/rss/search"
# (nazwa, język, adres). Tylko kanały RSS, które serwisy same udostępniają; bierzemy tytuł, link i godzinę.
NEWS_FEEDS = (
    ("CNBC", "en", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114"),
    ("CNBC", "en", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839069"),
    ("MarketWatch", "en", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    ("WSJ", "en", "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain"),
    ("Bloomberg", "en", "https://feeds.bloomberg.com/markets/news.rss"),
    ("Financial Times", "en", "https://www.ft.com/markets?format=rss"),
    ("Investing.com", "en", "https://www.investing.com/rss/news_25.rss"),
    ("investingLive", "en", "https://investinglive.com/feed/news"),
    ("Benzinga", "en", "https://www.benzinga.com/feed"),
    ("Fed", "en", "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("Bankier", "pl", "https://www.bankier.pl/rss/gielda.xml"),
    ("Parkiet", "pl", "https://www.parkiet.com/rss_main"),
    ("Investing.com", "pl", "https://pl.investing.com/rss/news_25.rss"),
    ("Google News", "pl", GNEWS + "?q=%22Wall+Street%22+when:2d&hl=pl&gl=PL&ceid=PL:pl"),
    ("Google News", "pl", GNEWS + "?q=Nasdaq+akcje+USA+when:2d&hl=pl&gl=PL&ceid=PL:pl"),
)
# Google podsuwa też przypadkowe strony: z polskich zostają tylko znane redakcje gospodarcze i ogólne
NEWS_PL = re.compile(r"bankier|puls biznesu|parkiet|money\.pl|business insider|interia|forbes|rzeczpospolita|rp\.pl|comparic|stockwatch|xtb|strefa inwestor|pap|investing|isbnews|tvn|rmf|onet|gazeta prawna|cnbc|fxmag|beincrypto|bithub|tradingview|wnp|300gospodarka|next\.gazeta", re.I)
NEWS_TOPICS = [(k, re.compile(p, re.I)) for k, p in (
    ("fed", r"\bfed\b|\bfomc\b|federal reserve|powell|interest rate|rate (cut|hike)|treasur|bond yield|stopy procentowe|stóp procentowych|obligacj|rezerwa federalna"),
    ("makro", r"inflation|\bcpi\b|\bpce\b|\bgdp\b|jobless|payrolls?|unemployment|recession|consumer (spending|confidence)|inflacj|\bpkb\b|bezroboci|recesj"),
    ("ai", r"\bai\b|artificial intelligence|\bchip|semiconductor|nvidia|\bamd\b|micron|broadcom|\btsmc\b|openai|anthropic|data cent(er|re)|sztuczn\w+ inteligencj|półprzewodnik|\bczip"),
    ("polityka", r"tariff|\btrump|white house|export (control|curb|restriction)|sanction|trade (war|truce|deal)|\bchina\b|\bcł[ao]|\bceł\b|\bchin(y|ami|ach)?\b|sankcj"),
    ("surowce", r"\boil\b|crude|\bopec|natural gas|\bgold\b|silver|copper|uranium|\brop[ay]\b|\bzłot[oa]\b|srebr|miedź|miedzi|\bgaz"),
    ("krypto", r"bitcoin|\bbtc\b|crypto|ethereum|stablecoin|kryptowalut"),
    ("wyniki", r"earnings|quarterly (results|profit)|revenue|guidance|profit (rises|falls|jumps|beats)|wyniki (kwartalne|finansowe|spółk)|prognoz\w* (zysk|przychod)"))]
# Duże spółki, które w nagłówkach występują pod nazwą, a nie tickerem
NEWS_NAMES = {n: re.compile(rf"(?<![\w-]){p}(?![\w-])") for n, p in {
    "NVDA": "Nvidia|NVIDIA", "AAPL": "Apple", "MSFT": "Microsoft", "AMZN": "Amazon", "GOOGL": "Google|Alphabet", "META": "Meta(?! Platforms Technologies)", "TSLA": "Tesla|Tesli|Teslę", "AVGO": "Broadcom", "AMD": "AMD",
    "MU": "Micron", "INTC": "Intel", "NFLX": "Netflix", "ORCL": "Oracle", "PLTR": "Palantir", "QCOM": "Qualcomm", "CRM": "Salesforce", "ADBE": "Adobe", "IBM": "IBM", "NKE": "Nike", "DIS": "Disney", "BA": "Boeing", "WMT": "Walmart",
    "COST": "Costco", "JPM": "JPMorgan|JP Morgan", "GS": "Goldman Sachs|Goldman", "MS": "Morgan Stanley", "BAC": "Bank of America", "C": "Citigroup", "WFC": "Wells Fargo", "PFE": "Pfizer", "LLY": "Eli Lilly|Lilly", "MRNA": "Moderna",
    "XOM": "Exxon(?:Mobil| Mobil)?", "CVX": "Chevron", "COIN": "Coinbase", "HOOD": "Robinhood", "GME": "GameStop", "UBER": "Uber", "SMCI": "Super Micro|Supermicro", "IONQ": "IonQ", "RIVN": "Rivian", "SNDK": "Sandisk", "PYPL": "PayPal", "SBUX": "Starbucks"}.items()}
TERM = {"d": None, "news_ts": 0.0, "mv_ts": 0.0, "spark": None, "fund": 0}
TERM_NEWS_EVERY, TERM_MV_EVERY, TERM_SPARK_EVERY = 600, 600, 6 * 3600
TERM_DV, CO_KEY = 5e6, r"[A-Z]{1,5}(-[A-Z])?"            # karta: spółki ze średnim obrotem co najmniej 5 mln $ dziennie
FUND_DAYS, FUND_VER = 14, 2                                # Yahoo oszczędnie: raz na dwa tygodnie i po wynikach; FUND_VER = zestaw pól
# Ile spółek najwyżej odświeża jeden przebieg. Ok. 2,5 tys. zapytań naraz kończyło się blokadą Yahoo, a wtedy stają też ceny w skanerze.
# full i closed kończą pracę zaraz potem, więc mogą więcej; w pętli (quick, ext) całe uruchomienie ma wspólny limit FUND_RUN.
FUND_MAX, FUND_RUN = {"full": 500, "closed": 500, "ext": 80, "quick": 25}, 400


def rss_items(raw, limit=60):
    """[(tytuł, link, czas UNIX, źródło)] z RSS albo Atom. Obcy plik: bez deklaracji encji, z limitem rozmiaru i tylko linki https."""
    import email.utils
    import html
    import xml.etree.ElementTree as ET
    if len(raw) > 3_000_000 or b"<!ENTITY" in raw[:4000].upper():
        return []
    out = []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []
    for x in root.iter():
        if x.tag.split("}")[-1] not in ("item", "entry"):
            continue
        f = {}
        for c in x:
            f.setdefault(c.tag.split("}")[-1], (c.text or "").strip() or c.get("href") or "")
        when = f.get("pubDate") or f.get("published") or f.get("updated") or f.get("date") or ""
        try:
            ts = email.utils.parsedate_to_datetime(when)
        except Exception:
            try:
                ts = dt.datetime.fromisoformat(when.replace("Z", "+00:00"))
            except ValueError:
                continue
        ts = (ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)).timestamp()
        title = re.sub(r"\s+", " ", re.sub(r"<[^>]{0,200}>", "", html.unescape(f.get("title") or ""))).strip()
        if title and f.get("link", "").startswith("https://"):
            out.append((title[:220], f["link"][:700], ts, f.get("source") or ""))
        if len(out) >= limit:
            break
    return out


def rss_get(url, params=None):
    """(kod HTTP, treść). Osobna funkcja, żeby dało się ją podmienić w testach."""
    r = requests.get(url, params=params, headers={"User-Agent": UA["User-Agent"], "Accept": "application/rss+xml, application/xml, text/xml, */*"}, timeout=12)
    return r.status_code, r.content


def news_key(title):
    """Ten sam news z dwóch serwisów: porównujemy same litery i cyfry z początku tytułu."""
    return re.sub(r"[^a-z0-9ąćęłńóśźż]", "", title.lower())[:60]


def google_split(title, src):
    """Google dopisuje źródło do tytułu („Tytuł - Bankier.pl”): (tytuł, źródło)."""
    if src and title.endswith(" - " + src):
        return title[:-len(src) - 3].strip(), src
    a, _, b = title.rpartition(" - ")
    return (a.strip(), src or b.strip()) if a and len(b) < 40 else (title, src)


def news_mark(title):
    """Tematy i spółki rozpoznane w tytule (dopasowanie słów, nie rozumienie tekstu)."""
    return [k for k, rx in NEWS_TOPICS if rx.search(title)], [t for t, rx in NEWS_NAMES.items() if rx.search(title)][:3]


def term_news(now=None):
    """Newsy z całego rynku: [{t: tytuł, u: link, s: źródło, l: język, ts, k: tematy, c: spółki}], najnowsze najpierw."""
    from concurrent.futures import ThreadPoolExecutor
    now = now or time.time()

    def one(f):
        try:
            code, raw = rss_get(f[2])
            return f, rss_items(raw) if code == 200 else []
        except Exception:
            return f, []
    with ThreadPoolExecutor(6) as ex:
        got = list(ex.map(one, NEWS_FEEDS))
    rows, seen = [], set()
    for (name, lang, _), items in got:
        for title, link, ts, src in items:
            if name == "Google News":
                title, src = google_split(title, src)
                if not NEWS_PL.search(src or ""):
                    continue
            else:
                src = name
            k = news_key(title)
            if k in seen or not now - 4 * 86400 < ts < now + 900:
                continue
            seen.add(k)
            topics, comp = news_mark(title)
            rows.append({"t": title, "u": link, "s": src[:30], "l": lang, "ts": round(min(ts, now)), "k": topics or None, "c": comp or None})
    ok = {f[0] for f, items in got if items}
    SOURCE_STATUS["newsy_rss"] = f"ok ({len(ok)} z {len({f[0] for f in NEWS_FEEDS})} serwisów)" if ok else "brak"
    rows.sort(key=lambda r: -r["ts"])
    keep, n = [], {"pl": 0, "en": 0}                       # osobny limit dla każdego języka, żeby polskie nie zniknęły w tłumie
    for r in rows:
        n[r["l"]] += 1
        if n[r["l"]] <= {"pl": 60, "en": 110}[r["l"]]:
            keep.append(r)
    return keep


def term_tiles():
    """Kafelki rynku: {klucz: {p, c: zmiana, t: czas}}."""
    inv = {s: k for k, s in TERM_SYMS.items()}
    out = {}
    for x in yahoo_quotes(list(TERM_SYMS.values())):
        k, p, c = inv.get(x.get("symbol")), x.get("regularMarketPrice"), x.get("regularMarketChangePercent")
        if k and p:
            out[k] = {"p": r2(p, 4), "c": r2(c / 100, 5) if c is not None else None, "t": x.get("regularMarketTime")}
    return out


def term_sparks():
    """Ostatnie 30 zamknięć dla kafelków."""
    px, out = download_prices(list(TERM_SYMS.values()), chunk=40, period="3mo", track=False), {}
    for k, s in TERM_SYMS.items():
        c = fut_ok(k, px[s]["Close"].dropna()).tail(30) if s in px else []
        if len(c) >= 10:
            out[k] = [float(f"{x:.5g}") for x in c]
    return out


def term_movers(quotes, n=12):
    """Największe ruchy ostatniej sesji (spółki od 300 mln $, cena od 2 $, obrót od 5 mln $) i mapa 40 największych firm."""
    rows, days = [], {}
    for t, x in quotes.items():
        p, c, v, m, ts = (x.get(k) for k in ("regularMarketPrice", "regularMarketChangePercent", "regularMarketVolume", "marketCap", "regularMarketTime"))
        if not p or c is None or not v or not m or not ts or t in FUNDS or not re.fullmatch(CO_KEY, t):
            continue
        d = dt.datetime.fromtimestamp(ts, dt.timezone.utc).date().isoformat()
        days[d] = days.get(d, 0) + 1
        rows.append({"t": t, "n": sv(x.get("longName") or x.get("shortName"))[:40], "p": r2(p, 4), "c": r2(c / 100, 4), "v": round(p * v), "m": m, "d": d})
    if not rows:
        return None
    day = max(d for d, k in days.items() if k >= max(days.values()) / 20)      # zawieszone spółki mają starą datę
    rows = [r for r in rows if r.pop("d") == day]
    mv = [r for r in rows if r["m"] >= 3e8 and r["p"] >= 2 and r["v"] >= 5e6 and abs(r["c"]) < 3]
    big = sorted(rows, key=lambda r: -r["m"])
    names, top = set(), []
    for r in big:                                          # dwie klasy akcji tej samej firmy (GOOG i GOOGL) liczą się raz
        k = r["n"].split()[0].lower() if r["n"] else r["t"]
        if k not in names:
            names.add(k)
            top.append({"t": r["t"], "c": r["c"], "m": r["m"]})
        if len(top) >= 40:
            break
    return {"d": day, "up": sorted((r for r in mv if r["c"] > 0), key=lambda r: -r["c"])[:n], "dn": sorted((r for r in mv if r["c"] < 0), key=lambda r: r["c"])[:n],
            "act": sorted(mv, key=lambda r: -r["v"])[:n], "big": top, "adv": sum(r["c"] > 0 for r in mv), "dec": sum(r["c"] < 0 for r in mv)}


CO_KEEP, CO_KEEP_TS = set(), [0.0]                         # spółki z naszych zakładek: karta także przy małym obrocie


def co_keep():
    """Spółki ze Skanera, Pump & dump i Głośno dostają kartę w Terminalu bez względu na obrót. Lista odświeżana co pół godziny."""
    if not FB["url"] or time.time() - CO_KEEP_TS[0] < 1800:
        return CO_KEEP
    CO_KEEP_TS[0] = time.time()
    try:
        T = [r.get("ticker") for r in ((LAST_PAYLOAD.get("obj") or load_prev_latest() or {}).get("results") or [])]
        T += [r.get("t") for r in (fb_get("swing/pump/rows") or {}).values()] + [r.get("ticker") for r in (fb_get("swing/buzz/rows") or [])]
        CO_KEEP.update(t for t in T if t and re.fullmatch(r"[A-Z]{1,5}", t) and t not in FUNDS)
    except Exception as e:
        print(f"  ! lista naszych spółek do kart: {e.__class__.__name__}: {str(e)[:100]}")
    return CO_KEEP


def co_rows(quotes):
    """{ticker: notowanie do karty} dla spółek z wystarczającym obrotem i dla tych z naszych zakładek."""
    out = {}
    for t, x in quotes.items():
        p, av = x.get("regularMarketPrice"), x.get("averageDailyVolume3Month") or 0
        if not p or t in FUNDS or not re.fullmatch(CO_KEY, t) or (p * av < TERM_DV and t not in CO_KEEP):
            continue
        g = lambda k, nd=4: r2(x.get(k), nd) if x.get(k) is not None else None
        out[t] = {"n": sv(x.get("longName") or x.get("shortName"))[:60], "p": r2(p, 4), "c": r2(x["regularMarketChangePercent"] / 100, 4) if x.get("regularMarketChangePercent") is not None else None,
                  "t": x.get("regularMarketTime"), "m": x.get("marketCap"), "pe": g("trailingPE", 1), "fpe": g("forwardPE", 1), "pb": g("priceToBook", 1), "hi": g("fiftyTwoWeekHigh"), "lo": g("fiftyTwoWeekLow"),
                  "y": r2(x["fiftyTwoWeekChangePercent"] / 100, 4) if x.get("fiftyTwoWeekChangePercent") is not None else None, "v": x.get("regularMarketVolume"), "av": av,
                  "s50": g("fiftyDayAverage"), "s200": g("twoHundredDayAverage"), "dy": g("dividendYield", 2), "ex": x.get("fullExchangeName")}
    return out


FUND_MODS = ("financialData,defaultKeyStatistics,earnings,assetProfile,recommendationTrend,calendarEvents,summaryDetail,"
             "institutionOwnership,fundOwnership,majorHoldersBreakdown,earningsTrend,insiderTransactions,upgradeDowngradeHistory")


def quote_summary(t):
    """Komplet danych o spółce z Yahoo jednym zapytaniem. Osobna funkcja, żeby dało się ją podmienić w testach."""
    r = yahoo_get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{t}",
                  params={"modules": FUND_MODS, "corsDomain": "finance.yahoo.com", "formatted": "false", "symbol": t})
    return r.json()["quoteSummary"]["result"][0]


def fund_row(x, day):
    """Skrót danych finansowych do karty spółki."""
    f, k, e, s, sd = (x.get(n) or {} for n in ("financialData", "defaultKeyStatistics", "earnings", "assetProfile", "summaryDetail"))
    s = s or x.get("summaryProfile") or {}
    ch, fin = e.get("earningsChart") or {}, e.get("financialsChart") or {}
    cal = (x.get("calendarEvents") or {}).get("earnings") or {}
    q = {}
    for z in fin.get("quarterly") or []:
        q[z.get("date")] = {"q": z.get("date"), "r": z.get("revenue"), "e": z.get("earnings") or None}          # 0 = Yahoo nie ma zysku
    for z in ch.get("quarterly") or []:
        q.setdefault(z.get("date"), {"q": z.get("date")}).update(a=z.get("actual"), x=r2(z.get("estimate"), 3), d=z.get("reportedDate"))
    trend = next((z for z in (x.get("recommendationTrend") or {}).get("trend") or [] if z.get("period") == "0m"), {})
    when = next(iter(cal.get("earningsDate") or []), None)
    about = re.sub(r"\s+", " ", sv(s.get("longBusinessSummary")))
    if len(about) > 700:
        about = about[:700].rsplit(" ", 1)[0] + "…"
    more = fund_more(x)
    return clean({**more, "d": day, "sec": s.get("sector"), "ind": s.get("industry"), "emp": s.get("fullTimeEmployees"), "web": s.get("website"), "land": s.get("country"), "about": about or None,
                  "cur": e.get("financialCurrency") or f.get("financialCurrency"), "rev": f.get("totalRevenue"), "rg": r2(f.get("revenueGrowth"), 4), "gm": r2(f.get("grossMargins"), 4), "pm": r2(f.get("profitMargins"), 4),
                  "fcf": f.get("freeCashflow"), "cash": f.get("totalCash"), "debt": f.get("totalDebt"), "roe": r2(f.get("returnOnEquity"), 4), "beta": r2(k.get("beta"), 2),
                  "sh": r2(k.get("shortPercentOfFloat"), 4), "sr": r2(k.get("shortRatio"), 1), "fl": k.get("floatShares"), "ins": r2(k.get("heldPercentInsiders"), 4), "inst": r2(k.get("heldPercentInstitutions"), 4),
                  "tg": [f.get("targetLowPrice"), f.get("targetMeanPrice"), f.get("targetHighPrice")] if f.get("targetMeanPrice") else None, "na": f.get("numberOfAnalystOpinions"),
                  "rec": [trend.get(n) or 0 for n in ("strongBuy", "buy", "hold", "sell", "strongSell")] if trend else None,
                  "q": sorted((z for z in q.values() if z.get("q")), key=lambda z: (str(z["q"])[2:], str(z["q"])[:2]))[-4:] or None,
                  "ne": {"d": when, "est": 1 if cal.get("isEarningsDateEstimate") else 0, "a": r2(cal.get("earningsAverage"), 3), "r": cal.get("revenueAverage")} if when else None})


def fund_more(x):
    """Właściciele, prognozy, transakcje szefów i zmiany ocen: do okien Opis, Prognozy i Właściciele."""
    raw = lambda v: v.get("raw") if isinstance(v, dict) else v
    rows = lambda n, k: (x.get(n) or {}).get(k) or []
    day = lambda v: dt.datetime.fromtimestamp(raw(v), dt.timezone.utc).date().isoformat() if raw(v) else None
    k, sd, s = x.get("defaultKeyStatistics") or {}, x.get("summaryDetail") or {}, x.get("assetProfile") or {}
    own = lambda n: [[sv(z.get("organization"))[:60], r2(raw(z.get("pctHeld")), 4), raw(z.get("position")), raw(z.get("value")), r2(raw(z.get("pctChange")), 4), day(z.get("reportDate"))] for z in rows(n, "ownershipList")[:10]] or None
    boss = next((o for o in s.get("companyOfficers") or [] if re.search(r"\bCEO\b|Chief Executive", sv(o.get("title")))), {})
    est = []
    for z in rows("earningsTrend", "trend"):
        e, r, t, v = (z.get(n) or {} for n in ("earningsEstimate", "revenueEstimate", "epsTrend", "epsRevisions"))
        if z.get("period") in ("0q", "+1q", "0y", "+1y") and raw(e.get("avg")) is not None:
            est.append({"p": z["period"], "d": z.get("endDate"), "a": r2(raw(e.get("avg")), 3), "lo": r2(raw(e.get("low")), 3), "hi": r2(raw(e.get("high")), 3), "y": r2(raw(e.get("yearAgoEps")), 3), "n": raw(e.get("numberOfAnalysts")),
                        "r": raw(r.get("avg")), "ry": raw(r.get("yearAgoRevenue")), "m": r2(raw(t.get("30daysAgo")), 3), "up": raw(v.get("upLast30days")), "dn": raw(v.get("downLast30days"))})
    ce, up = x.get("calendarEvents") or {}, sorted(rows("upgradeDowngradeHistory", "history"), key=lambda z: -(z.get("epochGradeDate") or 0))
    return {"ceo": sv(boss.get("name"))[:50] or None, "hq": ", ".join(v for v in (sv(s.get("city")), sv(s.get("state"))) if v) or None, "so": k.get("sharesOutstanding"), "ev": k.get("enterpriseValue"),
            "eve": r2(k.get("enterpriseToEbitda"), 1), "evr": r2(k.get("enterpriseToRevenue"), 1), "ps": r2(sd.get("priceToSalesTrailing12Months"), 1), "pb": r2(k.get("priceToBook"), 1), "pay": r2(sd.get("payoutRatio"), 4),
            "xd": day(ce.get("exDividendDate")), "dd": day(ce.get("dividendDate")), "spl": [k["lastSplitFactor"], day(k.get("lastSplitDate"))] if k.get("lastSplitFactor") and k.get("lastSplitDate") else None,
            "hi": own("institutionOwnership"), "hf": own("fundOwnership"), "hn": (x.get("majorHoldersBreakdown") or {}).get("institutionsCount"), "est": est or None,
            "itx": [[day(z.get("startDate")), sv(z.get("filerName")).title()[:40], sv(z.get("filerRelation"))[:40], sv(z.get("transactionText"))[:70], raw(z.get("shares")), raw(z.get("value"))] for z in rows("insiderTransactions", "transactions")[:12]] or None,
            "upg": [[day(z.get("epochGradeDate")), sv(z.get("firm"))[:30], sv(z.get("fromGrade"))[:24], sv(z.get("toGrade"))[:24], sv(z.get("action"))[:6], z.get("currentPriceTarget") or None, z.get("priorPriceTarget") or None] for z in up[:12]] or None}


INS_TX = re.compile(r"purchase at price|acquisition in the public", re.I)          # zakup na giełdzie; przydziały akcji, opcje i darowizny pomijamy
INS_ROLE = ((r"10%", "W"), (r"chief executive|\bceo\b", "P"), (r"chief financial|\bcfo\b", "F"), (r"director", "R"), (r"", "Z"))          # duży udziałowiec, prezes, finanse, rada, reszta zarządu


def ins_buys(r):
    """Zakupy własnych akcji przez osoby z firmy: [[dzień, kto, rola, kwota, cena, 1 = kupno w ofercie]].
    Kilka osób z tą samą ceną tego samego dnia to zwykle sprzedaż akcji przez spółkę (debiut, emisja), a nie zakup na giełdzie."""
    L = [x for x in r.get("itx") or [] if len(x) > 5 and x[0] and x[4] and x[5] and x[5] >= 1000 and sv(x[2]) != "Issuer" and INS_TX.search(sv(x[3]))]          # „Issuer” to skup akcji przez samą spółkę
    P = [(x[0], x[1], "R" if re.match(r"director and ", sv(x[2]), re.I) else next(k for q, k in INS_ROLE if re.search(q, sv(x[2]), re.I)), round(x[5]), r2(x[5] / x[4], 2)) for x in L]
    return [[*x, 1 if len({y[1] for y in P if y[0] == x[0] and y[4] == x[4]}) > 1 else 0] for x in P]


def fund_meta(r):
    """Skrót do filtra spółek: jeden mały węzeł zamiast czytania wszystkich kart."""
    return {"z": ins_buys(r) or None, "s": r.get("sec"), "i": r.get("ind"), "l": r.get("land"), "r": r.get("rev"), "n": round(r["rev"] * r["pm"]) if r.get("rev") and r.get("pm") is not None and r.get("cur") in (None, "USD") else None,
            "u": 1 if r.get("cur") in (None, "USD") else 0, "s2": r.get("spl"), "g": r.get("rg"), "f": r.get("fl"), "b": r.get("beta"), "x": r.get("xd")}


def fund_update(tickers, budget_s, limit=100):
    """Wyniki finansowe do karty: raz na tydzień na spółkę, a po dniu wyników od razu. Zwraca liczbę zapisanych. Pierwsza odmowa Yahoo kończy pracę."""
    from concurrent.futures import ThreadPoolExecutor
    idx = fb_get("swing/fund_idx") or {}                    # {ticker: [dzień pobrania, dzień następnych wyników]}
    day, t0 = now_eastern().date(), time.time()
    old = (day - dt.timedelta(days=FUND_DAYS)).isoformat()
    due = lambda t: not idx.get(t) or len(idx[t]) < 3 or idx[t][2] != FUND_VER or idx[t][0] <= old or (len(idx[t]) > 1 and idx[t][1] and idx[t][0] <= idx[t][1] < day.isoformat())
    todo, done, stop = [t for t in tickers if due(t)][:max(0, limit)], 0, []

    def one(t):
        try:
            return t, None if stop else fund_row(quote_summary(t), day.isoformat())
        except Exception as e:
            if "RateLimit" in e.__class__.__name__ or "429" in str(e):
                stop.append(t)
            return t, None
    for i in range(0, len(todo), 25):
        if time.time() - t0 > budget_s or stop:            # reszta następnym razem
            break
        with ThreadPoolExecutor(2) as ex:
            got = {t: r for t, r in ex.map(one, todo[i:i + 25])}
        ok = {t: r for t, r in got.items() if r}
        time.sleep(1.5)
        if ok and fb_put("swing/fund", ok, critical=False, merge=True):
            new = {t: [r["d"], dt.datetime.fromtimestamp(r["ne"]["d"], dt.timezone.utc).date().isoformat() if r.get("ne") else "", FUND_VER] for t, r in ok.items()}
            fb_put("swing/fmeta", {t: fund_meta(r) for t, r in ok.items()}, critical=False, merge=True)
            fb_put("swing/fund_idx", new, critical=False, merge=True)
            idx.update(new)
            done += len(ok)
    if todo:
        SOURCE_STATUS["wyniki_finansowe"] = f"ok ({done} z {len(todo)} w tym przebiegu)" if done else "zablokowane" if stop else "brak"
    return done


def co_name(name):
    """Nazwa do wyszukiwania newsów: „Micron Technology, Inc. Common Stock” → „Micron Technology”."""
    n = re.split(r",|\s(?:Class [A-C]|Common|Ordinary|American Depositary|ADR|Holdings?|Corporation|Corp|Inc|Incorporated|Company|Co|Ltd|Limited|PLC|Plc|plc|N\.V|S\.A|SE|AG|Group)\b", sv(name))[0].strip(" .&")
    return re.sub(r"\s+(and|&)$", "", " ".join(n.split()[:3]))


def company_news(t, name, big):
    """(newsy spółki, czy serwis nas przyhamował). Duże firmy dostają też polskie nagłówki."""
    q, now, rows, seen, slow = co_name(name) or t, time.time(), [], set(), False
    w = re.findall(r"[A-Za-z0-9.&'-]+", name or "")
    if len(w) > 1 and w[0].lower() in COMMON and CO_SUFFIX.fullmatch(w[1]):      # „BILL” znajduje ustawy, a „BILL Holdings” spółkę
        q = f"{w[0]} {w[1]}"
    asks = [("en", {"q": f'"{q}" stock when:7d', "hl": "en-US", "gl": "US", "ceid": "US:en"})]
    if big:
        asks.append(("pl", {"q": f'"{q.split()[0]}" akcje when:7d', "hl": "pl", "gl": "PL", "ceid": "PL:pl"}))
    for lang, p in asks:
        code, raw = rss_get(GNEWS, p)
        slow |= code == 429
        n = 0
        for title, link, ts, src in sorted(rss_items(raw, 100) if code == 200 else [], key=lambda z: -z[2]):
            title, src = google_split(title, src)
            k = news_key(title)
            if k in seen or ts < now - 8 * 86400 or ts > now + 900 or not about_company(title, t, name):
                continue
            seen.add(k)
            rows.append({"t": title, "u": link, "s": src[:30], "l": lang, "ts": round(min(ts, now))})
            n += 1
            if n >= (12 if lang == "en" else 5):
                break
    return sorted(rows, key=lambda r: -r["ts"]), slow


def cnews_update(want, limit, budget_s=60, max_age=3 * 3600):
    """Newsy do kart: want = [(ticker, nazwa, czy duża)] od najważniejszych. Spokojne tempo, a po odmowie Google przerwa do następnego razu."""
    from concurrent.futures import ThreadPoolExecutor
    idx, now, t0 = fb_get("swing/cnews_idx") or {}, time.time(), time.time()
    todo, out, slow = [w for w in want if now - (idx.get(w[0]) or 0) > max_age][:limit], {}, 0

    def one(w):
        try:
            return w[0], *company_news(*w)
        except Exception:
            return w[0], None, False
    for i in range(0, len(todo), 6):
        if slow >= 2 or time.time() - t0 > budget_s:
            break
        with ThreadPoolExecutor(3) as ex:
            for t, rows, s in ex.map(one, todo[i:i + 6]):
                slow += s
                if rows is not None and not s:
                    out[t] = {"ts": round(now), "r": rows or None}
        time.sleep(0.7)
    if out and fb_put("swing/cnews", out, critical=False, merge=True):
        fb_put("swing/cnews_idx", {t: round(now) for t in out}, critical=False, merge=True)
    if todo:
        SOURCE_STATUS["newsy_spolek"] = f"ok ({len(out)} spółek)" if out else "zablokowane" if slow else "brak"
    return len(out)


def term_update(mode):
    """mode: live (co minutę w sesji), quick, full, ext, closed (przerwa w handlu: kryptowaluty, waluty i newsy)."""
    now = time.time()
    if TERM["d"] is None:
        TERM["d"] = fb_get("swing/term") or {}
        TERM["news_ts"] = max(TERM["news_ts"], TERM["d"].get("news_ts") or 0)
        TERM["mv_ts"] = max(TERM["mv_ts"], (TERM["d"].get("mv") or {}).get("ts") or 0)
        TERM["spark"] = TERM["d"].get("sp_ts") or 0
    d, out = TERM["d"], []
    try:
        q = term_tiles()
        if q:
            d["q"] = {**(d.get("q") or {}), **q}
    except Exception as e:
        print(f"  ! kafelki rynku: {e.__class__.__name__}: {str(e)[:120]}")
    if now - TERM["spark"] > TERM_SPARK_EVERY:
        TERM["spark"] = now
        sp = term_sparks()
        if sp:
            d.update(sp=sp, sp_ts=now)
    for k, x in (d.get("q") or {}).items():                # w dni wolne Yahoo zeruje zmianę (np. VIX): liczymy ją z dwóch ostatnich zamknięć
        s = (d.get("sp") or {}).get(k) or []
        if not x.get("c") and len(s) > 1 and s[-2] and abs(x["p"] / s[-1] - 1) < 1e-3:
            x["c"] = r2(s[-1] / s[-2] - 1, 5)
    if now - TERM["news_ts"] > TERM_NEWS_EVERY - 30:
        TERM["news_ts"] = now
        rows = term_news(now)
        if rows and fb_put("swing/tnews", {"ts": now, "r": rows}, critical=False):
            d["news_ts"] = now
            out.append(f"newsy {len(rows)}")
    def funds(order):                                      # pętla ma wspólny limit, przebieg jednorazowy tylko własny
        n = FUND_MAX.get(mode, 0)
        n = fund_update(order, 100, n if mode in ("full", "closed") else min(n, FUND_RUN - TERM["fund"]))
        TERM["fund"] += n
        return n
    quotes = {}
    if mode == "closed":                                   # noc i weekend: czas na uzupełnienie kart
        out.append(f"wyniki finansowe {funds(sorted(fb_get('swing/term_idx') or {}))}")
        ours = {r["ticker"]: (r.get("name") or "", (r.get("mcap") or 0) >= 2e10) for r in ((load_prev_latest() or {}).get("results") or []) if r.get("ticker")}
        out.append(f"newsy spółek {cnews_update([(t, *v) for t, v in ours.items()], 60, 45)}")          # firmy ogłaszają różne rzeczy także w weekend
    elif (mode != "live" or now - TERM["mv_ts"] > TERM_MV_EVERY - 30):
        quotes = market_quotes(max_age=TERM_MV_EVERY)
        mv = term_movers(quotes) if quotes else None
        if mv:
            TERM["mv_ts"] = now
            d["mv"] = dict(mv, ts=now)
    if quotes and mode in ("quick", "full", "ext"):
        co = co_rows(quotes)
        if len(co) >= 100 or not d.get("n_co"):            # połowa rynku nie odpowiedziała: zostaje poprzedni komplet
            fb_put("swing/co", co, critical=False)
            fb_put("swing/term_idx", {t: r["n"] for t, r in co.items()}, critical=False)
            d["n_co"] = len(co)
        ours = {r["ticker"] for r in ((LAST_PAYLOAD.get("obj") or {}).get("results") or [])} | live_extra()
        mv = d.get("mv") or {}
        hot = [t for t in sorted(ours) if t in co] + [r["t"] for k in ("up", "dn", "act", "big") for r in mv.get(k) or [] if r["t"] in co]
        rest = sorted((t for t in co if t not in ours), key=lambda t: -(co[t]["p"] * co[t]["av"]))
        order = list(dict.fromkeys(hot + rest))
        want = [(t, co[t]["n"], (co[t]["m"] or 0) >= 2e10) for t in order[:500]]
        out.append(f"karty {len(co)}, wyniki finansowe {funds(order)}, newsy spółek {cnews_update(want, {'full': 240, 'ext': 80}.get(mode, 60))}")
    d.update(ts=now, ses=us_session())
    fb_put("swing/term", d, critical=False)
    if out:
        print(f"Terminal: {', '.join(out)} ({time.time() - now:.0f} s).")


def term_safe(mode):
    for name, job in (("Terminal", term_update), ("Terminal Pro", pro_update)):
        try:
            if FB["url"]:
                job(mode)
        except Exception as e:
            print(f"  ! {name} pominięty: {e.__class__.__name__}: {e}")


# ===================== Terminal Pro: filtr spółek, zdarzenia, nastrój, historia =====================
# Wolniejsze dane celowo NIE pochodzą z Yahoo: SEC (sprzedaż, zyski, raporty), FINRA (shorty), Nasdaq i NYSE (wstrzymania), Cboe, Kalshi, alternative.me.
SEC_UA = {"User-Agent": "swing-scanner hobby project", "Accept-Encoding": "gzip, deflate"}
EFTS, FRAMES = "https://efts.sec.gov/LATEST/search-index", "https://data.sec.gov/api/xbrl/frames/us-gaap/{}/USD/{}.json"
PRO = {"m": None, "ts": {}}
PRO_EVERY = {"ev": 3600, "mood": 3600, "short": 12 * 3600, "fin": 20 * 3600, "bench": 20 * 3600, "mk3": 20 * 3600, "cik": 7 * 86400, "docs": 20 * 3600, "nd": 20 * 3600, "an": 20 * 3600, "yld": 20 * 3600, "zak": 20 * 3600, "gro": 20 * 3600, "proba": 156 * 3600}
US_ST = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR".split())
# kod branży SEC (SIC) -> (sektor, branża) nazwami Yahoo; pierwszy pasujący przedział wygrywa
SIC = ((1000, 1099, "Basic Materials", "Other Industrial Metals & Mining"), (1200, 1299, "Energy", "Thermal Coal"), (1311, 1311, "Energy", "Oil & Gas E&P"), (1381, 1389, "Energy", "Oil & Gas Equipment & Services"), (1400, 1499, "Basic Materials", "Building Materials"),
       (1500, 1799, "Industrials", "Engineering & Construction"), (2000, 2111, "Consumer Defensive", "Packaged Foods"), (2200, 2399, "Consumer Cyclical", "Apparel Manufacturing"), (2400, 2599, "Consumer Cyclical", "Furnishings, Fixtures & Appliances"), (2600, 2699, "Consumer Cyclical", "Packaging & Containers"), (2700, 2799, "Communication Services", "Publishing"),
       (2833, 2834, "Healthcare", "Drug Manufacturers"), (2835, 2835, "Healthcare", "Diagnostics & Research"), (2836, 2836, "Healthcare", "Biotechnology"), (2840, 2844, "Consumer Defensive", "Household & Personal Products"), (2800, 2899, "Basic Materials", "Chemicals"), (2900, 2999, "Energy", "Oil & Gas Refining & Marketing"),
       (3300, 3399, "Basic Materials", "Steel"), (3570, 3579, "Technology", "Computer Hardware"), (3660, 3669, "Technology", "Communication Equipment"), (3670, 3673, "Technology", "Electronic Components"), (3674, 3674, "Technology", "Semiconductors"), (3675, 3679, "Technology", "Electronic Components"), (3711, 3711, "Consumer Cyclical", "Auto Manufacturers"), (3714, 3714, "Consumer Cyclical", "Auto Parts"),
       (3720, 3769, "Industrials", "Aerospace & Defense"), (3812, 3812, "Industrials", "Aerospace & Defense"), (3820, 3829, "Technology", "Scientific & Technical Instruments"), (3840, 3851, "Healthcare", "Medical Devices"), (3000, 3999, "Industrials", "Specialty Industrial Machinery"), (4000, 4799, "Industrials", "Transportation"), (4800, 4899, "Communication Services", "Telecom Services"),
       (4950, 4959, "Industrials", "Waste Management"), (4900, 4999, "Utilities", "Utilities"), (5120, 5122, "Healthcare", "Medical Distribution"), (5140, 5149, "Consumer Defensive", "Food Distribution"), (5400, 5499, "Consumer Defensive", "Grocery Stores"), (5912, 5912, "Healthcare", "Pharmaceutical Retailers"), (5000, 5199, "Industrials", "Industrial Distribution"), (5200, 5999, "Consumer Cyclical", "Specialty Retail"),
       (6000, 6099, "Financial Services", "Banks"), (6100, 6199, "Financial Services", "Credit Services"), (6200, 6299, "Financial Services", "Capital Markets"), (6300, 6499, "Financial Services", "Insurance"), (6500, 6599, "Real Estate", "Real Estate Services"), (6770, 6770, "Financial Services", "Shell Companies"), (6798, 6798, "Real Estate", "REIT"), (6000, 6799, "Financial Services", "Asset Management"),
       (7000, 7099, "Consumer Cyclical", "Lodging"), (7310, 7319, "Communication Services", "Advertising Agencies"), (7370, 7379, "Technology", "Software"), (7800, 7999, "Communication Services", "Entertainment"), (8000, 8099, "Healthcare", "Medical Care Facilities"), (8200, 8299, "Consumer Defensive", "Education & Training Services"), (8731, 8734, "Healthcare", "Diagnostics & Research"), (7000, 8999, "Industrials", "Specialty Business Services"))


def sec_get(url, params=None):
    """Zapytanie do otwartych danych SEC w spokojnym tempie (SEC pozwala na 10 na sekundę)."""
    for i in range(4):                                      # wyszukiwarka SEC co jakiś czas zwraca błąd 500, po chwili działa
        time.sleep(0.13 + 1.5 * i)
        r = requests.get(url, params=params, headers=SEC_UA, timeout=40)
        if r.status_code < 500:
            break
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def efts_all(forms, start, end, cap=2000, q=None):
    """Wszystkie dokumenty danego typu z wyszukiwarki SEC, po 100 na stronę."""
    out, n = [], 0
    while n < cap:
        h = (sec_get(EFTS, {"forms": forms, "dateRange": "custom", "startdt": start, "enddt": end, "from": n, **({"q": q} if q else {})}) or {}).get("hits") or {}
        got = h.get("hits") or []
        out += got
        n += 100
        if len(got) < 100 or n >= ((h.get("total") or {}).get("value") or 0):
            break
    return out


def efts_many(asks, forms, cap, threads=1):
    """Wiele pytań do wyszukiwarki SEC: [(od, do, zapytanie)] -> wyniki w tej samej kolejności. Nieudane ponawiamy na końcu, po przerwie,
    żeby jeden chwilowy błąd serwera nie przekreślił całej partii. Gdy dalej nie działa, wyjątek: lepiej spróbować później niż zapisać dane z dziurą."""
    from concurrent.futures import ThreadPoolExecutor
    out, todo = {}, list(range(len(asks)))

    def one(i):
        a, b, q = asks[i]
        try:
            return i, efts_all(forms, a, b, cap, q)
        except requests.RequestException as e:
            return i, e
    for wait in (0, 20, 60):
        if wait and todo:
            time.sleep(wait)
        with ThreadPoolExecutor(threads) as ex:
            got = dict(ex.map(one, todo))
        out.update(got)
        todo = [i for i in todo if isinstance(got[i], Exception)]
        if len(todo) > max(10, len(asks) // 3):             # serwis leży: nie męczymy go kolejnymi próbami
            break
    if todo:
        raise out[todo[0]]
    return [out[i] for i in range(len(asks))]


def sec_who(name):
    """„NVIDIA CORP  (NVDA)  (CIK 0001045810)” -> (["NVDA"], 1045810)"""
    m = re.search(r"\(CIK (\d+)\)", name or "")
    t = re.search(r"\(([A-Z0-9.,\- ]+)\)\s+\(CIK", name or "")
    return [x.strip().replace(".", "-") for x in t[1].split(",")] if t else [], int(m[1]) if m else None


def pro_cik():
    """{ticker: [CIK, SIC, stan albo kraj siedziby]} z raportów okresowych; raz na tydzień."""
    end, out = now_eastern().date(), {}
    spans = [("10-Q", a, b) for a, b in ((130, 98), (97, 65), (64, 32), (31, 0))] + [("10-K,20-F,40-F", a, b) for a, b in ((400, 320), (319, 290), (289, 260), (259, 130), (129, 0))]
    for forms, a, b in spans:
        try:
            got = efts_all(forms, (end - dt.timedelta(days=a)).isoformat(), (end - dt.timedelta(days=b)).isoformat(), 6000)
        except Exception as e:                             # jedno okno dat mniej: resztę i tak mamy, a brakujące spółki zostają z poprzedniego razu
            print(f"  ! lista spółek SEC ({forms}, {a} dni temu): {e.__class__.__name__}")
            got = []
        for x in got:
            z = x.get("_source") or {}
            for i, name in enumerate(z.get("display_names") or []):
                T, cik = sec_who(name)
                sic, loc = (((z.get(k) or []) + [None] * 9)[i] for k in ("sics", "biz_locations"))
                for t in T:
                    if cik and re.fullmatch(CO_KEY, t):
                        out[t] = [cik, int(sic) if str(sic or "").isdigit() else 0, sv(loc)[-2:] if loc else ""]
    return {**(PRO["m"].get("cik") or {}), **out} if len(out) > 500 else None


REV_TAGS = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "RevenueFromContractWithCustomerIncludingAssessedTax", "RevenuesNetOfInterestExpense")


def ttm(A, Q, y, q):
    """Suma z ostatnich 4 kwartałów do końca kwartału q roku y: pełny rok + nowe kwartały − te same sprzed roku. A = {rok: kwota}, Q = {(rok, kw.): kwota}."""
    small = lambda a, L: sum(abs(v) for v in L if v is not None) > 50 * abs(a) > 0          # rok wpisany w tysiącach albo milionach (tak bywa w dokumentach na walne zgromadzenie)
    if q == 4:
        return None if A.get(y) is None or small(A[y], [Q.get((y, i)) for i in (1, 2, 3)]) else A[y]
    new, old = [Q.get((y, i)) for i in range(1, q + 1)], [Q.get((y - 1, i)) for i in range(1, q + 1)]
    if A.get(y - 1) is None or None in new or None in old or small(A[y - 1], old):
        return None
    return A[y - 1] + sum(new) - sum(old)


def pro_fin(day):
    """{CIK: [sprzedaż z 4 kwartałów, zysk z 4 kwartałów, sprzedaż kwartału r/r, koniec okresu]} dla wszystkich spółek naraz (ramki XBRL SEC)."""
    y, q = day.year, (day.month - 1) // 3 + 1
    ends = []
    for _ in range(4):                                      # cztery ostatnie zakończone kwartały, od najnowszego
        y, q = (y - 1, 4) if q == 1 else (y, q - 1)
        ends.append((y, q))
    Y = {e[0] for e in ends}
    years, quarters = sorted(Y | {v - 1 for v in Y}), sorted({(v - d, i) for v, n in ends for i in range(1, min(n, 3) + 1) for d in (0, 1)})

    def load(tag):
        A, Q = {}, {}
        for v in years:
            for x in (sec_get(FRAMES.format(tag, f"CY{v}")) or {}).get("data") or []:
                A.setdefault(x["cik"], {})[v] = x["val"]
        for v, i in quarters:
            for x in (sec_get(FRAMES.format(tag, f"CY{v}Q{i}")) or {}).get("data") or []:
                Q.setdefault(x["cik"], {})[(v, i)] = x["val"]
        return A, Q
    best = {}

    def merge(tag, k):
        A, Q = load(tag)
        for c in set(A) | set(Q):
            for n, (v, i) in enumerate(ends):
                x = ttm(A.get(c, {}), Q.get(c, {}), v, i)
                if x is not None:
                    a, b = Q.get(c, {}).get((v, i)), Q.get(c, {}).get((v - 1, i))
                    cur = best.setdefault(c, {}).get(k)
                    if not cur or (n, -abs(x)) < (cur[0], -abs(cur[1])):       # świeższy okres, a przy tym samym pełniejsza kwota
                        best[c][k] = (n, x, r2(a / b - 1, 4) if a and b and b > 0 else None, f"{v}Q{i}")
                    break
    for tag in REV_TAGS:
        merge(tag, "r")
    merge("NetIncomeLoss", "n")
    merge("ProfitLoss", "p")
    none = (9, None, None, None)
    return {c: [b.get("r", none)[1], (b.get("n") or b.get("p") or none)[1], b.get("r", none)[2], (b.get("r") or b.get("n") or b.get("p"))[3]] for c, b in best.items()}


def pro_short(day):
    """{ticker: [akcje sprzedane na krótko, dni na odkupienie, zmiana od poprzedniego raportu, udział shortów w obrocie dnia]}. Źródło: FINRA."""
    out, when = {}, None
    y, m, cand = day.year, day.month, []
    for _ in range(3):                                      # raporty są na połowę i koniec miesiąca, z ok. dwutygodniowym opóźnieniem
        for d in (dt.date(y + m // 12, m % 12 + 1, 1) - dt.timedelta(days=1), dt.date(y, m, 15)):
            while d.weekday() > 4:
                d -= dt.timedelta(days=1)
            cand.append(d)
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    for d in (x for c in cand for x in (c, c - dt.timedelta(days=1)) if x < day):
        rows, n = [], 0
        while n < 40000:
            r = requests.post("https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest", headers={**SEC_UA, "Accept": "application/json"}, timeout=60,
                              json={"limit": 5000, "offset": n, "compareFilters": [{"fieldName": "settlementDate", "fieldValue": d.isoformat(), "compareType": "EQUAL"}]})
            got = r.json() if r.status_code == 200 and r.content else []
            rows += got
            n += 5000
            if len(got) < 5000:
                break
        if rows:
            when = d.isoformat()
            out = {x["symbolCode"]: [x.get("currentShortPositionQuantity"), x.get("daysToCoverQuantity"), r2(x["changePercent"] / 100, 4) if x.get("changePercent") is not None else None, None] for x in rows if x.get("symbolCode") in EXCH}
            break
    vol = None
    for i in range(6):
        d = day - dt.timedelta(days=i)
        r = requests.get(f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{d:%Y%m%d}.txt", headers=SEC_UA, timeout=40)
        if r.status_code == 200 and "|" in r.text:
            vol = d.isoformat()
            for ln in r.text.splitlines()[1:]:
                z = ln.split("|")
                if len(z) >= 5 and z[1] in EXCH and float(z[4] or 0) > 0:
                    out.setdefault(z[1], [None] * 4)[3] = r2(float(z[2]) / float(z[4]), 3)
            break
    return {"d": when, "v": vol, "r": out}


# punkt raportu 8-K -> (rodzaj zdarzenia, opis)
ITEMS = {"1.03": ("bankr", "wniosek o upadłość"), "3.01": ("giełda", "możliwe wykreślenie z giełdy"), "4.02": ("uwaga", "wcześniejsze wyniki są do poprawy"), "1.05": ("uwaga", "atak hakerski"), "5.01": ("fuzja", "zmiana właściciela kontrolującego"), "2.01": ("fuzja", "zakończone przejęcie albo sprzedaż majątku"),
         "2.05": ("uwaga", "restrukturyzacja, zwykle zwolnienia"), "2.06": ("uwaga", "odpis wartości majątku"), "3.02": ("emisja", "sprzedaż akcji poza giełdą"), "5.02": ("zarząd", "zmiana w zarządzie lub radzie"), "1.01": ("umowa", "nowa ważna umowa"), "1.02": ("umowa", "zerwana ważna umowa")}
FORMS = {"424B5": ("emisja", "sprzedaje nowe akcje lub obligacje"), "S-3": ("emisja", "rejestruje papiery do sprzedaży"), "S-3ASR": ("emisja", "rejestruje papiery do sprzedaży"), "S-1": ("emisja", "rejestruje papiery do sprzedaży"), "25-NSE": ("giełda", "jeden z papierów schodzi z giełdy, często obligacja"), "SC TO-T": ("fuzja", "oferta odkupu akcji"), "DEFM14A": ("fuzja", "akcjonariusze zagłosują nad fuzją"),
         "PREM14A": ("fuzja", "wstępne dokumenty fuzji"), "SCHEDULE 13D": ("udziałowiec", "nowy duży udziałowiec z planem wpływu na spółkę")}
HALT = {"T1": "czeka na ważny komunikat", "T2": "komunikat już wyszedł", "T3": "komunikat już wyszedł, wznowienie", "T5": "gwałtowny ruch ceny", "LUDP": "gwałtowny ruch ceny", "LUDS": "gwałtowny ruch ceny", "M": "gwałtowny ruch ceny", "T6": "nietypowy handel", "T8": "nietypowy handel funduszem", "T12": "giełda czeka na wyjaśnienia spółki", "H4": "nie spełnia wymogów giełdy", "H9": "brak aktualnych raportów", "H10": "wstrzymanie przez SEC", "H11": "decyzja regulatora", "D": "wykreślona z giełdy"}


def ev_sec(start, end):
    """Zdarzenia z raportów do SEC: [rodzaj, ticker, dzień, opis, adres]."""
    out, seen, bad = [], set(), 0
    for forms in ("8-K", "424B5,S-3,S-3ASR,S-1", "25-NSE", "SC TO-T,DEFM14A,PREM14A", "SCHEDULE 13D"):
        try:
            got = efts_all(forms, start, end, 4000)
        except Exception as e:
            bad += 1
            print(f"  ! raporty SEC {forms}: {e.__class__.__name__}")
            continue
        for x in got:
            z = x.get("_source") or {}
            who = [w for w in map(sec_who, z.get("display_names") or []) if w[0]]
            t = next((t for w in who for t in w[0] if t in EXCH and t not in FUNDS), None)
            form, (adsh, _, doc) = sv(z.get("form")), sv(x.get("_id")).partition(":")
            if not t or not doc:
                continue
            kinds = [ITEMS[i] for i in ITEMS if i in (z.get("items") or [])][:1] if form == "8-K" else [FORMS[form]] if form in FORMS else []
            for k, d in kinds:
                if (t, z.get("file_date"), d) not in seen:
                    seen.add((t, z.get("file_date"), d))
                    out.append([k, t, z.get("file_date"), d, f"https://www.sec.gov/Archives/edgar/data/{who[0][1]}/{adsh.replace('-', '')}/{doc}"])
    if bad == 5:
        raise ConnectionError("SEC nie odpowiada")
    return out, not bad


def ev_halts():
    """Wstrzymane notowania: Nasdaq (cały rynek, dziś i trwające) oraz NYSE."""
    import csv
    import io
    import xml.etree.ElementTree as ET
    out = {}
    r = requests.get("https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts", headers=SEC_UA, timeout=25)
    r.raise_for_status()
    ns = "{http://www.nasdaqtrader.com/}"
    for it in ET.fromstring(r.content.decode("utf-8-sig").strip()).iter("item"):
        g = lambda k: sv(it.findtext(ns + k)).strip()
        t, d = g("IssueSymbol"), g("HaltDate")
        if t in EXCH and t not in FUNDS and re.fullmatch(r"\d\d/\d\d/\d{4}", d):
            code, back = g("ReasonCode"), g("ResumptionTradeTime")
            out[t] = ["halt", t, f"{d[6:]}-{d[:2]}-{d[3:5]}", f"{g('HaltTime')[:5]}: {HALT.get(code, 'powód: ' + code)}" + (f", wznowienie {back[:5]}" if back else ""), "https://www.nasdaqtrader.com/trader.aspx?id=TradeHalts"]
    try:
        r = requests.get("https://www.nyse.com/api/trade-halts/current/download", headers=SEC_UA, timeout=25)
        for x in csv.DictReader(io.StringIO(r.text)):
            t = sv(x.get("Symbol")).strip()
            if t in EXCH and t not in FUNDS and t not in out:
                why = {"News pending": "czeka na ważny komunikat", "News released": "komunikat już wyszedł", "Regulatory Concern": "zastrzeżenia regulatora", "LULD pause": "gwałtowny ruch ceny"}.get(sv(x.get("Reason")).strip(), sv(x.get("Reason"))[:60])
                out[t] = ["halt", t, sv(x.get("Halt Date")), f"{sv(x.get('Halt Time'))[:5]}: {why}" + (f", wznowienie {sv(x.get('NYSE Resume Time'))[:5]}" if x.get("NYSE Resume Time") else ""), "https://www.nyse.com/trade-halt"]
    except Exception as e:
        print(f"  ! wstrzymania NYSE: {e.__class__.__name__}")
    return list(out.values())


def ev_calendars(day):
    """Splity i debiuty na najbliższe tygodnie."""
    import yfinance as yf
    iso = lambda v: str(v)[:10] if v is not None and str(v) != "NaT" else ""
    out, cal = [], yf.Calendars(start=(day - dt.timedelta(days=5)).isoformat(), end=(day + dt.timedelta(days=28)).isoformat())
    for off in (0, 100, 200, 300):
        df = cal.get_splits_calendar(limit=100, offset=off)
        for t, x in ([] if df is None else df.iterrows()):
            a, b = x.get("Old Share Worth"), x.get("Share Worth")
            if t in EXCH and t not in FUNDS and a and b:
                out.append(["split", t, iso(x.get("Payable On")), f"łączy {a:g} {'akcje' if a % 10 in (2, 3, 4) and a % 100 not in (12, 13, 14) else 'akcji'} w {b:g}" if a > b else f"dzieli {a:g} akcję na {b:g}", ""])
        if df is None or len(df) < 100:
            break
    df = cal.get_ipo_info_calendar(limit=100)
    for t, x in ([] if df is None else df.iterrows()):
        n = sv(x.get("Company"))
        if t and sv(x.get("Exchange")).startswith(("NYSE", "Nasdaq", "NMS", "NYQ", "NCM", "NGM", "ASE", "NYS")) and not re.search(r"\bETF\b|Fund|Acquisition|\bTrust\b", n):
            p = x.get("Price")
            out.append(["debiut", sv(t), iso(x.get("Filing Date") if not iso(x.get("Date")) else x.get("Date")), n[:50] + (f", cena {p:g} $" if isinstance(p, (int, float)) and p == p and p > 0 else ""), ""])
    return out


def ev_economy(start, end):
    """Dane z gospodarki USA. Yahoo podaje kraje razem, setkami i od końca (ok. 50 na dobę), więc trzeba przejść wszystkie strony."""
    import yfinance as yf
    cal, eco = yf.Calendars(start=start.isoformat(), end=end.isoformat()), []
    for off in range(0, 1500, 100):
        df = cal.get_economic_events_calendar(limit=100, offset=off)
        for n, x in ([] if df is None else df.reset_index().iterrows()):
            if x.get("Region") == "US":
                f = lambda k: sv(x.get(k)) if x.get(k) == x.get(k) else ""
                eco.append([str(x.get("Event Time")).replace(" ", "T")[:16], sv(x.get("Event"))[:60], f("For")[:10], f("Actual"), f("Expected"), f("Last")])
        if df is None or len(df) < 100:
            break
    return eco


def pro_events(day):
    """swing/ev: dokładamy nowe zdarzenia do zapisanych z ostatnich dwóch tygodni. Każde źródło osobno: awaria jednego nie kasuje reszty."""
    old = json.loads((fb_get("swing/ev") or {}).get("j") or "{}")
    keep, last = (day - dt.timedelta(days=14)).isoformat(), old.get("sec")
    new = {"sec": last, "rows": [], "eco": old.get("eco") or [], "et": old.get("et") or 0, "sho": old.get("sho") or []}
    prev, bad = old.get("rows") or [], []

    def part(name, kinds, job):
        try:
            got = job()
        except Exception as e:
            bad.append(name)
            print(f"  ! zdarzenia {name}: {e.__class__.__name__}: {str(e)[:120]}")
            got = [r for r in prev if r[0] in kinds]
        new["rows"] += got
    sk = {k for k, _ in [*ITEMS.values(), *FORMS.values()]}

    def sec():
        start = max(keep, (dt.date.fromisoformat(last) - dt.timedelta(days=3)).isoformat()) if last else keep
        got, full = ev_sec(start, day.isoformat())
        if full:
            new["sec"] = day.isoformat()
        return got + [r for r in prev if r[0] in sk and (r[2] < start or not full)]
    part("SEC", sk, sec)
    part("wstrzymania", {"halt"}, ev_halts)

    part("kalendarze", {"split", "debiut"}, lambda: ev_calendars(day))

    def eco():                                              # dwa razy na dobę dwa tygodnie naprzód, poza tym tylko wczoraj i dziś (po odczyty)
        full = time.time() - new["et"] > 12 * 3600
        a, b = day - dt.timedelta(days=1), day + dt.timedelta(days=14 if full else 2)
        got = ev_economy(a, b)
        if got:
            far = max(x[0] for x in got)
            new["eco"] = sorted([x for x in new["eco"] if not min(y[0] for y in got) <= x[0] <= far and x[0][:10] >= a.isoformat()] + got)[:400]
            new["et"] = time.time() if full else new["et"]
        return []
    part("gospodarka", set(), eco)
    for i in range(1, 6):                                   # lista Reg SHO: spółki, w których sprzedający nie dostarczyli akcji na czas
        try:
            r = requests.get(f"https://www.nasdaqtrader.com/dynamic/symdir/regsho/nasdaqth{day - dt.timedelta(days=i):%Y%m%d}.txt", headers=SEC_UA, timeout=20)
            if r.status_code == 200 and r.text.startswith("Symbol"):
                new["sho"] = sorted(t for t in (ln.split("|")[0] for ln in r.text.splitlines()[1:]) if t in EXCH and t not in FUNDS)
                break
        except Exception:
            break
    new["rows"] = sorted((r for r in {(r[0], r[1], r[2], r[3]): r for r in new["rows"]}.values() if r[2] and r[2] >= keep), key=lambda r: r[2], reverse=True)[:2500]
    fb_put("swing/ev", {"ts": time.time(), "j": json.dumps(new, ensure_ascii=False, separators=(",", ":"))}, critical=False)
    SOURCE_STATUS["zdarzenia"] = "ok" if not bad else "brak: " + ", ".join(bad)
    return len(new["rows"])


def pro_mood(day):
    """Nastrój: opcje (Cboe), krypto (alternative.me), szanse na ruch stóp (Kalshi). Czego nie ma, zostaje z poprzedniego razu."""
    d = {}

    def cboe():
        for i in range(6):
            x = day - dt.timedelta(days=i)
            r = requests.get(f"https://cdn.cboe.com/data/us/options/market_statistics/daily/{x.isoformat()}_daily_options", headers=SEC_UA, timeout=20)
            if r.status_code == 200:
                z = {v["name"]: float(v["value"]) for v in r.json().get("ratios") or []}
                pick = lambda *w: next((v for k, v in z.items() if all(p in k.upper() for p in w)), None)
                d.update(pc=pick("TOTAL"), pce=pick("EQUITY"), pcd=x.isoformat())
                return

    def crypto():
        z = requests.get("https://api.alternative.me/fng/?limit=30", headers=SEC_UA, timeout=20).json()["data"]
        d.update(fg=int(z[0]["value"]), fgh=[int(v["value"]) for v in z][::-1])

    def fed():
        m = requests.get("https://api.elections.kalshi.com/trade-api/v2/markets", params={"series_ticker": "KXFEDDECISION", "status": "open", "limit": 200}, headers=SEC_UA, timeout=20).json()["markets"]
        first = min(x["close_time"] for x in m)
        d["fed"] = {"d": first[:10], "r": sorted(([x["yes_sub_title"], r2((float(x["yes_bid_dollars"]) + float(x["yes_ask_dollars"])) / 2, 3)] for x in m if x["close_time"] == first), key=lambda v: -v[1])}
    for name, job in (("Cboe", cboe), ("krypto", crypto), ("Kalshi", fed)):
        try:
            job()
        except Exception as e:
            print(f"  ! nastrój {name}: {e.__class__.__name__}: {str(e)[:100]}")
    if d:
        fb_put("swing/mood", {**d, "ts": time.time()}, critical=False, merge=True)
    return len(d)


def sic_of(n):
    return next((x[2:] for x in SIC if x[0] <= n <= x[1]), ("", ""))


PRO_SH = {}


def fin_pick(fin, f, old):
    """Sprzedaż, zysk, wzrost i okres do filtra spółek: z SEC, a z Yahoo wtedy, gdy SEC nie ma danych, ma sprzed roku albo w złej skali."""
    rv, ni, g, fq = fin or [None] * 4
    if not f.get("u"):                                      # Yahoo podaje w obcej walucie: tych kwot nie porównujemy
        return rv, ni if ni is not None else f.get("n") or None, g if g is not None else f.get("g"), fq
    r, n = f.get("r"), f.get("n") or None                   # zysk 0 z Yahoo znaczy „brak danych”
    if r and fq and fq <= old:
        return r, n if n is not None else ni if rv and .5 < r / rv < 2 else None, f.get("g"), None
    if r and (rv is None or rv < r / 3):                    # ramki SEC nie mają wszystkich nazw pozycji (np. banki)
        rv = r
    if ni and n and (abs(ni) < abs(n) / 30 and abs(ni) < .005 * (rv or 0) or abs(ni) > 30 * abs(n) and abs(ni) > 3 * abs(rv or 0)):
        ni = n
    return rv, ni if ni is not None else n, g if g is not None else f.get("g"), fq


def pro_table(quotes):
    """swing/scr: cały rynek kolumnami (filtr, mapa, ruchy, listy). Tekst JSON, bo baza gubi puste pola w tablicach."""
    m = PRO["m"]
    meta, cik, fin, sh = (m.get(k) or {} for k in ("meta", "cik", "fin", "short"))
    S, I, L, C = {}, {}, {}, {k: [] for k in "t n s i l m pe fp pb y hi lo a5 a2 dy av r e g fq ed si dc sg sv b x".split()}
    ix = lambda D, v: D.setdefault(v, len(D)) if v else None
    day = now_eastern().date()
    old = f"{day.year - 1}Q{(day.month - 1) // 3 + 1}"       # ten sam kwartał rok temu: takie dane są już o rok stare
    for t, x in sorted(co_rows(quotes).items()):
        q, f, (ck, sic, loc) = quotes[t], meta.get(t) or {}, cik.get(t) or [None, 0, ""]
        rv, ni, g, fq = fin_pick(fin.get(str(ck)), f, old)
        s, i = sic_of(sic)
        z = (sh.get("r") or {}).get(t) or [None] * 4
        fl = f.get("f") or q.get("sharesOutstanding")
        si = r2(z[0] / fl, 4) if z[0] and fl else None
        if si and si > .6:                                  # ponad 60% to zwykle zła liczba akcji w obrocie (po splicie, po debiucie): decyduje odsetek z Yahoo
            if t not in PRO_SH:
                PRO_SH[t] = fb_get(f"swing/fund/{t}/sh")
            si = PRO_SH[t] if PRO_SH[t] and PRO_SH[t] <= 1 else None
        ed = quote_earn(q, day.isoformat())
        for k, v in zip(C, (t, x["n"], ix(S, f.get("s") or s), ix(I, f.get("i") or i), ix(L, f.get("l") or ("United States" if loc in US_ST else None)), x["m"], x["pe"], x["fpe"], x["pb"], x["y"], x["hi"], x["lo"], x["s50"], x["s200"], x["dy"], x["av"],
                            rv, ni, g, fq, ed,
                            si, z[1], z[2], z[3], f.get("b"), f.get("x"))):
            C[k].append(v)
    if len(C["t"]) < 100:
        return 0
    body = {"S": list(S), "I": list(I), "L": list(L), "sd": sh.get("d"), "sv": sh.get("v"), "c": C}
    fb_put("swing/scr", {"ts": time.time(), "j": json.dumps(clean(body), ensure_ascii=False, separators=(",", ":"))}, critical=False)
    return len(C["t"])


def pro_prices(quotes):
    """swing/scrp: same ceny do tabeli rynku, co kilka minut w czasie sesji."""
    co = co_rows(quotes)
    if len(co) < 100:
        return
    T = sorted(co)
    g = lambda t, k: r2(quotes[t].get(k), 4) if quotes[t].get(k) else None
    body = {"t": T, "p": [co[t]["p"] for t in T], "c": [co[t]["c"] for t in T], "v": [co[t]["v"] for t in T], "b": [g(t, "bid") for t in T], "a": [g(t, "ask") for t in T], "q": max(co[t]["t"] or 0 for t in T)}
    fb_put("swing/scrp", {"ts": time.time(), "j": json.dumps(clean(body), separators=(",", ":"))}, critical=False)


BENCH = ("SPY", "QQQ", "IWM", "DIA", "GLD", "USO", "TLT", "BTC-USD", "XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC", "SMH", "XBI")


def pro_hist(tickers, limit):
    """swing/hist/T: 5 lat po tygodniu i cała historia po miesiącu. Raz na miesiąc na spółkę, w przerwie w handlu."""
    idx, day = fb_get("swing/hist_idx") or {}, now_eastern().date()
    old = (day - dt.timedelta(days=30)).isoformat()
    todo = [t for t in tickers if (idx.get(t) or "") <= old][:limit]
    if not todo:
        return 0
    out = {}
    for k, period, step in (("w", "5y", "1wk"), ("m", "max", "1mo")):
        for i in range(0, len(todo), 100):
            data = yf_download_bars(todo[i:i + 100], period, step)
            if data is None or data.empty:
                continue
            if not isinstance(data.columns, pd.MultiIndex):
                data = pd.concat({todo[i]: data}, axis=1)
            for t in set(todo[i:i + 100]) & set(data.columns.get_level_values(0)):
                df = data[t].dropna(subset=["Open", "High", "Low", "Close"])
                if len(df) > 1:
                    out.setdefault(t, {})[k] = _bars(df, [int(f"{x:%Y%m%d}") for x in df.index])
            time.sleep(1)
    if out:
        for i in range(0, len(out), 100):
            part = {t: out[t] for t in list(out)[i:i + 100]}
            if fb_put("swing/hist", part, critical=False, merge=True):
                fb_put("swing/hist_idx", {t: day.isoformat() for t in part}, critical=False, merge=True)
    return len(out)


# pozycja -> nazwy w XBRL (US GAAP, a dalej IFRS dla spółek zagranicznych), od najczęstszej
FACTS = {
    "rev": (*REV_TAGS, "SalesRevenueNet", "Revenue"), "cogs": ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfSales"), "gp": ("GrossProfit",), "rd": ("ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost"),
    "sga": ("SellingGeneralAndAdministrativeExpense", "GeneralAndAdministrativeExpense"), "op": ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities"), "int": ("InterestExpense", "InterestExpenseNonoperating", "FinanceCosts"), "tax": ("IncomeTaxExpenseBenefit", "IncomeTaxExpenseContinuingOperations"),
    "ni": ("NetIncomeLoss", "ProfitLossAttributableToOwnersOfParent", "ProfitLoss"), "eps": ("EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted", "DilutedEarningsLossPerShare", "EarningsPerShareBasic"), "sh": ("WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfShareOutstandingBasicAndDiluted", "AdjustedWeightedAverageShares"),
    "as": ("Assets",), "ca": ("AssetsCurrent", "CurrentAssets"), "cash": ("CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "CashAndCashEquivalents"), "sti": ("ShortTermInvestments", "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"), "ar": ("AccountsReceivableNetCurrent", "ReceivablesNetCurrent", "TradeAndOtherCurrentReceivables"), "inv": ("InventoryNet", "Inventories"),
    "ppe": ("PropertyPlantAndEquipmentNet", "PropertyPlantAndEquipment"), "gw": ("Goodwill",), "li": ("Liabilities",), "cl": ("LiabilitiesCurrent", "CurrentLiabilities"), "ap": ("AccountsPayableCurrent", "AccountsPayableAndAccruedLiabilitiesCurrent"), "std": ("DebtCurrent", "LongTermDebtCurrent", "ShortTermBorrowings"), "ltd": ("LongTermDebtNoncurrent", "LongTermDebt", "ConvertibleNotesPayableNoncurrent"), "eq": ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "EquityAttributableToOwnersOfParent", "Equity"), "re": ("RetainedEarningsAccumulatedDeficit", "RetainedEarnings"),
    "cfo": ("NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations", "CashFlowsFromUsedInOperatingActivities"), "capex": ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"), "cfi": ("NetCashProvidedByUsedInInvestingActivities", "CashFlowsFromUsedInInvestingActivities"), "cff": ("NetCashProvidedByUsedInFinancingActivities", "CashFlowsFromUsedInFinancingActivities"),
    "iss": ("ProceedsFromIssuanceOfCommonStock", "ProceedsFromIssuingShares"), "bb": ("PaymentsForRepurchaseOfCommonStock", "PaymentsToAcquireOrRedeemEntitysShares"), "div": ("PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "DividendsPaidClassifiedAsFinancingActivities")}
POINT = {"as", "ca", "cash", "sti", "ar", "inv", "ppe", "gw", "li", "cl", "ap", "std", "ltd", "eq", "re"}          # stan na dzień, reszta to kwoty za okres


def fact_series(units, point, cut=None, avg=False):
    """(kwartały, lata) {koniec okresu: kwota} z listy zgłoszeń. Czwartego kwartału i kwartałów przepływów spółki nie podają: liczymy je z różnicy sum narastających.
    avg: liczba akcji to średnia z okresu, a nie suma, więc kwartał wychodzi z różnicy średnich ważonych.
    cut = (dzień splitu, dzielnik): zysk na akcję z raportów sprzed splitu przeliczamy na dzisiejsze akcje."""
    D = {}
    for x in units:
        k = (x.get("start"), x["end"])
        v = x["val"] / cut[1] if cut and x.get("filed", "") < cut[0] else x["val"]
        if not point and not x.get("start"):
            continue
        if k in D and v and D[k][0]:                        # pomyłka spółki: ta sama kwota raz w dolarach, raz w tysiącach. Prawdziwa jest większa
            if abs(D[k][0]) > 500 * abs(v):
                continue
            if abs(v) > 500 * abs(D[k][0]):
                D[k] = (v, x.get("filed", ""))
                continue
        if k not in D or x.get("filed", "") >= D[k][1]:
            D[k] = (v, x.get("filed", ""))
    if point:
        return {e: v[0] for (_, e), v in D.items()}, None
    days = lambda a, b: (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days
    q, y, chain = {}, {}, {}
    for (a, e), (v, _) in D.items():
        n = days(a, e)
        if 75 <= n <= 105:
            q[e] = v
        elif 340 <= n <= 385:
            y[e] = v
        if n <= 385:
            chain.setdefault(a, []).append((e, v))
    for a, L in chain.items():
        L.sort()
        for (e1, v1), (e2, v2) in zip(L, L[1:]):
            if 75 <= days(e1, e2) <= 105:
                if avg:
                    n = round(days(a, e2) / 91)
                    v1, v2 = v1 * (n - 1), v2 * n
                q.setdefault(e2, v2 - v1)
    for (a, e), (v, _) in D.items():                        # bez sum narastających: rok minus trzy znane kwartały
        k3 = [x for x in q if a < x < e] if e in y and e not in q and 340 <= days(a, e) <= 385 else []
        if len(k3) == 3 and 75 <= days(max(k3), e) <= 105:
            q[e] = v * (4 if avg else 1) - sum(q[x] for x in k3)
    return q, y


def facts_row(j, split=None, nq=20, ny=12):
    """Sprawozdania spółki do okien Finanse i Prognozy: kwoty w mln, ostatnie 20 kwartałów i 12 lat."""
    F = {**(j.get("facts") or {}).get("ifrs-full", {}), **(j.get("facts") or {}).get("us-gaap", {})}
    cur = next((c for t in ("Assets", "StockholdersEquity", "Equity") for c in ("USD", *((F.get(t) or {}).get("units") or {})) if c in ((F.get(t) or {}).get("units") or {})), None)
    if not cur:
        return None
    cut = None
    if split and re.fullmatch(r"[\d.]+:[\d.]+", sv(split[0])) and split[1]:
        a, b = map(float, split[0].split(":"))
        cut = (split[1], a / b) if a and b and a != b else None
    S = {}
    for k, tags in FACTS.items():
        unit = cur + "/shares" if k == "eps" else "shares" if k == "sh" else cur
        q, y = {}, {}
        for t in tags:
            u = ((F.get(t) or {}).get("units") or {}).get(unit)
            if u:
                a, b = fact_series(u, k in POINT, (cut[0], cut[1] if k == "eps" else 1 / cut[1]) if cut and k in ("eps", "sh") else None, k == "sh")
                if k == "rev":                              # „sprzedaż z umów" bywa tylko częścią całej (AMT, ADM, AFRM): bierzemy pełniejszą kwotę
                    q, y = ({e: max(A[e] for A in (o, n) if e in A) for e in {**o, **n}} for o, n in ((q, a), (y, b or {})))
                    continue
                q, y = {**a, **q}, {**(b or {}), **y}
        if q or y:
            S[k] = (q, y)
    ends = lambda i: sorted({e for k in ("rev", "ni", "cfo") if k in S for e in S[k][i]})
    Q, Y = ends(0)[-nq:], ends(1)[-ny:]
    if not Q and not Y:
        return None
    f = lambda k, v: None if v is None else r2(v, 3) if k == "eps" else r2(v / 1e6, 2)
    return {"cur": cur, "q": Q, "y": Y, "r": {k: [[f(k, q.get(e)) for e in Q], [f(k, (q if k in POINT else y).get(e)) for e in Y]] for k, (q, y) in S.items()}}


def pro_batch(node, tickers, run, age, limit, budget=150, force=None):
    """Uzupełnianie po trochu: zapis do swing/<node>/T i dnia do swing/<node>_idx. Trzy błędy z rzędu kończą przebieg.
    force = {ticker: dzień zdarzenia}: te spółki odświeżamy od razu, jeśli dane są starsze niż zdarzenie."""
    idx, day, t0 = fb_get(f"swing/{node}_idx") or {}, now_eastern().date(), time.time()
    old, out, bad, n = (day - dt.timedelta(days=age)).isoformat(), {}, 0, 0

    def save():
        nonlocal n
        if out and fb_put(f"swing/{node}", dict(out), critical=False, merge=True):
            fb_put(f"swing/{node}_idx", {t: day.isoformat() for t in out}, critical=False, merge=True)
            n += len(out)
        out.clear()
    new = [t for t, d in (force or {}).items() if (idx.get(t) or "") <= d and (idx.get(t) or "") < day.isoformat()]
    for t in [*new, *(t for t in tickers if (idx.get(t) or "") <= old and t not in new)][:limit]:
        if time.time() - t0 > budget or bad >= 3:
            break
        try:
            out[t] = json.dumps(clean(run(t)), ensure_ascii=False, separators=(",", ":"))
            bad = 0
        except Exception as e:
            bad += 1
            print(f"  ! {node} {t}: {e.__class__.__name__}: {str(e)[:100]}")
        if len(out) >= 40:
            save()
    save()
    return n


def pro_facts(t):
    c = (PRO["m"].get("cik") or {}).get(t)
    j = c and sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{c[0]:010d}.json")
    return facts_row(j, ((PRO["m"].get("meta") or {}).get(t) or {}).get("s2")) if j else None


def pro_mentions(t, name):
    """Które spółki wspominają o tej firmie w raporcie rocznym: {n: liczba raportów, r: [[ticker, liczba wzmianek]]}. To mogą być klienci, dostawcy albo konkurenci."""
    q, day = co_name(name) or t, now_eastern().date()
    if len(q.split()) < 2:                                  # jedno słowo bywa zwykłym wyrazem (Target, Visa): bierzemy pełną nazwę firmy
        q = " ".join(re.sub(r"[,.]", "", sv(name)).split()[:2])
    h = sec_get(EFTS, {"q": f'"{q}"', "forms": "10-K", "dateRange": "custom", "startdt": (day - dt.timedelta(days=365)).isoformat(), "enddt": day.isoformat()}) or {}
    out, me = {}, (PRO["m"].get("cik") or {}).get(t, [None])[0]
    for b in ((h.get("aggregations") or {}).get("entity_filter") or {}).get("buckets") or []:
        T, cik = sec_who(b.get("key"))
        x = next((v for v in T if v in EXCH and v not in FUNDS), None)
        if x and x != t and cik != me:
            out[x] = b.get("doc_count") or 1
    return {"q": q, "n": ((h.get("hits") or {}).get("total") or {}).get("value") or 0, "r": sorted(out.items(), key=lambda v: -v[1])[:40]}


def pro_bench():
    """Notowania dzienne indeksów i funduszy porównawczych (beta, porównanie na jednej skali). Raz dziennie."""
    out = {}
    data = yf_download_bars(list(BENCH), "1y", "1d")
    for t in BENCH:
        if data is not None and not data.empty and t in set(data.columns.get_level_values(0)):
            b = chart_daily(data[t], 370)                   # Bitcoin ma też weekendy: rok to 365 dni
            if b:
                out[t] = b
    for t in [t for t in BENCH if t not in out][:6]:        # yfinance gubi czasem pojedynczy ticker z paczki
        try:
            import yfinance as yf
            b = chart_daily(yf.Ticker(t).history(period="1y", interval="1d", auto_adjust=False), 370)
            if b:
                out[t] = b
        except Exception as e:
            print(f"  ! notowania {t}: {e.__class__.__name__}")
    if out:
        fb_put("swing/bench", out, critical=False, merge=True)
    return len(out)


def fut_ok(k, c):
    """Futures na S&P 500 i Nasdaq chodzą co 0,25 pkt. W dniu wygaśnięcia Yahoo podaje rozliczenie starego kontraktu (np. 7215,06): taki dzień pomijamy.
    Gdy nie pasuje więcej niż co dziesiąta cena, to Yahoo zmieniło zapis, a nie kontrakt: wtedy nic nie wyrzucamy."""
    ok = ((c * 4 - (c * 4).round()).abs() < 1e-3) | c.isna()
    return c[ok] if k in ("es", "nq") and (~ok).sum() <= max(1, len(c) / 10) else c


def mk_row(c, fx):
    """{dzień: zamknięcie} bez weekendów. W walutach Yahoo gubi czasem jeden dzień (kurs z kosmosu): taki dzień pomijamy."""
    v = [(d.date().isoformat() if hasattr(d, "date") else str(d)[:10], float(x)) for d, x in c.dropna().items() if x > 0 and d.weekday() < 5]
    far = lambda a, b: abs(a / b - 1) > .08
    return {d: float(f"{x:.6g}") for i, (d, x) in enumerate(v)
            if not (fx and 0 < i < len(v) - 1 and far(x, v[i - 1][1]) and far(x, v[i + 1][1]) and not far(v[i - 1][1], v[i + 1][1]))}


def pro_markets():
    """swing/mk: rok dziennych zamknięć surowców, walut, krypto i indeksów do okien „Surowce”, „Waluty” i wykresu na Pulpicie. {d: [dni], k: {klucz: [cena albo null]}}"""
    data, R = yf_download_bars([TERM_SYMS[k] for k in MK_KEYS], "1y", "1d"), {}
    have = set(data.columns.get_level_values(0)) if data is not None and not data.empty else set()
    for k in MK_KEYS:
        r = mk_row(fut_ok(k, data[TERM_SYMS[k]]["Close"]), k in MK_FX) if TERM_SYMS[k] in have else {}
        if len(r) < 30 and have:                           # yfinance gubi czasem pojedynczy symbol z paczki
            one = yf_download_bars([TERM_SYMS[k]], "1y", "1d")
            if one is not None and not one.empty and TERM_SYMS[k] in one.columns.get_level_values(0):
                r = mk_row(fut_ok(k, one[TERM_SYMS[k]]["Close"]), k in MK_FX)
        if len(r) >= 30:
            R[k] = r
    if len(R) < len(MK_KEYS) * .6:                         # awaria Yahoo: zostają wczorajsze dane
        return None
    D = sorted({d for r in R.values() for d in r})
    fb_put("swing/mk", {"ts": time.time(), "j": json.dumps({"d": D, "k": {k: [r.get(d) for d in D] for k, r in R.items()}}, separators=(",", ":"))}, critical=False)
    return len(R)


# Wykresy rynków poza rokiem: mkd = doba co 5 minut, mkw = tydzień co godzinę, mkl = 5 lat co tydzień. (okres, świece, co ile sekund pobieramy)
MK_MORE = {"mkd": ("5d", "5m", 600), "mkw": ("1mo", "60m", 3600), "mkl": ("5y", "1wk", 20 * 3600)}
MK_SES = "spx ndq dow rut vix tnx".split()                    # mają sesję: „1 dzień” to ostatnia sesja, u reszty ostatnie 24 godziny


def mk_cut(k, node, c):
    """Zamknięcia do wykresu: [[czas UNIX / 300], [cena]]."""
    c = fut_ok(k, c.dropna()) if node != "mkl" else c.dropna()          # tydzień może się kończyć wygaśnięciem, ale na 5 latach tego nie widać
    c = c[c > 0]
    if len(c) < 2:
        return None
    c = c.set_axis(c.index.tz_localize("UTC") if c.index.tz is None else c.index.tz_convert("UTC"))
    if node == "mkd":
        et = c.index.tz_convert("America/New_York")
        c = c[et.date == et[-1].date()] if k in MK_SES else c[c.index > c.index[-1] - pd.Timedelta(hours=24)]
    elif node == "mkw":
        c = c[c.index > c.index[-1] - pd.Timedelta(days=7)]
    return [[int(x.timestamp()) // 300 for x in c.index], [float(f"{x:.7g}") for x in c]] if len(c) >= 2 else None


def pro_mk_more(now):
    """swing/mkd, mkw, mkl: {ts, j: {klucz: [[czas], [cena]]}}. Po awarii zostają poprzednie dane i kolejna próba przy następnym terminie, najwyżej za godzinę."""
    for node, (period, step, every) in MK_MORE.items():
        if now - PRO["ts"].get(node, 0) < every - 10:
            continue
        PRO["ts"][node] = now - max(0, every - 3600)
        try:
            data = yf_download_bars([TERM_SYMS[k] for k in MK_KEYS], period, step)
            have = set(data.columns.get_level_values(0)) if data is not None and not data.empty else set()
            R = {k: r for k in MK_KEYS if TERM_SYMS[k] in have for r in [mk_cut(k, node, data[TERM_SYMS[k]]["Close"])] if r}
            if len(R) >= len(MK_KEYS) * .6:
                old = json.loads((fb_get(f"swing/{node}/j") or "{}")) if len(R) < len(MK_KEYS) else {}
                fb_put(f"swing/{node}", {"ts": now, "j": json.dumps({**{k: v for k, v in old.items() if k in MK_KEYS}, **R}, separators=(",", ":"))}, critical=False)
                PRO["ts"][node] = now
        except Exception as e:
            print(f"  ! wykresy rynków {node}: {e.__class__.__name__}: {str(e)[:140]}")


# ---------- KAPITAŁ: DODRUK AKCJI I DŁUG (SEC) ----------
DOCS_Q = {"A": ("at the market offering", "sales agreement", "distribution agreement"), "U": ("aggregate offering price of up to",), "N": ("notes due",), "S": ("net tangible book value",)}
SHELF = ("S-3", "S-3ASR", "F-3", "F-3ASR")


def iso_add(d, n):
    return (dt.date.fromisoformat(d) + dt.timedelta(days=n)).isoformat()


def iso_gap(a, b):
    return (dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days


def cap_units(F, tag, unit="shares"):
    return ((F.get(tag) or {}).get("units") or {}).get(unit) or []


NICE = [1.5, *range(2, 21), *range(25, 101, 5), *range(110, 501, 10)]


def cap_splits(F, last=None):
    """Splity odczytane z raportów: tę samą datę spółka przelicza wstecz, więc w starszym i nowszym raporcie liczba akcji jest inna.
    Zwraca [(po tym dniu, do tego dnia, stara / nowa liczba)], od najstarszego. last: ostatni split według Yahoo."""
    C = []
    for tag in ("CommonStockSharesOutstanding", "SharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic", "WeightedAverageNumberOfShareOutstandingBasicAndDiluted", "WeightedAverageShares"):
        G = {}
        for x in cap_units(F, tag):
            if x.get("val") and x.get("filed"):
                G.setdefault((x.get("start"), x["end"]), {})[x["filed"]] = x["val"]
        for V in G.values():
            L = sorted(V.items())
            L = [v for i, v in enumerate(L) if not (0 < i < len(L) - 1 and abs(L[i - 1][1] / L[i + 1][1] - 1) < 0.02 < abs(v[1] / L[i - 1][1] - 1))]        # pomyłka w jednym raporcie
            for (a, u), (b, w) in zip(L, L[1:]):
                m = max(u / w, w / u)
                n = min(NICE, key=lambda v: abs(v / m - 1))
                if m > 1.4 and abs(n / m - 1) < 0.025:                          # 1:10, 1:4, 3:2, a nie poprawka błędu
                    C.append((a, b, n if u > w else 1 / n))
    if last and re.fullmatch(r"[\d.]+:[\d.]+", sv(last[0])) and last[1]:
        a, b = map(float, last[0].split(":"))
        if a and b and a != b:
            C.append((iso_add(last[1], -1), last[1], b / a))
    out = []
    for a, b, k in sorted(C, key=lambda c: iso_gap(c[1], c[0])):                # od najkrótszych przedziałów, czyli najdokładniejszych
        hit = [i for i, s in enumerate(out) if s[0] < b and a < s[1]]
        if not hit:
            out.append((a, b, k))
        elif len(hit) == 1 and abs(out[hit[0]][2] / k - 1) < 0.06:              # ten sam split widziany z dwóch stron: część wspólna
            s = out[hit[0]]
            out[hit[0]] = (max(a, s[0]), min(b, s[1]), s[2])
    return sorted(out)


def cap_shares(F, dei, spl):
    """Liczba akcji na dzień, w dzisiejszych akcjach: {dzień: liczba}. Najświeższe z trzech źródeł, bo spółki z dwiema klasami akcji nie podają sumy na okładce."""
    B, ref = [], lambda D, e, v: D[max(D)] if D else v
    for i, (U, avg) in enumerate(((cap_units(dei, "EntityCommonStockSharesOutstanding"), 0), (cap_units(F, "CommonStockSharesOutstanding"), 0), (cap_units(F, "SharesOutstanding"), 0),
                                  *((cap_units(F, t), 1) for t in ("WeightedAverageNumberOfSharesOutstandingBasic", "WeightedAverageNumberOfShareOutstandingBasicAndDiluted", "WeightedAverageShares")))):
        D = {}
        for x in sorted(U, key=lambda x: x.get("filed") or ""):
            if not x.get("val") or (avg and not 75 <= iso_gap(x["end"], x.get("start") or x["end"]) <= 385):
                continue
            if avg and x["end"] in D and iso_gap(x["end"], x["start"]) > 105:
                continue
            v = x["val"]
            for a, b, k in spl:
                if x["filed"] <= a or x["filed"] < b and abs(x["val"] / k / ref(D, x["end"], v) - 1) < abs(x["val"] / ref(D, x["end"], v) - 1):
                    v /= k
            D[x["end"]] = v
        if D:
            B.append((max(D), -i, D))
    if not B:
        return {}
    new = max(b[0] for b in B)
    return max((b for b in B if iso_gap(new, b[0]) <= 75), key=lambda b: b[1])[2]


def cap_docs(day, days, who):
    """Jakie zwroty są w prospektach 424B5 z ostatnich dni: {numer dokumentu: litery}. A = program sprzedaży na giełdzie (ATM), U = „do kwoty”, N = obligacje, S = rozwodnienie akcji."""
    out, a, asks = {}, day - dt.timedelta(days=days), []
    while a < day:
        b = min(day, a + dt.timedelta(days=182))
        asks += [(k, (a.isoformat(), b.isoformat(), f'"{q}"')) for k, Q in DOCS_Q.items() for q in Q]
        a = b + dt.timedelta(days=1)
    for (k, _), H in zip(asks, efts_many([x for _, x in asks], "424B5", 9000)):
        for h in H:
            n, c = h["_id"].split(":")[0], {int(x) for x in (h.get("_source") or {}).get("ciks") or []}
            if c & who and k not in out.get(n, ""):
                out[n] = out.get(n, "") + k
    return out


def cap_row(sub, facts, docs, day, split=None, bank=False, ycash=None):
    """Dodruk akcji: czym spółka może sprzedawać nowe akcje, jak często to robi, ile akcji przybyło, na ile wystarczy gotówki.
    ycash() = gotówka z lokatami według Yahoo (mln USD): SEC często ma pod standardową nazwą samą gotówkę, bez obligacji."""
    r, F, dei = (sub.get("filings") or {}).get("recent") or {}, {**(facts.get("ifrs-full") or {}), **(facts.get("us-gaap") or {})}, facts.get("dei") or {}
    y1, y3, cik = iso_add(day, -365), iso_add(day, -1095), int(sub.get("cik") or 0)
    R = [dict(zip(("f", "d", "i", "n", "a", "p"), x)) for x in zip(*(r.get(k) or [] for k in ("form", "filingDate", "items", "fileNumber", "accessionNumber", "primaryDocument")))]
    url = lambda x: f"https://www.sec.gov/Archives/edgar/data/{cik}/{x['a'].replace('-', '')}/{x['p']}"
    reg = {}                                                # numer rejestracji -> dokumenty
    for x in R:
        for n in sv(x["n"]).split(","):
            if n.startswith("333-"):
                reg.setdefault(n, []).append(x)
    # pozwolenie na sprzedaż (shelf): ważne 3 lata od wejścia w życie
    shelf = []
    for n, L in reg.items():
        A = [x for x in L if x["f"] in SHELF]
        kinds = {x["f"] for x in L}
        if not A or "RW" in kinds or (kinds & {"424B3", "424B7"} and not kinds & {"424B5", "424B2"}):      # same 424B3: odsprzedaż przez udziałowców, a nie nowe akcje spółki
            continue
        x, auto = min(A, key=lambda v: v["d"]), any(v["f"].endswith("ASR") for v in A)
        eff = x["d"] if auto else min((v["d"] for v in L if v["f"] == "EFFECT" and v["d"] >= x["d"]), default=None)
        if (eff or x["d"]) > (y3 if eff else iso_add(day, -270)):
            shelf.append({"f": x["f"], "d": x["d"], "e": eff, "x": iso_add(eff, 1095) if eff else None, "u": url(x), "n": n})
    shelf.sort(key=lambda s: (s["e"] is not None, s["d"]), reverse=True)
    first = min((x["d"] for x in R if x["f"] in ("10-K", "10-Q", "20-F", "40-F", "10-KT")), default="9")
    E, atm, note = [], None, None
    for x in sorted(R, key=lambda v: v["d"]):
        if x["d"] < y3:
            continue
        k, w = None, docs.get(x["a"], "")
        if x["f"] == "424B5":
            k = "atm" if ("A" in w and "U" in w) or w == "A" else None if "N" in w and "S" not in w else "akc"
        elif x["f"] in ("424B4", "424B1"):
            k = "akc" if x["d"] > first else None           # pierwsza sprzedaż przed pierwszym raportem to debiut
        elif x["f"] == "8-K" and "3.02" in sv(x["i"]):
            k = "prz" if "2.01" in x["i"] else "zam" if "2.03" in x["i"] else "pry"
        elif x["f"] == "8-K" and "3.01" in sv(x["i"]) and x["d"] > y1:
            note = [x["d"], url(x)]
        if k == "atm":
            atm = {"d": x["d"], "u": url(x), "n": sv(x["n"]).split(",")[0]}
        if k and not any(e[:2] == [x["d"], k] for e in E):
            E.append([x["d"], k, url(x)])
    if atm and not any(s["n"] == atm["n"] and s["e"] for s in shelf):
        atm = None                                          # program wygasł razem z pozwoleniem
    G = []                                                  # wstępny i końcowy prospekt oraz raport 8-K o tej samej sprzedaży to jedno zdarzenie
    for d, k, _ in E:
        if k != "prz" and (not G or iso_gap(d, G[-1]) > 10):
            G.append(d)
    spl = cap_splits(F, split)
    sh = cap_shares(F, dei, spl)
    D = sorted(sh)
    now = sh[D[-1]] if D else None

    def grow(days):
        z = [d for d in D if abs(iso_gap(D[-1], d) - days) <= 70]
        return now / sh[min(z, key=lambda d: abs(iso_gap(D[-1], d) - days))] - 1 if z else None
    g1, g3 = (grow(365), grow(1095)) if D else (None, None)
    if any(g is not None and (g > 5 or g < -.5) for g in (g1, g3)):          # taki skok to często pomyłka w jednostkach albo niezgłoszony split: potwierdza go średnia liczba akcji z raportów
        W = {}
        for t in ("WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic", "WeightedAverageNumberOfShareOutstandingBasicAndDiluted", "WeightedAverageShares", "AdjustedWeightedAverageShares"):
            W = {**{x["end"]: x["val"] for x in cap_units(F, t) if x.get("val") and 75 <= iso_gap(x["end"], x.get("start") or x["end"]) <= 385}, **W}

        def sure(g, days):
            if g is None or -.5 <= g <= 5:
                return g
            e = max(W, default=None)
            o = min((x for x in W if abs(iso_gap(e, x) - days) <= 70), key=lambda x: abs(iso_gap(e, x) - days), default=None) if e else None
            return g if g > 5 and o and W[e] / W[o] > 2 else None
        g1, g3 = sure(g1, 365), sure(g3, 1095)
    au = max((x for x in cap_units(F, "CommonStockSharesAuthorized") if x.get("val")), key=lambda x: (x["end"], x["filed"]), default=None)
    pf = max((x for x in cap_units(dei, "EntityPublicFloat", "USD") if x.get("val")), key=lambda x: x["end"], default=None)
    fr = facts_row({"facts": facts}) or {}
    fr, Q = (fr if fr.get("cur") == "USD" else {}), fr.get("q") or []
    last = lambda k: next((v for v in reversed(((fr.get("r") or {}).get(k) or [[]])[0][-2:]) if v is not None), None)
    cash = last("cash")
    cash = cash if cash is None else cash + (last("sti") or 0)
    cfo = [v for v in ((fr.get("r") or {}).get("cfo") or [[]])[0][-4:] if v is not None]
    burn = -sum(cfo) / len(cfo) / 3 if len(cfo) >= 2 and not bank else None          # w banku ten przepływ to kredyty i lokaty klientów
    if Q and iso_gap(day, Q[-1]) > 250:                     # raport sprzed wielu miesięcy: stan kasy i zużycie są już inne
        burn = None
    run = cash / burn if burn and burn > 0.01 and cash is not None else None
    y = ycash() if ycash and burn and burn > 0.01 and (run is None or run < 36) else None
    late = [x for x in R if x["f"].startswith("8-K") and Q and x["d"] > Q[-1]]
    sp = max((x["d"] for x in late if "5.06" in sv(x["i"]) or "2.01" in sv(x["i"]) and "3.02" in sv(x["i"]) and y and cash is not None and y > 10 * cash), default=None)
    if sp:                                                  # połączenie ze SPAC-iem po dniu raportu: liczby są pustej spółki, a nie firmy, którą kupujemy (AGLT 28.12.2026)
        cash = burn = run = None
    elif y and y > (cash or 0) * 1.25:
        cash, run = y, y / burn
    iss = [v for v in ((fr.get("r") or {}).get("iss") or [[]])[0][-4:] if v is not None]
    n1, n3 = sum(d > y1 for d in G), len(G)
    rs = sum(1 for a, b, k in spl if k > 1.4 and b > y3)
    up = (g1 or 0) > .03 or (g3 or 0) > .1 or g1 is None    # bez przyrostu akcji to nie dodruk, tylko np. wymiana długu
    oft = 1 if up and (n1 >= 3 or n3 >= 6) else 0
    if note and not (burn and burn > 0 or oft):             # 3.01 zgłaszają też zdrowe spółki, gdy przenoszą notowania na inną giełdę
        note = None
    hard = (g1 or 0) > .15 or n1 >= 4 or (run is not None and run < 12)
    why, p = [], 0
    for ok, code, w in ((oft, "oft", 2 if hard else 1), (run is not None and run < 6, "run6", 2), (run is not None and 6 <= run < 12, "run12", 1), ((g1 or 0) > .5, "g50", 2), (.15 < (g1 or 0) <= .5, "g15", 1),
                        (atm, "atm", 1), (shelf and not atm and burn and burn > 0.01, "shelf", 1), (rs, "rs", 1), (note, "nas", 1)):
        if ok:
            why.append(code)
            p += w
    return {"d": day, "f": 1 if max((x for x in R if x["f"] in ("10-K", "10-Q", "20-F", "40-F")), key=lambda x: x["d"], default={"f": ""})["f"] in ("20-F", "40-F") else 0, "E": E[::-1][:30], "n1": n1, "n3": n3, "oft": oft, "shf": shelf[:3], "atm": atm, "nas": note, "rs": rs,
            "sh": [[d, round(sh[d])] for d in D if d > iso_add(day, -1500)][-18:], "g1": r2(g1, 4), "g3": r2(g3, 4), "au": au and [au["val"], au["end"]], "pf": pf and [pf["val"], pf["end"]],
            "cash": r2(cash, 2), "burn": r2(burn, 3), "run": r2(run, 1), "iss": r2(sum(iss), 2) if sum(iss) > 0 else None, "q": Q[-1] if Q else None, "sp": sp, "p": p, "k": 2 if p >= 3 else 1 if p else None if sp or g1 is None and run is None and not E else 0, "why": why}          # None: za mało danych na ocenę


DEBT = {"tot": ("DebtLongtermAndShorttermCombinedAmount", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities", "LongTermDebt", "DebtInstrumentCarryingAmount", "ConvertibleNotesPayable", "NotesPayable", "Borrowings"),
        "nc": ("LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations", "LongTermNotesPayable", "LongTermNotesAndLoans", "ConvertibleLongTermNotesPayable", "ConvertibleDebtNoncurrent", "SeniorLongTermNotes", "NoncurrentPortionOfNoncurrentBorrowings", "LongtermBorrowings"),
        "cur": ("DebtCurrent", "LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent", "NotesPayableCurrent", "ShortTermBorrowings", "ConvertibleNotesPayableCurrent", "CurrentPortionOfNoncurrentBorrowings"),
        "fv": ("LongTermDebtFairValue", "DebtInstrumentFairValue", "NotesPayableFairValueDisclosure", "ConvertibleDebtFairValueDisclosures"),
        "int": ("InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt", "InterestCostsIncurred", "InterestAndDebtExpense", "FinanceCosts"), "cap": ("InterestCostsCapitalized", "InterestPaidCapitalized", "InterestCostsCapitalizedAdjustment"),
        "op": ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities")}
MATUR = ("InNextTwelveMonths", "InYearTwo", "InYearThree", "InYearFour", "InYearFive", "AfterYearFive")


def debt_cost(C):
    """Koszt długu dziś z kwartałów (w skali roku). Jeden kwartał dużo powyżej reszty to zwykle opłata za wcześniejszą spłatę albo korekta: wtedy typowy z czterech ostatnich."""
    now, last = [x for x in (C or [])[-2:] if x is not None], sorted(x for x in (C or [])[-4:] if x is not None)
    if not now:
        return None
    mid = (last[(len(last) - 1) // 2] + last[len(last) // 2]) / 2
    return r2(mid, 4) if len(last) >= 3 and now[-1] > 1.5 * mid else r2(now[-1], 4)


def cap_debt(facts, day, nq=20):
    """Dług z raportów (mln USD): kwota, odsetki razem z doliczanymi do budowy, koszt w skali roku, wycena rynkowa, terminy spłat."""
    F = {**(facts.get("ifrs-full") or {}), **(facts.get("us-gaap") or {})}
    best = lambda D, k: {e: max(x[e] for x in D[k] if e in x) for e in {e for x in D[k] for e in x}}
    P = {k: [fact_series(cap_units(F, t, "USD"), True)[0] for t in DEBT[k]] for k in ("tot", "nc", "cur", "fv")}
    I = {k: [fact_series(cap_units(F, t, "USD"), False) for t in DEBT[k]] for k in ("int", "cap", "op")}
    tot, nc, cur, fv = (best(P, k) for k in ("tot", "nc", "cur", "fv"))
    q = {k: best({k: [x[0] for x in I[k]]}, k) for k in I}
    bal = {x["end"] for t in ("Assets", "StockholdersEquity", "Liabilities", "Equity") for x in cap_units(F, t, "USD") if x.get("form", "").startswith(("10-", "20-", "40-", "6-K"))}
    ends = sorted(e for e in {*tot, *nc, *cur} if e > iso_add(day, -1900) and (not bal or e in bal))        # tylko dni bilansowe, bez dat pojedynczych umów
    recent, d = any(e > iso_add(day, -800) and nc[e] > 0 for e in nc), {}
    for e in ends:
        v = max(tot.get(e, 0), nc.get(e, 0) + cur.get(e, 0) if e in nc or not recent else 0)
        prev = d[max(d)] if d else 0
        if e not in nc and v < prev * .6 and e not in P["tot"][0] and e not in P["tot"][2]:         # sama część długu, bez reszty
            continue
        d[e] = v
    Q = sorted(e for e in d if e in q["int"] or d[e])[-nq:]
    if not Q or not any(d[e] > 1e5 for e in Q) or iso_gap(day, Q[-1]) > 550:           # dawno spłacony dług
        return None
    near = lambda e: next((x for x in reversed(sorted(d)) if 60 <= iso_gap(e, x) <= 200), None)
    R = {"e": [], "d": [], "i": [], "c": [], "f": []}
    for e in Q:
        i = q["int"].get(e)
        i = None if i is None else abs(i) + max(0, q["cap"].get(e, 0))
        p = near(e)
        avg = (d[e] + d[p]) / 2 if p and d[e] and d[p] else 0      # dług tylko na chwilę albo drobny: procent nic by nie znaczył
        c = i * 4 / avg if i and avg > 2e7 else None
        f = fv.get(e)
        k = min((x for x in [d[e], *(t.get(e) for t in P["tot"])] if x and f), key=lambda x: abs(f / x - 1), default=None)
        for n, v in zip(R, (e, r2(d[e] / 1e6, 2), None if i is None else r2(i / 1e6, 2), r2(c, 4) if c and c < .25 else None, r2(f / k, 3) if k and .2 < f / k < 1.6 and k > d[e] * .5 else None)):
            R[n].append(v)
    M = {}
    for i, t in enumerate(MATUR):
        for x in cap_units(F, "LongTermDebtMaturitiesRepaymentsOfPrincipal" + t, "USD"):
            M.setdefault(x["end"], [None] * 6)[i] = r2(x["val"] / 1e6, 1)
    m = max((e for e in M if e > iso_add(day, -500) and sum(v is not None for v in M[e]) >= 3), default=None)
    full = [e for e in sorted(q["int"]) if e in q["op"]][-4:]
    si = sum(abs(q["int"][e]) for e in full)
    return {**R, "m": M[m] if m else None, "md": m, "cov": r2(sum(q["op"][e] for e in full) / si, 2) if len(full) == 4 and si > 0 else None}


def pro_docs(day):
    """Zwroty w prospektach (cap_docs): pierwszy raz trzy lata wstecz, potem tylko ostatnie dni."""
    old = PRO["m"].get("docs") or {}
    who = {v[0] for v in (PRO["m"].get("cik") or {}).values()}
    new = cap_docs(day, 14 if old else 1095, who)
    return {**old, **{k: "".join(sorted({*old.get(k, ""), *v})) for k, v in new.items()}}


# Nowy dług: wyszukiwarka SEC szuka po samej stawce, np. „5.250% senior notes due”, więc przechodzimy po kolei wszystkie zwykłe stawki.
ND_N = ("{} notes due", "{} senior notes due", "{} senior secured notes due", "{} senior unsecured notes due", "{} global notes due", "{} first mortgage bonds due", "{} debentures due")
ND_C = ("{} convertible senior notes due", "{} convertible notes due", "{} convertible senior secured notes due", "{} exchangeable senior notes due")
ND_DOC = re.compile(r"^(FWP|EX-1(\.|$)|EX-4|EX-5|EX-99)")      # dokumenty samej emisji; sam raport 8-K bywa o wykupie starych obligacji

ND_PR = ("announces pricing", "announced the pricing", "announced pricing", "pricing of its", "pricing of the", "has priced", "priced an", "priced its", "prices upsized", "closing of its", "completed its offering", "final terms")

ND_OF = ("notes offering", "offering of senior notes", "offering of convertible", "offering of senior secured notes", "offering of notes")


def nd_rates():
    """[(stawka, czy zamienne)]: zwykłe obligacje co 0,05 i co 1/8 punktu do 14%, zamienne co 1/8 do 8%."""
    N = sorted({round(i * .05, 3) for i in range(10, 201)} | {round(i / 8, 3) for i in range(4, 113)})
    return [(r, 0) for r in N] + [(i / 8, 1) for i in range(65)]


def nd_query(r, conv):
    w = sorted({f"{r:.3f}%", *([f"{r:.2f}%"] if abs(r * 100 - round(r * 100)) < 1e-6 else [])})
    return " OR ".join(f'"{p.format(x)}"' for x in w for p in (ND_C if conv else ND_N))


def nd_scan(start, end, who):
    """Nowe obligacje z dokumentów SEC: {numer CIK: {(stawka, zamienne): {dokument: (dzień, typ, plik)}}} oraz lata spłaty w dokumentach."""
    D, Y, rates, yrs = {}, {}, nd_rates(), range(int(end[:4]) + 1, int(end[:4]) + 41)
    Q = [nd_query(*k) for k in rates] + [" OR ".join(f'"{w} due {y}"' for w in ("notes", "bonds", "debentures")) for y in yrs]
    Q += [" OR ".join(f'"{w}"' for w in L) for L in (ND_OF, ND_PR)]
    G = efts_many([(start, end, q) for q in Q], "8-K,6-K,FWP", 3000, 3)          # po trzy naraz: dalej poniżej limitu SEC
    fresh = {h["_id"] for h in G[-1]}
    sale = fresh & {h["_id"] for h in G[-2]}                # komunikaty o sprzedaży obligacji: gwiazdka przy typie
    for k, H in zip(rates, G):
        for h in H:
            x = h.get("_source") or {}
            if (x.get("file_type") or "").startswith("EX-99") and h["_id"] not in fresh:          # komunikat o wynikach wymienia stare obligacje
                continue
            for c in {int(v) for v in x.get("ciks") or []} & who:
                D.setdefault(c, {}).setdefault(k, {})[h["_id"]] = (x.get("file_date"), (x.get("file_type") or "") + ("*" if h["_id"] in sale else ""), h["_id"])
    for y, H in zip(yrs, G[len(rates):]):
        for h in H:
            Y.setdefault(h["_id"], set()).add(y)
    return D, Y


def nd_rows(c, K, Y, check=None):
    """Emisje jednej spółki: [[dzień, stawka, rok spłaty albo 0, zamienne, dokument]], najnowsze pierwsze.
    check(numer CIK, fraza, od, do) dopytuje wyszukiwarkę: o rok, gdy w dokumencie jest kilka stawek i lat, oraz czy te obligacje nie są stare."""
    P = []
    for (r, conv), docs in K.items():
        L = sorted(v for v in docs.values() if v[0])
        good = [v for v in L if ND_DOC.match(v[1])]
        if not good or (not conv and (r, 1) in K and {v[2] for v in L} <= set(K[r, 1])):
            continue
        d = good[0][0]
        L = [v for v in L if abs(iso_gap(v[0], d)) <= 45]   # późniejsze wzmianki o tych samych obligacjach pomijamy
        P.append([d, r, 0, conv, min((v for v in L if ND_DOC.match(v[1])), key=lambda v: (not v[1].startswith(("FWP", "EX-99")), v[0]))[2], {v[2] for v in L}, any(v[1].startswith("FWP") for v in L)])
    for p in P:
        S = [Y[i] for i in p[5] if Y.get(i)]
        one = [next(iter(y)) for y in S if len(y) == 1]
        if one:
            p[2] = max(set(one), key=one.count)
        elif S:
            yrs = sorted(set.intersection(*S) or min(S, key=len))
            same = sorted(q[1] for q in P if q[3] == p[3] and q[5] & p[5])
            i = min(len(yrs) - 1, same.index(p[1])) if yrs else 0           # w jednej emisji dłuższy termin ma zwykle wyższą stawkę: od niego zaczynamy
            for y in sorted(yrs, key=lambda y: abs(yrs.index(y) - i))[:6] if check else []:
                if check(c, nd_query(p[1], p[3]).replace(' due"', f' due {y}"')):
                    p[2] = y
                    break
    if check:                                               # komunikat o wynikach też wymienia obligacje, ale te sprzed lat: pytamy, czy były w starszych dokumentach
        A, P = P, [p for p in P if p[6] or not check(c, nd_query(p[1], p[3]).replace(' due"', f' due {p[2]}"' if p[2] else ' due"'), "2001-01-01", iso_add(p[0], -46))]
        # dosprzedaż na tych samych warunkach: skoro komunikat jest o sprzedaży, to najdłuższa z wymienionych serii jest nowa
        sale = {v[2] for docs in K.values() for v in docs.values() if v[1].endswith("*")}
        C, near = [p for p in A if p[5] & sale], lambda p, q: abs(iso_gap(p[0], q[0])) <= 21
        for p in sorted(C, key=lambda p: (p[2], p[0]), reverse=True):
            if not any(near(p, q) for q in P):              # zapowiedź i wycena sprzed kilku dni to jedna sprzedaż
                P.append([*p[:2], p[2] or max({y for i in p[5] & sale for y in Y.get(i, ())} or {0}), *p[3:]])
    return sorted((p[:5] for p in P), key=lambda p: (p[0], p[2], p[1]), reverse=True)


def pro_newdebt(day, budget=240):
    """swing/nd/T: nowe obligacje spółek. Co dzień ostatnie dni, a w wolnym czasie po dwa miesiące wstecz, aż uzbiera się rok ("_" = od kiedy mamy dane)."""
    from concurrent.futures import ThreadPoolExecutor
    M, t0, n, out = PRO["m"], time.time(), [0], set()
    new, today, stop = dict(M.get("nd") or {}), day.isoformat(), iso_add(day.isoformat(), -365)
    who, names = {}, {}
    for t, v in (M.get("cik") or {}).items():
        if not (6000 <= (v[1] or 0) < 6300 and v[1] != 6199):          # bez banków: ich obligacje to zwykle produkty dla klientów
            names.setdefault(v[0], []).append(t)

    def check(c, q, d0, d1):
        n[0] += 1
        try:
            h = (sec_get(EFTS, {"q": q, "ciks": f"{c:010d}", "dateRange": "custom", "startdt": d0, "enddt": d1}) or {}).get("hits") or {}
        except requests.RequestException:
            return False
        return ((h.get("total") or {}).get("value") or 0) > 0

    def scan(a, b):
        D, Y = nd_scan(a, b, set(names))
        with ThreadPoolExecutor(3) as ex:
            rows = list(ex.map(lambda z: nd_rows(z[0], z[1], Y, lambda c, q, d0=a, d1=b: check(c, q, d0, d1)), D.items()))
        for c, X in zip(D, rows):
            was = [list(x) for x in new.get(str(c)) or []]
            for x in X:
                w = next((w for w in was if w[1] == x[1] and w[3] == x[3] and (w[2] == x[2] or not w[2] or not x[2]) and abs(iso_gap(w[0], x[0])) <= 100), None)
                if w is None:
                    was.append(x)
                elif x[0] < w[0]:                           # te same obligacje we wcześniejszym dokumencie: liczy się pierwszy dzień
                    w[:] = [x[0], x[1], x[2] or w[2], x[3], x[4]]
            was = sorted((x for x in was if x[0] > iso_add(today, -760)), key=lambda x: (x[0], x[2], x[1]), reverse=True)[:40]
            if was and was != new.get(str(c)):
                new[str(c)] = was
                out.add(c)
    first = new.get("_")
    scan(iso_add(today, -12 if first else -45), today)
    new["_"] = first = first or iso_add(today, -45)
    while first > stop and time.time() - t0 < budget:
        a = max(stop, iso_add(first, -60))
        scan(a, first)
        new["_"] = first = a
    J = {}
    for c in out:
        j = json.dumps([[*x[:4], f"https://www.sec.gov/Archives/edgar/data/{c}/{x[4].split(':')[0].replace('-', '')}/{x[4].split(':')[1]}"] for x in new[str(c)]], separators=(",", ":"))
        J.update({t: j for t in names[c]})
    for i in range(0, len(L := sorted(J)), 200):
        fb_put("swing/nd", {t: J[t] for t in L[i:i + 200]}, critical=False, merge=True)
    print(f"  Nowy dług: dane od {first}, zmiany w {len(out)} spółkach, {n[0]} dopytań ({time.time() - t0:.0f} s).")
    return new


DEBT_RX = re.compile(r"\b(bonds?|yields?|debt|cds|default|junk|coupon|credit rating|convertible|borrow\w*|loan)\b|\b(senior|secured|convertible|%|prices?d?|upsized|billion|million) (senior |secured )?notes\b|\bnotes (offering|due)\b", re.I)


def debt_news(t):
    """Nagłówki o długu spółki z 60 dni: [{t, u, s, ts}]."""
    name = (fb_get(f"swing/term_idx/{t}") or t) if not PRO["m"].get("names") else PRO["m"]["names"].get(t, t)
    code, raw = rss_get(GNEWS, {"q": f'"{co_name(name) or t}" (bond OR bonds OR notes OR debt) when:60d', "hl": "en-US", "gl": "US", "ceid": "US:en"})
    if code != 200:
        raise RuntimeError(f"HTTP {code}")
    rows, seen, now = [], set(), time.time()
    for title, link, ts, src in sorted(rss_items(raw, 100), key=lambda z: -z[2]):
        title, src = google_split(title, src)
        k = news_key(title)
        if k in seen or not now - 61 * 86400 < ts < now + 900 or not DEBT_RX.search(title) or not about_company(title, t, name) or "FINRA" in title:
            continue
        seen.add(k)
        rows.append({"t": title, "u": link, "s": src[:30], "ts": round(ts)})
    return rows[:10]


YLD = (("LQD", "solidne (AAA do BBB)"), ("XBB", "śmieciowe, najlepsze (BB)"), ("XB", "śmieciowe, średnie (B)"), ("XCCC", "śmieciowe, najgorsze (CCC)"))


def pro_yields(day):
    """swing/yld: ile kosztuje pożyczanie. Obligacje rządu USA (Departament Skarbu) i roczna wypłata funduszy obligacji firm według ocen: 12 ostatnich wypłat przez cenę."""
    import csv
    import io
    import yfinance as yf
    G = {}
    for y in range(day.year - 4, day.year + 1):
        r = requests.get(f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{y}/all", params={"type": "daily_treasury_yield_curve", "field_tdr_date_value": y, "_format": "csv"}, headers=SEC_UA, timeout=30)
        for x in csv.DictReader(io.StringIO(r.text)) if r.status_code == 200 else []:
            m, d, a = x["Date"].split("/")
            if x.get("10 Yr"):
                G[f"{a}-{m}-{d}"] = float(x["10 Yr"])
    P = {}
    for t, _ in YLD:
        h = naive(yf.Ticker(t).history(period="5y", interval="1d", auto_adjust=False))
        if h.empty:
            continue
        d12 = h["Dividends"][h["Dividends"] > 0].rolling(12).sum()          # 12 ostatnich miesięcznych wypłat
        pay = d12.reindex(h.index).ffill()
        ok = pay.notna()
        P[t] = {str(d.date()): float(v) for d, v in (pay / h["Close"] * 100)[ok].dropna().items() if v > 0}
    days = sorted({*G, *(d for v in P.values() for d in v)})
    week = {}
    for d in days:                                          # ostatni dzień każdego tygodnia
        week[dt.date.fromisoformat(d).isocalendar()[:2]] = d
    D, look = sorted(week.values()), lambda X, d: next((r2(X[e], 2) for e in (iso_add(d, -i) for i in range(6)) if e in X), None)
    if len(D) < 50 or not G or not P:
        return 0
    fb_put("swing/yld", {"ts": time.time(), "j": json.dumps({"d": D, "g": [look(G, d) for d in D], "f": [[t, n, [look(P[t], d) for d in D]] for t, n in YLD if t in P]}, ensure_ascii=False, separators=(",", ":"))}, critical=False)
    return len(D)


def pro_cap(t):
    """Wiersz swing/kap/T: dodruk akcji i dług. Skrót do flag trafia do swing/kapm."""
    c = (PRO["m"].get("cik") or {}).get(t)
    sub = c and sec_get(f"https://data.sec.gov/submissions/CIK{c[0]:010d}.json")
    if not sub:
        return None
    facts = (sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{c[0]:010d}.json") or {}).get("facts") or {}
    day = now_eastern().date().isoformat()
    bank = 6000 <= (c[1] or 0) < 6300 and c[1] != 6199      # w banku odsetki to zwykły koszt działalności, a nie cena długu. 6199 to m.in. kopalnie bitcoina
    r = cap_row({**sub, "cik": c[0]}, facts, PRO["m"].get("docs") or {}, day, ((PRO["m"].get("meta") or {}).get(t) or {}).get("s2"), bank,
                lambda: (lambda f: f["cash"] / 1e6 if f.get("cash") and (f.get("cur") or "USD") == "USD" else None)(fb_get(f"swing/fund/{t}") or {}))
    r["dlg"] = None if bank else cap_debt(facts, day)
    r["bank"] = 1 if bank else None
    PRO["m"].setdefault("kapm", {})[t] = [r["k"], r["oft"], r["n1"], r["n3"], r2(r["g1"], 3), r2(r["run"], 0), debt_cost((r["dlg"] or {}).get("c")), 1 if r["sp"] else 0]
    return r


def sub_rows(sub, n=150, ins=40):
    """Ostatnie dokumenty spółki w SEC do okna Raporty: [[formularz, dzień, punkty 8-K, numer, plik], ...]. Zgłoszeń szefów najwyżej `ins`, żeby nie zasypały reszty."""
    f = ((sub or {}).get("filings") or {}).get("recent") or {}
    col = lambda k: f.get(k) or []
    out, k = [], 0
    for i, form in enumerate(col("form")):
        if len(out) >= n:
            break
        if re.fullmatch(r"(3|4|5|144)(/A)?", form or ""):
            k += 1
            if k > ins:
                continue
        g = lambda key: sv(col(key)[i]) if i < len(col(key)) else ""
        if form and g("filingDate") and g("accessionNumber"):
            out.append([form, g("filingDate"), g("items"), g("accessionNumber"), g("primaryDocument")])
    return out


def pro_sub(t):
    """Wiersz swing/sub/T: lista dokumentów z SEC. Przeglądarka nie może pobrać jej sama, bo SEC nie pozwala na zapytania ze stron."""
    c = (PRO["m"].get("cik") or {}).get(t)
    sub = c and sec_get(f"https://data.sec.gov/submissions/CIK{c[0]:010d}.json")
    return {"c": c[0], "d": now_eastern().date().isoformat(), "r": sub_rows(sub)} if sub else None


def pro_subs(order, ours):
    """Listy dokumentów: po nowym zdarzeniu z SEC następnego dnia, nasze spółki co 2 dni, reszta rynku co 3 tygodnie."""
    day = now_eastern().date()
    ev = json.loads((fb_get("swing/ev") or {}).get("j") or "{}").get("rows") or []
    known, fresh = set(order), {t: (day - dt.timedelta(days=2)).isoformat() for t in ours if t in order}
    for k, t, d, *_ in ev:
        if t in known:
            fresh[t] = max(d, fresh.get(t, ""))
    return pro_batch("sub", order, pro_sub, 21, 400, 60, fresh)


KAP_FIX = "2026-12-28"                                      # dzień poprawki liczenia gotówki i sprzedaży (v25.19): starsze wiersze skaner policzy od nowa


def pro_capital(order):
    """Dodruk i dług: najpierw spółki ze świeżą emisją, z Pump & dump i ze skanera, potem reszta rynku."""
    M = PRO["m"]
    if "kapm" not in M:
        b = fb_get("swing/kapm") or {}
        M["kapm"] = json.loads(b.get("j") or "{}")
        if not b.get("v"):                                  # raz po poprawce z v25.27: drogi dług policz od nowa z zapisanych już kwartałów
            for t, k in M["kapm"].items():
                if len(k) > 6 and (k[6] or 0) > .08:
                    row = json.loads(fb_get(f"swing/kap/{t}") or "{}")
                    k[6] = debt_cost((row.get("dlg") or {}).get("c")) if row else k[6]
    if not M.get("docs"):                                   # bez listy prospektów nie odróżnimy akcji od obligacji
        return 0
    ev = json.loads((fb_get("swing/ev") or {}).get("j") or "{}").get("rows") or []
    known, fresh = {*order, *M["kapm"]}, {}
    for k, t, d, *_ in ev:
        if k == "emisja" and t in known:
            fresh[t] = max(d, fresh.get(t, ""))
    for t, k in M["kapm"].items():                          # poprawka gotówki: te spółki policz od nowa, bez czekania 3 tygodni
        if k[5] is not None and k[5] < 24:
            fresh[t] = max(KAP_FIX, fresh.get(t, ""))
    n = pro_batch("kap", order, pro_cap, 21, 300, 200, fresh)
    if n:
        fb_put("swing/kapm", {"v": 1, "ts": time.time(), "j": json.dumps(clean(M["kapm"]), separators=(",", ":"))}, critical=False)
    return n


RAP_VER = 2                                                 # zmiana wzoru oceny: podnieś, a skaner policzy wszystkie spółki od nowa
RAP_MAX = (25, 20, 10, 10, 10, 15, 10)                      # wynik a prognoza, wzrost sprzedaży, tempo wzrostu, zysk ze sprzedaży, jego zmiana, wolna gotówka, liczba akcji
RAP_PTS = (((-.3, 0), (-.05, 7), (0, 12), (.05, 18), (.15, 23), (.4, 25)), ((-.2, 0), (0, 7), (.1, 12), (.25, 16), (.5, 20)), ((-.2, 0), (0, 5), (.2, 10)), ((-.3, 0), (0, 3), (.1, 6), (.25, 10)),
           ((-.1, 0), (0, 5), (.1, 10)), ((-.3, 0), (0, 5), (.15, 15)), ((-.02, 10), (0, 9), (.03, 7), (.1, 3), (.25, 0)))


def rap_pts(x, P):
    if x <= P[0][0]:
        return P[0][1]
    for (a, b), (c, d) in zip(P, P[1:]):
        if x <= c:
            return b + (d - b) * (x - a) / (c - a)
    return P[-1][1]


def rap_score(a, x, F, q, bank=False, rev=None, grow=None):
    """Ocena jednego raportu, 0-100: (punkty, wartości, punkty cząstkowe, czy zysk netto zamiast operacyjnego). Mniej niż 55% wagi w danych = None.
    rev, grow: sprzedaż i jej wzrost z Yahoo, na wypadek gdy SEC nie ma sprzedaży pod standardową nazwą."""
    E, R = F["q"], F["r"]
    g = lambda k, i: R[k][0][i] if i is not None and R.get(k) and i < len(R[k][0]) else None

    def back(i, days):                                      # kwartał sprzed roku albo poprzedni szukamy po dacie, bo w danych bywają dziury
        d = iso_add(E[i], -days) if i is not None else None
        return next((j for j, e in enumerate(E) if d and abs(iso_gap(e, d)) <= 16), None)
    y, p = back(q, 365), back(q, 91)
    ok = lambda u, v: u is not None and v is not None and u > 1 and v > 1 and .2 < u / v < 12
    v, v4, v1, v5 = g("rev", q), g("rev", y), g("rev", p), g("rev", back(p, 365))
    if v is not None and v1 and v1 > 1 and v / v1 < .2:       # pomyłka w danych SEC, a nie prawdziwa sprzedaż
        v = None
    if v is not None and max(g("op", q) or 0, g("ni", q) or 0) > v and not (rev and rev < v * 1.25):          # zysk większy od sprzedaży: SEC ma tylko jej część, chyba że Yahoo podaje tyle samo
        v = None
    alt = v is None and rev and rev > 1
    v = rev if alt else v
    gr, gr1 = grow if alt else v / v4 - 1 if ok(v, v4) else None, v1 / v5 - 1 if ok(v1, v5) else None
    key = "op" if g("op", q) is not None and not bank else "ni"
    m = g(key, q) / v if g(key, q) is not None and v and v > 1 else None
    m4 = g(key, y) / v4 if m is not None and ok(v, v4) and g(key, y) is not None else None
    last = [back(q, 91 * k) for k in range(4)]
    ttm = lambda k: (lambda L: sum(L) if None not in L else None)([g(k, i) for i in last])
    c, rv = ttm("cfo"), ttm("rev")
    s, s4 = g("sh", q), g("sh", y)
    V = [(a - x) / max(abs(x), .05) if a is not None and x is not None else None, gr, gr - gr1 if gr is not None and gr1 is not None else None, m, m - m4 if m4 is not None else None,
         (c - (ttm("capex") or 0)) / rv if not bank and c is not None and rv and rv > 4 else None, s / s4 - 1 if s and s4 and .3 < s / s4 < 3 else None]
    P = [rap_pts(x, k) if x is not None else None for x, k in zip(V, RAP_PTS)]
    w = sum(n for z, n in zip(P, RAP_MAX) if z is not None)
    if w < 55:
        return None
    return round(100 * sum(z for z in P if z is not None) / w), [None if x is None else round(x, 3) for x in V], [None if z is None else round(z) for z in P], int(key == "ni")


def rap_react(t, d, after):
    """Zmiana kursu w pierwszej sesji po raporcie. Raport po zamknięciu działa dopiero nazajutrz."""
    T, C = RAP_PX.get(t) or ([], [])
    day = int(d.replace("-", ""))
    i = next((j for j, x in enumerate(T) if x >= day), len(T))
    n = i + 1 if after and i < len(T) and T[i] == day else i
    return round(C[n] / C[n - 1] - 1, 4) if 0 < n < len(T) and C[n - 1] else None


def rap_row(t, u, F, old=None):
    """[dzień, koniec kwartału, punkty, wartości, punkty cząstkowe, czy zysk netto, zysk na akcję, prognoza, reakcja, po sesji, wcześniejsze [[dzień, punkty, reakcja, po sesji]]] albo None."""
    if not F or not F.get("q") or not u:
        return None
    fin_, ind = u.get("sec") == "Financial Services", str(u.get("ind"))
    bank, out = fin_ and not re.search("Capital Markets|Exchanges", ind), []
    was = {r[0]: r[2] for r in [[old[0], 0, old[8]], *old[10]]} if old else {}
    for r in sorted((r for r in u.get("q") or [] if r and r.get("d")), key=lambda r: -r["d"])[:4]:
        w = pd.Timestamp(r["d"], unit="s", tz="UTC").tz_convert("America/New_York")
        d, after = w.date().isoformat(), int(w.hour >= 16)
        q = max((i for i, e in enumerate(F["q"]) if e < d), default=None)
        if q is None or not 5 <= iso_gap(d, F["q"][q]) <= 95:
            continue
        usd = F.get("cur") == "USD" and u.get("cur") in (None, "USD")
        z = rap_score(r.get("a"), r.get("x"), F, q, bank, r["r"] / 1e6 if usd and r.get("r") else None, u.get("rg") if not out else None)
        if z:
            k = rap_react(t, d, after)
            out.append([d, F["q"][q], *z, r.get("a"), r.get("x"), was.get(d) if k is None else k, after])
    if not out:
        return None
    new = max((dt.datetime.fromtimestamp(r["d"], dt.timezone.utc).date().isoformat() for r in u.get("q") or [] if r and r.get("d")), default="")
    if iso_gap(new, out[0][0]) > 45 and iso_gap(now_eastern().date().isoformat(), new) > 45:          # jest nowszy raport, a SEC nie ma go w danych od ponad 45 dni (DUK, C): stara ocena wprowadza w błąd
        return None
    return [*out[0], [[r[0], r[2], r[8], r[9]] for r in out[1:]]]


def pro_reports(names, full, limit=500):
    """Oceny raportów kwartalnych: liczymy tylko spółki, którym zmieniły się wyniki albo sprawozdanie. Zwraca liczbę policzonych."""
    from concurrent.futures import ThreadPoolExecutor
    M = PRO["m"]
    if "rapm" not in M:
        M["rapm"], M["rapi"] = json.loads((fb_get("swing/rapm") or {}).get("j") or "{}"), fb_get("swing/rap_idx") or {}
    fu, fi = fb_get("swing/fund_idx") or {}, fb_get("swing/fin_idx") or {}
    key = {t: f"{RAP_VER}|{(fu[t] or [''])[0]}|{fi[t]}" for t in names if t in fu and t in fi}
    todo = [t for t in key if M["rapi"].get(t) != key[t]]
    if len(todo) > limit:                                   # pierwszy raz: dwa duże odczyty zamiast tysięcy małych
        U, F = fb_get("swing/fund") or {}, fb_get("swing/fin") or {}
    else:
        with ThreadPoolExecutor(6) as ex:
            U, F = (dict(zip(todo, ex.map(lambda t, n=n: fb_get(f"swing/{n}/{t}"), todo))) for n in ("fund", "fin"))
    new, n = {}, 0
    for t in todo:
        if not U.get(t) or not F.get(t):                    # nieudany odczyt: spróbujemy następnym razem
            continue
        r = rap_row(t, U[t], json.loads(F[t]), M["rapm"].get(t))
        new[t], n = key[t], n + 1
        M["rapm"].pop(t, None)
        if r:
            M["rapm"][t] = r
    if full:                                                # świeże ceny: dopisz reakcje, których wcześniej nie było
        for t, r in M["rapm"].items():
            for z, k in ((r, 8), *((h, 2) for h in r[10])):
                if z[k] is None:
                    z[k] = rap_react(t, z[0], z[k + 1])
                    n += z[k] is not None
    gone = [t for t in M["rapm"] if names and t not in names]
    for t in gone:
        del M["rapm"][t]
    if (n or gone) and fb_put("swing/rapm", {"ts": time.time(), "j": json.dumps(clean(M["rapm"]), separators=(",", ":"))}, critical=False):
        M["rapi"].update(new)
        if new:
            fb_put("swing/rap_idx", new, critical=False, merge=True)
    return len(new)


def any_of(*L):
    return " OR ".join(f'"{x}"' for x in L)


# Ryzyka z raportów rocznych: zdania, które spółka pisze, gdy kłopot naprawdę jest. Omijamy formułki typu „oceniamy, czy istnieją wątpliwości”, bo te mają wszyscy.
AN_Q = {"A": any_of(*(f"{v} substantial doubt about {w} ability to continue as a going concern" for v in ("raises", "these factors raise", "these conditions raise", "these matters raise", "these events raise") for w in ("our", "the Company's", "its")),
                    "that raise substantial doubt about its ability to continue as a going concern"),
        "B": any_of("internal control over financial reporting was not effective", "internal controls over financial reporting were not effective", "did not maintain effective internal control over financial reporting", "has not maintained effective internal control over financial reporting"),
        "C": any_of("restatement of our previously issued", "restated our previously issued", "restatement of the Company's previously issued", "should no longer be relied upon"),
        "D": any_of("received a letter from the Listing Qualifications", "received a notice from the Listing Qualifications", "received written notice from the Listing Qualifications", "received a deficiency letter from", "received a letter from Nasdaq", "received a notice from Nasdaq", "received written notice from Nasdaq", "received notice from the NYSE", "received a notice from the NYSE", "received written notice from the NYSE"),
        "E": any_of("received a subpoena from", "received subpoenas from", "received a Wells notice", "received a civil investigative demand from", "received a grand jury subpoena"),
        "F": any_of("one customer accounted for approximately", "two customers accounted for", "three customers accounted for", "our largest customer accounted for", "one customer represented approximately", "two customers represented"),
        "G": any_of("we rely on a single supplier", "we depend on a single supplier", "sole source suppliers", "single source suppliers", "we depend on a limited number of suppliers", "we rely on a limited number of suppliers"),
        "H": any_of("we will need to raise additional capital", "we will need substantial additional funding", "we will require substantial additional funding", "we will need to raise substantial additional", "we will need to raise additional funds", "we will require additional capital to"),
        "I": any_of("we have a history of losses", "we have a history of net losses", "we have a history of operating losses", "we have incurred significant losses since our inception", "we have incurred net losses since our inception", "we have incurred significant losses since inception"),
        "J": any_of("we experienced a cybersecurity incident", "we identified a cybersecurity incident", "we detected a cybersecurity incident", "we experienced a ransomware attack", "the Company experienced a cybersecurity incident", "the Company identified a cybersecurity incident"),
        "K": any_of(*(f"{w} {v} {x}" for w in ("we", "the Company") for v in ("recorded", "recognized") for x in ("a goodwill impairment charge", "a non-cash goodwill impairment", "goodwill impairment charges", "a goodwill impairment of", "goodwill impairment of"))),
        "L": any_of("exports to China", "export controls on China", "restrictions on sales to China", "shipments to China", "sell our products in China", "license to export to China"),
        "M": any_of("controlled company within the meaning of", "controlled company exemption", "controlled company exemptions"),
        "O": any_of("not in compliance with certain financial covenants", "not in compliance with the financial covenants", "not in compliance with certain covenants", "not in compliance with our financial covenants", "obtained a waiver from the lenders", "obtained a waiver from our lenders", "obtained waivers from our lenders")}
AN_BASE = '"annual report pursuant to section 13"'                 # zdanie z okładki: ma je każdy raport roczny
AN_FORMS = "10-K,20-F"


def an_scan(start, end, who, step=31):
    """Raporty roczne z okresu: {numer: [cik, dzień, koniec roku, plik, litery ryzyk]}."""
    W, a = [], start
    while a <= end:
        W.append((a, min(end, iso_add(a, step - 1))))
        a = iso_add(a, step)
    asks = [(k, w) for w in W for k in ("", *AN_Q)]
    got = efts_many([(*w, AN_Q.get(k, AN_BASE)) for k, w in asks], AN_FORMS, 9900, 3)
    D, hit = {}, {}
    for (k, _), H in zip(asks, got):
        for h in H:
            z, (acc, f) = h["_source"], h["_id"].split(":", 1)
            c, ty = next((int(x) for x in z.get("ciks") or [] if int(x) in who), None), str(z.get("file_type"))
            if c is None or not re.match(r"10-K|20-F|EX-13", ty) or ty.endswith("/A"):
                continue
            if k:
                hit.setdefault(acc, set()).add(k)
            if not ty.startswith("EX"):
                D[acc] = [c, z.get("file_date"), z.get("period_ending"), f]
    return {a: [*v, "".join(sorted(hit.get(a, ())))] for a, v in D.items()}


def an_rows(D, cik, day):
    """Skrót dla strony: {ticker: [dzień raportu, koniec roku, link, ryzyka, ryzyka rok wcześniej albo None]}."""
    by, out = {}, {}
    for acc, v in D.items():
        by.setdefault(v[0], []).append((v[1], v[2] or v[1], acc, v[3], v[4]))
    for c, L in by.items():
        d, end, acc, f, k = max(L)
        if iso_gap(day, d) > 480:
            continue
        old = [x for x in L if 330 <= iso_gap(end, x[1]) <= 400]
        out[c] = [d, end, f"https://www.sec.gov/Archives/edgar/data/{c}/{acc.replace('-', '')}/{f}", k, max(old)[4] if old else None]
    return {t: out[c] for t, c in cik.items() if c in out}        # jedna firma może mieć kilka symboli, np. GOOG i GOOGL


def pro_annual(day):
    """Ryzyka z raportów rocznych: za pierwszym razem dwa lata, potem tylko ostatnie dni."""
    cik, D, today = PRO["m"].get("cik") or {}, dict(PRO["m"].get("an") or {}), day.isoformat()
    who = {v[0]: t for t, v in cik.items()}
    if not who:
        return None
    D.update(an_scan(iso_add(max(v[1] for v in D.values()), -6) if D else iso_add(today, -800), today, who))
    D = {a: v for a, v in D.items() if iso_gap(today, v[1]) <= 860}
    ours = PRO["m"].get("meta") or {}
    rows = an_rows(D, {t: v[0] for t, v in cik.items() if t in ours or not ours}, today)
    if not rows:
        print(f"  ! ryzyka: żaden z {len(D)} raportów rocznych nie pasuje do {len(ours)} spółek z tabeli")
    else:
        fb_put("swing/ryz", {"ts": time.time(), "j": json.dumps(rows, separators=(",", ":"))}, critical=False)
    return D


def pro_insiders(day):
    """swing/zak: zakupy zarządu z ostatnich 180 dni. Karty spółek odświeżają się co dwa tygodnie, więc świeże zakupy mogą dojść z opóźnieniem."""
    cut = iso_add(day.isoformat(), -180)
    rows = {t: L for t, v in (PRO["m"].get("meta") or {}).items() for L in [[x for x in v.get("z") or [] if x[0] >= cut]] if L}
    if rows:
        fb_put("swing/zak", {"ts": time.time(), "j": json.dumps(rows, ensure_ascii=False, separators=(",", ":"))}, critical=False)
    return len(rows)


def grow_row(f):
    """Czy firma rośnie, rok do roku: [koniec kwartału, zmiana zysku w mln, sprzedaż, marża z 12 mies., liczba akcji, akcje w mln].
    Te same wzory co w badaniu z 26.12.2026 (PLANY.md)."""
    q = [dt.date.fromisoformat(x) for x in (f or {}).get("q") or []]
    if len(q) < 9 or f.get("cur") != "USD" or not 350 < (q[-1] - q[-5]).days < 380:
        return None
    S = {k: ((f["r"].get(k) or [None])[0] or [None] * len(q)) for k in ("rev", "ni", "sh")}
    year = lambda k, a: sum(S[k][a:a + 4]) if None not in S[k][a:a + 4] else None
    n, (rev, ni, sh) = len(q), (S["rev"], S["ni"], S["sh"])
    s1, s0, n1, n0 = year("rev", n - 4), year("rev", n - 8), year("ni", n - 4), year("ni", n - 8)
    return [q[-1].isoformat(), r2(ni[-1] - ni[-5], 3) if None not in (ni[-1], ni[-5]) else None, r2(rev[-1] / rev[-5] - 1, 4) if rev[-1] is not None and (rev[-5] or 0) > 0 else None,
            r2(n1 / s1 - n0 / s0, 4) if None not in (n1, n0) and (s1 or 0) > 0 and (s0 or 0) > 0 else None, r2(sh[-1] / sh[-5] - 1, 4) if (sh[-1] or 0) > 0 and (sh[-5] or 0) > 0 else None, sh[-1]]


def grow_rank(rows, quotes, day):
    """Miejsce spółki 0-100 na tle rynku: średnia z miejsc w zysku (do wartości firmy), sprzedaży, marży i odwrotnie w nowych akcjach."""
    old, V = iso_add(day.isoformat(), -190), {}
    for t, r in rows.items():
        x = quotes.get(t) or {}
        p, vol = x.get("regularMarketPrice") or 0, x.get("averageDailyVolume3Month") or 0
        if r and len(r) > 6 and r[1] >= old and p >= 3 and p * vol >= 3e6:                         # tak jak w badaniu: cena od 3 $, obrót od 3 mln $ dziennie
            mc = (r[6] or 0) * p
            V[t] = [r[2] / mc if r[2] is not None and 20 < mc < 1e7 else None, r[3], r[4], -r[5] if r[5] is not None else None]
    if len(V) < 100:
        return {}
    R = pd.DataFrame.from_dict(V, orient="index", dtype=float)
    m = R.rank(pct=True).mean(axis=1)[R[[0, 1, 2]].notna().sum(axis=1) >= 2].rank(pct=True)
    return {t: int(min(99, v * 100)) for t, v in m.items()}


def pro_growing(names, day):
    """swing/gro: miejsce każdej spółki. swing/grh: co tydzień lista najlepszych 20%, żeby sprawdzian widział tylko to, co było wiadomo wcześniej."""
    from concurrent.futures import ThreadPoolExecutor
    idx, rows = fb_get("swing/fin_idx") or {}, {t: r for t, r in (PRO["m"].get("gro") or {}).items() if t in names}
    todo = [t for t in names if t in idx and (rows.get(t) or [""])[0] != idx[t]]
    if len(todo) > 500:
        F = fb_get("swing/fin") or {}
    else:
        with ThreadPoolExecutor(6) as ex:
            F = dict(zip(todo, ex.map(lambda t: fb_get(f"swing/fin/{t}"), todo)))
    for t in todo:
        if F.get(t):
            rows[t] = [idx[t], *(grow_row(json.loads(F[t])) or [])]
    rank = grow_rank(rows, RAWQ["q"] or market_quotes(max_age=1800), day)          # w weekend kursów w tym miejscu jeszcze nie ma
    if not rank:
        return None
    fb_put("swing/gro", {"ts": time.time(), "j": json.dumps({t: [v, *rows[t][1:2], *rows[t][3:6], 1 if (rows[t][2] or 0) > 0 else 0] for t, v in rank.items()}, separators=(",", ":"))}, critical=False)
    if max(fb_get("swing/grh") or {"": 0}) <= iso_add(day.isoformat(), -7):
        fb_put(f"swing/grh/{day.isoformat()}", " ".join(sorted(t for t, v in rank.items() if v >= 80)), critical=False)
    return rows


def pro_base(prices, names):
    """swing/baza: zamknięcia sprzed 5, 21 i 63 sesji. Strona dzieli przez nie bieżący kurs, więc siła branż jest zawsze aktualna."""
    C = {t: prices[t]["Close"].astype(float).dropna() for t in sorted(names) if prices.get(t) is not None}
    out, last = {k: [] for k in "tabc"}, max((c.index[-1] for c in C.values() if len(c)), default=None)
    for t, c in C.items():
        if len(c) > 6 and c.index[-1] == last:
            for k, v in zip("tabc", (t, *(r2(c.iloc[-1 - n], 4) if len(c) > n else None for n in (5, 21, 63)))):
                out[k].append(v)
    if len(out["t"]) < 100:
        return 0
    fb_put("swing/baza", {"ts": time.time(), "j": json.dumps({"d": last.date().isoformat(), **out}, separators=(",", ":"))}, critical=False)
    return len(out["t"])


PROBA_MIN = 60                                              # mniej wybić to za mało, żeby cokolwiek powiedzieć


def proba_rows(prices, meta, cik, an, rapm, snaps=None):
    """Wybicia Żółwi (20 i 55 dni) z ostatniego roku, każde z tym, co było wiadomo PRZED sesją wybicia.
    Zakup po cenie wybicia, stop 2N, wyjście na dołku z 10 lub 20 dni. Wynik w R: 1 R to kwota ryzykowana do stopu."""
    P = {t: df for t, df in prices.items() if t in meta and df is not None and len(df) >= 120}
    if len(P) < 100:
        return []
    days = max((df.index for df in P.values()), key=lambda i: (len(i), i[-1]))
    D, n, names = [f"{x:%Y-%m-%d}" for x in days], len(days), sorted(P)
    H, L, C, O, V = ({t: P[t][k].astype(float).reindex(days).values for t in names} for k in ("High", "Low", "Close", "Open", "Volume"))
    S = sorted({v.get("s") for t, v in meta.items() if t in P} - {None})
    with np.errstate(all="ignore"):
        ret = np.array([np.r_[0, C[t][1:] / C[t][:-1] - 1] for t in names])
        ret[np.abs(ret) > 1.5] = np.nan
        path = np.cumprod(1 + np.nan_to_num(np.array([np.nanmedian(np.where(np.array([meta[t].get("s") == s for t in names])[:, None], ret, np.nan), 0) for s in S])), 1)
        rank = np.full(path.shape, np.nan)
        rank[:, 63:] = (path[:, 63:] / path[:, :-63]).argsort(0).argsort(0)
    by = {}
    for v in an.values():
        by.setdefault(v[0], []).append((v[1], v[4]))
    out, snaps = [], {k: set(v.split()) for k, v in (snaps or {}).items()}
    sk = sorted(snaps)
    for t in names:
        h, lo, c, o, m, g = H[t], L[t], C[t], O[t], meta[t], rapm.get(t)
        if not (np.isfinite(h[:21]).all() and np.isfinite(c[:21]).all()):
            continue
        tr = np.fmax(h[1:] - lo[1:], np.fmax(abs(h[1:] - c[:-1]), abs(lo[1:] - c[:-1])))
        N = np.full(n, np.nan)
        N[20] = tr[:20].mean()
        for j in range(21, n):
            N[j] = (19 * N[j - 1] + tr[j - 1]) / 20 if np.isfinite(tr[j - 1]) else N[j - 1]
        dv = pd.Series(c * V[t]).rolling(20, min_periods=15).median().shift(1).values
        marks = [(bisect.bisect_right(D, a) if late else bisect.bisect_left(D, a), pts, rx) for a, pts, rx, late in ([(g[0], g[2], g[8], g[9]), *((z[0], z[1], z[2], z[3]) for z in g[10] or [])] if g else [])]
        risks = by.get((cik.get(t) or [0])[0]) or []
        for size, back in ((20, 10), (55, 20)):
            top = pd.Series(h).rolling(size, min_periods=size // 2).max().shift(1).values
            low = pd.Series(lo).rolling(back, min_periods=1).min().shift(1).values
            j = max(size, 21)
            while j < n - 1:
                u = N[j - 1]
                if not (h[j] > top[j] and u > 0 and c[j - 1] >= 2 and dv[j] >= 3e6):
                    j += 1
                    continue
                p, k, q = max(top[j], o[j]), j, None
                st = p - 2 * u
                while k < n:
                    if k == j:
                        q = st if c[k] <= st else None
                    else:
                        x = max(st, low[k])
                        q = min(x, o[k]) if lo[k] <= x else None
                    if q is not None:
                        break
                    k += 1
                k = min(k, n - 1)
                end = q if q is not None else c[k] if np.isfinite(c[k]) else p
                gm = max((z for z in marks if z[0] < j <= z[0] + 65), default=None)                     # reakcja na raport musi być znana przed sesją wybicia
                rm, d = max((x for x in risks if x[0] < D[j]), default=None), D[j]
                a, b = iso_add(d, -93), iso_add(d, -3)                                                 # zakup zarządu trafia do SEC po dwóch dniach roboczych
                who = {x[1] for x in m.get("z") or [] if a <= x[0] <= b and not x[5] and x[2] != "W"}
                sr = float(rank[S.index(m["s"]), j - 1]) if m.get("s") in S else float("nan")
                F = []
                if gm:
                    F += ["g6"] * (gm[1] >= 72) + ["g1"] * (gm[1] < 50)
                    if j <= gm[0] + 20 and gm[2] is not None:
                        F += ["r+"] * (gm[2] > .05) + ["r-"] * (gm[2] < -.05)
                if rm:
                    F += ["rs"] * any(x in rm[1] for x in "ABCDO") + ["rk"] * any(x in rm[1] for x in "AHI")
                k0 = bisect.bisect_left(sk, d) - 1                                                      # ostatnia lista sprzed wybicia, najwyżej sprzed trzech tygodni
                if k0 >= 0 and sk[k0] >= iso_add(d, -21):
                    F += ["gr"] * (t in snaps[sk[k0]])
                F += ["z1"] * (len(who) >= 1) + ["z2"] * (len(who) >= 2)
                if sr == sr:
                    F += ["b+"] * (sr >= len(S) - 3) + ["b-"] * (sr < 3)
                out.append((size, d, float(min(20, max(-3, (end - p) / (2 * u)))), float(end / p - 1), F))
                j = k + 1
    return out


def pro_proba(prices):
    """swing/proba: czy oceny, ryzyka, zakupy zarządu i siła branży poprawiały wynik wybić. Raz w tygodniu, w pełnym skanie."""
    M = PRO["m"]
    rows = proba_rows(prices, M.get("meta") or {}, M.get("cik") or {}, M.get("an") or {}, M.get("rapm") or json.loads((fb_get("swing/rapm") or {}).get("j") or "{}"), fb_get("swing/grh"))
    if len(rows) < 500:
        return None
    week = [dt.date.fromisoformat(x[1]).isocalendar()[:2] for x in rows]
    W, by = {w: i for i, w in enumerate(sorted(set(week)))}, {}
    for x, w in zip(rows, week):                            # porównujemy z innymi wybiciami z tego samego tygodnia, żeby hossa albo bessa nie udawała zalety
        by.setdefault((x[0], w), []).append(x[2])
    base = {k: sum(v) / len(v) for k, v in by.items()}
    ex, wi = np.array([x[2] - base[x[0], w] for x, w in zip(rows, week)]), np.array([W[w] for w in week])
    win, R, mid = np.array([x[3] > 0 for x in rows]), np.array([x[2] for x in rows]), sorted(x[1] for x in rows)[len(rows) // 2]
    first, B, out = np.array([x[1] < mid for x in rows]), np.random.default_rng(1).integers(0, len(W), (2000, len(W))), {}
    for k in ("g6", "g1", "r+", "r-", "rs", "rk", "z1", "z2", "b+", "b-", "gr"):
        m = np.array([k in x[4] for x in rows])
        if k == "gr" and m.any():                           # listy zbieramy od niedawna, więc połowy liczymy z ich własnego okresu
            own = sorted(x[1] for x, y in zip(rows, m) if y)
            first = np.array([x[1] < own[len(own) // 2] for x in rows])
        if m.sum() < PROBA_MIN or not (m & first).any() or not (m & ~first).any():
            out[k] = [int(m.sum())]
            continue
        s1, s0 = np.bincount(wi, ex * m, len(W)), np.bincount(wi, m, len(W))
        q = np.percentile(s1[B].sum(1) / np.maximum(s0[B].sum(1), 1), [.5, 99.5])                # próg 99%, bo przy dziesięciu porównaniach jedno na 95% trafia się przypadkiem
        h = [ex[m & first].mean(), ex[m & ~first].mean()]
        say = 1 if q[0] > 0 and min(h) > 0 else -1 if q[1] < 0 and max(h) < 0 else 0
        out[k] = [int(m.sum()), r2(ex[m].mean(), 3), r2(q[0], 3), r2(q[1], 3), r2(win[m].mean(), 3), say]
    fb_put("swing/proba", {"ts": time.time(), "j": json.dumps(clean({"a": min(x[1] for x in rows), "b": max(x[1] for x in rows), "n": len(rows), "r": r2(R.mean(), 3), "w": r2(win.mean(), 3), "g": out}), separators=(",", ":"))}, critical=False)
    return len(rows)


HALT_EVERY, EV_FAST = 120, 900                      # s: wstrzymania handlu co 2 minuty, zdarzenia w sesji i premarkecie co 15 (poza tym co godzinę)


def pro_every(k):
    return EV_FAST if k == "ev" and us_session() in ("regular", "pre") else PRO_EVERY[k]


def pro_halts(now):
    """swing/halt: same wstrzymania handlu, mały zapis obok swing/ev. Po awarii przerwa 10 minut, a strona zostaje przy poprzednich."""
    if now - PRO["ts"].get("halt", 0) < HALT_EVERY - 10:
        return
    PRO["ts"]["halt"] = now
    try:
        if not EXCH:
            load_universe()
        if EXCH:
            fb_put("swing/halt", {"ts": now, "j": json.dumps(ev_halts(), ensure_ascii=False, separators=(",", ":"))}, critical=False)
    except Exception as e:
        PRO["ts"]["halt"] = now + 480
        print(f"  ! wstrzymania: {e.__class__.__name__}")


def pro_update(mode):
    """Dane do okien Terminala Pro. Tabela rynku co przebieg, reszta według PRO_EVERY; po awarii ponowna próba za godzinę."""
    now, day, out = time.time(), now_eastern().date(), []
    if mode != "closed":
        pro_halts(now)
    pro_mk_more(now)
    if mode == "live":                                      # w pętli minutowej tylko ceny, razem z ruchami dnia
        if RAWQ["q"] and RAWQ["ts"] > PRO["ts"].get("px", 0):
            PRO["ts"]["px"] = RAWQ["ts"]
            pro_prices(RAWQ["q"])
        if now - PRO["ts"].get("ev", 0) < pro_every("ev"):
            return
    if PRO["m"] is None:
        z = fb_get("swing/pro") or {}
        PRO["m"] = {k: json.loads(z[k]) for k in ("cik", "fin", "short", "docs", "nd", "an", "gro") if z.get(k)}
        PRO["ts"].update({k: v for k, v in (z.get("ts") or {}).items() if v > PRO["ts"].get(k, 0)})
        PRO["m"]["meta"] = fb_get("swing/fmeta") or {}      # nie swing/meta: tam jest znacznik skanu, który po każdym skanie nadpisuje całość
        if len(PRO["m"]["meta"]) < len(fb_get("swing/fund_idx") or {}) * .9 or not any(v.get("z") for v in PRO["m"]["meta"].values()):          # brakuje spółek albo zakupów zarządu: skrót z kart zebranych wcześniej
            PRO["m"]["meta"].update({t: fund_meta(r) for t, r in (fb_get("swing/fund") or {}).items()})
            if PRO["m"]["meta"]:
                fb_put("swing/fmeta", PRO["m"]["meta"], critical=False, merge=True)
        if PRO["m"].get("an") and not fb_get("swing/ryz/ts"):                                 # raporty roczne już są, brakuje listy dla strony
            PRO["ts"]["an"] = 0
    if not EXCH:
        load_universe()
    due = lambda k: now - PRO["ts"].get(k, 0) > pro_every(k) - 60

    def job(k, run, save=True):
        if not due(k):
            return
        t0, PRO["ts"][k] = time.time(), now - pro_every(k) + 3600
        try:
            got = run()
            if got:
                PRO["ts"][k] = now
                if save:
                    PRO["m"][k] = got
                    fb_put("swing/pro", {k: json.dumps(clean(got), separators=(",", ":"))}, critical=False, merge=True)
                    if k == "cik":
                        fb_put("swing/cik", {t: v[0] for t, v in got.items()}, critical=False)
                out.append(f"{k} {got if isinstance(got, int) else len(got.get('r', got))} ({time.time() - t0:.0f} s)")
        except Exception as e:
            print(f"  ! Terminal Pro, {k}: {e.__class__.__name__}: {str(e)[:140]}")
        fb_put("swing/pro/ts", PRO["ts"], critical=False)
    if mode != "live":
        job("cik", pro_cik)
        job("fin", lambda: {str(c): v for c, v in pro_fin(day).items() if c in {x[0] for x in (PRO["m"].get("cik") or {}).values()}})
        job("short", lambda: (lambda z: z if z["r"] else None)(pro_short(day)))
        job("bench", pro_bench, save=False)
        job("mk3", pro_markets, save=False)          # nowa nazwa po zmianie danych (v25.22: futures bez dni wygaśnięcia), więc pobiera od razu po wgraniu
        job("yld", lambda: pro_yields(day), save=False)
    if mode in ("closed", "full", "ext"):
        job("docs", lambda: pro_docs(day))
    if mode in ("closed", "full"):
        job("an", lambda: pro_annual(day))
        job("nd", lambda: pro_newdebt(day))
        if (PRO["m"].get("nd") or {}).get("_", "") > iso_add(day.isoformat(), -365):          # brakuje jeszcze starszych: dalszy ciąg za pół godziny
            PRO["ts"]["nd"] = min(PRO["ts"].get("nd", 0), now - PRO_EVERY["nd"] + 1800)
    job("ev", lambda: pro_events(day), save=False)
    job("mood", lambda: pro_mood(day), save=False)
    if mode == "closed":
        names = fb_get("swing/term_idx") or {}
        out.append(f"historia {pro_hist([*BENCH, *sorted(names)], 400)}")
    elif mode in ("full", "ext"):
        names = fb_get("swing/term_idx") or {}
    if mode in ("closed", "full", "ext"):                   # sprawozdania i powiązania z SEC: po trochu, od największych spółek
        first = [r["ticker"] for r in ((LAST_PAYLOAD.get("obj") or {}).get("results") or [])]
        order = [t for t in dict.fromkeys(first + sorted(names, key=lambda t: -((RAWQ["q"].get(t) or {}).get("marketCap") or 0))) if t in names]
        k = 60 if mode == "ext" else 300
        out.append(f"sprawozdania {pro_batch('fin', order, pro_facts, 30, k, force=dict.fromkeys(order, KAP_FIX))}, powiązania {pro_batch('men', order, lambda t: pro_mentions(t, names[t]), 90, k // 3, 90)}")
        pump = [r["t"] for r in sorted((fb_get("swing/pump/rows") or {}).values(), key=lambda r: r.get("d") or "", reverse=True) if r.get("t")]
        known = [t for t in dict.fromkeys([*pump, *order]) if t in (PRO['m'].get('cik') or {})]
        out.append(f"dodruk i dług {pro_capital(known)}")
        try:
            out.append(f"listy raportów {pro_subs(known, [*first, *pump[:80]])}")
        except Exception as e:
            print(f"  ! listy raportów: {e.__class__.__name__}: {str(e)[:140]}")
        try:
            out.append(f"oceny raportów {pro_reports(names, mode == 'full')}")
        except Exception as e:                              # oceny to dodatek, reszta okien ma działać dalej
            print(f"  ! oceny raportów: {e.__class__.__name__}: {str(e)[:140]}")
        PRO["m"]["names"], nd = names, PRO["m"].get("nd") or {}
        job("zak", lambda: pro_insiders(day), save=False)
        job("gro", lambda: pro_growing(names, day))
        px = EXTRA.get("prices") or {}
        if mode == "full" and px:
            try:
                out.append(f"siła branż {pro_base(px, names)}")
            except Exception as e:
                print(f"  ! siła branż: {e.__class__.__name__}: {str(e)[:140]}")
            job("proba", lambda: pro_proba(px), save=False)
        cost = lambda t: ((PRO["m"].get("kapm") or {}).get(t) or [None] * 7)[6] or 0
        D = [t for t in dict.fromkeys([*pump, *order]) if str(((PRO["m"].get("cik") or {}).get(t) or [0])[0]) in nd]
        out.append(f"newsy o długu {pro_batch('nh', sorted(D[:400], key=lambda t: cost(t) < .07), debt_news, 3, 40, 60)}")
    if mode in ("quick", "full", "ext") or (mode == "closed" and out):
        q = market_quotes(max_age=1800)
        if q:
            PRO["m"]["meta"] = {**(PRO["m"].get("meta") or {}), **(fb_get("swing/fmeta") or {})}
            out.append(f"tabela rynku {pro_table(q)}")
            pro_prices(q)
    if out:
        print(f"Terminal Pro: {', '.join(out)} ({time.time() - now:.0f} s).")


def naive(df):
    return df.set_axis(df.index.tz_localize(None)) if getattr(df.index, "tz", None) is not None else df


def sys_eval(e, df, spy):
    """Wynik typu jak w badaniu: wejście na otwarciu następnej sesji, wyjście po SYS_H sesjach. Obok wynik ze stopem 2N i S&P 500 w tym samym czasie.
    Wszystko liczymy od nowa z notowań, więc split niczego nie psuje."""
    df = naive(df).dropna(subset=["Open", "High", "Low", "Close"])
    d0, side, h = pd.Timestamp(e["d"]), -1 if e["s"] == "bs" else 1, SYS_H[e["s"]]
    if d0 not in df.index:
        return
    c0 = float(df["Close"][d0])
    k = c0 / e["p"] if e.get("p") else 1               # przeliczenie N i ceny po splicie
    e.update(p=r2(c0, 4), n=r2(e["n"] * k, 4))
    w = df[df.index > d0].head(h)
    e["i"] = len(w)
    if not len(w):
        return
    o = float(w["Open"].iloc[0])
    stop, x = o - side * 2 * e["n"], None
    for op, hi, lo in zip(w["Open"], w["High"], w["Low"]):
        if (lo <= stop) if side > 0 else (hi >= stop):
            x = min(op, stop) if side > 0 else max(op, stop)
            break
    last = float(w["Close"].iloc[-1])
    e.update(e=r2(o, 4), st=r2(stop, 4), lp=r2(last, 4), r=r2(side * (last / o - 1), 4), rs=r2(side * ((x or last) / o - 1), 4), hit=1 if x else None,
             pk=r2(side * (float(w["High"].max() if side > 0 else w["Low"].min()) / o - 1), 4), ld=w.index[-1].date().isoformat())
    s = spy[(spy.index >= w.index[0]) & (spy.index <= w.index[-1])]
    if len(s):
        e["sp"] = r2(float(s["Close"].iloc[-1]) / float(s["Open"].iloc[0]) - 1, 4)
    if len(w) >= h:
        e["end"] = 1


def sys_update(prices, spy_df, recs):
    """Po wieczornym pełnym skanie: nowe typy, wyniki trwających i zapis do swing/top."""
    log = sys_load()
    if log is None or spy_df is None or len(spy_df) < 200:
        return None
    t0, spy = time.time(), naive(spy_df).dropna(subset=["Close"])
    day, F = spy.index[-1], []
    for t, df in prices.items():
        if len(df) < 245 or not re.fullmatch(r"[A-Z]{1,5}", t) or (EXCH and t not in EXCH) or not float(df["Close"].iloc[-1]) > SYS_PRICE:
            continue
        if float((df["Close"] * df["Volume"]).tail(20).mean()) <= SYS_DV or pinned(df):                 # w trakcie wykupu: kurs już nie urośnie
            continue
        f = sys_table(naive(df))
        if f is not None and f.index[-1] == day:
            F.append(f.iloc[[-1]].assign(t=t, d=day))
    if len(F) < 20:
        print(f"Top typy: za mało spółek z pełnymi danymi ({len(F)}), pomijam.")
        return None
    P, d = sys_pick(pd.concat(F, ignore_index=True), spy["Close"].astype(float)), day.date().isoformat()
    picks = sorted({t for q in P.values() for t in q.t})
    base, quotes, sec, earn = {r["ticker"]: r for r in recs}, {}, fb_get("swing/sectors") or {}, dict(EXTRA.get("earnings") or fb_get("swing/earnings") or {})
    try:
        quotes = {x["symbol"]: x for i in range(0, len(picks), 200) for x in yahoo_quotes(picks[i:i + 200])}
    except Exception as e:
        print(f"  ! Top typy: nazwy spółek: {e.__class__.__name__}: {str(e)[:120]}")
    known_names = (PRO["m"] or {}).get("names") or fb_get("swing/term_idx") or {}          # gdy Yahoo odmówi, nazwy zna już Terminal
    for old in log.values():
        if not old.get("name"):
            old["name"] = sv(known_names.get(old.get("t")))[:40]
    if fetch_sectors(picks, sec, limit=40):
        fb_put("swing/sectors", {t: sec[t] for t in picks if t in sec}, critical=False, merge=True)
    if fetch_earnings(picks, earn, budget_s=40):
        fb_put("swing/earnings", {t: earn[t] for t in picks if t in earn}, critical=False, merge=True)
    active, out = {(e["s"], e["t"]) for e in log.values() if not e.get("end")}, {}
    for key, q in P.items():
        out[key] = []
        for i, x in enumerate(q.itertuples(), 1):
            b, y, er = base.get(x.t) or {}, quotes.get(x.t) or {}, (earn.get(x.t) or {}).get("d")
            name = sv(b.get("name") or y.get("longName") or y.get("shortName") or known_names.get(x.t))[:40]
            out[key].append({"t": x.t, "name": name, "sec": sec.get(x.t) if sec.get(x.t) != "-" else None, "p": r2(x.c, 4), "n": r2(x.n, 4), "mom": r2(x.mom, 4), "r90": r2(x.r90, 4), "rsi2": r2(x.rsi2, 1), "s200": r2(x.s200, 4),
                             "h252": r2(x.h252, 4), "clen": r2(x.clen, 2), "atrp": r2(x.atrp, 4), "dv": r2(x.dv, 0), "mc": y.get("marketCap"), "earn": er if er and er != "-" else None, "sc": b.get("score")})
            if (key, x.t) not in active:
                log[f"{key}_{d}_{x.t}"] = {"s": key, "t": x.t, "name": name, "d": d, "p": r2(x.c, 4), "n": r2(x.n, 4), "k": i}
    todo = [e for e in log.values() if not e.get("end")]
    miss = sorted({e["t"] for e in todo} - set(prices))
    if miss:
        prices.update(download_prices(miss, period="1y", track=False))
    for e in todo:
        if prices.get(e["t"]) is not None and len(prices[e["t"]]):
            sys_eval(e, prices[e["t"]], spy)
        if not e.get("end") and (now_eastern().date() - dt.date.fromisoformat(e["d"])).days > SYS_H[e["s"]] * 2 + 15:
            e["end"] = 1                                 # spółka zniknęła z giełdy: zostaje ostatnia znana cena
    cut = (now_eastern().date() - dt.timedelta(days=SYS_KEEP)).isoformat()
    SYSD["log"] = dict(sorted(((k, e) for k, e in log.items() if e["d"] >= cut), key=lambda z: z[1]["d"], reverse=True)[:SYS_MAX])
    c = spy["Close"].astype(float)
    m200, m50 = c.rolling(200).mean(), c.rolling(50).mean()
    under = c < m200
    mkt = {"up": 0 if under.iloc[-1] else 1, "p": r2(c.iloc[-1]), "m200": r2(m200.iloc[-1]), "m50": r2(m50.iloc[-1]), "rsi2": r2(rsi2_of(c).iloc[-1], 1), "hi": r2(c.iloc[-1] / c.tail(252).max() - 1, 4),
           "days": int((under[::-1] == under.iloc[-1]).cumprod().sum()), "br": ((EXTRA.get("market") or {}).get("breadth") or {}).get("pct_above_sma50")}
    fb_put("swing/top", {"ts": time.time(), "d": d, "univ": len(F), "mkt": mkt, "sys": out, "log": SYSD["log"]}, critical=False)
    print(f"Top typy: sprawdzono {len(F)} spółek, " + ", ".join(f"{k} {len(v)}" for k, v in out.items()) + f", w dzienniku {len(SYSD['log'])} ({time.time() - t0:.0f} s).")
    return out


def after_scan(mode, recs):
    """Sygnały i wykresy po skanie. To dodatki: awaria nie może zepsuć głównych wyników."""
    prices, full = EXTRA.get("prices") or {}, mode == "full"
    try:
        if full:
            signals_update(prices, MKT_PX.get("SPY"))
    except Exception as e:
        print(f"  ! sygnały pominięte: {e.__class__.__name__}: {e}")
    try:
        if full:
            sim2_update(prices)
    except Exception as e:
        print(f"  ! Symulator 2 pominięty: {e.__class__.__name__}: {e}")
    try:
        if full:
            turtle2_update()
    except Exception as e:
        print(f"  ! Żółw 2 pominięty: {e.__class__.__name__}: {e}")
    try:
        if full:
            sys_update(prices, MKT_PX.get("SPY"), recs)
    except Exception as e:
        print(f"  ! Top typy pominięte: {e.__class__.__name__}: {e}")
    try:
        pump_load()
        sys_load()
        tick = {r["ticker"] for r in recs} | live_extra()
        ours = sorted(tick | set(EXTRA.get("tracker") or {}))          # nasze spółki najpierw, potem reszta płynnego rynku (karta w Terminalu)
        n = charts_daily_save(prices, list(dict.fromkeys(ours + (liquid_tickers(prices) if full else []))), full)
        if full or not INTRA:
            live_quotes(sorted(tick))                      # po sesji: komplet świec z całego dnia
            charts_intraday_save()
            charts_minute_save(tick)
        long = charts_long_save(tick, full)
        print(f"Wykresy: dzienne {n}, 5-minutowe {len(INTRA)}, długie {long}.")
    except Exception as e:
        print(f"  ! wykresy pominięte: {e.__class__.__name__}: {e}")


def buzz_safe(mode, alerts=False):
    """mode: full/quick po skanie; live, ext i closed (w sesji, poza nią i w weekend) najwyżej co BUZZ_EVERY sekund."""
    try:
        if not FB["url"]:
            return
        if mode in ("live", "ext", "closed"):
            last = max(BUZZ["ts"], (fb_get("swing/buzz/generated_ts") or 0) if mode != "live" else 0)
            if time.time() - last < BUZZ_EVERY - 20:
                return
            BUZZ["ts"] = time.time()                       # także po nieudanej próbie: nie ponawiamy co minutę
        ape = fetch_apewisdom() if mode in ("live", "closed") else EXTRA.get("ape")
        if ape and run_buzz(ape, full=mode == "full") and alerts:
            run_alerts("buzz", {"results": BUZZ["rows"]})
    except Exception as e:
        print(f"  ! zakładka Głośno pominięta: {e.__class__.__name__}: {e}")


def evaluate_tracker(tr, prices, spy_df, on_list, mf_now=None):
    rows = []
    gperf = {k: [] for k, _ in TRACK_GROUPS}
    spy_c = spy_df["Close"].dropna() if spy_df is not None else None
    spy_dates = [x.date().isoformat() for x in spy_c.index] if spy_c is not None else []
    for t, e in tr.items():
        df = prices.get(t)
        if df is None or df.empty or not e.get("d"):
            continue
        df = df.dropna(subset=["Close"])
        dates = [x.date().isoformat() for x in df.index]
        d = e["d"]
        if d not in dates:
            later = [k for k, x in enumerate(dates) if x >= d]
            if not later:
                continue
            i0 = later[0]
        else:
            i0 = dates.index(d)
        c, h, lo = df["Close"].astype(float).values, df["High"].astype(float).values, df["Low"].astype(float).values
        p0 = float(c[i0])
        if p0 <= 0:
            continue
        days = len(c) - 1 - i0
        row = {"t": t, "d": d, "g0": e.get("g0") or [], "g": e.get("g") or [], "s": e.get("s"), "p0": r2(p0),
               "p": r2(c[-1]), "ret": r2(c[-1] / p0 - 1, 4), "days": days, "on": 1 if t in on_list else 0, "mfn": 1 if t in (mf_now or ()) else 0,
               "n": e.get("n"), "last": e.get("last"),
               "mfe": r2(h[i0 + 1:].max() / p0 - 1, 4) if days > 0 else None,
               "mae": r2(lo[i0 + 1:].min() / p0 - 1, 4) if days > 0 else None}
        for hz in TRACK_H:
            row[f"r{hz}"] = r2(c[i0 + hz] / p0 - 1, 4) if i0 + hz < len(c) else None
        if spy_c is not None and d in spy_dates:
            j = spy_dates.index(d)
            sb = float(spy_c.iloc[j])
            row["xret"] = r2(row["ret"] - (float(spy_c.iloc[-1]) / sb - 1), 4)
            for hz in TRACK_H:
                if row[f"r{hz}"] is not None and j + hz < len(spy_c):
                    row[f"x{hz}"] = r2(row[f"r{hz}"] - (float(spy_c.iloc[j + hz]) / sb - 1), 4)
        gd = e.get("gd") or {g: d for g in (e.get("g0") or [])}
        row["gd"] = gd
        for key, _ in TRACK_GROUPS:
            dd = d if key == "all" else gd.get(key)
            if dd:
                pf = _perf(df, dd, spy_c, spy_dates)
                if pf:
                    gperf[key].append(pf)
        if gd.get("mf"):
            try:
                pm = _perf_full(df, gd["mf"])
                if pm:
                    row["mfp"] = pm
            except Exception:
                pass
        if e.get("tp"):
            try:
                sim = _sim_turtle(df, e["tp"])
                if sim:
                    row["tt"] = dict(sim, sys=e["tp"]["sys"], broke=e["tp"].get("broke", 0), lvl=e["tp"].get("lvl"))
            except Exception:
                pass
        rows.append(row)

    def grp(key):
        members = [r for r in rows if key == "all" or key in (r.get("gd") or {})]
        pf = gperf[key]
        out = {"n": len(members), "n_eval": len(pf)}
        if pf:
            st = _stats([x["ret"] for x in pf])
            out.update(avg=st.get("avg"), med=st.get("med"), win=st.get("win"))
            xs = [x["xret"] for x in pf if x.get("xret") is not None]
            out["exc"] = sum(xs) / len(xs) if xs else None
            for hz in (5, 10, 20):
                sh = _stats([x.get(f"r{hz}") for x in pf if x.get(f"r{hz}") is not None])
                if sh.get("n"):
                    xh = [x[f"x{hz}"] for x in pf if x.get(f"x{hz}") is not None]
                    out[f"h{hz}"] = {"n": sh["n"], "avg": sh["avg"], "win": sh["win"], "exc": (sum(xh) / len(xh)) if xh else None}
        tts = [r["tt"] for r in members if r.get("tt")]
        closed = [x for x in tts if x["st"] in ("stop", "exit")]
        if tts:
            out["tt"] = {"setups": len(tts), "closed": len(closed), "open": sum(1 for x in tts if x["st"] == "open"),
                         "nofill": sum(1 for x in tts if x["st"] == "nofill"),
                         "win": (sum(1 for x in closed if x["R"] > 0) / len(closed)) if closed else None,
                         "avgR": (sum(x["R"] for x in closed) / len(closed)) if closed else None,
                         "openR": (sum(x["R"] for x in tts if x["st"] == "open") / max(1, sum(1 for x in tts if x["st"] == "open")))
                         if any(x["st"] == "open" for x in tts) else None}
        return out
    groups = [dict(key=k, label=l, **grp(k)) for k, l in TRACK_GROUPS]
    rows.sort(key=lambda r: (r["d"], r.get("s") or 0), reverse=True)
    return {"generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "tracked": len(tr), "evaluated": len(rows),
            "first": min((e["d"] for e in tr.values() if e.get("d")), default=None),
            "groups": groups, "rows": rows[:1000]}


# --------------------------------------------------------------------------- #
# Lista ★ i pozycje z dziennika (synchronizowane ze stroną), alerty Telegram
# --------------------------------------------------------------------------- #
USER_STATE = {"watch": [], "open_trades": []}


def load_user_state():
    """Czyta z Firebase listę ★ i otwarte pozycje zapisane przez stronę (wymaga sekretu SYNC_CODE)."""
    code = os.environ.get("SYNC_CODE", "").strip()
    USER_STATE.update(watch=[], open_trades=[], closed=[], acc=None, risk=None)
    if not code or not FB["url"]:
        SOURCE_STATUS["synchronizacja"] = "pominięte (brak SYNC_CODE)"
        return USER_STATE
    raw = fb_get(f"user/{code}/state")
    try:
        st = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except Exception:
        st = {}
    watch = st.get("watch") or {}
    if isinstance(watch, dict):
        USER_STATE["watch"] = sorted(t for t, v in watch.items()
                                     if isinstance(v, dict) and v.get("on") and re.fullmatch(r"[A-Z]{1,5}", t))
    trades = st.get("trades") or {}
    if isinstance(trades, dict):
        for tr in trades.values():
            if isinstance(tr, dict) and not tr.get("d") and tr.get("xp") is None and tr.get("t"):
                USER_STATE["open_trades"].append(tr)
        for tr in trades.values():
            try:
                if not tr.get("d") and tr.get("xp") is not None:
                    USER_STATE["closed"].append((str(tr.get("cd") or ""), (tr["xp"] - tr["en"]) * tr["q"] * (-1 if tr.get("sd") == "S" else 1)))
            except (AttributeError, KeyError, TypeError):
                continue
    cfg = st.get("cfg") if isinstance(st.get("cfg"), dict) else {}
    for k, lo, hi in (("acc", 100, 1e8), ("risk", 0.1, 5)):
        v = (cfg.get(k) or {}).get("v") if isinstance(cfg.get(k), dict) else None
        if isinstance(v, (int, float)) and lo <= v <= hi:
            USER_STATE[k] = v
    SOURCE_STATUS["synchronizacja"] = f"ok ({len(USER_STATE['watch'])} ★, {len(USER_STATE['open_trades'])} pozycji)"
    return USER_STATE


def load_prev_latest():
    """Poprzedni wynik z bazy (do trybu szybkiego, premarketu i porównań w alertach) – pobierany raz."""
    if not PREV["loaded"]:
        PREV["loaded"] = True
        d = fb_get("swing/latest") if FB["url"] else None
        if isinstance(d, dict):
            res = d.get("results") or []
            d["results"] = list(res.values()) if isinstance(res, dict) else res
            PREV["latest"] = d
    return PREV["latest"]


def watch_tickers():
    s = set(USER_STATE.get("watch", []))
    s |= {x["t"] for x in USER_STATE.get("open_trades", []) if x.get("t")}
    return {t for t in s if re.fullmatch(r"[A-Z]{1,5}", t)}


def tg_redact(msg):
    return re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot***", str(msg))


def tg_token():
    return os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()


def tg_chat_id(discover=False):
    """ID czatu: z sekretu TELEGRAM_CHAT_ID, z bazy (/private/tg_chat) albo – przy teście – z wiadomości wysłanej botowi."""
    c = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if c:
        return c
    if FB["url"]:
        v = fb_get("private/tg_chat")
        if v:
            return str(v)
    if discover and tg_token():
        try:
            r = requests.get(f"https://api.telegram.org/bot{tg_token()}/getUpdates", timeout=20)
            if r.status_code in (401, 404):
                SOURCE_STATUS["telegram"] = "zły klucz bota (TELEGRAM_BOT_TOKEN)"
                print("  ! Telegram: zły klucz bota – skopiuj go jeszcze raz z BotFather")
                return None
            ups = r.json().get("result", [])
        except Exception as e:
            print("  ! Telegram getUpdates:", tg_redact(e))
            return None
        chats = [u["message"]["chat"] for u in ups
                 if isinstance(u.get("message"), dict) and u["message"].get("chat", {}).get("type") == "private"]
        if chats:
            cid = str(chats[-1]["id"])
            if FB["url"]:
                fb_put("private/tg_chat", cid, critical=False)
            return cid
    return None


def quiet_now():
    """Ciche godziny (czas UK): wiadomość przychodzi bez dźwięku. ALERT_QUIET="22-7" (domyślnie), "off" = bez ciszy."""
    q = (os.environ.get("ALERT_QUIET") or "22-7").strip()     # pusty sekret = domyślnie 22-7; "off" wyłącza
    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", q)
    if not m:
        return False
    a, b = int(m.group(1)), int(m.group(2))
    try:
        from zoneinfo import ZoneInfo
        h = now_eastern().astimezone(ZoneInfo("Europe/London")).hour
    except Exception:
        h = dt.datetime.utcnow().hour
    return (a <= h or h < b) if a > b else (a <= h < b)


def tg_send(text, silent=False, chat=None):
    """chat = kanał dla znajomych; bez niego wiadomość idzie do właściciela."""
    src, tok = "telegram_kanal" if chat else "telegram", tg_token()
    if not tok:
        SOURCE_STATUS["telegram"] = "pominięte (brak TELEGRAM_BOT_TOKEN)"
        return False
    to = chat or tg_chat_id()
    if not to:
        SOURCE_STATUS["telegram"] = "brak czatu (uruchom test Telegrama)"
        return False
    if len(text) > 3900:                               # limit Telegrama: dziel między spółkami zamiast ucinać koniec
        cut = max(text.rfind("\n\n", 0, 3900), 0) or 3900
        return tg_send(text[:cut], silent, chat) and tg_send(text[cut:].lstrip("\n"), silent, chat)
    try:
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                          json={"chat_id": to, "text": text, "disable_web_page_preview": True,
                                "disable_notification": bool(silent)}, timeout=20)
        if not r.ok:
            SOURCE_STATUS[src] = f"błąd {r.status_code}"
            print("  ! Telegram:", tg_redact(r.text[:200]))
            return False
        SOURCE_STATUS[src] = "ok"
        return True
    except Exception as e:
        SOURCE_STATUS[src] = "błąd"
        print("  ! Telegram:", tg_redact(e))
        return False


def tg_connect():
    """Czy bot ma dokąd pisać. Przy pierwszym połączeniu sam znajduje rozmowę (po naciśnięciu Start) i wita się."""
    if not tg_token():
        return False
    if tg_chat_id():
        return True
    if not tg_chat_id(discover=True):
        SOURCE_STATUS.setdefault("telegram", "czeka na Start w rozmowie z botem")
        return False
    print("Telegram: połączono z rozmową.")
    return tg_send("✅ Swing Scanner połączony. Będę pisać, gdy pojawi się dobry czas na wejście (ze stop lossem), "
                   "gdy o małej spółce zrobi się głośno na Reddicie albo gdy Twoja pozycja dojdzie do stopu.")


# Kanał dla znajomych: te same sygnały co u właściciela, ale bez jego ★, pozycji i kapitału
CHAN = {"ts": 0.0, "id": None}
CHAN_EVERY = 600                                   # s: co ile sprawdzamy, czy właściciel dodał bota do kanału albo go usunął


def tg_api(method, **params):
    """Odpowiedź Telegrama albo None (z powodem w logu, bez klucza)."""
    try:
        d = requests.get(f"https://api.telegram.org/bot{tg_token()}/{method}", params=params, timeout=20).json()
        if d.get("ok"):
            return d.get("result")
        print(f"  ! Telegram {method}: {tg_redact(d.get('description'))}")
    except Exception as e:
        print(f"  ! Telegram {method}: {tg_redact(e)}")
    return None


def tg_channel(force=False):
    """ID kanału albo None. Kanał podłącza się sam, gdy właściciel doda do niego bota jako administratora.
    Liczy się tylko właściciel (Telegram podaje, kto dodał bota), więc nikt obcy nie podepnie swojego kanału."""
    if not force and time.time() - CHAN["ts"] < CHAN_EVERY:
        return CHAN["id"]
    CHAN["ts"] = time.time()
    own, cur = tg_chat_id(), fb_get("private/tg_channel")
    if cur is None and CHAN["id"]:                     # baza chwilowo nie odpowiada: zostaje to, co znamy
        return CHAN["id"]
    cur = cur or {}
    cid, last = cur.get("id"), cur.get("u") or 0
    ups = tg_api("getUpdates", limit=100) or []
    if force:                                          # do logów same liczby i rodzaje, bez nazw i numerów
        kinds = [f"{k} ({(v.get('chat') or {}).get('type')})" for u in ups for k, v in u.items() if k != "update_id" and isinstance(v, dict)]
        print(f"Telegram, kanał: {'podłączony' if cid else 'niepodłączony'}, nowe zdarzenia: " + (", ".join(f"{k} × {kinds.count(k)}" for k in sorted(set(kinds))) or "brak"))
    new, right = cid, True
    for u in ups:
        post = (u.get("channel_post") or {}).get("chat") or {}
        if post.get("type") == "channel" and not new and own and u.get("update_id", 0) > last:      # drugi sposób: dowolny wpis na kanale właściciela
            adm = tg_api("getChatAdministrators", chat_id=post["id"])
            if adm is not None:
                last = u["update_id"]
                if any(a.get("status") == "creator" and str((a.get("user") or {}).get("id")) == str(own) for a in adm):
                    new, right = str(post["id"]), True
            continue
        m = u.get("my_chat_member") or {}
        c, st = m.get("chat") or {}, m.get("new_chat_member") or {}
        if u.get("update_id", 0) <= last or c.get("type") != "channel" or not own or str((m.get("from") or {}).get("id")) != str(own):
            continue
        last = u["update_id"]
        if st.get("status") == "administrator":
            new, right = str(c["id"]), bool(st.get("can_post_messages"))
        elif str(c["id"]) == new:
            new, right = None, True
    if last != (cur.get("u") or 0):
        if new and not right:
            tg_send("⚠️ Bot jest na kanale, ale nie może tam pisać. Wejdź w ustawienia kanału → Administratorzy → bot i włącz publikowanie wiadomości.")
            new = None
        # najpierw zapis (gdyby baza nie odpowiadała, powitanie nie będzie się powtarzać), potem wiadomości
        if not fb_put("private/tg_channel", {"id": new, "u": last}, critical=False):
            new = cid
        elif new and new != cid:
            chan_seed()
            if tg_send(f"👋 Tu będą przychodzić sygnały ze Swing Scannera: spółki z USA, które właśnie spełniają nasze warunki. "
                       f"To pomysły do sprawdzenia, nie porada.\n\nWszystkie sygnały i ich wyniki: {SITE}", chat=new):
                tg_send("✅ Kanał podłączony. Nowe sygnały będą szły też tam, bez Twoich ★, pozycji i kapitału. Możesz wysłać znajomym link z zaproszeniem.")
        elif cid and not new:
            tg_send("Kanał odłączony. Sygnały przychodzą teraz tylko tutaj.")
    CHAN["id"] = new
    return new


def chan_seed():
    """Kanał zaczyna od nowych sygnałów: to, co już wysłano właścicielowi, uznajemy za znane."""
    st = fb_get("private/alert_state") or {}
    st = {"date": st.get("date"), "keys": st.get("keys") or [], "seen": st.get("seen") or {}, "ok": 1}
    fb_put("private/alert_state_ch", st, critical=False)
    return st


def telegram_test():
    if not tg_token():
        sys.exit("Brak sekretu TELEGRAM_BOT_TOKEN w GitHubie (Settings → Secrets and variables → Actions).")
    chat = tg_chat_id(discover=True)
    if not chat:
        sys.exit("Nie znalazłem Twojej rozmowy z botem. Otwórz bota w Telegramie, naciśnij Start (albo napisz „hej”) "
                 "i uruchom ten test ponownie w ciągu doby.")
    ok = tg_send("✅ Swing Scanner: połączenie z Telegramem działa. Alerty będą przychodzić tutaj.")
    tg_channel(force=True)
    print("Wiadomość testowa wysłana." if ok else "Nie udało się wysłać wiadomości testowej.")
    if not ok:
        sys.exit(1)


def _pct(x, d=1):
    return "–" if x is None else f"{x * 100:+.{d}f}%"


ALERT_OK_SCORE, ALERT_REPEAT_DAYS = 50, 5
CAPITAL, RISK_1N = 1000, 1.0           # domyślny kapitał w $ i % kapitału na ruch o 1N (stop 2N = 2%)
SITE = "https://bahuc.github.io/swing-scanner/"


def live_moment(r):
    """Moment wejścia razem z trwającą sesją – te same zasady co moment(r) na stronie."""
    base, why = r.get("moment"), r.get("moment_why") or ""
    if PIN_FLAG in (r.get("flags") or []):
        return None, PIN_WHY
    s, lv, a, t = r.get("spark_close") or [], r.get("live") or {}, r.get("atr"), r.get("turtle") or {}
    if not (len(s) > 5 and a and lv.get("p") and lv.get("prev") and time.time() - (lv.get("ts") or 0) < 1200
            and abs(lv["prev"] / s[-1] - 1) < 0.01):
        return base, why
    p = lv["p"]
    g, rise = p / s[-5] - 1, (p - s[-5]) / a
    mf = r["mf_live"] if r.get("mf_live") is not None else r.get("mf")
    if g > 0.25 or base == "late":
        return "late", why
    hi = lv.get("hi") or p
    lvl = t["hi20"] if t.get("hi20") and hi > t["hi20"] else t.get("prior20") if t.get("st") in ("s1", "s2") else None
    s2 = t.get("st") == "s2" or (t.get("hi55") and hi > t["hi55"])
    over = (p - lvl) / a if lvl else None
    if (over is not None and over > 1) or ((lvl or mf) and rise > 3):
        return "far", why
    good = None
    if (base == "dip" or (base == "earn" and "RSI" in why)) and (p - lv["prev"]) / a <= 1:
        good = "dip", why
    elif over is not None and 0 <= over <= 0.5 and (s2 or t.get("s1_last") != "win"):
        good = "ok", f"wybicie, a cena jest tylko {over:.1f} ATR nad poziomem {lvl:.2f}"
    elif mf and r.get("sma50_dist") is not None and p > r["price"] / (1 + r["sma50_dist"]):
        good = "ok", "spełnia Mój filtr, jest nad średnią z 50 dni i nie uciekła"
    if good:
        d = r.get("earnings_days")
        return ("earn", good[1]) if d is not None and 0 <= d <= 7 else good
    return None, ""


def risk_base(acc, closed, year):
    """Zasada Żółwi: każde 10% straty od początku roku zmniejsza kwotę do obliczeń o 20%, aż kapitał wróci do punktu startu.
    closed = [(data zamknięcia, wynik w $)]. Te same zasady co riskBase() na stronie."""
    eq, base, need = 0.0, float(acc), acc * 0.1
    for _, pl in sorted(x for x in closed if x[0][:4] == str(year)):
        eq += pl
        if eq >= 0:
            base, need = float(acc), acc * 0.1
        while eq <= -need + 1e-9 and base > acc * 0.05:
            base *= 0.8
            need += base * 0.1
    return base


PUBLIC = {"on": False}                             # True tylko podczas układania wiadomości na kanał


def qty_of(x):
    return math.floor(x + 1e-9) if x >= 1 else math.floor(x * 1000) / 1000


def plan_qty(price, n, acc, careful):
    """Dwie linie: kupno za cały kapitał i ostrożne (strata na stopie ok. 2% kapitału). Gdy wychodzi to samo, zostaje jedna."""
    full = qty_of(acc / price)
    line = lambda name, q: f"\n   • {name}: {q:g} szt. = {q * price:.0f} $, strata na stopie ok. {q * 2 * n:.0f} $" + (" (ułamek akcji)" if q < 1 else "")
    return line("za całość", full) + (line("ostrożnie", careful) if careful < full else "")


def plan_text(price, n):
    """Plan do wiadomości: wejście, cena wyjścia gdy się nie uda (stop 2N), ile kupić za cały kapitał i ostrożnie, z kwotą straty na stopie."""
    d = 4 if price < 1 else 2
    stop = price - 2 * n
    buy = f"   🟢 Wejście: {price:.{d}f} $\n"
    if not n or stop <= 0:
        return buy + "   🔴 Stop: zbyt duże wahania, brak sensownego poziomu"
    out = f"{buy}   🔴 Jak się nie uda, wyjdź po: {stop:.{d}f} $ (−{2 * n / price * 100:.1f}%)\n"
    if PUBLIC["on"]:                                   # na kanał bez kapitału i strat właściciela
        q = qty_of(min(CAPITAL * RISK_1N / 100 / n, CAPITAL / price))
        return f"{out}   Przykład dla {CAPITAL:.0f} $, kupno po {price:.{d}f} $:" + plan_qty(price, n, CAPITAL, q)
    acc, risk = USER_STATE.get("acc") or CAPITAL, USER_STATE.get("risk") or RISK_1N
    base = risk_base(acc, USER_STATE.get("closed") or [], now_eastern().year)
    q = qty_of(min(base * risk / 100 / n, acc / price))
    return (f"{out}   Masz {acc:.0f} $, kupno po {price:.{d}f} $:" + plan_qty(price, n, acc, q)
            + (f"\n   Po stratach ostrożną ilość liczę od {base:.0f} $" if base < acc else ""))


OFF_AGE = 3600                                     # cena spoza sesji starsza niż godzina to nie jest „cena z tej chwili”


def off_quotes(tickers):
    """Cena poza sesją z tej chwili: {ticker: (cena, zamknięcie)}. Gdy Yahoo nie poda świeżej, spółki tu nie ma."""
    out = {}
    try:
        for x in yahoo_quotes(sorted(tickers)[:200]):
            last = x.get("regularMarketTime") or 0
            ses = [(float(x[t]), float(x[p])) for _, p, t in EXT_FIELDS if x.get(p) and (x.get(t) or 0) > last]
            if ses and time.time() - max(ses)[0] < OFF_AGE:
                out[x["symbol"]] = (max(ses)[1], float(x.get("regularMarketPrice") or 0))
    except Exception as e:
        print(f"  ! cena poza sesją do sygnału: {e.__class__.__name__}: {str(e)[:120]}")
    return out


def off_mark(kind, payload):
    """Giełda pozwala kupować także poza sesją, więc sygnał wysłany po sesji, w nocy albo przed otwarciem dostaje cenę z tej chwili
    (r["off"]), a nie cenę z zamknięcia. Gdy takiej nie ma (np. weekend), r["off_none"]: kupno na otwarciu, jak dawniej."""
    ses = us_session()
    if kind not in ("full", "quick", "buzz") or ses == "regular":
        return []
    min_score = float(os.environ.get("ALERT_MIN_SCORE") or 70)
    want = [r for r in payload.get("results") or [] if (r.get("k") in ("early", "squeeze") and r.get("small") if kind == "buzz"
            else (r.get("score") or 0) >= min_score or alert_moment(r)[0] in ("ok", "best"))]
    q = off_quotes([r["ticker"] for r in want]) if want and ses != "closed" else {}
    for r in want:
        if r["ticker"] in q:
            r["off"], r["off_ref"] = q[r["ticker"]]
        else:
            r["off_none"] = True
    return want


def off_note(r):
    if r.get("off"):
        ref = r.get("off_ref")
        return ("\n   🌙 To cena spoza sesji z tej chwili" + (f" (na zamknięciu {ref:.{4 if ref < 1 else 2}f} $, {_pct(r['off'] / ref - 1)})" if ref else "")
                + ". Można kupić od razu, zleceniem z limitem.")
    return "\n   ⏳ Teraz nie ma ceny spoza sesji, więc to cena z zamknięcia. Symulator kupi na otwarciu." if r.get("off_none") else ""


def moment_alerts(res, watch):
    out = []
    for r in sorted(res, key=lambda r: -(r.get("score") or 0)):
        k, why = alert_moment(r)
        if k not in ("best", "ok") or not (alert_ok(r, k) or r["ticker"] in watch):
            continue
        les = lessons_for("ok", why, r.get("lf"))
        if k == "ok" and les and all(x[0] < 0 for x in les) and r["ticker"] not in watch:
            continue                                   # w badaniu takie wejścia wypadały gorzej od rynku
        p = r.get("off") or (r.get("live") or {}).get("p") or r["price"]
        n = (r.get("turtle") or {}).get("n") or r.get("atr") or 0
        hist = "".join(f"\n   {'✔ historia na plus' if g > 0 else '✖ historia na minus'}: {txt}" for g, txt in les)
        out.append((f"moment:{k}:{r['ticker']}", f"{'⭐' if k == 'best' else '✅'} {r['ticker']}: {f'NAJLEPSZY CZAS, {TOP_SCORE}+ pkt i komplet zasad Żółwi' if k == 'best' else 'dobry czas'}\n"
                                                 f"{plan_text(p, n)}{off_note(r)}\n   {why}{hist}"))
    return sorted(out, key=lambda x: not x[0].startswith("moment:best"))


def sig_positions():
    """Jedna pozycja na spółkę, jak simRows() na stronie: kolejna wiadomość liczy się dopiero po sprzedaży poprzedniej. {id: wpis}"""
    last, out = {}, {}
    for k, e in sorted(signals().items(), key=lambda x: x[1].get("ts") or 0):
        w = last.get(e["t"])
        if w and ((w.get("sim") or {}).get("xd") or "9") >= e["d"]:
            continue
        last[e["t"]] = out[k] = e
    return out


def sell_alerts(quotes):
    """🔴 Sprzedaj: spółka z wysłanego sygnału zeszła do poziomu wyjścia (stop 2N albo minimum z 10/20 sesji), tak samo jak simNow() na stronie.
    W sesji sprawdzane co minutę. Wieczorny skan dopisuje te, których ceny na żywo nie złapały."""
    out, now = [], now_eastern()
    today = now.date().isoformat()
    for k, e in sig_positions().items():
        t, p0, m, q = e["t"], e.get("p"), e.get("sim") or {}, quotes.get(e["t"]) or {}
        if not p0:
            continue
        px = q.get("p") if q.get("ts") and dt.datetime.fromtimestamp(q["ts"], now.tzinfo).date() == now.date() else None
        d = lambda v: f"{v:.{4 if p0 < 1 else 2}f}"
        st = m.get("stop") or e.get("stop")
        if sim_open(e) and e.get("xh") and not e.get("pr") and today <= e["d"]:          # kupione po sesji: dzisiejsze ceny były przed kupnem
            continue
        if sim_open(e) and e.get("o"):                     # wiadomość po sesji: kupno dopiero na otwarciu następnej
            if today <= e["d"]:
                continue
            if not m.get("b") and px:
                st = buy_stop(e, q.get("open")) or st
        if not sim_open(e):                                # wieczorem: sprzedaż z dzisiejszej sesji policzona ze świecy dziennej
            if m.get("xd") != today or not m.get("x"):
                continue
            stop, lv, what = m["st"] == "stop", m["x"], f"Dzisiejsza sesja przebiła poziom wyjścia, w symulatorze sprzedaż po {d(m['x'])} $"
        else:
            lv, ref = m.get("lv") or st, m.get("p") or e.get("c0")
            if not px or not lv or today <= (m.get("ld") or "") or time.time() - q["ts"] > 1800:
                continue
            if ref and q.get("prev") and abs(q["prev"] / ref - 1) > 0.2:          # split: dawny poziom jest w starej cenie, przeliczy go wieczorny skan
                continue
            lo = q.get("lo") if today > e["d"] or e.get("pr") else None                         # w dniu wiadomości dołek mógł być przed nią
            if not (px <= lv or (lo and lo < lv)):
                continue
            stop = bool(st) and lv <= st + 0.005
            what = f"Cena zeszła dziś do {d(min(px, lo or px))} $, a poziom wyjścia to {d(lv)} $"
        why = "to stop 2N, czyli strata, na którą był plan" if stop else f"to najniższa cena z {m.get('win') or 10} sesji, czyli koniec trendu"
        out.append((f"sell:{k}:{t}", f"🔴 {t}: SPRZEDAJ, jeśli masz tę spółkę\n   {what} ({why})\n"
                                     + (f"   Teraz: {d(px)} $ ({_pct(px / p0 - 1)} od wiadomości)\n" if px else "")
                                     + f"   Wiadomość o kupnie: {e['d'][8:]}.{e['d'][5:7]} po {d(p0)} $"))
    return out


def cond_note(c):
    """Linijka do wiadomości: ile naszych warunków spełnia spółka i czego brakuje. c = {ok, no} z ext_check."""
    ok, no = c.get("ok") or [], c.get("no") or []
    return f"\n   Spełnia {len(ok)} z {len(ok) + len(no)} warunków" + (f", brakuje: {', '.join(no)}" if no else "") if ok else ""


def buzz_alerts(rows, base=None):
    """Małe spółki, o których robi się głośno, zanim kurs wystrzeli. Bez tickerów będących zwykłym słowem i bez wysokiego ryzyka pump.
    base = wyniki ostatniego skanu: na Telegram idą tylko spółki, które spełniają nasze warunki, a reszta trafia do zakładki Pump & dump."""
    out = []
    for r in rows:
        if r.get("k") not in ("early", "squeeze") or not r.get("small") or r.get("word") or r.get("risk") == 2:
            continue
        lv = r.get("live") or {}
        ok, no, send = ext_check((base or {}).get(r["ticker"]) or {}, lv.get("p") or r["price"])
        if not send:
            continue
        info = [f"wpisy {r['m']} (dobę wcześniej {r.get('prev') or 0})"]
        if r.get("short"):
            info.append(f"na krótko {r['short'] * 100:.0f}%")
        info.append(f"ryzyko pump & dump: {('niskie', 'średnie')[r.get('risk') or 0]}")
        tags = ", ".join(n for n, _ in r.get("tags") or [])
        out.append((f"buzz:{r['ticker']}", f"🔥 {r['ticker']}: {'możliwy squeeze' if r['k'] == 'squeeze' else 'szum rośnie, kurs stoi'} · cena {r.get('off') or lv.get('p') or r['price']}"
                                           + (f" (dziś {_pct(lv['chg'])})" if lv.get("chg") is not None else "") + "\n   " + " · ".join(info)
                                           + (f"\n   newsy: {tags}" if tags else "") + cond_note({"ok": ok, "no": no})
                                           + (f"\n   To nie jest sygnał kupna. Przy kupnie teraz:\n{plan_text(r.get('off') or lv.get('p') or r['price'], r['n'])}{off_note(r)}" if r.get("n") else "")))
    return out


def build_alerts(kind, payload, prev_latest, min_score, pm_gap, watch, opens):
    """Zwraca listę (klucz_dedupe, tekst). Czysta funkcja – łatwa do testowania."""
    out = []
    prev_sc = {r["ticker"]: r.get("score") for r in (prev_latest or {}).get("results", []) if r.get("ticker")}
    res = payload.get("results", [])

    def stop_check(t, price):
        tr = opens.get(t)
        if not tr or price is None:
            return
        side = tr.get("sd", "L")
        stop, tgt = tr.get("st"), tr.get("tg")
        long_ = side != "S"
        if stop and ((long_ and price <= stop) or (not long_ and price >= stop)):
            out.append((f"stop:{t}", f"🛑 {t}: cena {price:.2f} {'poniżej' if long_ else 'powyżej'} Twojego stopu {stop:.2f}"))
        elif tgt and ((long_ and price >= tgt) or (not long_ and price <= tgt)):
            out.append((f"tgt:{t}", f"🎯 {t}: cena {price:.2f} osiągnęła cel {tgt:.2f}"))

    if kind in ("full", "quick"):
        for r in res:
            t, sc = r["ticker"], r["score"]
            p = prev_sc.get(t)
            sig = (r.get("signals") or [""])[0]
            if prev_sc and sc >= min_score and (p is None or p < min_score) and "ryzyko pump" not in r["flags"] and live_moment(r)[0] not in ("late", "far"):
                out.append((f"new:{t}", f"🔔 {t} score {sc:.0f} (było {('%.0f' % p) if p is not None else '–'}) · wol. 3d {r['vol_ratio_3d']:.1f}× · 5d {_pct(r['ret_5d'], 0)}"
                                        + (f"\n   {sig}" if sig else "")
                                        + (f"\n   Przy kupnie teraz:\n{plan_text(r.get('off') or (r.get('live') or {}).get('p') or r['price'], (r.get('turtle') or {}).get('n') or r['atr'])}{off_note(r)}"
                                           if r.get("price") and ((r.get("turtle") or {}).get("n") or r.get("atr")) else "")))
            if t in watch:
                if p is not None and sc - p >= 10:
                    out.append((f"wjump:{t}", f"⭐ {t} (★) score {p:.0f} → {sc:.0f}"))
                if (r.get("vol_ratio_1d") or 0) >= 2.5:
                    out.append((f"wvol:{t}", f"⭐ {t} (★) wolumen ostatniej sesji {r['vol_ratio_1d']:.1f}× normy"))
                if abs(r.get("ret_1d") or 0) >= 0.08:
                    out.append((f"wmove:{t}", f"⭐ {t} (★) ruch {_pct(r['ret_1d'])} w ostatniej sesji"))
            stop_check(t, (r.get("live") or {}).get("p") or r.get("price"))
    elif kind == "live":
        for r in res:
            t, lv = r["ticker"], r.get("live") or {}
            stop_check(t, lv.get("p"))
            if t in watch and abs(lv.get("chg") or 0) >= 0.08:
                out.append((f"lmove:{t}", f"⭐ {t} (★) dziś {_pct(lv['chg'])} (cena {lv['p']}) · wol. wzgl. {lv.get('rvol') or 0:.1f}×"))
    elif kind in ("premarket", "ext"):
        ses = payload.get("session", "pre")
        emo, nm = {"night": ("🌙", "noc"), "after": ("🌆", "po sesji")}.get(ses, ("🌅", "premarket"))
        for r in res:
            t, gap = r["ticker"], r["gap"] or 0
            stop_check(t, r.get("pm_price"))
            if (r.get("pm_dollar") or 0) < 1e5 or r.get("wide"):          # spółki dobrane z całego rynku są tylko na stronie
                continue
            cond = r.get("cond") or {}
            if t not in watch and t not in opens and not cond.get("send"):          # sam ruch ceny to za mało: taka spółka jest tylko na stronie
                continue
            note = cond_note(cond)
            known = t in watch or t in opens or (r.get("base_score") or 0) >= min_score
            if known and abs(gap) >= pm_gap:
                out.append((f"pm:{ses}:{t}", f"{emo} {t} {nm} {_pct(gap)} ({r['prev_close']} → {r['pm_price']}) · wol. {(r['pm_vol_ratio'] or 0) * 100:.0f}% normy"
                                       + (f" · {'★' if t in watch else ('pozycja' if t in opens else 'score ' + format(r['base_score'], '.0f'))}") + note))
            elif not known and gap >= 0.08 and (r.get("pm_vol_ratio") or 0) >= 0.05:
                out.append((f"pmnew:{ses}:{t}", f"{emo} {t} {nm} {_pct(gap)} · wol. {(r['pm_vol_ratio'] or 0) * 100:.0f}% normy · score {r.get('base_score') or 0:.0f}" + note
                                          + (f"\n   {r['headlines'][0]}" if r.get("headlines") else "")))
    if kind in ("full", "quick", "live"):
        out += moment_alerts(res, watch)
        out += sell_alerts(LIVE.get("q") or {})
    elif kind == "buzz":
        out += buzz_alerts(res, {r["ticker"]: r for r in (prev_latest or {}).get("results", []) if r.get("ticker")})
    return sorted(out, key=lambda x: not x[0].startswith(("stop:", "tgt:", "sell:")))         # najpierw Twoje pozycje i sprzedaż


MCAP_MIN = 1e8                                     # na Telegram idą spółki warte co najmniej 100 mln $


def too_small(alerts, done, mine):
    """(tickery, o których nie piszemy, bo spółka jest za mała, znane wartości spółek). Nie dotyczy ★ i Twoich pozycji.
    Nieznana wartość blokuje tylko wiadomości o spółkach spoza listy skanera."""
    keys = [k for k, _ in alerts if k.startswith(("pm:", "pmnew:", "new:", "moment:", "buzz:")) and k not in done and k.split(":")[-1] not in mine]
    caps = market_caps(sorted({k.split(":")[-1] for k in keys})) if keys else {}
    out = set()
    for k in keys:
        t = k.split(":")[-1]
        c = caps.get(t)
        if (c is None and k.startswith(("pmnew:", "buzz:"))) or (c is not None and c < MCAP_MIN):
            out.add(t)
    if out:
        print("Alerty: bez wiadomości, spółka za mała albo o nieznanej wartości: " + ", ".join(f"{t} ({caps[t] / 1e6:.0f} mln $)" if caps.get(t) else t for t in sorted(out)))
    return out, caps


def held_signals():
    """{ticker: czy był już sygnał kupna} dla spółek z trwającym sygnałem (10 sesji, a symulator jeszcze nie sprzedał)."""
    out, now = {}, time.time()
    for e in signals().values():
        if not e.get("end") and now - (e.get("ts") or 0) < 14 * 86400 and not (e.get("sim") or {}).get("xd"):
            out[e["t"]] = out.get(e["t"], False) or e.get("k") != "buzz"
    return out


def channel_held(st, held, now):
    """Kanał pamięta, co sam dostał (nieudana wysyłka nie może zablokować następnej). Na start bierze to z sygnałów."""
    cut = (now - dt.timedelta(days=14)).isoformat()
    if "held" not in st:
        return {t: [now.isoformat(), buy] for t, buy in held.items()}
    sold = {(e["t"], (e.get("sim") or {}).get("xd")) for e in signals().values() if (e.get("sim") or {}).get("xd")}
    return {t: v for t, v in (st["held"] or {}).items() if v[0] > cut and not any(s == t and xd >= v[0] for s, xd in sold)}


def one_per_company(alerts, held, mine):
    """O spółce z trwającym sygnałem nie piszemy drugi raz. Wyjątek: po „Głośno” (to nie jest sygnał kupna) pierwszy sygnał kupna idzie.
    W jednej wiadomości spółka jest raz. Stop, sprzedaż i ruchy ★ oraz Twoich pozycji zostają bez zmian."""
    rank = ("moment:best:", "moment:ok:", "new:", "pmnew:", "pm:", "buzz:")
    kind = lambda k: next((i for i, p in enumerate(rank) if k.startswith(p)), None)
    best = {}
    for k, _ in alerts:
        i, t = kind(k), k.split(":")[-1]
        if i is None or (k.startswith("pm:") and t in mine):
            continue
        if t in held and (k.startswith("buzz:") or held[t]):
            continue
        if t not in best or i < best[t][0]:
            best[t] = (i, k)
    keep = {k for _, k in best.values()}
    return [(k, x) for k, x in alerts if k in keep or kind(k) is None or (k.startswith("pm:") and k.split(":")[-1] in mine)]


HEADS = {"premarket": "Premarket", "full": "Skan po sesji", "quick": "Skan w trakcie sesji", "live": "W trakcie sesji", "buzz": "Głośno na Reddicie"}


def run_alerts(kind, payload):
    marked = off_mark(kind, payload) if FB["url"] and tg_token() else []
    try:
        held = held_signals() if FB["url"] and tg_token() else {}       # sprzed wiadomości do właściciela, żeby kanał jej nie zgubił
        own_alerts(kind, payload, held)
        try:                                           # kłopot z kanałem nie może zatrzymać skanera ani wiadomości właściciela
            if FB["url"] and tg_token() and tg_chat_id():
                channel_alerts(kind, payload, held)
        except Exception as e:
            print(f"  ! kanał pominięty: {e.__class__.__name__}: {tg_redact(e)}")
    finally:
        for r in marked:                               # tylko na czas wiadomości: do zapisanych wyników to nie należy
            for k in ("off", "off_ref", "off_none"):
                r.pop(k, None)


def channel_alerts(kind, payload, held=None):
    """Wiadomości na kanał liczone od zera: bez ★, pozycji i kapitału właściciela, z własną listą już wysłanych."""
    chat = tg_channel()
    if not chat:
        return
    try:
        min_score, pm_gap = float(os.environ.get("ALERT_MIN_SCORE") or 70), float(os.environ.get("ALERT_PM_GAP") or 0.04)
    except ValueError:
        min_score, pm_gap = 70.0, 0.04
    st, now = fb_get("private/alert_state_ch"), now_eastern().date()
    if not st:                                         # brak zapisu: nie zasypuj kanału starymi sygnałami
        st = chan_seed()
    day, cut = now.isoformat(), (now - dt.timedelta(days=ALERT_REPEAT_DAYS)).isoformat()
    sent = set(st.get("keys") or []) if st.get("date") == day else set()
    seen = {k: d for k, d in (st.get("seen") or {}).items() if d > cut}
    mine = watch_tickers()
    names = {r["ticker"]: r.get("name") for r in payload.get("results") or [] if r["ticker"] in mine}
    funds = set(names) - set(drop_funds(names)) if names else set()              # ETF jest w wynikach tylko dlatego, że ma ★
    try:
        PUBLIC["on"] = True
        got = channel_held(st, held_signals() if held is None else held, now)
        alerts = one_per_company(build_alerts(kind, payload, PREV.get("latest"), min_score, pm_gap, set(), {}), {t: v[1] for t, v in got.items()}, set())
        ready = [(k, x) for k, x in alerts if k.split(":")[-1] not in funds
                 and k not in sent and k not in seen and k.replace("moment:ok:", "moment:best:") not in seen]
    finally:
        PUBLIC["on"] = False
    small, caps = too_small(ready, set(), set())
    lines = []
    for key, text in ready:
        t = key.split(":")[-1]
        if t in small and not key.startswith("sell:"):
            continue
        c = caps.get(t)
        if c and key.startswith(("pm", "buzz:")):
            text += f"\n   Wartość spółki: {c / 1e9:.1f} mld $" if c >= 1e9 else f"\n   Wartość spółki: {c / 1e6:.0f} mln $"
        if key.startswith(("moment:", "buzz:", "sell:")):
            seen[key] = day
        else:
            sent.add(key)
        if not key.startswith(("sell:", "stop:", "tgt:")):
            got[t] = [day, (got.get(t) or [0, False])[1] or not key.startswith("buzz:")]
        lines.append(text)
    if not lines:
        return
    head = "Poza sesją: " + payload.get("session_pl", "") if kind == "ext" else HEADS.get(kind, kind)
    if tg_send(f"Swing Scanner · {head}\n\n" + "\n\n".join(lines) + f"\n\n{SITE}" + ("#bz" if kind == "buzz" else ""), silent=quiet_now(), chat=chat):
        fb_put("private/alert_state_ch", {"date": day, "keys": sorted(sent), "seen": seen, "held": got, "ok": 1}, critical=False)
        print(f"Kanał: wysłane {len(lines)}")


def own_alerts(kind, payload, held=None):
    if not FB["url"]:
        return
    if not tg_token():
        SOURCE_STATUS["telegram"] = "pominięte (brak TELEGRAM_BOT_TOKEN)"
        return
    if not tg_connect():
        return
    try:
        min_score = float(os.environ.get("ALERT_MIN_SCORE", "70") or 70)
        pm_gap = float(os.environ.get("ALERT_PM_GAP", "0.04") or 0.04)
    except ValueError:
        min_score, pm_gap = 70.0, 0.04
    today_et = now_eastern().date().isoformat()
    st = fb_get("private/alert_state") or {}
    sent = set(st.get("keys") or []) if st.get("date") == today_et else set()
    # „dobry czas” i „Głośno” trwają czasem kilka dni: o tej samej spółce piszemy ponownie dopiero po ALERT_REPEAT_DAYS
    cut = (now_eastern().date() - dt.timedelta(days=ALERT_REPEAT_DAYS)).isoformat()
    seen = {k: d for k, d in (st.get("seen") or {}).items() if d > cut}
    opens = {x["t"]: x for x in USER_STATE.get("open_trades", []) if x.get("t")}
    if not st.get("seeded"):                               # raz: alerty wysłane, zanim powstała zakładka (cena przybliżona)
        old = {**{k: today_et for k in sent}, **(st.get("seen") or {})}
        rows = {}
        for x in (fb_get("swing/buzz/rows"), fb_get("swing/latest/results"), payload.get("results")):
            for r in (x.values() if isinstance(x, dict) else x or []):
                if r and r.get("ticker"):
                    rows.setdefault(r["ticker"], {}).update({k: v for k, v in r.items() if v is not None})
        try:
            n = signals_add(list(old), list(rows.values()), min_score, approx=old) if old else 0
            print(f"Sygnały sprzed zakładki: {n} dopisanych z {len(old)}")
            fb_put("private/alert_state/seeded", True, critical=False)
        except Exception as e:
            print(f"  ! dopisanie dawnych sygnałów pominięte: {e.__class__.__name__}: {e}")
    lines, keys = [], []
    ready = one_per_company(build_alerts(kind, payload, PREV.get("latest"), min_score, pm_gap, watch_tickers(), opens),
                            held_signals() if held is None else held, watch_tickers() | set(opens))
    small, caps = too_small(ready, sent | set(seen), watch_tickers() | set(opens))
    for key, text in ready:
        if key.split(":")[-1] in small and not key.startswith(("stop:", "tgt:", "sell:")):
            continue
        c = caps.get(key.split(":")[-1])
        if c and key.startswith(("pm", "buzz:")):
            text += f"\n   Wartość spółki: {c / 1e9:.1f} mld $" if c >= 1e9 else f"\n   Wartość spółki: {c / 1e6:.0f} mln $"
        slow = key.startswith(("moment:", "buzz:", "sell:"))
        if key in sent or key in seen or key.replace("moment:ok:", "moment:best:") in seen:      # po „najlepszym” nie piszemy już „dobry”
            continue
        if slow:
            seen[key] = today_et
        else:
            sent.add(key)
        lines.append(text)
        keys.append(key)
    if not lines:
        if kind != "live":
            print("Alerty: brak nowych.")
        return
    head = HEADS.get(kind, kind)
    if kind == "ext":
        head = "Poza sesją: " + payload.get("session_pl", "")
    ok = tg_send(f"Swing Scanner · {head}\n\n" + "\n\n".join(lines) + f"\n\n{SITE}" + ("#bz" if kind == "buzz" else ""), silent=quiet_now())
    if ok:
        fb_put("private/alert_state", {"date": today_et, "keys": sorted(sent), "seen": seen, "seeded": True}, critical=False)
        try:
            signals_add(keys, payload.get("results"), min_score)
        except Exception as e:
            print(f"  ! zapis sygnałów pominięty: {e.__class__.__name__}: {e}")
        print(f"Alerty wysłane: {len(lines)}")


# --------------------------------------------------------------------------- #
# Tryb live
# --------------------------------------------------------------------------- #
def run_live(args, out_dir, today):
    t0 = time.time()
    names = {}
    fvdata = {}
    ape, st_trend, yh_trend = {}, {}, {}
    EXTRA.clear()
    MKT_PX.clear()
    watch = watch_tickers()
    prev = load_prev_latest() if FB["url"] else None
    if not args.no_social:
        log("[1/5] Pobieram trendy social (Reddit/ApeWisdom, StockTwits, Yahoo)...")
        ape = EXTRA["ape"] = fetch_apewisdom()
        st_trend = fetch_stocktwits_trending()
        yh_trend = fetch_yahoo_trending()
        SOURCE_STATUS.setdefault("stocktwits", "ok" if st_trend else "brak")
        SOURCE_STATUS["yahoo_trending"] = "ok" if yh_trend else SOURCE_STATUS.get("yahoo_trending", "brak")
    else:
        log("[1/5] Social pominięte (--no-social)")

    tick = None
    scan_mode = "full"
    if getattr(args, "mode", "full") == "quick" and FB["url"]:
        prev_res = (prev or {}).get("results") or []
        if prev_res:
            names = {r["ticker"]: sv(r.get("name")) for r in prev_res if r.get("ticker")}
            hot_ape = sorted(ape, key=lambda t: -ape[t].get("mentions", 0))[:150]
            for t in hot_ape:
                names.setdefault(t, ape[t].get("name", ""))
            for t in list(st_trend) + list(yh_trend) + sorted(watch) + sorted(signals_active()):
                names.setdefault(t, "")
            if us_session() == "regular":                  # liderzy dnia: nowe spółki bez czekania na pełny skan
                for kind in ("day_gainers", "most_actives", "small_cap_gainers"):
                    for t, nm in fetch_yahoo_screener(kind, count=50).items():
                        names.setdefault(t, nm)
            names = drop_funds(names, watch)
            tick = sorted(t for t in names if re.fullmatch(r"[A-Z]{1,5}", t))
            scan_mode = "quick"
            log(f"[1/5] Tryb szybki: {len(tick)} tickerów (poprzedni wynik + aktualne trendy + ★)")
        else:
            print("  Brak poprzednich wyników w bazie – wykonuję pełne skanowanie.")
    STATE["scan_mode"] = scan_mode
    LAST_PAYLOAD["scan_mode"] = scan_mode

    if tick is not None:
        pass
    elif args.finviz_csv or args.finviz_url:
        log("[1/5] Wczytuję uniwersum z Finviza...")
        fvdata = load_finviz(args.finviz_csv, args.finviz_url, today)
        names = {t: v["company"] for t, v in fvdata.items()}
        tick = sorted(names)
        print(f"      {len(tick)} tickerów ze screenera Finviz")
    elif args.tickers:
        tick = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
        names = {t: "" for t in tick}
        log(f"[1/5] Własna lista: {len(tick)} tickerów")
    else:
        log("[1/5] Pobieram listę spółek USA (NASDAQ Trader)...")
        names = load_universe()
        tick = sorted(names)
        if args.max_universe:
            random.seed(1)
            tick = random.sample(tick, min(args.max_universe, len(tick)))
        print(f"      {len(tick)} tickerów po odfiltrowaniu ETF/warrantów/jednostek")
    for t in sorted(watch):                        # ★ i otwarte pozycje są śledzone zawsze
        if t not in tick:
            tick.append(t)
        names.setdefault(t, "")

    if not EXCH and not args.tickers and not (args.finviz_csv or args.finviz_url):
        try:
            load_universe()                            # tylko po to, by znać giełdę (Mój filtr)
        except Exception:
            pass
    want_bt = scan_mode == "full" and not getattr(args, "no_backtest", False)
    log("[2/5] Pobieram notowania dzienne (yfinance)...")
    prices = download_prices(tick, period="1y", parts=PRICE_PARTS if scan_mode == "full" and len(tick) > SETTLE_AFTER else 1)
    EXTRA["prices"] = prices
    metrics = {}
    for t, df in prices.items():
        try:
            m = tech_metrics(df)
        except Exception:
            continue
        if m and ((m["price"] >= args.min_price and m["avg_dollar_vol"] >= args.min_dollar_vol) or t in watch):
            metrics[t] = m
    print(f"      {len(metrics)} spółek spełnia filtry (cena ≥ {args.min_price}, "
          f"średni obrót ≥ {args.min_dollar_vol:,.0f} USD)")
    if not metrics:
        sys.exit("Brak danych – sprawdź połączenie z internetem / yfinance.")

    yahoo_settle(len(metrics))                             # po tysiącach cen klucz sesji bywa nieważny: sprawdzamy, zanim zapytamy o resztę
    log("[3/5] Kontekst rynku, siła względna, sektory...")
    market = None
    if not getattr(args, "no_market", False):
        breadth = breadth_from_metrics(metrics) if scan_mode == "full" else ((prev or {}).get("market") or {}).get("breadth")
        market = fetch_market_context(breadth)
    EXTRA["market"] = market
    if scan_mode == "full":
        rs_breaks = rs_breakpoints(metrics)
        if rs_breaks:
            EXTRA["rs_breaks"] = rs_breaks
    else:
        rs_breaks = fb_get("swing/rs_dist") if FB["url"] else None
        if isinstance(rs_breaks, dict):
            rs_breaks = list(rs_breaks.values())

    if scan_mode == "full":
        strong = EXTRA["strong"] = strong_tickers(metrics)
        mom_low = EXTRA["mom_low"] = mom_low_limit(metrics)
    else:
        strong = fb_get("swing/strong") if FB["url"] else None
        strong = strong if isinstance(strong, dict) else {}
        mom_low = fb_get("swing/mom_low") if FB["url"] else None

    # kandydaci: najlepsi technicznie + wszystko, co jest na topie w social + ★ i pozycje
    pre = sorted(metrics, key=lambda t: -(0.55 * vol_score(metrics[t]) + 0.45 * trend_score(metrics[t])))
    cand = list(pre[:args.candidates])
    hot = [t for t in metrics if t in ape or t in st_trend or t in yh_trend]
    hot.sort(key=lambda t: -(ape.get(t, {}).get("mentions", 0)))
    for t in hot[:args.candidates // 2]:
        if t not in cand:
            cand.append(t)
    mf = sorted((t for t in metrics if my_filter_ok(t, metrics[t])), key=lambda t: -metrics[t]["vol_ratio_1d"])
    for t in mf[:MY_FILTER["max_add"]]:
        if t not in cand:
            cand.append(t)
    tq = [t for t in metrics if metrics[t].get("turtle") and metrics[t]["turtle"]["st"] in ("s1", "s2", "near")
          and metrics[t]["price"] > MY_FILTER["min_price"] and metrics[t]["avg_dollar_vol"] > MY_FILTER["min_avg_dollar"]]
    order = {"s2": 0, "s1": 1, "near": 2}
    tq.sort(key=lambda t: (order[metrics[t]["turtle"]["st"]], -(metrics[t].get("ret_60d") or 0)))
    for t in tq[:TURTLE_MAX]:
        if t not in cand:
            cand.append(t)
    dips = sorted((t for t in strong if t in metrics and entry_moment(metrics[t], strong[t])[0] == "dip"), key=lambda t: -strong[t])
    for t in dips[:DIP_MAX]:
        if t not in cand:
            cand.append(t)
    if scan_mode == "full":
        SOURCE_STATUS["zolw"] = f"{len(tq)} spółek (wybicia i blisko wybicia)" + (f", pokazano {TURTLE_MAX}" if len(tq) > TURTLE_MAX else "")
    SOURCE_STATUS["moj_filtr"] = f"{len(mf)} spółek" + (f" (pokazano {MY_FILTER['max_add']})" if len(mf) > MY_FILTER["max_add"] else "")
    for t in sorted(watch):
        if t in metrics and t not in cand:
            cand.append(t)
    log(f"[4/5] Wzbogacam {len(cand)} kandydatów danymi social/media...")

    sec_cache = {}
    if not getattr(args, "no_sectors", False):
        sp = out_dir / "sectors.json"
        if FB["url"]:
            sec_cache = fb_get("swing/sectors") or {}
        elif sp.exists():
            sec_cache = load_history(sp)
        if not isinstance(sec_cache, dict):
            sec_cache = {}
        need = [t for t in cand if not sv((fvdata.get(t) or {}).get("sector"))]
        if fetch_sectors(need, sec_cache, limit=getattr(args, "sector_limit", 60)):
            EXTRA["sectors"] = sec_cache
            if not FB["url"]:
                sp.write_text(json.dumps(sec_cache), encoding="utf-8")

    earn = {}
    if not getattr(args, "no_sectors", False):
        ep = out_dir / "earnings.json"
        earn = (fb_get("swing/earnings") if FB["url"] else load_history(ep) if ep.exists() else None) or {}
        if not isinstance(earn, dict):
            earn = {}
        try:
            mq = RAWQ["q"] or market_quotes(max_age=1800)   # pierwszy skan po starcie: notowań całego rynku jeszcze nie ma
        except Exception:
            mq = {}
        if fetch_earnings(cand, earn, quotes=mq):
            old = (now_eastern().date() - dt.timedelta(days=30)).isoformat()
            EXTRA["earnings"] = {t: e for t, e in earn.items() if e.get("c", "") >= old}
            if not FB["url"]:
                ep.write_text(json.dumps(EXTRA["earnings"]), encoding="utf-8")

    facts = {}
    if not getattr(args, "no_sectors", False):
        facts = (fb_get("swing/facts") if FB["url"] else None) or {}
        new = fetch_facts([t for t in cand if t not in fvdata], facts, 120 if scan_mode == "full" else 20)
        if new and FB["url"]:
            fb_put("swing/facts", new, critical=False, merge=True)
        if FB["url"]:
            facts_fill(facts, [t for t in cand if t not in fvdata])

    token = os.environ.get("X_BEARER_TOKEN")
    SOURCE_STATUS["x_api"] = "ok" if token else "pominięte (dostęp jest płatny)"
    trends = {}
    if (args.trends or (FB["url"] and scan_mode == "full")) and not args.no_social:
        top_gt = sorted(cand, key=lambda t: -(0.55 * vol_score(metrics[t]) + 0.45 * trend_score(metrics[t])))[:args.trends_top]
        print(f"      Google Trends dla {len(top_gt)} spółek (wolne – ok. 2 s/spółkę)...")
        trends = google_trends(top_gt)
        if trends and FB["url"]:
            fb_put("swing/trends", {"d": now_eastern().date().isoformat(), "v": trends}, critical=False)
    if not trends and FB["url"] and not args.no_social:          # szybkie skany biorą wynik z ostatniego pełnego
        c = fb_get("swing/trends") or {}
        if c.get("v") and c.get("d", "") >= (now_eastern().date() - dt.timedelta(days=4)).isoformat():
            trends, SOURCE_STATUS["google_trends"] = c["v"], f"ok ({len(c['v'])} spółek, z {c['d'][8:]}.{c['d'][5:7]})"
    SOURCE_STATUS.setdefault("google_trends", "pominięte")

    hist_path = out_dir / "history.json"
    if FB["url"]:
        hist = fb_get("swing/history") or {}
        if not isinstance(hist, dict):
            hist = {}
    else:
        hist = load_history(hist_path)
    social_all = {}
    st_ok = True
    for i, t in enumerate(cand, 1):
        print(f"      {i}/{len(cand)} {t:<6}", end="\r", flush=True)
        s = {"ape": ape.get(t), "st_rank": st_trend.get(t), "yahoo_rank": yh_trend.get(t),
             "yahoo_checked": bool(yh_trend), "trends": trends.get(t)}
        if not args.no_social:
            if st_ok:
                s["st"] = fetch_stocktwits_symbol(t)
                if SOURCE_STATUS.get("stocktwits") == "zablokowane":
                    st_ok = False
                time.sleep(0.4)
            s["news"] = yahoo_news(t)
            if token:
                s["x"] = x_counts(t, token)
                time.sleep(0.3)
        social_all[t] = s
    print()
    if not args.no_social and SOURCE_STATUS.get("stocktwits") != "zablokowane" and any(
            (v.get("st") for v in social_all.values())):
        SOURCE_STATUS["stocktwits"] = "ok"
    if not args.no_social:
        SOURCE_STATUS["yahoo_newsy"] = "ok" if any(v.get("news") for v in social_all.values()) else "brak"

    log("[5/5] Liczę scoring i zapisuję wyniki...")
    ctx = {"bench": (market or {}).get("bench"), "rs_breaks": rs_breaks, "sector_of": sec_cache, "earnings": earn, "strong": strong,
           "sector_rs": {x["etf"]: x["rs_20d"] for x in (market or {}).get("sectors", []) if x.get("rs_20d") is not None}}
    recs = []
    for t in cand:
        try:
            recs.append(build_record(t, names.get(t, ""), metrics[t], social_all[t], hist, today, {**facts_fv(facts.get(t)), **(fvdata.get(t) or {})}, ctx))
            recs[-1]["lf"] = lesson_flags(metrics[t], market, mom_low)
        except Exception as e:          # jedna wadliwa spółka nie może wywrócić całego skanu
            print(f"  ! pominięto {t}: {e.__class__.__name__}: {e}")
    if not recs:
        sys.exit("Nie udało się obliczyć wyników dla żadnej spółki.")
    for r in recs:
        r["watch"] = 1 if r["ticker"] in watch else 0
    if scan_mode == "quick" and us_session() == "regular":
        log("Ceny na żywo (bieżąca sesja)...")
        apply_live(recs, live_quotes(sorted(r["ticker"] for r in recs)))
        LAST_PAYLOAD["live_ts"] = time.time()

    # historia social
    hist[today] = {r["ticker"]: {"ape": r["reddit_mentions"], "st": r["st_msgs_day"]} for r in recs}
    for d in sorted(hist)[:-30]:
        hist.pop(d, None)
    if FB["url"]:
        fb_put("swing/history", hist)
    else:
        hist_path.write_text(json.dumps(hist), encoding="utf-8")

    # backtest: test historyczny + śledzenie wyników zapisanych skanów (tylko pełny skan)
    if want_bt:
        try:
            log("[5/5] Backtest: test historyczny i sprawdzanie wcześniejszych sygnałów...")
            bt = {}
            hb = hist_backtest(prices, list(metrics), min_price=args.min_price, min_dollar_vol=args.min_dollar_vol)
            if hb:
                bt["hist"] = hb
            sp = out_dir / "snapshots.json"
            snaps = (fb_get("swing/snapshots") if FB["url"] else load_history(sp)) or {}
            if not isinstance(snaps, dict):
                snaps = {}
            snaps[LAST_BAR["date"] or today] = make_snapshot(recs)
            for d in sorted(snaps)[:-60]:
                snaps.pop(d, None)
            bt["live"] = evaluate_live(snaps, prices, MKT_PX.get("SPY"))
            # śledzenie wszystkich spółek, które trafiły na listę (zostają nawet po wypadnięciu)
            tp_path = out_dir / "tracker.json"
            tr = (fb_get("swing/tracker") if FB["url"] else load_history(tp_path)) or {}
            if not isinstance(tr, dict):
                tr = {}
            for e in tr.values():
                for k in ("g0", "g"):
                    if isinstance(e.get(k), dict):
                        e[k] = list(e[k].values())
            if not tr:
                seed_tracker_from_snaps(tr, snaps)
            ordered = sorted(recs, key=lambda r: -r["score"])
            top_set = {r["ticker"] for r in ordered[:40]} | {r["ticker"] for r in ordered[40:] if r["pillars"] >= 3}
            tracker_update(tr, recs, LAST_BAR["date"] or today, top_set)
            missing = [t for t in tr if t not in prices]
            if missing:
                log(f"      śledzone spółki spoza dzisiejszej listy notowań: {len(missing)} – dopobieram")
                prices.update(download_prices(missing, period="1y", track=False))
            bt["track"] = evaluate_tracker(tr, prices, MKT_PX.get("SPY"), {r["ticker"] for r in recs},
                                           {r["ticker"] for r in recs if r.get("mf")})
            EXTRA["tracker"] = tr
            if not FB["url"]:
                tp_path.write_text(json.dumps(tr), encoding="utf-8")
            SOURCE_STATUS["sledzenie"] = f"{len(tr)} spółek"
            EXTRA["backtest"] = bt
            EXTRA["snapshots"] = snaps
            if not FB["url"]:
                sp.write_text(json.dumps(snaps), encoding="utf-8")
            SOURCE_STATUS["backtest"] = "ok" if bt.get("hist") else "za mało danych"
        except Exception as e:          # backtest to dodatek – nigdy nie może zepsuć skanu
            print(f"  ! backtest pominięty: {e.__class__.__name__}: {e}")
            SOURCE_STATUS["backtest"] = "błąd"
    return recs, time.time() - t0


# --------------------------------------------------------------------------- #
# Tryb demo (dane syntetyczne – tylko do podglądu i testów)
# --------------------------------------------------------------------------- #
def run_demo(args, out_dir, today):
    rng = np.random.default_rng(7)
    random.seed(7)
    n_days = 130
    idx = pd.bdate_range(end=pd.Timestamp(today), periods=n_days)
    words_a = ["Nova", "Orbit", "Quanta", "Helix", "Vector", "Zenith", "Lumen", "Apex", "Cobalt", "Ember",
               "Nimbus", "Strata", "Pylon", "Argon", "Delta"]
    words_b = ["Robotics", "Therapeutics", "Energy", "Semi", "Systems", "Networks", "Mining", "Biotech", "Labs"]
    recs = []
    for k in range(48):
        sym = f"DM{k:02d}"
        name = f"{random.choice(words_a)} {random.choice(words_b)} (DEMO)"
        px = 5 + rng.random() * 80
        drift = rng.normal(0.0004, 0.0008)
        rets = rng.normal(drift, 0.02, n_days)
        hot = k < 14                       # pierwsze 14 – scenariusz „rosnący wolumen + zainteresowanie"
        vol_base = rng.integers(8e5, 6e6)
        vols = vol_base * np.exp(rng.normal(0, 0.25, n_days))
        if hot:
            ramp = np.linspace(1.0, rng.uniform(1.8, 3.6), 5)
            vols[-5:] *= ramp
            rets[-5:] += rng.uniform(0.002, 0.012)
        if k in (3, 9):                    # przykład „pump"
            rets[-5:] += 0.06
        close = px * np.exp(np.cumsum(rets))
        high = close * (1 + np.abs(rng.normal(0, 0.012, n_days)))
        low = close * (1 - np.abs(rng.normal(0, 0.012, n_days)))
        df = pd.DataFrame({"Open": close, "High": high, "Low": low, "Close": close, "Volume": vols}, index=idx)
        m = tech_metrics(df)
        if not m:
            continue
        social = {"yahoo_checked": True}
        if hot or rng.random() < 0.3:
            base = int(rng.integers(5, 60))
            g = rng.uniform(1.4, 4.0) if hot else rng.uniform(0.7, 1.3)
            social["ape"] = {"rank": int(rng.integers(5, 90)), "mentions": int(base * g),
                             "mentions_24h": base, "upvotes": int(base * g * 12)}
        social["st"] = {"msgs_day": float(rng.uniform(40, 400) if hot else rng.uniform(2, 60)),
                        "bull": float(rng.uniform(0.55, 0.85)) if rng.random() < 0.8 else None, "watchers": 1000}
        if hot and rng.random() < 0.5:
            social["st_rank"] = int(rng.integers(1, 30))
        if hot and rng.random() < 0.4:
            social["yahoo_rank"] = int(rng.integers(1, 40))
        social["news"] = {"count": int(rng.integers(3, 9) if hot else rng.integers(0, 3)),
                          "headlines": ["Przykładowy nagłówek (DEMO) – dane syntetyczne"]}
        social["trends"] = float(rng.uniform(1.3, 3.2)) if hot else float(rng.uniform(0.6, 1.3))
        if rng.random() < 0.3:
            social["x"] = {"count_7d": int(rng.integers(200, 9000)), "ratio": float(rng.uniform(1.2, 3.5) if hot else rng.uniform(0.7, 1.2))}
        fv = {"sector": random.choice(["Technology", "Healthcare", "Energy", "Industrials", "Financial"]),
              "industry": "Demo", "mcap": float(rng.integers(3e8, 8e9)), "float": float(rng.integers(8e6, 2e8)),
              "short_float": float(rng.uniform(1, 28)), "rel_vol": float(rng.uniform(0.8, 3.5)),
              "earnings_days": int(rng.integers(1, 40))}
        recs.append(build_record(sym, name, m, social, {}, today, fv))
    SOURCE_STATUS.update({"tryb": "DEMO – dane syntetyczne, nie rynkowe"})
    return recs, 0.0


# --------------------------------------------------------------------------- #
# Zapis wyników
# --------------------------------------------------------------------------- #
def write_outputs(recs, out_dir, today, mode, elapsed, args):
    recs = sorted(recs, key=lambda r: -r["score"])
    payload = {
        "version": VERSION, "mode": mode, "date": today,
        "generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "generated_ts": time.time(),
        "last_bar": LAST_BAR["date"],
        "scan_mode": LAST_PAYLOAD.get("scan_mode", "full"),
        "elapsed_s": round(elapsed, 1),
        "params": {"min_price": args.min_price, "min_dollar_vol": args.min_dollar_vol, "weights": WEIGHTS},
        "sources": SOURCE_STATUS,
        "market": EXTRA.get("market"), "lessons": LESSONS,
        "results": recs,
    }
    if not FB["url"] and EXTRA.get("backtest"):        # bez bazy backtest jedzie razem z raportem
        payload["backtest"] = EXTRA["backtest"]
    LAST_PAYLOAD["obj"] = payload
    (out_dir / "results.json").write_text(json.dumps(clean(payload), ensure_ascii=False, default=str),
                                          encoding="utf-8")

    cols = ["ticker", "name", "score", "pillars", "price", "avg_dollar_vol", "vol_ratio_3d", "days_vol_up",
            "ret_5d", "ret_20d", "rs_rank", "rsi", "atr_pct", "reddit_mentions", "reddit_growth", "st_msgs_day",
            "st_bull", "st_trending", "yahoo_trending", "news_3d", "trends_ratio", "x_ratio",
            "sector", "float", "short_float", "earnings_days", "flags", "signals"]
    with open(out_dir / "results.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in recs:
            w.writerow([("; ".join(r[c]) if isinstance(r[c], list) else r[c]) for c in cols])

    tpl = None
    here = Path(__file__).resolve().parent
    for p in sorted(glob.glob(str(here / "dashboard_template*.html"))):
        tpl = Path(p)
    if tpl:
        html = tpl.read_text(encoding="utf-8")
        blob = json.dumps(clean(payload), ensure_ascii=False, default=str).replace("<", "\\u003c")
        html = html.replace("/*__SCAN_DATA__*/null", blob)
        (out_dir / "swing_report.html").write_text(html, encoding="utf-8")
    else:
        print("  ! nie znaleziono dashboard_template*.html obok skryptu – pominięto raport HTML")
    return recs


# --------------------------------------------------------------------------- #
# Firebase Realtime Database (REST) – wyniki trafiają do bazy, telefon je czyta
# Wymagane zmienne środowiskowe: FIREBASE_DB_URL, FIREBASE_SERVICE_ACCOUNT (JSON klucza)
# --------------------------------------------------------------------------- #
FB = {"url": None, "token": None, "exp": 0}
LAST_PAYLOAD = {"obj": None}
HIST_STORE = {"obj": None}


def fb_redact(msg):
    return re.sub(r"access_token=[^&\s'\")]+", "access_token=***", str(msg))


def fb_init():
    url = os.environ.get("FIREBASE_DB_URL", "").strip().rstrip("/")
    if not url:
        sys.exit("Brak zmiennej FIREBASE_DB_URL (adres bazy Firebase Realtime Database).")
    FB["url"] = url


def fb_params():
    if os.environ.get("FIREBASE_EMULATOR"):          # tylko testy lokalne
        return {}
    if time.time() < FB["exp"] - 120 and FB["token"]:
        return {"access_token": FB["token"]}
    raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not raw:
        sys.exit("Brak zmiennej FIREBASE_SERVICE_ACCOUNT (zawartość pliku JSON z kluczem konta usługi).")
    try:
        from google.oauth2 import service_account
        from google.auth.transport.requests import Request
        info = json.loads(raw)
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/firebase.database",
                          "https://www.googleapis.com/auth/userinfo.email"])
        creds.refresh(Request())
    except Exception as e:
        sys.exit(f"Firebase: nie udało się zalogować kontem usługi ({e.__class__.__name__}). "
                 "Sprawdź, czy sekret zawiera cały plik JSON.")
    FB["token"] = creds.token
    FB["exp"] = time.time() + 3000
    return {"access_token": FB["token"]}


def fb_get(path):
    try:
        r = requests.get(f"{FB['url']}/{path}.json", params=fb_params(), timeout=60)
        r.raise_for_status()
        return r.json()
    except SystemExit:
        raise
    except Exception as e:
        print(f"  ! Firebase GET {path}: {fb_redact(e)}")
        return None


def fb_put(path, obj, critical=True, merge=False):
    """merge=True dopisuje podane klucze i nie rusza pozostałych."""
    body = json.dumps(clean(obj), ensure_ascii=False, default=str).encode("utf-8")
    try:
        r = (requests.patch if merge else requests.put)(f"{FB['url']}/{path}.json", params=fb_params(), data=body,
                                                         headers={"Content-Type": "application/json"}, timeout=120)
        r.raise_for_status()
    except SystemExit:
        raise
    except Exception as e:
        if not critical:
            print(f"  ! Firebase: zapis do /{path} nieudany (pomijam): {fb_redact(e)}")
            return False
        sys.exit(f"Firebase: zapis do /{path} nieudany: {fb_redact(e)}. "
                 "Sprawdź adres bazy i czy konto usługi ma dostęp do tego projektu.")
    return True


def fb_upload(payload):
    reg = ((payload.get("market") or {}).get("regime") or {})
    fb_put("swing/latest", payload)                                  # najpierw dane,
    fb_put("swing/meta", {"generated_ts": payload.get("generated_ts"), "generated": payload.get("generated"),
                          "last_bar": payload.get("last_bar"), "count": len(payload.get("results", [])),
                          "scan_mode": payload.get("scan_mode"), "version": VERSION,
                          "regime": reg.get("label"), "regime_score": reg.get("score"),
                          "live_ts": payload.get("live_ts")})   # potem znacznik
    if payload.get("scan_mode") == "full":
        fb_put("swing/last_full", now_eastern().date().isoformat(), critical=False)


def fb_upload_extras():
    """Dodatki zapisywane po wynikach głównych – ich awaria nie psuje skanu."""
    if EXTRA.get("backtest"):
        fb_put("swing/backtest", EXTRA["backtest"], critical=False)
    if EXTRA.get("snapshots") is not None:
        fb_put("swing/snapshots", EXTRA["snapshots"], critical=False)
    if EXTRA.get("tracker"):
        fb_put("swing/tracker", EXTRA["tracker"], critical=False)
    if EXTRA.get("rs_breaks"):
        fb_put("swing/rs_dist", EXTRA["rs_breaks"], critical=False)
    if EXTRA.get("sectors"):
        fb_put("swing/sectors", EXTRA["sectors"], critical=False)
    if EXTRA.get("strong"):
        fb_put("swing/strong", EXTRA["strong"], critical=False)
    if EXTRA.get("mom_low") is not None:
        fb_put("swing/mom_low", EXTRA["mom_low"], critical=False)
    if EXTRA.get("earnings"):
        fb_put("swing/earnings", EXTRA["earnings"], critical=False)


def fb_upload_premarket(payload):
    fb_put("swing/premarket", payload)
    if EXTRA.get("extq"):                              # przed pm_meta: strona czyta to, gdy zobaczy nowy znacznik
        fb_put("swing/extq", {"ts": time.time(), "q": EXTRA.pop("extq")}, critical=False)
    fb_put("swing/pm_meta", {"generated_ts": payload.get("generated_ts"), "generated": payload.get("generated"),
                             "et_time": payload.get("et_time"), "date": payload.get("date"),
                             "count": payload.get("count"), "session": payload.get("session"), "version": VERSION})


def market_hours_now():
    n = now_eastern()
    return n.weekday() < 5 and dt.time(9, 30) <= n.time() <= session_close(n.date(), 45)


# --------------------------------------------------------------------------- #
# Tryb --serve: strona na żywo (localhost) z przyciskiem Odśwież i auto-odświeżaniem
# --------------------------------------------------------------------------- #
def render_html(out_dir, live):
    here = Path(__file__).resolve().parent
    tpl = sorted(glob.glob(str(here / "dashboard_template*.html")))[-1]
    html = Path(tpl).read_text(encoding="utf-8")
    blob = "null"
    rp = out_dir / "results.json"
    if rp.exists():
        blob = rp.read_text(encoding="utf-8").replace("<", "\\u003c")
    html = html.replace("/*__SCAN_DATA__*/null", blob)
    return html.replace("/*__LIVE__*/false", "true" if live else "false")


def start_scan(args, out_dir):
    if STATE["state"] == "running":
        return False
    STATE.update(state="running", message="Start skanowania…", started=time.time())

    def work():
        try:
            SOURCE_STATUS.clear()
            LAST_BAR["date"] = None
            today = dt.date.today().isoformat()
            recs, el = run_live(args, out_dir, today)
            write_outputs(recs, out_dir, today, "live", el, args)
            STATE.update(state="idle", message="", finished=time.time())
        except BaseException as e:      # także SystemExit z komunikatem
            STATE.update(state="error", message=str(e) or e.__class__.__name__, finished=time.time())

    threading.Thread(target=work, daemon=True).start()
    return True


def auto_loop(args, out_dir):
    """W godzinach sesji USA odświeża co --interval minut + jedno skanowanie po zamknięciu (16:10 ET)."""
    while True:
        time.sleep(60)
        if STATE["state"] == "running":
            continue
        n = now_eastern()
        if n.weekday() >= 5:
            continue
        last = STATE.get("finished") or 0
        age_min = (time.time() - last) / 60
        in_window = dt.time(9, 30) <= n.time() <= session_close(n.date(), 45)
        close_dt = n.replace(hour=session_close(n.date()).hour, minute=10, second=0, microsecond=0)
        after_close_due = n >= close_dt and last < close_dt.timestamp()
        if (in_window and age_min >= args.interval) or after_close_due:
            start_scan(args, out_dir)


def serve(args, out_dir):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, ctype="application/json; charset=utf-8", code=200):
            b = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                self._send(render_html(out_dir, True), "text/html; charset=utf-8")
            elif path == "/data.json":
                rp = out_dir / "results.json"
                self._send(rp.read_bytes() if rp.exists() else "null")
            elif path == "/status":
                self._send(json.dumps({
                    "state": STATE["state"], "message": STATE["message"],
                    "finished": STATE["finished"], "has_data": (out_dir / "results.json").exists(),
                    "market_open": session_in_progress(), "auto": not args.no_auto, "interval": args.interval,
                }))
            else:
                self._send("not found", "text/plain", 404)

        def do_POST(self):
            if self.path.split("?")[0] == "/refresh":
                started = start_scan(args, out_dir)
                self._send(json.dumps({"started": started}))
            else:
                self._send("not found", "text/plain", 404)

    rp = out_dir / "results.json"
    if rp.exists():
        STATE["finished"] = rp.stat().st_mtime
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), H)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"\nSwing Scanner działa na żywo: {url}")
    print("Zostaw to okno otwarte. Przycisk „Odśwież dane” w przeglądarce uruchamia nowe skanowanie.")
    print("Ctrl+C kończy program.\n")
    stale = (not rp.exists()) or (time.time() - rp.stat().st_mtime > args.interval * 60)
    if stale:
        start_scan(args, out_dir)
    if not args.no_auto:
        threading.Thread(target=auto_loop, args=(args, out_dir), daemon=True).start()
    if args.open:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nZakończono.")


def reset_run_state():
    SOURCE_STATUS.clear()
    PREV.update(latest=None, loaded=False)
    LAST_PAYLOAD.clear()
    LAST_PAYLOAD["obj"] = None
    LAST_BAR["date"] = None


LOOP_MIN_LEFT = 120      # s: gdy do limitu zostało mniej, pętla nie zaczyna już nowego przebiegu


FULL_TRIES, FULL_RETRY = 3, 30 * 60          # wieczorny skan: ile prób dziennie i jaka przerwa przed awaryjną


def run_loop(args, out_dir):
    """Jedno uruchomienie GitHub Actions pracuje do args.loop_minutes minut i odświeża dane w pętli."""
    import copy
    t_end = time.time() + args.loop_minutes * 60
    fb_init()
    if not getattr(args, "no_alerts", False):
        if tg_connect():
            try:
                tg_channel(force=True)
            except Exception as e:
                print(f"  ! kanał pominięty: {e.__class__.__name__}: {tg_redact(e)}")
    signals()                                   # przy starcie sprząta też sygnały wysłane bez spełnienia warunków
    last_quick = 0.0
    tries, tried_at = 0, 0.0                    # wieczorny pełny skan w tym uruchomieniu
    while True:
        left = (t_end - time.time()) / 60
        if left * 60 < LOOP_MIN_LEFT:
            break
        reset_run_state()
        load_user_state()
        now = now_eastern()
        sess = us_session(now)
        a = copy.copy(args)
        a.loop_minutes = 0
        today = dt.date.today().isoformat()
        try:
            d_et = now.date().isoformat()
            need_full, state = False, {}
            if sess in ("after", "night") and now.time() >= session_close(now.date(), 15) and now.weekday() < 5:
                meta = fb_get("swing/meta") or {}
                state = fb_get("swing/full_state") or {}
                state = state if state.get("d") == d_et else {}
                first = meta.get("last_bar") != d_et and fb_get("swing/full_try") != d_et
                # awaryjny: poprzedni się wywrócił albo Yahoo odmówiło części danych; po przerwie, najwyżej FULL_TRIES prób dziennie
                again = bool(state) and state.get("n", 0) < FULL_TRIES and time.time() - state.get("ts", 0) >= FULL_RETRY and (
                    bool(state.get("gap")) or (not state.get("done") and meta.get("last_bar") != d_et))
                need_full = first or again
            if need_full and left >= 40 and tries < FULL_TRIES and time.time() - tried_at >= FULL_RETRY:
                n = state.get("n", 0) + 1
                tries, tried_at = tries + 1, time.time()
                fb_put("swing/full_try", d_et, critical=False)
                fb_put("swing/full_state", {"d": d_et, "n": n, "ts": time.time(), "done": False}, critical=False)
                print(f"\n=== Pętla: dzienny pełny skan ({now:%H:%M} ET{f', awaryjny, próba {n}' if n > 1 else ''}) ===")
                a.mode = "full"
                fails = YSES["fail"]
                run_scan_once(a, out_dir, today)
                fb_put("swing/full_state", {"d": d_et, "n": n, "ts": time.time(), "done": True, "gap": YSES["fail"] > fails}, critical=False)
                (out_dir / ".continue").write_text("1")  # pełny skan kończy turę, a ceny po sesji i w nocy bierze od razu następna
                break
            elif sess == "regular":
                if time.time() - last_quick >= 29 * 60:
                    print(f"\n=== Pętla: odświeżenie skanu ({now:%H:%M} ET) ===")
                    a.mode = "quick"
                    run_scan_once(a, out_dir, today)
                    last_quick = time.time()
                else:
                    print(f"\n=== Pętla: ceny na żywo ({now:%H:%M} ET) ===")
                    if not live_refresh(a):
                        a.mode = "quick"
                        run_scan_once(a, out_dir, today)
                        last_quick = time.time()
                    elif LIVE["ok"]:
                        if not getattr(a, "no_social", False):
                            buzz_safe("live", alerts=not getattr(a, "no_alerts", False))
                        pump_safe("live")
                        term_safe("live")
                    else:
                        print("  ! Yahoo oddało mniej niż połowę cen – następna próba za 5 minut")
                if a.mode == "quick":
                    LIVE.update(base=None, hist=None, full_ts=time.time(), ok=True)      # nowy skan = nowa lista spółek
                wait = LIVE_EVERY if LIVE["ok"] else LIVE_FALLBACK
            elif sess == "pre":
                print(f"\n=== Pętla: premarket ({now:%H:%M} ET) ===")
                a.mode = "ext"
                run_scan_once(a, out_dir, today)
                wait = 15 * 60                          # premarket: co 15 min, bez czekania na harmonogram
            elif sess in ("night", "after"):
                print(f"\n=== Pętla: poza sesją – {SESSION_PL[sess]} ({now:%H:%M} ET) ===")
                a.mode = "ext"
                run_scan_once(a, out_dir, today)
                n2 = now_eastern()
                full_at = n2.replace(hour=session_close(n2.date(), 15).hour, minute=15, second=5, microsecond=0)
                pause = (full_at - n2).total_seconds()
                if sess == "after" and pause > 0:       # sesja właśnie się skończyła: zaczekaj na pełny skan, nie na harmonogram GitHuba
                    if t_end - time.time() - pause < 41 * 60:
                        (out_dir / ".continue").write_text("1")
                        print("Za mało czasu na pełny skan – zrobi go następna tura, uruchomiona od razu.")
                        break
                    print(f"Czekam {pause / 60:.0f} min na dzienny pełny skan.")
                    time.sleep(pause)
                    continue
                wait = 15 * 60                          # po sesji i w nocy też co 15 min (GitHub sam uruchamiał skaner co ok. godzinę)
            else:
                print("Przerwa w handlu USA: odświeżam Terminal (waluty, krypto, newsy) i Reddita, i kończę pętlę.")
                term_safe("closed")
                if not getattr(a, "no_social", False):
                    buzz_safe("closed")                 # na Reddicie piszą też w weekend; bez wiadomości na Telegram, bo giełda stoi
                if us_session(now_eastern() + dt.timedelta(minutes=75)) != "night":
                    break
                wait = 15 * 60                          # zaraz sesja nocna: zaczekaj na nią, nie na harmonogram GitHuba
        except SystemExit as e:                     # błąd jednego przebiegu nie kończy pętli w sesji
            print(f"  ! przebieg przerwany: {e}")
            if sess == "closed":
                break
            wait = 5 * 60
        except Exception as e:
            print(f"  ! błąd przebiegu: {e.__class__.__name__}: {e}")
            if sess == "closed":
                break
            wait = 5 * 60
        # następny przebieg wyrównany do pełnych 1 / 5 / 15 minut
        nxt = (time.time() // wait + 1) * wait
        # (zapas 30 s: po przebudzeniu musi zostać co najmniej LOOP_MIN_LEFT, inaczej pętla
        #  skończyłaby się na początku kolejnego obrotu, bez zamówienia następnej tury)
        if nxt > t_end - LOOP_MIN_LEFT - 30:
            # limit czasu jednego uruchomienia: poproś GitHuba o następne, żeby nie czekać na harmonogram
            if us_session() != "closed" or us_session(now_eastern() + dt.timedelta(minutes=75)) == "night":
                try:
                    (out_dir / ".continue").write_text("1")
                    print("Koniec limitu czasu – następna tura zostanie uruchomiona od razu.")
                except Exception:
                    pass
            break
        time.sleep(max(5, nxt - time.time()))
    print("Pętla zakończona.")


def main():
    ap = argparse.ArgumentParser(description="Swing Scanner – wolumen + zainteresowanie social/media")
    ap.add_argument("--tickers", help="lista oddzielona przecinkami zamiast całego rynku, np. PBF,MXL,OSS")
    ap.add_argument("--finviz-csv", help="CSV wyeksportowany ze screenera Finviz (uniwersum + float/short/sektor)")
    ap.add_argument("--finviz-url", help="URL screenera Finviz – eksport przez Finviz Elite (token: FINVIZ_API_KEY)")
    ap.add_argument("--min-price", type=float, default=2.0)
    ap.add_argument("--min-dollar-vol", type=float, default=3e6, help="min. średni dzienny obrót w USD (20 dni)")
    ap.add_argument("--candidates", type=int, default=60, help="ilu najlepszych technicznie wzbogacać o social")
    ap.add_argument("--max-universe", type=int, default=0, help="test: losowa próba N spółek z rynku")
    ap.add_argument("--trends", action="store_true", help="dodaj Google Trends (wolne)")
    ap.add_argument("--trends-top", type=int, default=20)
    ap.add_argument("--no-social", action="store_true", help="tylko wolumen/cena")
    ap.add_argument("--demo", action="store_true", help="dane syntetyczne, bez internetu")
    ap.add_argument("--out", default="swing_out", help="katalog wynikowy")
    ap.add_argument("--firebase", action="store_true", help="zapisz wyniki do Firebase (zmienne FIREBASE_DB_URL, FIREBASE_SERVICE_ACCOUNT)")
    ap.add_argument("--mode", choices=["full", "quick", "ext", "premarket", "auto"], default="full",
                    help="full = cały rynek; quick = poprzednie wyniki + aktualne trendy; "
                         "ext (= premarket) = ruch poza sesją: after-hours, noc, premarket; "
                         "auto = sam wybiera wg pory: sesja → quick, poza sesją → ext, przerwa → pomija (wymagają --firebase)")
    ap.add_argument("--only-market-hours", action="store_true", help="wyjdź, jeśli giełda USA nie jest teraz otwarta")
    ap.add_argument("--only-premarket-hours", action="store_true", help="wyjdź, jeśli nie trwa teraz premarket USA (04:00–09:30 ET)")
    ap.add_argument("--no-backtest", action="store_true", help="pomiń backtest w pełnym skanie")
    ap.add_argument("--no-market", action="store_true", help="pomiń kontekst rynku (indeksy, VIX, sektory)")
    ap.add_argument("--no-sectors", action="store_true", help="nie pobieraj sektorów spółek z Yahoo")
    ap.add_argument("--sector-limit", type=int, default=60, help="ile nowych sektorów pobrać w jednym uruchomieniu")
    ap.add_argument("--no-alerts", action="store_true", help="nie wysyłaj alertów Telegram")
    ap.add_argument("--loop-minutes", type=int, default=0,
                    help="z --mode auto: w czasie sesji głównej pracuj w pętli do N minut (ceny co minutę, pełne odświeżenie "
                         "co 30 min); poza sesją jeden przebieg; po 16:15 ET sam robi dzienny pełny skan")
    ap.add_argument("--telegram-test", action="store_true", help="połącz z Telegramem i wyślij wiadomość testową")
    ap.add_argument("--serve", action="store_true", help="strona na żywo na localhost z przyciskiem Odśwież")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--interval", type=int, default=30, help="auto-odświeżanie w trakcie sesji USA, co ile minut")
    ap.add_argument("--no-auto", action="store_true", help="wyłącz auto-odświeżanie (zostaje przycisk)")
    ap.add_argument("--open", action="store_true", help="otwórz przeglądarkę automatycznie")
    args = ap.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    today = dt.date.today().isoformat()
    if args.finviz_csv and args.finviz_url:
        sys.exit("Podaj tylko jedno: --finviz-csv albo --finviz-url.")
    if args.telegram_test:
        if args.firebase:
            fb_init()
        telegram_test()
        return
    if args.only_market_hours and not market_hours_now():
        print("Poza godzinami sesji USA – pomijam to uruchomienie.")
        return
    if args.only_premarket_hours and not premarket_hours_now():
        print("Poza godzinami premarketu USA – pomijam to uruchomienie.")
        return
    if args.mode == "premarket":
        args.mode = "ext"
    if args.loop_minutes and args.firebase:
        run_loop(args, out_dir)
        return
    if args.mode == "auto":
        sess = us_session()
        if sess == "regular":
            args.mode = "quick"
        elif sess in ("night", "pre", "after"):
            args.mode = "ext"
        else:
            print("Przerwa w handlu USA (20:00–21:00 ET albo weekend) – pomijam to uruchomienie.")
            return
        print(f"Tryb auto: teraz {SESSION_PL[sess]} → {args.mode}")
    if args.firebase:
        fb_init()
        load_user_state()
    run_scan_once(args, out_dir, today)


def run_scan_once(args, out_dir, today):
    if args.mode == "ext":
        if not args.firebase:
            sys.exit("Tryb ext (poza sesją) działa w chmurze – dodaj --firebase.")
        payload, el = run_premarket(args, out_dir, today)
        (out_dir / "premarket.json").write_text(json.dumps(clean(payload), ensure_ascii=False, default=str), encoding="utf-8")
        fb_upload_premarket(payload)
        buzz_safe("ext", alerts=not args.no_alerts)
        pump_safe("ext")
        term_safe("ext")
        if not args.no_alerts:
            run_alerts("ext", payload)
        print(f"Poza sesją ({payload['session_pl']}) zapisane do Firebase ({payload['count']} spółek, {payload['with_premarket']} z ruchem poza sesją).")
        print(f"{'#':>2} {'Ticker':<7}{'Gap':>8} {'Wol.pm':>7} {'Score':>6}")
        for i, r in enumerate(payload["results"][:15], 1):
            print(f"{i:>2} {r['ticker']:<7}{(r['gap'] or 0) * 100:>7.1f}% {(r['pm_vol_ratio'] or 0) * 100:>6.1f}% {r['base_score'] or 0:>6.0f}")
        print("Źródła:", ", ".join(f"{k}={v}" for k, v in SOURCE_STATUS.items()))
        return
    if args.serve:
        if args.demo:
            sys.exit("--serve działa na prawdziwych danych (bez --demo).")
        serve(args, out_dir)
        return
    if args.demo:
        recs, el = run_demo(args, out_dir, today)
        mode = "demo"
    else:
        recs, el = run_live(args, out_dir, today)
        mode = "live"
    recs = write_outputs(recs, out_dir, today, mode, el, args)
    if args.firebase:
        fb_upload(LAST_PAYLOAD["obj"])
        fb_upload_extras()
        after_scan(LAST_PAYLOAD.get("scan_mode", "full"), recs)
        buzz_safe(LAST_PAYLOAD.get("scan_mode", "full"), alerts=not args.no_alerts)
        pump_safe(LAST_PAYLOAD.get("scan_mode", "full"))
        term_safe(LAST_PAYLOAD.get("scan_mode", "full"))
        print(f"Wyniki zapisane do Firebase ({len(recs)} spółek).")
        if not args.no_alerts:
            run_alerts(LAST_PAYLOAD.get("scan_mode", "full"), LAST_PAYLOAD["obj"])

    print(f"\nTOP 15 ({mode}, {today}):")
    print(f"{'#':>2} {'Ticker':<7}{'Score':>6} {'Cena':>8} {'Wol3d':>6} {'5d%':>7} {'RSI':>5}  Sygnały")
    for i, r in enumerate(recs[:15], 1):
        print(f"{i:>2} {r['ticker']:<7}{r['score']:>6.1f} {r['price']:>8.2f} {r['vol_ratio_3d']:>5.1f}x "
              f"{r['ret_5d'] * 100:>6.1f}% {r['rsi']:>5.0f}  {', '.join(r['signals'][:2])}")
    print(f"\nZapisano: {out_dir / 'results.json'}, {out_dir / 'results.csv'}, {out_dir / 'swing_report.html'}")
    print("Źródła:", ", ".join(f"{k}={v}" for k, v in SOURCE_STATUS.items()))


if __name__ == "__main__":
    main()
