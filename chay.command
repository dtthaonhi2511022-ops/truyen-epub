#!/bin/bash
cd "$(dirname "$0")"
python3 -m pip install -r requirements.txt -q --break-system-packages 2>/dev/null || python3 -m pip install -r requirements.txt -q
python3 app.py
