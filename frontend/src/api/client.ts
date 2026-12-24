import axios from 'axios';

// Empty = same origin: in development Vite proxies /api to the backend
// (vite.config.ts); in production the API is served beside the app.
export const API_BASE_URL: string = import.meta.env.VITE_API_URL ?? '';

/** Sent with every request: with the sign-in cookie, the server only accepts
 * a change that carries it (another site's page cannot add it). */
export const CLIENT_HEADER = 'X-AgentForge-Client';

/** Fired on `window` when the server says the user is not signed in (401). */
export const SIGNED_OUT_EVENT = 'agentforge:signed-out';

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 30000,
  // The sign-in cookie also goes to an API on another origin (VITE_API_URL).
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
    [CLIENT_HEADER]: 'web',
  },
});

apiClient.interceptors.response.use(undefined, (err: unknown) => {
  if (axios.isAxiosError(err) && err.response?.status === 401 && !err.config?.url?.startsWith('/api/auth/')) {
    window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
  }
  return Promise.reject(err);
});

/** An absolute URL for an API path (for EventSource and <img>). */
export const apiUrl = (path: string): string => `${API_BASE_URL}${path}`;

/** The message to show for a failed request: the API's own `detail` when it has one. */
export const errorMessage = (err: unknown): string => {
  if (axios.isAxiosError(err)) {
    const detail = err.response?.data?.detail;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail) && detail.length > 0) {
      return detail.map((d: { msg?: string }) => d?.msg ?? String(d)).join('; ');
    }
    if (!err.response) return 'Cannot reach the AgentForge server.';
    return `The server answered ${err.response.status}.`;
  }
  return err instanceof Error ? err.message : 'Something went wrong.';
};
