import { useEffect } from 'react';
import PageHead from '../components/PageHead.jsx';
import { StatCard } from '../components/StatCard.jsx';
import EmptyState from '../components/EmptyState.jsx';
import { BarList, Sparkline } from '../components/BarList.jsx';
import Chip from '../components/Chip.jsx';
import { money, num } from '../format.js';
import { usePharmacyData } from '../hooks/usePharmacyData.jsx';
import { useCountdown } from '../hooks/useCountdown.js';

export default function Reports() {
  const { stats, loadStats, nextRunAt } = usePharmacyData();
  const nextRunText = useCountdown(nextRunAt);

  useEffect(() => {
    loadStats();
  }, [loadStats]);

  if (!stats) {
    return (
      <>
        <PageHead eyebrow="REPORTS" title="Operational picture" />
        <div className="card"><EmptyState icon="chart" title="Loading" message="Computing live figures…" /></div>
      </>
    );
  }

  const { pharmacy: ph, feed: fd, system: sy, scheduler: sc } = stats;

  return (
    <>
      <PageHead
        eyebrow="REPORTS"
        title="Operational picture"
        sub="Everything on this page is queried live. There are no stored counters, because a stored counter drifts from the truth and then quietly lies."
      />

      <div className="stats four">
        <StatCard kind="o" icon="check" value={(sy.reliability_percent ?? '—') + '%'} label="Sync reliability" sub={`${sy.runs_ok}/${sy.runs_total} runs succeeded`} />
        <StatCard kind="i" icon="clock" value={(sy.avg_fetch_seconds ?? '—') + 's'} label="Average fetch" sub={`fastest ${sy.fastest_fetch_seconds ?? '—'}s`} />
        <StatCard kind="" icon="scan" value={(sy.coverage_percent ?? '—') + '%'} label="Feed coverage" sub="months retrieved of months published" />
        <StatCard kind="h" icon="alert" value={num(ph.overdue)} label="Overdue decisions" sub={`${ph.due_24h} due within 24h`} />
      </div>

      <div className="g11">
        <div className="card">
          <div className="chead"><h3>This pharmacy</h3></div>
          <div className="ml">
            <div className="mrow"><span>Stock lines watched</span><b>{num(ph.lines)}</b></div>
            <div className="mrow"><span>Units on shelf</span><b>{num(ph.units)}</b></div>
            <div className="mrow"><span>Stock value</span><b>{money(ph.stock_value)}</b></div>
            <div className="mrow"><span>Value under alert</span><b style={{ color: 'var(--crit)' }}>{money(ph.value_at_risk)}</b></div>
            <div className="mrow"><span>Alerts raised, all time</span><b>{num(ph.alerts_total)}</b></div>
            <div className="mrow"><span>Still open</span><b style={{ color: ph.alerts_open ? 'var(--crit)' : 'var(--ok)' }}>{num(ph.alerts_open)}</b></div>
            <div className="mrow"><span>Median time from alert to decision</span><b>{ph.median_response_minutes != null ? ph.median_response_minutes + ' min' : '—'}</b></div>
            <div className="mrow"><span>Ledger entries</span><b>{num(ph.ledger_entries)}</b></div>
          </div>
        </div>

        <div className="card">
          <div className="chead">
            <h3>Automatic monitoring</h3>
            <div className="r"><span className={`chip ${sc.enabled ? 'o' : 'n'}`}>{sc.enabled ? 'Active' : 'Paused'}</span></div>
          </div>
          <div className="ml">
            <div className="mrow"><span>Refresh interval</span><b>every {sc.interval_hours} h</b></div>
            <div className="mrow"><span>Next check</span><b>{nextRunText}</b></div>
            <div className="mrow"><span>Checks this session</span><b>{sc.runs_completed}</b></div>
            <div className="mrow"><span>Live browsers connected</span><b>{sc.subscribers}</b></div>
            <div className="mrow"><span>Signed-in sessions</span><b>{sy.sessions_active}</b></div>
            <div className="mrow"><span>Server uptime</span><b>{Math.floor(sc.uptime_seconds / 60)} min</b></div>
            <div className="mrow"><span>Last error</span><b className={sc.last_error ? '' : 'faint'} style={sc.last_error ? { color: 'var(--crit)' } : undefined}>{sc.last_error || 'none'}</b></div>
          </div>
        </div>
      </div>

      <div className="card">
        <div className="chead"><h3>National feed — records published per month</h3><span className="n">last {fd.by_month.length} months</span></div>
        <Sparkline points={fd.by_month} />
      </div>

      <div className="g11">
        <div className="card">
          <div className="chead"><h3>Records by year</h3></div>
          <BarList rows={fd.by_year.map((y) => [y.year, y.n])} />
        </div>
        <div className="card">
          <div className="chead"><h3>Most common failed tests</h3></div>
          <BarList rows={fd.top_failures.slice(0, 8)} tone="h" />
        </div>
      </div>

      <div className="g11">
        <div className="card">
          <div className="chead"><h3>Firms with most failed batches</h3><span className="n">national, all years</span></div>
          <BarList rows={fd.top_firms.map((f) => [f.name.slice(0, 26), f.n])} tone="c" />
        </div>
        <div className="card">
          <div className="chead"><h3>Feed composition</h3></div>
          <div className="ml">
            <div className="mrow"><span>Total records held</span><b>{num(fd.total)}</b></div>
            <div className="mrow"><span>Usable for matching</span><b style={{ color: 'var(--ok)' }}>{num(fd.matchable)}</b></div>
            <div className="mrow"><span>Placeholder batch codes, excluded</span><b style={{ color: 'var(--high)' }}>{num(fd.unmatchable)}</b></div>
            <div className="mrow"><span>Spurious-drug records</span><b>{num(fd.spurious)}</b></div>
            <div className="mrow"><span>Distinct products</span><b>{num(fd.distinct_products)}</b></div>
            <div className="mrow"><span>Distinct manufacturers</span><b>{num(fd.distinct_firms)}</b></div>
            <div className="mrow"><span>Class I — stop sale in 24h</span><b style={{ color: 'var(--crit)' }}>{num(fd.by_class.I)}</b></div>
            <div className="mrow"><span>Class II — 10 days</span><b style={{ color: 'var(--high)' }}>{num(fd.by_class.II)}</b></div>
            <div className="mrow"><span>Class III — 30 days</span><b style={{ color: 'var(--info)' }}>{num(fd.by_class.III)}</b></div>
          </div>
        </div>
      </div>

      <div className="card">
        <div className="chead"><h3>Data repairs on the last run</h3><span className="n">measured, not estimated</span></div>
        <div className="ml">
          <div className="mrow"><span>Batch codes containing whitespace or a line break</span><b>{num(sy.repairs.batch_repaired)}</b></div>
          <div className="mrow"><span>Text repaired after a failed encoding hop</span><b>{num(sy.repairs.mojibake_repaired)}</b></div>
          <div className="mrow"><span>Duplicate records removed</span><b>{num(sy.repairs.duplicates)}</b></div>
          <div className="mrow"><span>Placeholder batch codes found</span><b>{num(sy.repairs.unmatchable_batch)}</b></div>
        </div>
      </div>

      <div className="card">
        <div className="chead"><h3>Recent automated runs</h3></div>
        <div style={{ overflowX: 'auto' }}>
          <table>
            <thead><tr><th>STARTED</th><th>RESULT</th><th>FETCH</th><th>MONTHS</th><th>RECORDS</th><th>NEW</th><th>ALERTS</th><th>EMAILS</th></tr></thead>
            <tbody>
              {sy.recent_runs.map((r, i) => (
                <tr key={i}>
                  <td className="tnum faint" style={{ fontSize: 11.5 }}>{(r.started_at || '').replace('T', ' ').slice(0, 19)}</td>
                  <td>{r.ok ? <Chip kind="o">OK</Chip> : <Chip kind="c">Failed</Chip>}</td>
                  <td className="tnum">{r.fetch_seconds ?? '—'}s</td>
                  <td className="tnum">{r.months_fetched ?? '—'}</td>
                  <td className="tnum">{num(r.clean_records)}</td>
                  <td className={'tnum' + (r.new_records ? '' : ' faint')}>{r.new_records ?? 0}</td>
                  <td className="tnum" style={{ color: r.alerts_opened ? 'var(--crit)' : 'var(--faint)' }}>{r.alerts_opened ?? 0}</td>
                  <td className="tnum faint">{r.emails_sent ?? 0}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}
