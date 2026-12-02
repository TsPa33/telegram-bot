import { useId, useRef, type FormEvent, type MouseEvent } from 'react';
import { Archive, ArrowUpRight, Boxes, Ellipsis, Minus, Pencil, Plus, X } from 'lucide-react';
import { money } from '../../src/api';
import type { InventoryProduct } from '../../src/components/inventory/ProductCard';

export type Operation = 'price' | 'increase' | 'decrease' | 'quantity' | 'edit' | 'reserve' | 'release' | 'archive';
export type DialogRequest = { action: Exclude<Operation, 'increase'>; ids: string[] };
export const operationLabels: Record<Operation, string> = {
  price: 'Змінити ціну',
  increase: 'Додати 1 шт.',
  decrease: 'Списати 1 шт.',
  quantity: 'Змінити кількість',
  edit: 'Редагувати запчастину',
  reserve: 'Зарезервувати',
  release: 'Зняти резерв',
  archive: 'Архівувати',
};

const amount = new Intl.NumberFormat('uk-UA');

export function PriceControl({ product, busy, onEdit }: {
  product: InventoryProduct; busy: boolean; onEdit: () => void;
}) {
  const { sale, name } = product;
  return (
    <button type="button" className="wpp-price" data-price-set={!!sale}
      aria-label={`${sale ? 'Змінити ціну' : 'Встановити ціну'} · ${name}`} disabled={busy} onClick={onEdit}>
      <span>{sale ? money(sale.amount, sale.currency) : 'Встановити ціну'}</span>
      <Pencil aria-hidden="true" size={13} />
    </button>
  );
}

export function QuantityControl({ product, busy, onOperation }: {
  product: InventoryProduct; busy: boolean; onOperation: (action: 'increase' | 'decrease' | 'quantity') => void;
}) {
  const { stock, name } = product;
  return (
    <div className="wpp-stepper" role="group" aria-label={`Кількість · ${name}`}>
      <button type="button" aria-label={`Списати 1 шт. · ${name}`} disabled={busy || !stock.available}
        onClick={() => onOperation('decrease')}><Minus size={14} aria-hidden="true" /></button>
      <button className="wpp-stepper-value" type="button" aria-label={`Змінити кількість · ${name}`}
        disabled={busy} onClick={() => onOperation('quantity')}>{amount.format(stock.quantity)}<small> шт.</small></button>
      <button type="button" aria-label={`Додати 1 шт. · ${name}`} disabled={busy || stock.quantity >= 1_000_000}
        onClick={() => onOperation('increase')}><Plus size={14} aria-hidden="true" /></button>
    </div>
  );
}

export function Actions({ product, editable, busy, onOpen, onOperation }: {
  product: InventoryProduct; editable: boolean; busy: boolean; onOpen?: () => void;
  onOperation: (action: DialogRequest['action']) => void;
}) {
  const id = useId();
  const panel = useRef<HTMLDivElement>(null);
  if (!editable && !onOpen) return null;

  function position(event: MouseEvent<HTMLButtonElement>) {
    const menu = panel.current;
    if (!menu) return;
    const trigger = event.currentTarget.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(trigger.right - 224, window.innerWidth - 232))}px`;
    const below = window.innerHeight - trigger.bottom;
    menu.style.top = below >= 260 ? `${trigger.bottom + 6}px` : 'auto';
    menu.style.bottom = below < 260 ? `${Math.min(window.innerHeight - trigger.top + 6, window.innerHeight - 150)}px` : 'auto';
  }

  function run(action: () => void) {
    panel.current?.hidePopover();
    action();
  }

  return (
    <>
      <button type="button" className="wpp-icon wpp-more" popoverTarget={id}
        onClick={position} aria-label={`Дії · ${product.name}`}><Ellipsis size={19} aria-hidden="true" /></button>
      <div className="wpp-menu" id={id} ref={panel} popover="auto" role="group" aria-label="Дії із запчастиною">
        {onOpen && <button type="button" onClick={() => run(onOpen)}><ArrowUpRight size={16} /> Переглянути картку</button>}
        {editable && (
          <>
            <button type="button" disabled={busy} onClick={() => run(() => onOperation('edit'))}><Pencil size={16} /> Редагувати</button>
            {!!product.stock.available && <button type="button" disabled={busy} onClick={() => run(() => onOperation('reserve'))}><Boxes size={16} /> Зарезервувати</button>}
            {!!product.stock.reserved && <button type="button" disabled={busy} onClick={() => run(() => onOperation('release'))}><Boxes size={16} /> Зняти резерв</button>}
            <button type="button" disabled={busy} onClick={() => run(() => onOperation('archive'))}><Archive size={16} /> Архівувати</button>
          </>
        )}
      </div>
    </>
  );
}

export function OperationDialog({ request, product, currency, busy, error, onCancel, onSubmit }: {
  request: DialogRequest; product: InventoryProduct; currency: string; busy: boolean; error?: string;
  onCancel: () => void; onSubmit: (value: string) => void;
}) {
  const id = useId();
  const { action, ids } = request;
  const { stock } = product;
  const title = action === 'price' && !product.sale ? 'Встановити ціну' : operationLabels[action];

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    onSubmit(String(fields.get('value') ?? '').trim());
  }

  return (
    <dialog className="wpp-dialog" ref={node => {
      if (node && !node.open) node.showModal();
    }} aria-labelledby={id} onCancel={event => {
      event.preventDefault();
      if (!busy) onCancel();
    }}>
      <form onSubmit={submit}>
        <div className="wpp-dialog-title">
          <h2 id={id}>{title}</h2>
          <button className="wpp-icon" type="button" aria-label="Закрити" disabled={busy} onClick={onCancel}><X size={18} /></button>
        </div>
        <p>{ids.length === 1 ? product.name : `Вибрано позицій: ${ids.length}`}</p>
        {action === 'price' && <label>Ціна продажу, {currency}
          <input name="value" type="number" step="0.01" min="0" required defaultValue={product.sale?.amount} />
        </label>}
        {action === 'edit' && <label>Назва запчастини
          <input name="value" maxLength={200} required defaultValue={product.name} />
        </label>}
        {action === 'quantity' && <label>Новий залишок
          <input name="value" type="number" step="1" min={stock.reserved ?? 0} max="1000000" required defaultValue={stock.quantity} />
        </label>}
        {action === 'reserve' && <label>Кількість для резерву
          <input name="value" type="number" step="1" min="1" max={stock.available} required defaultValue="1" />
        </label>}
        {action === 'release' && <label>Кількість для зняття резерву
          <input name="value" type="number" step="1" min="1" max={stock.reserved} required defaultValue="1" />
        </label>}
        {action === 'decrease' && <p>Демонстраційний залишок зменшиться на 1 шт.</p>}
        {action === 'archive' && <p>Вибрані позиції отримають статус «Архівовано».</p>}
        {error && <p role="alert" className="wpp-error">{error}</p>}
        <div className="wpp-dialog-buttons">
          <button className="wpp-button" type="button" disabled={busy} onClick={onCancel}>Скасувати</button>
          <button className="wpp-button wpp-primary" disabled={busy}>
            {busy ? 'Збереження…' : action === 'archive' || action === 'decrease' ? 'Підтвердити' : 'Зберегти'}
          </button>
        </div>
      </form>
    </dialog>
  );
}
