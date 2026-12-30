"""Cała ścieżka na sztucznym rynku: dwa wieczorne pełne skany i skan w sesji → baza → strona w przeglądarce."""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from conftest import ROOT

NAMES = [f"A{a}{b}" for a in "ABCDEFGHIJKLMNO" for b in "ABCDEFGHIJKLMNOPQRST"]      # 300 spółek


class FakeYahoo:
    """Udaje yfinance: stałe w czasie notowania dzienne i 5-minutowe, przycięte do „teraz”."""

    def __init__(self, clock):
        self.clock, self.cache = clock, {}
        self.days = pd.bdate_range("2025-12-01", "2026-12-24")

    def full(self, t):
        if t not in self.cache:
            rng = np.random.default_rng(sum(ord(c) * 131 ** i for i, c in enumerate(t)))
            n = len(self.days)
            c = (18.0 if t == "^VIX" else 60.0) * np.exp(np.cumsum(rng.normal(0.0008, 0.018, n)))
            v = rng.lognormal(14.8, 0.25, n)
            if t in NAMES and NAMES.index(t) % 6 == 0:                  # część spółek: wybicie na dużym wolumenie
                c[-4:] *= np.array([1.03, 1.07, 1.11, 1.13])
                v[-4:] *= 3
            o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.003, n))
            hi, lo = np.maximum(o, c) * 1.008, np.minimum(o, c) * 0.992
            self.cache[t] = pd.DataFrame({"Open": o, "High": hi, "Low": lo, "Close": c, "Volume": v}, index=self.days)
        return self.cache[t]

    def download(self, tickers, interval="1d", **kw):
        now = pd.Timestamp(self.clock.now())
        if interval in ("1wk", "1mo"):
            return pd.concat({t: self.daily(t, now)[::5] for t in tickers}, axis=1)
        return pd.concat({t: self.daily(t, now) if interval == "1d" else self.intraday(t, now, 12 if interval == "60m" else 5) for t in tickers}, axis=1)

    def daily(self, t, now):
        return self.full(t)[:now.tz_localize(None).normalize()]

    def intraday(self, t, now, days=5):
        out = []
        for d, r in self.daily(t, now).tail(days).iterrows():
            idx = pd.date_range(f"{d:%Y-%m-%d} 08:00", f"{d:%Y-%m-%d} 17:55", freq="5min", tz="America/New_York")
            p = np.linspace(r.Open, r.Close, len(idx))
            out.append(pd.DataFrame({"Open": p, "High": p, "Low": p, "Close": p, "Volume": r.Volume / 78}, index=idx))
        df = pd.concat(out)
        return df[df.index <= now]


