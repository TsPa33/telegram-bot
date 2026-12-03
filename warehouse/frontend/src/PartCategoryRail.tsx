import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Boxes, ChevronDown, ChevronRight, Layers3 } from 'lucide-react';
import './part-workspaces.css';

type CategoryItem = { id: string; label: string; count?: number; icon?: ReactNode };
export type CategoryGroup = CategoryItem & { children?: CategoryItem[]; expandableOnly?: boolean };

type Props = {
  groups: CategoryGroup[];
  category: string;
  subcategory?: string;
  onSelect: (category: string, subcategory: string) => void;
  allCount?: number;
  resultCount?: number;
  label?: string;
  allLabel?: string;
  alwaysOpenAt?: number;
  className?: string;
};

function Count({ value }: { value?: number }) {
  return value === undefined ? null : <small className="stock-category-count">{value}</small>;
}

export default function PartCategoryRail({
  groups, category, subcategory = '', onSelect, allCount, resultCount,
  label = 'Категорії запчастин', allLabel = 'Усі запчастини', alwaysOpenAt = 1100, className,
}: Props) {
  const query = `(min-width: ${alwaysOpenAt}px)`;
  const [open, setOpen] = useState(() => window.matchMedia(query).matches);
  const [expanded, setExpanded] = useState(() => new Map<string, boolean>());
  const summary = useRef<HTMLElement>(null);
  useEffect(() => {
    const desktop = window.matchMedia(query);
    const resize = (event: MediaQueryListEvent) => setOpen(event.matches);
    desktop.addEventListener('change', resize);
    return () => desktop.removeEventListener('change', resize);
  }, [query]);

  const active = groups.find(group => group.id === category);
  const activeChild = active?.children?.find(child => child.id === subcategory);
  const selectedLabel = [active?.label || 'Вибрана категорія', activeChild?.label].filter(Boolean).join(' / ');

  function setGroupOpen(id: string, next: boolean) {
    setExpanded(current => new Map(current).set(id, next));
  }

  return (
    <div className={['inventory-category-panel', className].filter(Boolean).join(' ')}>
      <details className="inventory-category-control" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
        <summary ref={summary}><Layers3 size={17} aria-hidden="true" />Категорії запчастин<ChevronDown size={15} aria-hidden="true" /></summary>
        <nav className="stock-category-rail" aria-label={label}>
          <button type="button" aria-pressed={!category && !subcategory} onClick={() => onSelect('', '')}>
            <Boxes size={17} aria-hidden="true" /><span>{allLabel}</span><Count value={allCount} />
          </button>
          {groups.map(group => {
            const selected = category === group.id;
            const hasChildren = !!group.children?.length;
            const isExpanded = hasChildren && (expanded.get(group.id) ?? selected);
            const toggle = () => setGroupOpen(group.id, !isExpanded);
            return (
              <div key={group.id} className="stock-category-group">
                <div className="stock-category-root" data-active={selected || undefined}>
                  <button type="button"
                    aria-pressed={group.expandableOnly ? undefined : selected && !subcategory}
                    aria-expanded={group.expandableOnly ? isExpanded : undefined}
                    onClick={group.expandableOnly ? toggle : () => {
                      onSelect(group.id, '');
                      if (hasChildren) setGroupOpen(group.id, true);
                    }}>
                    {group.icon ?? <Layers3 size={16} aria-hidden="true" />}
                    <span>{group.label}</span><Count value={group.count} />
                  </button>
                  {hasChildren && (group.expandableOnly ? (
                    <span className="stock-category-disclosure" aria-hidden="true">{isExpanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}</span>
                  ) : (
                    <button type="button" className="stock-category-expand"
                      aria-label={`${isExpanded ? 'Згорнути' : 'Розгорнути'} ${group.label}`}
                      aria-expanded={isExpanded} onClick={toggle}>
                      {isExpanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                    </button>
                  ))}
                </div>
                {isExpanded && (
                  <div className="stock-category-children">
                    {group.children?.map(child => (
                      <button key={child.id} type="button" aria-pressed={selected && subcategory === child.id}
                        onClick={() => onSelect(group.id, child.id)}>
                        {child.icon}<span>{child.label}</span><Count value={child.count} />
                      </button>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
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
