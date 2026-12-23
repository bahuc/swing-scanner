# Wypisuje tylko stan połączenia: bez klucza, nazwy bota i danych rozmów.
import json, os, re, urllib.request, urllib.error
raw = os.environ.get("TELEGRAM_BOT_TOKEN", ""); t = raw.strip()
print("TG sekret ustawiony:", bool(t), "| format ok:", bool(re.fullmatch(r"\d{6,12}:[A-Za-z0-9_-]{30,50}", t)), "| białe znaki w środku:", bool(re.search(r"\s", t)), "| ma dwukropek:", ":" in t, "| zaczyna się cyfrą:", t[:1].isdigit())
print("TG SYNC_CODE:", os.environ["MA_SYNC"], "| CHAT_ID:", os.environ["MA_CHAT"])
def call(m):
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{t}/{m}", timeout=15) as r: return r.status, json.load(r)
    except urllib.error.HTTPError as e: return e.code, {}
    except Exception as e: return type(e).__name__, {}
if t:
    print("TG getMe:", call("getMe")[0])
    c, j = call("getUpdates"); u = j.get("result", [])
    print("TG getUpdates:", c, "| wiadomości:", len(u), "| prywatne:", sum((x.get("message") or {}).get("chat", {}).get("type") == "private" for x in u))
    print("TG webhook ustawiony:", bool((call("getWebhookInfo")[1].get("result") or {}).get("url")))
