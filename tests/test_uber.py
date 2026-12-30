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
sys.path.insert(0, AQUI)
os.environ["HERMES_HOME"] = tempfile.mkdtemp(prefix="uber-home-")

import load  # noqa: E402

P = load.plugin()
UA = sys.modules["app_uber.uber_app"]
import uber_fake as FK  # noqa: E402
import uber_fake_fixtures as fx  # noqa: E402

FAILURES = []
PASSED = 0
PIDS, CHANGED = [], []


def ok(name, cond, extra=""):
    global PASSED
    if cond:
        PASSED += 1
        print("  ok   " + name + (f"   ({extra})" if extra else ""))
    else:
        FAILURES.append(name)
        print("  FALHA " + name + (f"   ({extra})" if extra else ""))


def new(fake=None, ride_cap=10000, day_cap=30000):
    base = tempfile.mkdtemp(prefix="uber-")
    fake = fake or FK.FakeUber()
    notices, wakes = [], []
    u = UA.Uber(base, log=lambda **k: None, notify=lambda user, t, cid: notices.append((user, t)),
                wake=lambda user: wakes.append(user), pending={}, opener=fake.opener,
                card=lambda user, pid, c: PIDS.append(pid) or "conv1", changed=lambda user, cid, pid, c: CHANGED.append((pid, c)), pause=lambda s: None)
    if ride_cap:
        u.save_limits("pessoa", ride_cap, day_cap)
    return u, fake, notices, wakes


def _without_proof(u, user="pessoa"):
    """Grava uma sessão sem a prova dos dois sites: tem que ser recusada (e nada escrito)."""
    base = tempfile.mkdtemp(prefix="uber-sp-")
    v = UA.Uber(base, log=lambda **k: None, pending={}, pause=lambda s: None)
    v._save_session(user, {"ua": "Mozilla/5.0 (teste)", "cookies": FK.COOKIES,
                            "account": {"uuid": fx.RIDER, "name": "Alex"}, "proofs": {"m": True}}, {})
    return os.path.exists(os.path.join(base, user, "session.json"))


def sign_in(u, user="pessoa", uuid=None):
    u._save_session(user, {"ua": "Mozilla/5.0 (teste)", "cookies": FK.COOKIES,
                            "account": {"uuid": uuid or fx.RIDER, "name": "Alex"},
                            "proofs": {"m": True, "riders": True}}, {})
    return u.state(user)


print("1) sem sessão, sem teto")
u, fake, _, _ = new(ride_cap=None)
e = u.state("pessoa")
ok("conta não conectada", e["connected"] is False, str(e.get("state")))
ok("sem teto não pode pedir", e["can_request"] is False)
r = u.request("pessoa", "Casa", "Airport")
ok("pedir sem sessão recusa", "error" in r and r["error"]["error"] in ("not_signed_in", "connection_required",
                                                                  "session_expired", "session_invalid"), str(r)[:90])
ok("nenhum carro pedido", "TripRequest" not in fake.ops())

print("2) tetos")
u, _, _, _ = new()
for bad, name in (((1000, None), "só um teto"), ((5000, 3000), "corrida acima do de 24 h"), ((-1, 3000), "negativo"),
                   ((10**9, 10**9), "absurdo")):
    try:
        u.save_limits("pessoa", *bad)
        ok("recusa " + name, False)
    except UA.UberError:
        ok("recusa " + name, True)
ok("aceita teto válido", u.save_limits("pessoa", 8000, 20000)["per_ride_c"] == 8000)

print("3) login: sessão gravada cifrada, com os dois sites provados")
u, fake, _, _ = new()
e = sign_in(u)
ok("conta conectada", e["connected"] is True, e.get("account", {}).get("name"))
ok("pode pedir com teto", e["can_request"] is True)
sess = open(os.path.join(u.base, "pessoa", "session.json"), "rb").read()
ok("sessão cifrada em disco", b'"cookies"' not in sess and b"uber.com" not in sess and len(sess) > 40)
ok("login sem prova nos dois sites é recusado", _without_proof(u) is False)

print("4) cotação mostra opções")
u, fake, _, _ = new()
sign_in(u)
o = u.options("pessoa", "Casa", "Airport")
ok("achou opções", isinstance(o.get("options"), list) and len(o["options"]) >= 2, str([x["name"] for x in o.get("options", [])]))
ok("mostra preço", any(x.get("price") for x in o.get("options", [])))
ok("mostra a forma de pagamento", bool(o.get("payment")), o.get("payment"))
ok("pulou o que só reserva", all(x["name"] != "Elite" for x in o.get("options", [])))
ok("cotação não pede carro", "TripRequest" not in fake.ops())

