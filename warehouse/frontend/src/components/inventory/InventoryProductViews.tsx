import { useMemo, useState, type ReactNode } from 'react';
import { ChevronRight, LayoutGrid, List, PanelRight, Pencil } from 'lucide-react';
import { money, type Row } from '../../api';
import InventoryQuantity from '../../InventoryQuantity';
import type { useMarketPrices } from '../../MarketPricing';
import { storedPriceReferenceEnabled } from '../../marketReferenceEnabled';
import PriceLookupButton from '../../PriceLookupButton';
import { PriceReferenceRow } from '../../PriceReferenceWorkspace';
import SearchPartPhoto, { type ReadPartPhotos } from '../../SearchPartPhoto';
import { ProductCard, type InventoryView } from './ProductCard';
import { presentStockProduct, presentStockMarket } from './inventoryProduct';
import './inventory-product-views.css';

const modes = [
  { value: 'compact', label: 'Список', Icon: List },
  { value: 'standard', label: 'Картки', Icon: LayoutGrid },
  { value: 'detailed', label: 'Детальний вигляд', Icon: PanelRight },
] as const;

const collator = new Intl.Collator('uk-UA');

type Props = {
  preferenceKey: string;
  rows: Row[];
  vehicles: Row[];
  categories: Row[];
  market: ReturnType<typeof useMarketPrices>;
  canReadMarket: boolean;
  canEditPrice: boolean;
  priceLookup?: boolean;
  canSelect: boolean;
  selected: string[];
  previewId: string;
  photoRevisions: Record<string, number>;
  readPhotos?: ReadPartPhotos;
  modeLabel?: string;
  compactResults?: ReactNode;
  identityNote?: (part: Row) => ReactNode;
  pricePresentation?: (part: Row, donor?: Row) => { editor: ReactNode; footer: ReactNode; market?: ReactNode };
  onSelect: (ids: string[], checked: boolean) => void;
  onOpen: (part: Row) => void;
  onPreview: (id: string) => void;
  onPrice: (part: Row) => void;
  onSaved: (part: Row) => void;
  actions: (part: Row) => ReactNode;
};

function readView(key: string): InventoryView {
  try {
    const value = localStorage.getItem(key);
    if (value === 'standard' || value === 'detailed') return value;
  } catch {
    // The view can still be changed for the current visit.
  }
  return 'compact';
}

