import { useCallback, useEffect, useState } from 'react';
import PageHead from '../components/PageHead.jsx';
import Icon from '../icons/Icon.jsx';
import EmptyState from '../components/EmptyState.jsx';
import { useAuth } from '../auth/AuthContext.jsx';
import { usePharmacyData } from '../hooks/usePharmacyData.jsx';
import { api, post } from '../api.js';
import { num } from '../format.js';

const ts = (iso) => String(iso || '').replace('T', ' ').slice(0, 16);

export default function Settings() {
  const { me, pid, role, pharmacy } = useAuth();
  const { overview } = usePharmacyData();
  const sch = overview.scheduler || {};
  const owner = role === 'owner';

  return (
    <>
      <PageHead
        eyebrow="SETTINGS"
        title="Account, team &amp; access"
        sub="Who can open this workspace, the sessions your account is holding, and where its data is kept."
      />

      <div className="g11">
        <div className="card">
          <div className="chead"><h3>Signed in as</h3></div>
          <div className="ml">
            <div className="mrow"><span>Name</span><b>{me?.name || '—'}</b></div>
            <div className="mrow"><span>Email</span><b>{me?.email}</b></div>
            <div className="mrow"><span>Role</span><b>{role}</b></div>
            <div className="mrow"><span>Auth source</span><b>{me?.source}</b></div>
          </div>
        </div>

        <div className="card">
          <div className="chead"><h3>Pharmacy</h3></div>
          <div className="ml">
            <div className="mrow"><span>Name</span><b>{pharmacy?.name || '—'}</b></div>
            <div className="mrow"><span>Licence number</span><b>{pharmacy?.licence_no || '—'}</b></div>
            <div className="mrow"><span>City</span><b>{pharmacy?.city || '—'}</b></div>
            <div className="mrow"><span>Inspector email</span><b>{pharmacy?.inspector_email || '—'}</b></div>
          </div>
        </div>
      </div>

      <div className="g11">
        <Sessions />
        <Invites pid={pid} owner={owner} />
      </div>

      <div className="g11">
        <CloudCopy owner={owner} />
        <div className="card">
          <div className="chead"><h3>Monitoring schedule</h3></div>
          <div className="ml">
            <div className="mrow"><span>Status</span><b>{sch.enabled ? 'Active' : 'Paused'}</b></div>
            <div className="mrow"><span>Refresh interval</span><b>every {sch.interval_hours ?? '—'} h</b></div>
            <div className="mrow"><span>Runs completed</span><b>{num(sch.runs_completed ?? 0)}</b></div>
          </div>
        </div>
      </div>
    </>
  );
}

/* ── sessions ─────────────────────────────────────────────────────────────
   Shown so a person can see for themselves that a session is a revocable row
   in a database, not merely a cookie their browser happens to be holding. */

function Sessions() {
  const [rows, setRows] = useState(null);
  const [err, setErr] = useState('');

  useEffect(() => {
    api('/api/auth/sessions').then(setRows).catch((e) => setErr(e.message));
  }, []);

  const revoke = async () => {
    if (!window.confirm('This signs you out everywhere, including this tab. Continue?')) return;
    try {
      await post('/api/auth/sessions/revoke', {});
    } catch {
      /* the cookie is gone either way */
    }
    window.location.reload();
  };

  return (
    <div className="card">
      <div className="chead"><h3>Your sessions</h3>
        {rows && <span className="n">{rows.length}</span>}</div>
      <div className="cbody">
        {err && <EmptyState icon="clock" title="Unavailable" message={err} />}
        {!err && !rows && <EmptyState icon="clock" title="Loading" message="Reading your sessions." />}
        {rows && (
          <>
            <p className="muted" style={{ fontSize: 13, lineHeight: 1.6, marginBottom: 'var(--s4)' }}>
              Each row is a signed-in device. Ending them signs that device out at once.
            </p>
            <div style={{ overflowX: 'auto' }}>
              <table>
                <thead><tr><th>SIGNED IN</th><th>EXPIRES</th><th /></tr></thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.created_at + r.expires_at}>
                      <td className="tnum">{ts(r.created_at)}</td>
                      <td className="tnum">{ts(r.expires_at)}</td>
                      <td>{r.current && <span className="chip i">this device</span>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <button className="btn ghost" style={{ marginTop: 'var(--s5)' }} onClick={revoke}>
              <Icon name="exit" /> Sign out of all {rows.length} session{rows.length === 1 ? '' : 's'}
            </button>
          </>
        )}
      </div>
    </div>
  );
}

/* ── invites ──────────────────────────────────────────────────────────────
   An owner adds a colleague without ever learning their password. The plain
   code is shown once, at the moment it is minted; only a SHA-256 digest is
   stored, so it cannot be read back afterwards. */

