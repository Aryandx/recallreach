import PageHead from '../components/PageHead.jsx';
import { StatCard } from '../components/StatCard.jsx';
import EmptyState from '../components/EmptyState.jsx';
import Pagination from '../components/Pagination.jsx';
import Chip from '../components/Chip.jsx';
import { money, num } from '../format.js';
import { usePharmacyData } from '../hooks/usePharmacyData.jsx';
import { useSearchQuery } from '../hooks/useSearchQuery.jsx';
import { usePagination } from '../hooks/usePagination.js';

export default function Inventory() {
  const { inventory } = usePharmacyData();
  const { q } = useSearchQuery();

  const query = q.toLowerCase();
  const rows = inventory.filter(
    (i) => !query || (i.product_name + i.batch_no + (i.manufacturer || '')).toLowerCase().includes(query),
  );
  const onShelf = rows.filter((i) => i.status === 'ON_SHELF');
  const value = onShelf.reduce((sum, i) => sum + i.quantity * i.unit_price, 0);
  const page = usePagination(rows, 12);

  return (
    <>
      <PageHead
        eyebrow="MY INVENTORY"
        title="Stock currently watched"
        sub="Every line here is re-screened against the whole national feed on each check, not only when it was added."
      />

      <div className="stats four">
        <StatCard kind="" icon="box" value={num(onShelf.length)} label="Stock lines" sub="on shelf" />
        <StatCard kind="i" icon="scan" value={num(onShelf.reduce((s, i) => s + i.quantity, 0))} label="Units" sub="total quantity" />
        <StatCard kind="o" icon="chart" value={money(value)} label="Stock value" sub="at selling price" />
        <StatCard kind="c" icon="alert" value={num(rows.filter((i) => i.open_alerts > 0).length)} label="Lines flagged" sub="need a decision" />
      </div>

      <div className="card">
        <div className="chead">
          <h3>Shelf register</h3>
          <span className="n">{rows.length} shown</span>
        </div>
        {rows.length ? (
          <>
            <div style={{ overflowX: 'auto' }}>
              <table>
                <thead>
                  <tr>
                    <th>MEDICINE</th><th>BATCH</th><th>MANUFACTURER</th><th>QTY</th><th>VALUE</th><th>EXPIRY</th><th>STATUS</th>
                  </tr>
                </thead>
                <tbody>
                  {page.pageItems.map((i) => (
                    <tr key={i.id}>
                      <td><b style={{ fontWeight: 600 }}>{i.product_name}</b></td>
                      <td className="tnum">{i.batch_no}</td>
                      <td className="muted" style={{ fontSize: 12 }}>{(i.manufacturer || '—').slice(0, 34)}</td>
                      <td className="tnum">{num(i.quantity)} <span className="faint">{i.unit || ''}</span></td>
                      <td className="tnum">{money(i.quantity * i.unit_price)}</td>
                      <td className="tnum faint">{i.expiry || '—'}</td>
                      <td>
                        {i.open_alerts > 0 ? (
                          <Chip kind="c">{i.open_alerts} alert{i.open_alerts > 1 ? 's' : ''}</Chip>
                        ) : i.status === 'ON_SHELF' ? (
                          <Chip kind="o">Clear</Chip>
                        ) : (
                          <Chip kind="n" flat>{i.status}</Chip>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination {...page} onPage={page.setPage} noun="lines" />
          </>
        ) : (
          <EmptyState icon="box" title="No stock registered" message="Import a purchase register to start screening." />
        )}
      </div>
    </>
  );
}
