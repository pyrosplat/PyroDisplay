#!/usr/bin/env python3
"""PyroDisplay server - live game marquee for a Steam Machine.

Created by PyroSplat. Python 3.8+, standard library only.

Runs on the Steam Machine, detects the running game, gathers art / players /
achievements / temps and pushes them to the display page over Server-Sent
Events. The display (a Raspberry Pi kiosk browser) holds no logic.
"""
import argparse
import datetime
import hashlib
import json
import logging
import logging.handlers
import os
import queue
import re
import socket
import struct
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))       # embedded Python builds do not add the script folder by themselves

import discovery
import qrcodegen
import updater

log = logging.getLogger("pyrodisplay")

WEB_DIR = APP_DIR / "web"
IS_WIN = sys.platform == "win32"
if IS_WIN:
    _cfg_default = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "PyroDisplay"
    _data_default = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "PyroDisplay"
else:
    _cfg_default = Path.home() / ".config" / "pyrodisplay"
    _data_default = Path.home() / ".local" / "share" / "pyrodisplay"
CONFIG_DIR = Path(os.environ.get("PYRODISPLAY_CONFIG_DIR") or _cfg_default)
DATA_DIR = Path(os.environ.get("PYRODISPLAY_DATA_DIR") or _data_default)
CONFIG_PATH = CONFIG_DIR / "config.json"
STATE_PATH = DATA_DIR / "state.json"
PLAYLOG_PATH = DATA_DIR / "playlog.json"   # seconds played per day (and per game), for the weekly numbers
PLAYLOG_DAYS = 60
LOG_PATH = DATA_DIR / "server.log"      # rotating log (about 2 MB in total), also shown at /api/log
CRASH_PATH = DATA_DIR / "crash.log"     # only written if Python itself crashes
ART_DIR = DATA_DIR / "art"

STEAMID_BASE = 76561197960265728
UA = "PyroDisplay/1.0"

DEFAULTS = {
    "port": 8765,
    "steam_api_key": "",
    "steam_id": "",              # SteamID64, auto-detected from Steam if empty
    "steamgriddb_key": "",       # optional, art for non-Steam games
    "orientation": "auto",       # auto | portrait | landscape (auto follows the screen or window shape)
    "landscape_rotation": 90,    # 90 | 270 (which way the panel is turned)
    "ui_size": "medium",         # fill | large | medium | small (how large the picture may get on a big monitor or TV)
    "standby": "dim_clock",      # dim_clock | dark
    "idle_mode": "rotate",       # rotate | last_game | logo | dashboard
    "clock_24h": False,
    "show_temps": True,
    "show_ip": True,             # show this machine's address in the corner of the display
    "theme": "auto",             # auto (colours from the game art) or one of THEMES
    "boot_title": "STEAM MACHINE",   # device name shown in the intro and idle logo screen
    "boot_subtitle": "ONLINE",       # small line under it (a gamertag, a tagline...)
    "boot_style": "pulse",           # pulse | neon | glitch | warp | minimal | video | cycle | random
    "hourly_intro": False,           # replay the animation on the hour as a visual effect
    "weather": False,                # weather scene on the idle screen (Open-Meteo, no key needed)
    "weather_place": "",             # a city or ZIP/postal code, for example "Austin, TX" or 78701
    "weather_units": "f",            # f | c
    "scene_bg": "aurora",            # aurora | stars | waves | grid | random | off: animated background behind friends, weather, countdown, rarest and QR screens
    "logo_bg": "aurora",             # aurora | stars | waves | grid | random | profile | off: background of the logo idle screen
    "boot_video": "",                # file name inside the videos folder
    "boot_video_fit": "cover",       # cover (fill, may crop) | contain (whole video, black bars)
    "intro_mark": "logo",            # logo | avatar (your Steam profile picture)
    "friends": True,                 # watch your Steam friends (needs the API key)
    "friend_alerts": "all",          # all | games (only game starts and switches) | off
    "show_news": True,               # latest news title for the game
    "show_downloads": True,          # progress of an active Steam download
    "font": "system",                # system | a bundled font id | upload:<file in the fonts folder>
    "font_color": "auto",            # auto | accent (theme colour) | #rrggbb
    "night_mode": "off",             # off | dim | dark (dark = black while idle, dimmed during a game)
    "night_start": "23:00",          # night hours, 24 hour HH:MM (can cross midnight)
    "night_end": "07:00",
    "pixel_shift": True,             # drift the picture a few pixels every minute against burn-in
    "show_recap": True,              # session recap when you quit a game (5+ minutes played)
    "show_rarest": True,             # idle scene with the rarest achievement of your last game
    "show_dashboard": True,          # idle scene that shows last played, friends, weather and the week on one screen
    "show_week": True,               # hours played this week (from a play log kept on this computer)
    "countdowns": [],                # up to 6 of {"name": "...", "date": "YYYY-MM-DD"}
    "auto_update": False,            # off: Settings shows when an update exists and you choose to install it
    "update_channel": "release",   # release | main
    "update_repo": "pyrosplat/PyroDisplay",
    "update_check_minutes": 5,
    "steam_root": "",
    "proc_root": "/proc",
    "hwmon_root": "/sys/class/hwmon",
}

# Settings the web UI may change (validated), everything else is file-only.
UI_CHOICES = {
    "orientation": ("auto", "portrait", "landscape"),
    "landscape_rotation": (90, 270),
    "ui_size": ("fill", "large", "medium", "small"),
    "standby": ("dim_clock", "dark"),
    "idle_mode": ("rotate", "last_game", "logo", "dashboard"),
    "logo_bg": ("aurora", "stars", "waves", "grid", "random", "profile", "off"),
    "clock_24h": (True, False),
    "show_temps": (True, False),
    "show_ip": (True, False),
    "theme": ("auto", "ocean", "ember", "emerald", "violet", "crimson", "gold", "mono"),
    "boot_style": ("pulse", "neon", "glitch", "warp", "minimal", "video", "cycle", "random"),
    "hourly_intro": (True, False),
    "weather": (True, False),
    "weather_units": ("f", "c"),
    "boot_video_fit": ("cover", "contain"),
    "intro_mark": ("logo", "avatar"),
    "friends": (True, False),
    "friend_alerts": ("all", "games", "off"),
    "show_news": (True, False),
    "show_downloads": (True, False),
    "night_mode": ("off", "dim", "dark"),
    "pixel_shift": (True, False),
    "show_recap": (True, False),
    "show_rarest": (True, False),
    "show_dashboard": (True, False),
    "show_week": (True, False),
    "auto_update": (True, False),
    "scene_bg": ("aurora", "stars", "waves", "grid", "random", "off"),
}
TEXT_LIMITS = {"boot_title": (1, 24), "boot_subtitle": (0, 32), "weather_place": (0, 60)}      # allowed length range
UI_KEYS = tuple(UI_CHOICES) + tuple(TEXT_LIMITS) + ("boot_video", "font", "font_color", "night_start", "night_end", "countdowns")
PUBLIC_CFG_KEYS = ("orientation", "landscape_rotation", "ui_size", "standby", "idle_mode",
                   "clock_24h", "show_temps", "show_ip", "theme", "boot_title", "boot_subtitle",
                   "boot_style", "boot_video", "boot_video_fit", "intro_mark", "font", "font_color",
                   "hourly_intro", "weather", "weather_units", "friends", "friend_alerts", "show_news", "show_downloads",
                   "night_mode", "night_start", "night_end", "pixel_shift", "show_recap", "show_rarest", "show_dashboard", "show_week", "countdowns", "logo_bg", "scene_bg", "auto_update")

RECAP_MIN_MINUTES = 5          # shorter sessions get no recap
COUNTDOWN_MAX = 6
RECENT_MAX = 5                  # games the idle art screen cycles through
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ACH_POLL_SECONDS = 15          # how often unlocks are checked while a game is running
FRIEND_POLL_SECONDS = 20
FRIEND_DETAIL_MAX = 12          # details are fetched for up to this many online friends (the cards scroll past 5)
FRIEND_DETAIL_TTL = 900        # details (recent games, level, last achievement) refresh every 15 minutes
FRIEND_MAX = 300               # friends tracked (3 API calls per poll at most)
NEWS_TTL = 6 * 3600
WEATHER_TTL = 600              # weather refresh; a failed fetch is retried after 60 s
WEATHER_STALE = 3 * 3600       # hide weather that could not be refreshed for this long
DOWNLOAD_FRESH_SECONDS = 150   # a Steam download counts as active if its manifest changed this recently

# Boot videos supplied by the user live in <data dir>/videos
VIDEO_EXTS = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime"}
VIDEO_MAX_BYTES = 40 * 1024 * 1024
VIDEO_MAX_FILES = 8


def video_dir():
    return DATA_DIR / "videos"


def list_videos():
    out = []
    try:
        entries = sorted(video_dir().iterdir())
    except OSError:
        return out
    for path in entries:
        if path.is_file() and path.suffix.lower() in VIDEO_EXTS and not path.name.startswith("."):
            out.append({"name": path.name, "size": path.stat().st_size})
    return out


def clean_video_name(name):
    """A safe plain file name with an allowed video extension, or None."""
    name = str(name or "").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    path = Path(name)
    if path.suffix.lower() not in VIDEO_EXTS or not path.stem or len(name) > 80:
        return None
    return name


def looks_like_video(head):
    return head[4:8] == b"ftyp" or head[:4] == b"\x1a\x45\xdf\xa3"      # mp4/mov family or WebM/Matroska


# Fonts: a few open-licence fonts ship in web/fonts, and the user can add their own to <data dir>/fonts
FONT_EXTS = {".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".otf": "font/otf"}
FONT_MAX_BYTES = 5 * 1024 * 1024
FONT_MAX_FILES = 6
FONT_LABELS = {"orbitron": "Orbitron", "rajdhani": "Rajdhani", "oswald": "Oswald", "inter": "Inter",
               "exo-2": "Exo 2", "chakra-petch": "Chakra Petch", "saira-condensed": "Saira Condensed",
               "bebas-neue": "Bebas Neue", "audiowide": "Audiowide", "russo-one": "Russo One",
               "share-tech-mono": "Share Tech Mono", "vt323": "VT323"}
FONT_FILE = re.compile(r"^([a-z0-9-]+)-(400|700)\.woff2$")
COLOR_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def font_dir():
    return DATA_DIR / "fonts"


def bundled_fonts():
    """{id: {"label": ..., "files": {weight: file name}}} from the files shipped in web/fonts."""
    found = {}
    try:
        names = sorted(p.name for p in (WEB_DIR / "fonts").iterdir())
    except OSError:
        return found
    for name in names:
        m = FONT_FILE.match(name)
        if m and m.group(1) in FONT_LABELS:
            found.setdefault(m.group(1), {"label": FONT_LABELS[m.group(1)], "files": {}})["files"][int(m.group(2))] = name
    return found


def list_user_fonts():
    out = []
    try:
        entries = sorted(font_dir().iterdir())
    except OSError:
        return out
    for path in entries:
        if path.is_file() and path.suffix.lower() in FONT_EXTS and not path.name.startswith("."):
            out.append({"name": path.name, "size": path.stat().st_size})
    return out


def clean_font_name(name):
    name = str(name or "").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    path = Path(name)
    if path.suffix.lower() not in FONT_EXTS or not path.stem or len(name) > 80:
        return None
    return name


def looks_like_font(head):
    return head[:4] in (b"wOF2", b"wOFF", b"OTTO", b"true", b"\x00\x01\x00\x00")


def font_value_ok(value):
    if value == "system":
        return True
    if not isinstance(value, str):
        return False
    if value.startswith("upload:"):
        return value[7:] in {f["name"] for f in list_user_fonts()}
    return value in bundled_fonts()


def font_faces(value):
    """@font-face sources for the chosen font, for the display page."""
    if value in (None, "", "system"):
        return []
    if isinstance(value, str) and value.startswith("upload:"):
        name = value[7:]
        if name in {f["name"] for f in list_user_fonts()}:
            return [{"weight": "100 900", "url": "/font/u/" + urllib.parse.quote(name)}]
        return []
    info = bundled_fonts().get(value)
    if not info:
        return []
    return [{"weight": str(w), "url": "/font/b/" + fn} for w, fn in sorted(info["files"].items())]


def clean_text(value, lo, hi):
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", "".join(ch for ch in value if ch.isprintable())).strip()
    return text if lo <= len(text) <= hi else None


def clean_countdowns(value):
    """A list of {"name", "date", optional "time"} (at most COUNTDOWN_MAX). Entries that do not validate are dropped."""
    if not isinstance(value, list):
        return None
    out = []
    for item in value[:COUNTDOWN_MAX * 4]:
        if len(out) >= COUNTDOWN_MAX:
            break
        if not isinstance(item, dict):
            continue
        name, date = clean_text(item.get("name"), 1, 30), item.get("date")
        if name is None or not isinstance(date, str) or not DATE_RE.match(date):
            continue
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            continue
        entry = {"name": name, "date": date}
        at = item.get("time")
        if isinstance(at, str) and TIME_RE.match(at) and at != "00:00":      # optional time of day; midnight is the default
            entry["time"] = at
        out.append(entry)
    return out


def lan_ip():
    """This machine's LAN address. Connecting a UDP socket sends nothing; it only picks the route."""
    for target in ("10.255.255.255", "192.168.255.255"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((target, 1))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
        finally:
            sock.close()
    try:
        ip = socket.gethostbyname(socket.gethostname())
        return None if ip.startswith("127.") else ip
    except OSError:
        return None


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
class Config:
    def __init__(self, path):
        self.path = Path(path)
        self.data = dict(DEFAULTS)
        self.mtime = 0.0
        self.lock = threading.Lock()
        self.load()

    def load(self):
        """Reload if the file changed. Returns True when new values were read."""
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return False
        stamp = (st.st_mtime_ns, st.st_size)     # Windows timestamps are coarse, so size counts too
        if stamp == self.mtime:
            return False
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            log.warning("could not read %s: %s", self.path, exc)
            self.mtime = stamp
            return False
        merged = dict(DEFAULTS)
        merged.update({k: v for k, v in raw.items() if k in DEFAULTS})
        with self.lock:
            self.data = merged
            self.mtime = stamp
        return True

    def get(self, key):
        return self.data[key]

    def update_ui(self, changes):
        """Validate and persist display settings. Returns the accepted subset."""
        accepted = {}
        for key, value in changes.items():
            if key in TEXT_LIMITS:
                text = clean_text(value, *TEXT_LIMITS[key])
                if text is not None:
                    accepted[key] = text
                continue
            if key == "boot_video":
                if value == "" or (isinstance(value, str) and value in {v["name"] for v in list_videos()}):
                    accepted[key] = value
                continue
            if key == "font":
                if font_value_ok(value):
                    accepted[key] = value
                continue
            if key in ("night_start", "night_end"):
                if isinstance(value, str) and TIME_RE.match(value):
                    accepted[key] = value
                continue
            if key == "countdowns":
                cleaned = clean_countdowns(value)
                if cleaned is not None:
                    accepted[key] = cleaned
                continue
            if key == "font_color":
                if value in ("auto", "accent"):
                    accepted[key] = value
                elif isinstance(value, str) and COLOR_HEX.match(value):
                    accepted[key] = value.lower()
                continue
            allowed = UI_CHOICES.get(key)
            if allowed is not None and value in allowed and type(value) is type(allowed[0]):
                accepted[key] = value
        return self._persist(accepted)

    def update_setup(self, changes):
        """The Steam API key and SteamID64, entered in the setup card. Never echoed back to the page."""
        accepted = {}
        key, sid = changes.get("steam_api_key"), changes.get("steam_id")
        grid = changes.get("steamgriddb_key")
        if isinstance(grid, str) and (grid.strip() == "" or API_KEY_RE.match(grid.strip())):
            accepted["steamgriddb_key"] = grid.strip().lower()
        if isinstance(key, str) and (key.strip() == "" or API_KEY_RE.match(key.strip())):
            accepted["steam_api_key"] = key.strip().upper()
        if isinstance(sid, str) and (sid.strip() == "" or STEAMID64_RE.match(sid.strip())):
            accepted["steam_id"] = sid.strip()
        return self._persist(accepted)

    def _persist(self, accepted):
        if not accepted:
            return accepted
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        raw.update(accepted)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)
        self.mtime = 0.0                  # always re-read what was just written
        self.load()
        return accepted


# --------------------------------------------------------------------------
# Valve data formats
# --------------------------------------------------------------------------
_VDF_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])')


