"""Historia sygnałów Żółwia i Mojego filtra (v13)."""
import pytest

from conftest import daily

FLAT = [100.0] * 30


def sim(sc, after, broke=0, entry=102.0, opens=None):
    """Sygnał w dniu nr 29 (N=2, stop = wejście − 4); 'after' to zamknięcia kolejnych sesji."""
    df = daily(FLAT + after)
    if opens:
        for i, o in opens.items():
            df.iloc[30 + i, df.columns.get_loc("Open")] = o
    if broke:                                      # wybicie w dniu sygnału: kupno po cenie otwarcia równej entry
        df.iloc[29, df.columns.get_loc("Open")] = entry
    d = df.index[29].date().isoformat()
    return sc._sim_turtle(df, {"d": d, "sys": "S1", "n": 2.0, "entry": entry, "broke": broke}), df


def test_czeka_potem_wygasa(sc):
    r, _ = sim(sc, [100.0] * 3)
    assert r["st"] == "pending" and r["to_entry"] == pytest.approx(0.02) and "fill" not in r
    assert sim(sc, [100.0] * 10)[0]["st"] == "nofill"


def test_wejscie_i_otwarta_pozycja(sc):
    r, df = sim(sc, [100.0, 103.0, 106.0], opens={1: 101.0})
    assert (r["st"], r["fill"], r["stop0"], r["now"]) == ("open", 102.0, 98.0, 106.0)
    assert r["fill_d"] == df.index[31].date().isoformat()
    assert r["R"] == 1.0 and r["pct"] == pytest.approx(4 / 102, abs=1e-4) and r["mfe"] == pytest.approx(5 / 102, abs=1e-4)


def test_wejscie_z_luka_w_gore_po_cenie_otwarcia(sc):
    assert sim(sc, [105.0])[0]["fill"] == 105.0


def test_stop(sc):
    r, _ = sim(sc, [98.5], broke=1, opens={0: 100.0})
    assert (r["st"], r["exit"], r["R"]) == ("stop", 98.0, -1.0)


def test_stop_z_luka_w_dol_pokazuje_prawdziwa_strate(sc):
    r, _ = sim(sc, [90.0], broke=1)
    assert (r["st"], r["exit"], r["R"]) == ("stop", 90.0, -3.0)


def test_wyjscie_na_minimum_z_zyskiem(sc):
    r, _ = sim(sc, [102 + 2.0 * i for i in range(15)] + [105.0], broke=1)
    assert r["st"] == "exit" and r["R"] > 0 and r["exit"] > r["fill"]


def test_moj_filtr_od_dnia_wejscia(sc):
    df = daily([100.0, 100.0, 110.0, 105.0])
    p = sc._perf_full(df, df.index[1].date().isoformat())
    assert (p["p0"], p["ret"], p["days"], p["mfe"], p["mae"]) == (100.0, 0.05, 2, 0.11, 0.04)
    assert sc._perf_full(df, "2027-01-01") is None