export default function InventoryProductViews({
  preferenceKey, rows, vehicles, categories, market, canReadMarket, canEditPrice,
  canSelect, selected, previewId, photoRevisions, readPhotos, onSelect,
  onOpen, onPreview, onPrice, onSaved, actions,
  priceLookup, modeLabel = 'Вигляд складу', compactResults, identityNote, pricePresentation,
}: Props) {
  const [view, setView] = useState(() => readView(preferenceKey));
  const [sort, setSort] = useState('warehouse');
  const [activeId, setActiveId] = useState('');
  const vehicleById = useMemo(() => new Map(vehicles.map(vehicle => [vehicle.id, vehicle])), [vehicles]);
  const categoryById = useMemo(() => new Map(categories.map(category => [category.id, category])), [categories]);
  const selectedIds = useMemo(() => new Set(selected), [selected]);
  const displayed = useMemo(() => {
    if (sort === 'name') return [...rows].sort((a, b) => collator.compare(a.name, b.name));
    if (sort === 'quantity') return [...rows].sort((a, b) => b.quantity - a.quantity);
    return rows;
  }, [rows, sort]);
  const active = displayed.some(row => row.id === activeId) ? activeId : displayed[0]?.id;
  const customCompact = view === 'compact' && compactResults !== undefined;
  const detailed = view === 'detailed' && displayed.length > 0;
  const showMarket = storedPriceReferenceEnabled && canReadMarket;

  function chooseView(value: InventoryView) {
    setView(value);
    try {
      localStorage.setItem(preferenceKey, value);
    } catch {
      // The current view remains available even if persistence is disabled.
    }
  }

  function photo(row: Row) {
    return <SearchPartPhoto id={row.id} name={row.name} revision={photoRevisions[row.id] || 0} card readPhotos={readPhotos} />;
  }

  return (
    <div className="inventory-product-views">
      <div className="inventory-card-toolbar">
        <div className="inventory-card-modes" role="group" aria-label={modeLabel}>
          {modes.map(({ value, label, Icon }) => (
            <button key={value} type="button" aria-pressed={view === value} onClick={() => chooseView(value)}>
              <Icon size={16} aria-hidden="true" />{label}
            </button>
          ))}
        </div>
        {!customCompact&&<select aria-label="Сортування на сторінці" value={sort} onChange={event => setSort(event.target.value)}>
          <option value="warehouse">За порядком</option>
          <option value="name">За назвою</option>
          <option value="quantity">За залишком ↓</option>
        </select>}
        {canSelect && (
          <button className="inventory-select-page" type="button" disabled={!displayed.length}
            onClick={() => onSelect(displayed.map(row => row.id), true)}>Вибрати сторінку</button>
        )}
      </div>
      <div className="inventory-card-browser" data-view={view}>
        {detailed && (
          <>
            <aside className="inventory-detail-list" aria-label="Запчастини на сторінці">
              <h2>Запчастини <small>{displayed.length}</small></h2>
              {displayed.map(row => {
                const donor = vehicleById.get(row.vehicle_id);
                return (
                  <button key={row.id} type="button" aria-current={active === row.id || undefined}
                    onClick={() => setActiveId(row.id)}>
                    {photo(row)}
                    <span><b>{row.name}</b>{donor && <small>{donor.manufacturer} {donor.model}</small>}</span>
                    <ChevronRight size={15} aria-hidden="true" />
                  </button>
                );
              })}
            </aside>
            <label className="inventory-detail-picker">Запчастина
              <select aria-label="Запчастина для детального перегляду" value={active} onChange={event => setActiveId(event.target.value)}>
                {displayed.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
              </select>
            </label>
          </>
        )}
        {customCompact ? compactResults : <div className="inventory-stock-cards">
          {view === 'compact' && displayed.length > 0 && (
            <div className="inventory-card-head wpc-compact-columns" aria-label="Колонки складу">
              <span>Запчастина</span><span>OEM / Артикул</span><span>Ринковий орієнтир</span>
              <span>Ціна продажу</span><span>Залишок</span><span>Дії</span>
            </div>
          )}
          {displayed.map(row => {
            const path = row.inventory_category ?? row;
            const donor = vehicleById.get(row.vehicle_id) ?? row.donor;
            const customPrice = pricePresentation?.(row, donor);
            const product = presentStockProduct(
              row, donor, categoryById.get(path.category_id),
              categoryById.get(path.subcategory_id),
              presentStockMarket(row.currency, market.rows[row.id], market.error, showMarket, market.loading),
            );
            const hidden = detailed && active !== row.id;
            return (
              <div key={row.id} className="inventory-card-wrap" hidden={hidden}>
                <ProductCard product={product} view={hidden ? 'compact' : view} photo={photo(row)}
                  active={row.id === previewId} onPreview={() => onPreview(row.id)}
                  open={() => onOpen(row)}
                  selection={canSelect ? { checked: selectedIds.has(row.id), onChange: checked => onSelect([row.id], checked) } : undefined}
                  identityNote={identityNote?.(row)} marketDisplay={customPrice?.market}
                  saleEditor={customPrice ? customPrice.editor : canEditPrice && !row.archived ? (
                    <button type="button" className="inventory-card-price" data-price-state={product.sale ? 'set' : 'missing'}
                      aria-label={`${product.sale ? 'Змінити ціну' : 'Встановити ціну'} · ${row.name}`} onClick={() => onPrice(row)}>
                      <span>{product.sale ? money(product.sale.amount, product.sale.currency) : 'Встановити ціну'}</span>
                      <Pencil size={13} aria-hidden="true" />
                    </button>
                  ) : undefined}
                  saleFooter={customPrice ? customPrice.footer : <>
                    {priceLookup && <PriceLookupButton part={row} />}
                    <PriceReferenceRow part={row} />
                  </>}
                  quantityControls={<InventoryQuantity part={row} onSaved={onSaved} />}
                  actions={actions(row)}
                />
              </div>
            );
          })}
        </div>}
      </div>
    </div>
  );
}
