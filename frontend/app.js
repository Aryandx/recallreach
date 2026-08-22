/* RecallReach — regulatory workspace.

   Plain ES5+ JavaScript against the FastAPI backend. No framework, no build
   step, no CDN: the page must open on a demo machine with no network and no
   npm install, and the source has to be readable without a bundler in the way.

   Live updates arrive over Server-Sent Events. The handlers deliberately
   refetch rather than patching local state from the event payload — the event
   says *that* something changed, the server stays the authority on *what* it
   now is. Patching from payloads is how two open tabs drift apart. */

const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"]/g, c =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const num = n => Number(n || 0).toLocaleString('en-IN');
const money = n => '₹' + Number(n || 0).toLocaleString('en-IN', { maximumFractionDigits: 0 });
const pad2 = n => String(n).padStart(2, '0');
const icon = (id, cls = 'i') => `<svg class="${cls}"><use href="#ic-${id}"/></svg>`;

const state = {
  me: null, pid: null, role: null, pharmacy: null,
  alerts: [], inventory: [], ledger: [], feed: [], overview: {}, stats: null,
  q: '', preview: null, previewFile: null, es: null,
  alertTotal: 0, invTotal: 0, ledgerTotal: 0, invTotals: null
};

/* ── api ──────────────────────────────────────────────────── */

async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: 'same-origin', ...opts });
  if (r.status === 401) { showLogin(); throw new Error('sign in required'); }
  if (!r.ok) {
    let d = r.statusText;
    try { d = (await r.json()).detail || d; } catch (_) { }
    throw new Error(d);
  }
  return r.status === 204 ? null : r.json();
}
const post = (path, body) => api(path, {
  method: 'POST', headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body)
});

function toast(msg, kind) {
  $('#toastMsg').textContent = msg;
  $('#toast').className = 'on' + (kind === 'err' ? ' err' : '');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => $('#toast').className = '', 4200);
}

/* ── formatting ───────────────────────────────────────────── */

function greeting() {
  const h = new Date().getHours();
  return h < 12 ? 'Good morning' : h < 17 ? 'Good afternoon' : 'Good evening';
}

function todayLine() {
  const d = new Date();
  const day = d.toLocaleDateString('en-GB', { weekday: 'long' }).toUpperCase();
  const date = d.toLocaleDateString('en-GB',
    { day: '2-digit', month: 'long', year: 'numeric' }).toUpperCase();
  const city = (state.pharmacy?.city || '').split(',')[0].trim().toUpperCase();
  return [day, date, city].filter(Boolean).join(' · ');
}

function istTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : iso + 'Z');
  if (isNaN(d)) return '—';
  return d.toLocaleTimeString('en-GB', {
    hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Kolkata'
  }) + ' IST';
}

function remaining(iso) {
  const ms = new Date(iso) - new Date();
  if (isNaN(ms)) return { text: '—', hours: 999, over: false };
  const over = ms < 0, h = Math.abs(ms) / 36e5;
  const text = h < 1 ? `${Math.floor(h * 60)} min`
    : h < 48 ? `${Math.floor(h)}h ${pad2(Math.floor((h % 1) * 60))}m`
      : `${Math.floor(h / 24)} days`;
  return { text: over ? `${text} overdue` : text, hours: h, over };
}

const sevClass = s => ({ CRITICAL: 'c', HIGH: 'h', INFO: 'i' }[s] || 'n');
const sevWord = s => ({ CRITICAL: 'Critical', HIGH: 'High', INFO: 'Watch' }[s] || s);

/* ── auth ─────────────────────────────────────────────────── */

function showLogin() {
  $('#login').classList.add('on');
  $('#shell').classList.remove('on');
  if (state.es) { state.es.close(); state.es = null; }
}

async function boot() {
  try { state.me = await api('/api/auth/me'); }
  catch (_) {
    const cfg = await fetch('/api/auth/config').then(r => r.json()).catch(() => ({}));
    $('#loginHint').innerHTML = cfg.supabase
      ? 'Supabase Auth is configured. API clients may also present a Supabase '
      + 'access token as a <code>Bearer</code> header.'
      : 'The first run creates an owner account and prints the credentials to '
      + 'the server console. Default: <code>pharmacist@example.com</code>';
    showLogin();
    return;
  }

  const m = state.me.memberships[0];
  if (!m) { toast('This account is not linked to any pharmacy', 'err'); showLogin(); return; }
  state.pid = m.pharmacy_id; state.role = m.role;

  $('#login').classList.remove('on');
  $('#shell').classList.add('on');

  const who = state.me.name || state.me.email;
  $('#uName').textContent = who;
  $('#uRole').textContent = `${m.role.toUpperCase()} · ${state.me.source.toUpperCase()}`;
  $('#avatar').textContent = who.split(/[\s@.]+/).filter(Boolean)
    .slice(0, 2).map(w => w[0].toUpperCase()).join('');

  state.pharmacy = await api(`/api/pharmacy/${state.pid}`).catch(() => null);
  $('#orgName').textContent = state.pharmacy
    ? `${state.pharmacy.name}${state.pharmacy.city ? ' · ' + state.pharmacy.city.split(',')[0] : ''}`
    : '—';

  connectStream();
  await loadAll();
  go(location.hash.slice(1) || 'overview', false);
}

$('#loginForm').onsubmit = async e => {
  e.preventDefault();
  const b = $('#loginBtn');
  b.disabled = true; b.innerHTML = '<span class="spin"></span>';
  $('#loginErr').textContent = '';
  try {
    await post('/api/auth/login', { email: $('#email').value, password: $('#password').value });
    await boot();
  } catch (err) { $('#loginErr').textContent = err.message; }
  finally { b.disabled = false; b.textContent = 'Sign in'; }
};

$('#logout').onclick = async () => {
  await api('/api/auth/logout', { method: 'POST' }).catch(() => { });
  location.reload();
};

$('#burger').onclick = () => $('#shell').classList.toggle('slim');

/* ── theme ────────────────────────────────────────────────── */

/* The initial theme is applied by an inline script in the head, before any
   paint. This only handles the switch and remembering the choice. */
$('#themeBtn').onclick = () => {
  const next = document.documentElement.getAttribute('data-theme') === 'dark'
    ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', next);
  localStorage.setItem('rr_theme', next);
  // Charts read colours from CSS custom properties at render time, so anything
  // already drawn keeps the old palette until it is rebuilt.
  if (view === 'stats' && state.stats) renderStats();
  else if (view === 'accuracy') renderAccuracy();
  else redraw();
};

/* Follow the OS only while the user has not expressed a preference. */
window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', e => {
  if (localStorage.getItem('rr_theme')) return;
  document.documentElement.setAttribute('data-theme', e.matches ? 'dark' : 'light');
  redraw();
});

/* ── live stream ──────────────────────────────────────────── */

function connectStream() {
  if (state.es) state.es.close();
  const es = new EventSource('/api/stream');
  state.es = es;
  es.onopen = () => $('#liveDot').classList.add('live');
  es.onerror = () => $('#liveDot').classList.remove('live');

  const refresh = async () => { await loadAll(); if (view === 'stats') renderStats(true); };

  es.addEventListener('alerts_changed', async () => {
    await refresh();
    const open = state.alerts.filter(a => a.status === 'OPEN').length;
    toast(`Alerts updated — ${open} open`);
  });
  es.addEventListener('sync_started', () => setSyncing(true));
  es.addEventListener('sync_finished', async e => {
    setSyncing(false);
    const d = JSON.parse(e.data);
    await refresh();
    toast(d.ok === false ? 'Scheduled check failed'
      : `Scheduled check complete — ${num(d.records)} records in ${d.seconds ?? '?'}s`
      + (d.alerts_opened ? `, ${d.alerts_opened} new alert(s)` : ''),
      d.ok === false ? 'err' : null);
  });
  es.addEventListener('sync_failed', e => {
    setSyncing(false);
    toast('Scheduled check failed: ' + (JSON.parse(e.data).error || ''), 'err');
  });
  ['import_finished', 'ledger_entry', 'inventory_changed']
    .forEach(k => es.addEventListener(k, refresh));
}

