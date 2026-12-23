import { describe, it, expect, vi, beforeEach } from 'vitest';

type SessionModule = typeof import('../lib/session');

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

describe('session', () => {
  let session: SessionModule;
  const fetchMock = vi.fn();

  const signIn = async () => {
    fetchMock.mockResolvedValueOnce(json({ url: 'https://accounts.google.com/x', state: 's1', verifier: 'v1' }));
    const url = await session.startLogin();
    fetchMock.mockResolvedValueOnce(json({ token: 't1', user: { id: 'u1', email: 'a@example.com' } }));
    await session.finishLogin(new URLSearchParams('code=c1&state=s1'));
    return url;
  };

  beforeEach(async () => {
    localStorage.clear();
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    vi.resetModules();
    session = await import('../lib/session');
  });

  it('signs in and remembers the session after a reload', async () => {
    const changed = vi.fn();
    session.subscribe(changed);
    expect(await signIn()).toBe('https://accounts.google.com/x');

    const finish = JSON.parse(fetchMock.mock.calls[1][1].body);
    expect(finish).toEqual({ code: 'c1', verifier: 'v1', redirect_uri: `${window.location.origin}/callback` });
    expect(changed).toHaveBeenCalledTimes(1);

    vi.resetModules();
    const reloaded: SessionModule = await import('../lib/session');
    expect(reloaded.getSession()).toEqual({ token: 't1', user: { id: 'u1', email: 'a@example.com' } });
  });

  it('refuses an answer to a sign-in that was not started here', async () => {
    await expect(session.finishLogin(new URLSearchParams('code=c1&state=s1'))).rejects.toThrow('expired');

    fetchMock.mockResolvedValueOnce(json({ url: 'u', state: 's1', verifier: 'v1' }));
    await session.startLogin();
    await expect(session.finishLogin(new URLSearchParams('code=c1&state=other'))).rejects.toThrow('expired');
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(session.getSession()).toBeNull();
  });

  it('shows the reason when the server refuses', async () => {
    fetchMock.mockResolvedValueOnce(json({ url: 'u', state: 's1', verifier: 'v1' }));
    await session.startLogin();
    fetchMock.mockResolvedValueOnce(json({ detail: 'Sign-in expired. Please try again.' }, 400));
    await expect(session.finishLogin(new URLSearchParams('code=c1&state=s1'))).rejects.toThrow('Sign-in expired');
  });

  it('signs out here even when the server is unreachable', async () => {
    await signIn();
    fetchMock.mockRejectedValueOnce(new TypeError('offline'));
    await session.signOut();
    expect(session.getSession()).toBeNull();
    expect(localStorage.getItem('heybub-session')).toBeNull();
    expect(fetchMock.mock.calls[2][1].headers.Authorization).toBe('Bearer t1');
  });

  it('a rejected request ends only the session it used', async () => {
    await signIn();
    session.sessionRejected('an-older-token');
    expect(session.getSession()?.token).toBe('t1');
    session.sessionRejected('t1');
    expect(session.getSession()).toBeNull();
  });
});