def parse_vdf(text):
    """Minimal parser for Valve's text KeyValues (appmanifest, libraryfolders...)."""
    root = {}
    stack = [root]
    key = None
    for m in _VDF_TOKEN.finditer(text):
        string, brace = m.group(1), m.group(2)
        if brace == "{":
            child = {}
            stack[-1][key if key is not None else ""] = child
            stack.append(child)
            key = None
        elif brace == "}":
            if len(stack) > 1:
                stack.pop()
            key = None
        else:
            string = string.replace("\\\\", "\\").replace('\\"', '"')
            if key is None:
                key = string
            else:
                stack[-1][key] = string
                key = None
    return root


def parse_binary_vdf(data):
    """Parser for binary KeyValues (shortcuts.vdf). Keys are lower-cased."""
    pos = 0

    def cstr():
        nonlocal pos
        end = data.index(b"\x00", pos)
        value = data[pos:end].decode("utf-8", "replace")
        pos = end + 1
        return value

    def read_map():
        nonlocal pos
        out = {}
        while pos < len(data):
            kind = data[pos]
            pos += 1
            if kind == 0x08:
                return out
            name = cstr().lower()
            if kind == 0x00:
                out[name] = read_map()
            elif kind == 0x01:
                out[name] = cstr()
            elif kind in (0x02, 0x04, 0x06):
                out[name] = struct.unpack_from("<I", data, pos)[0]
                pos += 4
            elif kind == 0x03:
                out[name] = struct.unpack_from("<f", data, pos)[0]
                pos += 4
            elif kind in (0x07, 0x0A):
                out[name] = struct.unpack_from("<Q", data, pos)[0]
                pos += 8
            else:
                raise ValueError("unknown KeyValues type %#x" % kind)
        return out

    return read_map()


