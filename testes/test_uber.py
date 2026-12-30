"""Teste offline do app Uber: sessão cifrada no roteador, prévia que não chama carro, o toque da pessoa como
única porta do confirm, o preço que sobe, a resposta incerta que não se repete, os tetos, os gastos e o
acompanhamento da corrida. Nenhuma chamada de rede e nenhum carro de verdade (a Uber é a falsa do projeto).

Uso: python3 test_uber.py
"""
import json
import os
import sys
import tempfile
import threading
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [AQUI, os.path.dirname(AQUI)]
os.environ["HERMES_HOME"] = tempfile.mkdtemp(prefix="uber-home-")

from plugin import uber_app as UA  # noqa: E402
import uber_fake as FK  # noqa: E402
import uber_fake_fixtures as fx  # noqa: E402

FALHAS = []
BOM = 0
PIDS, MUDOU = [], []


def ok(nome, cond, extra=""):
    global BOM
    if cond:
        BOM += 1
        print("  ok   " + nome + (f"   ({extra})" if extra else ""))
    else:
        FALHAS.append(nome)
        print("  FALHA " + nome + (f"   ({extra})" if extra else ""))


def novo(fake=None, teto=10000, teto24=30000):
    base = tempfile.mkdtemp(prefix="uber-")
    fake = fake or FK.FakeUber()
    avisos, acordes = [], []
    u = UA.Uber(base, log=lambda **k: None, avisar=lambda user, t, cid: avisos.append((user, t)),
                acordar=lambda user: acordes.append(user), pend={}, opener=fake.opener,
                cartao=lambda user, pid, c: PIDS.append(pid) or "conv1", mudou=lambda user, cid, pid, c: MUDOU.append((pid, c)), pausa=lambda s: None)
    if teto:
        u.salvar_conf("pessoa", teto, teto24)
    return u, fake, avisos, acordes


def _sem_prova(u, user="pessoa"):
    """Grava uma sessão sem a prova dos dois sites: tem que ser recusada (e nada escrito)."""
    base = tempfile.mkdtemp(prefix="uber-sp-")
    v = UA.Uber(base, log=lambda **k: None, pend={}, pausa=lambda s: None)
    v._gravar_sessao(user, {"ua": "Mozilla/5.0 (teste)", "cookies": FK.COOKIES,
                            "conta": {"uuid": fx.RIDER, "nome": "Alex"}, "provas": {"m": True}}, {})
    return os.path.exists(os.path.join(base, user, "session.json"))


def entra(u, user="pessoa", uuid=None):
    u._gravar_sessao(user, {"ua": "Mozilla/5.0 (teste)", "cookies": FK.COOKIES,
                            "conta": {"uuid": uuid or fx.RIDER, "nome": "Alex"},
                            "provas": {"m": True, "riders": True}}, {})
    return u.estado(user)


print("1) sem sessão, sem teto")
u, fake, _, _ = novo(teto=None)
e = u.estado("pessoa")
ok("conta não conectada", e["conectado"] is False, str(e.get("estado")))
ok("sem teto não pode pedir", e["pode_pedir"] is False)
r = u.pedir("pessoa", "Casa", "Airport")
ok("pedir sem sessão recusa", "erro" in r and r["erro"]["erro"] in ("not_signed_in", "connection_required",
                                                                  "session_expired", "session_invalid"), str(r)[:90])
ok("nenhum carro pedido", "TripRequest" not in fake.ops())

print("2) tetos")
u, _, _, _ = novo()
for ruim, nome in (((1000, None), "só um teto"), ((5000, 3000), "corrida acima do de 24 h"), ((-1, 3000), "negativo"),
                   ((10**9, 10**9), "absurdo")):
    try:
        u.salvar_conf("pessoa", *ruim)
        ok("recusa " + nome, False)
    except UA.UberError:
        ok("recusa " + nome, True)
ok("aceita teto válido", u.salvar_conf("pessoa", 8000, 20000)["teto_corrida_c"] == 8000)

print("3) login: sessão gravada cifrada, com os dois sites provados")
u, fake, _, _ = novo()
e = entra(u)
ok("conta conectada", e["conectado"] is True, e.get("conta", {}).get("nome"))
ok("pode pedir com teto", e["pode_pedir"] is True)
sess = open(os.path.join(u.base, "pessoa", "session.json"), "rb").read()
ok("sessão cifrada em disco", b'"cookies"' not in sess and b"uber.com" not in sess and len(sess) > 40)
ok("login sem prova nos dois sites é recusado", _sem_prova(u) is False)

