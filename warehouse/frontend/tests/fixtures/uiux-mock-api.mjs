// Synthetic, local-only API responses for UI/UX visual checks (UX-001..003).
// No backend, no database, no provider calls: every /api/v1 request is answered here.
// Data is clearly synthetic; it never mirrors a real workspace.
const vehicle = {id: 'veh-demo-51', manufacturer: 'VOLVO', model: 'XC90 II', generation: 'II', year: 2016, number: 51,
  vin: null, status: 'dismantling', registered_parts: 3, stock_positions: 3, engine: '2.0 D', fuel_type: 'Дизель',
  transmission: 'Автомат', acquisition_date: '2026-01-01', archived: false};
const vehicle2 = {...vehicle, id: 'veh-demo-52', manufacturer: 'BMW', model: '3 Series F30', generation: 'F30', year: 2015, number: 52,
  engine: '2.0 i', fuel_type: 'Бензин', registered_parts: 1, stock_positions: 1};
const svg = (label) => 'data:image/svg+xml;utf8,' + encodeURIComponent(
  `<svg xmlns="http://www.w3.org/2000/svg" width="240" height="180" viewBox="0 0 240 180"><rect width="240" height="180" fill="#fff"/>` +
  `<g fill="none" stroke="#333" stroke-width="2"><rect x="40" y="40" width="70" height="100" rx="6"/><path d="M110 60h60l20 30-20 30h-60"/><circle cx="160" cy="90" r="10"/></g>` +
  `<text x="18" y="30" font-family="Arial" font-size="16" fill="#333">${label}</text></svg>`);
const base = {quantity: 1, reserved_quantity: 0, available_quantity: 1, currency: 'USD', condition: 'used', archived: false,
  assortment_enabled: true, vehicle_id: vehicle.id, vehicle, manufacturer: vehicle.manufacturer, model: vehicle.model,
  year: vehicle.year, vehicle_number: vehicle.number, selling_price: null, location: null, created_at: '2026-11-20T10:00:00Z',
  updated_at: '2026-11-27T10:00:00Z'};
export const parts = [
  {...base, id: 'part-demo-1', name: 'Дефлектор повітря радіатора · Повітряний канал 3', oem_number: '31353799',
    category_id: 'body', category_name: 'Кузов та зовнішні деталі', subcategory_name: 'Кузов', photo_url: svg('29'), image_url: svg('29'),
    price_reference: {state: 'available', approximate: true, amount: '45.00', currency: 'USD', offer_count: 1, confidence: 'low', observed_at: '2026-10-27'}},
  {...base, id: 'part-demo-2', name: 'Ковпачок колісного болта · Захисний ковпачок 2', oem_number: null,
    category_id: 'sus', category_name: 'Підвіска та ходова частина', subcategory_name: 'Кріплення'},
  {...base, id: 'part-demo-3', name: 'Перепускна заслінка нагнітача', oem_number: '31459842', quantity: 3, reserved_quantity: 1, available_quantity: 2,
    selling_price: '1850.00', currency: 'UAH', category_id: 'eng', category_name: 'Двигун та його системи', subcategory_name: 'Наддув', photo_url: svg('53 56'), image_url: svg('53 56')},
  {...base, id: 'part-demo-4', name: 'Блок керування системою комфорту та доступу без ключа з розширеною діагностикою (дуже довга назва для перевірки переносу)',
    oem_number: '31343202', quantity: 0, reserved_quantity: 0, available_quantity: 0, selling_price: '128450.00', currency: 'UAH',
    vehicle_id: vehicle2.id, vehicle: vehicle2, manufacturer: vehicle2.manufacturer, model: vehicle2.model, year: vehicle2.year, vehicle_number: 52,
    category_id: 'el', category_name: 'Електрика та електроніка', subcategory_name: 'Блоки керування', condition: 'used'},
];
const guidance = {
  'part-demo-1': {status: 'ready', label: 'Мало пропозицій', recommended: '45.00', minimum: '45.00', maximum: '45.00', currency: 'USD', offer_count: 1,
    confidence: 'low', observed_to: '2026-10-27', notes: ['Синтетична оцінка для візуальної перевірки.']},
  'part-demo-3': {status: 'ready', label: 'Мало пропозицій', recommended: '50.00', minimum: '45.00', maximum: '55.00', currency: 'USD', offer_count: 2,
    confidence: 'low', observed_to: '2026-11-29', notes: ['Синтетична оцінка для візуальної перевірки.']},
};
export const user = {id: 'user-demo', name: 'Синтетичний Власник', email: 'demo@example.test', role: 'DIRECTOR',
  workspace_name: 'Демо-склад', workspace_account_id: 'user-demo', permissions: [], must_change_password: false,
  catalogue_platform_admin: false, crm_url: null};
const categories = [
  ['eng', 'Двигун та його системи'], ['trn', 'Трансмісія та привід'], ['sus', 'Підвіска та ходова частина'], ['str', 'Кермове управління'],
  ['brk', 'Гальмівна система'], ['body', 'Кузов та зовнішні деталі'], ['int', 'Салон та інтер\'єр'], ['el', 'Електрика та електроніка'],
  ['lgt', 'Освітлення'], ['clm', 'Кліматична система'], ['saf', 'Системи безпеки'],
].map(([id, name], i) => ({id, name, kind: 'category', sort_order: i, parent_id: null, archived: false, subcategories: []}));

export function answer(url, method) {
  const u = new URL(url); const p = u.pathname.replace(/^\/api\/v1/, '');
  if (p === '/auth/me') return user;
  // Read-only lookups that use POST in the real API (market guidance). Nothing is written.
  if (p === '/pricing/guidance' && method === 'POST') return {items: parts.map(x => ({part_id: x.id, reference: guidance[x.id] || {recommended: null, status: 'ready'}}))};
  if (method !== 'GET') return {status: 403, body: {detail: 'Синтетичний режим: зміни даних заборонені'}};
  if (p === '/parts' || p === '/smart-search/parts' || p === '/inventory/parts' || p === '/inventory') {
    if (u.searchParams.get('scenario') === 'empty') return {items: [], total: 0};
    return {items: parts, total: parts.length, category_facets: []};
  }
  if (/^\/parts\/[^/]+\/photos$/.test(p)) { const x = parts.find(y => y.id === p.split('/')[2]); return x?.photo_url ? [{id: x.id + '-ph', url: x.photo_url}] : []; }
  if (p === '/parts-reference') return {};
  if (p === '/categories') return {items: categories, total: categories.length};
  if (/^\/parts\/[^/]+$/.test(p)) return parts.find(x => x.id === p.split('/')[2]) || parts[0];
  if (p === '/vehicles') return {items: [vehicle, vehicle2], total: 2};
  if (/^\/vehicles\/[^/]+$/.test(p)) return vehicle;
  if (p.includes('categor')) return {items: categories, total: categories.length, categories};
  if (p === '/workshop/readiness') return {status: 'ready', contract_version: 7, required_revision: 'd86f21a90b34',
    database_revisions: ['d86f21a90b34'], features: ['actual_quick_sale_price', 'ledger_sales_projection', 'notes_compare_and_set', 'inspection_patch']};
  if (p === '/billing/referrals/status') return {enabled: false};
  if (p === '/smart-search/readiness') return {ready: false};
  return null;
}
