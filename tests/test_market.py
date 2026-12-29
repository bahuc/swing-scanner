"""Sesje, wskaźniki, Żółw, Mój filtr, ceny na żywo i poza sesją."""
import types
import sys
import datetime as dt

import pandas as pd
import pytest

from conftest import ET, bars, daily


@pytest.mark.parametrize("when, expected", [
    ((2026, 12, 23, 3, 59), "night"), ((2026, 12, 23, 4, 0), "pre"), ((2026, 12, 23, 9, 29), "pre"),
    ((2026, 12, 23, 9, 30), "regular"), ((2026, 12, 23, 15, 59), "regular"), ((2026, 12, 23, 16, 0), "after"),
    ((2026, 12, 23, 20, 0), "closed"), ((2026, 12, 23, 21, 0), "night"),
    ((2026, 12, 24, 21, 0), "closed"), ((2026, 12, 25, 11, 0), "closed"),        # Boże Narodzenie
    ((2026, 12, 24, 12, 59), "regular"), ((2026, 12, 24, 13, 0), "after"),       # Wigilia: sesja do 13:00
    ((2026, 12, 24, 17, 0), "closed"),
    ((2026, 12, 18, 21, 30), "closed"), ((2026, 12, 19, 12, 0), "closed"),       # piątek wieczór, sobota
    ((2026, 12, 20, 20, 59), "closed"), ((2026, 12, 20, 21, 0), "night"),        # niedziela
])
def test_sesje(sc, when, expected):
    assert sc.us_session(dt.datetime(*when, tzinfo=ET)) == expected


def test_vol_frac_rosnie_do_jednosci(sc):
    xs = [sc.vol_frac(m) for m in range(0, 391, 5)]
    assert xs == sorted(xs) and xs[-1] == 1.0
    assert sc.vol_frac(60) == pytest.approx(0.21)


def test_wagi_sumuja_sie_do_jednosci(sc):
    assert sum(sc.WEIGHTS.values()) == pytest.approx(1)


def test_metryki_wolumenu(sc):
    m = sc.tech_metrics(daily([50.0] * 80, [1e6] * 77 + [3e6] * 3))
    assert m["vol_ratio_3d"] == pytest.approx(3) and m["days_vol_up"] == 3
    assert m["avg_dollar_vol"] == pytest.approx(50 * (17 * 1e6 + 3 * 3e6) / 20)


def test_za_krotka_historia(sc):
    assert sc.tech_metrics(daily([50.0] * 59)) is None


@pytest.mark.parametrize("last, status", [(100.0, "none"), (100.9, "near"), (102.0, "s1"), (111.0, "s2")])
def test_zolw_status(sc, last, status):
    # szczyt 110 sprzed ok. 40 sesji, potem płasko 100 z maksimum 101
    closes = [100.0] * 40 + [109.0] + [100.0] * 39 + [last]
    df = daily(closes)
    df.loc[df.index[41]:df.index[-2], "High"] = 101.6
    df.iloc[-1, df.columns.get_loc("High")] = max(last, 100.5)
    t = sc.turtle_info(df)
    assert t["prior20"] == pytest.approx(101.6) and t["prior55"] == pytest.approx(110)
    assert t["st"] == status


def test_zolw_n_przy_stalym_zakresie(sc):
    assert sc.turtle_info(daily([100.0] * 80))["n"] == pytest.approx(2)


def test_zolw_poprzednie_wybicie_w_dol_tez_sie_liczy(sc):
    """Trend w dół zakończony odbiciem: poprzednie wybicie S1 było w dół i dało zysk, więc wybicie w górę się pomija."""
    down = [100.0] * 40 + [100 - 2 * i for i in range(1, 21)] + [60 + 4 * i for i in range(1, 13)]
    t = sc.turtle_info(daily(down))
    assert t["st"] in ("s1", "s2") and t["s1_last"] == "win"
    up = [100.0] * 40 + [100 + 2 * i for i in range(1, 21)] + [140 - 4 * i for i in range(1, 13)]
    assert sc.turtle_info(daily(up))["s1_last"] == "win"                       # zyskowne wybicie w górę jak dotąd
    assert sc.turtle_info(daily([100.0] * 60))["s1_last"] is None


