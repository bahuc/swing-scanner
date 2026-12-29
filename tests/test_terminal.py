"""Zakładka Terminal: newsy z RSS, kafelki, największe ruchy, karta spółki i wyniki finansowe."""
import datetime as dt
import email.utils
import time

import pytest


def rss(items, atom=False):
    one = lambda t, u, ts, s="": f"<item><title>{t}</title><link>{u}</link><pubDate>{email.utils.formatdate(ts)}</pubDate>{s}</item>"
    return ("<?xml version='1.0'?><rss><channel><title>Kanał</title>" + "".join(one(*i) for i in items) + "</channel></rss>").encode()


def quote(t, p=100.0, c=1.0, v=1e6, av=1e6, m=5e9, ts=None, **k):
    return {"symbol": t, "longName": f"{t} Technology, Inc.", "regularMarketPrice": p, "regularMarketChangePercent": c, "regularMarketVolume": v,
            "averageDailyVolume3Month": av, "marketCap": m, "regularMarketTime": ts or time.time() - 60, **k}


def test_rss_odporne_na_obce_pliki(sc):
    now = time.time()
    raw = rss([("Fed &amp;amp; rates &lt;b&gt;now&lt;/b&gt;", "https://a.pl/1", now - 60), ("Zły link", "javascript:alert(1)", now), ("Bez szyfrowania", "http://a.pl/2", now)])
    assert [(x[0], x[1]) for x in sc.rss_items(raw)] == [("Fed & rates now", "https://a.pl/1")]
    assert sc.rss_items(b"<html>403") == [] and sc.rss_items(b'<!DOCTYPE x [<!ENTITY a "aa">]>' + raw) == []
    atom = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title><link href="https://a.pl/3"/><updated>2026-12-25T10:00:00Z</updated></entry></feed>'
    assert sc.rss_items(atom)[0][1:3] == ("https://a.pl/3", dt.datetime(2026, 12, 25, 10, tzinfo=dt.timezone.utc).timestamp())
    inv = b"<rss><channel><item><title>I</title><link>https://a.pl/4</link><pubDate>2026-12-25 10:00:00</pubDate></item></channel></rss>"
    assert sc.rss_items(inv)[0][2] == sc.rss_items(atom)[0][2]                         # Investing.com: data bez strefy to UTC


def test_newsy_z_wielu_serwisow(sc, monkeypatch):
    now = time.time()

    def get(url, params=None):
        if "cnbc" in url:
            return 200, rss([("Nvidia falls as Trump backs chip export curbs", "https://c.com/1", now - 100), ("Stary news", "https://c.com/2", now - 9 * 86400)])
        if "bankier" in url:
            return 200, rss([("Fed zostawia stopy procentowe bez zmian", "https://b.pl/1", now - 50)])
        if "news.google" in url:
            return 200, rss([("Fed zostawia stopy procentowe bez zmian - Bankier.pl", "https://g.com/1", now - 40, "<source url='https://b.pl'>Bankier.pl</source>"), ("Ropa drożeje - Puls Biznesu", "https://g.com/2", now - 30), ("Wall Street w reklamie - KarloBag.eu", "https://g.com/3", now - 20)])
        if "bloomberg" in url:
            raise ConnectionError("brak sieci")
        return 403, b"zablokowane"
    monkeypatch.setattr(sc, "rss_get", get)
    r = sc.term_news(now)
    assert [x["t"] for x in r] == ["Ropa drożeje", "Fed zostawia stopy procentowe bez zmian", "Nvidia falls as Trump backs chip export curbs"]          # najnowsze najpierw, bez powtórek i staroci
    assert [x["s"] for x in r] == ["Puls Biznesu", "Bankier", "CNBC"] and [x["l"] for x in r] == ["pl", "pl", "en"]
    assert r[0]["k"] == ["surowce"] and r[1]["k"] == ["fed"] and set(r[2]["k"]) == {"ai", "polityka"} and r[2]["c"] == ["NVDA"]
    assert sc.SOURCE_STATUS["newsy_rss"].startswith("ok (3 z ")
    monkeypatch.setattr(sc, "rss_get", lambda *a: 1 / 0)
    assert sc.term_news(now) == [] and sc.SOURCE_STATUS["newsy_rss"] == "brak"


