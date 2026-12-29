#!/usr/bin/env bash
# Starts the PyroDisplay server.
# If a freshly auto-updated build keeps failing to start, roll back to the previous build.
BASE="${PYRODISPLAY_DATA_DIR:-$HOME/.local/share/pyrodisplay}"
APP="$BASE/app"

if [ -f "$APP.pending" ]; then
    n=$(cat "$APP.pending" 2>/dev/null || echo 0)
    n=$((n + 1))
    echo "$n" > "$APP.pending"
    if [ "$n" -gt 3 ] && [ -d "$APP.prev" ]; then
        echo "pyrodisplay: new build failed to start $((n - 1)) times, rolling back"
        rm -rf "$APP.bad"
        mv "$APP" "$APP.bad"
        mv "$APP.prev" "$APP"
        rm -f "$APP.pending"
    fi
fi

exec python3 -u "$APP/pyrodisplay.py"
