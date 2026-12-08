import { chromium, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
const pickFamily=async(page,family)=>{await page.locator('[data-theme-picker-trigger]').first().click();await page.getByRole('option',{name:new RegExp({onyx:'Onyx',gold:'Midnight Gold',forest:'Forest Slate'}[family])}).click();};

const origin = new URL(process.env.WAREHOUSE_STOCK_ORIGIN ?? 'http://127.0.0.1:5223');
if (process.env.WAREHOUSE_E2E !== '1' || origin.protocol !== 'http:' || origin.hostname !== '127.0.0.1') {
  throw new Error('Run only with WAREHOUSE_E2E=1 and a loopback server connected to a dedicated Warehouse test DB');
}

const out = resolve(process.env.WAREHOUSE_STOCK_SCREENSHOTS ?? 'test-results/stock-product-cards');
await mkdir(out, { recursive: true });
const browser = await chromium.launch({
  executablePath: process.env.WAREHOUSE_CHROMIUM_PATH || undefined,
  args: ['--no-sandbox'],
});
const modes = [['Список', 'compact'], ['Картки', 'standard'], ['Детальний вигляд', 'detailed']];
const widths = [320, 390, 430, 768, 1024, 1366, 1920];
const themes = ['light', 'onyx', 'gold', 'forest'];
const password = 'local-stock-test-password';
const photo = await readFile(new URL('./inventory-product-cards/assets/alternator.webp', import.meta.url));

async function request(context, path, options = {}) {
  return context.request.fetch(new URL('/api/v1' + path, origin).href, options);
}

async function body(context, path, options) {
  const response = await request(context, path, options);
  assert(response.ok(), `${path} ${response.status()}: ${await response.text()}`);
  return response.json();
}

async function fixture(context) {
  const register = await body(context, '/auth/register', {
    method: 'POST', data: { name: 'Синтетичний склад', email: `stock-${crypto.randomUUID()}@example.test`, password },
  });
  const headers = { 'X-CSRF-Token': register.csrf_token, 'X-Warehouse-Client': '5' };
  const post = (path, data) => body(context, path, { method: 'POST', headers, data });
  const v = await post('/vehicles', { manufacturer: 'Volvo', model: 'XC90', generation: 'II', year: 2018 });
  const secondVehicle = await post('/vehicles', { manufacturer: 'Toyota', model: 'Camry', year: 2020 });
  await post('/categories/import', {
    source: 'stock-card-e2e',
    nodes: [
      { key: 'electronics', name: 'Електрика', kind: 'category' },
      { key: 'generators', parent_key: 'electronics', name: 'Генератори', kind: 'subcategory' },
      { key: 'body', name: 'Кузов', kind: 'category' },
    ],
  });
  const categoryRows = (await body(context, '/categories')).items;
  const electrical = categoryRows.find(row => row.name === 'Електрика').id;
  const generators = categoryRows.find(row => row.name === 'Генератори').id;
  const bodyCategory = categoryRows.find(row => row.name === 'Кузов').id;
  const create = data => post('/parts', { condition: 'used', currency: 'UAH', vehicle_id: v.id, ...data });
  const receive = (part, quantity) => post('/parts/' + part.id + '/operations', {
    type: 'receipt', quantity, reason: 'Stock card fixture', request_key: crypto.randomUUID(),
  });

  for (let i = 0; i < 26; ++i) {
    await create({
      name: 'Позиція ' + String(i).padStart(2, '0'), category_id: electrical,
      oem_number: 'QA-OEM-' + i, article_number: 'QA-ART-' + i, location: 'Historical shelf ' + i,
    });
  }
  const door = await create({
    name: 'Передні праві двері в зборі з шумоізоляцією та проводкою склопідіймача',
    category_id: bodyCategory, vehicle_id: secondVehicle.id,
  });
  const starter = await create({ name: 'Стартер', category_id: electrical, article_number: 'QA-STARTER', selling_price: '0' });
  const part = await create({
    name: 'Генератор', category_id: electrical, subcategory_id: generators, oem_number: '31419584',
    article_number: 'QA-ALTERNATOR', location: 'Сектор A · Стелаж 04', selling_price: '4850.25',
    description: 'Перевірено на стенді.', availability: 'present',
  });
  await receive(starter, 1);
  await receive(part, 3);
  const buyer = await post('/buyers', { name: 'Покупець QA', phone: '0505558877' });
  return { part, door, starter, v, secondVehicle, bodyCategory, buyer, post };
}

function assertGeometry(page, width) {
  return page.evaluate(() => {
    const visible = [...document.querySelectorAll('.wpc')].filter(row => row.getClientRects().length);
    const overflowing = visible.flatMap(row => [...row.querySelectorAll(
      '.wpc-identity,.wpc-numbers,.wpc-market,.wpc-sale,.wpc-stock,.inventory-quantity',
    )].filter(region => region.scrollWidth > region.clientWidth + 2).map(region => region.className));
    return { root: document.documentElement.scrollWidth, overflowing };
  }).then(({ root, overflowing }) => {
    assert(root <= width + 1, `Viewport ${width} overflows to ${root}`);
    assert.deepEqual(overflowing, [], `Card content overflows at ${width}`);
  });
}

try {
  const owner = await browser.newContext({ viewport: { width: 1366, height: 960 }, colorScheme: 'light', acceptDownloads: true });
  const { part, door, starter, v, secondVehicle, bodyCategory, buyer, post } = await fixture(owner);
  const getPart = id => body(owner, '/parts/' + id, { headers: { 'X-Warehouse-Client': '5' } });
  const page = await owner.newPage();
  const errors = [], reads = [], writes = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', req => {
    const url = new URL(req.url());
    if (!url.pathname.startsWith('/api/v1/')) return;
    const entry = { method: req.method(), path: url.pathname, search: url.search, data: req.headers()['content-type']?.includes('application/json') ? req.postDataJSON() : undefined };
    if (req.method() === 'GET' || url.pathname.endsWith('/pricing/guidance')) reads.push(entry);
    else writes.push(entry);
  });
  const table = page.getByRole('region', { name: 'Таблиця складських запчастин' });
  const layout = table.locator('.inventory-card-browser');
  const cards = table.getByRole('article');
  const card = name => table.getByRole('article', { name, exact: true });
  const gen = card(part.name);
  const qty = row => row.getByRole('button', { name: /^Змінити кількість/ });
  const menu = row => row.getByRole('button', { name: /^Дії / });
  const stock = row => row.locator('.wpc-stock');
  const dialog = page.getByRole('dialog');
  const search = page.getByRole('searchbox', { name: 'Пошук запчастин', exact: true });
  const quick = page.locator('.stock-quick-actions');
  const sort = table.getByRole('combobox', { name: 'Сортування на сторінці' });
  const stockOnly = page.getByLabel('Тільки в наявності', { exact: true });
  const pageLabel = table.locator('.stock-pagination');
  const selectPage = table.getByRole('button', { name: 'Вибрати сторінку' });
  const mode = async (label, id) => {
    const button = table.getByRole('button', { name: label, exact: true });
    await button.click();
    await expect(button).toHaveAttribute('aria-pressed', 'true');
    await expect(layout).toHaveAttribute('data-view', id);
  };
  const close = target => target.getByRole('button', { name: 'Закрити', exact: true }).click();
  const selectStockAction = async (row, name) => {
    await menu(row).click();
    await page.getByRole('menuitem', { name: 'Складські операції' }).click();
    await page.getByRole('menuitem', { name, exact: true }).click();
    await expect(dialog).toBeVisible();
  };

  await page.goto(new URL('/inventory', origin).href);
  await expect(layout).toHaveAttribute('data-view', 'compact');
  await expect(cards).toHaveCount(2);
  await expect(gen.getByRole('link', { name: /Volvo XC90/ })).toHaveAttribute('href', '/vehicles?donor=' + v.id);
  await expect(gen).toContainText('Генератори');
  await expect(gen).toContainText('Сектор A');
  await expect(gen.locator('.wpc-market')).toContainText('Немає перевірених пропозицій');
  await expect(card(starter.name).locator('.wpc-sale')).toContainText('0,00');

  const operations = '/api/v1/parts/' + part.id + '/operations';
  await page.route('**' + operations, async route => {
    // Commit through the test server and simulate a lost response at the browser.
    const response = await route.fetch();
    assert(response.ok());
    await route.abort();
  }, { times: 1 });
  await gen.getByRole('button', { name: /^Додати 1 шт/ }).click();
  await expect(stock(gen).getByRole('alert')).toBeVisible();
  await expect(qty(gen)).toContainText('3 шт.');
  await gen.getByRole('button', { name: 'Повторити збережений запит' }).click();
  await expect(qty(gen)).toContainText('4 шт.');
  const receipts = writes.filter(entry => entry.path === operations && entry.data?.type === 'receipt');
  assert.equal(receipts.length, 2);
  assert.equal(receipts[0].data.request_key, receipts[1].data.request_key);
  assert.equal((await getPart(part.id)).quantity, 4);
  await gen.getByRole('button', { name: /^Списати 1 шт/ }).click();
  await expect(qty(gen)).toContainText('4 шт.');
  await gen.getByLabel('Причина зменшення залишку').selectOption('other');
  await gen.getByLabel('Причина зміни залишку').fill('Синтетичне списання');
  await mode('Картки', 'standard');
  await expect(gen.getByLabel('Причина зміни залишку')).toHaveValue('Синтетичне списання');
  await gen.getByRole('button', { name: 'Зберегти', exact: true }).click();
  await expect(qty(gen)).toContainText('3 шт.');

  await mode('Детальний вигляд', 'detailed');
  await expect(gen.locator('.wpc-specs')).toContainText('Перевірено на стенді.');
  await qty(gen).click();
  await gen.getByLabel('Новий залишок').fill('5');
  await gen.getByLabel('Причина зміни залишку').fill('Синтетичне коригування');
  await gen.getByRole('button', { name: 'Зберегти', exact: true }).click();
  await expect(qty(gen)).toContainText('5 шт.');
  await selectStockAction(gen, 'Зарезервувати');
  await dialog.getByLabel('Кількість', { exact: true }).fill('2');
  await dialog.getByRole('button', { name: 'Підтвердити', exact: true }).click();
  await expect(stock(gen)).toContainText('Резерв 2');
  await expect(stock(gen)).toContainText('Вільно 3');
  await selectStockAction(gen, 'Зняти резерв');
  await dialog.getByRole('button', { name: 'Підтвердити', exact: true }).click();
  await expect(stock(gen)).toContainText('Резерв 1');

  // Nothing can be typed before the current price is loaded: its arrival would replace what was typed.
  const price = page.getByRole('dialog', { name: 'Ціна запчастини' });
  const ownPrice = price.getByLabel('Моя ціна', { exact: true });
  const openPrice = () => gen.getByRole('button', { name: 'Змінити ціну · ' + part.name }).click();
  const contextUrl = url => url.pathname === '/api/v1/parts/' + part.id + '/price-context';
  await page.evaluate(() => {
    window.priceInputAtMount = [];
    let last = null;
    new MutationObserver(() => {
      const input = document.querySelector('dialog input[aria-label="Моя ціна"]');
      if (input && input !== last) window.priceInputAtMount.push(input.disabled);
      last = input;
    }).observe(document.body, { childList: true, subtree: true });
  });
  let release;
  const held = new Promise(done => { release = done; });
  await page.route(contextUrl, async route => { await held; await route.continue(); });
  await openPrice();
  await expect(ownPrice).toBeDisabled();
  await expect(price.getByLabel('Валюта моєї ціни')).toBeDisabled();
  await expect(price.getByRole('button', { name: 'Зберегти мою ціну', exact: true })).toBeDisabled();
  assert.deepEqual(await page.evaluate(() => window.priceInputAtMount), [true], 'the price input is locked from its first appearance');
  release();
  await expect(ownPrice).toBeEnabled();
  await expect(ownPrice).toHaveValue('4850.25');
  await page.unroute(contextUrl);
  await price.getByRole('button', { name: 'Закрити', exact: true }).click();

  // A failed load keeps the price locked; reading it again unlocks it with the value of the server.
  await page.route(contextUrl, route => route.abort());
  await openPrice();
  await expect(price.getByRole('alert')).toBeVisible();
  await expect(ownPrice).toBeDisabled();
  await page.unroute(contextUrl);
  await price.getByRole('button', { name: 'Перечитати поточну ціну', exact: true }).click();
  await expect(ownPrice).toBeEnabled();
  await expect(ownPrice).toHaveValue('4850.25');
  await price.getByLabel('Моя ціна', { exact: true }).fill('5900.50');
  await price.getByRole('button', { name: 'Зберегти мою ціну', exact: true }).click();
  await expect(price).not.toBeVisible();
  await expect(gen.locator('.wpc-sale')).toContainText(/5\s900,50/);
  assert.equal(Number((await getPart(part.id)).selling_price), 5900.5);

  await mode('Картки', 'standard');
  const starterRow = card(starter.name);
  await menu(starterRow).click();
  await page.getByRole('menuitem', { name: 'Редагувати дані' }).click();
  const editor = page.getByRole('dialog', { name: 'Картка запчастини', exact: true });
  await editor.getByLabel(/^Назва запчастини/).fill('Стартер перевірений');
  await editor.getByRole('button', { name: 'Зберегти', exact: true }).click();
  await expect(editor).not.toBeVisible();
  assert.equal((await getPart(starter.id)).name, 'Стартер перевірений');
  await close(page.getByRole('dialog', { name: 'Стартер перевірений', exact: true }));
  await mode('Детальний вигляд', 'detailed');
  await gen.getByRole('button', { name: part.name, exact: true }).click();
  await expect(page.getByRole('region', { name: 'Картка запчастини', exact: true })).toBeVisible();
  await close(page.getByRole('dialog', { name: part.name, exact: true }));
  await menu(gen).click();
  await page.getByRole('menuitem', { name: 'Швидкий перегляд і фото' }).click();
  const preview = page.locator('#search-part-preview');
  await expect(preview).toBeVisible();
  const revision = page.waitForResponse(response => response.url().includes('/parts/' + part.id + '/photos')
    && response.request().method() === 'POST');
  await preview.locator('input[type=file]').setInputFiles({ name: 'part.webp', mimeType: 'image/webp', buffer: photo });
  assert.equal((await revision).status(), 201);
  await expect(preview.locator('.ui12-photo-stage img')).toBeVisible();
  await preview.getByRole('button', { name: 'Закрити швидкий перегляд' }).click();
  await expect(gen.locator('.wpc-photo img')).toBeVisible();

  // The current page, selection, sort and query are owned outside the presentation.
  await mode('Список', 'compact');
  await stockOnly.uncheck();
  await expect(cards).toHaveCount(25);
  await expect(pageLabel).toContainText('1–25 із 29');
  await selectPage.click();
  await expect(quick.locator('summary')).toContainText('25');
  await table.getByRole('button', { name: 'Наступна', exact: true }).click();
  await expect(cards).toHaveCount(4);
  await expect(pageLabel).toContainText('26–29 із 29');
  await expect(quick.locator('summary')).toContainText('25');
  await sort.selectOption('name');
  await mode('Картки', 'standard');
  await mode('Детальний вигляд', 'detailed');
  await expect(pageLabel).toContainText('26–29 із 29');
  await expect(sort).toHaveValue('name');
  await expect(quick.locator('summary')).toContainText('25');
  await selectPage.click();
  await expect(quick.locator('summary')).toContainText('29');
  await quick.locator('summary').click();
  await quick.getByRole('button', { name: 'Змінити категорію', exact: true }).click();
  await expect(dialog).toContainText('1 із 29');
  await dialog.getByRole('button', { name: 'Пропустити позицію' }).click();
  await expect(dialog).toContainText('2 із 29');
  await close(dialog);
  await quick.getByRole('button', { name: 'Зняти вибір' }).click();
  await mode('Список', 'compact');
  for (const [size, count] of [['50', 29], ['100', 29], ['25', 25]]) {
    await table.getByLabel('Позицій на сторінці').selectOption(size);
    await expect(cards).toHaveCount(count);
  }
  await page.getByLabel('Стан запчастини', { exact: true }).selectOption('new');
  await expect(cards).toHaveCount(0);
  await page.getByLabel('Стан запчастини', { exact: true }).selectOption('');

  const filters = page.getByRole('region', { name: 'Фільтри складу' });
  await filters.getByText('Ще фільтри', { exact: true }).click();
  await filters.getByLabel('Автомобіль пошуку').selectOption(secondVehicle.id);
  await expect(card(door.name)).toBeVisible();
  await expect(cards).toHaveCount(1);
  await filters.getByLabel('Автомобіль пошуку').selectOption('');
  const categories = page.getByRole('navigation', { name: 'Категорії складу' });
  const categoryToggle = page.locator('.inventory-category-control summary');
  if (!(await categories.isVisible())) await categoryToggle.click();
  await categories.getByRole('button', { name: /^Кузов/ }).first().click();
  await expect(card(door.name)).toBeVisible();
  await expect(cards).toHaveCount(1);
  assert(reads.some(entry => new URLSearchParams(entry.search).get('category_id') === bodyCategory));
  await categories.getByRole('button', { name: /^Усі запчастини/ }).click();
  await categoryToggle.click();

  for (const [query, name] of [['QA-ART-4', 'Позиція 04'], ['QA-OEM-4', 'Позиція 04'], [part.name, part.name]]) {
    await search.fill(query);
    await expect(cards).toHaveCount(1);
    await expect(card(name)).toBeVisible();
  }
  await expect(gen.locator('.wpc-photo img')).toBeVisible();
  await expect(gen.locator('.wpc-market')).toContainText('Немає перевірених пропозицій');
  await gen.getByRole('checkbox').check();
  const beforeModes = [reads.length, writes.length];
  for (const [label, id] of modes) {
    await mode(label, id);
    await expect(gen.getByRole('checkbox')).toBeChecked();
    await expect(search).toHaveValue(part.name);
    await expect(sort).toHaveValue('name');
  }
  await page.waitForTimeout(250); // Allow debounced price reads to surface.
  assert.deepEqual([reads.slice(beforeModes[0]), writes.slice(beforeModes[1])], [[], []], 'Warm mode switches cause no API requests');

  await mode('Список', 'compact');
  await search.fill('QA-OEM-4');
  const testRow = card('Позиція 04');
  await testRow.getByRole('checkbox').check();
  await expect(gen).toHaveCount(0);
  // Cross-filter selection stays selected; clear it explicitly before editing one record.
  await quick.getByRole('button', { name: 'Зняти вибір' }).click();
  await testRow.getByRole('checkbox').check();
  await quick.getByRole('button', { name: 'Призначити OEM / артикул' }).click();
  await expect(dialog).toContainText('1 із 1');
  await dialog.getByLabel('OEM-номер', { exact: true }).fill('QA-VERIFIED-4');
  await dialog.getByRole('button', { name: 'Зберегти', exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await search.fill('QA-VERIFIED-4');
  await expect(testRow).toContainText('QA-VERIFIED-4');
  await quick.getByRole('button', { name: 'Архівувати', exact: true }).click();
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText('Нове місце зберігання')).toHaveCount(0);
  await close(dialog);
  const exported = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Експорт', exact: true }).click();
  const download = await exported;
  assert.equal(download.suggestedFilename(), 'carpot-stock.csv');
  const csv = await readFile(await download.path(), 'utf8');
  assert(csv.includes('QA-VERIFIED-4') && csv.includes('UAH') && !csv.includes('Historical shelf'));
  const edited = (await body(owner, '/parts?q=QA-VERIFIED-4')).items[0];
  assert.equal(edited.location, 'Historical shelf 4');
  await quick.getByRole('button', { name: 'Архівувати', exact: true }).click();
  await dialog.getByRole('combobox', { name: /^Операція/ }).selectOption('archive');
  await dialog.getByLabel(/^Причина/).fill('Синтетична архівація');
  await dialog.getByRole('button', { name: 'Зберегти', exact: true }).click();
  await expect(testRow).toHaveCount(0);
  assert.equal((await getPart(edited.id)).archived, true);

  // Review all themes/modes in the production shell with fixture records from the real API.
  await search.fill('');
  await expect(cards).toHaveCount(25);
  await page.setViewportSize({ width: 320, height: 940 });
  await expect(quick).toHaveAttribute('open', '');
  for (const [label, id] of modes) {
    await mode(label, id);
    await assertGeometry(page, 320);
  }
  await quick.locator('summary').click();
  await filters.getByText('Ще фільтри', { exact: true }).click();
  const dismissal = page.getByRole('button', { name: 'Закрити повідомлення' });
  if (await dismissal.isVisible()) await dismissal.click();
  for (const theme of themes) {
    await page.setViewportSize({ width: 1366, height: 960 });
    if (theme === 'light') {
      await page.getByRole('button', { name: 'День', exact: true }).click();
    } else {
      await page.getByRole('button', { name: 'Ніч', exact: true }).click();
      await pickFamily(page, theme);
      await expect(page.locator('html')).toHaveAttribute('data-night-style', theme);
    }
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme === 'light' ? 'light' : 'dark');
    for (const width of widths) {
      await page.setViewportSize({ width, height: width < 600 ? 940 : 960 });
      for (const [label, id] of modes) {
        await mode(label, id);
        await expect(cards).toHaveCount(id === 'detailed' ? 1 : 25);
        await assertGeometry(page, width);
        if ([390, 1366].includes(width)) {
          // Open the same photographed part for all detailed screenshots.
          if (id === 'detailed') {
            const picker = table.getByRole('combobox', { name: 'Запчастина для детального перегляду' });
            if (width === 390) await picker.selectOption(part.id);
            else await table.getByRole('complementary', { name: 'Запчастини на сторінці' })
              .getByRole('button', { name: new RegExp(part.name) }).click();
          }
          await table.locator('.inventory-card-toolbar').evaluate(toolbar => {
            if (innerWidth < 600) toolbar.scrollIntoView({ block: 'start' });
            else window.scrollTo(0, 0);
          });
          await page.screenshot({ path: resolve(out, `${id}-${theme}-${width}.jpg`), quality: 88, animations: 'disabled' });
        }
      }
    }
  }
  await page.setViewportSize({ width: 1366, height: 960 });
  await page.reload();
  await expect(layout).toHaveAttribute('data-view', 'detailed');

  await search.fill(part.name);
  await expect(gen).toBeVisible();
  await menu(gen).click();
  await page.getByRole('menuitem', { name: 'Оформити замовлення' }).click();
  const sale = page.getByRole('dialog', { name: 'Оформити замовлення', exact: true });
  await sale.getByRole('textbox', { name: 'Телефон покупця' }).fill(buyer.phone);
  await sale.getByRole('button', { name: /Покупець QA/ }).click();
  await sale.getByRole('combobox', { name: 'Дія з замовленням' }).selectOption('sell');
  await sale.getByRole('checkbox', { name: /Підтверджую продаж і списання/ }).check();
  await sale.getByRole('button', { name: 'Підтвердити продаж', exact: true }).click();
  await expect(sale).not.toBeVisible();
  const sold = await getPart(part.id);
  assert.equal(sold.quantity, 4);
  assert.equal(sold.reserved_quantity, 1);

  const worker = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const email = `stock-reader-${crypto.randomUUID()}@example.test`;
  await post('/team', { name: 'Перегляд складу', email, password, permissions: ['inventory.view'] });
  const login = data => body(worker, '/auth/login', { method: 'POST', data });
  const reader = await login({ email, password });
  const nextPassword = password + '-updated';
  await body(worker, '/auth/password', {
    method: 'POST', headers: { 'X-CSRF-Token': reader.csrf_token },
    data: { current_password: password, password: nextPassword },
  });
  const loggedIn = await login({ email, password: nextPassword });
  const readerPage = await worker.newPage();
  readerPage.on('pageerror', error => errors.push(error.message));
  await readerPage.goto(new URL('/inventory', origin).href);
  for (const [label, id] of modes) {
    const toggle = readerPage.getByRole('button', { name: label, exact: true });
    await toggle.click();
    await expect(readerPage.locator('.inventory-card-browser')).toHaveAttribute('data-view', id);
    const readerCard = readerPage.getByRole('article', { name: part.name, exact: true });
    await expect(readerCard).toBeVisible();
    await expect(readerCard.getByRole('button', { name: /^Додати 1 шт/ })).toBeDisabled();
    await expect(readerCard.getByRole('checkbox')).toHaveCount(0);
    await expect(readerCard.getByRole('button', { name: /^Змінити ціну/ })).toHaveCount(0);
    await expect(readerCard.locator('.wpc-market')).toContainText('Доступ обмежено');
    await menu(readerCard).click();
    await expect(readerPage.getByRole('menuitem', { name: 'Архівувати' })).toHaveCount(0);
    await readerPage.keyboard.press('Escape');
  }
  const denied = await request(worker, '/parts/' + part.id + '/operations', {
    method: 'POST', headers: { 'X-CSRF-Token': loggedIn.csrf_token },
    data: { type: 'receipt', quantity: 1, reason: 'Denied test', request_key: crypto.randomUUID() },
  });
  assert.equal(denied.status(), 403);
  assert.equal((await getPart(part.id)).quantity, 4);
  assert(reads.some(entry => new URLSearchParams(entry.search).get('limit') === '25'));
  assert(writes.every(entry => !entry.path.includes('/plan-parts/') && !entry.path.endsWith('/market-reference')));
  assert.deepEqual(errors, []);
  await writeFile(resolve(out, 'results.json'), JSON.stringify({
    viewThemeWidth: modes.length * themes.length * widths.length, screenshotCount: modes.length * themes.length * 2,
    realStockOperations: true, persistedPrices: true, photoUpload: true, salesCheckout: true,
    serverPagination: true, queryAndModeState: true, bulkSelection: true, readerPermission: true,
    idempotentReceiptRetry: true, modeSwitchReads: 0, externalCatalogueWrites: 0, browserErrors: errors,
  }, null, 2) + '\n');
  console.log('PASS inventory product card integration across 84 combinations with real warehouse handlers');
} finally {
  await browser.close();
}
