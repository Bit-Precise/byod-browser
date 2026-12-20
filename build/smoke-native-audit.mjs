// Isolated fixture only. Usage: node smoke-native-audit.mjs fixture.json CDP_PORT OUTER_PORT
import {readFileSync} from 'node:fs';
import {get} from 'node:https';
import assert from 'node:assert/strict';
import {waitForGrips} from './wait-for-grips.mjs';
const fixture = JSON.parse(readFileSync(process.argv[2], 'utf8'));
const cdp = `http://127.0.0.1:${Number(process.argv[3])}`;
const outerPort = Number(process.argv[4]);
const delay = ms => new Promise(r => setTimeout(r, ms));
async function stats(action = "stats") {
  return new Promise((resolve, reject) => {
    get(fixture.front + '/fixture/' + action, {ca: fixture.certificate,
      headers: {Authorization: 'Bearer ' + fixture.ticket}}, r => {
      let body = ''; r.on('data', b => body += b); r.on('end', () => {
        try { assert.equal(r.statusCode, 200); resolve(JSON.parse(body)); } catch(e) { reject(e); }
      }); r.on('error', reject);
    }).on('error', reject);
  });
}
const before = await stats();
const previousIDs = new Set(before.events.map(e => e.id));
const enabled = process.argv.includes('--diagnostics');
const disabled = process.argv.includes('--no-diagnostics');
const diagnostics = s => (s.diagnostics ?? []).slice(before.diagnostics?.length ?? 0);
async function expectFailure(title) {
  for (let i = 0; i < 50; ++i) {
    const event = diagnostics(await stats()).find(e => e.message === 'BYOD ' + title);
    if (event) return event;
    await delay(150);
  }
  const s = await stats();
  throw Error('Missing ' + title + ' (requests=' + s.diagnostic_requests +
    ', rejected=' + s.diagnostic_rejections + ', events=' + diagnostics(s).map(e => e.message) + ')');
}
let target;
for(let i=0;i<60 && !target;i++) {
  try { target = (await (await fetch(cdp+'/json/list')).json()).find(t => t.type === 'page' && t.url.startsWith('grips://exam.cs.ac.cn')); } catch {}
  if (!target) await delay(500);
}
assert(target, 'isolated grips tab not found');
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve,reject) => {ws.addEventListener('open',resolve,{once:true});ws.addEventListener('error',reject,{once:true});});
const pending = new Map(); let id = 0;
ws.addEventListener('message', e => {
  const m=JSON.parse(e.data); const p=pending.get(m.id); if(!p)return;
  pending.delete(m.id); clearTimeout(p.timer); m.error ? p.reject(Error(JSON.stringify(m.error))) : p.resolve(m.result);
});
function call(method,params={}) {return new Promise((resolve,reject)=>{
  const key=++id; const timer=setTimeout(()=>{pending.delete(key);reject(Error('timeout '+method));},45000);
  pending.set(key,{resolve,reject,timer});ws.send(JSON.stringify({id:key,method,params}));
});}
async function evaluate(expression) {
  const r=await call('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
  assert(!r.exceptionDetails, 'synthetic browser evaluation failed'); return r.result.value;
}
async function eventMatching(predicate) {
  for(let i=0;i<100;i++) { const events=(await stats()).events.filter(e=>e.audit && !previousIDs.has(e.id)); const e=events.find(predicate); if(e)return e; await delay(200); }
  throw Error('missing expected audit event');
}
async function navigate(url) {
  await call('Page.navigate', {url});
  if (url === 'grips://exam.cs.ac.cn/') await waitForGrips(call, evaluate);
  else await delay(600);
}
const config={traceTunnel:true,traceCrash:true,sourceHost:'127.0.0.1',tunnelHosts:['127.0.0.1'],proxyHost:'exam.cs.ac.cn',proxyPort:outerPort,
 endpointId:'course-101',ticket:fixture.ticket,allowedOrigins:[fixture.source],examEndsAtMs:0,
 auditSessionId:fixture.audit_session_id,auditToken:fixture.audit_token};
const source=fixture.source;
const direct=`https://exam.cs.ac.cn:${outerPort}`;
try {
  await call('Page.enable');await call('Runtime.enable');
  await waitForGrips(call, evaluate);
  const crash = process.argv.includes('--crash-browser');
  const recover = process.argv.includes('--recover-browser');
  const clean = process.argv.includes('--clean-browser');
  if (crash || recover || clean) {
    // Only against the dedicated loopback fixture and a disposable profile.
    assert(fixture.diagnostic_nonce && new URL(fixture.front).hostname === '127.0.0.1');
    // The list UI clears a previous tunnel on its first successful load.
    // Let that finish before installing the synthetic exam configuration.
    for (let i=0; i<60; ++i) {
      const current=await stats();
      if (current.diagnostics?.some(e => e.tags?.stage === 'exam_list' &&
          e.type === 'transaction' && !previousIDs.has(e.event_id))) break;
      await delay(100);
    }
    await delay(500);
    config.diagnosticNonce = fixture.diagnostic_nonce;
    config.diagnosticBinding = '1234567890abcdef1234567890abcdef';
    await evaluate(`chrome.send('setByodTunnelConfig',[${JSON.stringify(config)}]);true`);
    await eventMatching(e => e.type === 'exam_entered');
    await navigate(source+'/isolated-crash-test');
    // Crashpad and the best-effort local marker are initialized asynchronously.
    await delay(crash ? 12000 : 5500);
    if (crash) {
      const closed = new Promise(resolve => ws.addEventListener('close',resolve,{once:true}));
      void call('Browser.crash').catch(()=>{});
      await closed;
      console.log('synthetic browser process crashed');
    } else {
      if (recover) {
        const report = await expectFailure('browser.startup.previous_crash');
        assert.match(report.release,/\+[0-9a-f]{12}$/);
        assert(!JSON.stringify(report).includes(config.diagnosticBinding));
        const tx=diagnostics(await stats()).find(e => e.type==='transaction' &&
          e.contexts.trace.op==='browser.crash' && e.contexts.trace.trace_id===report.contexts.trace.trace_id);
        assert(tx && tx.spans[0].op==='browser.crash.diagnostic_window');
      }
      assert.equal(diagnostics(await stats()).filter(e => e.message ===
        'BYOD browser.startup.previous_crash').length, recover ? 1 : 0);
      await navigate('grips://exam.cs.ac.cn/');
      await delay(500);
      console.log('previous browser crash check PASS', recover);
    }
  } else {
    if (enabled || disabled) {
      assert(fixture.diagnostic_nonce, 'start fixture with BYOD_NATIVE_DIAGNOSTICS=1');
      config.diagnosticNonce = fixture.diagnostic_nonce;
      config.diagnosticBinding = "1234567890abcdef1234567890abcdef";
      if (enabled && !(before.diagnostics ?? []).some(e => e.message === 'BYOD exam_ui.exam_list.http_5xx'))
        await expectFailure('exam_ui.exam_list.http_5xx');
      await evaluate(`chrome.send('setByodTunnelConfig',[{...${JSON.stringify(config)},tunnelHosts:['https://invalid.test/path']}]);true`);
      if (enabled) await expectFailure('browser.policy.invalid_tunnel_hosts');
      await stats('early');
      try {
        await evaluate(`chrome.send('setByodTunnelConfig',[${JSON.stringify(config)}]);true`);
        await navigate(source+'/early-close?token=secret');
        if (enabled) await expectFailure('network.vless_response.early_close');
      } finally { await stats('normal'); }
      await navigate('grips://exam.cs.ac.cn/');
      await evaluate("chrome.send('clearByodTunnelConfig', []); true");
      await evaluate(`chrome.send('setByodTunnelConfig',[{...${JSON.stringify(config)},sourceHost:'byod-direct.invalid',tunnelHosts:[]}]); true`);
      await navigate('https://byod-direct.invalid/unreachable?token=secret');
      if (enabled) {
        const failure = await expectFailure('browser.navigation.network');
        const failures = diagnostics(await stats()).filter(e =>
          e.message === failure.message && e.tags.expected_route === 'direct');
        assert(failures.length, 'missing direct route expectation');
      }
      await navigate('grips://exam.cs.ac.cn/');
      await evaluate("chrome.send('clearByodTunnelConfig', []); true");
      for (const e of (await stats()).events) previousIDs.add(e.id);
    }
    await evaluate(`chrome.send('setByodTunnelConfig',[${JSON.stringify(config)}]); true`);
    await eventMatching(e=>e.type==='exam_entered');
    await navigate(source+'/native-smoke?token=secret#fragment');
    await eventMatching(e=>e.type==='page_navigation' && e.audit.url===source+'/native-smoke' && e.audit.route==='tunnel');
    await evaluate(`Promise.all([fetch('/fetch-only?secret=1'), new Promise(resolve=>{const x=new XMLHttpRequest(); x.open('GET','/xhr-only');x.onload=resolve;x.send();}), new Promise(resolve=>{const i=new Image();i.onload=i.onerror=resolve;i.src='/image-only';})]).then(()=>true)`);
    await delay(500);
    assert(!(await stats()).events.some(e=>e.audit?.url?.includes('-only')), 'subresources leaked into page audit');
    await navigate(direct+'/direct?token=secret');
    await eventMatching(e=>e.type==='page_navigation' && e.audit.url===direct+'/direct' && e.audit.route==='direct');
    await navigate(source+'/redirect?token=secret');
    await eventMatching(e=>e.type==='page_redirect' && e.audit.url===source+'/redirect' && e.audit.redirect_url===source+'/native-smoke' && e.audit.route==='tunnel');
    await evaluate("history.pushState({}, '', '/same-document?token=secret#fragment'); true");
    await eventMatching(e=>e.audit.url===source+'/same-document' && e.audit.route==='none' && e.audit.route_reason==='same_document');
    await navigate(source+'/cache-page');
    await navigate(direct+'/direct');
    await navigate(source+'/cache-page');
    await eventMatching(e=>e.audit.url===source+'/cache-page' && e.audit.route==='none' && ['cache','back_forward_cache'].includes(e.audit.route_reason));
    // Non-disruptive window focus, visibility, and fullscreen audit observations:
    // switching tabs or leaving fullscreen records events without suspending or navigating away!
    if (!process.argv.includes('--skip-window-audit')) {
      const bgTab = await call('Target.createTarget', {url: 'about:blank', background: false});
      await eventMatching(e => e.type === 'window_visibility' && e.audit.reason === 'hidden' && e.audit.url === source + '/cache-page');
      await call('Target.closeTarget', {targetId: bgTab.targetId});
      await eventMatching(e => e.type === 'window_visibility' && e.audit.reason === 'visible' && e.audit.url === source + '/cache-page');
      assert.equal(await evaluate('location.href'), source + '/cache-page', 'exam tab was disrupted by backgrounding');
      const secWin = await call('Target.createTarget', {url: 'about:blank', newWindow: true, background: false});
      await eventMatching(e => e.type === 'window_blur' && e.audit.reason === 'deactivated');
      await call('Target.closeTarget', {targetId: secWin.targetId});
      await call('Page.bringToFront');
      await eventMatching(e => e.type === 'window_focus' && e.audit.reason === 'activated');
      const info = await (await fetch(cdp + '/json/version')).json();
      const bws = new WebSocket(info.webSocketDebuggerUrl);
      await new Promise((resolve, reject) => { bws.addEventListener('open', resolve, {once: true}); bws.addEventListener('error', reject, {once: true}); });
      const bcall = (method, params = {}) => new Promise((resolve, reject) => {
        const bid = Math.floor(Math.random() * 1e9);
        const onMsg = ev => { const msg = JSON.parse(ev.data); if (msg.id === bid) { bws.removeEventListener('message', onMsg); msg.error ? reject(Error(JSON.stringify(msg.error))) : resolve(msg.result); } };
        bws.addEventListener('message', onMsg);
        bws.send(JSON.stringify({id: bid, method, params}));
      });
      try {
        const {windowId} = await bcall('Browser.getWindowForTarget', {targetId: target.id});
        await bcall('Browser.setWindowBounds', {windowId, bounds: {windowState: 'fullscreen'}});
        await eventMatching(e => e.type === 'fullscreen_entered' && e.audit.reason === 'entered');
        await bcall('Browser.setWindowBounds', {windowId, bounds: {windowState: 'normal'}});
        await eventMatching(e => e.type === 'fullscreen_exited' && e.audit.reason === 'exited');
      } finally {
        bws.close();
      }
      assert.equal(await evaluate('location.href'), source + '/cache-page', 'exam tab was disrupted by fullscreen transition');
    }
    if (enabled || disabled) {
      for (let i = 0; i < 3; ++i)
        await navigate('https://blocked-by-policy.invalid/?token=secret');
      if (enabled) await expectFailure('browser.navigation.restore_loop');
    }
    await navigate('https://byod-audit-failure.invalid/');
    await eventMatching(e=>e.audit.url==='https://byod-audit-failure.invalid/' && e.audit.outcome==='failed' && e.audit.route==='unknown');
    await navigate('grips://exam.cs.ac.cn/');
    await eventMatching(e=>e.type==='exam_left' && e.audit.reason==='control_page');
    await evaluate("chrome.send('clearByodTunnelConfig', []); true");
    const count=(await stats()).events.length;
    await navigate(direct+'/outside-exam');await delay(400);
    assert.equal((await stats()).events.length,count,'normal browsing audited after leave');
    // Native deadline must emit a distinct leave reason even after the shell
    // has been replaced by the source page.
    await navigate('grips://exam.cs.ac.cn/');
    await evaluate(`chrome.send('setByodTunnelConfig',[{...${JSON.stringify(config)},examEndsAtMs:Date.now()+1800}]); true`);
    await navigate(source+'/expiry-page');
    await eventMatching(e=>e.audit.url===source+'/expiry-page' && e.audit.outcome==='committed');
    await eventMatching(e=>e.type==='exam_left' && e.audit.reason==='expired');
    await navigate('grips://exam.cs.ac.cn/');
    // A real renderer crash must remain distinct from fast tab shutdown.
    await evaluate(`chrome.send('setByodTunnelConfig',[${JSON.stringify(config)}]); true`);
    await navigate(source+'/crash-page');
    await eventMatching(e=>e.audit.url===source+'/crash-page');
    void call('Page.crash').catch(()=>{});
    await eventMatching(e=>e.type==='exam_left' && e.audit.reason==='renderer_gone');
    await navigate('grips://exam.cs.ac.cn/');
    // Leave another isolated blank tab alive so tab close does not terminate
    // the browser process before its best-effort final POST can finish.
    await call('Target.createTarget',{url:'about:blank',background:true});
    await evaluate(`chrome.send('setByodTunnelConfig',[${JSON.stringify(config)}]); true`);
    await navigate(source+'/close-page');
    await eventMatching(e=>e.audit.url===source+'/close-page');
    await fetch(cdp+'/json/close/'+target.id);
    await eventMatching(e=>e.type==='exam_left' && e.audit.reason==='tab_closed');
    if (enabled) {
      await expectFailure('browser.renderer.crash');
      const s = await stats();
      const ds = diagnostics(s);
      assert.equal(s.diagnostic_rejections, before.diagnostic_rejections);
      for (const title of ['browser.renderer.crash','network.vless_response.early_close','browser.navigation.restore_loop']) {
        assert.equal(ds.filter(e => e.message === 'BYOD ' + title).length, 1, title);
      }
      for (const forbidden of [fixture.ticket,fixture.audit_token,fixture.audit_session_id,
          fixture.diagnostic_nonce,'secret','https://','student@example.org','127.0.0.1','/native-smoke']) {
        assert(!JSON.stringify(ds).includes(forbidden), 'diagnostic privacy violation');
      }
      const transactions = s.diagnostics.filter(e => e.type==='transaction');
      const ops = new Set(transactions.map(t => t.contexts.trace.op));
      for (const op of ['browser.startup','exam.list','xhttp.connect','renderer.crash'])
        assert(ops.has(op), 'missing '+op);
      assert(transactions.some(t => t.contexts.trace.op==='xhttp.connect' &&
          t.contexts.trace.status==='ok' && t.spans.length===3));
      for (const event of ds.filter(e => ['BYOD browser.renderer.crash',
        'BYOD network.vless_response.early_close'].includes(e.message))) {
        assert(transactions.some(t => t.contexts.trace.trace_id===event.contexts.trace.trace_id));
      }
      console.log('diagnostic smoke PASS', [...ops].join(', '));
    } else if (disabled) {
      assert.equal((await stats()).diagnostic_requests, before.diagnostic_requests);
      console.log('disabled diagnostics PASS');
    }
    const events=(await stats()).events.filter(e=>e.audit && !previousIDs.has(e.id));
    for(const e of events) {
      assert(!JSON.stringify(e.audit).includes('secret') && !JSON.stringify(e.audit).includes('#fragment'), 'URL secrets leaked');
      assert(Number.isInteger(e.audit.observed_at_ms));
    }
    console.log(JSON.stringify({nativeAudit:'PASS', events:events.length, tunnel:true,direct:true,redirect:true,sameDocument:true,cache:true,failure:true,leave:true,expiry:true,rendererCrash:true,tabClose:true,subresourcesExcluded:true,normalBrowsingExcluded:true,urlRedaction:true}));
  }
} finally {
  try {
    const info=await (await fetch(cdp+'/json/version')).json();
    const browser=new WebSocket(info.webSocketDebuggerUrl);
    await new Promise(resolve=>{
      const timer=setTimeout(()=>{browser.close();resolve();},3000);
      browser.addEventListener('open',()=>browser.send(JSON.stringify({id:1,method:'Browser.close'})),{once:true});
      browser.addEventListener('close',()=>{clearTimeout(timer);resolve();},{once:true});
      browser.addEventListener('error',()=>{clearTimeout(timer);resolve();},{once:true});
    });
  } catch {}
  ws.close();for(const p of pending.values())clearTimeout(p.timer);
}