function setSyncing(on) {
  $$('[data-sync]').forEach(b => {
    b.disabled = on;
    b.innerHTML = on ? '<span class="spin"></span> Screening'
      : `${icon('scan')} Screen inventory`;
  });
}

let nextRunAt = null;
setInterval(() => {
  if (!nextRunAt) return;
  const s = Math.max(0, Math.round((nextRunAt - Date.now()) / 1000));
  const text = s >= 3600
    ? `${Math.floor(s / 3600)}h ${pad2(Math.floor((s % 3600) / 60))}m`
    : `${Math.floor(s / 60)}m ${pad2(s % 60)}s`;
  // Overview and Reports both show the countdown and both stay in the DOM when
  // hidden, so every instance has to be updated - querySelector would only ever
  // find the first and leave the other reading em-dash forever.
  $$('.countdown').forEach(el => el.textContent = text);
}, 1000);

/* ── shared components ────────────────────────────────────── */

function pageHead(eyebrow, title, sub, action = '') {
  return `<div class="phead"><div>
      <div class="eyebrow">${esc(eyebrow)}</div>
      <h1>${esc(title)}</h1><p>${esc(sub)}</p>
    </div>${action ? `<div class="pact">${action}</div>` : ''}</div>`;
}

const screenBtn = `<button class="btn" data-sync data-act="sync">${icon('scan')} Screen inventory</button>`;

function statCard(kind, ic, value, label, sub) {
  return `<div class="stat ${kind}">
    <div class="stile">${icon(ic)}</div>
    <div class="snum">${value}</div>
    <div class="slab">${esc(label)}</div>
    <div class="ssub">${esc(sub)}</div></div>`;
}

/* One panel, four figures, keylines between. Grouping them says they are read
   together; the accent rule marks which one is currently demanding attention. */
function metricCell(kind, ic, value, unit, label, sub) {
  return `<div class="metric-cell ${kind}">
    <div class="mtop">${icon(ic)}<span class="k">${esc(label)}</span></div>
    <div class="mval">${value}${unit ? `<span class="unit">${esc(unit)}</span>` : ''}</div>
    <div class="msub">${esc(sub)}</div></div>`;
}

function emptyState(ic, title, msg) {
  return `<div class="empty"><div class="et">${icon(ic)}</div>
    <b>${esc(title)}</b><p>${esc(msg)}</p></div>`;
}

function bars(rows, cls = '') {
  const max = Math.max(1, ...rows.map(r => r[1]));
  return `<div class="bars">${rows.map(([l, v]) => `<div class="bar">
    <div class="bl" title="${esc(l)}">${esc(l)}</div>
    <div class="bt"><div class="bf ${cls}" style="width:${(v / max * 100).toFixed(1)}%"></div></div>
    <div class="bv">${num(v)}</div></div>`).join('')}</div>`;
}

/* Size is derived from one constant so the SVG can never drift out of step with
   the .ring box in CSS — when they disagreed, the ring centred on one point and
   the label on another, and the caption sat on the stroke. */
const RING = 156;

function donut(pct, centreLabel) {
  const stroke = 15;
  const r = (RING - stroke) / 2 - 2;
  const c = 2 * Math.PI * r;
  const mid = RING / 2;
  return `<div class="ring" style="width:${RING}px;height:${RING}px">
    <svg width="${RING}" height="${RING}" viewBox="0 0 ${RING} ${RING}">
      <circle cx="${mid}" cy="${mid}" r="${r}" fill="none" stroke="#eeeef6"
        stroke-width="${stroke}"/>
      <circle cx="${mid}" cy="${mid}" r="${r}" fill="none" stroke="var(--brand)"
        stroke-width="${stroke}" stroke-linecap="round" stroke-dasharray="${c.toFixed(2)}"
        stroke-dashoffset="${(c * (1 - pct / 100)).toFixed(2)}"
        style="transition:stroke-dashoffset .8s cubic-bezier(.4,0,.2,1)"/>
    </svg>
    <div class="lbl">
      <b>${pct.toFixed(pct % 1 ? 1 : 0)}<i class="pc">%</i></b>
      <span>${esc(centreLabel)}</span></div></div>`;
}

/* alert row, the primary object in the workspace */
function alertRow(a) {
  const rem = remaining(a.deadline_at);
  const pct = Math.round((a.score || 0) * 100);
  const confirmed = a.band === 'AUTO';
  return `<div class="row ${sevClass(a.severity)}" data-id="${a.id}">
    <div class="rtile">${icon('box')}</div>
    <div class="rmain">
      <div class="rtitle"><b>${esc(a.product_name)}</b>
        <span class="chip ${sevClass(a.severity)}">${sevWord(a.severity)}</span>
        ${a.status !== 'OPEN' ? `<span class="chip n flat">${esc(a.status)}</span>` : ''}</div>
      <div class="rmeta">${esc(a.batch_no)} · ${esc(a.manufacturer || 'firm not stated')}
        · ${num(a.quantity)} ${esc(a.unit || 'units')} on hand</div>
    </div>
    <div class="rside">
      <div><span class="chip ${confirmed ? 'o' : 'h'}">${confirmed ? 'Confirmed' : 'Confirm'}</span>
        <div class="lab tnum">${pct}% match</div></div>
      <div><div class="tnum" style="font-size:12.5px;font-weight:600;color:${rem.over ? 'var(--crit)'
      : rem.hours < 24 ? 'var(--high)' : 'var(--muted)'}">${esc(rem.text)}</div>
        <div class="lab">Class ${esc(a.recall_class)} recall</div></div>
      <span class="chev">${icon('chev')}</span>
    </div></div>`;
}

/* ── overview ─────────────────────────────────────────────── */