print("5) prévia: cartão e nenhum carro")
u, fake, _, _ = new()
sign_in(u)
p = u.request("pessoa", "Casa", "Airport", "UberX")
OLD = PIDS[-1] if PIDS else ""
ok("devolveu cartão", "card" in p, json.dumps(p.get("card", {}), ensure_ascii=False)[:110])
ok("cartão tem preço", "R$" in (p.get("card", {}).get("price") or ""), p.get("card", {}).get("price"))
ok("cartão tem id de uso único, que não volta para a máquina", len(PIDS[-1]) >= 12 and "pid" not in p)
ok("o token da biblioteca não sai", "confirm_token" not in json.dumps(p))
ok("a prévia NÃO pede carro", "TripRequest" not in fake.ops())
ok("aviso manda esperar o toque", "toque" in (p.get("notice") or ""))

print("6) confirmar: só com o id, uma vez, do dono")
ok("id inventado não confirma", u.confirm("pessoa", "nao-existe")["error"]["error"] == "confirm_invalid")
ok("outro usuário não confirma", u.confirm("outro", PIDS[-1])["error"]["error"] == "confirm_invalid")
ok("ainda nenhum carro", "TripRequest" not in fake.ops())
r = u.confirm("pessoa", PIDS[-1])
ok("confirmou e chamou o carro", r.get("ok") is True and r.get("trip_id") == fx.TRIP, str(r)[:90])
ok("mandou UM TripRequest", fake.ops().count("TripRequest") == 1)
r2 = u.confirm("pessoa", PIDS[-1])
ok("o mesmo cartão não confirma duas vezes", r2["error"]["error"] == "confirm_invalid")
ok("e não mandou outro TripRequest", fake.ops().count("TripRequest") == 1)
ok("mostrou o carro no cartão", (r.get("ride") or {}).get("name") == "UberX", str(r.get("ride"))[:60])

print("7) preço subiu: pede de novo, não chama carro")
u, fake, _, _ = new()
sign_in(u)
fake.quote_ttl = 1                              # o preço segurado pela Uber vence em 1 s (menos que a margem de 10 s)
p = u.request("pessoa", "Casa", "Airport", "UberX")
OLD = PIDS[-1] if PIDS else ""
fake.prices = {"UberX": 9000, "Taxi": 4500}     # de R$ 50 para R$ 90
r = u.confirm("pessoa", OLD)
ok("recusou com price_rose", (r.get("error") or {}).get("error") == "price_rose", str(r)[:120])
ok("devolve cartão novo com o preço novo", (r.get("new") or {}).get("price") == "R$ 90,00" and r["new"]["pid"] != OLD)
ok("não chamou o carro", "TripRequest" not in fake.ops())
ok("o cartão velho não vale mais", u.confirm("pessoa", OLD)["error"]["error"] == "confirm_invalid")
fake.quote_ttl = 240
ok("o cartão novo chama o carro, uma vez", u.confirm("pessoa", r["new"]["pid"]).get("ok") is True
   and fake.ops().count("TripRequest") == 1)

print("7b) alta de até R$ 1: segue sem novo toque, dentro do teto")
for ride_cap, price, calls, name in ((10000, 5001, True, "1 centavo"), (10000, 5100, True, "R$ 1,00"),
                                 (10000, 5101, False, "R$ 1,01"), (5050, 5100, False, "R$ 1,00 acima do teto")):
    u, fake, _, _ = new(ride_cap=ride_cap)
    sign_in(u)
    fake.quote_ttl = 1
    u.request("pessoa", "Casa", "Airport", "UberX")
    fake.quote_ttl, fake.prices = 240, {"UberX": price, "Taxi": 4500}
    r = u.confirm("pessoa", PIDS[-1])
    ok(f"{name}: {'calls' if calls else 'não chama'}", bool(r.get("ok")) is calls and fake.ops().count("TripRequest") == int(calls), str(r)[:140])
    if calls:
        ok("  e diz o preço que ficou", UA._brl(price) in r.get("reason", ""), r.get("reason"))

