# PyroDisplay

A live marquee for your Steam games. Shows what you are playing, achievements, friends, weather and more on a small screen, a second monitor, a phone or a tablet.

<p align="center"><img src="docs/img/playing-wide.png" alt="PyroDisplay showing the last played game"></p>

<p align="center">
<img src="docs/img/game.png" width="16%" alt="In a game">
<img src="docs/img/playing.png" width="16%" alt="Last played">
<img src="docs/img/rarest.png" width="16%" alt="Rarest achievement">
<img src="docs/img/friends.png" width="16%" alt="Friends">
<img src="docs/img/weather.png" width="16%" alt="Weather">
<img src="docs/img/logo.png" width="16%" alt="Logo screen">
</p>

<details><summary>Landscape layouts</summary>

<img src="docs/img/game-wide.png" alt="In a game, landscape">
<img src="docs/img/friends-wide.png" alt="Friends, landscape">
<img src="docs/img/weather-wide.png" alt="Weather, landscape">
<img src="docs/img/rarest-wide.png" alt="Rarest achievement, landscape">
</details>

## Get it

**[Download page](https://pyrosplat.github.io/PyroDisplay/)** picks the right file for your device.

| Device | What to use |
|---|---|
| Windows / Linux PC | The desktop app from the [latest release](https://github.com/pyrosplat/PyroDisplay/releases/latest) |
| Android phone or tablet | `PyroDisplay-x.y.z.apk` from the same release |
| Raspberry Pi 3B+ panel | `sudo ./pi/install.sh http://PC-IP:8765` |
| Anything else | Open `http://PC-IP:8765/` in a browser |

## Quick start

1. Install the app on the PC you play on and choose **Run PyroDisplay for this PC**.
2. Open Settings, paste a free [Steam API key](https://steamcommunity.com/dev/apikey) and press **Save and test**. Your Steam profile (game details) must be public.
3. Open the display on any device. Install the app there, untick **Run PyroDisplay for this PC**, and it finds your PC by itself.

## What it does

- Game art, players online, session time, achievements, CPU/GPU temps
- Idle screens: recent games, friends, weather, countdowns, rarest achievement, QR code
- 8 themes, animated backgrounds, 5 startup animations (or your own video), custom fonts
- Night mode, pixel shift, session recap, settings backup
- Tap the display to jump to the next idle screen
- On Linux with **Start at login** on, the app also installs a background service, so the server runs from boot, even in Steam Game Mode

<details><summary>Install with scripts instead</summary>

```bash
git clone https://github.com/pyrosplat/PyroDisplay.git && cd PyroDisplay
./steamos/install.sh                                # Bazzite / Linux PC
sudo ./pi/install.sh http://PC-IP:8765 && sudo reboot   # Raspberry Pi
```

Windows (PowerShell): `powershell -ExecutionPolicy Bypass -File windows\install.ps1`

Open port 8765 on the PC. Windows temps need MSI Afterburner running.
</details>

<details><summary>Customising</summary>

- Settings: `http://PC-IP:8765/settings` (changes apply instantly)
- Preview a screen: `/?preview=countdown`, `rarest`, `qr`, `recap`, `weather`, `logo`, `friends`
- Custom logo: `logo.svg` or `logo.png` in `~/.local/share/pyrodisplay/` (Windows: `%LOCALAPPDATA%\PyroDisplay\`)
- Videos: MP4 (H.264), 5-15 s, under 20 MB
- Non-Steam games: add them to Steam first
- Updates: Settings > Updates (manual by default)
</details>

<details><summary>Troubleshooting</summary>

- **Other devices cannot connect (Linux PC):** open the port once: `sudo firewall-cmd --permanent --add-port=8765/tcp --add-port=8766/udp && sudo firewall-cmd --reload`
- **Pi black screen:** `journalctl -u pyrodisplay-kiosk -b`, then check `http://PC-IP:8765/health`
- **No achievements:** the Status box in Settings shows what is missing
- **Logs:** `journalctl --user -u pyrodisplay -f` (Windows: `%LOCALAPPDATA%\PyroDisplay\pyrodisplay.log`)
- **Try without Steam:** `python3 server/pyrodisplay.py --demo`
- Windows warns about an unknown publisher because the installer is not code-signed
</details>

---

Made by PyroSplat · [Support on Ko-fi](https://ko-fi.com/pyrocac) · CC BY-NC-SA 4.0 (free for personal use, see `LICENSE`) · QR code library: Nayuki (MIT)
