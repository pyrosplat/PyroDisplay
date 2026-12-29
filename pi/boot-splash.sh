#!/usr/bin/env bash
# PyroDisplay - quiet boot + animated boot splash for the Raspberry Pi kiosk.
# Hides the boot text and rainbow screen and shows a looping ring animation instead.
# Run after install.sh:   sudo bash ./pi/boot-splash.sh
# Undo:                   sudo bash ./pi/boot-splash.sh --remove
set -euo pipefail

say()  { printf '%s\n' "$*"; }
ok()   { printf '[OK] %s\n' "$*"; }
warn() { printf '[WARN] %s\n' "$*"; }
fail() { printf '[ERROR] %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "run with sudo:  sudo bash ./pi/boot-splash.sh"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

BOOT=/boot/firmware
[ -f "$BOOT/cmdline.txt" ] || BOOT=/boot
[ -f "$BOOT/cmdline.txt" ] || fail "cannot find cmdline.txt (looked in /boot/firmware and /boot)"
CMD="$BOOT/cmdline.txt"
CFG="$BOOT/config.txt"
THEME_DIR=/usr/share/plymouth/themes/pyrodisplay
MARK="# pyrodisplay-splash"
EXTRA="quiet splash loglevel=0 logo.nologo vt.global_cursor_default=0 plymouth.ignore-serial-consoles"

if [ "${1:-}" = "--remove" ]; then
    if [ -f "$CMD.pyrodisplay.bak" ]; then cp "$CMD.pyrodisplay.bak" "$CMD"; ok "Restored $CMD"; fi
    if [ -f "$CFG" ]; then
        sed -i "/$MARK/d" "$CFG"; ok "Removed splash lines from $CFG"
    fi
    rm -rf "$THEME_DIR"
    ok "Boot splash removed. Reboot to see normal boot text again."
    exit 0
fi

# --- packages ----------------------------------------------------------------
say "Installing Plymouth (the boot splash program)..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y >/dev/null
apt-get install -y --no-install-recommends plymouth >/dev/null || fail "could not install plymouth"
ok "Plymouth installed"

# --- theme -------------------------------------------------------------------
install -d "$THEME_DIR"
cp "$HERE"/splash/frame-*.png "$THEME_DIR/"
FRAMES=$(ls "$THEME_DIR"/frame-*.png | wc -l)
cat > "$THEME_DIR/pyrodisplay.plymouth" <<EOT
[Plymouth Theme]
Name=PyroDisplay
Description=Looping ring animation
ModuleName=script

[script]
ImageDir=$THEME_DIR
ScriptFile=$THEME_DIR/pyrodisplay.script
EOT
cat > "$THEME_DIR/pyrodisplay.script" <<EOT
Window.SetBackgroundTopColor(0, 0, 0);
Window.SetBackgroundBottomColor(0, 0, 0);
frames = $FRAMES;
for (i = 0; i < frames; i++) {
    n = "";
    if (i < 10) n = "0";
    img[i] = Image("frame-" + n + i + ".png");
}
sprite = Sprite();
sprite.SetX(Window.GetX() + Window.GetWidth() / 2 - img[0].GetWidth() / 2);
sprite.SetY(Window.GetY() + Window.GetHeight() / 2 - img[0].GetHeight() / 2);
tick = 0;
fun refresh_callback() {
    sprite.SetImage(img[Math.Int(tick / 2) % frames]);
    tick++;
}
Plymouth.SetRefreshFunction(refresh_callback);
EOT
if plymouth-set-default-theme pyrodisplay 2>/dev/null; then
    ok "Theme selected"
else
    warn "plymouth-set-default-theme failed; the default splash may show instead"
fi

# --- kernel command line (quiet, no logo, no cursor) -------------------------
[ -f "$CMD.pyrodisplay.bak" ] || cp "$CMD" "$CMD.pyrodisplay.bak"
line="$(tr -d '\n' < "$CMD")"
for word in $EXTRA; do
    key="${word%%=*}"
    case " $line " in *" $word "*|*" $key="*) ;; *) line="$line $word" ;; esac
done
# keep it on one line
printf '%s\n' "$line" > "$CMD"
ok "Quiet boot options added to $CMD (backup: $CMD.pyrodisplay.bak)"

# --- firmware: no rainbow splash ---------------------------------------------
if [ -f "$CFG" ] && ! grep -q "$MARK" "$CFG"; then
    printf '\n%s\ndisable_splash=1 %s\n' "$MARK" "$MARK" >> "$CFG"
fi
ok "Rainbow screen disabled"

# --- initramfs (only if this system boots with one) --------------------------
if grep -q '^[[:space:]]*auto_initramfs=1' "$CFG" 2>/dev/null || ls "$BOOT"/initramfs* >/dev/null 2>&1; then
    update-initramfs -u >/dev/null 2>&1 && ok "initramfs updated" || warn "could not update initramfs"
fi

say ""
ok "Done. Reboot to try it:  sudo reboot"
say "    If the screen shows nothing useful, undo with:  sudo bash ./pi/boot-splash.sh --remove"
