"""Terminal Pro: dane z SEC, FINRA i kalendarzy dla okien Terminala."""
import datetime as dt
import json
import types

import numpy as np
import pandas as pd
import pytest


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
    # ADM 28.12.2026: umowy z klientami 6.6 mld, a cała sprzedaż 22.3 mld. Liczy się pełna kwota
    j["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"] = u("USD", per(a, b, 6e8, "2025-04-30"))
    assert sc.facts_row(j)["r"]["rev"][0] == [2000]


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


def test_wstrzymania_co_2_minuty_a_zdarzenia_w_sesji_co_15(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 28, 10, 0)
    n, ev, bad = [], [], [False]
    monkeypatch.setitem(sc.EXCH, "ABB", "NYSE")
    monkeypatch.setattr(sc, "ev_halts", lambda: n.append(1) or (1 / 0 if bad[0] else [["halt", "ABB", "2026-12-28", f"10:0{len(n)}: gwałtowny ruch ceny", ""]]))
    monkeypatch.setattr(sc, "pro_events", lambda d: ev.append(1) or 5)
    monkeypatch.setattr(sc, "pro_mood", lambda d: 1)
    sc.PRO.update(m={"meta": {}}, ts={"ev": clock.t, "mood": clock.t})
    for _ in range(16):                                                                   # pętla co minutę przez kwadrans
        sc.pro_update("live")
        clock.advance(60)
    assert len(n) == 8 and len(ev) == 1 and json.loads(db.get("swing/halt/j"))[0][3].startswith("10:08")
    bad[0] = True
    for _ in range(9):
        sc.pro_update("live")
        clock.advance(60)
    assert len(n) == 9 and json.loads(db.get("swing/halt/j"))[0][3].startswith("10:08")          # awaria: zostają poprzednie i przerwa
    clock.set(2026, 12, 28, 18, 0)
    assert sc.pro_every("ev") == 3600 and sc.pro_every("mood") == 3600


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


# ---- dodruk akcji, dług i koszt pożyczania ----
def U(L, unit="shares"):
    return {"units": {unit: [dict(zip(("start", "end", "val", "filed", "form"), x)) for x in L]}}


def subm(L, cik=77):
    K = ("form", "filingDate", "items", "fileNumber", "accessionNumber", "primaryDocument")
    return {"cik": cik, "filings": {"recent": {k: [(x + ("", "", "", ""))[i] if i < 4 else f"{x[1]}-{j}" if i == 4 else "a.htm" for j, x in enumerate(L)] for i, k in enumerate(K)}}}


def shares(L):
    return {"dei": {"EntityCommonStockSharesOutstanding": U([(None, e, v, e) for e, v in L])}}


DAY = "2026-12-26"


def test_splity_z_raportow(sc):
    # ta sama data w dwóch raportach: najpierw 100 mln, po łączeniu 10 mln; pomyłka w jednym raporcie to nie split
    F = {"CommonStockSharesOutstanding": U([(None, "2025-12-31", 100e6, "2026-03-01"), (None, "2025-12-31", 10e6, "2026-08-01"),
                                            (None, "2024-12-31", 50e6, "2025-03-01"), (None, "2024-12-31", 90e6, "2025-08-01"), (None, "2024-12-31", 50e6, "2026-03-01")])}
    assert sc.cap_splits(F) == [("2026-03-01", "2026-08-01", 10)]
    assert sc.cap_splits({}, ["1:20", "2026-05-05"]) == [("2026-05-04", "2026-05-05", 20)] and sc.cap_splits({}, None) == []
    sh = sc.cap_shares(F, {}, sc.cap_splits(F))
    assert sh["2025-12-31"] == 10e6 and sh["2024-12-31"] == 5e6          # wszystko w dzisiejszych akcjach


def test_czeste_emisje_i_ryzyko(sc):
    L = [("424B5", "2026-11-20", "", "333-1"), ("8-K", "2026-11-23", "3.02"), ("8-K", "2026-07-01", "3.02"), ("424B5", "2026-03-10", "", "333-1"), ("8-K", "2026-02-10", "3.02,2.01"),
         ("EFFECT", "2026-01-20", "", "333-1"), ("S-3", "2026-01-05", "", "333-1"), ("10-Q", "2023-01-01")]
    s = subm(L)
    r = sc.cap_row(s, shares([("2025-11-10", 10e6), ("2026-11-10", 18e6)]), {"2026-03-10-3": "AU"}, DAY)
    assert (r["n1"], r["oft"], r["k"], r["why"]) == (3, 1, 2, ["oft", "g50", "atm"])          # prospekt i 8-K z tego samego tygodnia to jedna emisja
    assert [e[1] for e in r["E"]] == ["pry", "akc", "pry", "atm", "prz"] and r["g1"] == .8
    assert r["shf"][0]["x"] == "2029-01-19" and r["atm"]["d"] == "2026-03-10" and r["E"][0][2].startswith("https://www.sec.gov/Archives/edgar/data/77/")
    # te same dokumenty, ale akcji nie przybywa: bez ostrzeżenia o częstych emisjach
    assert sc.cap_row(s, shares([("2023-11-10", 18e6), ("2025-11-10", 18e6), ("2026-11-10", 18e6)]), {}, DAY)["oft"] == 0
    # wycofany wniosek i prospekt obligacji to nie dodruk, wygasły shelf znika
    q = sc.cap_row(subm([("424B5", "2026-05-05", "", "333-2"), ("RW", "2026-04-01", "", "333-3"), ("S-3ASR", "2026-03-01", "", "333-2"), ("S-3", "2026-02-01", "", "333-3"), ("S-3ASR", "2023-01-01", "", "333-4")]),
                   shares([("2025-11-10", 10e6), ("2026-11-10", 10e6)]), {"2026-05-05-0": "N"}, DAY)
    assert q["E"] == [] and q["k"] == 0 and [x["n"] for x in q["shf"]] == ["333-2"]
    assert sc.cap_row(subm([]), {}, {}, DAY)["k"] is None                  # brak danych to nie „niskie ryzyko”


def test_skrajny_przyrost_akcji_wymaga_potwierdzenia(sc):
    f = shares([("2025-11-10", 1e5), ("2026-11-10", 20e6)])
    r = sc.cap_row(subm([]), f, {}, DAY)
    assert r["g1"] is None and "g50" not in r["why"]                       # 200x więcej tylko z okładki raportu: pomyłka w jednostkach (CIGI)
    W = lambda a, b: {"us-gaap": {"WeightedAverageNumberOfSharesOutstandingBasic": U([("2025-07-01", "2025-09-30", a, "2025-11-10"), ("2026-07-01", "2026-09-30", b, "2026-11-10")])}}
    assert sc.cap_row(subm([]), {**f, **W(1e5, 9e6)}, {}, DAY)["g1"] == 199          # prawdziwy dodruk widać też w średniej
    assert sc.cap_row(subm([]), {**f, **W(19e6, 20e6)}, {}, DAY)["g1"] is None
    assert sc.cap_row(subm([]), shares([("2025-11-10", 20e6), ("2026-11-10", 4e6)]), {}, DAY)["g1"] is None          # split, którego spółka nie zgłosiła (AMCR)