def test_najwieksze_ruchy(sc):
    now = time.time()
    q = {t: quote(t, **k) for t, k in {"AAA": dict(c=9), "BBB": dict(c=-7), "TINY": dict(c=80, m=5e7), "THIN": dict(c=50, v=1e3), "HALT": dict(c=60, ts=now - 9 * 86400), "SPLIT": dict(c=900), "FND": dict(c=30),
                                       "GOOG": dict(m=3e12), "GOOGL": dict(m=3e12, c=2)}.items()}
    q["GOOG"]["longName"] = q["GOOGL"]["longName"] = "Alphabet Inc."
    q.update({f"X{chr(65 + i)}": quote(f"X{chr(65 + i)}", c=0.1) for i in range(20)})
    sc.FUNDS.add("FND")
    m = sc.term_movers(q)
    assert m["up"][0]["t"] == "AAA" and m["dn"][0]["t"] == "BBB" and len(m["dn"]) == 1 and m["up"][0]["c"] == 0.09
    assert not {"TINY", "THIN", "HALT", "SPLIT", "FND"} & {r["t"] for k in ("up", "dn", "act") for r in m[k]}
    assert [r["t"] for r in m["big"]].count("GOOG") + [r["t"] for r in m["big"]].count("GOOGL") == 1                      # jedna firma, jeden kafelek
    assert sc.term_movers({}) is None
    co = sc.co_rows(q)
    assert "AAA" in co and "FND" not in co and co["AAA"]["n"] == "AAA Technology, Inc." and "BRK-B" in sc.co_rows({"BRK-B": quote("BRK-B")}) and not sc.co_rows({"LOW": quote("LOW", p=1, av=1e5)})


SUMMARY = {"financialData": {"totalRevenue": 100, "revenueGrowth": 0.5, "profitMargins": -0.1, "freeCashflow": -5, "totalCash": 7, "totalDebt": float("nan"), "targetLowPrice": 1, "targetMeanPrice": 2, "targetHighPrice": 3, "numberOfAnalystOpinions": 4},
           "defaultKeyStatistics": {"beta": 1.23456, "shortPercentOfFloat": 0.25}, "summaryProfile": {"industry": "Uranium", "longBusinessSummary": "Słowo " * 200, "website": "https://x.com"},
           "recommendationTrend": {"trend": [{"period": "-1m", "buy": 9}, {"period": "0m", "strongBuy": 1, "buy": 2}]},
           "calendarEvents": {"earnings": {"earningsDate": [1803589200], "isEarningsDateEstimate": True, "earningsAverage": -0.05}},
           "earnings": {"financialCurrency": "USD", "earningsChart": {"quarterly": [{"date": "1Q2026", "actual": 1, "estimate": 0.9}, {"date": "4Q2025", "actual": -0.1, "estimate": -0.07}]},
                        "financialsChart": {"quarterly": [{"date": "4Q2025", "revenue": 10, "earnings": -1}, {"date": "1Q2026", "revenue": 20, "earnings": 2}]}}}


