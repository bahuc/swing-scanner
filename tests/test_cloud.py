"""Zapis do bazy, synchronizacja, alerty Telegram i spójność plików w repo."""
import types
import sys
import time
import argparse
import json
import re

import numpy as np
import pandas as pd
import pytest

from conftest import ROOT, bars, daily, newest_scanner

REC = {"ticker": "AAA", "score": 75.0, "vol_ratio_3d": 2.0, "vol_ratio_1d": 1.0, "ret_5d": 0.1, "ret_1d": 0.01,
       "price": 20.0, "flags": [], "signals": ["sygnał"]}


def test_zapis_wynikow_i_znacznika(sc, db):
    sc.fb_upload({"results": [dict(REC, rsi=float("nan"))], "scan_mode": "quick", "last_bar": "2026-12-22"})
    assert db.puts == ["/swing/latest", "/swing/meta"]
    assert db.get("swing/meta/count") == 1 and db.get("swing/meta/last_bar") == "2026-12-22"
    assert "rsi" not in db.get("swing/latest/results")[0]


def test_live_refresh_na_danych_z_bazy(sc, db, clock, monkeypatch):
    # baza gubi puste listy (flags) – odświeżenie musi to znieść
    clock.set(2026, 12, 23, 10, 0)
    db.put("swing/latest", {"results": [REC], "scan_mode": "quick"})
    assert "flags" not in db.get("swing/latest/results")[0]
    data = bars([("2026-12-22 15:55", 20, 100), ("2026-12-23 09:55", 22, 900)])
    monkeypatch.setattr(sc, "yf_download_intraday", lambda part, period="5d": pd.concat({"AAA": data}, axis=1))
    assert sc.live_refresh(argparse.Namespace(no_alerts=False))
    assert db.get("swing/latest/results")[0]["live"]["chg"] == pytest.approx(0.1)
    assert db.get("swing/meta/live_ts") == clock.t


def test_ceny_co_minute_male_zapisy(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 23, 10, 0)
    recs = [dict(REC, ticker=t) for t in ("AAA", "BBB", "CCC")]
    db.put("swing/latest", {"results": recs, "scan_mode": "quick", "generated_ts": 5})
    db.puts.clear()
    asked, missing = [], set()

    def yahoo(part, period="5d"):
        asked.append((tuple(part), period))
        rows = [("2026-12-22 15:55", 20, 100)] * (period == "5d") + [("2026-12-23 10:00", 22 + len(asked), 900)]
        return pd.concat({t: bars(rows) for t in part if t not in missing}, axis=1)

    monkeypatch.setattr(sc, "yf_download_intraday", yahoo)
    args = argparse.Namespace(no_alerts=False)
    assert sc.live_refresh(args)
    assert db.puts == ["/swing/live", "/swing/latest", "/swing/meta", "/swing/chart5"]
    clock.advance(60)
    db.puts.clear()
    missing.add("BBB")
    sc.reset_run_state()                                       # tak robi pętla przed każdym obrotem
    assert sc.live_refresh(args)
    assert db.puts == ["/swing/live", "/swing/meta/live_ts"]    # bez dużego zapisu co minutę
    assert [p for _, p in asked] == ["5d", "1d"]                # wczorajsze zamknięcie pobierane raz
    q = db.get("swing/live/q")
    assert (q["AAA"]["p"], q["AAA"]["prev"]) == (24, 20) and q["AAA"]["chg"] == pytest.approx(0.2)
    assert q["BBB"]["p"] == 23 and q["BBB"]["ts"] < q["AAA"]["ts"] <= clock.t      # stara cena ze starą godziną
    assert db.get("swing/meta/live_ts") == db.get("swing/live/ts") == clock.t
    assert db.get("swing/meta/generated_ts") == 5 and sc.LIVE["ok"]
    missing.add("CCC")
    sc.live_refresh(args)
    assert not sc.LIVE["ok"]                                    # mniej niż połowa cen


def test_synchronizacja(sc, db, monkeypatch):
    code = "x" * 20
    monkeypatch.setenv("SYNC_CODE", code)
    db.put(f"user/{code}/state", json.dumps({
        "watch": {"AAA": {"on": 1}, "BBB": {"on": 0}, "zły": {"on": 1}},
        "trades": {"1": {"t": "CCC", "st": 9}, "2": {"t": "DDD", "xp": 12}, "3": {"t": "EEE", "d": 1}}}))
    sc.load_user_state()
    assert sc.watch_tickers() == {"AAA", "CCC"}


def alerts(sc, kind, recs, prev=None, watch=(), opens=None, **extra):
    prev = {"results": prev} if prev else None
    return [k for k, _ in sc.build_alerts(kind, {"results": recs, **extra}, prev, 70, 0.04, set(watch), opens or {})]


def test_alert_o_nowej_spolce(sc):
    low = [dict(REC, score=60.0)]
    assert alerts(sc, "full", [REC], low) == ["new:AAA"]
    assert alerts(sc, "full", [REC], [REC]) == []
    assert alerts(sc, "full", [dict(REC, flags=["ryzyko pump"])], low) == []


def test_alert_stop_i_cel(sc):
    rec = [dict(REC, live={"p": 9.5})]
    assert alerts(sc, "live", rec, opens={"AAA": {"st": 10}}) == ["stop:AAA"]
    assert alerts(sc, "live", rec, opens={"AAA": {"sd": "S", "st": 12, "tg": 9.6}}) == ["tgt:AAA"]
    assert alerts(sc, "live", rec, opens={"AAA": {"st": 9, "tg": 11}}) == []


def test_alert_poza_sesja(sc):
    r = {"ticker": "AAA", "gap": 0.05, "pm_price": 21, "prev_close": 20, "pm_dollar": 2e5, "pm_vol_ratio": 0.06, "cond": {"ok": ["a"], "no": ["b"], "send": True}}
    assert alerts(sc, "ext", [r], session="pre") == []
    assert alerts(sc, "ext", [r], watch=["AAA"], session="pre") == ["pm:pre:AAA"]
    assert alerts(sc, "ext", [dict(r, gap=0.09)], session="after") == ["pmnew:after:AAA"]
    assert alerts(sc, "ext", [dict(r, pm_dollar=9e4)], watch=["AAA"], session="pre") == []
    weak = {"cond": {"ok": ["a"], "no": ["b"], "send": False}}
    for x in (dict(r, gap=0.09), dict(r, base_score=90)):                                       # sam ruch ceny to za mało, chyba że to Twoja ★
        assert len(alerts(sc, "ext", [x], session="after")) == 1 and alerts(sc, "ext", [dict(x, **weak)], session="after") == []
        assert alerts(sc, "ext", [{k: v for k, v in x.items() if k != "cond"}], session="after") == []
        assert alerts(sc, "ext", [dict(x, **weak)], watch=["AAA"], session="after") == ["pm:after:AAA"]


def test_poza_sesja_warunki(sc):
    good = {"score": 75, "flags": [], "moment": "ok", "mf": 1, "rs_rank": 58, "price": 40.8, "sma50_dist": 0.09, "turtle": {"hi20": 42.4}}
    ok, no, send = sc.ext_check(good, 38)                                    # jak MP 23.12: Mój filtr i cena nad średnią z 50 dni
    assert send and len(ok) == 5 and no == ["silniejsza niż 70% rynku", "wybicie szczytu z 20 dni"]
    assert not sc.ext_check(good, 37)[2] and sc.ext_check(good, 43)[0][-1] == "wybicie szczytu z 20 dni"
    ehgo = {"score": 49.8, "flags": ["rozciągnięta", "ryzyko pump"], "moment": "late", "mf": 0, "rs_rank": 99, "price": 3.44, "sma50_dist": 0.71, "turtle": {"hi20": 4.47}}
    ok, no, send = sc.ext_check(ehgo, 3.76)
    assert not send and len(ok) == 2 and len(no) == 5
    assert all(not sc.ext_check(dict(good, **x), 43)[2] for x in ({"score": 49}, {"flags": ["ryzyko pump"]}, {"moment": "late"}))
    ok, no, send = sc.ext_check({}, 10)                                      # spółka spoza listy skanera
    assert (ok, len(no), send) == ([], 7, False)


def test_telegram_tylko_spolki_od_100_mln(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 24, 14, 52)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    db.put("private/tg_chat", "77")
    sent, asked, caps = [], [], {"AAA": 4e6, "BBB": 2.5e9, "DDD": 3e6, "EEE": 5e7}
    monkeypatch.setattr(sc, "tg_send", lambda text, silent=False: sent.append(text) or True)
    monkeypatch.setattr(sc, "yahoo_quotes", lambda t: asked.append(t) or [{"symbol": x, "marketCap": caps.get(x)} for x in t])
    sc.USER_STATE.update(watch=["DDD"])
    sc.PREV.update(latest={"results": []}, loaded=True)
    row = lambda t: {"ticker": t, "gap": 0.1, "pm_price": 22, "prev_close": 20, "pm_dollar": 2e5, "pm_vol_ratio": 0.1, "base_score": 60, "cond": {"ok": ["a", "b"], "no": ["c"], "send": True}}
    res = {"results": [row(t) for t in ("AAA", "BBB", "CCC", "DDD")], "session": "after", "session_pl": "po sesji"}
    sc.run_alerts("ext", res)
    assert "BBB" in sent[0] and "DDD" in sent[0] and "AAA" not in sent[0] and "CCC" not in sent[0]     # AAA za mała, CCC nieznana, DDD to ★
    assert "Spełnia 2 z 3 warunków, brakuje: c" in sent[0] and "Wartość spółki: 2.5 mld $" in sent[0]
    assert {e["t"] for e in db.get("swing/signals").values()} == {"BBB"}
    sc.run_alerts("ext", res)
    assert len(sent) == 1 and asked == [["AAA", "BBB", "CCC"]]                                         # wartość sprawdzana raz
    sc.run_alerts("full", {"results": [dict(REC, ticker="EEE")]})
    assert len(sent) == 1
    monkeypatch.setattr(sc, "yahoo_quotes", lambda t: 1 / 0)
    assert sc.too_small([("pmnew:after:ZZZ", ""), ("new:ZZY", "")], set(), set())[0] == {"ZZZ"} and "ZZZ" not in sc.CAPS


def test_float_i_short_z_yahoo(sc, clock, monkeypatch):
    clock.set(2026, 12, 24, 16, 20)
    asked = []

    class T:
        def __init__(self, t):
            asked.append(t)
            self.info = {"marketCap": 4e6, "floatShares": 1e6, "shortPercentOfFloat": 0.215} if t == "AAA" else {"quoteType": "EQUITY"} if t == "BBB" else 1 / 0
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=T))
    cache = {"OLD": {"c": "2026-12-10", "f": 5}, "NEW": {"c": "2026-12-23", "f": 7}}
    new = sc.fetch_facts(["AAA", "BBB", "CCC", "NEW", "OLD"], cache, 60)
    assert asked == ["AAA", "BBB", "CCC", "OLD"] and set(new) == {"AAA", "BBB"} and cache["OLD"]["f"] == 5      # po błędzie zostaje dawny wpis
    assert sc.facts_fv(cache["AAA"]) == {"mcap": 4e6, "float": 1e6, "short_float": 21.5} and sc.facts_fv(cache["BBB"]) == sc.facts_fv(None) == {}
    assert sc.SOURCE_STATUS["float_short"] == "ok (3 z 5 spółek)"


def test_yahoo_trending_dwie_drogi(sc, monkeypatch):
    ok, asked = {"finance": {"result": [{"quotes": [{"symbol": "MRNA"}, {"symbol": "GPRO"}]}]}}, []
    data = types.ModuleType("yfinance.data")
    data.YfData = lambda: types.SimpleNamespace(get=lambda url, params=None: types.SimpleNamespace(json=lambda: ok))
    monkeypatch.setitem(sys.modules, "yfinance.data", data)
    monkeypatch.setattr(sc, "get_json", lambda url, **k: asked.append(url) or ok)
    assert sc.fetch_yahoo_trending() == {"MRNA": 1, "GPRO": 2} and asked == []
    data.YfData = lambda: 1 / 0                                              # blokada pierwszej drogi: zapasowa
    assert sc.fetch_yahoo_trending() == {"MRNA": 1, "GPRO": 2} and len(asked) == 1


def test_glosno_bez_ostatniej_sesji_nie_ma_etykiety(sc, db, clock, monkeypatch):          # GPRO 24.12: „kurs stoi” na cenie sprzed skoku
    clock.set(2026, 12, 23, 22, 19)
    sc.EXCH.update(OLDD="NASDAQ", GDDD="NASDAQ")
    ape = {t: {"mentions": 14, "mentions_24h": 1, "upvotes": 60, "name": t} for t in ("OLDD", "GDDD")}
    frame = lambda end: pd.DataFrame({k: 4.0 for k in ("Open", "High", "Low", "Close")} | {"Volume": 1e7}, index=pd.bdate_range("2026-09-01", end))
    monkeypatch.setattr(sc, "fetch_apewisdom", lambda pages=6, sub="all-stocks": {})
    monkeypatch.setattr(sc, "download_prices", lambda ts, **k: {t: frame("2026-12-22" if t == "OLDD" else "2026-12-23") for t in ts})
    monkeypatch.setattr(sc, "yahoo_news", lambda t: None)
    monkeypatch.setattr(sc, "buzz_info", lambda *a, **k: {})
    rows = {r["ticker"]: r for r in sc.run_buzz(ape)["rows"]}
    assert (rows["GDDD"]["k"], rows["OLDD"]["k"]) == ("early", None)
    base = {t: {"score": 60, "flags": [], "moment": "ok", "mf": 1, "rs_rank": 80, "price": 4.0} for t in rows}
    assert [k for k, _ in sc.buzz_alerts([dict(r, small=1) for r in rows.values()], base)] == ["buzz:GDDD"]


