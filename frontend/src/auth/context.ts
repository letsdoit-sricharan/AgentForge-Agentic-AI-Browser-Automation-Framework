import { createContext, useContext } from 'react';
import type { SignedInUser } from '@/api/auth';

export interface AuthContextValue {
  user: SignedInUser;
  signOut: () => Promise<void>;
}

export const AuthContext = createContext<AuthContextValue | null>(null);

/** The signed-in user, or null outside the gate (e.g. in page tests). */
export const useAuth = (): AuthContextValue | null => useContext(AuthContext);
