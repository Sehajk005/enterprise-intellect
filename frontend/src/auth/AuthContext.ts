import { createContext } from "react";
import type { Me } from "../api/types";

export type AuthStatus =
  "loading" | "authenticated" | "anonymous" | "unreachable";

export interface AuthContextValue {
  status: AuthStatus;
  user: Me | null;
  /** Stores the access token and loads /auth/me. Used by login and by bootstrap. */
  startSession(accessToken: string): Promise<void>;
  /** Best-effort server logout, then clears local state and shows /login. Never throws. */
  logout(): Promise<void>;
}

/** Read by the login page to show a notice after a session ended. */
export interface LoginLocationState {
  notice?: string;
}

export const AuthContext = createContext<AuthContextValue | null>(null);
