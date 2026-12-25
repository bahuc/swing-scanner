"""Terminal Pro: dane z SEC, FINRA i kalendarzy dla okien Terminala."""
import datetime as dt
import json
import types

import pandas as pd


def per(a, b, v, filed="2026-01-01"):
    return {"start": a, "end": b, "val": v, "filed": filed}


Q25 = [("2025-01-01", "2025-03-31"), ("2025-04-01", "2025-06-30"), ("2025-07-01", "2025-09-30")]


def test_czwarty_kwartal_z_roznicy(sc):
    u = [per(a, b, v) for (a, b), v in zip(Q25, (10, 20, 30))] + [per("2025-01-01", "2025-06-30", 30), per("2025-01-01", "2025-09-30", 60), per("2025-01-01", "2025-12-31", 100)]
    q, y = sc.fact_series(u, False)
    assert q == {"2025-03-31": 10, "2025-06-30": 20, "2025-09-30": 30, "2025-12-31": 40} and y == {"2025-12-31": 100}
    assert sc.fact_series(u[:3] + u[5:], False)[0] == q                                    # to samo bez sum narastających
    cf = [per("2025-01-01", e, v) for e, v in (("2025-03-31", 5), ("2025-06-30", 3), ("2025-12-31", 9))]          # gotówka jest podawana narastająco, tu bez 3 kwartału
    assert sc.fact_series(cf, False)[0] == {"2025-03-31": 5, "2025-06-30": -2}
    sh = [per("2025-01-01", e, v) for e, v in (("2025-03-31", 100), ("2025-06-30", 105), ("2025-09-30", 110), ("2025-12-31", 115))]
    assert sc.fact_series(sh, False, avg=True)[0] == {"2025-03-31": 100, "2025-06-30": 110, "2025-09-30": 120, "2025-12-31": 130}          # średnia liczba akcji, nie suma


def test_pomylki_i_splity_w_raportach(sc):
    a, b = Q25[0]
    assert sc.fact_series([per(a, b, 1_700_000), per(a, b, 1_700, "2026-05-01")], False)[0] == {b: 1_700_000}          # późniejszy raport w tysiącach
    assert sc.fact_series([per(a, b, 1_700), per(a, b, 1_700_000, "2026-05-01")], False)[0] == {b: 1_700_000}
    assert sc.fact_series([per(a, b, 10), per(a, b, 12, "2026-05-01")], False)[0] == {b: 12}                          # zwykła korekta: ważna nowsza
    assert sc.fact_series([per(a, b, 5.0, "2025-04-30")], False, ("2025-06-01", 10))[0] == {b: .5}
    u = lambda unit, *x: {"units": {unit: list(x)}}
    j = {"facts": {"us-gaap": {"Assets": u("USD", {"end": b, "val": 5e9, "filed": "2025-04-30"}), "Revenues": u("USD", per(a, b, 2e9, "2025-04-30")), "EarningsPerShareDiluted": u("USD/shares", per(a, b, 5.0, "2025-04-30")),
                                   "WeightedAverageNumberOfDilutedSharesOutstanding": u("shares", per(a, b, 1e8, "2025-04-30"))}}}
    r = sc.facts_row(j, ["10:1", "2025-06-01"])
    assert r["cur"] == "USD" and r["q"] == [b] and r["r"]["rev"] == [[2000], []] and r["r"]["as"][0] == [5000] and r["r"]["eps"][0] == [.5] and r["r"]["sh"][0] == [1000]
    assert sc.facts_row({"facts": {}}) is None


def test_suma_czterech_kwartalow(sc):
    A, Q = {2025: 100, 2024: 80}, {(2026, 1): 30, (2026, 2): 40, (2025, 1): 20, (2025, 2): 25}
    assert sc.ttm(A, Q, 2025, 4) == 100 and sc.ttm(A, Q, 2026, 2) == 125
    assert sc.ttm(A, {**Q, (2025, 2): None}, 2026, 2) is None and sc.ttm(A, {**Q, (2025, 2): 25e6}, 2026, 2) is None


def test_nazwy_z_sec(sc):
    assert sc.sec_who("NVIDIA CORP  (NVDA)  (CIK 0001045810)") == (["NVDA"], 1045810)
    assert sc.sec_who("BERKSHIRE  (BRK.A, BRK.B)  (CIK 0001067983)") == (["BRK-A", "BRK-B"], 1067983)
    assert sc.sec_who("Kowalski Jan  (CIK 0000000001)") == ([], 1)


def test_sec_ponawia_po_bledzie(sc, monkeypatch):
    n = []

    def get(url, **k):
        n.append(k["headers"]["User-Agent"])
        return types.SimpleNamespace(status_code=500 if len(n) < 3 else 200, json=lambda: {"ok": 1}, raise_for_status=lambda: None)
    monkeypatch.setattr(sc.requests, "get", get)
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    assert sc.sec_get("https://data.sec.gov/x") == {"ok": 1} and len(n) == 3 and "@" not in n[0]          # przedstawiamy się bez danych właściciela