print("4) cotação mostra opções")
u, fake, _, _ = novo()
entra(u)
o = u.opcoes("pessoa", "Casa", "Airport")
ok("achou opções", isinstance(o.get("opcoes"), list) and len(o["opcoes"]) >= 2, str([x["nome"] for x in o.get("opcoes", [])]))
ok("mostra preço", any(x.get("preco") for x in o.get("opcoes", [])))
ok("mostra a forma de pagamento", bool(o.get("pagamento")), o.get("pagamento"))
ok("pulou o que só reserva", all(x["nome"] != "Elite" for x in o.get("opcoes", [])))
ok("cotação não pede carro", "TripRequest" not in fake.ops())

print("5) prévia: cartão e nenhum carro")
u, fake, _, _ = novo()
entra(u)
p = u.pedir("pessoa", "Casa", "Airport", "UberX")
VELHO = PIDS[-1] if PIDS else ""
ok("devolveu cartão", "cartao" in p, json.dumps(p.get("cartao", {}), ensure_ascii=False)[:110])
ok("cartão tem preço", "R$" in (p.get("cartao", {}).get("preco") or ""), p.get("cartao", {}).get("preco"))
ok("cartão tem id de uso único, que não volta para a máquina", len(PIDS[-1]) >= 12 and "pid" not in p)
ok("o token da biblioteca não sai", "confirm_token" not in json.dumps(p))
ok("a prévia NÃO pede carro", "TripRequest" not in fake.ops())
ok("aviso manda esperar o toque", "toque" in (p.get("aviso") or ""))

print("6) confirmar: só com o id, uma vez, do dono")
ok("id inventado não confirma", u.confirmar("pessoa", "nao-existe")["erro"]["erro"] == "confirm_invalid")
ok("outro usuário não confirma", u.confirmar("outro", PIDS[-1])["erro"]["erro"] == "confirm_invalid")
ok("ainda nenhum carro", "TripRequest" not in fake.ops())
r = u.confirmar("pessoa", PIDS[-1])
ok("confirmou e chamou o carro", r.get("ok") is True and r.get("trip_id") == fx.TRIP, str(r)[:90])
ok("mandou UM TripRequest", fake.ops().count("TripRequest") == 1)
r2 = u.confirmar("pessoa", PIDS[-1])
ok("o mesmo cartão não confirma duas vezes", r2["erro"]["erro"] == "confirm_invalid")
ok("e não mandou outro TripRequest", fake.ops().count("TripRequest") == 1)
ok("mostrou o carro no cartão", (r.get("corrida") or {}).get("name") == "UberX", str(r.get("corrida"))[:60])

print("7) preço subiu: pede de novo, não chama carro")
u, fake, _, _ = novo()
entra(u)
fake.quote_ttl = 1                              # o preço segurado pela Uber vence em 1 s (menos que a margem de 10 s)
p = u.pedir("pessoa", "Casa", "Airport", "UberX")
VELHO = PIDS[-1] if PIDS else ""
fake.prices = {"UberX": 9000, "Taxi": 4500}     # de R$ 50 para R$ 90
r = u.confirmar("pessoa", VELHO)
ok("recusou com price_rose", (r.get("erro") or {}).get("erro") == "price_rose", str(r)[:120])
ok("devolve cartão novo com o preço novo", (r.get("novo") or {}).get("preco") == "R$ 90,00" and r["novo"]["pid"] != VELHO)
ok("não chamou o carro", "TripRequest" not in fake.ops())
ok("o cartão velho não vale mais", u.confirmar("pessoa", VELHO)["erro"]["erro"] == "confirm_invalid")
fake.quote_ttl = 240
ok("o cartão novo chama o carro, uma vez", u.confirmar("pessoa", r["novo"]["pid"]).get("ok") is True
   and fake.ops().count("TripRequest") == 1)

