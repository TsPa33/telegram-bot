import assert from 'node:assert/strict';
import { mkdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium, expect } from '@playwright/test';
const pickFamily=async(page,family)=>{await page.locator('[data-theme-picker-trigger]').first().click();await page.getByRole('option',{name:new RegExp({onyx:'Onyx',gold:'Midnight Gold',forest:'Forest Slate'}[family])}).click();};

const url = process.env.WAREHOUSE_INVENTORY_PREVIEW_URL ?? 'http://127.0.0.1:5173/tests/inventory-product-cards/';
const out = resolve(process.env.WAREHOUSE_INVENTORY_SCREENSHOTS ?? 'test-results/inventory-product-cards');
const widths = [320, 390, 430, 768, 1024, 1366, 1920];
const modes = [
  { label: 'Список', id: 'compact', size: 8 },
  { label: 'Картки', id: 'standard', size: 8 },
  { label: 'Детальний вигляд', id: 'detailed', size: 1 },
];
const themes = [
  { value: 'light', id: 'light' },
  { value: 'onyx', id: 'onyx' },
  { value: 'gold', id: 'midnight-gold' },
  { value: 'forest', id: 'forest-slate' },
];

await mkdir(out, { recursive: true });
const browser = await chromium.launch({
  executablePath: process.env.WAREHOUSE_CHROMIUM_PATH || undefined,
  args: ['--no-sandbox'],
});

function watch(page) {
  const errors = [];
  const api = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
  page.on('request', request => {
    if (['fetch', 'xhr'].includes(request.resourceType()) || new URL(request.url()).pathname.startsWith('/api/')) {
      api.push(request.url());
    }
  });
  return () => {
    assert.deepEqual(errors, []);
    assert.deepEqual(api, []);
  };
}

async function viewportChecks(page, width, label) {
  const layout = await page.evaluate(() => {
    const overflowing = [...document.querySelectorAll('.wpc, .wpc-number, .wpc-identification, .wpc-market, .wpc-stock, .wpp-stepper')]
      .filter(node => node.scrollWidth > node.clientWidth + 1)
      .map(node => node.className);
    const overlaps = [...document.querySelectorAll('.wpc')].flatMap(card => {
      const nodes = [...card.querySelectorAll(
        '.wpc-identification, .wpc-numbers, .wpc-market, .wpc-sale, .wpc-stock, .wpc-select, .wpc-identity .wpc-photo, .wpp-more',
      )];
      const boxes = nodes.map(node => ({ name: node.className, box: node.getBoundingClientRect() }));
      return boxes.flatMap((first, index) => boxes.slice(index + 1).filter(({ box }) =>
        Math.min(first.box.right, box.right) - Math.max(first.box.left, box.left) > 1 &&
        Math.min(first.box.bottom, box.bottom) - Math.max(first.box.top, box.top) > 1,
      ).map(second => [first.name, second.name]));
    });
    return { rootWidth: document.documentElement.scrollWidth, overflowing, overlaps };
  });
  assert(layout.rootWidth <= width + 1, `${label}: viewport ${layout.rootWidth} > ${width}`);
  assert.deepEqual(layout.overflowing, [], `${label}: component overflow`);
  assert.deepEqual(layout.overlaps, [], `${label}: overlapping regions`);
}

async function contrastChecks(page) {
  const color = await page.locator('.wpc').first().evaluate(card => {
    const background = getComputedStyle(card).backgroundColor;
    const text = getComputedStyle(card.querySelector('.wpc-name')).color;
    const secondary = getComputedStyle(card.querySelector('.wpc-category')).color;
    return { background, text, secondary };
  });
  function luminance(rgb) {
    const [red, green, blue] = rgb.match(/[\d.]+/g).slice(0, 3).map(value => {
      const channel = Number(value) / 255;
      return channel <= .04045 ? channel / 12.92 : ((channel + .055) / 1.055) ** 2.4;
    });
    return red * .2126 + green * .7152 + blue * .0722;
  }
  for (const swatch of [color.text, color.secondary]) {
    const lightness = [luminance(swatch), luminance(color.background)].sort((a, b) => b - a);
    assert((lightness[0] + .05) / (lightness[1] + .05) >= 4.5, `Low text contrast: ${swatch} on ${color.background}`);
  }
}

async function screenshot(page, name) {
  await page.locator('.wpc-photo img').evaluateAll(images => {
    for (const img of images) img.loading = 'eager';
    return Promise.all(images.map(img => img.decode()));
  });
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: resolve(out, name + '.jpg'), fullPage: true, quality: 87, animations: 'disabled' });
}

