/* web/layout_check.mjs — the playground fits a phone screen.
 *
 * Serves web/ on 127.0.0.1, opens it in headless Chromium at 375 px wide (a
 * phone), and fails if the page scrolls sideways: on load, after a run, with
 * the session sample open, and with the report preview open. Prints what
 * sticks out. Run after web/build.sh, with Playwright installed as for
 * browser_check.mjs:
 *
 *   node web/layout_check.mjs [screenshot.png]
 */
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const WEB = path.dirname(fileURLToPath(import.meta.url));
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.wasm': 'application/wasm', '.json': 'application/json' };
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

let fails = 0;
const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width: 375, height: 812 } });
  await page.goto(`http://127.0.0.1:${server.address().port}/index.html`);
  await page.waitForFunction(() => !document.getElementById('run').disabled, null, { timeout: 30000 });
  const overflow = () => page.evaluate(() => ({
    by: document.documentElement.scrollWidth - innerWidth,
    wide: [...document.querySelectorAll('body *')]
      .filter(e => e.getBoundingClientRect().right > innerWidth + 0.5 && !e.closest('[hidden]'))
      .slice(0, 4).map(e => e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (e.className ? '.' + String(e.className).split(' ')[0] : '')),
  }));
  const check = async when => {
    const o = await overflow();
    console.log(`  ${o.by <= 0 ? 'ok  ' : 'FAIL'} no sideways scroll at 375 px ${when}` +
                (o.by > 0 ? `: ${o.by}px too wide (${o.wide.join(', ')})` : ''));
    if (o.by > 0) fails++;
  };
  await check('on load');
  await page.click('#run');
  await page.waitForFunction(() => document.getElementById('out').textContent.trim() === '2', null, { timeout: 30000 });   /* triage(750) */
  await check('after a run');
  await page.click('#sessSample');
  await page.waitForSelector('.s-chain');
  await check('with the session sample open');
  await page.click('#repSample');
  await page.waitForSelector('.rep table');
  await check('with the report preview open');
  if (process.argv[2]) {
    await page.evaluate(() => scrollTo(0, 0));
    await page.screenshot({ path: process.argv[2] });
  }
} finally {
  await browser.close();
  server.close();
}
process.exit(fails ? 1 : 0);
