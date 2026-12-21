@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PY=python
where python >nul 2>nul || set PY=py -3
echo Instaluje/aktualizuje biblioteki (tylko za pierwszym razem trwa dluzej)...
%PY% -m pip install -q yfinance pandas requests pytrends tzdata
echo Uruchamiam Swing Scanner - strona otworzy sie w przegladarce.
%PY% swing_scanner_v5.py --serve --open
pause
