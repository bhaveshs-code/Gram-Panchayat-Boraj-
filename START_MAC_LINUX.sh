#!/bin/sh
# Starts the Gram Panchayat Boraj website server (Mac / Linux).
cd "$(dirname "$0")"
PY=python3
command -v python3 >/dev/null 2>&1 || PY=python
$PY server.py check || { echo; echo "Fix the problem shown above (lines starting with FAIL), then run this again."; exit 1; }
echo
echo "Keep this window open while the website is in use. FIRST TIME ONLY: write down the ADMIN PASSWORD shown below."
echo
( sleep 2; ( command -v xdg-open >/dev/null 2>&1 && xdg-open http://127.0.0.1:${PORT:-8000} ) || ( command -v open >/dev/null 2>&1 && open http://127.0.0.1:${PORT:-8000} ) ) >/dev/null 2>&1 &
exec $PY server.py
