import { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { api, AuthRequiredError, post } from '../api.js';

const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  const [me, setMe] = useState(null);
  const [pharmacy, setPharmacy] = useState(null);
  const [loading, setLoading] = useState(true);
  const [authConfig, setAuthConfig] = useState({});

  const membership = me?.memberships?.[0] || null;
  const pid = membership?.pharmacy_id ?? null;
  const role = membership?.role ?? null;

  const refreshMe = useCallback(async () => {
    try {
      const m = await api('/api/auth/me');
      setMe(m);
      return m;
    } catch (e) {
      setMe(null);
      if (!(e instanceof AuthRequiredError)) throw e;
      return null;
    }
  }, []);

  useEffect(() => {
    (async () => {
      const m = await refreshMe();
      // Fetched unconditionally: the sign-in screen is also reachable after a
      // sign-out, when a stale config would hide the Google button.
      const cfg = await fetch('/api/auth/config').then((r) => r.json()).catch(() => ({}));
      setAuthConfig(cfg);
      setLoading(false);
    })();
  }, [refreshMe]);

  useEffect(() => {
    if (!pid) {
      setPharmacy(null);
      return;
    }
    api(`/api/pharmacy/${pid}`).then(setPharmacy).catch(() => setPharmacy(null));
  }, [pid]);

  const login = useCallback(
    async (email, password) => {
      await post('/api/auth/login', { email, password });
      await refreshMe();
    },
    [refreshMe],
  );

  /* Both sign-up routes issue a session on success, exactly as sign-in does,
     so the new account lands straight in its workspace instead of being sent
     back to a form it has just completed. */
  const signup = useCallback(
    async (email, password, name, pharmacyName, city) => {
      await post('/api/auth/signup', {
        email, password, name, pharmacy_name: pharmacyName, city,
      });
      await refreshMe();
    },
    [refreshMe],
  );

  const signupWithInvite = useCallback(
    async (email, password, name, inviteCode) => {
      await post('/api/auth/signup/invite', {
        email, password, name, invite_code: inviteCode,
      });
      await refreshMe();
    },
    [refreshMe],
  );

  const logout = useCallback(async () => {
    await api('/api/auth/logout', { method: 'POST' }).catch(() => {});
    setMe(null);
    setPharmacy(null);
  }, []);

  const value = {
    me, pharmacy, pid, role, loading, authConfig,
    login, signup, signupWithInvite, logout, refreshMe, setPharmacy,
  };
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export const useAuth = () => useContext(AuthContext);