function renderOverview() {
  const o = state.overview;
  const open = state.alerts.filter(a => a.status === 'OPEN');
  const crit = open.filter(a => a.severity === 'CRITICAL');
  const review = open.filter(a => a.band === 'REVIEW');
  const sch = o.scheduler || {};
  const s = o.last_sync || {};

  // Coverage must come from server-side totals, not from state.inventory.
  // That array is one page of a paginated response — reading .length off it
  // reported "387 of 400 lines clear" on a 1,960-line shelf, which is a
  // reassuring number computed from the wrong denominator.
  const totalLines = state.invTotals?.lines ?? state.overview.lines ?? 0;
  const stockValue = state.invTotals?.value ?? 0;
  const flagged = new Set(open.map(a => a.inventory_id));
  const reviewLines = new Set(review.map(a => a.inventory_id)).size;
  const clear = Math.max(0, totalLines - flagged.size);
  const pct = totalLines ? (clear / totalLines) * 100 : 0;
  const lines = { length: totalLines };   // kept for the empty-state checks below

  $('#v-overview').innerHTML =
    pageHead(todayLine(), 'Your regulatory pulse',
      'A focused view of what changed, what is at risk, and what needs a documented decision today.',
      screenBtn) +

    `<div class="metrics">
      ${metricCell(crit.length ? 'c' : '', 'alert', crit.length, '',
      'Critical recalls', crit.length
        ? `stop sale within 24h · ${crit[0].batch_no}`
        : 'none outstanding')}
      ${metricCell(open.length ? 'h' : '', 'bell', open.length, '',
      'Open alerts', review.length
        ? `${review.length} awaiting your confirmation`
        : 'all confidently matched')}
      ${lines.length
      // 100% of nothing is not "clear", it is unknown. Claiming coverage over
      // an empty shelf is exactly the kind of reassuring-but-false number this
      // application exists to avoid.
      ? metricCell('', 'scan', pct.toFixed(1), '%',
        'Shelf clear', `${num(clear)} of ${num(lines.length)} lines`)
      : metricCell('', 'scan', '—', '',
        'Shelf clear', 'no stock registered yet')}
      ${metricCell('', 'chart', money(o.value_at_risk), '',
      'Value under alert', `of ${money(stockValue)} on shelf`)}
    </div>

    <div class="grid g21">
      <div class="card">
        <div class="chead"><h3>Regulatory attention required</h3>
          <span class="n">${open.length} item${open.length === 1 ? '' : 's'}</span>
          <div class="r"><button class="clink" data-go="alerts">View all ${icon('out')}</button></div>
        </div>
        <div class="csub">Prioritised by recall class, then by how soon the law requires action.</div>
        ${open.length ? `<div class="rows">${open.slice(0, 6).map(alertRow).join('')}</div>`
        : lines.length
          ? emptyState('check', 'Nothing needs action',
            `All ${num(lines.length)} stock lines were screened and none match a `
            + 'published CDSCO failure.')
          : emptyState('upload', 'No stock registered',
            'Import a purchase register to start screening. Nothing can be '
            + 'checked until there is a shelf to check.')}
      </div>

      <div>
        <div class="card" style="margin-bottom:16px">
          <div class="chead"><h3>Screening coverage</h3>
            <span class="n">live</span></div>
          ${lines.length ? `<div class="donut">
            ${donut(pct, 'CLEAR')}
            <div class="dstat">
              <div class="big">${num(clear)} <em>of ${num(lines.length)} lines clear</em></div>
              <div class="pbar">
                <i style="width:${pct}%;background:var(--ok)"></i>
                <i style="width:${reviewLines / lines.length * 100}%;background:var(--high)"></i>
                <i style="flex:1;background:var(--crit)"></i>
              </div>
              <div class="dlegend">
                <span><i style="background:var(--ok)"></i>${num(clear)} clear</span>
                <span><i style="background:var(--high)"></i>${num(reviewLines)} review</span>
                <span><i style="background:var(--crit)"></i>${num(flagged.size - reviewLines)} flagged</span>
              </div>
            </div>
          </div>`
        : emptyState('scan', 'Nothing to screen yet',
          'Import a purchase register and every line is checked against '
          + num(o.feed_records) + ' published batch records.')}
        </div>

        <div class="card">
          <div class="chead"><h3>Monitoring</h3>
            <div class="r"><span class="chip ${sch.enabled ? 'o' : 'n'}">${sch.enabled ? 'Active' : 'Paused'}</span></div>
          </div>
          <div class="ml">
            <div class="mrow"><span>Next automatic check</span>
              <b class="countdown">—</b></div>
            <div class="mrow"><span>Refresh interval</span>
              <b>every ${sch.interval_hours ?? '—'} h</b></div>
            <div class="mrow"><span>CDSCO records held</span><b>${num(o.feed_records)}</b></div>
            <div class="mrow"><span>Last fetch</span>
              <b>${s.fetch_seconds ?? '—'}s · ${s.months_fetched ?? 0} months</b></div>
            <div class="mrow"><span>Value under alert</span>
              <b style="color:var(--crit)">${money(o.value_at_risk)}</b></div>
          </div>
        </div>
      </div>
    </div>`;
}

/* ── alerts ───────────────────────────────────────────────── */

function renderAlerts() {
  const q = state.q.toLowerCase();
  const rows = state.alerts.filter(a => !q ||
    (a.product_name + a.batch_no + (a.manufacturer || '')).toLowerCase().includes(q));
  const open = rows.filter(a => a.status === 'OPEN');
  const closed = rows.filter(a => a.status !== 'OPEN');

  $('#v-alerts').innerHTML =
    pageHead('REGULATORY ALERTS', 'Batches flagged against your shelf',
      'Each alert pairs one stock line with one published CDSCO finding. Nothing is actioned without you.',
      screenBtn) +

    `<div class="notice"><b>Reading the match column.</b>
      <b style="color:var(--ok)">Confirmed</b> means the batch code, medicine name and
      manufacturer all agree — treat it as a real finding.
      <b style="color:var(--high)">Confirm</b> means the batch code matches but the medicine
      or firm does not. Batch codes are reused across companies, so these are shown to you
      rather than acted on. Open one to see exactly why it scored as it did.</div>

    <div class="card" style="margin-bottom:16px">
      <div class="chead"><h3>Open</h3><span class="n">${open.length}</span></div>
      ${open.length ? `<div class="rows">${open.map(alertRow).join('')}</div>`
      : emptyState('check', 'No open alerts', 'Everything raised so far has been dealt with.')}
    </div>

    ${closed.length ? `<div class="card">
      <div class="chead"><h3>Resolved</h3><span class="n">${closed.length}</span>
        <div class="r faint" style="font-size:12px">decisions are kept in the ledger</div></div>
      <div class="rows">${closed.map(alertRow).join('')}</div></div>` : ''}`;
}

/* ── inventory ────────────────────────────────────────────── */

function renderInventory() {
  const q = state.q.toLowerCase();
  const rows = state.inventory.filter(i => !q ||
    (i.product_name + i.batch_no + (i.manufacturer || '')).toLowerCase().includes(q));
  const onShelf = rows.filter(i => i.status === 'ON_SHELF');
  const value = onShelf.reduce((s, i) => s + i.quantity * i.unit_price, 0);

  $('#v-inventory').innerHTML =
    pageHead('INVENTORY SCREENING', 'Stock currently watched',
      'Every line here is re-screened against the whole national feed on each check, not only when it was added.',
      `<button class="btn ghost" data-go="import">${icon('upload')} Import register</button>`) +

    `<div class="stats">
      ${statCard('', 'box', num(onShelf.length), 'Stock lines', 'on shelf')}
      ${statCard('i', 'scan', num(onShelf.reduce((s, i) => s + i.quantity, 0)), 'Units', 'total quantity')}
      ${statCard('o', 'chart', money(value), 'Stock value', 'at selling price')}
      ${statCard('c', 'alert', num(rows.filter(i => i.open_alerts > 0).length), 'Lines flagged', 'need a decision')}
    </div>

    <div class="card">
      <div class="chead"><h3>Shelf register</h3><span class="n">${rows.length} shown</span></div>
      ${rows.length ? `<div style="overflow-x:auto"><table>
        <thead><tr><th>MEDICINE</th><th>BATCH</th><th>MANUFACTURER</th>
          <th>QTY</th><th>VALUE</th><th>EXPIRY</th><th>STATUS</th></tr></thead>
        <tbody>${rows.slice(0, 400).map(i => `<tr>
          <td><b style="font-weight:600">${esc(i.product_name)}</b></td>
          <td class="tnum">${esc(i.batch_no)}</td>
          <td class="muted" style="font-size:12px">${esc((i.manufacturer || '—').slice(0, 34))}</td>
          <td class="tnum">${num(i.quantity)} <span class="faint">${esc(i.unit || '')}</span></td>
          <td class="tnum">${money(i.quantity * i.unit_price)}</td>
          <td class="tnum faint">${esc(i.expiry || '—')}</td>
          <td>${i.open_alerts > 0
        ? `<span class="chip c">${i.open_alerts} alert${i.open_alerts > 1 ? 's' : ''}</span>`
        : i.status === 'ON_SHELF' ? '<span class="chip o">Clear</span>'
          : `<span class="chip n flat">${esc(i.status)}</span>`}</td>
        </tr>`).join('')}</tbody></table></div>`
      : emptyState('box', 'No stock registered',
        'Import a purchase register to start screening.')}
      ${rows.length > 400 ? `<div class="csub" style="padding:12px 20px">
        Showing the first 400 of ${num(rows.length)} lines. Use search to narrow.</div>` : ''}
    </div>`;
}

/* ── import ───────────────────────────────────────────────── */

