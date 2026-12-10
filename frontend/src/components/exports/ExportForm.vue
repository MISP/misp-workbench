<script setup>
import {
  ref,
  reactive,
  computed,
  onMounted,
  onBeforeUnmount,
  watch,
} from "vue";
import {
  useExportsStore,
  useToastsStore,
  useDetectionProfilesStore,
} from "@/stores";
import LuceneQuerySyntaxHint from "@/components/misc/LuceneQuerySyntaxHint.vue";
import ExportScheduleFields from "@/components/exports/ExportScheduleFields.vue";
import DetectionFormatOptions from "@/components/exports/DetectionFormatOptions.vue";
import { errorMessage } from "@/helpers/error-handler";

// The export form of /exports/add, /exports/update/:id and Explore's
// "Save as export…": one form, so their fields, options and preview agree.
// With an id it edits that export instead of creating one.
const props = defineProps({
  id: { type: String, default: null },
  // A new export's query and index (Explore's), instead of the defaults.
  initialQuery: { type: String, default: "" },
  initialIndexTarget: { type: String, default: null },
  // Prefix of the fields' ids, so two forms on a page don't share them.
  idPrefix: { type: String, default: "export" },
});
const emit = defineEmits(["saved", "cancel"]);
const isEdit = computed(() => props.id !== null);
const fieldId = (name) => `${props.idPrefix}-${name}`;

const exportsStore = useExportsStore();
const toastsStore = useToastsStore();

const DEFAULT_FORMAT_OPTIONS = {
  rule_action: "alert",
  rpz_policy: "nxdomain",
  rpz_redirect: "",
};
// Indicators are only written by the streamed exporter.
const STREAMED_FORMATS = ["ndjson", "text", "cdb", "suricata", "zeek", "rpz"];
// What one value turns into: a line, a rule, an intel item, a zone record.
const LINE_FORMATS = ["text", "cdb", "suricata", "zeek", "rpz"];
const DETECTION_FORMATS = ["suricata", "zeek", "rpz"];

// Consolidated indicators by default: each value once, with its context,
// which is what security controls want. A query from Explore keeps its index.
const startTarget = props.initialIndexTarget || "indicators";
const exportJob = reactive({
  name: "",
  query: props.initialQuery,
  index_target: startTarget,
  format: startTarget === "indicators" ? "ndjson" : "json",
  distribution: null,
  incremental: false,
  profile_id: null,
  format_options: { ...DEFAULT_FORMAT_OPTIONS },
});

// A detection profile decides what the export holds (and whether as
// indicators or attributes); the query then only narrows it.
const profilesStore = useDetectionProfilesStore();
profilesStore.getAll();
const profile = computed(() =>
  profilesStore.profiles.find((p) => p.id === exportJob.profile_id),
);
function onProfileChange() {
  if (profile.value) {
    exportJob.index_target = profile.value.granularity;
    if (!exportJob.query) exportJob.query = "*";
    if (!STREAMED_FORMATS.includes(exportJob.format)) {
      exportJob.format = "ndjson";
    }
  }
  onFormatChange();
}

const scheduleModel = ref({ schedule: null, schedule_enabled: false });

// ── Editing ────────────────────────────────────────────────────────────────
// What the export holds: changing any of these re-runs it (a rename doesn't).
const CONTENT_FIELDS = [
  "query",
  "index_target",
  "format",
  "distribution",
  "incremental",
  "profile_id",
  "format_options",
];
const original = ref(null);
const loadError = ref(null);

// A field's value as the API compares it: options only count for the
// detection formats, and the redirect only for the redirect policy.
function comparable(job, field) {
  const value = job[field];
  if (field === "name" || field === "query") return (value || "").trim();
  if (field === "format_options") {
    if (!DETECTION_FORMATS.includes(job.format)) return null;
    const o = { ...DEFAULT_FORMAT_OPTIONS, ...(value || {}) };
    return {
      rule_action: o.rule_action,
      rpz_policy: o.rpz_policy,
      rpz_redirect: o.rpz_policy === "redirect" ? o.rpz_redirect : null,
    };
  }
  return value ?? null;
}

