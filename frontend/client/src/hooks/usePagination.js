import { useMemo, useState } from 'react';

export function usePagination(items, pageSize = 10) {
  const [page, setPage] = useState(1);
  const total = items.length;
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  const clamped = Math.min(page, pageCount);
  const start = (clamped - 1) * pageSize;
  const pageItems = useMemo(() => items.slice(start, start + pageSize), [items, start, pageSize]);

  return {
    page: clamped,
    pageCount,
    pageItems,
    total,
    start: total ? start + 1 : 0,
    end: Math.min(start + pageSize, total),
    setPage,
  };
}
