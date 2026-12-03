import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { chromium, expect } from '@playwright/test';

const origin = new URL(process.env.WAREHOUSE_BROWSER_URL ?? 'http://127.0.0.1:5237');
assert.equal(process.env.WAREHOUSE_E2E, '1');
assert.equal(origin.protocol, 'http:');
assert.equal(origin.hostname, '127.0.0.1');
const output = process.env.WAREHOUSE_CONTRACT_SCREENSHOTS ?? '/tmp/carpot-release/catalogue-contract';
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ executablePath: process.env.WAREHOUSE_CHROMIUM_PATH || undefined, args: ['--no-sandbox'] });

try {
  for (const width of [1440, 390]) {
    const context = await browser.newContext({ baseURL: origin.href, viewport: { width, height: width === 390 ? 844 : 1000 } });
    const result = await context.request.post('/api/v1/auth/register', {
      data: { name: 'Warehouse QA', email: `contract-${crypto.randomUUID()}@example.test`, password: 'catalogue-release-local-only' },
    });
    assert.equal(result.status(), 201, await result.text());
    const headers = { 'X-CSRF-Token': (await result.json()).csrf_token, 'X-Warehouse-Client': '5' };
    async function api(path, data) {
      const response = await context.request.fetch('/api/v1' + path, { method: data ? 'POST' : 'GET', headers, data });
      assert(response.ok(), `${path}: ${response.status()} ${await response.text()}`);
      return response.json();
    }
    const vehicle = await api('/vehicles', {
      manufacturer: 'Aster Mobility', model: '3 (F30)', year: 2015, vin_intake_mode: 'catalogue',
      source_identity: { confirmed: true, kind: 'passenger', manufacturer_id: 840, model_id: 701, source_modification_id: 900 },
    });
    const donor = '/vehicles/' + vehicle.id;
    const contract = await api(donor + '/catalogue-contract');
    assert.equal(contract.pinned.contract, 'carpot.catalogue.contract.v1');
    const plan = await api(donor + '/dismantling-v3');
    const item = plan.items.find(row => row.catalogue_contract.oem.length === 0 && row.quantity === null);
    assert(item, 'A catalogue candidate without OEM or quantity is required');
    const buyer = await api('/buyers', { name: 'Покупець QA', phone: '0509998877' });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    async function shot(name) {
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `${name} overflows at width ${width}`);
      await page.screenshot({ path: `${output}/${name}-${width}.png`, animations: 'disabled' });
    }

    await page.goto('/vehicles?donor=' + vehicle.id);
    await expect(page.getByText('Каталог Data Engine · L', { exact: true })).toBeVisible();
    const search = page.getByRole('textbox', { name: 'Пошук у дереві' });
    await search.fill(item.name);
    await page.locator('#assembly-node-' + item.id).click();
    const inspector = page.getByRole('region', { name: 'Картка запчастини' });
    await expect(inspector).toContainText('Кількість: не визначено');
    await shot('01-catalogue');
    await inspector.getByRole('button', { name: 'Підтвердити наявність' }).click();
    const receive = inspector.getByRole('button', { name: 'Додати на склад' });
    await expect(receive).toBeDisabled();
    await inspector.getByRole('button', { name: 'Закрити картку' }).click();
    const row = page.locator('.assembly-node').filter({ has: page.locator('#assembly-node-' + item.id) });
    await row.getByRole('button', { name: /^Збільшити кількість/ }).click();
    await row.getByRole('button', { name: /^Зберегти кількість/ }).click();
    await expect(row.locator('output')).toHaveText('1');
    await page.locator('#assembly-node-' + item.id).click();
    await expect(receive).toBeEnabled();
    await shot('02-physical-receipt');
    await receive.click();
    await expect(row.locator('.assembly-row-stock')).toHaveText('На складі');
    const stock = await api('/parts?vehicle_id=' + vehicle.id);
    assert.equal(stock.total, 1);
    const part = stock.items[0];
    assert.equal(part.quantity, 1);
    assert(!part.oem_number);
    assert.equal(part.catalogue_origin.canonical_type_id, item.catalogue_contract.canonical_type_id);

    await page.goto('/inventory?vehicle_id=' + vehicle.id);
    const card = page.getByRole('article', { name: part.name, exact: true });
    await expect(card).toBeVisible();
    await shot('03-inventory');
    await card.getByRole('button', { name: 'Дії ' + part.name, exact: true }).click();
    await page.getByRole('menuitem', { name: 'Оформити замовлення', exact: true }).click();
    const checkout = page.getByRole('dialog', { name: 'Оформити замовлення' });
    await checkout.getByLabel('Погоджена ціна ' + part.name, { exact: true }).fill('125.50');
    await checkout.getByRole('textbox', { name: 'Телефон покупця', exact: true }).fill(buyer.phone);
    await checkout.getByRole('button', { name: /Покупець QA/ }).click();
    await checkout.getByRole('combobox', { name: 'Дія з замовленням' }).selectOption('sell');
    await checkout.getByRole('checkbox', { name: 'Підтверджую продаж і списання всіх позицій', exact: true }).check();
    await shot('04-checkout');
    const pending = page.waitForResponse(response => response.url().endsWith('/api/v1/orders/checkout') && response.request().method() === 'POST');
    await checkout.getByRole('button', { name: 'Підтвердити продаж', exact: true }).click();
    const sold = await pending;
    assert.equal(sold.status(), 201, await sold.text());
    const order = await sold.json();
    assert.ok(order.sold_at);
    assert.equal(order.lines[0].donor_snapshot.catalogue_origin.content_sha, contract.active);
    assert.equal((await api('/parts/' + part.id)).quantity, 0);
    await expect(page.getByRole('heading', { name: 'Замовлення №' + order.number, exact: true })).toBeVisible();
    await shot('05-sale');

    // The rest of the plan has no quantity: the user states one for the whole group, nothing is filled in silently.
    await page.goto('/vehicles?donor=' + vehicle.id);
    await page.getByRole('checkbox', { name: 'Вибрати всі за поточними фільтрами', exact: true }).check();
    await page.getByRole('button', { name: 'Додати вибрані на склад', exact: true }).click();
    const receipt = page.getByRole('region', { name: 'Керування складом' });
    const reasons = receipt.locator('#receipt-blockers');
    const add = receipt.getByRole('button', { name: /^Додати \d+ деталей на склад$/ });
    await expect(reasons).toContainText('Не вказано фактичну кількість');
    await expect(reasons).toContainText('Не підтверджено фактичну наявність');
    await expect(receipt.getByLabel('Стан для групи')).toHaveValue('used');
    await expect(add).toBeDisabled();
    await receipt.getByLabel('Кількість для групи').fill('1');
    await receipt.getByRole('button', { name: /^Заповнити без кількості/ }).click();
    await expect(reasons).not.toContainText('Не вказано фактичну кількість');
    await expect(add).toBeDisabled();
    await receipt.getByRole('checkbox', { name: /^Підтверджую фактичну наявність/ }).check();
    await expect(reasons).toHaveCount(0);
    await shot('06-group-receipt');
    await add.click();
    await expect(page.getByRole('status').filter({ hasText: 'Додано на склад' })).toBeVisible({ timeout: 120000 });
    const received = await api('/parts?limit=200&vehicle_id=' + vehicle.id);
    assert(received.total > 1, 'The whole selection is received in one operation');
    assert(received.items.filter(row => row.id !== part.id).every(row => row.quantity >= 1 && row.condition === 'used'));

    // The owner removes a vehicle with a finished sale: the garage and stock are cleared, the sale stays.
    await page.keyboard.press('Escape');
    await page.goto('/vehicles');
    const garage = page.locator('.vehicle-delete-actions').first();
    await garage.locator('summary').click();
    await garage.getByRole('button', { name: 'Видалити автомобіль', exact: true }).click();
    const removal = page.getByRole('dialog', { name: 'Видалити автомобіль?' });
    const remove = removal.getByRole('button', { name: 'Все одно видалити', exact: true });
    await expect(removal).toContainText('Завершені продажі (1)');
    await expect(remove).toBeDisabled();
    await removal.getByRole('checkbox', { name: /^Розумію наслідки/ }).check();
    await shot('07-removal');
    await remove.click();
    await expect(removal).toHaveCount(0, { timeout: 60000 });
    assert.equal((await api('/vehicles')).total, 0);
    assert.equal((await api('/parts?limit=1')).total, 0);
    assert.equal((await api('/orders/' + order.id)).sold_at, order.sold_at);
    assert.deepEqual(errors, []);
    await context.close();
    console.log(`PASS contract → receipt → inventory → order at ${width}px`);
  }
} finally {
  await browser.close();
}
