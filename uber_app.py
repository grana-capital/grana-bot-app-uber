"""Uber app: session, quotes, cards, login and ride following, inside the user's machine.

The bot's tool only prepares the card; what calls or cancels the car is the person's tap (the `card` service).
That holds on the normal path: the bot's terminal runs as the same system user and can reach these files.
The library is uber-mcp (uber_mcp/ORIGIN.md).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path

from .uber_mcp.account import Account
from .uber_mcp.booking import Booking
from .uber_mcp.booking_ledger import Ledger
from .uber_mcp.config import Money, Settings
from .uber_mcp.errors import UberError
from .uber_mcp import places as PLACES
from .uber_mcp import rides as RIDES
from .uber_mcp import trips as TRIPS
from .uber_mcp.session import Session, clean_cookies, from_jar, to_jar
from .uber_mcp.state import StateStore
from .uber_mcp.uber import Transport, Uber as LibUber

RE_USER = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
CURRENCY = "BRL"
CARD_TTL = 600                      # a preview card lives 10 min, like the library's token
NODE = os.environ.get("UBER_NODE") or os.environ.get("PAINEL_NODE", "node")
LOGIN_JS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uber_login.mjs")
LOGIN_TIMEOUT = 900                   # 15 min for the person to sign in
TZ = "America/Sao_Paulo"
WATCH_MAX = 6 * 3600
PRICE_SLACK = 100                   # cents: a rise accepted without a new tap; the caps still apply
HEARTBEAT = 20                      # ~/.keep-awake lasts 60 s: two beats can be lost
APPEAR_WAIT = 200               # Uber may take about 3 min to show a new request

# What the person reads: the library speaks technical, this says what to do
FRIENDLY = {
    "session_expired": "A conexão com a Uber caiu. Abra Apps → Uber no Grana Smart e toque em Conectar a Uber.",
    "session_invalid": "A conexão com a Uber não vale mais. Abra Apps → Uber no Grana Smart e toque em Conectar a Uber.",
    "not_signed_in": "A conta da Uber não está conectada. Abra Apps → Uber no Grana Smart e toque em Conectar a Uber.",
    "connection_disconnected": "A conta da Uber foi desconectada. Abra Apps → Uber no Grana Smart e toque em Conectar a Uber.",
    "connection_required": "A conta da Uber não está conectada. Abra Apps → Uber no Grana Smart e toque em Conectar a Uber.",
    "account_not_connected": "A conta da Uber não está conectada. Abra Apps → Uber no Grana Smart e toque em Conectar a Uber.",
    "blocked": "A Uber bloqueou o acesso por um tempo. Mais tarde eu tento de novo.",
    "challenge": "A Uber pediu uma verificação (captcha). Abra Apps → Uber no Grana Smart e toque em Conectar a Uber.",
    "trip_active": "Você já tem uma corrida em andamento. Confira antes de pedir outra.",
    "booking_disabled": "Para pedir corrida preciso de um teto por corrida e por dia. Defina os dois em Apps → Uber.",
    "price_rose": "O preço subiu desde a prévia. Vou te mostrar o valor novo para você decidir de novo.",
    "confirm_invalid": "Esse pedido venceu ou já foi usado. Peça de novo que eu mostro o preço atual.",
    "request_unsettled": "O pedido anterior ainda não apareceu na Uber. Não peço outro: confiro a corrida primeiro.",
    "outcome_unknown": "Não sei se o carro foi chamado. Não repito o pedido: confiro no status da corrida.",
    "no_active_trip": "Não achei corrida em andamento.",
    "no_rides": "A Uber não mostrou carro para esse trajeto agora.",
    "option_not_found": "Não achei essa opção de carro. Veja as opções de novo.",
    "payment_not_found": "A Uber não listou a forma de pagamento. Confira no aplicativo da Uber.",
    "terms_changed": "A forma de pagamento mudou desde a prévia. Peço de novo.",
    "cancellation_terms_unavailable": "A Uber não mostrou a taxa de cancelamento agora; não cancelo sem saber.",
    "terminal_needed": "Esse aeroporto precisa do terminal: qual deles?",
    "read_only": "Este app está só lendo; não pede corrida.",
    "schema_changed": "A tela da Uber mudou e o app não entendeu. Avisei a equipe; não vale repetir agora.",
    "upstream_error": "A Uber não respondeu direito agora. Tento de novo em instantes.",
    "busy": "A Uber está limitando os pedidos. Tento em alguns minutos.",
    "internal_error": "Deu um erro aqui dentro; avisei a equipe.",
    "place_not_found": "A Uber não achou esse endereço. Mande a rua, o número e a cidade.",
    "budget_exhausted": "O app já fez consultas demais à Uber hoje. Amanhã volta ao normal.",
    "uber_refused": "A Uber não aceitou o pedido e nenhum carro foi chamado. Confira a conta no aplicativo da Uber.",
    "over_cap": "Esse preço passa do teto que você definiu.",
    "invalid_argument": "Falta alguma informação do pedido.",
    "connection_state_invalid": "O arquivo da conexão com a Uber está corrompido. Abra Apps → Uber no Grana Smart e toque em Conectar a Uber.",
    "booking_state_invalid": "O arquivo do app está corrompido. Não faço pedido até arrumar.",
}


def _brl(cents: int | None) -> str:
    if not isinstance(cents, int):
        return ""
    return "R$ " + f"{cents / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _to_cents(text: str) -> int | None:
    """'R$ 1.234,56' / 'US$ 12.30' / '12,30' -> cents."""
    m = re.search(r"(\d[\d.,]*)\s*$", (text or "").strip())
    if not m:
        return None
    raw = m.group(1).strip(".,")
    if "," in raw and "." in raw:      # 1.234,56 (comma wins) or 1,234.56 (dot wins)
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:                     # 12,30
        raw = raw.replace(".", "").replace(",", ".")
    else:                                  # 12.30, or 1.234 (thousands without cents)
        parts = raw.split(".")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3):
            raw = "".join(parts)
    try:
        return int(round(float(raw) * 100))
    except ValueError:
        return None


MONTHS = {"jan": 1, "fev": 2, "feb": 2, "mar": 3, "abr": 4, "apr": 4, "mai": 5, "may": 5, "jun": 6, "jul": 7,
         "ago": 8, "aug": 8, "set": 9, "sep": 9, "out": 10, "oct": 10, "nov": 11, "dez": 12, "dec": 12}


def _month_of(text: str) -> int | None:
    """The month in Uber's text ('Jan 1 • 9:00 AM', '1 de jan. • 09:00'), or None."""
    for word in re.split(r"[^0-9A-Za-zÀ-ÿ]+", (text or "").lower()):
        if word[:3] in MONTHS:
            return MONTHS[word[:3]]
    return None


