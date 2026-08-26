import { createContext, useCallback, useContext, useState } from 'react';
import { usePharmacyData } from './usePharmacyData.jsx';

const AlertDrawerContext = createContext(null);

export function AlertDrawerProvider({ children }) {
  const { alerts } = usePharmacyData();
  const [openId, setOpenId] = useState(null);
  const open = useCallback((id) => setOpenId(id), []);
  const close = useCallback(() => setOpenId(null), []);
  const alert = openId != null ? alerts.find((a) => a.id === openId) || null : null;

  return (
    <AlertDrawerContext.Provider value={{ alert, open, close }}>{children}</AlertDrawerContext.Provider>
  );
}

export const useAlertDrawer = () => useContext(AlertDrawerContext);