def test_gotowka_na_ile_miesiecy(sc):
    Q = [("01-01", "03-31"), ("04-01", "06-30"), ("07-01", "09-30")]
    F = {"us-gaap": {"Assets": U([(None, "2026-09-30", 9e8, "2026-11-01")], "USD"), "Revenues": U([(f"2026-{a}", f"2026-{b}", 1e6, "2026-11-01") for a, b in Q], "USD"),
                     "CashAndCashEquivalentsAtCarryingValue": U([(None, "2026-09-30", 12e6, "2026-11-01")], "USD"),
                     "NetCashProvidedByUsedInOperatingActivities": U([("2026-01-01", f"2026-{b}", -9e6 * (i + 1), "2026-11-01") for i, (_, b) in enumerate(Q)], "USD")}}
    r = sc.cap_row(subm([("10-Q", "2026-11-01")]), F, {}, DAY)
    assert (r["cash"], r["burn"], r["run"], r["why"], r["k"]) == (12, 3, 4, ["run6"], 1)
    assert sc.cap_row(subm([]), F, {}, DAY, bank=True)["run"] is None      # w banku to pieniądze klientów
    # pieniądze w obligacjach, których SEC nie ma pod standardową nazwą (EWTX: 69 mln zamiast 1.7 mld)
    y = sc.cap_row(subm([("10-Q", "2026-11-01")]), F, {}, DAY, ycash=lambda: 300)
    assert (y["cash"], y["run"], y["why"], y["k"], y["sp"]) == (300, 100, [], 0, None)
    assert sc.cap_row(subm([]), F, {}, DAY, ycash=lambda: 11)["run"] == 4 and sc.cap_row(subm([]), F, {}, DAY, ycash=lambda: None)["run"] == 4
    F2 = {"us-gaap": {k: v for k, v in F["us-gaap"].items() if not k.startswith("CashAnd")}}          # SEC bez gotówki pod standardową nazwą (RCAT)
    assert sc.cap_row(subm([]), F2, {}, DAY, ycash=lambda: 30)["run"] == 10 and sc.cap_row(subm([("8-K", "2026-11-06", "2.01,3.02")]), F2, {}, DAY, ycash=lambda: 30)["sp"] is None
    # stary raport (POET: koniec 2023) nie mówi nic o dzisiejszej kasie
    assert sc.cap_row(subm([]), F, {}, "2027-08-01")["run"] is None


def test_gotowka_po_polaczeniu_ze_spac(sc):
    # AGLT 28.12.2026: „gotówki starczy na 1 miesiąc" z raportu pustej spółki, a połączenie przyniosło setki milionów
    F = {"us-gaap": {"Assets": U([(None, "2026-09-30", 4e8, "2026-11-12")], "USD"), "CashAndCashEquivalentsAtCarryingValue": U([(None, "2026-09-30", 2e5, "2026-11-12")], "USD"),
                     "NetCashProvidedByUsedInOperatingActivities": U([("2026-01-01", f"2026-{b}", -8e5 * (i + 1), "2026-11-12") for i, b in enumerate(("03-31", "06-30", "09-30"))], "USD")}}
    for items, y in (("2.01,3.02,5.06", None), ("2.01,3.02", 64.9)):
        r = sc.cap_row(subm([("8-K", "2026-11-06", items)]), F, {}, DAY, ycash=lambda: y)
        assert (r["sp"], r["cash"], r["burn"], r["run"], r["why"], r["k"]) == ("2026-11-06", None, None, None, [], None)
    assert sc.cap_row(subm([("8-K", "2026-11-06", "2.01,3.02")]), F, {}, DAY)["run"] is not None          # zwykłe przejęcie za akcje
    assert sc.cap_row(subm([("8-K", "2026-06-06", "2.01,3.02,5.06")]), F, {}, DAY)["sp"] is None          # raport już po połączeniu


def test_dlug_i_jego_koszt(sc):
    E = ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
    S = ["2025-10-01", "2026-01-01", "2026-04-01", "2026-07-01"]
    M = "LongTermDebtMaturitiesRepaymentsOfPrincipal"
    F = {"us-gaap": {"Assets": U([(None, e, 9e9, e, "10-Q") for e in E], "USD"), "LongTermDebtNoncurrent": U([(None, e, 9e8, e, "10-Q") for e in E], "USD"), "LongTermDebtCurrent": U([(None, e, 1e8, e, "10-Q") for e in E], "USD"),
                     "ConvertibleNotesPayable": U([(None, "2026-08-15", 5e9, "2026-09-30", "8-K")], "USD"), "InterestExpense": U([(a, b, 2e7, b, "10-Q") for a, b in zip(S, E)], "USD"),
                     "OperatingIncomeLoss": U([(a, b, 5e7, b, "10-Q") for a, b in zip(S, E)], "USD"), "LongTermDebtFairValue": U([(None, E[-1], 9e8, E[-1], "10-Q")], "USD"),
                     **{M + t: U([(None, "2025-12-31", v, "2026-02-01", "10-K")], "USD") for t, v in (("InNextTwelveMonths", 1e8), ("InYearTwo", 2e8), ("InYearThree", 7e8))}}}
    d = sc.cap_debt(F, DAY)
    assert d["e"] == E and d["d"] == [1000] * 4 and d["c"] == [None, .08, .08, .08] and d["f"][-1] == .9          # umowa z połowy kwartału nie jest długiem na koniec okresu
    assert d["m"][:3] == [100, 200, 700] and d["cov"] == 2.5
    assert sc.cap_debt(F, "2029-01-01") is None and sc.cap_debt({}, DAY) is None


def test_prospekty_zwroty(sc, monkeypatch):
    hit = lambda n, c: {"_id": n + ":x.htm", "_source": {"ciks": [f"{c:010d}"]}}
    monkeypatch.setattr(sc, "efts_all", lambda f, a, b, cap=0, q=None: {'"sales agreement"': [hit("1", 5), hit("2", 6)], '"notes due"': [hit("3", 5)], '"aggregate offering price of up to"': [hit("1", 5)]}.get(q, []))
    monkeypatch.setitem(sc.PRO, "m", {"cik": {"AAA": [5, 0, ""]}, "docs": {"1": "S", "9": "A"}})
    assert sc.pro_docs(dt.date(2026, 12, 26)) == {"1": "ASU", "3": "N", "9": "A"}          # obca spółka pominięta, stare wpisy zostają


def test_dodruk_najpierw_swieze_emisje(sc, db, monkeypatch):
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    seen = []
    monkeypatch.setattr(sc, "sec_get", lambda u, p=None: seen.append(u) or (subm([]) if "submissions" in u else {"facts": shares([("2025-11-10", 10e6), ("2026-11-10", 40e6)])}))
    db.put("swing/ev", {"j": json.dumps({"rows": [["emisja", "BBB", sc.now_eastern().date().isoformat(), "", ""]]})})
    db.put("swing/kap_idx", {"AAA": sc.now_eastern().date().isoformat(), "BBB": (sc.now_eastern().date() - dt.timedelta(days=9)).isoformat()})
    monkeypatch.setitem(sc.PRO, "m", {"cik": {"AAA": [1, 0, ""], "BBB": [2, 0, ""], "CCC": [3, 6021, ""]}, "docs": {"x": "A"}})
    assert sc.pro_capital(["AAA", "CCC", "BBB"]) == 2 and "CIK0000000002" in seen[0]
    m = json.loads(db.get("swing/kapm/j"))
    assert m["BBB"][:5] == [1, 0, 0, 0, 3] and set(m) == {"BBB", "CCC"} and json.loads(db.get("swing/kap/CCC"))["bank"] == 1
    monkeypatch.setitem(sc.PRO, "m", {"cik": {}})
    assert sc.pro_capital(["AAA"]) == 0                                   # bez listy prospektów nie zgadujemy


