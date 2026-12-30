import { defineStore } from "pinia";
import { fetchWrapper } from "@/helpers";

const baseUrl = `${import.meta.env.VITE_API_URL}/exports`;

export const useExportsStore = defineStore({
  id: "exports",
  state: () => ({
    exports: null,
    export: null,
    status: {
      loading: false,
      creating: false,
      error: false,
    },
  }),
  actions: {
    async getAll(params = {}) {
      this.status.loading = true;
      const queryString = new URLSearchParams({
        page: 1,
        size: 50,
        ...params,
      }).toString();
      return fetchWrapper
        .get(`${baseUrl}/?${queryString}`)
        .then((exports) => (this.exports = exports))
        .catch((error) => (this.status.error = error))
        .finally(() => (this.status.loading = false));
    },
    async getById(id) {
      this.status.loading = true;
      return fetchWrapper
        .get(`${baseUrl}/${id}`)
        .then((data) => (this.export = data))
        .catch((error) => (this.status.error = error))
        .finally(() => (this.status.loading = false));
    },
    async create(payload) {
      this.status.creating = true;
      return await fetchWrapper
        .post(`${baseUrl}/`, payload)
        .finally(() => (this.status.creating = false));
    },
    async update(id, payload) {
      this.status.creating = true;
      return await fetchWrapper
        .patch(`${baseUrl}/${id}`, payload)
        .finally(() => (this.status.creating = false));
    },
    // What an export with these parameters would hold; nothing is created.
    async preview(payload) {
      return await fetchWrapper.post(`${baseUrl}/preview`, payload);
    },
    async updateSchedule(id, payload) {
      return await fetchWrapper.patch(`${baseUrl}/${id}/schedule`, payload);
    },
    async tokens(id) {
      return await fetchWrapper.get(`${baseUrl}/${id}/tokens`);
    },
    /** A new URL token; its value (and URL) is in this response only. */
    async createToken(id, token) {
      return await fetchWrapper.post(`${baseUrl}/${id}/tokens`, token);
    },
    async revokeToken(id, tokenId) {
      return await fetchWrapper.delete(`${baseUrl}/${id}/tokens/${tokenId}`);
    },
    /** The full URL a security tool fetches, from a token's path. */
    urlOf(path) {
      return `${import.meta.env.VITE_API_URL}${path}`;
    },
    async run(id) {
      return await fetchWrapper.post(`${baseUrl}/${id}/run`);
    },
    async delete(id) {
      return await fetchWrapper.delete(`${baseUrl}/${id}`);
    },
    async download(exportItem) {
      const response = await fetchWrapper.downloadAttachment(
        `${baseUrl}/${exportItem.id}/download`,
      );
      if (!response.ok) {
        throw new Error(
          response.status === 500
            ? "Download failed."
            : "Export is not ready for download",
        );
      }
      const blob = await response.blob();
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      const extension =
        {
          csv: "csv",
          ndjson: "ndjson",
          text: "txt",
          cdb: "cdb",
          suricata: "rules",
          zeek: "intel",
          rpz: "rpz",
        }[exportItem.format] || "json";
      link.download = `${exportItem.name || `export-${exportItem.id}`}.${extension}`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
    },
  },
});
