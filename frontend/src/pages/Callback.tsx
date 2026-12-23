import { useEffect, useState, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { finishLogin } from '../lib/session';
import { useTranslation } from 'react-i18next';
import LoadingSpinner from '../components/LoadingSpinner';

/** Where Google returns to on the web. The phone app handles this in main.tsx instead. */
export default function Callback() {
    const { t } = useTranslation('auth');
    const navigate = useNavigate();
    const [error, setError] = useState<string | null>(null);
    const startedRef = useRef(false);

    useEffect(() => {
        // The code works once, and StrictMode runs effects twice
        if (startedRef.current) return;
        startedRef.current = true;

        finishLogin(new URLSearchParams(window.location.search))
            .then(() => navigate('/', { replace: true }))
            .catch((e: Error) => setError(e.message));
    }, [navigate]);

    if (error) {
        return (
            <div style={{ padding: '2rem', textAlign: 'center' }}>
                <h2>{t('callback.authError')}</h2>
                <p style={{ color: 'red' }}>{error}</p>
                <button onClick={() => navigate('/login', { replace: true })}>{t('callback.backToLogin')}</button>
            </div>
        );
    }

    return <LoadingSpinner text="Signing you in..." />;
}