print("7b) alta de até R$ 1: segue sem novo toque, dentro do teto")
for teto, preco, chama, nome in ((10000, 5001, True, "1 centavo"), (10000, 5100, True, "R$ 1,00"),
                                 (10000, 5101, False, "R$ 1,01"), (5050, 5100, False, "R$ 1,00 acima do teto")):
    u, fake, _, _ = novo(teto=teto)
    entra(u)
    fake.quote_ttl = 1
    u.pedir("pessoa", "Casa", "Airport", "UberX")
    fake.quote_ttl, fake.prices = 240, {"UberX": preco, "Taxi": 4500}
    r = u.confirmar("pessoa", PIDS[-1])
    ok(f"{nome}: {'chama' if chama else 'não chama'}", bool(r.get("ok")) is chama and fake.ops().count("TripRequest") == int(chama), str(r)[:140])
    if chama:
        ok("  e diz o preço que ficou", UA._brl(preco) in r.get("motivo", ""), r.get("motivo"))

print("8) teto da corrida barra antes de qualquer pedido")
u, fake, _, _ = novo(teto=4000, teto24=30000)     # R$ 40
entra(u)
r = u.pedir("pessoa", "Casa", "Airport", "UberX")  # R$ 50
ok("barrou pela prévia", (r.get("erro") or {}).get("erro") == "over_cap", str(r)[:110])
ok("sem TripRequest", "TripRequest" not in fake.ops())

print("9) resposta incerta: não repete, confere o status")
u, fake, _, _ = novo()
entra(u)
fake.override["TripRequest"] = lambda v: {"data": {"tripRequest": None}}   # a Uber não disse se aceitou
p = u.pedir("pessoa", "Casa", "Airport", "UberX")
VELHO = PIDS[-1] if PIDS else ""
r = u.confirmar("pessoa", PIDS[-1])
ok("devolveu outcome_unknown", (r.get("erro") or {}).get("erro") == "outcome_unknown", str(r)[:110])
ok("mandou só um TripRequest", fake.ops().count("TripRequest") == 1)
r2 = u.pedir("pessoa", "Casa", "Airport", "UberX")
ok("não deixa pedir de novo", (r2.get("erro") or {}).get("erro") in ("outcome_unknown", "request_unsettled"), str(r2)[:110])
c = u.corrida("pessoa")
ok("status continua legível", "erro" not in c and "ativa" in c, str(c)[:80])
ok("continua um TripRequest só", fake.ops().count("TripRequest") == 1)

print("10) gastos do mês")
u, fake, _, _ = novo()
entra(u)
MES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"][time.localtime().tm_mon - 1]
fake.override["Activities"] = lambda v: {"data": {"activities": {"cityID": 1, "past": {"activities": [
    {"uuid": fx.TRIP, "title": "Aeroporto", "subtitle": f"{MES} 1 • 9:00 AM", "description": "R$50.00",
     "cardURL": f"https://riders.uber.com/trips/{fx.TRIP}"}]}, "upcoming": {"activities": []}}}}
g = u.gastos("pessoa")
ok("somou o recibo", g.get("total_c") == 5000, str(g.get("total")))
ok("listou a corrida", len(g.get("corridas") or []) == 1, str(g.get("corridas"))[:90])

print("11) acompanhamento: motorista, desistência, carro novo, perto, na porta e recibo")
u, fake, avisos, acordes = novo()
entra(u)
fake.trip = {**fx.live_trip(), "clientStatus": "Dispatching", "driver": None, "vehicle": None, "pinVerification": None}
u._vigiar("pessoa", fx.TRIP, "conv1", intervalo=0.03)
def passo(trip):
    fake.trip = trip
    time.sleep(0.35)
passo(fake.trip)
passo({**fx.live_trip(), "eta": 7})
passo({**fx.live_trip(), "eta": 6})
passo({**fx.live_trip(), "clientStatus": "Dispatching", "driver": None, "vehicle": None})
novo_carro = {**fx.live_trip(), "driver": {"name": "Outro Motorista"}, "eta": 5,
              "vehicle": {"make": "Marca", "model": "Nova", "licensePlate": "YY1111"}}
passo(novo_carro)
ok("vigia fica gravada para sobreviver a reinício", os.path.exists(os.path.join(u.base, "pessoa", "vigia.json")))
passo({**novo_carro, "eta": 2})
passo({**novo_carro, "driver": {"name": "Outro Motorista", "status": "Arrived"}})
passo({**novo_carro, "clientStatus": "OnTrip"})
passo(None)
T = [a[1] for a in avisos]
for t in T:
    print("      ", t)