def test_usuniety_sygnal_znika_wszedzie(sc, db):
    e = {"k": "pm", "d": "2026-12-24", "ts": 1798141939.0, "p": 3.76, "n": 0.5}
    db.put("swing/signals", {"2026-12-24_EHGO_pm": dict(e, t="EHGO"), "2026-12-24_AAA_pm": dict(e, t="AAA"), "2026-12-23_GPRO_buzz": dict(e, t="GPRO", k="buzz", d="2026-12-23")})
    sc.SIGS["rows"] = None
    assert set(sc.signals()) == {"2026-12-24_AAA_pm"} == set(db.get("swing/signals"))
    db.put("swing/sectors", {"AAA": "Energy"})
    db.put("swing/sim2", {"a": {"pos": [{"id": "2026-12-24_EHGO_pm", "t": "EHGO", "u": [["2026-12-24", 3.76]]}]}})
    sc.sim2_update({"AAA": path_df([3.7] * 5, start="2026-12-18")})
    assert [p["t"] for p in db.get("swing/sim2")["a"]["pos"]] == ["AAA"]


def test_alert_wysylany_raz_dziennie(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 23, 11, 0)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    db.put("private/tg_chat", "77")
    sent = []
    monkeypatch.setattr(sc, "tg_send", lambda text, silent=False: sent.append(text) or True)
    sc.PREV.update(latest={"results": [dict(REC, score=50.0)]}, loaded=True)
    sc.run_alerts("full", {"results": [REC]})
    sc.run_alerts("full", {"results": [REC]})
    assert len(sent) == 1
    clock.advance(24 * 3600)
    sc.run_alerts("full", {"results": [REC]})
    assert len(sent) == 1                                 # sygnał trwa: ta sama spółka nie przychodzi drugi raz
    clock.advance(14 * 24 * 3600)
    sc.run_alerts("full", {"results": [REC]})
    assert len(sent) == 2


@pytest.mark.parametrize("hour_et, quiet", [(16, False), (17, True), (1, True), (2, False)])
def test_ciche_godziny_uk(sc, clock, hour_et, quiet):       # zimą UK = ET + 5 h, cisza 22–7
    clock.set(2026, 12, 23, hour_et, 30)
    assert sc.quiet_now() is quiet


def test_logi_nie_zdradzaja_kluczy(sc):
    assert "abc" not in sc.tg_redact("https://api.telegram.org/bot123:abc/getMe")
    assert "sekret" not in sc.fb_redact("x.json?access_token=sekret&a=1")


def test_workflow_uruchamia_istniejacy_najnowszy_skaner():
    yml = (ROOT / ".github/workflows/scan.yml").read_text(encoding="utf-8")
    assert set(re.findall(r"swing_scanner_v\d+\.py", yml)) == {newest_scanner().name}


BASE = {"ticker": "ABCD", "m": 20, "prev": 2, "up": 100, "price": 2.0, "mcap": 1e8, "short": 0.05, "ret_1d": 0.0, "ret_5d": 0.0,
        "avg_dollar_vol": 1e7, "news": 0, "tags": []}


def test_ryzyko_pump_i_sytuacja(sc):
    def f(**ch):
        r = dict(BASE, **ch)
        r["risk"], r["risk_why"] = sc.pump_risk(r)
        return r["risk"], sc.buzz_kind(r)
    assert f() == (1, "early")
    assert f(ret_5d=0.5) == (2, "pump")
    assert f(ret_5d=0.5, mcap=5e9, price=40, news=4, tags=[("kontrakt / umowa", 0)]) == (1, "flew")
    assert f(short=0.3, news=3, tags=[("wyniki / prognoza", 0)]) == (0, "squeeze")
    assert f(live={"p": 2.9, "chg": 0.45}, base5=2.0) == (2, "pump")                    # skok w trakcie sesji
    assert f(m=20, prev=20)[1] is None
    assert "spam" in " ".join(sc.pump_risk(dict(BASE, up=3))[1])


@pytest.mark.parametrize("title, tags", [
    ("NUAI Stock Rallies After New Era Energy Signs $5.2B AI Data Center Lease", ["kontrakt / umowa"]),
    ("New Era Energy announces pricing of $50 million public offering", ["emisja akcji"]),
    ("New Era Energy announces 1-for-20 reverse stock split", ["reverse split"]),
    ("FDA grants clearance to New Era device", ["FDA / badania leku"]),
    ("New Era to be acquired by Exxon in all-cash merger", ["przejęcie / fuzja"]),
    ("Exxon agrees to merger with Chevron", []),                                        # newsy o kimś innym
    ("Can You Still Justify Buying New Era Stock Today?", []),
])
def test_slowa_kluczowe_w_newsach(sc, title, tags):
    assert [n for n, _ in sc.news_tags([title], "NUAI", "New Era Energy & Digital")] == tags


def test_zakladka_glosno(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 23, 10, 0)
    sc.EXCH.update({t: "NASDAQ" for t in ("ABCD", "BIGG", "NOW", "LOWW")})
    ape = {t: {"mentions": m, "mentions_24h": p, "upvotes": m * 6, "name": n} for t, m, p, n in
           (("ABCD", 20, 2, "Abcd Labs"), ("BIGG", 30, 29, "Bigg Inc"), ("NOW", 8, 1, "ServiceNow"), ("LOWW", 2, 0, "Loww"), ("SPY", 200, 100, "ETF"))}
    days = pd.bdate_range("2026-09-01", "2026-12-22")
    px = {"ABCD": 2.0, "BIGG": 90.0, "NOW": 800.0, "LOWW": 3.0, "SPY": 700.0, "ZZZZ": 1.0}
    frame = lambda t: pd.DataFrame({k: px[t] for k in ("Open", "High", "Low", "Close")} | {"Volume": 1e6}, index=days)
    monkeypatch.setattr(sc, "fetch_apewisdom", lambda pages=6, sub="all-stocks": {} if sub != "all-stocks" else ape)
    monkeypatch.setattr(sc, "download_prices", lambda ts, **k: {t: frame(t) for t in ts})
    monkeypatch.setattr(sc, "yahoo_news", lambda t: {"count": 2, "headlines": [], "titles": [f"{t} announces public offering", "Inny news"]})
    monkeypatch.setattr(sc, "live_quotes", lambda ts, **k: {t: {"p": px[t] * 1.1, "prev": px[t], "vol": 5e5, "hi": px[t], "lo": px[t], "ts": clock.t} for t in ts})
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=lambda t: types.SimpleNamespace(
        info={"marketCap": 5e7 if t == "ABCD" else 5e10, "floatShares": 1e7, "shortPercentOfFloat": 0.25})))
    db.put("swing/buzz_hist", {"2026-12-22": {"ABCD": {"m": 2, "n": 0}}})
    sc.EXTRA["ape"] = ape
    sc.buzz_safe("full")
    rows = {r["ticker"]: r for r in db.get("swing/buzz/rows")}
    assert set(rows) == {"ABCD", "BIGG", "NOW", "LOWW"} and not rows["LOWW"].get("k")    # bez ETF-ów; 2 wpisy: na liście, ale bez etykiety
    a = rows["ABCD"]
    assert (a["k"], a["small"], a["hist"], a["news_prev"], a["tags"]) == ("squeeze", 1, [2, 20], 0, [["emisja akcji", 1]])
    assert rows["NOW"]["word"] == 1 and rows["BIGG"]["small"] == 0 and a["heat"] > rows["BIGG"]["heat"]
    assert a["live"]["p"] == pytest.approx(2.2) and a["heads"][0].startswith("ABCD")
    assert list(db.get("swing/buzz_track")) == ["ABCD_squeeze"]
    db.puts.clear()                                                                     # w sesji: co 10 minut, nie częściej
    clock.advance(300)
    sc.buzz_safe("live")
    assert db.puts == []
    clock.advance(300)
    sc.buzz_safe("live")
    assert "/swing/buzz" in db.puts and "/swing/buzz_track" not in db.puts
    clock.set(2026, 12, 26, 12, 0)                                                      # sobota: nowe wpisy, bez wiadomości i bez statystyk giełdowych
    ape["ABCD"] = dict(ape["ABCD"], mentions=44)
    sc.EXTRA.pop("ape", None)
    monkeypatch.setattr(sc, "run_alerts", lambda *a: pytest.fail("w weekend bez wiadomości"))
    db.puts.clear()
    sc.buzz_safe("closed")
    z = {r["ticker"]: r for r in db.get("swing/buzz/rows")}["ABCD"]
    assert z["m"] == 44 and z["hist"][-1] == 44 and "2026-12-26" in db.get("swing/buzz_hist") and "/swing/buzz_track" not in db.puts
    n = len(db.puts)
    clock.advance(300)
    sc.BUZZ["ts"] = 0                                                                   # nowe uruchomienie na GitHubie: czas ostatniego odświeżenia jest w bazie
    sc.buzz_safe("closed")
    assert len(db.puts) == n
    monkeypatch.setattr(sc, "fetch_apewisdom", lambda *a, **k: 1 / 0)                   # awaria źródła nie psuje skanu
    clock.advance(600)
    sc.buzz_safe("live")


def test_glosno_co_bylo_potem(sc):
    d = pd.bdate_range("2026-12-01", periods=12)
    df = lambda step: pd.DataFrame({"Close": [100 + step * i for i in range(12)]}, index=d, dtype=float)
    rows = [{"ticker": "AAA", "k": "early", "price": 100, "small": 1}, {"ticker": "BBB", "k": "early", "price": 9, "small": 0}]
    tr = sc.buzz_track({}, rows, "2026-12-01")
    assert list(tr) == ["AAA_early"] and sc.buzz_track(tr, rows, "2026-12-10")["AAA_early"]["d"] == "2026-12-01"
    st = sc.buzz_eval(tr, {"AAA": df(2)}, df(1))
    assert st["early"]["h5"]["med"] == 0.1 and st["early"]["h10"]["exc"] == pytest.approx(0.1) and st["pump"] == {"n": 0}


GOOD = dict(REC, score=55.0, atr=1.0, moment="ok", moment_why="wybicie", sma50_dist=0.1, mf=0, spark_close=[18, 18.5, 19, 19, 19.5, 20],
            turtle={"st": "s1", "s1_last": "loss", "hi20": 20.1, "hi55": 25, "prior20": 19.8, "n": 1.0})


def test_alert_dobry_czas_ze_stopem(sc, clock):
    clock.set(2026, 12, 23, 11, 0)
    f = lambda **ch: sc.moment_alerts([dict(GOOD, **ch)], set())
    key, text = f()[0]
    assert key == "moment:ok:AAA" and "🟢 Wejście: 20.00 $\n   🔴 Jak się nie uda, wyjdź po: 18.00 $ (−10.0%)\n   Masz 1000 $, kupno po 20.00 $:\n   • za całość: 50 szt. = 1000 $, strata na stopie ok. 100 $\n   • ostrożnie: 10 szt. = 200 $, strata na stopie ok. 20 $\n" in text
    assert f(moment="dip") == [] and f(score=49.0) == [] and f(moment="far") == []
    live = lambda p, **k: {"p": p, "prev": 20, "hi": p, "ts": clock.t, **k}
    assert "Wejście: 20.40 $" in f(live=live(20.4))[0][1]                                       # wybicie na żywo, cena blisko
    assert f(live=live(21.5)) == [] and f(live=live(26.0)) == []                         # uciekła / za późno
    assert f(live=live(20.4), earnings_days=3) == []
    risky = dict(moment_why="wybicie, a cena jest blisko", lf=["hivol"])
    assert f(**risky) == [] and "✔ historia na plus: duży obrót" in f(**dict(risky, lf=["hivol", "big"]))[0][1]
    assert "brak sensownego" in sc.plan_text(1.0, 0.6) and "• za całość: 0.5 szt. = 1000 $, strata na stopie ok. 50 $ (ułamek akcji)\n   • ostrożnie: 0.2 szt. = 400 $, strata na stopie ok. 20 $ (ułamek akcji)" in sc.plan_text(2000, 50)
    assert sc.plan_text(100, 0.5).count("•") == 1          # mała zmienność: ostrożnie i za całość to to samo
    assert [k for k, _ in sc.moment_alerts([dict(GOOD, score=10.0)], {"AAA"})] == ["moment:ok:AAA"]


def test_alerty_glosno(sc):
    b = {"ticker": "NUAI", "m": 6, "prev": 1, "small": 1, "k": "squeeze", "risk": 0, "short": 0.29, "price": 5.11, "live": {"p": 5.7, "chg": 0.118}, "tags": [["kontrakt / umowa", 0]]}
    base = {"NUAI": {"score": 60, "flags": [], "moment": "ok", "mf": 1, "rs_rank": 80, "price": 5.0, "turtle": {}}}
    assert sc.buzz_alerts([b]) == [] and sc.buzz_alerts([b], {"NUAI": dict(base["NUAI"], score=49)}) == []          # bez naszych warunków: tylko zakładka Pump & dump
    key, text = sc.buzz_alerts([b], base)[0]
    assert "Spełnia 5 z 7 warunków, brakuje: cena nad średnią z 50 dni, wybicie szczytu z 20 dni" in text
    assert key == "buzz:NUAI" and "możliwy squeeze · cena 5.7 (dziś +11.8%)" in text and "na krótko 29%" in text and "kontrakt" in text
    for ch in ({"k": "pump"}, {"small": 0}, {"word": 1}, {"risk": 2}, {"k": None}):
        assert sc.buzz_alerts([dict(b, **ch)], base) == []