@pytest.fixture
def scanned(sc, db, clock, monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(
        download=FakeYahoo(clock).download,
        Ticker=lambda t: types.SimpleNamespace(
            info={"marketCap": 2e8, "floatShares": 9e6, "shortPercentOfFloat": 0.3},
            news=[{"title": f"{t} signs major contract", "providerPublishTime": clock.t - 3600}], calendar={"Earnings Date": [datetime.date(2026, 12, 28)]} if t[:2] == "AA" else {})))
    monkeypatch.setattr(sc, "load_universe", lambda: (sc.EXCH.update({t: "NYSE" for t in NAMES}), {t: f"Spółka {t}" for t in NAMES})[1])
    monkeypatch.setattr(sc, "fetch_sectors", lambda *a, **k: False)
    fy = FakeYahoo(clock)

    def quotes(ts):                                   # notowania całego rynku: ABB rośnie o 40% na dużym wolumenie
        out = []
        for t in ts:
            if t in sc.TERM_SYMS.values():
                out.append({"symbol": t, "regularMarketPrice": 5000.5, "regularMarketChangePercent": -1.25, "regularMarketTime": clock.t - 30})
            c = float(fy.full(t)["Close"].iloc[-1]) if t in NAMES else 0
            if c:
                out.append({"symbol": t, "longName": f"{t} <b>Inc</b>", "regularMarketPrice": 1.4 if t == "ABB" else c, "regularMarketChangePercent": 40 if t == "ABB" else 0.5,
                            "regularMarketVolume": 9e6 if t == "ABB" else 1e6, "averageDailyVolume3Month": 1e6, "marketCap": 4e7 if t == "ABB" else 3e9, "sharesOutstanding": 1e8, "earningsTimestamp": clock.t + (4 if t[:2] == "AA" else 40) * 86400, "fiftyTwoWeekHigh": 2 * c, "regularMarketTime": clock.t - 30})
        return out
    monkeypatch.setattr(sc, "yahoo_quotes", quotes)

    def feed(url, params=None):                       # newsy: tytuł z HTML-em, polski i angielski serwis, newsy spółki
        q, when = (params or {}).get("q", ""), datetime.datetime.fromtimestamp(clock.t - 600, datetime.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
        t = "Fed zostawia stopy procentowe" if "bankier" in url else (q.split('"')[1].split(" ")[0] + " signs &lt;img src=x onerror=alert(1)&gt; deal - Reuters") if q else "Nvidia &amp;lt;b&amp;gt;chip&amp;lt;/b&amp;gt; news" if "cnbc" in url else ""
        return 200, f"<rss><channel><item><title>{t}</title><link>https://news.example/{len(t)}</link><pubDate>{when}</pubDate></item></channel></rss>".encode()
    monkeypatch.setattr(sc, "rss_get", feed)
    monkeypatch.setattr(sc, "quote_summary", lambda t: {
        "financialData": {"totalRevenue": 4e8, "revenueGrowth": 0.5, "profitMargins": -0.2, "freeCashflow": -3e6, "totalCash": 7e6, "totalDebt": 9e7, "targetLowPrice": 1, "targetMeanPrice": 2, "targetHighPrice": 3},
        "defaultKeyStatistics": {"shortPercentOfFloat": 0.3, "beta": 1.5}, "summaryProfile": {"industry": "<b>Uranium</b>", "longBusinessSummary": "<img src=x onerror=alert(1)> Makes things.", "website": "javascript:alert(1)"},
        "earningsTrend": {"trend": [{"period": p, "endDate": d, "earningsEstimate": {"avg": v, "low": v - 1, "high": v + 1, "numberOfAnalysts": 7}, "revenueEstimate": {"avg": v * 1e8}} for p, d, v in (("0q", "2026-12-31", 4), ("0y", "2026-12-31", 13))]},
        "recommendationTrend": {"trend": [{"period": "0m", "strongBuy": 1, "buy": 2, "hold": 1}]}, "calendarEvents": {"earnings": {"earningsDate": [clock.t + 4 * 86400]}},
        "earnings": {"earningsChart": {"quarterly": [{"date": f"{k}Q2026", "actual": k, "estimate": 2.5, "reportedDate": int(datetime.datetime(2026, 1 + 3 * k, 28, 21, tzinfo=datetime.timezone.utc).timestamp())} for k in (1, 2, 3)]}, "financialsChart": {"quarterly": [{"date": f"{k}Q2026", "revenue": k * 1e8, "earnings": -k * 1e6} for k in (1, 2, 3)]}}})
    monkeypatch.setattr(sc, "sec_get", sec)                # Terminal Pro: SEC, FINRA, wstrzymania, kalendarze i nastrój
    monkeypatch.setattr(sc, "pro_short", lambda d: {"d": "2026-12-15", "v": "2026-12-23", "r": {t: [1e6 * (i % 40), 2.5, .1, .4] for i, t in enumerate(NAMES)}})
    monkeypatch.setattr(sc, "ev_sec", lambda a, b: ([["fuzja", "AAA", "2026-12-22", "oferta <b>odkupu</b>", "https://www.sec.gov/x"], ["emisja", "AAB", "2026-12-21", "nowe akcje", "javascript:alert(1)"], ["zarząd", "AAC", "2026-12-21", "zmiana", "https://www.sec.gov/y"]], True))
    monkeypatch.setattr(sc, "ev_halts", lambda: [["halt", "ABB", "2026-12-23", "10:00: gwałtowny ruch ceny", "https://www.nasdaqtrader.com"]])
    monkeypatch.setattr(sc, "ev_calendars", lambda d: [["split", "AAD", "2026-12-29", "łączy 10 akcji w 1", ""]])
    monkeypatch.setattr(sc, "ev_economy", lambda a, b: [["2026-12-29T13:30", "CPI YY, NSA", "Dec", "", "3.1", "3.0"], ["2026-12-29T14:00", "Fla Orange Output", "Dec", "", "1", "1"]])
    monkeypatch.setattr(sc, "pro_mood", lambda d: sc.fb_put("swing/mood", {"pc": .8, "pce": .6, "fg": 25, "fgh": [20, 22, 25], "fed": {"d": "2027-01-27", "r": [["Fed maintains rate", .8], ["Cut 25bps", .2]]}, "ts": clock.t}, merge=True))
    monkeypatch.setattr(sc, "an_scan", lambda a, b, who, **k: {"1-26-1": [c, "2026-02-20", "2025-12-31", "r.htm", "DFG"] for c, t in who.items() if t == "AAA"} | {"1-25-1": [c, "2025-02-20", "2024-12-31", "o.htm", "AF"] for c, t in who.items() if t == "AAA"})
    monkeypatch.setattr(sc, "pro_newdebt", lambda d: sc.fb_put("swing/nd", {"AAA": json.dumps([["2026-11-02", 9.5, 2036, 0, "https://www.sec.gov/Archives/edgar/data/1000/1/f.htm"], ["2026-11-02", 9.0, 2031, 0, "https://www.sec.gov/Archives/edgar/data/1000/1/f.htm"], ["2026-05-11", 1.0, 2033, 1, "javascript:alert(1)"]])}, merge=True) and {"1000": [["2026-11-02", 9.5, 2036, 0, "1:f"]]})
    monkeypatch.setattr(sc, "debt_news", lambda t: [{"t": "AAA bonds <b>sink</b>", "u": "https://news.example/b", "s": "X", "ts": round(clock.t) - 86400}])
    monkeypatch.setattr(sc, "cap_docs", lambda day, days, who: {"0001-26-000002": "AU"})          # dodruk akcji i koszt pożyczania
    monkeypatch.setattr(sc, "pro_yields", lambda d: sc.fb_put("swing/yld", {"ts": clock.t, "j": json.dumps({"d": [(d - datetime.timedelta(days=7 * i)).isoformat() for i in range(259, -1, -1)], "g": [2 + i / 100 for i in range(260)],
                        "f": [[k, k, [None] * 60 + [v + i / 200 for i in range(200)]] for k, v in (("LQD", 4), ("XBB", 5), ("XB", 7), ("XCCC", 11))]})}))
    monkeypatch.setattr(sc, "google_trends", lambda ts: {t: 1.9 for t in ts[:3]})
    monkeypatch.setattr(sc, "fetch_apewisdom", lambda *a, **k: {
        t: {"mentions": m, "mentions_24h": 10, "upvotes": 5 * m, "rank": 1, "name": "<b>x</b>"} for t, m in (("AAA", 50), ("AAB", 25), ("ACC", 9))})
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setattr(sc, "tg_send", lambda text, silent=False: True)
    db.put("private/tg_chat", "77")
    full_bt = sc.hist_backtest                    # sztuczny zegar nie odmierza limitu czasu, więc mniejsza próba
    monkeypatch.setattr(sc, "hist_backtest", lambda *a, **k: full_bt(*a, **dict(k, max_tickers=6, step=10)))

    def run(*when, minutes=60):
        monkeypatch.setattr(sys, "argv", ["x", "--firebase", "--mode", "auto", "--loop-minutes", str(minutes), "--out", str(tmp_path)])
        clock.set(*when)
        sc.main()

    run(2026, 12, 21, 16, 30)
    run(2026, 12, 22, 16, 30)
    run(2026, 12, 23, 10, 0, minutes=8)
    run(2026, 12, 23, 16, 30)
    run(2026, 12, 24, 8, 0, minutes=20)
    run(2026, 12, 24, 10, 0, minutes=12)
    return db


sc_sys = ("dip", "mom", "bl", "bs")


def sec(url, params=None):
    """Udaje SEC: lista spółek, sprzedaż i zyski, raport AAA (kwoty 100, 200… mln), wzmianki o firmie."""
    who = lambda t: f"{t} <b>INC</b>  ({t})  (CIK {1000 + (NAMES.index(t) if t in NAMES else 900):010d})"
    if "companyfacts" in url:
        S = [("01-01", "03-31"), ("04-01", "06-30"), ("07-01", "09-30")]
        F = lambda f: [{"start": f"{y}-{a}", "end": f"{y}-{b}", "val": f(y, i), "filed": f"{y}-11-01"} for y in (2024, 2025, 2026) for i, (a, b) in enumerate(S)] + [{"start": f"{y}-01-01", "end": f"{y}-12-31", "val": sum(f(y, i) for i in range(4)), "filed": f"{y + 1}-02-01"} for y in (2024, 2025)]
        usd = lambda f: {"units": {"USD": F(f)}}
        return {"facts": {"us-gaap": {"Assets": {"units": {"USD": [{"end": "2026-09-30", "val": 9e9, "filed": "2026-11-01"}]}}, "Revenues": usd(lambda y, i: (y - 2023) * 1e8 + i * 1e7), "GrossProfit": usd(lambda y, i: 5e7 + i * 1e6), "NetIncomeLoss": usd(lambda y, i: -1e7),
                                      "NetCashProvidedByUsedInOperatingActivities": usd(lambda y, i: 3e7), "PaymentsToAcquirePropertyPlantAndEquipment": usd(lambda y, i: 1e7), "EarningsPerShareDiluted": {"units": {"USD/shares": F(lambda y, i: (y - 2023) + i / 10)}},
                                      "InterestExpense": usd(lambda y, i: 1e7), "LongTermDebt": {"units": {"USD": [{"end": f"{y}-{b}", "val": 5e8, "filed": f"{y}-11-01"} for y in (2025, 2026) for a, b in S]}}},
                          "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [{"end": f"{y}-{b}", "val": 1e7 * k, "filed": f"{y}-11-01"} for y, k in ((2024, 1), (2025, 2), (2026, 4)) for a, b in S]}}}}}
    if "submissions" in url:                                # AAA: shelf z programem ATM i 4 emisje, reszta spokojna
        L = [("424B5", "2026-11-20", "", "333-1", "3"), ("8-K", "2026-08-03", "3.02", "", "4"), ("8-K", "2026-04-02", "3.02,9.01", "", "5"), ("424B5", "2026-02-10", "", "333-1", "2"), ("EFFECT", "2026-01-20", "", "333-1", "1"), ("S-3", "2026-01-05", "", "333-1", "0"), ("10-K", "2025-02-01", "", "", "9")]
        L = L if url.endswith("1000.json") else L[-1:]
        return {"filings": {"recent": {k: [f"0001-26-00000{x[4]}" if k == "accessionNumber" else "a.htm" if k == "primaryDocument" else x[i] for x in L] for i, k in enumerate(("form", "filingDate", "items", "fileNumber", "accessionNumber", "primaryDocument"))}}}
    if "frames" in url:
        return {"data": [{"cik": 1000 + i, "val": 1e8 + i} for i in range(300)]} if "Revenues" in url or "NetIncome" in url else None
    if params and params.get("q"):
        return {"hits": {"total": {"value": 2}}, "aggregations": {"entity_filter": {"buckets": [{"key": who(t), "doc_count": 1} for t in ("AAB", "AAC", "AAA")]}}}
    if params["from"]:
        return {}
    return {"hits": {"total": {"value": 300}, "hits": [{"_source": {"display_names": [who(t)], "sics": ["3674"], "biz_locations": ["Austin, TX"]}} for t in NAMES + ["Z" + t for t in NAMES]]}}


def test_od_skanu_do_strony(scanned, tmp_path):
    meta, bt = scanned.get("swing/meta"), scanned.get("swing/backtest")
    assert meta["last_bar"] == "2026-12-23" and meta["scan_mode"] == "quick" and meta["live_ts"]
    assert scanned.get("swing/pm_meta/session") == "pre"
    recs = {r["ticker"]: r for r in scanned.get("swing/latest/results")}
    assert recs["AAA"]["earnings_date"] == "2026-12-28" and "wyniki za 4 d" in recs["AAA"]["flags"]
    assert (recs["AAA"]["float"], recs["AAA"]["short_float"], recs["AAA"]["mcap"]) == (9e6, 30, 2e8) and scanned.get("swing/facts/AAA/f") == 9e6
    assert [r["trends_ratio"] for r in recs.values() if r.get("trends_ratio")] and "23.12" in scanned.get("swing/latest/sources/google_trends")    # szybki skan: z ostatniego pełnego
    assert scanned.get("swing/earnings/AAA/c") == "2026-12-24"              # po 3 dniach data sprawdzona ponownie
    dips = [r for r in recs.values() if r.get("moment") == "dip"]
    assert dips and set(r["ticker"] for r in dips) <= set(scanned.get("swing/strong"))
    assert {"dip", "ok"} <= {g["key"] for g in bt["track"]["groups"] if g["n"]}
    assert [r["ticker"] for r in scanned.get("swing/buzz/rows")] == ["AAA", "AAB", "ACC"] and scanned.get("swing/buzz/stats")
    sg, ch = scanned.get("swing/signals"), scanned.get("swing/chart")
    pd_ = scanned.get("swing/pump/rows")
    assert {e["t"] for e in pd_.values()} >= {"ABB"} and all(e["p"] > 0 and e["ts"] for e in pd_.values()) and "ABB" in ch
    top = scanned.get("swing/top")
    assert top and top["d"] == "2026-12-23" and top["mkt"]["m200"] and len(top["log"]) >= 1 and {e["s"] for e in top["log"].values()} <= set(sc_sys)
    tm = scanned.get("swing/term")
    pro = {k: json.loads(scanned.get(f"swing/{k}/j")) for k in ("scr", "scrp", "ev")}
    assert len(pro["scr"]["c"]["t"]) == len(pro["scrp"]["t"]) >= 290 and pro["scr"]["sd"] == "2026-12-15" and len(scanned.get("swing/bench")) >= 20 and len(json.loads(scanned.get("swing/mk/j"))["k"]) >= 30 and scanned.get("swing/cik/AAA") == 1000
    assert {r[1] for r in pro["ev"]["rows"]} == {"AAA", "AAB", "AAC", "AAD", "ABB"} and json.loads(scanned.get("swing/fin/AAA"))["r"]["rev"][1] == [460, 860] and len(scanned.get("swing/men")) >= 20
    assert len(tm["q"]) == len(tm["sp"]) == 63 and tm["mv"]["up"] and tm["ses"] == "regular" and len(scanned.get("swing/co")) >= 290 and scanned.get("swing/fund/AAA/q")[2]["a"] == 3
    assert {r["l"] for r in scanned.get("swing/tnews/r")} == {"pl", "en"} and scanned.get("swing/cnews/AAA/r")[0]["s"] == "Reuters" and len(ch) >= 290          # wykres dzienny ma każda spółka z kartą
    assert {e["k"] for e in sg.values()} >= {"ok", "buzz"} and any(e.get("day") for e in sg.values())
    s2 = scanned.get("swing/sim2")
    assert {p["id"] for p in s2["a"]["pos"]} <= set(sg) and s2["a"]["pos"] and all(1 <= len(p["u"]) <= 4 for p in s2["a"]["pos"])
    assert sum(len(p["u"]) for p in s2["b"].get("pos", []) if p["st"] == "open") <= 12
    assert set(recs) <= set(ch) and {e["t"] for e in sg.values()} <= set(ch) and len(ch["AAA"]["t"]) > 200
    assert set(recs) <= set(scanned.get("swing/chart5")) and len(scanned.get("swing/chart5/AAA/h1/t")) > 20
    assert set(recs) <= set(scanned.get("swing/chart1")) and set(recs) <= set(scanned.get("swing/chartl")) and len(scanned.get("swing/chartl/AAA/w5/t")) > 40
    rows = bt["track"]["rows"]
    assert any(r.get("mfp", {}).get("days") for r in rows), "brak historii Mojego filtra"
    assert any(r.get("tt", {}).get("fill") for r in rows), "brak wejść Żółwia"
    assert "błąd" not in json.dumps(scanned.get("swing/latest/sources"), ensure_ascii=False)

    node = shutil.which("node")
    if not node or subprocess.run([node, "-e", "require('playwright')"], capture_output=True).returncode:
        pytest.skip("baza sprawdzona; test strony wymaga Node i Playwright")
    shots = os.environ.get("SHOTS", str(tmp_path))
    Path(shots, "db.json").write_text(json.dumps(scanned.data))
    p = subprocess.run([node, str(Path(__file__).with_name("page_check.js")), str(ROOT), os.environ["FIREBASE_DB_URL"], shots],
                       capture_output=True, text=True, timeout=90)
    assert p.returncode == 0, p.stderr
    Path(shots, "out.json").write_text(p.stdout)          # do podglądu, gdy coś się nie zgadza
    Path(shots, "page.json").write_text(p.stdout)          # cały wynik do wglądu, gdy pytest utnie różnicę
    out = json.loads(p.stdout)
    assert out["ahbrk"] == {"grp": "tosmq", "subs": "sg sim sim2 pm bt", "tab": ["pm", True, 5], "rows": ["BRKB", "BRKA", "MORE"], "say": "🚀 Wybicia poza sesją 3 | true", "first": "NOBR", "n": 6, "wide": 0, "det": True, "old": True}, out["ahbrk"]
    assert out["odp"] == {"pts": 3, "ind": True, "brk": True, "last": "Stock futures edge higher before Fed minutes CNBC", "old": 0, "reg": 3, "note": "", "sorted": True, "say": True, "fut": True,
                          "mkt": "Giełda spada: S&P 500 -0.8%, Nasdaq -1.1%. Najsłabiej Technologia -1.5%, najmocniej Energia +1.2%.",
                          "bg": "W tle: rentowność 10-letnich obligacji rośnie (5.14%, +0.05), VIX (strach) +10.0%. Droższy pieniądz zwykle ciąży akcjom, najbardziej technologicznym."}, out["odp"]
    assert out["fresh"] == {"days": ["2026-12-24", "2026-12-31", "2026-12-28", "2026-12-29", "2026-11-27"], "ok": [], "sesja": ["Ceny akcji w sesji", "Skaner: punkty i lista spółek"],
                            "przed": [], "stary": ["Skaner: punkty i lista spółek", "Wykresy dzienne (do sesji)"], "shown": True, "items": 18, "groups": 4, "clean": True, "wide": 0, "closed": True}, out["fresh"]
    assert out["errors"] == []
    assert out["secAsk"] == 0                              # strona nie pyta SEC sama: przeglądarka i tak nie dostałaby odpowiedzi
    t = out["text"]
    assert re.search(r"Teraz w filtrze: [1-9]\d* ", t["mf"]) and "Weszła do filtra" in t["mf"]
    assert "Sygnały teraz i plan transakcji" in t["tt"]
    assert "Średnio od wejścia" in t["hist"] and "▲" in t["hist"] and "▼" in t["hist"]
    assert out["filtered"] and out["detail"]
    assert out["badSort"] == []
    assert out["earn"] == {"cell": "⚠ 4 d", "hidden": True, "first": True}
    assert out["low"] == {"def": 40, "ok": True, "search": True, "all": True, "saved": "0", "back": True, "why": True, "card": True}
    assert out["buzz"] == {"rows": 3, "def": True, "xss": True, "tag": True, "det": True, "live": True, "size": 0, "plan": True, "nopump": True,
                           "kind": [True, True, "flew", True], "kindOff": True, "kindSel": "flew", "kindAll": True}
    assert out["x"] == [True, True]                       # krzyżyk da się kliknąć na górze i po przewinięciu
    # litery E: trzy kwartały z prognozą i starszy z raportu 8-K, dymek po najechaniu, w Terminalu i w oknie spółki
    assert out["em"] == {"n": [3, 3], "cls": ["em dn", "em dn", "em up"], "tip": "Wyniki 28.10.2026|po sesji · kwartał do 30.09.2026|Zysk na akcję 3.00 $|Prognoza 2.50 $|Wobec prognozy lepiej o 20%|Sprzedaż 320.0 mln $|Sprzedaż rok do roku +45%|Zysk netto −10.0 mln $", "off": True, "key": True, "old": ["2025-11-05", True, None], "race": True}
    assert out["start"] == ["tm pulpit null", "tm pulpit null", "bz pulpit null", "tm pulpit null", "sg,tm,j"]
    assert out["nav"] == {"tm": True, "o": 8, "s": 5, "m": 3, "hash": "#j", "my": ["tm", "listy", "my"], "q": "tmQ"}
    rap = out["rap"]                                        # oceny raportów: najpierw prawdziwy wynik pełnego skanu, potem okna
    assert rap.pop("db")[:3] == ["2026-10-28", "2026-09-30", 72] and rap.pop("say") == ["✓ Zysk na akcję wyższy od prognozy (3.00 $, zakładano 2.50 $).", "✓ Sprzedaż w rok wzrosła 2.5 raza i rośnie coraz szybciej.",
        "✓ Z każdych 100 $ sprzedaży zostaje 20 $ zysku z działalności, więcej niż rok temu.", "✗ Przez ostatni rok wydała więcej gotówki, niż zarobiła, razem z inwestycjami.", "✗ Akcji przybyło o 6% w rok, więc zysk dzieli się na więcej kawałków."]
    assert rap == {"head": "5 Bardzo dobry raport 74 na 100 punktów, skala ocen 1–6", "rows": 7, "prev": 3, "loss": "✗ Strata większa od prognozy (-0.30 $ na akcję, zakładano -0.20 $). ✗ Sprzedaż w", "list": "AAA5,AAB1", "bad": 1, "go": "rap", "opis": True, "col": 74, "none": "–"}
    assert out["kasa"] == {"kom": True, "ah": 2, "obca": 0, "zz": {"p": 8.5, "src": "zamknięcie"}, "stop": ["ZZQ"],
                           "stare": [False, True, False, False, False, False, False], "plan": [True, False, True, True],
                           "ses": ["night", "pre", "regular", "after", "closed", "closed", "night", "closed", "regular"]}
    # gotówka na górze Finansów: pewna liczba albo uczciwe „nie wiem", nigdy kasa pustej spółki
    assert out["gotowka"] == [["zuzywa", 100, 10, None], ["zuzywa", 500, 50, None], ["plus", 100, None, None], ["plus", 100, None, 80], ["sp", 65, None, None], ["bank", 100, None, None], ["stare", 100, None, None],
                              ["zuzywa", 100, 10, None], "licze", "brak", "mniej niż miesiąc", "ok. 4 miesiące", "ok. 2 lata", "ponad 5 lat"]
    a, b, c = out["gwiazdka"]                                # gwiazdka tylko tam, gdzie jest co wyliczyć
    assert "Starczy na\xa0*" in a and "* Jak to liczę: 100.0 mln $ : 10.0 mln $ miesięcznie = ok. 10 miesięcy." in a and "Skąd to wiem" in b and "*" not in c
    r = out["rynek"]                                          # Pulpit: klik w rynek pokazuje jego wykres, przycisk wraca do spółki
    assert r["a"] == ["spx", True, True, "on"] and r["b"] == ["", False] and r["c"] == [None, 6.2, None] and r["d"] == []
    z = out["zakres"]                                         # wykres rynku od doby do 5 lat, każdy z sensowną osią czasu
    assert list(sorted(z)) == ["126", "21", "250", "5", "63", "d", "w"] and all(v[0] == 1 for v in z.values())
    assert all(re.fullmatch(r"\d\d:\d\d", x) for x in z["d"][1]) and z["d"][3] and not z["w"][3] and "Od poprzedniego zamknięcia-0.50%" in z["d"][2]
    assert all(re.fullmatch(r"\d\d\.\d\d", x) for k in ("w", "21", "63") for x in z[k][1]) and len(set(z["21"][1])) == 4 and all(re.fullmatch(r"20\d\d", x) for x in z["5"][1][1:])
    a, b, c, d = out["przed"]                                # listy: cena, zmiana i liczba akcji przed otwarciem
    assert a[0] == "Przed otwarciem" and "6.70" in a[1] and "+9.9%" in a[1] and "1.2 mln akcji" in a[1]
    assert "akcji" not in b[1] and c[0] == "Po sesji" and "akcji" not in c[1] and d is None
    assert out["fut"]["time"] and out["fut"]["once"] == 2 and out["fut"]["rows"][0].startswith("S&P 500, futures 7,490") and out["fut"]["rows"][1].startswith("Nasdaq, futures 28,24")
    assert out["odsw"] == [0, 1, True, False, True, True, "25.9"]          # nic nie zatrzymuje odświeżania na stałe
    assert out["halt"] == [True, True, "NEW"]              # świeższe wstrzymania zastępują starsze, a starsze nie nadpisują nowych
    assert out["szer"] == []                               # nic nie wystaje poza okna przy 1100–1600 px
    assert out["mig"] == {"start": ["", ""], "ruch": ["up", "dn", "", "dn"], "tlo": "pfu", "trwa": "up", "sort": 0, "grosz": "", "tab": "", "scan": "dn"}          # rosnący VIX jest czerwony jak wszędzie
    assert out["mk"] == {"path": True, "kv": "W wybranym okresie +93.8% Szczyt z roku 4,040 Dołek z roku 2,000 Wobec średniej z 200 dni +24.7%", "news": "Gold hits record|Ropa tanieje",          # surowce i waluty
                         "has": [True, False], "top": "Złoto", "en": False, "h": "ROPA WTI $ za baryłkę", "oil": ["ROPA WTI $ za baryłkę", False], "conv": "500.00 PLN", "conv2": "52.50 PLN", "bad": "Wpisz kwotę, np. 100.", "usd": "10.00 USD",
                         "nf": "Złoty słabszy wobec euro", "fx": "Co to znaczy dla akcji z USA: akcja, która w dolarach stała w miejscu, licząc w funtach dała -19.4%, a w złotych dała -19.5%. Okres: rok.", "none": True, "esc": True, "brak": [True, "50.00"]}
    assert out["nowe"] == {"month": True, "week": True, "co": True, "hint": True, "pick": True, "zk": ["T3", "T3,U1", "T3", "T4"], "xss": True, "zcol": [3, 0],
        "pr": ["lepiej, ale tylko w tym roku", "gorzej, ale tylko w tym roku", "nie widać różnicy"] + ["za mało danych"] * 8, "p5": [6, "obiecujące, ale słabnie"], "gr": [91, 12, True, "", 1, 0, True], "odp": [True, True, True], "zero": ["0.0%", "0%", "-2.0%"]}
    assert out["ryz"] == {"db": ["2026-02-20", "2025-12-31", "https://www.sec.gov/Archives/edgar/data/1000/1261/r.htm", "DFG", "AF"], "sev": ["poważne Pismo z giełdy nowe w tym roku", "uwaga Zależy od kilku klientów", "informacja Zależy od kilku dostawców nowe w tym roku"],
        "link": "https:", "year": 3, "diff": [True, True], "none": True, "opis": True, "col": [1, None]}
    assert out["kap"] == {"km": ["2,1,4,4,1", 0.08, 2, 0], "warn": "⚠ Uwaga: częste emisje akcj", "big": "🔴 wysokie", "em": "Akcje,Prywatna,Prywatna,ATM", "atm": True, "sh": "30.09.2026 akcji 40.0 mln", "bars": 9, "move": True,
                          "nd": ["9.5%", "9%", "1%"], "say": True, "dots": [3, 1], "ndr": True, "nh": ["AAA bonds <b>sink</b>", False], "cost": "8.0%", "lines": 2, "debt": "30.09.2026 dług 500.0 mln $ odsetki 10.0 mln $", "calm": [False, "🟡 średnie"], "mk": ["kredyt", 5, True], "rng": True, "card": [True, True, True], "go": ["tm", "AAA", "dodruk"], "pd": [2, True, ""]}
    tm = out["tm"]
    assert tm.pop("bad") == [] and tm.pop("er") == " 2024 2025 2026|1 kw. do 03 1.00 2.00 3.00|2 kw. do 06 1.10 2.10 3.10|3 kw. do 09 1.20 2.20 3.20|4 kw. do 12 1.30 2.30 4.00*|Rok 4.60 8.60 13.00*"
    assert tm == {"errs": 18, "spx": True, "heat": True, "news": [2, 1, 1, 1], "topic": 1, "nvda": "NVDA", "filter": [True, True, True, 2], "sort": True, "col": ["dc", True], "fdel": True, "file": "filtr-spolek.csv", "csv": [True, True],
                  "up": "AAA", "dn": "Spadają", "list": ["AAA,AAB,AAC", True, "o0", 0], "mine": "AAA,AAB", "ev": [4, 2, 1, True, 2], "cal": True, "eco": "Inflacja CPI, rok|3.1", "none": True, "hits": "AAA", "cmd": ["mapa", None], "cmd2": ["AAB", "finanse", True],
                  "facts": [True, True], "dates": "Cena 24.12, 15:09 sprawdzone: na żywo | Punkty ze skanera (Score) sesja 23.12.2026 sprawdzone: 24.12, 15:00 | Ocena raportu wyniki ogłoszone 28.10.2026, kwartał do 30.09.2026 sprawdzone: 24.12, 13:15 | Ryzyka z raportu rocznego raport z 20.02.2026, rok do 31.12.2025 sprawdzone: 23.12, 21:31 | Sprawozdania i prognozy kwartał do 30.09.2026 sprawdzone: 24.12.2026 | Gotówka, dodruk, dług raport do 30.09.2026 sprawdzone: 21.12.2026 | Lista raportów do SEC ostatni dokument z 20.12.2026 sprawdzone: 21.12.2026 | Wycena, analitycy, właściciele stan na 21.12.2026 sprawdzone: 21.12.2026 | Newsy najnowszy z 24.12, 12:50 sprawdzone: 3 godz. temu",
                  "asof": "Raport finansowy: kwartał do 30.09.2026 Następne wyniki: 25.12.2026 Cena: 24.12, 15:09 Wycena i analitycy: 21.12.2026",
                  "filed": ["Raport finansowy: kwartał do 30.09.2026, złożony 05.11.2026", "Raport finansowy: kwartał do 30.09.2026, złożony 05.11.2026 | Uwaga: nowszy raport złożony 04.02.2027, jego liczb jeszcze nie mam"], "web": False, "own": True, "chart": True, "keep": True, "news1": "https:", "fa": "Zysk brutto 53.0 50.0 51.0 52.0", "fcf": "Wolna gotówka 20.0 20.0 20.0 20.0", "fy": "Gotówka z działalności 120.0 120.0", "beta": True,
                  "cmp": "AAA,SPY,XLK", "cmp2": [4, 4, 3], "hp": True, "draw": [1, 1, 0], "rsi": True, "net": True, "cf": [4, True], "back": True, "from": True, "xss": True}
    assert out["plan"] == {"calc": [2, 240, 110, 20], "frac": 0.2, "cash": 8, "def": [1000, 1000], "risk": True, "base": [1000, 1000, 800, 640, 800, 1000, 1000],
                           "lim": [3, 2, 0, 1], "box": "4.0 / 4,6.0 / 6,10.0 / 10,10.0 / 12", "loss": True, "tt": True, "merge": 7, "amt": True, "journal": "120,110", "jr": [11.5, 9, 3, 0, 1, 10, "0.1634", "13.06", "0.50"], "fx": [0.478, 0.167, True, True, None, 29, True, True], "line": True, "none": True}
    assert out["chart"] == {"daily": True, "ranges": [True] * 10, "labels": "1 min,5 min,1 godz.,1 dzień,1 tydz.,1 mies.,3 mies.,6 mies.,1 rok,5 lat", "pc": True, "hours": True, "line": True, "candles": True, "vol": True, "stop": True, "read": True, "back": True, "none": True, "saved": "5y"}
    assert out["t2"] == {"big": "1,100 $", "cards": ["▲ LONG20 dni", "▼ SHORT55 dni", "▲ LONG20 dni"], "sum": ["+100 $", "0 $"], "four": 3,
                         "txt": ["Zakupy: 01.12 po 100.00 · 02.12 po 101.00 (zamknięta na stopie)Stop: 97.00 · koniec trendu poniżej 99.00Bliżej jest koniec trendu. Już nie dokładam",
                                 "Shorty: 01.12 po 100.00Stop: 104.00 · koniec trendu powyżej 106.00Bliżej jest stop. Następna porcja przy 95.00",
                                 "Zakupy: 01.12 po 100.00Stop: 96.00 · koniec trendu poniżej 90.00Bliżej jest stop. Porcja przy 101.00 przepadła, bo limit był pełny"],
                         "near": ["EEE|▲ LONG|110.00|109.00|0.50 N|55 dni|106.00|tak"], "all": 2, "xss": True, "s2": "-20.0%", "fut": "Złoto", "rules": True, "leg": 3}
    assert out["leg"] == {"sg": True, "sim": True, "scan": True, "keep": True}
    assert out["cols"] == {"n": True, "hid": "none", "td": "none", "w": 40, "after": ["none", 40], "save": '{"off":["secday"],"w":{"pillars":40},"ord":[]}'}
    assert out["pump"] == {"has": True, "xss": True, "det": True, "why": True, "whys": [True] * 7, "chart": True, "kind": True, "off": True, "live": "+100.0%", "tab": True, "stat": 3}
    assert out["tap"] == ["rs", "rs"]                       # dotknięcie nazwy sortuje, dotknięcie krawędzi nie
    mv = out["colMove"]
    assert mv.pop("near")[1] == "score" and mv == {"tag": "Cena", "again": True, "sort": True, "w": 40, "hid": "none", "cells": True, "price": True, "ord": True, "panel": True, "tags": 0}
    assert out["drag"] == [-40, True] and out["colsBack"] == ['{"off":[],"w":{},"ord":[]}', True, ""]
    assert out["sim2"].pop("off") == [["wait", [100], None, 1000], ["open", [125], 8, 1000], ["cut", [125], -320, 1000]]          # wiadomość po sesji: kupno na otwarciu
    assert out["sim"].pop("off") == [["wait", None, 90, 0], ["open", 0.048, 90, 1], ["cut", -0.143, 90, 1], ["open", 0.048, 95, 1], ["low", 0.2, None, 1], ["cut", -0.095, 95, 1]]          # ostatni: stop 2N od otwarcia (105 − 10)
    assert out["sim2"] == {"now": [["open", 1, 104, .04], ["open", 3, 111, .009], ["cut", 1, 95, -.05], ["cut", 1, 92, -.08], ["cut", 4, 99, -.025], ["stop", 2, 97, -.076]],
                           "rows": "A,B,C", "big": "+10 $", "cmp": ["−60 $ | +10 $", "-3.0% | +0.3%", "2,000 $ | 3,020 $", "1 / 1 | 1 / 1", "2 / 1 | 2 / 1"], "win": 2,
                           "verdict": "Na razie więcej dolarów zarabia Symulator 2, o 70 $. Ma też lepszy wynik na każde włożone 100 $.",
                           "rest": "czekają na sesję: 1 · razem spółek: 3 · porcji: 4", "acc": ["1,002 $", "+2 $", "1 z 12", "50 $"], "xss": True, "def": [1000, "k", "W&amp;T &lt;b&gt;", "W&amp;T"],
                           "c100": ["+1.00 $", "302 $", "100.20 $", 3, 0], "l1": [3, 0, "−6.00 $", '{"c":100,"v":"l"}'], "own": 250, "bad": 250, "back": [True, 1000, "k"], "open": True, "real": True}
    assert out["sig"] == {"rows": True, "one": True, "det": True, "chart": True, "live": "+10.0%", "stop": "spadła do stopu", "filter": True}
    assert out["les"] == {"card": True, "box": True, "empty": True, "n": "80", "win": "50%", "verdict": {"duży": "na razie pomaga", "mały": "za mało danych (3 z 30)"}, "names": True}
    assert out["top"].pop("first") == [105, 97, "0.048", "105.00 $,97.00 $"]
    assert out["top"] == {"rules": True, "two": 2, "cards": ["100.00 $", "110.00 $"], "warn": True, "xss": True, "live": "+10.0%", "done": "Zakończone: 2Średnio: +4.0%S&P 500 w tym czasie: +2.0%Na plusie: 50%Średnio ze stopem 2N: -5.0%",
                          "det": True, "known": True, "sw": "ZZY|ZZY", "sleep": True, "bear": True, "short": "-0.10"}
    assert out["ah"] == {"badge": "AH 110.00 (+10.0%)", "one": 1, "same": 1, "line": True, "old": True, "gone": True, "srcs": 10, "sg": True, "det": True, "none": True, "watch": True, "back": True}
    assert out["view"] == []
    assert out["fit"] == {"over": [], "label": True, "head": True, "hidden": True, "sort": True, "back": True}
    assert out["pick"] == {"moments": True, "flags": True, "kinds": True, "both": True, "off": True, "card": True, "cardOff": True, "none": True, "seen": True}
    assert out["moment"] == {"only": True, "good": True, "live": ["dip", "", "late"], "text": True, "study": True, "best": ["best", "ok", "ok", "", "", "earn"], "list": 6,
                             "zone": ["ok", "", "far", "earn", "wait", "ok", ""], "verdict": ["za mało danych (3 z 30)", "za mało danych (5 z 30)", "na razie się sprawdza", "bez różnicy", "na razie się nie sprawdza"]}
    assert out["live"] == {"price": True, "scroll": 120, "form": "NVDA,12.5,S", "typing": True, "after": True, "detail": "true,3,150"}
    assert out["lq"] == {"load": True, "same": True, "sig": 0.1, "none": [True, False], "close": [0.1, False], "full": [True, None]}
    assert out["sim"].pop("cut") == [True] * 4 and out["sim"].pop("cutOff")          # po wyjściu: cena sprzedaży i osobno cena teraz
    assert out["sim"] == {"now": {"eve": ["open", 0.04, 95, 2], "live": ["open", 0.1, 95, 3], "cut": ["cut", -0.05, 95, 3], "gap": ["cut", -0.08, 95, 3], "sold": ["low", 0.3, None, 9],
                                  "fresh": ["wait", None, 90, 0], "first": ["open", 0.01, 90, 0]}, "rows": "A,B,B2", "cards": ["−60 $", "▼ -3.0%", "+40 $", "−100 $", "-10.0%", "+1.0%"],
                          "col": ["simc up", "simc dn", "simc "], "pc": "▼ -10.0%", "flat": "pc mut0.0%", "rest": ["bez zmian: 1 · czekają na sesję: 1 · razem spółek: 3", 0, 33], "sort": "A,B,B2",
                          "kinds": 2, "sold": "B", "real": True, "open": True}
    assert out["mfh"] == {"fresh": [10, None, 0, False], "live": [11, 0.1, 1, True], "same": [10, 0.05, 3, False], "row": ["nowa", "-10.0%", True]}
    assert out["sec"] == {"close": [0.01, 0.03, True], "live": [-0.008, 0.004, True], "old": 0.03, "box": ["Energia▲ +1.0%", "Technologia▼ -0.8%"], "chip": [True, True, ""],
                          "only": True, "sort": True, "pick": "XLK", "unpick": "", "card": True}
    assert out["tth"] == {"live": ["open", 0.1, 1, 20, "otwarta"], "eve": ["open", 0.04, 0.4, 8, "otwarta"], "hit": ["open", -0.11, -1.1, -22, "spadła do stopu"],
                          "old": ["open", -0.038, -0.29, None, "otwarta"], "closed": ["exit", 0.2, 2, 40, "zamknięta z zyskiem"], "wait": ["pending", None, None, None, "czeka na wejście"],
                          "today": ["open", -0.02, None, None, "wejście dziś"], "same": "pending", "col": True, "det": True, "full": [True, True, True],
                          "arr": ["neg▼ 40.83", "pos▲ 41.00", "41.00", "41.00"]}
    assert out["ttp"] == {"eve": [101, 104, True, 101], "eveLive": [101, 104, True, 101], "next": [106, 107, True, 106], "near": [106, 106.01, False, None]}
    assert out["brk"].startswith("Od wybicia") and out["brk"].endswith("|true")
    assert {"mfnow", "mfhist", "trk", "trkgrp", "btlast", "jopen", "jclosed", "tt", "tthist"} <= {k for k, n in out["sorted"].items() if n > 1}
    assert out["keep"] == {"mf": True, "trk": True, "vis": 60, "all": out["keep"]["all"]} and out["keep"]["all"] > 60
    assert {"price", "today", "ret_1d", "atr"} <= set(out["cards"]["scan"]) and {"pm_price", "gap"} <= set(out["cards"]["pm"])
    for k, v in t.items():
        assert not re.search(r"\bNaN\b|undefined|\[object", v), k
    assert max(out["overflow"].values()) <= 0, out["overflow"]
