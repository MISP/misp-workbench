import { defineStore } from "pinia";

import { fetchWrapper } from "@/helpers";

const baseUrl = `${import.meta.env.VITE_API_URL}/modules`;

export const useModulesStore = defineStore({
  id: "modules",
  state: () => ({
    modules: [],
    module: {},
    moduleResponse: {},
    // Names of the settings the user has of their own, by module.
    userSettings: {},
    status: {
      loading: false,
      updating: false,
      creating: false,
      error: false,
    },
  }),
  actions: {
    async getAll() {
      this.status = { loading: true };
      fetchWrapper
        .get(baseUrl)
        .then((modules) => (this.modules = modules))
        .catch((error) => (this.status = { error }))
        .finally(() => (this.status = { loading: false }));
    },
    async get(params = { enabled: true }) {
      this.status = { loading: true };
      fetchWrapper
        .get(baseUrl + "/?" + new URLSearchParams(params).toString())
        .then((modules) => (this.modules = modules))
        .catch((error) => (this.status = { error }))
        .finally(() => (this.status = { loading: false }));
    },
    async toggle(name) {
      const module = this.modules.find((module) => module.name === name);
      module.updating = true;

      fetchWrapper
        .patch(`${baseUrl}/${name}`, { enabled: !module.enabled })
        .then(() => (module.enabled = !module.enabled))
        .catch((error) => (this.status = { error }))
        .finally(() => (module.updating = false));
    },
    async configure(name, config) {
      const module = this.modules.find((module) => module.name === name);
      module.updating = true;

      fetchWrapper
        .patch(`${baseUrl}/${name}`, { config: config })
        .then(() => (module.config = module.config))
        .catch((error) => (this.status = { error }))
        .finally(() => (module.updating = false));
    },
    async getUserSettings() {
      const settings = await fetchWrapper.get(`${baseUrl}/user-settings`);
      this.userSettings = Object.fromEntries(
        settings.map(({ module_name, keys }) => [module_name, keys]),
      );
    },
    async setUserSettings(name, config) {
      const { keys } = await fetchWrapper.put(
        `${baseUrl}/${name}/user-settings`,
        { config },
      );
      this.userSettings[name] = keys;
    },
    async deleteUserSettings(name) {
      await fetchWrapper.delete(`${baseUrl}/${name}/user-settings`);
      delete this.userSettings[name];
    },
    async query(request) {
      this.status = { loading: true };
      this.moduleResponse = {};
      fetchWrapper
        .post(`${baseUrl}/query`, request)
        .then((response) => (this.moduleResponse = response))
        .catch((error) => {
          this.status = { error };
          this.moduleResponse = { error: error };
        })
        .finally(() => (this.status = { loading: false }));
    },
    async dismissErrors() {
      this.status = { error: false };
    },
  },
});
