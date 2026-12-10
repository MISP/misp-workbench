<script setup>
import { ref, computed, nextTick } from "vue";
import { Modal } from "bootstrap";
import { storeToRefs } from "pinia";
import {
  useTaxiiStore,
  useAuthStore,
  useToastsStore,
  useDetectionProfilesStore,
} from "@/stores";
import { authHelper } from "@/helpers";
import Spinner from "@/components/misc/Spinner.vue";
import Timestamp from "@/components/misc/Timestamp.vue";
import CopyToClipboard from "@/components/misc/CopyToClipboard.vue";
import TaxiiCollectionFormModal from "@/components/taxii/TaxiiCollectionFormModal.vue";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import {
  faPen,
  faRotateRight,
  faSpinner,
  faTrash,
} from "@fortawesome/free-solid-svg-icons";

const taxiiStore = useTaxiiStore();
const toastsStore = useToastsStore();
const profilesStore = useDetectionProfilesStore();
const { collections, endpoints, status } = storeToRefs(taxiiStore);
const { profiles } = storeToRefs(profilesStore);
const { scopes } = storeToRefs(useAuthStore());
const canManage = computed(() =>
  authHelper.hasScope(scopes.value, "taxii:manage"),
);
const profileNames = computed(() =>
  Object.fromEntries(profiles.value.map((p) => [p.id, p.name])),
);

taxiiStore.getAll();
taxiiStore.getEndpoints().catch(() => {});
if (!profiles.value.length) profilesStore.getAll().catch(() => {});

// A sync is queued: look again once it has had time to run.
function refreshSoon() {
  setTimeout(() => taxiiStore.getAll(), 4000);
}

function created(collection) {
  toastsStore.push(
    `"${collection.title}" created; its objects are being written.`,
    "success",
  );
  taxiiStore.getAll();
  refreshSoon();
}

// The collection being edited, in the edit dialog.
const editing = ref(null);

async function edit(collection) {
  editing.value = collection;
  await nextTick();
  Modal.getOrCreateInstance(document.getElementById("taxiiEditModal")).show();
}

function saved(collection) {
  toastsStore.push(`"${collection.title}" saved.`, "success");
  taxiiStore.getAll();
  refreshSoon();
}

// The collections a sync was just asked for, by id.
const syncing = ref(new Set());

async function sync(collection) {
  syncing.value = new Set(syncing.value).add(collection.id);
  try {
    await taxiiStore.sync(collection.id);
    toastsStore.push(`"${collection.title}" is being synced.`, "success");
    refreshSoon();
  } catch (err) {
    toastsStore.push(`${err}`, "danger");
  } finally {
    setTimeout(() => {
      const rest = new Set(syncing.value);
      rest.delete(collection.id);
      syncing.value = rest;
    }, 4000);
  }
}

async function remove(collection) {
  if (
    !confirm(
      `Delete "${collection.title}"? TAXII clients polling it get a 404 from now on.`,
    )
  )
    return;
  try {
    await taxiiStore.remove(collection.id);
    toastsStore.push(`"${collection.title}" deleted.`, "success");
    taxiiStore.getAll();
  } catch (err) {
    toastsStore.push(`${err}`, "danger");
  }
}
</script>

