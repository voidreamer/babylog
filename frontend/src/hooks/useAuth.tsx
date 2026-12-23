import { useEffect, createContext, useContext, useSyncExternalStore, ReactNode } from 'react';
import { Capacitor } from '@capacitor/core';
import { Browser } from '@capacitor/browser';
import { getSession, pushSessionToNative, removeOldLogin, signOut, startLogin, subscribe, type User } from '../lib/session';
import { identifyUser, resetUser, trackEvent } from '../utils/analytics';

interface AuthContextValue {
    user: User | null;
    login: () => Promise<void>;
    logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

interface AuthProviderProps {
    children: ReactNode;
}

async function login() {
    const url = await startLogin();
    // On native, open Google in the system browser: it refuses to run inside a WebView.
    // It comes back through heybub://callback (see main.tsx).
    if (Capacitor.isNativePlatform()) await Browser.open({ url });
    else window.location.assign(url);
}

export function AuthProvider({ children }: AuthProviderProps) {
    const user = useSyncExternalStore(subscribe, getSession)?.user ?? null;

    useEffect(() => {
        removeOldLogin();
        void pushSessionToNative();

        // heybub.app links here with a theme, and older versions of it with login tokens
        const params = new URLSearchParams(window.location.search);
        const theme = params.get('theme');
        if (theme === 'dark' || theme === 'light') localStorage.setItem('theme', theme);
        if (['theme', 'auth_relay', 'refresh_token'].filter(key => params.has(key)).length) {
            ['theme', 'auth_relay', 'refresh_token'].forEach(key => params.delete(key));
            const query = params.toString();
            window.history.replaceState({}, '', window.location.pathname + (query ? `?${query}` : ''));
        }
    }, []);

    // Identify/reset user in Sentry + Mixpanel when auth state changes
    const userId = user?.id;
    const email = user?.email;
    useEffect(() => {
        if (userId) {
            identifyUser(userId, email);
            trackEvent('Login');
        } else {
            resetUser();
        }
    }, [userId, email]);

    return (
        <AuthContext.Provider value={{ user, login, logout: signOut }}>
            {children}
        </AuthContext.Provider>
    );
}

export function useAuth(): AuthContextValue {
    const context = useContext(AuthContext);
    if (!context) {
        throw new Error('useAuth must be used within AuthProvider');
    }
    return context;
}