def nd_docs(*L):
    return {i: (d, k, i) for d, k, i in L}


def test_nowy_dlug_stawki(sc):
    R = sc.nd_rates()
    assert len(R) == len(set(R)) and {(5.25, 0), (5.35, 0), (8.65, 0), (4.875, 0), (0.0, 1), (.25, 1), (9.75, 0)} <= set(R)
    assert '"5.25% senior notes due"' in sc.nd_query(5.25, 0) and '"5.250% notes due"' in sc.nd_query(5.25, 0) and "convertible" not in sc.nd_query(5.25, 0)
    assert '"4.875% notes due"' in sc.nd_query(4.875, 0) and '"4.88%' not in sc.nd_query(4.875, 0) and '"0.00% convertible senior notes due"' in sc.nd_query(0, 1)


def test_nowy_dlug_wybor_emisji(sc):
    K = {(7.0, 0): nd_docs(("2026-11-02", "FWP", "a:f.htm"), ("2026-11-04", "EX-4.1", "b:x.htm")), (8.65, 0): nd_docs(("2026-11-02", "FWP", "a:f.htm")),
         (5.5, 0): nd_docs(("2026-10-20", "EX-99.1", "c:pr.htm")),          # stare obligacje wymienione w komunikacie o wynikach
         (6.0, 0): nd_docs(("2026-09-01", "8-K", "d:k.htm")),               # sam raport 8-K, np. o wykupie
         (1.0, 1): nd_docs(("2026-05-11", "EX-99.1", "e:p.htm")), (1.0, 0): nd_docs(("2026-05-11", "EX-99.1", "e:p.htm"))}
    Y = {"a:f.htm": {2029, 2046}, "b:x.htm": {2029, 2046}, "c:pr.htm": {2030}, "e:p.htm": {2033}}

    def check(c, q, a="", b=""):
        return "5.50%" in q if a else ("7.00%" in q and "2029" in q) or ("8.65%" in q and "2046" in q)
    assert sc.nd_rows(5, K, Y, check) == [["2026-11-02", 8.65, 2046, 0, "a:f.htm"], ["2026-11-02", 7.0, 2029, 0, "a:f.htm"], ["2026-05-11", 1.0, 2033, 1, "e:p.htm"]]


def test_nowy_dlug_dosprzedaz(sc):
    K = {(1.0, 1): nd_docs(("2026-05-11", "EX-99.1*", "a:p.htm")), (3.25, 1): nd_docs(("2026-05-10", "EX-99.1*", "c:z.htm")), (.25, 1): nd_docs(("2026-05-11", "EX-99.1*", "a:p.htm"), ("2026-06-01", "EX-99.1", "b:w.htm"))}
    Y = {"a:p.htm": {2032, 2033}, "c:z.htm": {2030}}           # c: zapowiedź dzień wcześniej, wymienia stare 3.25%
    year = lambda q: ("1.00%" in q and "2033" in q) or ("0.25%" in q and "2032" in q) or "3.25%" in q
    assert sc.nd_rows(5, K, Y, lambda c, q, a="", b="": year(q)) == [["2026-05-11", 1.0, 2033, 1, "a:p.htm"]]          # obie serie znane, ale komunikat jest o sprzedaży: liczy się dłuższa
    K = {k: {i: (d, t.strip("*"), n) for i, (d, t, n) in v.items()} for k, v in K.items()}
    assert sc.nd_rows(5, K, Y, lambda c, q, a="", b="": year(q)) == []


def test_nowy_dlug_zapis_i_brak_powtorek(sc, db, monkeypatch):
    monkeypatch.setattr(sc, "nd_scan", lambda a, b, who: ({5: {(7.0, 0): nd_docs(("2026-11-02", "FWP", "0001-26-1:f.htm")), (8.0, 0): nd_docs(("2026-12-20", "FWP", "0001-26-2:g.htm"))}}, {"0001-26-1:f.htm": {2029}, "0001-26-2:g.htm": {2037}}) if who == {5} else ({}, {}))
    monkeypatch.setitem(sc.PRO, "m", {"cik": {"AAA": [5, 7372, ""], "AAA-B": [5, 7372, ""], "BNK": [6, 6021, ""]}, "nd": {"5": [["2026-10-30", 7.0, 2029, 0, "0001-26-0:e.htm"]], "7": [["2026-01-01", 5, 0, 0, "x:y"]], "_": "2025-12-01"}})
    r = sc.pro_newdebt(dt.date(2026, 12, 26))
    assert [x[:3] for x in r["5"]] == [["2026-12-20", 8.0, 2037], ["2026-10-30", 7.0, 2029]] and "7" in r and r["_"] == "2025-12-01"          # bank pominięty, znane obligacje nie wracają
    assert json.loads(db.get("swing/nd/AAA"))[0] == ["2026-12-20", 8.0, 2037, 0, "https://www.sec.gov/Archives/edgar/data/5/0001262/g.htm"] and db.get("swing/nd/AAA-B")


def test_nowy_dlug_kawalkami(sc, db, monkeypatch):
    W = []
    monkeypatch.setattr(sc, "nd_scan", lambda a, b, who: W.append((a, b)) or ({5: {(7.0, 0): nd_docs((b, "FWP", b + ":f.htm"))}} if len(W) < 3 else {}, {}))
    monkeypatch.setitem(sc.PRO, "m", {"cik": {"AAA": [5, 7372, ""]}})
    r = sc.pro_newdebt(dt.date(2026, 12, 26))
    assert W[0] == ("2026-11-11", "2026-12-26") and W[-1][0] == r["_"] == "2025-12-26" and all(x[0] == y[1] for x, y in zip(W, W[1:]))
    assert [x[0] for x in r["5"]] == ["2026-11-11"]                       # ta sama emisja w dwóch kawałkach: jeden wiersz z wcześniejszą datą
    W.clear()
    monkeypatch.setitem(sc.PRO, "m", {"cik": {"AAA": [5, 7372, ""]}})
    assert sc.pro_newdebt(dt.date(2026, 12, 26), budget=-1)["_"] == "2026-11-11" and len(W) == 1


