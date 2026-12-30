import { defineStore } from "pinia";

const DURATION_MS = 3000;
// Errors take longer to read, and often say what to do next.
const ERROR_DURATION_MS = 8000;

export const useToastsStore = defineStore({
  id: "toasts",
  state: () => ({
    toasts: [],
    nextId: 0,
  }),
  actions: {
    push(msg, type = "info") {
      const isError = type === "error" || type === "danger";
      if (isError) {
        type = "text-bg-danger";
      }
      if (type === "success") {
        type = "text-bg-success";
      }
      if (type === "info") {
        type = "text-bg-white";
      }
      if (type === "warning") {
        type = "text-bg-warning";
      }

      // A page fires several requests at once: when they fail alike, say it once.
      if (this.toasts.some((t) => t.message === msg && t.type === type)) return;

      const id = (this.nextId += 1);
      this.toasts.push({
        id,
        message: msg,
        type: type,
      });

      setTimeout(
        () => this.remove(id),
        isError ? ERROR_DURATION_MS : DURATION_MS,
      );
    },
    remove(id) {
      this.toasts = this.toasts.filter((toast) => toast.id !== id);
    },
  },
});
