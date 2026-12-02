/* web/browser_check.mjs — watch where the playground sends the API key in a real browser.
 *
 * Serves web/ on 127.0.0.1, opens it in headless Chromium with Playwright,
 * types a dummy key and runs the starting flow in live mode. Anthropic is never
 * called: requests to api.anthropic.com get a canned answer here. It fails when
 *   - a request goes to any host but the page's own origin and api.anthropic.com,
 *   - the key appears in a request to the page's own origin,
 *   - no request reaches api.anthropic.com with the key as x-api-key, or the run
 *     does not finish,
 *   - the page opens a WebSocket or starts a service worker,
 *   - the key is ever written to localStorage, sessionStorage, a cookie or the
 *     page URL (every write and URL change is recorded from page load on, storage
 *     through Chromium's DOM storage events), or is found there after the run and
 *     after a reload. IndexedDB and the Cache API
 *     are banned in the source by check_keys.js.
 * The key also counts as found inside a base64 run. It proves the paths it drives (load, type a key, run); check_keys.js covers the
 * source statically. Run after web/build.sh:
 *
 *   npm install --no-save playwright@1.65.1 && npx playwright install chromium
 *   node web/browser_check.mjs
 */
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const WEB = path.dirname(fileURLToPath(import.meta.url));
const KEY = 'sk-ant-dummy-' + Math.random().toString(36).slice(2);
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript',
                '.wasm': 'application/wasm', '.json': 'application/json' };

const server = http.createServer((req, res) => {
  const rel = decodeURIComponent(new URL(req.url, 'http://x').pathname).replace(/^\/+/, '') || 'index.html';
  const file = path.join(WEB, rel);
  if (!file.startsWith(WEB + path.sep) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) {
    res.writeHead(404); res.end(); return;
  }
  res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
  fs.createReadStream(file).pipe(res);
});
await new Promise(r => server.listen(0, '127.0.0.1', r));
const ORIGIN = `http://127.0.0.1:${server.address().port}`;

/* The key, as is or inside a base64 run (the page's share links use base64). */
const leaks = s => s.includes(KEY) || (s.match(/[A-Za-z0-9+/_-]{24,}={0,2}/g) || [])
  .some(b => [0, 1, 2, 3].some(i => Buffer.from(b.slice(i).replace(/-/g, '+').replace(/_/g, '/'), 'base64')
    .toString('latin1').includes(KEY)));

let fails = 0;
const check = (label, ok, detail = '') => {
  console.log(`  ${ok ? 'ok  ' : 'FAIL'} ${label}${detail ? ': ' + detail : ''}`);
  if (!ok) fails++;
};