print("8) teto da corrida barra antes de qualquer pedido")
u, fake, _, _ = new(ride_cap=4000, day_cap=30000)     # R$ 40
sign_in(u)
r = u.request("pessoa", "Casa", "Airport", "UberX")  # R$ 50
ok("barrou pela prévia", (r.get("error") or {}).get("error") == "over_cap", str(r)[:110])
ok("sem TripRequest", "TripRequest" not in fake.ops())

print("9) resposta incerta: não repete, confere o status")
u, fake, _, _ = new()
sign_in(u)
fake.override["TripRequest"] = lambda v: {"data": {"tripRequest": None}}   # a Uber não disse se aceitou
p = u.request("pessoa", "Casa", "Airport", "UberX")
OLD = PIDS[-1] if PIDS else ""
r = u.confirm("pessoa", PIDS[-1])
ok("devolveu outcome_unknown", (r.get("error") or {}).get("error") == "outcome_unknown", str(r)[:110])
ok("mandou só um TripRequest", fake.ops().count("TripRequest") == 1)
r2 = u.request("pessoa", "Casa", "Airport", "UberX")
ok("não deixa pedir de novo", (r2.get("error") or {}).get("error") in ("outcome_unknown", "request_unsettled"), str(r2)[:110])
c = u.ride("pessoa")
ok("status continua legível", "error" not in c and "active" in c, str(c)[:80])
ok("continua um TripRequest só", fake.ops().count("TripRequest") == 1)

print("10) gastos do mês")
u, fake, _, _ = new()
sign_in(u)
MES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"][time.localtime().tm_mon - 1]
fake.override["Activities"] = lambda v: {"data": {"activities": {"cityID": 1, "past": {"activities": [
    {"uuid": fx.TRIP, "title": "Aeroporto", "subtitle": f"{MES} 1 • 9:00 AM", "description": "R$50.00",
     "cardURL": f"https://riders.uber.com/trips/{fx.TRIP}"}]}, "upcoming": {"activities": []}}}}
g = u.spending("pessoa")
ok("somou o recibo", g.get("total_c") == 5000, str(g.get("total")))
ok("listou a corrida", len(g.get("rides") or []) == 1, str(g.get("rides"))[:90])

print("11) acompanhamento: motorista, desistência, carro novo, perto, na porta e recibo")
u, fake, notices, wakes = new()
sign_in(u)
fake.trip = {**fx.live_trip(), "clientStatus": "Dispatching", "driver": None, "vehicle": None, "pinVerification": None}
u._start_watch("pessoa", fx.TRIP, "conv1", interval=0.03)
def step(trip):
    fake.trip = trip
    time.sleep(0.35)
step(fake.trip)
step({**fx.live_trip(), "eta": 7})
step({**fx.live_trip(), "eta": 6})
step({**fx.live_trip(), "clientStatus": "Dispatching", "driver": None, "vehicle": None})
new_car = {**fx.live_trip(), "driver": {"name": "Outro Motorista"}, "eta": 5,
              "vehicle": {"make": "Marca", "model": "Nova", "licensePlate": "YY1111"}}
step(new_car)
ok("vigia fica gravada para sobreviver a reinício", os.path.exists(os.path.join(u.base, "pessoa", "watch.json")))
step({**new_car, "eta": 2})
step({**new_car, "driver": {"name": "Outro Motorista", "status": "Arrived"}})
step({**new_car, "clientStatus": "OnTrip"})
step(None)
T = [a[1] for a in notices]
for t in T:
    print("      ", t)
ok("avisou motorista, placa e PIN", "Driver Example" in T[0] and "XX0000" in T[0] and "PIN 0000" in T[0])
ok("previsão que muda não gera aviso", len(T) == 6, str(len(T)))
ok("avisou a desistência e o carro novo", "desistiu" in T[1] and "YY1111" in T[2])
ok("perto e na porta, uma vez cada", "perto" in T[3] and "na porta" in T[4])
ok("valor final do recibo", T[5].endswith("Valor final: R$ 50,00."), T[5])
ok("nenhum texto em inglês da Uber", not any("driver is" in t.lower() for t in T))
ok("não pediu carro no acompanhamento", "TripRequest" not in fake.ops())
ok("manteve a máquina acordada", len(wakes) >= 10, str(len(wakes)))
ok("terminou e limpou", not os.path.exists(os.path.join(u.base, "pessoa", "watch.json")))
u._save_watch("pessoa", {"trip": fx.TRIP, "cid": "conv1", "started": time.time(), "who": "Driver Example|XX0000", "had": True, "pin": "0000"})
fake.trip = {**fx.live_trip(), "eta": 9}
notices.clear()
ok("retoma depois de reiniciar", u.resume() == 1)
time.sleep(0.3)
ok("sem repetir o motorista já avisado", notices == [], str(notices))

