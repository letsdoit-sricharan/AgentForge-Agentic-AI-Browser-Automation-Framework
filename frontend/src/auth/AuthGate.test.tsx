import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AxiosError, AxiosHeaders } from 'axios';
import { authApi } from '@/api/auth';
import { apiClient, CLIENT_HEADER, SIGNED_OUT_EVENT } from '@/api/client';
import { streamTask } from '@/api/tasks';
import { AuthGate } from '@/auth/AuthGate';
import { useAuth } from '@/auth/context';
import { FakeEventSource } from '@/test/setup';

afterEach(() => vi.restoreAllMocks());

const unauthorized = () =>
  new AxiosError('failed', '401', undefined, undefined, {
    status: 401,
    statusText: '',
    data: { detail: 'That token is not valid.' },
    headers: {},
    config: { headers: new AxiosHeaders() },
  });

const Who = () => <p>signed in as {useAuth()?.user.name}</p>;

describe('AuthGate', () => {
  it('shows the sign-in form, not the app, until the server knows the user', async () => {
    vi.spyOn(authApi, 'me').mockRejectedValue(unauthorized());
    render(<AuthGate><Who /></AuthGate>);
    expect(await screen.findByLabelText('Access token')).toBeTruthy();
    expect(screen.queryByText(/signed in as/)).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('signs in with the token, then shows the app', async () => {
    vi.spyOn(authApi, 'me').mockRejectedValue(unauthorized());
    const signIn = vi.spyOn(authApi, 'signIn').mockResolvedValue({ id: 'u1', name: 'asha' });
    render(<AuthGate><Who /></AuthGate>);
    await userEvent.type(await screen.findByLabelText('Access token'), '  af_secret  ');
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(signIn).toHaveBeenCalledWith('af_secret');
    expect(await screen.findByText('signed in as asha')).toBeTruthy();
  });

  it('says why a token was refused and stays on the form', async () => {
    vi.spyOn(authApi, 'me').mockRejectedValue(unauthorized());
    vi.spyOn(authApi, 'signIn').mockRejectedValue(unauthorized());
    render(<AuthGate><Who /></AuthGate>);
    await userEvent.type(await screen.findByLabelText('Access token'), 'af_wrong');
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect((await screen.findByRole('alert')).textContent).toContain('That token is not valid.');
    expect(screen.queryByText(/signed in as/)).toBeNull();
  });

  it('goes back to the form when a later request is refused (401)', async () => {
    vi.spyOn(authApi, 'me').mockResolvedValue({ id: 'u1', name: 'asha' });
    render(<AuthGate><Who /></AuthGate>);
    expect(await screen.findByText('signed in as asha')).toBeTruthy();
    act(() => {
      window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
    });
    expect(await screen.findByLabelText('Access token')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('signed out');
  });

  it('signs out through the server', async () => {
    vi.spyOn(authApi, 'me').mockResolvedValue({ id: 'u1', name: 'asha' });
    const signOut = vi.spyOn(authApi, 'signOut').mockResolvedValue();
    const SignOutButton = () => {
      const auth = useAuth();
      return <button onClick={() => void auth?.signOut()}>out</button>;
    };
    render(<AuthGate><SignOutButton /></AuthGate>);
    await userEvent.click(await screen.findByRole('button', { name: 'out' }));
    expect(signOut).toHaveBeenCalled();
    await waitFor(() => expect(screen.getByLabelText('Access token')).toBeTruthy());
  });
});

describe('requests carry the sign-in', () => {
  it('sends the cookie and the client header with every API call', () => {
    expect(apiClient.defaults.withCredentials).toBe(true);
    expect(apiClient.defaults.headers[CLIENT_HEADER]).toBe('web');
  });

  it('opens the progress stream with the cookie', () => {
    const close = streamTask('t1', { onTask: () => {}, onStep: () => {}, onScreenshot: () => {}, onError: () => {} });
    expect(FakeEventSource.latest()?.withCredentials).toBe(true);
    close();
  });

  it('announces a 401 from the API, but not from sign-in itself', async () => {
    const seen = vi.fn();
    window.addEventListener(SIGNED_OUT_EVENT, seen);
    const reject = (url: string) => {
      const err = unauthorized();
      err.config = { url, headers: new AxiosHeaders() };
      return err;
    };
    const handler = (apiClient.interceptors.response as unknown as {
      handlers: { rejected: (e: unknown) => Promise<unknown> }[];
    }).handlers[0].rejected;
    await expect(handler(reject('/api/auth/login'))).rejects.toBeTruthy();
    expect(seen).not.toHaveBeenCalled();
    await expect(handler(reject('/api/tasks/t1'))).rejects.toBeTruthy();
    expect(seen).toHaveBeenCalledTimes(1);
    window.removeEventListener(SIGNED_OUT_EVENT, seen);
  });
});
