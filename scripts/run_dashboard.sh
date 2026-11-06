#!/usr/bin/env bash
# Git Bash launcher
cd "$(dirname "$0")/.." || exit 1
exec .venv/Scripts/python.exe -m streamlit run src/studioos/dashboard/app.py --server.address localhost
