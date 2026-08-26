import PageHead from '../components/PageHead.jsx';
import { MetricCell, MetricStrip } from '../components/StatCard.jsx';
import Donut from '../components/Donut.jsx';
import AlertRow from '../components/AlertRow.jsx';
import EmptyState from '../components/EmptyState.jsx';
import Icon from '../icons/Icon.jsx';
import { greeting, money, num, todayLine } from '../format.js';
import { useAuth } from '../auth/AuthContext.jsx';
import { usePharmacyData } from '../hooks/usePharmacyData.jsx';
import { useAlertDrawer } from '../hooks/useAlertDrawer.jsx';
import { useCountdown } from '../hooks/useCountdown.js';

export default function Overview() {
  const { me, pharmacy } = useAuth();
  const { overview, alerts, invTotals, nextRunAt } = usePharmacyData();
  const { open } = useAlertDrawer();
  const nextRunText = useCountdown(nextRunAt);

  const openAlerts = alerts.filter((a) => a.status === 'OPEN');
  const crit = openAlerts.filter((a) => a.severity === 'CRITICAL');
  const review = openAlerts.filter((a) => a.band === 'REVIEW');
  const sch = overview.scheduler || {};
  const s = overview.last_sync || {};

  const totalLines = invTotals?.lines ?? overview.lines ?? 0;
  const stockValue = invTotals?.value ?? 0;
  const flagged = new Set(openAlerts.map((a) => a.inventory_id));
  const reviewLines = new Set(review.map((a) => a.inventory_id)).size;
  const clear = Math.max(0, totalLines - flagged.size);
  const pct = totalLines ? (clear / totalLines) * 100 : 0;

  return (
    <>
      <PageHead
        eyebrow={todayLine(pharmacy)}
        title={`${greeting()}, ${(me?.name || '').split(' ')[0] || 'there'}`}
        sub="A focused view of what changed, what is at risk, and what needs a documented decision today."
      />

      <MetricStrip>
        <MetricCell
          kind={crit.length ? 'c' : ''}
          icon="alert"
          value={crit.length}
          label="Critical recalls"
          sub={crit.length ? `stop sale within 24h · ${crit[0].batch_no}` : 'none outstanding'}
        />
        <MetricCell
          kind={openAlerts.length ? 'h' : ''}
          icon="bell"
          value={openAlerts.length}
          label="Open alerts"
          sub={review.length ? `${review.length} awaiting your confirmation` : 'all confidently matched'}
        />
        {totalLines ? (
          <MetricCell kind="" icon="scan" value={pct.toFixed(1)} unit="%" label="Shelf clear" sub={`${num(clear)} of ${num(totalLines)} lines`} />
        ) : (
          <MetricCell kind="" icon="scan" value="—" label="Shelf clear" sub="no stock registered yet" />
        )}
        <MetricCell kind="" icon="chart" value={money(overview.value_at_risk)} label="Value under alert" sub={`of ${money(stockValue)} on shelf`} />
      </MetricStrip>

      <div className="g21">
        <div className="card">
          <div className="chead">
            <h3>Regulatory attention required</h3>
            <span className="n">{openAlerts.length} item{openAlerts.length === 1 ? '' : 's'}</span>
            <div className="r">
              <a className="clink" href="#/alerts">View all <Icon name="out" /></a>
            </div>
          </div>
          <div className="csub">Prioritised by recall class, then by how soon the law requires action.</div>
          {openAlerts.length ? (
            <div className="rows">
              {openAlerts.slice(0, 6).map((a) => (
                <AlertRow key={a.id} alert={a} onOpen={open} />
              ))}
            </div>
          ) : totalLines ? (
            <EmptyState icon="check" title="Nothing needs action" message={`All ${num(totalLines)} stock lines were screened and none match a published CDSCO failure.`} />
          ) : (
            <EmptyState icon="upload" title="No stock registered" message="Import a purchase register to start screening. Nothing can be checked until there is a shelf to check." />
          )}
        </div>

        <div>
          <div className="card" style={{ marginBottom: 16 }}>
            <div className="chead">
              <h3>Screening coverage</h3>
              <span className="n">live</span>
            </div>
            {totalLines ? (
              <div className="donut">
                <Donut pct={pct} centreLabel="CLEAR" />
                <div className="dstat">
                  <div className="big">{num(clear)} <em>of {num(totalLines)} lines clear</em></div>
                  <div className="pbar">
                    <i style={{ width: `${pct}%`, background: 'var(--ok)' }} />
                    <i style={{ width: `${(reviewLines / totalLines) * 100}%`, background: 'var(--high)' }} />
                    <i style={{ flex: 1, background: 'var(--crit)' }} />
                  </div>
                  <div className="dlegend">
                    <span><i style={{ background: 'var(--ok)' }} />{num(clear)} clear</span>
                    <span><i style={{ background: 'var(--high)' }} />{num(reviewLines)} review</span>
                    <span><i style={{ background: 'var(--crit)' }} />{num(flagged.size - reviewLines)} flagged</span>
                  </div>
                </div>
              </div>
            ) : (
              <EmptyState icon="scan" title="Nothing to screen yet" message={`Import a purchase register and every line is checked against ${num(overview.feed_records)} published batch records.`} />
            )}
          </div>

          <div className="card">
            <div className="chead">
              <h3>Monitoring</h3>
              <div className="r">
                <span className={`chip ${sch.enabled ? 'o' : 'n'}`}>{sch.enabled ? 'Active' : 'Paused'}</span>
              </div>
            </div>
            <div className="ml">
              <div className="mrow"><span>Next automatic check</span><b>{nextRunText}</b></div>
              <div className="mrow"><span>Refresh interval</span><b>every {sch.interval_hours ?? '—'} h</b></div>
              <div className="mrow"><span>CDSCO records held</span><b>{num(overview.feed_records)}</b></div>
              <div className="mrow"><span>Last fetch</span><b>{s.fetch_seconds ?? '—'}s · {s.months_fetched ?? 0} months</b></div>
              <div className="mrow"><span>Value under alert</span><b style={{ color: 'var(--crit)' }}>{money(overview.value_at_risk)}</b></div>
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
