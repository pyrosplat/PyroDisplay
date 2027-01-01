import http.client
import io
import json
import socket
import os
import shutil
import struct
import sys
import tarfile
import tempfile
import threading
import time
import unittest

POSIX = os.name == "posix"
LINUX = sys.platform.startswith("linux")
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "server"
_TMP = tempfile.mkdtemp(prefix="pyrodisplay-test-")
os.environ["PYRODISPLAY_CONFIG_DIR"] = os.path.join(_TMP, "cfg")
os.environ["PYRODISPLAY_DATA_DIR"] = os.path.join(_TMP, "data")
sys.path.insert(0, str(SERVER))

import pyrodisplay as pd   # noqa: E402
import updater             # noqa: E402


def bstr(key, val):
    return b"\x01" + key.encode() + b"\x00" + val.encode() + b"\x00"


def bint(key, val):
    return b"\x02" + key.encode() + b"\x00" + struct.pack("<I", val)


class VdfTests(unittest.TestCase):
    def test_text_vdf(self):
        text = '"AppState"\n{\n\t"appid"\t"1245620"\n\t"name"\t"ELDEN RING"\n\t"UserConfig" { "language" "english" }\n}'
        data = pd.parse_vdf(text)
        self.assertEqual(data["AppState"]["name"], "ELDEN RING")
        self.assertEqual(data["AppState"]["UserConfig"]["language"], "english")

    def test_library_folders(self):
        text = '"libraryfolders" { "0" { "path" "/home/u/.local/share/Steam" } "1" { "path" "/mnt/games" } }'
        folders = pd.parse_vdf(text)["libraryfolders"]
        self.assertEqual(folders["1"]["path"], "/mnt/games")

    def test_shortcuts_binary(self):
        entry = bint("appid", 3290538267) + bstr("AppName", "Mario Kart 8") + b"\x08"
        blob = b"\x00shortcuts\x00" + b"\x000\x00" + entry + b"\x08" + b"\x08"
        parsed = pd.parse_binary_vdf(blob)
        sc = parsed["shortcuts"]["0"]
        self.assertEqual(sc["appid"], 3290538267)
        self.assertEqual(sc["appname"], "Mario Kart 8")

    def test_bad_binary_raises(self):
        with self.assertRaises(ValueError):
            pd.parse_binary_vdf(b"\x7fkey\x00")


@unittest.skipUnless(LINUX, "reads a Linux /proc tree")
class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.proc = Path(tempfile.mkdtemp(dir=_TMP))
        (self.proc / "stat").write_text("cpu 1 2 3\nbtime 1700000000\n")
        (self.proc / "uptime").write_text("245.50 100.0\n")

    def _proc(self, pid, cmd, start_ticks=500):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"\x00".join(cmd) + b"\x00")
        fields = ["S"] + ["0"] * 18 + [str(start_ticks)] + ["0"] * 5
        (d / "stat").write_text("%d (reaper) %s\n" % (pid, " ".join(fields)))

    def test_finds_game_and_start_time(self):
        self._proc(100, [b"bash"])
        self._proc(200, [b"reaper", b"SteamLaunch", b"AppId=1245620", b"--", b"/game"], 500)
        found = pd.detect_game(str(self.proc))
        self.assertEqual(found[0], 1245620)
        expected = 1700000000 + 500 / os.sysconf("SC_CLK_TCK")
        self.assertAlmostEqual(found[1], expected, places=2)

    def test_no_game(self):
        self._proc(100, [b"bash"])
        self.assertIsNone(pd.detect_game(str(self.proc)))

    def test_ignores_app_zero_and_picks_newest(self):
        self._proc(1, [b"reaper", b"SteamLaunch", b"AppId=0"], 100)
        self._proc(2, [b"reaper", b"SteamLaunch", b"AppId=10"], 200)
        self._proc(3, [b"reaper", b"SteamLaunch", b"AppId=20"], 900)
        self.assertEqual(pd.detect_game(str(self.proc))[0], 20)

    def test_64bit_game_id_is_normalised(self):
        gid = (3290538267 << 32) | 0x02000000
        self._proc(5, [b"reaper", b"SteamLaunch", ("AppId=%d" % gid).encode()])
        self.assertEqual(pd.detect_game(str(self.proc))[0], 3290538267)

    def test_uptime(self):
        self.assertEqual(pd.uptime_seconds(str(self.proc)), 245)


class TempTests(unittest.TestCase):
    def test_amd_cpu_and_gpu(self):
        root = Path(tempfile.mkdtemp(dir=_TMP))
        for name, files in {"hwmon0": {"name": "k10temp", "temp1_input": "51250", "temp1_label": "Tctl"},
                            "hwmon1": {"name": "amdgpu", "temp1_input": "47000", "temp1_label": "edge"},
                            "hwmon2": {"name": "nvme", "temp1_input": "30000"}}.items():
            d = root / name
            d.mkdir()
            for fname, content in files.items():
                (d / fname).write_text(content + "\n")
        self.assertEqual(pd.read_temps(str(root)), {"cpu": 51, "gpu": 47})

    def test_missing_root(self):
        self.assertEqual(pd.read_temps("/nonexistent"), {"cpu": None, "gpu": None})


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp(dir=_TMP)) / "config.json"
        self.path.write_text(json.dumps({"steam_api_key": "SECRET", "orientation": "portrait"}))
        self.cfg = pd.Config(self.path)

    def test_defaults_and_values(self):
        self.assertEqual(self.cfg.get("steam_api_key"), "SECRET")
        self.assertEqual(self.cfg.get("standby"), "dim_clock")

    def test_ui_update_validates_and_keeps_secrets(self):
        accepted = self.cfg.update_ui({"orientation": "landscape", "steam_api_key": "HACK",
                                       "landscape_rotation": 45, "clock_24h": True, "show_temps": "yes"})
        self.assertEqual(accepted, {"orientation": "landscape", "clock_24h": True})
        raw = json.loads(self.path.read_text())
        self.assertEqual(raw["steam_api_key"], "SECRET")
        self.assertEqual(raw["orientation"], "landscape")
        if POSIX:
            self.assertEqual(oct(self.path.stat().st_mode & 0o777), "0o600")

    def test_bool_is_not_accepted_for_int_setting(self):
        self.assertEqual(self.cfg.update_ui({"landscape_rotation": True}), {})


