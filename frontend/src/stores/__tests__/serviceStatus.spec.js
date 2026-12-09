import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useServiceStatusStore } from "../serviceStatus.store";

describe("serviceStatus store", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("stays down while the probe fails, clears once it succeeds", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: false })
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValue({ ok: true });
    vi.stubGlobal("fetch", fetchMock);

    const store = useServiceStatusStore();
    store.markOpensearchDown();
    store.markOpensearchDown(); // a second 503 must not start a second poller
    expect(store.opensearchDown).toBe(true);

    await vi.advanceTimersByTimeAsync(15000);
    expect(store.opensearchDown).toBe(true);
    await vi.advanceTimersByTimeAsync(15000);
    expect(store.opensearchDown).toBe(true);
    await vi.advanceTimersByTimeAsync(15000);
    expect(store.opensearchDown).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(3);

    // polling stopped
    await vi.advanceTimersByTimeAsync(60000);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });
});