ok("avisou motorista, placa e PIN", "Driver Example" in T[0] and "XX0000" in T[0] and "PIN 0000" in T[0])
ok("previsão que muda não gera aviso", len(T) == 6, str(len(T)))
ok("avisou a desistência e o carro novo", "desistiu" in T[1] and "YY1111" in T[2])
ok("perto e na porta, uma vez cada", "perto" in T[3] and "na porta" in T[4])
ok("valor final do recibo", T[5].endswith("Valor final: R$ 50,00."), T[5])
ok("nenhum texto em inglês da Uber", not any("driver is" in t.lower() for t in T))
ok("não pediu carro no acompanhamento", "TripRequest" not in fake.ops())
ok("manteve a máquina acordada", len(acordes) >= 10, str(len(acordes)))
ok("terminou e limpou", not os.path.exists(os.path.join(u.base, "pessoa", "vigia.json")))
u._guardar_vigia("pessoa", {"trip": fx.TRIP, "cid": "conv1", "inicio": time.time(), "quem": "Driver Example|XX0000", "teve": True, "pin": "0000"})
fake.trip = {**fx.live_trip(), "eta": 9}
avisos.clear()
ok("retoma depois de reiniciar", u.retomar() == 1)
time.sleep(0.3)
ok("sem repetir o motorista já avisado", avisos == [], str(avisos))

print("11b) plugin recarregado no meio: um acompanhamento só, e o login aberto não se perde")


def outro(u, avisos):
    return UA.Uber(u.base, log=lambda **k: None, avisar=lambda user, t, cid: avisos.append((user, t)), pend={},
                   opener=u.opener, pausa=lambda s: None)


u, fake, avisos, _ = novo()
entra(u)
fake.trip = {**fx.live_trip(), "eta": 9}
u._vigiar("pessoa", fx.TRIP, "conv1", intervalo=0.03)
time.sleep(0.3)
v = outro(u, avisos)
real = v._vigiar
v._vigiar = lambda *a, **k: real(*a, **{**k, "intervalo": 0.03})
ok("o novo assume", v.retomar() == 1)
time.sleep(0.3)
ok("o velho para", "pessoa" not in u._vigias and "pessoa" in v._vigias)
fake.trip = {**fx.live_trip(), "driver": {"name": "Driver Example", "status": "Arrived"}}
time.sleep(0.3)
ok("cada aviso sai uma vez", len(avisos) == 2, str(avisos))
v.desconectar("pessoa")
time.sleep(0.2)
ok("desconectar encerra", "pessoa" not in v._vigias)

u, fake, avisos, _ = novo()
job = {"estado": "aberto", "sid": "s-1", "inicio": time.time()}
u._login_guardar("pessoa", job)
v = outro(u, avisos)
ok("o novo vê a aba aberta", v.login_estado("pessoa")["estado"] == "aberto" and v.login_estado("pessoa")["sid"] == "s-1")
ok("antes do login: sem conta", v.estado("pessoa")["conectado"] is False)
u._gravar_sessao("pessoa", {"ua": "Mozilla/5.0 (teste)", "cookies": FK.COOKIES, "conta": {"uuid": fx.RIDER, "nome": "Alex"},
                           "provas": {"m": True, "riders": True}}, job)
ok("login terminado pelo velho vale no novo", v.estado("pessoa")["conectado"] is True, str(v.estado("pessoa"))[:120])
u._login_guardar("pessoa", {**job, "estado": "aberto"})
f = os.path.join(u.base, "pessoa", "login.json")
d = json.load(open(f))
json.dump({**d, "processo": "outro"}, open(f, "w"))
ok("motor reiniciado: libera novo login", v.login_estado("pessoa")["estado"] == "falhou")

print("11c) batimento: renova durante o trabalho e para quando ele acaba")
u, _, _, acordes = novo()
UA.BATIMENTO = 0.02
with u._acordada("pessoa", 5):
    time.sleep(0.2)
n = len(acordes)
time.sleep(0.15)
ok("bate enquanto roda", n >= 4, str(n))
ok("para ao terminar", len(acordes) <= n + 1)
with u._acordada("pessoa", 0.05):
    time.sleep(0.2)
    n = len(acordes)
    time.sleep(0.1)
    ok("trabalho travado: para no limite", len(acordes) == n)
UA.BATIMENTO = 20