# --------------------------------------------------------------------------
# Local Steam installation
# --------------------------------------------------------------------------
class SteamLocal:
    def __init__(self, cfg):
        self.cfg = cfg
        self._shortcut_cache = (0.0, {})

    def root(self):
        candidates = []
        if self.cfg.get("steam_root"):
            candidates.append(Path(self.cfg.get("steam_root")).expanduser())
        home = Path.home()
        if IS_WIN:
            win_steam = windows_steam_path()
            if win_steam:
                candidates.append(Path(win_steam))
            for env in ("ProgramFiles(x86)", "ProgramFiles"):
                if os.environ.get(env):
                    candidates.append(Path(os.environ[env]) / "Steam")
        candidates += [
            home / ".local/share/Steam",
            home / ".steam/steam",
            home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
        ]
        for path in candidates:
            if (path / "steamapps").is_dir() or (path / "config").is_dir():
                return path
        return None

    def _read_vdf(self, path):
        try:
            return parse_vdf(Path(path).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return {}

    def libraries(self):
        root = self.root()
        if not root:
            return []
        libs = [root / "steamapps"]
        for rel in ("steamapps/libraryfolders.vdf", "config/libraryfolders.vdf"):
            data = self._read_vdf(root / rel)
            folders = data.get("libraryfolders") or data.get("LibraryFolders") or {}
            for entry in folders.values():
                if isinstance(entry, dict) and entry.get("path"):
                    libs.append(Path(entry["path"]) / "steamapps")
        seen, out = set(), []
        for lib in libs:
            if lib not in seen:
                seen.add(lib)
                out.append(lib)
        return out

    def steam_id(self):
        configured = str(self.cfg.get("steam_id") or "").strip()
        if configured:
            return configured
        root = self.root()
        if not root:
            return ""
        users = self._read_vdf(root / "config/loginusers.vdf").get("users", {})
        recent = ""
        for sid, info in users.items():
            if isinstance(info, dict):
                if info.get("MostRecent") == "1":
                    return sid
                recent = recent or sid
        return recent

    def account_id(self):
        sid = self.steam_id()
        return int(sid) - STEAMID_BASE if sid.isdigit() else None

    def manifest_name(self, appid):
        for lib in self.libraries():
            data = self._read_vdf(lib / ("appmanifest_%d.acf" % appid))
            name = (data.get("AppState") or {}).get("name")
            if name:
                return name
        return None

    def _userdata_dirs(self):
        root = self.root()
        if not root or not (root / "userdata").is_dir():
            return []
        account = self.account_id()
        dirs = [d for d in sorted((root / "userdata").iterdir()) if d.is_dir() and d.name.isdigit()]
        if account is not None:
            preferred = [d for d in dirs if d.name == str(account)]
            if preferred:
                return preferred
        return dirs

    def shortcuts(self):
        """Non-Steam shortcuts: {appid: {"name": str, "grid": Path}}."""
        stamp = 0.0
        files = []
        for d in self._userdata_dirs():
            f = d / "config" / "shortcuts.vdf"
            if f.is_file():
                files.append(f)
                stamp += f.stat().st_mtime
        if stamp == self._shortcut_cache[0]:
            return self._shortcut_cache[1]
        result = {}
        for f in files:
            try:
                parsed = parse_binary_vdf(f.read_bytes())
            except (ValueError, OSError, struct.error) as exc:
                log.warning("could not parse %s: %s", f, exc)
                continue
            for entry in (parsed.get("shortcuts") or {}).values():
                if isinstance(entry, dict) and "appid" in entry:
                    result[int(entry["appid"]) & 0xFFFFFFFF] = {
                        "name": entry.get("appname") or entry.get("name") or "Non-Steam game",
                        "grid": f.parent / "grid",
                    }
        self._shortcut_cache = (stamp, result)
        return result

    def grid_file(self, appid, variant, shortcut):
        names = {
            "portrait": ("%dp" % appid,),
            "hero": ("%d_hero" % appid, "%d" % appid),
        }[variant]
        for base in names:
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                candidate = shortcut["grid"] / (base + ext)
                if candidate.is_file():
                    return candidate
        return None

    def librarycache_file(self, appid, filenames):
        root = self.root()
        if not root:
            return None
        base = root / "appcache" / "librarycache" / str(appid)
        if not base.is_dir():
            return None
        for dirpath, _dirs, files in os.walk(base):
            for wanted in filenames:
                if wanted in files:
                    return Path(dirpath) / wanted
        return None


# --------------------------------------------------------------------------
# /proc, hwmon helpers
# --------------------------------------------------------------------------
_REAPER = re.compile(rb"SteamLaunch[\x00 ]+AppId=(\d+)")


def proc_start_epoch(proc_root, pid):
    """Process start time as an epoch, or None."""
    try:
        stat = Path(proc_root, str(pid), "stat").read_text()
        fields = stat.rsplit(")", 1)[1].split()
        ticks = int(fields[19])
        btime = None
        for line in Path(proc_root, "stat").read_text().splitlines():
            if line.startswith("btime "):
                btime = int(line.split()[1])
        if btime is None:
            return None
        return btime + ticks / float(os.sysconf("SC_CLK_TCK"))
    except (OSError, IndexError, ValueError):
        return None


def detect_game(proc_root):
    """Find the running Steam game. Returns (appid, started_epoch) or None.

    Steam wraps every game it starts in `reaper SteamLaunch AppId=<id> -- ...`,
    which covers store games, non-Steam shortcuts and emulators added to Steam.
    """
    best = None
    try:
        entries = list(os.scandir(proc_root))
    except OSError:
        return None
    for ent in entries:
        if not ent.name.isdigit():
            continue
        try:
            with open(os.path.join(proc_root, ent.name, "cmdline"), "rb") as fh:
                raw = fh.read(4096)
        except OSError:
            continue
        if b"SteamLaunch" not in raw:
            continue
        m = _REAPER.search(raw)
        if not m:
            continue
        appid = int(m.group(1))
        if appid > 0xFFFFFFFF:      # 64-bit game id -> app id
            appid >>= 32
        if appid == 0:
            continue
        started = proc_start_epoch(proc_root, ent.name) or time.time()
        if best is None or started > best[1]:
            best = (appid, started)
    return best


def windows_steam_path():
    """Steam install folder from the registry (Windows only)."""
    if not IS_WIN:
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            return winreg.QueryValueEx(key, "SteamPath")[0]
    except (ImportError, OSError):
        return None


def _registry_running_appid():
    """The AppID Steam says is running right now (0 = none). Windows only."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
        return int(winreg.QueryValueEx(key, "RunningAppID")[0])


def detect_game_windows(read_appid=_registry_running_appid):
    """Windows: Steam records the running game in HKCU\\Software\\Valve\\Steam\\RunningAppID.

    Returns (appid, now) or None. The session starts when we first see the game,
    so a game already running when PyroDisplay starts is timed from that moment.
    """
    try:
        appid = int(read_appid())
    except (OSError, ValueError, ImportError):
        return None
    if appid > 0xFFFFFFFF:
        appid >>= 32
    if appid <= 0:
        return None
    return (appid, time.time())


def detect_running(cfg):
    if IS_WIN:
        return detect_game_windows()
    return detect_game(cfg.get("proc_root"))


def _read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def _millic(path):
    value = _read(path)
    try:
        return round(int(value) / 1000.0)
    except (TypeError, ValueError):
        return None


def read_temps(hwmon_root):
    """CPU / GPU temperature in C from the kernel's hwmon sensors."""
    cpu = gpu = None
    root = Path(hwmon_root)
    if not root.is_dir():
        return {"cpu": None, "gpu": None}
    for hw in sorted(root.glob("hwmon*")):
        name = _read(hw / "name")
        labels = {}
        for lab in hw.glob("temp*_label"):
            labels[(_read(lab) or "").lower()] = lab.name.replace("_label", "_input")
        if name in ("k10temp", "coretemp", "zenpower") and cpu is None:
            for want in ("tdie", "tctl", "package id 0"):
                if want in labels:
                    cpu = _millic(hw / labels[want])
                    break
            if cpu is None:
                cpu = _millic(hw / "temp1_input")
        elif name in ("amdgpu", "radeon", "nouveau") and gpu is None:
            if "edge" in labels:
                gpu = _millic(hw / labels["edge"])
            if gpu is None:
                gpu = _millic(hw / "temp1_input")
    return {"cpu": cpu, "gpu": gpu}


# MSI Afterburner publishes its sensors in the "MAHMSharedMemory" block.
# Header fields we use are read by offset, so the header's own size field is trusted.
_MAHM_SIGNATURES = (0x4D41484D, 0x4D48414D)      # 'MAHM' as a multi-char constant, either byte order
_MAHM_ENTRY_NAME = 260                           # szSrcName[MAX_PATH]
_MAHM_DATA_OFFSET = 5 * 260                      # five MAX_PATH strings, then float data


def parse_mahm(buf):
    """Pick CPU / GPU temperature (C) out of an Afterburner shared-memory buffer."""
    out = {"cpu": None, "gpu": None}
    try:
        sig, _ver, hdr_size, count, entry_size = struct.unpack_from("<5I", buf, 0)
    except struct.error:
        return out
    if sig not in _MAHM_SIGNATURES or entry_size < _MAHM_DATA_OFFSET + 4 or hdr_size > 4096 or count > 512:
        return out
    cpu_vals, gpu_vals = [], []
    for i in range(count):
        off = hdr_size + i * entry_size
        if off + entry_size > len(buf):
            break
        raw = bytes(buf[off:off + _MAHM_ENTRY_NAME]).split(b"\0", 1)[0]
        name = raw.decode("latin-1").strip().lower()
        if "temperature" not in name:
            continue
        try:
            value = struct.unpack_from("<f", buf, off + _MAHM_DATA_OFFSET)[0]
        except struct.error:
            continue
        if not (0 < value < 150):
            continue
        if name.startswith("gpu"):
            gpu_vals.append(value)
        elif name.startswith("cpu"):
            cpu_vals.append(value)
    # first GPU sensor (GPU1 = the main card); hottest CPU core / package sensor
    if gpu_vals:
        out["gpu"] = round(gpu_vals[0])
    if cpu_vals:
        out["cpu"] = round(max(cpu_vals))
    return out


def read_temps_afterburner():
    """Windows: read the live block Afterburner shares. Quietly empty if it is not running."""
    out = {"cpu": None, "gpu": None}
    if not IS_WIN:
        return out
    import mmap
    for size in (0x20000, 0x10000, 0x4000, 0x1000):
        try:
            mm = mmap.mmap(-1, size, tagname="MAHMSharedMemory", access=mmap.ACCESS_READ)
        except (OSError, ValueError):
            continue
        try:
            return parse_mahm(mm[:])
        finally:
            mm.close()
    return out


def read_temps_any(cfg):
    if IS_WIN:
        return read_temps_afterburner()
    return read_temps(cfg.get("hwmon_root"))


def uptime_seconds(proc_root):
    if IS_WIN:
        try:
            import ctypes
            ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
            return int(ctypes.windll.kernel32.GetTickCount64() // 1000)
        except (OSError, AttributeError):
            return 0
    try:
        return int(float(Path(proc_root, "uptime").read_text().split()[0]))
    except (OSError, IndexError, ValueError):
        return 0


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------
def http_get(url, headers=None, timeout=8, limit=12 * 1024 * 1024):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(limit)


def http_json(url, headers=None, timeout=8):
    try:
        return json.loads(http_get(url, headers, timeout).decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        log.debug("GET %s failed: %s", url.split("?")[0], exc)
        return None


def looks_like_image(data):
    return data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[:4] == b"RIFF"


def ext_for(data):
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF":
        return ".webp"
    return ".png"


# --------------------------------------------------------------------------
# Live event hub
# --------------------------------------------------------------------------
class Hub:
    def __init__(self):
        self.clients = set()
        self.lock = threading.Lock()

    def subscribe(self):
        q = queue.Queue(maxsize=64)
        with self.lock:
            self.clients.add(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.clients.discard(q)

    def publish(self, event, payload):
        message = (event, json.dumps(payload, separators=(",", ":")))
        with self.lock:
            targets = list(self.clients)
        for q in targets:
            try:
                q.put_nowait(message)
            except queue.Full:
                pass


# --------------------------------------------------------------------------
# Logging and diagnostics
# --------------------------------------------------------------------------
HEX32 = re.compile(r"\b[0-9A-Fa-f]{32}\b")


class RedactingFormatter(logging.Formatter):
    """Never let an API key reach a log file, even inside an error message or traceback."""
    def format(self, record):
        return HEX32.sub("[key]", super().format(record))


_crash_file = None


def setup_logging(verbose=False):
    fmt = RedactingFormatter("%(asctime)s %(levelname)s %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    out = logging.StreamHandler(sys.stdout)
    out.setFormatter(fmt)
    root.addHandler(out)
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=512 * 1024, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError as exc:
        log.warning("cannot write %s: %s", LOG_PATH, exc)


def install_crash_hooks():
    """Make every way the server can end leave a line in the log."""
    global _crash_file

    def on_exception(exc_type, exc, tb):
        log.critical("uncaught exception, the server is stopping", exc_info=(exc_type, exc, tb))

    def on_thread_exception(args):
        if args.exc_type is SystemExit:
            return
        name = getattr(args.thread, "name", "?")
        log.critical("uncaught exception in thread %s", name, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = on_exception
    threading.excepthook = on_thread_exception
    try:
        import faulthandler
        _crash_file = open(CRASH_PATH, "a")
        faulthandler.enable(file=_crash_file)          # a crash inside Python or a library leaves a traceback here
    except Exception:
        pass
    import atexit
    import signal
    atexit.register(lambda: log.info("server process exiting"))

    def on_signal(num, frame):
        try:
            name = signal.Signals(num).name
        except ValueError:
            name = str(num)
        log.warning("received %s, the server was told to stop (by the system, the launcher or a terminal closing)", name)
        signal.signal(num, signal.SIG_DFL)              # then end exactly as it would have without this hook
        os.kill(os.getpid(), num)

    for name in ("SIGTERM", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, on_signal)
            except (ValueError, OSError):
                pass


def dump_stacks():
    names = {t.ident: t.name for t in threading.enumerate()}
    parts = []
    for ident, frame in sys._current_frames().items():
        parts.append("--- %s ---\n%s" % (names.get(ident, ident), "".join(traceback.format_stack(frame)[-6:])))
    return "\n".join(parts)


def rss_mb():
    try:
        pages = int(Path("/proc/self/statm").read_text().split()[1])
        return round(pages * os.sysconf("SC_PAGE_SIZE") / 1048576)
    except (OSError, ValueError, IndexError, AttributeError):
        return None


# --------------------------------------------------------------------------
# Demo artwork (no Steam needed)
# --------------------------------------------------------------------------
def demo_svg(kind, title, variant):
    seed = int(hashlib.md5(title.encode()).hexdigest()[:6], 16)
    h1, h2 = seed % 360, (seed // 7 + 140) % 360
    if kind == "ach":
        return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
                '<stop offset="0" stop-color="hsl(%d,80%%,60%%)"/><stop offset="1" stop-color="hsl(%d,80%%,35%%)"/></linearGradient></defs>'
                '<rect width="64" height="64" rx="8" fill="url(#g)"/><path d="M32 12l6 14 15 1-11 10 4 15-14-8-14 8 4-15L11 27l15-1z" fill="#fff" fill-opacity=".9"/></svg>'
                % (h1, h2)).encode()
    if kind == "avatar":
        return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 184 184"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
                '<stop offset="0" stop-color="#fb923c"/><stop offset="1" stop-color="#a86eff"/></linearGradient></defs>'
                '<rect width="184" height="184" fill="url(#g)"/><circle cx="92" cy="72" r="34" fill="#fff" fill-opacity=".9"/>'
                '<path d="M30 170c8-38 30-54 62-54s54 16 62 54z" fill="#fff" fill-opacity=".9"/></svg>').encode()
    w, h = (600, 900) if variant == "portrait" else (1920, 620)
    cx, cy = (w * 0.5, h * 0.42)
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d"><defs>'
            '<linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="hsl(%d,70%%,28%%)"/>'
            '<stop offset="1" stop-color="hsl(%d,75%%,10%%)"/></linearGradient>'
            '<radialGradient id="r" cx=".5" cy=".4" r=".6"><stop offset="0" stop-color="hsl(%d,90%%,60%%)" stop-opacity=".55"/>'
            '<stop offset="1" stop-color="#000" stop-opacity="0"/></radialGradient></defs>'
            '<rect width="%d" height="%d" fill="url(#g)"/><rect width="%d" height="%d" fill="url(#r)"/>'
            '<circle cx="%d" cy="%d" r="%d" fill="none" stroke="#fff" stroke-opacity=".25" stroke-width="3"/>'
            '<circle cx="%d" cy="%d" r="%d" fill="none" stroke="#fff" stroke-opacity=".15" stroke-width="2"/>'
            '<text x="%d" y="%d" fill="#fff" font-family="sans-serif" font-weight="800" font-size="%d" text-anchor="middle" letter-spacing="3">%s</text></svg>'
            % (w, h, h1, h2, h1, w, h, w, h, cx, cy, h * 0.22, cx, cy, h * 0.32,
               cx, h * 0.86, 54 if variant == "portrait" else 72, title.upper()[:22])).encode()


# --------------------------------------------------------------------------
# Core
# --------------------------------------------------------------------------
ICON_HOSTS = ("https://cdn.fastly.steamstatic.com", "https://cdn.cloudflare.steamstatic.com",
              "https://shared.fastly.steamstatic.com", "https://cdn.akamai.steamstatic.com",
              "https://steamcdn-a.akamaihd.net", "https://media.steampowered.com")


ASSET_HOST = "https://shared.akamai.steamstatic.com"      # newer games' icons live here, under community_assets/


def ach_icon_urls(appid, icon):
    urls = _ach_icon_urls(appid, icon)
    m = re.search(r"/apps/(\d+)/([0-9a-fA-F]{20,})\.(?:jpg|png)", urls[0]) if urls else None
    if m:                                                # the path GameHUD uses, which works for newer games
        first = "%s/community_assets/images/apps/%s/%s.jpg" % (ASSET_HOST, m.group(1), m.group(2))
        urls = [first] + [u for u in urls if u != first]
    return urls


def _ach_icon_urls(appid, icon):
    """Candidate URLs for an achievement icon. The schema gives a full URL for older games but only a
    bare hash (or an apps/<id>/<hash>.jpg path) for newer ones, and Steam has moved CDN hosts over time."""
    icon = str(icon or "").strip()
    if not icon:
        return []
    if icon.startswith(("http://", "https://")):
        parts = urllib.parse.urlparse(icon)
        host = parts.hostname or ""
        if not host.endswith(("steamstatic.com", "akamaihd.net")):
            return []
        return [icon] + [h + parts.path for h in ICON_HOSTS if not icon.startswith(h)]
    name = icon.lstrip("/")
    if not re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", name) or ".." in name:
        return []
    if "." not in name:
        name += ".jpg"
    if name.startswith("steamcommunity/public/images/"):
        path = "/" + name
    elif name.startswith("apps/"):
        path = "/steamcommunity/public/images/" + name
    else:
        path = "/steamcommunity/public/images/apps/%d/%s" % (appid, name)
    return [h + path for h in ICON_HOSTS]


def demo_weather():
    days = []
    for i, (code, hi, lo, rain) in enumerate([(2, 4, -6, 10), (71, -1, -9, 70), (3, 2, -7, 20), (0, 7, -4, 0)]):
        days.append({"date": time.strftime("%Y-%m-%d", time.localtime(time.time() + 86400 * i)),
                     "code": code, "hi": hi, "lo": lo, "rain": rain})
    return {"place": "Sample City", "temp": 1, "feels": -4, "code": 2, "day": True, "wind": 19,
            "days": days, "at": int(time.time() * 1000)}


def parse_weather(data, label):
    """Open-Meteo forecast JSON -> compact metric dict (C, km/h); None when the shape is wrong."""
    try:
        cur, daily = data["current"], data["daily"]

        def num(x):
            return None if x is None else int(round(float(x)))
        days = []
        for i, day in enumerate(daily["time"][:4]):
            days.append({"date": str(day), "code": int(daily["weather_code"][i]),
                         "hi": num(daily["temperature_2m_max"][i]), "lo": num(daily["temperature_2m_min"][i]),
                         "rain": num((daily.get("precipitation_probability_max") or [None] * 9)[i])})
        if cur.get("temperature_2m") is None or not days:
            return None
        return {"place": label, "temp": num(cur["temperature_2m"]), "feels": num(cur.get("apparent_temperature")),
                "code": int(cur.get("weather_code") or 0), "day": bool(cur.get("is_day", 1)),
                "wind": num(cur.get("wind_speed_10m")), "days": days, "at": int(time.time() * 1000)}
    except (TypeError, KeyError, IndexError, ValueError):
        return None


def is_latin_text(text):
    """True when the letters are mostly Latin script (accents fine); filters Cyrillic, CJK, etc."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return True
    latin = sum(1 for c in letters if ord(c) < 0x250)
    return latin / len(letters) >= 0.8


class PyroDisplay:
    def __init__(self, cfg, demo=False):
        self.cfg = cfg
        self.demo = demo
        self.steam = SteamLocal(cfg)
        self.hub = Hub()
        self.lock = threading.RLock()
        self.started = time.time()
        self.fast_done = self.slow_done = time.time()
        self.last_clientlog = 0.0
        self.game = None
        self.last_game = None
        self.recent_games = []          # newest first, up to RECENT_MAX, includes last_game
        self.temps = {"cpu": None, "gpu": None}
        self.sig = None
        self.port = int(cfg.get("port") or 8765)
        self.profile = {"name": "PyroSplat", "file": "demo"} if demo else {}
        self._ip = (0.0, None)
        self.art_locks = {}
        self.art_fail = {}
        self.schema = {}
        self.schema_miss = {}
        self.update_found = None
        self.recent_players = {}        # appid -> (when, players now) for the games on the idle art screen
        self.update_lock = threading.Lock()
        self.pct = {}
        self.names = {}
        self.sgdb_ids = {}
        self.ach_icons = {}
        self._icon_warned = set()
        self.profile_bg = {}             # {"image","mp4","webm": file names in DATA_DIR, "src": what they came from}
        self._xml_icons = {}            # appid -> (time, {apiname: icon url}) from the Steam Community stats page
        self.timers = {"players": 0.0, "ach": 0.0, "profile": 0.0, "friends": 0.0, "downloads": 0.0, "news": 0.0}
        self.friends = {}              # steamid -> {id, name, avatar, state, gid, game}
        self.friend_ids, self.friend_ids_at = [], 0.0
        self.friend_since = {}         # steamid -> unix time they became your friend
        self.fdetail = {}              # steamid -> {"at", "gid", "data"}
        self.friends_ready, self.friends_polled = False, 0.0
        self._miss = {}                # debounce counters for "went offline" / "stopped playing"
        self.news = {}                 # appid -> (fetched at, item or None)
        self.download = None
        self.weather, self.wgeo, self.weather_next = None, None, 0.0
        if demo:
            self.weather = demo_weather()
        self.recap = None
        self.playlog = {}
        self._rarest_tried, self._prefetched = set(), set()
        self.demo_cycle = -1
        self.demo_friend_fired = set()
        self.status = {"api_error": None, "update": "not checked yet"}
        self.version = updater.read_version(APP_DIR)
        self.t0 = time.time() - float(os.environ.get("PYRODISPLAY_DEMO_PHASE", "0"))
        self.demo_fired = set()
        ART_DIR.mkdir(parents=True, exist_ok=True)
        if demo:
            self._demo_friends()
        self._load_state()
        self.web_version = self._web_version()

    # ---- persistence -----------------------------------------------------
    def _load_state(self):
        try:
            data = json.loads(STATE_PATH.read_text())
            self.last_game = data.get("last_game")
            rec = data.get("recent_games")
            if isinstance(rec, list):
                self.recent_games = [g for g in rec if isinstance(g, dict) and g.get("id") and g.get("name")][:RECENT_MAX]
        except (OSError, ValueError):
            pass
        if not self.demo:                                   # drop fake games a demo run may have left behind
            is_demo = lambda g: isinstance(g, dict) and str(g.get("id", "")).startswith("99999")
            if is_demo(self.last_game):
                self.last_game = None
            self.recent_games = [g for g in self.recent_games if not is_demo(g)]
        if self.demo and not self.last_game:
            self.last_game = {"kind": "steam", "id": "999998", "name": "Hollow Garden",
                              "ended": int((time.time() - 5400) * 1000),
                              "rarest": {"id": "r1", "name": "Echo Of Eternity",
                                         "desc": "Complete the chapter without dying once.",
                                         "icon": "/ach/999998/r1", "pct": 1.8,
                                         "time": int((time.time() - 9 * 86400) * 1000)}}
            self.recent_games = [self.last_game,
                                 {"kind": "steam", "id": "999997", "name": "Neon Drift", "ended": int((time.time() - 86400) * 1000)},
                                 {"kind": "steam", "id": "999996", "name": "Iron Harvest", "ended": int((time.time() - 3 * 86400) * 1000)}]
        if self.last_game and not self.recent_games:
            self.recent_games = [self.last_game]
        try:
            raw = json.loads(PLAYLOG_PATH.read_text())
            if isinstance(raw, dict) and not self.demo:
                self.playlog = {d: v for d, v in raw.items() if isinstance(v, dict) and isinstance(v.get("s"), (int, float))}
        except (OSError, ValueError):
            pass

    # ---- play log (seconds per day, for "this week") ---------------------
    def _add_play(self, start, end, name):
        """Adds one finished session to the log, split at midnight (computer's local time)."""
        if self.demo or end - start < 30:
            return
        t = start
        while t < end:
            lt = time.localtime(t)
            nxt = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + 1, 0, 0, 0, 0, 0, -1))
            seg = min(end, nxt) - t
            day = self.playlog.setdefault(time.strftime("%Y-%m-%d", lt), {"s": 0, "games": {}})
            day["s"] = round(day["s"] + seg)
            games = day.setdefault("games", {})
            games[name] = round(games.get(name, 0) + seg)
            if len(games) > 12:                                # keep the log small: drop the shortest
                for k in sorted(games, key=games.get)[:len(games) - 12]:
                    del games[k]
            t = max(nxt, t + 1)
        for d in sorted(self.playlog)[:-PLAYLOG_DAYS]:
            del self.playlog[d]
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            PLAYLOG_PATH.write_text(json.dumps(self.playlog))
        except OSError as exc:
            log.warning("could not save the play log: %s", exc)

    def week_view(self):
        """The last 7 days (today last): minutes per day, the total and the most played game. None when nothing was played."""
        log_ = self.playlog
        if self.demo:
            base = [35, 120, 0, 210, 95, 300, 140]
            log_ = {}
            for i in range(7):
                day = time.strftime("%Y-%m-%d", time.localtime(time.time() - (6 - i) * 86400))
                log_[day] = {"s": base[i] * 60, "games": {"Hollow Garden": base[i] * 40, "Neon Drift": base[i] * 20}}
        days, games, total = [], {}, 0
        for i in range(6, -1, -1):
            day = time.strftime("%Y-%m-%d", time.localtime(time.time() - i * 86400))
            rec = log_.get(day) or {}
            secs = rec.get("s", 0)
            days.append({"d": day, "m": int(round(secs / 60))})
            total += secs
            for n, sec in (rec.get("games") or {}).items():
                games[n] = games.get(n, 0) + sec
        if total < 60:
            return None
        top = max(games, key=games.get) if games else None
        return {"days": days, "total": int(round(total / 60)),
                "top": ({"name": top, "m": int(round(games[top] / 60))} if top else None)}

    def _save_state(self):
        if self.demo:                                       # a demo run must never overwrite the real history
            return
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            STATE_PATH.write_text(json.dumps({"last_game": self.last_game, "recent_games": self.recent_games}))
        except OSError as exc:
            log.warning("could not save state: %s", exc)

    def _web_version(self):
        h = hashlib.sha1()
        for p in sorted(WEB_DIR.glob("*")):
            if p.is_file():
                st = p.stat()
                h.update(("%s:%d:%d" % (p.name, st.st_size, int(st.st_mtime))).encode())
        return h.hexdigest()[:10]

    # ---- steam web api ---------------------------------------------------
    def _key(self):
        return (self.cfg.get("steam_api_key") or "").strip()

    def _api(self, path, **params):
        params = {k: v for k, v in params.items() if v is not None}
        return http_json("https://api.steampowered.com/%s?%s" % (path, urllib.parse.urlencode(params)))

    def test_steam_key(self, key=None, steam_id=None):
        """Checks a Steam Web API key (the one typed, else the saved one) with one profile lookup."""
        key = (key or "").strip() if isinstance(key, str) else ""
        key = key or self._key()
        sid = (steam_id or "").strip() if isinstance(steam_id, str) else ""
        sid = sid or self.steam.steam_id()
        if not API_KEY_RE.match(key):
            return {"ok": False, "error": "That is not a Steam API key (32 letters and digits)."}
        if not STEAMID64_RE.match(sid or ""):
            return {"ok": False, "error": "No SteamID found yet. Sign in to Steam on this computer, or type your SteamID64."}
        data = self._api("ISteamUser/GetPlayerSummaries/v2/", key=key, steamids=sid)
        if data is None:
            return {"ok": False, "error": "Steam did not accept the key (or could not be reached). Check the key and try again."}
        try:
            player = data["response"]["players"][0]
        except (TypeError, KeyError, IndexError):
            return {"ok": False, "error": "The key works but no profile was found for that SteamID."}
        public = player.get("communityvisibilitystate") == 3
        return {"ok": True, "name": player.get("personaname", ""), "public": public,
                "note": "" if public else "Your Steam profile is not public, so achievements and friends will stay empty. Set Game details to Public in Steam privacy settings."}

    def fetch_players(self, appid):
        data = self._api("ISteamUserStats/GetNumberOfCurrentPlayers/v1/", appid=appid)
        try:
            return int(data["response"]["player_count"])
        except (TypeError, KeyError, ValueError):
            return None

    def fetch_total_minutes(self, appid):
        key, sid = self._key(), self.steam.steam_id()
        if not key or not sid:
            return None
        payload = json.dumps({"steamid": int(sid), "appids_filter": [appid],
                              "include_played_free_games": True})
        data = self._api("IPlayerService/GetOwnedGames/v1/", key=key, input_json=payload)
        try:
            for g in data["response"].get("games", []):
                if int(g["appid"]) == appid:
                    return int(g["playtime_forever"])
        except (TypeError, KeyError, ValueError):
            pass
        return None

    def fetch_recent_game(self):
        key, sid = self._key(), self.steam.steam_id()
        if not key or not sid:
            return None
        data = self._api("IPlayerService/GetRecentlyPlayedGames/v1/", key=key, steamid=sid, count=1)
        try:
            g = data["response"]["games"][0]
            return {"kind": "steam", "id": str(g["appid"]), "name": g.get("name") or "App %s" % g["appid"],
                    "ended": int(g.get("rtime_last_played", 0)) * 1000 or int(time.time() * 1000)}
        except (TypeError, KeyError, IndexError, ValueError):
            return None

    def get_schema(self, appid):
        if appid in self.schema:
            return self.schema[appid]
        if time.time() - self.schema_miss.get(appid, 0) < 600:
            return {}
        key = self._key()
        out = {}
        data = self._api("ISteamUserStats/GetSchemaForGame/v2/", key=key, appid=appid, l="english") if key else None
        try:
            for a in data["game"]["availableGameStats"]["achievements"]:
                out[a["name"]] = {"name": a.get("displayName") or a["name"],
                                  "desc": a.get("description") or "",
                                  "icon": a.get("icon") or a.get("icongray") or ""}
        except (TypeError, KeyError):
            pass
        if out:
            self.schema[appid] = out
        elif key:
            self.schema_miss[appid] = time.time()          # empty answer: try again later instead of caching nothing forever
        return out

    def get_global_pct(self, appid):
        if appid in self.pct:
            return self.pct[appid]
        data = self._api("ISteamUserStats/GetGlobalAchievementPercentagesForApp/v2/", gameid=appid)
        out = {}
        try:
            for a in data["achievementpercentages"]["achievements"]:
                out[a["name"]] = round(float(a["percent"]), 1)
        except (TypeError, KeyError, ValueError):
            pass
        if out:
            self.pct[appid] = out
        return out

    def fetch_achievements(self, appid):
        """Returns {"unlocked", "total", "recent": [...], "ids": set} or None."""
        key, sid = self._key(), self.steam.steam_id()
        if not key or not sid:
            self.status["api_error"] = "Steam API key or SteamID missing"
            return None
        data = self._api("ISteamUserStats/GetPlayerAchievements/v1/", key=key, steamid=sid,
                         appid=appid, l="english")
        stats = (data or {}).get("playerstats") or {}
        if not stats.get("success"):
            err = str(stats.get("error") or "").strip()
            if any(w in err.lower() for w in ("profile", "private", "not public", "forbidden", "key")):
                self.status["api_error"] = err                     # something the user can fix
            else:                                                  # e.g. the game simply has no achievements
                self.status["api_error"] = None
                self.status["ach_note"] = err or "no achievement data for this game"
            return None
        self.status["api_error"] = None
        self.status["ach_note"] = None
        schema, pct = self.get_schema(appid), self.get_global_pct(appid)
        achs = stats.get("achievements") or []
        done = sorted((a for a in achs if a.get("achieved")), key=lambda a: a.get("unlocktime", 0), reverse=True)

        def entry(a):
            api = a.get("apiname")
            meta = schema.get(api, {})
            self.ach_icons[(appid, api)] = meta.get("icon", "")
            return {
                "id": api,
                "name": meta.get("name") or a.get("name") or api,
                "desc": meta.get("desc") or a.get("description") or "",
                "icon": "/ach/%d/%s" % (appid, urllib.parse.quote(api, safe="")),
                "pct": pct.get(api),
                "time": int(a.get("unlocktime", 0)) * 1000,
            }
        rated = [a for a in done if pct.get(a.get("apiname")) is not None]
        rare = min(rated, key=lambda a: pct[a["apiname"]]) if rated else None
        locked = [a for a in achs if not a.get("achieved") and pct.get(a.get("apiname")) is not None]
        easiest = max(locked, key=lambda a: pct[a["apiname"]]) if locked else None
        return {"unlocked": len(done), "total": len(achs),
                "next": ({k: v for k, v in entry(easiest).items() if k != "time"} if easiest else None),
                "recent": [entry(a) for a in done[:3]],
                "rarest": entry(rare) if rare else None,
                "ids": {a["apiname"]: entry(a) for a in done[:12]} if done else {},
                "all_ids": {a["apiname"] for a in done}}

    def store_name(self, appid):
        if appid in self.names:
            return self.names[appid]
        data = http_json("https://store.steampowered.com/api/appdetails?appids=%d&filters=basic" % appid)
        try:
            name = data[str(appid)]["data"]["name"]
        except (TypeError, KeyError):
            name = None
        self.names[appid] = name
        return name

    # ---- game model ------------------------------------------------------
    def describe(self, appid):
        name = self.steam.manifest_name(appid)
        if name:
            return {"kind": "steam", "id": str(appid), "name": name}
        sc = self.steam.shortcuts().get(appid)
        if sc:
            return {"kind": "shortcut", "id": str(appid), "name": sc["name"]}
        if appid >= 2 ** 31:
            return {"kind": "shortcut", "id": str(appid), "name": "Game %d" % appid}
        return {"kind": "steam", "id": str(appid), "name": self.store_name(appid) or "App %d" % appid}

    @staticmethod
    def art_urls(game):
        base = "/art/%s/%s" % (game["kind"], game["id"])
        return {"portrait": base + "/portrait", "hero": base + "/hero"}

    def public_game(self, g):
        if not g:
            return None
        out = {k: v for k, v in g.items() if not k.startswith("_")}
        out["art"] = self.art_urls(g)
        return out

    def start_game(self, appid, started):
        info = self.describe(appid)
        info.update({"session_start": int(started * 1000), "players": None,
                     "total_minutes": None, "ach": None, "_achieved": None})
        with self.lock:
            self.game = info
            self.timers.update(players=0.0, ach=0.0)
        log.info("game started: %s (%s)", info["name"], info["id"])
        threading.Thread(target=self._enrich, args=(appid, info), daemon=True).start()

    def stop_game(self):
        recap = None
        with self.lock:
            g = self.game
            self.game = None
            if g:
                ended = time.time()
                self.last_game = {"kind": g["kind"], "id": g["id"], "name": g["name"], "ended": int(ended * 1000)}
                rare = (g.get("ach") or {}).get("rarest")
                if rare:
                    self.last_game["rarest"] = dict(rare)
                self.recent_games = [self.last_game] + [x for x in self.recent_games
                                                       if not (x.get("kind") == g["kind"] and str(x.get("id")) == str(g["id"]))]
                self.recent_games = self.recent_games[:RECENT_MAX]
                self._save_state()
                self._add_play(g["session_start"] / 1000.0, ended, g["name"])
                recap = self.build_recap(g, ended)
        if g:
            log.info("game stopped: %s", g["name"])
        if recap and self.cfg.get("show_recap"):
            self.recap = recap
            self.hub.publish("recap", recap)

    def build_recap(self, g, ended):
        """What you did in the session that just ended, or None for a short one."""
        minutes = int((ended * 1000 - g["session_start"]) / 60000)
        if minutes < RECAP_MIN_MINUTES:
            return None
        fresh = g.get("_session_ach") or []
        rated = [a for a in fresh if a.get("pct") is not None]
        rare = min(rated, key=lambda a: a["pct"]) if rated else None
        ach = g.get("ach") or {}
        return {"name": g["name"], "kind": g["kind"], "id": g["id"], "art": self.art_urls(g), "minutes": minutes,
                "ach_new": len(fresh), "unlocked": ach.get("unlocked"), "total": ach.get("total"),
                "rare": ({k: rare.get(k) for k in ("name", "icon", "pct")} if rare else None),
                "at": int(ended * 1000)}

    def _enrich(self, appid, info):
        if info["kind"] != "steam":
            return
        total = self.fetch_total_minutes(appid)
        with self.lock:
            if self.game is info:
                info["total_minutes"] = total
        self.refresh_slow(force=True)

    def refresh_slow(self, force=False):
        with self.lock:
            g = self.game
        if not g or g["kind"] != "steam":
            return
        now = time.time()
        appid = int(g["id"])
        if force or now - self.timers["players"] >= 60:
            self.timers["players"] = now
            players = self.fetch_players(appid)
            with self.lock:
                if self.game is g and players is not None:
                    g["players"] = players
        if force or now - self.timers["ach"] >= ACH_POLL_SECONDS:
            self.timers["ach"] = now
            res = self.fetch_achievements(appid)
            if res is None:
                return
            fresh = []
            with self.lock:
                if self.game is not g:
                    return
                prev = g.get("_achieved")
                if prev is not None:
                    fresh = [v for k, v in res["ids"].items() if k not in prev]
                    fresh.sort(key=lambda a: a["time"])
                g["_achieved"] = res["all_ids"]
                if fresh:
                    g.setdefault("_session_ach", []).extend(fresh)
                g["ach"] = {"unlocked": res["unlocked"], "total": res["total"], "recent": res["recent"],
                            "next": res.get("next"), "rarest": res.get("rarest")}
            self.prefetch_icon(appid, res.get("rarest"))
            for a in fresh:
                self.hub.publish("achievement", {"game": g["name"], **a})
                log.info("achievement unlocked: %s", a["name"])

    def prefetch_icon(self, appid, ach):
        """Cache an achievement icon in the background so it still shows after a restart."""
        if not ach or (appid, ach["id"]) in self._prefetched:
            return
        self._prefetched.add((appid, ach["id"]))
        threading.Thread(target=self.ach_icon, args=(appid, ach["id"]), daemon=True).start()

    def rarest_tick(self):
        """Once per run, look up the rarest unlock of the last game if it was never recorded."""
        if self.demo or not self.cfg.get("show_rarest"):
            return
        with self.lock:
            g, last = self.game, self.last_game
        if g or not last or last.get("kind") != "steam" or "rarest" in last:
            return
        gid = str(last.get("id", ""))
        if not gid.isdigit() or gid in self._rarest_tried:
            return
        self._rarest_tried.add(gid)
        res = self.fetch_achievements(int(gid))
        rare = res.get("rarest") if res else None
        if rare:
            with self.lock:
                if self.last_game is last:
                    last["rarest"] = rare
                    self._save_state()
            self.prefetch_icon(int(gid), rare)

    # ---- art -------------------------------------------------------------
    def art_file(self, kind, gid, variant):
        """Resolve (and cache) artwork. Returns Path or None."""
        if variant not in ("portrait", "hero"):
            return None
        key = "%s_%s_%s" % (kind, gid, variant)
        for cached in ART_DIR.glob(key + ".*"):
            return cached
        if time.time() - self.art_fail.get(key, 0) < 600:
            return None
        lock = self.art_locks.setdefault(key, threading.Lock())
        with lock:
            for cached in ART_DIR.glob(key + ".*"):
                return cached
            found = self._find_art(kind, int(gid), variant, key)
            if not found:
                self.art_fail[key] = time.time()
            return found

    def _download(self, url, key, headers=None):
        try:
            data = http_get(url, headers=headers)
        except (urllib.error.URLError, OSError):
            return None
        if not looks_like_image(data):
            return None
        target = ART_DIR / (key + ext_for(data))
        target.write_bytes(data)
        return target

    def _find_art(self, kind, appid, variant, key):
        if kind == "shortcut":
            sc = self.steam.shortcuts().get(appid)
            if sc:
                local = self.steam.grid_file(appid, variant, sc)
                if local:
                    return local
            name = sc["name"] if sc else None
            return self._sgdb_art(name, variant, key) if name else None
        names = {"portrait": ("library_600x900.jpg", "library_capsule.jpg"),
                 "hero": ("library_hero.jpg",)}[variant]
        local = self.steam.librarycache_file(appid, names)
        if local:
            return local
        for host in ("https://cdn.cloudflare.steamstatic.com", "https://steamcdn-a.akamaihd.net"):
            got = self._download("%s/steam/apps/%d/%s" % (host, appid, names[0]), key)
            if got:
                return got
        data = http_json("https://store.steampowered.com/api/appdetails?appids=%d&filters=basic" % appid)
        try:
            url = data[str(appid)]["data"]["header_image"]
        except (TypeError, KeyError):
            return None
        return self._download(url, key)

    def _sgdb_art(self, name, variant, key):
        token = (self.cfg.get("steamgriddb_key") or "").strip()
        if not token:
            return None
        headers = {"Authorization": "Bearer " + token}
        base = "https://www.steamgriddb.com/api/v2"
        gid = self.sgdb_ids.get(name)
        if gid is None:
            res = http_json("%s/search/autocomplete/%s" % (base, urllib.parse.quote(name)), headers)
            try:
                gid = res["data"][0]["id"]
            except (TypeError, KeyError, IndexError):
                return None
            self.sgdb_ids[name] = gid
        if variant == "portrait":
            res = http_json("%s/grids/game/%s?dimensions=600x900&types=static" % (base, gid), headers)
        else:
            res = http_json("%s/heroes/game/%s?types=static" % (base, gid), headers)
        try:
            url = res["data"][0]["url"]
        except (TypeError, KeyError, IndexError):
            return None
        return self._download(url, key)

    def icon_diagnosis(self, appid, api):
        """What the server would try for one achievement icon, and what each address answered."""
        raw = self.ach_icons.get((appid, api)) or (self.get_schema(appid).get(api) or {}).get("icon", "")
        tries = []
        for url in ach_icon_urls(appid, raw)[:8]:
            try:
                data = http_get(url, timeout=8)
                tries.append({"url": url, "result": "image" if looks_like_image(data) else "not an image (%d bytes)" % len(data)})
            except (urllib.error.URLError, OSError) as exc:
                tries.append({"url": url, "result": str(exc)[:120]})
        return {"appid": appid, "api": api, "schema_icon": raw, "schema_entries": len(self.schema.get(appid, {})),
                "tries": tries, "community_icon": self.community_icons(appid).get(api)}

    def community_icons(self, appid):
        """Achievement icon URLs from the public Steam Community stats page (needs a public profile). Cached; an
        empty answer is retried after 10 minutes."""
        stamp, found = self._xml_icons.get(appid, (0, {}))
        if found or time.time() - stamp < 600:
            return found
        out, sid = {}, self.steam.steam_id()
        if sid:
            try:
                text = http_get("https://steamcommunity.com/profiles/%s/stats/%d/?xml=1" % (sid, appid), timeout=10).decode("utf-8", "replace")
            except (urllib.error.URLError, OSError):
                text = ""
            for block in re.findall(r"<achievement\b.*?</achievement>", text, re.S):
                name = re.search(r"<apiname>(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?</apiname>", block, re.S)
                icon = re.search(r"<iconClosed>(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?</iconClosed>", block, re.S)
                if name and icon and name.group(1) and icon.group(1):
                    out[name.group(1)] = icon.group(1)
        self._xml_icons[appid] = (time.time(), out)
        return out

    def ach_icon(self, appid, api):
        key = "ach_%d_%s" % (appid, re.sub(r"[^A-Za-z0-9_.-]", "_", api))
        for cached in ART_DIR.glob(key + ".*"):
            return cached
        raw = self.ach_icons.get((appid, api))
        if not raw:                                       # e.g. after a restart, when the rarest achievement came from the saved state
            raw = (self.get_schema(appid).get(api) or {}).get("icon", "")
            if raw:
                self.ach_icons[(appid, api)] = raw
        for url in ach_icon_urls(appid, raw):
            got = self._download(url, key)
            if got:
                return got
        alt = self.community_icons(appid).get(api)          # newer games often have no usable icon in the API schema
        if alt and alt != raw:
            for url in ach_icon_urls(appid, alt):
                got = self._download(url, key)
                if got:
                    return got
        self.status["icon_error"] = "no icon for %s (app %s), schema icon: %r" % (api, appid, raw)
        if raw and (appid, api) not in self._icon_warned and len(self._icon_warned) < 20:
            self._icon_warned.add((appid, api))
            log.warning("could not load achievement icon for app %s (%s); schema icon value: %r", appid, api, raw)
        return None

    # ---- snapshot / loops ------------------------------------------------
    def profile_tick(self):
        interval = 6 * 3600 if self.profile.get("file") else 600
        if self.cfg.get("logo_bg") == "profile" and not self.profile_bg and time.time() - self.timers.get("profile_bg", 0) > 300:
            self.timers["profile_bg"] = time.time()         # just switched on (or the last try failed): fetch it soon
            self.refresh_profile_bg()
        if time.time() - self.timers["profile"] < interval:
            return
        self.timers["profile"] = time.time()
        self.refresh_profile()
        if self.cfg.get("logo_bg") == "profile":
            self.refresh_profile_bg()

    def refresh_profile(self):
        """Steam name and profile picture from the official API (needs the API key and a SteamID)."""
        key, sid = self._key(), self.steam.steam_id()
        if not key or not sid:
            return
        data = self._api("ISteamUser/GetPlayerSummaries/v2/", key=key, steamids=sid)
        try:
            player = data["response"]["players"][0]
        except (TypeError, KeyError, IndexError):
            return
        name = str(player.get("personaname") or "")[:64]
        url = str(player.get("avatarfull") or "")
        host = urllib.parse.urlparse(url).hostname or ""
        info = {"name": name, "url": url, "file": self.profile.get("file")}
        have = info["file"] and (DATA_DIR / info["file"]).is_file()
        if url and host.endswith(("steamstatic.com", "akamaihd.net")) and (url != self.profile.get("url") or not have):
            try:
                blob = http_get(url, limit=2 * 1024 * 1024)
            except (urllib.error.URLError, OSError):
                blob = b""
            if blob and looks_like_image(blob):
                fname = "avatar" + ext_for(blob)
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                for old in DATA_DIR.glob("avatar.*"):
                    if old.name != fname:
                        old.unlink(missing_ok=True)
                tmp = DATA_DIR / (fname + ".tmp")
                tmp.write_bytes(blob)
                os.replace(tmp, DATA_DIR / fname)
                info["file"] = fname
        with self.lock:
            self.profile = info

    def refresh_profile_bg(self):
        """The Steam profile background (animated when the profile has one), cached in DATA_DIR. Only runs when the
        logo screen is set to use it."""
        key, sid = self._key(), self.steam.steam_id()
        if not key or not sid:
            self.status["profile_bg"] = "needs a Steam API key and SteamID"
            return
        data = self._api("IPlayerService/GetProfileItemsEquipped/v1/", key=key, steamid=sid)
        try:
            bg = data["response"]["profile_background"]
        except (TypeError, KeyError):
            bg = None
        if not isinstance(bg, dict):
            self.profile_bg = {}
            self.status["profile_bg"] = "no profile background is equipped (or the profile is private)"
            return
        wanted = {"image": bg.get("image_large"), "mp4": bg.get("movie_mp4_small") or bg.get("movie_mp4"),
                  "webm": bg.get("movie_webm_small") or bg.get("movie_webm")}
        src = json.dumps(wanted, sort_keys=True)
        if self.profile_bg.get("src") == src and all((DATA_DIR / self.profile_bg[k]).is_file() for k in ("image", "mp4", "webm") if self.profile_bg.get(k)):
            return
        got = {"src": src}
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        for kind, rel in wanted.items():
            rel = str(rel or "").strip().lstrip("/")
            if not rel or not re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", rel) or ".." in rel:
                continue
            ext = {"image": ".jpg", "mp4": ".mp4", "webm": ".webm"}[kind]
            for host in ICON_HOSTS:
                try:
                    blob = http_get("%s/steamcommunity/public/images/%s" % (host, rel), timeout=30, limit=40 * 1024 * 1024)
                except (urllib.error.URLError, OSError):
                    continue
                ok = looks_like_image(blob) if kind == "image" else (len(blob) > 1024 and (blob[4:8] == b"ftyp" if kind == "mp4" else blob[:4] == b"\x1a\x45\xdf\xa3"))
                if not ok:
                    continue
                fname = "profilebg" + ext if kind != "image" else "profilebg" + ext_for(blob)
                for old in DATA_DIR.glob("profilebg." + fname.split(".")[-1]):
                    old.unlink(missing_ok=True)
                tmp = DATA_DIR / (fname + ".tmp")
                tmp.write_bytes(blob)
                os.replace(tmp, DATA_DIR / fname)
                got[kind] = fname
                break
        self.profile_bg = got if any(k in got for k in ("image", "mp4", "webm")) else {}
        self.status["profile_bg"] = "ok" if self.profile_bg else "could not download the background"

    def profile_bg_view(self):
        """What the display needs to show the cached profile background, or None."""
        if self.cfg.get("logo_bg") != "profile" or not self.profile_bg:
            return None
        pb = self.profile_bg
        sources = [{"src": "/profilebg/" + k, "type": t} for k, t in (("mp4", "video/mp4"), ("webm", "video/webm")) if pb.get(k)]
        if not sources and not pb.get("image"):
            return None
        return {"video": sources, "image": "/profilebg/image" if pb.get("image") else None, "v": hash(pb.get("src")) & 0xffff}

    # ---- friends ---------------------------------------------------------
    def fetch_friend_ids(self):
        data = self._api("ISteamUser/GetFriendList/v1/", key=self._key(), steamid=self.steam.steam_id(),
                         relationship="friend")
        try:
            rows = data["friendslist"]["friends"][:FRIEND_MAX]
            self.friend_since = {str(f["steamid"]): int(f.get("friend_since") or 0) for f in rows}
            return [str(f["steamid"]) for f in rows]
        except (TypeError, KeyError, ValueError):
            return None

    def friends_update(self, players, baseline=False, complete=True):
        """Fold one poll of player summaries into self.friends. Returns the events to announce."""
        events, seen = [], set()
        with self.lock:
            for p in players:
                fid = str(p.get("steamid") or "")
                if not fid.isdigit():
                    continue
                seen.add(fid)
                ps = int(p.get("personastate") or 0)
                gid = str(p.get("gameid") or "")
                game = str(p.get("gameextrainfo") or "")[:80] or ("App %s" % gid if gid else "")
                cur = {"id": fid, "name": str(p.get("personaname") or "")[:40],
                       "avatar": str(p.get("avatarmedium") or ""),
                       "state": "offline" if ps == 0 else ("away" if ps in (3, 4) else "online"),
                       "gid": gid, "game": game}
                prev = self.friends.get(fid)
                if prev is None or baseline:
                    self.friends[fid] = cur
                    self._miss.pop(fid, None)
                    continue
                was_on, now_on = prev["state"] != "offline", cur["state"] != "offline"
                kind = None
                if not was_on and now_on:
                    kind = "game_start" if gid else "online"
                elif was_on and now_on:
                    if gid and not prev["gid"]:
                        kind = "game_start"
                    elif gid and prev["gid"] and gid != prev["gid"]:
                        kind = "game_change"
                    elif not gid and prev["gid"]:
                        kind = "game_stop"
                elif was_on and not now_on:
                    kind = "offline"
                if kind in ("offline", "game_stop"):          # Steam presence flickers: confirm twice
                    self._miss[fid] = self._miss.get(fid, 0) + 1
                    if self._miss[fid] < 2:
                        continue
                self._miss.pop(fid, None)
                self.friends[fid] = cur
                if kind:
                    shown = prev if kind in ("offline", "game_stop") else cur
                    events.append({"kind": kind, "fid": fid, "name": cur["name"] or prev["name"],
                                   "avatar": self.friend_avatar_url(cur),
                                   "game": (shown["game"] if kind in ("offline", "game_stop") else cur["game"]),
                                   "gid": (shown["gid"] if kind in ("offline", "game_stop") else cur["gid"]),
                                   "from_game": prev["game"] if kind == "game_change" else ""})
            if complete:
                for fid in [k for k in self.friends if k not in seen]:
                    del self.friends[fid]
        return events[:4]

    @staticmethod
    def friend_avatar_url(f):
        return "/favatar/%s?h=%s" % (f["id"], hashlib.md5((f.get("avatar") or "").encode()).hexdigest()[:8])

    def friend_alert_ok(self, ev):
        mode = self.cfg.get("friend_alerts")
        if mode == "off":
            return False
        return mode == "all" or ev["kind"] in ("game_start", "game_change")

    def friends_tick(self):
        if self.demo or not self.cfg.get("friends"):
            return
        key, sid = self._key(), self.steam.steam_id()
        if not key or not sid:
            return
        now = time.time()
        if now - self.timers["friends"] < FRIEND_POLL_SECONDS:
            return
        self.timers["friends"] = now
        if not self.friend_ids or now - self.friend_ids_at > 600:
            ids = self.fetch_friend_ids()
            if ids is None:
                self.status["friends"] = "could not read your friends list"
                self.friend_ids_at = now - 540            # try again in a minute
                return
            self.friend_ids, self.friend_ids_at = ids, now
        players, complete = [], True
        for i in range(0, len(self.friend_ids), 100):
            data = self._api("ISteamUser/GetPlayerSummaries/v2/", key=key,
                             steamids=",".join(self.friend_ids[i:i + 100]))
            try:
                players += data["response"]["players"]
            except (TypeError, KeyError):
                complete = False
        if not players:
            return
        baseline = (not self.friends_ready) or (now - self.friends_polled > 300)
        events = self.friends_update(players, baseline, complete)
        self.friends_ready, self.friends_polled = True, now
        online = sum(1 for f in self.friends.values() if f["state"] != "offline")
        self.status["friends"] = "%d friends, %d online" % (len(self.friends), online)
        for ev in events:
            log.info("friend event: %s %s %s", ev["kind"], ev["name"], ev["game"])
            if self.friend_alert_ok(ev):
                self.hub.publish("friend", ev)

    def fetch_friend_achievement(self, fid, appid, name):
        data = self._api("ISteamUserStats/GetPlayerAchievements/v1/", key=self._key(), steamid=fid,
                         appid=appid, l="english")
        stats = (data or {}).get("playerstats") or {}
        if not stats.get("success"):
            return None
        achs = stats.get("achievements") or []
        done = [a for a in achs if a.get("achieved")]
        if not done:
            return None
        last = max(done, key=lambda a: a.get("unlocktime", 0))
        api = last.get("apiname")
        meta = self.get_schema(appid).get(api, {})
        self.ach_icons[(appid, api)] = meta.get("icon", "")
        return {"name": str(meta.get("name") or last.get("name") or api)[:60], "game": str(name or "")[:60],
                "icon": "/ach/%d/%s" % (appid, urllib.parse.quote(api, safe="")),
                "time": int(last.get("unlocktime", 0)) * 1000, "unlocked": len(done), "total": len(achs)}

    def fetch_friend_detail(self, fid, gid, gname):
        """Recent games, level and latest achievement for one friend; fields are left out when their
        profile keeps game details private."""
        key, out = self._key(), {}
        rec = self._api("IPlayerService/GetRecentlyPlayedGames/v1/", key=key, steamid=fid, count=3)
        games = []
        try:
            for g in rec["response"]["games"][:3]:
                games.append({"id": str(g["appid"]), "name": str(g.get("name") or "")[:60],
                              "mins": int(g.get("playtime_2weeks") or 0)})
        except (TypeError, KeyError, ValueError):
            pass
        out["recent"] = games
        lvl = self._api("IPlayerService/GetSteamLevel/v1/", key=key, steamid=fid)
        try:
            out["level"] = int(lvl["response"]["player_level"])
        except (TypeError, KeyError, ValueError):
            pass
        tries = [(int(gid), gname)] if str(gid).isdigit() else []
        for g in games:
            if g["id"].isdigit() and int(g["id"]) not in [t[0] for t in tries]:
                tries.append((int(g["id"]), g["name"]))
        for appid, name in tries[:2]:
            ach = self.fetch_friend_achievement(fid, appid, name)
            if ach:
                out["ach"] = ach
                break
        return out

    def friend_details_tick(self):
        """Fill in the extra card details for the online friends (capped, so API use stays small)."""
        if self.demo or not self.cfg.get("friends") or not self._key():
            return
        with self.lock:
            rows = self.friends_view()
        if not rows or len(rows) > FRIEND_DETAIL_MAX:
            return
        now, done = time.time(), 0
        for r in rows:
            d = self.fdetail.get(r["id"])
            stale = d is None or now - d["at"] > FRIEND_DETAIL_TTL or (d["gid"] != r["gid"] and now - d["at"] > 60)
            if not stale:
                continue
            data = self.fetch_friend_detail(r["id"], r["gid"], r["game"])
            with self.lock:
                self.fdetail[r["id"]] = {"at": now, "gid": r["gid"], "data": data}
            done += 1
            if done >= 2:                       # a couple of friends per pass keeps API bursts small
                break
        with self.lock:
            for fid in [k for k in self.fdetail if k not in self.friends]:
                del self.fdetail[fid]

    def friends_view(self):
        """The friends worth showing: in a game first, then online, then away. Caller holds the lock."""
        order = {"online": 1, "away": 2}
        rows = []
        for f in self.friends.values():
            if f["state"] == "offline":
                continue
            d = self.fdetail.get(f["id"])
            rows.append({"id": f["id"], "name": f["name"], "state": "game" if f["gid"] else f["state"],
                         "game": f["game"], "gid": f["gid"], "avatar": self.friend_avatar_url(f),
                         "since": self.friend_since.get(f["id"]) or None, "detail": d["data"] if d else None})
        rows.sort(key=lambda r: (0 if r["state"] == "game" else order.get(r["state"], 3), r["game"].lower(), r["name"].lower()))
        return rows[:12]

    def friend_avatar(self, fid):
        """Cached friend avatar file (downloaded once from Steam's CDN), or None."""
        with self.lock:
            f = self.friends.get(fid)
        if not f:
            return None
        url = f.get("avatar") or ""
        host = urllib.parse.urlparse(url).hostname or ""
        if not url or not host.endswith(("steamstatic.com", "akamaihd.net")):
            return None
        tag = hashlib.md5(url.encode()).hexdigest()[:8]
        fdir = DATA_DIR / "friends"
        for hit in fdir.glob("%s-%s.*" % (fid, tag)):
            return hit
        try:
            blob = http_get(url, limit=512 * 1024)
        except (urllib.error.URLError, OSError):
            return None
        if not blob or not looks_like_image(blob):
            return None
        fdir.mkdir(parents=True, exist_ok=True)
        for old in fdir.glob("%s-*" % fid):
            old.unlink(missing_ok=True)
        files = sorted(fdir.glob("*"), key=lambda p: p.stat().st_mtime)
        for old in files[:-(FRIEND_MAX * 2)]:
            old.unlink(missing_ok=True)
        target = fdir / ("%s-%s%s" % (fid, tag, ext_for(blob)))
        target.write_bytes(blob)
        return target

    # ---- downloads and news ----------------------------------------------
    def scan_downloads(self, now=None):
        """The Steam download that is moving right now, from the app manifests, or None."""
        now = now or time.time()
        best = None
        for lib in self.steam.libraries():
            try:
                files = list(lib.glob("appmanifest_*.acf"))
            except OSError:
                continue
            for path in files:
                try:
                    if now - path.stat().st_mtime > DOWNLOAD_FRESH_SECONDS:
                        continue
                except OSError:
                    continue
                data = self.steam._read_vdf(path).get("AppState") or {}
                try:
                    want, done = int(data.get("BytesToDownload") or 0), int(data.get("BytesDownloaded") or 0)
                    stage_want, staged = int(data.get("BytesToStage") or 0), int(data.get("BytesStaged") or 0)
                except (TypeError, ValueError):
                    continue
                if (want <= 0 and stage_want <= 0) or (done >= want and staged >= stage_want):
                    continue
                frac = done / want if want > 0 and done < want else (staged / stage_want if stage_want > 0 else 1.0)
                item = {"id": str(data.get("appid") or ""), "name": str(data.get("name") or "A game")[:60],
                        "pct": int(max(0.0, min(1.0, frac)) * 100)}
                if best is None or item["pct"] < best["pct"]:
                    best = item
        return best

    def news_target(self):
        with self.lock:
            g = self.game if self.game else self.last_game
        return int(g["id"]) if g and g.get("kind") == "steam" and str(g.get("id", "")).isdigit() else None

    def recent_players_tick(self):
        """Players online for the last few games (the idle art screen shows it). Refreshed every 5 minutes."""
        for rg in list(self.recent_games[:RECENT_MAX]):
            gid = str(rg.get("id") or "")
            if rg.get("kind") != "steam" or not gid.isdigit():
                continue
            stamp, _ = self.recent_players.get(int(gid), (0.0, None))
            if time.time() - stamp < 300:
                continue
            count = self.fetch_players(int(gid))
            self.recent_players[int(gid)] = (time.time(), count)

    def players_for(self, game):
        gid = str((game or {}).get("id") or "")
        if self.demo:
            return 1000 + (int(gid) % 9000) * 3 if gid.isdigit() else None
        if (game or {}).get("kind") != "steam" or not gid.isdigit():
            return None
        return self.recent_players.get(int(gid), (0, None))[1]

    def news_tick(self):
        appid = self.news_target()
        if not appid or not self.cfg.get("show_news"):
            return
        stamp, _ = self.news.get(appid, (0.0, None))
        if time.time() - stamp < NEWS_TTL:
            return
        # Official developer announcements only: the unfiltered feed mixes in third-party
        # sites in any language. Fall back to the full feed, keeping Latin-script titles.
        item = None
        for feeds in ("steam_community_announcements", ""):
            args = {"appid": appid, "count": 10, "maxlength": 1, "format": "json"}
            if feeds:
                args["feeds"] = feeds
            data = self._api("ISteamNews/GetNewsForApp/v2/", **args)
            try:
                for n in data["appnews"]["newsitems"]:
                    title = str(n.get("title") or "").strip()[:100]
                    if title and is_latin_text(title):
                        item = {"title": title, "date": int(n.get("date") or 0) * 1000,
                                "label": str(n.get("feedlabel") or "")[:30]}
                        break
            except (TypeError, KeyError, ValueError):
                pass
            if item:
                break
        self.news[appid] = (time.time() if item else time.time() - NEWS_TTL + 3600, item)

    def weather_tick(self):
        place = str(self.cfg.get("weather_place") or "").strip()
        if not self.cfg.get("weather") or not place:
            self.weather, self.wgeo = None, None
            self.status["weather"] = None
            return
        now = time.time()
        geo = self.wgeo
        if not geo or geo["query"] != place:
            data = http_json("https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(
                {"name": place, "count": 1, "language": "en", "format": "json"}))
            if data is None:
                self.weather_next = now + 60
                self.wgeo = {"query": place, "found": None}
                self.status["weather"] = "could not reach the weather service"
                return
            hits = data.get("results") or []
            try:
                r = hits[0]
                geo = {"query": place, "found": True, "lat": float(r["latitude"]), "lon": float(r["longitude"]),
                       "label": ", ".join(x for x in (r.get("name"), r.get("admin1")) if x)}
            except (IndexError, KeyError, TypeError, ValueError):
                geo = {"query": place, "found": False}
            self.wgeo, self.weather, self.weather_next = geo, None, 0.0
        if geo["found"] is None:      # earlier lookup failed on the network; try again after the wait
            if now >= self.weather_next:
                self.wgeo = None
            return
        if not geo["found"]:
            self.status["weather"] = "place not found, try a city and state or a ZIP code"
            return
        if now < self.weather_next:
            return
        data = http_json("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode({
            "latitude": geo["lat"], "longitude": geo["lon"], "timezone": "auto", "forecast_days": 4,
            "current": "temperature_2m,apparent_temperature,weather_code,is_day,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"}))
        w = parse_weather(data, geo["label"]) if data else None
        if w:
            self.weather, self.weather_next = w, now + WEATHER_TTL
            self.status["weather"] = geo["label"]
        else:
            self.weather_next = now + 60
            self.status["weather"] = "could not read the forecast"

    def avatar_path(self):
        fname = self.profile.get("file")
        path = DATA_DIR / fname if fname and fname != "demo" else None
        return path if path and path.is_file() else None

    def address(self):
        """'ip:port' for display, refreshed every 30 s so a changed lease shows up."""
        stamp, ip = self._ip
        if time.time() - stamp > 30:
            ip = lan_ip()
            self._ip = (time.time(), ip)
        return "%s:%d" % (ip, self.port) if ip else None

    def snapshot(self):
        with self.lock:
            game = self.public_game(self.game)
            last = None
            if self.last_game:
                last = dict(self.last_game)
                last["art"] = self.art_urls(last)
                last["players"] = self.players_for(last)
            recent = []
            for rg in self.recent_games[:RECENT_MAX]:
                item = {k: rg.get(k) for k in ("kind", "id", "name", "ended")}
                item["art"] = self.art_urls(rg)
                item["players"] = self.players_for(rg)
                recent.append(item)
            cfg = {k: self.cfg.get(k) for k in PUBLIC_CFG_KEYS}
            friends = self.friends_view() if self.cfg.get("friends") else []
            nid = self.news_target()
            news = (self.news.get(nid) or (0, None))[1] if (nid and self.cfg.get("show_news")) else None
            download = self.download if self.cfg.get("show_downloads") else None
            rarest = None
            if self.cfg.get("show_rarest") and not self.game and self.last_game and self.last_game.get("rarest"):
                rarest = dict(self.last_game["rarest"])
                rarest["game"] = self.last_game["name"]
            week = self.week_view() if self.cfg.get("show_week") else None
            weather = self.weather
            if weather and not self.demo and time.time() * 1000 - weather["at"] > WEATHER_STALE * 1000:
                weather = None
            if not self.cfg.get("weather"):
                weather = None
            if not self.cfg.get("show_temps"):
                temps = {"cpu": None, "gpu": None}
            else:
                temps = dict(self.temps)
        return {"v": self.web_version, "demo": self.demo, "cfg": cfg, "game": game,
                "font_faces": font_faces(cfg.get("font")), "profile_bg": self.profile_bg_view(), "rarest": rarest, "week": week, "friends": friends, "news": news, "download": download, "weather": weather,
                "last": last, "recent": recent, "temps": temps, "addr": self.address(),
                "avatar": bool(self.demo or self.avatar_path())}

    def push_if_changed(self, force=False):
        snap = self.snapshot()
        sig = json.dumps(snap, sort_keys=True)
        if force or sig != self.sig:
            self.sig = sig
            self.hub.publish("state", self.with_clock(snap))

    def with_clock(self, snap):
        snap = dict(snap)
        snap["now"] = int(time.time() * 1000)
        snap["tz"] = time.localtime().tm_gmtoff // 60
        snap["uptime"] = uptime_seconds(self.cfg.get("proc_root"))
        return snap

    def fast_tick(self):
        if self.cfg.load():
            log.info("config reloaded")
        self.web_version = self._web_version()
        if self.demo:
            self.demo_tick()
        else:
            found = detect_running(self.cfg)
            with self.lock:
                current = int(self.game["id"]) if self.game else None
            if found and found[0] != current:
                if current is not None:
                    self.stop_game()
                self.start_game(found[0], found[1])
            elif not found and current is not None:
                self.stop_game()
            self.temps = read_temps_any(self.cfg)
            if time.time() - self.timers["downloads"] >= 4:
                self.timers["downloads"] = time.time()
                try:
                    self.download = self.scan_downloads()
                except Exception:
                    log.exception("download scan failed")
        self.push_if_changed()

    def run_loops(self):
        def fast():
            while True:
                try:
                    self.fast_tick()
                except Exception:
                    log.exception("tick failed")
                self.fast_done = time.time()
                time.sleep(2)

        def slow():
            while True:
                try:
                    if not self.demo:
                        self.profile_tick()
                        self.refresh_slow()
                        self.friends_tick()
                        self.friend_details_tick()
                        self.news_tick()
                        self.recent_players_tick()
                        self.rarest_tick()
                        self.weather_tick()
                    self.hub.publish("ping", {"now": int(time.time() * 1000)})
                except Exception:
                    log.exception("slow refresh failed")
                self.slow_done = time.time()
                time.sleep(5)

        if not self.demo and not self.last_game:
            threading.Thread(target=self._init_last_game, daemon=True).start()
        for fn in (fast, slow):
            threading.Thread(target=fn, daemon=True).start()
        threading.Thread(target=self.watchdog, daemon=True, name="watchdog").start()
        if not self.demo:
            threading.Thread(target=self.update_loop, daemon=True).start()

    def watchdog(self):
        """Writes a line every 5 minutes, and the stacks of every thread if a loop stops making progress."""
        last_beat = time.time()
        dumped = {}
        while True:
            time.sleep(10)
            now = time.time()
            for name, stamp, limit in (("game detection", self.fast_done, 30), ("Steam/weather refresh", self.slow_done, 180)):
                if now - stamp > limit and dumped.get(name) != stamp:
                    dumped[name] = stamp
                    log.error("%s has been stuck for %d s, thread stacks follow:\n%s", name, now - stamp, dump_stacks())
                elif dumped.get(name) and now - stamp <= limit:
                    log.warning("%s is moving again", name)
                    dumped[name] = None
            if now - last_beat >= 300:
                last_beat = now
                with self.lock:
                    game = self.game["name"] if self.game else "none"
                mem = rss_mb()
                log.info("alive: up %d min, %d display(s) connected, game: %s, %d threads, last detection %d s ago%s",
                         (now - self.started) / 60, len(self.hub.clients), game, threading.active_count(), now - self.fast_done,
                         ", %d MB" % mem if mem else "")

    def _init_last_game(self):
        last = self.fetch_recent_game()
        if last:
            with self.lock:
                if not self.last_game:
                    self.last_game = last
                    self.recent_games = [last]
                    self._save_state()

    # ---- self-update -----------------------------------------------------
    def update_loop(self):
        """Mark the build healthy, then check GitHub for a new release every few minutes (default 5)."""
        time.sleep(60)
        updater.mark_healthy(APP_DIR)
        while True:
            try:
                self.check_update()
            except Exception as exc:
                self.status["update"] = "check failed: %s" % exc
                log.warning("update check failed: %s", exc)
            time.sleep(self.update_interval())

    def quit_server(self):
        """Stop for good: exit code 77 tells the launcher (supervisor.py) not to restart us."""
        log.info("quit requested")
        logging.shutdown()
        os._exit(77)

    def update_interval(self):
        """Seconds between update checks: update_check_minutes, kept between 5 minutes and 1 day."""
        try:
            minutes = float(self.cfg.get("update_check_minutes"))
        except (TypeError, ValueError):
            minutes = 5
        return int(max(5, min(1440, minutes)) * 60)

    def can_apply_update(self):
        """Only a launcher that restarts us (systemd, the Windows launcher, the desktop app) can finish an update."""
        return "INVOCATION_ID" in os.environ or bool(os.environ.get("PYRODISPLAY_SUPERVISED"))

    def check_update(self):
        """Look for a newer release. Installs it only when auto_update is on; otherwise Settings offers it."""
        found = updater.check_for_update(self.cfg.get("update_repo"), self.cfg.get("update_channel"), self.version)
        self.update_found = found
        self.status["update_checked"] = int(time.time())
        if not found:
            self.status["update"] = "up to date (%s)" % self.version
            return None
        log.info("update available: %s -> %s", self.version, found["version"])
        if not self.can_apply_update():
            self.status["update"] = "update %s available (not started by the service launcher, so install it by hand)" % found["version"]
            return found
        if self.cfg.get("auto_update"):
            self.install_update()
        self.status["update"] = "update %s available" % found["version"]
        return found

    def install_update(self):
        """Download, test and swap in the update found by check_update, then restart on it."""
        with self.update_lock:
            found = self.update_found
            if not found:
                raise ValueError("no update has been found yet, check first")
            if not self.can_apply_update():
                raise ValueError("this copy was not started by a launcher that can restart it")
            updater.apply_update(APP_DIR, found["tarball"], found["version"])
            log.info("updated to %s, restarting", found["version"])
            logging.shutdown()
            os._exit(0)          # systemd / the launcher restarts the service on the new build

    # ---- demo ------------------------------------------------------------
    def _demo_friends(self):
        hg, cw = ("999998", "Hollow Garden"), ("999999", "Cyber Wanderer: Echoes of the Rift")
        rows = [("1001", "Alex", "online", hg), ("1002", "Sam", "online", None), ("1003", "Riley", "away", None),
                ("1004", "Jordan", "offline", None), ("1005", "Casey", "online", cw), ("1006", "Morgan", "online", None)]
        self.friends = {fid: {"id": fid, "name": name, "avatar": "https://avatars.steamstatic.com/%s.jpg" % fid,
                              "state": state, "gid": g[0] if g else "", "game": g[1] if g else ""}
                        for fid, name, state, g in rows}
        det = {
            "1001": {"level": 87, "recent": [("Hollow Garden", 640), ("Cyber Wanderer: Echoes of the Rift", 210), ("Starfall Tactics", 95)],
                     "ach": ("Rift Walker", "/ach/999999/a1", 3 * 3600, 31, 42, "Hollow Garden")},
            "1002": {"level": 23, "recent": [("Cyber Wanderer: Echoes of the Rift", 380), ("Hollow Garden", 45)],
                     "ach": ("Gear Head", "/ach/999999/a2", 26 * 3600, 18, 42, "Cyber Wanderer")},
            "1003": {"level": 142, "recent": [("Starfall Tactics", 900), ("Hollow Garden", 120)],
                     "ach": ("Last One Standing", "/ach/999999/a3", 5 * 86400, 9, 30, "Starfall Tactics")},
            "1005": {"level": 56, "recent": [("Cyber Wanderer: Echoes of the Rift", 1250), ("Starfall Tactics", 60)],
                     "ach": ("First Light", "/ach/999999/a1", 900, 40, 42, "Cyber Wanderer")},
            "1006": {"level": 9, "recent": [("Hollow Garden", 300)], "ach": None},
        }
        self.friend_since = {"1001": 1450000000, "1002": 1520000000, "1003": 1380000000, "1004": 1600000000,
                             "1005": 1490000000, "1006": 1660000000}
        self.fdetail = {}
        for fid, d in det.items():
            data = {"level": d["level"], "recent": [{"id": "999998", "name": n, "mins": m} for n, m in d["recent"]]}
            if d["ach"]:
                n, icon, ago_s, u, t, game = d["ach"]
                data["ach"] = {"name": n, "game": game, "icon": icon, "time": int((time.time() - ago_s) * 1000),
                               "unlocked": u, "total": t}
            self.fdetail[fid] = {"at": time.time(), "gid": "", "data": data}

    def _demo_friend_events(self, cycle, phase):
        hg, cw = ("999998", "Hollow Garden"), ("999999", "Cyber Wanderer: Echoes of the Rift")
        script = ((8, "1004", "online", None, ""), (16, "1002", "game_start", cw, ""),
                  (40, "1001", "game_change", cw, hg[1]), (64, "1003", "offline", None, ""))
        for at, fid, kind, g, frm in script:
            key = (cycle, at)
            if phase < at or key in self.demo_friend_fired:
                continue
            self.demo_friend_fired.add(key)
            f = self.friends[fid]
            if kind == "online":
                f["state"] = "online"
            elif kind in ("game_start", "game_change"):
                f["state"], f["gid"], f["game"] = "online", g[0], g[1]
            elif kind == "offline":
                f["state"] = "offline"
            ev = {"kind": kind, "fid": fid, "name": f["name"], "avatar": self.friend_avatar_url(f),
                  "game": f["game"], "gid": f["gid"], "from_game": frm}
            if self.friend_alert_ok(ev) and self.cfg.get("friends"):
                self.hub.publish("friend", ev)

    def demo_tick(self):
        elapsed = time.time() - self.t0
        cycle, phase = int(elapsed // 80), elapsed % 80
        if cycle != self.demo_cycle:
            self.demo_cycle = cycle
            self._demo_friends()
            self.demo_friend_fired.clear()
        self._demo_friend_events(cycle, phase)
        self.download = ({"id": "999998", "name": "Hollow Garden", "pct": 20 + int(phase) % 70}
                         if 8 <= phase < 40 else None)
        self.news[999999] = (time.time(), {"title": "Patch 1.4: Rift Trials and balance changes",
                                           "date": int((time.time() - 3 * 86400) * 1000), "label": "Patch Notes"})
        self.news[999998] = (time.time(), {"title": "Winter Bloom event starts this week",
                                           "date": int((time.time() - 86400) * 1000), "label": "Community Announcements"})
        phase = (time.time() - self.t0) % 80
        self.temps = {"cpu": 52 + int(phase) % 7, "gpu": 61 + int(phase) % 9}
        if phase < 22:
            if self.game:
                self.stop_game()
            self.demo_fired.clear()
            return
        if not self.game:
            self.game = {
                "kind": "steam", "id": "999999", "name": "Cyber Wanderer: Echoes of the Rift",
                "session_start": int((time.time() - 3725) * 1000), "players": 18342,
                "total_minutes": 8530, "_achieved": set(),
                "ach": {"unlocked": 18, "total": 42,
                        "next": {"id": "n1", "name": "Treasure Hunter", "desc": "Find 10 hidden chests.",
                                 "icon": "/ach/999999/n1", "pct": 47.2},
                        "recent": [
                    {"id": "a1", "name": "First Light", "desc": "Reach the surface.",
                     "icon": "/ach/999999/a1", "pct": 62.3, "time": int((time.time() - 3000) * 1000)},
                    {"id": "a2", "name": "Gear Head", "desc": "Upgrade every part.",
                     "icon": "/ach/999999/a2", "pct": 21.0, "time": int((time.time() - 86400) * 1000)},
                    {"id": "a3", "name": "Last One Standing", "desc": "Win without taking damage.",
                     "icon": "/ach/999999/a3", "pct": 3.4, "time": int((time.time() - 172800) * 1000)}]}}
        for at, pct, name in ((30, 38.0, "Rift Walker"), (55, 1.8, "Echo Of Eternity")):
            if phase > at and at not in self.demo_fired:
                self.demo_fired.add(at)
                self.game.setdefault("_session_ach", []).append({"name": name, "icon": "/ach/999999/demo%d" % at, "pct": pct})
                self.hub.publish("achievement", {
                    "game": self.game["name"], "id": "demo%d" % at, "name": name,
                    "desc": "Complete the chapter without dying once.", "icon": "/ach/999999/demo%d" % at,
                    "pct": pct, "time": int(time.time() * 1000)})


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
STATIC = {"/": "index.html", "/index.html": "index.html", "/settings": "settings.html",
          "/logo.svg": "logo.svg", "/loader.html": None, "/sw.js": "sw.js",
          "/icon-192.png": "icon-192.png", "/icon-512.png": "icon-512.png", "/icon-maskable-512.png": "icon-maskable-512.png"}
CTYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml",
          ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".otf": "font/otf", ".png": "image/png",
          ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
VIDEO_ROUTE = re.compile(r"^/video/([^/]+)$")
FONT_ROUTE = re.compile(r"^/font/(b|u)/([^/]+)$")
ART_ROUTE = re.compile(r"^/art/(steam|shortcut)/(\d+)/(portrait|hero)$")
ACH_ROUTE = re.compile(r"^/ach/(\d+)/([^/]+)$")
FAVATAR_ROUTE = re.compile(r"^/favatar/(\d{1,20})$")


API_KEY_RE = re.compile(r"^[0-9A-Fa-f]{32}$")
STEAMID64_RE = re.compile(r"^7656119\d{10}$")


def qr_svg(text, border=2):
    """A QR code as an SVG (black modules on white, with a quiet zone), made with the bundled qrcodegen."""
    qr = qrcodegen.QrCode.encode_text(text, qrcodegen.QrCode.Ecc.MEDIUM)
    n = qr.get_size()
    cells = []
    for y in range(n):
        x = 0
        while x < n:                                   # merge horizontal runs into one rectangle
            if qr.get_module(x, y):
                start = x
                while x < n and qr.get_module(x, y):
                    x += 1
                cells.append("M%d,%dh%dv1h-%dz" % (start + border, y + border, x - start, x - start))
            else:
                x += 1
    size = n + border * 2
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" shape-rendering="crispEdges">'
            '<rect width="100%%" height="100%%" fill="#fff"/><path d="%s" fill="#000"/></svg>' % (size, size, "".join(cells))).encode()