function Invites({ pid, owner }) {
  const [rows, setRows] = useState([]);
  const [role, setRole] = useState('pharmacist');
  const [made, setMade] = useState(null);
  const [err, setErr] = useState('');

  const load = useCallback(() => {
    if (!pid || !owner) return;
    api(`/api/pharmacy/${pid}/invites`).then(setRows).catch(() => setRows([]));
  }, [pid, owner]);

  useEffect(load, [load]);

  const mint = async () => {
    setErr('');
    try {
      setMade(await post(`/api/pharmacy/${pid}/invites`, { role }));
      load();
    } catch (e) {
      setErr(e.message);
    }
  };

  return (
    <div className="card">
      <div className="chead"><h3>Invite a colleague</h3></div>
      <div className="cbody">
        {!owner ? (
          <EmptyState icon="shield" title="Owners only"
            message="Only an owner of this pharmacy can invite people." />
        ) : (
          <>
            <p className="muted" style={{ fontSize: 13, lineHeight: 1.6 }}>
              Generate a code and hand it over. Your colleague enters it on the
              <b> Create account</b> tab and chooses their own password, so you never handle it.
              Each code works once and expires after 7 days.
            </p>

            <label className="flabel" htmlFor="invRole">ROLE</label>
            <select id="invRole" value={role} onChange={(e) => setRole(e.target.value)}>
              <option value="pharmacist">Pharmacist — screens stock, acts on alerts</option>
              <option value="inspector">Inspector — read only</option>
              <option value="owner">Owner — full control, can invite others</option>
            </select>

            <button className="btn" id="mkInvite" style={{ marginTop: 'var(--s4)' }} onClick={mint}>
              <Icon name="shield" /> Generate invite code
            </button>
            {err && <div className="lerr">{err}</div>}

            {made && (
              <>
                <div className="codebox">
                  <b>{made.code}</b>
                  <button
                    className="btn ghost"
                    onClick={() => navigator.clipboard?.writeText(made.code)}
                  >Copy</button>
                </div>
                <p className="muted" style={{ fontSize: 12, marginTop: 'var(--s2)' }}>
                  Shown once. Only a hash is stored, so it cannot be read back — generate a
                  new one if it is lost.
                </p>
              </>
            )}

            {rows.length > 0 && (
              <div style={{ overflowX: 'auto', marginTop: 'var(--s6)' }}>
                <table>
                  <thead><tr><th>ROLE</th><th>CREATED</th><th>STATUS</th></tr></thead>
                  <tbody>
                    {rows.map((r, i) => (
                      <tr key={i}>
                        <td>{r.role}</td>
                        <td className="tnum">{ts(r.created_at)}</td>
                        <td>
                          <span className={`chip ${r.status === 'open' ? 'i' : r.status === 'used' ? 'o' : 'n'}`}>
                            {r.status}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

/* ── cloud copy ───────────────────────────────────────────────────────────
   Administrative, not operational: the shelf is screened from local storage
   whether or not Atlas is reachable, which is why this lives here and not on
   the dashboard. */

function CloudCopy({ owner }) {
  const [s, setS] = useState(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api('/api/mongo/status').then(setS).catch(() => setS({ enabled: false }));
  }, []);
  useEffect(load, [load]);

  const sync = async () => {
    setBusy(true);
    try {
      await post('/api/mongo/sync', {});
      load();
    } catch {
      /* status will show the error */
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="card">
      <div className="chead"><h3>Cloud copy</h3>
        {s?.connected && <span className="n">MongoDB</span>}</div>
      <div className="cbody">
        {!s && <EmptyState icon="refresh" title="Checking" message="Asking the server." />}
        {s && !s.enabled && (
          <EmptyState icon="info" title="Not configured"
            message="Set MONGODB_URI in .env to keep a live copy of this workspace in the cloud." />
        )}
        {s && s.enabled && (
          <>
            <p className="muted" style={{ fontSize: 13, lineHeight: 1.6 }}>
              {s.connected
                ? <>Connected to <b className="mono">{s.host}</b>, database <b className="mono">{s.database}</b>.
                   Every account, log line, imported row and decision is copied there as it happens.</>
                : <><b>Not reachable.</b> The pharmacy is unaffected — screening runs on local
                   storage. {s.last_error}</>}
            </p>
            {s.connected && (
              <div style={{ overflowX: 'auto', marginTop: 'var(--s4)' }}>
                <table>
                  <thead><tr><th>COLLECTION</th><th>DOCUMENTS</th></tr></thead>
                  <tbody>
                    {Object.entries(s.collections || {}).filter(([, n]) => n >= 0).map(([k, n]) => (
                      <tr key={k}><td>{k}</td><td className="tnum">{num(n)}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <p className="muted" style={{ fontSize: 12, marginTop: 'var(--s4)' }}>
              {num(s.writes_ok)} copied, {num(s.writes_failed)} failed, {num(s.queued)} waiting.
            </p>
            {owner && s.connected && (
              <button className="btn ghost" style={{ marginTop: 'var(--s4)' }}
                onClick={sync} disabled={busy}>
                {busy ? <span className="spin" /> : <Icon name="refresh" />} Push everything now
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}
