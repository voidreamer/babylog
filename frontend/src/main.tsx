/* eslint-disable @typescript-eslint/no-explicit-any */
import './i18n';
// Self-hosted fonts — eliminates render-blocking Google Fonts network request
import '@fontsource-variable/nunito';
import '@fontsource-variable/quicksand';
// Moonlight fonts (loaded unconditionally; opt-in UI activates via [data-ui="moonlight"])
import '@fontsource-variable/geist';
import '@fontsource-variable/geist-mono';
import '@fontsource/instrument-serif';
import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import App from './App'
import './index.css'
import './components/moonlight/moonlight.css'
import { initAnalytics } from './utils/analytics';

// Initialize Sentry + Mixpanel before rendering
initAnalytics();
import { Capacitor } from '@capacitor/core';
import { App as CapApp } from '@capacitor/app';
import { Browser } from '@capacitor/browser';
import { LocalNotifications } from '@capacitor/local-notifications';
import { toast } from 'sonner';
import { finishLogin } from './lib/session';

// On native, Google returns through heybub://callback?code=...&state=...
if (Capacitor.isNativePlatform()) {
    let lastHandledUrl = '';

    const handleDeepLink = async (url: string) => {
        // The same link can fire from both getLaunchUrl and appUrlOpen, and its code works once
        if (url === lastHandledUrl || !url.startsWith('heybub://callback')) return;
        lastHandledUrl = url;
        try {
            await finishLogin(new URL(url).searchParams);
        } catch (e) {
            // access_denied: the person closed Google's page on purpose
            if ((e as Error).message !== 'access_denied') toast.error((e as Error).message);
        } finally {
            Browser.close().catch(() => {});
        }
    };

    // Cold start: app was launched from a URL scheme
    CapApp.getLaunchUrl().then(result => {
        if (result?.url) {
            handleDeepLink(result.url);
        }
    });

    // Warm start: app was in background and brought to foreground via URL scheme
    CapApp.addListener('appUrlOpen', ({ url }) => {
        handleDeepLink(url);
    });

    // Register iOS notification action buttons
    LocalNotifications.registerActionTypes({
        types: [{
            id: 'MEDICATION_REMINDER',
            actions: [{ id: 'LOG_TAKEN', title: 'Log Taken' }]
        }]
    });

    // Listen for notification taps
    // Buffer the tap data on window for cold starts (React hasn't mounted yet)
    // React will check window.__pendingNotificationTap on mount, then listen for future events
    LocalNotifications.addListener('localNotificationActionPerformed', (event) => {
        const detail = {
            id: event.notification.id,
            actionId: event.actionId,
            extra: event.notification.extra
        };
        (window as any).__pendingNotificationTap = detail;
        window.dispatchEvent(new CustomEvent('notification-tap', { detail }));
    });
}

ReactDOM.createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
        <BrowserRouter basename={import.meta.env.VITE_BASE_PATH || '/'}>
            <App />
        </BrowserRouter>
    </React.StrictMode>,
)