async function checkAppearance() {
  const page = await browser.newPage();
  const verify = watch(page);
  await page.goto(url);
  const backgrounds = new Set();

  for (const { id, value } of themes) {
    await page.getByRole('button', { name: value === 'light' ? 'День' : 'Ніч', exact: true }).click();
    if (value !== 'light') await pickFamily(page, value);
    await expect(page.locator('html')).toHaveAttribute('data-theme', value === 'light' ? 'light' : 'dark');
    if (value !== 'light') await expect(page.locator('html')).toHaveAttribute('data-night-style', value);
    backgrounds.add(await page.locator('html').evaluate(node => getComputedStyle(node).backgroundColor));

    for (const width of widths) {
      await page.setViewportSize({ width, height: width <= 430 ? 900 : 980 });
      for (const mode of modes) {
        const label = `${id}/${mode.id}/${width}`;
        const toggle = page.getByRole('button', { name: mode.label, exact: true });
        await toggle.click();
        await expect(toggle).toHaveAttribute('aria-pressed', 'true');
        await expect(page.locator('.wpc-' + mode.id)).toHaveCount(mode.size);
        await viewportChecks(page, width, label);
        await contrastChecks(page);

        if (mode.id === 'compact' && width >= 1366) {
          const height = (await page.locator('.wpc').first().boundingBox()).height;
          assert(height >= 80 && height <= 125, `${label}: desktop row height ${height}px`);
        }
        const isBaseTheme = value === 'light' || value === 'onyx';
        if (isBaseTheme && (width === 1366 || width === 390) || (!isBaseTheme && width === 1366 && mode.id === 'detailed')) {
          await screenshot(page, `${mode.id}-${width === 390 ? 'mobile' : 'desktop'}-${id}`);
        }
      }
    }
  }
  assert.equal(backgrounds.size, themes.length);
  for (const [width, value] of [[1366, 'light'], [390, 'onyx']]) {
    await page.setViewportSize({ width, height: 900 });
    await page.getByRole('button', { name: value === 'light' ? 'День' : 'Ніч', exact: true }).click();
    if (value !== 'light') await pickFamily(page, value);
    if (width === 390) {
      await page.getByRole('combobox', { name: 'Запчастина', exact: true }).selectOption('door');
    } else {
      await page.getByRole('button', { name: /Передні праві двері/ }).click();
    }
    await expect(page.locator('.wpc')).toContainText('Номери не вказано');
    await expect(page.locator('.wpc')).toContainText('Немає перевірених пропозицій');
    await expect(page.locator('.wpc')).toContainText('Встановити ціну');
    await screenshot(page, `detailed-${width === 390 ? 'mobile' : 'desktop'}-${value}-missing`);
  }
  verify();
  await page.close();
  console.log('PASS: 84 viewport, theme and mode combinations; contrast, geometry and 16 screenshots');
}

