"""Uber app: the bot's tools, and RPC, which Grana Bot calls for the page, the card and the account.
No tool confirms a ride: only `grana.card` does, and it is called by the person's tap."""
import json
import logging
import os
import threading
from pathlib import Path

import grana_kit

from .pending import Pending
from .uber_app import CARD_TTL, Uber

logger = logging.getLogger(__name__)
HERE = Path(__file__).parent
APP = grana_kit.app(__file__)
DATA = APP.data
ME = "me"      # the machine belongs to one person
_TAP = threading.Lock()


def _migrate(base: Path = DATA) -> None:
    """Data written up to 0.2.x used Portuguese names. Session, order log and caps must survive; open cards may expire."""
    old = base / "eu"
    if not old.is_dir() or (base / ME).exists():
        return
    try:
        p = json.loads((old / "pagamento.json").read_text("utf-8"))
        fd = os.open(old / "payment.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"account": p["conta"], "id": p["id"], "name": p["name"]}, f)
    except (OSError, ValueError, KeyError, TypeError):
        pass     # learned again from a receipt
    if (base / "chave").exists():
        os.replace(base / "chave", base / "key")
    for f in (old / "pagamento.json", old / "login.json", old / "vigia.json", *base.glob("feitos.json*"), *base.glob("pendentes.json*")):
        f.unlink(missing_ok=True)
    os.rename(old, base / ME)     # last: an interrupted migration starts over


_migrate()
_DONE = Pending(str(DATA / "done.json"))   # a second tap gets the same result


def _limits() -> dict:
    try:
        c = APP.config()
        ride, day = int(c.get("ride_cap") or 0), int(c.get("daily_cap") or 0)
    except (OSError, ValueError, TypeError):
        ride = day = 0
    ok = 0 < ride <= day     # both, and the ride cap within the daily one; otherwise the app only quotes
    return {"per_ride_c": ride * 100 if ok else None, "per_day_c": day * 100 if ok else None}


def card(pid: str, r: dict, state: str = "", result: str = "") -> dict:
    """The ride (or cancellation) summary as a Grana Bot card."""
    cx = r.get("kind") == "cx"
    rows = [] if cx else [["De", r.get("pickup")], ["Para", r.get("dropoff")], ["Pagamento", r.get("payment")]]
    if not cx and r.get("wait_min") is not None:
        rows.append(["Espera", f"{r['wait_min']} min"])
    note = "" if cx else ("Táxi com taxímetro: o valor final depende do trajeto. " if r.get("is_range") else
                          "Se o preço subir até R$ 1 antes do pedido, o carro é chamado mesmo assim. ") + \
        "A cobrança é na sua conta da Uber."
    return {"id": pid, "title": "Cancelar a corrida?" if cx else r.get("option") or "Corrida",
            "highlight": r.get("fee") if cx else r.get("price"), "rows": rows, "note": note,
            "notice": ("A taxa mudou. Confira o valor novo." if cx else "O preço subiu. Confira o valor novo.") if r.get("rose") else "",
            "buttons": [{"action": "yes", "label": "Cancelar corrida" if cx else "Chamar o carro", "primary": True},
                        {"action": "no", "label": "Manter corrida" if cx else "Não chamar"}],
            "expires": int(r.get("ts") or 0) + CARD_TTL, "state": state, "result": result}


def _post_card(user, pid, summary) -> str:
    text = "Confira a taxa e decida no cartão." if summary.get("kind") == "cx" else "Confira a corrida e decida no cartão."
    return str(APP.say(text, card=card(pid, summary)).get("id") or "")


UBER = Uber(DATA, log=lambda **k: logger.info("%s", json.dumps(k, ensure_ascii=False, default=str)),
            notify=lambda user, text, cid: APP.say(text, cid=cid, notify=True),
            card=_post_card, nav=grana_kit.login_browser(), limits=_limits, wake=lambda user: grana_kit.keep_awake(),
            pending=Pending(str(DATA / "pending.json")))

RESULT = {"done": "Carro pedido. Eu aviso aqui quando houver motorista.", "cancelled": "Corrida cancelada.",
          "declined": "Nenhum carro foi chamado.", "kept": "A corrida continua.",
          "expired": "Este cartão venceu ou já foi usado. Se você tocou em Chamar o carro, confira a corrida antes de pedir outra."}


def _tap(p: dict) -> dict:
    pid = str(p.get("id") or "")
    with _TAP:
        if done := _DONE.get(pid):
            return {"card": done["card"]}
        item = UBER.pending.get(pid) or {}
        r = UBER.confirm(ME, pid) if p.get("action") == "yes" else UBER.decline(ME, pid)
        if r.get("new"):       # the price rose: another card, to decide again
            new = dict(r["new"])
            return {"card": card(new.pop("pid"), new)}
        state = r.get("state") or "expired"
        result = RESULT.get(state) or (r.get("error") or {}).get("message") or "Não deu certo."
        if r.get("reason"):
            result += " " + r["reason"]
        c = card(pid, item.get("summary") or {"option": "Corrida"}, "ok" if state in ("done", "cancelled") else "error"
                 if state in ("failed", "uncertain") else "", result)
        if item:
            _DONE[pid] = {"created": item["created"], "card": c}
        return {"card": c}


def _account(p: dict) -> dict:
    """The account block of the app screen: {connected, text, opening, session_id}."""
    e, lg = UBER.state(ME), UBER.login_state(ME)
    if e.get("connected"):
        name = (e.get("account") or {}).get("name")
        return {"connected": True, "text": f"Conectada{' como ' + name if name else ''}. " + (
            "Já dá para pedir corrida no chat." if e.get("can_request")
            else "Sem os dois tetos (o da corrida até o de 24 horas), o app só mostra preços.")}
    if lg.get("state") == "open":
        return {"connected": False, "opening": True, "session_id": lg.get("sid"),
                "text": "Entre na Uber na aba que abriu. Esta tela confirma sozinha quando terminar."}
    if lg.get("state") == "failed":
        return {"connected": False, "text": f"Não conectou: {lg.get('reason') or 'tente de novo'}."}
    return {"connected": False, "text": "Você entra no site da Uber numa aba e digita os códigos lá. "
                                        "Se ela oferecer escolha, use o código por SMS ou e-mail."}


def _connect(p: dict) -> dict:
    st, d = UBER.connect(ME)
    return {"session_id": d.get("sid")} if st == 200 else {"error": d.get("error") or "Não consegui abrir o navegador agora."}


RPC = {
    "summary": lambda p: {**UBER.state(ME), "ride": UBER.ride(ME), "spending": UBER.spending(ME)},
    "grana.card": _tap,
    "grana.leave_warning": lambda p: {"text": UBER.leave_warning(ME)},
    "grana.account": _account,
    "grana.account_connect": _connect,
    "grana.account_disconnect": lambda p: UBER.disconnect(ME),
}


def _status(a):
    rules = (HERE / "skills" / "uber" / "SKILL.md").read_text("utf-8").split("---", 2)[-1].strip()
    return {**UBER.state(ME), "ride": UBER.ride(ME), "rules": rules}


def _params(required=(), **props):
    return {"type": "object", "properties": {k: {"type": "string", "description": v} for k, v in props.items()},
            **({"required": list(required)} if required else {})}


_WAY = {"pickup": "endereço de saída", "dropoff": "endereço de chegada"}
_PAY = {"payment": "nome exato; só se a pessoa escolheu"}
_TOOLS = [
    ("uber_options", "Ver as opções e o preço de uma corrida (UberX, Taxi...) entre dois endereços. Não chama carro.",
     _params(("pickup", "dropoff"), **_WAY, **_PAY),
     lambda a: UBER.options(ME, a.get("pickup", ""), a.get("dropoff", ""), a.get("payment", "")), "🚗"),
    ("uber_request", "Preparar uma corrida: manda o cartão com preço e o botão Chamar o carro para a pessoa. "
     "Não chama carro sozinho — o carro só sai com o toque dela no cartão.",
     _params(("pickup", "dropoff", "option"), **_WAY, option="ex.: UberX", **_PAY),
     lambda a: UBER.request(ME, a.get("pickup", ""), a.get("dropoff", ""), a.get("option", ""), a.get("payment", "")), "🚕"),
    ("uber_cancel", "Mostrar a taxa e mandar o cartão de cancelamento da corrida atual. Só quando a pessoa pedir. "
     "Não cancela sozinho: quem cancela é o toque dela.", _params(), lambda a: UBER.cancel(ME), "🛑"),
    ("uber_ride", "Ler a corrida atual: motorista, carro, placa, PIN, previsão e fase.", _params(), lambda a: UBER.ride(ME), "📍"),
    ("uber_spending", "Quanto a pessoa gastou de Uber neste mês e as últimas corridas.", _params(), lambda a: UBER.spending(ME), "💸"),
    ("uber_status", "Se a conta da Uber está conectada, os tetos e se já dá para pedir. Chame primeiro. Traz as regras do app: "
     "siga-as. A conta se conecta em Apps → Uber, não em Conexões; casa e trabalho vêm da conta da Uber.", _params(), _status, "🔌"),
]


def register(ctx):
    for name, fn in RPC.items():
        ctx.register_rpc(name, lambda p, _fn=fn, **kw: _fn(p))
    ctx.register_skill("uber", HERE / "skills" / "uber" / "SKILL.md",
                       "Use quando o usuário fala de Uber, corrida, táxi, motorista, carro para ir a algum lugar.")
    for name, desc, params, fn, emoji in _TOOLS:
        ctx.register_tool(name=name, toolset="uber", schema={"name": name, "description": desc, "parameters": params},
                          handler=lambda args, _fn=fn, **kw: json.dumps(_fn(args or {}), ensure_ascii=False), emoji=emoji)
    if grana_kit.in_gateway():   # other processes load plugins too, and exit soon
        UBER.resume()      # a ride was under way when the engine restarted or reloaded the plugin
