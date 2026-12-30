"""What the app needs from Grana Bot: chat messages, cards, the login browser and keeping the machine awake.
The route names and payload keys are the ones the Grana Bot router speaks."""
import contextlib
import fcntl
import json
import os
import time
import urllib.error
import urllib.request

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
    def create(self, user, mode):
        return post("navegador", {"acao": "criar", "modo": mode}, 100)

    def close(self, user, sid):
        return post("navegador", {"acao": "soltar", "id": sid}, 30)


class Pending:
    """Cards waiting for a tap, on disk: they survive a restart. pop() is atomic, also between the old and the new copy of
    the plugin during a reload."""

    def __init__(self, path: str):
        self.f = path

    @property
    @contextlib.contextmanager
    def lock(self):
        os.makedirs(os.path.dirname(self.f), exist_ok=True)
        with open(self.f + ".lock", "w") as t:
            fcntl.flock(t, fcntl.LOCK_EX)
            yield

    def _read(self) -> dict:
        try:
            with open(self.f, encoding="utf-8") as fh:
                d = json.load(fh)
            return {k: v for k, v in d.items() if time.time() - v["created"] < 3600}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def _write(self, d: dict) -> None:
        os.makedirs(os.path.dirname(self.f), exist_ok=True)
        fd = os.open(self.f + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(d, fh)
        os.replace(self.f + ".tmp", self.f)

    def get(self, k, default=None):
        with self.lock:
            return self._read().get(k, default)

    def __setitem__(self, k, v):
        with self.lock:
            self._write({**self._read(), k: v})

    def pop(self, k, default=None):
        with self.lock:
            d = self._read()
            v = d.pop(k, default)
            self._write(d)
            return v
