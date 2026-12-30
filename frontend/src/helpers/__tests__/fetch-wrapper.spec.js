// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import {
  fetchWrapper,
  INTERNAL_SERVER_ERROR_MESSAGE,
} from "@/helpers/fetch-wrapper";
import { useAuthStore, useToastsStore } from "@/stores";

// The auth store imports the router, and with it every view and a DOM.
vi.mock("@/router", () => ({ router: { push: vi.fn() } }));

const url = "http://api.test/events";

function respond(status, body) {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify(body), {
          status,
          headers: { "Content-Type": "application/json" },
        }),
    ),
  );
}

const unexpected = {
  detail: "Internal server error",
  code: "internal_server_error",
};

describe("fetchWrapper on server errors", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    vi.stubGlobal("localStorage", { getItem: () => null });
    setActivePinia(createPinia());
    vi.spyOn(useAuthStore(), "ensureValidToken").mockResolvedValue();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("shows one toast for requests that fail together", async () => {
    respond(500, unexpected);
    const results = await Promise.allSettled([
      fetchWrapper.get(url),
      fetchWrapper.get(url),
    ]);

    expect(results.map((r) => r.reason)).toEqual([
      INTERNAL_SERVER_ERROR_MESSAGE,
      INTERNAL_SERVER_ERROR_MESSAGE,
    ]);
    const { toasts } = useToastsStore();
    expect(toasts).toHaveLength(1);
    expect(toasts[0].message).toBe(INTERNAL_SERVER_ERROR_MESSAGE);
    expect(toasts[0].type).toBe("text-bg-danger");
  });

  it("leaves errors the API explains to the page", async () => {
    respond(500, { detail: "Remote MISP instance not reachable" });
    await expect(fetchWrapper.get(url)).rejects.toBe(
      "Remote MISP instance not reachable",
    );
    expect(useToastsStore().toasts).toHaveLength(0);
  });

  it("reports failed downloads and leaves the body readable", async () => {
    respond(500, unexpected);
    const response = await fetchWrapper.downloadAttachment(url);

    expect(await response.json()).toEqual(unexpected);
    expect(useToastsStore().toasts).toHaveLength(1);
  });
});

describe("toasts store", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    setActivePinia(createPinia());
  });
  afterEach(() => vi.useRealTimers());

  it("keeps errors longer and expires each toast on its own", () => {
    const store = useToastsStore();
    store.push("broken", "danger");
    store.push("saved", "success");

    vi.advanceTimersByTime(3000);
    expect(store.toasts.map((t) => t.message)).toEqual(["broken"]);
    vi.advanceTimersByTime(5000);
    expect(store.toasts).toHaveLength(0);
  });
});
