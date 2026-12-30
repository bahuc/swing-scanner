// Otwiera stronę na ekranie telefonu, przechodzi wszystkie zakładki i wypisuje JSON z tym, co widać.
// Użycie: node page_check.js <katalog strony> <adres bazy> <katalog na zrzuty>
const http = require('http'), fs = require('fs'), path = require('path');
const { chromium, devices } = require('playwright');
const [root, db, shots] = process.argv.slice(2);
const types = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.webmanifest': 'application/json', '.png': 'image/png'};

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
    await page.addInitScript(() => localStorage.setItem('swing_fit', '0'));          // reszta testów ogląda zwykłe tabele
    await page.addInitScript(() => localStorage.setItem('swing_state', JSON.stringify({watch: {}, trades: {
      a: {id: 'a', t: 'AAA', sd: 'L', en: 90, st: 80, tg: 130, q: 10, od: '2026-12-01', m: 1},
      b: {id: 'b', t: 'AAB', sd: 'S', en: 1200.5, st: 1300, q: 2, od: '2026-12-10', m: 1},
      c: {id: 'c', t: 'AAC', sd: 'L', en: 10, st: 9, q: 100, od: '2026-11-02', xp: 9, cd: '2027-01-05', m: 1},
      d: {id: 'd', t: 'AAD', sd: 'L', en: 10, st: 9, q: 500, od: '2026-11-03', xp: 13, cd: '2026-12-20', m: 1},
      e: {id: 'e', t: 'AAE', sd: 'L', en: 10, st: 9, q: 5, od: '2026-11-01', xp: 10.5, cd: '2026-12-11', m: 1}}})));
    await page.route('**/swing/sub/*.json*', r => r.fulfill({contentType: 'application/json', headers: {'access-control-allow-origin': '*'}, body: JSON.stringify(JSON.stringify({c: 77, d: '2026-12-21', r: [['8-K', '2026-12-20', '5.02,9.01', '0001-26-1', 'a.htm'], ['4', '2026-12-19', '', '0001-26-2', 'b.xml'], ['10-Q <b>', '2026-11-01', '', '0001-26-3', 'c.htm'], ['8-K', '2026-10-28', '2.02,9.01', '0001-26-4', 'd.htm'], ['8-K', '2025-11-05', '2.02', '0001-25-5', 'e.htm']]}))}));
    let secAsk = 0; await page.route('https://data.sec.gov/**', r => { secAsk++; r.abort(); });
    await page.clock.setFixedTime(new Date('2026-12-24T16:00:00Z'));
    await page.goto(`http://127.0.0.1:${srv.address().port}/`);
    await page.waitForFunction(() => DATA && DATA.results.length);
    const openTab = async t => { const g = await page.getAttribute(`#tabs button[data-tab="${t}"]`, 'data-in'); await page.click(`#grp [data-g=${g}]`); await page.click(`#tabs button[data-tab="${t}"]`); };
    const see = async (key, area) => {
      out.text[key] = await page.locator(area).innerText();
      out.overflow[key] = await page.evaluate(() => Math.max(innerWidth, document.documentElement.scrollWidth) - screen.width);
      await page.screenshot({path: path.join(shots, key + '.png'), fullPage: false});
    };
    // Klika każdy nagłówek dwa razy i sprawdza kolejność; oczekiwane wartości liczy niezależnie od strony.
    out.sorted = {};
    const checkTables = async area => {
      const res = await page.evaluate(async sel => {
        const done = {}, bad = [];
        const val = td => {
          let v = td.dataset.v ?? td.textContent.trim();
          if(v === '' || v === '–' || v === 'brak') return null;
          if(/^\d{4}-/.test(v)) return v;
          const unit = / ?mld/.test(v) ? 1e9 : / ?mln/.test(v) ? 1e6 : / ?tys/.test(v) ? 1e3 : 1;
          const n = parseFloat(v.replace('−', '-').replace(/(\d)[\s,](?=\d{3})/g, '$1').replace(/^\+/, ''));
          return Number.isNaN(n) || td.classList.contains('l') && td.dataset.v == null ? v : n * unit;
        };
        for(const key of [...document.querySelectorAll(sel + ' table[data-s]')].map(t => t.dataset.s)){
          const tb = () => document.querySelector(`${sel} table[data-s="${key}"]`);
          const n = tb().tHead.rows[0].cells.length; done[key] = tb().tBodies[0].rows.length;
          for(let i = 0; i < n; i++){
            const th = () => tb().tHead.rows[0].cells[i];
            if(!th().classList.contains('srt')){ if(th().textContent.trim()) bad.push([key, i, 'bez sortowania']); continue; }
            for(let k = 0; k < 2; k++){
              th().click();
              const a = th().querySelector('.arr').textContent, dir = a === '▼' ? -1 : 1;
              const vs = [...tb().tBodies[0].rows].map(r => val(r.cells[i]));
              const have = vs.filter(x => x != null), firstNull = vs.findIndex(x => x == null);
              if(firstNull >= 0 && vs.slice(firstNull).some(x => x != null)) bad.push([key, i, a, 'braki nie na końcu', vs.slice(0, 8)]);
              for(let j = 1; j < have.length; j++){
                const x = have[j - 1], y = have[j], c = typeof x === 'string' ? x.localeCompare(y, 'pl') : x - y;
                if(c * dir > 0){ bad.push([key, i, a, x, y]); break; }
              }
            }
          }
          delete HS[key];
        }
        return {done, bad};
      }, area);
      Object.assign(out.sorted, res.done); (out.badSort ||= []).push(...res.bad);
    };
    for(const [tab, area] of [['scan', '#tabScan'], ['pm', '#tabPM'], ['bt', '#tabBT'], ['j', '#tabJ'], ['rules', '#tabR'], ['tt', '#tabT'], ['mf', '#tabMF']]){
      await openTab(tab);
      if(['bt', 'tt', 'mf'].includes(tab)) await page.waitForFunction(() => BT && BT.track);
      await see(tab, area);
      await checkTables(area);
      await page.evaluate(() => renderTab());
    }
    // sortowanie zostaje po odświeżeniu danych; tabela śledzonych sortuje całość, nie tylko widoczne 60
    out.keep = await page.evaluate(async () => {
      const top = () => [...document.querySelectorAll('table[data-s="mfnow"] tbody tr .tk')].map(x => x.textContent);
      document.querySelectorAll('table[data-s="mfnow"] th')[1].click();
      const a = top(); renderMF(); await 0; await 0; const b = top();
      const want = DATA.results.filter(isMF).sort((x, y) => curPrice(y) - curPrice(x)).map(r => r.ticker);
      setTab('bt'); await 0; await 0;
      [...document.querySelectorAll('table[data-s="trk"] th')].find(t => /^Cena wtedy/.test(t.textContent)).click();
      const tr = document.querySelector('table[data-s="trk"] tbody tr'), vis = document.querySelectorAll('table[data-s="trk"] tbody tr:not([hidden])').length;
      const best = BT.track.rows.slice().sort((x, y) => y.p0 - x.p0)[0].t;
      const r = {mf: a.join() === want.join() && b.join() === want.join(), trk: tr.cells[0].textContent === best, vis, all: BT.track.rows.length};
      delete HS.trk; delete HS.mfnow; setTab('mf'); return r;
    });
    // telefon: lista „Sortuj" nad kartami
    out.cards = {};
    for(const [tab, sel, dir, js] of [['scan', '#mSort', '#mDir', 'filtered().map(r => SCOLS().find(c => c.k === sort.key).get(r))'], ['pm', '#pmSortSel', '#pmDir', 'pmFiltered().map(r => PMCOLS.find(c => c.k === pmSort.key).get(r))']]){
      await openTab(tab);
      const opts = await page.locator(sel + ' option').evaluateAll(o => o.map(x => x.value));
      for(const o of opts){
        await page.selectOption(sel, o); const a = await page.evaluate(js);
        await page.click(dir); const b = await page.evaluate(js);
        const num = v => v.filter(x => typeof x === 'number'), ok = (v, d) => num(v).every((x, i, t) => !i || (x - t[i - 1]) * d >= 0) && v.slice(num(v).length).every(x => typeof x !== 'number');
        if(typeof a.find(x => x != null) === 'number' && !(ok(a, -1) && ok(b, 1)) && !(ok(a, 1) && ok(b, -1))) out.badSort.push([tab, o]);
      }
      out.cards[tab] = opts;
      await page.selectOption(sel, tab === 'scan' ? 'atr' : 'gap');
      await see(tab + '_sort', tab === 'scan' ? '#tabScan' : '#tabPM');
    }
    await openTab('mf');
    out.filtered = await page.evaluate(() => DATA.results.filter(isMF).length);
    for(const v of ['ret', 'low', 'mfe', 'd']) await page.selectOption('#mfS', v);
    // daty wyników: kolumna, sortowanie od najbliższych i filtr
    out.earn = await page.evaluate(() => {
      const has = DATA.results.filter(r => earnDays(r) != null && earnDays(r) <= 7).map(r => r.ticker), was = {...sort};
      setTab('scan'); ['onlyMF', 'onlyWatch', 'onlyRS'].forEach(i => { $('#' + i).checked = false; });
      sort = {key: 'earn', dir: firstDir(COLS, 'earn')}; render();
      const top = document.querySelector('#tableArea tbody tr'), n = COLS.findIndex(c => c.k === 'earn');
      const r = {cell: top.children[n].textContent, first: has.includes(top.dataset.t)};
      $('#hideEarn').checked = true; render();
      r.hidden = has.length > 0 && ![...document.querySelectorAll('#tableArea tbody tr')].some(x => has.includes(x.dataset.t));
      $('#hideEarn').checked = false; sort = was; render(); setTab('mf'); return r;
    });
    // niski score: ukryty domyślnie, z wyjątkami, a wybór zostaje zapamiętany
    out.low = await page.evaluate(() => {
      setTab('scan'); ['onlyMF', 'onlyWatch', 'onlyRS'].forEach(i => { $('#' + i).checked = false; });
      const r = {def: 40}, was = $('#minScore').value; setMinScore(40); render();
      const rows = filtered(), hid = DATA.results.filter(x => !rows.includes(x));
      r.ok = hid.length > 0 && hid.every(x => x.score < 40 && !isMine(x.ticker)) && rows.some(x => x.score < 40);
      $('#q').value = hid[0].ticker; r.search = filtered().some(x => x === hid[0]); $('#q').value = '';
      $('#lowBtn').click(); r.all = filtered().length === DATA.results.length; r.saved = localStorage.getItem('swing_min');
      $('#lowBtn').click(); r.back = filtered().length === rows.length; 
      const mf = DATA.results.find(isMF), dip = DATA.results.find(x => x.moment === 'dip');
      r.why = whyListed(mf).includes('Mój filtr') && whyListed(dip).includes('korekta silnej spółki') && DATA.results.every(x => whyListed(x));
      openDetail(mf.ticker); r.card = $('#detail .why').textContent.includes('Mój filtr') && !!document.querySelector('.mcard .why'); closeDetail();
      setMinScore(was); render(); setTab('mf'); return r;
    });
    // Pump & dump: spółki, szczegóły, filtr i cena na żywo
    await page.evaluate(async () => { await pdPoll(); setTab('pd'); }); await page.screenshot({path: path.join(shots, 'pd.png')});
    out.pump = await page.evaluate(() => { const A = $('#pdArea'), c = () => [...A.querySelectorAll('[data-pd]')], e = PD.rows.find(x => x.t === 'ABB'), r = {has: c().length === Math.min(40, PD.rows.length) && !!e, xss: !A.querySelector('.nm3 b') && A.textContent.includes('<b>Inc</b>'), tab: !$('#tabPD').hidden, stat: A.querySelectorAll('[data-s=pdst] tbody tr').length};
      A.querySelector(`[data-pd="${e.id}"]`).click(); r.det = $('#pdDet').textContent.includes('Bez planu wejścia'); r.why = [...$('#pdDet').children].indexOf($('#pdDet .pdwhy')) === 2 && $('#pdDet .pdwhy').textContent.includes('Dlaczego tu jest');
      const T = x => { const d = document.createElement('div'); d.innerHTML = pdWhy({t: 'X', d: e.d, ts: e.ts, p: 3, heads: [], nw: 0, k: x.k0, ...x}); return d.textContent; };
      r.whys = [T({k0: 'vol', rv: 75, chg: -.028, gx: .243}).includes('wolumen był 75× normy, a kurs w sesji prawie stał (-2.8%)') && T({k0: 'vol', rv: 75, gx: .243}).includes('Po sesji wzrosła o kolejne 24.3%'), T({k0: 'move', rv: 46, chg: .28}).includes('Kurs skoczył w jeden dzień o +28.0%, a wolumen był 46× normy') && T({k0: 'move', chg: .28}).includes('nie znalazłem newsa'),
        T({k0: 'early', chg: .01, m0: 30, mp0: 4, m: 99}).includes('30 wpisów o niej, a dzień wcześniej 4'), T({k0: 'squeeze', sh: .26, m: 5, mp: 0}).includes('26% akcji sprzedano na krótko'), T({k0: 'jump', chg: .1, m: 9, mp: 1}).includes('Zrobiło się o niej głośno'), T({k0: 'move', k: 'jump', chg: .2, ses: 'pre'}).includes('Kurs skoczył przed sesją o +20.0%') && T({k0: 'move', k: 'jump', chg: .2}).includes('Później sytuacja się zmieniła na: wystrzeliła'), !T({k0: 'move', chg: .2, heads: ['<b>x</b>']}).includes('nie znalazłem')]; r.chart = !!$('#pdDet [data-chart=ABB]');
      A.querySelector('[data-pk=jump]').click(); r.kind = c().length > 0 && c().length === PD.rows.filter(x => x.k === 'jump').length && $('#pdKind').value === 'jump'; A.querySelector('[data-pk=jump]').click(); r.off = c().length === Math.min(40, PD.rows.length);
      const was = LQ, end = e.end; e.end = 0; LQ = {ABB: {p: e.p * 2, ts: Date.now() / 1000 + 9e6}}; renderPD(); r.live = A.querySelector(`[data-pd="${e.id}"] .pc`).textContent.replace('▲ ', ''); LQ = was; e.end = end; renderPD(); return r; });
    // Głośno: lista z Reddita, szczegóły, cena na żywo i filtr wielkości
    await page.evaluate(async () => { await bzPoll(); setTab('bz'); });
    await page.screenshot({path: path.join(shots, 'bz.png')});
    out.buzz = await page.evaluate(() => {
      const r = {}, A = $('#bzArea'), tr = () => [...A.querySelectorAll('tr[data-bz]')], t = tr()[0].dataset.bz;
      r.rows = tr().length; r.def = $('#bzSize').value === 'all' && tr().length === BZ.rows.length; r.xss = !A.querySelector('td b b') && A.textContent.includes('<b>x</b>'); r.tag = tr()[0].textContent.includes('kontrakt / umowa');
      tr()[0].click(); r.det = $('#bzDet').textContent.includes('Ryzyko pump & dump') && $('#bzDet a').href.includes('reddit.com/search');
      r.plan = $('#bzDet .plan').textContent.includes('To tylko wyliczenie');
      const w0 = BZ.rows.find(x => x.ticker === t), k0 = w0.k; w0.k = 'pump'; r.nopump = !bzDetail(w0).includes('class="plan"'); w0.k = k0;
      const was = LQ; LQ = {[t]: {p: 77.77, chg: .1, ts: Date.now() / 1000}}; renderBZ(); r.live = tr()[0].textContent.includes('77.77'); LQ = was;
      $('#bzSize').value = 'penny'; $('#bzSize').onchange({target: $('#bzSize')}); r.size = tr().length;
      $('#bzSize').value = 'small'; $('#bzSize').onchange({target: $('#bzSize')});
      const n = tr().length, w1 = BZ.rows.find(x => x.ticker === t), k1 = w1.k; w1.k = 'flew'; renderBZ(); A.querySelector('[data-bk=flew]').click();
      r.kind = [tr().length === BZ.rows.map(bzLive).filter(x => x.small && x.k === 'flew').length && tr().length > 0, tr().every(x => x.textContent.includes('już wystrzeliła')), $('#bzKind').value, A.querySelector('[data-bk=flew]').classList.contains('on')];
      A.querySelector('[data-bk=flew]').click(); r.kindOff = tr().length === n; $('#bzKind').value = 'flew'; $('#bzKind').onchange({target: $('#bzKind')}); r.kindSel = BF.k; $('#bzKind').value = ''; $('#bzKind').onchange({target: $('#bzKind')}); w1.k = k1; renderBZ(); r.kindAll = tr().length === n; return r;
    });
    await page.waitForTimeout(500);
    await page.screenshot({path: path.join(shots, 'bz_det.png')});
    // wykres: zakresy, linia stopu, odczyt ceny pod palcem
    const good = await page.evaluate(() => DATA.results.find(isGood).ticker);
    await page.evaluate(t => { setTab('scan'); openDetail(t); }, good);
    await page.waitForFunction(() => document.querySelector('#detail .chart svg'));
    await page.waitForTimeout(400);
    out.chart = await page.evaluate(async () => {
      const r = {}, C = () => document.querySelector('#detail .chart'); r.daily = C().querySelectorAll('svg rect').length > 100; r.ranges = [];
      for(const [k] of CR){ C().querySelector(`[data-chr="${k}"]`).click(); for(let i = 0; i < 40 && !C().querySelector('svg'); i++) await new Promise(f => setTimeout(f, 50));
        if(k === 'd1') r.pc = C().querySelector('svg').textContent.includes('wczoraj'); if(k === 'h1'){ await new Promise(f => setTimeout(f, 200)); r.hours = chRows(C().dataset.chart, 'h1').length > 30; } r.ranges.push(!!C().querySelector('svg') && !/NaN/.test(C().innerHTML)); }
      const st = k => C().querySelector(`[data-chs="${k}"]`).click(); r.line = r.candles = true;
      for(const [k] of CR){ C().querySelector(`[data-chr="${k}"]`).click(); st('l'); r.line &&= !!C().querySelector('.chw polyline') && localStorage.getItem('swing_chs') === 'l'; st('c'); r.candles &&= !C().querySelector('.chw polyline') && !/NaN/.test(C().innerHTML) && C().querySelectorAll('.chw svg rect').length <= 2 * 121; }
      r.vol = /Wolumen (rośnie|spada|bez zmian)/.test(C().querySelector('.chv').textContent) && C().querySelectorAll('.chv rect').length === 10;
      r.labels = [...C().querySelectorAll('[data-chr]')].map(b => b.textContent).join(); C().querySelector('[data-chr="3m"]').click(); r.stop = C().querySelector('svg').textContent.includes('stop ');
      const svg = C().querySelector('svg'), b = svg.getBoundingClientRect(), before = C().querySelector('.chr').textContent;
      svg.dispatchEvent(new PointerEvent('pointerdown', {clientX: b.left + 100, clientY: b.top + 50})); r.read = C().querySelector('.chr').textContent.includes('otw.');
      svg.dispatchEvent(new PointerEvent('pointerleave')); r.back = C().querySelector('.chr').textContent === before; return r;
    });
    await page.evaluate(() => document.querySelector('#detail .chart').scrollIntoView());
    await page.screenshot({path: path.join(shots, 'chart3m.png')});
    await page.evaluate(() => { document.querySelector('#detail [data-chr="m5"]').click(); document.querySelector('#detail .chart').scrollIntoView(); });
    await page.screenshot({path: path.join(shots, 'chart5m.png')});
    for(const k of ['n1', 'h1', 'd1', 'w1', '6m', '1y', '5y']){
      await page.evaluate(l => document.querySelector(`#detail [data-chs="${l}"]`).click(), k === 'd1' || k === '1y' ? 'l' : 'c');
      await page.evaluate(k => { document.querySelector(`#detail [data-chr="${k}"]`).click(); document.querySelector('#detail .chart').scrollIntoView(); }, k);
      await page.waitForTimeout(250);
      await page.screenshot({path: path.join(shots, `ch_${k}.png`)});
    }
    Object.assign(out.chart, await page.evaluate(async () => {
      const r = {saved: localStorage.getItem('swing_chr')}, b = document.createElement('div'); b.innerHTML = chartBox('BRAK'); $('#rArea').append(b);
      await new Promise(f => setTimeout(f, 400)); r.none = b.textContent.includes('Tego wykresu jeszcze nie ma'); b.remove(); closeDetail(); return r; }));
    // wysłane sygnały
    await page.evaluate(async () => { sgTs = 0; await sgPoll(); setTab('sg'); });
    await page.waitForTimeout(400);
    await page.screenshot({path: path.join(shots, 'sg.png')});
    out.sig = await page.evaluate(async () => {
      const r = {}, A = $('#sgArea'), tr = () => [...A.querySelectorAll('tr[data-sg]')]; r.rows = tr().length === new Set(SG.map(x => x.t)).size && SG.length > 1;
      const d0 = SG[0], dup = {...d0, id: d0.id + '_x', k: 'best', ts: Math.max(...SG.map(x => x.ts)) + 60, p: d0.p * 1.02, more: undefined}; const n0 = tr().length; SG.push(dup); renderSG(); const g = sgUniq().find(x => x.t === d0.t);
      r.one = tr().length === n0 && tr()[0].dataset.sg === g.id && tr()[0].textContent.includes('pierwsza') && g.more.length >= 1 && g.k === 'best' && g.p <= dup.p && /\+\d wiadomo/.test(A.querySelector(`tr[data-sg="${g.id}"]`).textContent) && sgDetail(g).includes('Kolejne wiadomości'); SG.pop(); renderSG();
      const e = SG.find(x => x.id === tr()[0].dataset.sg), was = LQ, q = p => { LQ = {[e.t]: {p, chg: 0, ts: Date.now() / 1000, prev: p}}; renderSG(); return A.querySelector(`tr[data-sg="${e.id}"]`); };
      delete e.end; delete e.hit; e.ts = Date.now() / 1000 - 60; r.live = q(e.p * 1.1).cells[1].textContent; r.stop = q(e.stop - .01).cells[4].textContent; LQ = was; renderSG();
      A.querySelector(`tr[data-sg="${e.id}"]`).click(); r.det = $('#sgDet').textContent.includes('Cena sygnału'); await new Promise(f => setTimeout(f, 500)); r.chart = !!$('#sgDet .chart svg') && $('#sgDet svg').textContent.includes('sygnał');
      $('#sgKind').value = 'buzz'; $('#sgKind').onchange({target: $('#sgKind')}); r.filter = tr().length > 0 && tr().length < sgUniq().length && tr().length === new Set(SG.filter(x => x.k === 'buzz').map(x => x.t)).size; $('#sgKind').value = ''; $('#sgKind').onchange({target: $('#sgKind')}); return r;
    });
    await page.evaluate(() => $('#sgDet').scrollIntoView());
    await page.screenshot({path: path.join(shots, 'sg_det.png')});
    // symulator: kupno za 1000 $, sprzedaż według Żółwi, cena na żywo
    out.t2 = await page.evaluate(() => {
      const r = {}, wasT = T2, A = () => $('#t2Area'), bk = (o) => ({cap: 1000, base: 1000, dd: .1, eq: [['2026-01-02', 1000], ['2026-12-24', 1100]], sum: {l: {n: 1, w: 1, pl: 60, o: 1, ou: 2, opl: 40}, s: {n: 1, w: 0, pl: -20, o: 0, ou: 0, opl: 20}}, open: [{t: 'AAA', s: 1, sys: 20, d: '2026-12-01', n: 2, q: 5, u: [['2026-12-01', 100, 97], ['2026-12-02', 101, 97, 97, '2026-12-03']], p: 104, pl: 40, ex: 99, nx: null}, {t: 'BBB', s: -1, sys: 55, d: '2026-12-01', n: 2, q: 5, u: [['2026-12-01', 100, 104]], p: 96, pl: 20, ex: 106, nx: 95}, {t: 'FFF', s: 1, sys: 20, d: '2026-12-01', n: 2, q: 5, u: [['2026-12-01', 100, 96]], p: 104, pl: 0, ex: 90, nx: 101}],
        done: [{t: 'CCC', s: -1, sys: 20, d: '2026-11-01', xd: '2026-11-09', why: 'stop', pl: -20, u: [['2026-11-01', 50, 54, 54, '2026-11-09']]}], skip: [['2026-12-01', 'DDD', -1, 'limit: <b>x</b>']], plan: [{t: 'EEE', ku: 55, kd: 20, up: 110, dn: 90, p: 109, n: 2, a: .5, b: 9.5, ld: '12 porcji w jedną stronę'}], ...o});
      T2 = {ts: 1, names: {GC: 'Złoto'}, stk1: bk(), stk2: bk({eq: [['2026-01-02', 1000], ['2026-12-24', 800]]}), fut1: bk({open: [{t: 'GC=F', s: -1, sys: 20, d: '2026-12-01', n: 2, q: 5, u: [['2026-12-01', 100, 104]], p: 96, pl: 20, ex: 106}]}), fut2: null}; T2F.u = 'stk'; T2F.s = 1; T2F.all = false; setTab('tt2');
      r.big = A().querySelector('.simtop .big').textContent; r.cards = [...A().querySelectorAll('.simc .nm3')].map(x => x.textContent); r.txt = [...A().querySelectorAll('.simft')].map(x => x.textContent.replace(/\s+/g, ' ')); r.sum = [...$('#t2Sum').querySelectorAll('tbody tr')].map(t => t.cells[6].textContent); r.four = $('#t2Four').querySelectorAll('tbody tr').length;
      r.near = [...A().querySelectorAll('table[data-s=t2n] tbody tr')].map(t => [...t.cells].map(c => c.textContent.trim()).join('|')); A().querySelector('[data-t2="all:true"]').click(); r.all = A().querySelectorAll('table[data-s=t2n] tbody tr').length; r.xss = A().textContent.includes('limit: <b>x</b>');
      A().querySelector('[data-t2="s:2"]').click(); r.s2 = A().querySelector('.simtop .r').textContent; A().querySelector('[data-t2="s:1"]').click(); A().querySelector('[data-t2="u:fut"]').click(); r.fut = A().querySelector('.simc .tk').textContent; r.rules = A().textContent.includes('Whipsaw'); r.leg = A().querySelectorAll('.leg').length;
      T2 = wasT; T2F.u = 'stk'; localStorage.removeItem('swing_t2'); renderT2(); return r; });
    out.leg = await page.evaluate(() => { const r = {}, has = (a, w) => w.every(x => [...document.querySelectorAll(a + ' .leg dt')].some(d => d.textContent === x)); setTab('sg'); r.sg = has('#sgArea', ['zysk 2N przed stopem', 'spadła do stopu', 'obserwuję', ...Object.values(SK).map(x => x[1])]);
      setTab('sim'); r.sim = has('#simArea', Object.values(SIMST).map(x => x[1])); setTab('scan'); r.scan = has('#tableArea', [...new Set(Object.values(MOM).map(x => x[2]))]); legOpen = true; render(); r.keep = $('#tableArea .leg').open; legOpen = false; render(); return r; });
    const vp = page.viewportSize(); await page.setViewportSize({width: 1200, height: 800});
    await page.evaluate(() => { setTab('scan'); $('#btnCols').click(); });
    out.cols = await page.evaluate(() => { const r = {}, th = k => document.querySelector(`#tableArea th[data-k="${k}"]`), P = $('#colPanel'); r.n = P.querySelectorAll('[data-col]').length === COLS.length; const c = P.querySelector('[data-col=secday]'); c.checked = false; c.onchange(); r.hid = getComputedStyle(th('secday')).display; const i = [...th('secday').parentElement.cells].indexOf(th('secday')), td = document.querySelector('#tableArea tr.rw'); r.td = td ? getComputedStyle(td.cells[i]).display : 'none';
      const w = P.querySelector('[data-colw=pillars]'); w.value = 40; w.oninput(); r.w = th('pillars').offsetWidth; render(); r.after = [getComputedStyle(th('secday')).display, th('pillars').offsetWidth]; r.save = localStorage.getItem('swing_cols'); return r; });
    { const rz = page.locator('#tableArea th[data-k=ticker] .rz'); await rz.evaluate(e => e.scrollIntoView({block: 'center'})); const b = await rz.boundingBox(), was = await page.evaluate(() => [document.querySelector('#tableArea th[data-k=ticker]').offsetWidth, sort.key + sort.dir]); await page.mouse.move(b.x + 7, b.y + 8); await page.mouse.down(); await page.mouse.move(b.x - 33, b.y + 8, {steps: 4}); await page.mouse.up();
      out.drag = await page.evaluate(was => [document.querySelector('#tableArea th[data-k=ticker]').offsetWidth - was[0], sort.key + sort.dir === was[1]], was); }
    out.tap = await page.evaluate(() => { const th = k => document.querySelector(`#tableArea th[data-k="${k}"]`), was = {...sort}; colDragT = 0;          // telefon wskazuje uchwyt, choć palec jest na nazwie
      const go = (k, x) => { const t = th(k), r = t.getBoundingClientRect(), o = {bubbles: true, cancelable: true, clientX: r.left + r.width * x, clientY: r.top + 5, pointerId: 7, button: 0}, z = t.querySelector('.rz'); ['pointerdown', 'pointerup'].forEach(n => z.dispatchEvent(new PointerEvent(n, o))); z.dispatchEvent(new MouseEvent('click', o)); return sort.key; };
      const r = [go('rs', .4), go('rsi', .97)]; sort = was; colDragT = 0; render(); return r; });
    { const c = async k => { const b = await page.locator(`#tableArea th[data-k=${k}]`).boundingBox(); return [b.x, b.width, b.y + b.height / 2]; };
      await page.evaluate(() => { $('#tableArea .tw-cards').scrollLeft = 0; }); const was = await page.evaluate(() => sort.key + sort.dir), a = await c('price'), b = await c('score');
      await page.mouse.move(a[0] + 10, a[2]); await page.mouse.down(); await page.mouse.move(a[0] - 10, a[2], {steps: 3}); const tag = await page.evaluate(() => (document.querySelector('.ctag') || {}).textContent); await page.mouse.move(b[0] + 5, b[2], {steps: 6}); await page.screenshot({path: path.join(shots, 'colmove.png')}); await page.mouse.up();
      out.colMove = await page.evaluate(([was, tag]) => { const ks = () => [...document.querySelectorAll('#tableArea th[data-k]')].map(t => t.dataset.k), i = ks().indexOf('price'), tr = document.querySelector('#tableArea tr.rw'), P0 = [ks()[i - 1], ks()[i + 1]];
        const w = document.querySelector('#tableArea th[data-k=pillars]').offsetWidth, hid = getComputedStyle(document.querySelector('#tableArea th[data-k=secday]')).display, r0 = DATA.results.find(x => x.ticker === tr.dataset.t);
        render(); return {tag, near: P0, again: ks().indexOf('price') === i, sort: sort.key + sort.dir === was, w, hid, cells: tr.children.length === COLS.length, price: !r0 || tr.children[i].textContent.includes(num(curPrice(r0), 2).slice(0, 3)), ord: COLV.ord.indexOf('price') === COLV.ord.indexOf('score') - 1, panel: [...document.querySelectorAll('#colPanel [data-col]')].findIndex(x => x.dataset.col === 'price') === i, tags: document.querySelectorAll('.ctag,.cdrag,.cl,.cr').length}; }, [was, tag]); }
    await page.screenshot({path: path.join(shots, 'cols.png')});
    out.colsBack = await page.evaluate(() => { $('#colReset').click(); $('#colClose').click(); return [localStorage.getItem('swing_cols'), $('#colPanel').hidden, $('#colCss').textContent.trim()]; });
    await page.setViewportSize(vp);
    await page.evaluate(() => { setTab('sim2'); }); await page.waitForFunction(() => S2 && S2.a.pos.length, null, {timeout: 10000}).catch(() => {});
    out.sim2 = await page.evaluate(() => {
      const was = [SG, LQ, S2], now = Date.now() / 1000, D = n => etDay(now + n * 86400), r = {}, A = $('#sim2Area'); r.real = A.querySelectorAll('[data-s2]').length > 0 && !!$('#s2Acc');
      const pos = (id, o) => ({id, t: id, d: D(-3), n: 20, win: 10, q: 10, u: [[D(-3), 100]], stop: 60, st: 'open', lv: 95, nx: 110, p: 104, ld: D(-1), brk: 1, ...o});
      const f = (o, q) => { LQ = q ? {A: {ts: now, ...q}} : {}; const x = s2Now(pos('A', o)); return [x.st, x.u.length, x.p, +x.r.toFixed(3)]; };
      r.now = [f({}), f({}, {p: 111, hi: 125, lo: 103, open: 104}), f({}, {p: 97, hi: 104, lo: 94, open: 103}), f({}, {p: 97, hi: 97, lo: 90, open: 92}), f({n: 2, lv: 96, nx: 101}, {p: 96.5, hi: 103, lo: 96.2, open: 100}), f({st: 'stop', x: 97, u: [[D(-3), 100], [D(-2), 110]]}, {p: 200})];
      const g = q => { LQ = q ? {A: {ts: now, ...q}} : {}; const x = s2Now(pos('A', {o: 1, p: 100, d: D(-1), u: [[D(-1), 100]]})); return [x.st, x.u.map(u => u[1]), x.pl == null ? null : +x.pl.toFixed(1), +x.inv.toFixed(1)]; }; r.off = [g(), g({p: 126, hi: 127, lo: 124, open: 125}), g({p: 84, hi: 125, lo: 83, open: 125})];
      const sg = (id, o) => ({id, t: id, k: 'ok', d: D(-3), ts: now - 3 * 86400, p: 100, n: 20, stop: 60, day: 2, c: [], sim: {st: 'open', lv: 95, p: 104, n: 2, ld: D(-1)}, ...o});
      SG = [sg('A'), sg('B', {sim: {st: 'stop', x: 90, xd: D(-1), n: 1}}), sg('C', {ts: now, d: D(0), day: 0, sim: null})]; LQ = {};
      S2 = {ts: now - 3600, a: {pos: [pos('A', {u: [[D(-3), 100], [D(-2), 102]]}), pos('B', {st: 'stop', x: 95, xd: D(-1)})]}, b: {cap: 1000, pos: [pos('A', {q: .5})], skip: [['x_B_ok', '<b>limit</b>']]}}; renderSim2();
      r.rows = [...A.querySelectorAll('[data-s2]')].map(x => x.dataset.s2).sort().join(); r.big = A.querySelector('.simtop .big').textContent; r.cmp = [...$('#s2Cmp').querySelectorAll('tbody tr')].slice(0, 5).map(t => [...t.cells].slice(1).map(c => c.textContent).join(' | '));
      r.win = $('#s2Cmp').querySelectorAll('.s2win').length; r.verdict = $('#s2Cmp').querySelector('p').textContent; r.rest = $('#s2Rest').textContent; r.acc = [...$('#s2Acc').querySelectorAll('.card .v')].map(x => x.textContent); r.xss = $('#s2Acc').textContent.includes('<b>limit</b>: B');
      r.def = [SIMC, simView, esc('W&amp;T <b>'), esc('W&T')]; A.querySelector('[data-simc="100"]').click(); A.querySelector('[data-simv=l]').click(); r.c100 = [A.querySelector('.simtop .big').textContent, $('#s2Cmp').querySelectorAll('tbody tr')[2].cells[2].textContent, $('#s2Acc .card .v').textContent, A.querySelectorAll('tr[data-s2]').length, A.querySelectorAll('.simc').length];
      setTab('sim'); const A1 = $('#simArea'); r.l1 = [A1.querySelectorAll('tr[data-sim]').length, A1.querySelectorAll('.simc').length, A1.querySelector('.simtop .big').textContent, localStorage.getItem('swing_sim')]; const inp = A1.querySelector('[data-simi]'); inp.value = '250'; inp.onchange(); r.own = SIMC; const i2 = A1.querySelector('[data-simi]'); i2.value = '-5'; i2.onchange(); r.bad = SIMC;
      A1.querySelector('[data-simc="1000"]').click(); A1.querySelector('[data-simv=k]').click(); r.back = [A1.querySelectorAll('.simc').length > 0, SIMC, simView]; setTab('sim2');
      [SG, LQ, S2] = was; renderSim2(); A.querySelector('[data-s2]').click(); r.open = $('#detail').classList.contains('open'); closeDetail(); return r; });
    await page.evaluate(() => window.scrollTo(0, 0)); await page.screenshot({path: path.join(shots, 'sim2.png')});
    out.sim = await page.evaluate(() => {
      const was = [SG, LQ], now = Date.now() / 1000, D = n => etDay(now + n * 86400), r = {}, mk = (id, o) => ({id, t: id, k: 'ok', d: D(-3), ts: now - 3 * 86400, p: 100, stop: 90, day: 2, c: [], ...o});
      const f = (o, q) => { LQ = q ? {A: q} : {}; const x = simNow(mk('A', o)); return [x.st, x.r == null ? null : +x.r.toFixed(3), x.lv, x.n]; }, sim = {st: 'open', lv: 95, p: 104, n: 2, ld: D(-1)};
      r.now = {eve: f({sim}), live: f({sim}, {p: 110, lo: 104, ts: now}), cut: f({sim}, {p: 97, lo: 94, open: 103, ts: now}), gap: f({sim}, {p: 97, lo: 90, open: 92, ts: now}), sold: f({sim: {st: 'low', x: 130, xd: D(-1), n: 9}}, {p: 50, ts: now}), fresh: f({day: 0, d: D(0), ts: now - 60}, null), first: f({day: 0, d: D(0), ts: now - 60}, {p: 101, lo: 80, ts: now})};
      const off = {day: 0, d: D(-1), ts: now - 60000, o: 1}; r.off = [f({...off, sim: {st: 'open', lv: 90, p: 100, n: 0, ld: D(-1)}}, null), f({...off}, {p: 110, lo: 104, open: 105, ts: now}), f({...off}, {p: 91, lo: 89, open: 105, ts: now}), f({...off, sim: {st: 'open', lv: 95, p: 110, b: 105, n: 1, ld: D(0)}}, null), f({...off, sim: {st: 'low', x: 126, b: 105, r: .2, xd: D(0), n: 1}}, null), f({...off, n: 5}, {p: 94, lo: 94, open: 105, ts: now})];
      SG = [mk('A', {sim}), mk('B', {k: 'best', sim: {st: 'stop', x: 90, xd: D(-1), n: 1, w: -.1, sp: .01}}), mk('A2', {t: 'A', ts: now - 86400, d: D(-1)}), mk('B2', {t: 'B', ts: now, d: D(0), day: 0})]; LQ = {}; setTab('sim');
      const A = $('#simArea'), tr = () => [...A.querySelectorAll('[data-sim]')].map(x => x.dataset.sim).sort().join(); r.rows = tr(); r.cards = [...A.querySelectorAll('.simtop .big, .simtop .r, .card .v')].map(x => x.textContent); r.col = ['A', 'B', 'B2'].map(k => A.querySelector(`[data-sim=${k}]`).className); r.pc = A.querySelector('[data-sim=B] .pc').textContent;
      $('#simSo').value = 'up'; $('#simSo').onchange({target: $('#simSo')}); r.sort = [...A.querySelectorAll('[data-sim]')].map(x => x.dataset.sim).join(); SIMF.so = 'ts'; LQ = {A: {p: 100.02, ts: now}}; renderSim(); r.flat = A.querySelector('[data-sim=A] .pc').className + A.querySelector('[data-sim=A] .pc').textContent; r.rest = [$('#simRest').textContent, ...[...A.querySelectorAll('.simwin i')].map(x => Math.round(parseFloat(x.style.width)))]; LQ = {A: {p: 97, lo: 94, open: 103, ts: now}}; renderSim();
      const cutTxt = () => A.querySelector('[data-sim=A]').textContent.replace(/\s+/g, ' '), one = cutTxt(); simView = 'l'; renderSim(); r.cut = [one.includes('sprzedaż95.00'), one.includes('Cena teraz: 97.00●, od kupna -3.0%'), !one.includes('teraz ●'), cutTxt().includes('95.00sprzedaż · teraz 97.00')]; simView = 'k'; LQ = {}; renderSim(); r.cutOff = !A.querySelector('.simcut'); r.kinds = A.querySelectorAll('table[data-s=simk] tbody tr').length;
      $('#simSt').value = 'sold'; $('#simSt').onchange({target: $('#simSt')}); r.sold = tr(); SIMF.st = ''; [SG, LQ] = was; renderSim(); r.real = tr().length > 0;
      A.querySelector('[data-sim]').click(); r.open = $('#detail').classList.contains('open'); closeDetail(); return r;
    });
    await page.evaluate(() => window.scrollTo(0, 0)); await page.screenshot({path: path.join(shots, 'sim.png')});
    // wnioski: karta spółki, tabela z badania i własne sygnały
    out.les = await page.evaluate(() => {
      const r = {}, was = SG, g = DATA.results.find(isGood), o = g.lf; g.lf = ['big', 'hivol', 'mkt5']; r.card = /na (plus|minus)/.test(lesSec(g)) || lesKind(moment(g)) === 'mf'; g.lf = o;
      SG = []; setTab('bt'); r.box = $('#lesBox').querySelectorAll('tr').length > 10; r.empty = $('#ownLes').textContent.includes('nie dobiegł');
      SG = Array.from({length: 80}, (_, i) => ({id: 'x' + i, t: 'T' + i, k: 'ok', d: '2026-12-01', ts: 1, p: 10, r: (i % 2 ? -1 : 1) * (.01 + i / 1000), x: .01, hit: i % 2 ? 'dn' : 'up', end: 1, c: [], lf: [...(i % 10 < 8 === (i % 2 === 0) ? ['big'] : []), ...(i < 3 ? ['small'] : [])]}));
      renderBT(); const A = $('#ownLes'); r.n = A.querySelector('b').textContent; r.win = A.textContent.match(/\((\d+%)\)/)[1]; const row = t => [...A.querySelectorAll('table[data-s=ownc] tr')].find(x => x.textContent.includes(t)).cells[3].textContent;
      r.verdict = {'duży': row('duży obrót'), 'mały': row('mały obrót')}; r.names = A.textContent.includes('T78'); return r;
    });
    await page.evaluate(() => $('#ownLes').scrollIntoView());
    await page.screenshot({path: path.join(shots, 'les.png')});
    await page.evaluate(() => $('#lesBox').scrollIntoView());
    await page.screenshot({path: path.join(shots, 'les2.png')});
    await page.evaluate(async () => { sgTs = 0; await sgPoll(); const g = DATA.results.find(isGood); setTab('scan'); openDetail(g.ticker); });
    await page.waitForTimeout(400);
    await page.evaluate(() => (document.querySelector('#detail .les') || document.querySelector('#detail')).scrollIntoView());
    await page.screenshot({path: path.join(shots, 'les_card.png')});
    await page.evaluate(() => closeDetail());
    // plan na 1000 $: liczba akcji, stop 2N, strata, kwota i dziennik
    out.plan = await page.evaluate(() => {
      const r = {}, was = ST, C = {acc: 1000, base: 1000, free: 1000, usd1N: 10}, c = planCalc(120, 5, C), m = Date.now(); r.calc = [c.q, c.cost, c.stop, c.loss]; r.frac = planCalc(2000, 50, C).q; r.cash = planCalc(120, .5, C).q;
      ST = {watch: {}, trades: {}, cfg: {}}; r.def = [ACC(), capInfo().base];
      const b = document.createElement('div'); b.innerHTML = planBox({t: 'ZZZ', entry: 120, N: 5, why: 'dobry czas', exit: 'x'}); $('#rArea').append(b); r.risk = b.textContent.includes('ok. 20 $ (2.0% kapitału)');
      const i = b.querySelector('.planAmt'); i.value = 2400; i.dispatchEvent(new Event('change', {bubbles: true})); r.amt = b.textContent.includes('4 szt. (480 $)') && b.textContent.includes('Za całość:') && ACC() === 2400 && TT.acc === 2400;
      const y = todayISO().slice(0, 4), T = (t, q, sc, xp) => ({t, sd: 'L', en: 10, st: 8, q, sc, xp, cd: xp ? y + '-01-02' : null, m}), base = pl => riskBase(1000, pl.map((x, k) => [y + '-01-0' + (k + 1), x]), y).base;
      r.base = [base([]), base([-99]), base([-100]), base([-100, -80]), base([-100, 99]), base([-100, 100]), riskBase(1000, [['2001-01-01', -500]], y).base].map(Math.round);
      ST = {watch: {}, cfg: {}, trades: {a: T('QQA', 40, 'Technology'), b: T('QQB', 20, 'Technology'), c: T('QQC', 40, 'Consumer Cyclical')}}; r.lim = [limitsFor('QQA', 1, 'Technology').length, limitsFor('QQX', 1, 'Technology').length, limitsFor('QQX', 1, 'Healthcare').length, limitsFor('QQX', 3, 'Healthcare').length];
      setTab('tt'); r.box = [...document.querySelectorAll('#ttLim tbody tr')].map(x => x.cells[2].textContent.trim()).join();
      ST = {watch: {}, cfg: {}, trades: {a: T('QQA', 60, null, 8)}}; r.loss = planBox({t: 'ZZZ', entry: 120, N: 5, why: 'x', exit: 'x'}).includes('Po stratach w tym roku');
      ST = {watch: {}, cfg: {}, trades: {}}; setTab('tt'); r.tt = $('#ttAcc').value === '1000'; r.merge = mergeState({cfg: {acc: {v: 5, m: 1}}}, {cfg: {acc: {v: 7, m: 2}}}).cfg.acc.v;
      const jr = {t: 'QQJ', sd: 'L', en: 10, st: 9, q: 5, od: '2026-12-22', xp: null}, js = {t: 'QQK', sd: 'S', en: 10, st: 12, q: 5, od: '2026-12-22', xp: null}, pr0 = window.prompt;
      ST = {watch: {}, cfg: {}, trades: {a: jr, b: js}}; colDragT = 0; setTab('j'); renderJournal(); window.prompt = () => '11,5'; document.querySelector('[data-jstop="a"]')?.click(); window.prompt = pr0;
      r.jr = [jr.st, jr.s0, tradeCalc(jr, 13).R, tradeCalc(jr, 13).risk$, tradeCalc(js, 8).R, tradeCalc(js, 8).risk$, num(.16342), num(13.065), num(.5, 2)];
      const kSX = SX.QQK, kCH = CH.QQK, kLQ = LQ.QQK; SX.QQK = {si: .478}; CH.QQK = {d: {t: [20261222, 20261223], o: [2.8, 2.9], h: [3, 3], l: [2.7, 2.8], c: [2.9, 2.94], v: [1, 1]}}; LQ.QQK = {p: 3.61, prev: 2.94, hi: 3.85, lo: 2.97, ts: Date.now() / 1000};
      const bar = chRows('QQK', '3m').pop(); r.fx = [shOf('QQK', {sh: .167}), shOf('BRAK', {sh: .167}), bar.o >= bar.l && bar.o <= bar.h, debtC([.055, .059, .071, .219]) < .08, debtC([.05, .06, .07, .08]), cashAll({cash: 29, burn: 1, q: null}, 'QQK')];
      const c0 = DATA.results[0], cl = c0.live; c0.live = {p: 77.7, prev: 70, chg: .11, hi: 78, lo: 70, vol: 1, ts: Date.now() / 1000}; openDetail(c0.ticker); r.fx.push(+$('#cEntry').value === rp(curPrice(c0))); $('#cEntry').value = .01; $('#cEntry').dispatchEvent(new Event('input')); r.fx.push(/poniżej zera/.test($('#cOut').textContent)); c0.live = cl; closeDetail(true);
      SX.QQK = kSX; CH.QQK = kCH; LQ.QQK = kLQ;
      ST = was; b.querySelector('[data-planj]').click(); r.journal = [$('#jEn').value, $('#jSt').value].join(); b.remove(); saveLocal();
      const g = DATA.results.find(isGood), n = DATA.results.find(isLate) || DATA.results.find(x => !moment(x).k);
      r.line = planLine(g).includes('stop') && !!planFor(g); r.none = planLine(n) === '' && planFor(n) === null; return r;
    });
    await page.evaluate(() => { setTab('scan'); openDetail(DATA.results.find(isGood).ticker); document.querySelector('#detail .plan').scrollIntoView(); });
    await page.screenshot({path: path.join(shots, 'plan.png')});
    await page.evaluate(() => { closeDetail(); setTab('tt'); $('#ttAcc').closest('.box').scrollIntoView(); });
    await page.waitForTimeout(700);
    await page.evaluate(() => $('#ttAcc').closest('.box').scrollIntoView());
    await page.screenshot({path: path.join(shots, 'tt.png')});
    await page.evaluate(() => { document.querySelector('#tArea tr[data-tt]').click(); });
    await page.screenshot({path: path.join(shots, 'tt_det.png')});
    await page.evaluate(() => closeDetail());
    // Top typy i Bessa: kryteria widoczne w zakładce, dwa systemy, prawdziwe wyniki, cena na żywo i stan rynku
    out.nav = await page.evaluate(() => { const r = {}, vis = () => [...document.querySelectorAll('#tabs button')].filter(b => b.offsetWidth).length; document.querySelector('#grp [data-g=t]').click(); r.tm = tab === 'tm' && !vis(); document.querySelector('#grp [data-g=o]').click(); r.o = vis(); document.querySelector('#grp [data-g=s]').click(); r.s = vis(); document.querySelector('#grp [data-g=m]').click(); r.m = vis(); r.hash = location.hash;
      document.querySelector('[data-mylist]').click(); r.my = [tab, TW.m, QO.cur]; document.querySelector('#grp [data-g=q]').click(); r.q = document.activeElement.id; $('#tmQ').blur(); tmGo('pulpit'); return r; });
    await page.waitForFunction(() => TM && TM.q && TN && SCR && EV && MOOD && TI && TI.length, null, {timeout: 8000});
    out.ahbrk = await page.evaluate(async () => {          // Pre/After w dziale Sygnały: lista wybić poza sesją
      const r = {}, keep = [PM, PMV], row = (t, gap, brk, o = {}) => ({ticker: t, name: t + ' Inc', gap, brk, hi20: 10, hi55: 12, pm_price: 13, prev_close: 9.5, pm_dollar: 5e5, flags: [], signals: [], headlines: [], ses: {}, pm_score: 1, ...o});
      document.querySelector('#grp [data-g=s]').click(); document.querySelector('#tabs [data-tab=pm]').click(); r.grp = [...document.querySelectorAll('#grp button')].map(b => b.dataset.g).join(''); r.subs = [...document.querySelectorAll('#tabs button')].filter(b => b.offsetWidth).map(b => b.dataset.tab).join(' '); r.tab = [tab, $('#fnbar').hidden, [...document.querySelectorAll('#tabs button')].filter(b => b.offsetWidth).length];
      PMV = ''; PM = normPM({session: 'pre', generated_ts: Date.now() / 1000, universe: 9, sources: {}, results: [row('BRKA', .05, 20), row('BRKB', .03, 55), row('NOBR', .2, 0), row('THIN', .1, 20, {pm_dollar: 500}), row('DOWN', -.1, 20)], more: [row('MORE', .02, 20)]});
      $('#pmHideSmall').checked = true; renderPM(); r.rows = [...document.querySelectorAll('#pmBrk tr.rw')].map(x => x.dataset.pm); r.say = document.querySelector('#pmBrk h4').innerText.replace(/\s+/g, ' ') + ' | ' + /Ukryte z małym obrotem: 1/.test($('#pmBrk').innerText);
      r.first = document.querySelector('#pmArea [data-pm]').dataset.pm; r.n = PM.results.length; r.wide = document.documentElement.scrollWidth - screen.width + Math.max(0, $('#pmBrk .brkl').scrollWidth - $('#pmBrk .brkl').clientWidth);
      document.querySelector('#pmBrk tr.rw').click(); r.det = $('#detail').classList.contains('open') && /BRKB/.test($('#detail').innerText); closeDetail(true);
      PM = normPM({session: 'pre', generated_ts: 1, sources: {}, results: [{ticker: 'OLD', gap: .1}]}); renderPM(); r.old = /po następnym skanie/.test($('#pmBrk').innerText);
      [PM, PMV] = keep; renderPM(); return r; });
    out.odp = await page.evaluate(() => {          // odprawa: ruchy poza sesją i nagłówki; skaner sortowany po cenie poza sesją
      const r = {}, keep = [PM, TN, SX, XQ, sesNow, sort, TM, SCR], now = Date.now() / 1000, row = (t, gap, o = {}) => ({ticker: t, name: t + 'corp Inc', gap, pm_price: 20, flags: [], headlines: [], ...o});
      sesNow = () => 'pre'; SX = {...SX}; ['AAA', 'BBB', 'CCC', 'DDD', 'PMP', 'TINY'].forEach(t => SX[t] = {t, n: t + ' SA', m: t === 'TINY' ? 1e7 : 1e9, i: 'Cyber'});
      PM = {generated_ts: now, results: [row('AAA', .09, {brk: 55}), row('BBB', .07, {headlines: ['BBB wins deal']}), row('CCC', .05), row('DDD', .03), row('PMP', .5, {flags: ['ryzyko pump'], brk: 20}), row('TINY', .4)]};
      TN = {ts: now, r: [{t: 'AAAcorp signs contract', s: 'X', l: 'en', ts: now - 100, u: 'https://a.example'}, {t: 'Stock futures edge higher before Fed minutes', s: 'CNBC', l: 'en', ts: now - 200, u: 'https://b.example', k: ['fed']}, {t: 'Spółka z GPW ma kontrakt', s: 'Bankier', l: 'pl', ts: now - 50, u: 'https://c.example', k: ['fed']}, {t: 'Old Fed story', s: 'WSJ', l: 'en', ts: now - 90000, u: 'https://d.example', k: ['fed']}]};
      XQ = {ts: now, mt: XQ && XQ.mt, q: {}}; TM = {...TM, ts: now, q: {es: {p: 1, c: -.001}, spx: {p: 7300, c: -.008}, ndq: {p: 1, c: -.011}, tnx: {p: 5.14, c: .01}, vix: {p: 17, c: .1}, oil: {p: 76, c: -.001}}}; SCR = {...SCR, R: [...Array(25)].flatMap(() => [{t: 'x', s: 'Technology', m: 1e9, c: -.015}, {t: 'y', s: 'Energy', m: 1e9, c: .012}])}; const d = document.createElement('div'); d.innerHTML = odpWatch().html; const li = () => [...d.querySelectorAll('.odw li')].map(x => x.textContent.replace(/\s+/g, ' '));
      r.pts = li().length; r.ind = /branża Cyber: AAA BBB CCC DDD/.test(li().join('|')); r.last = li().pop(); r.brk = /Wybicia przed otwarciem \(1\): AAA/.test(li().join('|')); r.old = d.querySelectorAll('.odl, .tmn').length;
      sesNow = () => 'regular'; TN.r[1].ts = now - 200; d.innerHTML = odpWatch().html; r.reg = li().length; r.mkt = li()[0]; r.bg = li()[1];
      sesNow = () => 'pre'; TM.q.es = {p: 1, c: -.012}; d.innerHTML = odpWatch().html; r.fut = /^Kontrakty: giełda spada/.test(li()[0]); sesNow = () => 'regular'; r.note = extNote();
      sesNow = () => 'pre'; sort = {key: 'score', dir: -1}; const a = filtered()[filtered().length - 1].ticker; XQ = {ts: now, mt: XQ && XQ.mt, q: {[a]: {p: 11, r: 10, t: now + 1e6, e: .1}}}; sort = {key: 'score', dir: -1}; $('#sExt').click(); r.sorted = filtered()[0].ticker === a; r.say = /Punkty liczą się z sesji/.test(extNote());
      [PM, TN, SX, XQ, sesNow, sort, TM, SCR] = keep; render(); return r; });
    out.fresh = await page.evaluate(async () => {          // pasek „Odświeżone” pod wyszukiwarką
      const r = {days: ['2026-12-25T15:00:00Z', '2027-01-02T15:00:00Z', '2026-12-29T22:00:00Z', '2026-12-29T23:00:00Z', '2026-11-27T20:00:00Z'].map(x => lastSessionDay(Date.parse(x)))}, was = JSON.stringify(FRESH.t), at = (iso) => Date.parse(iso) / 1000;
      const bad = now => freshRows(Date.parse(now)).flatMap(g => g[1]).filter(x => x[3]).map(x => x[0]);
      const set = (now, live, gen, bar) => { const n = at(now); FRESH.t = {meta: {generated_ts: gen, last_bar: bar}, 'live/ts': live, 'pro/ts': {fin: n, short: n, yld: n}}; ['extq/ts', 'term/ts', 'term/news_ts', 'pump/ts', 'buzz/generated_ts', 'ev/ts', 'rapm/ts', 'ryz/ts', 'kapm/ts'].forEach(k => FRESH.t[k] = n - 60); ['top/ts', 'turtle2/ts', 'sim2/ts'].forEach(k => FRESH.t[k] = at('2026-12-28T23:00:00Z')); };
      const S = '2026-12-29T16:00:00Z'; set(S, at(S) - 60, at(S) - 600, '2026-12-29'); r.ok = bad(S); set(S, at(S) - 1200, at(S) - 7200, '2026-12-29'); r.sesja = bad(S);
      const P = '2026-12-29T11:00:00Z'; set(P, 0, at('2026-12-28T23:00:00Z'), '2026-12-28'); r.przed = bad(P); set(P, 0, 0, '2026-12-24'); r.stary = bad(P);
      FRESH.t = JSON.parse(was); await freshPoll(); const el = $('#fresh'); r.shown = !el.hidden && /Odświeżone: rynek .* skaner .* newsy/.test(el.innerText.replace(/\s+/g, ' '));
      el.querySelector('button').click(); r.items = el.querySelectorAll('.frl li').length; r.groups = [...el.querySelectorAll('.frl h4')].length; r.clean = !/undefined|NaN|Invalid/.test(el.innerText); r.wide = document.documentElement.scrollWidth - screen.width; el.querySelector('button').click(); r.closed = !el.querySelector('.frl');
      return r; });
    out.tm = await page.evaluate(async () => {
      const r = {}, A = $('#tmArea'), Q = $('#tmQ'), n = () => A.querySelectorAll('.tmn li a').length, wait = async f => { for(let i = 0; i < 80 && !f(); i++) await new Promise(k => setTimeout(k, 50)); return !!f(); }, clean = () => !document.querySelector('#tabTM img, #tabTM .tmn a b, #tmArea td i b, #tmArea td i img'), inp = (el, v) => { el.value = v; el.dispatchEvent(new Event('input', {bubbles: true})); }, chg = (el, v) => { el.value = v; el.dispatchEvent(new Event('change', {bubbles: true})); }, key = k => Q.dispatchEvent(new KeyboardEvent('keydown', {key: k, bubbles: true}));
      const bad = []; let safe = true, look = w => { const t = A.innerText, m = /Tego okna nie|undefined|NaN|Infinity|\[object/.exec(t); if(m) bad.push([w, m[0], t.slice(Math.max(0, m.index - 30), m.index + 30)]); { const x = Math.max(innerWidth, document.documentElement.scrollWidth); if(x > screen.width) bad.push([w, 'szerokość', x]); } safe = safe && clean(); };
      for(const w of Object.keys(WM)){ tmGo(w); await new Promise(k => setTimeout(k, 60)); look(w); } r.errs = document.querySelectorAll('#fnbar button').length;
      tmGo('pulpit'); r.spx = /5,001/.test(A.querySelector('.mk').innerText) && !!A.querySelector('.mk .neg'); r.heat = A.querySelectorAll('.hs button').length > 40;
      tmGo('newsy'); r.news = [n()]; for(const l of ['pl', 'en']){ A.querySelector(`[data-set="nf.l|${l}"]`).click(); r.news.push(n()); } r.news.push(JSON.parse(localStorage.getItem('swing_nf')).l === 'en' ? 1 : 0); A.querySelector('[data-set="nf.l|"]').click(); chg(A.querySelector('[data-sel="nf.k"]'), 'fed'); r.topic = n(); chg(A.querySelector('[data-sel="nf.k"]'), ''); r.nvda = A.querySelector('.tmn [data-card]').dataset.card;
      tmGo('filtr'); const cnt = () => +$('#fqN').textContent.replace(/,/g, '').match(/^\d+/)[0]; A.querySelector('[data-fx=clear]').click(); const all = cnt(); chg(A.querySelector('[data-sel=fqadd]'), 'si'); const fa = A.querySelector('[data-fa="1"]'); fa.focus(); inp(fa, '20'); r.filter = [all > 250, cnt() === SCR.R.filter(x => x.si >= .2).length && cnt() < all && cnt() > 0, document.activeElement === fa, JSON.parse(localStorage.getItem('swing_fq')).F.length];
      const first = () => A.querySelector('#fqR tbody td b').textContent; A.querySelector('[data-so="fq|p"]').click(); const hiP = first(); A.querySelector('[data-so="fq|p"]').click(); const S = SCR.R.filter(x => x.si >= .2).sort((a, b) => a.p - b.p); r.sort = SX[hiP].p === S[S.length - 1].p && SX[first()].p === S[0].p; const nc = () => A.querySelectorAll('#fqR th').length, c0 = nc(); chg(A.querySelector('[data-sel=fqcol]'), 'dc'); r.col = [FQ.C[0], A.querySelector('#fqR').textContent.includes('Dni na odkup')]; A.querySelector('[data-fd="1"]').click(); r.fdel = cnt() === all;
      { let got; const make = URL.createObjectURL; URL.createObjectURL = b => { got = b; return 'blob:x'; }; const cl = HTMLAnchorElement.prototype.click; HTMLAnchorElement.prototype.click = function(){ r.file = this.download; }; A.querySelector('[data-fx=csv]').click(); const t = await got.text(); r.csv = [t.split('\r\n').length === all + 1, /^\ufeff?"Ticker";"Nazwa"/.test(t)]; URL.createObjectURL = make; HTMLAnchorElement.prototype.click = cl; }
      tmGo('ruchy'); r.up = A.querySelector('tbody td b').textContent; A.querySelector('[data-set="mo.k|dn"]').click(); r.dn = A.querySelector('.wch .on').textContent; chg(A.querySelector('[data-sel="mo.m"]'), '0');
      tmGo('listy'); { const pr = window.prompt, cf = window.confirm, an = ['Moja <b>', 'aaa, aab;zzz1 AAC']; window.prompt = () => an.shift(); window.confirm = () => true; A.querySelector('[data-qn]').click(); r.list = [[...A.querySelectorAll('tbody td b')].map(x => x.textContent).sort().join(), !A.querySelector('.wch button b'), QO.cur]; A.querySelector('[data-qd]').click(); r.list.push(QO.L.length); window.prompt = pr; window.confirm = cf; } A.querySelector('[data-set="ql|my"]').click(); r.mine = [...A.querySelectorAll('tbody td b')].map(x => x.textContent).sort().join();
      tmGo('zdarz'); r.ev = [A.querySelectorAll('.wev li').length, A.querySelectorAll('.wev a[href^="https:"]').length]; inp($('#evQ'), 'aab'); r.ev.push(A.querySelectorAll('.wev li').length, document.activeElement !== $('#evQ')); inp($('#evQ'), ''); A.querySelector('[data-set="ev.k|my"]').click(); r.ev.push(A.querySelectorAll('.wev li').length); A.querySelector('[data-set="ev.k|"]').click();
      tmGo('kal'); r.cal = !!A.querySelector('.wtk .on'); A.querySelector('[data-set="cal.w|eco"]').click(); r.eco = [...A.querySelectorAll('tbody tr')].map(x => x.cells[1].textContent + '|' + x.cells[3].textContent).join();
      Q.focus(); inp(Q, 'zzzq'); r.none = /Nie mam takiej/.test($('#tmHits').innerText); inp(Q, 'aaa'); r.hits = $('#tmHits button').dataset.card; safe = safe && !document.querySelector('#tmHits b b, #tmHits img'); inp(Q, 'hmap'); key('Enter'); r.cmd = [TW.m, tmCard]; inp(Q, 'aab fa'); key('Enter'); r.cmd2 = [tmCard, TW.c, $('#tmHits').hidden];
      for(const w of Object.keys(WC)){ await tmOpen('AAA', w); await wait(() => CO.AAA && CO.AAA.fund && !/Ładuję/.test(A.innerText)); if(/Ładuję/.test(A.innerText)) bad.push([w, 'ładuje bez końca']); look(w); }
      await tmOpen('AAA'); await wait(() => finOf('AAA') && /do \d/.test((A.querySelector('.asof') || {}).textContent || '')); r.asof = (A.querySelector('.asof') || {innerText: ''}).innerText.replace(/\s+/g, ' ').trim(); { const was = LZ['sub/AAA'], say = rows => { LZ['sub/AAA'] = {d: {r: rows}, at: Date.now()}; const d = document.createElement('div'); d.innerHTML = coAsOf('AAA', coOf('AAA')); return [...d.querySelectorAll('span')].slice(0, d.querySelectorAll('.warnc').length ? 2 : 1).map(x => x.textContent).join(' | '); }; r.filed = [say([['10-Q', '2026-11-05'], ['8-K', '2026-11-04']]), say([['10-Q', '2027-02-04'], ['10-Q', '2026-11-05']])]; LZ['sub/AAA'] = was; r.dates = [...A.querySelectorAll('.asofl li')].map(l => l.innerText.replace(/\s+/g, ' ').trim()).join(' | '); } r.facts = [A.querySelectorAll('.tmf .ok').length >= 1, A.querySelectorAll('.tmf .no').length >= 4]; r.web = !!A.querySelector('a[href^="javascript"]'); r.own = !!A.querySelector('[data-open=AAA]') && !!A.querySelector('[data-gtab=j]'); r.chart = await wait(() => A.querySelector('[data-dr=chart] svg')); const svg = A.querySelector('[data-dr=chart] svg'); renderTM(); r.keep = A.querySelector('[data-dr=chart] svg') === svg;          // odświeżenie bez zmian nie rusza wykresu
      const go = async w => { document.querySelector(`#fnbar [data-cwin=${w}]`).click(); await new Promise(k => setTimeout(k, 40)); }; await go('cnewsy'); r.news1 = A.querySelector('.tmn a').protocol;
      await go('finanse'); const cells = l => [...A.querySelectorAll('.fa tr')].find(x => x.cells[0].textContent === l).innerText.replace(/\s+/g, ' ').trim(); r.fa = cells('Zysk brutto'); A.querySelector('[data-set="fa.s|2"]').click(); r.fcf = cells('Wolna gotówka'); A.querySelector('[data-set="fa.k|y"]').click(); r.fy = cells('Gotówka z działalności'); A.querySelector('[data-set="fa.s|0"]').click(); A.querySelector('[data-set="fa.k|q"]').click();
      await go('prognozy'); r.er = [...A.querySelector('.tp').rows].map(x => [...x.cells].map(c => c.textContent + (c.classList.contains('est') ? '*' : '')).join(' ')).join('|');
      await go('beta'); r.beta = +A.querySelector('.big').textContent.replace('Beta ', ''); { const a = closes('AAA', 'd'), b = closes('SPY', 'd'), K = Object.keys(a).filter(d => b[d]).sort(), X1 = [], Y1 = []; K.slice(1).forEach((d, i) => { X1.push(b[d] / b[K[i]] - 1); Y1.push(a[d] / a[K[i]] - 1); }); const mx = X1.reduce((p, q) => p + q) / X1.length, my = Y1.reduce((p, q) => p + q) / Y1.length; r.beta = Math.abs(r.beta - X1.reduce((s, x, i) => s + (x - mx) * (Y1[i] - my), 0) / X1.reduce((s, x) => s + (x - mx) ** 2, 0)) < .006; }
      await go('porow'); r.cmp = [...A.querySelectorAll('[data-hsd]')].map(b => b.dataset.hsd).sort().join(); const hq = $('#hsQ'); hq.value = 'aab'; hq.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true})); await wait(() => A.querySelectorAll('#hsC path').length > 3); r.cmp2 = [A.querySelectorAll('[data-hsd]').length, A.querySelectorAll('#hsC path').length]; A.querySelector('[data-hsd=AAB]').click(); r.cmp2.push(A.querySelectorAll('[data-hsd]').length);
      await go('hist'); r.hp = A.querySelectorAll('tbody tr').length === 40 && A.querySelector('tbody td').textContent === '24.12.2026';
      await go('wykres'); await wait(() => A.querySelector('.gbig svg')); const pt = (x, y) => { const s = A.querySelector('.gbig svg'), b = s.getBoundingClientRect(); s.dispatchEvent(new PointerEvent('pointerdown', {clientX: b.left + x, clientY: b.top + y, bubbles: true})); }; A.querySelector('[data-gp="1"]').click(); pt(40, 60); pt(200, 90); r.draw = [A.querySelectorAll('.gln').length, JSON.parse(localStorage.getItem('swing_gl')).AAA.length]; A.querySelector('[data-gp="0"]').click(); r.draw.push(A.querySelectorAll('.gln').length); A.querySelector('[data-gi=rsi]').click(); r.rsi = A.querySelector('.gbig').textContent.includes('70'); A.querySelector('[data-gi=rsi]').click();
      await go('powiaz'); r.net = [...A.querySelectorAll('#plC g')].map(g => g.dataset.card).includes('AAB'); await go('raporty'); r.cf = [A.querySelectorAll('a[href^="https://www.sec.gov/Archives/edgar/data/77/"]').length, /stan na 21\.12\.2026/.test(A.textContent)];
      document.querySelector('#fnbar .bk').click(); r.back = !tmCard && !document.querySelector('#fnbar [data-cwin]');
      setTab('scan'); openDetail('AAB'); const b = document.querySelector('#detail [data-card=AAB]'); b.click(); r.from = tab === 'tm' && tmCard === 'AAB' && !$('#detail').classList.contains('open'); tmGo('pulpit'); r.xss = safe; r.bad = bad; return r; });
    out.kap = await page.evaluate(async () => {         // dodruk akcji, dług i koszt pożyczania
      const r = {}, A = $('#tmArea'), wait = async f => { for(let i = 0; i < 80 && !f(); i++) await new Promise(k => setTimeout(k, 50)); return !!f(); }, tx = e => e ? e.innerText.replace(/\s+/g, ' ').trim() : '';
      kmAt = KMT = 0; await kmPoll(); r.km = [KM.AAA.slice(0, 5).join(), KM.AAA[6], kmList('AAA').length, kmList('AAB').length];
      await tmOpen('AAA', 'dodruk'); await wait(() => A.querySelector('#kpS svg')); r.warn = tx(A.querySelector('.kpw')).slice(0, 27); r.big = A.querySelector('.big').textContent; r.em = [...A.querySelectorAll('.wev li b')].map(b => b.textContent).join(); r.atm = /tak, od 10.02.2026/.test(tx(A)) && /ważne do 19.01.2029/.test(tx(A)); r.sh = tx(A.querySelector('#kpS .kpr')); r.bars = A.querySelectorAll('#kpS path').length;
      const b = A.querySelector('#kpS svg').getBoundingClientRect(); A.querySelector('#kpS svg').dispatchEvent(new PointerEvent('pointermove', {clientX: b.left + 5, clientY: b.top + 20, bubbles: true})); r.move = tx(A.querySelector('#kpS .kpr')) !== r.sh;
      await tmOpen('AAA', 'dlug'); await wait(() => A.querySelector('#kpC svg')); r.cost = A.querySelector('.big').textContent; r.lines = A.querySelectorAll('#kpC svg path').length; r.debt = tx(A.querySelector('#kpD .kpr'));
      await wait(() => A.querySelectorAll('#kpC .nd').length === 3 && /CO PISZĄ/.test(tx(A))); r.nd = [...A.querySelectorAll('ul.nd li b')].map(b => b.textContent); r.say = /Ostatnio \(02.11.2026\) pożyczyła na 9–9.5%, a średnia z całego długu to 8.0%. Nowy dług jest wyraźnie droższy/.test(tx(A)); r.dots = [A.querySelectorAll('#kpC .nd').length, [...A.querySelectorAll('#kpC .nd')].filter(c => c.getAttribute('fill') === 'var(--bg)').length]; r.ndr = /nowy dług 9–9.5%/.test(tx(A.querySelector('#kpC .kpr'))); { const a = [...A.querySelectorAll('a')].find(x => /sink/.test(x.textContent)); r.nh = [a.textContent, !!a.querySelector('b')]; }
      await tmOpen('AAB', 'dodruk'); await wait(() => A.querySelector('.big')); r.calm = [!!A.querySelector('.kpw'), A.querySelector('.big').textContent];
      A.querySelector('[data-cwin=dlug]') || document.querySelector('#fnbar [data-cwin=dlug]').click(); await wait(() => A.querySelector('[data-go=kredyt]')); A.querySelector('[data-go=kredyt]').click(); await wait(() => A.querySelector('[data-w=kredyt] svg, .dr svg')); r.mk = [TW.m, A.querySelectorAll('.dr svg path').length, A.querySelector('tbody td b').textContent.length > 0]; A.querySelector('[data-set="kr.r|1"]').click(); r.rng = A.querySelector('[data-set="kr.r|1"]').classList.contains('on');
      setTab('scan'); openDetail('AAA'); const D = $('#detail'); r.card = [/Dodruk akcji/.test(D.innerText), /często sprzedaje nowe akcje/.test(D.innerText), [...D.querySelectorAll('.flag.red')].some(x => /dodruku/.test(x.textContent))]; D.querySelector('[data-cw=dodruk]').click(); await wait(() => TW.c === 'dodruk' && tab === 'tm'); r.go = [tab, tmCard, TW.c];
      const was = PD; PD = {ts: 1, rows: [{t: 'AAA', d: '2026-12-23', ts: Date.now() / 1000, p: 2, hi: 3, k: 'up', h: 0, n: 1}]}; r.pd = [kmList('AAA').length, /Dodruk akcji/.test(kmSec('AAA')), kmSec('ZZZZ')]; PD = was; tmGo('pulpit'); return r; });
    out.rap = await page.evaluate(async () => {         // oceny raportów kwartalnych
      const r = {}, A = $('#tmArea'), wait = async f => { for(let i = 0; i < 80 && !f(); i++) await new Promise(k => setTimeout(k, 50)); return !!f(); }, tx = e => e ? e.innerText.replace(/\s+/g, ' ').trim() : '';
      await tmOpen('AAA', 'rap'); await wait(() => A.querySelector('.rkh')); r.db = rapOf('AAA'); const M = rapAll(), d = etDay(Date.now() / 1000 - 5 * 86400), Z = (t, p, s, g, e, x) => M[t] = [d, '2026-09-30', p, [s, g, .05, .2, .03, -.2, .06], [20, 15, 6, 9, 6, 0, 4], 0, e, x, .05, 1, [['2026-07-28', 30, -.04, 1]]];
      Z('AAA', 74, .2, 1.5, 3, 2.5); Z('AAB', 20, -.3, -.1, -.3, -.2); tmNow(); await wait(() => /74 na 100/.test(tx(A))); r.head = tx(A.querySelector('.rkh')); r.say = [...A.querySelectorAll('.rks li')].map(tx); r.rows = A.querySelectorAll('.rkt tbody tr').length; r.prev = A.querySelectorAll('.wx .rk').length;
      await tmOpen('AAB', 'rap'); await wait(() => A.querySelector('.rk1')); r.loss = tx(A.querySelector('.rks')).slice(0, 80); A.querySelector('[data-go=oceny]').click(); RP.m = 0; RP.d = '7'; tmNow(); await wait(() => A.querySelector('[data-tp=rp] tbody [data-card]')); r.list = [...A.querySelectorAll('[data-tp=rp] tbody tr')].map(x => x.dataset.card + x.querySelector('.rk').textContent).sort().join();
      A.querySelector('[data-set="rp.k|b"]').click(); r.bad = A.querySelectorAll('[data-tp=rp] tbody [data-card]').length; A.querySelector('[data-tp=rp] [data-card=AAB]').click(); await wait(() => tmCard === 'AAB'); r.go = TW.c; await tmOpen('AAA', 'opis'); await wait(() => /oceniam na 5/.test(tx(A))); r.opis = /oceniam na 5 w skali 1–6/.test(tx(A));
      delete M.ZZZ; r.col = C_.ro.v({t: 'AAA'}); r.none = C_.ro.f({t: 'ZZZ'}); LZ['rapm/j'] = null; RP.k = ''; tmGo('pulpit'); return r; });
    out.ryz = await page.evaluate(async () => {         // ryzyka z raportu rocznego i rok w skrócie
      const r = {}, A = $('#tmArea'), wait = async f => { for(let i = 0; i < 80 && !f(); i++) await new Promise(k => setTimeout(k, 50)); return !!f(); }, tx = e => e ? e.innerText.replace(/\s+/g, ' ').trim() : '';
      await tmOpen('AAA', 'ryzyka'); await wait(() => A.querySelector('.ryl') && A.querySelector('.rks')); r.db = ryOf('AAA'); r.sev = [...A.querySelectorAll('.ryl li')].map(l => tx(l.children[0]) + ' ' + tx(l.querySelector('div > b')) + (l.querySelector('.ryn') ? ' ' + tx(l.querySelector('.ryn')) : '')); r.link = A.querySelector('a.btn').protocol;
      r.year = rokSay('AAA').O.length; r.diff = [/Doszło Pismo z giełdy/i.test(tx(A).replace(/✗ /g, '')), /Zniknęło ✓ Może nie przetrwać/i.test(tx(A))]; await tmOpen('AAB', 'ryzyka'); r.none = await wait(() => /Nie mam raportu rocznego/.test(tx(A))); await tmOpen('AAA', 'opis'); r.opis = await wait(() => /W raporcie rocznym: pismo z giełdy/.test(tx(A))); r.col = [C_.ry.v({t: 'AAA'}), C_.ry.v({t: 'AAB'})]; tmGo('pulpit'); return r; });
    out.nowe = await page.evaluate(async () => {        // odprawa, siła branż, zakupy zarządu, sprawdzian
      const r = {}, A = $('#tmArea'), tx = e => e ? e.innerText.replace(/\s+/g, ' ').trim() : '', d = n => etDay(Date.now() / 1000 - n * 86400), S = SCR.R.filter(x => x.m >= 3e8 && x.p), was = S.map(x => x.s), G5 = ['Technology', 'Energy', 'Healthcare', 'Utilities', 'Financial Services'], [s1, s2] = G5; S.forEach((x, i) => x.s = G5[i % 5]);
      LZ['baza/j'] = {at: Date.now(), d: {d: d(1), t: S.map(x => x.t), a: S.map(x => x.p / (x.s === s1 ? 1.1 : 1.02)), b: S.map(x => x.p / (x.s === s2 ? 1.5 : .9)), c: S.map(() => null)}};
      const B = [d(3), 'Kowalski <b>x</b>', 'P', 50000, 10, 0], t = S[0].t, u = S[1].t; LZ['zak/j'] = {at: Date.now(), d: {[t]: [B, [d(5), 'B', 'R', 20000, 10, 0], [d(6), 'C', 'Z', 12000, 10, 0], [d(6), 'D', 'Z', 2000, 10, 0], [d(7), 'E', 'W', 9e6, 10, 0]], [u]: [[d(100), 'F', 'F', 40000, 10, 0], [d(4), 'G', 'R', 50000, 10, 1]]}};
      LZ['proba/j'] = {at: Date.now(), d: {a: '2026-01-28', b: '2026-12-23', n: 20541, r: .02, w: .34, g: {'b-': [4227, .21, .07, .39, .37, 1], 'b+': [4879, -.12, -.23, -.04, .3, -1], g6: [4343, .01, -.08, .1, .33, 0], z2: [12]}}};
      tmGo('sila'); const top = () => tx(A.querySelector('[data-tp=si] tbody tr')); r.month = top().startsWith(sPL(s2)) && /\+50\.0%/.test(top()); A.querySelector('[data-set="si.p|0"]').click(); r.week = top().startsWith(sPL(s1)) && /\+10\.0%/.test(top()); r.co = A.querySelectorAll('[data-tp=sg2] tbody [data-card]').length > 4; r.hint = /z 5 lat siła branży nie zmieniała/.test(tx(A));
      A.querySelector(`[data-set="si.o|${s2}"]`).click(); r.pick = tx(A.querySelectorAll('.wx h3')[1]).startsWith(sPL(s2).toUpperCase());
      tmGo('zarzad'); const L = () => [...A.querySelectorAll('[data-tp=zk] tbody [data-card]')].map(x => (x.dataset.card === t ? 'T' : 'U') + x.children[1].textContent).join(); r.zk = [L()]; A.querySelector('[data-set="zk.d|180"]').click(); r.zk.push(L()); A.querySelector('[data-set="zk.n|3"]').click(); r.zk.push(L()); { const e = A.querySelector('[data-sel="zk.w"]'); e.value = '1'; e.dispatchEvent(new Event('change', {bubbles: true})); } r.zk.push(L()); r.xss = /Kowalski &lt;b&gt;x&lt;\/b&gt; \(prezes/.test(TBL.zk.C.find(c => c.k === 'k').f(TBL.zk.R[0])); r.zcol = [C_.zn.v({t}), C_.zn.v({t: 'ZZZ'})];
      LZ['gro/j'] = {at: Date.now(), d: {[t]: [91, '2026-09-30', .5, .02, -.01, 1], [u]: [12, '2026-09-30', -.1, -.05, .3, 0]}}; tmGo('proba'); r.p5 = [A.querySelectorAll('[data-tp=p5] tbody tr').length, tx(A.querySelector('[data-tp=p5] tbody tr').lastElementChild)]; A.querySelector('[data-set="pr.v|1"]').click(); r.gr = [C_.gf.v({t}), C_.gf.v({t: u}), /rosnąca firma/.test(gfTag(t)), gfTag(u), grSay(t)[0], grSay(u)[0], /sprzedaż \+50%, zysk wyższy niż rok temu, marża \+2\.0 pkt proc\., liczba akcji -1%/.test(grSay(t)[1])]; r.pr = [...A.querySelectorAll('[data-tp=pb] tbody tr')].map(x => tx(x.lastElementChild)); tmGo('pulpit'); const O = tx(A.querySelector('.odp')); r.odp = [/S&P 500 [+-]/.test(O), O.includes('najmocniej: ' + sPL(s1)), O.includes('Zarząd kupuje akcje własnej firmy: ' + t + ' (3 osoby)')]; r.zero = [spct(-.0001), spct(.0004, 0), spct(-.02)];
      ZK.d = '90'; ZK.n = '1'; ZK.w = ''; SI.p = '1'; SI.o = ''; PRS.v = '5'; BZX = null; ['baza/j', 'zak/j', 'proba/j', 'gro/j'].forEach(k => LZ[k] = null); S.forEach((x, i) => x.s = was[i]); renderTM(); return r; });
    { const vp = page.viewportSize(), Z = [];          // na komputerze żadna tabela ani wykres nie wystaje poza swoje okno, także na mniejszym ekranie
      for(const w of [1100, 1280, 1440, 1600]){ await page.setViewportSize({width: w, height: 900}); Z.push(...await page.evaluate(async w => { const o = [], ks = ['oil', 'gas', 'gold', 'soy', 'coffee', 'lumber', 'gbppln', 'btc'], q0 = TM.q, D = []; for(let i = 260; i >= 1; i--) D.push(etDay(Date.now() / 1000 - i * 86400));
        LZ['mk/j'] = {at: Date.now(), d: {d: D, k: Object.fromEntries(ks.map(k => [k, D.map((_, i) => 1000 + i * 9)]))}}; TM.q = {...q0}; ks.forEach(k => TM.q[k] = {p: 12345.5, c: -.1234, t: Date.now() / 1000}); setTab('tm');
        const f = SCR.R.find(r => r.p); LZ['zak/j'] = {at: Date.now(), d: {[f.t]: [1, 2, 3].map(i => [D[255], 'Bardzo Długie Nazwisko Osoby ' + i, 'P', 5e6, 10, 0])}};
        for(const k of Object.keys(WM)){ tmGo(k); await new Promise(z => setTimeout(z, 60)); document.querySelectorAll('#tmArea .wx').forEach(x => { const r = x.getBoundingClientRect(); x.querySelectorAll('table, svg, .wkv, .wtool').forEach(e => { const d = Math.round(e.getBoundingClientRect().right - r.right); if(d > 1) o.push(`${w} ${k} ${e.tagName} +${d}`); }); }); }
        TM.q = q0; LZ['mk/j'] = LZ['zak/j'] = null; return o; }, w)); }
      out.szer = Z; await page.setViewportSize(vp); await page.evaluate(() => { tmGo('pulpit'); }); }
    out.kasa = await page.evaluate(async () => { const o = {}, T = ST.trades, xq = XQ, lq = LQ, ts = lqTs, now = Date.now, m = now(), lb = DATA.last_bar, z = {r: DATA.results[0], q: DATA.results[1]}, row = (t, x) => ({t, sd: 'L', en: 10, st: 9, tg: null, q: 5, od: '2026-12-22', xp: null, cd: null, nt: '', m, ...x});
      // Dziennik: tyle komórek co nagłówków, także z plakietką ceny poza sesją
      const s = m / 1000; XQ = {...(XQ || {}), q: {[z.r.ticker]: {p: 11, r: 10, a: .1, t: s - 60}, ZZQ: {p: 8, r: 8.5, a: -.06, t: s - 9000}}}; lqMax = 0;
      ST.trades = {a: row(z.r.ticker), b: row('ZZQ'), c: row(z.r.ticker, {xp: 12, cd: '2026-12-23'})}; setTab('j'); ahAll(true);
      o.kom = [...document.querySelectorAll('#jArea table')].every(t => [...t.tBodies[0].rows].every(r => r.children.length === t.tHead.rows[0].children.length && [...r.children].every(c => c.tagName === 'TD')));
      o.ah = document.querySelectorAll('#jArea td .ahb').length; o.obca = document.querySelectorAll('section.tab td.tk').length; o.zz = lastPrice('ZZQ'); o.stop = [...document.querySelectorAll('#jArea tbody tr')].filter(r => /cena za stopem/.test(r.innerText)).map(r => r.querySelector('.tk').textContent);
      // stare ceny: ostrzeżenie w sesji, cisza poza sesją i w święto
      const at = (iso, age) => { const t = Date.parse(iso); Date.now = () => t; lqTs = t / 1000 - age * 60; staleBar(); return !$('#stale').hidden; };
      o.stare = [at('2026-12-28T15:45:00Z', 1), at('2026-12-28T15:45:00Z', 120), at('2026-12-28T14:35:00Z', 900), at('2026-12-27T15:45:00Z', 120), at('2026-12-25T15:45:00Z', 900), at('2026-12-24T18:30:00Z', 120), at('2026-12-28T21:01:00Z', 120)];
      const t = Date.parse('2026-12-28T15:45:00Z'), P = {t: 'QQZ', entry: 10, N: 1}; Date.now = () => t; LQ = {QQZ: {p: 10, ts: t / 1000 - 3600}}; o.plan = [/sprzed/.test(priceNote(P))]; LQ = {QQZ: {p: 10, ts: t / 1000 - 30}}; o.plan.push(/warnc/.test(priceNote(P))); LQ = {}; o.plan.push(/poprzedniej sesji/.test(priceNote(P)));
      const w = Date.parse('2026-12-27T15:45:00Z'); Date.now = () => w; XQ = {...XQ, q: {QQZ: {p: 12, r: 10, a: .2, t: w / 1000 - 60}}}; o.plan.push(/duża różnica/.test(priceNote(P)));
      o.ses = ['2026-12-28T03:00Z', '2026-12-28T10:00Z', '2026-12-28T15:00Z', '2026-12-24T18:30Z', '2026-12-25T15:00Z', '2026-12-26T15:00Z', '2026-12-31T03:00Z', '2027-01-01T03:00Z', '2027-07-06T14:00Z'].map(x => sesNow(Date.parse(x)));
      Date.now = now; XQ = xq; LQ = lq; lqTs = ts; lqMax = 0; ST.trades = T; staleBar(); $('#stale').hidden = true; setTab('tm'); return o; });
    out.fut = await page.evaluate(() => { const q = TM.q, r = {}; TM.q = {...q, es: {p: 7490.25, c: -.0005, t: 1798412700}, nq: {p: 28246.5, c: .0012, t: 1798412700}}; setTab('tm'); tmGo('pulpit'); renderTM();
      const T = [...document.querySelectorAll('#tabTM table.mk')].find(t => /futures/i.test(t.innerText)), R = T ? [...T.rows].map(x => x.innerText.replace(/\s+/g, ' ').trim()) : [], i = R.findIndex(x => /^Futures/i.test(x)); r.rows = R.slice(i + 1, i + 3); r.time = /cena z/.test(R[i]); r.once = R.filter(x => /, futures/.test(x)).length; TM.q = q; renderTM(); return r; });
    out.gotowka = await page.evaluate(() => { const q = iso7(new Date(Date.now() - 60 * 864e5).toISOString()), F = (cfo, capex) => ({q: [q, q, q, q], r: {cfo: [cfo], capex: [capex]}}), K = {cash: 100, burn: 10, run: 10, q, sp: null}, i = (k, f = {}, x) => { const o = cashInfo({...K, ...k}, f, x); return [o.k, o.c ?? null, o.m == null ? null : Math.round(o.m), o.i == null ? null : Math.round(o.i)]; };
      return [i({}), i({}, {cash: 5e8, cur: 'USD'}), i({burn: -20}), i({burn: -20}, {}, F([60, 60, 60, 60], [300, 300, 300, 300])), i({burn: null, cash: null, sp: '2026-11-06'}, {cash: 65e6}), i({bank: 1}), i({q: '2023-12-31'}), i({sp: undefined}, {}), (() => { const {sp, ...o} = K; return cashInfo(o, {cash: 2e9}, null).k; })(), cashInfo(null, {}, null).k, naIle(.4), naIle(4), naIle(26), naIle(90)]; });
    out.gwiazdka = await page.evaluate(() => { const q = iso7(new Date(Date.now() - 60 * 864e5).toISOString()), t = (k, x) => { LZ['kap/ZZZ'] = {d: k, at: Date.now()}; const e = document.createElement('div'); e.innerHTML = cashBox('ZZZ', null); return e.innerText || e.textContent; }, r = [t({cash: 100, burn: 10, q, sp: null}), t({cash: 100, burn: -5, q, sp: null}), t({cash: 100, bank: 1, q, sp: null})]; delete LZ['kap/ZZZ']; return r; });
    out.rynek = await page.evaluate(async () => { const o = {}, zz = () => new Promise(z => setTimeout(z, 60)); setTab('tm'); tmGo('pulpit'); const T = TM.q, K = Object.keys(IDXI).concat(Object.keys(FXI), Object.keys(MKI)); TM.q = {...T, spx: {p: 7431, c: .007, t: Date.now() / 1000}}; TW.dk = ''; renderTM(); const tr = document.querySelector('#wArea tr[data-set="dk|spx"]'); tr.querySelector('button').click(); await zz(); o.a = [TW.dk, /S&P 500/i.test(document.querySelector('#wArea').innerText), !!document.querySelector('#wArea [data-set="dk|"]'), document.querySelector('#wArea tr[data-set="dk|spx"]').className]; document.querySelector('#wArea [data-set="dk|"]').click(); await zz(); o.b = [TW.dk, !!document.querySelector('#wArea button[data-set="dk|"]')]; o.c = [ofr({p: 6.1}, 27), ofr({p: 6.1}, 6.2), ofr({p: 6.1}, 0)]; o.d = [...TMT[0][1].map(x => x[0]), 'tnx'].filter(k => !IDXI[k]); TM.q = T; renderTM(); return o; });
    out.zakres = await page.evaluate(() => { const T = TM.q, r0 = MK.r, now = Date.now(), t = Math.floor(now / 3e5), K = (n, st) => ({es: [Array.from({length: n}, (_, i) => t - (n - 1 - i) * st), Array.from({length: n}, (_, i) => 7400 + i)]}), o = {}; TM.q = {...T, es: {p: 7457.25, c: -.005, t: now / 1000}}; const set = {'mkd/j': K(288, 1), 'mkw/j': K(168, 12), 'mkl/j': K(250, 2016), 'mk/j': {d: Array.from({length: 251}, (_, i) => new Date(now - (250 - i) * 864e5).toISOString().slice(0, 10)), k: {es: Array.from({length: 251}, (_, i) => 7000 + i)}}}, old = {}; for(const k in set){ old[k] = LZ[k]; LZ[k] = {d: set[k], at: now}; }
      const e = document.createElement('div'); e.style.width = '390px'; document.body.append(e); const id = $('#mkC'); if(id) id.id = 'mkCx'; for(const [k] of MKR){ MK.r = k; const [r, i] = [mkRows({es: IDXI.es})[0], IDXI.es]; e.innerHTML = mkChart(r, i); const c = e.querySelector('#mkC'); mkDraw(r); c._f(c); o[k] = [c.querySelectorAll('svg path').length, [...c.querySelectorAll('svg text')].slice(-4).map(x => x.textContent), e.querySelector('.wkv').textContent.replace(/\s+/g, ' ').slice(0, 60), !!c.querySelector('[stroke-dasharray]')]; }
      e.remove(); if(id) id.id = 'mkC'; for(const k in set) if(old[k]) LZ[k] = old[k]; else delete LZ[k]; TM.q = T; MK.r = r0; return o; });
    out.przed = await page.evaluate(() => { const x = XQ, m = lqMax, now = Date.now() / 1000, o = []; lqMax = 0; for(const q of [{p: 6.7, r: 6.095, t: now, n: .05, e: .0993, pv: 1234567}, {p: 6.7, r: 6.095, t: now, e: .0993}, {p: 6.7, r: 6.095, t: now, a: .0993, pv: 5}]){ XQ = {q: {USAR: q}}; const e = document.createElement('div'); e.innerHTML = exCol().f({t: 'USAR'}); o.push([exCol().l, e.textContent.replace(/\s+/g, ' ').trim()]); } XQ = {q: {}}; o.push(exCol()); XQ = x; lqMax = m; return o; });
    await page.route('**/swing/hang.json', () => {});
    out.odsw = await page.evaluate(async () => { const o = [], vis = v => { Object.defineProperty(document, 'hidden', {value: v, configurable: true}); document.dispatchEvent(new Event('visibilitychange')); }, now = Date.now, zz = ms => new Promise(z => setTimeout(z, ms));
      let end = 0; fetch(DB + '/swing/hang.json').catch(() => { end = 1; }); await zz(80); o.push(end); vis(true); Date.now = () => now() + 3e4; vis(false); await zz(150); Date.now = now; delete document.hidden; o.push(end);          // powrót do aplikacji przerywa wiszące pobieranie
      setTab('sg'); const s = document.querySelector('#tabSG select'); s.focus(); softRender(); o.push(renderDue); lastTouch = now() - 31000; softRender(); o.push(renderDue, document.activeElement.id === s.id); lastTouch = 0; document.activeElement.blur();
      o.push(verOf(document.title) === verOf(await (await fetch('sw.js')).text()), verOf('const CACHE = "swing-shell-v25.9";')); setTab('tm'); return o; });
    out.halt = await page.evaluate(() => { const a = [EV, HLT, TTS.halt, TTS.ev], now = Date.now() / 1000, has = t => EV.rows.filter(r => r[0] === 'halt').map(r => r[1]).join() === t;
      EV = {...EV, rows: [['fuzja', 'AAA', '2026-12-20', 'x', ''], ['halt', 'OLD', '2026-12-19', 'x', '']]}; HLT = [['halt', 'NEW', '2026-12-23', '10:00: gwałtowny ruch ceny', '']];
      TTS.ev = now; TTS.halt = now - 60; haltSet(); const o = [has('OLD')]; TTS.halt = now + 60; haltSet(); o.push(has('NEW'), EV.rows[0][1]); [EV, HLT, TTS.halt, TTS.ev] = a; return o; });
    out.mig = await page.evaluate(async () => {          // mignięcie ceny: tylko przy zmianie kursu, nie przy sortowaniu ani zmianie zakładki
      const nap = n => new Promise(k => setTimeout(k, n)), r = {}, A = $('#tmArea'), c = (q, box = document) => { const e = box.querySelector(`pf-x[k="${q}"]`); return e ? e.className : null; }, q0 = TM.q, set = o => { TM = {...TM, q: {...TM.q, ...o}}; renderTM(); };
      setTab('tm'); tmGo('surowce'); TM.q = {...q0}; set({gold: {...q0.gold, p: 4000}, oil: {...q0.oil, p: 50}, vix: {...q0.vix, p: 15}}); await nap(1500); r.start = [c('k:gold', A), c('k:oil', A)];
      set({gold: {...q0.gold, p: 4010}, oil: {...q0.oil, p: 49}, vix: {...q0.vix, p: 16}}); await nap(30); r.ruch = [c('k:gold', A), c('k:oil', A), c('k:silver', A), c('h:vix')]; r.tlo = getComputedStyle(A.querySelector('pf-x.up')).animationName;
      A.querySelector('[data-so="mks|n"]').click(); await nap(30); r.trwa = c('k:gold', A); await nap(1500); A.querySelector('[data-so="mks|n"]').click(); await nap(30); r.sort = A.querySelectorAll('pf-x.up, pf-x.dn').length;
      set({gold: {...q0.gold, p: 4010.0001}}); await nap(30); r.grosz = c('k:gold', A); tmGo('rynki'); await nap(600); set({gold: {...q0.gold, p: 4100}}); tmGo('surowce'); await nap(600); r.tab = c('k:gold', A);
      const x = DATA.results.find(liveOk) || DATA.results[0], l0 = x.live; x.live = {...(l0 || {}), p: 10, ts: Date.now() / 1000}; setTab('scan'); await nap(1500); x.live = {...x.live, p: 9.5}; softRender(); await nap(30); r.scan = [...document.querySelectorAll(`pf-x[k="r:${x.ticker}"]`)].map(e => e.className)[0] ?? null; x.live = l0; setTab('tm'); TM = {...TM, q: q0}; renderTM(); return r; });
    out.mk = await page.evaluate(async () => {          // surowce i waluty: wykres z roku, sortowanie, przelicznik, wpływ kursu na akcje z USA
      const r = {}, A = $('#tmArea'), tx = e => e ? e.innerText.replace(/\s+/g, ' ').trim() : '', q0 = TM.q, tn = TN, nap = n => new Promise(k => setTimeout(k, n)), D = []; for(let i = 260; i >= 1; i--) D.push(etDay(Date.now() / 1000 - i * 86400));
      const lin = (a, b) => D.map((_, i) => a + (b - a) * i / (D.length - 1)), Q = (p, c) => ({p, c, t: Date.now() / 1000}); LZ['mk/j'] = {at: Date.now(), d: {d: D, k: {gold: lin(2000, 4000), oil: lin(100, 50), gbpusd: lin(1.25, 1.25), gbppln: lin(5, 5).map((v, i) => i % 9 ? v : null), usdpln: lin(4, 4)}}};
      TM.q = {...q0, gold: Q(4040, .01), oil: Q(49, -.02), coffee: Q(300, 0), gbpusd: Q(1.25, 0), gbppln: Q(5, 0), usdpln: Q(4, 0)}; delete TM.q.cocoa; TN = {ts: Date.now() / 1000, r: [['Goldman lubi Europejskie spółki', 'a'], ['Gold hits record', 'b'], ['Ropa tanieje', 'c'], ['Złoty słabszy wobec euro', 'd']].map(([t, u]) => ({t, u: 'https://news.example/' + u, s: 'X', l: 'pl', ts: Date.now() / 1000 - 60}))};
      Object.assign(MK, {s: 'gold', f: 'gbppln', g: '', w: '', r: '250', p: '21', a: 'GBP', b: 'PLN', q: '100'}); tmGo('surowce'); await nap(80); const L = () => [...A.querySelectorAll('[data-tp=mks] tbody .tkb')].map(tx), nw = () => [...A.querySelectorAll('.tmn a')].map(tx).join('|');
      r.path = !!A.querySelector('#mkC svg path'); r.kv = tx(A.querySelector('.wkv')); r.news = nw(); r.has = [L().includes('Złoto'), L().includes('Kakao')]; A.querySelector('[data-so="mks|y"]').click(); r.top = L()[0]; A.querySelector('[data-set="mk.g|en"]').click(); r.en = L().includes('Złoto'); r.h = tx(A.querySelector('.wx h3')); A.querySelector('[data-set="mk.s|oil"]').click(); r.oil = [tx(A.querySelector('.wx h3')), tx(A.querySelector('.wkv')).includes('4,')];
      tmGo('waluty'); await nap(80); r.conv = tx($('#mkO b')); const i = $('#mkQ'); i.value = '10,5'; i.dispatchEvent(new Event('input', {bubbles: true})); r.conv2 = tx($('#mkO b')); i.value = 'x'; i.dispatchEvent(new Event('input', {bubbles: true})); r.bad = tx($('#mkO')); const s = A.querySelector('[data-sel="mk.b"]'); MK.q = '8'; s.value = 'USD'; s.dispatchEvent(new Event('change', {bubbles: true})); r.usd = tx($('#mkO b')); r.nf = nw();
      { const g = TM.q; TM.q = {...g}; delete TM.q.oil; MK.s = 'coffee'; MK.g = ''; tmGo('surowce'); r.brak = [/Yahoo nie podaje historii tej pozycji/.test(tx(A)), tx([...A.querySelectorAll('[data-tp=mks] tbody tr')].find(e => /Ropa WTI/.test(e.innerText)).children[1])]; MK.s = 'gold'; TM.q = g; tmGo('waluty'); } LZ['mk/j'].d.k.gbpusd = lin(1, 1.25); LZ['mk/j'].d.k.usdpln = lin(5, 4); A.querySelector('[data-set="mk.p|252"]').click(); r.fx = tx([...A.querySelectorAll('.note')].find(e => /akcji z USA/.test(e.innerText))); LZ['mk/j'] = {at: Date.now(), d: null}; tmGo('surowce'); r.none = /Ten widok pojawi się/.test(tx(A)); r.esc = (MK.s = '"><img>', tmGo('surowce'), !A.querySelector('img'));
      Object.assign(MK, {s: 'gold', b: 'PLN', q: '100', g: ''}); delete SO.mks; TM.q = q0; TN = tn; LZ['mk/j'] = null; renderTM(); return r; });
    out.em = await page.evaluate(async () => {          // litery E na wykresach
      const r = {n: []}, wait = async f => { for(let i = 0; i < 80 && !f(); i++) await new Promise(k => setTimeout(k, 50)); return !!f(); }, ev = (g, t) => { const b = g.getBoundingClientRect(); g.ownerSVGElement.dispatchEvent(new PointerEvent(t, {clientX: b.x + b.width / 2, clientY: b.y + b.height / 2, bubbles: true, pointerType: 'mouse'})); };
      const gr = G.r, cr = chR; G.r = '1y'; await tmOpen('AAA', 'wykres'); let E = () => [...document.querySelectorAll('.gbig .em')]; await wait(() => E().length > 2); r.n.push(E().length); r.cls = E().reverse().map(g => g.getAttribute('class').trim());
      const tip = () => document.querySelector('.gbig .etip'); ev(E()[0], 'pointermove'); r.tip = tip().hidden ? '' : [...tip().children].map(x => x.textContent.replace(/(akcję|Prognoza|prognozy|Sprzedaż|roku|netto)(?=[−+\d]|lepiej|gorzej)/, '$1 ')).join('|'); ev(E()[0], 'pointerleave'); r.off = tip().hidden;
      const svg = document.querySelector('.gbig svg'); let k = false; for(let i = 0; i < 90 && !k; i++){ svg.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowLeft', bubbles: true})); k = !tip().hidden; } r.key = k; const o = erMarks('AAA')[0]; r.old = [o.d, o.sec, o.x];
      { const old = CH.AAA; delete CH.AAA; const A = $('#tmArea'), h = document.createElement('div'); h.dataset.dr = 'chart'; h.dataset.t = 'AAA'; h.style.height = '300px'; A.append(h); drChart(h); const c = h.cloneNode(); h.replaceWith(c); r.race = await wait(() => c.querySelector('svg')); c.remove(); CH.AAA = old; }          // okno odświeżone w trakcie pobierania
      chR = '1y'; setTab('scan'); openDetail('AAA'); await wait(() => document.querySelectorAll('#detail .em').length > 2); r.n.push(document.querySelectorAll('#detail .em').length); closeDetail(); G.r = gr; chR = cr; tmGo('pulpit'); return r; });
    await page.evaluate(async () => { await topPoll(); }); out.top = await page.evaluate(() => { const r = {}, A = $('#topArea'), B = $('#bearArea'), was = [TOPD, LQ], now = Date.now() / 1000, day = n => etDay(now - n * 86400), P = (t, x) => ({t, name: t + ' <b>Inc</b>', sec: 'Technology', p: 100, n: 4, mom: .8, rsi2: 5, s200: .3, h252: .9, clen: 2.5, atrp: .03, dv: 3e8, earn: null, ...x});
      TOPD = {ts: now, d: day(1), univ: 900, mkt: {up: 1, p: 600, m200: 540, m50: 590, rsi2: 50, hi: -.02, days: 100, br: .6}, sys: {dip: [P('AAA', {earn: day(-3)}), P('ZZZ')], mom: [P('ZZY')], bl: [], bs: []},
        log: [{id: 'a', s: 'dip', t: 'ZZZ', d: day(4), p: 100, n: 4, e: 100, st: 92, lp: 101, r: .01, rs: .01, sp: .002, i: 2, ld: day(2)}, {id: 'b', s: 'dip', t: 'OLD', d: day(30), p: 50, n: 2, e: 50, st: 46, lp: 55, r: .1, rs: -.08, hit: 1, sp: .02, i: 10, ld: day(14), end: 1}, {id: 'c', s: 'dip', t: 'OLE', d: day(30), p: 50, n: 2, e: 50, st: 46, lp: 49, r: -.02, rs: -.02, sp: .02, i: 10, ld: day(14), end: 1}]};
      LQ = {ZZZ: {p: 110, ts: now, open: 105}}; setTab('top');
      r.rules = $('#sysRules li').parentNode.children.length >= 5 && $('#sysRules').textContent.includes('Sprawdzian na'); r.two = A.querySelectorAll('[data-sys]').length; r.cards = [...A.querySelectorAll('.simc')].map(x => x.querySelector('.pc').textContent); r.warn = A.querySelector('.simc').textContent.includes('wyniki za 3 d'); r.xss = !A.querySelector('.nm3 b');
      r.live = A.querySelector('[data-s=sysO] tbody tr').cells[1].textContent; r.done = $('#sysDone .kv').textContent.replace(/\s+/g, ' ').trim();
      const one = {t: 'ZZZ', s: 'dip', d: day(1), p: 100, n: 4}, f1 = sysNow(one); r.first = [f1.en, f1.st, f1.r.toFixed(3)];          // pierwsza sesja typu: wejście i stop od dzisiejszego otwarcia
      const lg = TOPD.log; TOPD.log = [one]; renderSys('top'); r.first.push([3, 5].map(i => A.querySelector('[data-s=sysO] tbody tr').cells[i].textContent).join()); TOPD.log = lg; renderSys('top');
      A.querySelector('.simc[data-top=ZZZ]').click(); r.det = $('#detail').classList.contains('open') && !!$('#detail [data-chart=ZZZ]') && $('#detail').textContent.includes('92.00 $'); closeDetail(); A.querySelector('.simc[data-top=AAA]').click(); r.known = selected === 'AAA'; closeDetail();
      A.querySelector('[data-sys=mom]').click(); r.sw = [...A.querySelectorAll('.simc')].map(x => x.dataset.top).join(); TV.top = null; TOPD.sys.dip = []; renderSys('top'); r.sw += '|' + A.querySelector('.simc').dataset.top;
      setTab('bear'); r.sleep = B.textContent.includes('Teraz nie ma bessy') && B.textContent.includes('10.0%') && B.textContent.includes('Pusto, bo teraz nie ma bessy');
      TOPD.mkt = {...TOPD.mkt, up: 0, p: 500, days: 12, rsi2: 95}; TOPD.sys.bs = [P('SHO')]; renderSys('bear'); B.querySelector('[data-sys=bs]').click(); r.bear = B.textContent.includes('Teraz jest bessa') && B.querySelector('.simc').textContent.includes('108.00 $'); r.short = sysNow({t: 'ZZZ', s: 'bs', d: day(4), e: 100, i: 2, ld: day(2)}).r.toFixed(2);
      TV.bear = null; [TOPD, LQ] = was; return r; });
    // cena po godzinach przy spółce i podzakładki w „Poza sesją”
    out.ah = await page.evaluate(() => { const r = {}, now = Date.now() / 1000, keep = [XQ, lqMax, SG, PD, PM, PMV, ST.watch, ST.trades], px = $('#pmArea'), row = t => [...px.querySelectorAll('.mcard,tr.rw')].find(x => x.dataset.pm === t && x.offsetWidth);
      lqMax = now - 7200; XQ = {mt: pmTs, ts: now, q: {AAA: {p: 110, r: 100, t: now - 60, a: .1}, SGX: {p: 2.97, r: 3, t: now - 60, a: -.01}, OLD: {p: 5, r: 4, t: now - 9000, a: .25}}};
      setTab('scan'); ahAll(true); const b = document.querySelector('#tableArea tr[data-t=AAA] .ahb'); r.badge = b && b.textContent; r.one = document.querySelectorAll('#tableArea tr[data-t=AAA] .ahb').length; ahAll(); r.same = document.querySelectorAll('#tableArea tr[data-t=AAA] .ahb').length; r.line = chartBox('AAA').includes('Po godzinach (AH):'); r.old = ahOf('OLD') === null;
      lqMax = now; ahAll(true); r.gone = !document.querySelector('#tableArea .ahb'); lqMax = now - 7200;
      SG = [{id: 's1', t: 'SGX', name: 'Sgx', p: 2.7, ts: now - 9e4, k: 'ok', c: [], d: '2026-12-22'}, {id: 's2', t: 'NOPE', name: 'Nope', p: 9, ts: now - 9e4, k: 'ok', c: [], d: '2026-12-22'}]; PM = PM || normPM({generated_ts: now, results: []}); PM = {...PM, results: PM.results.filter(x => x.ticker !== 'AAA' && x.ticker !== 'SGX')};
      setTab('pm'); const go = k => document.querySelector(`#pmSrc [data-pmv="${k}"]`).click(); r.srcs = document.querySelectorAll('#pmSrc button').length; go('sg'); const e = row('SGX'); r.sg = !!e && e.textContent.includes('-1.0%') && e.textContent.includes('od sygnału +10.0%') && px.textContent.includes('Bez handlu poza sesją: NOPE') && $('#pmGap').closest('label').style.display === 'none';
      openPmDetail('SGX'); r.det = $('#detail').textContent.includes('SGX') && !$('#detail').textContent.includes('undefined'); closeDetail(true);
      ST.watch = {}; ST.trades = {}; go('watch'); r.none = px.textContent.includes('Dotknij ★ przy spółce'); ST.watch = {AAA: {on: 1, m: 1}}; renderPM(); r.watch = !!row('AAA') && pmFiltered().length === 1; go(''); r.back = PMV === '' && pmSort.key === 'pm_score' && $('#pmGap').closest('label').style.display === '';
      [XQ, lqMax, SG, PD, PM, PMV, ST.watch, ST.trades] = keep; localStorage.removeItem('swing_pmv'); setTab('scan'); render(); return r; });
    // od teraz każda spółka ma plakietkę AH, żeby testy szerokości ją obejmowały
    await page.evaluate(() => { XQ = {mt: pmTs, ts: 1, q: new Proxy({}, {get: () => ({p: 1234.5, r: 1000, t: Date.now() / 1000, a: .2345})})}; lqMax = 0; });
    // wybór widoku: kafelki albo lista w każdej zakładce z kafelkami, bez przewijania w bok
    { const vp = page.viewportSize(); out.view = [];
      for(const w of [390, 1280]){ await page.setViewportSize({width: w, height: 844}); await page.waitForTimeout(60);
        for(const [t, tile, row] of [['scan', '.mcard[data-t]', w < 801 ? 'table.lst tr[data-t]' : 'tr.rw'], ['pm', '.mcard[data-pm]', w < 801 ? 'table.lst tr[data-pm]' : '.tw-cards tr[data-pm]'], ['pd', '.simc[data-pd]', 'table.lst tr[data-pd]'], ['top', '.simc[data-top]', 'table.lst tr[data-top]'], ['tt2', '.simlist .simc', 'table[data-s=t2L] tbody tr']]){
          const bad = await page.evaluate(([t, tile, row]) => { const keep = [TOPD, T2, FIT, T2F.u, T2F.s], P = x => ({t: x, name: x + ' z dosc dluga nazwa spolki', p: 1234.56, n: 40, mom: .8, rsi2: 5, s200: .3, h252: .9, clen: 2.5, atrp: .03, dv: 3e8}); FIT = true;
            if(t === 'top') TOPD = {ts: 1, d: '2026-12-23', mkt: {up: 1, p: 600, m200: 540}, sys: {dip: [P('AAA'), P('ZZZZZ')], mom: [], bl: [], bs: []}, log: []};
            if(t === 'tt2'){ const u = [['2026-12-01', 1234.5, 1200.5, null]]; T2 = {ts: 1, stk1: {cap: 1e4, eq: [['2026-12-01', 1e4], ['2026-12-02', 1e4]], open: [{t: 'EEE', s: 1, sys: 20, p: 1240, pl: 10, ex: 1100, nx: 1250, u}, {t: 'FFF', s: -1, sys: 20, p: 1240, pl: -10, ex: 1300, nx: 1200, u}], done: [], skip: [], plan: [], dd: .1, base: 1e4, sum: {l: {n: 0, w: 0, pl: 0, ou: 1, opl: 10}, s: {n: 0, w: 0, pl: 0, ou: 1, opl: -10}}}}; T2F.u = 'stk'; T2F.s = 1; }
            const gap = $('#pmGap').value; if(t === 'pm') $('#pmGap').value = 0;
            setTab(t); const S = document.querySelector('section.tab:not([hidden])'), vis = q => [...S.querySelectorAll(q)].filter(x => x.offsetWidth).length, go = v => S.querySelector(`[data-view="${t}:${v}"]`).click(), e = [];
            go('l'); fitAll(); const n = vis(row), a = vis(tile); if(!n || a) e.push(`lista ${n}/${a}`); if([...S.querySelectorAll('.tablewrap')].some(x => x.offsetWidth && x.scrollWidth > x.clientWidth + 2) || document.documentElement.scrollWidth > innerWidth) e.push('wystaje'); if(S.querySelector('table.lst.fit')) e.push('bloki'); if(!S.querySelector(`[data-view="${t}:l"]`).classList.contains('pri') || JSON.parse(localStorage.getItem('swing_view'))[t] !== 'l') e.push('zapis');
            go('k'); const m = vis(tile), b = vis(row); if(m !== n || b) e.push(`kafelki ${m}/${n}/${b}`); if(document.documentElement.scrollWidth > innerWidth) e.push('wystaje k');
            [TOPD, T2, FIT, T2F.u, T2F.s] = keep; delete VW[t]; localStorage.removeItem('swing_view'); $('#pmGap').value = gap; setTab(t); return e; }, [t, tile, row]);
          if(bad.length) out.view.push([w, t, ...bad]); } }
      await page.setViewportSize(vp); await page.waitForTimeout(60); }
    for(const t of ['tm', 'top', 'bear']){ await page.evaluate(t => setTab(t), t); await page.screenshot({path: path.join(shots, t + '.png'), fullPage: true}); }
    // widok bez przewijania w bok: żadna szeroka tabela nie wystaje, wartości mają podpisy, a sortowanie i ukryte kolumny dalej działają
    { const vp = page.viewportSize(); out.fit = {over: []};
      for(const w of [390, 844, 1280]){ await page.setViewportSize({width: w, height: 800});
        for(const t of ['scan', 'tm', 'top', 'bear', 'mf', 'bz', 'pd', 'sg', 'sim', 'sim2', 'pm', 'bt', 'j', 'tt', 'tt2']){ const bad = await page.evaluate(t => { FIT = true; setTab(t); fitAll(); return [...document.querySelectorAll('section.tab:not([hidden]) .tablewrap')].filter(x => x.offsetWidth && x.scrollWidth > x.clientWidth + 2).length + (document.documentElement.scrollWidth > innerWidth ? 1 : 0); }, t); if(bad) out.fit.over.push([w, t, bad]); } }
      Object.assign(out.fit, await page.evaluate(() => { const r = {}, off = COLV.off; setTab('scan'); fitAll(); const tr = () => document.querySelector('#tableArea tr.rw'), cell = l => [...tr().cells].find(c => c.dataset.l === l), x = DATA.results.find(z => z.ticker === tr().dataset.t);
        r.label = cell('RS').textContent === String(x.rs_rank ?? '–') && cell('Filary').textContent === x.pillars + '/4' && getComputedStyle(cell('RS'), '::before').content === '"RS"'; r.head = getComputedStyle(document.querySelector('#tableArea thead')).display === 'none' && $('#mDir').offsetWidth > 0;
        COLV.off = ['rs']; colCss(); r.hidden = !cell('RS').offsetWidth && cell('Filary').offsetWidth > 0; COLV.off = off; colCss();
        setTab('tt'); fitAll(); const T = () => document.querySelector('table[data-s=tt]'), s = document.querySelector('#tArea .fitbar select'), i = [...s.options].find(o => o.textContent === 'Cena'); s.value = i.value; s.dispatchEvent(new Event('change'));
        const v = [...T().tBodies[0].rows].map(q => +q.cells[+i.value].textContent.replace(/[^\d.]/g, '')); r.sort = T().classList.contains('fit') && v.length > 1 && v.every((q, k) => !k || v[k - 1] >= q); delete HS.tt;
        document.querySelector('#tArea [data-fit]').click(); r.back = !FIT && !T().classList.contains('fit') && getComputedStyle(T().tHead).display !== 'none' && localStorage.getItem('swing_fit') === '0'; renderTab(); return r; }));
      await page.setViewportSize(vp); }
    await page.evaluate(() => { XQ = null; setTab('scan'); render(); });
    // filtr „Moment wejścia” i „Flaga spółki”: widoczne od razu, liczby przy opcjach zgadzają się z listą, zostają tylko pasujące spółki
    out.pick = await page.evaluate(() => {
      setTab('scan'); const m = $('#fMoment'), f = $('#fFlag'), n = () => document.querySelectorAll('#tableArea tbody tr[data-t]').length, r = {}, set = (el, v) => { el.value = v; el.dispatchEvent(new Event('change')); };
      const opts = el => [...el.options].slice(1).map(o => [o.value, +o.textContent.match(/\((\d+)\)$/)[1]]), full = n();
      const each = el => opts(el).every(([v, c]) => { set(el, v); const ok = n() === c && filtered().every(x => el === m ? fmHit(x, v) : ffHit(x, v)); set(el, ''); return ok; });
      r.moments = each(m); r.flags = each(f) && opts(f).length > 3;
      r.kinds = ['ok', 'dip', 'late'].every(k => opts(m).find(x => x[0] === k)[1] === DATA.results.filter(x => k === 'late' ? isLate(x) : moment(x).k === k).length);          // niski score nie chowa wybranych
      const [fl] = opts(f).filter(x => x[0] !== 'mf' && x[0] !== '-' && x[1] > 0)[0]; set(m, 'ok'); set(f, fl); r.both = filtered().every(x => moment(x).k === 'ok' && x.flags.includes(fl)) && $('#tableArea .note').textContent.includes('dobry czas + ' + fl);
      $('#pickOff').click(); r.off = n() === full && !m.value && !f.value;
      const card = v => $(`#cards [data-fm="${v}"]`); card('ok').click(); r.card = m.value === 'ok' && card('ok').classList.contains('on') && n() === +card('ok').querySelector('.v').textContent; card('ok').click(); r.cardOff = n() === full;
      const sc = DATA.results.map(x => x.score); DATA.results.forEach(x => { x.score = 1; }); set(m, 'best'); r.none = n() === 0 && $('#tableArea .mcards').textContent.includes('zdarza się rzadko'); DATA.results.forEach((x, i) => { x.score = sc[i]; }); set(m, '');
      r.seen = !m.closest('.flt') && !f.closest('.flt') && n() === full; return r; });
    // moment wejścia: filtr, opis na karcie, „za późno” liczone na żywo
    out.moment = await page.evaluate(() => {
      const d = DATA.results.find(r => r.moment === 'dip'), was = d.live, L = d.spark_close, k = L.length, now = Date.now() / 1000, r = {};
      setTab('scan'); $('#fMoment').value = 'dip'; render();
      const seen = [...document.querySelectorAll('#tableArea tbody tr')];
      r.only = seen.length > 0 && seen.every(x => x.textContent.includes('korekta silnej spółki'));
      $('#fMoment').value = 'good'; r.good = filtered().length >= seen.length && filtered().every(isGood); $('#fMoment').value = ''; render();
      const ed = d.earnings_date, tu = d.turtle; d.earnings_date = null; d.turtle = null;
      const live = p => { d.live = {p, prev: L[k - 1], ts: now, chg: 0, hi: p, lo: p}; return moment(d).k; };
      r.live = [live(L[k - 1] + .5 * d.atr), live(L[k - 1] + 1.2 * d.atr), live(L[k - 5] * 1.3)]; d.live = was; d.earnings_date = ed; d.turtle = tu;
      // strefa wejścia przy wybiciu: poziom 100, ATR 2
      const z = (p, o = {}) => moment({ticker: 'ZZZ', atr: 2, price: 99, sma50_dist: .05, spark_close: [97, 97, 98, 98, 98, 99, 99, 99], moment: null, mf_live: 0,
        turtle: {st: 'none', hi20: 100, hi55: 100, prior20: 100, s1_last: 'loss'}, live: {p, hi: Math.max(p, o.hi || 0), lo: 98, prev: 99, ts: now, rvol: 2}, ...o.r}).k;
      r.zone = [z(100.8), z(101.5), z(102.5), z(100.8, {r: {earnings_date: todayET()}}), z(99.4), z(98, {r: {mf_live: 1}}), z(98)];
      const was2 = BT; BT = {track: {groups: [{key: 'best', h10: {n: 3, exc: .01}}, {key: 'dip', h10: {n: 40, exc: .01}}, {key: 'ok', h10: {n: 5, exc: .01}}, {key: 'far', h10: {n: 40, exc: 0}}, {key: 'late', h10: {n: 40, exc: .02}}]}};
      const box = document.createElement('div'); box.innerHTML = verdictBox(); r.verdict = [...box.querySelectorAll('tbody tr')].map(x => x.lastElementChild.textContent); BT = was2;
      openDetail(d.ticker); r.text = $('#detail').textContent.includes('bot o niej nie pisze'); closeDetail();
      const T = o => moment({ticker: 'ZZZ', atr: 2, price: 99, score: 60, flags: [], sma50_dist: .05, spark_close: [97, 97, 98, 98, 98, 99, 99, 99], moment: null, turtle: {st: 'none', hi20: 100, hi55: 100, prior20: 100, s1_last: 'loss'}, live: {p: 100.5, vol: 1, hi: 100.6, lo: 98, prev: 99, ts: now, rvol: 2}, ...o}).k;
      r.best = [T({}), T({score: 59}), T({flags: ['ryzyko pump']}), T({live: {p: 101.5, hi: 101.6, lo: 98, prev: 99, ts: now, vol: 1}}), T({turtle: {st: 's1', hi20: 100, hi55: 110, prior20: 100, s1_last: 'win'}}), T({earnings_date: todayET()})];
      const g0 = DATA.results.find(x => moment(x).k === 'ok'); openDetail(g0.ticker); r.list = document.querySelectorAll('#detail .best > div').length; closeDetail();
      setTab('bt'); r.study = $('#btArea').textContent.includes('Badanie momentu wejścia'); setTab('mf'); return r;
    });
    await page.evaluate(() => { setTab('scan'); render(); $('#lowBtn').scrollIntoView(); });
    await page.screenshot({path: path.join(shots, 'low.png')});
    await page.evaluate(() => { setTab('scan'); $('#fMoment').value = 'good'; render(); document.querySelector('.mcards').scrollIntoView(); });
    await page.screenshot({path: path.join(shots, 'moment_list.png')});
    await page.evaluate(() => { $('#fMoment').value = ''; render(); openDetail(DATA.results.find(r => r.moment === 'dip').ticker); });
    await page.waitForTimeout(400);
    await page.screenshot({path: path.join(shots, 'moment.png')});
    await page.evaluate(() => { closeDetail(); setTab('bt'); });
    await page.waitForTimeout(400);
    await page.locator('.box', {hasText: 'Badanie momentu wejścia'}).screenshot({path: path.join(shots, 'study.png')});
    await page.locator('.box', {hasText: 'Czy etykiety działają'}).screenshot({path: path.join(shots, 'verdict.png')});
    await page.evaluate(() => setTab('mf'));
    // ceny na żywo dochodzą w tle: nowa cena w tabeli, a przewinięcie, sortowanie i wpisywany formularz zostają
    out.live = await page.evaluate(async db => {
      const put = (p, v) => fetch(`${db}/swing/${p}.json`, {method: 'PUT', body: JSON.stringify(v)});
      const lv = await (await fetch(`${db}/swing/live.json`)).json(), t = DATA.results.find(isMF).ticker, r = {};
      const push = async p => { lv.ts += 60; lv.q[t].p = p; await put('live', lv); await put('meta/live_ts', lv.ts); await remotePoll(false); await 0; };
      const wrap = () => document.querySelector('table[data-s="mfnow"]').closest('.tablewrap');
      document.querySelectorAll('table[data-s="mfnow"] th')[1].click();
      wrap().scrollLeft = 120;
      await push(9876.5);
      r.price = document.querySelector('table[data-s="mfnow"] tbody tr').textContent.includes('9876.50');
      r.scroll = wrap().scrollLeft;
      setTab('j'); $('#jT').value = 'NVDA'; $('#jEn').value = '12.5'; $('#jSd').value = 'S';
      await push(5);
      r.form = [$('#jT').value, $('#jEn').value, $('#jSd').value].join();
      $('#jSt').focus(); const node = $('#jSt'); await push(6);
      r.typing = $('#jSt') === node && document.activeElement === node; node.blur();
      await remotePoll(false); r.after = $('#jSt') !== node;
      setTab('mf'); openDetail(t); $('#cRisk').value = '3'; $('#cRisk').dispatchEvent(new Event('input')); $('#detail').scrollTop = 150;
      await push(7);
      r.detail = [$('#detail').textContent.includes('7.00'), $('#cRisk').value, $('#detail').scrollTop].join();
      closeDetail(); delete HS.mfnow; renderMF(); return r;
    }, db);
    await page.click('tr[data-mfo] >> nth=0');
    const t = await page.locator('tr[data-mfo]').first().getAttribute('data-mfo').catch(() => null);
    out.detail = t || 'ok';
    out.x = await page.evaluate(() => { const D = $('#detail'), hit = () => { const b = D.querySelector('[data-close=detail]').getBoundingClientRect(), e = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2); return !!e && !!e.closest('[data-close=detail]'); }; D.style.transition = 'none'; const at = D.scrollTop; D.scrollTop = 0; const r = [hit()]; D.scrollTop = 600; r.push(D.scrollTop > 100 && hit()); D.scrollTop = at; return r; });
    await see('detail', 'body');
    out.start = [];          // telefon: po wejściu zawsze Terminal i Pulpit, a link z Telegrama otwiera „Głośno”
    const base = `http://127.0.0.1:${srv.address().port}/`, st = async () => { await page.waitForFunction(() => BT && BT.track); out.start.push(await page.evaluate(() => `${tab} ${TW.m} ${tmCard}`)); };
    await page.evaluate(() => { tmGo('mapa'); setTab('tt'); }); await page.reload(); await st();
    await page.goto(base + 'icon-192.png'); await page.goto(base + '#scan'); await st(); await page.goto(base + 'icon-192.png'); await page.goto(base + '#bz'); await st(); await page.reload(); await st();
    out.start.push(await page.evaluate(() => { const now = Date.now, hid = v => { Object.defineProperty(document, 'hidden', {configurable: true, get: () => v}); document.dispatchEvent(new Event('visibilitychange')); }, go = (t, min) => { setTab(t); const n = now(); Date.now = () => n; hid(true); Date.now = () => n + min * 6e4; hid(false); return tab; }, r = [go('sg', 5), go('sg', 40), go('j', 40)]; Date.now = now; delete document.hidden; return r.join(); }));
    await openTab('tt');
    await page.click('[data-ttv="hist"]');
    for(const v of ['filled', 'open', 'closed', 'pending', 'nofill', 'all']) await page.selectOption('#ttHS', v);
    await see('hist', '#tArea');
    await page.waitForFunction(() => Object.keys(LQ).length > 0, null, {timeout: 8000}).catch(() => {});
    out.lq = await page.evaluate(async () => {          // giełda zamknięta: wyniki i ceny na żywo z tą samą godziną
      const r = {load: Object.keys(LQ).length > 0 && DATA.live_ts === lqTs}; LQ = {}; lqTs = 0; await remotePoll(false); r.same = Object.keys(LQ).length > 0;
      const t = Object.keys(LQ)[0], e = {t, p: LQ[t].p / 1.1, ts: LQ[t].ts - 60}; r.sig = +sgNow(e).r.toFixed(3); r.none = [sgNow({t: '???', p: 5, ts: 1}).none, sgNow(e).none];
      const c = sgNow({t: '???', p: 5, ts: 1, day: 0, c0: 5.5}); r.close = [+c.r.toFixed(3), c.none];
      const f0 = window.fetch, was = [LQ, lqTs, DATA.live_ts, DATA.results[0].live]; LQ = {}; lqTs = 0; delete DATA.live_ts; DATA.results[0].live = null;          // po pełnym skanie: meta bez live_ts
      window.fetch = async (u, o) => { const x = await f0(u, o); if(!String(u).includes('swing/meta')) return x; const m = await x.json(); delete m.live_ts; return {json: async () => m}; };
      await remotePoll(false); r.full = [Object.keys(LQ).length > 0, DATA.results[0].live]; window.fetch = f0; [LQ, lqTs, DATA.live_ts, DATA.results[0].live] = was;
      return r; });
    out.mfh = await page.evaluate(() => {
      const was = LQ, now = Date.now() / 1000, d = etDay(now - 86400 * 2), f = (m, q) => { LQ = {QQQ: q}; const x = mfNow({t: 'QQQ', p: 10, last: d, mfp: {d, p0: 10, ret: 0, days: 0, ...m}}); return [x.p, x.ret == null ? null : +x.ret.toFixed(3), x.days, x.live]; };
      const r = {fresh: f({}, null), live: f({}, {p: 11, hi: 12, lo: 9, ts: now}), same: f({days: 3, ret: .05}, {p: 11, ts: now - 86400 * 2})}; LQ = was;
      const T = BT.track.rows.find(x => x.mfp), m0 = T.mfp; T.mfp = {...m0, days: 0, d: '2026-12-23'}; LQ = {}; setTab('mf'); renderMF(); const row = () => [...document.querySelectorAll('table[data-s=mfhist] tbody tr')].find(x => x.cells[0].textContent === T.t);
      r.row = [row().cells[4].textContent]; LQ = {[T.t]: {p: m0.p0 * .9, hi: m0.p0, lo: m0.p0 * .8, ts: now + 86400}}; const l0 = T.last; T.last = '2026-12-01'; renderMF(); r.row.push(row().cells[4].textContent, row().cells[3].textContent.includes('▼')); T.last = l0; T.mfp = m0; LQ = was; return r;
    });
    // sektor dziś: na żywo i z ostatniej sesji, ranking, filtr, sortowanie, karta
    out.sec = await page.evaluate(() => {
      const was = [SEC, DATA.market.sectors, DATA.results.map(x => x.sector_etf), DATA.last_bar], now = Date.now() / 1000, R0 = DATA.results, r = {}; DATA.last_bar = etDay(now); setMinScore(0); setTab('scan');
      DATA.market.sectors = [{etf: 'XLE', name: 'Energia', ret_1d: .01, rs_5d: .02}, {etf: 'XLK', name: 'Technologia', ret_1d: .03, rs_5d: -.01}]; R0.forEach((x, i) => x.sector_etf = i % 3 ? (i % 3 > 1 ? 'XLE' : 'XLK') : null); populateSectors();
      SEC = {}; r.close = [secDay('XLE'), secDay('XLK'), secBox().includes('ostatnia sesja')];
      SEC = {XLK: {chg: -.008, ts: now}, SPY: {chg: .004, ts: now}}; r.live = [secDay('XLK'), secDay('SPY'), secBox().includes('Sektory dziś')]; r.old = (SEC = {XLK: {chg: -.008, ts: now - 9 * 3600}}, secDay('XLK'));
      SEC = {XLK: {chg: -.008, ts: now}}; render(); r.box = [...document.querySelectorAll('#secBox [data-sec]')].map(x => x.textContent.replace(/\s+/g, ' '));
      const c = R0.find(x => x.sector_etf === 'XLK'), g = R0.find(x => x.sector_etf === 'XLE'); r.chip = [secChip(c).includes('red') && secChip(c).includes('▼ Technologia -0.8%'), secChip(g).includes('green'), secChip(R0[0])];
      $('#onlySecUp').click(); const f = filtered(); r.only = f.length > 0 && f.every(x => x.sector_etf === 'XLE'); $('#onlySecUp').click();
      const s0 = sort; sort = {key: 'secday', dir: -1}; const o = filtered().map(x => x.sector_etf); r.sort = o[0] === 'XLE' && o[o.length - 1] == null; sort = s0;
      document.querySelector('#secBox [data-sec=XLK]').click(); r.pick = $('#fSector').value; document.querySelector('#secBox [data-sec=XLK]').click(); r.unpick = $('#fSector').value;
      openDetail(c.ticker); r.card = /Sektor dziś \/ S&P 500: ▼ -0.8%/.test($('#detail').textContent.replace(/\s+/g, ' ')); closeDetail(true);
      [SEC, DATA.market.sectors, , DATA.last_bar] = was; R0.forEach((x, i) => x.sector_etf = was[2][i]); populateSectors(); setMinScore(40); render(); setTab('tt'); return r;
    });
    out.tth = await page.evaluate(() => {
      const was = [LQ, DATA.last_bar, ST], now = Date.now() / 1000; ST = {watch: {}, trades: {}, cfg: {}}; DATA.last_bar = etDay(now - 86400 * 2);
      const f = (tt, q) => { LQ = {QQQ: q}; const x = tthNow({t: 'QQQ', p: 90, tt}); return [x.st, x.r == null ? null : +x.r.toFixed(3), x.R == null ? null : +x.R.toFixed(2), x.usd == null ? null : Math.round(x.usd), tthState(tt, x)[1]]; }, q = (p, hi) => ({p, hi: hi || p, ts: now});
      const o = {st: 'open', fill: 100, stop0: 90, now: 104, mfe: .05, sys: 'S1'}, r = {live: f(o, q(110)), eve: f(o, null), hit: f(o, q(89)), old: f({st: 'open', fill: 42.44, now: 40.83, R: -.29, sys: 'S1'}, null), closed: f({st: 'exit', fill: 100, stop0: 90, exit: 120, sys: 'S2'}, q(50)), wait: f({st: 'pending', entry_lvl: 100, now: 95, sys: 'S1'}, q(97)), today: f({st: 'pending', entry_lvl: 100, now: 95, sys: 'S1'}, q(98, 101))};
      DATA.last_bar = etDay(now); r.same = f({st: 'pending', entry_lvl: 100, now: 95, sys: 'S1'}, q(98, 101))[0]; [LQ, DATA.last_bar, ST] = was;
      renderTurtle(); const c = [...document.querySelectorAll('tr[data-tth]')].map(x => x.cells[1].querySelector('b')).filter(Boolean); r.col = c.length > 0 && c.every(b => b.className === (b.textContent.startsWith('-') ? 'neg' : 'pos') || /^0\.0%/.test(b.textContent));
      r.arr = [arrP({fill: 42.44, p: 40.83}), arrP({fill: 40, p: 41}), arrP({p: 41}), arrP({fill: 41, p: 41})].map(h => (h.match(/pos|neg/) || [''])[0] + h.replace(/<[^>]+>/g, ''));
      document.querySelector('tr[data-tth]').click(); const D = $('#detail'), on = DATA.results.find(x => x.turtle);
      r.det = D.classList.contains('open') && !!D.querySelector('.box'); closeDetail(); ttView = 'now'; renderTurtle();
      const tr = document.querySelector('tr[data-tt]'); tr.click();
      r.full = [D.classList.contains('open'), D.querySelector('h2').textContent.startsWith(tr.dataset.tt), ['Dokładki', 'Filary scoringu', 'Metryki', 'Kalkulator wielkości pozycji', 'Moment wejścia'].every(x => D.textContent.includes(x))]; r.shot = tr.dataset.tt; return r;
    });
    await page.waitForTimeout(900);
    await page.evaluate(() => window.scrollTo(0, 0)); await page.screenshot({path: path.join(shots, 'tth.png')}); delete out.tth.shot; await page.evaluate(() => { closeDetail(); ttView = 'hist'; });
    await page.evaluate(() => { TTH.sel = null; renderTurtle(); document.querySelector('[data-s=tthist]').scrollIntoView(); }); await page.screenshot({path: path.join(shots, 'tth_tab.png')});
    out.ttp = await page.evaluate(() => {
      const was = DATA.last_bar, now = Date.now() / 1000, T = (st, live) => ({ticker: 'QQQ', price: 104, live, turtle: {st, n: 4, hi20: 106, hi55: 106, prior20: 101, prior55: 101, lo10: 90, lo20: 88}}), f = r => { const P = ttPlan(r, 'S1'), F = ttFrom(r); return [P.lvl, P.entry, P.broke, F && F.l]; };
      DATA.last_bar = etDay(now); const r = {eve: f(T('s1', null)), eveLive: f(T('s1', {p: 104, hi: 106, ts: now}))}; DATA.last_bar = etDay(now - 86400 * 2);
      r.next = f(T('near', {p: 107, hi: 108, ts: now})); r.near = f(T('near', {p: 105, hi: 105.5, ts: now})); DATA.last_bar = was; return r; });
    out.brk = await page.evaluate(() => { ttView = 'now'; renderTurtle(); const g = document.querySelector('table[data-s=tt]'); g.scrollIntoView(); return g.rows[0].cells[2].textContent + '|' + [...g.rows].slice(1).some(x => x.cells[2].querySelector('b.pos,b.neg')); }); await page.screenshot({path: path.join(shots, 'tt_now.png')});
    await page.evaluate(() => { ttView = 'hist'; renderTurtle(); });
    await checkTables('#tArea');
    out.secAsk = secAsk;
    console.log(JSON.stringify(out));
  } catch(e) { console.error(e); process.exitCode = 1; }
  await browser.close(); srv.close();
});
