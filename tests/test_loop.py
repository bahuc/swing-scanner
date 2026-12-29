"""Pętla GitHub Actions: limity czasu, kolejna tura, wieczorny pełny skan."""
import argparse

import pytest


@pytest.fixture
def loop(sc, db, clock, monkeypatch, tmp_path):
    runs = []

    def start(*when, minutes=330, scan_seconds=40, on_scan=None):
        clock.set(*when)
        (tmp_path / ".continue").unlink(missing_ok=True)          # każde uruchomienie na GitHubie zaczyna z pustym folderem

        def scan(a, out, today):
            runs.append((a.mode, clock.now().strftime("%H:%M")))
            clock.advance(scan_seconds)
            if on_scan:
                on_scan(a.mode)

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


def test_noc_co_15_min_i_nastepna_tura(loop):          # 28.12.2026: w nocy skaner ruszał co 27–66 minut, bo czekał na harmonogram GitHuba
    runs, cont = loop(2026, 12, 23, 1, 0, 0, minutes=60)
    assert runs == [("ext", "01:00"), ("ext", "01:15"), ("ext", "01:30"), ("ext", "01:45")] and cont
    runs.clear()
    runs, cont = loop(2026, 12, 23, 1, 0, 0)          # z nocy przechodzi w premarket bez przerwy
    assert ("ext", "03:45") in runs and ("ext", "04:00") in runs and cont


def test_przerwa_przed_noca_czeka_na_sesje_nocna(loop, db):
    db.put("swing/meta", {"last_bar": "2026-12-22"})
    runs, _ = loop(2026, 12, 22, 20, 10, 0, minutes=120)
    assert runs[0] == ("ext", "21:00") and runs[1] == ("ext", "21:15")
    runs.clear()
    assert loop(2026, 12, 27, 20, 50, 0, minutes=30)[0] == [("ext", "21:00"), ("ext", "21:15")]          # niedziela
    runs.clear()
    assert loop(2026, 12, 25, 20, 10, 0) == ([], False)                                   # piątek i święto: koniec
    assert loop(2026, 12, 31, 20, 10, 0) == ([], False)                                   # przed Nowym Rokiem nocy nie ma


def test_blad_w_nocy_nie_konczy_petli(loop, sc, monkeypatch, clock, tmp_path):
    clock.set(2026, 12, 23, 1, 0, 0)
    calls = []

    def boom(a, out, today):
        calls.append(1)
        raise RuntimeError("Yahoo")

    monkeypatch.setattr(sc, "run_scan_once", boom)
    sc.run_loop(argparse.Namespace(loop_minutes=30, mode="auto"), tmp_path)
    assert len(calls) > 2 and (tmp_path / ".continue").exists()


def test_weekend_bez_skanu_ale_terminal_i_reddit(loop, sc, monkeypatch):
    done = []
    monkeypatch.setattr(sc, "term_safe", lambda m: done.append(("terminal", m)))
    monkeypatch.setattr(sc, "buzz_safe", lambda m, *a, **k: done.append(("reddit", m)))
    assert loop(2026, 12, 26, 12, 0, 0) == ([], False)
    assert done == [("terminal", "closed"), ("reddit", "closed")]


def test_po_sesji_pelny_skan_raz_dziennie(loop, db):
    db.put("swing/meta", {"last_bar": "2026-12-22"})
    runs, cont = loop(2026, 12, 23, 16, 30, 0)
    assert runs == [("full", "16:30")] and cont                       # po pełnym skanie od razu następna tura z cenami po sesji
    assert db.get("swing/full_try") == "2026-12-23"
    runs.clear()
    again = loop(2026, 12, 23, 17, 0, 0)[0]                           # druga próba tego dnia już nie, same ceny co 15 min
    assert again[:3] == [("ext", "17:00"), ("ext", "17:15"), ("ext", "17:30")] and {k for k, _ in again} == {"ext"}


def test_poranny_reczny_pelny_skan_nie_blokuje_wieczornego(loop, db):   # błąd naprawiony w v12.1
    db.put("swing/last_full", "2026-12-23")
    db.put("swing/meta", {"last_bar": "2026-12-22"})
    assert loop(2026, 12, 23, 16, 30, 0)[0] == [("full", "16:30")]


