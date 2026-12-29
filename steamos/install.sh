#!/usr/bin/env bash
# PyroDisplay - Steam Machine installer (Bazzite / SteamOS / any systemd Linux)
# Usage: ./install.sh            install or reinstall (keeps your config)
#        ./install.sh --uninstall
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BASE="$HOME/.local/share/pyrodisplay"
CONF_DIR="$HOME/.config/pyrodisplay"
CONF="$CONF_DIR/config.json"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT="$UNIT_DIR/pyrodisplay.service"

say()  { printf '%s\n' "$*"; }
ok()   { printf '[OK] %s\n' "$*"; }
fail() { printf '[ERROR] %s\n' "$*" >&2; exit 1; }

if [ "${1:-}" = "--uninstall" ]; then
    systemctl --user disable --now pyrodisplay.service 2>/dev/null || true
    rm -f "$UNIT"
    systemctl --user daemon-reload || true
    rm -rf "$BASE"
    ok "PyroDisplay removed (your settings are kept in $CONF_DIR)"
    exit 0
fi

command -v python3 >/dev/null || fail "python3 is required"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' || fail "Python 3.8 or newer is required"
command -v systemctl >/dev/null || fail "systemd is required"
[ -f "$REPO_DIR/server/pyrodisplay.py" ] || fail "run this from a PyroDisplay checkout (server/ not found)"

# --- program files -----------------------------------------------------------
systemctl --user stop pyrodisplay.service 2>/dev/null || true
mkdir -p "$BASE" "$CONF_DIR" "$UNIT_DIR"
rm -rf "$BASE/app" "$BASE/app.prev" "$BASE/app.pending" "$BASE/app.new" "$BASE/app.bad"
cp -r "$REPO_DIR/server" "$BASE/app"
find "$BASE/app" -name '__pycache__' -type d -prune -exec rm -rf {} +
install -m 755 "$REPO_DIR/steamos/pyrodisplay-run.sh" "$BASE/pyrodisplay-run.sh"
ok "Program installed to $BASE"

# --- config ------------------------------------------------------------------
if [ ! -f "$CONF" ]; then
    cp "$REPO_DIR/config.example.json" "$CONF"
    chmod 600 "$CONF"
    say ""
    say "Steam Web API key (free): https://steamcommunity.com/dev/apikey"
    say "Needed for achievements, total play time and the last played game."
    read -r -p "API key (Enter to skip): " api_key < /dev/tty || api_key=""
    say "SteamGridDB key (optional, art for non-Steam games): https://www.steamgriddb.com/profile/preferences/api"
    read -r -p "SteamGridDB key (Enter to skip): " sgdb_key < /dev/tty || sgdb_key=""
    PD_API="$api_key" PD_SGDB="$sgdb_key" PD_CONF="$CONF" python3 - <<'PY'
import json, os
path = os.environ["PD_CONF"]
cfg = json.load(open(path))
if os.environ["PD_API"].strip():
    cfg["steam_api_key"] = os.environ["PD_API"].strip()
if os.environ["PD_SGDB"].strip():
    cfg["steamgriddb_key"] = os.environ["PD_SGDB"].strip()
json.dump(cfg, open(path, "w"), indent=2)
open(path, "a").write("\n")
PY
    ok "Config written to $CONF"
else
    ok "Keeping existing config $CONF"
fi
PORT=$(python3 -c "import json;print(json.load(open('$CONF')).get('port', 8765))")

# --- service -----------------------------------------------------------------
cat > "$UNIT" <<EOF
[Unit]
Description=PyroDisplay server
StartLimitIntervalSec=0

[Service]
ExecStart=%h/.local/share/pyrodisplay/pyrodisplay-run.sh
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now pyrodisplay.service
ok "Service enabled and started"

# Start at boot without needing a login session
if ! loginctl enable-linger "$USER" 2>/dev/null; then
    sudo loginctl enable-linger "$USER" || say "[WARN] Could not enable linger; the service may only start after login."
fi

# --- firewall ----------------------------------------------------------------
if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
    say ""
    read -r -p "Open port $PORT/tcp in the firewall so the Pi can connect? (needs sudo) [Y/n] " yn < /dev/tty || yn="y"
    case "${yn:-y}" in
        [Nn]*) say "Skipped. The Pi will not reach the server until port $PORT is open." ;;
        *) sudo firewall-cmd --permanent --add-port="$PORT/tcp" && sudo firewall-cmd --reload && ok "Port $PORT opened" ;;
    esac
fi

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
say ""
ok "Done. Server address for the Pi: http://${IP:-<this-machine-ip>}:$PORT"
say "    Settings page:  http://${IP:-<this-machine-ip>}:$PORT/settings"
say "    Tip: give this machine a DHCP reservation so the address never changes."
