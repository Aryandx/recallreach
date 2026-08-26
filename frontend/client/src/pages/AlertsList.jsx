import PageHead from '../components/PageHead.jsx';
import AlertRow from '../components/AlertRow.jsx';
import EmptyState from '../components/EmptyState.jsx';
import Pagination from '../components/Pagination.jsx';
import { usePharmacyData } from '../hooks/usePharmacyData.jsx';
import { useAlertDrawer } from '../hooks/useAlertDrawer.jsx';
import { useSearchQuery } from '../hooks/useSearchQuery.jsx';
import { usePagination } from '../hooks/usePagination.js';

export default function AlertsList({ eyebrow, title, sub, statusFilter }) {
  const { alerts } = usePharmacyData();
  const { open } = useAlertDrawer();
  const { q } = useSearchQuery();

  const query = q.toLowerCase();
  const base = statusFilter === 'OPEN' ? alerts.filter((a) => a.status === 'OPEN') : alerts;
  const rows = base.filter(
    (a) => !query || (a.product_name + a.batch_no + (a.manufacturer || '')).toLowerCase().includes(query),
  );
  const openRows = rows.filter((a) => a.status === 'OPEN');
  const closedRows = rows.filter((a) => a.status !== 'OPEN');
  const showSections = statusFilter !== 'OPEN';

  const openPage = usePagination(openRows, 8);
  const closedPage = usePagination(closedRows, 8);

  return (
    <>
      <PageHead eyebrow={eyebrow} title={title} sub={sub} />

      <div className="notice">
        <b>Reading the match column.</b> <b style={{ color: 'var(--ok)' }}>Confirmed</b> means the batch code,
        medicine name and manufacturer all agree — treat it as a real finding.{' '}
        <b style={{ color: 'var(--high)' }}>Confirm</b> means the batch code matches but the medicine or firm does
        not. Batch codes are reused across companies, so these are shown to you rather than acted on. Open one to
        see exactly why it scored as it did.
      </div>

      <div className="card" style={{ marginBottom: showSections ? 16 : 24 }}>
        <div className="chead">
          <h3>{showSections ? 'Open' : 'Alerts'}</h3>
          <span className="n">{openRows.length}</span>
        </div>
        {openRows.length ? (
          <>
            <div className="rows">
              {openPage.pageItems.map((a) => (
                <AlertRow key={a.id} alert={a} onOpen={open} />
              ))}
            </div>
            <Pagination {...openPage} onPage={openPage.setPage} noun="alerts" />
          </>
        ) : (
          <EmptyState icon="check" title="No open alerts" message="Everything raised so far has been dealt with." />
        )}
      </div>

      {showSections && closedRows.length > 0 && (
        <div className="card">
          <div className="chead">
            <h3>Resolved</h3>
            <span className="n">{closedRows.length}</span>
            <div className="r faint" style={{ fontSize: 12 }}>decisions are kept in the ledger</div>
          </div>
          <div className="rows">
            {closedPage.pageItems.map((a) => (
              <AlertRow key={a.id} alert={a} onOpen={open} />
            ))}
          </div>
          <Pagination {...closedPage} onPage={closedPage.setPage} noun="alerts" />
        </div>
      )}
    </>
  );
}