print("12) desconectar apaga a sessão e o histórico do app")
u, fake, _, _ = novo()
entra(u)
u.pedir("pessoa", "Casa", "Airport", "UberX")
u.desconectar("pessoa")
ok("sessão apagada", not os.path.exists(os.path.join(u.base, "pessoa", "session.json")))
ok("o registro de pedidos fica: sair e entrar não zera o teto de 24 h", os.path.exists(os.path.join(u.base, "pessoa", "booking.json")))
ok("não conectado depois", u.estado("pessoa")["conectado"] is False)

ok("dá para conectar de novo, com outra conta", entra(u)["conectado"] is True)

print("13) pagamento: para e avisa, nunca troca sozinho")
u, fake, _, _ = novo()
entra(u)
sem = fx.user()
sem["currentUser"]["lastSelectedPaymentProfileUuid"] = "00000000-0000-4000-8000-0000000000ff"   # ex.: NuPay
fake.override["CurrentUserRidersWeb"] = {"data": sem}
n = len(PIDS)
for r in (u.opcoes("pessoa", "Casa", "Airport"), u.pedir("pessoa", "Casa", "Airport", "UberX")):
    ok("sem a forma padrão: recusa e lista", r.get("erro", {}).get("erro") == "pagamento_indefinido" and r["erro"]["formas"])
ok("e não criou cartão", len(PIDS) == n)
ok("cota com a forma que a pessoa escolheu", u.opcoes("pessoa", "Casa", "Airport", "Cash").get("pagamento") == "Cash")
r = u.pedir("pessoa", "Casa", "Airport", "UberX", "Cash")
ok("com a escolha da pessoa, usa a escolhida", r.get("cartao", {}).get("pagamento") == "Cash", str(r)[:90])
ok("nome parecido não vale", "erro" in u.pedir("pessoa", "Casa", "Airport", "UberX", "cas"))

print("13b) NuPay: a Uber usa e não lista; o nome vem do recibo")
NU = "00000000-0000-4000-8000-0000000000ff"


def nupay(tipo="Personal", pago_com=NU, padrao=NU):
    u, fake, _, _ = novo()
    entra(u)
    c = fx.user()
    c["currentUser"]["lastSelectedPaymentProfileUuid"] = NU
    c["currentUser"]["profiles"][0].update(defaultPaymentProfileUuid=padrao, type=tipo)
    fake.override["CurrentUserRidersWeb"] = {"data": c}
    v = fx.trip()
    v["getTrip"]["trip"]["paymentProfileUUID"] = pago_com
    fake.override["GetTrip"] = {"data": v}
    r = fx.receipt()
    r["getReceipt"]["receiptData"] = r["getReceipt"]["receiptData"].replace("Visa <b>0000</b>", "NuPay")
    fake.override["GetReceipt"] = {"data": r}
    return u, fake


u, fake = nupay()
ok("cota com NuPay", u.opcoes("pessoa", "Casa", "Airport").get("pagamento") == "NuPay")
n = fake.ops().count("GetReceipt")
r = u.pedir("pessoa", "Casa", "Airport", "UberX", "nupay")
ok("pedir pelo nome funciona e o cartão mostra NuPay", r.get("cartao", {}).get("pagamento") == "NuPay", str(r)[:90])
ok("não lê o recibo de novo", fake.ops().count("GetReceipt") == n == 1)
ok("confirma com o id do NuPay", u.confirmar("pessoa", PIDS[-1]).get("ok") is True
   and next(v for o, _, v in fake.sent if o == "TripRequest")["payment"]["paymentProfileUUID"] == NU)
for kw, nome in (({"pago_com": "outro"}, "nenhuma corrida paga com ela"), ({"padrao": "outro"}, "não é a padrão do perfil pessoal"),
                 ({"tipo": "Business"}, "perfil de empresa")):
    u, fake = nupay(**kw)
    ok("para e avisa: " + nome, u.opcoes("pessoa", "Casa", "Airport").get("erro", {}).get("erro") == "pagamento_indefinido")

print("14) endereço")
u, fake, _, _ = novo()
entra(u)
o = u.opcoes("pessoa", "casa", "Airport")
ok("mostra o endereço, não o apelido", "Example Road" in o["origem"] and o["destino"].startswith("Example Airport"), o["origem"])
ok("trabalho sem lugar salvo: pergunta", u.opcoes("pessoa", "casa", "trabalho")["erro"]["erro"] == "place_not_found")
r = u.opcoes("pessoa", "casa", "Example International Airport")
ok("aeroporto com vários terminais: pede o terminal", r["erro"]["erro"] == "terminal_needed" and len(r["erro"]["terminais"]) == 2, str(r)[:90])