function changed(field) {
  return (
    JSON.stringify(comparable(exportJob, field)) !==
    JSON.stringify(comparable(original.value, field))
  );
}

// Only what the user changed, so an untouched field can't trip a rule.
const changes = computed(() => {
  if (!original.value) return {};
  const out = {};
  for (const field of ["name", ...CONTENT_FIELDS]) {
    if (changed(field)) out[field] = exportJob[field];
  }
  return out;
});
const contentChanged = computed(() =>
  CONTENT_FIELDS.some((field) => field in changes.value),
);

onMounted(async () => {
  if (!isEdit.value) {
    onIndexTargetChange();
    return;
  }
  const data = await exportsStore.getById(props.id);
  if (!data) {
    loadError.value = exportsStore.status.error || "Export not found";
    return;
  }
  original.value = {
    ...data,
    format_options: data.format_options
      ? { ...DEFAULT_FORMAT_OPTIONS, ...data.format_options }
      : { ...DEFAULT_FORMAT_OPTIONS },
  };
  if (original.value.format_options.rpz_redirect == null) {
    original.value.format_options.rpz_redirect = "";
  }
  for (const field of ["name", ...CONTENT_FIELDS]) {
    exportJob[field] =
      field === "format_options"
        ? { ...original.value.format_options }
        : original.value[field];
  }
});

const apiError = ref(null);

// MISP exports build a single event, so an event distribution level is required.
const DISTRIBUTION_OPTIONS = [
  { value: 0, label: "Your organisation only" },
  { value: 1, label: "This community only" },
  { value: 2, label: "Connected communities" },
  { value: 3, label: "All communities" },
];

const isMisp = computed(() => exportJob.format === "misp");

const canSubmit = computed(
  () =>
    exportJob.name?.trim() &&
    exportJob.query?.trim() &&
    (!isMisp.value || exportJob.distribution !== null) &&
    (!isEdit.value ||
      (original.value &&
        Object.keys(changes.value).length > 0 &&
        // The API refuses to change what a running export holds.
        !(contentChanged.value && original.value.status === "running"))),
);

const isIndicators = computed(() => exportJob.index_target === "indicators");
const stixDisabled = computed(
  () => exportJob.index_target !== "attributes" || !!profile.value,
);
const recordFormatsDisabled = computed(
  () => isIndicators.value || !!profile.value,
);
// One value per line, so events have nothing to put there.
const lineFormatsDisabled = computed(() => exportJob.index_target === "events");
// Deltas carry deletions (ndjson tombstones) and key off write times, which
// attributes and indicators have.
// A profile feed's removals are an indicator's: it needs indicators.
const canBeIncremental = computed(
  () =>
    exportJob.format === "ndjson" &&
    exportJob.index_target !== "events" &&
    (!profile.value || profile.value.granularity === "indicators"),
);

function onIndexTargetChange() {
  if (isIndicators.value && !STREAMED_FORMATS.includes(exportJob.format)) {
    exportJob.format = "ndjson";
  }
  // STIX export of bare events carries no indicators; steer back to JSON.
  if (stixDisabled.value && exportJob.format === "stix") {
    exportJob.format = "json";
  }
  if (lineFormatsDisabled.value && LINE_FORMATS.includes(exportJob.format)) {
    exportJob.format = "json";
  }
  onFormatChange();
}

function onFormatChange() {
  if (!canBeIncremental.value) {
    exportJob.incremental = false;
  }
}

// ── Preview ────────────────────────────────────────────────────────────────
// What the export would hold with the current settings, refreshed as they
// change: nothing is created or run.
const preview = ref(null);
const previewError = ref(null);
const previewing = ref(false);
let previewTimer = null;
let previewSeq = 0;

