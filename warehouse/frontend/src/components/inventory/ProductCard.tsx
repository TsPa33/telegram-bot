import { memo, useState, type ReactNode, type Ref } from 'react';
import { Box, Check, Copy, ImageOff, MapPin } from 'lucide-react';
import { Link } from 'react-router-dom';
import { money } from '../../api';
import { partRowInteraction } from '../../partRowInteraction';
import type { inventoryStockKind } from '../../inventoryPresentation';
import './product-card.css';

export type InventoryView = 'compact' | 'standard' | 'detailed';
export type Amount = string | number;
export type StockKind = ReturnType<typeof inventoryStockKind>;
export type PartNumber = {
  kind: 'oem' | 'article';
  value: string;
  manufacturer?: string;
  provenanceLabel?: string;
};
export type Price = { amount: Amount; currency: string };
export type MarketReference =
  | { state: 'missing' | 'loading' | 'error' | 'restricted' }
  | {
      state: 'verified';
      currency: string;
      recommended?: Amount;
      range?: readonly [Amount, Amount];
      offerCount?: number;
      updatedAt?: string; note?: string;
    };

export type InventoryProduct = {
  id: string;
  name: string;
  photo?: string;
  category?: string;
  subcategory?: string;
  donor?: { name: string; generation?: string; year?: string; number?: string; href?: string };
  condition?: string;
  manufacturer?: string;
  numbers: readonly PartNumber[];
  market: MarketReference;
  sale?: Price | null;
  stock: {
    kind: StockKind;
    quantity: number;
    reserved?: number;
    available?: number;
    location?: string;
    needsVerification?: boolean;
  };
  characteristics?: readonly { label: string; value: string }[];
  description?: string;
};

export type ProductCardProps = {
  product: InventoryProduct;
  view: InventoryView;
  photo?: ReactNode;
  active?: boolean;
  onPreview?: () => void;
  selection?: { checked: boolean; onChange: (checked: boolean) => void; disabled?: boolean };
  open?: () => void;
  identityNote?: ReactNode;
  marketDisplay?: ReactNode;
  saleEditor?: ReactNode;
  saleFooter?: ReactNode;
  quantityControls?: ReactNode;
  actions?: ReactNode;
};

const formatNumber = new Intl.NumberFormat('uk-UA');
const formatDate = new Intl.DateTimeFormat('uk-UA', { dateStyle: 'medium', timeZone: 'UTC' });

export const stockLabels: Record<StockKind, string> = {
  available: 'В наявності',
  reserved: 'Зарезервовано',
  empty: 'Без залишку',
  excluded: 'Виключено',
  archived: 'Архівовано',
};

export function ProductPhoto({ src, observeRef }: { src?: string; observeRef?: Ref<HTMLSpanElement> }) {
  const [failed, setFailed] = useState<string>();
  return (
    <span ref={observeRef} className="wpc-photo">
      {src && failed !== src ? (
        <img src={src} alt="" loading="lazy" decoding="async" onError={() => setFailed(src)} />
      ) : (
        <span role="img" aria-label="Фото відсутнє"><ImageOff aria-hidden="true" /></span>
      )}
    </span>
  );
}

