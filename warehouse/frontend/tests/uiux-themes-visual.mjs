// UX-001..003 visual matrix on synthetic mocks (no backend, no writes, no provider calls).
// Usage: UIUX_OUT=<dir> node tests/uiux-themes-visual.mjs [families] [modes] [widths]
// Theme is seeded through the existing localStorage keys, so the same script captures before/after.
import {chromium} from '@playwright/test';
import fs from 'node:fs';
import {answer} from './fixtures/uiux-mock-api.mjs';
const base = process.env.UIUX_BASE || 'http://127.0.0.1:5223', out = process.env.UIUX_OUT;
if (!out) throw Error('UIUX_OUT is required');
fs.mkdirSync(out, {recursive: true});
const families = (process.argv[2] || 'onyx,gold,forest').split(',');
const modes = (process.argv[3] || 'light,dark').split(',');
const widths = (process.argv[4] || '1440,390').split(',').map(Number);
const screens = (process.env.UIUX_SCREENS || 'search,cards,detailed,vehicles,inventory,modal,picker').split(',');
const b = await chromium.launch();
const report = [];
try {
  for (const family of families) for (const mode of modes) for (const width of widths) {
    const c = await b.newContext({baseURL: base, viewport: {width, height: width < 600 ? 844 : 900}, deviceScaleFactor: 1});
    await c.addInitScript(([f, m]) => { if (!sessionStorage.getItem('uiux-seeded')) { localStorage.setItem('warehouse.theme', m);
      localStorage.setItem('warehouse.nightStyle', f); sessionStorage.setItem('uiux-seeded', '1'); } }, [family, mode]);
    const writes = [];
    await c.route('**/api/v1/**', async route => {
      const r = route.request(), a = answer(r.url(), r.method());
      if (r.method() !== 'GET' && !r.url().includes('/pricing/guidance')) writes.push(r.method() + ' ' + r.url());
      const err = a && a.status && a.body;
      await route.fulfill({status: err ? a.status : 200, contentType: 'application/json', body: JSON.stringify(err ? a.body : (a ?? {items: [], total: 0}))});
    });
    const p = await c.newPage(), errors = [];
    p.on('pageerror', e => errors.push(e.message));
    const tag = `${family}-${mode}-${width}`;
    const shot = async name => { await p.waitForTimeout(450); await p.screenshot({path: `${out}/${name}-${tag}.png`});
      const o = await p.evaluate(() => ({sw: document.documentElement.scrollWidth, w: innerWidth, theme: document.documentElement.dataset.theme,
        family: document.documentElement.dataset.nightStyle}));
      report.push({screen: name, family, mode, width, overflow: o.sw > o.w + 1, scrollWidth: o.sw, appliedTheme: o.theme, appliedFamily: o.family}); };
    const query = async () => { if (width < 700) { const box = p.getByPlaceholder(/Назва, OEM або артикул/).first();
      if (await box.waitFor({state: 'visible', timeout: 8000}).then(() => true, () => false)) { await box.fill('31'); await box.press('Enter'); } } };
    for (const s of screens) {
      if (s === 'search') { await p.goto('/'); await query(); await p.waitForSelector('article', {timeout: 8000}).catch(() => {}); await p.waitForTimeout(1200); await shot('search'); }
      if (s === 'cards') { await p.goto('/'); await query(); await p.waitForTimeout(600);
        const btn = p.getByRole('button', {name: 'Картки', exact: true}); if (await btn.isVisible().catch(() => false)) { await btn.click(); await p.waitForTimeout(1200); await shot('cards'); } }
      if (s === 'detailed') { await p.goto('/'); await query(); await p.waitForTimeout(600);
        const btn = p.getByRole('button', {name: 'Детальний вигляд', exact: true}); if (await btn.isVisible().catch(() => false)) { await btn.click(); await p.waitForTimeout(1200); await shot('detailed'); } }
      if (s === 'vehicles') { await p.goto('/vehicles'); await shot('vehicles'); }
      if (s === 'inventory') { await p.goto('/inventory'); await shot('inventory'); }
      if (s === 'modal') { await p.goto('/vehicles'); await p.getByRole('button', {name: 'Додати автомобіль', exact: true}).first().click(); await shot('modal');
        await p.keyboard.press('Escape'); }
      if (s === 'picker') { await p.goto('/'); await p.waitForTimeout(300);
        const trigger = p.locator('[data-theme-picker-trigger]');
        if (await trigger.isVisible().catch(() => false)) { await trigger.click(); await shot('picker'); await p.keyboard.press('Escape'); }
        else { await p.evaluate(() => scrollTo(0, 0)); await shot('picker'); } }
    }
    if (errors.length) report.push({tag, errors});
    if (writes.length) report.push({tag, blockedWrites: writes});
    await c.close();
  }
} finally { await b.close(); }
fs.writeFileSync(out + '/report.json', JSON.stringify(report, null, 1));
console.log('screens', report.filter(r => r.screen).length, 'overflow', report.filter(r => r.overflow).map(r => `${r.screen}-${r.family}-${r.mode}-${r.width}:${r.scrollWidth}`),
  'errors', report.filter(r => r.errors).length, 'writes', report.filter(r => r.blockedWrites).length);