print("11b) plugin recarregado no meio: um acompanhamento só, e o login aberto não se perde")


def reloaded(u, notices):
    return UA.Uber(u.base, log=lambda **k: None, notify=lambda user, t, cid: notices.append((user, t)), pending={},
                   opener=u.opener, pause=lambda s: None)


u, fake, notices, _ = new()
sign_in(u)
fake.trip = {**fx.live_trip(), "eta": 9}
u._start_watch("pessoa", fx.TRIP, "conv1", interval=0.03)
time.sleep(0.3)
v = reloaded(u, notices)
original = v._start_watch
v._start_watch = lambda *a, **k: original(*a, **{**k, "interval": 0.03})
ok("o novo assume", v.resume() == 1)
time.sleep(0.3)
ok("o velho para", "pessoa" not in u._watches and "pessoa" in v._watches)
fake.trip = {**fx.live_trip(), "driver": {"name": "Driver Example", "status": "Arrived"}}
time.sleep(0.3)
ok("cada aviso sai uma vez", len(notices) == 2, str(notices))
v.disconnect("pessoa")
time.sleep(0.2)
ok("desconectar encerra", "pessoa" not in v._watches)

u, fake, notices, _ = new()
job = {"state": "open", "sid": "s-1", "started": time.time()}
u._save_login("pessoa", job)
v = reloaded(u, notices)
ok("o novo vê a aba aberta", v.login_state("pessoa")["state"] == "open" and v.login_state("pessoa")["sid"] == "s-1")
ok("antes do login: sem conta", v.state("pessoa")["connected"] is False)
u._save_session("pessoa", {"ua": "Mozilla/5.0 (teste)", "cookies": FK.COOKIES, "account": {"uuid": fx.RIDER, "name": "Alex"},
                           "proofs": {"m": True, "riders": True}}, job)
ok("login terminado pelo velho vale no novo", v.state("pessoa")["connected"] is True, str(v.state("pessoa"))[:120])
u._save_login("pessoa", {**job, "state": "open"})
f = os.path.join(u.base, "pessoa", "login.json")
d = json.load(open(f))
json.dump({**d, "process": "outro"}, open(f, "w"))
ok("motor reiniciado: libera novo login", v.login_state("pessoa")["state"] == "failed")

print("11c) batimento: renova durante o trabalho e para quando ele acaba")
u, _, _, wakes = new()
UA.HEARTBEAT = 0.02
with u._awake("pessoa", 5):
    time.sleep(0.2)
n = len(wakes)
time.sleep(0.15)
ok("bate enquanto roda", n >= 4, str(n))
ok("para ao terminar", len(wakes) <= n + 1)
with u._awake("pessoa", 0.05):
    time.sleep(0.2)
    n = len(wakes)
    time.sleep(0.1)
    ok("trabalho travado: para no limite", len(wakes) == n)
UA.HEARTBEAT = 20

print("12) desconectar apaga a sessão e o histórico do app")
u, fake, _, _ = new()
sign_in(u)
u.request("pessoa", "Casa", "Airport", "UberX")
u.disconnect("pessoa")
ok("sessão apagada", not os.path.exists(os.path.join(u.base, "pessoa", "session.json")))
ok("o registro de pedidos fica: sair e entrar não zera o teto de 24 h", os.path.exists(os.path.join(u.base, "pessoa", "booking.json")))
ok("não conectado depois", u.state("pessoa")["connected"] is False)

ok("dá para conectar de novo, com outra conta", sign_in(u)["connected"] is True)

print("13) pagamento: para e avisa, nunca troca sozinho")
u, fake, _, _ = new()
sign_in(u)
unlisted = fx.user()
unlisted["currentUser"]["lastSelectedPaymentProfileUuid"] = "00000000-0000-4000-8000-0000000000ff"   # ex.: NuPay
fake.override["CurrentUserRidersWeb"] = {"data": unlisted}
n = len(PIDS)
for r in (u.options("pessoa", "Casa", "Airport"), u.request("pessoa", "Casa", "Airport", "UberX")):
    ok("sem a forma padrão: recusa e lista", r.get("error", {}).get("error") == "payment_undefined" and r["error"]["methods"])