def test_blad_wyszukiwarki_nie_gubi_partii(sc, monkeypatch):
    n, wait = [], []
    monkeypatch.setattr(sc.time, "sleep", wait.append)

    def efts(f, a, b, cap=0, q=None):
        n.append(q)
        if down == "wszystko" or (q == down and n.count(q) < 3):
            raise sc.requests.HTTPError("500")
        return [{"_id": "1:f.htm", "_source": {"ciks": ["0000000005"], "file_date": "2026-12-01", "file_type": "FWP"}}] if "7.00% notes" in q or "notes due 2036" in q or q == '"sales agreement"' else []
    monkeypatch.setattr(sc, "efts_all", efts)
    down = sc.nd_query(7.0, 0)                              # dwa razy błąd, za trzecim razem działa
    D, Y = sc.nd_scan("2026-11-11", "2026-12-26", {5})
    assert D == {5: {(7.0, 0): {"1:f.htm": ("2026-12-01", "FWP", "1:f.htm")}}} and Y == {"1:f.htm": {2036}} and len(n) == len(sc.nd_rates()) + 44 and wait == [20, 60]
    down = '"sales agreement"'
    n.clear()
    assert sc.cap_docs(dt.date(2026, 12, 26), 14, {5}) == {"1": "A"} and n.count(down) == 3
    monkeypatch.setattr(sc, "efts_many", lambda Q, *a: [[{"_id": i, "_source": {"ciks": ["5"], "file_date": "2026-12-01", "file_type": "EX-99.1"}} for i in (["wyniki", "emisja"] if "7.00% notes" in q[2] else ["emisja"] if "announces pricing" in q[2] else [])] for q in Q])
    assert set(sc.nd_scan("2026-11-11", "2026-12-26", {5})[0][5][7.0, 0]) == {"emisja"}          # obligacje wymienione w wynikach kwartalnych to nie nowa emisja
    monkeypatch.undo()
    monkeypatch.setattr(sc.time, "sleep", wait.append)
    monkeypatch.setattr(sc, "efts_all", efts)
    down = "wszystko"
    n.clear()
    with pytest.raises(sc.requests.HTTPError):
        sc.nd_scan("2026-11-11", "2026-12-26", {5})
    assert len(n) == len(sc.nd_rates()) + 42                # serwis leży: jedna runda i koniec


def test_naglowki_o_dlugu(sc, monkeypatch):
    import email.utils
    now = sc.time.time()
    T = [("Oracle bond yields hit 9% - Barron's", 1), ("Oracle opens new office - X", 1), ("CoreWeave bonds sink - X", 1), ("Oracle prices notes - Y", 90), ("Oracle CEO notes demand - Q", 3), ("Oracle 8% Bond Yield FINRA:ORCL1 - Z", 2)]
    xml = "<rss><channel>" + "".join(f"<item><title>{t}</title><link>https://n.example/{i}</link><pubDate>{email.utils.formatdate(now - d * 86400)}</pubDate></item>" for i, (t, d) in enumerate(T)) + "</channel></rss>"
    monkeypatch.setitem(sc.PRO, "m", {"names": {"ORCL": "Oracle Corporation"}})
    monkeypatch.setattr(sc, "rss_get", lambda u, p=None: (200, xml.encode()))
    assert [(r["t"], r["s"]) for r in sc.debt_news("ORCL")] == [("Oracle bond yields hit 9%", "Barron's")]
    monkeypatch.setattr(sc, "rss_get", lambda u, p=None: (429, b""))
    with pytest.raises(RuntimeError):
        sc.debt_news("ORCL")


QE = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]


def fin7(**k):
    r = {"rev": [100, 100, 100, 110, 115, 120, 130], "op": [10, 10, 10, 12, 15, 18, 20], "ni": [8] * 7, "cfo": [20] * 7, "capex": [5] * 7, "sh": [50, 50, 50, 50, 50, 49, 49]}
    return {"cur": "USD", "q": QE, "r": {a: [v, []] for a, v in {**r, **k}.items() if v}}


def test_ocena_raportu(sc):
    p, V, P, ni = sc.rap_score(1.1, 1.0, fin7(), 6)
    assert V == [.1, .3, .1, .154, .054, .126, -.02] and ni == 0 and abs(p - sum(P)) <= 2 and p >= 82          # wszystkie wagi razem to 100
    assert sc.rap_score(.8, 1.0, fin7(rev=[100, 100, 100, 95, 90, 85, 70], op=[10, 10, 10, 5, 2, 0, -9], cfo=[-9] * 7, sh=[50] * 6 + [70]), 6)[0] < 15
    assert sc.rap_score(1, 1, fin7(), 6, bank=True)[1][5] is None and sc.rap_score(1, 1, fin7(), 6, bank=True)[3] == 1          # w banku gotówka klientów nie daje punktów
    # dziura w danych: rok temu szukamy po dacie, a nie cztery pozycje wstecz
    f = fin7()
    f["q"], f["r"] = [q for q in QE if q != "2025-12-31"], {k: [[x for i, x in enumerate(v[0]) if i != 3], []] for k, v in f["r"].items()}
    z = sc.rap_score(1.1, 1.0, f, 5)
    assert z[1][1] == .3 and z[1][5] is None
    # sprzedaż z pomyłką (7 zamiast 700) i brak sprzedaży: pierwsze pomijamy, drugie bierzemy z Yahoo, a bez tego oceny nie ma
    assert sc.rap_score(1, 1, fin7(rev=[100, 100, 7, 110, 115, 120, 130]), 6)[1][1] is None
    # AMT 28.12.2026: „marża" 627%, bo SEC miał tylko kawałek sprzedaży. Bierzemy Yahoo, a bez Yahoo oceny nie ma
    part = fin7(rev=[10, 10, 10, 11, 11, 12, 13])
    assert sc.rap_score(1.1, 1.0, part, 6, rev=130, grow=.3)[1][3] == .154 and sc.rap_score(1.1, 1.0, part, 6) is None
    assert sc.rap_score(1.1, 1.0, fin7(rev=None), 6, rev=130, grow=.3)[1][:5] == [.1, .3, None, .154, None] and sc.rap_score(1.1, 1.0, fin7(rev=None), 6) is None


def test_ocena_wiersz_i_reakcja(sc, monkeypatch):
    ts = lambda s: pd.Timestamp(s, tz="America/New_York").timestamp()
    monkeypatch.setitem(sc.RAP_PX, "AAA", ([20261104, 20261105, 20261106], [100, 110, 99]))
    u = {"sec": "Technology", "cur": "USD", "q": [{"d": ts("2026-08-05 07:00"), "a": 1, "x": 1}, {"d": ts("2026-11-05 16:05"), "a": 1.1, "x": 1.0}, {"a": 5}]}
    r = sc.rap_row("AAA", u, fin7())
    assert (r[0], r[1], r[6], r[7], r[8], r[9]) == ("2026-11-05", "2026-09-30", 1.1, 1.0, -.1, 1) and [h[0] for h in r[10]] == ["2026-08-05"] and r[10][0][2:] == [None, 0]
    u["q"][1]["d"] = ts("2026-11-05 07:00")
    assert sc.rap_row("AAA", u, fin7())[8] == .1                             # raport przed sesją działa tego samego dnia
    monkeypatch.setitem(sc.RAP_PX, "AAA", ([], []))
    assert sc.rap_row("AAA", u, fin7(), r)[8] == -.1                        # bez cen zostaje reakcja policzona wcześniej
    # DUK 28.12.2026: SEC nie ma dwóch ostatnich kwartałów, więc ocena z maja nie może udawać aktualnej. Świeży raport czeka na SEC 45 dni
    monkeypatch.setattr(sc, "now_eastern", lambda: pd.Timestamp("2027-02-20", tz="America/New_York"))
    u["q"] = [{"d": ts("2026-08-05 07:00"), "a": 1, "x": 1}, {"d": ts("2027-02-05 07:00"), "a": 1, "x": 1}]
    assert sc.rap_row("AAA", u, fin7())[0] == "2026-08-05"
    monkeypatch.setattr(sc, "now_eastern", lambda: pd.Timestamp("2027-04-01", tz="America/New_York"))
    assert sc.rap_row("AAA", u, fin7()) is None
    u["q"] = [{"d": ts("2027-02-05 07:00"), "a": 1, "x": 1}]
    assert sc.rap_row("AAA", u, fin7()) is None and sc.rap_row("AAA", u, None) is None          # sprawozdania za ten kwartał jeszcze nie ma


