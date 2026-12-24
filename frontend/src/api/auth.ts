import { apiClient } from '@/api/client';

export interface SignedInUser {
  id: string;
  name: string;
}

// Sign-in (backend/app/api/endpoints/auth.py, M16). The server keeps the
// session in an HttpOnly cookie: this code never sees or stores the token
// after sending it once.
export const authApi = {
  me: async (): Promise<SignedInUser> => (await apiClient.get('/api/auth/me')).data,
  signIn: async (token: string): Promise<SignedInUser> =>
    (await apiClient.post('/api/auth/login', { token })).data,
  signOut: async (): Promise<void> => {
    await apiClient.post('/api/auth/logout');
  },
};
