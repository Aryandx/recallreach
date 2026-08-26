import { useEffect, useState } from 'react';
import PageHead from '../components/PageHead.jsx';
import EmptyState from '../components/EmptyState.jsx';
import Chip from '../components/Chip.jsx';
import { api } from '../api.js';
import { sevClass, sevWord } from '../format.js';
import { useSearchQuery } from '../hooks/useSearchQuery.jsx';

export default function BatchLookup() {
  const { q } = useSearchQuery();
  const [feed, setFeed] = useState([]);

  useEffect(() => {
    const id = setTimeout(() => {
      api(`/api/feed?limit=80&q=${encodeURIComponent(q)}`).then(setFeed).catch(() => setFeed([]));
    }, 220);
    return () => clearTimeout(id);
  }, [q]);

  return (
    <>
      <PageHead
        eyebrow="BATCH LOOKUP"
        title="Search the CDSCO source data"
        sub="Every row is retrieved directly from cdscoonline.gov.in. Nothing here is authored by us — we clean it and match it."
      />

      <div className="card">
        <div className="chead">
          <h3>Published records</h3>
          <span className="n">{feed.length} shown{q ? ` for "${q}"` : ''}</span>
          <div className="r faint" style={{ fontSize: 12 }}>search from the bar above</div>
        </div>
        {feed.length ? (
          <div style={{ overflowX: 'auto' }}>
            <table>
              <thead>
                <tr><th>SEVERITY</th><th>PRODUCT</th><th>BATCH</th><th>MANUFACTURER</th><th>PUBLISHED FINDING</th><th>MONTH</th><th>TESTED BY</th></tr>
              </thead>
              <tbody>
                {feed.map((f) => (
                  <tr key={f.uid}>
                    <td><Chip kind={sevClass(f.severity)}>{sevWord(f.severity)}</Chip></td>
                    <td style={{ fontSize: 12.5 }}>{(f.product_name || '').slice(0, 44)}</td>
                    <td className="tnum">
                      {f.batch_no}
                      {!f.matchable && <div className="faint" style={{ fontSize: 10 }}>not a usable code</div>}
                    </td>
                    <td className="muted" style={{ fontSize: 12 }}>{(f.manufacturer || '—').slice(0, 28)}</td>
                    <td className="muted" style={{ fontSize: 12 }}>{(f.failure_text || '').slice(0, 56)}</td>
                    <td className="tnum faint">{(f.reported_month || '').slice(0, 7)}</td>
                    <td className="faint" style={{ fontSize: 11.5 }}>{(f.tested_by || '—').slice(0, 20)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState icon="search" title="No records match" message="Try a batch number, medicine or firm name." />
        )}
      </div>
    </>
  );
}
