"""Uber de ponta a ponta, sem rede: roteador de verdade <-> plugin de verdade, com a Uber falsa.
O bot prepara o cartão, ele cai na conversa, e só o toque na área logada chama o carro."""
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler

AQUI = os.path.dirname(os.path.abspath(__file__))
BOT = os.environ.get("GRANA_BOT", "")   # pasta do código do Grana Bot: este teste usa o roteador de verdade
if not os.path.isfile(os.path.join(BOT, "router", "router.py")):
    sys.exit("defina GRANA_BOT=<pasta do grana-bot> para rodar este teste")
sys.path[:0] = [AQUI, os.path.join(BOT, "router")]
CASA = tempfile.mkdtemp(prefix="uber-rotas-")
os.environ["HERMES_HOME"] = CASA
import router as R  # noqa: E402

os.mkdir(CASA + "/catalog")                          # the catalog of this test is this repository, not the published commit
os.symlink(os.path.dirname(AQUI), CASA + "/catalog/uber")
with open(CASA + "/catalog.json", "w") as f:
    json.dump({"apps": [{"id": "uber", "repo": "grana-capital/grana-bot-app-uber", "commit": "0" * 40}]}, f)
R.APPS.pasta, R.APPS.lista = CASA + "/catalog", CASA + "/catalog.json"
import uber_fake as FK  # noqa: E402
import uber_fake_fixtures as fx  # noqa: E402

import load  # noqa: E402

P = load.plugin()

BOM, FALHAS = 0, []


def ok(nome, cond, extra=""):
    global BOM
    BOM += bool(cond)
    if not cond:
        FALHAS.append(nome)
    print(("  ok   " if cond else "  FALHA ") + nome + (f"   ({extra})" if extra and not cond else ""))


EST = {"pessoa": {"apps": {"uber": {"versao": "0.2.0", "em": 1, "paginas": {"uber.html": {"id": "app.uber", "h": ""}}}}}}
R._llm_segredo = lambda: b"segredo-teste"
R.maq_token = lambda u: "maq-" + u + "-tok"
R.maq_user_do_token = lambda t: t[4:-4] if t.startswith("maq-") and t.endswith("-tok") else None
R._apps_ler = R.APPS._ler = lambda u: EST.get(u) or {}
R.conv_ler = lambda u, c: R.CONV.get((u, c))
R.conv_salvar = lambda u, c: None
R.conv_indice = lambda u: {"conv1": {"atualizada": 1}}
WA = []
R.wa_do_user = lambda u: "wa"
R.wa_proxy_enviar = lambda u, c: WA.append(c["text"]["body"]) or (200, b'{"messages": [{"id": "wamid.1"}]}')
R.avisos_canal = lambda u: "whatsapp"
R.CONV[("pessoa", "conv1")] = {"sid": None, "msgs": []}
R.na_fly = lambda u: True
R.fly_get = lambda *a, **k: 200
R.pag_indice = lambda u: {"app.uber": {}, "outra0000001": {}}
R._bucket_json = lambda *a, **k: {}
LOGADO = {"v": "pessoa"}
R.H._app_user = lambda self: LOGADO["v"]


class Maquina(BaseHTTPRequestHandler):
    """O que o canal grana-web faz com POST /servico."""

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        fn = Ctx.rpc.get(d["nome"]) if d["app"] == "uber" else None
        b = json.dumps(fn(d["params"], session_id=None) if fn else {}).encode()
        self.send_response(200 if fn else 404)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


def sobe(h):
    s = R.ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{s.server_port}"


B, M = sobe(R.H), sobe(Maquina)
R._conv_req = lambda u, rota, d: urllib.request.Request(f"{M}/{rota}", method="POST", data=json.dumps(d).encode())
P.grana_kit.ROUTER, P.grana_kit.TOKEN_FILE = B, CASA + "/token"
open(CASA + "/token", "w").write(R.maq_token("pessoa"))
P.DATA.mkdir(parents=True, exist_ok=True)


def tetos(a, b):
    (P.DATA / "config.json").write_text(json.dumps({"ride_cap": a, "daily_cap": b}))