ok("e não criou cartão", len(PIDS) == n)
ok("cota com a forma que a pessoa escolheu", u.options("pessoa", "Casa", "Airport", "Cash").get("payment") == "Cash")
r = u.request("pessoa", "Casa", "Airport", "UberX", "Cash")
ok("com a escolha da pessoa, usa a escolhida", r.get("card", {}).get("payment") == "Cash", str(r)[:90])
ok("nome parecido não vale", "error" in u.request("pessoa", "Casa", "Airport", "UberX", "cas"))

print("13b) NuPay: a Uber usa e não lista; o nome vem do recibo")
NU = "00000000-0000-4000-8000-0000000000ff"


def nupay(kind="Personal", paid_with=NU, default=NU):
    u, fake, _, _ = new()
    sign_in(u)
    c = fx.user()
    c["currentUser"]["lastSelectedPaymentProfileUuid"] = NU
    c["currentUser"]["profiles"][0].update(defaultPaymentProfileUuid=default, type=kind)
    fake.override["CurrentUserRidersWeb"] = {"data": c}
    v = fx.trip()
    v["getTrip"]["trip"]["paymentProfileUUID"] = paid_with
    fake.override["GetTrip"] = {"data": v}
    r = fx.receipt()
    r["getReceipt"]["receiptData"] = r["getReceipt"]["receiptData"].replace("Visa <b>0000</b>", "NuPay")
    fake.override["GetReceipt"] = {"data": r}
    return u, fake


u, fake = nupay()
ok("cota com NuPay", u.options("pessoa", "Casa", "Airport").get("payment") == "NuPay")
n = fake.ops().count("GetReceipt")
r = u.request("pessoa", "Casa", "Airport", "UberX", "nupay")
ok("pedir pelo nome funciona e o cartão mostra NuPay", r.get("card", {}).get("payment") == "NuPay", str(r)[:90])
ok("não lê o recibo de novo", fake.ops().count("GetReceipt") == n == 1)
ok("confirma com o id do NuPay", u.confirm("pessoa", PIDS[-1]).get("ok") is True
   and next(v for o, _, v in fake.sent if o == "TripRequest")["payment"]["paymentProfileUUID"] == NU)
for kw, name in (({"paid_with": "outro"}, "nenhuma corrida paga com ela"), ({"default": "outro"}, "não é a padrão do perfil pessoal"),
                 ({"kind": "Business"}, "perfil de empresa")):
    u, fake = nupay(**kw)
    ok("para e avisa: " + name, u.options("pessoa", "Casa", "Airport").get("error", {}).get("error") == "payment_undefined")

print("14) endereço")
u, fake, _, _ = new()
sign_in(u)
o = u.options("pessoa", "casa", "Airport")
ok("mostra o endereço, não o apelido", "Example Road" in o["pickup"] and o["dropoff"].startswith("Example Airport"), o["pickup"])
ok("trabalho sem lugar salvo: pergunta", u.options("pessoa", "casa", "trabalho")["error"]["error"] == "place_not_found")
r = u.options("pessoa", "casa", "Example International Airport")
ok("aeroporto com vários terminais: pede o terminal", r["error"]["error"] == "terminal_needed" and len(r["error"]["terminals"]) == 2, str(r)[:90])

print("15) cancelar: taxa antes, e só com o toque")
u, fake, _, _ = new()
sign_in(u)
ok("sem corrida: diz que não achou", u.cancel("pessoa")["error"]["error"] == "no_active_trip")
fake.trip = fx.live_trip()
fake.override["CancellationInformation"] = lambda v: {"data": {"cancellationInformation": {"title": "x", "chargeFee": "R$7.50", "messages": []}}}
r = u.cancel("pessoa")
ok("mostra a taxa", r.get("card", {}).get("fee") == "Taxa de cancelamento: R$ 7,50", str(r)[:90])
ok("nada cancelado ainda", "TripCancel" not in fake.ops())
u.decline("pessoa", PIDS[-1])
ok("manter não cancela, e o cartão morre", u.confirm("pessoa", PIDS[-1])["state"] == "expired" and "TripCancel" not in fake.ops())
u.cancel("pessoa")
r = u.confirm("pessoa", PIDS[-1])
ok("o toque cancela, uma vez", r.get("state") == "cancelled" and fake.ops().count("TripCancel") == 1, str(r)[:80])

