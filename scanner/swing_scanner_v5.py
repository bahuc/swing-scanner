#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Swing Scanner v5
================
Skanuje rynek USA w poszukiwaniu spółek, które od kilku dni mają:
  * rosnący wolumen (i zdrową strukturę trendu),
  * rosnące zainteresowanie w social media / mediach
    (Reddit przez ApeWisdom, StockTwits, Yahoo trending + newsy, Google Trends,
     opcjonalnie X przez oficjalne API).

Wynik: results.json, results.csv oraz samodzielny raport HTML (swing_report.html).

Uruchomienie (po zamknięciu sesji USA, żeby ostatnia świeca była kompletna):
    pip install yfinance pandas requests pytrends
    python swing_scanner_v5.py                       # cały rynek USA (jednorazowo)
    python swing_scanner_v5.py --serve               # strona na żywo: localhost + przycisk Odśwież + auto
    python swing_scanner_v5.py --tickers PBF,MXL,OSS # tylko Twoja lista
    python swing_scanner_v5.py --finviz-csv export.csv      # uniwersum z screenera Finviz (CSV)
    python swing_scanner_v5.py --finviz-url "<URL screenera>"  # Finviz Elite (FINVIZ_API_KEY)
    python swing_scanner_v5.py --firebase --mode quick   # chmura (GitHub Actions): zapis wyników do Firebase
    python swing_scanner_v5.py --demo                # podgląd na danych syntetycznych

Opcjonalnie X (płatne API): ustaw zmienną środowiskową X_BEARER_TOKEN.

