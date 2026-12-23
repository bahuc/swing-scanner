// Otwiera stronę na ekranie telefonu, przechodzi wszystkie zakładki i wypisuje JSON z tym, co widać.
// Użycie: node page_check.js <katalog strony> <adres bazy> <katalog na zrzuty>
const http = require('http'), fs = require('fs'), path = require('path');
const { chromium, devices } = require('playwright');
const [root, db, shots] = process.argv.slice(2);
const types = {'.html': 'text/html', '.js': 'text/javascript', '.webmanifest': 'application/json', '.png': 'image/png'};

const srv = http.createServer((q, r) => {
  const name = path.basename(q.url.split('?')[0]) || 'index.html';
  if(name === 'config.js'){ r.setHeader('Content-Type', types['.js']); return r.end(`window.SWING_DB_URL = ${JSON.stringify(db)};`); }
  const f = path.join(root, name);
  if(!fs.existsSync(f)){ r.statusCode = 404; return r.end(); }
  r.setHeader('Content-Type', types[path.extname(f)] || 'application/octet-stream');
  r.end(fs.readFileSync(f));
});

srv.listen(0, '127.0.0.1', async () => {
  const browser = await chromium.launch();
  try {
    const ctx = await browser.newContext({...devices['iPhone 13'], serviceWorkers: 'block', timezoneId: 'Europe/London', locale: 'pl-PL'});
    const page = await ctx.newPage();
    const out = {errors: [], text: {}, overflow: {}};
    page.on('pageerror', e => out.errors.push(String(e)));
    page.on('console', m => { if(m.type() === 'error' && !/favicon/.test(m.location().url)) out.errors.push(m.text() + ' ' + m.location().url); });
    await page.clock.setFixedTime(new Date('2026-12-24T16:00:00Z'));
    await page.goto(`http://127.0.0.1:${srv.address().port}/`);
    await page.waitForFunction(() => DATA && DATA.results.length);
    const see = async (key, area) => {
      out.text[key] = await page.locator(area).innerText();
      out.overflow[key] = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
      await page.screenshot({path: path.join(shots, key + '.png'), fullPage: false});
    };
    for(const [tab, area] of [['scan', '#tabScan'], ['pm', '#tabPM'], ['bt', '#tabBT'], ['j', '#tabJ'], ['rules', '#tabR'], ['tt', '#tabT'], ['mf', '#tabMF']]){
      await page.click(`#tabs button[data-tab="${tab}"]`);
      if(['bt', 'tt', 'mf'].includes(tab)) await page.waitForFunction(() => BT && BT.track);
      await see(tab, area);
    }
    out.filtered = await page.evaluate(() => DATA.results.filter(isMF).length);
    for(const v of ['ret', 'low', 'mfe', 'd']) await page.selectOption('#mfS', v);
    await page.click('tr[data-mfo] >> nth=0');
    const t = await page.locator('tr[data-mfo]').first().getAttribute('data-mfo').catch(() => null);
    out.detail = t || 'ok';
    await see('detail', 'body');
    await page.goto(`http://127.0.0.1:${srv.address().port}/#tt`);
    await page.reload();
    await page.waitForFunction(() => BT && BT.track);
    await page.click('[data-ttv="hist"]');
    for(const v of ['filled', 'open', 'closed', 'pending', 'nofill', 'all']) await page.selectOption('#ttHS', v);
    await see('hist', '#tArea');
    console.log(JSON.stringify(out));
  } catch(e) { console.error(e); process.exitCode = 1; }
  await browser.close(); srv.close();
});
