"""Plugin do app Uber: ferramentas do bot e SERVICOS, que o Grana Smart chama para a página, o cartão e a conta.
Nenhuma ferramenta confirma corrida: só o serviço `cartao`, chamado pelo toque da pessoa."""
import json
import logging
import sys
import threading
from pathlib import Path

from . import grana
from .uber_app import TETO_TTL, Uber

logger = logging.getLogger(__name__)
AQUI = Path(__file__).parent
EU = "eu"      # a máquina é de uma pessoa só
_TOQUE = threading.Lock()
_FEITOS = grana.Pendentes(f"{grana.HOME}/apps-dados/uber/feitos.json")   # o segundo toque recebe o mesmo resultado


def _tetos() -> dict:
    try:
        c = json.loads((AQUI / "config.json").read_text("utf-8"))
        a, b = int(c.get("teto_corrida") or 0), int(c.get("teto_dia") or 0)
    except (OSError, ValueError, TypeError):
        a = b = 0
    ok = 0 < a <= b     # os dois, e o da corrida cabendo no do dia; senão o app só cota
    return {"teto_corrida_c": a * 100 if ok else None, "teto_24h_c": b * 100 if ok else None}


def cartao(pid: str, r: dict, estado: str = "", fim: str = "") -> dict:
    """Resumo da corrida (ou do cancelamento) no formato do cartão comum do Grana Smart."""
    cx = r.get("tipo") == "cx"
    linhas = [] if cx else [["De", r.get("origem")], ["Para", r.get("destino")], ["Pagamento", r.get("pagamento")]]
    if not cx and r.get("espera_min") is not None:
        linhas.append(["Espera", f"{r['espera_min']} min"])
    nota = "" if cx else ("Táxi com taxímetro: o valor final depende do trajeto. " if r.get("faixa") else
                              "Se o preço subir até R$ 1 antes do pedido, o carro é chamado mesmo assim. ") + \
        "A cobrança é na sua conta da Uber."
    return {"app": "uber", "id": pid, "titulo": "Cancelar a corrida?" if cx else r.get("opcao") or "Corrida",
            "destaque": r.get("taxa") if cx else r.get("preco"), "linhas": linhas, "nota": nota,
            "aviso": ("A taxa mudou. Confira o valor novo." if cx else "O preço subiu. Confira o valor novo.") if r.get("subiu") else "",
            "botoes": [{"acao": "sim", "rotulo": "Cancelar corrida" if cx else "Chamar o carro", "pri": True},
                       {"acao": "nao", "rotulo": "Manter corrida" if cx else "Não chamar"}],
            "vence": int(r.get("ts") or 0) + TETO_TTL, "estado": estado, "fim": fim}


def _por_cartao(user, pid, resumo) -> str:
    texto = "Confira a taxa e decida no cartão." if resumo.get("tipo") == "cx" else "Confira a corrida e decida no cartão."
    return str(grana.conversa({"cartao": cartao(pid, resumo), "texto": texto}).get("id") or "")


UBER = Uber(f"{grana.HOME}/apps-dados/uber", log=lambda **k: logger.info("%s", json.dumps(k, ensure_ascii=False, default=str)),
            avisar=lambda user, texto, cid: grana.conversa({"texto": texto, "cid": cid, "whatsapp": True}),
            cartao=_por_cartao, nav=grana.Navegador(), conf=_tetos,
            acordar=lambda user: grana.manter_acordada(),
            pend=grana.Pendentes(f"{grana.HOME}/apps-dados/uber/pendentes.json"))

FIM = {"feito": "Carro pedido. Eu aviso aqui quando houver motorista.", "cancelada": "Corrida cancelada.",
       "recusado": "Nenhum carro foi chamado.", "mantida": "A corrida continua.",
       "vencido": "Este cartão venceu ou já foi usado. Se você tocou em Chamar o carro, confira a corrida antes de pedir outra."}


def _toque(p: dict) -> dict:
    pid = str(p.get("id") or "")
    with _TOQUE:
        if feito := _FEITOS.get(pid):
            return {"cartao": feito["cartao"]}
        item = UBER.pend.get(pid) or {}
        r = UBER.confirmar(EU, pid) if p.get("acao") == "sim" else UBER.recusar(EU, pid)
        if r.get("novo"):       # preço subiu: outro cartão, para decidir de novo
            novo = dict(r["novo"])
            return {"cartao": cartao(novo.pop("pid"), novo)}
        estado = r.get("estado") or "vencido"
        fim = FIM.get(estado) or (r.get("erro") or {}).get("mensagem") or "Não deu certo."
        if r.get("motivo"):
            fim += " " + r["motivo"]
        c = cartao(pid, item.get("resumo") or {"opcao": "Corrida"}, "ok" if estado in ("feito", "cancelada") else "erro"
                   if estado in ("falhou", "incerto") else "", fim)
        if item:
            _FEITOS[pid] = {"criado": item["criado"], "cartao": c}
        return {"cartao": c}


