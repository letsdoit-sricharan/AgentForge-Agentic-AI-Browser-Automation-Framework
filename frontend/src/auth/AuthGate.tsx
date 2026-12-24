import React, { useCallback, useEffect, useState } from 'react';
import axios from 'axios';
import { authApi, type SignedInUser } from '@/api/auth';
import { errorMessage, SIGNED_OUT_EVENT } from '@/api/client';
import { AuthContext } from '@/auth/context';

type GateState = { kind: 'checking' } | { kind: 'signed-out'; error?: string } | { kind: 'signed-in'; user: SignedInUser };

/** Shows the app only to a signed-in user; otherwise the sign-in form. */
export const AuthGate: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [state, setState] = useState<GateState>({ kind: 'checking' });

  useEffect(() => {
    let live = true;
    authApi
      .me()
      .then((user) => live && setState({ kind: 'signed-in', user }))
      .catch((err: unknown) => {
        if (!live) return;
        const unauthorized = axios.isAxiosError(err) && err.response?.status === 401;
        setState({ kind: 'signed-out', error: unauthorized ? undefined : errorMessage(err) });
      });
    const onSignedOut = () => setState({ kind: 'signed-out', error: 'You were signed out. Sign in again.' });
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut);
    return () => {
      live = false;
      window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut);
    };
  }, []);

  const signOut = useCallback(async () => {
    try {
      await authApi.signOut();
    } finally {
      setState({ kind: 'signed-out' });
    }
  }, []);

  if (state.kind === 'checking') return <p className="muted" style={{ padding: '2rem' }}>Loading…</p>;
  if (state.kind === 'signed-out') {
    return <SignIn error={state.error} onSignedIn={(user) => setState({ kind: 'signed-in', user })} />;
  }
  return <AuthContext.Provider value={{ user: state.user, signOut }}>{children}</AuthContext.Provider>;
};

export const SignIn: React.FC<{ error?: string; onSignedIn: (user: SignedInUser) => void }> = ({ error, onSignedIn }) => {
  const [token, setToken] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | undefined>(error);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!token.trim()) return;
    setBusy(true);
    setProblem(undefined);
    try {
      onSignedIn(await authApi.signIn(token.trim()));
    } catch (err) {
      setProblem(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <main style={{ maxWidth: 420, margin: '10vh auto', padding: '2rem' }}>
      <h1 style={{ fontSize: '1.5rem', marginBottom: '1rem' }}>Sign in to AgentForge</h1>
      <form onSubmit={submit}>
        <label htmlFor="access-token" style={{ display: 'block', marginBottom: '0.5rem' }}>
          Access token
        </label>
        <input
          id="access-token"
          type="password"
          autoComplete="current-password"
          value={token}
          onChange={(e) => setToken(e.target.value)}
          style={{ width: '100%', marginBottom: '0.75rem' }}
        />
        <button type="submit" disabled={busy || !token.trim()}>
          {busy ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
      {problem && (
        <p role="alert" style={{ color: 'var(--color-error)', marginTop: '0.75rem' }}>
          {problem}
        </p>
      )}
      <p className="muted" style={{ marginTop: '1.5rem' }}>
        Ask whoever runs this server for a token. They create one with{' '}
        <code>python -m app.cli users add &lt;name&gt;</code>.
      </p>
    </main>
  );
};
