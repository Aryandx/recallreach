import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { api, post } from '../api.js';
import { useAuth } from '../auth/AuthContext.jsx';
import { useToast } from '../components/Toast.jsx';
import { num } from '../format.js';
import { useLiveStream } from './useLiveStream.js';

const PharmacyDataContext = createContext(null);

export function PharmacyDataProvider({ children }) {
  const { pid, role, me } = useAuth();
  const toast = useToast();

  const [overview, setOverview] = useState({});
  const [alerts, setAlerts] = useState([]);
  const [inventory, setInventory] = useState([]);
  const [invTotals, setInvTotals] = useState(null);
  const [ledger, setLedger] = useState([]);
  const [ledgerTotal, setLedgerTotal] = useState(0);
  const [stats, setStats] = useState(null);
  const [ready, setReady] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [nextRunAt, setNextRunAt] = useState(null);

  const load = useCallback(async () => {
    if (!pid) return;
    const [o, al, inv, led] = await Promise.all([
      api(`/api/pharmacy/${pid}/overview`),
      api(`/api/pharmacy/${pid}/alerts?status=ALL&limit=500`),
      api(`/api/pharmacy/${pid}/inventory?limit=400`),
      api(`/api/pharmacy/${pid}/ledger?limit=300`),
    ]);
    setOverview(o);
    setAlerts(al.items);
    setInventory(inv.items);
    setInvTotals(inv.totals);
    setLedger(led.items);
    setLedgerTotal(led.total);
    setStats(null);
    const sch = o.scheduler || {};
    setNextRunAt(sch.next_run_in_seconds != null ? Date.now() + sch.next_run_in_seconds * 1000 : null);
    setReady(true);
  }, [pid]);

  useEffect(() => {
    setReady(false);
    load();
  }, [load]);

  const refresh = useCallback(async () => {
    await load();
  }, [load]);

  const live = useLiveStream(!!pid, {
    alerts_changed: async () => {
      await refresh();
      toast(`Alerts updated`);
    },
    sync_started: () => setSyncing(true),
    sync_finished: async (e) => {
      setSyncing(false);
      const d = JSON.parse(e.data);
      await refresh();
      toast(
        d.ok === false
          ? 'Scheduled check failed'
          : `Scheduled check complete — ${num(d.records)} records in ${d.seconds ?? '?'}s` +
              (d.alerts_opened ? `, ${d.alerts_opened} new alert(s)` : ''),
        d.ok === false ? 'err' : undefined,
      );
    },
    sync_failed: (e) => {
      setSyncing(false);
      toast('Scheduled check failed: ' + (JSON.parse(e.data).error || ''), 'err');
    },
    import_finished: refresh,
    ledger_entry: refresh,
    inventory_changed: refresh,
  });

  const runSync = useCallback(async () => {
    setSyncing(true);
    try {
      const r = await post('/api/sync', { fetch: true, notify: true });
      toast(
        r.ok
          ? `Screened ${num(r.clean_records)} records in ${r.coverage?.fetch_seconds ?? '?'}s` +
              ` — ${r.alerts_opened} new alert(s), ${r.emails_sent} email(s)`
          : 'Screening failed: ' + r.error,
        r.ok ? undefined : 'err',
      );
      await refresh();
    } catch (e) {
      toast(e.message, 'err');
    } finally {
      setSyncing(false);
    }
  }, [refresh, toast]);

  const loadStats = useCallback(
    async (force) => {
      if (stats && !force) return stats;
      const s = await api(`/api/pharmacy/${pid}/stats`);
      setStats(s);
      return s;
    },
    [pid, stats],
  );

  const openAlerts = alerts.filter((a) => a.status === 'OPEN').length;

  const value = {
    pid, role, me,
    overview, alerts, inventory, invTotals, ledger, ledgerTotal, stats,
    ready, live, syncing, nextRunAt, openAlerts,
    refresh, runSync, loadStats,
  };

  return <PharmacyDataContext.Provider value={value}>{children}</PharmacyDataContext.Provider>;
}

export const usePharmacyData = () => useContext(PharmacyDataContext);