def test_kalendarz_gospodarczy_czyta_wszystkie_strony(sc, monkeypatch):
    rows = [("DE", f"Niemcy {i}", "2027-01-08 07:00") for i in range(150)] + [("US", "CPI YY, NSA", "2026-12-29 13:30")]

    class Cal:
        def __init__(self, start, end): pass

        def get_economic_events_calendar(self, limit, offset):
            return pd.DataFrame([{"Region": r, "Event": e, "Event Time": t, "For": "Dec", "Actual": float("nan"), "Expected": "3.1", "Last": "3.0"} for r, e, t in rows[offset:offset + limit]])
    import sys
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Calendars=Cal))
    assert sc.ev_economy(dt.date(2026, 12, 28), dt.date(2027, 1, 9)) == [["2026-12-29T13:30", "CPI YY, NSA", "Dec", "", "3.1", "3.0"]]


def test_zdarzenia_awaria_jednego_zrodla(sc, db, monkeypatch):
    day = dt.date(2026, 12, 24)
    old = {"sec": "2026-12-23", "rows": [["fuzja", "OLD", "2026-12-15", "x", ""], ["halt", "HLT", "2026-12-23", "stop", ""], ["fuzja", "ZZZ", "2026-11-01", "za stare", ""]],
           "eco": [["2026-12-20T13:30", "Stare", "", "", "", ""], ["2027-01-05T13:30", "Dalekie", "", "", "", ""], ["2026-12-24T13:30", "Dzis", "", "", "1", ""]], "et": sc.time.time()}
    db.put("swing/ev", {"ts": 1, "j": json.dumps(old)})
    monkeypatch.setattr(sc, "ev_sec", lambda a, b: ([["emisja", "NEW", "2026-12-24", "nowe akcje", "https://sec"]], True))
    monkeypatch.setattr(sc, "ev_halts", lambda: 1 / 0)
    monkeypatch.setattr(sc, "ev_calendars", lambda d: [["split", "SPL", "2026-12-29", "łączy 10 akcji w 1", ""]])
    monkeypatch.setattr(sc, "ev_economy", lambda a, b: [["2026-12-24T13:30", "Dzis", "", "2", "1", ""]])
    sc.pro_events(day)
    z = json.loads(db.get("swing/ev/j"))
    assert [r[1] for r in z["rows"]] == ["SPL", "NEW", "HLT", "OLD"] and z["sec"] == "2026-12-24"          # wstrzymania zostają z poprzedniego razu
    assert [(e[1], e[3]) for e in z["eco"]] == [("Dzis", "2"), ("Dalekie", "")] and "wstrzymania" in sc.SOURCE_STATUS["zdarzenia"]


def test_partie_po_trochu(sc, db, monkeypatch):
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    seen = []

    def run(t):
        seen.append(t)
        if t.startswith("X"):
            raise ValueError("brak")
        return {"t": t, "v": [None, 1]}
    assert sc.pro_batch("fin", ["A", "B", "C"], run, 30, 2) == 2 and json.loads(db.get("swing/fin/A")) == {"t": "A", "v": [None, 1]}          # puste pola nie giną, bo to tekst
    assert sc.pro_batch("fin", ["A", "B", "C"], run, 30, 9) == 1 and seen == ["A", "B", "C"]
    seen.clear()
    assert sc.pro_batch("fin", ["X1", "X2", "X3", "D"], run, 30, 9) == 0 and seen == ["X1", "X2", "X3"]


def test_tabela_rynku(sc, db):
    now = sc.time.time()
    T = [f"T{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(120)]
    sc.EXCH.update({t: "NYSE" for t in T})
    Q = {t: {"symbol": t, "longName": t, "regularMarketPrice": 10 + i, "regularMarketChangePercent": 1, "regularMarketVolume": 5e6, "averageDailyVolume3Month": 5e6, "marketCap": 1e9 + i, "regularMarketTime": now, "sharesOutstanding": 1e8, "bid": 9.9} for i, t in enumerate(T)}
    sc.PRO["m"] = {"cik": {"TAA": [7, 3674, "CA"]}, "fin": {"7": [5e9, -1e8, .5, "2026Q3"]}, "short": {"d": "2026-12-15", "r": {"TAA": [2e7, 3.5, .1, .4]}}, "meta": {}}
    try:
        assert sc.pro_table(Q) == 120
        sc.pro_prices(Q)
    finally:
        sc.PRO["m"] = None
    b = json.loads(db.get("swing/scr/j"))
    r = {k: v[0] for k, v in b["c"].items()}
    assert all(len(v) == 120 for v in b["c"].values()) and (b["S"][r["s"]], b["I"][r["i"]], b["L"][r["l"]]) == ("Technology", "Semiconductors", "United States")
    assert (r["t"], r["r"], r["e"], r["g"], r["si"], r["dc"], r["sg"], r["sv"]) == ("TAA", 5e9, -1e8, .5, .2, 3.5, .1, .4) and b["c"]["r"][1] is None
    p = json.loads(db.get("swing/scrp/j"))
    assert p["t"][0] == "TAA" and p["p"][0] == 10 and p["b"][0] == 9.9 and p["a"][0] is None
