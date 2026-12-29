import { defineStore } from "pinia";

import { fetchWrapper } from "@/helpers";

const baseUrl = `${import.meta.env.VITE_API_URL}/users`;

export const useUsersStore = defineStore({
  id: "users",
  state: () => ({
    users: {},
    user: {},
    status: {
      loading: false,
      creating: false,
      error: false,
    },
  }),
  actions: {
    async getAll() {
      this.status = { loading: true };
      fetchWrapper
        .get(baseUrl)
        .then((users) => (this.users = users))
        .catch((error) => (this.status = { error }))
        .finally(() => (this.status = { loading: false }));
    },
    async getById(id) {
      this.status = { loading: true };
      fetchWrapper
        .get(`${baseUrl}/${id}`)
        .then((user) => (this.user = user))
        .catch((error) => (this.status = { error }))
        .finally(() => (this.status = { loading: false }));
    },
    async create(user) {
      this.status = { creating: true };
      return await fetchWrapper
        .post(baseUrl, user)
        .then((response) => (this.user = response))
        .finally(() => (this.status = { creating: false }));
    },
    async update(user) {
      this.status = { updating: true };
      // Errors reach the caller: swallowing them read as a successful save.
      return await fetchWrapper
        .patch(`${baseUrl}/${user.id}`, user)
        .then((response) => (this.user = response))
        .finally(() => (this.status = { updating: false }));
    },
    async resetPassword(id, password) {
      this.status = { loading: true };
      return await fetchWrapper
        .post(`${baseUrl}/${id}/reset-password`, { password })
        .finally(() => (this.status = { loading: false }));
    },
    async delete(id) {
      this.status = { loading: true };
      return await fetchWrapper
        .delete(`${baseUrl}/${id}`)
        .finally(() => (this.status = { loading: false }));
    },
  },
});
