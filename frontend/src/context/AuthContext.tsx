import { createContext, useContext, useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import type { AdminUser } from '../types';
import { getProfile, loginAdmin } from '../api/admin';
import { storage } from '../lib/storage';

interface AuthContextValue {
  user: AdminUser | null;
  token: string | null;
  loading: boolean;
  signIn: (username: string, password: string) => Promise<void>;
  signOut: () => void;
  refreshProfile: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(storage.getAdminToken());
  const [user, setUser] = useState<AdminUser | null>(null);
  const [loading, setLoading] = useState<boolean>(!!token);

  async function refreshProfile() {
    if (!storage.getAdminToken()) {
      setUser(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const profile = await getProfile();
      setUser(profile);
    } catch {
      storage.clearAdminToken();
      setToken(null);
      setUser(null);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refreshProfile();
  }, []);

  async function signIn(username: string, password: string) {
    const result = await loginAdmin(username, password);
    storage.setAdminToken(result.access_token);
    setToken(result.access_token);
    try {
      const profile = await getProfile();
      setUser(profile);
    } catch (error) {
      storage.clearAdminToken();
      setToken(null);
      setUser(null);
      throw error;
    }
  }

  function signOut() {
    storage.clearAdminToken();
    setToken(null);
    setUser(null);
  }

  const value = useMemo(() => ({ user, token, loading, signIn, signOut, refreshProfile }), [user, token, loading]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) throw new Error('useAuth must be used inside AuthProvider');
  return context;
}