def test_wyniki_finansowe_raz_na_tydzien(sc, db, monkeypatch):
    f = sc.fund_row(SUMMARY, "2026-12-25")
    assert [x["q"] for x in f["q"]] == ["4Q2025", "1Q2026"] and f["q"][1] == {"q": "1Q2026", "r": 20, "e": 2, "a": 1, "x": 0.9, "d": None}
    assert f["rec"] == [1, 2, 0, 0, 0] and f["tg"] == [1, 2, 3] and f["debt"] is None and f["ne"]["est"] == 1 and len(f["about"]) <= 701 and f["beta"] == 1.23
    assert sc.fund_row({}, "2026-12-25")["q"] is None                                    # brak danych nie psuje karty
    asked = []
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    monkeypatch.setattr(sc, "quote_summary", lambda t: asked.append(t) or (SUMMARY if t != "ZLA" else 1 / 0))
    assert sc.fund_update(["AAA", "BBB", "ZLA"], 30) == 2 and db.get("swing/fund/AAA/ind") == "Uranium"
    asked.clear()
    assert sc.fund_update(["AAA", "BBB", "ZLA"], 30) == 0 and asked == ["ZLA"]             # świeże pomijamy, nieudane próbujemy znowu
    assert sc.fund_update(["XA", "XB", "XC"], 30, 2) == 2 and db.get("swing/fund/XC") is None        # limit na przebieg
    limited = type("YFRateLimitError", (Exception,), {})
    asked.clear()
    good = sc.quote_summary

    def refuse(t):
        asked.append(t)
        raise limited()
    monkeypatch.setattr(sc, "quote_summary", refuse)
    assert sc.fund_update([f"Y{chr(65 + i)}" for i in range(26)] * 3, 30, 78) == 0 and len(asked) <= 2 and sc.SOURCE_STATUS["wyniki_finansowe"] == "zablokowane"          # odmowa Yahoo kończy pracę od razu
    monkeypatch.setattr(sc, "quote_summary", good)
    day = sc.now_eastern().date()
    db.put("swing/fund_idx/AAA", [(day - dt.timedelta(days=8)).isoformat(), ""])
    db.put("swing/fund_idx/BBB", [(day - dt.timedelta(days=2)).isoformat(), (day - dt.timedelta(days=1)).isoformat()])
    asked.clear()
    assert sc.fund_update(["AAA", "BBB"], 30) == 2 and sorted(asked) == ["AAA", "BBB"]     # po tygodniu i po dniu wyników


@pytest.mark.parametrize("name,out", [("Micron Technology, Inc. Common Stock", "Micron Technology"), ("Energy Fuels Inc Ordinary Shares (Canada)", "Energy Fuels"), ("Visa Inc.", "Visa"),
                                      ("NVIDIA Corporation", "NVIDIA"), ("Eli Lilly and Company", "Eli Lilly"), ("Alphabet Inc. Class A", "Alphabet"), ("", "")])
def test_nazwa_do_newsow(sc, name, out):
    assert sc.co_name(name) == out


def test_newsy_spolki_i_hamulec(sc, db, monkeypatch):
    now, asked = time.time(), []

    def get(url, params=None):
        asked.append(params["q"])
        if "Slow" in params["q"]:
            return 429, b""
        return 200, rss([("Micron beats estimates - CNBC", "https://g.com/1", now - 60, "<source url='https://c.com'>CNBC</source>"), ("Zupełnie inna firma - CNBC", "https://g.com/2", now - 50), ("Micron dawno temu - X", "https://g.com/3", now - 20 * 86400)])
    monkeypatch.setattr(sc, "rss_get", get)
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    rows, slow = sc.company_news("MU", "Micron Technology, Inc.", True)
    assert [(r["t"], r["s"]) for r in rows] == [("Micron beats estimates", "CNBC")] and not slow and len(asked) == 2 and "akcje" in asked[1]          # tylko o tej spółce
    assert sc.cnews_update([("MU", "Micron Technology, Inc.", False)], 10) == 1 and db.get("swing/cnews/MU/r")[0]["u"] == "https://g.com/1"
    asked.clear()
    assert sc.cnews_update([("MU", "Micron Technology, Inc.", False)], 10) == 0 and not asked                                                    # świeże: bez zapytania
    assert sc.cnews_update([(f"S{chr(65 + i)}", "Slow Inc", False) for i in range(20)], 20) == 0 and len(asked) == 6                              # po odmowie Google kończymy
    assert sc.SOURCE_STATUS["newsy_spolek"] == "zablokowane"