const UNIT_LABELS = {
  indicators: ["indicator", "indicators"],
  attributes: ["attribute", "attributes"],
  events: ["event", "events"],
};
const matchingLabel = computed(() => {
  if (!preview.value) return "";
  const n = preview.value.matching;
  const [one, many] = UNIT_LABELS[preview.value.unit] || ["record", "records"];
  return `${n.toLocaleString()} ${n === 1 ? one : many} match`;
});

function previewPayload() {
  return {
    query: exportJob.query,
    index_target: exportJob.index_target,
    format: exportJob.format,
    distribution: exportJob.distribution,
    profile_id: exportJob.profile_id,
    name: exportJob.name,
    format_options: DETECTION_FORMATS.includes(exportJob.format)
      ? {
          ...exportJob.format_options,
          rpz_redirect: exportJob.format_options.rpz_redirect || null,
        }
      : null,
  };
}

async function refreshPreview() {
  const seq = ++previewSeq;
  if (!exportJob.query?.trim()) {
    preview.value = null;
    previewError.value = null;
    previewing.value = false;
    return;
  }
  previewing.value = true;
  try {
    const result = await exportsStore.preview(previewPayload());
    if (seq !== previewSeq) return;
    preview.value = result.error ? null : result;
    previewError.value = result.error || null;
  } catch (error) {
    if (seq !== previewSeq) return;
    preview.value = null;
    previewError.value = errorMessage(error);
  } finally {
    if (seq === previewSeq) previewing.value = false;
  }
}

// The name only titles a MISP export's event: not worth a preview of its own.
watch(
  () =>
    JSON.stringify(previewPayload(), (k, v) => (k === "name" ? undefined : v)),
  () => {
    clearTimeout(previewTimer);
    previewing.value = true;
    previewTimer = setTimeout(refreshPreview, 600);
  },
  { immediate: true },
);
onBeforeUnmount(() => clearTimeout(previewTimer));

// ── Saving ─────────────────────────────────────────────────────────────────
async function submit() {
  apiError.value = null;
  if (isEdit.value) {
    const rerun = contentChanged.value;
    await exportsStore
      .update(props.id, changes.value)
      .then((response) => {
        toastsStore.push(
          rerun
            ? `Export "${response.name}" updated and queued to run again.`
            : `Export renamed to "${response.name}".`,
          "success",
        );
        emit("saved", response);
      })
      .catch((err) => (apiError.value = errorMessage(err)));
    return;
  }
  await exportsStore
    .create({
      ...exportJob,
      schedule: scheduleModel.value.schedule,
      schedule_enabled: scheduleModel.value.schedule_enabled,
    })
    .then((response) => {
      toastsStore.push(
        `Export "${response.name}" queued. It will be ready shortly.`,
        "success",
      );
      emit("saved", response);
    })
    .catch((err) => (apiError.value = errorMessage(err)));
}
</script>