print("15) cancelar: taxa antes, e só com o toque")
u, fake, _, _ = novo()
entra(u)
ok("sem corrida: diz que não achou", u.cancelar("pessoa")["erro"]["erro"] == "no_active_trip")
fake.trip = fx.live_trip()
fake.override["CancellationInformation"] = lambda v: {"data": {"cancellationInformation": {"title": "x", "chargeFee": "R$7.50", "messages": []}}}
r = u.cancelar("pessoa")
ok("mostra a taxa", r.get("cartao", {}).get("taxa") == "Taxa de cancelamento: R$ 7,50", str(r)[:90])
ok("nada cancelado ainda", "TripCancel" not in fake.ops())
u.recusar("pessoa", PIDS[-1])
ok("manter não cancela, e o cartão morre", u.confirmar("pessoa", PIDS[-1])["estado"] == "vencido" and "TripCancel" not in fake.ops())
u.cancelar("pessoa")
r = u.confirmar("pessoa", PIDS[-1])
ok("o toque cancela, uma vez", r.get("estado") == "cancelada" and fake.ops().count("TripCancel") == 1, str(r)[:80])

print("15b) aviso que muda não impede; taxa que muda pede de novo")


def aviso(fee, msg):
    fake.override["CancellationInformation"] = lambda v: {"data": {"cancellationInformation": {
        "title": "Cancel trip?", "chargeFee": fee, "messages": [msg]}}}


for fee in (False, "R$7.50"):
    u, fake, _, _ = novo()
    entra(u)
    fake.trip = fx.live_trip()
    aviso(fee, "We're almost finished finding your ride.")
    u.cancelar("pessoa")
    aviso(fee, "Your driver is on the way.")
    r = u.confirmar("pessoa", PIDS[-1])
    ok(f"taxa {fee}, texto mudou: cancela", r.get("estado") == "cancelada" and fake.ops().count("TripCancel") == 1, str(r)[:120])
u, fake, _, _ = novo()
entra(u)
fake.trip = fx.live_trip()
aviso(False, "a")
u.cancelar("pessoa")
aviso("R$7.50", "b")
r = u.confirmar("pessoa", PIDS[-1])
ok("taxa nova: não cancela e mostra o valor novo", "TripCancel" not in fake.ops() and r.get("novo", {}).get("taxa") == "Taxa de cancelamento: R$ 7,50", str(r)[:160])
ok("o cartão novo cancela", u.confirmar("pessoa", r["novo"]["pid"]).get("estado") == "cancelada" and fake.ops().count("TripCancel") == 1)

print("16) login: a prova é lida nos dois sites")
u, fake, _, _ = novo()
d = {"ua": "Mozilla/5.0 (teste)", "cookies": FK.COOKIES}
job = {}
u._gravar_sessao("pessoa", u._provar("pessoa", d), job)
ok("conta lida nos dois: conectado", job.get("estado") == "pronto" and u.estado("pessoa")["conectado"], str(job))
for op, site in (("GetStatus", "m.uber.com"), ("CurrentUserRidersWeb", "riders.uber.com")):
    u, fake, _, _ = novo()
    fake.override[op] = (401, "{}")
    job = {}
    u._gravar_sessao("pessoa", u._provar("pessoa", d), job)
    ok(site + " recusou: não conecta", job.get("estado") == "falhou" and not u.estado("pessoa")["conectado"])

print("17) dois toques ao mesmo tempo")
u, fake, _, _ = novo()
entra(u)
u.pedir("pessoa", "Casa", "Airport", "UberX")
res = []
ts = [threading.Thread(target=lambda: res.append(u.confirmar("pessoa", PIDS[-1]))) for _ in range(6)]
[t.start() for t in ts]
[t.join() for t in ts]
ok("um pedido só", sum(bool(r.get("ok")) for r in res) == 1 and fake.ops().count("TripRequest") == 1)
r = u.pedir("pessoa", "Casa", "Airport", "UberX")
ok("logo depois, não deixa pedir outro", "erro" in r, str(r)[:80])

print()
print(f"{BOM} ok, {len(FALHAS)} falhas")
if FALHAS:
    print("falharam:", ", ".join(FALHAS))
    sys.exit(1)
print("TUDO OK")
