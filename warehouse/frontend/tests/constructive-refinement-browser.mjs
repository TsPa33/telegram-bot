// Constructive catalogue on a real Warehouse: certainty labels, optional refinement, no forced questionnaire.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { chromium, expect } from '@playwright/test';

const origin = new URL(process.env.WAREHOUSE_BROWSER_URL ?? 'http://127.0.0.1:5238');
assert.equal(process.env.WAREHOUSE_E2E, '1');
assert.equal(origin.hostname, '127.0.0.1');
const output = process.env.WAREHOUSE_CONSTRUCTIVE_SCREENSHOTS ?? '/tmp/carpot-release/constructive';
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ executablePath: process.env.WAREHOUSE_CHROMIUM_PATH || undefined, args: ['--no-sandbox'] });

try {
  for (const width of [1440, 390]) {
    const context = await browser.newContext({ baseURL: origin.href, viewport: { width, height: width === 390 ? 844 : 1000 } });
    const registered = await context.request.post('/api/v1/auth/register', {
      data: { name: 'Warehouse QA', email: `constructive-${crypto.randomUUID()}@example.test`, password: 'catalogue-release-local-only' },
    });
    assert.equal(registered.status(), 201, await registered.text());
    const headers = { 'X-CSRF-Token': (await registered.json()).csrf_token, 'X-Warehouse-Client': '5' };
    const created = await context.request.post('/api/v1/vehicles', { headers, data: {
      vin_intake_mode: 'manual', manufacturer: 'Test', model: 'Universal', year: 2012, fuel_type: 'Diesel', transmission: 'Manual',
      drive_type: 'FWD', construction: { kind: 'passenger', body: 'hatch', side_doors: 4 } } });
    assert.equal(created.status(), 201, await created.text());
    const vehicle = await created.json();
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    async function shot(name) {
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `${name} overflows at width ${width}`);
      await page.screenshot({ path: `${output}/${name}-${width}.png`, animations: 'disabled' });
    }
    await page.goto('/vehicles?donor=' + vehicle.id);
    const summary = page.getByLabel('Достовірність каталогу');
    await expect(summary).toContainText('підтверджено джерелом 0 · визначено за конструкцією');
    await expect(page.locator('.certainty-badge.is-constructive').first()).toBeVisible();
    await shot('01-plan');
    const before = await summary.textContent();
    await page.getByText('Уточнити комплектацію (необов’язково)', { exact: true }).click();
    await page.getByLabel('Знайти деталь, якої немає у плані').fill('фаркоп');
    const group = page.getByRole('group', { name: 'Фаркоп', exact: true });
    await group.getByRole('combobox').selectOption('true');
    await shot('02-refinement');
    await page.getByRole('button', { name: 'Оновити план', exact: true }).click();
    await expect(page.getByText(/^План оновлено: додано [1-9]/)).toBeVisible();
    await expect(summary).not.toHaveText(before);
    const search = page.getByRole('textbox', { name: 'Пошук у дереві' });
    await search.fill('Фаркоп');
    await expect(page.getByRole('button', { name: 'Фаркоп', exact: true })).toBeVisible();
    await shot('03-refined');
    await page.getByLabel('Уточнені характеристики').getByRole('button', { name: 'Скасувати' }).click();
    await expect(summary).toHaveText(before);
    // A part the catalogue cannot prove stays in the common plan with a visible label.
    const linked = await context.request.post('/api/v1/vehicles', { headers, data: {
      manufacturer: 'Aster Mobility', model: '3 (F30)', year: 2015, vin_intake_mode: 'catalogue',
      source_identity: { confirmed: true, kind: 'passenger', manufacturer_id: 840, model_id: 701, source_modification_id: 900 } } });
    assert.equal(linked.status(), 201, await linked.text());
    await page.goto('/vehicles?donor=' + (await linked.json()).id);
    await expect(summary).toContainText('не визначено 1');
    await page.getByRole('textbox', { name: 'Пошук у дереві' }).fill('Кришка сервісного отвору');
    const row = page.locator('.assembly-node').filter({ hasText: 'Кришка сервісного отвору' });
    await expect(row.locator('.certainty-badge.is-undetermined')).toHaveText('Не визначено');
    await expect(row.locator('.certainty-badge.is-undetermined')).toBeVisible();
    await row.scrollIntoViewIfNeeded();
    await shot('04-undetermined');
    assert.deepEqual(errors, []);
    await context.close();
    console.log(`PASS optional refinement at ${width}px`);
  }
} finally {
  await browser.close();
}
