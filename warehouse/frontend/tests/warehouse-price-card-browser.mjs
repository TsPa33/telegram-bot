import assert from 'node:assert/strict';
import {chromium, expect} from '@playwright/test';

const origin = new URL(process.env.WAREHOUSE_STOCK_ORIGIN ?? 'http://127.0.0.1:3000');
assert(origin.protocol === 'http:' && origin.hostname === '127.0.0.1', 'Use a local frontend');
const browser = await chromium.launch({
  executablePath: process.env.WAREHOUSE_CHROMIUM_PATH || undefined,
  args: ['--no-sandbox'],
});
const context = await browser.newContext({baseURL: origin.href, viewport: {width: 1440, height: 900}});
const page = await context.newPage();
const errors = [];
page.on('pageerror', error => errors.push(error.message));

const starter = {id: 'starter', name: 'Стартер', quantity: 1, available_quantity: 1, selling_price: null, currency: 'UAH'};
const pump = {...starter, id: 'pump', name: 'Насос', selling_price: '777.00'};
const unavailable = {state: 'unavailable', label: 'PartsBond'};
const found = {state: 'found', amount: '1250.00', currency: 'UAH', single_offer: true,
  observed_to: '2026-12-04', provenance: 'Price Worker (Debian)'};
const catalogue = {state: 'found', amount: '350.00', currency: 'CNY', provenance: 'PartsBond',
  note: 'PartsBond · technical note'};
const own = {amount: '999.00', currency: 'UAH'};
const expectedCalls = [
  ['starter', 'POST', {refresh: false}],
  ['starter', 'GET', null],
  ['starter', 'POST', {refresh: true}],
  ['starter', 'GET', null],
  ['starter', 'GET', null],
  ['pump', 'POST', {refresh: false}],
  ['pump', 'POST', {refresh: false}],
  ['pump', 'POST', {refresh: false}],
];
const calls = [];
const unexpected = [];
let releaseFirstLookup;
const firstLookup = new Promise(resolve => { releaseFirstLookup = resolve; });
let actor = {id: 'owner', name: 'Власник', role: 'DIRECTOR'};

