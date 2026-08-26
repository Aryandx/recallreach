import { useState } from 'react';
import Chip from './Chip.jsx';
import Icon from '../icons/Icon.jsx';
import { money, num, remaining, sevClass, sevWord } from '../format.js';
import { post } from '../api.js';
import { useAuth } from '../auth/AuthContext.jsx';
import { usePharmacyData } from '../hooks/usePharmacyData.jsx';
import { useToast } from './Toast.jsx';

const DEADLINE_TONE = { I: '', II: ' w', III: ' i' };
const DEADLINE_TEXT = {
  I: 'SALE MUST STOP WITHIN 24 HOURS',
  II: 'ACT WITHIN 10 DAYS',
  III: 'ACT WITHIN 30 DAYS',
};

const ACTIONS = [
  { key: 'QUARANTINE', cls: 'q', icon: 'check', label: 'Quarantine stock' },
  { key: 'RETURN', cls: 'r', icon: 'refresh', label: 'Return to supplier' },
  { key: 'ESCALATE', cls: 'e', icon: 'alert', label: 'Report to Inspector' },
  { key: 'DISMISS', cls: 'd', icon: 'out', label: 'Not a match' },
];

export default function AlertDrawer({ alert, onClose }) {
  const { me, role, pid } = useAuth();
  const { refresh } = usePharmacyData();
  const toast = useToast();
  const [notes, setNotes] = useState('');
  const [busy, setBusy] = useState(false);

  if (!alert) return null;

  const rem = remaining(alert.deadline_at);
  const tone = DEADLINE_TONE[alert.recall_class] ?? ' i';
  const pct = Math.round((alert.score || 0) * 100);
  const done = alert.status !== 'OPEN';
  const canWrite = role === 'owner' || role === 'pharmacist';
  const confirmed = alert.band === 'AUTO';

  const act = async (action) => {
    setBusy(true);
    try {
      await post(`/api/pharmacy/${pid}/ledger`, { alert_id: alert.id, action, notes });
      toast(`Recorded: ${action.toLowerCase()}`);
      onClose();
      await refresh();
    } catch (e) {
      toast(e.message, 'err');
      setBusy(false);
    }
  };

  return (
    <>
      <div className="scrim" onClick={onClose} />
      <aside className="drawer">
        <div className="dhead">
          <Icon name="box" style={{ color: 'var(--ink)' }} />
          <div className="t">BATCH RECORD</div>
          <button className="dclose" onClick={onClose}>
            <Icon name="chev" />
          </button>
        </div>
        <div className="dbody">
          <div className={`deadline${tone}`}>
            <b>{rem.over ? 'OVERDUE' : rem.text}</b>
            <span>
              CLASS {alert.recall_class} · {DEADLINE_TEXT[alert.recall_class] || DEADLINE_TEXT.III}
            </span>
          </div>

          <div className="dsec">
            <Chip kind={sevClass(alert.severity)}>{sevWord(alert.severity)}</Chip>
            <div className="dtitle">{alert.product_name}</div>
            <div className="muted" style={{ fontSize: 13, lineHeight: 1.65 }}>{alert.failure_text}</div>
            <div style={{ marginTop: 10 }}>
              {(alert.failure_tags || []).map((t) => (
                <span className="tag" key={t}>{t}</span>
              ))}
            </div>
          </div>

          <div className="dsec">
            <h4>WHY THIS WAS FLAGGED</h4>
            <div className={`why${confirmed ? ' ok' : ''}`}>
              <div>
                <b>{pct}% overall confidence</b> —{' '}
                {confirmed ? (
                  <span style={{ color: 'var(--ok)' }}>strong match, treat as a real finding</span>
                ) : (
                  <span style={{ color: 'var(--high)' }}>probable match, confirm before acting</span>
                )}
              </div>
              <ul>
                {(alert.reasons || []).map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
              <div className="sigs">
                <span>batch <em>{Math.round(alert.batch_score * 100)}%</em></span>
                <span>name <em>{Math.round(alert.product_score * 100)}%</em></span>
                <span>firm <em>{Math.round(alert.mfr_score * 100)}%</em></span>
              </div>
            </div>
          </div>

          <div className="dsec">
            <h4>BATCH RECORD</h4>
            <dl className="kv">
              <dt>BATCH NUMBER</dt>
              <dd style={{ color: 'var(--crit)', fontWeight: 600 }}>{alert.batch_no}</dd>
              <dt>MANUFACTURER</dt>
              <dd>{alert.manufacturer || 'not stated'}</dd>
              <dt>ON SHELF</dt>
              <dd>{num(alert.quantity)} {alert.unit || ''} · {money(alert.quantity * alert.unit_price)}</dd>
              <dt>SUPPLIER</dt>
              <dd>{alert.supplier || 'not recorded'}</dd>
              <dt>EXPIRY</dt>
              <dd>{alert.expiry || '—'}</dd>
              <dt>REPORTED</dt>
              <dd>{(alert.reported_month || '').slice(0, 7)}</dd>
              <dt>TESTED BY</dt>
              <dd>{alert.tested_by || '—'}</dd>
              <dt>SOURCE</dt>
              <dd>
                {alert.reporting_source || '—'}
                {alert.tab === 'spurious' && <Chip kind="c">SPURIOUS</Chip>}
              </dd>
            </dl>
          </div>

          <div className="dsec">
            <h4>RECORD A DECISION</h4>
            {done ? (
              <div className="muted" style={{ fontSize: 13 }}>
                Already recorded as <b>{alert.status}</b>. The ledger keeps the original entry; add a further entry to correct it.
              </div>
            ) : !canWrite ? (
              <div className="muted" style={{ fontSize: 13 }}>Your role ({role}) is read-only for this pharmacy.</div>
            ) : (
              <>
                <textarea
                  className="notesbox"
                  placeholder="Notes — where the stock was moved, who was informed"
                  value={notes}
                  onChange={(e) => setNotes(e.target.value)}
                />
                <div className="acts">
                  {ACTIONS.map((a) => (
                    <button key={a.key} className={`act ${a.cls}`} disabled={busy} onClick={() => act(a.key)}>
                      <Icon name={a.icon} />
                      {a.label}
                    </button>
                  ))}
                </div>
                <p className="faint" style={{ fontSize: 11.5, marginTop: 11, lineHeight: 1.6 }}>
                  Recorded against <b>{me?.name || me?.email}</b> from your signed-in session — the register's author
                  cannot be set by the browser. Every button writes one timestamped line including the match
                  confidence at the time. Dismissing is recorded too.
                </p>
              </>
            )}
          </div>
        </div>
      </aside>
    </>
  );
}
