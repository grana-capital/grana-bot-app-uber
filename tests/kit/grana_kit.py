"""What Grana Bot offers to every app: `import grana_kit`. Contract in docs/apps-format.md.

post(route, body)   raw call to the router, as this machine
say(text, ...)      message in the chat, with an optional card, and on WhatsApp
keep_awake()        one heartbeat: the machine stays up for 1 min
Browser             live browser where the person signs in to a site
Store, write_private  small private JSON files in app-data/<id>/
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

HOME = os.environ.get("HERMES_HOME", "/data/home")
ROUTER = os.environ.get("ROUTER_PUB", "https://in.bot.grana.capital").rstrip("/")
TOKEN_FILE = os.environ.get("GRANA_MAQUINA_TOKEN_FILE", "/grana/maquina_token")


def post(route: str, body: dict, timeout: int = 60) -> tuple[int, dict]:
    with open(TOKEN_FILE) as f:
        tok = f.read().strip()
    req = urllib.request.Request(f"{ROUTER}/m/{route}", method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def say(text: str, *, card: dict | None = None, cid: str = "", whatsapp: bool = False) -> dict:
    """Post a message to the chat, with an optional card."""
    body = {"texto": text, "cid": cid, "whatsapp": whatsapp, **({"card": card} if card else {})}
    for _ in range(4):
        st, r = post("conversa", body)
        if st == 200:
            return r
        if st != 409:            # 409: the chat is busy answering
            break
        time.sleep(5)
    raise RuntimeError(f"conversa {st}")


def keep_awake() -> None:
    """One heartbeat: keeps the machine up for 1 min. Repeat it for longer."""
    with open(f"{HOME}/.keep-awake", "a"):
        pass
    os.utime(f"{HOME}/.keep-awake")


class Browser:
    """mode "login": the screen is not recorded and the session is not kept there."""

    def create(self, user, mode):
        return post("navegador", {"acao": "criar", "modo": mode}, 100)

    def close(self, user, sid):
        return post("navegador", {"acao": "soltar", "id": sid}, 30)


def write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


class Store:
    """A dict on disk. update() is atomic; a broken file raises instead of looking empty (it may hold the 24 h cap)."""

    def __init__(self, path: Path):
        self.path = Path(path)

    @contextlib.contextmanager
    def _lock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.path.with_name(self.path.name + ".lock"), "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def read(self) -> dict:
        try:
            d = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(d, dict):
            raise ValueError(self.path.name)
        return d

    def update(self, fn):
        """fn changes the dict in place; its return value is returned."""
        with self._lock():
            d = self.read()
            r = fn(d)
            write_private(self.path, json.dumps(d, ensure_ascii=False).encode())
            return r

    def pop(self, key):
        return self.update(lambda d: d.pop(key, None))

    def put(self, key, value) -> None:
        self.update(lambda d: d.__setitem__(key, value))

    def clear(self) -> None:
        with self._lock():
            self.path.unlink(missing_ok=True)