def test_zolw_n_jak_w_oryginale(sc):
    df = daily([50 + (i * 7 % 11) / 3 for i in range(70)])
    h, lo, c = (df[k].tolist() for k in ("High", "Low", "Close"))
    tr = [h[0] - lo[0]] + [max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])) for i in range(1, 70)]
    n = sum(tr[:20]) / 20
    for x in tr[20:]:
        n = (19 * n + x) / 20
    assert sc.turtle_info(df)["n"] == pytest.approx(n)


@pytest.mark.parametrize("opened, fill", [(100.5, 101.0), (102.0, 102.0)])
def test_historia_zolwia_wejscie_na_poziomie_wybicia(sc, opened, fill):
    """Wejście to poziom wybicia (albo otwarcie przy luce), a nie szczyt dnia; stare zapisy z błędną ceną też się poprawiają."""
    df = daily([100.0] * 60 + [103.0, 104.0])
    df["High"], df["Low"] = df["Close"] + 1, df["Close"] - 1
    df.iloc[60, df.columns.get_loc("Open")], df.iloc[60, df.columns.get_loc("High")] = opened, 106.0
    sim = sc._sim_turtle(df, {"d": df.index[60].date().isoformat(), "sys": "S2", "n": 2.0, "entry": 106.0, "broke": 1})
    assert (sim["st"], sim["fill"], sim["stop0"], sim["pct"]) == ("open", fill, fill - 4, round(104 / fill - 1, 4))
    t = sc.turtle_info(df.iloc[:61])
    tp = sc.turtle_plan_from({"turtle": t, "price": 103.0}, "2026-01-01")
    assert (tp["sys"], tp["broke"], tp["entry"], tp["lvl"]) == ("S2", 1, 101.0, 101.0)


def test_moj_filtr(sc):
    ok = {"price": 20.0, "avg_vol20": 1e6, "avg_dollar_vol": 2e7, "vol_ratio_1d": 1.5, "vol_last": 1.5e6}
    sc.EXCH.update(AAA="NASDAQ", BBB="NYSE American")
    assert sc.my_filter_ok("AAA", ok)
    assert not sc.my_filter_ok("BBB", ok)
    for k, v in dict(price=5.0, avg_vol20=5e5, avg_dollar_vol=1e7, vol_ratio_1d=1.49, vol_last=5e5).items():
        assert not sc.my_filter_ok("AAA", {**ok, k: v}), k


INTRADAY = [("2026-12-22 15:50", 99, 500), ("2026-12-22 15:55", 100, 500), ("2026-12-22 16:30", 104, 200),
            ("2026-12-23 08:00", 110, 300), ("2026-12-23 09:30", 112, 400_000), ("2026-12-23 10:25", 115, 600_000)]


def test_poza_sesja_liczona_od_zamkniecia(sc):
    m = sc.ext_metrics(bars(INTRADAY[:4]), "pre", dt.date(2026, 12, 23))
    assert (m["ref_close"], m["pm_price"], m["pm_vol"]) == (100, 110, 500)
    assert m["ses"]["after"]["v"] == 200 and m["ses"]["pre"]["p"] == 110


