"""Peças do Grana Smart que o app usa: conversa, cartão, navegador de login e máquina acordada."""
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


def pedir(rota: str, corpo: dict, timeout: int = 60) -> tuple[int, dict]:
    with open(TOKEN_FILE) as f:
        tok = f.read().strip()
    req = urllib.request.Request(f"{ROUTER}/m/{rota}", method="POST", data=json.dumps(corpo).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def conversa(corpo: dict) -> dict:
    for tentativa in range(4):
        st, r = pedir("conversa", corpo)
        if st == 200:
            return r
        if st != 409:            # 409: a conversa está respondendo em outro lugar
            break
        time.sleep(5)
    raise RuntimeError(f"conversa {st}")


def manter_acordada() -> None:
    """Um batimento: segura a máquina ligada por 1 min. Quem precisa de mais repete."""
    with open(f"{HOME}/.keep-awake", "a"):
        pass
    os.utime(f"{HOME}/.keep-awake")


class Navegador:
    def criar(self, user, modo):
        return pedir("navegador", {"acao": "criar", "modo": modo}, 100)

    def fechar(self, user, sid):
        return pedir("navegador", {"acao": "soltar", "id": sid}, 30)


class Pendentes:
    """Cartões à espera do toque, em arquivo: sobrevivem ao reinício do motor. pop() é atômico, também entre
    a versão velha e a nova do plugin durante uma recarga."""

    def __init__(self, arquivo: str):
        self.f = arquivo

    @property
    @contextlib.contextmanager
    def lock(self):
        os.makedirs(os.path.dirname(self.f), exist_ok=True)
        with open(self.f + ".trava", "w") as t:
            fcntl.flock(t, fcntl.LOCK_EX)
            yield

    def _ler(self) -> dict:
        try:
            with open(self.f, encoding="utf-8") as fh:
                d = json.load(fh)
            return {k: v for k, v in d.items() if time.time() - v["criado"] < 3600}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def _gravar(self, d: dict) -> None:
        os.makedirs(os.path.dirname(self.f), exist_ok=True)
        fd = os.open(self.f + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(d, fh)
        os.replace(self.f + ".tmp", self.f)

    def get(self, k, padrao=None):
        with self.lock:
            return self._ler().get(k, padrao)

    def __setitem__(self, k, v):
        with self.lock:
            self._gravar({**self._ler(), k: v})

    def pop(self, k, padrao=None):
        with self.lock:
            d = self._ler()
            v = d.pop(k, padrao)
            self._gravar(d)
            return v
