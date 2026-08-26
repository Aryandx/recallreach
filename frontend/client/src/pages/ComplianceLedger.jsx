import { useMemo, useState } from 'react';
import PageHead from '../components/PageHead.jsx';
import { StatCard } from '../components/StatCard.jsx';
import EmptyState from '../components/EmptyState.jsx';
import Pagination from '../components/Pagination.jsx';
import Chip from '../components/Chip.jsx';
import Icon from '../icons/Icon.jsx';
import { FilterTabs, SearchBox } from '../components/Toolbar.jsx';
import { ledgerChip, num } from '../format.js';
import { useAuth } from '../auth/AuthContext.jsx';
import { usePharmacyData } from '../hooks/usePharmacyData.jsx';
import { usePagination } from '../hooks/usePagination.js';

const ACTION_TABS = [
  { value: 'ALL', label: 'All' },
  { value: 'QUARANTINE', label: 'Quarantined' },
  { value: 'RETURN', label: 'Returned' },
  { value: 'ESCALATE', label: 'Escalated' },
  { value: 'DISMISS', label: 'Dismissed' },
];

export default function ComplianceLedger() {
  const { pid, pharmacy } = useAuth();
  const { ledger } = usePharmacyData();
  const [tab, setTab] = useState('ALL');
  const [q, setQ] = useState('');

  const rows = useMemo(() => {
    const query = q.toLowerCase();
    return ledger.filter((l) => {
      if (tab !== 'ALL' && l.action !== tab) return false;
      if (!query) return true;
      return (
        (l.batch_no || '') + (l.product_name || '') + (l.actor || '') + (l.notes || '')
      ).toLowerCase().includes(query);
    });
  }, [ledger, tab, q]);

  const page = usePagination(rows, 10);
  const quarantineCount = ledger.filter((l) => l.action === 'QUARANTINE').length;

  const openExport = () => window.open(`/api/pharmacy/${pid}/ledger/export`, '_blank');

  return (
    <>
      <PageHead
        eyebrow="COMPLIANCE LEDGER"
        title="The record an inspector reads"
        sub="Append-only. Entries cannot be edited or deleted from the application — a correction is made by adding another entry, the way a paper register is corrected."
        action={
          <>
            <button className="btn ghost" onClick={openExport}>
              <Icon name="file" /> Print Audit Sheet
            </button>
            <button className="btn" onClick={openExport}>
              <Icon name="upload" /> Export Ledger
            </button>
          </>
        }
      />

      <div className="stats three">
        <StatCard icon="book" value={num(ledger.length)} label="Total Logged Actions" sub="Audit compliance chain intact" />
        <StatCard kind="o" icon="box" value={num(quarantineCount)} label="Quarantine Actions" sub="Physically isolated batches" />
        <StatCard icon="shield" value={pharmacy?.name || '—'} label="Store Authority" sub={pharmacy?.licence_no || ''} />
      </div>

      <div className="card">
        <div className="cbody" style={{ paddingBottom: 0 }}>
          <div className="toolbar">
            <SearchBox value={q} onChange={setQ} placeholder="Search by batch, product, reference, or user…" />
            <FilterTabs options={ACTION_TABS} value={tab} onChange={setTab} />
          </div>
        </div>

        {rows.length ? (
          <>
            <div style={{ overflowX: 'auto' }}>
              <table>
                <thead>
                  <tr><th>WHEN (UTC)</th><th>BATCH</th><th>MEDICINE</th><th>ACTION</th><th>RECORDED BY</th><th>MATCH</th><th>NOTES</th></tr>
                </thead>
                <tbody>
                  {page.pageItems.map((l) => (
                    <tr key={l.id}>
                      <td className="tnum faint" style={{ fontSize: 11.5 }}>{(l.created_at || '').replace('T', ' ').slice(0, 19)}</td>
                      <td className="tnum">{l.batch_no || '—'}</td>
                      <td style={{ fontSize: 12.5 }}>{(l.product_name || '—').slice(0, 36)}</td>
                      <td><Chip kind={ledgerChip(l.action)}>{l.action}</Chip></td>
                      <td className="muted" style={{ fontSize: 12 }}>{l.actor}</td>
                      <td className="tnum faint">{l.match_score != null ? Math.round(l.match_score * 100) + '%' : '—'}</td>
                      <td className="muted" style={{ fontSize: 12 }}>{l.notes || ''}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination {...page} onPage={page.setPage} />
          </>
        ) : (
          <EmptyState icon="book" title="No entries yet" message="Act on an alert and the decision is recorded here." />
        )}
      </div>

      <div className="notice" style={{ marginTop: 24 }}>
        This ledger serves as an auditable trail for regulatory inspection and internal compliance review.
      </div>
    </>
  );
}
