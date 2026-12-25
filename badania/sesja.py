"""Jednorazowa próba: celowo zepsuty klucz Yahoo ma się sam odnowić. Nic nie zapisuje do bazy."""
import sys; sys.path.insert(0, ".")
import swing_scanner_v13 as sc
from yfinance.data import YfData
print("WYNIK start", len(sc.yahoo_quotes(["AAPL", "MSFT"])))
y = YfData(); y._crumb = "zly.klucz"
print("WYNIK bez naprawy", y.get("https://query2.finance.yahoo.com/v7/finance/quote", params={"symbols": "AAPL"}).status_code)
for k in range(2):
    y._crumb = '{"finance":{"error":"Unauthorized"}}'; y._session.cookies.clear()
    print("WYNIK po zepsuciu", k, len(sc.yahoo_quotes(["AAPL", "MSFT"])), "odnowień", sc.YSES["n"])
print("WYNIK spółka", sc.quote_summary("NVDA")["financialData"]["totalRevenue"], "kafelki", len(sc.term_tiles()))