async function checkInteractions() {
  const context = await browser.newContext({
    viewport: { width: 1366, height: 900 },
    permissions: ['clipboard-read', 'clipboard-write'],
  });
  const page = await context.newPage();
  const verify = watch(page);
  await page.goto(url);
  const card = name => page.getByRole('article', { name, exact: true });
  const generator = card('Генератор');
  const selectedGenerator = generator.getByRole('checkbox');
  await selectedGenerator.check();
  await expect(page.getByText('Вибрано 1', { exact: true })).toBeVisible();

  const search = page.getByRole('searchbox');
  await search.fill('0986049270');
  const status = page.getByRole('combobox', { name: 'Статус наявності' });
  const category = page.getByRole('combobox', { name: 'Категорія', exact: true });
  const sort = page.getByRole('combobox', { name: 'Сортування' });
  await status.selectOption('available');
  await category.selectOption('Електрообладнання');
  await sort.selectOption('stock');
  for (const mode of modes) {
    await page.getByRole('button', { name: mode.label, exact: true }).click();
    await expect(selectedGenerator).toBeChecked();
    await expect(search).toHaveValue('0986049270');
    await expect(status).toHaveValue('available');
    await expect(category).toHaveValue('Електрообладнання');
    await expect(sort).toHaveValue('stock');
  }
  await search.fill('q-no-match');
  await expect(page.getByText('Запчастин не знайдено')).toBeVisible();
  await page.getByRole('button', { name: 'Скинути пошук і фільтри' }).click();
  await page.getByRole('button', { name: 'Наступна сторінка' }).click();
  for (const mode of modes) {
    await page.getByRole('button', { name: mode.label, exact: true }).click();
    await expect(page.getByRole('navigation', { name: 'Сторінки результатів' })).toContainText('2 / 2');
    await expect(page.getByText('Вибрано 1', { exact: true })).toBeVisible();
  }
  await page.getByRole('button', { name: 'Попередня сторінка' }).click();
  await page.getByRole('button', { name: 'Список', exact: true }).click();
  await sort.selectOption('default');

  // Tab reaches actionable controls and Enter opens a native modal.
  await search.focus();
  await page.keyboard.press('Tab');
  await expect(status).toBeFocused();
  await generator.getByRole('button', { name: 'Копіювати OEM 31419584' }).focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe('31419584');

  const quantity = generator.getByRole('button', { name: /Змінити кількість/ });
  await expect(quantity).toContainText('8');
  await generator.getByRole('button', { name: /Додати 1 шт./ }).click();
  await expect(page.getByText('Оновлення залишку…')).toBeVisible();
  await expect(quantity).toContainText('8');
  await expect(quantity).toContainText('9');
  const minus = generator.getByRole('button', { name: /Списати 1 шт./ });
  const dialog = page.getByRole('dialog');
  await minus.focus();
  await page.keyboard.press('Enter');
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(minus).toBeFocused();
  await minus.click();
  await dialog.getByRole('button', { name: 'Підтвердити' }).click();
  await expect(quantity).toContainText('8');

  await quantity.click();
  await expect(dialog.getByLabel('Новий залишок')).toHaveAttribute('min', '2');
  await dialog.getByLabel('Новий залишок').fill('10');
  await dialog.getByRole('button', { name: 'Зберегти' }).click();
  await expect(quantity).toContainText('10');

  const menu = generator.getByRole('button', { name: 'Дії · Генератор' });
  await menu.click();
  await page.getByRole('button', { name: 'Зарезервувати', exact: true }).click();
  await dialog.getByLabel('Кількість для резерву').fill('2');
  await dialog.getByRole('button', { name: 'Зберегти' }).click();
  await expect(generator).toContainText('Резерв 4');

  await menu.click();
  await page.getByRole('button', { name: 'Зняти резерв', exact: true }).click();
  await dialog.getByRole('button', { name: 'Зберегти' }).click();
  await expect(generator).toContainText('Резерв 3');

  const caliper = card('Гальмівний супорт');
  await caliper.getByRole('button', { name: /Змінити ціну/ }).click();
  await dialog.getByLabel('Ціна продажу, UAH').fill('2900.25');
  await dialog.getByRole('button', { name: 'Зберегти' }).click();
  await expect(dialog.getByRole('alert')).toContainText('Спробуйте ще раз');
  await expect(caliper.locator('.wpp-price')).toContainText(/2\s850,00/);
  await dialog.getByRole('button', { name: 'Зберегти' }).click();
  await expect(caliper.locator('.wpp-price')).toContainText(/2\s900,25/);

  const door = page.getByRole('article', { name: /Передні праві двері/ });
  await expect(door.getByRole('img', { name: 'Фото відсутнє' })).toBeVisible();
  await expect(door.getByRole('button', { name: /Списати 1 шт./ })).toBeDisabled();
  await door.getByRole('button', { name: /Встановити ціну/ }).click();
  await dialog.getByLabel('Ціна продажу, UAH').fill('0');
  await dialog.getByRole('button', { name: 'Зберегти' }).click();
  await expect(door.locator('.wpp-price')).toContainText('0,00');

  await menu.click();
  await page.getByRole('button', { name: 'Редагувати', exact: true }).click();
  await dialog.getByLabel('Назва запчастини').fill('Генератор перевірений');
  await dialog.getByRole('button', { name: 'Зберегти' }).click();
  const edited = card('Генератор перевірений');
  await expect(edited).toBeVisible();
  await page.getByRole('button', { name: 'Архівувати вибране' }).click();
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'Підтвердити' }).click();
  await expect(edited).toContainText('Архівовано');
  await expect(edited.getByRole('button', { name: /Змінити ціну/ })).toHaveCount(0);

  await page.getByRole('button', { name: 'Наступна сторінка' }).click();
  await expect(card('Опора пружини')).toContainText(/1\s234\s567,89/);
  await expect(card('Двигун у зборі')).toContainText('Доступ обмежено');
  await expect(card('Двигун у зборі').getByRole('button', { name: /Додати 1 шт./ })).toHaveCount(0);
  await expect(card('Коробка передач')).toContainText('Завантаження…');
  verify();

  await page.getByRole('button', { name: 'Картки', exact: true }).click();
  await page.reload();
  await expect(page.getByRole('button', { name: 'Картки', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(card('Генератор')).toBeVisible();
  verify();
  await context.close();
  console.log('PASS: fixture actions, keyboard, clipboard, missing/zero prices, selection, pagination and mode preferences; no API requests');
}

async function checkStandalone(path) {
  const page = await browser.newPage({ offline: true, viewport: { width: 390, height: 900 } });
  const verify = watch(page);
  const http = [];
  page.on('request', request => { if (/^https?:/.test(request.url())) http.push(request.url()); });
  // Run the delivered bytes in the browser without requiring file:// navigation permissions.
  await page.setContent(await readFile(path, 'utf8'));
  await expect(page.locator('.wpc-compact')).toHaveCount(8);
  await page.locator('.wpc img').first().evaluate(img => img.decode());
  await pickFamily(page, 'onyx');
  await page.getByRole('button', { name: 'Детальний вигляд', exact: true }).click();
  await expect(page.locator('.wpc-detailed')).toContainText('Генератор');
  await page.getByRole('button', { name: /Додати 1 шт./ }).click();
  await expect(page.locator('.wpp-stepper-value')).toContainText('9');
  verify();
  assert.deepEqual(http, []);
  await page.close();
  console.log('PASS: standalone HTML with images, theme and actions, network offline');
}

try {
  await checkAppearance();
  await checkInteractions();
  if (process.argv[2]) await checkStandalone(process.argv[2]);
} finally {
  await browser.close();
}
