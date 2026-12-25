"""Jednorazowe sprawdzenie: które darmowe serwisy z newsami odpowiadają z GitHub Actions."""
import re, time, email.utils as eu, datetime as dt, xml.etree.ElementTree as ET, concurrent.futures as cf, requests, json
UA = {"User-Agent": "Mozilla/5.0 (compatible; rss-reader/1.0)", "Accept": "application/rss+xml, application/xml, text/xml, */*"}
G = "https://news.google.com/rss/search?q=%s&hl=%s"
F = {
 "cnbc_top": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
 "cnbc_rynki": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258",
 "cnbc_invest": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839069",
 "mw_top": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
 "mw_puls": "https://feeds.content.dowjones.io/public/rss/mw_marketpulse",
 "mw_real": "https://feeds.content.dowjones.io/public/rss/mw_realtimeheadlines",
 "wsj_rynki": "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain",
 "bloomberg": "https://feeds.bloomberg.com/markets/news.rss",
 "ft": "https://www.ft.com/markets?format=rss",
 "nyt": "https://rss.nytimes.com/services/xml/rss/nyt/Business.xml",
 "bbc": "https://feeds.bbci.co.uk/news/business/rss.xml",
 "guardian": "https://www.theguardian.com/uk/business/rss",
 "yahoo": "https://finance.yahoo.com/news/rssindex",
 "investing": "https://www.investing.com/rss/news_25.rss",
 "investing_pl": "https://pl.investing.com/rss/news_25.rss",
 "sa_rynek": "https://seekingalpha.com/market_currents.xml",
 "sa_mu": "https://seekingalpha.com/api/sa/combined/MU.xml",
 "nasdaq": "https://www.nasdaq.com/feed/rssoutbound?category=Markets",
 "nasdaq_mu": "https://www.nasdaq.com/feed/rssoutbound?symbol=MU",
 "benzinga": "https://www.benzinga.com/feed",
 "investinglive": "https://investinglive.com/feed/news",
 "fed": "https://www.federalreserve.gov/feeds/press_all.xml",
 "globenewswire": "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies",
 "prnewswire": "https://www.prnewswire.com/rss/news-releases-list.rss",
 "bankier": "https://www.bankier.pl/rss/wiadomosci.xml",
 "bankier_gielda": "https://www.bankier.pl/rss/gielda.xml",
 "parkiet": "https://www.parkiet.com/rss_main",
 "money": "https://www.money.pl/rss/rss.xml",
 "bi_pl": "https://businessinsider.com.pl/.feed",
 "google_mu": G % ("Micron+MU+stock+when:3d", "en-US&gl=US&ceid=US:en"),
 "google_uuuu": G % ("%22Energy+Fuels%22+UUUU+when:7d", "en-US&gl=US&ceid=US:en"),
 "google_pl": G % ("Wall+Street+when:2d", "pl&gl=PL&ceid=PL:pl"),
 "google_mu_pl": G % ("Micron+akcje+when:7d", "pl&gl=PL&ceid=PL:pl"),
}
def one(kv):
    k, u = kv; t0 = time.time()
    try:
        r = requests.get(u, headers=UA, timeout=15); n = k + f" http={r.status_code} {len(r.content)//1024}kB {time.time()-t0:.1f}s"
        root = ET.fromstring(r.content); it = root.findall(".//item") or [e for e in root.iter() if e.tag.endswith("}entry")]
        ages, out = [], []
        for x in it:
            d = x.findtext("pubDate") or next((c.text for c in x if c.tag.endswith("date") or c.tag.endswith("updated")), None)
            try: ts = eu.parsedate_to_datetime(d)
            except Exception:
                try: ts = dt.datetime.fromisoformat(d.replace("Z", "+00:00"))
                except Exception: ts = None
            if ts:
                if not ts.tzinfo: ts = ts.replace(tzinfo=dt.timezone.utc)
                ages.append((dt.datetime.now(dt.timezone.utc) - ts).total_seconds() / 3600)
            out.append((x.findtext("title") or "").strip()[:110])
        return n + f" wpisów={len(it)} najnowszy={min(ages):.1f}h mediana={sorted(ages)[len(ages)//2]:.0f}h" * bool(ages) + "" + "\n      " + "\n      ".join(out[:3])
    except Exception as e:
        return k + f" BŁĄD {type(e).__name__} {str(e)[:100]}" + (f" http={r.status_code}" if "r" in dir() else "")
with cf.ThreadPoolExecutor(8) as ex:
    for s in ex.map(one, F.items()): print(s)
import yfinance as yf
from yfinance.data import YfData
print("yfinance", yf.__version__)
for n in yf.Ticker("MU").news[:2]: print(json.dumps(n, ensure_ascii=False)[:900])
S = "^GSPC,^IXIC,^DJI,^RUT,^VIX,^TNX,^IRX,CL=F,BZ=F,NG=F,GC=F,SI=F,HG=F,DX-Y.NYB,EURUSD=X,GBPUSD=X,USDPLN=X,GBPPLN=X,BTC-USD,ETH-USD,ES=F,NQ=F,MU,UUUU"
try:
    q = YfData().get("https://query1.finance.yahoo.com/v7/finance/quote", params={"symbols": S}).json()["quoteResponse"]["result"]
    for x in q: print(x["symbol"], x.get("regularMarketPrice"), x.get("regularMarketChangePercent"), x.get("marketState"), x.get("regularMarketTime"))
    print(json.dumps(q[-1])[:3500])
except Exception as e: print("quote", e)
i = yf.Ticker("MU").info; print(sorted(i))
print({k: i.get(k) for k in "trailingPE forwardPE trailingEps forwardEps totalRevenue revenueGrowth earningsGrowth profitMargins grossMargins operatingMargins freeCashflow totalCash totalDebt debtToEquity currentRatio returnOnEquity targetMeanPrice targetLowPrice targetHighPrice numberOfAnalystOpinions recommendationKey dividendYield beta fiftyTwoWeekHigh heldPercentInsiders heldPercentInstitutions".split()})
for n in ("quarterly_income_stmt", "earnings_dates"):
    try: print(getattr(yf.Ticker("MU"), n).head(8).to_string()[:2500])
    except Exception as e: print(n, type(e).__name__, e)