def test_poza_sesja_caly_rynek(sc, clock, monkeypatch):
    clock.set(2026, 12, 23, 8, 30)
    at = lambda d, h, m: pd.Timestamp(2026, 12, d, h, m, tz="America/New_York").timestamp()
    Q = lambda t, chg, **o: dict({"symbol": t, "regularMarketPrice": 100.0, "regularMarketTime": at(22, 16, 0), "averageDailyVolume3Month": 1e6,
                                  "preMarketPrice": 100 * (1 + chg), "preMarketTime": at(23, 8, 25), "longName": t + " Inc"}, **o)
    data = [Q("AAA", .12), Q("BBB", -.08, overnightMarketPrice=95.0, overnightMarketTime=at(23, 2, 0)), Q("SMALL", .5, averageDailyVolume3Month=100),
            Q("FLAT", .001), Q("OWN", .01, averageDailyVolume3Month=100), Q("OLD", .3, preMarketTime=at(22, 9, 0))]                       # OLD: cena sprzed ostatniej sesji
    monkeypatch.setattr(sc, "yahoo_quotes", lambda syms: [x for x in data if x["symbol"] in syms])
    monkeypatch.setattr(sc, "load_prev_latest", lambda: {"results": [{"ticker": "FLAT", "name": "Flat", "score": 50}]})
    monkeypatch.setattr(sc, "signals", lambda: {"x": {"t": "OWN", "end": 1, "sim": {"st": "stop"}}})
    days = pd.bdate_range("2026-10-01", "2026-12-22")
    got = []
    monkeypatch.setattr(sc, "download_prices", lambda ts, **k: got.extend(ts) or {t: pd.DataFrame({c: 100.0 for c in ("Open", "High", "Low", "Close")} | {"Volume": 1e6}, index=days) for t in ts})
    monkeypatch.setattr(sc, "yf_download_intraday", lambda part, period="5d": pd.concat({"AAA": bars(
        [("2026-12-22 15:55", 99, 500), ("2026-12-23 08:00", 110, 0)])}, axis=1))
    sc.EXCH.update({x["symbol"]: "NYSE" for x in data})
    a = types.SimpleNamespace(no_social=True, tickers=None, min_price=2.0, min_dollar_vol=3e6)
    p, _ = sc.run_premarket(a, None, "2026-12-23")
    rows = {r["ticker"]: r for r in p["results"]}
    assert set(got) == {"AAA", "BBB", "FLAT"} and list(rows)[:2] == ["AAA", "BBB"] and p["universe"] == 3 and (p["with_premarket"], p["move_min"]) == (2, .015)          # FLAT stoi w miejscu
    r = rows["AAA"]
    assert (r["prev_close"], r["pm_price"], r["gap"], r["pm_dollar"], r["wide"]) == (100, 112, 0.12, None, 1) and "mały obrót" not in r["flags"]
    b = rows["BBB"]
    assert b["gap"] == -0.08 and b["ses"]["night"]["chg"] == -0.05 and b["bars"] == 0 and rows["FLAT"]["wide"] == 0
    assert "ok (1" in sc.SOURCE_STATUS["yahoo_noc"]
    xq = sc.EXTRA["extq"]                                                                    # ceny do wszystkich zakładek: płynny rynek i nasze listy
    assert set(xq) == {"AAA", "BBB", "FLAT", "OWN"} and xq["BBB"] == {"p": 92.0, "r": 100.0, "t": int(at(23, 8, 25)), "n": -0.05, "e": -0.08}
    big = dict(r, pm_dollar=1e6, pm_vol_ratio=.2)                                              # na Telegram: bez zmian
    assert sc.build_alerts("ext", {"results": [big]}, None, 70, 0.04, set(), {}) == []
    assert len(sc.build_alerts("ext", {"results": [dict(big, wide=0, cond=dict(big["cond"], send=True))]}, None, 70, 0.04, set(), {})) == 1
    assert big["cond"]["send"] is False and len(big["cond"]["no"]) == 7                       # spoza listy skanera: brak punktów
    monkeypatch.setattr(sc, "yahoo_quotes", lambda syms: 1 / 0)                               # awaria: zostaje dotychczasowa lista
    assert [r["ticker"] for r in sc.run_premarket(a, None, "2026-12-23")[0]["results"]] == []
    assert sc.SOURCE_STATUS["yahoo_caly_rynek"] == "brak"


def test_ceny_na_zywo_i_filtr_live(sc, clock, monkeypatch):
    clock.set(2026, 12, 23, 10, 30)
    monkeypatch.setattr(sc, "yf_download_intraday", lambda part, period="5d": pd.concat({"AAA": bars(INTRADAY)}, axis=1))
    q = sc.live_quotes(["AAA"])
    assert (q["AAA"]["p"], q["AAA"]["prev"], q["AAA"]["vol"]) == (115, 100, 1_000_000)
    rec = {"ticker": "AAA", "exch": "NYSE", "avg_vol": 2_000_000, "avg_dollar_vol": 2e8}
    gone = {"ticker": "ZZZ", "live": {"p": 1}, "mf_live": 1}
    sc.apply_live([rec, gone], q)
    assert rec["live"]["chg"] == pytest.approx(0.15) and rec["live"]["open"] == q["AAA"]["open"] > 0          # strona liczy od otwarcia wynik typów i luki
    assert rec["live"]["rvol"] == pytest.approx(1e6 / (2e6 * 0.21), abs=0.01) and rec["mf_live"] == 1
    assert "live" not in gone and gone["mf_live"] is None


