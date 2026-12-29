# PyroDisplay

A marquee for your Steam Machine. A small 480x1920 screen shows the game you are playing: cover art, players online, session and total play time, latest achievements, CPU/GPU temps. It plays a startup animation when the machine boots, a full-screen effect when you unlock an achievement, and shows the last played game with a clock when idle.

The Steam Machine does all the work and serves one web page. The Raspberry Pi is only a kiosk browser pointed at it.

```
Steam Machine (Bazzite)  --  live stream over your LAN  -->  Raspberry Pi  -->  8.8" 480x1920 display
```

## Requirements

- Steam Machine / Bazzite (any systemd Linux works) or a Windows 10/11 PC, Python 3.8+, no extra packages
- Raspberry Pi 3B or newer with a fresh Raspberry Pi OS Lite
- Free [Steam Web API key](https://steamcommunity.com/dev/apikey) and a public Steam profile (game details public) for achievements and play time
- Optional: [SteamGridDB key](https://www.steamgriddb.com/profile/preferences/api) for art of non-Steam games

## Install

**1. Steam Machine** (desktop mode terminal):

```bash
git clone https://github.com/pyrosplat/PyroDisplay.git
cd PyroDisplay
./steamos/install.sh
```

It asks for your API key(s), starts the service at boot and prints the address for the Pi.

**2. Raspberry Pi** (SSH in, or use a keyboard):

```bash
git clone https://github.com/pyrosplat/PyroDisplay.git
cd PyroDisplay
sudo ./pi/install.sh http://STEAM-MACHINE-IP:8765
sudo reboot
```

Tip: give both devices a DHCP reservation so addresses never change.

**Optional, on the Pi:** `sudo bash ./pi/boot-splash.sh` hides the boot text and shows a looping ring animation instead (`--remove` undoes it). The pointer is always hidden on the Pi.

**Windows PC instead of a Steam Machine** (needs [Python](https://www.python.org/downloads/); `winget install Python.Python.3.12`). In PowerShell, in the PyroDisplay folder:

```powershell
powershell -ExecutionPolicy Bypass -File windows\install.ps1
```

It starts at login and prints the address. Temps come from [MSI Afterburner](https://www.msi.com/Landing/afterburner): leave it running with its hardware monitor enabled. Without it, temps are simply hidden.

## Other screens

The display is just a web page, so a spare monitor, tablet or phone on the same network can show it too: open `http://PC-IP:8765/` in a browser. The layout adapts to the screen and fills it completely, in portrait or landscape (phones, tablets, monitors). The 480x1920 panel keeps following the Orientation setting; other screens follow their own orientation, or add `?orient=landscape` / `?orient=portrait` to the address to force one. On a phone, use "Add to Home Screen" for full screen and set the screen timeout to never (browsers can only hold a screen awake over https).

### Run it as an app (no address bar)

- **Windows:** the installer puts a "PyroDisplay Screen" shortcut on the desktop that opens a borderless full-screen window (Edge or Chrome in app mode). For another PC, make a shortcut to `msedge.exe --app=http://PC-IP:8765/ --start-fullscreen` (or `chrome.exe` with the same arguments).
- **Linux desktop:** `chromium --app=http://PC-IP:8765/ --start-fullscreen`, or the same with `google-chrome`.
- **Phone:** in Chrome (Android) use menu > "Add to Home screen" or "Install app"; in Safari (iPhone) use Share > "Add to Home Screen". Both open without browser bars. Over plain http some Android versions still show a small bar, which a https address (for example through a reverse proxy) removes.

## Settings

Open `http://STEAM-MACHINE-IP:8765/settings` from any device. Changes apply instantly.

- Portrait or landscape (landscape rotates the page, nothing to configure on the Pi). Flip the rotation direction if it is upside down.
- Idle screen: rotate between last game and logo, last game only, or logo only
- Standby when the PC is off: dim clock or dark
- Theme: auto (colours from the game art) or Ocean, Ember, Emerald, Violet, Crimson, Gold, Mono
- Startup animation: Pulse, Neon, Glitch, Warp, Minimal, your own video, or Cycle / Random through the built-in ones (colours follow the theme)
- Replay the animation on the hour as a visual effect (off by default; it covers the screen for a few seconds)
- Device name and subtitle shown in the intro (for example Steam Machine, Gaming Center or your gamertag), and an intro picture: logo or your Steam profile picture
- Font and text colour: 12 bundled fonts or your own, and a colour (auto, theme colour, presets or custom)
- Friends activity, friend popups (all, games only, off), game news and download progress on or off
- 12/24 hour clock, show/hide temps
- Show/hide this machine's address in the bottom-right corner (on by default)

The settings page uses your theme, font and text colour, and lays out in one, two or three columns to fit the window.

The gear button in the bottom-right corner of the display opens the settings, and the button on the settings page brings you back. On the Pi it is only a dim hint, since the Pi has no input.

The page also has preview buttons for the startup intro and the achievement effects. Everything else is in `~/.config/pyrodisplay/config.json` (Windows: `%APPDATA%\PyroDisplay\config.json`).

## Friends and extras

Needs your Steam API key and friends whose game status is visible to you.

- **Idle screen:** a friends scene with a card for each online friend: avatar, status, level, recently played games, latest achievement and friends-since year. More than 5 friends and the cards scroll by themselves (down in portrait, sideways in landscape). Extra details only show when a friend's game details are public, and refresh about every 15 minutes.
- **Popups:** a card slides in when a friend comes online, goes offline, starts, switches or stops a game. Starting or switching a game also flashes the screen edge. Friends are checked about every 20 seconds and Steam adds its own delay, so popups are close to live but not instant. Chat message popups are not supported, because Steam has no official way to read messages.
- **In game:** a "WITH" chip shows friends playing the same game.
- **Achievements:** a progress ring and the easiest locked achievement. New unlocks are checked every 15 seconds.
- **Downloads and news:** a bar shows while Steam is downloading a game (read from Steam's local library files), and the latest news headline shows for the current or last game.
- Friends' names appear on the display, so turn Friends activity off in Settings if others can see the screen.

## Weather

Optional idle-screen scene with current conditions, today's high and low, feels-like, wind and a 3 day forecast. It uses Open-Meteo, which needs no account or key.

Turn it on in Settings under "Weather", type a city or ZIP code (for example `Austin, TX` or `78701`) and pick Fahrenheit or Celsius. The units switch instantly. The scene joins the idle rotation, so it shows only when no game is running. Phone area codes are not supported, only places and postal codes. The forecast refreshes every 10 minutes.

## Customize

- **Logo:** put your own `logo.svg` or `logo.png` in `~/.local/share/pyrodisplay/`. It is used in the startup intro and idle screen. The default mark is generic.
- **Name and subtitle:** change them in Settings under "Text on the display". "Use my Steam name" fills the subtitle from your Steam profile. The Steam profile picture comes from the official Steam API, so it needs your API key.
- **Fonts:** pick one in Settings under "Font and colour", or upload your own (.woff2, .woff, .ttf or .otf, up to 5 MB, 6 fonts), or copy files into `~/.local/share/pyrodisplay/fonts/` (Windows: `%LOCALAPPDATA%\PyroDisplay\fonts\`). One font is used for all text. Very wide fonts shrink the clock to fit, but long game titles may be cut shorter. The bundled fonts are open source (SIL OFL), with licences in `server/web/fonts/LICENSES.txt`.
- **Your own startup video:** upload it in Settings under "My startup video", or copy it into `~/.local/share/pyrodisplay/videos/` (Windows: `%LOCALAPPDATA%\PyroDisplay\videos\`). Use MP4 (H.264), 5 to 15 seconds, under 20 MB, made for your display shape (480x1920 portrait or 1920x480 landscape). The limit is 40 MB and 8 videos, and sound is ignored. Videos from sites like Steam Deck Repo are other people's work, so check their terms; none are included here. If a video fails to play, the Pulse animation plays instead. Keep clips small on a Pi 3B.
- **Non-Steam games and emulators:** add them to Steam. Art comes from Steam's local grid folder (Steam ROM Manager and SteamGridDB tools fill it) or SteamGridDB if you set a key. Players and achievements are hidden for these games.

## Updates

The server checks GitHub every 5 minutes (`"update_check_minutes"`, minimum 5) and updates itself from the latest **Release** (set `"update_channel": "main"` to follow the main branch instead, or `"auto_update": false` to turn it off). A new build is tested before it is swapped in and rolled back automatically if it fails to start. The display page reloads itself, so the Pi needs no updates.

To update by hand (for example the first time, or with auto-update off): download or `git pull` the latest code, then run the installer again (`./steamos/install.sh` on the Steam Machine, `windows\install.ps1` on Windows). Your config, API keys and videos are kept.

To publish an update: set the number in `server/VERSION` to match your new tag, push, and create a GitHub Release with that tag (for example `v1.0.1`).

## Troubleshooting

- **Black screen on the Pi:** `journalctl -u pyrodisplay-kiosk -b`. It shows a dim clock until the Steam Machine answers.
- **Pi cannot connect:** open port 8765 on the Steam Machine (`sudo firewall-cmd --permanent --add-port=8765/tcp && sudo firewall-cmd --reload`) and check `http://STEAM-MACHINE-IP:8765/health`.
- **No achievements:** the Status box on the settings page shows what is missing (API key, SteamID, private profile).
- **Server log:** `journalctl --user -u pyrodisplay -f` (Windows: `%LOCALAPPDATA%\PyroDisplay\pyrodisplay.log`)
- **Windows, other devices cannot connect:** allow port 8765 through the firewall (the installer prints the command).
- **Try it without Steam:** `python3 server/pyrodisplay.py --demo`, then open `http://localhost:8765`.

## Support

Made by PyroSplat. If you find it useful: [ko-fi.com/pyrocac](https://ko-fi.com/pyrocac)

## License

CC BY-NC-SA 4.0: free for personal use with credit, not for sale or commercial use. See `LICENSE`.