def backup_payload(app):
    """Display settings as a portable file. API keys and Steam IDs are never included."""
    return {"app": "pyrodisplay", "format": 1, "version": app.version,
            "exported": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "settings": {k: app.cfg.get(k) for k in UI_KEYS}}


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "PyroDisplay"

        def log_message(self, fmt, *args):
            log.debug("%s - %s", self.address_string(), fmt % args)

        def _send(self, code, body, ctype, cache="no-cache"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(body)

        def _index(self):
            """The display page with the look settings built in, so the very first frame (before any data
            arrives) already has the right orientation, theme and standby style."""
            try:
                html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
            except OSError:
                return self._send(404, b"not found", "text/plain")
            first = {k: app.cfg.get(k) for k in ("orientation", "landscape_rotation", "ui_size", "standby", "theme", "clock_24h")}
            tag = "<script>window.PD0=%s;</script>" % json.dumps(first).replace("</", "<\\/")
            html = html.replace("<head>", "<head>" + tag, 1)
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _file(self, path, cache="no-cache"):
            try:
                body = Path(path).read_bytes()
            except OSError:
                return self._send(404, b"not found", "text/plain")
            self._send(200, body, CTYPES.get(Path(path).suffix.lower(), "application/octet-stream"), cache)

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/events":
                return self._events()
            if path == "/health":
                return self._send(200, b"ok", "text/plain")
            if path == "/api/orient":                   # read by the Pi's waiting screen, which lives on another origin
                body = json.dumps({"orientation": app.cfg.get("orientation"), "landscape_rotation": app.cfg.get("landscape_rotation")})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body.encode())
                return
            if path == "/api/log":                      # the newest part of the server log, for bug reports
                try:
                    tail = "\n".join(LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-400:])
                except OSError:
                    tail = "no log yet"
                return self._send(200, tail.encode("utf-8")[-200000:], "text/plain; charset=utf-8")
            if path == "/manifest.webmanifest":
                manifest = {"id": "/", "name": "PyroDisplay", "short_name": "PyroDisplay", "start_url": "/", "scope": "/",
                            "display": "fullscreen", "display_override": ["fullscreen", "standalone"],
                            "orientation": "any", "background_color": "#000000", "theme_color": "#000000",
                            "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                                      {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                                      {"src": "/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
                                      {"src": "/logo.svg", "sizes": "any", "type": "image/svg+xml"}]}
                return self._send(200, json.dumps(manifest).encode(), "application/manifest+json")
            if path == "/api/state":
                return self._json(app.with_clock(app.snapshot()))
            if path == "/api/status":
                return self._json(self._status())
            if path == "/api/discover":
                return self._json({"computers": discovery.discover(1.0)})
            if path == "/api/backup":
                body = json.dumps(backup_payload(app), indent=2).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Disposition", 'attachment; filename="pyrodisplay-settings.json"')
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/qr.svg":
                query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                target = (query.get("p") or ["/settings"])[0]
                if target not in ("/", "/settings"):
                    target = "/settings"
                host = app.address() or self.headers.get("Host") or "localhost:%d" % app.port
                return self._send(200, qr_svg("http://%s%s" % (host, target)), "image/svg+xml", "max-age=60")
            if path == "/api/config":
                return self._json({k: app.cfg.get(k) for k in UI_KEYS})
            if path == "/api/videos":
                return self._json({"videos": list_videos(), "max_mb": VIDEO_MAX_BYTES // (1024 * 1024),
                                   "max_files": VIDEO_MAX_FILES, "folder": str(video_dir())})
            m = FAVATAR_ROUTE.match(path)
            if m:
                if app.demo:
                    return self._send(200, demo_svg("avatar", m.group(1), "x"), "image/svg+xml", "max-age=60")
                found = app.friend_avatar(m.group(1))
                return self._file(found, "max-age=86400") if found else self._send(404, b"no avatar", "text/plain", "max-age=60")
            if path == "/api/fonts":
                return self._json({"bundled": [{"id": k, "label": v["label"], "weights": sorted(v["files"])}
                                               for k, v in sorted(bundled_fonts().items(), key=lambda kv: kv[1]["label"])],
                                   "uploads": list_user_fonts(), "max_mb": FONT_MAX_BYTES // (1024 * 1024),
                                   "max_files": FONT_MAX_FILES, "folder": str(font_dir())})
            m = FONT_ROUTE.match(path)
            if m:
                return self._font(m.group(1), urllib.parse.unquote(m.group(2)))
            if path.startswith("/profilebg/"):
                kind = path.rsplit("/", 1)[-1]
                fname = app.profile_bg.get(kind) if kind in ("image", "mp4", "webm") else None
                if not fname or not (DATA_DIR / fname).is_file():
                    return self._send(404, b"no background", "text/plain")
                if kind == "image":
                    return self._file(DATA_DIR / fname, "max-age=3600")
                return self._ranged(DATA_DIR / fname, "video/mp4" if kind == "mp4" else "video/webm", "max-age=3600")
            if path == "/avatar":
                if app.demo:
                    return self._send(200, demo_svg("avatar", "x", ""), "image/svg+xml", "max-age=60")
                found = app.avatar_path()
                return self._file(found, "max-age=3600") if found else self._send(404, b"no avatar", "text/plain")
            m = VIDEO_ROUTE.match(path)
            if m:
                return self._video(urllib.parse.unquote(m.group(1)))
            if path == "/logo":
                for name in ("logo.svg", "logo.png", "logo.webp"):
                    custom = DATA_DIR / name
                    if custom.is_file():
                        return self._file(custom)
                return self._file(WEB_DIR / "logo.svg")
            if path in ("/", "/index.html"):
                return self._index()
            if path in STATIC and STATIC[path]:
                return self._file(WEB_DIR / STATIC[path])
            m = ART_ROUTE.match(path)
            if m:
                return self._art(*m.groups())
            m = ACH_ROUTE.match(path)
            if m:
                return self._ach(int(m.group(1)), urllib.parse.unquote(m.group(2)))
            m = re.match(r"^/api/icondebug/(\d+)/([^/]+)$", path)
            if m:
                return self._json(app.icon_diagnosis(int(m.group(1)), urllib.parse.unquote(m.group(2))))
            self._send(404, b"not found", "text/plain")

        def _video(self, name):
            match = next((v for v in list_videos() if v["name"] == name), None)
            if not match:
                return self._send(404, b"not found", "text/plain")
            return self._ranged(video_dir() / match["name"], VIDEO_EXTS[(video_dir() / match["name"]).suffix.lower()], "no-cache")

        def _ranged(self, path, ctype, cache):
            try:
                size = Path(path).stat().st_size
            except OSError:
                return self._send(404, b"not found", "text/plain")
            if size <= 0:
                return self._send(404, b"not found", "text/plain")
            start, end, code = 0, size - 1, 200
            header = self.headers.get("Range", "").strip()
            if header:
                m = re.match(r"^bytes=(\d*)-(\d*)$", header)
                if not m or (not m.group(1) and not m.group(2)):
                    return self._send(416, b"bad range", "text/plain")
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                if start > end or start >= size:
                    return self._send(416, b"bad range", "text/plain")
                code = 206
            length = end - start + 1
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if code == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            try:
                with open(path, "rb") as fh:
                    fh.seek(start)
                    while length > 0:
                        chunk = fh.read(min(65536, length))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        length -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def _font(self, kind, name):
            if kind == "b":
                if name == "LICENSES.txt":
                    return self._file(WEB_DIR / "fonts" / name, "max-age=86400") if (WEB_DIR / "fonts" / name).is_file() \
                        else self._send(404, b"not found", "text/plain")
                allowed = {fn for v in bundled_fonts().values() for fn in v["files"].values()}
                if name not in allowed:
                    return self._send(404, b"not found", "text/plain")
                return self._file(WEB_DIR / "fonts" / name, "max-age=86400")
            if name not in {f["name"] for f in list_user_fonts()}:
                return self._send(404, b"not found", "text/plain")
            return self._file(font_dir() / name, "no-cache")

        def _upload_font(self):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            name = clean_font_name((query.get("name") or [""])[0])
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if not name:
                return self._json({"error": "Use a .woff2, .woff, .ttf or .otf font file"}, 400)
            if length <= 0 or length > FONT_MAX_BYTES:
                return self._json({"error": "Font must be under %d MB" % (FONT_MAX_BYTES // (1024 * 1024))}, 413)
            existing = {f["name"] for f in list_user_fonts()}
            if name not in existing and len(existing) >= FONT_MAX_FILES:
                return self._json({"error": "Font limit reached (%d). Delete one first." % FONT_MAX_FILES}, 409)
            fdir = font_dir()
            fdir.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".upload-", suffix=".tmp", dir=str(fdir))
            head = b""
            try:
                with os.fdopen(fd, "wb") as out:
                    left = length
                    while left > 0:
                        chunk = self.rfile.read(min(262144, left))
                        if not chunk:
                            break
                        if not head:
                            head = chunk[:8]
                        out.write(chunk)
                        left -= len(chunk)
                if left != 0:
                    return self._json({"error": "Upload was cut off"}, 400)
                if not looks_like_font(head):
                    return self._json({"error": "That does not look like a font file"}, 400)
                os.replace(tmp, fdir / name)
                tmp = None
            finally:
                if tmp:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            self._json({"ok": True, "name": name, "value": "upload:" + name})
            app.push_if_changed()

        def _upload_video(self):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            name = clean_video_name((query.get("name") or [""])[0])
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if not name:
                return self._json({"error": "Use an .mp4, .webm, .m4v or .mov file"}, 400)
            if length <= 0 or length > VIDEO_MAX_BYTES:
                return self._json({"error": "File must be under %d MB" % (VIDEO_MAX_BYTES // (1024 * 1024))}, 413)
            existing = {v["name"] for v in list_videos()}
            if name not in existing and len(existing) >= VIDEO_MAX_FILES:
                return self._json({"error": "Video limit reached (%d). Delete one first." % VIDEO_MAX_FILES}, 409)
            vdir = video_dir()
            vdir.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".upload-", suffix=".tmp", dir=str(vdir))
            head = b""
            try:
                with os.fdopen(fd, "wb") as out:
                    left = length
                    while left > 0:
                        chunk = self.rfile.read(min(262144, left))
                        if not chunk:
                            break
                        if not head:
                            head = chunk[:16]
                        out.write(chunk)
                        left -= len(chunk)
                if left != 0:
                    return self._json({"error": "Upload was cut off"}, 400)
                if not looks_like_video(head):
                    return self._json({"error": "That does not look like an mp4 or webm video"}, 400)
                os.replace(tmp, vdir / name)
                tmp = None
            finally:
                if tmp:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            self._json({"ok": True, "name": name})

        def do_POST(self):
            route = urllib.parse.urlparse(self.path).path
            if route == "/api/quit":                       # used by the desktop app's Quit; this computer only
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    return self._json({"error": "this computer only"}, 403)
                self._json({"ok": True})
                threading.Timer(0.3, app.quit_server).start()
                return
            if route == "/api/clientlog":                 # what a display saw, so it appears next to the server's own lines
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    text = self.rfile.read(min(n, 512)).decode("utf-8", "replace")
                except (ValueError, OSError):
                    text = ""
                if text and time.time() - app.last_clientlog > 0.5:
                    app.last_clientlog = time.time()
                    log.info("display %s says: %s", self.client_address[0], " ".join(text.split())[:400])
                return self._send(204, b"", "text/plain")
            if route in ("/api/setup", "/api/setup/test"):
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(min(n, 4096)) or b"{}")
                    if not isinstance(body, dict):
                        raise ValueError
                except (ValueError, OSError):
                    return self._json({"error": "bad request"}, 400)
                if route == "/api/setup":
                    accepted = app.cfg.update_setup(body)
                    return self._json({"saved": sorted(accepted), "steam_id": app.steam.steam_id() or None,
                                       "api_key_set": bool(app._key())})
                return self._json(app.test_steam_key(body.get("steam_api_key"), body.get("steam_id")))
            if route == "/api/update/check":
                try:
                    app.check_update()
                except Exception as exc:
                    app.status["update"] = "check failed: %s" % exc
                    return self._json({"error": "could not check: %s" % exc}, 502)
                return self._json(self._status())
            if route == "/api/update/apply":
                if not app.update_found:
                    return self._json({"error": "no update found, check first"}, 409)
                if not app.can_apply_update():
                    return self._json({"error": "this copy cannot restart itself, install the update by hand"}, 409)
                version = app.update_found["version"]
                def go():
                    try:
                        app.install_update()
                    except Exception as exc:
                        app.status["update"] = "update failed: %s" % exc
                        log.warning("update failed: %s", exc)
                threading.Timer(0.3, go).start()
                return self._json({"ok": True, "version": version})
            if route == "/api/video":
                return self._upload_video()
            if route == "/api/font":
                return self._upload_font()
            if route == "/api/font/delete":
                try:
                    body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", "0")), 4096)).decode("utf-8"))
                    target = str(body.get("name", ""))
                except (ValueError, OSError, AttributeError):
                    return self._json({"error": "bad request"}, 400)
                match = next((f for f in list_user_fonts() if f["name"] == target), None)
                if not match:
                    return self._json({"error": "not found"}, 404)
                (font_dir() / match["name"]).unlink(missing_ok=True)
                if app.cfg.get("font") == "upload:" + match["name"]:
                    app.cfg.update_ui({"font": "system"})
                app.push_if_changed()
                return self._json({"ok": True})
            if route == "/api/video/delete":
                try:
                    body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", "0")), 4096)).decode("utf-8"))
                    target = str(body.get("name", ""))
                except (ValueError, OSError, AttributeError):
                    return self._json({"error": "bad request"}, 400)
                match = next((v for v in list_videos() if v["name"] == target), None)
                if not match:
                    return self._json({"error": "not found"}, 404)
                (video_dir() / match["name"]).unlink(missing_ok=True)
                if app.cfg.get("boot_video") == match["name"]:
                    app.cfg.update_ui({"boot_video": ""})
                app.push_if_changed()
                return self._json({"ok": True})
            if route == "/api/restore":
                try:
                    body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", "0")), 16384)).decode("utf-8"))
                    settings = body.get("settings") if isinstance(body, dict) and body.get("app") == "pyrodisplay" else None
                    if not isinstance(settings, dict):
                        raise ValueError
                except (ValueError, OSError, AttributeError):
                    return self._json({"error": "this is not a PyroDisplay settings file"}, 400)
                wanted = {k: v for k, v in settings.items() if k in UI_KEYS}
                accepted = app.cfg.update_ui(wanted)
                app.push_if_changed()
                return self._json({"accepted": sorted(accepted), "skipped": sorted(set(wanted) - set(accepted))})
            if route != "/api/config":
                return self._send(404, b"not found", "text/plain")
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 8192)
                changes = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(changes, dict):
                    raise ValueError
            except (ValueError, OSError):
                return self._json({"error": "bad request"}, 400)
            accepted = app.cfg.update_ui(changes)
            app.push_if_changed()
            self._json({"accepted": accepted})

        def _status(self):
            key = bool(app._key())
            return {
                "steam_found": bool(app.steam.root()),
                "steam_id": app.steam.steam_id() or None,
                "api_key_set": key,
                "steamgriddb_key_set": bool((app.cfg.get("steamgriddb_key") or "").strip()),
                "game": app.game["name"] if app.game else None,
                "api_error": app.status.get("api_error"),
                "ach_note": app.status.get("ach_note"),
                "icon_error": app.status.get("icon_error"),
                "profile_bg": app.status.get("profile_bg"),
                "version": app.version,
                "update": app.status.get("update"),
                "update_available": (app.update_found or {}).get("version"),
                "update_can_apply": app.can_apply_update(),
                "update_checked": app.status.get("update_checked"),
                "addr": app.address(),
                "steam_name": app.profile.get("name") or None,
                "avatar": bool(app.demo or app.avatar_path()),
                "friends": app.status.get("friends"),
                "weather": app.status.get("weather"),
                "demo": app.demo,
            }

        def _art(self, kind, gid, variant):
            if app.demo:
                title = "Cyber Wanderer" if gid == "999999" else "Hollow Garden"
                return self._send(200, demo_svg("art", title, variant), "image/svg+xml", "max-age=60")
            path = app.art_file(kind, gid, variant)
            if not path:
                return self._send(404, b"no art", "text/plain", "max-age=60")
            self._file(path, "max-age=3600")

        def _ach(self, appid, api):
            if app.demo:
                return self._send(200, demo_svg("ach", api, "icon"), "image/svg+xml", "max-age=60")
            path = app.ach_icon(appid, api)
            if not path:
                return self._send(404, b"no icon", "text/plain", "max-age=60")
            self._file(path, "max-age=86400")

        def _events(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.connection.settimeout(30)          # a display that vanished without saying goodbye is dropped, not waited on forever
            q = app.hub.subscribe()
            who = self.client_address[0]
            agent = (self.headers.get("User-Agent") or "")[:60]
            began = time.time()
            reason = "closed"
            log.info("display connected: %s (%s), %d connected", who, agent, len(app.hub.clients))
            try:
                snap = json.dumps(app.with_clock(app.snapshot()), separators=(",", ":"))
                self.wfile.write(("retry: 3000\nevent: state\ndata: %s\n\n" % snap).encode())
                while True:
                    try:
                        event, data = q.get(timeout=10)
                    except queue.Empty:
                        event, data = "ping", json.dumps({"now": int(time.time() * 1000)})
                    self.wfile.write(("event: %s\ndata: %s\n\n" % (event, data)).encode())
            except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                reason = type(exc).__name__
            finally:
                app.hub.unsubscribe(q)
                log.info("display disconnected: %s after %d s (%s), %d connected", who, time.time() - began, reason, len(app.hub.clients))

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        # A client that hangs up mid-reply (a health probe, a closed tab) is normal, not an error to print.
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def main(argv=None):
    parser = argparse.ArgumentParser(description="PyroDisplay server")
    parser.add_argument("--demo", action="store_true", help="simulate a game session (no Steam needed)")
    parser.add_argument("--port", type=int, help="override the configured port")
    parser.add_argument("--config", default=str(CONFIG_PATH))
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--check", action="store_true", help="self-test and exit (used by the updater)")
    args = parser.parse_args(argv)
    if args.check:
        ok = (WEB_DIR / "index.html").is_file() and (WEB_DIR / "settings.html").is_file()
        Config(args.config)
        print("check ok" if ok else "check failed: web files missing")
        return 0 if ok else 1
    setup_logging(args.verbose)
    install_crash_hooks()
    log.info("starting PyroDisplay %s, Python %s, %s, pid %d", updater.read_version(APP_DIR), sys.version.split()[0], sys.platform, os.getpid())
    cfg = Config(args.config)
    app = PyroDisplay(cfg, demo=args.demo)
    port = args.port or int(cfg.get("port"))
    app.port = port
    server = Server(("0.0.0.0", port), make_handler(app))
    app.run_loops()
    try:
        app.responder = discovery.Responder(lambda: {"name": app.cfg.get("boot_title") or "PyroDisplay", "port": app.port,
                                                     "version": app.version}).start()
    except OSError as exc:
        log.info("discovery off (%s)", exc)
    log.info("PyroDisplay listening on port %d%s", port, " (demo mode)" if args.demo else "")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main() or 0)
