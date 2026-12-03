export type TokenStoreEvent =
  | { type: "changed" }
  | { type: "session_ended" }
  | { type: "admin_session_required"; sentAdminToken: string | null };

export interface TokenStore {
  getAccessToken(): string | null;
  setAccessToken(token: string | null): void;
  getAdminToken(): string | null;
  setAdminToken(token: string | null): void;
  /** Clears both tokens and emits "changed". */
  clear(): void;
  /** Clears both tokens and emits "session_ended" once; no-op if no access token. */
  endSession(): void;
  /** Emits "admin_session_required" only; tokens and epoch are untouched (the listener decides). */
  notifyAdminSessionRequired(sentAdminToken: string | null): void;
  subscribe(listener: (e: TokenStoreEvent) => void): () => void;
  /** Increases on every clear() and every effective endSession(), so an in-flight refresh can tell
   *  that the session it started under is gone and drop its result. */
  epoch(): number;
}

/** Tokens live in closure variables only: never in Web Storage or cookies. */
export function createTokenStore(): TokenStore {
  let access: string | null = null;
  let admin: string | null = null;
  let epoch = 0;
  const listeners = new Set<(e: TokenStoreEvent) => void>();
  const emit = (e: TokenStoreEvent) => {
    for (const l of [...listeners]) l(e);
  };

  return {
    getAccessToken: () => access,
    setAccessToken(token) {
      access = token;
    },
    getAdminToken: () => admin,
    setAdminToken(token) {
      admin = token;
    },
    clear() {
      access = null;
      admin = null;
      epoch += 1;
      emit({ type: "changed" });
    },
    endSession() {
      if (access === null) return;
      access = null;
      admin = null;
      epoch += 1;
      emit({ type: "session_ended" });
    },
    notifyAdminSessionRequired(sentAdminToken) {
      emit({ type: "admin_session_required", sentAdminToken });
    },
    epoch: () => epoch,
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}

export const tokenStore: TokenStore = createTokenStore();