def test_alerty_nie_powtarzaja_sie_i_nie_gina(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 21, 11, 0)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    db.put("private/tg_chat", "77")
    sent = []
    monkeypatch.setattr(sc, "tg_send", lambda text, silent=False: sent.append(text) or True)
    recs = {"results": [dict(GOOD, ticker=t) for t in ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG")]}
    sc.run_alerts("live", recs)
    assert sent[0].count("dobry czas") == 7                                                       # nic nie przepada: dawniej ponad 5 było oznaczane jako wysłane
    sg = db.get("swing/signals")
    assert sorted(sg) == [f"2026-12-21_{t}_ok" for t in ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG")]
    assert (sg["2026-12-21_AAA_ok"]["p"], sg["2026-12-21_AAA_ok"]["stop"]) == (20.0, 18.0)
    clock.advance(24 * 3600)
    sc.run_alerts("live", recs)
    assert len(sent) == 1
    clock.advance(6 * 24 * 3600)
    sc.run_alerts("live", recs)
    assert len(sent) == 1                                 # dopóki sygnał trwa (10 sesji), nic drugi raz
    clock.advance(8 * 24 * 3600)
    sc.run_alerts("live", recs)
    assert len(sent) == 2


def test_telegram_laczy_sie_sam(sc, db, monkeypatch):
    assert sc.tg_connect() is False                                                       # brak klucza bota
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    ups, sent, real = [], [], sc.requests.get
    fake = lambda url, **k: types.SimpleNamespace(status_code=200, json=lambda: {"result": ups}) if "getUpdates" in url else real(url, **k)
    monkeypatch.setattr(sc.requests, "get", fake)
    monkeypatch.setattr(sc, "tg_send", lambda text, silent=False: sent.append(text) or True)
    assert sc.tg_connect() is False and sent == []                                       # jeszcze nie naciśnięto Start
    ups.append({"message": {"chat": {"id": 77, "type": "private"}, "text": "/start"}})
    assert sc.tg_connect() and db.get("private/tg_chat") == "77" and len(sent) == 1
    assert sc.tg_connect() and len(sent) == 1                                             # powitanie tylko raz


def test_kanal_dla_znajomych(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 21, 11, 0)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    db.put("private/tg_chat", "77")
    db.put("private/alert_state", {"date": "2026-12-21", "keys": [], "seen": {"moment:ok:OLD": "2026-12-20"}, "seeded": True})
    ups, own, chan, real, okc = [], [], [], sc.requests.get, [True]
    adm = {-1001: 77, -666: 666}
    def tele(url, **k):
        if "api.telegram.org" not in url:
            return real(url, **k)
        res = ups if "getUpdates" in url else [{"status": "creator", "user": {"id": adm[k["params"]["chat_id"]]}}, {"status": "administrator", "user": {"id": 77}}]
        return types.SimpleNamespace(status_code=200, json=lambda: {"ok": True, "result": res})
    monkeypatch.setattr(sc.requests, "get", tele)
    monkeypatch.setattr(sc, "tg_send", lambda text, silent=False, chat=None: (chan.append((chat, text)) or okc[0]) if chat else (own.append(text) or True))
    monkeypatch.setattr(sc, "yahoo_quotes", lambda t: [{"symbol": x, "marketCap": 5e9} for x in t])
    add = lambda n, who, st="administrator", cid=-1001, post=True, typ="channel": ups.append({"update_id": n, "my_chat_member": {
        "from": {"id": who}, "chat": {"id": cid, "type": typ, "title": "Sygnały"}, "new_chat_member": {"status": st, "can_post_messages": post}}})
    add(1, 666, cid=-666)                                                                # obca osoba dodała bota do swojego kanału
    add(2, 77, cid=-5, typ="group")                                                       # grupa to nie kanał
    assert sc.tg_channel(force=True) is None and own == chan == [] and db.get("private/tg_channel") is None
    add(3, 77, post=False)
    assert sc.tg_channel(force=True) is None and len(own) == 1 and "nie może tam pisać" in own[0]
    add(4, 77)
    assert sc.tg_channel(force=True) == "-1001" and chan[0][0] == "-1001" and "Kanał podłączony" in own[-1]
    assert sc.tg_channel(force=True) == "-1001" and len(chan) == 1 and len(own) == 2       # powitanie tylko raz
    # właściciel: ★ LOW, pozycja POS i kapitał 7777 $ nie trafiają na kanał
    low = dict(GOOD, ticker="LOW", score=30.0, live={"p": 20.0, "chg": 0.2, "rvol": 1})
    pos = dict(GOOD, ticker="POS", score=30.0, live={"p": 15.0, "chg": 0.0})
    sc.USER_STATE.update(watch=["LOW"], open_trades=[{"t": "POS", "st": 18, "tg": 40}], acc=7777, risk=1, closed=[("2026-12-01", -500)])
    res = {"results": [dict(GOOD, ticker="NEW"), dict(GOOD, ticker="OLD"), low, pos]}
    own.clear(), chan.clear()
    sc.run_alerts("live", res)
    assert all(x in own[0] for x in ("Twojego stopu", "LOW", "NEW", "Masz 7777 $")) and "OLD" not in own[0]
    txt = chan[0][1]
    assert len(chan) == 1 and "NEW: dobry czas" in txt and "Przykład dla 1000 $" in txt
    assert not any(x in txt for x in ("LOW", "POS", "OLD", "7777", "7277", "★", "Masz", "Twoj", "stopu 18"))
    assert sc.PUBLIC["on"] is False
    sc.run_alerts("live", res)
    assert len(chan) == 1 and len(own) == 1                                              # bez powtórek
    okc[0] = False                                                                       # kanał chwilowo nie działa: właściciel dostaje swoje, kanał przy następnej okazji
    res2 = {"results": [dict(GOOD, ticker="TWO")]}
    sc.run_alerts("live", res2)
    okc[0] = True
    sc.run_alerts("live", res2)
    assert [("TWO" in x[1]) for x in chan] == [False, True, True] and len(own) == 2
    add(5, 77, st="left")
    assert sc.tg_channel(force=True) is None and "odłączony" in own[-1]
    n = len(chan)
    sc.run_alerts("live", {"results": [dict(GOOD, ticker="THREE")]})
    assert len(chan) == n and "THREE" in own[-1]
    ups[:] = [{"update_id": 6, "channel_post": {"chat": {"id": -666, "type": "channel"}, "text": "hej"}}]
    assert sc.tg_channel(force=True) is None                                              # wpis na cudzym kanale nic nie daje, nawet gdy właściciel jest tam administratorem
    ups.append({"update_id": 7, "channel_post": {"chat": {"id": -1001, "type": "channel"}, "text": "test"}})
    assert sc.tg_channel(force=True) == "-1001" and "Kanał podłączony" in own[-1] and chan[-1][0] == "-1001"
    monkeypatch.setattr(sc, "channel_alerts", lambda *a: 1 / 0)                          # awaria kanału nie zatrzymuje skanera
    sc.run_alerts("live", {"results": [dict(GOOD, ticker="FOUR")]})
    assert "FOUR" in own[-1]


def test_sygnaly_bez_prywatnych_i_sprzed_zakladki(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 23, 11, 0)
    low = dict(GOOD, score=10.0)
    assert sc.signal_kind("moment:ok:AAA", low, 70) is None and sc.signal_kind("moment:ok:AAA", GOOD, 70) == "ok"      # niski score = alert tylko z powodu ★
    assert [sc.signal_kind(k, {"base_score": 30}, 70) for k in ("stop:AAA", "tgt:AAA", "lmove:AAA", "wjump:AAA", "pm:pre:AAA", "pmnew:pre:AAA")] == [None] * 5 + ["pm"]
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setattr(sc, "tg_send", lambda text, silent=False: True)
    db.put("private/tg_chat", "77")
    db.put("private/alert_state", {"date": "2026-12-23", "keys": ["x"], "seen": {"moment:ok:AAA": "2026-12-22", "buzz:NUAI": "2026-12-22"}})
    db.put("swing/buzz/rows", [{"ticker": "NUAI", "price": 5.0, "n": 0.4, "m": 6}])
    sc.run_alerts("live", {"results": [GOOD]})
    sg = db.get("swing/signals")
    assert sorted(sg) == ["2026-12-22_AAA_ok", "2026-12-22_NUAI_buzz"] and all(e["a"] == 1 for e in sg.values())
    assert sg["2026-12-22_NUAI_buzz"]["stop"] == 4.2 and sc.signals_active() == {"AAA", "NUAI"}
    assert db.get("private/alert_state/seeded") is True


def test_dawne_sygnaly_dopisane_mimo_pierwszego_skanu_glosno(sc, db, clock, monkeypatch):
    """Tak było 23.12: pierwszy przebieg z „Głośno” znał tylko NUAI, a reszta wysłanych spółek przepadła."""
    clock.set(2026, 12, 23, 14, 50)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setattr(sc, "tg_send", lambda text, silent=False: True)
    db.put("private/tg_chat", "77")
    seen = {f"moment:ok:{t}": "2026-12-22" for t in ("AAA", "LOW", "STAR")}
    db.put("private/alert_state", {"date": "2026-12-23", "keys": ["new:NEW"], "seen": dict(seen, **{"buzz:NUAI": "2026-12-23"})})
    db.put("swing/signals", {"2026-12-23_NUAI_buzz": {"t": "NUAI", "k": "buzz", "d": "2026-12-23", "ts": 1.0, "p": 5.61}})
    db.put("swing/latest/results", [dict(GOOD), dict(GOOD, ticker="LOW", score=30.0), dict(GOOD, ticker="STAR"), dict(GOOD, ticker="NEW")])
    sc.USER_STATE["watch"] = ["STAR"]
    buzz = {"results": [{"ticker": "NUAI", "price": 5.7, "n": 0.4, "m": 6}]}
    sc.run_alerts("buzz", buzz)
    sg = db.get("swing/signals")
    assert {(e["t"], e["k"]) for e in sg.values()} >= {("AAA", "ok"), ("LOW", "ok"), ("NEW", "new"), ("NUAI", "buzz")}
    assert sg["2026-12-23_NUAI_buzz"]["p"] == 5.61 and sum(e["t"] == "NUAI" for e in sg.values()) == 1
    n = len(sg)
    sc.run_alerts("buzz", buzz)
    assert len(db.get("swing/signals")) == n and db.get("private/alert_state/seeded") is True


def path_df(closes, start="2026-12-01", spread=0.0):
    d = pd.bdate_range(start, periods=len(closes))
    c = pd.Series(closes, index=d, dtype=float)
    return pd.DataFrame({"Open": c, "High": c + spread, "Low": c - spread, "Close": c, "Volume": 1e6})


def test_sygnal_droga_ceny(sc):
    ts = pd.Timestamp("2026-12-01 11:00", tz="America/New_York").timestamp()
    e = lambda **k: dict({"t": "AAA", "k": "ok", "d": "2026-12-01", "ts": ts, "p": 100.0, "n": 5.0, "stop": 90.0}, **k)
    r = sc.signal_eval(e(), path_df([100, 103, 106, 111, 104]), path_df([100, 101, 102, 101, 102])["Close"])
    assert (r["day"], r["r"], r["hi"], r["lo"], r["hit"], r.get("end")) == (4, 0.04, 0.11, 0.03, "up", None) and r["x"] == pytest.approx(0.02)
    r = sc.signal_eval(e(), path_df([100, 98, 89, 120] + [121] * 10))
    assert (r["hit"], r["hit_d"], r["day"], r["end"]) == ("dn", "2026-12-03", 10, 1)          # stop był pierwszy, obserwacja kończy się po 10 sesjach
    pre = sc.signal_eval(e(ts=pd.Timestamp("2026-12-01 08:00", tz="America/New_York").timestamp()), path_df([105, 106]))
    assert pre["day"] == 2                                                                    # wysłany przed sesją: pierwszy dzień też się liczy
    x = sc.signal_eval(e(), path_df([100, 104]))
    sc.signal_eval(x, path_df([50, 52, 53]))                                                 # split 2:1 przelicza dawną cenę
    assert (x["p"], x["stop"], x["r"]) == (50.0, 45.0, 0.06)


def test_symulator_zasady_zolwi(sc):
    """Kupno w cenie z wiadomości; sprzedaż na stopie 2N albo pod minimum z 10 sesji (20 po wybiciu 55 dni), z luką po otwarciu."""
    base = [95 + i * 0.1 for i in range(20)]                                          # 20 sesji przed sygnałem, minimum ostatnich 10: 96.0
    d = pd.bdate_range("2026-11-02", periods=60)
    day = d[19].date().isoformat()
    ts = pd.Timestamp(f"{day} 11:00", tz="America/New_York").timestamp()
    ev = lambda after, spy=None, **k: sc.sim_eval(dict({"t": "AAA", "k": "ok", "d": day, "ts": ts, "p": 100.0, "n": 5.0, "stop": 90.0}, **k), path_df(base + after, start="2026-11-02"), spy)["sim"]
    s = ev([101, 102, 103])
    assert (s["st"], s["n"], s["p"], s["win"]) == ("open", 3, 103.0, 10) and s["lv"] == pytest.approx(96.3) and "w" not in s     # najniższa z 10 ostatnich sesji
    s = ev([101, 102, 103, 104, 105, 106])
    assert s["w"] == 0.05 and s["st"] == "open"                                       # po 5 sesjach
    s = ev([101, 89.0, 120, 121, 122, 123])                                            # luka w dół poniżej obu poziomów: sprzedaż po otwarciu
    assert (s["st"], s["x"], s["n"], s["w"], s["xd"]) == ("low", 89.0, 2, -0.11, d[21].date().isoformat())
    s = ev([101, 89.0], n=1.6, stop=96.8)
    assert (s["st"], s["x"]) == ("stop", 89.0)                                         # stop 96,8 był wyżej niż minimum z 10 sesji
    s = ev([110 + 2 * i for i in range(20)] + [115.0])
    assert (s["st"], s["x"], s["n"]) == ("low", 115.0, 21) and s["w"] == 0.18           # trend się skończył, zysk zostaje
    spy = path_df([100.0] * 20 + [110.0] * 3, start="2026-11-02")["Close"]
    assert ev([101, 102, 103], spy)["sp"] == 0.1
    e = {"t": "AAA", "k": "ok", "d": day, "ts": ts, "p": 100.0, "n": 1.0, "stop": 98.0}
    assert sc.sim_eval(dict(e), path_df(base + [101], start="2026-11-02"))["sim"]["xd"] == day      # zamknięcie w dniu sygnału już pod stopem
    done = dict(e, sim={"st": "stop", "x": 98.0})
    assert sc.sim_eval(dict(done), path_df(base + [150], start="2026-11-02")) == done               # sprzedana: już nic się nie zmienia


def test_symulator_trzyma_dluzej_niz_obserwacja(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 23, 17, 0)
    up = path_df([100 + i for i in range(40)], start="2026-10-29")
    d = up.index[19].date().isoformat()
    e = {"t": "AAA", "k": "ok", "d": d, "ts": pd.Timestamp(f"{d} 11:00", tz="America/New_York").timestamp(), "p": 119.0, "n": 5.0, "stop": 109.0}
    db.put("swing/signals", {"x": e, "y": dict(e, t="BBB", end=1, sim={"st": "stop", "x": 109.0, "xd": d})})
    sc.signals_update({"AAA": up})
    x = db.get("swing/signals/x")
    assert x["end"] == 1 and x["day"] == 10 and x["sim"]["st"] == "open" and x["sim"]["n"] == 20 and sc.signals_active() == {"AAA"}     # obserwacja skończona, symulator trzyma dalej


def test_przyblizone_ceny_zamienione_na_ceny_z_wiadomosci(sc, db):
    row = lambda t, k, **o: dict({"t": t, "k": k, "d": "2026-12-23", "ts": 9.0, "p": 82.31, "stop": 72.7, "n": 4.8}, **o)
    db.put("swing/signals", {"2026-12-23_CDNA_ok": row("CDNA", "ok", a=1, s=67.1), "2026-12-23_AMZN_ok": row("AMZN", "ok"), "2026-12-29_BB_ok": row("BB", "ok", d="2026-12-29")})
    S = sc.signals()
    e = db.get("swing/signals/2026-12-23_CDNA_ok")
    assert (e["p"], e["stop"], e["s"]) == (80.88, 71.27, 67.1) and "a" not in e and S["2026-12-23_CDNA_ok"]["p"] == 80.88
    assert pd.Timestamp(e["ts"], unit="s").strftime("%d %H:%M") == "23 17:27"
    assert db.get("swing/signals/2026-12-23_AMZN_ok/p") == db.get("swing/signals/2026-12-29_BB_ok/p") == 82.31      # reszty nie rusza
    db.put("swing/signals/2026-12-23_CDNA_ok/p", 40.44)                                # np. po splicie: drugi raz już nie poprawia
    sc.SIGS["rows"] = None
    assert sc.signals()["2026-12-23_CDNA_ok"]["p"] == 40.44


def s2_pos(n=2.0, p=100.0):
    return {"id": "x", "t": "AAA", "d": "2026-12-01", "n": n, "win": 10, "u": [["2026-12-01", p]], "stop": p - 2 * n, "st": "open", "sec": "S"}


@pytest.mark.parametrize("path, floor, units, stop, st, x", [
    ([100, 100.5, 99, 100], 90, [100], 96, "open", None),                       # za mały ruch
    ([100, 102.5, 101, 102], 90, [100, 101, 102], 98, "open", None),            # dokupienie co 0,5N, stop 2N pod ostatnim zakupem
    ([100, 110, 109, 110], 90, [100, 101, 102, 103], 99, "open", None),         # najwyżej 4 porcje
    ([105, 105.2, 104, 105], 90, [100, 105], 101, "open", None),                # luka w górę: zakup po cenie otwarcia
    ([100, 101, 96, 96.5], 90, [100, 101], 97, "stop", 97),                     # dokupienie, potem spadek do podniesionego stopu
    ([94, 95, 93, 95], 90, [100], 96, "stop", 94),                              # luka pod stop: sprzedaż po otwarciu
    ([100, 100.4, 97, 98], 98.5, [100], 96, "low", 98.5),                       # minimum z 10 sesji wyżej niż stop
])
def test_symulator2_droga_ceny(sc, path, floor, units, stop, st, x):
    p = sc.s2_walk(s2_pos(), path, floor, "2026-12-02", lambda p: True)
    assert ([u for _, u in p["u"]], p["stop"], p["st"], p.get("x")) == (units, stop, st, x)


def test_symulator2_ksiazka(sc, db):
    et = lambda d, h: pd.Timestamp(f"{d} {h}", tz="America/New_York").timestamp()
    base = [100.0] * 60
    df = path_df(base + [100, 101.2, 103.2, 95], start="2026-09-22", spread=0.0)                 # ostatnie 4 sesje: 15, 16, 17, 18 grudnia
    df.loc[df.index[-3:-1], ["Open", "Low"]] = [[100.0, 100.0], [101.2, 101.2]]                    # wzrost w trakcie sesji, bez luk
    days = [x.date().isoformat() for x in df.index]
    assert days[-4:] == ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]
    sig = lambda t, k="ok", d="2026-12-15", h="11:00", lk="brk", **o: dict({"id": f"{d}_{t}_{k}", "t": t, "k": k, "d": d, "ts": et(d, h), "p": 100.0, "n": 2.0, "lk": lk}, **o)
    T = ["AAA", "BBB", "CCC", "DDD"]
    pos, _, h = sc.s2_book([sig(t) for t in T] + [sig("AAA", "best", d="2026-12-16")], {t: df for t in T}, {})
    assert len(pos) == 4 and all([u for _, u in p["u"]] == [100, 101, 102, 103] for p in pos)      # druga wiadomość o AAA nie jest drugim zakupem
    assert (pos[0]["st"], pos[0]["x"], pos[0]["xd"], pos[0]["q"]) == ("low", 95, "2026-12-18", 10)  # luka: po otwarciu
    assert h["eq"][-1][1] == pytest.approx(1000 + 4 * 10 * (4 * 95 - 406))
    cut = {t: df.iloc[:-1] for t in T}
    p = sc.s2_book([sig("AAA")], cut, {})[0][0]
    assert (p["st"], p["stop"], p["nx"], p["lv"], p["ld"]) == ("open", 99, None, 100, "2026-12-17")
    p = sc.s2_book([sig("AAA", h="17:00")], {"AAA": df.iloc[:-3]}, {})[0][0]                       # po sesji: zamknięcie sprzed wiadomości się nie liczy
    assert len(p["u"]) == 1 and p["nx"] == 101
    # konto ze wszystkimi limitami: tylko wybicia, porcja = 1% z 1000 $ na 1N, w sektorze 6 porcji, razem 12
    S = [sig("AAA"), sig("BBB"), sig("CCC"), sig("DDD"), sig("EEE", lk="mf")]
    px = {t: df.iloc[:-1] for t in T + ["EEE"]}
    pos, skip, h = sc.s2_book(S, px, {"AAA": "Energy", "BBB": "Energy", "CCC": "Healthcare", "DDD": "Technology"}, strict=True)
    n = {p["t"]: len(p["u"]) for p in pos}
    assert n["AAA"] + n["BBB"] == 6 and sum(n.values()) == 12 and max(n.values()) == 4 and pos[0]["q"] == 5
    assert skip == [["2026-12-15_EEE_ok", "to nie było wybicie"]]
    # po splicie 2:1 dawna cena jest przeliczona, a Symulator 1 zostaje nietknięty
    half = df.iloc[:-1].copy()
    half[["Open", "High", "Low", "Close"]] /= 2
    e = sig("AAA", c0=100.0, c0d="2026-12-15")
    p = sc.s2_book([e], {"AAA": half}, {})[0][0]
    assert p["u"][0][1] == 50 and p["q"] == 20 and e["p"] == 100
    # zapis do bazy
    db.put("swing/signals", {x["id"]: {k: v for k, v in x.items() if k != "id"} for x in S})
    db.put("swing/sectors", {t: "Energy" for t in px})
    sc.SIGS["rows"] = None
    sc.sim2_update(px)
    d = db.get("swing/sim2")
    assert len(d["a"]["pos"]) == 5 and d["b"]["skip"] and d["a"]["pos"][0]["u"][1] == ["2026-12-16", 101]


def test_wiadomosc_po_sesji_kupno_na_otwarciu(sc):
    """Po zamknięciu giełdy nie dało się kupić po cenie zamknięcia: oba symulatory kupują na otwarciu następnej sesji."""
    df = path_df([100.0] * 60 + [100, 104, 106, 90], start="2026-09-22")                            # 15, 16, 17, 18 grudnia; otwarcie = zamknięcie
    e = lambda h="17:00", **o: dict({"id": "x", "t": "AAA", "k": "ok", "d": "2026-12-15", "ts": pd.Timestamp(f"2026-12-15 {h}", tz="America/New_York").timestamp(), "p": 100.0, "n": 4.0, "stop": 92.0, "lk": "brk"}, **o)
    op = float(df["Open"].iloc[61])
    x = sc.sim_eval(e(), df.iloc[:62])
    assert x["o"] == 1 and x["sim"]["b"] == op and x["sim"]["bd"] == "2026-12-16" and x["p"] == 100
    assert sc.sim_eval(e(), df.iloc[:62])["sim"]["stop"] == op - 8                                    # stop 2N od ceny kupna, nie od ceny z wiadomości
    x = sc.sim_eval(e(), df)["sim"]
    assert x["st"] != "open" and x["xd"] == "2026-12-18" and x["r"] == pytest.approx(x["x"] / op - 1, abs=1e-4)
    assert "b" not in sc.sim_eval(e(), df.iloc[:61])["sim"]                                          # następnej sesji jeszcze nie było
    for z in (e("11:00"), e(k="pm")):                                                               # w sesji i z handlu poza sesją: cena z wiadomości
        assert "b" not in sc.sim_eval(z, df.iloc[:62])["sim"]
    x = sc.sim_eval(e("08:00"), df.iloc[:62])
    assert x["pr"] == 1 and x["sim"]["bd"] == "2026-12-15"                                          # przed sesją: otwarcie tego samego dnia
    p = sc.s2_book([e()], {"AAA": df.iloc[:62]}, {})[0][0]
    assert p["u"][0] == ["2026-12-16", op] and p["q"] == pytest.approx(1000 / op, abs=1e-4) and "o" not in p and p["stop"] == op - 8
    p, _, h = sc.s2_book([e()], {"AAA": df.iloc[:61]}, {})
    assert p[0]["o"] == 1 and p[0]["fl"] > 0 and all(x[1] == 1000 for x in h["eq"])                                     # czeka: jeszcze nic nie kupiono
    assert sc.s2_book([e()], {"AAA": df.iloc[:61]}, {}, strict=True)[0] == []


def test_oficjalne_zamkniecie_zamiast_ostatniej_swiecy(sc, clock, monkeypatch):
    clock.set(2026, 12, 28, 11, 0)
    ts = lambda d: pd.Timestamp(f"{d} 10:59", tz="America/New_York").timestamp()
    Q = [{"symbol": "MP", "regularMarketPreviousClose": 41.56, "regularMarketTime": ts("2026-12-28")}, {"symbol": "OLD", "regularMarketPreviousClose": 9.0, "regularMarketTime": ts("2026-12-24")},
         {"symbol": "SPL", "regularMarketPreviousClose": 50.0, "regularMarketTime": ts("2026-12-28")}]
    monkeypatch.setattr(sc, "yahoo_quotes", lambda t: [x for x in Q if x["symbol"] in t])
    monkeypatch.setattr(sc, "PREV_CLOSE", {"date": None, "px": {"MP": 40.85, "OLD": 10.0, "SPL": 100.0}, "off": {}, "try": 0.0})
    sc.official_prev(["MP", "OLD", "SPL", "BRAK"])
    assert [sc.prev_close(t) for t in ("MP", "OLD", "SPL", "BRAK")] == [41.56, 10.0, 100.0, None]     # stara data, split i brak danych: ostatnia świeca
    monkeypatch.setattr(sc, "yahoo_quotes", lambda t: 1 / 0)
    sc.PREV_CLOSE["try"] = 0.0
    sc.official_prev(["OLD"])                                                                         # awaria nie zatrzymuje cen
    assert sc.prev_close("MP") == 41.56


def test_spolka_w_trakcie_wykupu(sc):
    """Kurs przyklejony do ceny wykupu: bez „dobrego czasu”, bez wiadomości i bez Top typów."""
    df = lambda w: path_df([61.7] * 30, spread=w)
    assert sc.pinned(df(0.3)) and not sc.pinned(df(1.0)) and not sc.pinned(df(0.3).iloc[:8])
    m = {"pin": True, "ret_5d": 0.0}
    assert sc.entry_moment(m, None, True) == (None, sc.PIN_WHY)
    assert sc.live_moment({"moment": "ok", "flags": [sc.PIN_FLAG]}) == (None, sc.PIN_WHY)
    r = {"score": 90, "price": 50, "flags": [], "moment": "ok", "mf": 1, "rs_rank": 90, "sma50_dist": 0.1}
    assert sc.ext_check(r, 50)[2] and not sc.ext_check(dict(r, flags=[sc.PIN_FLAG]), 50)[2]


@pytest.mark.parametrize("title, sym, name, ok", [
    ("Chip Bill, Then CXMT", "BILL", "BILL Holdings, Inc.", False), ("BILL to be acquired by TPG", "BILL", "BILL Holdings, Inc.", True), ("Bill Holdings stock jumps", "BILL", "BILL Holdings, Inc.", True),
    ("AMC Stock Rises on Holiday Box Office", "BOX", "Box, Inc.", False), ("Even the Lowest Analyst Target Is Higher", "TGT", "Target Corporation", False), ("Target stock slides", "TGT", "Target Corporation", True),
    ("Golden State Warriors - Minnesota", "STT", "State Street Corporation", False), ("Kurs Microsoftu: odbicie", "MSFT", "Microsoft Corporation", True), ("Metal prices rise", "META", "Meta Platforms, Inc.", False),
    ("SpaceX Stock Slips", "SPCX", "Space Exploration Technologies Corp.", True), ("Dollar General beats", "DLTR", "Dollar Tree, Inc.", False)])
def test_wiadomosc_naprawde_o_tej_spolce(sc, title, sym, name, ok):
    assert sc.about_company(title, sym, name) is ok


def test_symulator2_mniejsze_porcje_po_stracie(sc):
    et = lambda d: pd.Timestamp(f"{d} 11:00", tz="America/New_York").timestamp()
    df = path_df([100.0] * 60 + [100, 60, 60, 60], start="2026-09-22")
    e = lambda t, d, p: {"id": t, "t": t, "k": "ok", "d": d, "ts": et(d), "p": p, "n": 2.0, "lk": "brk"}
    pos, _, h = sc.s2_book([e("AAA", "2026-12-15", 100.0), e("BBB", "2026-12-17", 60.0)], {"AAA": df, "BBB": df}, {}, strict=True)
    assert h["eq"][-1][1] == 800 and h["base"] == 640 and pos[1]["q"] == pytest.approx(3.2)          # strata 20% = dwa stopnie po 0,8


def t2_df(rows, flat=100.0, start="2025-10-01", n0=90):
    """n0 spokojnych sesji (100 ± 1, więc N = 2), a potem podane [otwarcie, szczyt, dołek, zamknięcie]."""
    a = [[flat, flat + 1, flat - 1, flat]] * n0 + rows
    return pd.DataFrame(a, columns=["Open", "High", "Low", "Close"], index=pd.bdate_range(start, periods=len(a)), dtype=float)


def t2_run(sc, rows, system=2, t=("AAA",), info=None, **k):
    df = t2_df(rows, **k)
    return sc.t2_book({x: df for x in t}, info or {x: ("", "g" + x, "l" + x) for x in t}, system, start=df.index[90].date().isoformat())


def test_zolw2_long_i_short_sa_lustrem(sc):
    up = [[100, 102.5, 100, 102.4], [102.4, 110, 102.4, 109], [109, 109.5, 90, 91]]
    dn = [[200 - o, 200 - lo, 200 - h, 200 - c] for o, h, lo, c in up]
    a, b = t2_run(sc, up), t2_run(sc, dn)
    p, q = a["done"][0], b["done"][0]
    assert (p["s"], q["s"], p["sys"]) == (1, -1, 55)
    assert [u[1] for u in p["u"]] == [101, 102, 103, 104] and [u[1] for u in q["u"]] == [99, 98, 97, 96]      # co 0,5N, najwyżej 4 porcje
    assert [u[2] for u in p["u"]] == [100] * 4 and [u[2] for u in q["u"]] == [100] * 4                         # stop 2N od ostatniej porcji
    assert p["pl"] == q["pl"] == pytest.approx(5 * (400 - 410)) and p["why"] == "stop"                         # porcja = 1% z 1000 $ / N = 5 szt.
    assert a["eq"][-1][1] == b["eq"][-1][1] and a["sum"]["l"]["n"] == b["sum"]["s"]["n"] == 1


def test_zolw2_luka_rozne_stopy_porcji(sc):
    b = t2_run(sc, [[100, 101.5, 100, 101.4], [105, 105.4, 104.8, 105], [105, 105, 101.5, 102]])
    p = b["open"][0]
    assert [u[1:3] for u in p["u"]] == [[101, 98], [105, 101]]                       # luka: druga porcja po otwarciu, a stop pierwszej wyżej tylko o 0,5N
    b = t2_run(sc, [[100, 101.5, 100, 101.4], [105, 105.4, 104.8, 105], [105, 105, 100.5, 102]])
    p = b["open"][0]
    assert p["u"][1][3] == 101 and len(p["u"][0]) == 3 and p["nx"] is None           # stop zamyka tylko drugą porcję, potem już nie dokładamy


def test_porcja_ponad_limit_przepada(sc):
    # limit był pełny, gdy cena mijała poziom porcji; po zwolnieniu miejsca nie wolno kupić po dawnej, tańszej cenie
    p = {"t": "A", "s": 1, "n": 2.0, "q": 1, "st": "open", "u": [["d", 100.0, 96.0, None, None]]}
    sc.t2_walk(p, [100, 105, 99.5, 104], 90, "d1", lambda p: False, 100)
    assert len(p["u"]) == 1
    sc.t2_walk(p, [104, 106, 103, 105], 90, "d2", lambda p: True, 104)
    assert len(p["u"]) == 1
    sc.t2_walk(p, [105, 105, 100.5, 101.5], 90, "d3", lambda p: True, 105)             # cofnięcie i ponowne przejście przez poziom
    assert [u[1] for u in p["u"]] == [100, 101]
    p = s2_pos()
    sc.s2_walk(p, [100, 105, 104], 90, "d1", lambda p: False, 100)
    sc.s2_walk(p, [104, 106, 105], 90, "d2", lambda p: True, 104)
    assert len(p["u"]) == 1


def test_zolw2_wyjscie_na_dolku(sc):
    trend = [[100 + 2 * i, 102.2 + 2 * i, 99.8 + 2 * i, 102 + 2 * i] for i in range(25)]
    end = [[150, 150, 100, 101]]
    p1, p2 = (t2_run(sc, trend + end, system=k)["done"][0] for k in (1, 2))
    assert (p1["why"], p1["sys"], p1["u"][0][3]) == ("exit", 20, 129.8) and (p2["why"], p2["u"][0][3]) == ("exit", 109.8)   # dołek z 10 i z 20 sesji
    assert p1["pl"] > p2["pl"] > 0


def test_zolw2_system1_pomija_po_zysku(sc):
    trend = [[100 + 2 * i, 102.2 + 2 * i, 99.8 + 2 * i, 102 + 2 * i] for i in range(25)]
    calm = [[128, 129, 127, 128]] * 24
    b = t2_run(sc, trend + [[150, 150, 128, 128]] + calm + [[128, 131, 128, 130]], system=1)
    assert b["skip"][0][1:] == ["AAA", 1, "poprzednie wybicie dało zysk"] and not b["open"]
    z = b["plan"][0]
    assert z["ku"] == 55 and z["up"] == pytest.approx(150.2)                         # teraz czeka dopiero na szczyt z 55 dni


def test_zolw2_limity_sila_i_mniejsze_porcje(sc):
    T = [f"T{i}" for i in range(8)]
    info = {t: ("", "A" if i < 3 else t, "B" if i < 4 else t) for i, t in enumerate(T)}
    b = t2_run(sc, [[100, 110, 100, 109.8]], t=T, info=info)
    n = {p["t"]: len(p["u"]) for p in b["open"]}
    assert sum(n.values()) == 12 and max(n.values()) == 4 and n["T0"] + n["T1"] == 6 and "T2" not in n
    why = [x[3] for x in b["skip"]]
    assert "limit: 6 porcji na mocno powiązanych rynkach" in why and "limit: 12 porcji w jedną stronę" in why
    assert all(z["lu"] and z["ld"] is None for z in b["plan"])                       # limit longów nie blokuje shortów
    weak = t2_df([[100, 110, 100, 109.8]])
    strong = weak.copy()
    strong.iloc[:30] -= 5                                                            # 3 miesiące temu taniej = silniejszy rynek
    order = sc.t2_book({"AAA": weak, "ZZZ": strong}, {t: ("", t, t) for t in ("AAA", "ZZZ")}, 2, start=weak.index[90].date().isoformat())["open"]
    assert [p["t"] for p in order] == ["ZZZ", "AAA"]
    b = t2_run(sc, [[100, 110, 100, 109.8], [80, 80, 79, 80]], t=T[4:7], info={t: ("", t, t) for t in T})
    assert b["base"] < 1000 and b["dd"] > .1


def test_zolw2_zapis_do_bazy(sc, db, monkeypatch):
    seen = []
    monkeypatch.setattr(sc, "download_prices", lambda t, **k: seen.extend(t) or {x: t2_df([[100, 110, 100, 109.8]], start="2026-02-02") for x in t})
    sc.turtle2_update()
    d = db.get("swing/turtle2")
    assert len(seen) == len(set(seen)) > 100 and all(d[k]["eq"] for k in ("stk1", "stk2", "fut1", "fut2")) and d["names"]["GC"] == "Złoto"
    assert set(sc.T2_STK) == set(sc.SECTOR_GROUP) - {"Financial"}


def test_bez_etfow_i_funduszy(sc, monkeypatch):
    txt = {"nasdaqlisted": "Symbol|Security Name|Test Issue|ETF\nQQQ|Invesco QQQ Trust, Series 1|N|Y\nAAPL|Apple Inc. - Common Stock|N|N\nCMPS|COMPASS Pathways Plc - American Depositary Shares|N|N\n",
           "otherlisted": "ACT Symbol|Security Name|Exchange|Test Issue|ETF\nSOXL|Direxion Semiconductor Bull 3X|P|N|Y\nBTZ|BlackRock Credit Allocation Income Trust|N|N|N\n"
                          "UHT|Universal Health Realty Income Trust Common Stock|N|N|N\nWTI|W&T Offshore, Inc. Common Stock|N|N|N\n"}
    monkeypatch.setattr(sc.requests, "get", lambda url, **k: type("R", (), {"text": next(v for n, v in txt.items() if n in url)})())
    sc.EXCH.clear(), sc.FUNDS.clear()
    names = {"QQQ": "", "SOXL": "", "BTZ": "", "VOO": "Vanguard S&amp;P 500 ETF", "AAPL": "", "CMPS": "", "UHT": "", "WTI": "", "SHOP": ""}
    assert set(sc.drop_funds(names)) == {"AAPL", "CMPS", "UHT", "WTI", "SHOP"}          # ADR (CMPS) to spółka, zostaje
    assert "QQQ" in sc.drop_funds(names, {"QQQ"})                                       # ★ zostaje
    assert set(sc.load_universe()) == {"AAPL", "CMPS", "UHT", "WTI"} and "WTI" in sc.WORDS      # WTI: na Reddicie to ropa, bez powiadomień
    sc.EXCH.clear(), sc.FUNDS.clear()


def test_wykresy_swiece(sc, db):
    df = path_df([10 + i * 0.1 for i in range(300)], start="2025-10-01", spread=0.05)
    b = sc.chart_daily(df)
    assert len(b["t"]) == 260 and b["t"][-1] == int(f"{df.index[-1]:%Y%m%d}") and b["h"][-1] > b["c"][-1] > b["l"][-1]
    px = {"AAA": df, "BBB": df, "ZŁY.X": df}
    assert sc.charts_daily_save(px, ["AAA"], full=True) == 1 and sc.charts_daily_save(px, ["AAA", "BBB", "ZŁY.X", "BRAK"]) == 1
    assert sorted(db.get("swing/chart")) == ["AAA", "BBB"]                                    # dopisanie nie kasuje reszty
    idx = pd.date_range("2026-12-22 09:30", "2026-12-22 15:55", freq="5min", tz="America/New_York")
    c = pd.Series(range(100, 100 + len(idx)), index=idx, dtype=float)
    day = pd.DataFrame({"Open": c, "High": c + 1, "Low": c - 1, "Close": c, "Volume": 10.0})
    nxt = day.head(3).set_axis(idx[:3] + pd.Timedelta(days=1))
    sc.intra_add("AAA", day)
    sc.intra_add("AAA", nxt)
    sc.intra_add("AAA", nxt)
    ch = sc.chart_intraday(sc.INTRA["AAA"])
    assert len(ch["m5"]["t"]) == 3 and len(ch["h1"]["t"]) == 7 + 1
    assert ch["h1"]["o"][0] == 100 and ch["h1"]["c"][0] == 111 and ch["h1"]["v"][0] == 120
    assert ch["m5"]["t"][0] * 300 == int(nxt.index[0].timestamp())
    assert len(ch["m30"]["t"]) == 13 + 1 and ch["pc"] == day["Close"].iloc[-1]
    assert "pc" not in sc.chart_intraday(day)


def test_wykresy_minutowe_i_5_lat(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 23, 14, 0)
    asked = []

    def yahoo(part, period, interval):
        asked.append(interval)
        idx = {"1m": pd.date_range("2026-12-23 14:25", periods=300, freq="1min", tz="UTC"), "1wk": pd.date_range("2022-01-03", periods=250, freq="7D"),
               "60m": pd.DatetimeIndex([x + pd.Timedelta(hours=14.5 + h) for x in pd.bdate_range("2026-11-23", "2026-12-23") for h in range(7)]).tz_localize("UTC")}[interval]
        c = pd.Series(range(10, 10 + len(idx)), index=idx, dtype=float)
        return pd.concat({t: pd.DataFrame({"Open": c, "High": c + 1, "Low": c - 1, "Close": c, "Volume": 10.0}) for t in part if t != "BRAK"}, axis=1)

    monkeypatch.setattr(sc, "yf_download_bars", yahoo)
    assert sc.charts_minute_save(["BBB", "AAA"]) == 2
    m = db.get("swing/chart1/AAA")
    assert len(m["t"]) == 120 and m["t"][-1] * 60 == pd.Timestamp("2026-12-23 19:24", tz="UTC").timestamp()
    assert sc.charts_long_save(["AAA", "BRAK", "ZŁY.X"]) == 1 and asked == ["1m", "1wk", "60m"]
    x = db.get("swing/chartl/AAA")
    assert len(x["w5"]["t"]) == 250 and x["w5"]["t"][0] == 20220103 and len(x["h1"]["t"]) == 15 * 7
    sc.charts_long_save(["AAA", "BBB"])
    assert sorted(db.get("swing/chartl")) == ["AAA", "BBB"] and asked[3:] == ["1wk", "60m"]
    n = len(asked)
    assert sc.charts_long_save(["AAA", "BBB"]) == 0 and len(asked) == n                     # raz dziennie na spółkę
    monkeypatch.setattr(sc, "yf_download_bars", lambda *a: None)
    assert sc.charts_long_save(["AAA", "BBB"], full=True) == 0 and len(db.get("swing/chartl")) == 2   # awaria Yahoo nie kasuje wykresów


def test_wnioski_z_badania(sc):
    mk = lambda up, r5: {"indices": {"SPY": {"above_sma50": up, "ret_5d": r5}}}
    m = {"avg_dollar_vol": 2e8, "atr_pct": 0.06, "h252": 0.5, "vol_ratio_1d": 4, "mom12": -0.3}
    assert sc.lesson_flags(m, mk(False, -0.03), mom_low=-0.1) == ["big", "hivol", "vol3", "deep", "weak12", "mktdn", "mkt5"]
    assert sc.lesson_flags({"avg_dollar_vol": 5e6, "h252": 0.99}, mk(True, 0.01)) == ["small", "nearhi"] and sc.lesson_flags({}, None) == []
    assert [g for g, _ in sc.lessons_for("dip", "", ["big", "hivol", "mkt5"])] == [1, 1]
    assert [g for g, _ in sc.lessons_for("ok", "wybicie, a cena…", ["big", "hivol"])] == [1, -1] and sc.lessons_for("ok", "spełnia Mój filtr", ["hivol"]) == []
    assert all(v[0] * (v[2] - sc.LESSONS["base"][k][2]) > 0 and v[0] * (v[3] - sc.LESSONS["base"][k][3]) > 0          # każda cecha: ten sam kierunek w obu okresach
               for k, d in sc.LESSONS.items() if k != "base" for v in d.values())


def test_kapital_i_straty_jak_u_zolwi(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 23, 11, 0)
    f = lambda *pl: round(sc.risk_base(1000, [(f"2026-03-{i + 1:02d}", x) for i, x in enumerate(pl)], 2026), 2)
    assert [f(), f(-99), f(-100), f(-100, -79), f(-100, -80), f(-100, 99), f(-100, 100), f(50, -149), f(-1000)][:8] == [1000, 1000, 800, 800, 640, 800, 1000, 1000]
    assert sc.risk_base(1000, [("2025-12-30", -500)], 2026) == 1000                     # liczy się tylko bieżący rok
    monkeypatch.setenv("SYNC_CODE", "abc")
    tr = {"a": {"t": "AAA", "sd": "L", "en": 10, "st": 9, "q": 100, "xp": 9, "cd": "2026-12-01"}, "b": {"t": "BBB", "en": 5, "st": 4, "q": 1, "xp": None}, "c": {"t": "CCC", "xp": 3}}
    db.put("user/abc/state", json.dumps({"watch": {}, "trades": tr, "cfg": {"acc": {"v": 500, "m": 1}, "risk": {"v": 99, "m": 1}}}))
    sc.load_user_state()
    assert (sc.USER_STATE["acc"], sc.USER_STATE["risk"], sc.USER_STATE["closed"]) == (500, None, [("2026-12-01", -100)])
    assert sc.plan_text(10, 0.5) == ("   🟢 Wejście: 10.00 $\n   🔴 Jak się nie uda, wyjdź po: 9.00 $ (−10.0%)\n   Masz 500 $, kupno po 10.00 $:\n   • za całość: 50 szt. = 500 $, strata na stopie ok. 50 $\n"
                                    "   • ostrożnie: 6 szt. = 60 $, strata na stopie ok. 6 $\n   Po stratach ostrożną ilość liczę od 320 $")


def test_plan_w_kazdym_alercie_o_spolce(sc, clock):
    clock.set(2026, 12, 23, 11, 0)
    text = sc.build_alerts("full", {"results": [dict(REC, price=20.0, atr=1.0)]}, {"results": [dict(REC, score=10)]}, 70, 0.04, set(), {})[0][1]
    assert "Przy kupnie teraz:\n   🟢 Wejście: 20.00 $\n   🔴 Jak się nie uda, wyjdź po: 18.00 $" in text
    assert "Wejście: 0.4000 $\n   🔴 Jak się nie uda, wyjdź po: 0.3600 $" in sc.plan_text(0.4, 0.02)


def test_dluga_wiadomosc_idzie_w_czesciach(sc, monkeypatch):
    got = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setattr(sc, "tg_chat_id", lambda: "1")
    monkeypatch.setattr(sc.requests, "post", lambda url, json=None, **k: got.append(json["text"]) or type("R", (), {"ok": True})())
    parts = [f"{i} " + "x" * 700 for i in range(12)]
    assert sc.tg_send("\n\n".join(parts)) and len(got) == 3 and max(map(len, got)) <= 3900
    assert "\n\n".join(got).split("\n\n") == parts


def test_najlepszy_czas_wymaga_wszystkich_warunkow(sc):
    """23.12 bot wysłał AGL, CROX, CALY, PLSE i FOSL (16–22 pkt) jako „najlepszy czas”, choć nie spełniały niczego."""
    top = dict(GOOD, score=60.0, flags=[], moment="ok", moment_why="wybicie, a cena jest tylko 0,2 ATR nad poziomem 10")
    f = lambda watch=(), **ch: sc.moment_alerts([dict(top, **ch)], set(watch))
    (key, text), = f()
    assert key == "moment:best:AAA" and text.startswith("⭐ AAA: NAJLEPSZY CZAS, 60+ pkt i komplet zasad Żółwi\n")
    for ch in (dict(score=59.9), dict(flags=["ryzyko pump"]), dict(mf=1, moment_why="spełnia Mój filtr, jest nad średnią z 50 dni i nie uciekła")):
        assert [k for k, _ in f(**ch)] == ["moment:ok:AAA"], ch                       # brak choć jednego warunku = zwykły „dobry czas”
    assert f(moment="earn") == [] and f({"AAA"}, moment="earn") == []
    win = dict(GOOD["turtle"], s1_last="win")                                          # na żywo: S1 po zysku i cena ponad 0,5N nad poziomem odpadają
    live = lambda p: {"p": p, "prev": 20, "hi": p, "ts": time.time()}
    assert [k for k, _ in f(live=live(20.4))] == ["moment:best:AAA"] and f(live=live(20.4), turtle=win) == [] and f(live=live(20.9)) == []
    assert f(score=16.0) == [] and f({"AAA"}, moment="dip", score=95.0) == []          # korekta nie wysyła już niczego
    assert [k for k, _ in f({"AAA"}, score=16.0)] == ["moment:ok:AAA"]                 # ★ dostaje „dobry czas” zawsze…
    assert sc.signal_kind("moment:ok:AAA", dict(top, score=16.0), 70) is None          # …ale do publicznych Sygnałów nie trafia
    assert sc.signal_kind("moment:best:AAA", top, 70) == "best" and "best" in sc.record_tags(dict(top), set())


def test_falszywe_sygnaly_znikaja_z_bazy(sc, db):
    row = lambda t, k: {"t": t, "k": k, "d": "2026-12-23", "ts": 1.0, "p": 5.0, "s": 20}
    db.put("swing/signals", {f"2026-12-23_{t}_{k}": row(t, k) for t, k in (("AGL", "dip"), ("CROX", "dip"), ("NUAI", "buzz"), ("ANET", "ok"))})
    assert sorted(sc.signals()) == ["2026-12-23_ANET_ok", "2026-12-23_NUAI_buzz"] == sorted(db.get("swing/signals"))


def test_chwilowy_brak_ceny_nie_usuwa_spolki_z_sygnalow(sc, db, clock, monkeypatch):   # 23.12: 202 zamiast 203 cen
    clock.set(2026, 12, 23, 10, 0)
    db.put("swing/latest", {"results": [dict(REC, ticker="AAA")], "scan_mode": "quick", "generated_ts": 5})
    db.put("swing/signals", {"x": {"t": "SIG", "k": "ok", "d": "2026-12-22", "ts": clock.t - 86400, "p": 20.0}})
    old = clock.t - 5 * 86400
    db.put("swing/backtest/track/rows", [{"t": "HIS", "mfp": {"d": "2026-12-21"}}, {"t": "TUR", "tt": {"st": "open"}}, {"t": "NIC", "tt": {"st": "exit"}}])
    db.put("swing/live", {"ts": clock.t - 60, "q": {"SIG": {"p": 21, "ts": clock.t - 60}, "OUT": {"p": 5, "ts": clock.t - 60}, "AAA": {"p": 1, "ts": old}}})
    rows = [("2026-12-22 15:55", 20, 100), ("2026-12-23 10:00", 22, 900)]
    missing = {"SIG"}
    monkeypatch.setattr(sc, "yf_download_intraday", lambda part, period="5d": pd.concat({t: bars(rows) for t in part if t not in missing}, axis=1))
    args = argparse.Namespace(no_alerts=True)
    assert sc.live_refresh(args)
    q, sec = db.get("swing/live/q"), db.get("swing/live/sec")
    assert set(sec) == {"SPY", "QQQ", "IWM", *sc.SECTOR_ETFS} and sec["XLK"]["chg"] == 0.1 and "XLK" not in q and "XLK" not in sc.INTRA     # sektory na żywo
    missing.add("XLK")                                                       # brak odpowiedzi: zostaje ostatnia zmiana
    assert q["SIG"]["p"] == 21 and q["AAA"]["p"] == 22 and "OUT" not in q and "NIC" not in q
    assert q["HIS"]["p"] == q["TUR"]["p"] == 22 and "HIS" not in sc.INTRA and "AAA" in sc.INTRA       # brak odpowiedzi: ostatnia cena; spółka spoza list: usunięta
    missing.discard("SIG")
    clock.advance(60)
    sc.live_refresh(args)
    assert db.get("swing/live/q")["SIG"]["p"] == 22 and db.get("swing/live/sec")["XLK"] == sec["XLK"]


def quote(t, p, chg, vol, ts, avg=1e6, mcap=5e7, **k):
    return dict({"symbol": t, "longName": f"{t} Inc", "regularMarketPrice": p, "regularMarketChangePercent": chg * 100, "regularMarketVolume": vol, "averageDailyVolume3Month": avg,
                 "marketCap": mcap, "regularMarketTime": ts, "regularMarketPreviousClose": p / (1 + chg)}, **k)


@pytest.fixture
def pump(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 23, 12, 45)                                         # połowa sesji: normalny wolumen to ok. połowa dnia
    sc.EXCH.update({t: "NASDAQ" for t in ("JUMP", "MOVE", "QUIET", "CHEAP", "BIGG", "THIN", "FLAT", "OLDP")})
    q = {}
    monkeypatch.setattr(sc, "yahoo_quotes", lambda ts: [q[t] for t in ts if t in q])
    monkeypatch.setattr(sc, "yahoo_news", lambda t: {"count": 1, "headlines": [], "titles": [f"{t} Inc signs major contract"]})
    monkeypatch.setattr(sc, "fetch_facts", lambda ts, cache, b: cache.update({t: {"f": 1e6, "s": 0.21} for t in ts}) or {})
    monkeypatch.setattr(sc, "download_prices", lambda ts, **k: {})
    monkeypatch.setattr(sc, "tg_send", lambda *a, **k: pytest.fail("Pump & dump nie wysyła wiadomości"))
    db.put("swing/meta", {"x": 1})
    q.update({x["symbol"]: x for x in (quote("JUMP", 0.73, 0.56, 9e7, clock.t, 1e7), quote("MOVE", 3.0, 0.12, 4e6, clock.t), quote("QUIET", 2.0, 0.02, 6e6, clock.t),
                                       quote("CHEAP", 0.0316, 0.58, 1e8, clock.t, mcap=4e4), quote("BIGG", 90.0, 0.2, 9e7, clock.t, mcap=5e10), quote("THIN", 1.0, 0.4, 1e5, clock.t, 1e4),
                                       quote("FLAT", 2.0, 0.01, 1e6, clock.t), quote("OLDP", 2.0, 0.02, 6e6, clock.t, fiftyDayAverage=1.0))})
    return q


def test_pump_lapie_ryzykowne_bez_progow_ceny(sc, db, clock, pump):
    sc.pump_safe("live")
    rows = db.get("swing/pump/rows")
    assert {e["t"]: e["k"] for e in rows.values()} == {"JUMP": "jump", "MOVE": "move", "QUIET": "vol", "CHEAP": "jump"}          # BIGG za duża, THIN bez handlu, FLAT spokojna, OLDP po dawnym skoku
    j = rows["2026-12-23_JUMP"]
    assert (j["p"], j["lp"], j["chg"], j["fl"], j["sh"], j["heads"]) == (0.73, 0.73, 0.56, 1e6, 0.21, ["JUMP Inc signs major contract"]) and j["risk"] == 1 and j["why"]
    assert db.get("swing/signals") is None and db.get("private/alert_state") is None
    db.puts.clear()
    clock.advance(300)
    sc.pump_safe("live")
    assert db.puts == []                                                    # w sesji co 10 minut
    clock.advance(400)
    pump["JUMP"] = quote("JUMP", 1.46, 2.1, 2e8, clock.t, 1e7)
    pump["QUIET"] = quote("QUIET", 2.8, 0.43, 9e6, clock.t)
    sc.pump_safe("live")
    rows = db.get("swing/pump/rows")
    j, w = rows["2026-12-23_JUMP"], rows["2026-12-23_QUIET"]
    assert len(rows) == 4 and (j["p"], j["lp"], j["hi"], j["lo"]) == (0.73, 1.46, 1.46, 0.73)                                      # cena złapania się nie zmienia
    assert (w["k0"], w["k"], w["p"], w["lp"]) == ("vol", "jump", 2.0, 2.8)
    assert sc.pump_live() == {"JUMP", "MOVE", "QUIET", "CHEAP"}


def test_pump_awaria_bazy_niczego_nie_kasuje(sc, db, clock, pump, monkeypatch):
    monkeypatch.setattr(sc, "fb_get", lambda path: None)
    sc.pump_safe("live")
    assert "/swing/pump" not in db.puts and sc.PUMP["rows"] is None
    monkeypatch.undo()


def test_pump_poza_sesja_i_glosne(sc, db, clock, pump, monkeypatch):
    clock.set(2026, 12, 24, 7, 0)
    night = clock.t - 15 * 3600                                             # zamknięcie z wczoraj: wczorajsze skoki nie są dzisiejsze
    for t in list(pump):
        pump[t]["regularMarketTime"] = night
    pump["MOVE"].update(preMarketPrice=3.9, preMarketTime=clock.t - 60)
    q = sc.ext_quotes(sorted(pump))
    assert sc.pump_ext(q) == ["MOVE"]
    sc.PUMP["ext"] = {"MOVE": {"chg": 0.3, "rv": 0.2, "p": 3.9}}
    row = {"ticker": "FLAT", "k": "early", "small": 1, "m": 14, "prev": 1, "ret_1d": 0.01, "vr": 1.2}
    sc.BUZZ.update(rows=[row, dict(row, ticker="QUIET", word=1), dict(row, ticker="BIGG", small=0)], ts=clock.t)
    sc.pump_safe("ext")
    rows = db.get("swing/pump/rows")
    assert set(rows) == {"2026-12-24_MOVE", "2026-12-24_FLAT"}
    assert (rows["2026-12-24_MOVE"]["p"], rows["2026-12-24_MOVE"]["ses"], rows["2026-12-24_MOVE"]["pre"]) == (3.9, "pre", 1)
    assert (rows["2026-12-24_FLAT"]["k"], rows["2026-12-24_FLAT"]["m"], rows["2026-12-24_FLAT"]["mp"]) == ("early", 14, 1)


def test_pump_dlaczego_dodana(sc, db, clock, pump):
    clock.set(2026, 12, 23, 16, 30)                                         # po sesji: cena złapania jest już wyższa od zamknięcia
    for t in list(pump):
        pump[t] = {**pump[t], "regularMarketTime": clock.t - 1800, "postMarketPrice": pump[t]["regularMarketPrice"] * 1.2, "postMarketTime": clock.t - 60}
    sc.BUZZ.update(rows=[{"ticker": "FLAT", "k": "early", "small": True, "m": 30, "prev": 4, "ret_1d": .01, "vr": 1}], ts=clock.t)
    sc.pump_safe("full")
    rows = db.get("swing/pump/rows")
    assert rows["2026-12-23_QUIET"]["gx"] == 0.2 and (rows["2026-12-23_FLAT"]["m0"], rows["2026-12-23_FLAT"]["mp0"]) == (30, 4) and "m0" not in rows["2026-12-23_QUIET"]
    del sc.PUMP["rows"]["2026-12-23_QUIET"]["gx"]                           # starszy wpis bez tej liczby: uzupełniony z ceny zamknięcia
    sc.PUMP["rows"]["2026-12-23_QUIET"]["c0"] = 2.0
    sc.pump_update("live")
    assert db.get("swing/pump/rows/2026-12-23_QUIET/gx") == 0.2


def test_pump_wynik_po_sesjach_i_split(sc):
    e = {"t": "AAA", "d": "2026-12-01", "p": 1.0, "hi": 1.5, "lo": 0.9, "h0": 1.5, "l0": 0.9, "lp": 1.2}
    d = pd.bdate_range("2026-11-20", periods=18)
    i = list(d.strftime("%Y-%m-%d")).index("2026-12-01")
    c = pd.Series([1.2] * (i + 1) + [1.1, 1.0, 0.9, 0.8, 0.7, 0.7, 0.7, 0.7, 0.7, 0.6], index=d)
    f = lambda c: pd.DataFrame({"Open": c, "High": c * 1.1, "Low": c * 0.9, "Close": c, "Volume": 1e6})
    sc.pump_eval(e, f(c.iloc[: i + 6]))
    assert (e["h1"], e["h5"], e.get("h10"), e["hi"], e["lo"], e["n"]) == (0.1, -0.3, None, 1.5, 0.63, 5)
    sc.pump_eval(e, f(c * 10))                                              # scalenie akcji 1:10: ceny ×10, wynik bez zmian
    assert (e["p"], e["h1"], e["h5"], e["h10"], e["hi"], e["end"]) == (10.0, 0.1, -0.3, -0.4, 15.0, 1)
    now = {"t": "AAA", "d": "2026-12-22", "ts": 1.0, "p": 1.0, "hi": 1.0, "lo": 1.0, "rc": 1.0, "rd": "2026-12-22", "lts": 10.0}
    sc.pump_track(now, quote("AAA", 11.0, 0.1, 1e6, 1798040000.0))          # split rano: poprzednie zamknięcie Yahoo ma już ×10
    assert (now["p"], now["lp"], now["hi"]) == (10.0, 11.0, 11.0)


# ---------------------------------------------------------------- Top typy i Bessa
def _walk(kind, n=252, end="2026-12-23"):
    """dip: silny rok i nagła korekta; mom: równy, spokojny wzrost; weak: słaba spółka po nagłym odbiciu; flat: nic."""
    day = {"dip": .004, "mom": .0035, "weak": -.004, "flat": 0}[kind]
    steps = np.full(n, day) + np.where(np.arange(n) % 2, .006, -.006)
    if kind == "dip":
        steps[-3:] = -.02
    if kind == "weak":
        steps[-3:] = .02
    c = 100 * np.exp(np.cumsum(steps)) if kind != "weak" else 900 * np.exp(np.cumsum(steps))
    return daily(c, 5e6, spread=c.mean() * .01, end=end)


def _spy(up=True, last=0.0, n=260, end="2026-12-23"):
    s = np.where(np.arange(n) % 2, .004, -.004) + (.001 if up else -.001)
    if last:
        s[-3:] = last
    return daily(500 * np.exp(np.cumsum(s)), 5e7, end=end)


@pytest.fixture
def market(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 23, 16, 20)
    names = [f"{p}{chr(65 + i)}" for p in ("DIP", "MOM", "WEAK", "FLAT") for i in range(12)]
    sc.EXCH.update({t: "NASDAQ" for t in names})
    monkeypatch.setattr(sc, "yahoo_quotes", lambda ts: [{"symbol": t, "longName": f"{t} Inc", "marketCap": 5e9} for t in ts])
    monkeypatch.setattr(sc, "fetch_sectors", lambda ts, cache, limit=60: cache.update({t: "Technology" for t in ts}) or 1)
    monkeypatch.setattr(sc, "fetch_earnings", lambda ts, cache, **k: cache.update({t: {"d": "2026-12-28", "c": "2026-12-23"} for t in ts}) or 1)
    monkeypatch.setattr(sc, "download_prices", lambda ts, **k: {})
    monkeypatch.setattr(sc, "tg_send", lambda *a, **k: pytest.fail("Top typy nie wysyłają wiadomości"))
    db.put("swing/meta", {"x": 1})
    return {t: _walk(t[:-1].lower()) for t in names}


def test_typy_w_hossie(sc, db, market):
    out = sc.sys_update(market, _spy(), [{"ticker": "DIPA", "name": "Dip A", "score": 71}])
    top = db.get("swing/top")
    assert top["d"] == "2026-12-23" and top["mkt"]["up"] == 1 and top["univ"] == 48
    assert out["dip"] and all(x["t"].startswith("DIP") and x["rsi2"] < 10 and x["s200"] > 0 for x in out["dip"])
    assert 1 <= len(out["mom"]) <= sc.SYS_TOP and {x["t"][:3] for x in out["mom"]} <= {"MOM", "DIP"} and all(x["r90"] > 0 for x in out["mom"]) and not out["bl"] and not out["bs"]          # Bessa śpi
    e = top["log"][f"dip_2026-12-23_{out['dip'][0]['t']}"]
    assert e["i"] == 0 and "end" not in e and out["dip"][0]["sec"] == "Technology" and out["dip"][0]["earn"] == "2026-12-28"
    assert sc.sys_live() == {x["t"] for k in out for x in out[k]}
    n = len(top["log"])
    sc.sys_update(market, _spy(), [])                                        # ten sam dzień drugi raz: nic się nie dubluje
    assert len(db.get("swing/top/log")) == n


def test_typy_nazwy_mimo_blokady_yahoo(sc, db, market, monkeypatch):
    monkeypatch.setattr(sc, "yahoo_quotes", lambda ts: 1 / 0)
    db.put("swing/term_idx", {t: f"{t} Corp" for t in market})
    db.put("swing/top/log", {"mom_2026-12-22_MOMA": {"s": "mom", "t": "MOMA", "name": "", "d": "2026-12-22", "p": 10, "n": 1, "k": 1}})
    out = sc.sys_update(market, _spy(), [])
    assert all(x["name"] == f"{x['t']} Corp" for k in out for x in out[k])
    assert db.get("swing/top/log/mom_2026-12-22_MOMA/name") == "MOMA Corp"          # stary wpis też dostaje nazwę


def test_typy_w_bessie(sc, db, market):
    out = sc.sys_update(market, _spy(up=False, last=-.02), [])
    assert out["bl"] and all(x["t"].startswith("DIP") for x in out["bl"]) and not out["mom"] and not out["bs"] and db.get("swing/top/mkt/up") == 0
    sc.SYSD["log"] = None
    out = sc.sys_update(market, _spy(up=False, last=.012), [])
    assert out["bs"] and all(x["t"].startswith("WEAK") for x in out["bs"]) and not out["bl"]


def test_typy_wynik_i_split(sc):
    df = daily([100.0] * 10 + [102, 104, 90, 108, 110, 112], end="2026-12-23")
    d, spy = df.index[9].date().isoformat(), daily([500.0] * 10 + [505] * 6, end="2026-12-23")
    e = {"s": "bl", "t": "AAA", "d": d, "p": 100.0, "n": 5.0}
    sc.sys_eval(e, df, spy)
    assert (e["i"], e["e"], e["st"], e["lp"], e["hit"]) == (6, 102.0, 92.0, 112.0, 1) and e["r"] == round(112 / 102 - 1, 4) and e["rs"] == round(90 / 102 - 1, 4) and "end" not in e
    half = df[["Open", "High", "Low", "Close"]] / 2
    sc.sys_eval(e, half.assign(Volume=1), spy)                              # split 2:1 niczego nie psuje
    assert (e["p"], e["e"], e["st"], e["n"]) == (50.0, 51.0, 46.0, 2.5) and e["r"] == round(112 / 102 - 1, 4)
    s = {"s": "bs", "t": "AAA", "d": d, "p": 100.0, "n": 5.0}
    sc.sys_eval(s, df, spy)                                                 # krótka pozycja zarabia na spadku, kończy po 5 sesjach
    assert s["i"] == 5 and s["end"] == 1 and s["r"] == round(-(110 / 102 - 1), 4) and s["st"] == 112.0 and s["sp"] == 0
    w = {"s": "dip", "t": "AAA", "d": "2026-12-23", "p": 112.0, "n": 5.0}
    sc.sys_eval(w, df, spy)
    assert w["i"] == 0 and "r" not in w


def test_typy_awaria_bazy_niczego_nie_kasuje(sc, db, market, monkeypatch):
    monkeypatch.setattr(sc, "fb_get", lambda path: None)
    assert sc.sys_update(market, _spy(), []) is None and "/swing/top" not in db.puts and sc.SYSD["log"] is None and sc.sys_live() == set()


@pytest.mark.parametrize("name", ["UnitedHealth Group Incorporated Common Stock (DE)", "United Parcel Service, Inc. Common Stock", "Unity Software Inc. Common Stock",
                                  "Alibaba Group Holding Limited American Depositary Shares each representing eight Ordinary share", "Arm Holdings plc - American Depositary Shares",
                                  "Banco Bradesco Sa American Depositary Shares (each representing one Preferred Share)", "ADS-TEC ENERGY PLC - Ordinary Shares",
                                  "Coca Cola Femsa S.A.B. de C.V. American Depositary Shares, each representing 10 Units",
                                  "Grupo Aeroportuario Del Pacifico, S.A. B. de C.V. American Depositary Shares (each representing 10 Series B shares)"])
def test_united_i_adr_to_spolki(sc, name):          # do v25.22 „unit” wyrzucało United…, a „depositary” wszystkie ADR
    assert not sc.bad_name(name)


@pytest.mark.parametrize("name", ["Ares Acquisition Corporation II Units, each consisting of one share and one-fifth of one warrant", "Churchill Capital Corp IX - Unit",
                                  "Bank of America Corporation Depositary Shares, each representing a 1/1,000th interest in 6% Preferred Stock", "Energy Transfer LP Common Units",
                                  "Foo Inc. - Rights", "Foo Inc. - Warrant", "Foo plc American Depositary Shares, Series C Preference Shares",
                                  "Foo plc American Depositary Shares 7.5%", "Foo plc American Depositary Warrants"])
def test_to_nie_sa_akcje(sc, name):
    assert sc.bad_name(name)


def test_glosno_wybor_spolek(sc):
    v = lambda m, up=0: {"mentions": m, "upvotes": up}
    n = {"AAPL": v(9), "BYND": v(1, 9), "HYYY": v(1, 4), "DJT": v(2), "NOW": v(2, 50), "IT": v(3), "GO": v(1, 15), "OPEN": v(2)}
    assert sc.buzz_pick(n, {"OPEN"}) == ["AAPL", "IT", "DJT", "OPEN", "BYND"]
    many = {f"T{i}": v(5) for i in range(sc.BUZZ_MAX + 9)}
    assert len(sc.buzz_pick({**many, "TOP": v(99)})) == sc.BUZZ_MAX and sc.buzz_pick({**many, "TOP": v(99)})[0] == "TOP"


def test_wiadomosc_o_sprzedazy(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 28, 12, 0)
    e = lambda t, **k: {"t": t, "k": "ok", "d": "2026-12-24", "ts": clock.t - 4 * 86400, "p": 34.61, "stop": 32.51, "sim": {"st": "open", "lv": 33.38, "ld": "2026-12-24", "p": 34.97, "win": 10}, **k}
    row = lambda **k: {"p": 33.9, "lo": 33.37, "prev": 34.97, "ts": clock.t - 60, **k}
    def sell(x, q=None):
        sc.SIGS["rows"] = {f"{x['d']}_{x['t']}_{x['k']}": x}
        return sc.sell_alerts({x["t"]: q} if q else {})
    (key, txt), = sell(e("BEP"), row())
    assert key == "sell:2026-12-24_BEP_ok:BEP"
    assert all(z in txt for z in ("🔴 BEP: SPRZEDAJ", "do 33.37 $", "wyjścia to 33.38 $", "najniższa cena z 10 sesji", "Teraz: 33.90 $ (-2.1% od wiadomości)", "24.12 po 34.61 $"))
    assert "stop 2N" in sell(e("BEP", sim=None), row(lo=32.4, p=32.45))[0][1]                      # jeszcze bez wieczornego skanu: sam stop
    assert sell(e("BEP"), row(lo=33.38)) == []                                                    # dotknięcie minimum to jeszcze nie przebicie
    assert sell(e("BEP"), row(ts=clock.t - 3600)) == [] and sell(e("BEP")) == []                  # stara albo brak ceny
    assert sell(e("BEP"), row(p=16.9, lo=16.7, prev=17.48)) == []                                 # split 2:1 to nie spadek
    today = e("BEP", d="2026-12-28", ts=clock.t - 600, sim=None)
    assert sell(today, row(lo=30.0)) == [] and len(sell(today, row(p=32.5))) == 1                 # dołek sprzed wiadomości się nie liczy
    done = {"st": "low", "x": 33.38, "xd": "2026-12-28", "win": 10}
    assert "w symulatorze sprzedaż po 33.38 $" in sell(e("BEP", sim=done))[0][1]                  # wieczorny skan dopisuje przegapione
    assert sell(e("BEP", sim=dict(done, xd="2026-12-24")), row()) == []                           # dawne sprzedaże bez wiadomości
    off = e("BEP", o=1, n=1.05, sim=None)                                                          # wiadomość po sesji: stop 2N od otwarcia, po którym kupiono
    assert "stop 2N" in sell(off, row(open=36.0, p=33.8, lo=33.8))[0][1]                           # 36 − 2,10 = 33,90
    assert sell(off, row(open=33.9, p=32.0, lo=32.0)) == []                                        # 33,90 − 2,10 = 31,80: jeszcze nie
    assert sell(dict(off, d="2026-12-28"), row(open=36.0, p=30.0, lo=30.0)) == []                  # jeszcze nie kupione
    # druga wiadomość o tej samej spółce nie daje drugiej sprzedaży; każda idzie raz, do właściciela i na kanał
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    db.put("private/tg_chat", "77"), db.put("private/alert_state", {"date": "2026-12-28", "keys": [], "seen": {}, "seeded": True}), db.put("private/alert_state_ch", {"date": "2026-12-28", "keys": [], "seen": {}, "ok": 1})
    own, chan = [], []
    monkeypatch.setattr(sc, "tg_send", lambda text, silent=False, chat=None: (chan if chat else own).append(text) or True)
    monkeypatch.setattr(sc, "tg_channel", lambda force=False: "-1001")
    sc.SIGS["rows"] = {"2026-12-24_BEP_ok": e("BEP"), "2026-12-24_BEP_best": e("BEP", k="best", ts=clock.t - 3 * 86400)}
    sc.LIVE["q"] = {"BEP": row()}
    for _ in range(2):
        sc.run_alerts("live", {"results": []})
    assert len(own) == len(chan) == 1 and own[0].count("SPRZEDAJ") == 1 and "SPRZEDAJ" in chan[0]
    sc.LIVE["q"] = None


def test_wybicie_poza_sesja(sc):
    """Szczyt z 20 i 55 sesji liczony razem z ostatnią sesją; bez jej szczytu nie ogłaszamy wybicia."""
    days = pd.bdate_range(end="2026-12-28", periods=60)
    high = [10.0] * 60
    high[10], high[50] = 14.0, 12.0                               # 55 sesji: 14, 20 sesji: 12
    df = pd.DataFrame({"High": high}, index=days)
    brk = lambda price, ref="2026-12-28", **kw: sc.ext_breakout(df, dict(ref_date=ref, pm_price=price, **kw))
    assert [brk(p)["brk"] for p in (11.9, 12.5, 14.5)] == [0, 20, 55] and brk(12.5)["hi20"] == 12 and brk(12.5)["hi55"] == 14
    # po zamknięciu 29.12 dzienne świece kończą się na 28.12: szczyt dzisiejszej sesji ze świec 5-min
    assert brk(12.5, "2026-12-29", reg_high=13.0)["brk"] == 0 and brk(13.5, "2026-12-29", reg_high=13.0)["brk"] == 20
    assert brk(20, "2026-12-29") == {} and sc.ext_breakout(df.iloc[-10:], {"ref_date": "2026-12-28", "pm_price": 20}) == {}


def test_sygnal_poza_sesja_kupuje_po_cenie_z_tej_chwili(sc, db, clock, monkeypatch):
    """Po sesji da się kupić od razu: wiadomość i symulator biorą cenę spoza sesji, a nie zamknięcie."""
    clock.set(2026, 12, 29, 16, 30)
    quote = {"symbol": "AAA", "regularMarketPrice": 20.0, "regularMarketTime": clock.t - 1800, "postMarketPrice": 21.0, "postMarketTime": clock.t - 60}
    asked = []
    monkeypatch.setattr(sc, "yahoo_quotes", lambda syms: asked.append(tuple(syms)) or [quote])
    r, old = dict(REC, score=75.0, atr=1.0), dict(REC, ticker="BBB", score=75.0, atr=1.0)
    want = sc.off_mark("full", {"results": [r, old]})
    assert asked == [("AAA", "BBB")] and want == [r, old] and (r["off"], r["off_ref"]) == (21.0, 20.0) and old["off_none"]
    assert "na zamknięciu 20.00 $, +5.0%" in sc.off_note(r) and "kupi na otwarciu" in sc.off_note(old)
    sc.signals_add(["new:AAA", "new:BBB"], [r, old], 70)
    a, b = (next(e for e in sc.signals().values() if e["t"] == t) for t in ("AAA", "BBB"))
    assert (a["p"], a["stop"], a["xh"], a["o"]) == (21.0, 19.0, 1, 0) and (b["p"], b.get("xh"), b["o"]) == (20.0, None, 1)
    # zamknięcie dnia sygnału było przed kupnem, więc nawet pod stopem nie sprzedaje
    df = pd.DataFrame({"Open": [20.0, 18.0], "High": [20.5, 18.5], "Low": [19.0, 17.5], "Close": [18.5, 18.0]}, index=pd.to_datetime(["2026-12-28", "2026-12-29"]))
    assert sc.sim_eval(a, df)["sim"]["st"] == "open" and "b" not in a["sim"]
    quote["postMarketTime"] = clock.t - 7200                       # cena sprzed dwóch godzin to nie jest cena z tej chwili
    assert sc.off_quotes(["AAA"]) == {}
    clock.set(2026, 12, 29, 11, 0)                                 # w sesji nic się nie zmienia
    assert sc.off_mark("quick", {"results": [dict(r)]}) == []


def test_o_spolce_z_trwajacym_sygnalem_nie_piszemy_drugi_raz(sc, clock):
    clock.set(2026, 12, 30, 10, 0)
    sig = lambda t, **kw: dict({"t": t, "k": "ok", "ts": clock.t - 86400}, **kw)
    sc.SIGS["rows"] = {"1": sig("AAA"), "2": sig("BBB", k="buzz"), "3": sig("CCC", sim={"xd": "2026-12-29"}),
                       "4": sig("DDD", end=1), "5": sig("EEE", ts=clock.t - 20 * 86400)}
    held = sc.held_signals()
    assert held == {"AAA": True, "BBB": False}                    # sprzedana, zakończona i stara mogą przyjść znowu
    keys = ["sell:AAA", "new:AAA", "moment:best:AAA", "buzz:BBB", "new:BBB", "moment:ok:BBB", "new:CCC", "pm:pre:AAA", "moment:ok:FFF", "moment:best:FFF"]
    got = [k for k, _ in sc.one_per_company([(k, "") for k in keys], held, set())]
    assert got == ["sell:AAA", "moment:ok:BBB", "new:CCC", "moment:best:FFF"]     # po „Głośno” sygnał kupna idzie; w wiadomości spółka raz
    assert [k for k, _ in sc.one_per_company([("pm:pre:AAA", ""), ("new:AAA", "")], held, {"AAA"})] == ["pm:pre:AAA"]     # ruch ★ zostaje
    now = sc.now_eastern().date()
    assert sc.channel_held({}, held, now)["AAA"] == [now.isoformat(), True]                  # pierwszy raz: z sygnałów
    st = {"held": {"AAA": ["2026-12-28", True], "CCC": ["2026-12-28", True], "OLD": ["2026-12-01", True]}}
    assert list(sc.channel_held(st, held, now)) == ["AAA"]                                    # sprzedana i dawna wypadają


def test_duze_pobieranie_cen_idzie_w_trzech_porcjach(sc, monkeypatch):
    import yfinance
    log = []
    monkeypatch.setattr(yfinance, "download", lambda part, **kw: log.append(len(part)) or pd.DataFrame())
    monkeypatch.setattr(sc.time, "sleep", lambda s: log.append("przerwa") if s == sc.PRICE_PART_PAUSE else None)
    monkeypatch.setattr(sc, "fill_missing_sessions", lambda out, drop: [])
    tick = [f"T{i}" for i in range(5338)]
    sc.download_prices(tick, track=False, parts=sc.PRICE_PARTS)
    assert log.count("przerwa") == 2 and sum(x for x in log if x != "przerwa") == 5338
    a, b = (i for i, x in enumerate(log) if x == "przerwa")
    assert [sum(log[:a]), sum(log[a + 1:b]), sum(log[b + 1:])] == [1800, 1800, 1738]
    log.clear()
    sc.download_prices(tick, track=False)
    assert "przerwa" not in log


def test_w_sesji_po_odmowie_yahoo_piec_minut_ciszy(sc, clock, monkeypatch):
    asked, ok = [], [False]
    body = lambda: {"quoteResponse": {"result": [{"symbol": "AAPL"}]}} if ok[0] else {"finance": {"error": "Unauthorized"}}
    monkeypatch.setattr(sc, "yahoo_get", lambda url, params: asked.append(clock.t) or types.SimpleNamespace(json=body))
    monkeypatch.setitem(sc.YSES, "rest", 0.0), monkeypatch.setitem(sc.YSES, "fail", 0)
    clock.set(2026, 12, 30, 11, 0)
    with pytest.raises(KeyError):
        sc.yahoo_quotes(["AAPL"])
    ok[0] = True
    for _ in range(4):                                             # cztery kolejne minuty: ani jednego zapytania
        clock.advance(60)
        with pytest.raises(sc.YahooRest):
            sc.yahoo_quotes(["AAPL"])
    assert len(asked) == 1 and sc.YSES["fail"] == 1
    clock.advance(61)
    assert sc.yahoo_quotes(["AAPL"]) == [{"symbol": "AAPL"}] and len(asked) == 2
    ok[0] = False
    clock.set(2026, 12, 30, 16, 20)                                # wieczorny skan i ceny poza sesją mają własne przerwy
    for _ in range(2):
        with pytest.raises(KeyError):
            sc.yahoo_quotes(["AAPL"])
    assert len(asked) == 4
