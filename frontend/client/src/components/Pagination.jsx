import Icon from '../icons/Icon.jsx';

export default function Pagination({ page, pageCount, start, end, total, onPage, noun = 'entries' }) {
  if (total === 0) return null;
  const lo = Math.max(1, page - 2);
  const hi = Math.min(pageCount, lo + 4);
  const pages = [];
  for (let p = Math.max(1, hi - 4); p <= hi; p++) pages.push(p);

  return (
    <div className="pagerow">
      <div className="info">Showing {start} to {end} of {total} {noun}</div>
      <div className="pager">
        <button className="pgbtn" disabled={page <= 1} onClick={() => onPage(page - 1)}>
          <Icon name="chev" className="i" style={{ transform: 'rotate(180deg)' }} />
        </button>
        {pages.map((p) => (
          <button key={p} className={`pgbtn${p === page ? ' on' : ''}`} onClick={() => onPage(p)}>
            {p}
          </button>
        ))}
        <button className="pgbtn" disabled={page >= pageCount} onClick={() => onPage(page + 1)}>
          <Icon name="chev" />
        </button>
      </div>
    </div>
  );
}