function CopyNumber({ item }: { item: PartNumber }) {
  const [status, setStatus] = useState<'idle' | 'copied' | 'error'>('idle');
  const label = item.kind === 'oem' ? 'OEM' : 'Артикул';

  async function copy() {
    try {
      await navigator.clipboard.writeText(item.value);
      setStatus('copied');
    } catch {
      setStatus('error');
    }
  }

  return (
    <div className="wpc-number" data-kind={item.kind}>
      <span className="wpc-number-label">{label}</span>
      <button className="wpc-copy" type="button" aria-label={`Копіювати ${label} ${item.value}`} onClick={copy}>
        <b>{item.value}</b>
        {status === 'copied' ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
      </button>
      {(item.manufacturer || item.provenanceLabel) && (
        <span className="wpc-number-meta">{[item.manufacturer, item.provenanceLabel].filter(Boolean).join(' · ')}</span>
      )}
      <span className={status === 'error' ? 'wpc-error' : 'wpc-sr'} role="status">
        {status === 'copied' ? 'Номер скопійовано' : status === 'error' ? 'Не вдалося скопіювати. Виділіть номер вручну.' : ''}
      </span>
    </div>
  );
}

function ProductNumbers({ product, detailed }: { product: InventoryProduct; detailed: boolean }) {
  const { numbers, manufacturer } = product;
  return (
    <div className="wpc-numbers" aria-label="Каталожні номери">
      {detailed && <h4>Каталожні номери</h4>}
      {numbers.length ? numbers.map(item => (
        <CopyNumber key={`${item.kind}:${item.value}`} item={item} />
      )) : <span className="wpc-muted">Номери не вказано</span>}
      {manufacturer && <small className="wpc-muted">Виробник {manufacturer}</small>}
    </div>
  );
}

function ProductMarket({ market }: { market: MarketReference }) {
  const messages = {
    missing: 'Немає перевірених пропозицій',
    loading: 'Завантаження…',
    error: 'Не вдалося завантажити ціни',
    restricted: 'Доступ обмежено',
  };
  const date = market.state === 'verified' && market.updatedAt ? new Date(market.updatedAt) : undefined;
  return (
    <div className="wpc-market" aria-label="Ринковий орієнтир">
      <span className="wpc-label">Ринковий орієнтир</span>
      {market.state === 'verified' ? (
        <>
          {market.recommended != null && <strong title="Рекомендована ціна">{money(market.recommended, market.currency)}</strong>}
          {market.range && <small className="wpc-market-range">{market.range.map(amount => money(amount, market.currency)).join(' – ')}</small>}
          {market.note && <small className="wpc-muted">{market.note}</small>}
          {(market.offerCount != null || date) && (
            <small className="wpc-market-meta">
              {market.offerCount != null && <span>Пропозицій {formatNumber.format(market.offerCount)}</span>}
              {date && Number.isFinite(date.getTime()) && <time dateTime={market.updatedAt}>{formatDate.format(date)}</time>}
            </small>
          )}
        </>
      ) : <small role={market.state === 'error' ? 'alert' : undefined}>{messages[market.state]}</small>}
    </div>
  );
}

export function StockStatus({ kind }: { kind: StockKind }) {
  return <span className="wpc-stock-status" data-stock={kind}>{stockLabels[kind]}</span>;
}

function ProductStock({ stock, controls }: { stock: InventoryProduct['stock']; controls?: ReactNode }) {
  return (
    <div className="wpc-stock" aria-label="Складський залишок">
      <StockStatus kind={stock.kind} />
      {controls ?? <strong className="wpc-quantity-value">{formatNumber.format(stock.quantity)} шт.</strong>}
      {(stock.reserved != null || stock.available != null) && (
        <small className="wpc-stock-metrics">
          {stock.reserved != null && <span>Резерв <b>{formatNumber.format(stock.reserved)}</b></span>}
          {stock.available != null && <span>Вільно <b>{formatNumber.format(stock.available)}</b></span>}
        </small>
      )}
      {stock.location && <small className="wpc-location"><MapPin size={12} aria-hidden="true" />{stock.location}</small>}
      {stock.needsVerification && <small className="wpc-muted">Кількість потребує перевірки</small>}
    </div>
  );
}

export const ProductCard = memo(function ProductCard({
  product, view, photo, active, onPreview, selection, open, identityNote, marketDisplay, saleEditor, saleFooter, quantityControls, actions,
}: ProductCardProps) {
  const { name, donor, category, subcategory, condition, characteristics, description, sale } = product;
  const detailed = view === 'detailed';
  const Heading = detailed ? 'h3' : 'h2';
  const car = donor && [donor.name, donor.generation, donor.year, donor.number && `№ ${donor.number}`].filter(Boolean).join(' · ');

  return (
    <article {...(onPreview && partRowInteraction(onPreview))} className={`wpc wpc-${view}`}
      aria-label={name} data-selected={selection?.checked || undefined} data-active={active || undefined}>
      <div className="wpc-identity">
        {selection && (
          <label className="wpc-select">
            <input type="checkbox" checked={selection.checked} disabled={selection.disabled}
              aria-label={`Вибрати ${name}`} onChange={event => selection.onChange(event.target.checked)} />
          </label>
        )}
        {photo ?? <ProductPhoto src={product.photo} />}
        <div className="wpc-identification">
          <Heading className="wpc-name">{open ? <button type="button" onClick={open}>{name}</button> : name}</Heading>
          {car && <small className="wpc-car">{donor.href ? <Link to={donor.href}>{car}</Link> : car}</small>}
          {(category || subcategory || condition) && (
            <small className="wpc-category">
              {category && subcategory ? `${category} / ${subcategory}` : category || subcategory}
              {(category || subcategory) && condition && ' · '}{condition}
            </small>
          )}
          {identityNote}
        </div>
      </div>
      <ProductNumbers product={product} detailed={detailed} />
      {marketDisplay ?? <ProductMarket market={product.market} />}
      <div className="wpc-sale" aria-label="Ціна продажу">
        <span className="wpc-label">Ціна продажу</span>
        {saleEditor ?? (sale ? <strong>{money(sale.amount, sale.currency)}</strong> : (
          <span className="wpc-muted">{sale === undefined ? 'Доступ обмежено' : 'Ціну не встановлено'}</span>
        ))}
        {saleFooter}
      </div>
      <ProductStock stock={product.stock} controls={quantityControls} />
      {actions && <div className="wpc-actions">{actions}</div>}
      {detailed && (characteristics?.length || description) ? (
        <div className="wpc-specs">
          <h4><Box size={16} aria-hidden="true" /> Характеристики</h4>
          {characteristics?.length ? (
            <dl>{characteristics.map(({ label, value }) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
          ) : null}
          {description && <p>{description}</p>}
        </div>
      ) : null}
    </article>
  );
});
