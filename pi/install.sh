#!/usr/bin/env bash
# PyroDisplay - Raspberry Pi kiosk installer
# For a fresh Raspberry Pi OS Lite. Boots straight into a full-screen browser
# that shows the page served by your Steam Machine. The Pi runs no other software.
#
# Usage: sudo ./install.sh [http://STEAM-MACHINE-IP:8765]
set -euo pipefail

say()  { printf '%s\n' "$*"; }
ok()   { printf '[OK] %s\n' "$*"; }
fail() { printf '[ERROR] %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "run with sudo:  sudo ./install.sh http://STEAM-MACHINE-IP:8765"
command -v apt-get >/dev/null || fail "this installer needs a Debian based system (Raspberry Pi OS)"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KIOSK_USER="${SUDO_USER:-pi}"
id "$KIOSK_USER" >/dev/null 2>&1 || fail "user '$KIOSK_USER' not found"

URL="${1:-}"
if [ -z "$URL" ]; then
    read -r -p "Steam Machine address (example http://192.168.1.50:8765): " URL < /dev/tty
fi
URL="${URL%/}"
printf '%s' "$URL" | grep -Eq '^https?://[A-Za-z0-9._-]+(:[0-9]{1,5})?$' || fail "address must look like http://192.168.1.50:8765"

say "Installing packages (this can take a few minutes)..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
if ! apt-get install -y --no-install-recommends cage chromium fonts-liberation fonts-dejavu-core; then
    apt-get install -y --no-install-recommends cage chromium-browser fonts-liberation fonts-dejavu-core
fi
BROWSER="$(command -v chromium || command -v chromium-browser || true)"
[ -n "$BROWSER" ] || fail "Chromium was not installed"
CAGE="$(command -v cage)"
ok "Packages installed ($BROWSER)"

install -d /opt/pyrodisplay
sed "s|__SERVER_URL__|$URL|g" "$HERE/loader.html" > /opt/pyrodisplay/loader.html
chmod 644 /opt/pyrodisplay/loader.html
usermod -aG video,render "$KIOSK_USER" 2>/dev/null || true
ok "Loader page installed (server: $URL)"

# Invisible mouse pointer theme, so no arrow ever shows on the display
CURSOR_DIR=/usr/share/icons/pyroblank
install -d "$CURSOR_DIR/cursors"
printf '[Icon Theme]\nName=pyroblank\n' > "$CURSOR_DIR/index.theme"
python3 - "$CURSOR_DIR/cursors/left_ptr" <<'PY'
import struct, sys
# Xcursor file with one fully transparent 24x24 image (a 1x1 image is rejected by some newer compositors)
W = H = 24
image = struct.pack("<IIIIIIIII", 36, 0xfffd0002, W, 1, W, H, 0, 0, 0) + b"\x00" * (W * H * 4)
header = b"Xcur" + struct.pack("<III", 16, 0x10000, 1)
toc = struct.pack("<III", 0xfffd0002, W, 16 + 12)
open(sys.argv[1], "wb").write(header + toc + image)
PY
for n in default arrow top_left_arrow pointer hand hand1 hand2 text xterm watch wait progress crosshair grab grabbing move fleur; do
    ln -sf left_ptr "$CURSOR_DIR/cursors/$n"
done
# Also make it the default cursor theme for programs that ignore XCURSOR_THEME
install -d /usr/share/icons/default
printf '[Icon Theme]\nName=Default\nInherits=pyroblank\n' > /usr/share/icons/default/index.theme
ok "Invisible pointer theme installed"

# Remember the PC's orientation setting on this Pi, so the waiting screen matches it even while the PC is off
cat > /opt/pyrodisplay/refresh-orient.sh <<EOS
#!/bin/sh
# Copies the orientation setting from the PC when it answers, otherwise keeps the last one
J=\$(curl -fsS -m 4 "$URL/api/orient" 2>/dev/null) || exit 0
case "\$J" in *orientation*) printf 'window.PD_ORIENT=%s;\n' "\$J" > /opt/pyrodisplay/orient.js ;; esac
exit 0
EOS
chmod 755 /opt/pyrodisplay/refresh-orient.sh
[ -f /opt/pyrodisplay/orient.js ] || echo 'window.PD_ORIENT={};' > /opt/pyrodisplay/orient.js
chown "$KIOSK_USER" /opt/pyrodisplay/orient.js
chmod 644 /opt/pyrodisplay/orient.js
sh /opt/pyrodisplay/refresh-orient.sh || true
ok "Orientation is remembered between boots"

cat > /etc/systemd/system/pyrodisplay-kiosk.service <<EOF
[Unit]
Description=PyroDisplay kiosk
After=systemd-user-sessions.service plymouth-quit-wait.service getty@tty1.service
Conflicts=getty@tty1.service

[Service]
User=$KIOSK_USER
PAMName=login
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes
TTYVTDisallocate=yes
StandardInput=tty-fail
StandardOutput=journal
StandardError=journal
UtmpIdentifier=tty1
UtmpMode=user
Environment=WLR_LIBINPUT_NO_DEVICES=1
Environment=XCURSOR_THEME=pyroblank
Environment=XCURSOR_SIZE=24
ExecStartPre=-/opt/pyrodisplay/refresh-orient.sh
ExecStart=$CAGE -s -- $BROWSER --kiosk --noerrdialogs --disable-infobars --no-first-run --disable-session-crashed-bubble --disable-features=Translate,TranslateUI --ozone-platform=wayland --user-data-dir=/tmp/pyrodisplay-chromium --overscroll-history-navigation=0 --disable-pinch --password-store=basic file:///opt/pyrodisplay/loader.html
Restart=always
RestartSec=3

[Install]
WantedBy=graphical.target
Alias=display-manager.service
EOF

systemctl daemon-reload
systemctl enable pyrodisplay-kiosk.service
systemctl set-default graphical.target
ok "Kiosk service enabled"

say ""
ok "Done. Reboot to start the display:  sudo reboot"
say "    Optional animated boot screen (hides the boot text):  sudo bash ./pi/boot-splash.sh"
say "    If the screen stays black, check:  journalctl -u pyrodisplay-kiosk -b"
