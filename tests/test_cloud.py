"""Zapis do bazy, synchronizacja, alerty Telegram i spójność plików w repo."""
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
