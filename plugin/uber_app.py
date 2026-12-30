"""App Uber: sessão, cotação, cartões, login e acompanhamento da corrida, dentro da máquina do usuário.

A ferramenta do bot só prepara o cartão; quem chama ou cancela o carro é o toque da pessoa (serviço `cartao`).
Isto vale pelo caminho normal: o terminal do bot usa o mesmo usuário do sistema e alcança estes arquivos.
As camadas que fecham isso estão em docs/apps-melhorias.md. A biblioteca é a uber-mcp (uber_mcp/ORIGEM.md).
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
from .uber_mcp import places as LUGARES
from .uber_mcp import rides as CORRIDAS
from .uber_mcp import trips as VIAGENS
from .uber_mcp.session import Session, clean_cookies, from_jar, to_jar
from .uber_mcp.state import StateStore
from .uber_mcp.uber import Transport, Uber as LibUber

RE_USER = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
MOEDA = "BRL"
TETO_TTL = 600                      # o cartão da prévia vale 10 min (o mesmo do token da biblioteca)
NODE = os.environ.get("UBER_NODE") or os.environ.get("PAINEL_NODE", "node")
LOGIN_JS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uber_login.mjs")
PRAZO_LOGIN = 900                   # 15 min para a pessoa entrar
FUSO = "America/Sao_Paulo"
VIGIA_MAX = 6 * 3600
FOLGA_PRECO = 100                   # centavos: alta aceita sem novo toque; os tetos continuam valendo
BATIMENTO = 20                      # ~/.keep-awake vale 60 s: dá para perder dois
ESPERA_APARECER = 200               # a Uber pode levar uns 3 min para mostrar um pedido recém-feito

# Mensagens para a pessoa (a biblioteca fala técnico; aqui fala o que a pessoa precisa fazer)
AMIGO = {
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


def _centavos(texto: str) -> int | None:
    """'R$ 1.234,56' / 'US$ 12.30' / '12,30' → centavos."""
    m = re.search(r"(\d[\d.,]*)\s*$", (texto or "").strip())
    if not m:
        return None
    bruto = m.group(1).strip(".,")
    if "," in bruto and "." in bruto:      # 1.234,56 (vírgula manda) ou 1,234.56 (ponto manda)
        if bruto.rfind(",") > bruto.rfind("."):
            bruto = bruto.replace(".", "").replace(",", ".")
        else:
            bruto = bruto.replace(",", "")
    elif "," in bruto:                     # 12,30
        bruto = bruto.replace(".", "").replace(",", ".")
    else:                                  # 12.30 ou 1.234 (milhar sem centavos)
        partes = bruto.split(".")
        if len(partes) > 2 or (len(partes) == 2 and len(partes[1]) == 3):
            bruto = "".join(partes)
    try:
        return int(round(float(bruto) * 100))
    except ValueError:
        return None


MESES = {"jan": 1, "fev": 2, "feb": 2, "mar": 3, "abr": 4, "apr": 4, "mai": 5, "may": 5, "jun": 6, "jul": 7,
         "ago": 8, "aug": 8, "set": 9, "sep": 9, "out": 10, "oct": 10, "nov": 11, "dez": 12, "dec": 12}


def _mes_de(texto: str) -> int | None:
    """O mês no texto da Uber ('Jan 1 • 9:00 AM', '1 de jan. • 09:00'). None quando não dá para saber."""
    for palavra in re.split(r"[^0-9A-Za-zÀ-ÿ]+", (texto or "").lower()):
        if palavra[:3] in MESES:
            return MESES[palavra[:3]]
    return None


def _amigo(exc: UberError) -> dict:
    """O erro como a pessoa lê, com o código para o log."""
    codigo = exc.code
    texto = AMIGO.get(codigo) or "A Uber não deixou concluir agora."
    out = {"erro": codigo, "mensagem": texto, "tentar_de_novo": codigo in ("upstream_error", "busy")}
    if exc.extra:
        if codigo == "price_rose":
            novo = (exc.extra.get("fresh_price") or {})
            out["preco_novo"] = _brl(novo.get("cents"))
        if codigo == "terminal_needed":
            out["terminais"] = exc.extra.get("terminals")
        if codigo == "request_unsettled":
            out["esperar_s"] = exc.extra.get("retry_after_s")
    return out


# "casa" e "trabalho" são os lugares salvos na conta da Uber; sem isto virariam busca de texto por "casa"
SALVOS = {"casa": ("casa", "home"), "minha casa": ("casa", "home"), "home": ("home", "casa"),
          "trabalho": ("trabalho", "work"), "meu trabalho": ("trabalho", "work"), "work": ("work", "trabalho")}


def _lugar(p: dict | None, dito: str = "") -> str:
    """O endereço que a Uber entendeu, nunca só o apelido que a pessoa usou."""
    p = p or {}
    partes = list(dict.fromkeys(x for x in (p.get("name"), p.get("address")) if x))
    return ", ".join(partes) or dito


def _preco(pr: dict | None) -> str:
    pr = pr or {}
    v = _brl(pr.get("cents")) or pr.get("display") or ""
    return {"range": f"até {v}", "fixed": v}.get(pr.get("kind"), f"cerca de {v}") if v else ""


def processo() -> str:
    """Identidade deste processo. O motor recarrega plugins sem trocar de processo; reiniciar troca."""
    try:
        with open("/proc/sys/kernel/random/boot_id") as b, open("/proc/self/stat") as s:
            return f"{b.read().strip()}:{os.getpid()}:{s.read().rsplit(')', 1)[1].split()[19]}"
    except (OSError, IndexError):
        return str(os.getpid())


class Uber:
    """Um serviço por usuário: sessão cifrada, tetos, prévias pendentes e o acompanhamento da corrida."""

    def __init__(self, base: str | Path, *, log=None, avisar=None, acordar=None, pend=None, nav=None,
                 node: str | None = None, opener=None, pausa=None, cartao=None, mudou=None, chave=None, conf=None) -> None:
        self.base = Path(base)
        self.log = log or (lambda **k: None)
        self.avisar = avisar              # avisar(user, texto, cid): manda no chat (e no WhatsApp)
        self.cartao = cartao              # cartao(user, pid, resumo) -> id da conversa onde o botão ficou
        self.mudou = mudou                # mudou(user, cid, pid, campos): grava o novo estado do cartão na conversa
        self.acordar = acordar            # acordar(user): marca atividade, para a máquina não dormir na corrida
        self.pend = pend                  # mapa com pop()/getitem/setitem, de uso único, TTL do chamador
        self.nav = nav                    # Navegador: abre o Chrome do usuário (Anchor)
        self.node = node or NODE
        self.opener = opener              # só no teste: um transporte falso no lugar da rede
        self.pausa = pausa                # só no teste: sem espera entre chamadas
        self._svcs: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()
        self._chave_travada = threading.Lock()
        self._chave: bytes | None = None
        self.chave = chave                # chave() -> 32 bytes que cifram a sessão; vive fora da pasta dos dados
        self.conf = conf                  # conf() -> {teto_corrida_c, teto_24h_c}: as respostas da instalação
        self._sem_forma: dict[str, float] = {}
        self._vigias: dict[str, threading.Thread] = {}
        self._gastos: dict[str, tuple[float, dict]] = {}

    # -- arquivos --------------------------------------------------------------------------------------------
    def _pasta(self, user: str) -> Path:
        if not RE_USER.match(user or ""):
            raise UberError("invalid_argument", "usuário inválido")
        d = self.base / user
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
        return d

    def _segredo(self) -> bytes:
        """Chave da sessão (AES-GCM). Variável de ambiente no contêiner; arquivo 0600 na VM."""
        with self._chave_travada:
            if self._chave:
                return self._chave
            if self.chave:
                self._chave = self.chave()
                return self._chave
            bruto = (os.environ.get("UBER_CHAVE") or "").strip()
            if bruto:
                import base64
                k = base64.b64decode(bruto)
                if len(k) != 32:
                    raise RuntimeError("UBER_CHAVE precisa de 32 bytes em base64")
                self._chave = k
                return k
            f = self.base / "chave"
            if f.exists():
                k = f.read_bytes()
                if len(k) != 32:
                    raise RuntimeError(f"{f} não tem 32 bytes")
                self._chave = k
                return k
            k = secrets.token_bytes(32)
            self.base.mkdir(parents=True, exist_ok=True)
            fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(k)
            self.log(evento="uber_chave_criada")
            self._chave = k
            return k

    def _conf(self, user: str) -> dict:
        if self.conf:
            return self.conf()
        try:
            d = json.loads((self._pasta(user) / "conf.json").read_text("utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def salvar_conf(self, user: str, teto_corrida_c: int | None, teto_24h_c: int | None) -> dict:
        for v in (teto_corrida_c, teto_24h_c):
            if v is not None and (not isinstance(v, int) or v <= 0 or v > 500_000):
                raise UberError("invalid_argument", "teto inválido")
        if (teto_corrida_c is None) != (teto_24h_c is None):
            raise UberError("invalid_argument", "os dois tetos juntos ou nenhum")
        if teto_corrida_c and teto_24h_c and teto_corrida_c > teto_24h_c:
            raise UberError("invalid_argument", "o teto da corrida não pode passar o de 24 h")
        conf = {"teto_corrida_c": teto_corrida_c, "teto_24h_c": teto_24h_c, "moeda": MOEDA}
        d = self._pasta(user)
        tmp = d / "conf.json.tmp"
        tmp.write_text(json.dumps(conf), "utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, d / "conf.json")
        with self._lock:
            self._svcs.pop(user, None)   # o serviço recarrega os tetos
        self.log(evento="uber_conf", user=user, teto_corrida=teto_corrida_c, teto_24h=teto_24h_c)
        return conf

    # -- serviço ---------------------------------------------------------------------------------------------
    def _servico(self, user: str):
        with self._lock:
            conf = self._conf(user)
            achado = self._svcs.get(user)
            if achado and achado[0] == conf:
                return achado[1]
            d = self._pasta(user)
            tr, t24 = conf.get("teto_corrida_c"), conf.get("teto_24h_c")
            st = Settings(
                state_dir=d,
                daily_budget=4000,   # acompanhar 3 h de corrida a cada 20 s já gasta 540
                session_key=self._segredo(),
                max_fare=Money(MOEDA, tr) if isinstance(tr, int) else None,
                max_fare_24h=Money(MOEDA, t24) if isinstance(t24, int) else None,
                person_confirms=True,
            )
            sess = Session(d / "session.json", key=st.session_key)
            extra = {"opener": self.opener} if self.opener else {}
            if self.pausa:
                extra["sleep"] = self.pausa
            transporte = Transport(StateStore(d, budget=st.daily_budget), **extra)
            ub = LibUber(transporte, sess)
            ub.renewer = lambda until=None, ub=ub: self._renova(user, ub, until)
            lugares, conta, ledger = LUGARES.Places(ub), Account(ub), Ledger(d)
            conta.unlisted = lambda u, ub=ub, d=d: self._forma_oculta(ub, d, u)
            svc = {
                "dir": d, "settings": st, "session": sess, "uber": ub,
                "places": lugares, "account": conta, "ledger": ledger,
                "booking": Booking(ub, lugares, conta, ledger, st),
            }
            svc["booking"].price_slack = FOLGA_PRECO
            self._svcs[user] = (conf, svc)
            return svc

    def _forma_oculta(self, ub, pasta: Path, u: dict) -> dict | None:
        """Forma padrão que a Uber não lista (ex.: NuPay): o nome sai do recibo de uma corrida paga com ela."""
        fid, conta = u.get("lastSelectedPaymentProfileUuid"), u.get("uuid")
        pessoal = next((p for p in u.get("profiles") or [] if isinstance(p, dict) and p.get("type") == "Personal"), {})
        if not fid or not conta or pessoal.get("defaultPaymentProfileUuid") != fid:
            return None
        f = pasta / "pagamento.json"
        try:
            g = json.loads(f.read_text("utf-8"))
            if g["conta"] == conta and g["id"] == fid and g["name"]:
                return {"id": fid, "name": g["name"]}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if time.time() - self._sem_forma.get(conta + fid, 0) < 600:
            return None
        try:
            for a in (VIAGENS.trips(ub, 20, None, False, FUSO).get("past") or [])[:10]:
                if not a.get("id"):
                    continue
                corrida = (ub.graphql("GetTrip", {"tripUUID": a["id"]}).get("getTrip") or {}).get("trip") or {}
                if corrida.get("paymentProfileUUID") != fid:
                    continue
                nomes = {str(p.get("method") or "").strip() for p in VIAGENS.receipt(ub, a["id"]).get("payments") or []}
                if len(nomes) == 1 and (nome := nomes.pop()):   # recibo com duas formas não diz qual é qual
                    tmp = f.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"conta": conta, "id": fid, "name": nome}), "utf-8")
                    os.chmod(tmp, 0o600)
                    os.replace(tmp, f)
                    return {"id": fid, "name": nome}
        except UberError as e:
            if e.code in ("session_expired", "blocked"):
                raise
            self.log(evento="uber_forma_erro", motivo=e.code)
            return None
        self._sem_forma[conta + fid] = time.time()
        return None

    def _renova(self, user: str, ub, until):
        """Pede cookies novos ao site de entrada da Uber, como as páginas dela fazem. Nunca pelo modelo."""
        try:
            r = ub.renew(until)
            self.log(evento="uber_renova", user=user, r=r)
            return r
        except UberError as e:
            self.log(evento="uber_renova_erro", user=user, motivo=e.code)
            return "failed"

    # -- estado ----------------------------------------------------------------------------------------------
    def estado(self, user: str) -> dict:
        try:
            svc = self._servico(user)
            st = svc["session"].status()
        except UberError as e:
            return {"conectado": False, "erro": _amigo(e)}
        conf = self._conf(user)
        conta = svc["session"].account or {}
        return {
            "conectado": st.get("state") in ("live", "unverified") and bool(conta.get("uuid")),
            "estado": st.get("state"),
            "conta": {"nome": conta.get("name") or "", "id": conta.get("uuid") or ""} if conta else None,
            "desde": st.get("saved_at"),
            "teto_corrida": _brl(conf.get("teto_corrida_c")),
            "teto_24h": _brl(conf.get("teto_24h_c")),
            "pode_pedir": bool(conf.get("teto_corrida_c") and conf.get("teto_24h_c"))
            and st.get("state") in ("live", "unverified"),
        }

    # -- login -----------------------------------------------------------------------------------------------
    def conectar(self, user: str) -> tuple[int, dict]:
        """Abre um navegador só para este login (modo "login": sem gravação e sem perfil)."""
        if self.nav is None:
            return 503, {"erro": "sem navegador aqui"}
        with self._lock:
            job = self._login_ler(user)
            if job.get("estado") == "aberto":
                return 200, {"estado": "aberto", "sid": job["sid"]}
        st, d = self.nav.criar(user, "login")
        if st != 200:
            return st, {"erro": "Não consegui abrir o navegador agora. Tente de novo em instantes."}
        sid = d["id"]
        job = {"estado": "aberto", "sid": sid, "inicio": time.time()}
        self._login_guardar(user, job)
        threading.Thread(target=self._rodar_login, args=(user, d["cdp_url"], job), daemon=True).start()
        self.log(evento="uber_login_aberto", user=user, id=sid)
        return 200, {"estado": "aberto", "sid": sid}

    def _rodar_login(self, user: str, cdp: str, job: dict) -> None:
        with self._acordada(user, PRAZO_LOGIN + 90):
            self._fazer_login(user, cdp, job)

    def _fazer_login(self, user: str, cdp: str, job: dict) -> None:
        try:
            p = subprocess.run([self.node, LOGIN_JS], input=json.dumps({"cdp": cdp, "prazo_s": PRAZO_LOGIN}),
                               capture_output=True, text=True, timeout=PRAZO_LOGIN + 60)
            fim = {}
            for linha in (p.stdout or "").splitlines():
                try:
                    d = json.loads(linha)
                except ValueError:
                    continue
                if d.get("estado") in ("sessao", "falhou"):
                    fim = d
            if fim.get("estado") == "sessao":
                self._gravar_sessao(user, self._provar(user, fim), job)
            else:
                job.update(estado="falhou", motivo=fim.get("motivo") or "sem_saida")
                self.log(evento="uber_login_falhou", user=user, motivo=job["motivo"])
        except Exception as e:      # nunca o texto do erro: ele pode trazer o endereço do navegador
            job.update(estado="falhou", motivo="node")
            self.log(evento="uber_login_falhou", user=user, motivo="node", erro=type(e).__name__)
        finally:
            if self._login_ler(user).get("sid") == job.get("sid"):   # desconectar ou outro login no meio: não ressuscita
                self._login_guardar(user, job)
            if self.nav is not None and job.get("sid"):
                try:
                    self.nav.fechar(user, job["sid"])
                except Exception as e:
                    self.log(evento="uber_login_fechar_erro", user=user, motivo=type(e).__name__)

    def _provar(self, user: str, d: dict) -> dict:
        """Lê a conta em riders.uber.com e o estado em m.uber.com com os cookies recebidos. Só isso vale como conectado."""
        ub, provas, conta = self._servico(user)["uber"], {}, {}
        jar = to_jar(clean_cookies(d.get("cookies") or []))

        def ler(op, var, onde):
            url, corpo, cab = ub._request(op, onde, var, d.get("ua") or "")
            try:
                http, texto = ub.transport.post(jar, url, corpo, cab)
                r = json.loads(texto) if http == 200 else {}
            except (UberError, ValueError):
                return {}
            return r.get("data") or {} if isinstance(r, dict) and not r.get("errors") else {}
        u = ler("CurrentUserRidersWeb", {"includeDelegateProfiles": False, "includeUserMemberships": False},
                "riders").get("currentUser") or {}
        if u.get("uuid"):
            provas["riders"], conta = True, {"uuid": u["uuid"], "nome": str(u.get("firstName") or "")}
        if (ler("GetStatus", {"latitude": 0, "longitude": 0}, "rides").get("status") or {}).get("clientStatus"):
            provas["m"] = True
        return {"ua": d.get("ua"), "cookies": from_jar(jar), "conta": conta, "provas": provas}

    def _gravar_sessao(self, user: str, d: dict, job: dict) -> None:
        conta = d.get("conta") or {}
        uuid, nome = conta.get("uuid"), conta.get("nome") or ""
        provas = d.get("provas") or {}
        if not uuid or not (provas.get("m") and provas.get("riders")):
            job.update(estado="falhou", motivo="conta")
            self.log(evento="uber_login_falhou", user=user, motivo="conta", provas=sorted(provas))
            return
        try:
            svc = self._servico(user)
            svc["session"].write({"uuid": uuid, "name": nome[:40]}, d.get("ua") or "", d.get("cookies") or [])
        except UberError as e:
            job.update(estado="falhou", motivo=e.code)
            self.log(evento="uber_login_falhou", user=user, motivo=e.code)
            return
        job.update(estado="pronto", conta={"nome": nome, "id": uuid})
        self.log(evento="uber_login_ok", user=user)

    def _login_guardar(self, user: str, job: dict) -> None:
        f = self._pasta(user) / "login.json"
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps({**job, "processo": processo()}), "utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, f)

    def _login_ler(self, user: str) -> dict:
        try:
            job = json.loads((self._pasta(user) / "login.json").read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        if job.get("estado") == "aberto" and (job.get("processo") != processo() or time.time() - job["inicio"] > PRAZO_LOGIN + 90):
            return {**job, "estado": "falhou", "motivo": "prazo"}   # quem esperava o login não existe mais
        return job

    def login_estado(self, user: str) -> dict:
        job = self._login_ler(user)
        out = {"estado": job.get("estado", "parado"), "sid": job.get("sid")}
        if job.get("estado") == "pronto":
            out["conta"] = job.get("conta") or {}
        if job.get("motivo"):
            out["motivo"] = {"prazo": "o tempo para entrar acabou", "conta": "não consegui confirmar a conta nos dois sites da Uber",
                             "node": "o navegador do login não abriu"}.get(job["motivo"], "não deu para entrar")
        return out

    def desconectar(self, user: str) -> dict:
        """Apaga a sessão. O registro de pedidos (booking.json) fica: sem ele, sair e entrar zeraria o teto de 24 h."""
        with self._lock:
            self._svcs.pop(user, None)
            self._gastos.pop(user, None)
        d = self._pasta(user)
        for f in ("session.json", "connection.json", "connection-initialized", "vigia.json", "pagamento.json", "login.json"):
            (d / f).unlink(missing_ok=True)
        self.log(evento="uber_desconectado", user=user)
        return {"conectado": False}

    # -- cotação ---------------------------------------------------------------------------------------------
    def _aberto(self, svc) -> None:
        svc["session"].connection.require_active()
        if svc["session"].status().get("state") not in ("live", "unverified"):
            # "unverified": sessão gravada agora, que se prova na primeira chamada; as outras provam que acabou
            raise UberError("not_signed_in")

    def _salvo(self, svc, texto: str) -> str:
        """Troca "casa"/"trabalho" pelo nome do lugar salvo na Uber; se não houver, recusa em vez de adivinhar."""
        nomes = SALVOS.get((texto or "").strip().casefold())
        if not nomes:
            return texto
        for n in nomes:
            if svc["places"]._match_saved(n):
                return n
        raise UberError("place_not_found", extra={"salvo": texto})

    def _pagamento(self, svc, pedido: str = "") -> tuple[str | None, dict | None]:
        """(id da forma de pagamento, erro). A biblioteca usaria a 1ª da lista quando falta a padrão; aqui para e avisa."""
        formas = svc["account"].payment_methods()
        nomes = [f["name"] for f in formas if f.get("name")]
        if pedido:
            iguais = [f for f in formas if (f["name"] or "").strip().casefold() == pedido.strip().casefold()]
            if len(iguais) == 1:
                return iguais[0]["id"], None
            texto = "A Uber não listou essa forma de pagamento."
        else:
            padrao = next((f for f in formas if f.get("selected")), None)
            if padrao:
                return padrao["id"], None
            texto = "O site da Uber não mostra a sua forma de pagamento padrão. Não troquei por outra."
        return None, {"erro": "pagamento_indefinido", "mensagem": texto + (
            " Escolha uma destas: " + ", ".join(nomes) + "." if nomes else " Confira no aplicativo da Uber."), "formas": nomes}

    def opcoes(self, user: str, origem: str, destino: str, pagamento: str = "") -> dict:
        svc = self._servico(user)
        try:
            self._aberto(svc)
            o, d = self._salvo(svc, origem), self._salvo(svc, destino)
            start, _, end = svc["places"].resolve_way(o, [], d)
            Booking._terminals_named({"pickup": o, "dropoff": d}, {"pickup": start, "dropoff": end})
            forma, erro = self._pagamento(svc, pagamento)
            if erro:
                return {"erro": erro}
            pay = svc["account"].payment(forma)
            raw = svc["uber"].graphql("Products", CORRIDAS.products_variables(start["raw"], end["raw"], pay))
            achados = CORRIDAS.options(raw, time.time())
        except UberError as e:
            return {"erro": _amigo(e)}
        lista = [{"id": x.get("id"), "nome": x.get("name") or "", "preco": _preco(x.get("price")),
                  "centavos": (x.get("price") or {}).get("cents"), "chega_em_min": x.get("pickup_in_min"),
                  "assentos": x.get("seats")} for x in achados if not x.get("reserve_only")][:8]
        return {"origem": _lugar(LUGARES.view(start["raw"]), origem), "destino": _lugar(LUGARES.view(end["raw"]), destino),
                "pagamento": pay["method"]["name"], "opcoes": lista}

    # -- cartões: prévia, confirmação e cancelamento -----------------------------------------------------------
    def _por_cartao(self, user: str, tipo: str, token: str, resumo: dict, args: dict, cid=None) -> tuple[str, dict]:
        pid = secrets.token_urlsafe(12)
        resumo = {"tipo": tipo, "ts": round(time.time()), **resumo}
        if cid is None and self.cartao:
            cid = self.cartao(user, pid, resumo)
        self.pend[pid] = {"user": user, "tipo": tipo, "token": token, "args": args, "criado": time.time(), "cid": cid or "", "resumo": resumo}
        self.log(evento="uber_cartao", user=user, tipo=tipo, preco=resumo.get("preco_c"))
        return pid, resumo

    @staticmethod
    def _resumo(p: dict) -> dict:
        c = p.get("ride") or {}
        pr = c.get("price") or {}
        return {"origem": _lugar(p.get("pickup")), "destino": _lugar(p.get("dropoff")), "opcao": c.get("name") or "",
                "preco": _preco(pr), "preco_c": pr.get("cents"), "faixa": pr.get("kind") == "range",
                "pagamento": p.get("payment") or "", "espera_min": c.get("pickup_in_min")}

    def pedir(self, user: str, origem: str, destino: str, opcao: str = "", pagamento: str = "") -> dict:
        """Só a prévia. Nunca chama o carro: aqui não existe confirmar."""
        svc = self._servico(user)
        try:
            self._aberto(svc)
            o, d = self._salvo(svc, origem), self._salvo(svc, destino)
            forma, erro = self._pagamento(svc, pagamento)
            if erro:
                return {"erro": erro}
            p = svc["booking"].request(o, d, opcao, forma, confirm=None)
        except UberError as e:
            return {"erro": _amigo(e)}
        _, resumo = self._por_cartao(user, "rq", p["confirm_token"], self._resumo(p),
                                     {"origem": o, "destino": d, "opcao": opcao, "pagamento": forma})
        # o id do cartão não volta para a máquina: quem confirma é o botão
        return {"previa": True, "cartao": resumo, "expira_s": TETO_TTL,
                "aviso": "Nenhum carro foi chamado. O cartão está na conversa do app: só o toque da pessoa chama o carro."}

    @staticmethod
    def _taxa(p: dict) -> str:
        info = p.get("cancellation") or {}
        fee = info.get("fee")
        c = _centavos(fee) if isinstance(fee, str) else None
        return ("Sem taxa de cancelamento" if fee is False or c == 0 else "Taxa de cancelamento: " + _brl(c) if c
                else "A Uber vai cobrar uma taxa, mas não informou o valor" if fee is True
                else f"Taxa informada pela Uber: {fee}")

    def cancelar(self, user: str) -> dict:
        """Só mostra a taxa e põe o cartão. Quem cancela é o toque da pessoa."""
        svc = self._servico(user)
        try:
            self._aberto(svc)
            p = svc["booking"].cancel(None)
        except UberError as e:
            return {"erro": _amigo(e)}
        _, resumo = self._por_cartao(user, "cx", p["confirm_token"], {"taxa": self._taxa(p)}, {})
        return {"previa": True, "cartao": resumo, "expira_s": TETO_TTL,
                "aviso": "Nada foi cancelado. O cartão com a taxa está na conversa do app: só o toque da pessoa cancela."}

    def _marcar(self, user: str, item: dict, pid: str, **campos) -> None:
        if self.mudou and item.get("cid"):
            try:
                self.mudou(user, item["cid"], pid, campos)
            except Exception as e:
                self.log(evento="uber_cartao_estado_erro", user=user, motivo=type(e).__name__)

    def confirmar(self, user: str, pid: str) -> dict:
        """A ÚNICA porta que chama ou cancela o carro. Vem do toque da pessoa na área logada, nunca do modelo."""
        invalido = {"estado": "vencido", "erro": {"erro": "confirm_invalid", "mensagem": AMIGO["confirm_invalid"]}}
        item = self.pend.get(pid) if pid else None
        if not item or item.get("user") != user:      # o cartão de um não é consumido pelo toque de outro
            return invalido
        item = self.pend.pop(pid, None)               # atômico: de dois toques ao mesmo tempo, só um passa
        if not item:
            return invalido
        if time.time() - item["criado"] > TETO_TTL:
            self._marcar(user, item, pid, estado="vencido")
            return invalido
        svc, a, pede = self._servico(user), item["args"], item["tipo"] == "rq"
        try:
            r = (svc["booking"].request(a["origem"], a["destino"], a["opcao"], a["pagamento"], confirm=item["token"])
                 if pede else svc["booking"].cancel(item["token"]))
        except UberError as e:
            self.log(evento="uber_confirmar_erro", user=user, tipo=item["tipo"], motivo=e.code)
            erro = _amigo(e)
            previa = (e.extra or {}).get("preview") if e.code == "price_rose" else None
            if previa:                                # preço subiu: o cartão velho morre e nasce outro, para decidir de novo
                novo, resumo = self._por_cartao(user, "rq", previa["confirm_token"], self._resumo(previa), a, cid=item["cid"])
                resumo["subiu"] = True
                self._marcar(user, item, pid, novo={"pid": novo, **resumo})
                return {"estado": "subiu", "erro": erro, "novo": {"pid": novo, **resumo}}
            if e.code == "terms_changed" and not pede:   # a taxa mudou: mostra a nova e decide de novo
                try:
                    p = svc["booking"].cancel(None)
                    novo, resumo = self._por_cartao(user, "cx", p["confirm_token"], {"taxa": self._taxa(p)}, {}, cid=item["cid"])
                    resumo["subiu"] = True
                    self._marcar(user, item, pid, novo={"pid": novo, **resumo})
                    return {"estado": "subiu", "erro": erro, "novo": {"pid": novo, **resumo}}
                except UberError as e2:
                    e, erro = e2, _amigo(e2)
            if not pede and e.code != "outcome_unknown":
                erro["mensagem"] = "A corrida NÃO foi cancelada. Cancele pelo aplicativo da Uber ou peça de novo aqui."
            estado = "incerto" if e.code in ("outcome_unknown", "request_unsettled") else "falhou"
            if e.code == "outcome_unknown" and pede:  # o carro pode estar vindo: acompanha sem repetir o pedido
                self._vigiar(user, None, item["cid"])
            if e.code == "outcome_unknown" and not pede:
                erro["mensagem"] = "Não sei se a Uber cancelou. Não repito: confira a corrida no aplicativo da Uber."
            self._marcar(user, item, pid, estado=estado, motivo=erro["mensagem"])
            return {"estado": estado, "erro": erro}
        estado = "feito" if pede else "cancelada"
        self.log(evento="uber_corrida" if pede else "uber_cancelada", user=user, trip=r.get("trip_id"))
        aviso = ("A Uber quer que você confirme o pagamento no aplicativo dela. Sem isso o carro pode não vir."
                 if r.get("payment_check") else "")
        pago = ((r.get("ride") or {}).get("price") or {}).get("cents")
        visto = (item.get("resumo") or {}).get("preco_c")
        if pede and isinstance(pago, int) and isinstance(visto, int) and pago > visto:
            aviso = f"O preço ficou em {_brl(pago)}. {aviso}".strip()
        self._marcar(user, item, pid, estado=estado, motivo=aviso)
        if pede:
            self._acordar(user)
            self._vigiar(user, r.get("trip_id"), item["cid"])
        return {"ok": True, "estado": estado, "motivo": aviso, "trip_id": r.get("trip_id"), "corrida": r.get("ride")}

    def recusar(self, user: str, pid: str) -> dict:
        item = self.pend.get(pid) if pid else None
        if not item or item.get("user") != user or not self.pend.pop(pid, None):
            return {"ok": True, "estado": "vencido"}
        try:
            self._servico(user)["booking"].decline(item["tipo"], item["token"])
        except UberError:
            pass
        estado = "recusado" if item["tipo"] == "rq" else "mantida"
        self._marcar(user, item, pid, estado=estado)
        return {"ok": True, "estado": estado}

    # -- corrida e gastos ------------------------------------------------------------------------------------
    def corrida(self, user: str) -> dict:
        svc = self._servico(user)
        try:
            self._aberto(svc)
            st = svc["uber"].graphql("GetStatus", {"latitude": 0, "longitude": 0})
        except UberError as e:
            return {"erro": _amigo(e)}
        v = CORRIDAS.status_view(st.get("status") or {}, partial=bool(st.get("_partial")))
        out = {"ativa": v.get("active")}
        if v.get("trip"):
            out["corrida"] = self._ficha(v["trip"])
            self._acordar(user)
        return out

    @staticmethod
    def _ficha(t: dict) -> dict:
        """A corrida em português: os textos prontos da Uber vêm em inglês e não servem para a pessoa."""
        busca, viagem = t.get("pickup_arrival") or {}, t.get("destination_arrival") or {}
        d, c = t.get("driver") or {}, t.get("vehicle") or {}
        nome = {"finding_driver": "Procurando motorista", "on_the_way": "Motorista a caminho", "arriving": "Carro chegando",
                "arrived": "Carro na porta", "picked_up": "Em viagem", "not_started": "Agendada"}
        prev = ""
        if busca.get("eta_minutes") is not None:
            prev = f"chega em {round(busca['eta_minutes'])} min"
        elif viagem.get("eta_seconds") is not None:
            prev = f"{max(1, round(viagem['eta_seconds'] / 60))} min até o destino"
        return {"id": t.get("id"), "fase": busca.get("state"), "situacao": nome.get(busca.get("state"), "Em andamento"),
                "motorista": d.get("name") or "", "nota": str(d.get("rating") or "").replace(".", ","), "carro": c.get("description") or "",
                "placa": c.get("plate") or "", "pin": t.get("pin") or "", "previsao": prev,
                "preco": _brl(_centavos(t.get("fare") or "")), "min": busca.get("eta_minutes")}

    def gastos(self, user: str) -> dict:
        cache = self._gastos.get(user)
        if cache and time.time() - cache[0] < 600:
            return cache[1]
        svc = self._servico(user)
        total, itens, falta, cursor, acabou = 0, [], 0, None, False
        try:
            self._aberto(svc)
            for _ in range(5):                        # mais nova primeiro; para na 1ª de outro mês
                hist = VIAGENS.trips(svc["uber"], 20, cursor, False, FUSO)
                for a in hist.get("past") or []:
                    quando = str(a.get("when") or "")
                    m = _mes_de(quando)
                    if m is not None and m != time.localtime().tm_mon:
                        acabou = True
                        break
                    val = _centavos(a.get("fare") or "")
                    if val is None and a.get("id"):
                        try:
                            rec = VIAGENS.receipt(svc["uber"], a["id"])
                            val = _centavos(rec.get("total") or "") if rec.get("available") else None
                        except UberError:
                            pass
                    falta += val is None
                    total += val or 0
                    itens.append({"id": a.get("id"), "quando": quando, "titulo": a.get("to") or "", "valor": _brl(val)})
                cursor = hist.get("next_cursor")
                if acabou or not cursor:
                    acabou = True
                    break
        except UberError as e:
            return {"erro": _amigo(e)}
        out = {"mes": time.strftime("%Y-%m"), "total": _brl(total), "total_c": total, "corridas": itens}
        if falta or not acabou:
            out["incompleto"] = True                  # a tela avisa que o total pode ser maior
        self._gastos[user] = (time.time(), out)
        return out

    # -- acompanhamento --------------------------------------------------------------------------------------
    def _acordar(self, user: str) -> None:
        if self.acordar:
            try:
                self.acordar(user)
            except Exception:
                pass

    @contextlib.contextmanager
    def _acordada(self, user: str, limite: float):
        """Renova o pedido de máquina ligada a cada BATIMENTO s enquanto o bloco roda, no máximo por `limite` s."""
        fim, ate = threading.Event(), time.time() + limite

        def bater():
            while time.time() < ate:
                self._acordar(user)
                if fim.wait(BATIMENTO):
                    return
        threading.Thread(target=bater, daemon=True).start()
        try:
            yield
        finally:
            fim.set()

    def _vigiar(self, user: str, trip_id: str | None, cid: str = "", memoria: dict | None = None, intervalo: float = 20) -> None:
        with self._lock:
            if user in self._vigias:
                return
            m = {**(memoria or {"trip": trip_id, "cid": cid, "inicio": time.time()}), "dono": secrets.token_hex(6)}
            t = threading.Thread(target=self._vigia, args=(user, m, intervalo), daemon=True)
            self._vigias[user] = t
        self._guardar_vigia(user, m)
        t.start()

    def _guardar_vigia(self, user: str, m: dict | None) -> None:
        f = self._pasta(user) / "vigia.json"
        if m is None:
            f.unlink(missing_ok=True)
            return
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(m), "utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, f)

    def _sou_dono(self, user: str, m: dict) -> bool:
        try:
            return json.loads((self._pasta(user) / "vigia.json").read_text("utf-8")).get("dono") == m["dono"]
        except (OSError, ValueError):
            return False

    def retomar(self) -> int:
        """O motor reiniciou no meio da corrida: volta a acompanhar de onde parou, sem repetir aviso."""
        n = 0
        for f in self.base.glob("*/vigia.json") if self.base.is_dir() else []:
            try:
                m = json.loads(f.read_text("utf-8"))
                if time.time() - m["inicio"] < VIGIA_MAX:
                    self._vigiar(f.parent.name, m.get("trip"), memoria=m)
                    n += 1
                else:
                    f.unlink()
            except (OSError, ValueError, KeyError, TypeError):
                self.log(evento="uber_retomar_erro", user=f.parent.name)
        return n

    def _novidades(self, m: dict, f: dict) -> list:
        """O que mudou e a pessoa precisa saber. Cada coisa é dita uma vez; previsão que oscila não vira aviso."""
        fora, quem = [], f"{f['motorista']}|{f['placa']}"
        detalhes = " · ".join(x for x in (f["motorista"] + (f" ({f['nota']}★)" if f["nota"] else ""), f["carro"],
                                          "placa " + f["placa"] if f["placa"] else "",
                                          "PIN " + f["pin"] if f["pin"] else "", f["previsao"]) if x)
        if f["motorista"] and quem != m.get("quem"):
            fora.append(("Mudou o motorista. Agora é " if m.get("teve") else "Motorista a caminho: ") + detalhes)
            m.update(quem=quem, teve=True, pin=f["pin"], perto=False, porta=False)
        elif not f["motorista"] and m.get("quem") and f["fase"] == "finding_driver":
            fora.append("O motorista desistiu. A Uber já está procurando outro na mesma corrida; não precisa pedir de novo.")
            m.update(quem="", perto=False, porta=False)
        elif f["pin"] and f["pin"] != m.get("pin"):
            fora.append(f"PIN da corrida: {f['pin']}")
            m["pin"] = f["pin"]
        placa = f" Placa {f['placa']}." if f["placa"] else ""
        pin = f" PIN {f['pin']}." if f["pin"] else ""
        if f["fase"] == "arrived" and not m.get("porta"):
            fora.append(f"O carro está na porta.{placa}{pin}")
            m.update(porta=True, perto=True)
        elif f["motorista"] and not m.get("perto") and (f["fase"] == "arriving" or (f["min"] is not None and f["min"] <= 2)):
            fora.append(f"O carro está perto.{placa}{pin}")
            m["perto"] = True
        return fora

    def _vigia(self, user: str, m: dict, intervalo: float) -> None:
        with self._acordada(user, VIGIA_MAX + 600):
            self._acompanhar(user, m, intervalo)

    def _acompanhar(self, user: str, m: dict, intervalo: float) -> None:
        vazias, acabou = 0, True
        try:
            while time.time() - m["inicio"] < VIGIA_MAX:
                if not self._sou_dono(user, m):       # plugin recarregado (outro assumiu) ou conta desconectada
                    acabou = False
                    return
                self._acordar(user)
                try:
                    svc = self._servico(user)
                    self._aberto(svc)
                    st = svc["uber"].graphql("GetStatus", {"latitude": 0, "longitude": 0})
                    v = CORRIDAS.status_view(st.get("status") or {}, partial=bool(st.get("_partial")))
                except UberError as e:
                    self.log(evento="uber_vigia_erro", user=user, motivo=e.code)
                    if e.code in ("session_expired", "session_invalid", "not_signed_in", "connection_disconnected"):
                        self._dizer(user, "Perdi o acesso à sua conta da Uber e parei de acompanhar. "
                                          "Se há corrida, siga pelo aplicativo da Uber.", m)
                        return
                    if not m.get("cego") and e.code in ("blocked", "budget_exhausted"):
                        m["cego"] = True
                        self._dizer(user, "A Uber parou de responder ao app. Siga a corrida pelo aplicativo dela; "
                                          "eu continuo tentando.", m)
                    time.sleep(intervalo * 3)
                    continue
                except Exception as e:                # erro inesperado numa leitura não encerra o acompanhamento
                    self.log(evento="uber_vigia_erro", user=user, motivo=type(e).__name__)
                    time.sleep(intervalo * 3)
                    continue
                t = v.get("trip")
                if t:
                    vazias = 0
                    m["visto"], m["trip"] = True, t.get("id") or m.get("trip")
                    antes = json.dumps(m, sort_keys=True)
                    for texto in self._novidades(m, self._ficha(t)):
                        self._dizer(user, texto, m)
                    if json.dumps(m, sort_keys=True) != antes:
                        self._guardar_vigia(user, m)
                elif v.get("active") is False:
                    vazias += 1                       # uma leitura vazia só não prova que acabou
                    if vazias >= 2 and (m.get("visto") or time.time() - m["inicio"] > ESPERA_APARECER):
                        self._dizer(user, self._fim(user, svc, m), m)
                        return
                time.sleep(intervalo)
            self._dizer(user, "Parei de acompanhar a corrida, que já passa de 6 horas.", m)
        except Exception as e:
            acabou = False                            # fica gravado: o próximo início retoma
            self.log(evento="uber_vigia_caiu", user=user, motivo=type(e).__name__)
        finally:
            if acabou:
                self._guardar_vigia(user, None)
            with self._lock:
                self._vigias.pop(user, None)
            self.log(evento="uber_vigia_fim", user=user)

    def _fim(self, user: str, svc, m: dict) -> str:
        self._gastos.pop(user, None)
        if not m.get("visto"):
            return "A Uber não mostra nenhuma corrida na sua conta. Confira no aplicativo dela antes de pedir outra."
        situacao, valor = "", ""
        try:
            situacao = str(VIAGENS.trip(svc["uber"], m["trip"], FUSO).get("status") or "").upper()
        except UberError:
            pass
        for tentativa in range(4):                    # o recibo demora um pouco a sair
            try:
                r = VIAGENS.receipt(svc["uber"], m["trip"])
                if r.get("available"):
                    c = _centavos(r["total"])
                    valor = _brl(c) if c is not None else r["total"]
                    break
            except UberError:
                pass
            (self.pausa or time.sleep)(15)
        cancelada = "CANCEL" in situacao
        base = "A corrida foi cancelada." if cancelada else "A corrida terminou."
        if valor:
            return f"{base} {'Cobrança' if cancelada else 'Valor final'}: {valor}."
        return base + (" Não achei cobrança." if cancelada else " O recibo ainda não saiu; o valor aparece na página do app.")

    def _dizer(self, user: str, texto: str, m: dict) -> None:
        if self.avisar:
            try:
                self.avisar(user, texto, m.get("cid") or "")
            except Exception as e:
                self.log(evento="uber_aviso_erro", user=user, motivo=type(e).__name__)
