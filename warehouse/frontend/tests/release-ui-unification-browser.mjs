import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { chromium, expect } from '@playwright/test';
const pickFamily=async(page,family)=>{await page.locator('[data-theme-picker-trigger]').first().click();await page.getByRole('option',{name:new RegExp({onyx:'Onyx',gold:'Midnight Gold',forest:'Forest Slate'}[family])}).click();};

assert.equal(process.env.WAREHOUSE_E2E, '1');
function localOrigin(value) {
  const url = new URL(value);
  assert.equal(url.hostname, '127.0.0.1');
  assert.equal(url.protocol, 'http:');
  return url.origin;
}

const before = process.env.CARPOT_UI_BEFORE ? localOrigin(process.env.CARPOT_UI_BEFORE) : undefined;
const after = localOrigin(process.env.CARPOT_UI_AFTER ?? 'http://127.0.0.1:5291');
const output = process.env.CARPOT_UI_SCREENSHOTS ?? '/tmp/carpot-ui-unification';
await mkdir(output, { recursive: true });
const browser = await chromium.launch({
  executablePath: process.env.WAREHOUSE_CHROMIUM_PATH || undefined, args: ['--no-sandbox'],
});

try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const signup = await context.request.post(after + '/api/v1/auth/register', {
    data: { name: 'CarPot UI QA', email: `ui-release-${crypto.randomUUID()}@example.test`,
      password: 'local-only-ui-unification-fixture' },
  });
  assert.equal(signup.status(), 201, await signup.text());
  const headers = { 'X-CSRF-Token': (await signup.json()).csrf_token, 'X-Warehouse-Client': '5' };
  async function api(path, data) {
    const result = await context.request.fetch(after + '/api/v1' + path, {
      method: data ? 'POST' : 'GET', headers, data,
    });
    assert(result.ok(), `${path}: ${result.status()} ${await result.text()}`);
    return result.json();
  }

  const donor = await api('/vehicles', { vin_intake_mode: 'manual', manufacturer: 'Test', model: 'Universal', year: 2012,
    fuel_type: 'Diesel', transmission: 'Manual', drive_type: 'FWD',
    construction: { kind: 'passenger', body: 'hatch', side_doors: 4 } });
  await api('/categories/import', { source: 'unification-fixture', nodes: [
    { key: 'engine', name: 'Двигун та його системи', kind: 'category' },
    { key: 'engine-parts', parent_key: 'engine', name: 'Деталі двигуна', kind: 'subcategory' },
    { key: 'bodywork', name: 'Кузов та зовнішні деталі', kind: 'category' },
  ] });
  const byKey = Object.fromEntries((await api('/categories')).items.filter(row => row.external_key)
    .map(row => [row.external_key, row.id]));
  for (let start = 0; start < 52; start += 8) {
    await Promise.all(Array.from({ length: Math.min(8, 52 - start) }, async (_, offset) => {
      const number = start + offset + 1;
      const isEngine = number <= 26;
      const row = await api('/parts', {
        name: `${isEngine ? 'Фільтр двигуна' : 'Крило'} QA ${String(number).padStart(2, '0')}`,
        oem_number: 'QA-UI-' + number, vehicle_id: donor.id, condition: 'used', selling_price: '1250.00',
        category_id: byKey[isEngine ? 'engine' : 'bodywork'],
        ...(isEngine ? { subcategory_id: byKey['engine-parts'] } : {}),
      });
      await api(`/parts/${row.id}/operations`, {
        type: 'receipt', quantity: 2, reason: 'Synthetic local unification fixture', request_key: crypto.randomUUID(),
      });
    }));
  }

  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const routes = [
    ['dismantling', '/vehicles?donor=' + donor.id, '.assembly-toolbar'],
    ['inventory', '/inventory', '.inventory-stock-cards article'],
    ['search', '/search', '.ui4-results article'],
  ];

  async function screenshot(name) {
    await page.evaluate(() => document.fonts.ready);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), name + ' has horizontal overflow');
    await page.screenshot({ path: `${output}/${name}.png`, animations: 'disabled' });
  }

  for (const [phase, origin] of [['before', before], ['after', after]]) {
    if (!origin) continue;
    for (const [name, route, ready] of routes) {
      await page.goto(origin + route);
      await expect(page.locator(ready).first()).toBeVisible();
      if (name === 'dismantling') await expect(page.getByLabel('Достовірність каталогу')).toBeVisible();
      await page.getByRole('button', { name: 'День', exact: true }).click();
      await expect(page.getByText('Завантаження…', { exact: true }).first()).not.toBeVisible();
      await screenshot(`${phase}-${name}-1440`);
    }
  }

  async function verifySticky(search, rail) {
    await expect(search).toBeVisible();
    await expect(rail).toBeVisible();
    assert(await page.evaluate(() => document.documentElement.scrollHeight > innerHeight + 120));
    await page.evaluate(() => window.scrollTo(0, 530));
    await expect.poll(async () => (await search.boundingBox())?.y ?? 1000).toBeLessThan(160);
    const searchBox = await search.boundingBox();
    const railBox = await rail.boundingBox();
    assert(searchBox.y >= 0 && railBox.y >= 0 && railBox.y < 160, 'Search and category panel stay in the viewport');
    const dimensions = await rail.evaluate(element => ({
      overflow: getComputedStyle(element).overflowY,
      widths: Array.from(element.querySelectorAll('button:not(.stock-category-expand)'))
        .map(button => Math.round(button.getBoundingClientRect().width)),
    }));
    assert.equal(dimensions.overflow, 'auto');
    assert(Math.max(...dimensions.widths) - Math.min(...dimensions.widths) <= 1, 'Category rows have equal outer widths');
    await page.evaluate(() => window.scrollTo(0, 0));
  }

  await page.goto(after + routes[0][1]);
  const tree = page.getByRole('region', { name: 'Фізичний склад вузлів' });
  const treeRail = tree.getByRole('navigation', { name: 'Категорії запчастин' });
  await verifySticky(tree.getByRole('textbox', { name: 'Пошук у дереві' }), treeRail);
  await expect(tree.getByRole('button', { name: 'Дерево', exact: true })).toHaveAttribute('aria-pressed', 'true');
  const firstCategory = treeRail.locator('.stock-category-root > button[aria-pressed]').first();
  await firstCategory.click();
  await expect(treeRail.locator('.stock-category-children > button').first()).toBeVisible();
  await tree.getByRole('button', { name: 'Список', exact: true }).click();
  await expect(firstCategory).toHaveAttribute('aria-pressed', 'true');
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(tree.getByRole('group', { name: 'Активний фільтр категорій' })).toBeVisible();
  await screenshot('after-dismantling-390');
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.getByRole('button', { name: 'Вказати модифікацію', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Додати дані модифікації', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Закрити вибір', exact: true }).click();

  for (const [name, route, ready] of routes.slice(1)) {
    const inventory = name === 'inventory';
    await page.goto(after + route);
    await expect(page.locator(ready).first()).toBeVisible();
    const input = inventory ? page.getByRole('searchbox', { name: 'Пошук запчастин' })
      : page.getByRole('combobox', { name: 'Пошук запчастин' });
    const rail = page.getByRole('navigation', { name: inventory ? 'Категорії складу' : 'Категорії пошуку' });
    await verifySticky(input, rail);
    await rail.locator('.stock-category-root > button').getByText('Двигун та його системи', { exact: true }).click();
    const child = rail.locator('.stock-category-children').getByRole('button').first();
    await child.click();
    await expect(child).toHaveAttribute('aria-pressed', 'true');
    await input.fill('Фільтр двигуна');
    await input.blur();
    const mode = page.getByRole('group', { name: inventory ? 'Вигляд складу' : 'Вигляд результатів пошуку' });
    for (const [label, value] of [['Картки', 'standard'], ['Детальний вигляд', 'detailed'], ['Список', 'compact']]) {
      await mode.getByRole('button', { name: label, exact: true }).click();
      await expect(page.locator('.inventory-card-browser')).toHaveAttribute('data-view', value);
      await expect(input).toHaveValue('Фільтр двигуна');
      await expect(child).toHaveAttribute('aria-pressed', 'true');
    }
    await expect(page.locator('.stock-pagination')).toContainText('із 26');
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByRole('group', { name: 'Активний фільтр категорій' })).toBeVisible();
    for (const style of ['forest', 'onyx', 'gold']) {
      await pickFamily(page, style);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    }
    await screenshot(`after-${name}-390`);
    await page.setViewportSize({ width: 1440, height: 1000 });
  }
  // The existing Stage 13 source fixture has a confirmed Aster Mobility modification.
  const identity = { kind: 'passenger', manufacturer_id: 840, model_id: 701, source_modification_id: 900 };
  const specification = { manufacturer: 'Aster Mobility', model: '3 (F30)', year: 2015 };
  const sourceQuery = new URLSearchParams({ ...specification, kind: identity.kind,
    manufacturer_id: identity.manufacturer_id, model_id: identity.model_id, modification_id: identity.source_modification_id });
  const graph = await api('/vehicles/vin/source-graph?' + sourceQuery);
  const identified = await api('/vehicles', { ...specification, vin_intake_mode: 'catalogue',
    source_identity: { ...identity, confirmed: true }, catalogue_graph_sha: graph.source_snapshot_sha });
  assert.equal((await api(`/vehicles/${identified.id}/catalogue-refinement`)).identified, true);
  await page.goto(after + '/vehicles?donor=' + identified.id);
  await expect(page.getByLabel('Достовірність каталогу')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Вказати модифікацію', exact: true })).toHaveCount(0);

  assert.deepEqual(errors, []);
  console.log('PASS three workspaces, sticky search and categories, preserved filters, modification entry, desktop and mobile');
} finally {
  await browser.close();
}
