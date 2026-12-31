<script setup>
import { computed, ref } from "vue";
import ApiError from "@/components/misc/ApiError.vue";
import { useModulesStore, useToastsStore } from "@/stores";

// The user's own credentials for a module, such as a personal API key. They are
// used instead of the shared ones, and the API never sends them back.
const props = defineProps({
  module: { type: Object, required: true },
  modal: { type: Object, default: null },
});

const modulesStore = useModulesStore();

const config = ref({});
const saving = ref(false);
const error = ref(null);

const storedKeys = computed(
  () => modulesStore.userSettings[props.module.name] || [],
);
const filled = computed(() =>
  Object.values(config.value).some((value) => value.trim()),
);

async function run(action, message) {
  saving.value = true;
  error.value = null;
  try {
    await action();
    config.value = {};
    useToastsStore().push(message, "success");
    props.modal?.hide();
  } catch (e) {
    error.value = e;
  } finally {
    saving.value = false;
  }
}

const save = () =>
  run(
    () => modulesStore.setUserSettings(props.module.name, config.value),
    `Your settings for ${props.module.name} were saved.`,
  );
const remove = () =>
  run(
    () => modulesStore.deleteUserSettings(props.module.name),
    `Your settings for ${props.module.name} were removed.`,
  );
</script>

<template>
  <div
    id="userModuleSettingsModal"
    class="modal"
    aria-labelledby="userModuleSettingsTitle"
    aria-hidden="true"
  >
    <div class="modal-dialog modal-lg">
      <form class="modal-content" autocomplete="off" @submit.prevent="save">
        <div class="modal-header">
          <h5 id="userModuleSettingsTitle" class="modal-title">
            My settings for {{ module.name }}
          </h5>
          <button
            type="button"
            class="btn-close"
            data-bs-dismiss="modal"
            aria-label="Discard"
          ></button>
        </div>
        <div class="modal-body">
          <p class="text-muted">
            Your queries to this module use these credentials instead of the
            shared ones, so fill in all that it needs. Its other settings are
            your administrator's. Saved values can't be read back, and saving
            replaces all of them.
          </p>
          <div
            v-for="key in module.user_settings"
            :key="key"
            class="row align-items-center mb-2"
          >
            <label :for="`user_setting_${key}`" class="col col-form-label">
              {{ key }}
              <span v-if="storedKeys.includes(key)" class="badge bg-info">
                saved
              </span>
            </label>
            <div class="col">
              <input
                :id="`user_setting_${key}`"
                v-model="config[key]"
                class="form-control"
                autocomplete="off"
              />
            </div>
          </div>
          <div v-if="error" class="alert alert-danger mt-3 mb-0">
            <ApiError :errors="error" />
          </div>
        </div>
        <div class="modal-footer">
          <button
            type="button"
            data-bs-dismiss="modal"
            class="btn btn-outline-secondary"
          >
            Discard
          </button>
          <button
            v-if="storedKeys.length"
            type="button"
            class="btn btn-outline-danger"
            :disabled="saving"
            @click="remove"
          >
            Use shared credentials
          </button>
          <button
            type="submit"
            class="btn btn-primary"
            :disabled="saving || !filled"
          >
            Save
          </button>
        </div>
      </form>
    </div>
  </div>
</template>
