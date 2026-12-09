import { defineStore } from "pinia";

const healthUrl = `${import.meta.env.VITE_API_URL}/health/opensearch`;
const POLL_MS = 15000;

// The `code` the API puts on a 503 when OpenSearch can't be reached.
export const OPENSEARCH_UNAVAILABLE = "opensearch_unavailable";

let pollTimer = null;

/**
 * Whether backing services the UI depends on are reachable. Set from any API
 * response that reports OpenSearch down; while it is, the unauthenticated
 * health probe is polled so the warning clears by itself once it's back.
 */
export const useServiceStatusStore = defineStore({
  id: "serviceStatus",
  state: () => ({
    opensearchDown: false,
  }),
  actions: {
    markOpensearchDown() {
      this.opensearchDown = true;
      if (!pollTimer) {
        pollTimer = setInterval(() => this.checkOpensearch(), POLL_MS);
      }
    },
    async checkOpensearch() {
      let up = false;
      try {
        up = (await fetch(healthUrl)).ok;
      } catch {
        up = false; // the API itself is unreachable: keep waiting
      }
      if (up) {
        this.opensearchDown = false;
        clearInterval(pollTimer);
        pollTimer = null;
      }
      return up;
    },
  },
});
