import { useLocation } from 'react-router-dom';
import Icon from '../icons/Icon.jsx';
import { istTime } from '../format.js';
import { SEARCHABLE_PATHS } from '../nav.js';
import { useAuth } from '../auth/AuthContext.jsx';
import { usePharmacyData } from '../hooks/usePharmacyData.jsx';
import { useSearchQuery } from '../hooks/useSearchQuery.jsx';
import { SearchBox } from './Toolbar.jsx';

function initials(name) {
  return (name || '')
    .split(/[\s@.]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join('');
}

export default function Header({ onBurger }) {
  const { pathname } = useLocation();
  const { me, role, pharmacy, logout } = useAuth();
  const { overview, live, syncing, runSync } = usePharmacyData();
  const { q, setQ } = useSearchQuery();

  const showSearch = SEARCHABLE_PATHS.has(pathname);
  const who = me?.name || me?.email || '';

  return (
    <header>
      <button className="burger" onClick={onBurger}>
        <Icon name="menu" />
      </button>
      <div className="crumb">
        <h2>{pharmacy?.name || 'RecallReach'}</h2>
        <div className="sub">Last synchronized {istTime(overview.last_sync?.finished_at)}</div>
      </div>

      {showSearch && <SearchBox value={q} onChange={setQ} placeholder="Search batches, products, CDSCO references" />}

      <button className="btn ghost sm" style={{ marginLeft: showSearch ? 0 : 'auto' }} disabled={syncing} onClick={runSync}>
        {syncing ? <span className="spin" /> : <Icon name="refresh" />}
        {syncing ? 'Syncing' : 'Sync Feed'}
      </button>

      <button className="hdrIcon" title="Live connection">
        <Icon name="bell" />
        <i className={'dot' + (live ? ' live' : '')} />
      </button>

      <div className="hsep" />
      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <div style={{ lineHeight: 1.35, textAlign: 'right' }}>
          <b style={{ display: 'block', fontSize: 13.5 }}>{who || '–'}</b>
          <span style={{ fontSize: 11, color: 'var(--faint)', fontWeight: 600 }}>{role ? role.toUpperCase() : ''}</span>
        </div>
        <div className="av" style={{ width: 36, height: 36 }}>{initials(who) || '–'}</div>
        <button className="hdrIcon" title="Sign out" onClick={logout}>
          <Icon name="exit" />
        </button>
      </div>
    </header>
  );
}