def test_oceny_tylko_zmienione(sc, db, monkeypatch):
    t0 = pd.Timestamp("2026-11-05 16:05", tz="America/New_York").timestamp()
    for t in ("AAA", "BBB"):
        db.put(f"swing/fund/{t}", {"sec": "Technology", "cur": "USD", "q": [{"d": t0, "a": 1.1, "x": 1.0}]})
        db.put(f"swing/fin/{t}", json.dumps(fin7()))
        db.put(f"swing/fund_idx/{t}", ["2026-12-20", "", 1])
        db.put(f"swing/fin_idx/{t}", "2026-12-20")
    names = {"AAA": "A", "BBB": "B"}
    monkeypatch.setitem(sc.PRO, "m", {})
    assert sc.pro_reports(names, False) == 2 and set(json.loads(db.get("swing/rapm/j"))) == {"AAA", "BBB"}
    monkeypatch.setitem(sc.PRO, "m", {})
    assert sc.pro_reports(names, False) == 0                                 # nic się nie zmieniło
    monkeypatch.setitem(sc.RAP_PX, "AAA", ([20261104, 20261105, 20261106], [100, 110, 121]))
    db.put("swing/fund_idx/BBB", ["2026-12-26", "", 1])
    monkeypatch.setitem(sc.PRO, "m", {})
    assert sc.pro_reports({"AAA": "A", "BBB": "B"}, True) == 1 and json.loads(db.get("swing/rapm/j"))["AAA"][8] == .1          # pełny skan dopisuje reakcję kursu
    assert sc.pro_reports({"AAA": "A"}, False) == 0 and set(json.loads(db.get("swing/rapm/j"))) == {"AAA"}          # spółka zniknęła z giełdy


def test_ryzyka_z_raportow_rocznych(sc, db, monkeypatch):
    H = lambda acc, c, ty, d, end, f="r.htm": {"_id": f"{acc}:{f}", "_source": {"ciks": [f"{c:010d}"], "file_type": ty, "file_date": d, "period_ending": end}}
    old, new, ex = H("1-25-1", 5, "10-K", "2025-02-20", "2024-12-31"), H("1-26-1", 5, "10-K", "2026-02-20", "2025-12-31"), H("1-26-1", 5, "EX-13.1", "2026-02-20", "2025-12-31", "e.htm")
    base = [old, new, H("1-26-2", 6, "10-K", "2026-03-01", "2025-12-31"), H("1-26-3", 99, "10-K", "2026-03-01", "2025-12-31"), H("1-26-4", 6, "10-K/A", "2026-04-01", "2025-12-31")]
    got, asked = {"": base, "A": [ex, H("1-26-9", 5, "EX-10.1", "2026-02-20", "2025-12-31")], "F": [old, new], "I": [old]}, []

    def many(asks, forms, cap, threads=1):
        asked.append((asks[0][0], asks[-1][1]))
        name = {**{q: k for k, q in sc.AN_Q.items()}, sc.AN_BASE: ""}
        return [[h for h in got.get(name[q], []) if a <= h["_source"]["file_date"] <= b] for a, b, q in asks]
    monkeypatch.setattr(sc, "efts_many", many)
    monkeypatch.setitem(sc.PRO, "m", {"cik": {"AAA": [5, 0, ""], "BBB": [6, 0, ""]}})
    D = sc.pro_annual(dt.date(2026, 12, 26))
    R = json.loads(db.get("swing/ryz/j"))
    assert R == {"AAA": ["2026-02-20", "2025-12-31", "https://www.sec.gov/Archives/edgar/data/5/1261/r.htm", "AF", "FI"], "BBB": ["2026-03-01", "2025-12-31", "https://www.sec.gov/Archives/edgar/data/6/1262/r.htm", "", None]}
    assert asked[0] == ("2024-10-17", "2026-12-26")                          # pierwszy raz: ponad dwa lata
    monkeypatch.setitem(sc.PRO["m"], "an", D)
    got.clear()
    assert set(sc.pro_annual(dt.date(2026, 12, 27))) == set(D) and asked[1] == ("2026-02-23", "2026-12-27")          # potem dopytujemy od ostatniego raportu
    assert set(sc.an_rows(D, {"AAA": 5, "AAA-P": 5}, "2026-12-27")) == {"AAA", "AAA-P"}      # akcje zwykłe i uprzywilejowane tej samej firmy
    assert sc.an_rows(D, {"AAA": 5}, "2028-01-01") == {}                     # bardzo stary raport nic już nie mówi


def test_skrot_spolek_przezywa_znacznik_skanu(sc, db, clock, monkeypatch):
    """Znacznik skanu i skrót danych o spółkach miały ten sam adres: po każdym skanie znikały ryzyka, beta i dzień dywidendy."""
    clock.set(2026, 12, 26, 12, 0)
    monkeypatch.setattr(sc, "load_universe", lambda: None)
    monkeypatch.setattr(sc, "market_quotes", lambda **k: {})
    monkeypatch.setattr(sc, "PRO", {"m": None, "ts": {k: clock.t for k in [*sc.PRO_EVERY, *sc.MK_MORE]}})
    monkeypatch.setattr(sc, "an_scan", lambda *a: {})
    for f in ("pro_batch", "pro_capital", "pro_reports", "pro_hist", "pro_docs", "pro_newdebt"):
        monkeypatch.setattr(sc, f, lambda *a, **k: 0)
    db.put("swing/fund", {"AAA": {"sec": "Energy", "land": "Canada", "beta": 1.3, "xd": "2027-01-05"}})
    db.put("swing/fund_idx", {"AAA": ["2026-12-20", "", 1]})
    db.put("swing/pro", {"cik": json.dumps({"AAA": [5, 1311, "CA"]}), "an": json.dumps({"0000000005-26-000001": [5, "2026-03-01", "2025-12-31", "a.htm", "AB"]}), "ts": {"an": clock.t}})
    sc.fb_upload({"generated_ts": 1, "results": [], "scan_mode": "full"})
    sc.pro_update("full")
    assert set(json.loads(db.get("swing/ryz/j"))) == {"AAA"} and json.loads(db.get("swing/ryz/j"))["AAA"][3] == "AB"       # lista powstaje od razu, choć raporty zebrał poprzedni skan
    assert db.get("swing/fmeta/AAA/b") == 1.3 and db.get("swing/fmeta/AAA/l") == "Canada"
    sc.fb_upload({"generated_ts": 2, "results": [], "scan_mode": "full"})
    assert db.get("swing/fmeta/AAA/b") == 1.3 and set(db.get("swing/meta")) & {"AAA"} == set()


