<script setup>
import { ref, computed, onUnmounted } from "vue";
import { storeToRefs } from "pinia";
import { useExportsStore, useAuthStore, useToastsStore } from "@/stores";
import Spinner from "@/components/misc/Spinner.vue";
import CopyToClipboard from "@/components/misc/CopyToClipboard.vue";
import ExportScheduleModal from "@/components/exports/ExportScheduleModal.vue";
import ExportTokensModal from "@/components/exports/ExportTokensModal.vue";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import {
  faCalendarDays,
  faCalendarXmark,
  faDownload,
  faEllipsisVertical,
  faKey,
  faPause,
  faPen,
  faPlay,
  faRotateRight,
  faSpinner,
  faTrash,
} from "@fortawesome/free-solid-svg-icons";
import dayjs from "dayjs";
import relativeTime from "dayjs/plugin/relativeTime";
import utc from "dayjs/plugin/utc";
import { authHelper } from "@/helpers";

dayjs.extend(relativeTime);
dayjs.extend(utc);

const exportsStore = useExportsStore();
const authStore = useAuthStore();
const toastsStore = useToastsStore();
const { exports, status } = storeToRefs(exportsStore);
const { scopes } = storeToRefs(authStore);

const canCreate = computed(() =>
  authHelper.hasScope(scopes.value, "exports:create"),
);
const canDelete = computed(() =>
  authHelper.hasScope(scopes.value, "exports:delete"),
);

// What an incremental export's consumers poll. Relative to the API, not the UI.
function feedUrl(item) {
  return `${import.meta.env.VITE_API_URL}/exports/${item.id}/feed`;
}

const STATUS_BADGE = {
  queued: "bg-secondary",
  running: "bg-info",
  completed: "bg-success",
  failed: "bg-danger",
};