def test_terminal_caly_przebieg(sc, db, monkeypatch):
    monkeypatch.setattr(sc, "pro_update", lambda mode: None)
    now = time.time()
    market = {**{f"A{chr(65 + i)}": quote(f"A{chr(65 + i)}", c=i - 5) for i in range(12)}, "TINY": quote("TINY", m=5e7, av=1e3)}
    monkeypatch.setattr(sc, "market_quotes", lambda max_age=0: market)
    monkeypatch.setattr(sc, "yahoo_quotes", lambda s: [quote(x, p=50.0, c=0 if x == "^TNX" else 0.5) for x in s if x != "^VIX"])
    monkeypatch.setattr(sc, "term_sparks", lambda: {"spx": list(range(30)), "tnx": [1] * 28 + [40, 50]})
    monkeypatch.setattr(sc, "rss_get", lambda u, p=None: (200, rss([("Rynek rośnie", "https://a.pl/1", now - 60)])))
    monkeypatch.setattr(sc, "quote_summary", lambda t: SUMMARY)
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    sc.term_safe("ext")
    d = db.get("swing/term")
    assert d["q"]["spx"]["p"] == 50 and "vix" not in d["q"] and d["mv"]["up"][0]["t"] == "AL" and d["sp"]["spx"][-1] == 29 and d["ses"]
    assert d["q"]["tnx"]["c"] == 0.25 and d["q"]["spx"]["c"] == 0.005                         # wyzerowana zmiana policzona z zamknięć
    assert db.get("swing/tnews/r")[0]["t"] == "Rynek rośnie" and db.get("swing/term_idx/AA") == "AA Technology, Inc." and db.get("swing/co/TINY") is None and db.get("swing/fund/AA/rev") == 100
    n = len(db.puts)
    sc.term_safe("live")                                                                 # minutę później tylko kafelki, bez newsów i kart
    assert len(db.puts) == n + 1
    monkeypatch.setattr(sc, "yahoo_quotes", lambda s: 1 / 0)
    sc.term_safe("closed")
    assert db.get("swing/term/q/spx/p") == 50                                            # awaria Yahoo: zostają ostatnie liczby
    monkeypatch.setattr(sc, "term_update", lambda m: 1 / 0)
    sc.term_safe("full")                                                                 # awaria dodatku nie zatrzymuje skanu


def test_wykresy_calego_rynku_w_paczkach(sc, db):
    import pandas as pd
    i = pd.bdate_range("2026-09-01", periods=40)
    df = pd.DataFrame({"Open": 10.0, "High": 11.0, "Low": 9.0, "Close": 10.0, "Volume": 1e6}, index=i)
    names = [a + b + c for a in "ABCD" for b in "ABCDEFGHIJ" for c in "ABCDEFGHIJ"]
    sc.EXCH.update({t: "NYSE" for t in names})
    px = {t: df for t in names} | {"THN": df.assign(Volume=10.0)}
    sc.EXCH["THN"] = "NYSE"
    assert sorted(sc.liquid_tickers(px)) == names
    assert sc.charts_daily_save(px, names, full=True) == 400 and len(db.get("swing/chart")) == 400


def test_odnowienie_sesji_yahoo(sc, monkeypatch):
    import sys
    import threading
    import types
    st = types.SimpleNamespace(good=False, asked=0, stored=[], cleared=0, heal=1)

    class Fake:
        _cookie_lock, _cookie, _crumb, _cookie_strategy = threading.Lock(), "stare", "zly", "csrf"
        _session = types.SimpleNamespace(cookies=types.SimpleNamespace(clear=lambda: setattr(st, "cleared", st.cleared + 1)))

        def get(self, url, params=None):
            st.asked += 1
            ok = self._crumb is None and st.cleared >= st.heal
            return types.SimpleNamespace(status_code=200 if ok else 401, json=lambda: {"quoteResponse": {"result": [{"symbol": "AAPL"}]}} if ok else {"finance": {}})
    y, data, yf = Fake(), types.ModuleType("yfinance.data"), types.ModuleType("yfinance")
    data.YfData = lambda: y
    yf.cache = types.SimpleNamespace(get_cookie_cache=lambda: types.SimpleNamespace(store=lambda k, v: st.stored.append((k, v))))
    monkeypatch.setitem(sys.modules, "yfinance", yf)
    monkeypatch.setitem(sys.modules, "yfinance.data", data)
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    sc.YSES.update(n=0, base=0)
    try:
        assert sc.yahoo_quotes(["AAPL"]) == [{"symbol": "AAPL"}] and st.asked == 2 and st.stored == [("curlCffi", None)] and y._cookie_strategy == "basic"
        assert sc.yahoo_reset(0) and sc.YSES["n"] == 1                       # inny wątek już odnowił: bez drugiego odnowienia
        st.heal = 99
        for _ in range(9):
            with pytest.raises(KeyError):
                sc.yahoo_quotes(["AAPL"])
        assert sc.YSES["n"] == sc.YSES_MAX                                   # trwała blokada: po kilku próbach dajemy spokój
        st.asked = 0
        with pytest.raises(KeyError):
            sc.yahoo_quotes(["AAPL"])
        assert st.asked == 1
        sc.YSES["ts"] -= sc.YSES_PAUSE + 1                                   # po przerwie próbujemy od nowa
        st.heal = st.cleared + 1
        assert sc.yahoo_quotes(["AAPL"]) == [{"symbol": "AAPL"}] and sc.YSES["n"] == sc.YSES_MAX + 1
    finally:
        sc.YSES.update(n=0, base=0)