def test_zakupy_zarzadu(sc, db, monkeypatch):
    """Liczą się tylko osoby kupujące za swoje na giełdzie; oferta spółki i skup akcji przez samą spółkę odpadają."""
    B = "Purchase at price 10.00 per share."
    r = {"itx": [["2026-12-01", "A", "Chief Executive Officer", B, 1000, 10000], ["2026-12-02", "B", "Director", B, 2000, 21000], ["2026-12-02", "C", "Director and Beneficial Owner of more than 10% of a C", B, 100, 990],
                 ["2026-11-03", "D", "Beneficial Owner of more than 10% of a C", B, 1000, 9000], ["2026-11-03", "E", "Officer", B, 500, 4500], ["2026-11-05", "F", "Issuer", B, 9000, 90000],
                 ["2026-10-01", "G", "Director", "Stock Award(Grant) at price 0.00 per share.", 5000, 50000], ["2026-05-01", "H", "Chief Financial Officer", "Acquisition in the public market at price", 1000, 8000], ["2026-05-02", "I", "Director", B, None, 8000]]}
    z = sc.ins_buys(r)
    assert [(x[1], x[2], x[5]) for x in z] == [("A", "P", 0), ("B", "R", 0), ("D", "W", 1), ("E", "Z", 1), ("H", "F", 0)] and z[1][3:5] == [21000, 10.5]
    monkeypatch.setattr(sc, "PRO", {"m": {"meta": {"AAA": sc.fund_meta(r), "BBB": sc.fund_meta({})}}, "ts": {}})
    assert sc.pro_insiders(dt.date(2026, 12, 26)) == 1
    assert [x[1] for x in json.loads(db.get("swing/zak/j"))["AAA"]] == ["A", "B", "D", "E"]          # H kupił ponad 180 dni temu


def _ceny(n=251, k=120):
    """Losowe kursy: pierwsza połowa spółek ma branżę 0, reszta po równo branże 1–3."""
    rng, ix = np.random.default_rng(7), pd.bdate_range(end="2026-12-24", periods=n)
    out = {}
    for i in range(k):
        c = 20 * np.cumprod(1 + rng.normal(0, .02, n))
        o = np.r_[c[0], c[:-1]]
        out[f"T{i:03d}"] = pd.DataFrame({"Open": o, "High": np.maximum(o, c) * 1.005, "Low": np.minimum(o, c) * .995, "Close": c, "Volume": 1e6}, index=ix)
    return out


def test_punkt_odniesienia_dla_branz(sc, db):
    P = _ceny()
    P["T001"] = P["T001"].assign(Close=P["T001"]["Close"].where(P["T001"].index < "2026-12-24"))          # brak ostatniej sesji
    P["T002"], P["T003"] = None, P["T003"].iloc[-30:]
    assert sc.pro_base(P, {t: "" for t in P}) == 118
    b = json.loads(db.get("swing/baza/j"))
    i = b["t"].index("T000")
    assert b["d"] == "2026-12-24" and b["a"][i] == round(P["T000"]["Close"].iloc[-6], 4) and b["c"][i] == round(P["T000"]["Close"].iloc[-64], 4) and b["c"][b["t"].index("T003")] is None


def test_sprawdzian_nie_zaglada_w_przyszlosc(sc, db, monkeypatch):
    """Cecha musi być znana przed sesją wybicia, a przypadkowe dane nie mogą dać wniosku „pomagało”."""
    P = _ceny()
    meta = {t: {"s": f"S{i % 6}", "z": [["2026-06-10", "A", "P", 50000, 20.0, 0], ["2026-06-10", "B", "W", 50000, 20.0, 0]] if i % 2 else None} for i, t in enumerate(P)}
    rap = {t: ["2026-06-01", "", 80, None, None, 0, None, None, .1, 1, [["2026-03-02", 30, -.1, 0]]] for t in P}
    cik, an = {t: [i] for i, t in enumerate(P)}, {f"a{i}": [i, "2026-07-01", "", "", "DA"] for i in range(60)}
    R = sc.proba_rows(P, meta, cik, an, rap)
    F = lambda k: [d for _, d, _, _, f in R if k in f]
    assert len(R) > 500 and all(-3 <= r[2] <= 20 for r in R)
    assert min(F("g6")) > "2026-06-02" and min(F("r+")) > "2026-06-02"                 # raport po sesji 1.06: reakcja 2.06, więc wybicie najwcześniej 3.06
    assert min(F("g1")) > "2026-03-02" and max(F("g1")) <= "2026-06-02"
    assert min(F("rs")) > "2026-07-01" and "2026-06-13" <= min(F("z1")) and max(F("z1")) <= "2026-09-11" and not F("z2")          # duży udziałowiec to nie zarząd
    monkeypatch.setattr(sc, "PRO", {"m": {"meta": meta, "cik": cik, "an": an, "rapm": rap}, "ts": {}})
    assert sc.pro_proba(P) == len(R)
    g = json.loads(db.get("swing/proba/j"))["g"]
    assert g["z2"] == [0] and len(g["z1"]) == 6 and all(v[5] == 0 for v in g.values() if len(v) > 1)


def _fin9(rev=1.1, ni=5.0, sh=1.0):
    q = [(dt.date(2024, 9, 30) + dt.timedelta(days=round(91.31 * i))).isoformat() for i in range(9)]
    return {"cur": "USD", "q": q, "r": {"rev": [[100.0] * 4 + [100 * rev] * 5, []], "ni": [[10.0] * 4 + [10 + ni] * 5, []], "sh": [[50.0] * 4 + [50 * sh] * 5, []]}}


