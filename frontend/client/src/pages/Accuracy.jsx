import { useEffect, useState } from 'react';
import PageHead from '../components/PageHead.jsx';
import { StatCard } from '../components/StatCard.jsx';
import EmptyState from '../components/EmptyState.jsx';
import Chip from '../components/Chip.jsx';
import { api } from '../api.js';

const LABEL = {
  TP_EXACT: 'Failed batch, copied exactly',
  TP_NOISY: 'Failed batch, typed with a mistake',
  TN_CLEAN: 'Ordinary stock, never failed',
  TN_COLLIDE: 'Same batch code, different medicine',
  TN_PRODUCT: 'Same medicine, a batch never failed',
};
const EXPECT = {
  TP_EXACT: 'must alert', TP_NOISY: 'must still alert', TN_CLEAN: 'must stay silent',
  TN_COLLIDE: 'must stay silent', TN_PRODUCT: 'must stay silent',
};

export default function Accuracy() {
  const [m, setM] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    api('/api/metrics?n=40').then(setM).catch((e) => setError(e.message));
  }, []);

  if (error) {
    return (
      <>
        <PageHead eyebrow="SCREENING ACCURACY" title="How well the matcher performs" />
        <div className="card"><EmptyState icon="alert" title="Unavailable" message={error} /></div>
      </>
    );
  }
  if (!m) {
    return (
      <>
        <PageHead eyebrow="SCREENING ACCURACY" title="How well the matcher performs" />
        <div className="card"><EmptyState icon="target" title="Measuring" message="Building a labelled test set from the live feed and scoring the matcher…" /></div>
      </>
    );
  }

  return (
    <>
      <PageHead
        eyebrow="SCREENING ACCURACY"
        title="How well the matcher performs"
        sub="Measured against a labelled set built from the live feed — not asserted."
      />

      <div className="notice">
        <b>Where the number comes from.</b> There is no labelled pharmacy dataset for this task, so one is
        constructed from the feed itself: real failed batches that must be caught, and three kinds of near-miss
        that must not raise an alarm. The hard group is <b>same batch code, different medicine</b> — batch numbers
        are reused across companies, and that is where a careless matcher invents findings.
      </div>

      <div className="stats four">
        <StatCard kind="o" icon="target" value={(m.precision * 100).toFixed(1) + '%'} label="Precision" sub="of what we flagged, how much was real" />
        <StatCard kind="" icon="check" value={(m.recall * 100).toFixed(1) + '%'} label="Recall" sub="of what was real, how much we caught" />
        <StatCard kind="i" icon="chart" value={m.f1.toFixed(3)} label="F1 score" sub={`${m.n_items} labelled items`} />
        <StatCard kind={m.auto_band.fp ? 'c' : 'o'} icon="shield" value={String(m.auto_band.fp)} label="False alarms in Confirmed" sub="the number that matters" />
      </div>

      <div className="g11">
        <div className="card">
          <div className="chead"><h3>All alerts</h3></div>
          <div className="ml">
            <div className="mrow"><span>Precision</span><b>{(m.precision * 100).toFixed(1)}%</b></div>
            <div className="mrow"><span>Recall</span><b>{(m.recall * 100).toFixed(1)}%</b></div>
            <div className="mrow"><span>False alarm rate</span><b style={{ color: 'var(--high)' }}>{(m.false_positive_rate * 100).toFixed(1)}%</b></div>
            <div className="mrow"><span>Confusion (tp/fp/tn/fn)</span><b>{m.confusion.tp} / {m.confusion.fp} / {m.confusion.tn} / {m.confusion.fn}</b></div>
          </div>
        </div>
        <div className="card">
          <div className="chead">
            <h3>Confirmed band only</h3>
            <div className="r"><span className="chip o">safety property</span></div>
          </div>
          <div className="ml">
            <div className="mrow"><span>Precision</span><b style={{ color: 'var(--ok)' }}>{(m.auto_band.precision * 100).toFixed(1)}%</b></div>
            <div className="mrow"><span>False positives reaching Confirmed</span><b style={{ color: m.auto_band.fp ? 'var(--crit)' : 'var(--ok)' }}>{m.auto_band.fp}</b></div>
            <div className="mrow"><span>Held back for confirmation instead</span><b style={{ color: 'var(--high)' }}>{m.review_band_alerts}</b></div>
          </div>
          <div className="cbody" style={{ paddingTop: 2, fontSize: 12.5, color: 'var(--muted)', lineHeight: 1.65 }}>
            Uncertain matches are neither suppressed nor auto-actioned. They appear in the{' '}
            <b style={{ color: 'var(--high)' }}>Confirm</b> band, where the pharmacist reads the disagreement and
            decides.
          </div>
        </div>
      </div>

      <div className="card">
        <div className="chead"><h3>By test group</h3></div>
        <div style={{ overflowX: 'auto' }}>
          <table>
            <thead><tr><th>GROUP</th><th>EXPECTED</th><th>ITEMS</th><th>ALERTED</th><th>CORRECT</th></tr></thead>
            <tbody>
              {Object.entries(m.per_population).map(([k, v]) => (
                <tr key={k}>
                  <td><b style={{ fontWeight: 600 }}>{LABEL[k] || k}</b></td>
                  <td className="faint" style={{ fontSize: 12 }}>{EXPECT[k] || ''}</td>
                  <td className="tnum">{v.n}</td>
                  <td className="tnum">{v.flagged}</td>
                  <td><Chip kind={v.correct === v.n ? 'o' : 'h'}>{v.correct}/{v.n}</Chip></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {m.false_positives.length > 0 && (
        <div className="card">
          <div className="chead"><h3>Every false alarm, and why it scored</h3><span className="n">{m.false_positives.length}</span></div>
          <div style={{ overflowX: 'auto' }}>
            <table>
              <thead><tr><th>BATCH</th><th>MEDICINE ON SHELF</th><th>SCORE</th><th>BAND</th><th>REASONING</th></tr></thead>
              <tbody>
                {m.false_positives.map((f, i) => (
                  <tr key={i}>
                    <td className="tnum">{f.batch}</td>
                    <td style={{ fontSize: 12.5 }}>{f.product}</td>
                    <td className="tnum">{(f.score * 100).toFixed(0)}%</td>
                    <td><Chip kind={f.band === 'AUTO' ? 'c' : 'h'}>{f.band === 'AUTO' ? 'Confirmed' : 'Confirm'}</Chip></td>
                    <td className="muted" style={{ fontSize: 12 }}>{f.reasons.map((r, j) => <span key={j}>{r}<br /></span>)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>
  );
}