<template>
  <div v-if="loadError" class="alert alert-danger mb-0">{{ loadError }}</div>
  <div v-else-if="isEdit && !original" class="text-muted">Loading…</div>
  <div v-else>
    <p v-if="isEdit" class="text-muted mb-4">
      Renaming keeps the stored file. Changing what the export holds runs it
      again and replaces its file.
    </p>
    <p v-else class="text-muted mb-4">
      Run an OpenSearch query and store the matching IOCs as a downloadable
      file. The preview below shows what it will hold; the export itself runs in
      the background.
    </p>

    <div class="mb-3">
      <label class="form-label" :for="fieldId('name')">Name</label>
      <input
        :id="fieldId('name')"
        class="form-control"
        v-model="exportJob.name"
        placeholder="e.g. Network IOCs — last 30 days"
        autofocus
      />
    </div>

    <div class="mb-3">
      <label class="form-label" :for="fieldId('profile')"
        >Detection profile</label
      >
      <select
        :id="fieldId('profile')"
        class="form-select"
        v-model="exportJob.profile_id"
        @change="onProfileChange"
      >
        <option :value="null">None: choose what to export below</option>
        <option v-for="p in profilesStore.profiles" :key="p.id" :value="p.id">
          {{ p.name }} ({{ p.granularity }})
        </option>
      </select>
      <div class="form-text">
        A profile decides what the export holds. The query below then only
        narrows it (<code>*</code> for all of it).
      </div>
    </div>

    <div class="mb-3">
      <label class="form-label" :for="fieldId('target')">Search index</label>
      <select
        :id="fieldId('target')"
        class="form-select"
        v-model="exportJob.index_target"
        :disabled="!!profile"
        @change="onIndexTargetChange"
      >
        <option value="indicators">Indicators (one per type and value)</option>
        <option value="attributes">Attributes</option>
        <option value="events">Events</option>
      </select>
      <div v-if="isIndicators" class="form-text">
        Consolidated indicators: each value once, with its sources, first and
        last seen, merged tags and sightings across every event.
      </div>
    </div>

    <div class="mb-3">
      <label class="form-label" :for="fieldId('query')">Lucene Query</label>
      <textarea
        :id="fieldId('query')"
        class="form-control font-monospace"
        rows="4"
        v-model="exportJob.query"
        placeholder="e.g. type:ip-dst AND to_ids:true"
      />
      <LuceneQuerySyntaxHint />
    </div>

    <div class="mb-4">
      <label class="form-label" :for="fieldId('format')">Format</label>
      <select
        :id="fieldId('format')"
        class="form-select"
        v-model="exportJob.format"
        @change="onFormatChange"
      >
        <option value="json" :disabled="recordFormatsDisabled">JSON</option>
        <option value="misp" :disabled="recordFormatsDisabled">
          JSON (MISP)
        </option>
        <option value="csv" :disabled="recordFormatsDisabled">CSV</option>
        <option value="stix" :disabled="stixDisabled">
          STIX 2.1{{ stixDisabled ? " (attributes only)" : "" }}
        </option>
        <option value="ndjson">NDJSON (one record per line)</option>
        <option value="text" :disabled="lineFormatsDisabled">
          Plain text, one value per line{{
            lineFormatsDisabled ? " (not for events)" : ""
          }}
        </option>
        <option value="cdb" :disabled="lineFormatsDisabled">
          Wazuh CDB list{{ lineFormatsDisabled ? " (not for events)" : "" }}
        </option>
        <optgroup label="Detection engines">
          <option value="suricata" :disabled="lineFormatsDisabled">
            Suricata rules{{ lineFormatsDisabled ? " (not for events)" : "" }}
          </option>
          <option value="zeek" :disabled="lineFormatsDisabled">
            Zeek Intel{{ lineFormatsDisabled ? " (not for events)" : "" }}
          </option>
          <option value="rpz" :disabled="lineFormatsDisabled">
            DNS RPZ zone{{ lineFormatsDisabled ? " (not for events)" : "" }}
          </option>
        </optgroup>
      </select>
      <div class="form-text">
        STIX 2.1 groups matching attributes into events and converts them via
        the misp-stix library. NDJSON, plain text, Wazuh CDB and the detection
        engines' formats are streamed straight into storage, with no record
        limit.
      </div>
    </div>

    <div v-if="DETECTION_FORMATS.includes(exportJob.format)" class="mb-4">
      <DetectionFormatOptions
        v-model="exportJob.format_options"
        :format="exportJob.format"
        :id-prefix="idPrefix"
      />
    </div>

    <div v-if="canBeIncremental" class="mb-4">
      <div class="form-check form-switch">
        <input
          :id="fieldId('incremental')"
          class="form-check-input"
          type="checkbox"
          v-model="exportJob.incremental"
        />
        <label class="form-check-label" :for="fieldId('incremental')">
          Incremental feed
        </label>
      </div>
      <div class="form-text">
        Each run also stores what changed since the previous one, deletions
        included. Consumers poll the export's feed URL and only download those
        changes. Pair it with a schedule.
      </div>
    </div>

    <div v-if="isMisp" class="mb-4">
      <label class="form-label" :for="fieldId('distribution')"
        >Distribution</label
      >
      <select
        :id="fieldId('distribution')"
        class="form-select"
        v-model.number="exportJob.distribution"
      >
        <option :value="null" disabled>Select a distribution level…</option>
        <option
          v-for="opt in DISTRIBUTION_OPTIONS"
          :key="opt.value"
          :value="opt.value"
        >
          {{ opt.label }}
        </option>
      </select>
      <div class="form-text">
        All matches are merged into a single MISP event with this distribution
        level. Correlation stays enabled.
      </div>
    </div>

    <section class="mb-4" :aria-labelledby="fieldId('preview-title')">
      <div class="d-flex align-items-baseline gap-2 mb-1">
        <h6 :id="fieldId('preview-title')" class="mb-0">Preview</h6>
        <span
          v-if="previewing"
          class="spinner-border spinner-border-sm text-secondary"
          role="status"
          aria-label="Updating the preview"
        ></span>
        <span
          v-else-if="preview"
          class="small text-muted"
          data-test="preview-count"
          >{{ matchingLabel
          }}<template v-if="preview.sample_records !== null">
            · first {{ preview.sample_records }} shown</template
          ></span
        >
      </div>
      <div v-if="!exportJob.query?.trim()" class="form-text">
        Enter a query to see what the export would hold.
      </div>
      <div
        v-else-if="previewError"
        class="alert alert-danger py-2 small mb-0"
        data-test="preview-error"
      >
        {{ previewError }}
      </div>
      <template v-else-if="preview">
        <div v-if="preview.capped_at" class="alert alert-warning py-2 small">
          The file holds the first {{ preview.capped_at.toLocaleString() }}:
          this format is built in memory. NDJSON and the line formats have no
          limit.
        </div>
        <div v-if="!preview.sample" class="form-text">
          Nothing matches: the export would be empty.
        </div>
        <pre
          v-else
          class="export-preview border rounded bg-body-tertiary p-2 mb-1 small"
          data-test="preview-sample"
          >{{ preview.sample }}</pre
        >
        <div v-if="preview.sample && preview.truncated" class="form-text">
          The beginning of the output; the file goes on.
        </div>
      </template>
    </section>

    <template v-if="!isEdit">
      <hr />
      <div class="mb-4">
        <ExportScheduleFields v-model="scheduleModel" />
      </div>
    </template>
    <p v-else class="form-text mb-4">
      The schedule is changed from the exports list (Edit schedule).
    </p>

    <div v-if="isEdit && contentChanged" class="alert alert-warning">
      <template v-if="original.status === 'running'">
        This export is running. Wait for the run to finish before changing what
        it holds; renaming works now.
      </template>
      <template v-else>
        Saving discards the current file and runs the export again.
        <template v-if="original.incremental">
          Its delta history is discarded too: feed consumers will be told to
          download the full feed again.
        </template>
      </template>
    </div>

    <div v-if="apiError" class="alert alert-danger">{{ apiError }}</div>

    <div class="d-flex justify-content-end gap-2">
      <button
        type="button"
        class="btn btn-outline-secondary"
        @click="emit('cancel')"
      >
        Cancel
      </button>
      <button
        type="button"
        class="btn btn-primary"
        :disabled="!canSubmit || exportsStore.status.creating"
        @click="submit"
      >
        {{
          exportsStore.status.creating
            ? isEdit
              ? "Saving…"
              : "Queuing…"
            : isEdit
              ? contentChanged
                ? "Save and re-run"
                : "Save"
              : "Create Export"
        }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.export-preview {
  max-height: 22rem;
  overflow: auto;
  white-space: pre;
}
</style>
