import { num } from '../format.js';

export function BarList({ rows, tone = '' }) {
  const max = Math.max(1, ...rows.map((r) => r[1]));
  return (
    <div className="bars">
      {rows.map(([label, value]) => (
        <div className="bar" key={label}>
          <div className="bl" title={label}>{label}</div>
          <div className="bt">
            <div className={`bf ${tone}`} style={{ width: `${((value / max) * 100).toFixed(1)}%` }} />
          </div>
          <div className="bv">{num(value)}</div>
        </div>
      ))}
    </div>
  );
}

export function Sparkline({ points }) {
  const max = Math.max(1, ...points.map((p) => p.n));
  return (
    <>
      <div className="spark">
        {points.map((p, i) => (
          <i key={i} style={{ height: `${((p.n / max) * 100).toFixed(1)}%` }} title={`${p.month}: ${p.n} records`} />
        ))}
      </div>
      <div className="sparkx">
        <span>{points[0]?.month || ''}</span>
        <span>{points.at(-1)?.month || ''}</span>
      </div>
    </>
  );
}
