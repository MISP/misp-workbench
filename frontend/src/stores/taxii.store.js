import { defineStore } from "pinia";
import { fetchWrapper } from "@/helpers";

const apiUrl = import.meta.env.VITE_API_URL;
const baseUrl = `${apiUrl}/taxii`;

// TAXII 2.1 collections (beta): your organisation's (every one, for admins).
export const useTaxiiStore = defineStore({
  id: "taxii",
  state: () => ({
    collections: [],
    // The discovery and API root URLs to give a TAXII client.
    endpoints: null,
    status: { loading: false, error: false },
  }),
  actions: {
    async getAll() {
      this.status.loading = true;
      this.status.error = false;
      return fetchWrapper
        .get(`${baseUrl}/collections`)
        .then((collections) => (this.collections = collections))
        .catch((error) => (this.status.error = error))
        .finally(() => (this.status.loading = false));
    },
    async getEndpoints() {
      if (!this.endpoints) {
        this.endpoints = await fetchWrapper.get(`${baseUrl}/endpoints`);
      }
      return this.endpoints;
    },
    async create(collection) {
      return await fetchWrapper.post(`${baseUrl}/collections`, collection);
    },
    async update(id, collection) {
      return await fetchWrapper.patch(
        `${baseUrl}/collections/${id}`,
        collection,
      );
    },
    async remove(id) {
      return await fetchWrapper.delete(`${baseUrl}/collections/${id}`);
    },
    /** Queue a sync now, rather than at its next refresh. */
    async sync(id) {
      return await fetchWrapper.post(`${baseUrl}/collections/${id}/sync`);
    },
  },
});
