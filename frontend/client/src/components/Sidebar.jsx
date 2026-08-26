import { NavLink } from 'react-router-dom';
import Icon from '../icons/Icon.jsx';
import { NAV_SECTIONS } from '../nav.js';
import { num } from '../format.js';
import { useAuth } from '../auth/AuthContext.jsx';
import { usePharmacyData } from '../hooks/usePharmacyData.jsx';

export default function Sidebar({ slim }) {
  const { pharmacy } = useAuth();
  const { openAlerts, alerts, invTotals, ledgerTotal } = usePharmacyData();

  const counts = {
    open: openAlerts,
    matched: alerts.length,
    inventory: invTotals?.lines ?? 0,
    ledger: ledgerTotal,
  };

  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="btile">
          <Icon name="shield" />
        </div>
        <div className="bwrap">
          <b>RecallReach</b>
          <span>NSQ &amp; SPURIOUS BATCH MONITORING</span>
        </div>
      </div>

      <nav>
        {NAV_SECTIONS.map((section) => (
          <div key={section.title}>
            <div className="navsec">{section.title}</div>
            {section.items.map((item) => (
              <NavLink
                key={item.key}
                to={item.to}
                end={item.to === '/'}
                className={({ isActive }) => 'nav' + (isActive ? ' on' : '')}
              >
                <Icon name={item.icon} />
                <span className="navlabel">{item.label}</span>
                {item.count && (
                  <span className={'count' + (item.count === 'open' && counts.open ? ' hot' : '')}>
                    {num(counts[item.count])}
                  </span>
                )}
              </NavLink>
            ))}
          </div>
        ))}
      </nav>

      <div className="storecard">
        <b>{pharmacy?.name || 'Pharmacy'}</b>
        <div className="live">
          <i />
          Monitoring Active
        </div>
        <div className="sid">STORE ID</div>
        <div className="sval">{pharmacy?.licence_no || '—'}</div>
      </div>

      <NavLink to="/settings" className={({ isActive }) => 'settingslink' + (isActive ? ' on' : '')}>
        <Icon name="gear" />
        <span className="settingslabel">Settings</span>
        <Icon name="chev" />
      </NavLink>
    </aside>
  );
}
