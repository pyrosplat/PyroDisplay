# PyroDisplay

A marquee for your Steam Machine. A small 480x1920 screen shows what you are playing: cover art, players online, play time, achievements, temps. It plays a startup animation at boot, an effect on every achievement, and shows recent games, weather and more when idle.

The PC runs a small server and serves one web page. A Raspberry Pi is just a kiosk browser pointed at it.

```
Steam Machine (Bazzite)  --  LAN  -->  Raspberry Pi  -->  8.8" 480x1920 display
```

## You need

- Bazzite / any systemd Linux, or Windows 10/11 (Python 3.8+ only for the script installs)
- Raspberry Pi 3B or newer, fresh Raspberry Pi OS Lite
- A free [Steam Web API key](https://steamcommunity.com/dev/apikey) and a public Steam profile (game details public)
- Optional: [SteamGridDB key](https://www.steamgriddb.com/profile/preferences/api) for non-Steam game art

## Install

**Easiest: the [download page](https://pyrosplat.github.io/PyroDisplay/)**. It picks the right file for your device (enable GitHub Pages: Settings > Pages > main branch, `/docs`). **The desktop app** (Windows or Linux): from the [latest Release](https://github.com/pyrosplat/PyroDisplay/releases/latest): `PyroDisplay_x.y.z_x64-setup.exe` for Windows, `.deb` or `.AppImage` for Linux (use the AppImage on Bazzite). It needs no Python on Windows. On first start it asks what the PC is for: **run PyroDisplay for this PC** (the server, on the computer you play on) and/or **also show the display on this PC** (e.g. a second monitor). A PC that only shows another one runs no server and needs no firewall change. Change it any time in the app window. It sits in the system tray, starts at login if you tick it, and lets you switch between your computers ("Find computers on my network"). Allow it through the firewall when asked. Windows may warn about an unknown publisher because the installer is not code-signed. Use either the app or the scripts below on one PC, not both.

**Android app** (phone or tablet as a second screen). Download `PyroDisplay-x.y.z.apk` from the same Release, allow "install unknown apps" for your browser, and open it. It finds your computers on the Wi-Fi, runs full screen and keeps the screen on. Long-press for the menu (switch computer, settings, app update).

**Or with scripts:**

**PC (Bazzite / Linux):**

```bash
git clone https://github.com/pyrosplat/PyroDisplay.git
cd PyroDisplay
./steamos/install.sh
```

**PC (Windows)**, in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File windows\install.ps1
```

**Raspberry Pi:**

```bash
git clone https://github.com/pyrosplat/PyroDisplay.git
cd PyroDisplay
sudo ./pi/install.sh http://PC-IP:8765
sudo reboot
```

Optional on the Pi: `sudo bash ./pi/boot-splash.sh` swaps the boot text for a looping animation (`--remove` undoes it).

Give your devices a DHCP reservation. Windows temps come from MSI Afterburner (left running); without it they are hidden.

## Use

- **Settings:** open `http://PC-IP:8765/settings` on any device. Changes apply instantly.
- **Other screens:** open `http://PC-IP:8765/` on any monitor, tablet or phone. It fits portrait or landscape (`?orient=landscape` to force).
- **Borderless app:** `msedge.exe --app=http://PC-IP:8765/ --start-fullscreen` (Windows installer makes this shortcut), or `chromium --app=...` on Linux. On a phone, tap the full-screen button; a true installed app needs https.

## Features

- Game art, players, session and total time, achievements, CPU/GPU temps
- 8 themes, 5 startup animations (or your own video), 12 fonts or your own
- Friends online with cards, popups and a "WITH" chip (names show on screen; turn off if others can see)
- Idle screens: recent games (last 5), weather, live countdowns (days plus a ticking HH:MM:SS, optional time of day), rarest achievement, QR code to open settings
- Animated backgrounds in your theme colours for the idle screens (aurora, drifting stars, waves, neon grid, or random), and your Steam profile background on the logo screen
- Session recap after games of 5+ minutes
- Night mode (dim or dark on a schedule) and pixel shift against burn-in
- Settings backup and restore (display settings only, never keys)

Weather uses Open-Meteo (no key); set a city or ZIP in Settings. Preview any screen with `/?preview=countdown`, `rarest`, `qr`, `recap`, `night`, `weather`, `logo` or `friends`.

Custom logo: put `logo.svg` or `logo.png` in `~/.local/share/pyrodisplay/` (Windows: `%LOCALAPPDATA%\PyroDisplay\`). Videos: MP4 (H.264), 5-15 s, under 20 MB, made for your screen shape. Non-Steam games: add them to Steam.

## Updates

Updates are manual: Settings > Updates shows when a new release exists and installs it on request (tested first, rolled back if it fails). Turn on "Install updates automatically" there if you prefer. To publish: match `server/VERSION` to a new tag, push, create a Release. Config is in `~/.config/pyrodisplay/config.json` (Windows: `%APPDATA%\PyroDisplay\`).

## Troubleshooting

- **Pi black screen / cannot connect:** `journalctl -u pyrodisplay-kiosk -b`. Open port 8765 on the PC (`sudo firewall-cmd --permanent --add-port=8765/tcp && sudo firewall-cmd --reload`; Windows: the installer prints the command) and check `http://PC-IP:8765/health`.
- **No achievements:** the Status box in Settings shows what is missing.
- **Logs:** `journalctl --user -u pyrodisplay -f` (Windows: `%LOCALAPPDATA%\PyroDisplay\pyrodisplay.log`)
- **Try without Steam:** `python3 server/pyrodisplay.py --demo`

## Support and license

Made by PyroSplat. [ko-fi.com/pyrocac](https://ko-fi.com/pyrocac)

CC BY-NC-SA 4.0: free for personal use with credit, not for commercial use. See `LICENSE`. QR generator: Nayuki's QR Code library (MIT, in `server/qrcodegen.py`).
