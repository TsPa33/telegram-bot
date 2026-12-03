import { labels, physicalLocation, type Row } from '../../api';
import { catalogueLabelUk } from '../../catalogueLabels';
import { inventoryStockKind } from '../../inventoryPresentation';
import { oemOptions } from '../../OemField';
import type { InventoryProduct, MarketReference, PartNumber } from './ProductCard';

export function presentStockProduct(
  part: Row, vehicle: Row | undefined, category: Row | undefined, subcategory: Row | undefined,
  market: MarketReference,
): InventoryProduct {
  const numbers: PartNumber[] = [];
  if (part.oem_number) {
    numbers.push({
      kind: 'oem', value: part.oem_number,
      provenanceLabel: part.oem_provenance?.physical_number_confirmed_by_user === false ? 'Каталожне посилання' : undefined,
    });
  }
  for (const value of oemOptions(part)) {
    if (value !== part.oem_number) numbers.push({ kind: 'oem', value, provenanceLabel: 'Каталожне посилання' });
  }
  if (part.article_number) {
    numbers.push({
      kind: 'article', value: part.article_number, manufacturer: part.article_brand || undefined,
      provenanceLabel: part.article_provenance?.physical_number_confirmed_by_user === false ? 'Каталожний' : undefined,
    });
  }
  const characteristics = [
    { label: 'Стан', value: labels[part.condition] },
    { label: 'Фізична перевірка', value: labels[part.availability] },
    { label: 'Колір', value: part.color_name },
    { label: 'Код фарби', value: part.paint_code },
    { label: 'Серійний номер', value: part.serial_number },
  ].filter(({ value }) => Boolean(value));
  const donorName = vehicle && [vehicle.manufacturer, vehicle.model].filter(Boolean).join(' ');
  return {
    id: part.id,
    name: part.name,
    donor: donorName ? {
      name: donorName, generation: vehicle?.generation || undefined, year: vehicle?.year?.toString(),
      number: vehicle?.number?.toString(), href: vehicle?.id ? '/vehicles?donor=' + encodeURIComponent(vehicle.id) : undefined,
    } : undefined,
    category: category?.name ? catalogueLabelUk(category.name)
      : part.inventory_category?.category_id === null ? 'Без класифікації' : undefined,
    subcategory: subcategory?.name ? catalogueLabelUk(subcategory.name) : undefined,
    condition: labels[part.condition],
    numbers,
    market,
    sale: part.selling_price === null ? null
      : part.selling_price != null && part.currency ? { amount: part.selling_price, currency: part.currency } : undefined,
    stock: {
      kind: inventoryStockKind(part),
      quantity: part.quantity,
      reserved: part.reserved_quantity,
      available: part.assortment_enabled === false ? 0 : part.available_quantity,
      location: part.location || part.physical_location_kind === 'on_vehicle' || part.physical_location_kind === 'on_shelf'
        ? physicalLocation(part) : undefined,
      needsVerification: part.quantity_basis === 'assumed',
    },
    characteristics,
    description: part.description || undefined,
  };
}

export function presentStockMarket(
  currency: string | undefined, guidance: Row | undefined, error: string, enabled: boolean, loading: boolean,
): MarketReference {
  if (!enabled) return { state: 'restricted' };
  if (error) return { state: 'error' };
  if (loading) return { state: 'loading' };
  const reference = guidance?.reference;
  if (reference) {
    if (reference.status === 'preparing') return { state: 'loading' };
    if (reference.recommended == null) return { state: 'missing' };
    return {
      state: 'verified',
      currency: reference.currency,
      recommended: reference.recommended,
      range: reference.offer_count > 1 ? [reference.minimum, reference.maximum] : undefined,
      offerCount: reference.offer_count,
      updatedAt: reference.observed_to,
      note: reference.status === 'limited' ? 'Мало пропозицій' : reference.confidence === 'low' ? 'Достовірність низька' : undefined,
    };
  }
  if (guidance?.level !== 'A') return { state: 'missing' };
  const verified: Row[] = (guidance.cohorts ?? []).filter((cohort: Row) => cohort.level === 'A' && cohort.currency);
  const best = verified.find(cohort => cohort.currency === currency) ?? verified[0];
  if (!best) return { state: 'missing' };
  return {
    state: 'verified',
    currency: best.currency,
    recommended: best.median,
    range: best.minimum != null && best.maximum != null ? [best.minimum, best.maximum] : undefined,
    offerCount: best.offer_count,
    updatedAt: best.observed_at,
  };
}
