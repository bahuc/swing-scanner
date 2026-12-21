#!/bin/bash
cd "$(dirname "$0")"
python3 -m pip install -r requirements.txt
python3 swing_scanner_v6.py --serve --open
