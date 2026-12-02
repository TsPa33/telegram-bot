import { labels, type Row } from '../../src/api';
import { inventoryStockKind } from '../../src/inventoryPresentation';
import { priceKind } from '../../src/partsPresentation';
import type { InventoryProduct, MarketReference, PartNumber } from '../../src/components/inventory/ProductCard';

type DemoPart = Row & {
  id: string;
  name: string;
  quantity: number;
  reserved_quantity: number;
  available_quantity: number;
  selling_price?: string | null;
  currency: 'UAH' | 'USD';
  archived: boolean;
  assortment_enabled: boolean;
};

export type Scenario = {
  part: DemoPart;
  vehicle: Row;
  category: Row;
  subcategory?: Row;
  photo?: string;
  guidance?: Row;
  marketState?: 'loading' | 'error' | 'restricted';
  references?: PartNumber[];
  canEdit?: boolean;
  simulateRetry?: boolean;
};

const photos = {
  alternator: new URL('./assets/alternator.webp', import.meta.url).href,
  starter: new URL('./assets/starter.webp', import.meta.url).href,
  control: new URL('./assets/control.webp', import.meta.url).href,
  headlight: new URL('./assets/headlight.webp', import.meta.url).href,
  caliper: new URL('./assets/caliper.webp', import.meta.url).href,
  compressor: new URL('./assets/compressor.webp', import.meta.url).href,
};

const volvo = { manufacturer: 'Volvo', model: 'XC90', generation: 'II', year: 2018, number: 'D-0248' };
const daf = { manufacturer: 'DAF', model: 'XF 105', year: 2012, number: 'D-0193' };
const bmw = { manufacturer: 'BMW', model: '3 Series', generation: 'F30', year: 2016, number: 'D-0231' };
const vw = { manufacturer: 'Volkswagen', model: 'Golf', generation: 'VII', year: 2017, number: 'D-0206' };
const audi = { manufacturer: 'Audi', model: 'A6', generation: 'C7', year: 2015, number: 'D-0214' };
const toyota = { manufacturer: 'Toyota', model: 'Camry', generation: 'XV70', year: 2020, number: 'D-0252' };

function verified(median: string, minimum: string, maximum: string, offer_count: number): Row {
  return {
    level: 'A',
    cohorts: [{ level: 'A', currency: 'UAH', minimum, maximum, median, offer_count, observed_at: '2026-11-27T12:00:00Z' }],
  };
}

function scenario(
  id: string,
  name: string,
  vehicle: Row,
  category: string,
  subcategory: string,
  fields: Partial<DemoPart>,
  options: Omit<Partial<Scenario>, 'part' | 'vehicle' | 'category' | 'subcategory'> = {},
): Scenario {
  const part: DemoPart = {
    id, name, quantity: 1, reserved_quantity: 0, available_quantity: 1,
    selling_price: null, currency: 'UAH', condition: 'used', archived: false, assortment_enabled: true, ...fields,
  };
  part.available_quantity = part.quantity - part.reserved_quantity;
  return { part, vehicle, category: { name: category }, subcategory: { name: subcategory }, ...options };
}

