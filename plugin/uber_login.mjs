// Login da Uber num navegador descartável (Anchor). Uso: node uber_login.mjs  (entrada: {"cdp": "wss://…", "prazo_s": 900})
// A conexão fica aberta o login todo: abre a tela da Uber, espera a pessoa entrar em m.uber.com, passa por
// riders.uber.com (que recebe a sessão pelo login único) e devolve só os cookies de uber.com e o User-Agent.
// Saída: uma linha JSON por mudança: {"estado":"aberto"} … {"estado":"sessao","ua":…,"cookies":[…]}. Quem lê é o
// roteador; os cookies valem como senha e não vão para log. O endereço CDP também: por isso vem pela entrada.
const LOGIN = process.env.UBER_LOGIN_URL || 'https://m.uber.com/go/login-redirect?previousPathname=%2Fgo%2Fhome';
const RIDERS = process.env.UBER_RIDERS_URL || 'https://riders.uber.com/trips';
const hostDe = u => { try { return new URL(u).hostname } catch (e) { return '' } };
const ENTROU = u => { try { const x = new URL(u); return x.hostname === 'm.uber.com' && /^\/go\/(?!login)/.test(x.pathname) } catch (e) { return false } };
const daUber = d => { d = String(d || '').replace(/^\./, '').toLowerCase(); return d === 'uber.com' || d.endsWith('.uber.com') };
// a passkey abre uma janela do sistema que a tela ao vivo não mostra e trava a página: a Uber cai no código
const SEM_PASSKEY = `(()=>{try{Object.defineProperty(window,'PublicKeyCredential',{value:undefined,configurable:false});
const nao=()=>Promise.reject(new DOMException('indisponível','NotAllowedError'));
if(navigator.credentials){navigator.credentials.get=nao;navigator.credentials.create=nao}}catch(e){}})()`;
const sai = o => process.stdout.write(JSON.stringify(o) + '\n');
const dorme = ms => new Promise(r => setTimeout(r, ms));
let ent = ''; for await (const b of process.stdin) ent += b;
const { cdp, prazo_s = 900 } = JSON.parse(ent);
const s = new WebSocket(cdp), pend = new Map(); let n = 0;
const fim = async (o, c) => { sai(o); await dorme(50); process.exit(c) };
s.onmessage = m => { const d = JSON.parse(m.data);
  if (d.id && pend.has(d.id)) { const [ok, ko] = pend.get(d.id); pend.delete(d.id); d.error ? ko(new Error(d.error.message)) : ok(d.result) }
  else if (d.method === 'Target.attachedToTarget') preparar(d.params) };
s.onclose = () => fim({ estado: 'falhou', motivo: 'fechado' }, 1);
s.onerror = () => fim({ estado: 'falhou', motivo: 'conexao' }, 1);
const cmd = (method, params = {}, sessionId) => new Promise((ok, ko) => { const id = ++n; pend.set(id, [ok, ko]);
  setTimeout(() => { if (pend.delete(id)) ko(new Error('demorou: ' + method)) }, 30000);
  s.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) })) });
const sess = new Map();   // targetId -> sessionId
async function preparar({ sessionId, targetInfo, waitingForDebugger }) {
  if (targetInfo.type === 'page') { sess.set(targetInfo.targetId, sessionId);
    await cmd('Page.enable', {}, sessionId).catch(() => { });
    await cmd('Page.addScriptToEvaluateOnNewDocument', { source: SEM_PASSKEY, runImmediately: true }, sessionId).catch(() => { }) }
  if (waitingForDebugger) await cmd('Runtime.runIfWaitingForDebugger', {}, sessionId).catch(() => { }) }
const paginas = async () => (await cmd('Target.getTargets')).targetInfos.filter(t => t.type === 'page');
await new Promise(r => s.onopen = r);
try {
  await cmd('Target.setAutoAttach', { autoAttach: true, waitForDebuggerOnStart: true, flatten: true });
  for (const t of await paginas()) if (!sess.has(t.targetId))
    await cmd('Target.attachToTarget', { targetId: t.targetId, flatten: true }).then(r => { if (!sess.has(t.targetId)) return preparar({ sessionId: r.sessionId, targetInfo: t }) });
  await dorme(300);
  let p = (await paginas())[0];
  if (!p) { await cmd('Target.createTarget', { url: 'about:blank' }); await dorme(500); p = (await paginas())[0] }
  await cmd('Page.navigate', { url: LOGIN }, sess.get(p.targetId));
  sai({ estado: 'aberto' });
  const ate = Date.now() + prazo_s * 1000; let alvo = null;
  while (Date.now() < ate && !(alvo = (await paginas()).find(t => ENTROU(t.url)))) await dorme(1500);
  if (!alvo) await fim({ estado: 'falhou', motivo: 'prazo' }, 1);
  sai({ estado: 'entrou' });
  const sid = sess.get(alvo.targetId);
  await dorme(1500);
  await cmd('Page.navigate', { url: RIDERS }, sid);
  let la = false;
  for (let i = 0; i < 40 && !la; i++) { await dorme(500); la = (await paginas()).some(t => t.targetId === alvo.targetId && hostDe(t.url) === 'riders.uber.com') }
  if (!la) await fim({ estado: 'falhou', motivo: 'riders' }, 1);
  await dorme(2000);
  const ua = (await cmd('Runtime.evaluate', { expression: 'navigator.userAgent', returnByValue: true }, sid)).result.value;
  const todos = (await cmd('Storage.getCookies')).cookies;
  // filtra antes de entregar: a biblioteca só olha os 256 primeiros, e um navegador tem centenas de outros sites
  const cookies = todos.filter(c => daUber(c.domain)).map(c => ({ name: c.name, value: c.value, domain: c.domain, path: c.path, secure: c.secure, expires: c.expires }));
  await fim({ estado: 'sessao', ua, cookies }, 0);
} catch (e) { await fim({ estado: 'falhou', motivo: 'erro', detalhe: String(e.message || e).replace(/wss?:\S+/g, '').slice(0, 120) }, 1) }
