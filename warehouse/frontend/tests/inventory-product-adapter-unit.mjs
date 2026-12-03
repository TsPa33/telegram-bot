import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { createServer } from 'vite';

const vite = await createServer({
  configFile: false, cacheDir: 'node_modules/.vite-stock-adapter', appType: 'custom',
  optimizeDeps: { noDiscovery: true, include: [] }, server: { middlewareMode: true, hmr: false },
});
after(() => vite.close());
const { presentStockProduct, presentStockMarket } = await vite.ssrLoadModule('/src/components/inventory/inventoryProduct.ts');

test('stock card keeps current catalogue fields and accepts only supplied data', () => {
  const part = {
    id: 'test-part', name: 'Тестова деталь', oem_number: 'O-1',
    oem_options: ['O-1', 'O-2', 'O-2'], oem_provenance: { physical_number_confirmed_by_user: false },
    article_number: 'A-1', article_brand: 'Виробник', article_provenance: { physical_number_confirmed_by_user: false },
    condition: 'used', quantity: 2, reserved_quantity: 2, available_quantity: 0, selling_price: '0.00',
    currency: 'USD', physical_location_kind: 'on_shelf', location: 'A-1',
  };
  const vehicle = { id: 'test-donor', manufacturer: 'Тест', model: 'Модель', generation: 'II', year: 2018, number: 12 };
  const product = presentStockProduct(part, vehicle, { name: 'Электрика' }, { name: 'Генератори' }, { state: 'missing' });
  assert.equal(product.category, 'Електрика');
  assert.equal(product.subcategory, 'Генератори');
  assert.equal(product.donor.href, '/vehicles?donor=test-donor');
  assert.equal(product.donor.number, '12');
  assert.deepEqual(product.numbers, [
    { kind: 'oem', value: 'O-1', provenanceLabel: 'Каталожне посилання' },
    { kind: 'oem', value: 'O-2', provenanceLabel: 'Каталожне посилання' },
    { kind: 'article', value: 'A-1', manufacturer: 'Виробник', provenanceLabel: 'Каталожний' },
  ]);
  assert.deepEqual(product.sale, { amount: '0.00', currency: 'USD' });
  assert.equal(product.stock.kind, 'reserved');
  assert.equal(product.stock.available, 0);
  assert.equal(product.stock.location, 'На полиці · A-1');

  const sparse = { id: 'sparse', name: 'Без фото', quantity: 0, reserved_quantity: 0, available_quantity: 0, selling_price: null };
  const empty = presentStockProduct(sparse, undefined, undefined, undefined, { state: 'missing' });
  assert.deepEqual(empty.numbers, []);
  assert.equal(empty.donor, undefined);
  assert.equal(empty.category, undefined);
  assert.equal(empty.stock.location, undefined);
  assert.equal(empty.stock.kind, 'empty');
  assert.equal(empty.sale, null);
});

test('market adapter forwards an existing verified cohort and omits source metadata', () => {
  const usd = { level: 'A', currency: 'USD', median: '30.75', minimum: '20.00', maximum: '42.50', offer_count: 6, observed_at: '2026-11-27T12:00:00Z', examples: [{ source: 'provider' }] };
  const guidance = { level: 'A', cohorts: [{ ...usd, currency: 'UAH' }, { ...usd, level: 'B' }, usd] };
  assert.deepEqual(presentStockMarket('USD', guidance, '', true, false), {
    state: 'verified', currency: 'USD', recommended: '30.75', range: ['20.00', '42.50'],
    offerCount: 6, updatedAt: '2026-11-27T12:00:00Z',
  });
  assert.deepEqual(presentStockMarket('UAH', { ...guidance, level: 'B' }, '', true, false), { state: 'missing' });
  assert.deepEqual(presentStockMarket('UAH', undefined, '', true, true), { state: 'loading' });
  assert.deepEqual(presentStockMarket('UAH', undefined, '', true, false), { state: 'missing' });
  assert.deepEqual(presentStockMarket('UAH', guidance, 'failure', true, false), { state: 'error' });
  assert.deepEqual(presentStockMarket('UAH', guidance, '', false, false), { state: 'restricted' });
});

test('market adapter shows the reference of the price engine', () => {
  const reference = { status: 'recommended', currency: 'UAH', recommended: '2300.00', minimum: '2000.00', maximum: '2500.00', offer_count: 3, confidence: 'medium', observed_to: '2026-11-29' };
  const show = changes => presentStockMarket('UAH', { level: 'A', cohorts: [], reference: { ...reference, ...changes } }, '', true, false);
  const shown = { state: 'verified', currency: 'UAH', recommended: '2300.00', range: ['2000.00', '2500.00'], offerCount: 3, updatedAt: '2026-11-29', note: undefined };
  assert.deepEqual(show({}), shown);
  assert.deepEqual(show({ status: 'limited', offer_count: 1 }), { ...shown, range: undefined, offerCount: 1, note: 'Мало пропозицій' });
  assert.equal(show({ confidence: 'low' }).note, 'Достовірність низька');
  assert.deepEqual(show({ status: 'preparing', recommended: null }), { state: 'loading' });
  assert.deepEqual(show({ status: 'none', recommended: null }), { state: 'missing' });
});
