export default function PageHead({ eyebrow, title, sub, action }) {
  return (
    <div className="phead">
      <div>
        <div className="eyebrow">{eyebrow}</div>
        <h1>{title}</h1>
        {sub && <p>{sub}</p>}
      </div>
      {action && <div className="pact">{action}</div>}
    </div>
  );
}
