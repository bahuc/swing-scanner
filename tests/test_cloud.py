"""Zapis do bazy, synchronizacja, alerty Telegram i spójność plików w repo."""
import types
import sys
import argparse
import json
import re

import pandas as pd
import pytest

from conftest import ROOT, bars, newest_scanner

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
    assert db.puts == ["/swing/live", "/swing/latest", "/swing/meta"]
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
    r = {"ticker": "AAA", "gap": 0.05, "pm_price": 21, "prev_close": 20, "pm_dollar": 2e5, "pm_vol_ratio": 0.06}
    assert alerts(sc, "ext", [r], session="pre") == []
    assert alerts(sc, "ext", [r], watch=["AAA"], session="pre") == ["pm:pre:AAA"]
    assert alerts(sc, "ext", [dict(r, gap=0.09)], session="after") == ["pmnew:after:AAA"]
    assert alerts(sc, "ext", [dict(r, pm_dollar=9e4)], watch=["AAA"], session="pre") == []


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
    assert set(rows) == {"ABCD", "BIGG", "NOW"}                                         # bez ETF-ów i pojedynczych wpisów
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


GOOD = dict(REC, score=60.0, atr=1.0, moment="ok", moment_why="wybicie", sma50_dist=0.1, mf=0, spark_close=[18, 18.5, 19, 19, 19.5, 20],
            turtle={"st": "s1", "s1_last": "loss", "hi20": 20.1, "hi55": 25, "prior20": 19.8, "n": 1.0})


def test_alert_dobry_czas_ze_stopem(sc, clock):
    clock.set(2026, 12, 23, 11, 0)
    f = lambda **ch: sc.moment_alerts([dict(GOOD, **ch)], set())
    key, text = f()[0]
    assert key == "moment:ok:AAA" and "stop 18.00 (−10.0%) · na 1000 $: 50 akcji, strata na stopie ok. 100 $" in text
    assert f(moment="dip", score=20)[0][0] == "moment:dip:AAA" and f(score=49.0) == [] and f(moment="far") == []
    live = lambda p, **k: {"p": p, "prev": 20, "hi": p, "ts": clock.t, **k}
    assert "cena 20.40" in f(live=live(20.4))[0][1]                                       # wybicie na żywo, cena blisko
    assert f(live=live(21.5)) == [] and f(live=live(26.0)) == []                         # uciekła / za późno
    assert f(live=live(20.4), earnings_days=3) == []
    assert "brak sensownego" in sc.plan_text(1.0, 0.6) and "0.5 akcji" in sc.plan_text(2000, 50)
    assert [k for k, _ in sc.moment_alerts([dict(GOOD, score=10.0)], {"AAA"})] == ["moment:ok:AAA"]


def test_alerty_glosno(sc):
    b = {"ticker": "NUAI", "m": 6, "prev": 1, "small": 1, "k": "squeeze", "risk": 0, "short": 0.29, "price": 5.11, "live": {"p": 5.7, "chg": 0.118}, "tags": [["kontrakt / umowa", 0]]}
    key, text = sc.buzz_alerts([b])[0]
    assert key == "buzz:NUAI" and "możliwy squeeze · cena 5.7 (dziś +11.8%)" in text and "na krótko 29%" in text and "kontrakt" in text
    for ch in ({"k": "pump"}, {"small": 0}, {"word": 1}, {"risk": 2}, {"k": None}):
        assert sc.buzz_alerts([dict(b, **ch)]) == []


def test_alerty_nie_powtarzaja_sie_i_maja_limit(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 21, 11, 0)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    db.put("private/tg_chat", "77")
    sent = []
    monkeypatch.setattr(sc, "tg_send", lambda text, silent=False: sent.append(text) or True)
    recs = {"results": [dict(GOOD, ticker=t) for t in ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG")]}
    sc.run_alerts("live", recs)
    assert sent[0].count("dobry czas") == 5 and "jeszcze 2 na stronie" in sent[0]
    clock.advance(24 * 3600)
    sc.run_alerts("live", recs)
    assert len(sent) == 1
    clock.advance(6 * 24 * 3600)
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
