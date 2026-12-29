"""Find PyroDisplay servers on the local network (UDP broadcast, standard library only).

A server answers a broadcast "PYRODISPLAY?" on UDP port 8766 with a small JSON line: its name, port and version.
Clients (the desktop app, the settings page) broadcast the question and collect the answers.
"""
import json
import socket
import threading

DISCOVERY_PORT = 8766
QUESTION = b"PYRODISPLAY?"


class Responder:
    """Answers discovery questions. info() returns {"name", "port", "version"} when asked."""

    def __init__(self, info, port=DISCOVERY_PORT, host=""):
        self.info, self.port, self.host = info, port, host
        self.sock = None

    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, self.port))          # raises OSError if the port is taken: the caller ignores that
        self.sock = sock
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def _loop(self):
        while True:
            try:
                data, addr = self.sock.recvfrom(256)
            except OSError:
                return
            if data.strip() != QUESTION:
                continue
            try:
                self.sock.sendto(json.dumps(self.info(), separators=(",", ":")).encode(), addr)
            except (OSError, ValueError, TypeError):
                pass

    def stop(self):
        try:
            if self.sock:
                self.sock.close()
        except OSError:
            pass


def discover(timeout=1.2, port=DISCOVERY_PORT, targets=("255.255.255.255",)):
    """Broadcast the question and return [{"name", "port", "version", "host"}] for every server that answers."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.25)
    found = {}
    try:
        for target in targets:
            try:
                sock.sendto(QUESTION, (target, port))
            except OSError:
                pass
        import time
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                info = json.loads(data.decode("utf-8", "replace"))
                name = str(info.get("name") or "PyroDisplay")[:40]
                found[(addr[0], int(info["port"]))] = {"name": name, "port": int(info["port"]),
                                                       "version": str(info.get("version") or "")[:20], "host": addr[0]}
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    finally:
        sock.close()
    return sorted(found.values(), key=lambda x: (x["name"].lower(), x["host"]))