export const scenarios = [
  scenario('alternator', 'Генератор', volvo, 'Електрообладнання', 'Генератори', {
    quantity: 8, reserved_quantity: 2, selling_price: '4850', oem_number: '31419584',
    article_number: '0986049270', article_brand: 'Bosch', article_provenance: 'catalogue',
    location: 'Сектор A · Стелаж 04', description: 'Після перевірки на стенді. Роз’єми та шків без пошкоджень.',
    availability: 'present', serial_number: 'ДЕМО-EL-184',
  }, {
    photo: photos.alternator,
    guidance: verified('5120', '4600', '5650', 12),
    references: [{ kind: 'oem', value: '36012623', provenanceLabel: 'Каталожне посилання' }],
  }),
  scenario('starter', 'Стартер', daf, 'Електрообладнання', 'Стартери', {
    quantity: 3, selling_price: '6400', oem_number: '1690215', location: 'Сектор B · Стелаж 02',
  }, { photo: photos.starter, guidance: verified('6150', '5800', '6900', 6) }),
  scenario('control', 'Блок керування двигуном', bmw, 'Електрообладнання', 'Блоки керування', {
    quantity: 2, reserved_quantity: 2, selling_price: '9200', article_number: '0281030261',
    article_brand: 'Bosch', article_provenance: 'catalogue', location: 'Сектор E · Комірка 11',
  }, { photo: photos.control }),
  scenario('door', 'Передні праві двері в зборі з шумоізоляцією та проводкою склопідіймача', vw, 'Кузов', 'Двері', {
    quantity: 0, physical_location_kind: 'on_vehicle',
  }),
  scenario('mirror', 'Ліве дзеркало заднього виду', audi, 'Кузов', 'Дзеркала', {
    quantity: 4, selling_price: '0', oem_number: '4G1857410AA', location: 'Сектор C · Полиця 3',
  }),
  scenario('headlight', 'Передня ліва фара LED', volvo, 'Оптика', 'Передні фари', {
    quantity: 2, selling_price: '18500', oem_number: '31420269', location: 'Сектор C · Полиця 1',
  }, { photo: photos.headlight, guidance: verified('17800', '16000', '19900', 9) }),
  scenario('caliper', 'Гальмівний супорт', bmw, 'Гальмівна система', 'Супорти', {
    quantity: 5, selling_price: '2850', article_number: '34-11-6-853-849-RF-XL-REV-00001', condition: 'refurbished',
  }, { photo: photos.caliper, simulateRetry: true }),
  scenario('compressor', 'Компресор кондиціонера', toyota, 'Кліматична система', 'Компресори', {
    quantity: 6, oem_number: '8831006780', selling_price: '6400',
  }, { photo: photos.compressor, marketState: 'error' }),
  scenario('spring', 'Опора пружини', vw, 'Підвіска', 'Опори', {
    quantity: 123456, article_number: '5Q0412331D', article_brand: 'Демонстраційний виробник',
    selling_price: '1234567.89', location: 'Сектор H · Стелаж 17',
  }),
  scenario('engine', 'Двигун у зборі', toyota, 'Двигун', 'Двигуни у зборі', {
    quantity: 1, quantity_basis: 'assumed', selling_price: undefined, oem_number: '1900036B40',
  }, { canEdit: false, marketState: 'restricted' }),
  scenario('gearbox', 'Коробка передач', daf, 'Трансмісія', 'Коробки передач', {
    quantity: 1, selling_price: null, currency: 'USD',
  }, { marketState: 'loading' }),
];

function market(scenario: Scenario): MarketReference {
  if (scenario.marketState) return { state: scenario.marketState };
  if (priceKind(scenario.guidance) === 'recommended') {
    const cohorts: Row[] = scenario.guidance?.cohorts ?? [];
    const exact = cohorts.filter(cohort => cohort.level === 'A');
    const cohort = exact.find(cohort => cohort.currency === scenario.part.currency) ?? exact[0];
    if (cohort) {
      return {
        state: 'verified',
        currency: cohort.currency,
        recommended: cohort.median,
        range: cohort.minimum != null && cohort.maximum != null ? [cohort.minimum, cohort.maximum] : undefined,
        offerCount: cohort.offer_count,
        updatedAt: cohort.observed_at,
      };
    }
  }
  return { state: 'missing' };
}

export function present(scenario: Scenario): InventoryProduct {
  const { part, vehicle, category, subcategory, references = [], photo } = scenario;
  const numbers: PartNumber[] = [];
  if (part.oem_number) numbers.push({ kind: 'oem', value: part.oem_number });
  if (part.article_number) numbers.push({
    kind: 'article', value: part.article_number, manufacturer: part.article_brand,
    provenanceLabel: part.article_provenance ? 'Каталожний' : undefined,
  });
  const condition = labels[part.condition];
  const characteristics = [
    { label: 'Стан', value: condition },
    { label: 'Серійний номер', value: part.serial_number },
    { label: 'Фізична перевірка', value: part.availability === 'present' ? 'Підтверджено наявність' : undefined },
  ].filter(({ value }) => Boolean(value));

  return {
    id: part.id,
    name: part.name,
    photo,
    category: category.name,
    subcategory: subcategory?.name,
    donor: {
      name: [vehicle.manufacturer, vehicle.model].filter(Boolean).join(' '),
      generation: vehicle.generation,
      year: String(vehicle.year),
      number: vehicle.number,
    },
    condition,
    numbers: [...numbers, ...references],
    market: market(scenario),
    sale: part.selling_price == null ? part.selling_price : { amount: part.selling_price, currency: part.currency },
    stock: {
      kind: inventoryStockKind(part),
      quantity: part.quantity,
      reserved: part.reserved_quantity,
      available: part.assortment_enabled ? part.available_quantity : 0,
      location: part.location || (part.physical_location_kind === 'on_vehicle' ? 'На автомобілі' : undefined),
      needsVerification: part.quantity_basis === 'assumed',
    },
    characteristics,
    description: part.description,
  };
}