function renderImport() {
  const p = state.preview;
  const imports = state.stats?.pharmacy?.recent_imports || [];

  $('#v-import').innerHTML =
    pageHead('IMPORT STOCK', 'Bring in your purchase register',
      'Export a purchase register or closing-stock report from your billing software. Column names do not need to match anything — they are detected.') +

    `<div class="notice"><b>Why import rather than type.</b>
      Retyping batch numbers is the slowest step and the main cause of missed matches —
      our own measurements show recall drops on mistyped codes. Exports from Marg, Vasu,
      Tally or a plain spreadsheet all work.
      Sample registers to try:
      <a href="/api/samples/purchase_register.csv">22 lines</a>,
      <a href="/api/samples/pharmacy_inventory_full.csv">316 lines</a>, or
      <a href="/api/samples/pharmacy_inventory_large.csv">1,610 lines</a> (a full
      chain-branch stock statement).</div>

    <div class="drop" id="drop">
      <div class="dt">${icon('upload')}</div>
      <h4>Drop a CSV here, or click to choose</h4>
      <p>Up to 8 MB · title rows above the header are ignored automatically</p>
      <input type="file" id="file" accept=".csv,.txt,text/csv" hidden>
    </div>

    ${p ? previewBlock(p) : ''}

    <div class="card" style="margin-top:16px">
      <div class="chead"><h3>Import history</h3><span class="n">${imports.length}</span></div>
      ${imports.length ? `<table><thead><tr><th>WHEN</th><th>FILE</th><th>BY</th>
        <th>ADDED</th><th>UPDATED</th><th>SKIPPED</th><th>ALERTS</th></tr></thead><tbody>
        ${imports.map(r => `<tr>
          <td class="tnum faint" style="font-size:11.5px">${esc((r.created_at || '').replace('T', ' ').slice(0, 16))}</td>
          <td style="font-size:12.5px">${esc(r.filename)}</td>
          <td class="muted" style="font-size:12px">${esc(r.actor)}</td>
          <td class="tnum">${r.rows_imported}</td><td class="tnum">${r.rows_updated}</td>
          <td class="tnum faint">${r.rows_skipped}</td>
          <td>${r.alerts_opened ? `<span class="chip c">${r.alerts_opened}</span>`
        : '<span class="faint tnum">0</span>'}</td></tr>`).join('')}
        </tbody></table>`
      : emptyState('file', 'No imports yet', 'Your first import will be listed here.')}
    </div>`;

  wireDrop();
}

function previewBlock(p) {
  if (!p.ok) {
    return `<div class="card" style="margin-top:16px;border-color:#f3c6c8">
      <div class="chead"><h3 style="color:var(--crit)">Could not read this file</h3></div>
      <div class="cbody">
        <p style="margin-bottom:10px">${esc(p.error)}</p>
        <p class="faint" style="font-size:12.5px">Columns found:
          <span class="mono">${(p.headers_seen || []).map(esc).join(', ') || 'none'}</span></p>
        <p class="muted" style="font-size:12.5px;margin-top:8px">The file needs a header row
          containing a batch-number column and a product-name column. Anything above that
          row is ignored, so title and date lines are fine.</p>
      </div></div>`;
  }
  const fields = ['batch_no', 'product_name', 'manufacturer', 'quantity', 'unit',
    'unit_price', 'expiry', 'supplier'];
  const labels = {
    batch_no: 'BATCH NUMBER', product_name: 'MEDICINE', manufacturer: 'MANUFACTURER',
    quantity: 'QUANTITY', unit: 'PACK / UNIT', unit_price: 'PRICE', expiry: 'EXPIRY',
    supplier: 'SUPPLIER'
  };

  return `<div class="grid g11" style="margin-top:16px">
    <div class="card"><div class="chead"><h3>Detected columns</h3>
      <span class="n">header on line ${p.header_row}</span></div>
      <div class="cbody">
        ${fields.map(f => `<div class="maprow">
          <div class="mf">${labels[f]}</div>
          <div class="ma ${p.mapping[f] ? '' : 'no'}">${p.mapping[f] ? icon('check') : '—'}</div>
          <div class="mc ${p.mapping[f] ? '' : 'faint'}">${esc(p.mapping[f] || 'not present')}</div>
        </div>`).join('')}
        ${p.unmatched_columns.length ? `<div class="faint" style="font-size:11.5px;margin-top:10px">
          Ignored: ${p.unmatched_columns.map(esc).join(', ')}</div>` : ''}
      </div></div>

    <div class="card"><div class="chead"><h3>What will happen</h3></div>
      <div class="ml">
        <div class="mrow"><span>Lines that will be imported</span>
          <b style="color:var(--ok)">${num(p.total_rows)}</b></div>
        <div class="mrow"><span>Lines skipped, with reasons</span>
          <b style="color:${p.counts.problems ? 'var(--high)' : 'var(--faint)'}">${p.counts.problems}</b></div>
        <div class="mrow"><span>Lines showing zero stock</span>
          <b class="faint">${p.counts.zero_quantity}</b></div>
      </div>
      <div class="cbody" style="padding-top:4px">
        <div style="display:flex;gap:9px;flex-wrap:wrap">
          <button class="btn" id="btnCommit">Import ${num(p.total_rows)} lines</button>
          <button class="btn ghost" id="btnReplace">Replace whole shelf</button>
          <button class="btn ghost" id="btnCancel">Cancel</button>
        </div>
        <p class="faint" style="font-size:11.5px;margin-top:10px;line-height:1.6">
          Importing updates lines that already exist rather than duplicating them, so
          re-importing the same register is safe. <b>Replace</b> retires everything
          currently on shelf first — use that for a full stock-take.</p>
      </div></div>
  </div>

  ${p.problems.length ? `<div class="card" style="margin-top:16px">
    <div class="chead"><h3>Lines that will be skipped</h3>
      <span class="n">${p.problems.length}</span></div>
    <div class="cbody">${p.problems.map(x => `<div class="prob">
      <div class="pl">line ${x.line}</div>
      <div><b>${esc(x.issue)}</b> <span>${esc(x.detail)}</span></div></div>`).join('')}
    </div></div>` : ''}

  <div class="card" style="margin-top:16px">
    <div class="chead"><h3>Preview</h3>
      <span class="n">first ${Math.min(14, p.rows.length)} of ${num(p.total_rows)}</span></div>
    <table><thead><tr><th>BATCH</th><th>MEDICINE</th><th>MANUFACTURER</th>
      <th>QTY</th><th>PRICE</th><th>EXPIRY</th></tr></thead><tbody>
      ${p.rows.slice(0, 14).map(r => `<tr>
        <td class="tnum">${esc(r.batch_no)}</td>
        <td style="font-size:12.5px">${esc(r.product_name)}</td>
        <td class="muted" style="font-size:12px">${esc((r.manufacturer || '—').slice(0, 30))}</td>
        <td class="tnum">${num(r.quantity)}</td>
        <td class="tnum">${r.unit_price}</td>
        <td class="tnum faint">${esc(r.expiry || '—')}</td></tr>`).join('')}
    </tbody></table></div>`;
}

function wireDrop() {
  const drop = $('#drop'), file = $('#file');
  if (!drop) return;
  drop.onclick = () => file.click();
  file.onchange = () => file.files[0] && preview(file.files[0]);
  ['dragenter', 'dragover'].forEach(ev =>
    drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(ev =>
    drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove('over'); }));
  drop.addEventListener('drop', e => {
    const f = e.dataTransfer.files[0]; if (f) preview(f);
  });

  const c = $('#btnCommit'), r = $('#btnReplace'), x = $('#btnCancel');
  if (c) c.onclick = () => doCommit(false);
  if (r) r.onclick = () => {
    if (confirm('Replace the whole shelf?\n\nEverything currently on shelf is retired and '
      + 'replaced by this file. Ledger history is preserved.')) doCommit(true);
  };
  if (x) x.onclick = () => { state.preview = null; renderImport(); };
}

async function preview(f) {
  const fd = new FormData(); fd.append('file', f);
  toast(`Reading ${f.name}…`);
  try {
    state.preview = await api(`/api/pharmacy/${state.pid}/import/preview`,
      { method: 'POST', body: fd });
    state.previewFile = f;
    renderImport();
    if (state.preview.ok) toast(`${num(state.preview.total_rows)} usable lines found`);
  } catch (e) { toast(e.message, 'err'); }
}

async function doCommit(replace) {
  if (!state.previewFile) return;
  const fd = new FormData();
  fd.append('file', state.previewFile);
  fd.append('replace', replace ? 'true' : 'false');
  const b = $('#btnCommit');
  if (b) { b.disabled = true; b.innerHTML = '<span class="spin"></span> Importing'; }
  try {
    const r = await api(`/api/pharmacy/${state.pid}/import/commit`,
      { method: 'POST', body: fd });
    state.preview = null; state.previewFile = null;
    await loadAll();
    toast(`${num(r.inserted)} added, ${num(r.updated)} updated`
      + (r.alerts_opened ? ` — ${r.alerts_opened} alert(s) raised` : ' — no matches found'),
      r.alerts_opened ? 'err' : null);
    go(r.alerts_opened ? 'alerts' : 'inventory');
  } catch (e) {
    toast(e.message, 'err');
    if (b) { b.disabled = false; b.textContent = 'Import'; }
  }
}