def test_skrocona_sesja_wolumen_i_poprzednie_zamkniecie(sc, clock, monkeypatch):
    rows = [("2026-12-23 15:55", 100, 1), ("2026-12-24 12:55", 105, 900_000), ("2026-12-24 14:00", 150, 7)]
    monkeypatch.setattr(sc, "yf_download_intraday", lambda part, period="5d": pd.concat({"AAA": bars(rows)}, axis=1))
    clock.set(2026, 12, 24, 13, 0)
    q = sc.live_quotes(["AAA"])                                   # transakcje po 13:00 to już after-hours
    assert (q["AAA"]["p"], q["AAA"]["vol"]) == (105, 900_000)
    rec = {"ticker": "AAA", "exch": "NYSE", "avg_vol": 900_000, "avg_dollar_vol": 9e7}
    assert sc.apply_live([rec], q)[0]["live"]["rvol"] == 1.0      # koniec sesji = cały dzień wolumenu
    rows.append(("2026-12-28 09:30", 110, 5))
    clock.set(2026, 12, 28, 9, 40)
    assert sc.live_quotes(["AAA"])["AAA"]["prev"] == 105


def test_swieca_dzienna_kompletna_po_skroconej_sesji(sc, clock):
    clock.set(2026, 12, 24, 13, 5)
    assert sc.session_in_progress()
    clock.set(2026, 12, 24, 13, 10)
    assert not sc.session_in_progress()


def test_daty_wynikow(sc, clock, monkeypatch):
    clock.set(2026, 12, 23, 23, 30)                       # w Nowym Jorku nadal 23.12, w UTC już 24.12
    D, asked = dt.date, []
    cal = {"AAA": [D(2026, 12, 23), D(2026, 12, 28)], "BBB": [D(2026, 11, 2)], "CCC": []}

    class Ticker:
        def __init__(self, t):
            asked.append(t)
            self.calendar = {"Earnings Date": cal[t]} if t in cal else (_ for _ in ()).throw(OSError("blokada"))

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=Ticker))
    cache = {"OLD": {"d": "2027-02-01", "c": "2026-12-21"}}
    assert sc.fetch_earnings(["AAA", "BBB", "CCC", "OLD"], cache) == 3
    assert [cache[t]["d"] for t in ("AAA", "BBB", "CCC")] == ["2026-12-23", "-", "-"] and "OLD" not in asked
    clock.set(2026, 12, 24, 10, 0)                        # data minęła: pytamy ponownie tylko o AAA
    asked.clear()
    assert sc.fetch_earnings(["AAA", "BBB", "CCC", "OLD"], cache) == 3 and asked == ["AAA", "BBB", "CCC", "OLD"]     # bez daty: pytamy co dzień; OLD: 3 dni, pytanie nieudane
    assert cache["AAA"]["d"] == "2026-12-28"
    # data z notowań całego rynku wystarcza, stara się nie liczy, a pusta odpowiedź nie kasuje znanej daty
    ts = lambda *d: dt.datetime(*d, 21, tzinfo=dt.timezone.utc).timestamp()
    monkeypatch.setitem(sc.RAWQ, "q", {"BBB": {"earningsTimestampStart": ts(2027, 1, 28)}, "CCC": {"earningsTimestamp": ts(2026, 3, 19)}})
    cache["CCC"] = {"d": "2027-02-02", "c": "2026-12-20"}
    asked.clear()
    assert sc.fetch_earnings(["AAA", "BBB", "CCC"], cache) == 2 and asked == ["CCC"]
    assert (cache["BBB"]["d"], cache["CCC"]["d"]) == ("2027-01-28", "2027-02-02")
    sc.SOURCE_STATUS.clear()
    sc.fetch_earnings([f"X{i}" for i in range(20)], {})
    assert sc.SOURCE_STATUS["daty_wynikow"] == "zablokowane"


def test_moment_wejscia(sc):
    m = {"ret_5d": 0.02, "gap": 0.0, "vol_ratio_1d": 1.0, "clv": 0.5, "rsi2": 6, "price": 50, "avg_dollar_vol": 5e7, "atr_pct": 0.03}
    k = lambda strong=None, **ch: sc.entry_moment(dict(m, **ch), strong)[0]
    assert (k(90), k(None), k(90, rsi2=12), k(90, price=4)) == ("dip", None, None, None)
    assert (k(90, ret_5d=0.26), k(gap=0.06, vol_ratio_1d=3.5, clv=0.8), k(gap=0.06, vol_ratio_1d=2)) == ("late", "late", None)
    ms = {f"T{i}": dict(m, mom12=i / 100) for i in range(100)}
    ms["NEW"], ms["TANI"] = dict(m, mom12=None), dict(m, mom12=9, price=2)
    st = sc.strong_tickers(ms)
    assert len(st) == 20 and min(st.values()) == 81 and st["T99"] == 99


