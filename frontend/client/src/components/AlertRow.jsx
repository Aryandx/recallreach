import Chip from './Chip.jsx';
import Icon from '../icons/Icon.jsx';
import { num, remaining, sevClass, sevWord } from '../format.js';

export default function AlertRow({ alert, onOpen }) {
  const rem = remaining(alert.deadline_at);
  const pct = Math.round((alert.score || 0) * 100);
  const confirmed = alert.band === 'AUTO';
  return (
    <div className={`row ${sevClass(alert.severity)}`} onClick={() => onOpen(alert.id)}>
      <div className="rtile">
        <Icon name="box" />
      </div>
      <div className="rmain">
        <div className="rtitle">
          <b>{alert.product_name}</b>
          <Chip kind={sevClass(alert.severity)}>{sevWord(alert.severity)}</Chip>
          {alert.status !== 'OPEN' && <Chip kind="n" flat>{alert.status}</Chip>}
        </div>
        <div className="rmeta">
          {alert.batch_no} · {alert.manufacturer || 'firm not stated'} · {num(alert.quantity)} {alert.unit || 'units'} on hand
        </div>
      </div>
      <div className="rside">
        <div>
          <Chip kind={confirmed ? 'o' : 'h'}>{confirmed ? 'Confirmed' : 'Confirm'}</Chip>
          <div className="lab tnum">{pct}% match</div>
        </div>
        <div>
          <div
            className="tnum"
            style={{
              fontSize: 12.5,
              fontWeight: 600,
              color: rem.over ? 'var(--crit)' : rem.hours < 24 ? 'var(--high)' : 'var(--muted)',
            }}
          >
            {rem.text}
          </div>
          <div className="lab">Class {alert.recall_class} recall</div>
        </div>
        <span className="chev">
          <Icon name="chev" />
        </span>
      </div>
    </div>
  );
}
