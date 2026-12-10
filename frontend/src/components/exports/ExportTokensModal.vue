<script setup>
import { ref } from "vue";
import { useExportsStore, useToastsStore } from "@/stores";
import Timestamp from "@/components/misc/Timestamp.vue";
import CopyToClipboard from "@/components/misc/CopyToClipboard.vue";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { faBan } from "@fortawesome/free-solid-svg-icons";

const props = defineProps({
  exportItem: { type: Object, required: true },
});
const emit = defineEmits(["close"]);

const exportsStore = useExportsStore();
const toastsStore = useToastsStore();

const tokens = ref([]);
const loadError = ref(null);

async function load() {
  try {
    tokens.value = await exportsStore.tokens(props.exportItem.id);
  } catch (err) {
    loadError.value = `${err}`;
  }
}
load();

const draft = ref({ name: "", expires_at: "", allowed_ips: "" });
const creating = ref(false);
const tokenError = ref(null);
// The token just created: its URL is shown this once.
const fresh = ref(null);

async function createToken() {
  tokenError.value = null;
  if (!draft.value.name.trim()) {
    tokenError.value = "Name the token (the tool using it, say).";
    return;
  }
  creating.value = true;
  try {
    const created = await exportsStore.createToken(props.exportItem.id, {
      name: draft.value.name.trim(),
      expires_at: draft.value.expires_at
        ? new Date(`${draft.value.expires_at}T23:59:59`).toISOString()
        : null,
      allowed_ips: draft.value.allowed_ips
        .split(/[\s,]+/)
        .map((s) => s.trim())
        .filter(Boolean),
    });
    fresh.value = { ...created, url: exportsStore.urlOf(created.path) };
    draft.value = { name: "", expires_at: "", allowed_ips: "" };
    await load();
  } catch (err) {
    tokenError.value = `${err}`;
  } finally {
    creating.value = false;
  }
}

async function revoke(token) {
  if (!confirm(`Revoke "${token.name}"? Tools using it get a 404 from now on.`))
    return;
  try {
    await exportsStore.revokeToken(props.exportItem.id, token.id);
    if (fresh.value?.id === token.id) fresh.value = null;
    await load();
  } catch (err) {
    toastsStore.push(`${err}`, "danger");
  }
}

function tokenState(token) {
  if (token.revoked_at) return ["revoked", "text-bg-secondary"];
  if (token.expires_at && new Date(token.expires_at) <= new Date())
    return ["expired", "text-bg-secondary"];
  return ["active", "text-bg-success"];
}
</script>

<style scoped>
.modal-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.45);
  display: flex;
  align-items: flex-start;
  justify-content: center;
  overflow-y: auto;
  padding: 2rem 1rem;
  z-index: 1050;
}
.modal-card {
  width: 960px;
  max-width: calc(100% - 2rem);
}
</style>

<template>
  <div class="modal-backdrop" @click.self="emit('close')">
    <div class="modal-card">
      <div class="card">
        <div
          class="card-header d-flex justify-content-between align-items-center"
        >
          <strong>Tokens: {{ exportItem.name }}</strong>
          <button type="button" class="btn-close" @click="emit('close')" />
        </div>
        <div class="card-body">
          <p class="text-muted small">
            A token lets a security tool (a SIEM, proxy or IDS) fetch this
            export with a plain GET, without an Authorization header: the token
            is in the URL. Each one opens this export and nothing else. Give
            each tool its own, so you can revoke one without the others. Every
            fetch is audited.
            <template v-if="exportItem.incremental">
              This export is incremental: add
              <code>?since=</code> with the last response's
              <code>X-Feed-Cursor</code> to get only what changed.
            </template>
          </p>
          <div v-if="fresh" class="alert alert-success" id="export-fresh-token">
            <div class="fw-semibold mb-1">
              The URL for "{{ fresh.name }}", shown this once:
            </div>
            <div class="d-flex align-items-center">
              <code class="text-break flex-grow-1">{{ fresh.url }}</code>
              <CopyToClipboard :value="fresh.url" />
            </div>
            <div class="small mt-1">
              Only its hash is kept: copy it into the tool's settings now. If
              you lose it, revoke it and create another.
            </div>
          </div>
          <form class="row g-2 mb-3" @submit.prevent="createToken">
            <div class="col-md-3">
              <input
                v-model="draft.name"
                class="form-control"
                placeholder="siem-01"
                aria-label="Token name"
              />
            </div>
            <div class="col-md-4">
              <input
                v-model="draft.allowed_ips"
                class="form-control font-monospace"
                placeholder="Only from: 192.0.2.10, 198.51.100.0/24"
                aria-label="Allowed addresses"
              />
            </div>
            <div class="col-md-3">
              <input
                v-model="draft.expires_at"
                type="date"
                class="form-control"
                aria-label="Expires"
                title="Expires at the end of this day (optional)"
              />
            </div>
            <div class="col-md-2">
              <button
                class="btn btn-primary w-100"
                type="submit"
                :disabled="creating"
              >
                New token
              </button>
            </div>
            <div class="col-12 form-text mt-0">
              Addresses and expiry are optional: empty, the token works from
              anywhere until revoked.
            </div>
            <div v-if="tokenError" class="col-12 text-danger small">
              {{ tokenError }}
            </div>
          </form>
          <div v-if="loadError" class="alert alert-danger">{{ loadError }}</div>
          <div class="table-responsive">
            <table class="table table-sm align-middle mb-0">
              <thead>
                <tr>
                  <th>name</th>
                  <th>token</th>
                  <th>only from</th>
                  <th>expires</th>
                  <th>last used</th>
                  <th class="text-end">uses</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="t in tokens" :key="t.id">
                  <td>
                    {{ t.name }}
                    <span class="badge ms-1" :class="tokenState(t)[1]">{{
                      tokenState(t)[0]
                    }}</span>
                  </td>
                  <td class="font-monospace small">{{ t.prefix }}…</td>
                  <td class="font-monospace small">
                    {{ t.allowed_ips.join(", ") || "anywhere" }}
                  </td>
                  <td class="small">
                    <Timestamp v-if="t.expires_at" :timestamp="t.expires_at" />
                    <span v-else class="text-muted">never</span>
                  </td>
                  <td class="small">
                    <template v-if="t.last_used_at">
                      <Timestamp :timestamp="t.last_used_at" />
                      <span class="text-muted font-monospace">
                        {{ t.last_used_ip }}</span
                      >
                    </template>
                    <span v-else class="text-muted">never</span>
                  </td>
                  <td class="text-end font-monospace">
                    {{ t.use_count.toLocaleString() }}
                  </td>
                  <td class="text-end">
                    <button
                      v-if="!t.revoked_at"
                      type="button"
                      class="btn btn-outline-danger btn-sm"
                      :title="`Revoke ${t.name}`"
                      :aria-label="`Revoke ${t.name}`"
                      @click="revoke(t)"
                    >
                      <FontAwesomeIcon :icon="faBan" fixed-width />
                    </button>
                  </td>
                </tr>
                <tr v-if="!tokens.length">
                  <td colspan="7" class="text-muted">
                    No token yet: only signed-in users can download this export.
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
        <div class="card-footer d-flex justify-content-end">
          <button class="btn btn-outline-secondary" @click="emit('close')">
            Close
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