/* ── reports ──────────────────────────────────────────────── */

async function renderStats(force) {
  const el = $('#v-stats');
  if (!state.stats || force) {
    if (!state.stats) el.innerHTML = `<div class="card">${emptyState('chart', 'Loading', 'Computing live figures…')}</div>`;
    try { state.stats = await api(`/api/pharmacy/${state.pid}/stats`); }
    catch (e) { el.innerHTML = `<div class="card">${emptyState('alert', 'Unavailable', e.message)}</div>`; return; }
  }
  const { pharmacy: ph, feed: fd, system: sy, scheduler: sc } = state.stats;
  nextRunAt = sc.next_run_in_seconds != null ? Date.now() + sc.next_run_in_seconds * 1000 : null;
  const maxM = Math.max(1, ...fd.by_month.map(m => m.n));

  el.innerHTML =
    pageHead('REPORTS', 'Operational picture',
      'Everything on this page is queried live. There are no stored counters, because a stored counter drifts from the truth and then quietly lies.') +

    `<div class="stats">
      ${statCard('o', 'check', (sy.reliability_percent ?? '—') + '%', 'Sync reliability',
      `${sy.runs_ok}/${sy.runs_total} runs succeeded`)}
      ${statCard('i', 'clock', (sy.avg_fetch_seconds ?? '—') + 's', 'Average fetch',
      `fastest ${sy.fastest_fetch_seconds ?? '—'}s`)}
      ${statCard('', 'scan', (sy.coverage_percent ?? '—') + '%', 'Feed coverage',
      'months retrieved of months published')}
      ${statCard('h', 'alert', num(ph.overdue), 'Overdue decisions',
      `${ph.due_24h} due within 24h`)}
    </div>

    <div class="grid g11">
      <div class="card"><div class="chead"><h3>This pharmacy</h3></div><div class="ml">
        <div class="mrow"><span>Stock lines watched</span><b>${num(ph.lines)}</b></div>
        <div class="mrow"><span>Units on shelf</span><b>${num(ph.units)}</b></div>
        <div class="mrow"><span>Stock value</span><b>${money(ph.stock_value)}</b></div>
        <div class="mrow"><span>Value under alert</span>
          <b style="color:var(--crit)">${money(ph.value_at_risk)}</b></div>
        <div class="mrow"><span>Alerts raised, all time</span><b>${num(ph.alerts_total)}</b></div>
        <div class="mrow"><span>Still open</span>
          <b style="color:${ph.alerts_open ? 'var(--crit)' : 'var(--ok)'}">${num(ph.alerts_open)}</b></div>
        <div class="mrow"><span>Median time from alert to decision</span>
          <b>${ph.median_response_minutes != null ? ph.median_response_minutes + ' min' : '—'}</b></div>
        <div class="mrow"><span>Ledger entries</span><b>${num(ph.ledger_entries)}</b></div>
      </div></div>

      <div class="card"><div class="chead"><h3>Automatic monitoring</h3>
        <div class="r"><span class="chip ${sc.enabled ? 'o' : 'n'}">${sc.enabled ? 'Active' : 'Paused'}</span></div>
      </div><div class="ml">
        <div class="mrow"><span>Refresh interval</span><b>every ${sc.interval_hours} h</b></div>
        <div class="mrow"><span>Next check</span><b class="countdown">—</b></div>
        <div class="mrow"><span>Checks this session</span><b>${sc.runs_completed}</b></div>
        <div class="mrow"><span>Live browsers connected</span><b>${sc.subscribers}</b></div>
        <div class="mrow"><span>Signed-in sessions</span><b>${sy.sessions_active}</b></div>
        <div class="mrow"><span>Server uptime</span>
          <b>${Math.floor(sc.uptime_seconds / 60)} min</b></div>
        <div class="mrow"><span>Last error</span>
          <b class="${sc.last_error ? '' : 'faint'}" style="${sc.last_error ? 'color:var(--crit)' : ''}">
            ${esc(sc.last_error || 'none')}</b></div>
      </div></div>
    </div>

    <div class="card"><div class="chead"><h3>National feed — records published per month</h3>
      <span class="n">last ${fd.by_month.length} months</span></div>
      <div class="spark">${fd.by_month.map(m =>
        `<i style="height:${(m.n / maxM * 100).toFixed(1)}%" title="${esc(m.month)}: ${m.n} records"></i>`).join('')}</div>
      <div class="sparkx"><span>${esc(fd.by_month[0]?.month || '')}</span>
        <span>${esc(fd.by_month.at(-1)?.month || '')}</span></div></div>

    <div class="grid g11">
      <div class="card"><div class="chead"><h3>Records by year</h3></div>
        ${bars(fd.by_year.map(y => [y.year, y.n]))}</div>
      <div class="card"><div class="chead"><h3>Most common failed tests</h3></div>
        ${bars(fd.top_failures.slice(0, 8), 'h')}</div>
    </div>

    <div class="grid g11">
      <div class="card"><div class="chead"><h3>Firms with most failed batches</h3>
        <span class="n">national, all years</span></div>
        ${bars(fd.top_firms.map(f => [f.name.slice(0, 26), f.n]), 'c')}</div>
      <div class="card"><div class="chead"><h3>Feed composition</h3></div><div class="ml">
        <div class="mrow"><span>Total records held</span><b>${num(fd.total)}</b></div>
        <div class="mrow"><span>Usable for matching</span>
          <b style="color:var(--ok)">${num(fd.matchable)}</b></div>
        <div class="mrow"><span>Placeholder batch codes, excluded</span>
          <b style="color:var(--high)">${num(fd.unmatchable)}</b></div>
        <div class="mrow"><span>Spurious-drug records</span><b>${num(fd.spurious)}</b></div>
        <div class="mrow"><span>Distinct products</span><b>${num(fd.distinct_products)}</b></div>
        <div class="mrow"><span>Distinct manufacturers</span><b>${num(fd.distinct_firms)}</b></div>
        <div class="mrow"><span>Class I — stop sale in 24h</span>
          <b style="color:var(--crit)">${num(fd.by_class.I)}</b></div>
        <div class="mrow"><span>Class II — 10 days</span>
          <b style="color:var(--high)">${num(fd.by_class.II)}</b></div>
        <div class="mrow"><span>Class III — 30 days</span>
          <b style="color:var(--info)">${num(fd.by_class.III)}</b></div>
      </div></div>
    </div>

    <div class="card"><div class="chead"><h3>Data repairs on the last run</h3>
      <span class="n">measured, not estimated</span></div><div class="ml">
      <div class="mrow"><span>Batch codes containing whitespace or a line break</span>
        <b>${num(sy.repairs.batch_repaired)}</b></div>
      <div class="mrow"><span>Text repaired after a failed encoding hop</span>
        <b>${num(sy.repairs.mojibake_repaired)}</b></div>
      <div class="mrow"><span>Duplicate records removed</span>
        <b>${num(sy.repairs.duplicates)}</b></div>
      <div class="mrow"><span>Placeholder batch codes found</span>
        <b>${num(sy.repairs.unmatchable_batch)}</b></div>
    </div></div>

    <div class="card"><div class="chead"><h3>Recent automated runs</h3></div>
      <table><thead><tr><th>STARTED</th><th>RESULT</th><th>FETCH</th><th>MONTHS</th>
        <th>RECORDS</th><th>NEW</th><th>ALERTS</th><th>EMAILS</th></tr></thead><tbody>
      ${sy.recent_runs.map(r => `<tr>
        <td class="tnum faint" style="font-size:11.5px">${esc((r.started_at || '').replace('T', ' ').slice(0, 19))}</td>
        <td>${r.ok ? '<span class="chip o">OK</span>' : '<span class="chip c">Failed</span>'}</td>
        <td class="tnum">${r.fetch_seconds ?? '—'}s</td>
        <td class="tnum">${r.months_fetched ?? '—'}</td>
        <td class="tnum">${num(r.clean_records)}</td>
        <td class="tnum ${r.new_records ? '' : 'faint'}">${r.new_records ?? 0}</td>
        <td class="tnum" style="color:${r.alerts_opened ? 'var(--crit)' : 'var(--faint)'}">${r.alerts_opened ?? 0}</td>
        <td class="tnum faint">${r.emails_sent ?? 0}</td></tr>`).join('')}
      </tbody></table></div>`;
}