def test_wskazniki_momentu(sc):
    c = list(range(100, 360)) + [340]
    df = pd.DataFrame({"Open": c, "High": [x + 1 for x in c], "Low": [x - 1 for x in c], "Close": c, "Volume": 1e6},
                      index=pd.bdate_range("2025-12-01", periods=261), dtype=float)
    r = sc.tech_metrics(df)
    assert r["mom12"] == pytest.approx(c[-22] / c[-253] - 1) and r["rsi2"] < 10 and r["clv"] == 0.5
    assert r["gap"] == pytest.approx(340 / 359 - 1)
    assert sc.tech_metrics(df.tail(130))["mom12"] is None and sc.tech_metrics(df.iloc[:-1])["rsi2"] > 99


def test_dobry_czas(sc):
    t = {"st": "s2", "prior20": 100.0, "hi20": 103.0, "s1_last": "loss"}
    m = {"ret_5d": 0.02, "gap": 0.0, "vol_ratio_1d": 1.0, "clv": 0.5, "rsi2": 60, "price": 101.0, "avg_dollar_vol": 5e7,
         "atr_pct": 0.03, "atr": 3.0, "sma50_dist": 0.05, "turtle": t}
    k = lambda mf=False, e=None, tt=None, **ch: sc.entry_moment(dict(m, turtle=dict(t, **(tt or {})), **ch), None, mf, e)[0]
    assert (k(), k(price=102.4), k(price=103.5), k(price=99)) == ("ok", None, "far", None)
    assert (k(e=3), k(e=8), k(ret_5d=0.12), k(ret_5d=0.3)) == ("earn", "ok", "far", "late")
    assert k(tt={"st": "s1", "s1_last": "win"}) is None                    # zasada S1: pomiń po zyskownym wybiciu
    flat = {"st": "none"}
    assert (k(tt=flat), k(True, tt=flat), k(True, tt=flat, sma50_dist=-0.01), k(tt={"st": "near"})) == (None, "ok", None, "wait")


@pytest.mark.parametrize("lost", [{"AAA", "BBB"}, {"AAA"}])          # {"AAA"}: brak tylko u jednej spółki (fałszywy sygnał GPRO z 24.12)
@pytest.mark.parametrize("when, gap, last", [
    ((2026, 12, 23, 10, 0), "2026-12-22", "2026-12-22"),       # prawdziwy przypadek: w sesji 23.12 brakowało 22.12
    ((2026, 12, 23, 16, 30), "2026-12-23", "2026-12-23"),      # po sesji brakuje dzisiejszej
    ((2026, 12, 23, 10, 0), None, "2026-12-22"),
])
def test_yahoo_zgubilo_sesje(sc, clock, monkeypatch, when, gap, last, lost):
    clock.set(*when)
    idx = pd.bdate_range("2026-09-01", "2026-12-23")
    n = len(idx)
    day = pd.DataFrame({"Open": 50.0, "High": 52.0, "Low": 49.0, "Close": [50 + i / 10 for i in range(n)], "Volume": 2e6}, index=idx)
    asked = []

    def download(part, interval="1d", **kw):
        if interval == "1d":
            return pd.concat({t: day.drop(pd.Timestamp(gap)) if gap and t in lost else day for t in part}, axis=1)
        asked.append(sorted(part))
        out = []
        for d, r in day.tail(5).iterrows():
            h = pd.date_range(f"{d:%Y-%m-%d} 09:30", periods=7, freq="60min", tz="America/New_York")
            h = h[h <= pd.Timestamp(clock.now())]
            out.append(pd.DataFrame({"Open": r.Close - 1, "High": r.Close + 1, "Low": r.Close - 2, "Close": r.Close, "Volume": r.Volume / 14}, index=h))
        return pd.concat({t: pd.concat(out).tz_convert("UTC") for t in part}, axis=1)

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(download=download))
    px = sc.download_prices(["AAA", "BBB", "CCC"] if len(lost) == 1 else ["AAA", "BBB"])["AAA"]
    assert sc.LAST_BAR["date"] == last and px.index.is_monotonic_increasing and px.index.is_unique
    if not gap:
        assert asked == [["SPY"]] and sc.SOURCE_STATUS["yfinance_ceny"] == "ok"
        return
    assert asked[1:] == [sorted(lost)]
    r = px.loc[gap]
    assert (r.Close, r.High, r.Low, r.Volume) == (day.loc[gap].Close, r.Close + 1, r.Close - 2, 2e6)       # wolumen przeskalowany
    assert "odtworzono sesję" in sc.SOURCE_STATUS["yfinance_ceny"]


