"""Pętla GitHub Actions: limity czasu, kolejna tura, wieczorny pełny skan."""
import argparse

import pytest


@pytest.fixture
def loop(sc, db, clock, monkeypatch, tmp_path):
    runs = []

    def start(*when, minutes=330, scan_seconds=40):
        clock.set(*when)

        def scan(a, out, today):
            runs.append((a.mode, clock.now().strftime("%H:%M")))
            clock.advance(scan_seconds)

        def live(a):
            runs.append(("live", clock.now().strftime("%H:%M")))
            clock.advance(10)
            return True

        monkeypatch.setattr(sc, "run_scan_once", scan)
        monkeypatch.setattr(sc, "live_refresh", live)
        sc.run_loop(argparse.Namespace(loop_minutes=minutes, mode="auto"), tmp_path)
        return runs, (tmp_path / ".continue").exists()

    return start


def test_regresja_23_12_koniec_limitu_w_sesji_zamawia_nastepna_ture(loop):
    # 23.12.2026: start 9:16:55 UTC, koniec limitu tuż po otwarciu sesji, wyjście bez pliku .continue
    runs, cont = loop(2026, 12, 23, 4, 16, 55)
    assert cont
    assert runs[-1] == ("live", "09:44")


@pytest.mark.parametrize("second", range(0, 900, 20))
@pytest.mark.parametrize("hour", [4, 6, 9])
def test_koniec_limitu_zawsze_zamawia_nastepna_ture(loop, hour, second):
    # niezależnie od sekundy startu; limit wypada w premarkecie albo w sesji
    runs, cont = loop(2026, 12, 23, hour, 30 + second // 60, second % 60, minutes=120)
    assert runs and cont


def test_sesja_quick_co_30_min_a_ceny_co_minute(loop):
    runs, _ = loop(2026, 12, 23, 10, 0, 0, minutes=70)
    assert [t for m, t in runs if m == "quick"] == ["10:00", "10:30", "11:00"]
    assert [t for m, t in runs if m == "live"][:4] == ["10:01", "10:02", "10:03", "10:04"]
    assert len(runs) == 68


def test_wolniej_gdy_yahoo_nie_odpowiada(loop, sc, monkeypatch, clock, tmp_path):
    clock.set(2026, 12, 23, 10, 0, 0)
    times = []

    def blocked(a):
        times.append(clock.now().strftime("%H:%M"))
        sc.LIVE["ok"] = len(times) > 2                # dwie nieudane próby, potem Yahoo wraca
        return True

    monkeypatch.setattr(sc, "run_scan_once", lambda *a: None)
    monkeypatch.setattr(sc, "live_refresh", blocked)
    sc.run_loop(argparse.Namespace(loop_minutes=20, mode="auto"), tmp_path)
    assert times[:5] == ["10:01", "10:05", "10:10", "10:11", "10:12"]


def test_premarket_co_15_min(loop):
    runs, _ = loop(2026, 12, 23, 5, 0, 0, minutes=60)
    assert runs == [("ext", "05:00"), ("ext", "05:15"), ("ext", "05:30"), ("ext", "05:45")]


def test_noc_jeden_przebieg_bez_nastepnej_tury(loop):
    assert loop(2026, 12, 23, 1, 0, 0) == ([("ext", "01:00")], False)


def test_weekend_bez_skanu_ale_terminal_i_reddit(loop, sc, monkeypatch):
    done = []
    monkeypatch.setattr(sc, "term_safe", lambda m: done.append(("terminal", m)))
    monkeypatch.setattr(sc, "buzz_safe", lambda m, *a, **k: done.append(("reddit", m)))
    assert loop(2026, 12, 26, 12, 0, 0) == ([], False)
    assert done == [("terminal", "closed"), ("reddit", "closed")]


def test_po_sesji_pelny_skan_raz_dziennie(loop, db):
    db.put("swing/meta", {"last_bar": "2026-12-22"})
    runs, cont = loop(2026, 12, 23, 16, 30, 0)
    assert runs == [("full", "16:30")] and not cont
    assert db.get("swing/full_try") == "2026-12-23"
    runs.clear()
    assert loop(2026, 12, 23, 17, 0, 0)[0] == [("ext", "17:00")]      # druga próba tego dnia już nie


def test_poranny_reczny_pelny_skan_nie_blokuje_wieczornego(loop, db):   # błąd naprawiony w v12.1
    db.put("swing/last_full", "2026-12-23")
    db.put("swing/meta", {"last_bar": "2026-12-22"})
    assert loop(2026, 12, 23, 16, 30, 0)[0] == [("full", "16:30")]


def test_pelny_skan_zbedny_gdy_dane_z_dzisiaj_juz_sa(loop, db):
    db.put("swing/meta", {"last_bar": "2026-12-23"})
    assert loop(2026, 12, 23, 16, 30, 0)[0] == [("ext", "16:30")]


def test_blad_przebiegu_nie_konczy_petli_w_sesji(loop, sc, monkeypatch, clock, tmp_path):
    clock.set(2026, 12, 23, 11, 0, 0)
    calls = []

    def boom(a, out, today):
        calls.append(1)
        raise RuntimeError("Yahoo")

    monkeypatch.setattr(sc, "run_scan_once", boom)
    sc.run_loop(argparse.Namespace(loop_minutes=30, mode="auto"), tmp_path)
    assert len(calls) > 1 and (tmp_path / ".continue").exists()


def test_pelny_skan_po_skroconej_sesji(loop, db):
    db.put("swing/meta", {"last_bar": "2026-12-23"})
    assert loop(2026, 12, 24, 13, 20, 0)[0] == [("full", "13:20")]


@pytest.mark.parametrize("day, start, ext, full", [(23, (15, 50), "16:0", "16:15"), (24, (12, 50), "13:0", "13:15")])
def test_po_zamknieciu_sesji_petla_czeka_na_pelny_skan(loop, db, day, start, ext, full):   # błąd z 23.12: skan zależał od harmonogramu
    db.put("swing/meta", {"last_bar": "2026-12-22"})
    runs, cont = loop(2026, 12, day, *start, 0)
    after = [x for x in runs if x[0] in ("ext", "full")]
    assert [k for k, _ in after] == ["ext", "full"] and after[0][1].startswith(ext) and after[1][1] == full and not cont


def test_po_zamknieciu_bez_czasu_na_pelny_skan_rusza_nastepna_tura(loop, db):
    db.put("swing/meta", {"last_bar": "2026-12-22"})
    runs, cont = loop(2026, 12, 23, 15, 50, 0, minutes=30)
    assert cont and [k for k, _ in runs if k == "full"] == []
