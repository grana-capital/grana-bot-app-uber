// Uber login in a throwaway browser. Usage: node uber_login.mjs  (stdin: {"cdp": "wss://…", "timeout_s": 900})
// Opens Uber's page, waits for the person to sign in at m.uber.com, goes through riders.uber.com (single sign-on) and
// returns only the uber.com cookies and the User-Agent. Output: one JSON line per change, ending in state session or failed.
// Cookies are as good as a password and the CDP address grants the browser: neither goes to a log.
const LOGIN = process.env.UBER_LOGIN_URL || 'https://m.uber.com/go/login-redirect?previousPathname=%2Fgo%2Fhome';
const RIDERS = process.env.UBER_RIDERS_URL || 'https://riders.uber.com/trips';
const hostOf = u => { try { return new URL(u).hostname } catch (e) { return '' } };
const SIGNED_IN = u => { try { const x = new URL(u); return x.hostname === 'm.uber.com' && /^\/go\/(?!login)/.test(x.pathname) } catch (e) { return false } };
const isUber = d => { d = String(d || '').replace(/^\./, '').toLowerCase(); return d === 'uber.com' || d.endsWith('.uber.com') };
// a passkey opens a system window the live view cannot show and hangs the page; without it Uber falls back to a code
const NO_PASSKEY = `(()=>{try{Object.defineProperty(window,'PublicKeyCredential',{value:undefined,configurable:false});
const no=()=>Promise.reject(new DOMException('indisponível','NotAllowedError'));
if(navigator.credentials){navigator.credentials.get=no;navigator.credentials.create=no}}catch(e){}})()`;
const emit = o => process.stdout.write(JSON.stringify(o) + '\n');
const sleep = ms => new Promise(r => setTimeout(r, ms));
let input = ''; for await (const b of process.stdin) input += b;
const { cdp, timeout_s = 900 } = JSON.parse(input);
const s = new WebSocket(cdp), pending = new Map(); let n = 0;
const finish = async (o, c) => { emit(o); await sleep(50); process.exit(c) };
s.onmessage = m => { const d = JSON.parse(m.data);
  if (d.id && pending.has(d.id)) { const [ok, ko] = pending.get(d.id); pending.delete(d.id); d.error ? ko(new Error(d.error.message)) : ok(d.result) }
  else if (d.method === 'Target.attachedToTarget') prepare(d.params) };
s.onclose = () => finish({ state: 'failed', reason: 'closed' }, 1);
s.onerror = () => finish({ state: 'failed', reason: 'connection' }, 1);
const cmd = (method, params = {}, sessionId) => new Promise((ok, ko) => { const id = ++n; pending.set(id, [ok, ko]);
  setTimeout(() => { if (pending.delete(id)) ko(new Error('demorou: ' + method)) }, 30000);
  s.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) })) });
const sess = new Map();   // targetId -> sessionId
async function prepare({ sessionId, targetInfo, waitingForDebugger }) {
  if (targetInfo.type === 'page') { sess.set(targetInfo.targetId, sessionId);
    await cmd('Page.enable', {}, sessionId).catch(() => { });
    await cmd('Page.addScriptToEvaluateOnNewDocument', { source: NO_PASSKEY, runImmediately: true }, sessionId).catch(() => { }) }
  if (waitingForDebugger) await cmd('Runtime.runIfWaitingForDebugger', {}, sessionId).catch(() => { }) }
const pages = async () => (await cmd('Target.getTargets')).targetInfos.filter(t => t.type === 'page');
await new Promise(r => s.onopen = r);
try {
  await cmd('Target.setAutoAttach', { autoAttach: true, waitForDebuggerOnStart: true, flatten: true });
  for (const t of await pages()) if (!sess.has(t.targetId))
    await cmd('Target.attachToTarget', { targetId: t.targetId, flatten: true }).then(r => { if (!sess.has(t.targetId)) return prepare({ sessionId: r.sessionId, targetInfo: t }) });
  await sleep(300);
  let p = (await pages())[0];
  if (!p) { await cmd('Target.createTarget', { url: 'about:blank' }); await sleep(500); p = (await pages())[0] }
  await cmd('Page.navigate', { url: LOGIN }, sess.get(p.targetId));
  emit({ state: 'open' });
  const until = Date.now() + timeout_s * 1000; let target = null;
  while (Date.now() < until && !(target = (await pages()).find(t => SIGNED_IN(t.url)))) await sleep(1500);
  if (!target) await finish({ state: 'failed', reason: 'timeout' }, 1);
  emit({ state: 'signed_in' });
  const sid = sess.get(target.targetId);
  await sleep(1500);
  await cmd('Page.navigate', { url: RIDERS }, sid);
  let there = false;
  for (let i = 0; i < 40 && !there; i++) { await sleep(500); there = (await pages()).some(t => t.targetId === target.targetId && hostOf(t.url) === 'riders.uber.com') }
  if (!there) await finish({ state: 'failed', reason: 'riders' }, 1);
  await sleep(2000);
  const ua = (await cmd('Runtime.evaluate', { expression: 'navigator.userAgent', returnByValue: true }, sid)).result.value;
  const all = (await cmd('Storage.getCookies')).cookies;
  // filter first: the library only looks at the first 256 cookies
  const cookies = all.filter(c => isUber(c.domain)).map(c => ({ name: c.name, value: c.value, domain: c.domain, path: c.path, secure: c.secure, expires: c.expires }));
  await finish({ state: 'session', ua, cookies }, 0);
} catch (e) { await finish({ state: 'failed', reason: 'error', detail: String(e.message || e).replace(/wss?:\S+/g, '').slice(0, 120) }, 1) }