function formatBytes(bytes) {
  if (bytes == null) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

const downloadingId = ref(null);
const scheduleModalItem = ref(null);
const tokensModalItem = ref(null);

const DAY_LABELS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function pad2(v) {
  return String(v).padStart(2, "0");
}

// Human-readable summary of a stored crontab schedule.
function scheduleSummary(s) {
  if (!s) return null;
  const time = `${pad2(s.hour === "*" ? 0 : s.hour)}:${pad2(
    s.minute === "*" ? 0 : s.minute,
  )}`;
  if (s.day_of_week !== "*" && s.day_of_month === "*") {
    const d = DAY_LABELS[parseInt(s.day_of_week, 10)] ?? s.day_of_week;
    return `Weekly · ${d} ${time}`;
  }
  if (s.day_of_month !== "*") return `Monthly · day ${s.day_of_month} ${time}`;
  if (s.hour !== "*") return `Daily · ${time}`;
  if (s.minute !== "*") return `Hourly · :${pad2(s.minute)}`;
  return "Custom";
}

async function toggleScheduleEnabled(item) {
  try {
    await exportsStore.updateSchedule(item.id, {
      schedule_enabled: !item.schedule_enabled,
    });
    await exportsStore.getAll();
  } catch (err) {
    toastsStore.push(err?.message || "Failed to update schedule.", "danger");
  }
}

async function unschedule(item) {
  if (!window.confirm(`Remove the schedule for "${item.name}"?`)) return;
  try {
    await exportsStore.updateSchedule(item.id, {
      schedule: null,
      schedule_enabled: false,
    });
    toastsStore.push(`Schedule removed for "${item.name}".`, "success");
    await exportsStore.getAll();
  } catch (err) {
    toastsStore.push(err?.message || "Failed to remove schedule.", "danger");
  }
}

async function onScheduleSaved() {
  scheduleModalItem.value = null;
  await exportsStore.getAll();
}

async function downloadExport(item) {
  downloadingId.value = item.id;
  try {
    await exportsStore.download(item);
  } catch (err) {
    toastsStore.push(err?.message || "Download failed.", "danger");
  } finally {
    downloadingId.value = null;
  }
}

async function deleteExport(item) {
  if (!window.confirm(`Delete export "${item.name}"?`)) return;
  await exportsStore.delete(item.id);
  toastsStore.push(`Export "${item.name}" deleted.`, "success");
  exportsStore.getAll();
}

const runningId = ref(null);

// A run is pending or in progress, or being requested.
function isBusy(item) {
  return (
    runningId.value === item.id ||
    item.status === "queued" ||
    item.status === "running"
  );
}

async function runExport(item) {
  runningId.value = item.id;
  try {
    await exportsStore.run(item.id);
    toastsStore.push(`Export "${item.name}" re-queued.`, "success");
    await exportsStore.getAll();
    schedulePoll();
  } catch (err) {
    toastsStore.push(err?.message || "Failed to re-run export.", "danger");
  } finally {
    runningId.value = null;
  }
}

// Poll while any export is still queued/running so the table updates without
// a manual refresh; stop once everything has settled.
let pollTimer = null;

function hasPending() {
  return (exports.value?.items || []).some(
    (e) => e.status === "queued" || e.status === "running",
  );
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (hasPending()) {
    pollTimer = setTimeout(async () => {
      await exportsStore.getAll();
      schedulePoll();
    }, 3000);
  }
}

exportsStore.getAll().then(schedulePoll);

onUnmounted(() => clearTimeout(pollTimer));
</script>

<template>
  <div class="d-flex justify-content-between align-items-center mb-3">
    <h4 class="mb-0">Exports</h4>
    <RouterLink
      v-if="canCreate"
      to="/exports/add"
      class="btn btn-primary btn-sm"
    >
      + New Export
    </RouterLink>
  </div>

  <Spinner v-if="status.loading && !exports" />

  <div
    v-else-if="exports && exports.items && exports.items.length === 0"
    class="text-muted"
  >
    No exports yet.<template v-if="canCreate">
      Create one to get started.</template
    >
  </div>

  <div v-else-if="exports && exports.items" class="table-responsive">
    <table class="table table-striped text-start align-middle">
      <thead>
        <tr>
          <th>name</th>
          <th v-if="!$isMobile">target</th>
          <th v-if="!$isMobile">format</th>
          <th v-if="!$isMobile">records</th>
          <th v-if="!$isMobile">size</th>
          <th v-if="!$isMobile">created</th>
          <th v-if="!$isMobile">schedule</th>
          <th class="text-end">status</th>
          <th class="text-end">actions</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in exports.items" :key="item.id">
          <td>
            <span class="fw-semibold">{{ item.name }}</span>
            <div
              class="text-muted small text-truncate font-monospace"
              style="max-width: 320px"
              :title="item.query"
            >
              {{ item.query }}
            </div>
            <div
              v-if="item.status === 'failed' && item.error"
              class="text-danger small text-truncate"
              style="max-width: 320px"
              :title="item.error"
            >
              {{ item.error }}
            </div>
          </td>
          <td v-if="!$isMobile">
            <span class="badge bg-secondary">{{ item.index_target }}</span>
          </td>
          <td v-if="!$isMobile">
            <span class="badge bg-light text-dark text-uppercase">{{
              item.format
            }}</span>
            <span
              v-if="item.incremental"
              class="badge bg-info-subtle text-info-emphasis ms-1"
              title="Each run also stores a delta since the previous run"
              >incremental</span
            >
            <div
              v-if="item.incremental && item.cursor"
              class="small text-muted text-nowrap"
              title="Feed URL: full feed, or ?since=<X-Feed-Cursor> for changes"
            >
              feed URL <CopyToClipboard :value="feedUrl(item)" />
            </div>
          </td>
          <td v-if="!$isMobile" class="text-muted small">
            {{ item.record_count ?? "—" }}
          </td>
          <td v-if="!$isMobile" class="text-muted small">
            {{ formatBytes(item.file_size) }}
          </td>
          <td v-if="!$isMobile" class="text-muted small">
            {{ dayjs.utc(item.created_at).local().fromNow() }}
          </td>
          <td v-if="!$isMobile" class="small">
            <template v-if="item.schedule">
              <span
                class="badge"
                :class="item.schedule_enabled ? 'bg-info' : 'bg-secondary'"
                :title="item.schedule_enabled ? 'Active' : 'Paused'"
              >
                {{ scheduleSummary(item.schedule) }}
                <span v-if="!item.schedule_enabled">(paused)</span>
              </span>
              <div v-if="item.last_run_at" class="text-muted">
                last run {{ dayjs.utc(item.last_run_at).local().fromNow() }}
              </div>
            </template>
            <span v-else class="text-muted">—</span>
          </td>
          <td class="text-end">
            <span
              class="badge"
              :class="STATUS_BADGE[item.status] || 'bg-secondary'"
            >
              {{ item.status }}
            </span>
          </td>
          <td>
            <!-- Icon buttons from md up; a menu below, where they don't fit. -->
            <div
              class="btn-toolbar d-none d-md-flex flex-nowrap justify-content-end"
              role="toolbar"
              :aria-label="`Actions for ${item.name}`"
            >
              <div class="btn-group btn-group-sm me-2" role="group">
                <button
                  type="button"
                  class="btn btn-outline-primary"
                  :title="
                    item.status === 'completed' ? 'Download' : 'Not ready yet'
                  "
                  aria-label="Download"
                  :disabled="
                    item.status !== 'completed' || downloadingId === item.id
                  "
                  @click="downloadExport(item)"
                >
                  <FontAwesomeIcon
                    :icon="downloadingId === item.id ? faSpinner : faDownload"
                    :spin="downloadingId === item.id"
                    fixed-width
                  />
                </button>
                <button
                  v-if="canCreate"
                  type="button"
                  class="btn btn-outline-primary"
                  title="URL tokens for security tools to fetch this export"
                  aria-label="Tokens"
                  @click="tokensModalItem = item"
                >
                  <FontAwesomeIcon :icon="faKey" fixed-width />
                </button>
              </div>
              <div
                v-if="canCreate"
                class="btn-group btn-group-sm me-2"
                role="group"
              >
                <button
                  type="button"
                  class="btn btn-outline-success"
                  title="Re-run now (overwrites its file)"
                  aria-label="Run now"
                  :disabled="isBusy(item)"
                  @click="runExport(item)"
                >
                  <FontAwesomeIcon
                    :icon="runningId === item.id ? faSpinner : faRotateRight"
                    :spin="runningId === item.id"
                    fixed-width
                  />
                </button>
                <button
                  type="button"
                  class="btn btn-outline-secondary"
                  :title="item.schedule ? 'Edit schedule' : 'Add schedule'"
                  :aria-label="item.schedule ? 'Edit schedule' : 'Add schedule'"
                  @click="scheduleModalItem = item"
                >
                  <FontAwesomeIcon :icon="faCalendarDays" fixed-width />
                </button>
                <button
                  type="button"
                  class="btn"
                  :class="
                    item.schedule_enabled
                      ? 'btn-outline-warning'
                      : 'btn-outline-success'
                  "
                  :title="
                    !item.schedule
                      ? 'No schedule'
                      : item.schedule_enabled
                        ? 'Pause schedule'
                        : 'Resume schedule'
                  "
                  :aria-label="
                    item.schedule_enabled ? 'Pause schedule' : 'Resume schedule'
                  "
                  :disabled="!item.schedule"
                  @click="toggleScheduleEnabled(item)"
                >
                  <FontAwesomeIcon
                    :icon="item.schedule_enabled ? faPause : faPlay"
                    fixed-width
                  />
                </button>
                <button
                  type="button"
                  class="btn btn-outline-warning"
                  :title="item.schedule ? 'Remove schedule' : 'No schedule'"
                  aria-label="Remove schedule"
                  :disabled="!item.schedule"
                  @click="unschedule(item)"
                >
                  <FontAwesomeIcon :icon="faCalendarXmark" fixed-width />
                </button>
              </div>
              <div
                v-if="canCreate || canDelete"
                class="btn-group btn-group-sm"
                role="group"
              >
                <RouterLink
                  v-if="canCreate"
                  :to="`/exports/update/${item.id}`"
                  class="btn btn-outline-primary"
                  title="Edit: rename or change its parameters"
                  aria-label="Edit"
                >
                  <FontAwesomeIcon :icon="faPen" fixed-width />
                </RouterLink>
                <button
                  v-if="canDelete"
                  type="button"
                  class="btn btn-outline-danger"
                  title="Delete"
                  aria-label="Delete"
                  @click="deleteExport(item)"
                >
                  <FontAwesomeIcon :icon="faTrash" fixed-width />
                </button>
              </div>
            </div>
            <div class="dropdown d-md-none text-end">
              <button
                type="button"
                class="btn btn-outline-secondary btn-sm"
                data-bs-toggle="dropdown"
                aria-expanded="false"
                :aria-label="`Actions for ${item.name}`"
              >
                <FontAwesomeIcon :icon="faEllipsisVertical" fixed-width />
              </button>
              <ul class="dropdown-menu dropdown-menu-end">
                <li>
                  <button
                    type="button"
                    class="dropdown-item"
                    :disabled="
                      item.status !== 'completed' || downloadingId === item.id
                    "
                    @click="downloadExport(item)"
                  >
                    <FontAwesomeIcon
                      :icon="faDownload"
                      fixed-width
                      class="me-2"
                    />Download
                  </button>
                </li>
                <template v-if="canCreate">
                  <li>
                    <button
                      type="button"
                      class="dropdown-item"
                      @click="tokensModalItem = item"
                    >
                      <FontAwesomeIcon
                        :icon="faKey"
                        fixed-width
                        class="me-2"
                      />Tokens
                    </button>
                  </li>
                  <li><hr class="dropdown-divider" /></li>
                  <li>
                    <button
                      type="button"
                      class="dropdown-item"
                      :disabled="isBusy(item)"
                      @click="runExport(item)"
                    >
                      <FontAwesomeIcon
                        :icon="faRotateRight"
                        fixed-width
                        class="me-2"
                      />Run now
                    </button>
                  </li>
                  <li>
                    <button
                      type="button"
                      class="dropdown-item"
                      @click="scheduleModalItem = item"
                    >
                      <FontAwesomeIcon
                        :icon="faCalendarDays"
                        fixed-width
                        class="me-2"
                      />{{ item.schedule ? "Edit schedule" : "Add schedule" }}
                    </button>
                  </li>
                  <template v-if="item.schedule">
                    <li>
                      <button
                        type="button"
                        class="dropdown-item"
                        @click="toggleScheduleEnabled(item)"
                      >
                        <FontAwesomeIcon
                          :icon="item.schedule_enabled ? faPause : faPlay"
                          fixed-width
                          class="me-2"
                        />{{
                          item.schedule_enabled
                            ? "Pause schedule"
                            : "Resume schedule"
                        }}
                      </button>
                    </li>
                    <li>
                      <button
                        type="button"
                        class="dropdown-item"
                        @click="unschedule(item)"
                      >
                        <FontAwesomeIcon
                          :icon="faCalendarXmark"
                          fixed-width
                          class="me-2"
                        />Remove schedule
                      </button>
                    </li>
                  </template>
                  <li><hr class="dropdown-divider" /></li>
                  <li>
                    <RouterLink
                      :to="`/exports/update/${item.id}`"
                      class="dropdown-item"
                    >
                      <FontAwesomeIcon
                        :icon="faPen"
                        fixed-width
                        class="me-2"
                      />Edit
                    </RouterLink>
                  </li>
                </template>
                <li v-if="canDelete">
                  <button
                    type="button"
                    class="dropdown-item text-danger"
                    @click="deleteExport(item)"
                  >
                    <FontAwesomeIcon
                      :icon="faTrash"
                      fixed-width
                      class="me-2"
                    />Delete
                  </button>
                </li>
              </ul>
            </div>
          </td>
        </tr>
      </tbody>
    </table>
  </div>

  <ExportTokensModal
    v-if="tokensModalItem"
    :export-item="tokensModalItem"
    @close="tokensModalItem = null"
  />

  <ExportScheduleModal
    v-if="scheduleModalItem"
    :export-item="scheduleModalItem"
    @saved="onScheduleSaved"
    @close="scheduleModalItem = null"
  />
</template>
