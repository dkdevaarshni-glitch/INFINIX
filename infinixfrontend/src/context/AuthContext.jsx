import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import {
  clearAuthSession,
  clearSessionExpiredFlag,
  getAuthToken,
  getStoredUserSession,
  registerUnauthorizedHandler,
  setAuthSession,
  setSessionExpiredFlag,
} from '../services/apiClient';
import { authService } from '../services/authService';

const AuthContext = createContext(null);

export function getDefaultRouteForRole(role) {
  switch (String(role || '').toUpperCase()) {
    case 'KITCHEN':
      return '/kitchen';
    case 'ADMIN':
      return '/admin';
    case 'STAFF':
    case 'STUDENT':
    default:
      return '/menu';
  }
}

export function AuthProvider({ children }) {
  const [session, setSession] = useState(() => {
    const token = getAuthToken();
    const stored = getStoredUserSession();
    if (token && stored?.user && stored?.role) {
      return stored;
    }
    return null;
  });

  const logout = useCallback(() => {
    clearSessionExpiredFlag();
    clearAuthSession();
    setSession(null);
  }, []);

  useEffect(() => {
    registerUnauthorizedHandler(() => {
      setSessionExpiredFlag();
      clearAuthSession();
      setSession(null);
    });
    return () => registerUnauthorizedHandler(null);
  }, []);

  const login = useCallback(async ({ email, password }) => {
    const response = await authService.login({ email, password });
    clearSessionExpiredFlag();
    const nextSession = {
      role: response.role,
      user: response.user,
    };
    setAuthSession(response.access_token, nextSession);
    setSession(nextSession);
    return response;
  }, []);

  const value = useMemo(
    () => ({
      user: session?.user || null,
      role: session?.role || null,
      isAuthenticated: Boolean(session?.user && getAuthToken()),
      login,
      logout,
      getDefaultRouteForRole,
    }),
    [session, login, logout]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used inside AuthProvider');
  }
  return ctx;
}