def _conta(p: dict) -> dict:
    """Bloco "Conta" da tela do app: {conectada, texto, abrindo, sid}."""
    e, lg = UBER.estado(EU), UBER.login_estado(EU)
    if e.get("conectado"):
        nome = (e.get("conta") or {}).get("nome")
        return {"conectada": True, "texto": f"Conectada{' como ' + nome if nome else ''}. " + (
            "Já dá para pedir corrida no chat." if e.get("pode_pedir")
            else "Sem os dois tetos (o da corrida até o de 24 horas), o app só mostra preços.")}
    if lg.get("estado") == "aberto":
        return {"conectada": False, "abrindo": True, "sid": lg.get("sid"),
                "texto": "Entre na Uber na aba que abriu. Esta tela confirma sozinha quando terminar."}
    if lg.get("estado") == "falhou":
        return {"conectada": False, "texto": f"Não conectou: {lg.get('motivo') or 'tente de novo'}."}
    return {"conectada": False, "texto": "Você entra no site da Uber numa aba e digita os códigos lá. "
                                         "Se ela oferecer escolha, use o código por SMS ou e-mail."}


def _entrar(p: dict) -> dict:
    st, d = UBER.conectar(EU)
    return {"sid": d.get("sid")} if st == 200 else {"erro": d.get("erro") or "Não consegui abrir o navegador agora."}


SERVICOS = {
    "resumo": lambda p: {**UBER.estado(EU), "corrida": UBER.corrida(EU), "gastos": UBER.gastos(EU)},
    "cartao": _toque,
    "conta": _conta,
    "conta_entrar": _entrar,
    "conta_sair": lambda p: UBER.desconectar(EU),
}


def _opcoes(a):
    return UBER.opcoes(EU, a.get("origem", ""), a.get("destino", ""), a.get("pagamento", ""))


def _pedir(a):
    return UBER.pedir(EU, a.get("origem", ""), a.get("destino", ""), a.get("opcao", ""), a.get("pagamento", ""))


def _cancelar(a):
    return UBER.cancelar(EU)


def _corrida(a):
    return UBER.corrida(EU)


def _gastos(a):
    return UBER.gastos(EU)


def _estado(a):
    regras = (AQUI / "skills" / "uber" / "SKILL.md").read_text("utf-8").split("---", 2)[-1].strip()
    return {**UBER.estado(EU), "corrida": UBER.corrida(EU), "regras": regras}


_TOOLS = [
    ("uber_opcoes", "Ver as opções e o preço de uma corrida (UberX, Taxi...) entre dois endereços. Não chama carro.",
     {"type": "object", "properties": {"origem": {"type": "string", "description": "endereço de saída"},
                                       "destino": {"type": "string", "description": "endereço de chegada"},
                                       "pagamento": {"type": "string", "description": "nome exato; só se a pessoa escolheu"}},
      "required": ["origem", "destino"]}, _opcoes, "🚗"),
    ("uber_pedir", "Preparar uma corrida: manda o cartão com preço e o botão Chamar o carro para a pessoa. "
     "Não chama carro sozinho — o carro só sai com o toque dela no cartão.",
     {"type": "object", "properties": {"origem": {"type": "string"}, "destino": {"type": "string"},
                                       "opcao": {"type": "string", "description": "ex.: UberX"},
                                       "pagamento": {"type": "string", "description": "nome exato; só se a pessoa escolheu"}},
      "required": ["origem", "destino", "opcao"]}, _pedir, "🚕"),
    ("uber_cancelar", "Mostrar a taxa e mandar o cartão de cancelamento da corrida atual. Só quando a pessoa pedir. "
     "Não cancela sozinho: quem cancela é o toque dela.", {"type": "object", "properties": {}}, _cancelar, "🛑"),
    ("uber_corrida", "Ler a corrida atual: motorista, carro, placa, PIN, previsão e fase.", {"type": "object", "properties": {}}, _corrida, "📍"),
    ("uber_gastos", "Quanto a pessoa gastou de Uber neste mês e as últimas corridas.", {"type": "object", "properties": {}}, _gastos, "💸"),
    ("uber_estado", "Se a conta da Uber está conectada, os tetos e se já dá para pedir. Chame primeiro. Traz as regras do app: siga-as. A conta se conecta em Apps → Uber, não em Conexões; casa e trabalho vêm da conta da Uber.", {"type": "object", "properties": {}}, _estado, "🔌"),
]


def register(ctx):
    ctx.register_skill("uber", Path(__file__).parent / "skills" / "uber" / "SKILL.md",
                       "Use quando o usuário fala de Uber, corrida, táxi, motorista, carro para ir a algum lugar.")
    for nome, desc, params, fn, emoji in _TOOLS:
        ctx.register_tool(name=nome, toolset="uber", schema={"name": nome, "description": desc, "parameters": params},
                          handler=lambda args, _fn=fn, **kw: json.dumps(_fn(args or {}), ensure_ascii=False), emoji=emoji)
    if "gateway" in " ".join(sys.argv[:2]):   # outros processos também carregam plugins e morrem logo
        UBER.retomar()      # corrida em andamento quando o motor reiniciou ou recarregou o plugin
