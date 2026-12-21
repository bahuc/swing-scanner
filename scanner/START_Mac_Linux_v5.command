#!/bin/bash
cd "$(dirname "$0")"
echo "Instaluję/aktualizuję biblioteki (za pierwszym razem trwa dłużej)..."
python3 -m pip install -q yfinance pandas requests pytrends tzdata 2>/dev/null \
  || python3 -m pip install -q --user --break-system-packages yfinance pandas requests pytrends tzdata
echo "Uruchamiam Swing Scanner – strona otworzy się w przeglądarce."
python3 swing_scanner_v5.py --serve --open