const browser = await chromium.launch();
try {
  const context = await browser.newContext();
  const elsewhere = [], keyToOrigin = [], toAnthropic = [];
  const CORS = { 'access-control-allow-origin': '*', 'access-control-allow-headers': '*',
                 'access-control-allow-methods': 'POST, OPTIONS' };
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url());
    if (url.origin === ORIGIN) {
      const seen = req.url() + JSON.stringify(await req.allHeaders()) + (req.postData() || '');
      if (leaks(seen)) keyToOrigin.push(req.url());
      return route.continue();
    }
    if (url.origin === 'https://api.anthropic.com') {
      if (req.method() === 'OPTIONS') return route.fulfill({ status: 204, headers: CORS });
      toAnthropic.push({ path: url.pathname, key: (await req.allHeaders())['x-api-key'] });
      /* A canned answer: the starting flow's model tool returns a RiskReport. */
      return route.fulfill({ status: 200, headers: { ...CORS, 'content-type': 'application/json' },
        body: JSON.stringify({ content: [{ type: 'text', text: '{"score":900,"flagged":false}' }] }) });
    }
    elsewhere.push(req.url());
    return route.abort();
  });

  /* Record every write to cookies and history before the page's own scripts
   * run, so a value written and then removed is still seen. Storage writes come
   * from Chromium's DOM storage events below, which also see property writes. */
  await context.addInitScript(() => {
    const log = window.__writes = [];
    const wrap = (obj, name) => {
      const orig = obj[name];
      obj[name] = function (...args) { log.push(name + ' ' + args.map(String).join(' ')); return orig.apply(this, args); };
    };
    wrap(History.prototype, 'pushState');
    wrap(History.prototype, 'replaceState');
    const cookie = Object.getOwnPropertyDescriptor(Document.prototype, 'cookie');
    Object.defineProperty(Document.prototype, 'cookie', {
      get() { return cookie.get.call(this); },
      set(v) { log.push('cookie ' + v); cookie.set.call(this, v); },
    });
  });
  const workers = [];
  context.on('serviceworker', w => workers.push(w.url()));

  const page = await context.newPage();
  const errors = [], urls = [], sockets = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('framenavigated', f => urls.push(f.url()));
  page.on('websocket', w => sockets.push(w.url()));
  const storageWrites = [];
  const cdp = await context.newCDPSession(page);
  for (const ev of ['domStorageItemAdded', 'domStorageItemUpdated'])
    cdp.on('DOMStorage.' + ev, e => storageWrites.push(`${e.key} ${e.newValue}`));
  await cdp.send('DOMStorage.enable');
  await page.goto(ORIGIN + '/index.html');
  await page.waitForFunction(() => !document.getElementById('run').disabled, null, { timeout: 30000 });

  await page.fill('#apikey', KEY);
  await page.click('#run');
  await page.waitForFunction(() => !document.getElementById('run').disabled, null, { timeout: 30000 });
  const card = await page.evaluate(() =>
    [...document.querySelectorAll('.tool-impl')].map(t => t.value).join(' '));
  await page.waitForTimeout(1000);                   /* let the debounced workspace save run */

  const where = async () => page.evaluate(() => {
    const dump = s => JSON.stringify(Object.fromEntries(Object.keys(s).map(k => [k, s.getItem(k)])));
    return { local: dump(localStorage), session: dump(sessionStorage), cookie: document.cookie,
             url: location.href, writes: (window.__writes || []).join('\n') };
  });
  const afterRun = await where();
  await page.reload();
  await page.waitForFunction(() => !document.getElementById('run').disabled, null, { timeout: 30000 });
  const afterReload = await where();
  const cookies = JSON.stringify(await context.cookies());
  workers.push(...context.serviceWorkers().map(w => w.url()));

  check('requests only to the page and api.anthropic.com', elsewhere.length === 0, elsewhere.join(' '));
  check('the key is never sent to the page origin', keyToOrigin.length === 0, keyToOrigin.join(' '));
  check('the live run called api.anthropic.com with the key',
        toAnthropic.length > 0 && toAnthropic.every(r => r.path === '/v1/messages' && r.key === KEY),
        `${toAnthropic.length} request(s)`);
  check('the canned answer reached the tool card', card.includes('"score":900'));
  check('the workspace was saved (storage was in use)', afterRun.local.length > 2);
  for (const [when, s] of [['after the run', afterRun], ['after a reload', afterReload]])
    for (const k of ['local', 'session', 'cookie', 'url', 'writes'])
      check(`key not in ${k} ${when}`, !leaks(s[k]));
  check('key not in cookies', !leaks(cookies));
  check('key in no URL the page navigated to', !urls.some(leaks), `${urls.length} URL(s)`);
  check('storage writes were recorded', storageWrites.length > 0, `${storageWrites.length} write(s)`);
  check('key in no storage write', !storageWrites.some(leaks));
  check('no WebSocket opened', sockets.length === 0, sockets.join(' '));
  check('no service worker started', workers.length === 0, workers.join(' '));
  check('no page errors', errors.length === 0, errors.join(' | '));
} finally {
  await browser.close();
  server.close();
}
process.exit(fails ? 1 : 0);
