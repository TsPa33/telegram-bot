import { useEffect, useRef, useState } from 'react';
import { Boxes, ChevronDown, ChevronRight, Layers3, Package } from 'lucide-react';
import { categoryOptionLabel, corporateCategoryGroups } from './catalogueLabels';
import type { Row } from './api';

type Facet = { category_id: string | null; subcategory_id: string | null; count: number };
type Props = {
  categories: Row[];
  facets?: Facet[];
  category: string;
  subcategory: string;
  resultCount?: number;
  onSelect: (category: string, subcategory: string) => void;
};

const desktopPanel = '(min-width: 1100px)';
const unclassified = new Set(['', 'потребує уточнення', 'без класифікації', 'без категорії', 'без підкатегорії']);

function hasLabel(row: Row) {
  return !unclassified.has(String(row.name || '').trim().toLocaleLowerCase('uk'));
}

function Count({ value }: { value?: number }) {
  return value === undefined ? null : <small className="stock-category-count">{value}</small>;
}

export default function StockCategoryRail({ categories, facets, category, subcategory, resultCount, onSelect }: Props) {
  const [open, setOpen] = useState(() => window.matchMedia(desktopPanel).matches);
  const [expanded, setExpanded] = useState<string[]>([]);
  const summary = useRef<HTMLElement>(null);
  useEffect(() => {
    const desktop = window.matchMedia(desktopPanel);
    const resize = (event: MediaQueryListEvent) => setOpen(event.matches);
    desktop.addEventListener('change', resize);
    return () => desktop.removeEventListener('change', resize);
  }, []);

  const visible = categories.filter(row => !row.archived && hasLabel(row));
  const groups = corporateCategoryGroups(visible);
  const grouped = new Set(groups.flatMap(group => group.members.map(root => root.id)));
  const otherGroups = visible.filter(row => row.kind === 'category' && !row.parent_id && !grouped.has(row.id))
    .map(row => ({ label: categoryOptionLabel(row, visible), members: [row] }))
    .sort((first, second) => first.label.localeCompare(second.label, 'uk'));
  const inventoryGroups = [...groups, ...otherGroups].map(group => ({
    ...group,
    ids: group.members.map(row => row.id).sort().join(','),
  }));
  const selectedGroup = inventoryGroups.find(group => group.ids === category);
  const selectedChild = visible.find(row => row.kind === 'subcategory' && row.id === subcategory);
  const selectedLabel = [
    category === '__unclassified__' ? 'Без класифікації' : selectedGroup?.label || 'Вибрана категорія',
    subcategory === '__none__' ? 'Без підкатегорії' : selectedChild && categoryOptionLabel(selectedChild, visible),
  ].filter(Boolean).join(' / ');

  const overall = facets?.reduce((sum, facet) => sum + facet.count, 0);
  const unclassifiedCount = facets?.find(facet => facet.category_id === null)?.count ?? (facets ? 0 : undefined);
  function toggle(ids: string) {
    setExpanded(current => current.includes(ids) ? current.filter(id => id !== ids) : [...current, ids]);
  }

  return (
    <div className="inventory-category-panel">
      <details className="inventory-category-control" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
        <summary ref={summary}><Layers3 size={17} aria-hidden="true" />Категорії запчастин<ChevronDown size={15} aria-hidden="true" /></summary>
        <nav className="stock-category-rail" aria-label="Категорії складу">
          <button type="button" aria-pressed={!category && !subcategory} onClick={() => onSelect('', '')}>
            <Boxes size={17} aria-hidden="true" /><span>Усі запчастини</span><Count value={overall} />
          </button>
          {inventoryGroups.map(group => {
            const memberIds = new Set(group.members.map(row => row.id));
            const ids = group.ids;
            const groupFacets = facets?.filter(facet => facet.category_id !== null && memberIds.has(facet.category_id));
            const total = groupFacets?.reduce((sum, facet) => sum + facet.count, 0);
            const withoutSubcategory = groupFacets?.filter(facet => facet.subcategory_id === null)
              .reduce((sum, facet) => sum + facet.count, 0);
            const children = visible.filter(row => row.kind === 'subcategory' && memberIds.has(row.parent_id))
              .sort((first, second) => String(first.name).localeCompare(String(second.name), 'uk'));
            const selected = category === ids;
            const showWithoutSubcategory = !!withoutSubcategory || (selected && subcategory === '__none__');
            const canExpand = children.length > 0 || showWithoutSubcategory;
            const isExpanded = expanded.includes(ids);

            return (
              <div key={ids} className="stock-category-group">
                <div className="stock-category-root">
                  <button type="button" aria-pressed={selected && !subcategory} onClick={() => {
                    onSelect(ids, '');
                    if (canExpand && !isExpanded) toggle(ids);
                  }}>
                    <Layers3 size={16} aria-hidden="true" /><span>{group.label}</span><Count value={total} />
                  </button>
                  {canExpand && (
                    <button type="button" className="stock-category-expand"
                      aria-label={`${isExpanded ? 'Згорнути' : 'Розгорнути'} ${group.label}`}
                      aria-expanded={isExpanded} onClick={() => toggle(ids)}>
                      {isExpanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                    </button>
                  )}
                </div>
                {canExpand && isExpanded && (
                  <div className="stock-category-children">
                    {children.map(child => (
                      <button key={child.id} type="button" aria-pressed={selected && subcategory === child.id}
                        onClick={() => onSelect(ids, child.id)}>
                        <span>{categoryOptionLabel(child, children)}</span>
                        <Count value={groupFacets?.find(facet => facet.subcategory_id === child.id)?.count ?? (facets ? 0 : undefined)} />
                      </button>
                    ))}
                    {showWithoutSubcategory && (
                      <button type="button" aria-pressed={selected && subcategory === '__none__'}
                        onClick={() => onSelect(ids, '__none__')}>
                        <span>Без підкатегорії</span><Count value={withoutSubcategory} />
                      </button>
                    )}
                  </div>
                )}
              </div>
            );
          })}
          <button type="button" aria-pressed={category === '__unclassified__'} onClick={() => onSelect('__unclassified__', '')}>
            <Package size={17} aria-hidden="true" /><span>Без класифікації</span><Count value={unclassifiedCount} />
          </button>
        </nav>
      </details>
      {!open && (category || subcategory) && (
        <div className="inventory-category-selection" role="group" aria-label="Активний фільтр категорій">
          <span>{selectedLabel}</span>
          <Count value={resultCount} />
          <button type="button" aria-label="Скинути фільтр категорій" onClick={() => {
            onSelect('', '');
            summary.current?.focus();
          }}>Скинути</button>
        </div>
      )}
    </div>
  );
}
