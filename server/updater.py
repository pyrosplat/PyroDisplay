"""Self-updater for PyroDisplay.

Checks GitHub (latest Release by default, or the main branch), downloads the
tarball, validates the new server code and swaps it in. The launcher script
(pyrodisplay-run.sh) rolls back automatically if the new version cannot start.
Standard library only.
"""
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

log = logging.getLogger("pyrodisplay.update")
UA = "PyroDisplay-Updater"
MAX_BYTES = 30 * 1024 * 1024


def read_version(app_dir):
    try:
        return (Path(app_dir) / "VERSION").read_text().strip() or "0"
    except OSError:
        return "0"


def version_tuple(value):
    return tuple(int(n) for n in re.findall(r"\d+", value or ""))


def is_newer(remote, local):
    return version_tuple(remote) > version_tuple(local)


def _get(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(MAX_BYTES)


def check_for_update(repo, channel, local_version):
    """Return {"version", "tarball"} when a newer build exists, else None."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo or ""):
        raise ValueError("invalid update_repo %r" % repo)
    if channel == "main":
        data = json.loads(_get("https://api.github.com/repos/%s/commits/main" % repo))
        remote = "main-" + data["sha"][:7]
        if remote == local_version:
            return None
        return {"version": remote, "tarball": "https://api.github.com/repos/%s/tarball/main" % repo}
    data = json.loads(_get("https://api.github.com/repos/%s/releases/latest" % repo))
    remote = data["tag_name"].lstrip("vV")
    if not is_newer(remote, local_version):
        return None
    return {"version": remote, "tarball": data["tarball_url"]}


def safe_extract(tar, dest):
    dest = Path(dest).resolve()
    for member in tar.getmembers():
        if member.issym() or member.islnk() or member.isdev():
            raise ValueError("unsafe archive member: %s" % member.name)
        target = (dest / member.name).resolve()
        if target != dest and dest not in target.parents:
            raise ValueError("archive member escapes target: %s" % member.name)
    try:
        tar.extractall(dest, filter="data")
    except TypeError:       # Python < 3.12 has no extraction filters
        tar.extractall(dest)


def validate(new_dir):
    """Compile the new code and run its --check self-test."""
    new_dir = Path(new_dir)
    main = new_dir / "pyrodisplay.py"
    if not main.is_file() or not (new_dir / "web" / "index.html").is_file():
        raise ValueError("update is missing server files")
    for py in new_dir.glob("*.py"):
        compile(py.read_text(encoding="utf-8"), str(py), "exec")   # raises SyntaxError, writes nothing
    result = subprocess.run([sys.executable, str(main), "--check"], capture_output=True,
                            text=True, timeout=30, cwd=str(new_dir))
    if result.returncode != 0:
        raise ValueError("self-test failed: %s" % (result.stdout + result.stderr)[-300:])


def apply_update(app_dir, tarball_url, version):
    """Download, validate and swap in a new build. Raises on any problem."""
    app_dir = Path(app_dir)
    parent = app_dir.parent
    tmp = Path(tempfile.mkdtemp(prefix="update-", dir=str(parent)))
    try:
        with tarfile.open(fileobj=io.BytesIO(_get(tarball_url, 60)), mode="r:gz") as tar:
            safe_extract(tar, tmp / "src")
        candidates = [p for p in (tmp / "src").glob("*/server") if (p / "pyrodisplay.py").is_file()]
        if len(candidates) != 1:
            raise ValueError("could not find server/ in the downloaded archive")
        new_dir = candidates[0]
        (new_dir / "VERSION").write_text(version + "\n")
        validate(new_dir)
        swap(app_dir, new_dir)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def swap(app_dir, new_dir):
    """Replace app_dir with new_dir, keeping the old one as <app>.prev."""
    app_dir, new_dir = Path(app_dir), Path(new_dir)
    prev = app_dir.with_name(app_dir.name + ".prev")
    pending = app_dir.with_name(app_dir.name + ".pending")
    staged = app_dir.with_name(app_dir.name + ".new")
    shutil.rmtree(staged, ignore_errors=True)
    shutil.move(str(new_dir), str(staged))          # may cross filesystems
    shutil.rmtree(prev, ignore_errors=True)
    os.replace(app_dir, prev)
    try:
        os.replace(staged, app_dir)
    except OSError:
        os.replace(prev, app_dir)                   # put the old build back
        raise
    pending.write_text("0")


def mark_healthy(app_dir):
    """Called once the new build has run cleanly: drop rollback material."""
    app_dir = Path(app_dir)
    pending = app_dir.with_name(app_dir.name + ".pending")
    if pending.exists():
        pending.unlink()
        shutil.rmtree(app_dir.with_name(app_dir.name + ".prev"), ignore_errors=True)
        log.info("update verified, running %s", read_version(app_dir))
