import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium, expect } from '@playwright/test';
const pickFamily=async(page,family)=>{await page.locator('[data-theme-picker-trigger]').first().click();await page.getByRole('option',{name:new RegExp({onyx:'Onyx',gold:'Midnight Gold',forest:'Forest Slate'}[family])}).click();};

const origin = new URL(process.env.WAREHOUSE_STOCK_ORIGIN ?? 'http://127.0.0.1:5236');
assert(process.env.WAREHOUSE_E2E === '1' && origin.protocol === 'http:' && origin.hostname === '127.0.0.1');
const output = resolve(process.env.WAREHOUSE_STOCK_SCREENSHOTS ?? '/tmp/carpot-warehouse', 'category-navigation');
await mkdir(output, { recursive: true });

const browser = await chromium.launch({
  executablePath: process.env.WAREHOUSE_CHROMIUM_PATH || undefined,
  args: ['--no-sandbox'],
});

try {
  const context = await browser.newContext({ baseURL: origin.href, viewport: { width: 1440, height: 1000 } });
  const signup = await context.request.post('/api/v1/auth/register', { data: {
    name: 'Склад для перевірки категорій',
    email: `category-qa-${crypto.randomUUID()}@example.test`,
    password: 'local-inventory-category-test',
  } });
  assert.equal(signup.status(), 201, await signup.text());
  const headers = { 'X-CSRF-Token': (await signup.json()).csrf_token, 'X-Warehouse-Client': '5' };
  async function api(path, data) {
    const response = await context.request.fetch('/api/v1' + path, { headers, data, method: data ? 'POST' : 'GET' });
    assert(response.ok(), `${path}: ${response.status()} ${await response.text()}`);
    return response.json();
  }
  const volvo = await api('/vehicles', { manufacturer: 'Volvo', model: 'XC90 II', year: 2016 });
  const skoda = await api('/vehicles', { manufacturer: 'Škoda', model: 'Octavia', year: 2017 });
  const emptyCategory = 'Комплекти прокладок і кріплення головки блока циліндрів';
  await api('/categories/import', { source: 'inventory-category-fixture', nodes: [
    { key: 'engine', name: 'Двигун та його системи', kind: 'category' },
    { key: 'details', parent_key: 'engine', name: 'Деталі двигуна', kind: 'subcategory' },
    { key: 'engine-alias', name: 'Двигун', kind: 'category' },
    { key: 'cooling', parent_key: 'engine-alias', name: 'Охолодження', kind: 'subcategory' },
    { key: 'empty', parent_key: 'engine', name: emptyCategory, kind: 'subcategory' },
    { key: 'custom', name: 'Деталі власника', kind: 'category' },
    { key: 'unknown', name: 'Потребує уточнення', kind: 'category' },
    { key: 'unknown-child', parent_key: 'unknown', name: 'Потребує уточнення', kind: 'subcategory' },
  ] });
  const ids = Object.fromEntries((await api('/categories')).items.map(row => [row.external_key, row.id]));
  async function seed({ name, category_id, subcategory_id, donor = volvo.id, condition = 'used', receive = true }) {
    const part = await api('/parts', { name, category_id, subcategory_id, vehicle_id: donor, condition });
    if (receive) {
      await api(`/parts/${part.id}/operations`, {
        type: 'receipt', quantity: 1, reason: 'Isolated category acceptance fixture', request_key: crypto.randomUUID(),
      });
    }
  }
  const detail = { category_id: ids.engine, subcategory_id: ids.details };
  for (let start = 0; start < 314; start += 12) {
    await Promise.all(Array.from({ length: Math.min(12, 314 - start) }, (_, offset) =>
      seed({ ...detail, name: `Ущільнення двигуна ${String(start + offset + 1).padStart(3, '0')}` })));
  }
  await seed({ ...detail, name: 'Комплект прокладок блока двигуна' });
  await seed({ ...detail, name: 'Комплект болтів головки блока циліндрів' });
  await seed({ ...detail, name: 'Прокладка головки блока циліндрів', condition: 'new' });
  await seed({ name: 'Патрубок охолодження', category_id: ids['engine-alias'], subcategory_id: ids.cooling });
  await seed({ name: 'Деталь власника', category_id: ids.custom });
  await seed({ name: 'Стара складська позиція', category_id: ids.unknown, subcategory_id: ids['unknown-child'] });
  await seed({ ...detail, name: 'Деталь іншого донора', donor: skoda.id });
  await seed({ ...detail, name: 'Позиція без залишку', receive: false });

  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const inventory = page.getByRole('region', { name: 'Таблиця складських запчастин' });
  const nav = page.getByRole('navigation', { name: 'Категорії складу' });
  const panelButton = page.locator('.inventory-category-control summary');
  const label = name => nav.getByRole('button', { name });
  const total = inventory.locator('.stock-pagination [role=status]');
  const count = (name, value) => expect(label(name).locator('.stock-category-count')).toHaveText(String(value));
  async function screenshot(name) {
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'Viewport overflow');
    await page.screenshot({ path: resolve(output, name + '.png'), animations: 'disabled' });
  }
  await page.goto('/inventory');
  await expect(nav).toBeVisible();
  await count(/^Усі запчастини/, 321);
  await count(/^Двигун та його системи/, 319);
  await count(/^Деталі власника/, 1);
  await count(/^Без класифікації/, 1);

  await page.getByText('Ще фільтри', { exact: true }).click();
  await page.getByLabel('Автомобіль пошуку').selectOption(volvo.id);
  await count(/^Усі запчастини/, 320);
  await count(/^Двигун та його системи/, 318);
  await page.getByText('Ще фільтри', { exact: true }).click();
  await label(/^Двигун та його системи/).click();
  await count(/^Деталі двигуна/, 317);
  await count(/^Охолодження/, 1);
  await label(/^Деталі двигуна/).click();
  await expect(total).toHaveText('1–25 із 317');
  await expect(inventory.getByRole('article', { name: 'Прокладка головки блока циліндрів' })).toContainText(
    'Двигун та його системи / Деталі двигуна');
  await screenshot('desktop-list');
  for (const [name, view, file] of [
    ['Картки', 'standard', 'desktop-cards'],
    ['Детальний вигляд', 'detailed', 'desktop-details'],
  ]) {
    await inventory.getByRole('button', { name, exact: true }).click();
    await expect(inventory.locator('.inventory-card-browser')).toHaveAttribute('data-view', view);
    await expect(label(/^Деталі двигуна/)).toHaveAttribute('aria-pressed', 'true');
    await expect(total).toHaveText('1–25 із 317');
    await screenshot(file);
  }

  await page.getByRole('combobox', { name: 'Стан запчастини' }).selectOption('new');
  await expect(total).toHaveText('1–1 із 1');
  await count(/^Двигун та його системи/, 1);
  await count(/^Деталі двигуна/, 1);
  await expect(label(/^Без класифікації/)).toHaveCount(0); // an empty category is not shown
  await page.getByRole('combobox', { name: 'Стан запчастини' }).selectOption('');
  await page.getByLabel('Тільки в наявності').uncheck();
  await expect(total).toHaveText('1–25 із 318');
  await count(/^Деталі двигуна/, 318);
  await inventory.getByRole('button', { name: 'Список', exact: true }).click();
  await inventory.getByLabel('Позицій на сторінці').selectOption('100');
  const next = inventory.getByRole('button', { name: 'Наступна', exact: true });
  for (let step = 1; step <= 3; step++) {
    await next.click();
    await expect(total).toContainText(`${step * 100 + 1}–`);
  }
  await expect(total).toHaveText('301–318 із 318');
  await count(/^Деталі двигуна/, 318);

  await page.setViewportSize({ width: 390, height: 844 });
  const activeFilter = page.getByRole('group', { name: 'Активний фільтр категорій' });
  const activeCount = activeFilter.locator('.stock-category-count');
  await expect(panelButton).toBeVisible();
  await expect(nav).toBeHidden();
  await expect(activeFilter).toContainText('Двигун та його системи / Деталі двигуна');
  await expect(activeCount).toHaveText('318');
  await screenshot('mobile-selected');
  await panelButton.click();
  await expect(activeFilter).toBeHidden();
  await expect(label(/^Деталі двигуна/)).toHaveAttribute('aria-pressed', 'true');
  await screenshot('mobile-categories');
  await label(/^Без класифікації/).click();
  await panelButton.click();
  await expect(total).toHaveText('1–1 із 1');
  const legacy = inventory.getByRole('article', { name: 'Стара складська позиція' });
  await expect(legacy.locator('.wpc-category')).toContainText('Без класифікації');
  await expect(legacy).not.toContainText('Потребує уточнення');
  await expect(activeFilter).toContainText('Без класифікації');
  await expect(activeCount).toHaveText('1');
  await screenshot('mobile-unclassified');
  await panelButton.click();
  await expect(nav.getByRole('button', { name: new RegExp('^' + emptyCategory) })).toHaveCount(0);
  await panelButton.click();
  // The selected category stays visible when the other filters leave nothing in it.
  await page.getByRole('combobox', { name: 'Стан запчастини' }).selectOption('new');
  await expect(activeFilter).toContainText('Без класифікації');
  await expect(activeCount).toHaveText('0');
  await expect(total).toHaveText('0 позицій');
  await expect(inventory.getByText('Нічого не знайдено')).toBeVisible();
  await page.getByRole('button', { name: 'День', exact: true }).click();
  await screenshot('mobile-empty-light');
  for (const theme of ['forest', 'onyx', 'gold']) {
    await pickFamily(page, theme);
    await expect(activeFilter).toContainText('Без класифікації');
    await expect(activeCount).toHaveText('0');
    await screenshot('mobile-empty-' + theme);
  }
  await page.getByRole('combobox', { name: 'Стан запчастини' }).selectOption('');
  await activeFilter.getByRole('button', { name: 'Скинути фільтр категорій' }).click();
  await expect(activeFilter).toBeHidden();
  await expect(nav).toBeHidden();
  await expect(panelButton).toBeFocused();
  await expect(total).toHaveText('1–100 із 321');
  assert.deepEqual(errors, []);
  console.log('PASS full-stock category filters, 321 active positions, 318 filtered positions spanning four pages, three views, desktop and mobile');
  await context.close();
} finally {
  await browser.close();
}