To narzędzie jest skanerem/filtrem, nie doradztwem inwestycyjnym.
"""
import argparse
import csv
import datetime as dt
import glob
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

VERSION = "v5"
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


def session_in_progress():
    """True, gdy trwa sesja USA (dzisiejsza świeca dzienna jest jeszcze niepełna)."""
    n = now_eastern()
    return n.weekday() < 5 and dt.time(9, 30) <= n.time() < dt.time(16, 10)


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


# --------------------------------------------------------------------------- #
# Uniwersum spółek (NASDAQ Trader – darmowe listy symboli)
# --------------------------------------------------------------------------- #
BAD_NAME = re.compile(r"warrant|\bright|\bunit|preferred|depositary|notes due|% notes|trust preferred|"
                      r"acquisition corp|etn\b|fund\b", re.I)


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
            if sv(r.get("ETF")) == "Y" or sv(r.get("Test Issue")) == "Y":
                continue
            if BAD_NAME.search(name):
                continue
            rows[sym] = name.split(" - ")[0][:60]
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
def tech_metrics(df):
    """df: kolumny Open/High/Low/Close/Volume (dzienne). Zwraca dict lub None."""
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

    pc = c.shift(1)
    tr = pd.concat([h - lo, (h - pc).abs(), (lo - pc).abs()], axis=1).max(axis=1)
    atr = float(tr.ewm(alpha=1 / 14, adjust=False).mean().iloc[-1])

    sma20 = float(c.tail(20).mean())
    sma50 = float(c.tail(50).mean())
    high20 = float(h.tail(20).max())

    n = 30
    cl = c.tail(n).tolist()
    vl = v.tail(n).tolist()
    return {
        "price": last,
        "avg_dollar_vol": dv20,
        "vol_ratio_3d": vol_ratio_3d,
        "vol_ratio_1d": vol_ratio_1d,
        "days_vol_up": days_up,
        "vol_streak": streak,
        "ret_1d": float(c.iloc[-1] / c.iloc[-2] - 1),
        "ret_5d": float(c.iloc[-1] / c.iloc[-6] - 1),
        "ret_20d": float(c.iloc[-1] / c.iloc[-21] - 1),
        "rsi": rsi,
        "atr": atr,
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


def download_prices(tickers, chunk=300):
    import yfinance as yf
    out = {}
    total = len(tickers)
    for i in range(0, total, chunk):
        part = tickers[i:i + chunk]
        print(f"  ceny: {min(i + chunk, total)}/{total}", end="\r", flush=True)
        try:
            data = yf.download(part, period="6mo", interval="1d", group_by="ticker",
                               auto_adjust=True, threads=True, progress=False)
        except Exception as e:
            print(f"\n  ! błąd pobierania paczki: {e}")
            continue
        if data is None or data.empty:
            continue
        top = set(data.columns.get_level_values(0)) if isinstance(data.columns, pd.MultiIndex) else set()
        for t in part:
            if t in top:
                df = data[t]
                if df is not None and not df.empty and session_in_progress() \
                        and df.index[-1].date() == now_eastern().date():
                    df = df.iloc[:-1]            # niepełna dzisiejsza świeca – pomijamy
                if df is not None and not df.dropna(subset=["Close"]).empty:
                    d = df.dropna(subset=["Close"]).index[-1].date().isoformat()
                    if LAST_BAR["date"] is None or d > LAST_BAR["date"]:
                        LAST_BAR["date"] = d
                out[t] = df
        time.sleep(0.8)
    print()
    SOURCE_STATUS["yfinance_ceny"] = "ok" if out else "brak"
    return out


# --------------------------------------------------------------------------- #
# Źródła social / media
# --------------------------------------------------------------------------- #
def fetch_apewisdom(pages=6):
    """Reddit (WSB, r/stocks itd.) – agregat ApeWisdom, darmowe API."""
    res = {}
    for p in range(1, pages + 1):
        j = get_json(f"https://apewisdom.io/api/v1.0/filter/all-stocks/page/{p}", source="apewisdom")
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
                    "name": sv(r.get("name"))[:60],
                }
            except (TypeError, ValueError):
                continue
        if p >= int(j.get("pages") or 1):
            break
        time.sleep(0.5)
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


def fetch_yahoo_trending():
    j = get_json("https://query1.finance.yahoo.com/v1/finance/trending/US", params={"count": 50},
                 source="yahoo_trending")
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
            if title and len(heads) < 3:
                heads.append(title[:140])
    return {"count": cnt, "headlines": heads}


def google_trends(symbols, sleep=2.0):
    """Stosunek zainteresowania z ostatnich 3 dni do poprzednich 14 dni."""
    try:
        from pytrends.request import TrendReq
    except ImportError:
        SOURCE_STATUS["google_trends"] = "pominięte (brak pytrends)"
        return {}
    py = TrendReq(hl="en-US", tz=0)
    out, fails = {}, 0
    for s in symbols:
        try:
            py.build_payload([f"{s} stock"], timeframe="today 1-m")
            d = py.interest_over_time()
            if d is None or d.empty:
                continue
            ser = d.iloc[:, 0].astype(float)
            base = ser.iloc[-17:-3].mean()
            out[s] = float(ser.tail(3).mean() / base) if base > 0 else None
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
def build_record(sym, name, m, social, hist, today, fv=None):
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
    s_gt = scale(social.get("trends"), 1.0, 3.0) if social.get("trends") is not None else None
    s_media = mean_available([(s_news, 1.0), (s_yt, 0.7), (s_gt, 1.0)])

    w = WEIGHTS
    score = 100 * (w["vol"] * s_vol + w["trend"] * s_trend
                   + w["social"] * nz(s_social) + w["media"] * nz(s_media))
    pillars = sum(1 for p in (s_vol, s_trend, s_social, s_media) if p is not None and p >= 0.5)

    flags = []
    if m["ret_5d"] > 0.25 or m["rsi"] > 80:
        flags.append("rozciągnięta")
    if m["ret_5d"] > 0.40 or (m["price"] < 2 and m["ret_5d"] > 0.20):
        flags.append("ryzyko pump")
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
    if fv.get("earnings_days") is not None and 0 <= fv["earnings_days"] <= 7:
        flags.append(f"wyniki za {fv['earnings_days']} d")

    sig = []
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
        "price": r2(m["price"]), "avg_dollar_vol": r2(m["avg_dollar_vol"], 0),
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
        "sector": fv.get("sector"), "industry": fv.get("industry"),
        "mcap": r2(fv.get("mcap"), 0), "float": r2(fv.get("float"), 0),
        "short_float": r2(fv.get("short_float"), 1), "fv_rel_vol": r2(fv.get("rel_vol")),
        "earnings_days": fv.get("earnings_days"),
    }
    return rec


# --------------------------------------------------------------------------- #
# Tryb live
# --------------------------------------------------------------------------- #
def run_live(args, out_dir, today):
    t0 = time.time()
    names = {}
    fvdata = {}
    ape, st_trend, yh_trend = {}, {}, {}
    if not args.no_social:
        log("[1/5] Pobieram trendy social (Reddit/ApeWisdom, StockTwits, Yahoo)...")
        ape = fetch_apewisdom()
        st_trend = fetch_stocktwits_trending()
        yh_trend = fetch_yahoo_trending()
        SOURCE_STATUS.setdefault("stocktwits", "ok" if st_trend else "brak")
        SOURCE_STATUS["yahoo_trending"] = "ok" if yh_trend else SOURCE_STATUS.get("yahoo_trending", "brak")
    else:
        log("[1/5] Social pominięte (--no-social)")

    tick = None
    scan_mode = "full"
    if getattr(args, "mode", "full") == "quick" and FB["url"]:
        prev = fb_get("swing/latest")
        prev_res = (prev or {}).get("results") or []
        if isinstance(prev_res, dict):
            prev_res = list(prev_res.values())
        if prev_res:
            names = {r["ticker"]: sv(r.get("name")) for r in prev_res if r.get("ticker")}
            hot_ape = sorted(ape, key=lambda t: -ape[t].get("mentions", 0))[:150]
            for t in hot_ape:
                names.setdefault(t, ape[t].get("name", ""))
            for t in list(st_trend) + list(yh_trend):
                names.setdefault(t, "")
            tick = sorted(t for t in names if re.fullmatch(r"[A-Z]{1,5}", t))
            scan_mode = "quick"
            log(f"[1/5] Tryb szybki: {len(tick)} tickerów (poprzedni wynik + aktualne trendy)")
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

    log("[2/5] Pobieram notowania dzienne (yfinance)...")
    prices = download_prices(tick)
    metrics = {}
    for t, df in prices.items():
        try:
            m = tech_metrics(df)
        except Exception:
            continue
        if m and m["price"] >= args.min_price and m["avg_dollar_vol"] >= args.min_dollar_vol:
            metrics[t] = m
    print(f"      {len(metrics)} spółek spełnia filtry (cena ≥ {args.min_price}, "
          f"średni obrót ≥ {args.min_dollar_vol:,.0f} USD)")
    if not metrics:
        sys.exit("Brak danych – sprawdź połączenie z internetem / yfinance.")

    # kandydaci: najlepsi technicznie + wszystko, co jest na topie w social
    pre = sorted(metrics, key=lambda t: -(0.55 * vol_score(metrics[t]) + 0.45 * trend_score(metrics[t])))
    cand = list(pre[:args.candidates])
    hot = [t for t in metrics if t in ape or t in st_trend or t in yh_trend]
    hot.sort(key=lambda t: -(ape.get(t, {}).get("mentions", 0)))
    for t in hot[:args.candidates // 2]:
        if t not in cand:
            cand.append(t)
    log(f"[4/5] Wzbogacam {len(cand)} kandydatów danymi social/media...")

    token = os.environ.get("X_BEARER_TOKEN")
    SOURCE_STATUS["x_api"] = "ok" if token else "pominięte (brak X_BEARER_TOKEN)"
    trends = {}
    if args.trends and not args.no_social:
        top_gt = sorted(cand, key=lambda t: -(0.55 * vol_score(metrics[t]) + 0.45 * trend_score(metrics[t])))[:args.trends_top]
        print(f"      Google Trends dla {len(top_gt)} spółek (wolne – ok. 2 s/spółkę)...")
        trends = google_trends(top_gt)
    else:
        SOURCE_STATUS["google_trends"] = "pominięte (użyj --trends)"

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
    recs = []
    for t in cand:
        try:
            recs.append(build_record(t, names.get(t, ""), metrics[t], social_all[t], hist, today, fvdata.get(t)))
        except Exception as e:          # jedna wadliwa spółka nie może wywrócić całego skanu
            print(f"  ! pominięto {t}: {e.__class__.__name__}: {e}")
    if not recs:
        sys.exit("Nie udało się obliczyć wyników dla żadnej spółki.")

    # historia
    hist[today] = {r["ticker"]: {"ape": r["reddit_mentions"], "st": r["st_msgs_day"]} for r in recs}
    for d in sorted(hist)[:-30]:
        hist.pop(d, None)
    if FB["url"]:
        fb_put("swing/history", hist)
    else:
        hist_path.write_text(json.dumps(hist), encoding="utf-8")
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
        "results": recs,
    }
    LAST_PAYLOAD["obj"] = payload
    (out_dir / "results.json").write_text(json.dumps(clean(payload), ensure_ascii=False, default=str),
                                          encoding="utf-8")

    cols = ["ticker", "name", "score", "pillars", "price", "avg_dollar_vol", "vol_ratio_3d", "days_vol_up",
            "ret_5d", "ret_20d", "rsi", "atr_pct", "reddit_mentions", "reddit_growth", "st_msgs_day",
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


def fb_put(path, obj):
    body = json.dumps(clean(obj), ensure_ascii=False, default=str).encode("utf-8")
    try:
        r = requests.put(f"{FB['url']}/{path}.json", params=fb_params(), data=body,
                         headers={"Content-Type": "application/json"}, timeout=120)
        r.raise_for_status()
    except SystemExit:
        raise
    except Exception as e:
        sys.exit(f"Firebase: zapis do /{path} nieudany: {fb_redact(e)}. "
                 "Sprawdź adres bazy i czy konto usługi ma dostęp do tego projektu.")


def fb_upload(payload):
    fb_put("swing/latest", payload)                                  # najpierw dane,
    fb_put("swing/meta", {"generated_ts": payload.get("generated_ts"), "generated": payload.get("generated"),
                          "last_bar": payload.get("last_bar"), "count": len(payload.get("results", [])),
                          "scan_mode": payload.get("scan_mode"), "version": VERSION})   # potem znacznik


def market_hours_now():
    n = now_eastern()
    return n.weekday() < 5 and dt.time(9, 30) <= n.time() <= dt.time(16, 45)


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
        in_window = dt.time(9, 30) <= n.time() <= dt.time(16, 45)
        close_dt = n.replace(hour=16, minute=10, second=0, microsecond=0)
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
    ap.add_argument("--mode", choices=["full", "quick"], default="full",
                    help="full = cały rynek; quick = poprzednie wyniki + aktualne trendy (wymaga --firebase)")
    ap.add_argument("--only-market-hours", action="store_true", help="wyjdź, jeśli giełda USA nie jest teraz otwarta")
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
    if args.only_market_hours and not market_hours_now():
        print("Poza godzinami sesji USA – pomijam to uruchomienie.")
        return
    if args.firebase:
        fb_init()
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
        print(f"Wyniki zapisane do Firebase ({len(recs)} spółek).")

    print(f"\nTOP 15 ({mode}, {today}):")
    print(f"{'#':>2} {'Ticker':<7}{'Score':>6} {'Cena':>8} {'Wol3d':>6} {'5d%':>7} {'RSI':>5}  Sygnały")
    for i, r in enumerate(recs[:15], 1):
        print(f"{i:>2} {r['ticker']:<7}{r['score']:>6.1f} {r['price']:>8.2f} {r['vol_ratio_3d']:>5.1f}x "
              f"{r['ret_5d'] * 100:>6.1f}% {r['rsi']:>5.0f}  {', '.join(r['signals'][:2])}")
    print(f"\nZapisano: {out_dir / 'results.json'}, {out_dir / 'results.csv'}, {out_dir / 'swing_report.html'}")
    print("Źródła:", ", ".join(f"{k}={v}" for k, v in SOURCE_STATUS.items()))


if __name__ == "__main__":
    main()
