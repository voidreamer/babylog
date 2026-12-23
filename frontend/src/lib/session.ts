/**
 * Sign-in with Google through our own API, and the session it returns.
 *
 * The session lives in localStorage and is read synchronously, so returning users see
 * their dashboard at once, also offline. The server decides whether it is still valid:
 * a 401 on any request ends it (see api/client.ts).
 */
import { Capacitor } from '@capacitor/core';
import { BabylogBridge } from '../native/babylogBridge';

export const API_BASE = import.meta.env.VITE_API_URL || '';

const SESSION_KEY = 'heybub-session';
const PENDING_KEY = 'heybub-pending-login';

export interface User {
    id: string;
    email: string;
}

export interface Session {
    token: string;
    user: User;
}

function readSession(): Session | null {
    try {
        const stored = JSON.parse(localStorage.getItem(SESSION_KEY) || 'null');
        return stored?.token && stored?.user?.id ? stored : null;
    } catch {
        return null;
    }
}

let session = readSession();
const listeners = new Set<() => void>();

export const getSession = () => session;

export function subscribe(listener: () => void): () => void {
    listeners.add(listener);
    return () => { listeners.delete(listener); };
}

/** Share the session with the iOS widgets and Siri shortcuts. */
export async function pushSessionToNative(): Promise<void> {
    if (!Capacitor.isNativePlatform()) return;
    try {
        if (session) await BabylogBridge.setSession({ token: session.token, apiBaseUrl: API_BASE });
        else await BabylogBridge.clearSession();
    } catch (e) {
        console.warn('[Auth] Could not share the session with widgets', e);
    }
}

function setSession(next: Session | null) {
    session = next;
    if (next) localStorage.setItem(SESSION_KEY, JSON.stringify(next));
    else localStorage.removeItem(SESSION_KEY);
    void pushSessionToNative();
    listeners.forEach(listener => listener());
}

// Signing in or out in one tab applies to the others
window.addEventListener('storage', (event) => {
    if (event.key !== SESSION_KEY) return;
    session = readSession();
    listeners.forEach(listener => listener());
});

async function post(path: string, body: unknown, token?: string): Promise<Response> {
    return fetch(`${API_BASE}/api/auth${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
        body: JSON.stringify(body),
    });
}

/** Begin signing in. Returns the Google page to open. */
export async function startLogin(): Promise<string> {
    // Google only redirects to https addresses, so the phone app goes through our API
    const redirectUri = Capacitor.isNativePlatform()
        ? `${API_BASE}/api/auth/google/native`
        : `${window.location.origin}${import.meta.env.VITE_BASE_PATH || '/'}callback`;

    const response = await post('/google/start', { redirect_uri: redirectUri });
    if (!response.ok) throw new Error(`Could not start sign-in (${response.status})`);
    const { url, state, verifier } = await response.json();
    localStorage.setItem(PENDING_KEY, JSON.stringify({ state, verifier, redirectUri }));
    return url;
}

/** Finish signing in with the parameters Google sent back. */
export async function finishLogin(params: URLSearchParams): Promise<void> {
    const pending = JSON.parse(localStorage.getItem(PENDING_KEY) || 'null');
    localStorage.removeItem(PENDING_KEY);

    if (params.get('error')) throw new Error(params.get('error')!);
    const code = params.get('code');
    // The state proves this answer belongs to a sign-in started here
    if (!code || !pending || params.get('state') !== pending.state) {
        throw new Error('Sign-in expired. Please try again.');
    }

    const response = await post('/google/finish', {
        code,
        verifier: pending.verifier,
        redirect_uri: pending.redirectUri,
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
        throw new Error(typeof body.detail === 'string' ? body.detail : `Sign-in failed (${response.status})`);
    }
    setSession({ token: body.token, user: body.user });
}

/** Sign out here, and on the server when it can be reached. */
export async function signOut(): Promise<void> {
    const token = session?.token;
    setSession(null);
    if (token) await post('/logout', {}, token).catch(() => {});
}

/** The server no longer accepts this token. Ignored if another session replaced it meanwhile. */
export function sessionRejected(token: string) {
    if (session?.token === token) setSession(null);
}

/** Remove tokens left by the previous login (Supabase). */
export function removeOldLogin() {
    Object.keys(localStorage)
        .filter(key => key.startsWith('sb-') && key.includes('-auth-token'))
        .forEach(key => localStorage.removeItem(key));
}