def test_odmowa_yahoo_to_nie_brak_sektora(sc, monkeypatch):
    import sys
    import types
    info = {"PANW": {"sector": "Technology", "quoteType": "EQUITY", "marketCap": 1e11, "floatShares": 5e8}, "NEW": {"sector": "Energy"}, "SPAC": {"quoteType": "EQUITY"}, "BAD": {"trailingPegRatio": None}}
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=lambda t: types.SimpleNamespace(info=info[t])))
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    cache = {"PANW": "-", "MU": "Technology"}
    assert sc.fetch_sectors(["PANW", "MU", "NEW", "BAD", "SPAC"], cache) == 3                  # zły wpis „-” naprawiony, odmowa niezapisana
    assert cache == {"PANW": "Technology", "MU": "Technology", "NEW": "Energy", "SPAC": "-"}
    assert sc.fetch_sectors(["SPAC"], cache) == 0                                              # naprawdę nieznany: bez zapisu do bazy
    today = sc.now_eastern().date().isoformat()
    facts = sc.fetch_facts(["PANW", "BAD", "MU"], {"PANW": {"c": today, "m": None, "f": None}, "MU": {"c": today, "m": 1, "f": 1}}, 30)
    assert set(facts) == {"PANW"} and facts["PANW"]["m"] == 1e11


def test_nieznany_sektor_z_danych_terminala(sc, monkeypatch):
    monkeypatch.setattr(sc, "yf_info", lambda t: (_ for _ in ()).throw(AssertionError("zbędne pytanie do Yahoo")))
    monkeypatch.setitem(sc.PRO, "m", {"meta": {"MRVL": {"s": "Technology"}}})
    cache = {"MRVL": "-"}
    assert sc.fetch_sectors(["MRVL"], cache) == 1 and cache["MRVL"] == "Technology"


def test_yahoo_dzialajacego_klucza_nie_wyrzuca(sc, monkeypatch):
    """yfinance po błędzie jednej spółki kasował klucz i prosił o nowy, aż Yahoo przestawało je dawać (29.12, godzina bez kafelków)."""
    import sys
    import types

    class Y:
        def __init__(self, crumb):
            self._crumb = crumb

        def _set_cookie_strategy(self, strategy, have_lock=False):
            self._crumb = None

    data, yf = types.ModuleType("yfinance.data"), types.ModuleType("yfinance")
    data.YfData = Y
    monkeypatch.setitem(sys.modules, "yfinance", yf)
    monkeypatch.setitem(sys.modules, "yfinance.data", data)
    assert sc.yahoo_keep_session() and sc.yahoo_keep_session()
    good, bad = Y("abc123XY"), Y("Too Many Requests")
    good._set_cookie_strategy("csrf")
    bad._set_cookie_strategy("csrf", have_lock=True)
    assert good._crumb == "abc123XY" and bad._crumb is None