/* ── accuracy ─────────────────────────────────────────────── */

async function renderAccuracy() {
  const el = $('#v-accuracy');
  el.innerHTML = pageHead('SCREENING ACCURACY', 'How well the matcher performs', '')
    + `<div class="card">${emptyState('target', 'Measuring',
      'Building a labelled test set from the live feed and scoring the matcher…')}</div>`;
  let m;
  try { m = await api('/api/metrics?n=40'); }
  catch (e) { el.innerHTML = `<div class="card">${emptyState('alert', 'Unavailable', e.message)}</div>`; return; }

  const label = {
    TP_EXACT: 'Failed batch, copied exactly', TP_NOISY: 'Failed batch, typed with a mistake',
    TN_CLEAN: 'Ordinary stock, never failed', TN_COLLIDE: 'Same batch code, different medicine',
    TN_PRODUCT: 'Same medicine, a batch never failed'
  };
  const expect = {
    TP_EXACT: 'must alert', TP_NOISY: 'must still alert', TN_CLEAN: 'must stay silent',
    TN_COLLIDE: 'must stay silent', TN_PRODUCT: 'must stay silent'
  };

  el.innerHTML =
    pageHead('SCREENING ACCURACY', 'How well the matcher performs',
      'Measured against a labelled set built from the live feed — not asserted.') +

    `<div class="notice"><b>Where the number comes from.</b> There is no labelled pharmacy
      dataset for this task, so one is constructed from the feed itself: real failed batches
      that must be caught, and three kinds of near-miss that must not raise an alarm. The
      hard group is <b>same batch code, different medicine</b> — batch numbers are reused
      across companies, and that is where a careless matcher invents findings.</div>

    <div class="stats">
      ${statCard('o', 'target', (m.precision * 100).toFixed(1) + '%', 'Precision',
      'of what we flagged, how much was real')}
      ${statCard('', 'check', (m.recall * 100).toFixed(1) + '%', 'Recall',
      'of what was real, how much we caught')}
      ${statCard('i', 'chart', m.f1.toFixed(3), 'F1 score', `${m.n_items} labelled items`)}
      ${statCard(m.auto_band.fp ? 'c' : 'o', 'shield', String(m.auto_band.fp),
      'False alarms in Confirmed', 'the number that matters')}
    </div>

    <div class="grid g11">
      <div class="card"><div class="chead"><h3>All alerts</h3></div><div class="ml">
        <div class="mrow"><span>Precision</span><b>${(m.precision * 100).toFixed(1)}%</b></div>
        <div class="mrow"><span>Recall</span><b>${(m.recall * 100).toFixed(1)}%</b></div>
        <div class="mrow"><span>False alarm rate</span>
          <b style="color:var(--high)">${(m.false_positive_rate * 100).toFixed(1)}%</b></div>
        <div class="mrow"><span>Confusion (tp/fp/tn/fn)</span>
          <b>${m.confusion.tp} / ${m.confusion.fp} / ${m.confusion.tn} / ${m.confusion.fn}</b></div>
      </div></div>
      <div class="card"><div class="chead"><h3>Confirmed band only</h3>
        <div class="r"><span class="chip o">safety property</span></div></div><div class="ml">
        <div class="mrow"><span>Precision</span>
          <b style="color:var(--ok)">${(m.auto_band.precision * 100).toFixed(1)}%</b></div>
        <div class="mrow"><span>False positives reaching Confirmed</span>
          <b style="color:${m.auto_band.fp ? 'var(--crit)' : 'var(--ok)'}">${m.auto_band.fp}</b></div>
        <div class="mrow"><span>Held back for confirmation instead</span>
          <b style="color:var(--high)">${m.review_band_alerts}</b></div>
      </div>
      <div class="cbody" style="padding-top:2px;font-size:12.5px;color:var(--muted);line-height:1.65">
        Uncertain matches are neither suppressed nor auto-actioned. They appear in the
        <b style="color:var(--high)">Confirm</b> band, where the pharmacist reads the
        disagreement and decides.</div></div>
    </div>

    <div class="card"><div class="chead"><h3>By test group</h3></div>
      <table><thead><tr><th>GROUP</th><th>EXPECTED</th><th>ITEMS</th><th>ALERTED</th>
        <th>CORRECT</th></tr></thead><tbody>
      ${Object.entries(m.per_population).map(([k, v]) => `<tr>
        <td><b style="font-weight:600">${esc(label[k] || k)}</b></td>
        <td class="faint" style="font-size:12px">${esc(expect[k] || '')}</td>
        <td class="tnum">${v.n}</td><td class="tnum">${v.flagged}</td>
        <td><span class="chip ${v.correct === v.n ? 'o' : 'h'}">${v.correct}/${v.n}</span></td>
      </tr>`).join('')}</tbody></table></div>

    ${m.false_positives.length ? `<div class="card">
      <div class="chead"><h3>Every false alarm, and why it scored</h3>
        <span class="n">${m.false_positives.length}</span></div>
      <table><thead><tr><th>BATCH</th><th>MEDICINE ON SHELF</th><th>SCORE</th>
        <th>BAND</th><th>REASONING</th></tr></thead><tbody>
      ${m.false_positives.map(f => `<tr>
        <td class="tnum">${esc(f.batch)}</td>
        <td style="font-size:12.5px">${esc(f.product)}</td>
        <td class="tnum">${(f.score * 100).toFixed(0)}%</td>
        <td><span class="chip ${f.band === 'AUTO' ? 'c' : 'h'}">${f.band === 'AUTO' ? 'Confirmed' : 'Confirm'}</span></td>
        <td class="muted" style="font-size:12px">${f.reasons.map(esc).join('<br>')}</td>
      </tr>`).join('')}</tbody></table></div>` : ''}`;
}

/* ── batch lookup ─────────────────────────────────────────── */

function renderFeed() {
  $('#v-feed').innerHTML =
    pageHead('BATCH LOOKUP', 'Search the CDSCO source data',
      'Every row is retrieved directly from cdscoonline.gov.in. Nothing here is authored by us — we clean it and match it.') +

    `<div class="card">
      <div class="chead"><h3>Published records</h3>
        <span class="n">${state.feed.length} shown${state.q ? ` for “${esc(state.q)}”` : ''}</span>
        <div class="r faint" style="font-size:12px">search from the bar above</div></div>
      ${state.feed.length ? `<div style="overflow-x:auto"><table>
        <thead><tr><th>SEVERITY</th><th>PRODUCT</th><th>BATCH</th><th>MANUFACTURER</th>
          <th>PUBLISHED FINDING</th><th>MONTH</th><th>TESTED BY</th></tr></thead><tbody>
        ${state.feed.map(f => `<tr>
          <td><span class="chip ${sevClass(f.severity)}">${sevWord(f.severity)}</span></td>
          <td style="font-size:12.5px">${esc((f.product_name || '').slice(0, 44))}</td>
          <td class="tnum">${esc(f.batch_no)}${f.matchable ? ''
        : '<div class="faint" style="font-size:10px">not a usable code</div>'}</td>
          <td class="muted" style="font-size:12px">${esc((f.manufacturer || '—').slice(0, 28))}</td>
          <td class="muted" style="font-size:12px">${esc((f.failure_text || '').slice(0, 56))}</td>
          <td class="tnum faint">${esc((f.reported_month || '').slice(0, 7))}</td>
          <td class="faint" style="font-size:11.5px">${esc((f.tested_by || '—').slice(0, 20))}</td>
        </tr>`).join('')}</tbody></table></div>`
      : emptyState('search', 'No records match', 'Try a batch number, medicine or firm name.')}
    </div>`;
}

