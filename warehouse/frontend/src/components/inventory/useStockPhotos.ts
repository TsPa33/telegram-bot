import { useCallback, useEffect, useMemo } from 'react';
import type { Row } from '../../api';
import { readPartPhotos, type ReadPartPhotos } from '../../SearchPartPhoto';

export function useStockPhotos(scope: string, rows: Row[], ready: boolean): ReadPartPhotos {
  // Keep one request per visible-page item and revision across layout remounts.
  const cache = useMemo(() => new Map<string, { revision: number; promise: Promise<Row[]> }>(), [scope]);

  useEffect(() => {
    if (!ready) return;
    const ids = new Set(rows.map(row => row.id));
    for (const id of cache.keys()) if (!ids.has(id)) cache.delete(id);
  }, [cache, ready, rows]);

  return useCallback((id: string, revision: number) => {
    const existing = cache.get(id);
    if (existing?.revision === revision) return existing.promise;
    const promise = readPartPhotos(id, revision).catch(error => {
      if (cache.get(id)?.promise === promise) cache.delete(id);
      throw error;
    });
    cache.set(id, { revision, promise });
    return promise;
  }, [cache]);
}
