"""Gets the desktop app ready to build: copies the server and launcher into src-tauri/resources and
stamps server/VERSION into the app config. On Windows (or with --python-embed) it also downloads embeddable Python.

  python3 desktop/prepare.py [--python-embed]
"""
import json
import os
import re
import shutil
import sys
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RES = os.path.join(HERE, "src-tauri", "resources")
PY_VERSION = "3.12.8"


def main():
    version = open(os.path.join(ROOT, "server", "VERSION")).read().strip()
    if not re.match(r"^\d+\.\d+\.\d+$", version):
        sys.exit("server/VERSION must look like 2.0.0, got %r" % version)
    shutil.rmtree(RES, ignore_errors=True)
    os.makedirs(RES)
    shutil.copytree(os.path.join(ROOT, "server"), os.path.join(RES, "server"),
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(os.path.join(HERE, "runtime"), os.path.join(RES, "runtime"),
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    conf_path = os.path.join(HERE, "src-tauri", "tauri.conf.json")
    conf = json.load(open(conf_path))
    conf["version"] = version
    json.dump(conf, open(conf_path, "w"), indent=2)
    open(conf_path, "a").write("\n")
    cargo_path = os.path.join(HERE, "src-tauri", "Cargo.toml")
    cargo = open(cargo_path).read()
    cargo = re.sub(r'(?m)^version = "[^"]*"', 'version = "%s"' % version, cargo, count=1)
    open(cargo_path, "w").write(cargo)
    if "--python-embed" in sys.argv or sys.platform == "win32":
        url = "https://www.python.org/ftp/python/%s/python-%s-embed-amd64.zip" % (PY_VERSION, PY_VERSION)
        dest = os.path.join(RES, "python")
        os.makedirs(dest)
        zpath = os.path.join(RES, "python.zip")
        print("downloading", url)
        urllib.request.urlretrieve(url, zpath)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(dest)
        os.remove(zpath)
        for name in os.listdir(dest):               # let the server import its own sibling modules
            if name.endswith("._pth"):
                with open(os.path.join(dest, name), "a") as f:
                    f.write("\nimport site\n")
    print("prepared version", version)


if __name__ == "__main__":
    main()
