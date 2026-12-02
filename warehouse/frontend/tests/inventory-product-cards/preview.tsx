import { memo, useCallback, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Archive, Box, ChevronLeft, ChevronRight, LayoutGrid, List, PanelRight, Search, Warehouse, X,
} from 'lucide-react';
import {
  ProductCard, ProductPhoto, stockLabels, type InventoryProduct, type InventoryView,
} from '../../src/components/inventory/ProductCard';
import { MobileThemeSwitch, ThemeProvider } from '../../src/Theme';
import { present, scenarios, type Scenario } from './fixtures';
import { Actions, OperationDialog, PriceControl, QuantityControl, type DialogRequest, type Operation } from './PreviewControls';
import '../../src/tokens.css';
import '../../src/themes.css';
import './preview.css';

const modeKey = 'warehouse.preview.inventory.view';
const pageSize = 8;
const order = new Intl.Collator('uk-UA');
const categories = [...new Set(scenarios.map(entry => String(entry.category.name)))].sort(order.compare);
const modes = [
  { value: 'compact', label: 'Список', Icon: List },
  { value: 'standard', label: 'Картки', Icon: LayoutGrid },
  { value: 'detailed', label: 'Детальний вигляд', Icon: PanelRight },
] as const;

function savedMode(): InventoryView {
  try {
    const value = localStorage.getItem(modeKey);
    if (value === 'standard' || value === 'detailed') return value;
  } catch {
    // The standalone file also runs with local storage disabled.
  }
  return 'compact';
}

type Entry = {
  scenario: Scenario;
  product: InventoryProduct;
  editable: boolean;
};

const PreviewCard = memo(function PreviewCard({ entry, view, checked, busy, onSelect, onOpen, onOperation }: {
  entry: Entry; view: InventoryView; checked: boolean; busy: boolean;
  onSelect: (id: string, checked: boolean) => void;
  onOpen: (id: string) => void;
  onOperation: (id: string, action: Operation) => void;
}) {
  const { product, editable } = entry;
  const open = view === 'detailed' ? undefined : () => onOpen(product.id);
  return (
    <ProductCard product={product} view={view} open={open}
      selection={{ checked, onChange: value => onSelect(product.id, value) }}
      saleEditor={editable ? <PriceControl product={product} busy={busy} onEdit={() => onOperation(product.id, 'price')} /> : undefined}
      quantityControls={editable ? <QuantityControl product={product} busy={busy} onOperation={action => onOperation(product.id, action)} /> : undefined}
      actions={(editable || open) && <Actions product={product} editable={editable} busy={busy} onOpen={open}
        onOperation={action => onOperation(product.id, action)} />}
    />
  );
});

function Details({ rows, active, onChange, children }: {
  rows: Entry[]; active: string; onChange: (id: string) => void; children: React.ReactNode;
}) {
  return (
    <div className="wpp-details">
      <aside className="wpp-detail-list" aria-label="Запчастини на сторінці">
        <h2>Запчастини <small>{rows.length}</small></h2>
        {rows.map(({ product }) => (
          <button key={product.id} type="button" className="wpp-detail-item" aria-current={active === product.id ? 'true' : undefined}
            onClick={() => onChange(product.id)}>
            <ProductPhoto src={product.photo} />
            <span><b>{product.name}</b><small>{product.donor?.name}</small></span>
            <ChevronRight size={15} aria-hidden="true" />
          </button>
        ))}
      </aside>
      <label className="wpp-detail-select">Запчастина
        <select value={active} onChange={event => onChange(event.target.value)}>
          {rows.map(({ product }) => <option key={product.id} value={product.id}>{product.name}</option>)}
        </select>
      </label>
      <section className="wpp-detail-pane" aria-label="Вибрана запчастина">{children}</section>
    </div>
  );
}

function updatePart(scenario: Scenario, action: Operation, value: string): Scenario {
  const part = { ...scenario.part };
  const count = Number(value);
  switch (action) {
    case 'price': part.selling_price = value; break;
    case 'increase': part.quantity += 1; break;
    case 'decrease': part.quantity -= 1; break;
    case 'quantity': part.quantity = count; break;
    case 'edit': part.name = value; break;
    case 'reserve': part.reserved_quantity += count; break;
    case 'release': part.reserved_quantity -= count; break;
    case 'archive': part.archived = true; break;
  }
  part.available_quantity = part.quantity - part.reserved_quantity;
  return { ...scenario, part };
}