<template>
  <div class="card">
    <div
      class="card-header border-bottom d-flex justify-content-between align-items-center"
    >
      <h4 class="mb-0">
        TAXII collections
        <span
          class="badge text-bg-warning align-middle fs-6 ms-1"
          title="Beta: new, and not yet proven against every TAXII client"
          >beta</span
        >
      </h4>
      <button
        v-if="canManage"
        type="button"
        class="btn btn-primary btn-sm"
        data-bs-toggle="modal"
        data-bs-target="#taxiiFormModal"
      >
        + New collection
      </button>
    </div>
    <div class="card-body">
      <p class="text-muted">
        A TAXII 2.1 server for SIEMs and threat intelligence platforms that poll
        STIX (Microsoft Sentinel, QRadar, Splunk ES and others). Each collection
        serves one detection profile's indicators, kept in step with it: what
        leaves the profile is sent again, expired.
      </p>
      <div class="alert alert-warning small" role="note">
        <strong>Beta.</strong> The TAXII server is new and has not yet been
        tried against every client. Check what a client imports before relying
        on it, and report what doesn't work.
      </div>
      <dl v-if="endpoints" class="row small mb-4" data-test="taxii-endpoints">
        <dt class="col-sm-2">API root</dt>
        <dd class="col-sm-10 mb-1">
          <code>{{ endpoints.api_root }}</code>
          <CopyToClipboard :value="endpoints.api_root" class="btn-sm py-0" />
        </dd>
        <dt class="col-sm-2">Discovery</dt>
        <dd class="col-sm-10 mb-1">
          <code>{{ endpoints.discovery }}</code>
          <CopyToClipboard :value="endpoints.discovery" class="btn-sm py-0" />
        </dd>
        <dt class="col-sm-2">Credentials</dt>
        <dd class="col-sm-10 mb-0">
          An
          <RouterLink to="/settings/api-keys">API key</RouterLink>
          with the <code>taxii:read</code> scope: as the password (any
          username), or as a Bearer token.
        </dd>
      </dl>
      <Spinner v-if="status.loading" />
      <div v-else-if="status.error" class="alert alert-danger">
        {{ status.error }}
      </div>
      <div v-else class="table-responsive">
        <table class="table align-middle">
          <thead>
            <tr>
              <th>title</th>
              <th>collection id</th>
              <th>profile</th>
              <th class="text-end">indicators</th>
              <th class="text-end">objects</th>
              <th>synced</th>
              <th v-if="canManage" class="text-end">actions</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="c in collections" :key="c.id">
              <td>
                {{ c.title }}
                <span v-if="!c.enabled" class="badge text-bg-secondary ms-2"
                  >disabled</span
                >
                <div v-if="c.description" class="small text-muted">
                  {{ c.description }}
                </div>
              </td>
              <td class="small text-nowrap">
                <code>{{ c.uuid }}</code>
                <CopyToClipboard :value="c.uuid" class="btn-sm py-0" />
              </td>
              <td class="small">
                {{ profileNames[c.profile_id] ?? `#${c.profile_id}` }}
              </td>
              <td class="text-end font-monospace">
                {{ c.member_count?.toLocaleString() ?? "–" }}
              </td>
              <td
                class="text-end font-monospace"
                title="Expired ones included, for clients to drop"
              >
                {{ c.object_count?.toLocaleString() ?? "–" }}
              </td>
              <td class="small">
                <span
                  v-if="c.sync_error"
                  class="text-danger"
                  :title="c.sync_error"
                  >failed</span
                >
                <Timestamp v-else-if="c.synced_at" :timestamp="c.synced_at" />
                <span v-else class="text-muted">soon</span>
              </td>
              <td v-if="canManage" class="text-end text-nowrap">
                <div class="btn-group btn-group-sm me-2" role="group">
                  <button
                    type="button"
                    class="btn btn-outline-success"
                    :disabled="syncing.has(c.id)"
                    title="Sync now, rather than at its next refresh"
                    aria-label="Sync"
                    @click="sync(c)"
                  >
                    <FontAwesomeIcon
                      :icon="syncing.has(c.id) ? faSpinner : faRotateRight"
                      :spin="syncing.has(c.id)"
                      fixed-width
                    />
                  </button>
                </div>
                <div class="btn-group btn-group-sm" role="group">
                  <button
                    type="button"
                    class="btn btn-outline-primary"
                    title="Edit"
                    aria-label="Edit"
                    @click="edit(c)"
                  >
                    <FontAwesomeIcon :icon="faPen" fixed-width />
                  </button>
                  <button
                    type="button"
                    class="btn btn-outline-danger"
                    title="Delete"
                    aria-label="Delete"
                    @click="remove(c)"
                  >
                    <FontAwesomeIcon :icon="faTrash" fixed-width />
                  </button>
                </div>
              </td>
            </tr>
            <tr v-if="!collections.length">
              <td
                :colspan="canManage ? 7 : 6"
                class="text-center text-muted py-4"
              >
                No collection yet.
                <template v-if="canManage"
                  >Create one with "+ New collection".</template
                >
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    <TaxiiCollectionFormModal v-if="canManage" @saved="created" />
    <TaxiiCollectionFormModal
      v-if="canManage"
      modal-id="taxiiEditModal"
      :collection="editing"
      @saved="saved"
    />
  </div>
</template>
