import { afterEach, describe, expect, it, vi } from "vitest";
import { createTokenStore } from "./tokenStore";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("tokenStore", () => {
  it("stores tokens in memory and notifies subscribers", () => {
    const store = createTokenStore();
    const listener = vi.fn();
    const unsubscribe = store.subscribe(listener);
    store.setAccessToken("A");
    store.setAdminToken("T");
    expect(store.getAccessToken()).toBe("A");
    expect(store.getAdminToken()).toBe("T");
    store.clear();
    expect(store.getAccessToken()).toBeNull();
    expect(store.getAdminToken()).toBeNull();
    expect(listener).toHaveBeenCalledWith({ type: "changed" });
    unsubscribe();
    listener.mockClear();
    store.setAccessToken("B");
    store.clear();
    expect(listener).not.toHaveBeenCalled();
  });

  it("endSession clears both tokens and emits session_ended once", () => {
    const store = createTokenStore();
    const events: string[] = [];
    store.subscribe((e) => events.push(e.type));
    store.setAccessToken("A");
    store.setAdminToken("T");
    store.endSession();
    store.endSession();
    expect(store.getAccessToken()).toBeNull();
    expect(store.getAdminToken()).toBeNull();
    expect(events.filter((t) => t === "session_ended")).toHaveLength(1);
  });

  it("WR-02 epoch increases on clear and on a real endSession, not on a no-op endSession", () => {
    const store = createTokenStore();
    const e0 = store.epoch();
    store.endSession(); // no access token: no-op
    expect(store.epoch()).toBe(e0);
    store.setAccessToken("A");
    expect(store.epoch()).toBe(e0); // setting a token is not a session change
    store.endSession();
    const e1 = store.epoch();
    expect(e1).toBeGreaterThan(e0);
    store.clear();
    expect(store.epoch()).toBeGreaterThan(e1);
  });

  it("NFR-1.7-01 the token store never writes Web Storage", () => {
    const spy = vi.spyOn(Storage.prototype, "setItem");
    const store = createTokenStore();
    store.setAccessToken("A");
    store.setAdminToken("T");
    store.clear();
    expect(spy).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("6 FR-1.7-05 notifyAdminSessionRequired emits admin_session_required and changes nothing else", () => {
    const store = createTokenStore();
    store.setAccessToken("A");
    store.setAdminToken("T");
    const e0 = store.epoch();
    const listener = vi.fn();
    store.subscribe(listener);
    store.notifyAdminSessionRequired("T");
    expect(listener).toHaveBeenCalledTimes(1);
    expect(listener).toHaveBeenCalledWith({
      type: "admin_session_required",
      sentAdminToken: "T",
    });
    expect(store.getAccessToken()).toBe("A");
    expect(store.getAdminToken()).toBe("T");
    expect(store.epoch()).toBe(e0);
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });
});