def _friendly(exc: UberError) -> dict:
    """The error as the person reads it, with the code for the log."""
    code = exc.code
    text = FRIENDLY.get(code) or "A Uber não deixou concluir agora."
    out = {"error": code, "message": text, "retry": code in ("upstream_error", "busy")}
    if exc.extra:
        if code == "price_rose":
            new = (exc.extra.get("fresh_price") or {})
            out["new_price"] = _brl(new.get("cents"))
        if code == "terminal_needed":
            out["terminals"] = exc.extra.get("terminals")
        if code == "request_unsettled":
            out["wait_s"] = exc.extra.get("retry_after_s")
    return out


# "casa" and "trabalho" are the places saved in the Uber account; otherwise they would become a text search
SAVED = {"casa": ("casa", "home"), "minha casa": ("casa", "home"), "home": ("home", "casa"),
          "trabalho": ("trabalho", "work"), "meu trabalho": ("trabalho", "work"), "work": ("work", "trabalho")}


def _place(p: dict | None, said: str = "") -> str:
    """The address Uber understood, never just the nickname the person used."""
    p = p or {}
    parts = list(dict.fromkeys(x for x in (p.get("name"), p.get("address")) if x))
    return ", ".join(parts) or said


def _price(pr: dict | None) -> str:
    pr = pr or {}
    v = _brl(pr.get("cents")) or pr.get("display") or ""
    return {"range": f"até {v}", "fixed": v}.get(pr.get("kind"), f"cerca de {v}") if v else ""


def process_id() -> str:
    """This process's identity. Reloading plugins keeps the process; restarting changes it."""
    try:
        with open("/proc/sys/kernel/random/boot_id") as b, open("/proc/self/stat") as s:
            return f"{b.read().strip()}:{os.getpid()}:{s.read().rsplit(')', 1)[1].split()[19]}"
    except (OSError, IndexError):
        return str(os.getpid())