class UpdaterTests(unittest.TestCase):
    def test_versions(self):
        self.assertTrue(updater.is_newer("1.0.1", "1.0.0"))
        self.assertTrue(updater.is_newer("1.10.0", "1.9.9"))
        self.assertFalse(updater.is_newer("1.0.0", "1.0.0"))
        self.assertFalse(updater.is_newer("0.9", "1.0.0"))

    def test_rejects_bad_repo(self):
        with self.assertRaises(ValueError):
            updater.check_for_update("not a repo; rm -rf", "release", "1.0.0")

    def test_safe_extract_blocks_traversal(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            info = tarfile.TarInfo("../evil.txt")
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
        buf.seek(0)
        dest = Path(tempfile.mkdtemp(dir=_TMP))
        with tarfile.open(fileobj=buf, mode="r:gz") as tar, self.assertRaises(ValueError):
            updater.safe_extract(tar, dest)

    def test_safe_extract_blocks_symlinks(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            info = tarfile.TarInfo("link")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tar.addfile(info)
        buf.seek(0)
        with tarfile.open(fileobj=buf, mode="r:gz") as tar, self.assertRaises(ValueError):
            updater.safe_extract(tar, Path(tempfile.mkdtemp(dir=_TMP)))

    def _tarball(self, version_dir_name="pyrosplat-PyroDisplay-abc123", broken=False):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for path in SERVER.rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts:
                    arc = "%s/server/%s" % (version_dir_name, path.relative_to(SERVER))
                    data = path.read_bytes()
                    if broken and path.name == "pyrodisplay.py":
                        data = b"def broken(:\n"
                    info = tarfile.TarInfo(arc)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def test_full_update_and_health_cycle(self):
        base = Path(tempfile.mkdtemp(dir=_TMP))
        app = base / "app"
        shutil.copytree(SERVER, app, ignore=shutil.ignore_patterns("__pycache__"))
        (app / "VERSION").write_text("1.0.0\n")
        original = updater._get
        updater._get = lambda url, timeout=15: self._tarball()
        try:
            updater.apply_update(app, "https://example.invalid/t.tgz", "1.0.1")
        finally:
            updater._get = original
        self.assertEqual(updater.read_version(app), "1.0.1")
        self.assertTrue((base / "app.prev" / "VERSION").is_file())
        self.assertEqual((base / "app.pending").read_text(), "0")
        updater.mark_healthy(app)
        self.assertFalse((base / "app.pending").exists())
        self.assertFalse((base / "app.prev").exists())

    def test_broken_update_is_rejected_and_old_build_untouched(self):
        base = Path(tempfile.mkdtemp(dir=_TMP))
        app = base / "app"
        shutil.copytree(SERVER, app, ignore=shutil.ignore_patterns("__pycache__"))
        (app / "VERSION").write_text("1.0.0\n")
        original = updater._get
        updater._get = lambda url, timeout=15: self._tarball(broken=True)
        try:
            with self.assertRaises(SyntaxError):
                updater.apply_update(app, "https://example.invalid/t.tgz", "9.9.9")
        finally:
            updater._get = original
        self.assertEqual(updater.read_version(app), "1.0.0")
        self.assertFalse((base / "app.pending").exists())
        self.assertEqual([p.name for p in base.iterdir() if p.name.startswith("update-")], [])

    def test_update_that_compiles_but_fails_selftest_is_rejected(self):
        base = Path(tempfile.mkdtemp(dir=_TMP))
        app = base / "app"
        shutil.copytree(SERVER, app, ignore=shutil.ignore_patterns("__pycache__"))
        (app / "VERSION").write_text("1.0.0\n")
        tarball = io.BytesIO()
        with tarfile.open(fileobj=tarball, mode="w:gz") as tar:
            for path in SERVER.rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts:
                    data = path.read_bytes()
                    if path.suffix == ".html":
                        continue                      # missing web files -> self-test must fail
                    info = tarfile.TarInfo("repo-x/server/%s" % path.relative_to(SERVER))
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
        original = updater._get
        updater._get = lambda url, timeout=15: tarball.getvalue()
        try:
            with self.assertRaises(ValueError):
                updater.apply_update(app, "https://example.invalid/t.tgz", "2.0.0")
        finally:
            updater._get = original
        self.assertEqual(updater.read_version(app), "1.0.0")

    @unittest.skipUnless(POSIX, "needs bash")
    def test_launcher_rolls_back_after_three_failed_starts(self):
        base = Path(tempfile.mkdtemp(dir=_TMP))
        app, prev = base / "app", base / "app.prev"
        app.mkdir(); prev.mkdir()
        (app / "pyrodisplay.py").write_text("import sys; sys.exit(1)\n")
        (prev / "pyrodisplay.py").write_text("print('old build running')\n")
        (base / "app.pending").write_text("3")
        import subprocess
        out = subprocess.run(["bash", str(ROOT / "steamos" / "pyrodisplay-run.sh")], capture_output=True, text=True,
                             env={**os.environ, "PYRODISPLAY_DATA_DIR": str(base)}, timeout=20)
        self.assertIn("old build running", out.stdout)
        self.assertIn("rolling back", out.stdout)
        self.assertFalse((base / "app.pending").exists())
        self.assertTrue((base / "app.bad").is_dir())


class FakeSteam:
    """A throwaway Steam install + /proc tree."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp(dir=_TMP))
        self.steam = self.root / "Steam"
        (self.steam / "steamapps").mkdir(parents=True)
        (self.steam / "config").mkdir()
        self.proc = self.root / "proc"
        self.proc.mkdir()
        (self.proc / "stat").write_text("btime 1700000000\n")
        (self.proc / "uptime").write_text("100.0 0\n")
        (self.steam / "config" / "loginusers.vdf").write_text(
            '"users" { "76561198000000001" { "AccountName" "a" "MostRecent" "0" } '
            '"76561198000000002" { "AccountName" "b" "MostRecent" "1" } }')
        (self.steam / "steamapps" / "appmanifest_1245620.acf").write_text(
            '"AppState" { "appid" "1245620" "name" "ELDEN RING" }')
        cache = self.steam / "appcache" / "librarycache" / "1245620" / "abc123"
        cache.mkdir(parents=True)
        (cache / "library_600x900.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 50)
        account = 76561198000000002 - pd.STEAMID_BASE
        self.grid = self.steam / "userdata" / str(account) / "config" / "grid"
        self.grid.mkdir(parents=True)
        entry = bint("appid", 3290538267) + bstr("AppName", "Mario Kart 8") + b"\x08"
        (self.grid.parent / "shortcuts.vdf").write_bytes(
            b"\x00shortcuts\x00\x000\x00" + entry + b"\x08\x08")
        (self.grid / "3290538267p.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 20)

    def start(self, pid, appid, ticks=300):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"reaper\x00SteamLaunch\x00AppId=%d\x00--\x00/g\x00" % appid)
        (d / "stat").write_text("%d (reaper) S %s\n" % (pid, " ".join(["0"] * 18 + [str(ticks)] + ["0"] * 5)))

    def stop(self, pid):
        shutil.rmtree(self.proc / str(pid))

    def config(self):
        path = self.root / "config.json"
        path.write_text(json.dumps({"steam_root": str(self.steam), "proc_root": str(self.proc)}))
        return pd.Config(path)


class SteamLocalTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeSteam()
        self.steam = pd.SteamLocal(self.fake.config())

    def test_root_steam_id_and_names(self):
        self.assertEqual(self.steam.root(), self.fake.steam)
        self.assertEqual(self.steam.steam_id(), "76561198000000002")      # MostRecent user
        self.assertEqual(self.steam.manifest_name(1245620), "ELDEN RING")
        self.assertIsNone(self.steam.manifest_name(999))

    def test_shortcut_and_grid_art(self):
        sc = self.steam.shortcuts()[3290538267]
        self.assertEqual(sc["name"], "Mario Kart 8")
        self.assertEqual(self.steam.grid_file(3290538267, "portrait", sc).name, "3290538267p.png")
        self.assertIsNone(self.steam.grid_file(3290538267, "hero", sc))

    def test_librarycache_lookup(self):
        found = self.steam.librarycache_file(1245620, ("library_600x900.jpg",))
        self.assertEqual(found.name, "library_600x900.jpg")


@unittest.skipUnless(LINUX, "reads a Linux /proc tree")
class RealPathIntegrationTests(unittest.TestCase):
    """Non-demo mode: detection -> state, using local files only."""

    def test_game_lifecycle_and_art(self):
        fake = FakeSteam()
        cfg = fake.config()
        app = pd.PyroDisplay(cfg, demo=False)
        events = app.hub.subscribe()
        app.fetch_players = lambda appid: 321           # keep the test offline
        app.fetch_total_minutes = lambda appid: 6000
        app.fetch_achievements = lambda appid: None

        app.fast_tick()
        self.assertIsNone(app.snapshot()["game"])

        fake.start(900, 1245620)
        app.fast_tick()
        time.sleep(0.3)                                   # enrichment thread
        game = app.snapshot()["game"]
        self.assertEqual(game["name"], "ELDEN RING")
        self.assertEqual(game["kind"], "steam")
        self.assertEqual(game["art"]["portrait"], "/art/steam/1245620/portrait")
        self.assertAlmostEqual(game["session_start"] / 1000, 1700000000 + 300 / os.sysconf("SC_CLK_TCK"), places=1)
        self.assertEqual(game["total_minutes"], 6000)
        self.assertTrue(app.art_file("steam", "1245620", "portrait").is_file())

        fake.stop(900)
        fake.start(901, 3290538267)
        app.fast_tick()
        game = app.snapshot()["game"]
        self.assertEqual((game["kind"], game["name"]), ("shortcut", "Mario Kart 8"))
        self.assertEqual(app.art_file("shortcut", "3290538267", "portrait").name, "3290538267p.png")
        self.assertEqual(app.snapshot()["last"]["name"], "ELDEN RING")

        fake.stop(901)
        app.fast_tick()
        snap = app.snapshot()
        self.assertIsNone(snap["game"])
        self.assertEqual(snap["last"]["name"], "Mario Kart 8")
        names = []
        while not events.empty():
            names.append(events.get_nowait()[0])
        self.assertIn("state", names)

    def test_new_achievement_triggers_event_only_after_baseline(self):
        fake = FakeSteam()
        app = pd.PyroDisplay(fake.config(), demo=False)
        app.fetch_players = lambda appid: 1
        app.fetch_total_minutes = lambda appid: None
        results = iter([
            {"unlocked": 1, "total": 3, "recent": [], "ids": {"A": {"id": "A", "name": "A", "time": 1}}, "all_ids": {"A"}},
            {"unlocked": 2, "total": 3, "recent": [], "ids": {"A": {"id": "A", "name": "A", "time": 1},
                                                              "B": {"id": "B", "name": "Fresh", "time": 2}}, "all_ids": {"A", "B"}},
        ])
        app.fetch_achievements = lambda appid: next(results)
        fake.start(800, 1245620)
        app.fast_tick()
        time.sleep(0.3)
        q = app.hub.subscribe()                           # subscribe after baseline was taken
        app.refresh_slow(force=True)
        got = []
        while not q.empty():
            got.append(q.get_nowait())
        self.assertEqual([e for e, _ in got if e == "achievement"], ["achievement"])
        payload = json.loads([d for e, d in got if e == "achievement"][0])
        self.assertEqual(payload["name"], "Fresh")


class VideoAndTextTests(unittest.TestCase):
    MP4 = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 8

    @classmethod
    def setUpClass(cls):
        cls.cfg = pd.Config(Path(tempfile.mkdtemp(dir=_TMP)) / "config.json")
        cls.app = pd.PyroDisplay(cls.cfg, demo=True)
        cls.server = pd.Server(("127.0.0.1", 0), pd.make_handler(cls.app))
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data, resp

    def test_text_settings_are_cleaned_and_limited(self):
        self.assertEqual(self.cfg.update_ui({"boot_title": "  Gaming   Center \x07"}), {"boot_title": "Gaming Center"})
        self.assertEqual(self.cfg.update_ui({"boot_title": ""}), {})
        self.assertEqual(self.cfg.update_ui({"boot_title": "x" * 25}), {})
        self.assertEqual(self.cfg.update_ui({"boot_title": 5}), {})
        self.assertEqual(self.cfg.update_ui({"boot_subtitle": ""}), {"boot_subtitle": ""})
        self.assertEqual(self.cfg.get("boot_title"), "Gaming Center")

    def test_style_and_choice_validation(self):
        self.assertEqual(self.cfg.update_ui({"boot_style": "warp"}), {"boot_style": "warp"})
        self.assertEqual(self.cfg.update_ui({"boot_style": "<script>"}), {})
        self.assertEqual(self.cfg.update_ui({"intro_mark": "avatar", "boot_video_fit": "contain"}),
                         {"intro_mark": "avatar", "boot_video_fit": "contain"})
        self.assertEqual(self.cfg.update_ui({"boot_video": "missing.mp4"}), {})

    def test_video_name_cleaning(self):
        self.assertEqual(pd.clean_video_name("../../etc/passwd.mp4"), "passwd.mp4")
        self.assertEqual(pd.clean_video_name("C:\\clips\\Intro One.WEBM"), "Intro One.WEBM")
        self.assertEqual(pd.clean_video_name("cool&clip!.mp4"), "cool_clip_.mp4")
        for bad in ("", "clip.exe", ".mp4", "noext", "a" * 90 + ".mp4", None):
            self.assertIsNone(pd.clean_video_name(bad))

    def test_upload_serve_range_select_delete(self):
        status, body, _ = self.req("POST", "/api/video?name=test%20clip.mp4", self.MP4)
        self.assertEqual(status, 200, body)
        listed = json.loads(self.req("GET", "/api/videos")[1])["videos"]
        self.assertIn({"name": "test clip.mp4", "size": len(self.MP4)}, listed)
        status, data, resp = self.req("GET", "/video/test%20clip.mp4")
        self.assertEqual((status, data, resp.getheader("Content-Type")), (200, self.MP4, "video/mp4"))
        self.assertEqual(resp.getheader("Accept-Ranges"), "bytes")
        status, data, resp = self.req("GET", "/video/test%20clip.mp4", headers={"Range": "bytes=2-9"})
        self.assertEqual((status, data), (206, self.MP4[2:10]))
        self.assertEqual(resp.getheader("Content-Range"), "bytes 2-9/%d" % len(self.MP4))
        status, data, _ = self.req("GET", "/video/test%20clip.mp4", headers={"Range": "bytes=-5"})
        self.assertEqual((status, data), (206, self.MP4[-5:]))
        self.assertEqual(self.req("GET", "/video/test%20clip.mp4", headers={"Range": "bytes=99999-"})[0], 416)
        self.assertEqual(self.req("GET", "/video/..%2f..%2fconfig.json")[0], 404)
        self.assertEqual(self.req("GET", "/video/nothere.mp4")[0], 404)
        # select it, then delete it: the selection is cleared
        self.assertEqual(self.cfg.update_ui({"boot_video": "test clip.mp4"}), {"boot_video": "test clip.mp4"})
        status, _, _ = self.req("POST", "/api/video/delete", json.dumps({"name": "test clip.mp4"}).encode(),
                                {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertEqual(self.cfg.get("boot_video"), "")
        self.assertEqual(self.req("GET", "/video/test%20clip.mp4")[0], 404)

    def test_upload_rejections(self):
        self.assertEqual(self.req("POST", "/api/video?name=notes.txt", self.MP4)[0], 400)
        status, body, _ = self.req("POST", "/api/video?name=fake.mp4", b"this is not a video at all")
        self.assertEqual(status, 400)
        status, _, _ = self.req("POST", "/api/video?name=huge.mp4", b"\x00\x00\x00\x18ftyp",
                                {"Content-Length": str(pd.VIDEO_MAX_BYTES + 1)})
        self.assertEqual(status, 413)
        self.assertEqual([v for v in pd.list_videos() if v["name"] in ("fake.mp4", "huge.mp4", "notes.txt")], [])
        self.assertFalse(any(p.name.startswith(".upload-") for p in pd.video_dir().glob("*")))

    def test_webm_header_accepted(self):
        webm = b"\x1a\x45\xdf\xa3" + b"\x00" * 64
        self.assertEqual(self.req("POST", "/api/video?name=w.webm", webm)[0], 200)
        self.req("POST", "/api/video/delete", json.dumps({"name": "w.webm"}).encode())

    def test_profile_from_api_with_host_check(self):
        png = b"\x89PNG\r\n\x1a\n" + b"x" * 40
        cfg = pd.Config(Path(tempfile.mkdtemp(dir=_TMP)) / "config.json")
        cfg.data.update({"steam_api_key": "K", "steam_id": "7656119"})
        app = pd.PyroDisplay(cfg)
        calls = {"get": 0}
        real_get = pd.http_get

        def fake_get(url, *a, **k):
            calls["get"] += 1
            return png
        try:
            pd.http_get = fake_get
            app._api = lambda path, **kw: {"response": {"players": [{
                "personaname": "PyroSplat", "avatarfull": "https://avatars.steamstatic.com/abc_full.jpg"}]}}
            app.refresh_profile()
            self.assertEqual(app.profile["name"], "PyroSplat")
            self.assertTrue(app.avatar_path() and app.avatar_path().is_file())
            self.assertEqual(calls["get"], 1)
            app.refresh_profile()                     # unchanged url and file present: no re-download
            self.assertEqual(calls["get"], 1)
            app2 = pd.PyroDisplay(cfg)
            app2._api = lambda path, **kw: {"response": {"players": [{
                "personaname": "Eve", "avatarfull": "https://evil.example.com/a.png"}]}}
            app2.refresh_profile()
            self.assertEqual(app2.profile["name"], "Eve")
            self.assertIsNone(app2.profile.get("file"))
            self.assertEqual(calls["get"], 1)         # never fetched from a non-Steam host
        finally:
            pd.http_get = real_get


class FontTests(unittest.TestCase):
    TTF = b"\x00\x01\x00\x00" + bytes(range(256)) * 4

    @classmethod
    def setUpClass(cls):
        cls.cfg = pd.Config(Path(tempfile.mkdtemp(dir=_TMP)) / "config.json")
        cls.app = pd.PyroDisplay(cls.cfg, demo=True)
        cls.server = pd.Server(("127.0.0.1", 0), pd.make_handler(cls.app))
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data, resp

    def test_bundled_fonts_listed_and_served(self):
        listing = json.loads(self.req("GET", "/api/fonts")[1])
        ids = {f["id"]: f for f in listing["bundled"]}
        self.assertGreaterEqual(len(ids), 10)
        self.assertEqual(ids["orbitron"]["weights"], [400, 700])
        self.assertEqual(ids["bebas-neue"]["weights"], [400])
        status, data, resp = self.req("GET", "/font/b/orbitron-400.woff2")
        self.assertEqual((status, data[:4], resp.getheader("Content-Type")), (200, b"wOF2", "font/woff2"))
        self.assertEqual(self.req("GET", "/font/b/orbitron-900.woff2")[0], 404)
        self.assertEqual(self.req("GET", "/font/b/..%2fpyrodisplay.py")[0], 404)
        self.assertEqual(self.req("GET", "/font/b/LICENSES.txt")[0], 200)

    def test_font_and_colour_validation(self):
        self.assertEqual(self.cfg.update_ui({"font": "orbitron"}), {"font": "orbitron"})
        self.assertEqual(self.cfg.update_ui({"font": "comic-sans"}), {})
        self.assertEqual(self.cfg.update_ui({"font": "upload:missing.ttf"}), {})
        self.assertEqual(self.cfg.update_ui({"font": "system"}), {"font": "system"})
        self.assertEqual(self.cfg.update_ui({"font_color": "#FFAA00"}), {"font_color": "#ffaa00"})
        self.assertEqual(self.cfg.update_ui({"font_color": "accent"}), {"font_color": "accent"})
        for bad in ("red", "#fff", "#12345g", "url(x)", "#ffaa0099", 5, None):
            self.assertEqual(self.cfg.update_ui({"font_color": bad}), {}, bad)

    def test_name_and_magic_checks(self):
        self.assertEqual(pd.clean_font_name("../../x/My Font.TTF"), "My Font.TTF")
        for bad in ("a.exe", "a", ".ttf", "x" * 90 + ".ttf", None):
            self.assertIsNone(pd.clean_font_name(bad))
        for good in (b"wOF2....", b"wOFF....", b"OTTO....", b"true....", b"\x00\x01\x00\x00..."):
            self.assertTrue(pd.looks_like_font(good))
        self.assertFalse(pd.looks_like_font(b"MZ\x90\x00"))

    def test_upload_select_snapshot_delete(self):
        status, body, _ = self.req("POST", "/api/font?name=My%20Font.ttf", self.TTF)
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["value"], "upload:My Font.ttf")
        status, data, resp = self.req("GET", "/font/u/My%20Font.ttf")
        self.assertEqual((status, data, resp.getheader("Content-Type")), (200, self.TTF, "font/ttf"))
        self.assertEqual(self.cfg.update_ui({"font": "upload:My Font.ttf"}), {"font": "upload:My Font.ttf"})
        snap = self.app.snapshot()
        self.assertEqual(snap["cfg"]["font"], "upload:My Font.ttf")
        self.assertEqual(snap["font_faces"], [{"weight": "100 900", "url": "/font/u/My%20Font.ttf"}])
        self.cfg.update_ui({"font": "orbitron"})
        self.assertEqual([f["weight"] for f in self.app.snapshot()["font_faces"]], ["400", "700"])
        self.cfg.update_ui({"font": "upload:My Font.ttf"})
        status, _, _ = self.req("POST", "/api/font/delete", json.dumps({"name": "My Font.ttf"}).encode())
        self.assertEqual(status, 200)
        self.assertEqual(self.cfg.get("font"), "system")
        self.assertEqual(self.app.snapshot()["font_faces"], [])
        self.assertEqual(self.req("GET", "/font/u/My%20Font.ttf")[0], 404)
        self.assertEqual(self.req("GET", "/font/u/..%2fconfig.json")[0], 404)

    def test_upload_rejections(self):
        self.assertEqual(self.req("POST", "/api/font?name=notes.txt", self.TTF)[0], 400)
        self.assertEqual(self.req("POST", "/api/font?name=fake.ttf", b"MZ not a font")[0], 400)
        status, _, _ = self.req("POST", "/api/font?name=big.ttf", b"\x00\x01\x00\x00",
                                {"Content-Length": str(pd.FONT_MAX_BYTES + 1)})
        self.assertEqual(status, 413)
        self.assertEqual([f for f in pd.list_user_fonts() if f["name"] in ("notes.txt", "fake.ttf", "big.ttf")], [])
        self.assertFalse(any(p.name.startswith(".upload-") for p in pd.font_dir().glob("*")))


class FriendsTests(unittest.TestCase):
    def make_app(self, **cfg_extra):
        base = Path(tempfile.mkdtemp(dir=_TMP))
        steam = base / "Steam"
        (steam / "steamapps").mkdir(parents=True)
        path = base / "config.json"
        path.write_text(json.dumps({"steam_root": str(steam), "steam_api_key": "K", "steam_id": "7656119",
                                    "proc_root": str(base / "proc"), **cfg_extra}))
        cfg = pd.Config(path)
        return pd.PyroDisplay(cfg), steam

    @staticmethod
    def p(fid, name="Alex", state=1, gid="", game=""):
        d = {"steamid": fid, "personaname": name, "personastate": state,
             "avatarmedium": "https://avatars.steamstatic.com/%s_medium.jpg" % fid}
        if gid:
            d.update(gameid=gid, gameextrainfo=game)
        return d

    def test_update_check_interval(self):
        self.assertEqual(self.make_app()[0].update_interval(), 300)
        self.assertEqual(self.make_app(update_check_minutes=1)[0].update_interval(), 300)   # never faster than 5 min
        self.assertEqual(self.make_app(update_check_minutes=60)[0].update_interval(), 3600)
        self.assertEqual(self.make_app(update_check_minutes="junk")[0].update_interval(), 300)

    def test_first_poll_is_silent_then_events_follow(self):
        app, _ = self.make_app()
        self.assertEqual(app.friends_update([self.p("1"), self.p("2", state=0)], baseline=True), [])
        ev = app.friends_update([self.p("1"), self.p("2", "Sam", state=1)])
        self.assertEqual([(e["kind"], e["name"]) for e in ev], [("online", "Sam")])
        ev = app.friends_update([self.p("1", gid="620", game="Portal 2"), self.p("2", "Sam")])
        self.assertEqual([(e["kind"], e["game"], e["gid"]) for e in ev], [("game_start", "Portal 2", "620")])
        ev = app.friends_update([self.p("1", gid="730", game="Counter-Strike 2"), self.p("2", "Sam")])
        self.assertEqual([(e["kind"], e["game"], e["from_game"]) for e in ev],
                         [("game_change", "Counter-Strike 2", "Portal 2")])
        self.assertIn("/favatar/1?h=", ev[0]["avatar"])

    def test_offline_and_stop_need_two_polls(self):
        app, _ = self.make_app()
        app.friends_update([self.p("1", gid="620", game="Portal 2")], baseline=True)
        # a one-poll blip (still online, no game) is ignored
        self.assertEqual(app.friends_update([self.p("1")]), [])
        self.assertEqual(app.friends_update([self.p("1", gid="620", game="Portal 2")]), [])
        # a real stop shows on the second poll
        app.friends_update([self.p("1")])
        ev = app.friends_update([self.p("1")])
        self.assertEqual([(e["kind"], e["game"]) for e in ev], [("game_stop", "Portal 2")])
        # offline blip then back, then really offline
        self.assertEqual(app.friends_update([self.p("1", state=0)]), [])
        self.assertEqual(app.friends_update([self.p("1")]), [])
        app.friends_update([self.p("1", state=0)])
        ev = app.friends_update([self.p("1", state=0)])
        self.assertEqual([e["kind"] for e in ev], ["offline"])

    def test_online_with_game_is_one_event_and_events_are_capped(self):
        app, _ = self.make_app()
        app.friends_update([self.p(str(i), state=0) for i in range(1, 9)], baseline=True)
        ev = app.friends_update([self.p(str(i), gid="10", game="X") for i in range(1, 9)])
        self.assertEqual(len(ev), 4)
        self.assertTrue(all(e["kind"] == "game_start" for e in ev))

    def test_view_order_and_removed_friends(self):
        app, _ = self.make_app()
        app.friends_update([self.p("1", "Zed"), self.p("2", "Amy", gid="1", game="Zork"),
                            self.p("3", "Bob", state=3), self.p("4", "Gone", state=0)], baseline=True)
        view = app.friends_view()
        self.assertEqual([(v["name"], v["state"]) for v in view],
                         [("Amy", "game"), ("Zed", "online"), ("Bob", "away")])
        app.friends_update([self.p("1", "Zed")], complete=True)
        self.assertEqual(sorted(app.friends), ["1"])
        app.friends_update([], complete=False)
        self.assertEqual(sorted(app.friends), ["1"])

    def test_alert_filter(self):
        app, _ = self.make_app()
        self.assertTrue(app.friend_alert_ok({"kind": "offline"}))
        app.cfg.update_ui({"friend_alerts": "games"})
        self.assertTrue(app.friend_alert_ok({"kind": "game_change"}))
        self.assertFalse(app.friend_alert_ok({"kind": "online"}))
        app.cfg.update_ui({"friend_alerts": "off"})
        self.assertFalse(app.friend_alert_ok({"kind": "game_start"}))
        self.assertEqual(app.cfg.update_ui({"friend_alerts": "loud"}), {})

    def test_tick_polls_api_and_publishes(self):
        app, _ = self.make_app()
        replies = []

        def fake_api(path, **kw):
            if "GetFriendList" in path:
                return {"friendslist": {"friends": [{"steamid": "1"}, {"steamid": "2"}]}}
            return {"response": {"players": replies.pop(0)}}
        app._api = fake_api
        q = app.hub.subscribe()
        replies.append([self.p("1"), self.p("2", state=0)])
        app.friends_tick()
        self.assertTrue(app.friends_ready)
        self.assertEqual(app.status["friends"], "2 friends, 1 online")
        app.timers["friends"] = 0
        replies.append([self.p("1", gid="620", game="Portal 2"), self.p("2", state=0)])
        app.friends_tick()
        event, data = q.get_nowait()
        self.assertEqual(event, "friend")
        self.assertEqual(json.loads(data)["kind"], "game_start")
        # not polled again inside the interval, and not at all when switched off
        app.friends_tick()
        self.assertEqual(len(replies), 0)
        app.cfg.update_ui({"friends": False})
        app.timers["friends"] = 0
        app.friends_tick()

    def test_friend_avatar_only_from_steam_hosts_and_cached(self):
        app, _ = self.make_app()
        png = b"\x89PNG\r\n\x1a\n" + b"x" * 30
        calls = []
        real = pd.http_get
        try:
            pd.http_get = lambda url, *a, **k: (calls.append(url) or png)
            app.friends_update([self.p("1")], baseline=True)
            path = app.friend_avatar("1")
            self.assertTrue(path and path.is_file())
            app.friend_avatar("1")
            self.assertEqual(len(calls), 1)
            app.friends["2"] = {"id": "2", "name": "E", "avatar": "https://evil.example.com/a.jpg",
                                "state": "online", "gid": "", "game": ""}
            self.assertIsNone(app.friend_avatar("2"))
            self.assertIsNone(app.friend_avatar("999"))
            self.assertEqual(len(calls), 1)
        finally:
            pd.http_get = real

    def test_snapshot_respects_switches(self):
        app, _ = self.make_app()
        app.friends_update([self.p("1")], baseline=True)
        self.assertEqual(len(app.snapshot()["friends"]), 1)
        app.cfg.update_ui({"friends": False})
        self.assertEqual(app.snapshot()["friends"], [])

    def test_download_scan_uses_recent_manifests_only(self):
        app, steam = self.make_app()
        lib = steam / "steamapps"
        (lib / "appmanifest_10.acf").write_text('"AppState"\n{\n"appid" "10"\n"name" "Big Game"\n'
                                                '"BytesToDownload" "1000"\n"BytesDownloaded" "250"\n'
                                                '"BytesToStage" "1000"\n"BytesStaged" "0"\n}')
        (lib / "appmanifest_11.acf").write_text('"AppState"\n{\n"appid" "11"\n"name" "Done"\n'
                                                '"BytesToDownload" "100"\n"BytesDownloaded" "100"\n'
                                                '"BytesToStage" "100"\n"BytesStaged" "100"\n}')
        (lib / "appmanifest_12.acf").write_text('"AppState"\n{\n"appid" "12"\n"name" "Installed"\n}')
        self.assertEqual(app.scan_downloads(), {"id": "10", "name": "Big Game", "pct": 25})
        self.assertIsNone(app.scan_downloads(now=time.time() + 3600))       # manifest has gone quiet
        app.cfg.update_ui({"show_downloads": False})
        app.download = {"id": "10", "name": "Big Game", "pct": 25}
        self.assertIsNone(app.snapshot()["download"])

    def test_news_prefers_english_announcements(self):
        app, _ = self.make_app()
        app.last_game = {"kind": "steam", "id": "620", "name": "Portal 2", "ended": 1}
        calls = []
        def fake(path, **kw):
            calls.append(kw.get("feeds"))
            return {"appnews": {"newsitems": [
                {"title": "\u041c\u043e\u0434\u0434\u0435\u0440 \u043f\u0435\u0440\u0435\u043d\u0451\u0441", "date": 1700000100, "feedlabel": "x"},
                {"title": "Season 3 is live", "date": 1700000000, "feedlabel": "Announcements"}]}}
        app._api = fake
        app.news_tick()
        self.assertEqual(calls[0], "steam_community_announcements")
        self.assertEqual(app.snapshot()["news"]["title"], "Season 3 is live")
        self.assertTrue(pd.is_latin_text("Caf\u00e9 update 1.2"))
        self.assertFalse(pd.is_latin_text("\u30a2\u30c3\u30d7\u30c7\u30fc\u30c8"))

    def test_cycle_random_and_hourly_settings(self):
        app, _ = self.make_app()
        acc = app.cfg.update_ui({"boot_style": "cycle", "hourly_intro": True})
        self.assertEqual(acc, {"boot_style": "cycle", "hourly_intro": True})
        self.assertEqual(app.cfg.update_ui({"boot_style": "random"}), {"boot_style": "random"})
        self.assertEqual(app.cfg.update_ui({"boot_style": "spin", "hourly_intro": "yes"}), {})
        cfg = app.snapshot()["cfg"]
        self.assertEqual((cfg["boot_style"], cfg["hourly_intro"]), ("random", True))

    WEATHER_JSON = {"current": {"temperature_2m": 3.4, "apparent_temperature": -1.2, "weather_code": 2, "is_day": 1,
                                "wind_speed_10m": 14.6},
                    "daily": {"time": ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"],
                              "weather_code": [2, 71, 3, 0], "temperature_2m_max": [5.1, 0.2, 3, 8],
                              "temperature_2m_min": [-4.6, -8, -6, -3], "precipitation_probability_max": [10, 80, 20, 0]}}

    def _weather_app(self, http):
        app, _ = self.make_app()
        app.cfg.update_ui({"weather": True, "weather_place": "Austin, TX"})
        old = pd.http_json
        pd.http_json = http
        self.addCleanup(setattr, pd, "http_json", old)
        return app

    def test_weather_fetch_parse_and_snapshot(self):
        urls = []

        def http(url, *a, **k):
            urls.append(url)
            if "geocoding" in url:
                return {"results": [{"name": "Austin", "admin1": "Texas", "latitude": 30.27, "longitude": -97.74}]}
            return self.WEATHER_JSON
        app = self._weather_app(http)
        app.weather_tick()
        w = app.snapshot()["weather"]
        self.assertEqual((w["place"], w["temp"], w["feels"], w["code"], w["wind"]), ("Austin, Texas", 3, -1, 2, 15))
        self.assertEqual(len(w["days"]), 4)
        self.assertEqual((w["days"][1]["code"], w["days"][1]["hi"], w["days"][1]["lo"], w["days"][1]["rain"]), (71, 0, -8, 80))
        self.assertEqual(app.status["weather"], "Austin, Texas")
        self.assertIn("latitude=30.27", urls[1])
        app.weather_tick()                      # cached: no new requests
        self.assertEqual(len(urls), 2)
        app.cfg.update_ui({"weather": False})
        self.assertIsNone(app.snapshot()["weather"])

    def test_weather_unknown_place_and_network_failure(self):
        app = self._weather_app(lambda url, *a, **k: {})
        app.weather_tick()
        self.assertIsNone(app.snapshot()["weather"])
        self.assertIn("not found", app.status["weather"])
        calls = []
        app2 = self._weather_app(lambda url, *a, **k: calls.append(url))     # returns None = unreachable
        app2.weather_tick()
        app2.weather_tick()                     # inside the 60 s wait: no hammering
        self.assertEqual(len(calls), 1)
        self.assertIn("could not reach", app2.status["weather"])
        app2.weather_next = 0.0
        app2.weather_tick()
        app2.weather_tick()
        self.assertEqual(len(calls), 2)

    def test_weather_bad_forecast_and_settings(self):
        self.assertIsNone(pd.parse_weather({"current": {}, "daily": {}}, "x"))
        self.assertIsNone(pd.parse_weather(None, "x"))
        app, _ = self.make_app()
        self.assertEqual(app.cfg.update_ui({"weather_units": "c", "weather_place": "78701"}),
                         {"weather_units": "c", "weather_place": "78701"})
        self.assertEqual(app.cfg.update_ui({"weather_units": "k", "weather_place": "x" * 61}), {})

    def test_achievement_icon_urls_old_and_new_schemas(self):
        old = "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/440/abc123.jpg"
        urls = pd.ach_icon_urls(440, old)
        self.assertEqual(urls[0], old)
        self.assertTrue(any(u.startswith("https://cdn.fastly.steamstatic.com/steamcommunity/public/images/apps/440/abc123.jpg") for u in urls))
        bare = pd.ach_icon_urls(2694490, "0a1b2c3d4e5f")
        self.assertEqual(bare[0], "https://cdn.fastly.steamstatic.com/steamcommunity/public/images/apps/2694490/0a1b2c3d4e5f.jpg")
        self.assertEqual(pd.ach_icon_urls(5, "apps/5/xyz.png")[0],
                         "https://cdn.fastly.steamstatic.com/steamcommunity/public/images/apps/5/xyz.png")
        self.assertEqual(pd.ach_icon_urls(5, "https://evil.example.com/a.jpg"), [])
        self.assertEqual(pd.ach_icon_urls(5, "../../etc/passwd"), [])
        self.assertEqual(pd.ach_icon_urls(5, ""), [])

    def test_real_hash_icons_try_the_community_assets_host_first(self):
        h = "a" * 40
        want = "https://shared.akamai.steamstatic.com/community_assets/images/apps/2694490/%s.jpg" % h
        self.assertEqual(pd.ach_icon_urls(2694490, h)[0], want)
        full = "https://cdn.fastly.steamstatic.com/steamcommunity/public/images/apps/2694490/%s.jpg" % h
        urls = pd.ach_icon_urls(2694490, full)
        self.assertEqual(urls[0], want)
        self.assertIn(full, urls)

    def test_achievement_icon_falls_back_across_hosts(self):
        app, _ = self.make_app()
        app.ach_icons[(7, "A")] = "deadbeef"
        tried = []
        good = Path(self.tmp) / "x.jpg" if hasattr(self, "tmp") else Path("x.jpg")

        def fake_download(url, key, headers=None):
            tried.append(url)
            return good if "cloudflare" in url else None
        app._download = fake_download
        self.assertEqual(app.ach_icon(7, "A"), good)
        self.assertGreaterEqual(len(tried), 2)
        app.ach_icons[(7, "B")] = "nope"
        app._download = lambda url, key, headers=None: None
        self.assertIsNone(app.ach_icon(7, "B"))
        self.assertIn((7, "B"), app._icon_warned)

    def _detail_api(self, private=False):
        def fake(path, **kw):
            if "GetRecentlyPlayedGames" in path:
                return {"response": {"games": [{"appid": 440, "name": "TF2", "playtime_2weeks": 125},
                                               {"appid": 620, "name": "Portal 2", "playtime_2weeks": 30}]}}
            if "GetSteamLevel" in path:
                return {"response": {"player_level": 42}}
            if "GetPlayerAchievements" in path:
                if private:
                    return {"playerstats": {"success": False, "error": "Profile is not public"}}
                return {"playerstats": {"success": True, "achievements": [
                    {"apiname": "A", "achieved": 1, "unlocktime": 100}, {"apiname": "B", "achieved": 1, "unlocktime": 300},
                    {"apiname": "C", "achieved": 0, "unlocktime": 0}]}}
            return None
        return fake

    def test_friend_details_in_view(self):
        app, _ = self.make_app()
        app._key = lambda: "K"
        app.friends = {"11": {"id": "11", "name": "Alex", "avatar": "", "state": "online", "gid": "440", "game": "TF2"}}
        app.friend_since = {"11": 1450000000}
        app.schema[440] = {"A": {"name": "Alpha", "desc": "", "icon": "h1"}, "B": {"name": "Beta", "desc": "", "icon": "h2"}}
        app._api = self._detail_api()
        app.friend_details_tick()
        row = app.snapshot()["friends"][0]
        self.assertEqual(row["since"], 1450000000)
        d = row["detail"]
        self.assertEqual(d["level"], 42)
        self.assertEqual([g["name"] for g in d["recent"]], ["TF2", "Portal 2"])
        self.assertEqual((d["ach"]["name"], d["ach"]["unlocked"], d["ach"]["total"], d["ach"]["time"]), ("Beta", 2, 3, 300000))
        self.assertEqual(app.ach_icons[(440, "B")], "h2")

    def test_friend_details_private_and_many_friends(self):
        app, _ = self.make_app()
        app._key = lambda: "K"
        app.friends = {"11": {"id": "11", "name": "Alex", "avatar": "", "state": "online", "gid": "440", "game": "TF2"}}
        app._api = self._detail_api(private=True)
        app.friend_details_tick()
        d = app.snapshot()["friends"][0]["detail"]
        self.assertNotIn("ach", d)
        self.assertEqual(d["level"], 42)
        app2, _ = self.make_app()
        app2._key = lambda: "K"
        app2.friends = {str(i): {"id": str(i), "name": "F%d" % i, "avatar": "", "state": "online", "gid": "", "game": ""}
                        for i in range(1, 8)}
        calls = []
        app2._api = lambda path, **kw: calls.append(path)
        app2.friend_details_tick()
        self.assertTrue(calls)                 # 7 online is under the cap, so details are fetched

    def test_news_parsing_and_cache(self):
        app, _ = self.make_app()
        app.last_game = {"kind": "steam", "id": "620", "name": "Portal 2", "ended": 1}
        calls = []

        def fake_api(path, **kw):
            calls.append(path)
            return {"appnews": {"newsitems": [{"title": "Big patch", "date": 1700000000, "feedlabel": "Patch Notes"}]}}
        app._api = fake_api
        app.news_tick()
        app.news_tick()
        self.assertEqual(len(calls), 1)
        self.assertEqual(app.snapshot()["news"], {"title": "Big patch", "date": 1700000000000, "label": "Patch Notes"})
        app.cfg.update_ui({"show_news": False})
        self.assertIsNone(app.snapshot()["news"])

    def test_next_easiest_achievement(self):
        app, _ = self.make_app()
        app.schema[5] = {n: {"name": n.title(), "desc": "d", "icon": ""} for n in ("a", "b", "c", "d")}
        app.pct[5] = {"a": 80.0, "b": 50.0, "c": 5.0, "d": 12.0}
        app._api = lambda path, **kw: {"playerstats": {"success": True, "achievements": [
            {"apiname": "a", "achieved": 1, "unlocktime": 10}, {"apiname": "b", "achieved": 0},
            {"apiname": "c", "achieved": 0}, {"apiname": "d", "achieved": 0}]}}
        res = app.fetch_achievements(5)
        self.assertEqual((res["unlocked"], res["total"]), (1, 4))
        self.assertEqual((res["next"]["name"], res["next"]["pct"]), ("B", 50.0))
        self.assertNotIn("time", res["next"])
        self.assertEqual(pd.ACH_POLL_SECONDS, 15)


class ThemeAndAddressTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp(dir=_TMP)) / "config.json"
        self.cfg = pd.Config(self.path)

    def test_theme_and_show_ip_are_validated(self):
        self.assertEqual(self.cfg.update_ui({"theme": "ember"}), {"theme": "ember"})
        self.assertEqual(self.cfg.get("theme"), "ember")
        self.assertEqual(self.cfg.update_ui({"theme": "hot-pink"}), {})
        self.assertEqual(self.cfg.get("theme"), "ember")
        self.assertEqual(self.cfg.update_ui({"show_ip": False}), {"show_ip": False})
        self.assertEqual(self.cfg.update_ui({"show_ip": "no"}), {})
        self.assertIs(self.cfg.get("show_ip"), False)

    def test_defaults_show_ip_and_auto_theme(self):
        self.assertIs(self.cfg.get("show_ip"), True)
        self.assertEqual(self.cfg.get("theme"), "auto")

    def test_snapshot_carries_address_and_settings(self):
        app = pd.PyroDisplay(self.cfg, demo=True)
        app.port = 8765
        app._ip = (time.time(), "192.168.1.50")
        snap = app.snapshot()
        self.assertEqual(snap["addr"], "192.168.1.50:8765")
        self.assertEqual(snap["cfg"]["theme"], "auto")
        self.assertIs(snap["cfg"]["show_ip"], True)
        app._ip = (time.time(), None)
        self.assertIsNone(app.snapshot()["addr"])

    def test_lan_ip_is_an_address_or_none(self):
        ip = pd.lan_ip()
        self.assertTrue(ip is None or (ip.count(".") == 3 and not ip.startswith("127.")))

    def test_settings_page_has_new_controls(self):
        html = (SERVER / "web" / "settings.html").read_text()
        for needle in ('id="weather_place"', 'id="friend_alerts"', 'id="show_downloads"', 'id="themes"', 'id="styles"', 'id="show_ip"', 'id="tog"', 'href="/"', '<details class="sec"', 'main.multi{', 'main.clientWidth', 'id="night_mode"', 'id="cd_add"', 'id="rupload"', '/qr.svg?p=/settings', '/api/backup'):
            self.assertIn(needle, html)
        page = (SERVER / "web" / "index.html").read_text()
        self.assertIn('href="/settings"', page)
        for name in ("ocean", "ember", "emerald", "violet", "crimson", "gold", "mono"):
            self.assertIn(name + ":{a:", page)


class WindowsSupportTests(unittest.TestCase):
    """Windows code paths, exercised on any OS with fake inputs."""

    @staticmethod
    def mahm_block(entries, sig=0x4D41484D, hdr=32, entry_size=1336):
        buf = bytearray(hdr + entry_size * len(entries))
        struct.pack_into("<5I", buf, 0, sig, 0x00020000, hdr, len(entries), entry_size)
        for i, (name, value) in enumerate(entries):
            off = hdr + i * entry_size
            buf[off:off + len(name)] = name.encode()
            struct.pack_into("<f", buf, off + 1300, value)
        return bytes(buf)

    def test_afterburner_gpu_and_cpu(self):
        buf = self.mahm_block([("GPU temperature", 61.0), ("Memory temperature", 80.0),
                               ("GPU1 usage", 99.0), ("CPU1 temperature", 55.0),
                               ("CPU2 temperature", 58.0), ("CPU temperature", 57.0)])
        self.assertEqual(pd.parse_mahm(buf), {"cpu": 58, "gpu": 61})

    def test_afterburner_other_byte_order_and_missing_sensors(self):
        buf = self.mahm_block([("GPU temperature", 44.4)], sig=0x4D48414D)
        self.assertEqual(pd.parse_mahm(buf), {"cpu": None, "gpu": 44})

    def test_afterburner_rejects_garbage(self):
        empty = {"cpu": None, "gpu": None}
        self.assertEqual(pd.parse_mahm(b""), empty)
        self.assertEqual(pd.parse_mahm(b"\0" * 64), empty)
        self.assertEqual(pd.parse_mahm(self.mahm_block([("GPU temperature", 50.0)], sig=0xDEAD)), empty)
        self.assertEqual(pd.parse_mahm(self.mahm_block([("GPU temperature", 900.0)])), empty)
        truncated = self.mahm_block([("GPU temperature", 50.0), ("CPU temperature", 40.0)])[:-500]
        self.assertEqual(pd.parse_mahm(truncated)["gpu"], 50)

    def test_windows_detection_from_registry_value(self):
        self.assertIsNone(pd.detect_game_windows(lambda: 0))
        self.assertIsNone(pd.detect_game_windows(lambda: (_ for _ in ()).throw(OSError("no key"))))
        found = pd.detect_game_windows(lambda: 1245620)
        self.assertEqual(found[0], 1245620)
        self.assertAlmostEqual(found[1], time.time(), delta=5)
        self.assertEqual(pd.detect_game_windows(lambda: 2800000000 << 32)[0], 2800000000)

    def test_manifest_served(self):
        cfg_path = Path(tempfile.mkdtemp(dir=_TMP)) / "config.json"
        app = pd.PyroDisplay(pd.Config(cfg_path), demo=True)
        server = pd.Server(("127.0.0.1", 0), pd.make_handler(app))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            conn.request("GET", "/manifest.webmanifest")
            resp = conn.getresponse()
            data = json.loads(resp.read())
            self.assertEqual(resp.status, 200)
            self.assertEqual(data["display"], "fullscreen")
        finally:
            server.shutdown()
            server.server_close()


class LiveServerTests(unittest.TestCase):
    """Runs the real HTTP server in demo mode and talks to it over the network."""

    @classmethod
    def setUpClass(cls):
        cfg_path = Path(tempfile.mkdtemp(dir=_TMP)) / "config.json"
        cfg_path.write_text(json.dumps({"steam_api_key": "SECRET"}))
        cls.cfg = pd.Config(cfg_path)
        cls.app = pd.PyroDisplay(cls.cfg, demo=True)
        cls.server = pd.Server(("127.0.0.1", 0), pd.make_handler(cls.app))
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read(), resp.getheader("Content-Type")

    def test_pages_and_health(self):
        self.assertEqual(self.get("/health")[0], 200)
        status, body, ctype = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"PyroDisplay", body)
        self.assertEqual(self.get("/settings")[0], 200)
        self.assertEqual(self.get("/logo")[0], 200)
        self.assertEqual(self.get("/nope")[0], 404)
        self.assertEqual(self.get("/../../etc/passwd")[0], 404)

    def test_api_never_exposes_keys(self):
        for path in ("/api/state", "/api/status", "/api/config"):
            self.assertNotIn(b"SECRET", self.get(path)[1])

    def test_demo_art(self):
        status, body, ctype = self.get("/art/steam/999999/portrait")
        self.assertEqual((status, ctype), (200, "image/svg+xml"))
        self.assertEqual(self.get("/art/steam/1/bogus")[0], 404)

    def test_sse_snapshot_then_live_config_change(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        conn.request("GET", "/events")
        resp = conn.getresponse()
        self.assertEqual(resp.getheader("Content-Type"), "text/event-stream")

        def read_event():
            event, data = None, None
            while True:
                line = resp.fp.readline().decode().rstrip("\n")
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: "):
                    data = line[6:]
                elif line == "" and event:
                    return event, json.loads(data)

        event, first = read_event()
        self.assertEqual(event, "state")
        self.assertEqual(first["cfg"]["orientation"], "auto")
        self.assertIn("now", first)

        post = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        post.request("POST", "/api/config", json.dumps({"orientation": "landscape"}),
                     {"Content-Type": "application/json"})
        self.assertEqual(json.loads(post.getresponse().read())["accepted"], {"orientation": "landscape"})
        deadline = time.time() + 6
        while time.time() < deadline:
            event, data = read_event()
            if event == "state" and data["cfg"]["orientation"] == "landscape":
                break
        else:
            self.fail("landscape state was never pushed")
        conn.close()

    def test_bad_post_rejected(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("POST", "/api/config", "not json", {"Content-Type": "application/json"})
        self.assertEqual(conn.getresponse().status, 400)


class DesktopSupportTests(unittest.TestCase):
    """Discovery over loopback, the quit route, and the supervisor's rollback."""

    def test_discovery_roundtrip(self):
        import discovery
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        resp = discovery.Responder(lambda: {"name": "Living Room", "port": 8765, "version": "2.0.0"}, port=port, host="127.0.0.1").start()
        try:
            found = discovery.discover(0.8, port=port, targets=("127.0.0.1",))
        finally:
            resp.stop()
        self.assertEqual(found, [{"name": "Living Room", "port": 8765, "version": "2.0.0", "host": "127.0.0.1"}])

    def test_discovery_ignores_junk_and_finds_nothing_quietly(self):
        import discovery
        self.assertEqual(discovery.discover(0.3, port=1, targets=("127.0.0.1",)), [])

    def test_quit_route_is_loopback_only_and_stops_the_server(self):
        app = pd.PyroDisplay(pd.Config(Path(tempfile.mkdtemp(dir=_TMP)) / "config.json"), demo=True)
        stopped = threading.Event()
        app.quit_server = stopped.set
        server = pd.Server(("127.0.0.1", 0), pd.make_handler(app))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            conn.request("POST", "/api/quit", "{}")
            self.assertEqual(conn.getresponse().status, 200)
            self.assertTrue(stopped.wait(2))
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            conn.request("GET", "/api/discover")
            self.assertEqual(conn.getresponse().status, 200)
        finally:
            server.shutdown()

    def _load_supervisor(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("supervisor", Path(__file__).resolve().parent.parent / "desktop" / "runtime" / "supervisor.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_supervisor_rolls_back_a_build_that_keeps_failing(self):
        sup = self._load_supervisor()
        base = Path(tempfile.mkdtemp(dir=_TMP))
        app = base / "app"
        (app).mkdir()
        (app / "marker").write_text("new")
        (base / "app.prev").mkdir()
        (base / "app.prev" / "marker").write_text("old")
        (base / "app.pending").write_text("0")
        logs = []
        results = [sup.prepare(str(app), logs.append) for _ in range(4)]
        self.assertEqual(results, [False, False, False, True])
        self.assertEqual((app / "marker").read_text(), "old")
        self.assertFalse((base / "app.pending").exists())
        self.assertTrue(any("rolling back" in m for m in logs))

    def test_supervisor_runs_server_once_and_reports_exit_code(self):
        sup = self._load_supervisor()
        base = Path(tempfile.mkdtemp(dir=_TMP))
        (base / "app").mkdir()
        (base / "app" / "pyrodisplay.py").write_text("import sys\nprint('hello')\nsys.exit(77)\n")
        self.assertEqual(sup.main(["--base", str(base), "--once"]), 77)
        self.assertIn("hello", (base / "pyrodisplay.log").read_text())


class Version2Tests(unittest.TestCase):
    """Night schedule settings, countdowns, session recap, rarest unlock, QR and backup."""

    def make_app(self, **cfg_extra):
        base = Path(tempfile.mkdtemp(dir=_TMP))
        (base / "Steam" / "steamapps").mkdir(parents=True)
        path = base / "config.json"
        path.write_text(json.dumps({"steam_root": str(base / "Steam"), "steam_api_key": "K", "steam_id": "7656119",
                                    "proc_root": str(base / "proc"), **cfg_extra}))
        return pd.PyroDisplay(pd.Config(path))

    def test_new_settings_are_validated(self):
        app = self.make_app()
        got = app.cfg.update_ui({"night_mode": "dark", "night_start": "22:30", "night_end": "6:00",
                                 "pixel_shift": False, "show_recap": "yes", "night_mode_x": 1})
        self.assertEqual(got, {"night_mode": "dark", "night_start": "22:30", "pixel_shift": False})
        self.assertEqual(app.cfg.get("night_start"), "22:30")
        self.assertEqual(app.cfg.get("night_end"), "07:00")            # "6:00" is not HH:MM, so the default stays
        self.assertEqual(app.cfg.update_ui({"night_start": "24:00", "night_mode": "sometimes"}), {})

    def test_countdowns_are_cleaned(self):
        app = self.make_app()
        got = app.cfg.update_ui({"countdowns": [
            {"name": "  Launch   day ", "date": "2027-03-05"}, {"name": "", "date": "2027-03-05"},
            {"name": "Bad date", "date": "2027-02-31"}, {"name": "Text", "date": "tomorrow"}, "junk",
            {"name": "x" * 31, "date": "2027-01-01"}, {"name": "Ok", "date": "2026-12-31"}]})
        self.assertEqual(got["countdowns"], [{"name": "Launch day", "date": "2027-03-05"}, {"name": "Ok", "date": "2026-12-31"}])
        many = [{"name": "N%d" % i, "date": "2027-01-%02d" % (i + 1)} for i in range(10)]
        self.assertEqual(len(app.cfg.update_ui({"countdowns": many})["countdowns"]), pd.COUNTDOWN_MAX)
        self.assertEqual(app.cfg.update_ui({"countdowns": "nope"}), {})
        self.assertEqual(app.cfg.update_ui({"countdowns": []})["countdowns"], [])
        self.assertIn("countdowns", app.snapshot()["cfg"])

    def _game(self, minutes, fresh=(), ach=None):
        return {"kind": "steam", "id": "1245620", "name": "Test Game", "session_start": int((time.time() - minutes * 60) * 1000),
                "_session_ach": list(fresh), "ach": ach}

    def test_recap_event_on_exit(self):
        app = self.make_app()
        q = app.hub.subscribe()
        app.game = self._game(42, fresh=[{"name": "Common", "icon": "/ach/1/a", "pct": 40.0},
                                         {"name": "Rare One", "icon": "/ach/1/b", "pct": 2.5},
                                         {"name": "Unrated", "icon": "/ach/1/c", "pct": None}],
                              ach={"unlocked": 12, "total": 30})
        app.stop_game()
        event, data = q.get_nowait()
        self.assertEqual(event, "recap")
        recap = json.loads(data)
        self.assertEqual((recap["name"], recap["minutes"], recap["ach_new"]), ("Test Game", 42, 3))
        self.assertEqual((recap["unlocked"], recap["total"]), (12, 30))
        self.assertEqual(recap["rare"]["name"], "Rare One")
        self.assertEqual(recap["art"]["hero"], "/art/steam/1245620/hero")
        self.assertIsNone(app.game)

    def test_recap_skipped_for_short_sessions_or_when_off(self):
        app = self.make_app()
        q = app.hub.subscribe()
        app.game = self._game(2)
        app.stop_game()
        self.assertTrue(q.empty())
        off = self.make_app(show_recap=False)
        q2 = off.hub.subscribe()
        off.game = self._game(90)
        off.stop_game()
        self.assertTrue(q2.empty())
        nogame = self.make_app()
        nogame.stop_game()                                            # nothing running is fine

    def test_rarest_unlock_and_last_game(self):
        app = self.make_app()
        schema = {"A": {"name": "Alpha", "desc": "first", "icon": "h1"}, "B": {"name": "Beta", "desc": "second", "icon": "h2"},
                  "C": {"name": "Gamma", "desc": "third", "icon": "h3"}}
        app.get_schema = lambda appid: schema
        app.get_global_pct = lambda appid: {"A": 55.0, "B": 0.7, "C": 12.0}
        app._api = lambda path, **kw: {"playerstats": {"success": True, "achievements": [
            {"apiname": "A", "achieved": 1, "unlocktime": 1700000000},
            {"apiname": "B", "achieved": 1, "unlocktime": 1710000000},
            {"apiname": "C", "achieved": 0, "unlocktime": 0}]}}
        res = app.fetch_achievements(1245620)
        self.assertEqual(res["rarest"]["name"], "Beta")
        self.assertEqual(res["rarest"]["pct"], 0.7)
        self.assertEqual(res["rarest"]["time"], 1710000000 * 1000)
        # the rarest unlock is remembered when the game ends and shown in the idle snapshot
        app.game = self._game(20, ach={"unlocked": 2, "total": 3, "rarest": res["rarest"]})
        app.stop_game()
        self.assertEqual(app.last_game["rarest"]["name"], "Beta")
        snap = app.snapshot()
        self.assertEqual((snap["rarest"]["name"], snap["rarest"]["game"]), ("Beta", "Test Game"))
        app.cfg.update_ui({"show_rarest": False})
        self.assertIsNone(app.snapshot()["rarest"])

    def test_rarest_looked_up_once_for_an_old_last_game(self):
        app = self.make_app()
        app.last_game = {"kind": "steam", "id": "42", "name": "Old Game", "ended": 1}
        calls = []
        def fake(appid):
            calls.append(appid)
            return {"rarest": {"id": "Z", "name": "Zed", "desc": "", "icon": "/ach/42/Z", "pct": 0.4, "time": 5}}
        app.fetch_achievements = fake
        app.prefetch_icon = lambda *a: None
        app.rarest_tick()
        app.rarest_tick()
        self.assertEqual(calls, [42])
        self.assertEqual(app.last_game["rarest"]["name"], "Zed")

    def test_recent_games_keep_five_newest_without_duplicates(self):
        app = self.make_app()
        for n in range(7):
            app.game = self._game(10)
            app.game["id"], app.game["name"] = str(100 + n), "Game %d" % n
            app.stop_game()
        app.game = self._game(10)
        app.game["id"], app.game["name"] = "103", "Game 3"          # played again: moves to the front, not duplicated
        app.stop_game()
        ids = [g["id"] for g in app.recent_games]
        self.assertEqual(ids, ["103", "106", "105", "104", "102"])
        self.assertEqual(len(app.snapshot()["recent"]), 5)
        self.assertIn("art", app.snapshot()["recent"][0])
        app._save_state()
        again = self.make_app()                                     # a different config dir: state file is shared per DATA_DIR
        again._load_state()
        self.assertEqual([g["id"] for g in again.recent_games], ids)

    def test_icon_falls_back_to_the_community_page(self):
        app = self.make_app()
        app.ach_icons[(2694490, "ACH_TEMPLE")] = ""                      # the API schema gave no icon
        app.steam.steam_id = lambda: "7656119"
        xml = ("<playerstats><achievements><achievement closed='1'><apiname><![CDATA[ACH_TEMPLE]]></apiname>"
               "<iconClosed><![CDATA[https://cdn.fastly.steamstatic.com/steamcommunity/public/images/apps/2694490/abc.jpg]]></iconClosed>"
               "</achievement></achievements></playerstats>").encode()
        jpg = b"\xff\xd8\xff" + b"0" * 20
        calls = []
        def fake_get(url, headers=None, timeout=8, limit=0):
            calls.append(url)
            if "steamcommunity.com/profiles" in url:
                return xml
            if url.endswith("/apps/2694490/abc.jpg") and "cdn.fastly" in url:
                return jpg
            raise OSError("not found")
        old = pd.http_get
        pd.http_get = fake_get
        try:
            path = app.ach_icon(2694490, "ACH_TEMPLE")
            self.assertTrue(path and path.read_bytes() == jpg)
            self.assertEqual(app.community_icons(2694490)["ACH_TEMPLE"].split("/")[-1], "abc.jpg")
            self.assertEqual(sum("steamcommunity.com/profiles" in c for c in calls), 1)   # cached after the first lookup
        finally:
            pd.http_get = old

    def test_profile_background_download_and_view(self):
        app = self.make_app()
        app.steam.steam_id = lambda: "7656119"
        mp4 = b"\x00\x00\x00\x20ftypisom" + b"0" * 2000
        jpg = b"\xff\xd8\xff" + b"1" * 50
        app._api = lambda path, **kw: {"response": {"profile_background": {
            "image_large": "items/1/abc.jpg", "movie_mp4_small": "items/1/abc_s.mp4", "movie_webm": "items/1/abc.webm"}}}
        got = []
        def fake_get(url, headers=None, timeout=8, limit=0):
            got.append(url)
            if url.endswith("abc.jpg"):
                return jpg
            if url.endswith("abc_s.mp4"):
                return mp4
            raise OSError("not found")
        old = pd.http_get
        pd.http_get = fake_get
        try:
            self.assertIsNone(app.profile_bg_view())                  # off until the setting asks for it
            app.cfg.update_ui({"logo_bg": "profile"})
            app.refresh_profile_bg()
        finally:
            pd.http_get = old
        view = app.profile_bg_view()
        self.assertEqual([x["type"] for x in view["video"]], ["video/mp4"])
        self.assertEqual(view["image"], "/profilebg/image")
        self.assertEqual((pd.DATA_DIR / "profilebg.mp4").read_bytes(), mp4)
        self.assertEqual(app.snapshot()["profile_bg"]["image"], "/profilebg/image")
        app.cfg.update_ui({"logo_bg": "aurora"})
        self.assertIsNone(app.snapshot()["profile_bg"])
        self.assertEqual(app.cfg.update_ui({"logo_bg": "rainbow"}), {})

    def test_icon_is_found_after_restart_from_the_schema(self):
        app = self.make_app()
        app.schema_miss.clear()
        calls = []
        def fake_api(path, **kw):
            calls.append(path)
            return {"game": {"availableGameStats": {"achievements": [{"name": "FRX", "displayName": "X", "icon": "abc123"}]}}}
        app._api = fake_api
        got = []
        def fake_dl(url, key, headers=None):
            got.append(url)
            return None
        app._download = fake_dl
        app._xml_icons[9] = (time.time(), {})
        self.assertIsNone(app.ach_icon(9, "FRX"))             # ach_icons is empty, as after a restart
        self.assertTrue(any(u.endswith("/steamcommunity/public/images/apps/9/abc123.jpg") for u in got))
        old = pd.http_get
        pd.http_get = lambda url, **kw: (_ for _ in ()).throw(OSError("offline"))
        try:
            diag = app.icon_diagnosis(9, "FRX")
        finally:
            pd.http_get = old
        self.assertEqual(diag["schema_icon"], "abc123")
        self.assertEqual(diag["tries"][0]["result"], "offline")

    def test_empty_schema_is_retried_later(self):
        app = self.make_app()
        app._api = lambda path, **kw: None
        self.assertEqual(app.get_schema(7), {})
        self.assertNotIn(7, app.schema)
        app._api = lambda path, **kw: {"game": {"availableGameStats": {"achievements": [{"name": "A", "icon": "h"}]}}}
        self.assertEqual(app.get_schema(7), {})                # still inside the 10 minute pause
        app.schema_miss[7] = 0
        self.assertIn("A", app.get_schema(7))

    def test_recent_games_show_players_now(self):
        app = self.make_app()
        app.recent_games = [{"kind": "steam", "id": "620", "name": "Portal 2", "ended": 1},
                            {"kind": "shortcut", "id": "123", "name": "Mod", "ended": 1}]
        app.last_game = app.recent_games[0]
        calls = []
        app.fetch_players = lambda appid: calls.append(appid) or 4321
        app.recent_players_tick()
        app.recent_players_tick()
        self.assertEqual(calls, [620])                                     # steam games only, and not again within 5 minutes
        snap = app.snapshot()
        self.assertEqual(snap["recent"][0]["players"], 4321)
        self.assertIsNone(snap["recent"][1]["players"])
        self.assertEqual(snap["last"]["players"], 4321)

    def test_countdown_time_of_day(self):
        got = pd.clean_countdowns([{"name": "A", "date": "2027-01-30", "time": "20:30"},
                                   {"name": "B", "date": "2027-01-30", "time": "25:00"},
                                   {"name": "C", "date": "2027-01-30", "time": "00:00"},
                                   {"name": "D", "date": "2027-01-30"}])
        self.assertEqual(got, [{"name": "A", "date": "2027-01-30", "time": "20:30"},
                               {"name": "B", "date": "2027-01-30"}, {"name": "C", "date": "2027-01-30"},
                               {"name": "D", "date": "2027-01-30"}])         # a bad time is ignored, midnight is the default

    def test_background_styles_are_validated(self):
        app = self.make_app()
        got = app.cfg.update_ui({"scene_bg": "grid", "logo_bg": "waves"})
        self.assertEqual(got, {"scene_bg": "grid", "logo_bg": "waves"})
        self.assertEqual(app.cfg.update_ui({"scene_bg": "profile", "logo_bg": "fire"}), {})   # profile is for the logo screen only
        self.assertIn("scene_bg", pd.PUBLIC_CFG_KEYS)

    def test_updates_are_manual_by_default(self):
        app = self.make_app()
        self.assertFalse(app.cfg.get("auto_update"))
        old_check, old_apply = updater.check_for_update, updater.apply_update
        applied = []
        updater.check_for_update = lambda repo, channel, local: {"version": "9.9.9", "tarball": "https://example.invalid/t"}
        updater.apply_update = lambda *a: applied.append(a)
        old_env = os.environ.get("PYRODISPLAY_SUPERVISED")
        os.environ["PYRODISPLAY_SUPERVISED"] = "1"
        try:
            found = app.check_update()
            self.assertEqual(found["version"], "9.9.9")
            self.assertEqual(applied, [])                           # found, but nothing installed without a click
            self.assertEqual(app.update_found["version"], "9.9.9")
            self.assertIn("9.9.9", app.status["update"])
            self.assertTrue(app.can_apply_update())
        finally:
            updater.check_for_update, updater.apply_update = old_check, old_apply
            if old_env is None:
                os.environ.pop("PYRODISPLAY_SUPERVISED", None)
            else:
                os.environ["PYRODISPLAY_SUPERVISED"] = old_env
        app.update_found = None
        with self.assertRaises(ValueError):
            app.install_update()

    def test_qr_svg_and_backup_roundtrip(self):
        svg = pd.qr_svg("http://192.168.1.50:8765/settings")
        self.assertTrue(svg.startswith(b"<svg") and b"<path" in svg and b'viewBox="0 0 ' in svg)
        app = self.make_app(steamgriddb_key="SECRET2")
        app.cfg.update_ui({"boot_title": "MY RIG", "night_mode": "dim", "countdowns": [{"name": "Trip", "date": "2027-06-01"}]})
        payload = pd.backup_payload(app)
        blob = json.dumps(payload)
        self.assertNotIn("SECRET2", blob)
        self.assertNotIn("steam_api_key", blob)
        self.assertEqual(payload["app"], "pyrodisplay")
        self.assertEqual(payload["settings"]["boot_title"], "MY RIG")
        self.assertEqual(payload["settings"]["countdowns"], [{"name": "Trip", "date": "2027-06-01"}])


class Version2LiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg_path = Path(tempfile.mkdtemp(dir=_TMP)) / "config.json"
        cfg_path.write_text(json.dumps({"steam_api_key": "SECRET"}))
        cls.app = pd.PyroDisplay(pd.Config(cfg_path), demo=True)
        cls.server = pd.Server(("127.0.0.1", 0), pd.make_handler(cls.app))
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body, {"Content-Type": "application/json"} if body is not None else {})
        resp = conn.getresponse()
        return resp.status, resp.read(), resp.getheader("Content-Type"), resp

    def test_update_routes(self):
        self.app.update_found = None
        self.assertEqual(self.req("POST", "/api/update/apply", b"{}")[0], 409)       # nothing found yet
        old = updater.check_for_update
        updater.check_for_update = lambda repo, channel, local: {"version": "9.9.9", "tarball": "https://example.invalid/t"}
        try:
            status, body, _, _ = self.req("POST", "/api/update/check", b"{}")
        finally:
            updater.check_for_update = old
        info = json.loads(body)
        self.assertEqual((status, info["update_available"]), (200, "9.9.9"))
        self.assertIn("update_can_apply", info)
        if not self.app.can_apply_update():
            self.assertEqual(self.req("POST", "/api/update/apply", b"{}")[0], 409)   # unsupervised copies never swap themselves
        self.app.update_found = None

    def test_qr_route(self):
        status, body, ctype, _ = self.req("GET", "/qr.svg?p=/settings")
        self.assertEqual((status, ctype), (200, "image/svg+xml"))
        self.assertTrue(body.startswith(b"<svg"))
        self.assertEqual(self.req("GET", "/qr.svg?p=http://evil.example/")[0], 200)     # only the two known pages can be encoded

    def test_setup_saves_and_tests_the_steam_key(self):
        key = "0123456789ABCDEF0123456789abcdef"
        self.assertEqual(self.req("POST", "/api/setup", b'{"steam_api_key":"nope"}')[0], 200)
        self.assertEqual(json.loads(self.req("POST", "/api/setup", b'{"steam_api_key":"nope"}')[1])["saved"], [])
        info = json.loads(self.req("POST", "/api/setup", json.dumps({"steam_api_key": key, "steam_id": "76561198000000000"}).encode())[1])
        self.assertEqual(sorted(info["saved"]), ["steam_api_key", "steam_id"])
        self.assertTrue(info["api_key_set"])
        self.assertNotIn(key.upper(), self.req("GET", "/api/status")[1].decode())      # the key is never sent back
        old = self.app._api
        self.app._api = lambda path, **kw: {"response": {"players": [{"personaname": "Chris", "communityvisibilitystate": 3}]}}
        try:
            res = json.loads(self.req("POST", "/api/setup/test", b"{}")[1])
            self.app._api = lambda path, **kw: None
            bad = json.loads(self.req("POST", "/api/setup/test", b"{}")[1])
        finally:
            self.app._api = old
            self.app.cfg.update_setup({"steam_api_key": "", "steam_id": ""})
        self.assertEqual((res["ok"], res["name"], res["public"]), (True, "Chris", True))
        self.assertFalse(bad["ok"])

    def test_setup_saves_the_steamgriddb_key(self):
        key = "0123456789abcdef0123456789abcdef"
        info = json.loads(self.req("POST", "/api/setup", json.dumps({"steamgriddb_key": key}).encode())[1])
        self.assertEqual(info["saved"], ["steamgriddb_key"])
        self.assertTrue(json.loads(self.req("GET", "/api/status")[1])["steamgriddb_key_set"])
        self.assertNotIn(key, self.req("GET", "/api/status")[1].decode())
        self.app.cfg.update_setup({"steamgriddb_key": ""})

    def test_demo_games_are_not_kept_in_the_real_history(self):
        import json as _j
        with tempfile.TemporaryDirectory() as d:
            old = pd.STATE_PATH
            pd.STATE_PATH = Path(d) / "state.json"
            try:
                fake = {"kind": "steam", "id": "999996", "name": "Iron Harvest", "ended": 1}
                real = {"kind": "steam", "id": "1245620", "name": "ELDEN RING", "ended": 2}
                pd.STATE_PATH.write_text(_j.dumps({"last_game": fake, "recent_games": [fake, real]}))
                app = pd.PyroDisplay(pd.Config(Path(d) / "c.json"))
                self.assertEqual([g["name"] for g in app.recent_games], ["ELDEN RING"])
                self.assertIsNone(app.last_game)
                demo = pd.PyroDisplay(pd.Config(Path(d) / "c2.json"), demo=True)
                demo._save_state()
                self.assertIn("ELDEN RING", pd.STATE_PATH.read_text())      # untouched by the demo
            finally:
                pd.STATE_PATH = old

    def test_backup_and_restore(self):
        status, body, ctype, resp = self.req("GET", "/api/backup")
        self.assertEqual(status, 200)
        self.assertIn("attachment", resp.getheader("Content-Disposition"))
        data = json.loads(body)
        self.assertNotIn("SECRET", body.decode())
        data["settings"]["boot_title"] = "RESTORED"
        data["settings"]["theme"] = "not-a-theme"
        data["settings"]["steam_api_key"] = "HACKED"
        status, body, _, _ = self.req("POST", "/api/restore", json.dumps(data))
        out = json.loads(body)
        self.assertEqual(status, 200)
        self.assertIn("boot_title", out["accepted"])
        self.assertIn("theme", out["skipped"])
        self.assertNotIn("steam_api_key", out["accepted"] + out["skipped"])
        self.assertEqual(self.app.cfg.get("boot_title"), "RESTORED")
        self.assertEqual(self.app.cfg.get("steam_api_key"), "SECRET")
        self.assertEqual(self.req("POST", "/api/restore", json.dumps({"app": "other", "settings": {}}))[0], 400)
        self.assertEqual(self.req("POST", "/api/restore", "nonsense")[0], 400)

    def test_install_files(self):
        status, body, ctype, _ = self.req("GET", "/manifest.webmanifest")
        manifest = json.loads(body)
        self.assertEqual(manifest["display"], "fullscreen")
        sizes = {i["sizes"] for i in manifest["icons"] if i["type"] == "image/png"}
        self.assertTrue({"192x192", "512x512"} <= sizes)
        for icon in manifest["icons"]:
            self.assertEqual(self.req("GET", icon["src"])[0], 200)
        status, body, ctype, _ = self.req("GET", "/sw.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", ctype)


    def test_log_route_and_client_reports(self):
        status, body, ctype, _ = self.req("GET", "/api/log")
        self.assertEqual(status, 200)
        self.assertIn("text/plain", ctype)
        status, *_ = self.req("POST", "/api/clientlog", b"contact back after 40s")
        self.assertEqual(status, 204)

    def test_orientation_is_built_into_the_first_frame(self):
        status, body, ctype, _ = self.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"window.PD0=", body)
        self.assertIn(b"\"ui_size\"", body)
        status, body, *_ = self.req("GET", "/api/orient")
        data = json.loads(body)
        self.assertIn(data["orientation"], ("auto", "portrait", "landscape"))
        self.assertIn(data["landscape_rotation"], (90, 270))

    def test_interface_size_choices(self):
        self.assertEqual(self.app.cfg.update_ui({"ui_size": "small"}), {"ui_size": "small"})
        self.assertEqual(self.app.cfg.update_ui({"ui_size": "huge"}), {})


class PlayLogTests(unittest.TestCase):
    def make(self, d):
        self._old = (pd.PLAYLOG_PATH, pd.DATA_DIR)
        pd.PLAYLOG_PATH = Path(d) / "playlog.json"
        pd.DATA_DIR = Path(d)
        cfg_path = Path(d) / "config.json"
        cfg_path.write_text(json.dumps({}))
        return pd.PyroDisplay(pd.Config(cfg_path), demo=False)

    def restore(self):
        pd.PLAYLOG_PATH, pd.DATA_DIR = self._old

    def test_sessions_add_up_per_day_and_survive_a_restart(self):
        with tempfile.TemporaryDirectory(dir=_TMP) as d:
            app = self.make(d)
            try:
                now = time.time()
                app._add_play(now - 3600, now, "Game A")           # one hour
                app._add_play(now - 1800, now, "Game B")           # half an hour
                week = app.week_view()
                self.assertEqual(week["total"], 90)
                self.assertEqual(week["days"][-1]["m"] + week["days"][-2]["m"], 90)   # today, or split over midnight
                self.assertEqual(len(week["days"]), 7)
                self.assertEqual(week["top"]["name"], "Game A")
                again = self.make(d)
                self.assertEqual(again.week_view()["total"], 90)
            finally:
                self.restore()

    def test_short_sessions_and_an_empty_log_show_nothing(self):
        with tempfile.TemporaryDirectory(dir=_TMP) as d:
            app = self.make(d)
            try:
                self.assertIsNone(app.week_view())
                now = time.time()
                app._add_play(now - 10, now, "Blip")
                self.assertIsNone(app.week_view())
            finally:
                self.restore()

    def test_a_session_over_midnight_is_split(self):
        with tempfile.TemporaryDirectory(dir=_TMP) as d:
            app = self.make(d)
            try:
                lt = time.localtime()
                midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
                app._add_play(midnight - 1800, midnight + 1800, "Night owl")
                days = app.week_view()["days"]
                self.assertEqual((days[-2]["m"], days[-1]["m"]), (30, 30))
            finally:
                self.restore()

    def test_old_days_are_dropped(self):
        with tempfile.TemporaryDirectory(dir=_TMP) as d:
            app = self.make(d)
            try:
                for i in range(pd.PLAYLOG_DAYS + 5):
                    day = time.strftime("%Y-%m-%d", time.localtime(time.time() - (i + 10) * 86400))
                    app.playlog[day] = {"s": 600, "games": {"X": 600}}
                app._add_play(time.time() - 600, time.time(), "Now")
                self.assertLessEqual(len(app.playlog), pd.PLAYLOG_DAYS)
            finally:
                self.restore()


class DashboardTests(unittest.TestCase):
    def test_card_class_does_not_collide_with_weather_tiles(self):
        # the weather forecast tiles use .dc for their "Overcast - 3%" line; the dashboard cards must not
        html = (pd.WEB_DIR / "index.html").read_text(encoding="utf-8") if hasattr(pd, "WEB_DIR") else (ROOT / "server" / "web" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('<div class="dc" id="dc-', html)
        self.assertNotIn("\n.dc{", html)

    def test_settings_and_snapshot(self):
        with tempfile.TemporaryDirectory(dir=_TMP) as d:
            cfg_path = Path(d) / "config.json"
            cfg_path.write_text(json.dumps({}))
            app = pd.PyroDisplay(pd.Config(cfg_path), demo=True)
            snap = app.snapshot()
            self.assertTrue(snap["cfg"]["show_dashboard"])
            self.assertEqual(len(snap["week"]["days"]), 7)                # the demo has a week of play
            app.cfg.data["show_week"] = False
            self.assertIsNone(app.snapshot()["week"])
            self.assertIn("dashboard", pd.UI_CHOICES["idle_mode"])

    def test_page_has_the_dashboard_screen(self):
        html = (Path(pd.__file__).parent / "web" / "index.html").read_text()
        for needle in ('id="i-dash"', "function paintDash", 'want="dashboard"', "preview===\"dashboard\""):
            self.assertIn(needle, html)
        settings = (Path(pd.__file__).parent / "web" / "settings.html").read_text()
        self.assertIn('id="show_dashboard"', settings)
        self.assertIn('id="show_week"', settings)


class EmbeddedPythonTests(unittest.TestCase):
    def test_server_imports_its_own_modules_without_the_script_folder_on_the_path(self):
        # The Windows app ships an embeddable Python that does not add the script's folder to sys.path.
        # `python -I` behaves the same way, so the server must add its own folder before importing siblings.
        import subprocess
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server", "pyrodisplay.py")
        r = subprocess.run([sys.executable, "-I", script, "--help"], cwd=tempfile.gettempdir(),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("usage", r.stdout.lower())


class LogTests(unittest.TestCase):
    def test_keys_never_reach_the_log(self):
        import logging
        key = "0123456789ABCDEF0123456789abcdef"
        rec = logging.LogRecord("x", logging.ERROR, "f", 1, "request failed for key=%s", (key,), None)
        out = pd.RedactingFormatter("%(message)s").format(rec)
        self.assertNotIn(key, out)
        self.assertIn("[key]", out)

    def test_dump_stacks_lists_threads(self):
        self.assertIn("MainThread", pd.dump_stacks())


if __name__ == "__main__":
    unittest.main(verbosity=2)