def test_strona_zna_te_same_dni_bez_handlu(sc):
    import re
    from pathlib import Path
    page = (Path(sc.__file__).parent / "index.html").read_text(encoding="utf-8")
    days = [set(re.findall(r"\d{4}-\d\d-\d\d", re.search(rf"\b{k} = \[(.*?)\]", page).group(1))) for k in ("USH", "USE")]
    assert days == [sc.US_HOLIDAYS, sc.US_EARLY_CLOSE]


def test_wolumen_przed_otwarciem_z_nasdaq(sc, clock, monkeypatch):
    clock.set(2026, 12, 28, 5, 30)
    ans = lambda v, d="Dec 28, 2026 5:29 AM ET": {"data": {"infoTable": {"rows": [{"consolidated": "$6.70", "volume": v}]}, "lastTradeTimestamp": d}}
    day = sc.now_eastern().date()
    assert sc.nq_pre_vol(ans("1,234,567"), day) == 1234567
    assert sc.nq_pre_vol(ans("1,234,567", "Dec 24, 2026"), day) is None and sc.nq_pre_vol(ans("N/A"), day) is None       # wczorajszy handel nie udaje dzisiejszego
    assert sc.nq_pre_vol({"data": None}, day) is None and sc.nq_pre_vol([], day) is None
    asked = []

    class R:
        def __init__(self, t): self.t = t
        def raise_for_status(self): pass
        def json(self): return ans({"USAR": "900", "CRML": "N/A"}[self.t])
    monkeypatch.setattr(sc.requests, "get", lambda u, **k: asked.append(u) or R(u.split("/")[-2]))
    rows = [{"ticker": "CRML", "gap": .02}, {"ticker": "USAR", "gap": -.1}, {"ticker": "OBCA", "gap": .5}]
    sc.EXTRA["extq"] = {"USAR": {"p": 1}, "CRML": {"p": 1}}
    sc.pre_volume(rows)
    assert sc.EXTRA["extq"] == {"USAR": {"p": 1, "pv": 900}, "CRML": {"p": 1}} and len(asked) == 2 and "1 z 2" in sc.SOURCE_STATUS["nasdaq_wolumen_przed_otwarciem"]
    asked.clear()
    monkeypatch.setattr(sc.requests, "get", lambda u, **k: asked.append(u) or 1 / 0)                                       # strona odmawia: jedno pytanie i koniec
    sc.pre_volume(rows)
    assert len(asked) == 1 and sc.SOURCE_STATUS["nasdaq_wolumen_przed_otwarciem"].startswith("brak")
    clock.set(2026, 12, 28, 11, 0)
    asked.clear()
    sc.pre_volume(rows)
    assert asked == []


def test_daty_wynikow_juz_w_pierwszym_skanie(sc, monkeypatch):
    import sys, types
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=lambda t: types.SimpleNamespace(calendar={})))
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    monkeypatch.setitem(sc.RAWQ, "q", {})
    cache, soon = {}, sc.time.time() + 20 * 86400
    sc.fetch_earnings(["NVDA", "ZZZ"], cache, quotes={"NVDA": {"earningsTimestampStart": soon}})
    assert cache["NVDA"]["d"] == sc.quote_earn({"earningsTimestampStart": soon}, sc.now_eastern().date().isoformat()) and cache["ZZZ"]["d"] == "-"


def test_float_i_short_z_drugiego_zrodla(sc, db, monkeypatch):
    monkeypatch.setitem(sc.PRO, "m", {})
    db.put("swing/fmeta", {"NEW": {"f": 1000}, "OLD": {"f": 5}})
    db.put("swing/pro/short", sc.json.dumps({"r": {"NEW": [100, 1, 0, 0], "OLD": [50, 1, 0, 0], "BIG": [900, 1, 0, 0]}}))
    facts = {"OLD": {"f": 1000, "m": 7}, "BIG": {"f": 1000}, "FULL": {"f": 10, "s": 0.2}}
    assert sc.facts_fill(facts, ["NEW", "OLD", "BIG", "FULL", "NONE"]) == 2
    assert facts["NEW"] == {"f": 1000, "s": 0.1} and facts["OLD"] == {"f": 1000, "m": 7, "s": 0.05}          # float z Yahoo ma pierwszeństwo
    assert facts["BIG"] == {"f": 1000} and facts["FULL"] == {"f": 10, "s": 0.2} and "NONE" not in facts
