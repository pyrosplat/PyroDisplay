"""Keeps the PyroDisplay server running (the desktop app starts this).

  python supervisor.py --base <data dir>

It runs <base>/app/pyrodisplay.py and restarts it when it exits, which is also how auto-updates take effect.
If a freshly updated build keeps failing to start, it rolls back to the previous build.
Exit code 77 from the server means "quit for good" (the app's Quit item), so it is not restarted.
Lives outside app/ so an update can replace app/ while this keeps running. Standard library only.
"""
import argparse
import os
import shutil
import subprocess
import sys
import time

QUIT_CODE = 77
MAX_FAILS = 3
LOG_LIMIT = 2 * 1024 * 1024


def prepare(app, log):
    """Run before every start. Counts starts of a just-updated build and rolls back after too many failures.
    Returns True when a rollback happened."""
    pending = app + ".pending"
    prev = app + ".prev"
    if not os.path.exists(pending):
        return False
    try:
        with open(pending) as f:
            n = int((f.readline() or "0").strip() or 0)
    except (OSError, ValueError):
        n = 0
    n += 1
    with open(pending, "w") as f:
        f.write(str(n))
    if n > MAX_FAILS and os.path.isdir(prev):
        log("new build failed to start %d times, rolling back" % (n - 1))
        shutil.rmtree(app + ".bad", ignore_errors=True)
        os.replace(app, app + ".bad")
        os.replace(prev, app)
        try:
            os.remove(pending)
        except OSError:
            pass
        return True
    return False


def make_logger(path):
    def log(msg):
        try:
            if os.path.exists(path) and os.path.getsize(path) > LOG_LIMIT:
                os.remove(path)
            with open(path, "a", encoding="utf-8") as f:
                f.write("%s supervisor: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
        except OSError:
            pass
    return log


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--once", action="store_true", help="run the server once and return its exit code (testing)")
    args = parser.parse_args(argv)
    base = os.path.abspath(args.base)
    app = os.path.join(base, "app")
    logfile = os.path.join(base, "pyrodisplay.log")
    log = make_logger(logfile)
    env = dict(os.environ, PYRODISPLAY_SUPERVISED="1", PYRODISPLAY_DATA_DIR=os.environ.get("PYRODISPLAY_DATA_DIR", base))
    flags = 0x08000000 if os.name == "nt" else 0           # no console window on Windows
    os.chdir(base)
    while True:
        prepare(app, log)
        started = time.time()
        try:
            if os.path.exists(logfile) and os.path.getsize(logfile) > LOG_LIMIT:
                os.remove(logfile)
            with open(logfile, "a", encoding="utf-8") as out:
                code = subprocess.call([args.python, "-u", os.path.join(app, "pyrodisplay.py")], stdout=out,
                                       stderr=subprocess.STDOUT, env=env, cwd=base, creationflags=flags)
        except OSError as exc:
            log("could not start the server: %s" % exc)
            code = 1
        if args.once:
            return code
        if code == QUIT_CODE:
            log("server quit on request")
            return 0
        log("server exited with code %s after %d s, restarting in 3 s" % (code, time.time() - started))
        time.sleep(3)


if __name__ == "__main__":
    sys.exit(main())