def test_rosnaca_firma(sc, db, monkeypatch):
    r = sc.grow_row(_fin9(1.2, 6, 1.1))
    assert r[:5] == ["2026-09-30", 0.0, 0.0, 0.0238, 0.0] and round(r[5], 6) == 55          # rok temu był już ten sam poziom, urosła tylko marża: 64/480 wobec 46/420
    f = _fin9()
    f["r"]["rev"][0][-1], f["r"]["ni"][0][-1], f["r"]["sh"][0][-1] = 220.0, 30.0, 60.0
    assert sc.grow_row(f)[1:3] == [15.0, 1.0] and sc.grow_row(f)[4] == .2
    assert sc.grow_row({**f, "cur": "CNY"}) is None and sc.grow_row({**f, "q": f["q"][:8]}) is None and sc.grow_row(None) is None
    names, day = {f"T{i:03d}": "" for i in range(130)}, dt.date(2026, 12, 26)
    for i, t in enumerate(names):
        x = _fin9()
        x["r"]["rev"][0][-1], x["r"]["ni"][0][-1], x["r"]["sh"][0][-1] = 110 + i, 15 + i / 10, 60 - i / 10
        db.put(f"swing/fin/{t}", json.dumps(x))
    db.put("swing/fin_idx", {t: "2026-12-01" for t in names})
    monkeypatch.setattr(sc, "RAWQ", {"ts": 1, "q": {t: {"regularMarketPrice": 2 if t == "T129" else 20, "averageDailyVolume3Month": 1e6} for t in names}})
    monkeypatch.setattr(sc, "PRO", {"m": {}, "ts": {}})
    raw = sc.pro_growing(names, day)
    g = json.loads(db.get("swing/gro/j"))
    assert len(raw) == 130 and "T129" not in g and g["T128"][0] == 99 and g["T000"][0] < 5 and g["T128"][5] == 1          # za tania spółka bez oceny
    top = db.get("swing/grh/2026-12-26").split()
    assert "T128" in top and "T050" not in top and 24 <= len(top) <= 28
    sc.PRO["m"]["gro"], seen = raw, []
    monkeypatch.setattr(sc, "fb_get", lambda p, real=sc.fb_get: seen.append(p) or real(p))
    sc.pro_growing(names, day + dt.timedelta(days=3))
    assert not [p for p in seen if p.startswith("swing/fin/")] and list(db.get("swing/grh")) == ["2026-12-26"]          # nic nowego: bez czytania sprawozdań i bez drugiej listy w tym samym tygodniu


def test_rosnace_firmy_w_weekend_same_biora_kursy(sc, db, monkeypatch):
    names = {f"T{i:03d}": "" for i in range(130)}
    for i, t in enumerate(names):
        x = _fin9()
        x["r"]["rev"][0][-1], x["r"]["ni"][0][-1] = 110 + i, 15 + i / 10
        db.put(f"swing/fin/{t}", json.dumps(x))
    db.put("swing/fin_idx", {t: "2026-12-01" for t in names})
    monkeypatch.setattr(sc, "RAWQ", {"ts": 0, "q": {}})
    monkeypatch.setattr(sc, "EXCH", {t: "NYSE" for t in names})
    monkeypatch.setattr(sc, "yahoo_quotes", lambda ts: [{"symbol": t, "regularMarketPrice": 20, "averageDailyVolume3Month": 1e6} for t in ts])
    monkeypatch.setattr(sc, "PRO", {"m": {}, "ts": {}})
    assert len(sc.pro_growing(names, dt.date(2026, 12, 26))) == 130 and len(json.loads(db.get("swing/gro/j"))) == 130


def test_sprawdzian_rosnacych_tylko_z_wczesniejszych_list(sc):
    P = _ceny()
    meta = {t: {"s": f"S{i % 6}"} for i, t in enumerate(P)}
    R = sc.proba_rows(P, meta, {}, {}, {}, {"2026-09-01": " ".join(list(P)[:60])})
    D = [d for _, d, _, _, f in R if "gr" in f]
    assert D and min(D) > "2026-09-01" and max(D) <= "2026-09-22"


def test_surowce_i_waluty_rok_wstecz(sc, db, monkeypatch):
    idx = pd.date_range("2026-01-01", periods=80, freq="D")
    ok = pd.Series([4.0] * 80, idx)
    ok.iloc[[20, 40]] = [40.0, np.nan]                      # 21 stycznia (środa) zgubiony kurs, 10 lutego brak notowania
    r = sc.mk_row(ok, True)
    assert "2026-01-21" not in r and "2026-02-10" not in r and "2026-01-03" not in r and r["2026-01-22"] == 4.0
    assert sc.mk_row(ok, False)["2026-01-21"] == 40.0       # surowiec może naprawdę skoczyć: nie poprawiamy
    step = pd.Series([4.0] * 40 + [5.0] * 40, idx)
    assert len(sc.mk_row(step, True)) == len([d for d in idx if d.weekday() < 5])          # trwała zmiana kursu zostaje
    seen = []

    def bars(syms, period, interval):
        seen.append((len(syms), period, interval))
        return pd.concat({s: pd.DataFrame({"Close": ok if s == "USDPLN=X" else step.iloc[:10] if s == "KC=F" else step}) for s in syms if s != "CC=F"}, axis=1) if syms != ["CC=F"] else pd.DataFrame()
    monkeypatch.setattr(sc, "yf_download_bars", bars)
    assert sc.pro_markets() == len(sc.MK_KEYS) - 2 and seen == [(len(sc.MK_KEYS), "1y", "1d")] + [(1, "1y", "1d")] * 2          # zgubione symbole pyta jeszcze raz, pojedynczo
    j = json.loads(db.get("swing/mk/j"))
    assert "cocoa" not in j["k"] and "coffee" not in j["k"] and all(len(v) == len(j["d"]) for v in j["k"].values()) and j["k"]["usdpln"][j["d"].index("2026-01-21")] is None
    assert j["d"] == sorted(j["d"]) and set(sc.MK_KEYS) <= set(sc.TERM_SYMS)
    old = db.get("swing/mk/j")
    monkeypatch.setattr(sc, "yf_download_bars", lambda *a: None)
    assert sc.pro_markets() is None and db.get("swing/mk/j") == old          # awaria: zostają poprzednie dane


def test_wykresy_rynkow_od_doby_do_5_lat(sc, db, clock, monkeypatch):
    clock.set(2026, 12, 28, 5, 45)
    row = sc.mk_row(sc.fut_ok("es", pd.Series([7196.25, 7215.06, 7414.75], pd.to_datetime(["2026-12-17", "2026-12-18", "2026-12-21"]))), False)
    assert row == {"2026-12-17": 7196.25, "2026-12-21": 7414.75}                       # dzień wygaśnięcia kontraktu to nie ząbek na wykresie
    assert len(sc.fut_ok("spx", pd.Series([7215.06]))) == 1 and len(sc.fut_ok("es", pd.Series([7215.06, 7100.1, 7300.4]))) == 3
    asked = []

    def bars(syms, period, step):
        asked.append((period, step))
        idx = {"5m": pd.date_range("2026-12-23 14:30", "2026-12-28 10:40", freq="5min", tz="UTC"), "60m": pd.date_range("2026-11-30", "2026-12-28 10:00", freq="60min", tz="UTC"), "1wk": pd.date_range("2022-01-03", periods=250, freq="7D")}[step]
        d = {s: pd.DataFrame({"Close": pd.Series(100.0, idx)}) for s in syms}
        if step == "5m":
            d["^GSPC"].loc[idx >= pd.Timestamp("2026-12-24 18:00", tz="UTC"), "Close"] = np.nan              # indeks: ostatnia sesja była w Wigilię
        return pd.concat(d, axis=1)
    monkeypatch.setattr(sc, "yf_download_bars", bars)
    monkeypatch.setattr(sc, "PRO", {"m": None, "ts": {}})
    sc.pro_mk_more(clock.t)
    d, w, y = (json.loads(db.get(f"swing/{n}/j")) for n in ("mkd", "mkw", "mkl"))
    et = lambda t: pd.Timestamp(t * 300, unit="s", tz="UTC").tz_convert("America/New_York")
    assert len(d["es"][0]) == 288 and et(d["es"][0][-1]).strftime("%d %H:%M") == "28 05:40"                                   # futures: ostatnie 24 godziny
    assert {et(t).day for t in d["spx"][0]} == {24} and len(w["gold"][0]) == 168 and len(y["nq"][0]) == 250 and set(d) == set(sc.MK_KEYS)
    sc.pro_mk_more(clock.t + 300)
    assert len(asked) == 3
    sc.pro_mk_more(clock.t + 601)
    assert len(asked) == 4
    monkeypatch.setattr(sc, "yf_download_bars", lambda *a: None)
    sc.pro_mk_more(clock.t + 86400)
    assert json.loads(db.get("swing/mkd/j")) == d                                       # awaria: zostają poprzednie dane


