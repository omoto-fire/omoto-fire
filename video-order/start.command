#!/bin/bash
# ダブルクリックで起動（macOS）。初回だけ config.json を作る。
cd "$(dirname "$0")"
[ -f config.json ] || cp config.example.json config.json
exec python3 server.py