def req(p, body, h=None):
    r = urllib.request.Request(B + p, method="POST", headers={"Content-Type": "application/json", **(h or {})},
                               data=json.dumps(body).encode())
    try:
        with urllib.request.urlopen(r, timeout=60) as x:
            return x.status, json.loads(x.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def cartoes():
    return [c for m in R.CONV[("pessoa", "conv1")]["msgs"] for c in m.get("cartoes") or []]


FAKE = FK.FakeUber()
P.UBER.opener, P.UBER.pause = FAKE.opener, lambda s: None
P.UBER._start_watch = lambda *a, **k: None
tetos(100, 300)
P.UBER._save_session(P.ME, {"ua": "Mozilla/5.0 (teste)", "cookies": FK.COOKIES, "account": {"uuid": fx.RIDER, "name": "Alex"},
                             "proofs": {"m": True, "riders": True}}, {})
maq = {"Authorization": "Bearer " + R.maq_token("pessoa")}


class Ctx:
    rpc = {}
    t = {}

    def register_tool(self, name, handler, **k):
        self.t[name] = handler

    def register_skill(self, *a):
        pass

    def register_rpc(self, name, fn):
        self.rpc[name] = fn


P.register(Ctx())
tool = lambda n, **a: json.loads(Ctx.t[n](a, task_id="x"))  # noqa: E731
CASA_A = {"pickup": "Casa", "dropoff": "Airport"}

print("1) o bot prepara; nenhuma ferramenta confirma")
ok("ferramentas", sorted(Ctx.t) == ["uber_cancel", "uber_options", "uber_request", "uber_ride", "uber_spending", "uber_status"])
ok("o estado traz as regras", "Pedir" in tool("uber_status")["rules"])
ok("cota", len(tool("uber_options", **CASA_A).get("options") or []) >= 2)
r = tool("uber_request", option="UberX", **CASA_A)
ok("prévia sem o id do cartão", r.get("preview") is True and "pid" not in json.dumps(r), str(r)[:200])
ok("cartão na conversa", len(cartoes()) == 1)
c = cartoes()[0]
ok("preço, trajeto, pagamento e botões", c["destaque"] == "R$ 50,00" and [x[0] for x in c["linhas"]][:3] == ["De", "Para", "Pagamento"]
   and [b["acao"] for b in c["botoes"]] == ["yes", "no"], str(c)[:300])
ok("nenhum carro", "TripRequest" not in FAKE.ops())

print("2) só o toque na área logada chama")
toque = {"id": c["id"], "acao": "yes", "cid": "conv1"}
LOGADO["v"] = None
ok("sem login: 401", req("/app/api/apps/uber/cartao", toque)[0] == 401)
LOGADO["v"] = "outro"
ok("outra conta: 404", req("/app/api/apps/uber/cartao", toque)[0] == 404)
LOGADO["v"] = "pessoa"
antes, R._em_curso = R._em_curso, lambda u: {"conv1": 1}
ok("bot no meio de um turno: espera", req("/app/api/apps/uber/cartao", toque)[0] == 409)
R._em_curso = antes
ok("ainda nenhum carro", "TripRequest" not in FAKE.ops())
s, d = req("/app/api/apps/uber/cartao", toque)
ok("chamou", s == 200 and d["cartao"]["estado"] == "ok" and "Carro pedido" in d["cartao"]["fim"], str(d)[:200])
ok("cartão gravado na conversa mudou", cartoes()[0]["fim"].startswith("Carro pedido"))
s, d = req("/app/api/apps/uber/cartao", toque)
ok("segundo toque: mesmo resultado, um carro só", d["cartao"]["estado"] == "ok" and FAKE.ops().count("TripRequest") == 1)
ok("id inventado não chama", req("/app/api/apps/uber/cartao", {**toque, "id": "inventado123"})[1]["cartao"]["fim"].startswith("Este cartão venceu"))

print("3) página, conta, avisos e tetos")
s, d = R.pag_dados("pessoa", "app.uber", "servico", {"nome": "summary"})
ok("a página lê o resumo", s == 200 and d["dados"]["connected"] and "spending" in d["dados"], str(d)[:200])
ok("a página não alcança o cartão", R.pag_dados("pessoa", "app.uber", "servico", {"nome": "card"})[0] == 404)
ok("página comum não alcança serviço", R.pag_dados("pessoa", "outra0000001", "servico", {"nome": "summary"})[0] == 404)
ok("conta conectada", req("/app/api/apps/uber/conta", {})[1].get("conectada") is True)
P.UBER.notify(P.ME, "O carro está na porta.", "conv1")
ok("aviso vai para a conversa e o WhatsApp", R.CONV[("pessoa", "conv1")]["msgs"][-1]["t"] == "O carro está na porta." and WA == ["O carro está na porta."])
P.UBER._wake(P.ME)
ok("pede máquina ligada", abs(__import__("time").time() - os.path.getmtime(CASA + "/.keep-awake")) < 5)
for a, b, nome in (("", "", "sem tetos"), (100, "", "um teto só"), (300, 100, "corrida maior que o dia")):
    tetos(a, b)
    ok(nome + ": só cota", tool("uber_status")["can_request"] is False)
ok("cartão de app não instalado é recusado", req("/m/conversa", {"card": {"app": "outro", "id": "abcdefgh1"}}, maq)[0] == 400)

print("4) remover sai da conta")
R.APPS.remover = lambda u, a, d: (200, {"ok": True})
s, d = R.app_apps_acao("pessoa", "uber", "remover", {})
ok("sessão apagada", s == 200 and not os.path.exists(P.DATA / "me" / "session.json"))

print(f"\n{BOM} ok, {len(FALHAS)} falhas")
sys.exit(1 if FALHAS else 0)