def test_zysk_w_zlej_skali_i_dane_sprzed_roku(sc, db):
    # Arista: w dokumencie na walne zgromadzenie roczny zysk 3511 (w milionach), a w raportach pełne kwoty
    Q = {(y, i): 8e8 + 1e8 * i for y in (2025, 2026) for i in (1, 2, 3)}
    assert sc.ttm({2025: 3511}, Q, 2025, 4) is None and sc.ttm({2025: 3511}, Q, 2026, 3) is None and sc.ttm({2025: 3.5e9}, Q, 2025, 4) == 3.5e9
    assert sc.ttm({2025: 5e9}, {}, 2025, 4) == 5e9 and sc.ttm({}, Q, 2025, 4) is None                                  # bez kwartałów nie ma z czym porównać
    y = {"u": 1, "r": 1.18e10, "n": 4.75e9, "g": .3}
    assert sc.fin_pick([1.189e10, 3511, .28, "2026Q3"], y, "2025Q4") == (1.189e10, 4.75e9, .28, "2026Q3")
    assert sc.fin_pick([6.6e7, -9.7e9, .1, "2026Q3"], {"u": 1, "r": 6.6e7, "n": 2e6}, "2025Q4")[1] == 2e6             # jeden kwartał podany tysiąc razy za duży
    assert sc.fin_pick([1.4e8, -1.35e8, .1, "2026Q3"], {"u": 1, "r": 1.4e8, "n": 0}, "2025Q4")[1] == -1.35e8          # 0 z Yahoo to brak danych, a duża strata jest prawdziwa
    assert sc.fin_pick(None, {"u": 1, "r": 1.9e6, "n": 0}, "2025Q4") == (1.9e6, None, None, None)
    assert sc.fin_pick([5e8, 2e7, .5, "2025Q4"], {"u": 1, "r": 9e8, "n": 6e7, "g": .1}, "2025Q4") == (9e8, 6e7, .1, None)     # sprzed roku: nowsze z Yahoo
    assert sc.fin_pick([5e8, 2e7, .5, "2025Q4"], {"u": 0, "r": 9e11}, "2025Q4") == (5e8, 2e7, .5, "2025Q4")           # obca waluta: nie mieszamy


def test_cena_ponizej_dolara(sc):
    assert (sc.rp(.16342), sc.rp(13.0649), sc.rp(None), sc.rp(float("nan"))) == (.1634, 13.06, None, None)


def test_koszt_dlugu_bez_jednorazowych(sc, db, monkeypatch):
    assert sc.debt_cost([.055, .0591, .0714, .2191]) == round((.0591 + .0714) / 2, 4)          # CF: jeden kwartał z opłatą za wcześniejszą spłatę
    assert (sc.debt_cost([.05, .06, .07, .08]), sc.debt_cost([None, .2]), sc.debt_cost([.05, .05, None, None]), sc.debt_cost(None)) == (.08, .2, None, None)
    db.put("swing/kapm", {"j": json.dumps({"CF": [0, 0, 0, 0, 0, None, .2191, 0], "OK": [0, 0, 0, 0, 0, None, .05, 0]})})
    db.put("swing/kap/CF", json.dumps({"dlg": {"c": [.055, .0591, .0714, .2191]}}))
    monkeypatch.setitem(sc.PRO, "m", {"cik": {}})
    sc.pro_capital([])
    assert (sc.PRO["m"]["kapm"]["CF"][6], sc.PRO["m"]["kapm"]["OK"][6]) == (round((.0591 + .0714) / 2, 4), .05)


def test_listy_raportow_z_sec(sc, db, monkeypatch):
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    L = [("8-K", "2026-12-20", "2.02,9.01")] + [("4", "2026-12-19")] * 60 + [("10-Q", "2026-11-01")]
    rows = sc.sub_rows(subm(L))
    assert rows[0] == ["8-K", "2026-12-20", "2.02,9.01", "2026-12-20-0", "a.htm"] and len(rows) == 42 and rows[-1][0] == "10-Q"          # zgłoszeń szefów najwyżej 40
    assert sc.sub_rows(None) == [] and sc.sub_rows({"filings": {"recent": {"form": ["8-K"]}}}) == []
    today = sc.now_eastern().date()
    ago = lambda n: (today - dt.timedelta(days=n)).isoformat()
    seen = []
    monkeypatch.setattr(sc, "sec_get", lambda u, p=None: seen.append(u[-15:-5]) or subm(L[:1]))
    monkeypatch.setitem(sc.PRO, "m", {"cik": {"AAA": [1, 0, ""], "BBB": [2, 0, ""], "CCC": [3, 0, ""], "DDD": [4, 0, ""]}})
    db.put("swing/sub_idx", {"AAA": ago(1), "BBB": ago(5), "CCC": ago(5), "DDD": ago(5)})
    db.put("swing/ev", {"j": json.dumps({"rows": [["umowa", "CCC", ago(1), "", ""], ["umowa", "DDD", ago(9), "", ""]]})})
    assert sc.pro_subs(["AAA", "BBB", "CCC", "DDD"], ["BBB"]) == 2 and sorted(seen) == ["0000000002", "0000000003"]          # nasza spółka po 2 dniach, zdarzenie od razu
    row = json.loads(db.get("swing/sub/CCC"))
    assert row["c"] == 3 and row["d"] == today.isoformat() and row["r"][0][0] == "8-K" and db.get("swing/sub_idx/CCC") == today.isoformat()


def test_karta_dla_spolek_z_naszych_zakladek(sc, db, monkeypatch):
    q = {"BIG": {"regularMarketPrice": 10, "averageDailyVolume3Month": 1e6}, "TINY": {"regularMarketPrice": 1, "averageDailyVolume3Month": 1e5},
         "PUMP": {"regularMarketPrice": 1, "averageDailyVolume3Month": 1e5}}
    assert set(sc.co_rows(q)) == {"BIG"}
    monkeypatch.setitem(sc.LAST_PAYLOAD, "obj", {"results": [{"ticker": "SCAN"}]})
    db.put("swing/pump/rows", {"x": {"t": "PUMP"}})
    db.put("swing/buzz/rows", [{"ticker": "BUZZ"}])
    monkeypatch.setattr(sc, "CO_KEEP", set())
    monkeypatch.setattr(sc, "CO_KEEP_TS", [0.0])
    assert sc.co_keep() == {"SCAN", "PUMP", "BUZZ"} and set(sc.co_rows(q)) == {"BIG", "PUMP"}