function Preview() {
  const [data, setData] = useState(scenarios);
  const [view, setView] = useState(savedMode);
  const [query, setQuery] = useState('');
  const [status, setStatus] = useState('');
  const [category, setCategory] = useState('');
  const [sort, setSort] = useState('default');
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState(new Set<string>());
  const [active, setActive] = useState('');
  const [dialog, setDialog] = useState<DialogRequest>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const inFlight = useRef(false);
  const failedOnce = useRef(new Set<string>());
  const live = useRef({ busy, dialog });
  live.current = { busy, dialog };
  const reopenFocus = useRef<HTMLElement | null>(null);
  const results = useRef<HTMLHeadingElement>(null);
  const entries = useMemo<Entry[]>(() => data.map(scenario => ({
    scenario, product: present(scenario), editable: scenario.canEdit !== false && !scenario.part.archived,
  })), [data]);

  const matching = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase('uk-UA');
    const filtered = entries.filter(({ product }) =>
      (!status || product.stock.kind === status) &&
      (!category || product.category === category) &&
      (!needle || [product.name, ...product.numbers.map(number => number.value)]
        .some(text => text.toLocaleLowerCase('uk-UA').includes(needle))),
    );
    if (sort === 'name') filtered.sort((left, right) => order.compare(left.product.name, right.product.name));
    if (sort === 'stock') filtered.sort((left, right) => right.product.stock.quantity - left.product.stock.quantity);
    return filtered;
  }, [entries, category, query, sort, status]);

  const pageCount = Math.max(1, Math.ceil(matching.length / pageSize));
  const currentPage = Math.min(page, pageCount);
  const rows = matching.slice((currentPage - 1) * pageSize, currentPage * pageSize);
  const focused = rows.find(({ product }) => product.id === active) ?? rows[0];
  const selectedEntries = entries.filter(({ product }) => selected.has(product.id));
  const canArchive = selectedEntries.length > 0 && selectedEntries.every(entry => entry.editable);
  const dialogItem = dialog && entries.find(entry => entry.product.id === dialog.ids[0]);

  const changeView = useCallback((value: InventoryView) => {
    setView(value);
    try {
      localStorage.setItem(modeKey, value);
    } catch {
      // Mode still stays selected for the current page.
    }
  }, []);

  const changeSelection = useCallback((id: string, checked: boolean) => {
    setSelected(previous => {
      const next = new Set(previous);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);

  const openProduct = useCallback((id: string) => {
    setActive(id);
    changeView('detailed');
    requestAnimationFrame(() => results.current?.focus({ preventScroll: true }));
  }, [changeView]);

  const invoke = useCallback(async (ids: string[], action: Operation, value = '') => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      // Simulate a response so the UI only shows the committed fixture following success.
      await new Promise(resolve => setTimeout(resolve, 320));
      const retry = action === 'price' && scenarios.some(entry => ids.includes(entry.part.id) && entry.simulateRetry);
      if (retry && !failedOnce.current.has(ids[0])) {
        failedOnce.current.add(ids[0]);
        throw new Error('Демонстраційне збереження не вдалося. Спробуйте ще раз.');
      }
      if (action === 'edit' && !value) throw new Error('Введіть назву запчастини.');
      setData(previous => previous.map(entry => ids.includes(entry.part.id) ? updatePart(entry, action, value) : entry));
      setDialog(undefined);
      setNotice('Демонстраційні зміни збережено.');
      requestAnimationFrame(() => reopenFocus.current?.focus({ preventScroll: true }));
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }, []);

  const start = useCallback((ids: string[], action: Operation) => {
    if (live.current.busy || live.current.dialog) return;
    setError('');
    setNotice('');
    if (action === 'increase') {
      void invoke(ids, action);
      return;
    }
    reopenFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setDialog({ action, ids });
  }, [invoke]);

  const rowOperation = useCallback((id: string, action: Operation) => start([id], action), [start]);

  function cancel() {
    setDialog(undefined);
    setError('');
    requestAnimationFrame(() => reopenFocus.current?.focus({ preventScroll: true }));
  }

  function renderCard(entry: Entry) {
    return <PreviewCard key={entry.product.id} entry={entry} view={view} checked={selected.has(entry.product.id)}
      onSelect={changeSelection} onOpen={openProduct} onOperation={rowOperation} busy={busy} />;
  }

  return (
    <>
      <header className="wpp-top">
        <div className="wpp-shell wpp-top-inner">
          <div className="wpp-brand">
            <span className="wpp-brand-icon"><Warehouse size={21} aria-hidden="true" /></span>
            <strong>CarPot</strong><span className="wpp-brand-divider" /><span>Warehouse</span>
          </div>
          <MobileThemeSwitch />
        </div>
      </header>
      <main className="wpp-shell wpp-main">
        <header className="wpp-heading">
          <div className="wpp-title">
            <h1>Склад запчастин</h1>
            <span className="wpp-demo"><span /> Демонстраційні дані</span>
          </div>
          <div className="wpp-modes" role="group" aria-label="Вигляд складу">
            {modes.map(({ value, label, Icon }) => (
              <button key={value} type="button" aria-pressed={view === value} onClick={() => changeView(value)}>
                <Icon size={16} aria-hidden="true" /><span>{label}</span>
              </button>
            ))}
          </div>
        </header>
        <section className="wpp-inventory" aria-label="Демонстраційний склад">
          <div className="wpp-toolbar">
            <label className="wpp-search">
              <Search size={18} aria-hidden="true" />
              <input type="search" aria-label="Пошук запчастин" placeholder="Назва, OEM або артикул"
                value={query} onChange={event => { setQuery(event.target.value); setPage(1); }} />
            </label>
            <div className="wpp-filters">
              <select aria-label="Статус наявності" value={status} onChange={event => { setStatus(event.target.value); setPage(1); }}>
                <option value="">Усі статуси</option>
                {Object.entries(stockLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
              <select aria-label="Категорія" value={category} onChange={event => { setCategory(event.target.value); setPage(1); }}>
                <option value="">Усі категорії</option>
                {categories.map(value => <option key={value}>{value}</option>)}
              </select>
              <select aria-label="Сортування" value={sort} onChange={event => { setSort(event.target.value); setPage(1); }}>
                <option value="default">За порядком</option>
                <option value="name">За назвою</option>
                <option value="stock">За залишком ↓</option>
              </select>
            </div>
          </div>
          <div className="wpp-results">
            <h2 ref={results} tabIndex={-1} aria-live="polite"><Box size={16} aria-hidden="true" /> Позицій <b>{matching.length}</b></h2>
            {rows.length > 0 && <button type="button" className="wpp-text-button" onClick={() =>
              setSelected(previous => new Set([...previous, ...rows.map(({ product }) => product.id)]))}>Вибрати сторінку</button>}
            {selected.size > 0 && <div className="wpp-selection">
              <strong>Вибрано {selected.size}</strong>
              {canArchive && <button className="wpp-icon" type="button" aria-label="Архівувати вибране"
                disabled={busy} onClick={() => start([...selected], 'archive')}><Archive size={16} /></button>}
              <button className="wpp-icon" type="button" aria-label="Зняти вибір"
                onClick={() => setSelected(new Set())}><X size={16} /></button>
            </div>}
          </div>
          {busy && !dialog && <div className="wpp-feedback" role="status">Оновлення залишку…</div>}
          {notice && <div className="wpp-feedback" role="status">{notice}</div>}
          {error && !dialog && <div className="wpp-feedback wpp-error" role="alert">{error}</div>}
          {!rows.length ? (
            <div className="wpp-empty">
              <Search size={24} aria-hidden="true" />
              <strong>Запчастин не знайдено</strong>
              <button type="button" className="wpp-button" onClick={() => { setQuery(''); setStatus(''); setCategory(''); setPage(1); }}>
                Скинути пошук і фільтри
              </button>
            </div>
          ) : view === 'detailed' && focused ? (
            <Details rows={rows} active={focused.product.id} onChange={setActive}>{renderCard(focused)}</Details>
          ) : (
            <div className={`wpp-collection wpp-collection-${view}`}>
              {view === 'compact' && <div className="wpp-columns wpc-compact-columns" aria-hidden="true">
                <span>Запчастина</span><span>OEM / Артикул</span><span>Ринковий орієнтир</span>
                <span>Ціна продажу</span><span>Залишок</span><span>Дії</span>
              </div>}
              {rows.map(renderCard)}
            </div>
          )}
          <nav className="wpp-pagination" aria-label="Сторінки результатів">
            <span>{matching.length ? (currentPage - 1) * pageSize + 1 : 0}–{Math.min(currentPage * pageSize, matching.length)} із {matching.length}</span>
            <div>
              <button type="button" className="wpp-icon" aria-label="Попередня сторінка"
                disabled={currentPage <= 1} onClick={() => setPage(currentPage - 1)}><ChevronLeft size={17} /></button>
              <span>{currentPage} / {pageCount}</span>
              <button type="button" className="wpp-icon" aria-label="Наступна сторінка"
                disabled={currentPage >= pageCount} onClick={() => setPage(currentPage + 1)}><ChevronRight size={17} /></button>
            </div>
          </nav>
        </section>
      </main>
      {dialog && dialogItem && <OperationDialog request={dialog} product={dialogItem.product} currency={dialogItem.scenario.part.currency} busy={busy} error={error}
        onCancel={cancel} onSubmit={value => void invoke(dialog.ids, dialog.action, value)} />}
    </>
  );
}

createRoot(document.getElementById('root')!).render(<ThemeProvider><Preview /></ThemeProvider>);
