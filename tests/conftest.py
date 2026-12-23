"""Wspólne narzędzia testów: ładowanie najnowszego skanera, atrapa bazy Firebase, sztuczny zegar.

Testy nie łączą się z internetem: każde prawdziwe zapytanie HTTP poza localhost kończy się błędem.
"""
import datetime as dt
import importlib.util
import json
import re
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent
ET = ZoneInfo("America/New_York")


def newest_scanner():
    files = [(int(m.group(1)), p) for p in ROOT.glob("swing_scanner_v*.py")
             if (m := re.fullmatch(r"swing_scanner_v(\d+)\.py", p.name))]
    assert files, "Brak pliku swing_scanner_vNN.py w głównym katalogu"
    return max(files)[1]


@pytest.fixture
def sc(monkeypatch):
    """Świeżo załadowany moduł skanera (bez stanu z innych testów) i bez dostępu do sieci."""
    for k in ("FIREBASE_DB_URL", "FIREBASE_SERVICE_ACCOUNT", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
              "SYNC_CODE", "ALERT_QUIET", "ALERT_MIN_SCORE", "ALERT_PM_GAP", "X_BEARER_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    spec = importlib.util.spec_from_file_location("scanner_under_test", newest_scanner())
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "scanner_under_test", mod)
    spec.loader.exec_module(mod)

    def no_yahoo(*a, **kw):
        raise ConnectionError("test próbował połączyć się z Yahoo")

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(download=no_yahoo))

    real = requests.Session.request

    def guarded(self, method, url, *a, **kw):
        if urlparse(url).hostname != "127.0.0.1":
            raise requests.ConnectionError(f"test próbował połączyć się z {urlparse(url).hostname}")
        return real(self, method, url, *a, **kw)

    monkeypatch.setattr(requests.Session, "request", guarded)
    return mod


# ---------------------------------------------------------------- atrapa RTDB
def _strip(o):
    """Jak prawdziwa baza: null, puste listy i puste obiekty znikają."""
    if isinstance(o, dict):
        d = {k: _strip(v) for k, v in o.items()}
        return {k: v for k, v in d.items() if v is not None} or None
    if isinstance(o, list):
        items = [_strip(v) for v in o]
        return items if any(v is not None for v in items) else None
    return o


class FakeRTDB:
    def __init__(self):
        self.data, self.puts = {}, []

    def get(self, path):
        node = self.data
        for k in path.strip("/").split("/"):
            if not isinstance(node, dict) or k not in node:
                return None
            node = node[k]
        return node

    def put(self, path, value):
        self.puts.append(path)
        *parents, last = path.strip("/").split("/")
        node = self.data
        for k in parents:
            node = node.setdefault(k, {})
        value = _strip(value)
        if value is None:
            node.pop(last, None)
        else:
            node[last] = value


@pytest.fixture
def db(sc, monkeypatch):
    """Lokalny serwer HTTP udający Firebase; skaner jest już z nim połączony."""
    fake = FakeRTDB()

    class H(BaseHTTPRequestHandler):
        def _reply(self, obj):
            body = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")      # strona w testach ma inny adres
            self.end_headers()
            self.wfile.write(body)

        def _path(self):
            return urlparse(self.path).path.removesuffix(".json")

        def do_GET(self):
            self._reply(fake.get(self._path()))

        def do_OPTIONS(self):                                        # przeglądarka pyta o zgodę przed zapisem
            self.send_response(200)
            for h, v in (("Origin", "*"), ("Methods", "GET, PUT, PATCH"), ("Headers", "*")):
                self.send_header(f"Access-Control-Allow-{h}", v)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_PUT(self):
            obj = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            fake.put(self._path(), obj)
            self._reply(obj)

        def do_PATCH(self):
            obj = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            for k, v in obj.items():
                fake.put(f"{self._path()}/{k}", v)
            self._reply(obj)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setenv("FIREBASE_DB_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("FIREBASE_EMULATOR", "1")
    sc.fb_init()
    yield fake
    srv.shutdown()
    srv.server_close()


# ---------------------------------------------------------------- zegar
class Clock:
    """Sztuczny czas: sleep() tylko przesuwa wskazówki."""

    def __init__(self, sc, monkeypatch):
        self.t = 0.0
        monkeypatch.setattr(sc, "now_eastern", self.now)
        fake_time = type("T", (), {"time": staticmethod(lambda: self.t), "sleep": staticmethod(self.advance)})
        monkeypatch.setattr(sc, "time", fake_time)

    def set(self, *ymdhms):
        self.t = dt.datetime(*ymdhms, tzinfo=ET).timestamp()

    def now(self):
        return dt.datetime.fromtimestamp(self.t, ET)

    def advance(self, seconds):
        self.t += seconds


@pytest.fixture
def clock(sc, monkeypatch):
    return Clock(sc, monkeypatch)


# ---------------------------------------------------------------- dane
def daily(closes, volumes=1_000_000, spread=1.0, end="2026-12-22"):
    """Notowania dzienne: maksimum/minimum = zamknięcie ± spread."""
    c = np.asarray(closes, dtype=float)
    v = np.full(len(c), float(volumes)) if np.isscalar(volumes) else np.asarray(volumes, dtype=float)
    return pd.DataFrame({"Open": c, "High": c + spread, "Low": c - spread, "Close": c, "Volume": v},
                        index=pd.bdate_range(end=end, periods=len(c)))


def bars(rows):
    """Świece 5-min z listy (tekstowy czas ET, cena, wolumen)."""
    idx = pd.DatetimeIndex([pd.Timestamp(t, tz="America/New_York") for t, _, _ in rows])
    p = [float(x) for _, x, _ in rows]
    return pd.DataFrame({"Open": p, "High": p, "Low": p, "Close": p, "Volume": [float(v) for *_, v in rows]}, index=idx)
