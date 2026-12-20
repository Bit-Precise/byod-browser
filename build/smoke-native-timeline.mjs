// Run against a disposable, extracted Windows runtime, never a user's install.
// Usage: node build/smoke-native-timeline.mjs <validation/runtime>
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {basename, join} from 'node:path';

const {chromium} = createRequire(new URL('../byod_server/admin-ui/package.json', import.meta.url))('playwright-core');
const runtime = realpathSync(process.argv[2]);
assert.equal(basename(runtime), 'runtime', 'pass the extracted validation/runtime directory');
const installation = randomUUID().replaceAll('-', '');
const marker = join(runtime, 'byod-installation.id');
const asset = name => readFileSync(new URL('../byod_server/exam-ui/dist/' + name, import.meta.url), 'utf8');
const html = asset('index.html').replace('<html ',
  '<html data-startup-diagnostics="true" data-traces="startup login exam_list timeline device" ');
const script = asset('app.js');
const style = asset('style.css');
const origin = 'https://exam.cs.ac.cn';

async function check(flag, device = true) {
  const profile = mkdtempSync(join(tmpdir(), 'byod-timeline-'));
  let context;
  try {
    // Avoid repeated OS blank-password probes on disposable Windows profiles.
    writeFileSync(join(profile, 'Local State'), JSON.stringify({password_manager: {
      os_password_blank: false,
      os_password_last_changed: String((BigInt(Date.now()) + 11644473600000n) * 1000n),
    }}), {flag: 'wx'});
    context = await chromium.launchPersistentContext(profile, {
      executablePath: join(runtime, 'chrome.exe'), headless: true,
      args: ['--host-resolver-rules=MAP * ~NOTFOUND', '--no-proxy-server',
        ...(flag ? [flag] : [])],
    });
    const seen = [];
    let leaked = false;
    let loginTrace;
    await context.route('**/*', async route => {
      const req = route.request();
      const url = new URL(req.url());
      if (req.headers()['x-byod-device'] && !url.pathname.startsWith('/v1/browser/diagnostics')) leaked = true;
      if (url.origin !== origin) return route.abort();
      switch (url.pathname) {
        case '/': return route.fulfill({contentType: 'text/html', body: device ? html : html.replace('timeline device', 'timeline')});
        case '/exam-assets/app.js': return route.fulfill({contentType: 'text/javascript', body: script});
        case '/exam-assets/style.css': return route.fulfill({contentType: 'text/css', body: style});
        case '/auth/me':
          return loginTrace === undefined ? route.fulfill({status: 401, json: {}}) :
            route.fulfill({json: {user: {id: 'fixture'}, csrf_token: 'test', capabilities: {diagnostics: true}}});
        case '/auth/login':
          loginTrace = url.searchParams.get('trace');
          return route.fulfill({contentType: 'text/html', body: '<script>location.replace("/?auth=1")</script>'});
        case '/v1/exams/available': return route.fulfill({json: []});
        case '/v1/browser/diagnostics/grant':
        case '/v1/browser/diagnostics/startup':
        case '/v1/browser/diagnostics':
          seen.push({stage: req.postDataJSON().stage ?? 'grant', headers: req.headers(), body: req.postData()});
          return route.fulfill({status: url.pathname.endsWith('/grant') ? 200 : 202, json: {}});
        default: return route.fulfill({status: 404});
      }
    });
    const page = context.pages()[0];
    page.setDefaultTimeout(8000);
    const frame = page.frameLocator('#exam-app');
    await page.goto('grips://exam.cs.ac.cn/', {waitUntil: 'commit'});
    // Do not wait for a diagnostic event before pressing sign-in.
    await frame.locator('#login').click();
    await frame.locator('#logout').waitFor({state: 'visible'});
    assert.equal(leaked, false);
    assert.equal(loginTrace, flag ? null : '1', 'login trace flag');
    if (flag) {
      await page.waitForTimeout(3000);
      assert.equal(seen.length, 0, 'unexpected diagnostic request');
    } else {
      for (let i = 0; seen.length < 3 && i < 60; i++) await page.waitForTimeout(50);
      assert.deepEqual(seen.map(e => e.stage).sort(), ['exam_list', 'grant', 'startup']);
      const visit = seen[0].headers['x-byod-visit'];
      assert.match(visit, /^[a-f0-9]{32}$/);
      for (const {headers, body} of seen) {
        const encoded = headers['x-byod-device'];
        if (device) {
          assert(encoded && encoded.length <= 1368, 'missing or oversized device header');
          const data = JSON.parse(Buffer.from(encoded, 'base64').toString());
          assert(data.build && data.cpu && data.threads && data.ram && data.arch);
          assert(data.width && data.height && data.scale);
          assert(/^(?:[a-f0-9]{64}|missing|placeholder|unavailable)$/.test(data.fingerprint));
          if (process.env.BYOD_TEST_SETUP_DEVICE) {
            const setup = JSON.parse(Buffer.from(process.env.BYOD_TEST_SETUP_DEVICE, 'base64').toString());
            for (const key of ['build','patch','arch','cpu','threads','vendor','model','installed','ram','fingerprint']) {
              assert(String(data[key] ?? '').trim() === String(setup[key] ?? '').trim(), 'device mismatch: ' + key);
            }
          }
          assert(!body.includes(data.fingerprint));
        } else {
          assert.equal(encoded, undefined);
        }
        assert.equal(headers['x-byod-installation'], installation);
        assert.equal(headers['x-byod-visit'], visit);
        assert(!body.includes(installation) && !body.includes(visit));
      }
    }
    console.log(flag ? 'PASS: no diagnostics with ' + flag : 'PASS: cold startup, immediate login and list share a visit, device=' + device);
  } finally {
    await context?.close();
    rmSync(profile, {recursive: true, force: true, maxRetries: 5});
  }
}

writeFileSync(marker, installation, {flag: 'wx'});
try {
  await check();
  await check(undefined, false);
  await check('--byod-disable-diagnostics');
  await check('--incognito');
} finally {
  rmSync(marker);
}