/* ── ledger ───────────────────────────────────────────────── */

function renderLedger() {
  $('#v-ledger').innerHTML =
    pageHead('COMPLIANCE LEDGER', 'The record an inspector reads',
      'Append-only. Entries cannot be edited or deleted from the application — a correction is made by adding another entry, the way a paper register is corrected.',
      `<button class="btn ghost" id="btnExport">${icon('file')} Printable register</button>`) +

    `<div class="card">
      <div class="chead"><h3>Recorded decisions</h3>
        <span class="n">${state.ledger.length}</span>
        <div class="r faint" style="font-size:12px">newest first</div></div>
      ${state.ledger.length ? `<div style="overflow-x:auto"><table>
        <thead><tr><th>WHEN (UTC)</th><th>BATCH</th><th>MEDICINE</th><th>ACTION</th>
          <th>RECORDED BY</th><th>MATCH</th><th>NOTES</th></tr></thead><tbody>
        ${state.ledger.map(l => `<tr>
          <td class="tnum faint" style="font-size:11.5px">${esc((l.created_at || '').replace('T', ' ').slice(0, 19))}</td>
          <td class="tnum">${esc(l.batch_no || '—')}</td>
          <td style="font-size:12.5px">${esc((l.product_name || '—').slice(0, 36))}</td>
          <td><span class="chip ${{ QUARANTINE: 'o', RETURN: 'i', ESCALATE: 'c', DISMISS: 'n' }[l.action] || 'p'}">
            ${esc(l.action)}</span></td>
          <td class="muted" style="font-size:12px">${esc(l.actor)}</td>
          <td class="tnum faint">${l.match_score != null
            ? Math.round(l.match_score * 100) + '%' : '—'}</td>
          <td class="muted" style="font-size:12px">${esc(l.notes || '')}</td>
        </tr>`).join('')}</tbody></table></div>`
      : emptyState('book', 'No entries yet',
        'Act on an alert and the decision is recorded here.')}
    </div>`;

  const b = $('#btnExport');
  if (b) b.onclick = () => window.open(`/api/pharmacy/${state.pid}/ledger/export`, '_blank');
}

/* ── how it works ─────────────────────────────────────────── */

function renderHow() {
  $('#v-how').innerHTML =
    pageHead('HOW IT WORKS', 'Design notes',
      'What this does, what it refuses to do, and why the matching is harder than a lookup.') +

    `<div class="grid g11">
      <div class="card"><div class="chead"><h3>The problem</h3></div>
        <div class="cbody" style="line-height:1.75;font-size:13.5px">
          <p style="margin-bottom:11px">CDSCO tests medicine samples and publishes the ones
          that fail. The list is public — but it is a list of <em>batches</em>, and a
          pharmacist holds <em>stock</em>. Joining the two is manual work nobody has time to
          do every month, so failed batches stay on shelves and get sold.</p>
          <p>This turns the direction around. Instead of a pharmacist searching the list,
          the list watches the shelf — automatically, every few hours.</p>
        </div></div>

      <div class="card"><div class="chead"><h3>The five stages</h3></div><div class="ml">
        <div class="mrow"><span><b>1 · INTAKE</b> — stock arrives by CSV from billing software</span></div>
        <div class="mrow"><span><b>2 · MATCH</b> — each line is compared against every published batch</span></div>
        <div class="mrow"><span><b>3 · ALERT</b> — ranked by danger, not by date</span></div>
        <div class="mrow"><span><b>4 · ACT</b> — quarantine, return, escalate or dismiss</span></div>
        <div class="mrow"><span><b>5 · LEDGER</b> — the decision becomes evidence</span></div>
      </div></div>
    </div>

    <div class="card"><div class="chead"><h3>Why matching is not a simple lookup</h3></div>
      <div class="cbody" style="line-height:1.75;font-size:13.5px;color:var(--ink2)">
        <p style="margin-bottom:11px"><b style="color:var(--ink)">The published data is damaged.</b>
          Batch codes arrive with line breaks inside them; product names arrive with broken
          characters where an encoding step failed. Roughly one record in twelve needs repair
          before it can be compared at all — and an unrepaired record fails silently, which
          is the worst outcome because the screen still says clear.</p>
        <p style="margin-bottom:11px"><b style="color:var(--ink)">Batch codes are not unique.</b>
          Different companies reuse the same short codes. The batch signal carries 0.60 of
          the score and the alert threshold is 0.75 — so a batch match alone is
          arithmetically incapable of raising an alert. The medicine name or the manufacturer
          must agree as well.</p>
        <p><b style="color:var(--ink)">Some rows have no batch code at all.</b> When CDSCO
          reports unlabelled or counterfeit product, the batch column holds words like
          “Not applicable”. Those records are kept and shown, but never matched — otherwise
          one placeholder would link two dozen unrelated products together.</p>
      </div></div>

    <div class="card"><div class="chead"><h3>What this deliberately does not do</h3></div>
      <div class="cbody" style="line-height:1.75;font-size:13.5px;color:var(--ink2)">
        <p style="margin-bottom:10px">It does not make a medical judgement. The severity
          shown is CDSCO's own recall class, derived from which test the sample failed.</p>
        <p style="margin-bottom:10px">It does not act on its own. No stock is quarantined,
          no report is sent and no ledger entry is written without a person pressing a
          button. Dismissals are recorded too.</p>
        <p>It does not claim to see counterfeits CDSCO has not published. If a batch was
          never tested it will not appear here, and the application says so rather than
          implying the shelf is clean.</p>
      </div></div>`;
}

/* ── drawer ───────────────────────────────────────────────── */

function openDrawer(id) {
  const a = state.alerts.find(x => x.id === id);
  if (!a) return;
  const rem = remaining(a.deadline_at);
  const tone = { I: '', II: ' w', III: ' i' }[a.recall_class] || ' i';
  const pct = Math.round((a.score || 0) * 100);
  const done = a.status !== 'OPEN';
  const canWrite = state.role === 'owner' || state.role === 'pharmacist';
  const confirmed = a.band === 'AUTO';

  $('#dbody').innerHTML = `
    <div class="deadline${tone}">
      <b>${rem.over ? 'OVERDUE' : rem.text}</b>
      <span>CLASS ${esc(a.recall_class)} · ${a.recall_class === 'I'
      ? 'SALE MUST STOP WITHIN 24 HOURS' : a.recall_class === 'II'
        ? 'ACT WITHIN 10 DAYS' : 'ACT WITHIN 30 DAYS'}</span>
    </div>

    <div class="dsec">
      <span class="chip ${sevClass(a.severity)}">${sevWord(a.severity)}</span>
      <div class="dtitle">${esc(a.product_name)}</div>
      <div class="muted" style="font-size:13px;line-height:1.65">${esc(a.failure_text)}</div>
      <div style="margin-top:10px">${(a.failure_tags || []).map(t =>
        `<span class="tag">${esc(t)}</span>`).join('')}</div>
    </div>

    <div class="dsec"><h4>WHY THIS WAS FLAGGED</h4>
      <div class="why ${confirmed ? 'ok' : ''}">
        <div><b>${pct}% overall confidence</b> — ${confirmed
      ? '<span style="color:var(--ok)">strong match, treat as a real finding</span>'
      : '<span style="color:var(--high)">probable match, confirm before acting</span>'}</div>
        <ul>${(a.reasons || []).map(r => `<li>${esc(r)}</li>`).join('')}</ul>
        <div class="sigs">
          <span>batch <em>${Math.round(a.batch_score * 100)}%</em></span>
          <span>name <em>${Math.round(a.product_score * 100)}%</em></span>
          <span>firm <em>${Math.round(a.mfr_score * 100)}%</em></span>
        </div>
      </div></div>

    <div class="dsec"><h4>BATCH RECORD</h4><dl class="kv">
      <dt>BATCH NUMBER</dt><dd style="color:var(--crit);font-weight:600">${esc(a.batch_no)}</dd>
      <dt>MANUFACTURER</dt><dd>${esc(a.manufacturer || 'not stated')}</dd>
      <dt>ON SHELF</dt><dd>${num(a.quantity)} ${esc(a.unit || '')} · ${money(a.quantity * a.unit_price)}</dd>
      <dt>SUPPLIER</dt><dd>${esc(a.supplier || 'not recorded')}</dd>
      <dt>EXPIRY</dt><dd>${esc(a.expiry || '—')}</dd>
      <dt>REPORTED</dt><dd>${esc((a.reported_month || '').slice(0, 7))}</dd>
      <dt>TESTED BY</dt><dd>${esc(a.tested_by || '—')}</dd>
      <dt>SOURCE</dt><dd>${esc(a.reporting_source || '—')}${a.tab === 'spurious'
      ? ' <span class="chip c">SPURIOUS</span>' : ''}</dd>
    </dl></div>

    <div class="dsec"><h4>RECORD A DECISION</h4>
      ${done ? `<div class="muted" style="font-size:13px">Already recorded as
          <b>${esc(a.status)}</b>. The ledger keeps the original entry; add a further
          entry to correct it.</div>`
      : !canWrite ? `<div class="muted" style="font-size:13px">Your role
          (${esc(state.role)}) is read-only for this pharmacy.</div>`
        : `<textarea id="notes" placeholder="Notes — where the stock was moved, who was informed"></textarea>
         <div class="acts">
           <button class="act q" data-act="QUARANTINE">${icon('check')} Quarantine stock</button>
           <button class="act r" data-act="RETURN">${icon('refresh')} Return to supplier</button>
           <button class="act e" data-act="ESCALATE">${icon('alert')} Report to Inspector</button>
           <button class="act d" data-act="DISMISS">${icon('out')} Not a match</button>
         </div>
         <p class="faint" style="font-size:11.5px;margin-top:11px;line-height:1.6">
           Recorded against <b>${esc(state.me.name || state.me.email)}</b> from your
           signed-in session — the register's author cannot be set by the browser. Every
           button writes one timestamped line including the match confidence at the time.
           Dismissing is recorded too.</p>`}
    </div>`;

  $$('#dbody .act').forEach(b => b.onclick = () => act(a.id, b.dataset.act));
  $('#scrim').classList.add('on');
  $('#drawer').classList.add('on');
}

