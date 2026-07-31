#!/usr/bin/env bash
# Stop jobbot: the server, any apply workers, and their Chrome windows.
# Your own Chrome is never touched — only browsers using jobbot's profile dirs.
cd "$(dirname "$0")"
pkill -f "$PWD/.venv"                 2>/dev/null
pkill -f "app.server"                 2>/dev/null
pkill -f "user-data-dir=$PWD/data"    2>/dev/null
sleep 2
pkill -9 -f "$PWD/.venv"              2>/dev/null
pkill -9 -f "user-data-dir=$PWD/data" 2>/dev/null
echo "stopped."
