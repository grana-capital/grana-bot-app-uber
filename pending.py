"""Cards waiting for a tap."""
import contextlib
import fcntl
import json
import os
import time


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
