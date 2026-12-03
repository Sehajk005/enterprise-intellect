/** Fake Web Locks API for tests: exclusive per name, FIFO, records requested names. */
export interface FakeLocks {
  request<T>(name: string, cb: () => Promise<T>): Promise<T>;
  /** Every lock name asked for, in order. */
  requested: string[];
  /** Manual mode only: let the oldest waiting request acquire the lock. */
  grant(): void;
}

export function createFakeLocks(opts: { manual?: boolean } = {}): FakeLocks {
  const tails = new Map<string, Promise<unknown>>();
  const gates: Array<() => void> = [];
  const requested: string[] = [];

  return {
    requested,
    grant() {
      gates.shift()?.();
    },
    request<T>(name: string, cb: () => Promise<T>): Promise<T> {
      requested.push(name);
      const prev = tails.get(name) ?? Promise.resolve();
      const run = prev
        .catch(() => undefined)
        .then(async () => {
          if (opts.manual) {
            await new Promise<void>((resolve) => gates.push(resolve));
          }
          return cb();
        });
      tails.set(name, run);
      return run;
    },
  };
}

/** A lock that does not serialise anything (used as the control in the two-tab test). */
export const passThroughLocks = {
  request<T>(_name: string, cb: () => Promise<T>): Promise<T> {
    return cb();
  },
};