try {
  // Intercept every API call. The browser connects only to the local frontend.
  await context.route('**/*', async route => {
    const request = route.request();
    const {origin: host, pathname} = new URL(request.url());
    if (host !== origin.origin) return route.abort();
    if (!pathname.startsWith('/api/')) return route.continue();

    const path = pathname.slice('/api/v1'.length);
    const method = request.method();
    const lookup = /^\/parts\/(starter|pump)\/price-lookup$/.exec(path);
    const send = (json, status = 200) => route.fulfill({json, status});
    if (lookup) {
      const step = calls.push([lookup[1], method, request.postDataJSON()]);
      const answer = {used: found, new: catalogue, own, refresh_after: null};
      if (step === 1) {
        await firstLookup;
        return send({...answer, used: {state: 'searching'}, new: unavailable, refresh_after: 0.2});
      }
      if (step === 3) return send({...answer, used: {...found, state: 'waiting'}, refresh_after: 0.2});
      if (step === 4 || step === 7) return send({detail: 'Price Worker (Debian) / PartsBond'}, 503);
      if (step === 5) return send({...answer, used: {...found, amount: '1500.00', single_offer: false,
        minimum: '1000.00', maximum: '2000.00', offer_count: 4}});
      if (step === 6) return send({...answer, used: {state: 'not_enough', reason: 'part_facts_missing'}, new: unavailable});
      if (step === 8) return send({...answer, used: unavailable});
      return send(answer);
    }
    if (path === '/pricing/guidance' && method === 'POST') return send({items: []});
    if (method === 'GET') {
      switch (path) {
        case '/auth/me': return send(actor);
        case '/workshop/readiness': return send({
          status: 'ready', contract_version: 7, required_revision: 'd86f21a90b34', database_revisions: ['d20261205001'],
          features: ['actual_quick_sale_price', 'ledger_sales_projection', 'notes_compare_and_set', 'inspection_patch'],
        });
        case '/parts': return send({items: [starter, pump], total: 2});
        case '/parts/starter': return send(starter);
        case '/parts/pump': return send(pump);
        case '/categories':
        case '/vehicles': return send({items: [], total: 0});
        case '/parts/starter/photos':
        case '/parts/pump/photos': return send([]);
        case '/parts-reference': return send({});
        case '/billing/referrals/status':
        case '/settings': return send({});
      }
    }
    unexpected.push([method, path]);
    return send({}, 404);
  });

  await page.goto('/inventory');
  const inventory = page.getByRole('region', {name: 'Таблиця складських запчастин'});
  const first = inventory.getByRole('article', {name: starter.name});
  const second = inventory.getByRole('article', {name: pump.name});
  const sale = first.getByRole('button', {name: 'Встановити ціну · Стартер'});
  const search = first.getByRole('button', {name: 'Взнати ціни', exact: true});
  const result = first.getByRole('region', {name: 'Пошук цін'});

  await expect(sale).toBeVisible();
  await expect(search).toBeVisible();
  await expect(first.locator('.wpc-sale')).toContainText('Взнати ціни');
  assert.deepEqual(calls, []);
  await search.click();
  await expect(first.getByRole('button', {name: 'Шукаємо ціни…'})).toBeDisabled();
  await expect(page.locator('.part-quick-preview')).toHaveCount(0);
  releaseFirstLookup();

  await expect(result).toContainText(/1\s250,00\sUAH/);
  await expect(result).toContainText('1 пропозиція');
  await expect(result).toContainText(/350,00\sCNY/);
  await expect(result).not.toContainText(/PartsBond|Debian|999/);
  await expect(second.getByRole('button', {name: 'Взнати ціни'})).toBeEnabled();

  await first.getByRole('button', {name: 'Оновити вживану ціну'}).click();
  await expect(result).toContainText('Не вдалося перевірити результат');
  await expect(result).toContainText(/1\s250,00\sUAH/);
  await first.getByRole('button', {name: 'Перевірити результат'}).click();
  await expect(result).toContainText(/1\s500,00\sUAH/);
  await expect(result).toContainText('Пропозицій: 4');

  const savedSale = second.getByRole('button', {name: 'Змінити ціну · Насос'});
  await second.getByRole('button', {name: 'Взнати ціни'}).click();
  await expect(second).toContainText('Недостатньо пропозицій');
  await expect(second).toContainText('Ціна тимчасово недоступна');
  await second.getByRole('button', {name: 'Повторити пошук'}).click();
  await expect(second).toContainText('Не вдалося взнати ціни');
  await expect(second).not.toContainText(/PartsBond|Debian/);
  await second.getByRole('button', {name: 'Повторити пошук'}).click();
  await expect(second.getByRole('button', {name: 'Перевірити ціни ще раз'})).toBeEnabled();
  await expect(savedSale).toContainText(/777,00\sUAH/);
  await expect(sale).toBeEnabled();

  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({width, height: 900});
    for (const mode of ['Список', 'Картки', 'Детальний вигляд']) {
      await inventory.getByRole('button', {name: mode, exact: true}).click();
      await expect(result).toContainText(/1\s500,00\sUAH/);
      assert(await result.evaluate(node => {
        const card = node.closest('article');
        return document.documentElement.scrollWidth <= innerWidth + 1 &&
          card.scrollWidth <= card.clientWidth + 1 && node.scrollWidth <= node.clientWidth + 1;
      }), `Price card overflows in ${mode} at ${width}px`);
    }
  }

  await first.getByRole('button', {name: starter.name, exact: true}).click();
  const details = page.getByRole('dialog', {name: starter.name});
  await expect(details).toBeVisible();
  await expect(details.getByRole('region', {name: 'Ціни деталі'})).toHaveCount(0);
  await expect(details.getByRole('button', {name: /Взнати ціни|Оновити вживану ціну/})).toHaveCount(0);
  await details.getByRole('button', {name: 'Дії Стартер'}).click();
  await expect(details.getByRole('menuitem', {name: 'Змінити ціну'})).toHaveCount(0);

  actor = {id: 'reader', name: 'Працівник', role: 'MANAGER', permissions: ['inventory.view', 'catalog.view']};
  await page.reload();
  await expect(search).toBeVisible();
  await expect(sale).toHaveCount(0);
  actor = {...actor, permissions: ['inventory.view']};
  await page.reload();
  await expect(first).toBeVisible();
  await expect(search).toHaveCount(0);

  assert.deepEqual(calls, expectedCalls);
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  console.log('PASS Warehouse price lookup, permissions and layout in three modes at 1440, 390 and 320px');
} finally {
  releaseFirstLookup();
  await browser.close();
}
