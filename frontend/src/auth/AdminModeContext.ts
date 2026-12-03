import { createContext } from "react";

export type UnlockReason = "button" | "route" | "expired";

export interface AdminModeContextValue {
  /** The admin entered Admin Mode in this page session. */
  active: boolean;
  /** Whole minutes left; null when there is no unlocked admin token. */
  minutesLeft: number | null;
  enterAdminMode(): void;
  requestUnlock(): void;
  exitAdminMode(): void;
}

export const AdminModeContext = createContext<AdminModeContextValue | null>(
  null,
);
