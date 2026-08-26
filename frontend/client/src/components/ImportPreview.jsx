import Icon from '../icons/Icon.jsx';
import { num } from '../format.js';

const FIELDS = ['batch_no', 'product_name', 'manufacturer', 'quantity', 'unit', 'unit_price', 'expiry', 'supplier'];
const LABELS = {
  batch_no: 'BATCH NUMBER', product_name: 'MEDICINE', manufacturer: 'MANUFACTURER',
  quantity: 'QUANTITY', unit: 'PACK / UNIT', unit_price: 'PRICE', expiry: 'EXPIRY', supplier: 'SUPPLIER',
};

export default function ImportPreview({ preview, onCommit, onReplace, onCancel, committing }) {
  const p = preview;

  if (!p.ok) {
    return (
      <div className="card" style={{ marginTop: 16, borderColor: '#e8b9bb' }}>
        <div className="chead"><h3 style={{ color: 'var(--crit)' }}>Could not read this file</h3></div>
        <div className="cbody">
          <p style={{ marginBottom: 10 }}>{p.error}</p>
          <p className="faint" style={{ fontSize: 12.5 }}>
            Columns found: <span className="mono">{(p.headers_seen || []).join(', ') || 'none'}</span>
          </p>
          <p className="muted" style={{ fontSize: 12.5, marginTop: 8 }}>
            The file needs a header row containing a batch-number column and a product-name column. Anything above
            that row is ignored, so title and date lines are fine.
          </p>
        </div>
      </div>
    );
  }

  return (
    <>
      <div className="g11" style={{ marginTop: 16 }}>
        <div className="card">
          <div className="chead"><h3>Detected columns</h3><span className="n">header on line {p.header_row}</span></div>
          <div className="cbody">
            {FIELDS.map((f) => (
              <div className="maprow" key={f}>
                <div className="mf">{LABELS[f]}</div>
                <div className={'ma' + (p.mapping[f] ? '' : ' no')}>{p.mapping[f] ? <Icon name="check" /> : '—'}</div>
                <div className={'mc' + (p.mapping[f] ? '' : ' faint')}>{p.mapping[f] || 'not present'}</div>
              </div>
            ))}
            {p.unmatched_columns.length > 0 && (
              <div className="faint" style={{ fontSize: 11.5, marginTop: 10 }}>Ignored: {p.unmatched_columns.join(', ')}</div>
            )}
          </div>
        </div>

        <div className="card">
          <div className="chead"><h3>What will happen</h3></div>
          <div className="ml">
            <div className="mrow"><span>Lines that will be imported</span><b style={{ color: 'var(--ok)' }}>{num(p.total_rows)}</b></div>
            <div className="mrow"><span>Lines skipped, with reasons</span><b style={{ color: p.counts.problems ? 'var(--high)' : 'var(--faint)' }}>{p.counts.problems}</b></div>
            <div className="mrow"><span>Lines showing zero stock</span><b className="faint">{p.counts.zero_quantity}</b></div>
          </div>
          <div className="cbody" style={{ paddingTop: 4 }}>
            <div style={{ display: 'flex', gap: 9, flexWrap: 'wrap' }}>
              <button className="btn" disabled={committing} onClick={onCommit}>Import {num(p.total_rows)} lines</button>
              <button className="btn ghost" disabled={committing} onClick={onReplace}>Replace whole shelf</button>
              <button className="btn ghost" disabled={committing} onClick={onCancel}>Cancel</button>
            </div>
            <p className="faint" style={{ fontSize: 11.5, marginTop: 10, lineHeight: 1.6 }}>
              Importing updates lines that already exist rather than duplicating them, so re-importing the same
              register is safe. <b>Replace</b> retires everything currently on shelf first — use that for a full
              stock-take.
            </p>
          </div>
        </div>
      </div>

      {p.problems.length > 0 && (
        <div className="card" style={{ marginTop: 16 }}>
          <div className="chead"><h3>Lines that will be skipped</h3><span className="n">{p.problems.length}</span></div>
          <div className="cbody">
            {p.problems.map((x, i) => (
              <div className="prob" key={i}>
                <div className="pl">line {x.line}</div>
                <div><b>{x.issue}</b> <span>{x.detail}</span></div>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="card" style={{ marginTop: 16 }}>
        <div className="chead"><h3>Preview</h3><span className="n">first {Math.min(14, p.rows.length)} of {num(p.total_rows)}</span></div>
        <div style={{ overflowX: 'auto' }}>
          <table>
            <thead><tr><th>BATCH</th><th>MEDICINE</th><th>MANUFACTURER</th><th>QTY</th><th>PRICE</th><th>EXPIRY</th></tr></thead>
            <tbody>
              {p.rows.slice(0, 14).map((r, i) => (
                <tr key={i}>
                  <td className="tnum">{r.batch_no}</td>
                  <td style={{ fontSize: 12.5 }}>{r.product_name}</td>
                  <td className="muted" style={{ fontSize: 12 }}>{(r.manufacturer || '—').slice(0, 30)}</td>
                  <td className="tnum">{num(r.quantity)}</td>
                  <td className="tnum">{r.unit_price}</td>
                  <td className="tnum faint">{r.expiry || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}
