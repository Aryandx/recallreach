const RING = 148;

export default function Donut({ pct, centreLabel }) {
  const stroke = 9;
  const r = (RING - stroke) / 2 - 2;
  const c = 2 * Math.PI * r;
  const mid = RING / 2;
  return (
    <div className="ring" style={{ width: RING, height: RING }}>
      <svg width={RING} height={RING} viewBox={`0 0 ${RING} ${RING}`}>
        <circle cx={mid} cy={mid} r={r} fill="none" stroke="var(--track)" strokeWidth={stroke} />
        <circle
          cx={mid}
          cy={mid}
          r={r}
          fill="none"
          stroke="var(--ink)"
          strokeWidth={stroke}
          strokeDasharray={c.toFixed(2)}
          strokeDashoffset={(c * (1 - pct / 100)).toFixed(2)}
          style={{ transition: 'stroke-dashoffset .8s cubic-bezier(.4,0,.2,1)' }}
        />
      </svg>
      <div className="lbl">
        <b>
          {pct.toFixed(pct % 1 ? 1 : 0)}
          <i className="pc">%</i>
        </b>
        <span>{centreLabel}</span>
      </div>
    </div>
  );
}