print("15b) aviso que muda não impede; taxa que muda pede de novo")


def notice(fee, msg):
    fake.override["CancellationInformation"] = lambda v: {"data": {"cancellationInformation": {
        "title": "Cancel trip?", "chargeFee": fee, "messages": [msg]}}}


for fee in (False, "R$7.50"):
    u, fake, _, _ = new()
    sign_in(u)
    fake.trip = fx.live_trip()
    notice(fee, "We're almost finished finding your ride.")
    u.cancel("pessoa")
    notice(fee, "Your driver is on the way.")
    r = u.confirm("pessoa", PIDS[-1])
    ok(f"taxa {fee}, texto mudou: cancela", r.get("state") == "cancelled" and fake.ops().count("TripCancel") == 1, str(r)[:120])
u, fake, _, _ = new()
sign_in(u)
fake.trip = fx.live_trip()
notice(False, "a")
u.cancel("pessoa")
notice("R$7.50", "b")
r = u.confirm("pessoa", PIDS[-1])
ok("taxa nova: não cancela e mostra o valor novo", "TripCancel" not in fake.ops() and r.get("new", {}).get("fee") == "Taxa de cancelamento: R$ 7,50", str(r)[:160])
ok("o cartão novo cancela", u.confirm("pessoa", r["new"]["pid"]).get("state") == "cancelled" and fake.ops().count("TripCancel") == 1)

print("16) login: a prova é lida nos dois sites")
u, fake, _, _ = new()
d = {"ua": "Mozilla/5.0 (teste)", "cookies": FK.COOKIES}
job = {}
u._save_session("pessoa", u._prove("pessoa", d), job)
ok("conta lida nos dois: conectado", job.get("state") == "ready" and u.state("pessoa")["connected"], str(job))
for op, site in (("GetStatus", "m.uber.com"), ("CurrentUserRidersWeb", "riders.uber.com")):
    u, fake, _, _ = new()
    fake.override[op] = (401, "{}")
    job = {}
    u._save_session("pessoa", u._prove("pessoa", d), job)
    ok(site + " recusou: não conecta", job.get("state") == "failed" and not u.state("pessoa")["connected"])

print("17) dois toques ao mesmo tempo")
u, fake, _, _ = new()
sign_in(u)
u.request("pessoa", "Casa", "Airport", "UberX")
res = []
ts = [threading.Thread(target=lambda: res.append(u.confirm("pessoa", PIDS[-1]))) for _ in range(6)]
[t.start() for t in ts]
[t.join() for t in ts]
ok("um pedido só", sum(bool(r.get("ok")) for r in res) == 1 and fake.ops().count("TripRequest") == 1)
r = u.request("pessoa", "Casa", "Airport", "UberX")
ok("logo depois, não deixa pedir outro", "error" in r, str(r)[:80])

print("18) dados gravados com os nomes antigos")
base = UA.Path(tempfile.mkdtemp(prefix="uber-old-"))
u, fake, _, _ = new()
sign_in(u)
u.request("pessoa", "Casa", "Airport", "UberX")
import shutil  # noqa: E402

shutil.copytree(u.base / "pessoa", base / "eu")
shutil.copy(u.base / "key", base / "chave")
(base / "eu" / "pagamento.json").write_text(json.dumps({"conta": "c", "id": "i", "name": "NuPay"}))
for f in ("feitos.json", "pendentes.json", "eu/vigia.json"):
    (base / f).write_text("{}")
book = (base / "eu" / "booking.json").read_bytes()
P._migrate(base)
v = UA.Uber(base, pending={}, opener=fake.opener, pause=lambda s: None)
ok("a conta continua conectada", v.state("me")["connected"] is True, str(v.state("me")))
ok("o registro de pedidos é o mesmo", (base / "me" / "booking.json").read_bytes() == book)
ok("a forma de pagamento foi junto", json.loads((base / "me" / "payment.json").read_text()) == {"account": "c", "id": "i", "name": "NuPay"})
ok("nada antigo sobra", sorted(x.name for x in base.iterdir()) == ["key", "me"], str(sorted(x.name for x in base.iterdir())))
P._migrate(base)
ok("migrar de novo não muda nada", v.state("me")["connected"] is True)

print()
print(f"{PASSED} ok, {len(FAILURES)} falhas")
if FAILURES:
    print("falharam:", ", ".join(FAILURES))
    sys.exit(1)
print("TUDO OK")
