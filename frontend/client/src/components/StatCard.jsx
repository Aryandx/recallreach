import Icon from '../icons/Icon.jsx';

export function StatCard({ kind = '', icon, value, label, sub }) {
  return (
    <div className={`stat ${kind}`}>
      <div className="stext">
        <div className="snum">{value}</div>
        <div className="slab">{label}</div>
        {sub && <div className="ssub">{sub}</div>}
      </div>
      <div className="stile">
        <Icon name={icon} />
      </div>
    </div>
  );
}

export function MetricStrip({ children }) {
  return <div className="metrics">{children}</div>;
}

export function MetricCell({ kind = '', icon, value, unit, label, sub }) {
  return (
    <div className={`metric-cell ${kind}`}>
      <div className="mtop">
        <Icon name={icon} />
        <span className="k">{label}</span>
      </div>
      <div className="mval">
        {value}
        {unit && <span className="unit">{unit}</span>}
      </div>
      <div className="msub">{sub}</div>
    </div>
  );
}