def test_pelny_skan_zbedny_gdy_dane_z_dzisiaj_juz_sa(loop, db):
    db.put("swing/meta", {"last_bar": "2026-12-23"})
    runs = loop(2026, 12, 23, 16, 30, 0)[0]
    assert runs[0] == ("ext", "16:30") and {k for k, _ in runs} == {"ext"}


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
    assert [k for k, _ in after] == ["ext", "full"] and after[0][1].startswith(ext) and after[1][1] == full and cont


def test_po_zamknieciu_bez_czasu_na_pelny_skan_rusza_nastepna_tura(loop, db):
    db.put("swing/meta", {"last_bar": "2026-12-22"})
    runs, cont = loop(2026, 12, 23, 15, 50, 0, minutes=30)
    assert cont and [k for k, _ in runs if k == "full"] == []


def test_awaryjny_skan_gdy_wieczorny_sie_wywroci(loop, db):
    db.put("swing/meta", {"last_bar": "2026-12-22"})

    def boom(mode):
        if mode == "full":
            raise RuntimeError("Yahoo nie odpowiada")

    runs = loop(2026, 12, 23, 16, 15, 30, on_scan=boom)[0]
    full = [t for m, t in runs if m == "full"]
    assert len(full) == 3 and db.get("swing/full_state")["n"] == 3 and not db.get("swing/full_state")["done"]          # trzy próby co pół godziny i koniec
    a, b = (int(x[:2]) * 60 + int(x[3:]) for x in full[:2])
    assert b - a >= 30
    runs.clear()
    assert [m for m, _ in loop(2026, 12, 23, 19, 0, 0, on_scan=boom)[0] if m == "full"] == []                         # następne uruchomienie też pamięta limit


def test_awaryjny_skan_gdy_yahoo_odmowilo_czesci_danych(loop, sc, db, monkeypatch):
    db.put("swing/meta", {"last_bar": "2026-12-22"})
    monkeypatch.setitem(sc.YSES, "fail", 0)

    def refused(mode):
        if mode == "full":
            sc.YSES["fail"] += 1
            db.put("swing/meta", {"last_bar": "2026-12-23"})

    runs = loop(2026, 12, 23, 16, 30, 0, on_scan=refused)[0]
    assert runs == [("full", "16:30")] and db.get("swing/full_state")["gap"]
    runs.clear()
    assert {m for m, _ in loop(2026, 12, 23, 16, 40, 0, minutes=10)[0]} == {"ext"}                                   # za wcześnie na powtórkę
    runs.clear()
    loop(2026, 12, 23, 17, 5, 0)
    assert runs[0] == ("full", "17:05") and db.get("swing/full_state") == {"d": "2026-12-23", "n": 2, "ts": db.get("swing/full_state")["ts"], "done": True, "gap": False}
    runs.clear()
    assert [m for m, _ in loop(2026, 12, 23, 18, 0, 0)[0] if m == "full"] == []                                         # komplet: koniec powtórek


def test_po_tysiacach_cen_przerwa_przed_yahoo(sc, monkeypatch):
    """28 i 29.12: Yahoo odmawiało klucza zaraz po pobraniu 5 tys. cen. Duży skan czeka, mały nie; sama próba nie zleca awaryjnego skanu."""
    waits, answers = [], []

    def quotes(syms):
        ok = answers.pop(0)
        if not ok:
            sc.YSES["fail"] += 1
            raise KeyError("quoteResponse")
        return []

    monkeypatch.setattr(sc, "yahoo_quotes", quotes)
    monkeypatch.setattr(sc.time, "sleep", waits.append)
    monkeypatch.setitem(sc.YSES, "fail", 3)
    for n, ans, expect in ((200, [False], []), (3000, [True], [120]), (3000, [False, True], [120, 240]), (3000, [False, False], [120, 240])):
        waits.clear()
        answers[:] = ans
        sc.yahoo_settle(n)
        assert waits == expect and not answers and sc.YSES["fail"] == 3
