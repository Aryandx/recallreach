import { useEffect, useState } from 'react';
import { Outlet, useLocation } from 'react-router-dom';
import Sidebar from './Sidebar.jsx';
import Header from './Header.jsx';
import AlertDrawer from './AlertDrawer.jsx';
import { useAlertDrawer } from '../hooks/useAlertDrawer.jsx';
import { PAGE_TITLES } from '../nav.js';

const MOBILE_QUERY = '(max-width: 780px)';

export default function Layout() {
  const [slim, setSlim] = useState(() =>
    typeof window !== 'undefined' ? window.matchMedia(MOBILE_QUERY).matches : false,
  );
  const { alert, close } = useAlertDrawer();
  const { pathname } = useLocation();

  useEffect(() => {
    const [, title] = PAGE_TITLES[pathname] || PAGE_TITLES['/'];
    document.title = `${title} — RecallReach`;
    if (window.matchMedia(MOBILE_QUERY).matches) setSlim(true);
  }, [pathname]);

  useEffect(() => {
    const mq = window.matchMedia(MOBILE_QUERY);
    const onChange = (e) => { if (e.matches) setSlim(true); };
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  return (
    <div className={'shell' + (slim ? ' slim' : '')}>
      <Sidebar slim={slim} />
      <div className="sidebar-scrim" onClick={() => setSlim(true)} />
      <main>
        <Header onBurger={() => setSlim((s) => !s)} />
        <div className="body">
          <div className="view">
            <Outlet />
          </div>
        </div>
      </main>
      <AlertDrawer alert={alert} onClose={close} />
    </div>
  );
}