class Uber:
    """One service per user: encrypted session, caps, pending previews and the ride being followed."""

    def __init__(self, base: str | Path, *, log=None, notify=None, wake=None, pending=None, nav=None,
                 node: str | None = None, opener=None, pause=None, card=None, changed=None, key=None, limits=None) -> None:
        self.base = Path(base)
        self.log = log or (lambda **k: None)
        self.notify = notify              # notify(user, text, cid): posts to the chat (and WhatsApp)
        self.card = card              # card(user, pid, summary) -> id of the chat where the button is
        self.changed = changed                # changed(user, cid, pid, fields): stores the card's new state in the chat
        self.wake = wake            # wake(user): keeps the machine up during the ride
        self.pending = pending                  # single-use map with pop()/getitem/setitem; the caller owns the TTL
        self.nav = nav                    # Browser: opens the login browser
        self.node = node or NODE
        self.opener = opener              # tests only: a fake transport instead of the network
        self.pause = pause                # tests only: no wait between calls
        self._svcs: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()
        self._key_lock = threading.Lock()
        self._key: bytes | None = None
        self.key = key                # key() -> the 32 bytes that encrypt the session
        self.limits = limits                  # limits() -> {per_ride_c, per_day_c}: the install answers
        self._no_method: dict[str, float] = {}
        self._watches: dict[str, threading.Thread] = {}
        self._spending: dict[str, tuple[float, dict]] = {}

    # -- files ----------------------------------------------------------------------------------------
    def _folder(self, user: str) -> Path:
        if not RE_USER.match(user or ""):
            raise UberError("invalid_argument", "usuário inválido")
        d = self.base / user
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
        return d

    def _secret(self) -> bytes:
        """Session key (AES-GCM), from the environment or a 0600 file."""
        with self._key_lock:
            if self._key:
                return self._key
            if self.key:
                self._key = self.key()
                return self._key
            raw = (os.environ.get("UBER_CHAVE") or "").strip()
            if raw:
                import base64
                k = base64.b64decode(raw)
                if len(k) != 32:
                    raise RuntimeError("UBER_CHAVE precisa de 32 bytes em base64")
                self._key = k
                return k
            f = self.base / "key"
            if f.exists():
                k = f.read_bytes()
                if len(k) != 32:
                    raise RuntimeError(f"{f} não tem 32 bytes")
                self._key = k
                return k
            k = secrets.token_bytes(32)
            self.base.mkdir(parents=True, exist_ok=True)
            fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(k)
            self.log(event="uber_key_created")
            self._key = k
            return k

    def _limits(self, user: str) -> dict:
        if self.limits:
            return self.limits()
        try:
            d = json.loads((self._folder(user) / "limits.json").read_text("utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_limits(self, user: str, per_ride_c: int | None, per_day_c: int | None) -> dict:
        for v in (per_ride_c, per_day_c):
            if v is not None and (not isinstance(v, int) or v <= 0 or v > 500_000):
                raise UberError("invalid_argument", "teto inválido")
        if (per_ride_c is None) != (per_day_c is None):
            raise UberError("invalid_argument", "os dois tetos juntos ou nenhum")
        if per_ride_c and per_day_c and per_ride_c > per_day_c:
            raise UberError("invalid_argument", "o teto da corrida não pode passar o de 24 h")
        limits = {"per_ride_c": per_ride_c, "per_day_c": per_day_c, "currency": CURRENCY}
        d = self._folder(user)
        tmp = d / "limits.json.tmp"
        tmp.write_text(json.dumps(limits), "utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, d / "limits.json")
        with self._lock:
            self._svcs.pop(user, None)   # the service reloads the caps
        self.log(event="uber_limits", user=user, per_ride=per_ride_c, per_day=per_day_c)
        return limits

    # -- service --------------------------------------------------------------------------------------
    def _service(self, user: str):
        with self._lock:
            limits = self._limits(user)
            found = self._svcs.get(user)
            if found and found[0] == limits:
                return found[1]
            d = self._folder(user)
            cap_ride, cap_day = limits.get("per_ride_c"), limits.get("per_day_c")
            st = Settings(
                state_dir=d,
                daily_budget=4000,   # following a 3 h ride every 20 s already takes 540
                session_key=self._secret(),
                max_fare=Money(CURRENCY, cap_ride) if isinstance(cap_ride, int) else None,
                max_fare_24h=Money(CURRENCY, cap_day) if isinstance(cap_day, int) else None,
                person_confirms=True,
            )
            sess = Session(d / "session.json", key=st.session_key)
            extra = {"opener": self.opener} if self.opener else {}
            if self.pause:
                extra["sleep"] = self.pause
            transport = Transport(StateStore(d, budget=st.daily_budget), **extra)
            ub = LibUber(transport, sess)
            ub.renewer = lambda until=None, ub=ub: self._renew(user, ub, until)
            places, account, ledger = PLACES.Places(ub), Account(ub), Ledger(d)
            account.unlisted = lambda u, ub=ub, d=d: self._hidden_method(ub, d, u)
            svc = {
                "dir": d, "settings": st, "session": sess, "uber": ub,
                "places": places, "account": account, "ledger": ledger,
                "booking": Booking(ub, places, account, ledger, st),
            }
            svc["booking"].price_slack = PRICE_SLACK
            self._svcs[user] = (limits, svc)
            return svc

    def _hidden_method(self, ub, folder: Path, u: dict) -> dict | None:
        """A default method Uber does not list (e.g. NuPay): its name comes from the receipt of a ride paid with it."""
        fid, account = u.get("lastSelectedPaymentProfileUuid"), u.get("uuid")
        personal = next((p for p in u.get("profiles") or [] if isinstance(p, dict) and p.get("type") == "Personal"), {})
        if not fid or not account or personal.get("defaultPaymentProfileUuid") != fid:
            return None
        f = folder / "payment.json"
        try:
            g = json.loads(f.read_text("utf-8"))
            if g["account"] == account and g["id"] == fid and g["name"]:
                return {"id": fid, "name": g["name"]}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if time.time() - self._no_method.get(account + fid, 0) < 600:
            return None
        try:
            for a in (TRIPS.trips(ub, 20, None, False, TZ).get("past") or [])[:10]:
                if not a.get("id"):
                    continue
                ride = (ub.graphql("GetTrip", {"tripUUID": a["id"]}).get("getTrip") or {}).get("trip") or {}
                if ride.get("paymentProfileUUID") != fid:
                    continue
                names = {str(p.get("method") or "").strip() for p in TRIPS.receipt(ub, a["id"]).get("payments") or []}
                if len(names) == 1 and (name := names.pop()):   # a receipt with two methods does not say which is which
                    tmp = f.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"account": account, "id": fid, "name": name}), "utf-8")
                    os.chmod(tmp, 0o600)
                    os.replace(tmp, f)
                    return {"id": fid, "name": name}
        except UberError as e:
            if e.code in ("session_expired", "blocked"):
                raise
            self.log(event="uber_method_error", reason=e.code)
            return None
        self._no_method[account + fid] = time.time()
        return None

    def _renew(self, user: str, ub, until):
        """Asks Uber's sign-in site for fresh cookies, as its own pages do. Never through the model."""
        try:
            r = ub.renew(until)
            self.log(event="uber_renew", user=user, r=r)
            return r
        except UberError as e:
            self.log(event="uber_renew_error", user=user, reason=e.code)
            return "failed"

    # -- state ----------------------------------------------------------------------------------------
    def state(self, user: str) -> dict:
        try:
            svc = self._service(user)
            st = svc["session"].status()
        except UberError as e:
            return {"connected": False, "error": _friendly(e)}
        limits = self._limits(user)
        account = svc["session"].account or {}
        return {
            "connected": st.get("state") in ("live", "unverified") and bool(account.get("uuid")),
            "state": st.get("state"),
            "account": {"name": account.get("name") or "", "id": account.get("uuid") or ""} if account else None,
            "since": st.get("saved_at"),
            "per_ride": _brl(limits.get("per_ride_c")),
            "per_day": _brl(limits.get("per_day_c")),
            "can_request": bool(limits.get("per_ride_c") and limits.get("per_day_c"))
            and st.get("state") in ("live", "unverified"),
        }

    # -- login ----------------------------------------------------------------------------------------
    def connect(self, user: str) -> tuple[int, dict]:
        """Opens a browser just for this login ("login" mode: no recording and no profile)."""
        if self.nav is None:
            return 503, {"error": "sem navegador aqui"}
        with self._lock:
            job = self._read_login(user)
            if job.get("state") == "open":
                return 200, {"state": "open", "sid": job["sid"]}
        st, d = self.nav.create(user, "login")
        if st != 200:
            return st, {"error": "Não consegui abrir o navegador agora. Tente de novo em instantes."}
        sid = d["id"]
        job = {"state": "open", "sid": sid, "started": time.time()}
        self._save_login(user, job)
        threading.Thread(target=self._run_login, args=(user, d["cdp_url"], job), daemon=True).start()
        self.log(event="uber_login_open", user=user, id=sid)
        return 200, {"state": "open", "sid": sid}

    def _run_login(self, user: str, cdp: str, job: dict) -> None:
        with self._awake(user, LOGIN_TIMEOUT + 90):
            self._do_login(user, cdp, job)

    def _do_login(self, user: str, cdp: str, job: dict) -> None:
        try:
            p = subprocess.run([self.node, LOGIN_JS], input=json.dumps({"cdp": cdp, "timeout_s": LOGIN_TIMEOUT}),
                               capture_output=True, text=True, timeout=LOGIN_TIMEOUT + 60)
            end = {}
            for line in (p.stdout or "").splitlines():
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("state") in ("session", "failed"):
                    end = d
            if end.get("state") == "session":
                self._save_session(user, self._prove(user, end), job)
            else:
                job.update(state="failed", reason=end.get("reason") or "no_output")
                self.log(event="uber_login_failed", user=user, reason=job["reason"])
        except Exception as e:      # never the error text: it may carry the browser address
            job.update(state="failed", reason="node")
            self.log(event="uber_login_failed", user=user, reason="node", error=type(e).__name__)
        finally:
            if self._read_login(user).get("sid") == job.get("sid"):   # disconnected or another login meanwhile: do not bring it back
                self._save_login(user, job)
            if self.nav is not None and job.get("sid"):
                try:
                    self.nav.close(user, job["sid"])
                except Exception as e:
                    self.log(event="uber_login_close_error", user=user, reason=type(e).__name__)

    def _prove(self, user: str, d: dict) -> dict:
        """Reads the account at riders.uber.com and the status at m.uber.com with these cookies. Only that counts as connected."""
        ub, proofs, account = self._service(user)["uber"], {}, {}
        jar = to_jar(clean_cookies(d.get("cookies") or []))

        def read(op, var, where):
            url, body, headers = ub._request(op, where, var, d.get("ua") or "")
            try:
                http, text = ub.transport.post(jar, url, body, headers)
                r = json.loads(text) if http == 200 else {}
            except (UberError, ValueError):
                return {}
            return r.get("data") or {} if isinstance(r, dict) and not r.get("errors") else {}
        u = read("CurrentUserRidersWeb", {"includeDelegateProfiles": False, "includeUserMemberships": False},
                "riders").get("currentUser") or {}
        if u.get("uuid"):
            proofs["riders"], account = True, {"uuid": u["uuid"], "name": str(u.get("firstName") or "")}
        if (read("GetStatus", {"latitude": 0, "longitude": 0}, "rides").get("status") or {}).get("clientStatus"):
            proofs["m"] = True
        return {"ua": d.get("ua"), "cookies": from_jar(jar), "account": account, "proofs": proofs}

    def _save_session(self, user: str, d: dict, job: dict) -> None:
        account = d.get("account") or {}
        uuid, name = account.get("uuid"), account.get("name") or ""
        proofs = d.get("proofs") or {}
        if not uuid or not (proofs.get("m") and proofs.get("riders")):
            job.update(state="failed", reason="account")
            self.log(event="uber_login_failed", user=user, reason="account", proofs=sorted(proofs))
            return
        try:
            svc = self._service(user)
            svc["session"].write({"uuid": uuid, "name": name[:40]}, d.get("ua") or "", d.get("cookies") or [])
        except UberError as e:
            job.update(state="failed", reason=e.code)
            self.log(event="uber_login_failed", user=user, reason=e.code)
            return
        job.update(state="ready", account={"name": name, "id": uuid})
        self.log(event="uber_login_ok", user=user)

    def _save_login(self, user: str, job: dict) -> None:
        f = self._folder(user) / "login.json"
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps({**job, "process": process_id()}), "utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, f)

    def _read_login(self, user: str) -> dict:
        try:
            job = json.loads((self._folder(user) / "login.json").read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        if job.get("state") == "open" and (job.get("process") != process_id() or time.time() - job["started"] > LOGIN_TIMEOUT + 90):
            return {**job, "state": "failed", "reason": "timeout"}   # whoever was waiting for this login is gone
        return job

    def login_state(self, user: str) -> dict:
        job = self._read_login(user)
        out = {"state": job.get("state", "idle"), "sid": job.get("sid")}
        if job.get("state") == "ready":
            out["account"] = job.get("account") or {}
        if job.get("reason"):
            out["reason"] = {"timeout": "o tempo para entrar acabou", "account": "não consegui confirmar a conta nos dois sites da Uber",
                             "node": "o navegador do login não abriu"}.get(job["reason"], "não deu para entrar")
        return out

    def leave_warning(self, user: str) -> str:
        """What the person must know before disconnecting or removing the app. From disk: it works with Uber down."""
        if not (self._folder(user) / "watch.json").exists():
            return ""
        return "Há uma corrida em andamento. Se você desconectar ou remover, o Grana Smart para de acompanhar e de avisar. " \
               "Isso não cancela a corrida: siga ou cancele pelo app da Uber."

    def disconnect(self, user: str) -> dict:
        """Deletes the session. The order log (booking.json) stays: otherwise reconnecting would reset the 24 h cap."""
        with self._lock:
            self._svcs.pop(user, None)
            self._spending.pop(user, None)
        d = self._folder(user)
        for f in ("session.json", "connection.json", "connection-initialized", "watch.json", "payment.json", "login.json"):
            (d / f).unlink(missing_ok=True)
        self.log(event="uber_disconnected", user=user)
        return {"connected": False}

    # -- quote ----------------------------------------------------------------------------------------
    def _require_open(self, svc) -> None:
        svc["session"].connection.require_active()
        if svc["session"].status().get("state") not in ("live", "unverified"):
            # "unverified": session just saved, proven by its first call; the other states prove it is over
            raise UberError("not_signed_in")

    def _saved(self, svc, text: str) -> str:
        """Turns "casa"/"trabalho" into the saved place's name; with none, refuses instead of guessing."""
        names = SAVED.get((text or "").strip().casefold())
        if not names:
            return text
        for n in names:
            if svc["places"]._match_saved(n):
                return n
        raise UberError("place_not_found", extra={"saved": text})

    def _payment(self, svc, asked: str = "") -> tuple[str | None, dict | None]:
        """(payment method id, error). The library would take the first when the default is missing; here we stop and say so."""
        methods = svc["account"].payment_methods()
        names = [f["name"] for f in methods if f.get("name")]
        if asked:
            matches = [f for f in methods if (f["name"] or "").strip().casefold() == asked.strip().casefold()]
            if len(matches) == 1:
                return matches[0]["id"], None
            text = "A Uber não listou essa forma de pagamento."
        else:
            default = next((f for f in methods if f.get("selected")), None)
            if default:
                return default["id"], None
            text = "O site da Uber não mostra a sua forma de pagamento padrão. Não troquei por outra."
        return None, {"error": "payment_undefined", "message": text + (
            " Escolha uma destas: " + ", ".join(names) + "." if names else " Confira no aplicativo da Uber."), "methods": names}

    def options(self, user: str, pickup: str, dropoff: str, payment: str = "") -> dict:
        svc = self._service(user)
        try:
            self._require_open(svc)
            o, d = self._saved(svc, pickup), self._saved(svc, dropoff)
            start, _, end = svc["places"].resolve_way(o, [], d)
            Booking._terminals_named({"pickup": o, "dropoff": d}, {"pickup": start, "dropoff": end})
            method, error = self._payment(svc, payment)
            if error:
                return {"error": error}
            pay = svc["account"].payment(method)
            raw = svc["uber"].graphql("Products", RIDES.products_variables(start["raw"], end["raw"], pay))
            found_options = RIDES.options(raw, time.time())
        except UberError as e:
            return {"error": _friendly(e)}
        listing = [{"id": x.get("id"), "name": x.get("name") or "", "price": _price(x.get("price")),
                  "cents": (x.get("price") or {}).get("cents"), "pickup_in_min": x.get("pickup_in_min"),
                  "seats": x.get("seats")} for x in found_options if not x.get("reserve_only")][:8]
        return {"pickup": _place(PLACES.view(start["raw"]), pickup), "dropoff": _place(PLACES.view(end["raw"]), dropoff),
                "payment": pay["method"]["name"], "options": listing}

    # -- cards: preview, confirmation and cancellation ------------------------------------------------
    def _post_card(self, user: str, kind: str, token: str, summary: dict, args: dict, cid=None) -> tuple[str, dict]:
        pid = secrets.token_urlsafe(12)
        summary = {"kind": kind, "ts": round(time.time()), **summary}
        if cid is None and self.card:
            cid = self.card(user, pid, summary)
        self.pending[pid] = {"user": user, "kind": kind, "token": token, "args": args, "created": time.time(), "cid": cid or "", "summary": summary}
        self.log(event="uber_card", user=user, kind=kind, price=summary.get("price_c"))
        return pid, summary

    @staticmethod
    def _summary(p: dict) -> dict:
        c = p.get("ride") or {}
        pr = c.get("price") or {}
        return {"pickup": _place(p.get("pickup")), "dropoff": _place(p.get("dropoff")), "option": c.get("name") or "",
                "price": _price(pr), "price_c": pr.get("cents"), "is_range": pr.get("kind") == "range",
                "payment": p.get("payment") or "", "wait_min": c.get("pickup_in_min")}

    def request(self, user: str, pickup: str, dropoff: str, option: str = "", payment: str = "") -> dict:
        """Preview only. Never calls the car: there is no confirm here."""
        svc = self._service(user)
        try:
            self._require_open(svc)
            o, d = self._saved(svc, pickup), self._saved(svc, dropoff)
            method, error = self._payment(svc, payment)
            if error:
                return {"error": error}
            p = svc["booking"].request(o, d, option, method, confirm=None)
        except UberError as e:
            return {"error": _friendly(e)}
        _, summary = self._post_card(user, "rq", p["confirm_token"], self._summary(p),
                                     {"pickup": o, "dropoff": d, "option": option, "payment": method})
        # the card id is not returned to the bot: the button is what confirms
        return {"preview": True, "card": summary, "expires_s": CARD_TTL,
                "notice": "Nenhum carro foi chamado. O cartão está na conversa do app: só o toque da pessoa chama o carro."}

    @staticmethod
    def _fee(p: dict) -> str:
        info = p.get("cancellation") or {}
        fee = info.get("fee")
        c = _to_cents(fee) if isinstance(fee, str) else None
        return ("Sem taxa de cancelamento" if fee is False or c == 0 else "Taxa de cancelamento: " + _brl(c) if c
                else "A Uber vai cobrar uma taxa, mas não informou o valor" if fee is True
                else f"Taxa informada pela Uber: {fee}")

    def cancel(self, user: str) -> dict:
        """Shows the fee and posts the card. The person's tap is what cancels."""
        svc = self._service(user)
        try:
            self._require_open(svc)
            p = svc["booking"].cancel(None)
        except UberError as e:
            return {"error": _friendly(e)}
        _, summary = self._post_card(user, "cx", p["confirm_token"], {"fee": self._fee(p)}, {})
        return {"preview": True, "card": summary, "expires_s": CARD_TTL,
                "notice": "Nada foi cancelado. O cartão com a taxa está na conversa do app: só o toque da pessoa cancela."}

    def _mark(self, user: str, item: dict, pid: str, **fields) -> None:
        if self.changed and item.get("cid"):
            try:
                self.changed(user, item["cid"], pid, fields)
            except Exception as e:
                self.log(event="uber_card_state_error", user=user, reason=type(e).__name__)

    def confirm(self, user: str, pid: str) -> dict:
        """The ONLY door that calls or cancels the car. Comes from the person's tap in the logged-in app, never from the model."""
        expired = {"state": "expired", "error": {"error": "confirm_invalid", "message": FRIENDLY["confirm_invalid"]}}
        item = self.pending.get(pid) if pid else None
        if not item or item.get("user") != user:      # one person's card is not consumed by another's tap
            return expired
        item = self.pending.pop(pid, None)               # atomic: of two simultaneous taps, only one gets through
        if not item:
            return expired
        if time.time() - item["created"] > CARD_TTL:
            self._mark(user, item, pid, state="expired")
            return expired
        svc, a, requesting = self._service(user), item["args"], item["kind"] == "rq"
        try:
            r = (svc["booking"].request(a["pickup"], a["dropoff"], a["option"], a["payment"], confirm=item["token"])
                 if requesting else svc["booking"].cancel(item["token"]))
        except UberError as e:
            self.log(event="uber_confirm_error", user=user, kind=item["kind"], reason=e.code)
            error = _friendly(e)
            preview = (e.extra or {}).get("preview") if e.code == "price_rose" else None
            if preview:                                # price rose: the old card dies and a new one asks again
                new, summary = self._post_card(user, "rq", preview["confirm_token"], self._summary(preview), a, cid=item["cid"])
                summary["rose"] = True
                self._mark(user, item, pid, new={"pid": new, **summary})
                return {"state": "rose", "error": error, "new": {"pid": new, **summary}}
            if e.code == "terms_changed" and not requesting:   # the fee changed: show the new one and ask again
                try:
                    p = svc["booking"].cancel(None)
                    new, summary = self._post_card(user, "cx", p["confirm_token"], {"fee": self._fee(p)}, {}, cid=item["cid"])
                    summary["rose"] = True
                    self._mark(user, item, pid, new={"pid": new, **summary})
                    return {"state": "rose", "error": error, "new": {"pid": new, **summary}}
                except UberError as e2:
                    e, error = e2, _friendly(e2)
            if not requesting and e.code != "outcome_unknown":
                error["message"] = "A corrida NÃO foi cancelada. Cancele pelo aplicativo da Uber ou peça de novo aqui."
            state = "uncertain" if e.code in ("outcome_unknown", "request_unsettled") else "failed"
            if e.code == "outcome_unknown" and requesting:  # the car may be coming: follow it, never repeat the request
                self._start_watch(user, None, item["cid"])
            if e.code == "outcome_unknown" and not requesting:
                error["message"] = "Não sei se a Uber cancelou. Não repito: confira a corrida no aplicativo da Uber."
            self._mark(user, item, pid, state=state, reason=error["message"])
            return {"state": state, "error": error}
        state = "done" if requesting else "cancelled"
        self.log(event="uber_ride" if requesting else "uber_cancelled", user=user, trip=r.get("trip_id"))
        notice = ("A Uber quer que você confirme o pagamento no aplicativo dela. Sem isso o carro pode não vir."
                 if r.get("payment_check") else "")
        paid = ((r.get("ride") or {}).get("price") or {}).get("cents")
        seen = (item.get("summary") or {}).get("price_c")
        if requesting and isinstance(paid, int) and isinstance(seen, int) and paid > seen:
            notice = f"O preço ficou em {_brl(paid)}. {notice}".strip()
        self._mark(user, item, pid, state=state, reason=notice)
        if requesting:
            self._wake(user)
            self._start_watch(user, r.get("trip_id"), item["cid"])
        return {"ok": True, "state": state, "reason": notice, "trip_id": r.get("trip_id"), "ride": r.get("ride")}

    def decline(self, user: str, pid: str) -> dict:
        item = self.pending.get(pid) if pid else None
        if not item or item.get("user") != user or not self.pending.pop(pid, None):
            return {"ok": True, "state": "expired"}
        try:
            self._service(user)["booking"].decline(item["kind"], item["token"])
        except UberError:
            pass
        state = "declined" if item["kind"] == "rq" else "kept"
        self._mark(user, item, pid, state=state)
        return {"ok": True, "state": state}

    # -- ride and spending ----------------------------------------------------------------------------
    def ride(self, user: str) -> dict:
        svc = self._service(user)
        try:
            self._require_open(svc)
            st = svc["uber"].graphql("GetStatus", {"latitude": 0, "longitude": 0})
        except UberError as e:
            return {"error": _friendly(e)}
        v = RIDES.status_view(st.get("status") or {}, partial=bool(st.get("_partial")))
        out = {"active": v.get("active")}
        if v.get("trip"):
            out["ride"] = self._ride_view(v["trip"])
            self._wake(user)
        return out

    @staticmethod
    def _ride_view(t: dict) -> dict:
        """The ride in Portuguese: Uber's ready-made texts come in English."""
        pickup_eta, trip_eta = t.get("pickup_arrival") or {}, t.get("destination_arrival") or {}
        d, c = t.get("driver") or {}, t.get("vehicle") or {}
        name = {"finding_driver": "Procurando motorista", "on_the_way": "Motorista a caminho", "arriving": "Carro chegando",
                "arrived": "Carro na porta", "picked_up": "Em viagem", "not_started": "Agendada"}
        eta = ""
        if pickup_eta.get("eta_minutes") is not None:
            eta = f"chega em {round(pickup_eta['eta_minutes'])} min"
        elif trip_eta.get("eta_seconds") is not None:
            eta = f"{max(1, round(trip_eta['eta_seconds'] / 60))} min até o destino"
        return {"id": t.get("id"), "phase": pickup_eta.get("state"), "status": name.get(pickup_eta.get("state"), "Em andamento"),
                "driver": d.get("name") or "", "rating": str(d.get("rating") or "").replace(".", ","), "vehicle": c.get("description") or "",
                "plate": c.get("plate") or "", "pin": t.get("pin") or "", "eta": eta,
                "price": _brl(_to_cents(t.get("fare") or "")), "min": pickup_eta.get("eta_minutes")}

    def spending(self, user: str) -> dict:
        cache = self._spending.get(user)
        if cache and time.time() - cache[0] < 600:
            return cache[1]
        svc = self._service(user)
        total, items, missing, cursor, done = 0, [], 0, None, False
        try:
            self._require_open(svc)
            for _ in range(5):                        # newest first; stops at the first one from another month
                hist = TRIPS.trips(svc["uber"], 20, cursor, False, TZ)
                for a in hist.get("past") or []:
                    when = str(a.get("when") or "")
                    m = _month_of(when)
                    if m is not None and m != time.localtime().tm_mon:
                        done = True
                        break
                    val = _to_cents(a.get("fare") or "")
                    if val is None and a.get("id"):
                        try:
                            rec = TRIPS.receipt(svc["uber"], a["id"])
                            val = _to_cents(rec.get("total") or "") if rec.get("available") else None
                        except UberError:
                            pass
                    missing += val is None
                    total += val or 0
                    items.append({"id": a.get("id"), "when": when, "title": a.get("to") or "", "value": _brl(val)})
                cursor = hist.get("next_cursor")
                if done or not cursor:
                    done = True
                    break
        except UberError as e:
            return {"error": _friendly(e)}
        out = {"month": time.strftime("%Y-%m"), "total": _brl(total), "total_c": total, "rides": items}
        if missing or not done:
            out["incomplete"] = True                  # the page warns that the total may be higher
        self._spending[user] = (time.time(), out)
        return out

    # -- following the ride ---------------------------------------------------------------------------
    def _wake(self, user: str) -> None:
        if self.wake:
            try:
                self.wake(user)
            except Exception:
                pass

    @contextlib.contextmanager
    def _awake(self, user: str, limit: float):
        """Renews the keep-awake every HEARTBEAT s while the block runs, for at most `limit` s."""
        end, until = threading.Event(), time.time() + limit

        def beat():
            while time.time() < until:
                self._wake(user)
                if end.wait(HEARTBEAT):
                    return
        threading.Thread(target=beat, daemon=True).start()
        try:
            yield
        finally:
            end.set()

    def _start_watch(self, user: str, trip_id: str | None, cid: str = "", memory: dict | None = None, interval: float = 20) -> None:
        with self._lock:
            if user in self._watches:
                return
            m = {**(memory or {"trip": trip_id, "cid": cid, "started": time.time()}), "owner": secrets.token_hex(6)}
            t = threading.Thread(target=self._watch, args=(user, m, interval), daemon=True)
            self._watches[user] = t
        self._save_watch(user, m)
        t.start()

    def _save_watch(self, user: str, m: dict | None) -> None:
        f = self._folder(user) / "watch.json"
        if m is None:
            f.unlink(missing_ok=True)
            return
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(m), "utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, f)

    def _is_owner(self, user: str, m: dict) -> bool:
        try:
            return json.loads((self._folder(user) / "watch.json").read_text("utf-8")).get("owner") == m["owner"]
        except (OSError, ValueError):
            return False

    def resume(self) -> int:
        """The engine restarted mid-ride: picks up where it stopped, without repeating notices."""
        n = 0
        for f in self.base.glob("*/watch.json") if self.base.is_dir() else []:
            try:
                m = json.loads(f.read_text("utf-8"))
                if time.time() - m["started"] < WATCH_MAX:
                    self._start_watch(f.parent.name, m.get("trip"), memory=m)
                    n += 1
                else:
                    f.unlink()
            except (OSError, ValueError, KeyError, TypeError):
                self.log(event="uber_resume_error", user=f.parent.name)
        return n

    def _news(self, m: dict, f: dict) -> list:
        """What changed and the person should know. Each thing is said once; a wobbling ETA is not news."""
        news, who = [], f"{f['driver']}|{f['plate']}"
        details = " · ".join(x for x in (f["driver"] + (f" ({f['rating']}★)" if f["rating"] else ""), f["vehicle"],
                                          "placa " + f["plate"] if f["plate"] else "",
                                          "PIN " + f["pin"] if f["pin"] else "", f["eta"]) if x)
        if f["driver"] and who != m.get("who"):
            news.append(("Mudou o motorista. Agora é " if m.get("had") else "Motorista a caminho: ") + details)
            m.update(who=who, had=True, pin=f["pin"], near=False, at_door=False)
        elif not f["driver"] and m.get("who") and f["phase"] == "finding_driver":
            news.append("O motorista desistiu. A Uber já está procurando outro na mesma corrida; não precisa pedir de novo.")
            m.update(who="", near=False, at_door=False)
        elif f["pin"] and f["pin"] != m.get("pin"):
            news.append(f"PIN da corrida: {f['pin']}")
            m["pin"] = f["pin"]
        plate = f" Placa {f['plate']}." if f["plate"] else ""
        pin = f" PIN {f['pin']}." if f["pin"] else ""
        if f["phase"] == "arrived" and not m.get("at_door"):
            news.append(f"O carro está na porta.{plate}{pin}")
            m.update(at_door=True, near=True)
        elif f["driver"] and not m.get("near") and (f["phase"] == "arriving" or (f["min"] is not None and f["min"] <= 2)):
            news.append(f"O carro está perto.{plate}{pin}")
            m["near"] = True
        return news

    def _watch(self, user: str, m: dict, interval: float) -> None:
        with self._awake(user, WATCH_MAX + 600):
            self._follow(user, m, interval)

    def _follow(self, user: str, m: dict, interval: float) -> None:
        empty, done = 0, True
        try:
            while time.time() - m["started"] < WATCH_MAX:
                if not self._is_owner(user, m):       # plugin reloaded (another copy took over) or account disconnected
                    done = False
                    return
                self._wake(user)
                try:
                    svc = self._service(user)
                    self._require_open(svc)
                    st = svc["uber"].graphql("GetStatus", {"latitude": 0, "longitude": 0})
                    v = RIDES.status_view(st.get("status") or {}, partial=bool(st.get("_partial")))
                except UberError as e:
                    self.log(event="uber_watch_error", user=user, reason=e.code)
                    if e.code in ("session_expired", "session_invalid", "not_signed_in", "connection_disconnected"):
                        self._tell(user, "Perdi o acesso à sua conta da Uber e parei de acompanhar. "
                                          "Se há corrida, siga pelo aplicativo da Uber.", m)
                        return
                    if not m.get("blind") and e.code in ("blocked", "budget_exhausted"):
                        m["blind"] = True
                        self._tell(user, "A Uber parou de responder ao app. Siga a corrida pelo aplicativo dela; "
                                          "eu continuo tentando.", m)
                    time.sleep(interval * 3)
                    continue
                except Exception as e:                # an unexpected error in one read does not end the following
                    self.log(event="uber_watch_error", user=user, reason=type(e).__name__)
                    time.sleep(interval * 3)
                    continue
                t = v.get("trip")
                if t:
                    empty = 0
                    m["seen"], m["trip"] = True, t.get("id") or m.get("trip")
                    before = json.dumps(m, sort_keys=True)
                    for text in self._news(m, self._ride_view(t)):
                        self._tell(user, text, m)
                    if json.dumps(m, sort_keys=True) != before:
                        self._save_watch(user, m)
                elif v.get("active") is False:
                    empty += 1                       # a single empty read does not prove it ended
                    if empty >= 2 and (m.get("seen") or time.time() - m["started"] > APPEAR_WAIT):
                        self._tell(user, self._ending(user, svc, m), m)
                        return
                time.sleep(interval)
            self._tell(user, "Parei de acompanhar a corrida, que já passa de 6 horas.", m)
        except Exception as e:
            done = False                            # stays on disk: the next start resumes it
            self.log(event="uber_watch_crashed", user=user, reason=type(e).__name__)
        finally:
            if done:
                self._save_watch(user, None)
            with self._lock:
                self._watches.pop(user, None)
            self.log(event="uber_watch_end", user=user)

    def _ending(self, user: str, svc, m: dict) -> str:
        self._spending.pop(user, None)
        if not m.get("seen"):
            return "A Uber não mostra nenhuma corrida na sua conta. Confira no aplicativo dela antes de pedir outra."
        status, value = "", ""
        try:
            status = str(TRIPS.trip(svc["uber"], m["trip"], TZ).get("status") or "").upper()
        except UberError:
            pass
        for attempt in range(4):                    # the receipt takes a while
            try:
                r = TRIPS.receipt(svc["uber"], m["trip"])
                if r.get("available"):
                    c = _to_cents(r["total"])
                    value = _brl(c) if c is not None else r["total"]
                    break
            except UberError:
                pass
            (self.pause or time.sleep)(15)
        cancelled = "CANCEL" in status
        base = "A corrida foi cancelada." if cancelled else "A corrida terminou."
        if value:
            return f"{base} {'Cobrança' if cancelled else 'Valor final'}: {value}."
        return base + (" Não achei cobrança." if cancelled else " O recibo ainda não saiu; o valor aparece na página do app.")

    def _tell(self, user: str, text: str, m: dict) -> None:
        if self.notify:
            try:
                self.notify(user, text, m.get("cid") or "")
            except Exception as e:
                self.log(event="uber_notice_error", user=user, reason=type(e).__name__)