const closeDrawer = () => {
  $('#scrim').classList.remove('on');
  $('#drawer').classList.remove('on');
};

async function act(alertId, action) {
  $$('#dbody .act').forEach(b => b.disabled = true);
  try {
    await post(`/api/pharmacy/${state.pid}/ledger`,
      { alert_id: alertId, action, notes: $('#notes')?.value || '' });
    toast(`Recorded: ${action.toLowerCase()}`);
    closeDrawer();
    await loadAll();
  } catch (e) {
    toast(e.message, 'err');
    $$('#dbody .act').forEach(b => b.disabled = false);
  }
}

/* ── loading and routing ──────────────────────────────────── */

async function loadAll() {
  // The list endpoints are paginated and return {total, items}. Overview stays
  // a plain object. Totals are kept separately so counts can show the true
  // figure even when only a page of rows has been fetched.
  const [o, al, inv, led] = await Promise.all([
    api(`/api/pharmacy/${state.pid}/overview`),
    api(`/api/pharmacy/${state.pid}/alerts?status=ALL&limit=500`),
    api(`/api/pharmacy/${state.pid}/inventory?limit=400`),
    api(`/api/pharmacy/${state.pid}/ledger?limit=300`)
  ]);
  state.overview = o;
  state.alerts = al.items; state.alertTotal = al.total;
  state.inventory = inv.items; state.invTotal = inv.total; state.invTotals = inv.totals;
  state.ledger = led.items; state.ledgerTotal = led.total;
  state.stats = null;                       // recomputed when Reports opens

  const open = state.alerts.filter(a => a.status === 'OPEN').length;
  const cA = $('#cAlerts');
  cA.textContent = open;
  cA.className = 'count' + (open ? ' hot' : '');
  $('#cInv').textContent = num(state.invTotals?.lines ?? state.inventory.length);
  $('#cLed').textContent = num(state.ledgerTotal);

  const sch = o.scheduler || {};
  nextRunAt = sch.next_run_in_seconds != null ? Date.now() + sch.next_run_in_seconds * 1000 : null;
  $('#orgSync').textContent = 'Last sync ' + istTime(o.last_sync?.finished_at);
  redraw();
}

const VIEWS = {
  overview: ['OVERVIEW', () => `${greeting()}, ${(state.me?.name || '').split(' ')[0] || 'there'}`, renderOverview],
  alerts: ['REGULATORY ALERTS', () => 'Regulatory alerts', renderAlerts],
  inventory: ['INVENTORY SCREENING', () => 'Inventory screening', renderInventory],
  import: ['IMPORT STOCK', () => 'Import stock', renderImport],
  stats: ['REPORTS', () => 'Reports', renderStats],
  accuracy: ['SCREENING ACCURACY', () => 'Screening accuracy', renderAccuracy],
  feed: ['BATCH LOOKUP', () => 'Batch lookup', renderFeed],
  ledger: ['COMPLIANCE LEDGER', () => 'Compliance ledger', renderLedger],
  how: ['HOW IT WORKS', () => 'How it works', renderHow]
};
let view = 'overview';

const redraw = () => VIEWS[view][2]();

async function go(v, push = true) {
  if (!VIEWS[v]) v = 'overview';
  view = v;
  if (push && location.hash.slice(1) !== v) location.hash = v;
  $$('.nav').forEach(b => b.classList.toggle('on', b.dataset.v === v));
  $$('.view').forEach(s => s.classList.toggle('on', s.id === 'v-' + v));
  $('#crumb').textContent = VIEWS[v][0];
  $('#greet').textContent = VIEWS[v][1]();
  $('#searchWrap').style.visibility =
    ['alerts', 'inventory', 'feed'].includes(v) ? 'visible' : 'hidden';
  if (v === 'feed') await loadFeed();
  if (v === 'inventory') await loadInventory();
  redraw();
}
window.addEventListener('hashchange', () => go(location.hash.slice(1) || 'overview', false));

async function loadFeed() {
  state.feed = await api(`/api/feed?limit=80&q=${encodeURIComponent(state.q)}`);
}

/* Inventory search is a server query rather than a client filter: a register
   with fifty thousand lines should not be shipped over the wire to be grepped
   in the browser. */
async function loadInventory() {
  const r = await api(`/api/pharmacy/${state.pid}/inventory`
    + `?limit=400&q=${encodeURIComponent(state.q)}`);
  state.inventory = r.items; state.invTotal = r.total; state.invTotals = r.totals;
}

/* ── events ───────────────────────────────────────────────── */

document.addEventListener('click', async e => {
  const nav = e.target.closest('.nav'); if (nav) return go(nav.dataset.v);
  const g = e.target.closest('[data-go]'); if (g) return go(g.dataset.go);
  const row = e.target.closest('[data-id]'); if (row) return openDrawer(Number(row.dataset.id));
  if (e.target.closest('[data-act="sync"]')) return runSync();
});
$('#dClose').onclick = closeDrawer;
$('#scrim').onclick = closeDrawer;
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') closeDrawer();
  if (e.key === '/' && document.activeElement.tagName !== 'INPUT'
    && document.activeElement.tagName !== 'TEXTAREA') {
    if ($('#searchWrap').style.visibility !== 'hidden') { e.preventDefault(); $('#search').focus(); }
  }
});

let searchTimer;
$('#search').oninput = e => {
  state.q = e.target.value;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(async () => {
    if (view === 'feed') await loadFeed();
    if (view === 'inventory') await loadInventory();
    redraw();
  }, 220);
};

async function runSync() {
  setSyncing(true);
  try {
    const r = await post('/api/sync', { fetch: true, notify: true });
    toast(r.ok
      ? `Screened ${num(r.clean_records)} records in ${r.coverage?.fetch_seconds ?? '?'}s`
      + ` — ${r.alerts_opened} new alert(s), ${r.emails_sent} email(s)`
      : 'Screening failed: ' + r.error, r.ok ? null : 'err');
    await loadAll();
  } catch (e) { toast(e.message, 'err'); }
  finally { setSyncing(false); }
}

boot();
