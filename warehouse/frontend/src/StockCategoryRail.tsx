import { Package } from 'lucide-react';
import PartCategoryRail, { type CategoryGroup } from './PartCategoryRail';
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

const unclassified = new Set(['', 'потребує уточнення', 'без класифікації', 'без категорії', 'без підкатегорії']);

function hasLabel(row: Row) {
  return !unclassified.has(String(row.name || '').trim().toLocaleLowerCase('uk'));
}

export default function StockCategoryRail({ categories, facets, category, subcategory, resultCount, onSelect }: Props) {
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
  const groupsWithCounts: CategoryGroup[] = inventoryGroups.map(group => {
    const memberIds = new Set(group.members.map(row => row.id));
    const groupFacets = facets?.filter(facet => facet.category_id !== null && memberIds.has(facet.category_id));
    const withoutSubcategory = groupFacets?.filter(facet => facet.subcategory_id === null)
      .reduce((sum, facet) => sum + facet.count, 0);
    const children = visible.filter(row => row.kind === 'subcategory' && memberIds.has(row.parent_id))
      .sort((first, second) => String(first.name).localeCompare(String(second.name), 'uk'));
    const options = children.map(child => ({
      id: child.id,
      label: categoryOptionLabel(child, children),
      count: groupFacets?.find(facet => facet.subcategory_id === child.id)?.count ?? (facets ? 0 : undefined),
    }));
    if (withoutSubcategory || category === group.ids && subcategory === '__none__') {
      options.push({ id: '__none__', label: 'Без підкатегорії', count: withoutSubcategory });
    }
    return { id: group.ids, label: group.label, children: options,
      count: groupFacets?.reduce((sum, facet) => sum + facet.count, 0) };
  });
  groupsWithCounts.push({ id: '__unclassified__', label: 'Без класифікації',
    icon: <Package size={17} aria-hidden="true" />,
    count: facets?.find(facet => facet.category_id === null)?.count ?? (facets ? 0 : undefined) });

  // An empty category stays in the directory and returns here as soon as it has a part.
  const filled = groupsWithCounts.filter(group => group.count !== 0 || group.id === category)
    .map(group => ({ ...group, children: group.children?.filter(child => child.count !== 0 || group.id === category && child.id === subcategory) }));
  return <PartCategoryRail label="Категорії складу" groups={filled} category={category}
    subcategory={subcategory} onSelect={onSelect} resultCount={resultCount}
    allCount={facets?.reduce((sum, facet) => sum + facet.count, 0)} />;
}
