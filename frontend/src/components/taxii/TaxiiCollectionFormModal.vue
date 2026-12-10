<script setup>
import { ref, computed, watch, onMounted } from "vue";
import { Modal } from "bootstrap";
import { storeToRefs } from "pinia";
import { useTaxiiStore, useDetectionProfilesStore } from "@/stores";

// Creates a TAXII collection, or with `collection` edits it.
const props = defineProps({
  modalId: { type: String, default: "taxiiFormModal" },
  collection: { type: Object, default: null },
});
const emit = defineEmits(["saved"]);

const taxiiStore = useTaxiiStore();
const profilesStore = useDetectionProfilesStore();
const { profiles } = storeToRefs(profilesStore);

const BLANK = {
  title: "",
  description: "",
  profile_id: null,
  valid_days: 30,
  refresh_minutes: 15,
  enabled: true,
};

const modalEl = ref(null);
const form = ref({ ...BLANK });
const saving = ref(false);
const error = ref(null);
const isEdit = computed(() => !!props.collection);

function reset() {
  form.value = props.collection
    ? Object.fromEntries(
        Object.keys(BLANK).map((k) => [k, props.collection[k]]),
      )
    : { ...BLANK };
  error.value = null;
}
watch(() => props.collection, reset, { immediate: true });

onMounted(() => {
  modalEl.value.addEventListener("show.bs.modal", reset);
  if (!profiles.value.length) profilesStore.getAll();
});

async function submit() {
  if (!form.value.title.trim() || !form.value.profile_id) {
    error.value = "A title and a detection profile are required.";
    return;
  }
  saving.value = true;
  error.value = null;
  const payload = {
    ...form.value,
    title: form.value.title.trim(),
    description: form.value.description?.trim() || null,
  };
  try {
    const saved = isEdit.value
      ? await taxiiStore.update(props.collection.id, payload)
      : await taxiiStore.create(payload);
    Modal.getInstance(modalEl.value)?.hide();
    emit("saved", saved);
  } catch (err) {
    error.value = `${err}`;
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <div
    ref="modalEl"
    class="modal fade"
    :id="props.modalId"
    tabindex="-1"
    :aria-labelledby="`${props.modalId}Label`"
    aria-hidden="true"
  >
    <div class="modal-dialog modal-lg">
      <form class="modal-content" @submit.prevent="submit">
        <div class="modal-header">
          <h5 class="modal-title" :id="`${props.modalId}Label`">
            {{ isEdit ? `Edit "${collection.title}"` : "New TAXII collection" }}
          </h5>
          <button
            type="button"
            class="btn-close"
            data-bs-dismiss="modal"
            aria-label="Close"
          ></button>
        </div>
        <div class="modal-body">
          <div class="row g-3">
            <div class="col-md-6">
              <label class="form-label" :for="`${props.modalId}-title`"
                >Title</label
              >
              <input
                :id="`${props.modalId}-title`"
                v-model="form.title"
                class="form-control"
                placeholder="High-confidence network IOCs"
                required
              />
              <div class="form-text">What TAXII clients list it as.</div>
            </div>
            <div class="col-md-6">
              <label class="form-label" :for="`${props.modalId}-profile`"
                >Detection profile</label
              >
              <select
                :id="`${props.modalId}-profile`"
                v-model="form.profile_id"
                class="form-select"
                required
              >
                <option :value="null" disabled>Choose one</option>
                <option v-for="p in profiles" :key="p.id" :value="p.id">
                  {{ p.name }}
                </option>
              </select>
              <div class="form-text">The indicators it serves.</div>
            </div>
            <div class="col-12">
              <label class="form-label" :for="`${props.modalId}-description`"
                >Description</label
              >
              <input
                :id="`${props.modalId}-description`"
                v-model="form.description"
                class="form-control"
                placeholder="Which platforms poll it"
              />
            </div>
            <div class="col-md-4">
              <label class="form-label" :for="`${props.modalId}-valid`"
                >Valid for (days)</label
              >
              <input
                :id="`${props.modalId}-valid`"
                v-model.number="form.valid_days"
                type="number"
                min="1"
                class="form-control"
              />
              <div class="form-text">
                After an indicator was last seen: its
                <code>valid_until</code>.
              </div>
            </div>
            <div class="col-md-4">
              <label class="form-label" :for="`${props.modalId}-refresh`"
                >Synced every (minutes)</label
              >
              <input
                :id="`${props.modalId}-refresh`"
                v-model.number="form.refresh_minutes"
                type="number"
                min="1"
                class="form-control"
              />
            </div>
            <div class="col-md-4 d-flex align-items-center">
              <div class="form-check form-switch">
                <input
                  :id="`${props.modalId}-enabled`"
                  v-model="form.enabled"
                  class="form-check-input"
                  type="checkbox"
                />
                <label
                  class="form-check-label"
                  :for="`${props.modalId}-enabled`"
                  >Enabled</label
                >
              </div>
            </div>
          </div>
          <div v-if="error" class="alert alert-danger small mt-3 mb-0">
            {{ error }}
          </div>
        </div>
        <div class="modal-footer">
          <button
            type="button"
            class="btn btn-outline-secondary"
            data-bs-dismiss="modal"
          >
            Cancel
          </button>
          <button type="submit" class="btn btn-primary" :disabled="saving">
            {{ saving ? "Saving…" : isEdit ? "Save" : "Create" }}
          </button>
        </div>
      </form>
    </div>
  </div>
</template>
