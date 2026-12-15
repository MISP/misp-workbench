<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from "vue";
import { storeToRefs } from "pinia";
import { authHelper, fetchWrapper } from "@/helpers";
import { useAuthStore, useToastsStore } from "@/stores";

// An event's Flowintel cases, one per Flowintel sink, and sending it to one.
const props = defineProps({
  event_uuid: { type: String, required: true },
});

const apiUrl = import.meta.env.VITE_API_URL;
const { scopes } = storeToRefs(useAuthStore());
const toastsStore = useToastsStore();

const canRead = computed(() => authHelper.hasScope(scopes.value, "sinks:read"));
const canSend = computed(() => authHelper.hasScope(scopes.value, "sinks:test"));

const sinks = ref([]);
const cases = ref([]);
const sending = ref(null);
let timer = null;

const rows = computed(() =>
  sinks.value.map((sink) => ({
    sink,
    link: cases.value.find((c) => c.sink_id === sink.id) || null,
  })),
);

function verdicts(link) {
  const values = Object.values(link?.outcome || {});
  return {
    positive: values.filter((v) => v === "positive").length,
    falsePositive: values.filter((v) => v === "false-positive").length,
  };
}

async function loadCases() {
  cases.value = await fetchWrapper.get(
    `${apiUrl}/events/${props.event_uuid}/flowintel-cases`,
  );
}

async function load() {
  if (!canRead.value) return;
  try {
    const all = await fetchWrapper.get(`${apiUrl}/sinks/`);
    sinks.value = all.filter((s) => s.type === "flowintel" && s.enabled);
    if (sinks.value.length) await loadCases();
  } catch {
    sinks.value = [];
  }
}

async function send(sink) {
  sending.value = sink.id;
  try {
    await fetchWrapper.post(
      `${apiUrl}/sinks/${sink.id}/deliver/${props.event_uuid}`,
    );
    toastsStore.push(`Sending to ${sink.name}…`, "success");
    // The delivery is queued: look for its case a few times.
    let tries = 0;
    clearInterval(timer);
    timer = setInterval(async () => {
      tries += 1;
      await loadCases().catch(() => {});
      if (tries >= 6) {
        clearInterval(timer);
        sending.value = null;
      }
    }, 2500);
  } catch (error) {
    sending.value = null;
    toastsStore.push(
      `Sending to ${sink.name} failed: ${error?.message || error}`,
      "error",
    );
  }
}

onMounted(load);
onBeforeUnmount(() => clearInterval(timer));
</script>

<template>
  <div v-if="rows.length" class="card mb-2">
    <div class="card-header">
      Flowintel <span class="badge text-bg-warning ms-1">beta</span>
    </div>
    <ul class="list-group list-group-flush">
      <li
        v-for="{ sink, link } in rows"
        :key="sink.id"
        class="list-group-item d-flex justify-content-between align-items-start gap-2"
      >
        <div class="small">
          <div class="fw-semibold">{{ sink.name }}</div>
          <template v-if="link">
            <a :href="link.url" target="_blank" rel="noopener noreferrer"
              >Case #{{ link.case_id }}</a
            >
            <span
              class="badge ms-1"
              :class="link.completed ? 'text-bg-success' : 'text-bg-secondary'"
              >{{ link.completed ? "completed" : "open" }}</span
            >
            <div class="text-muted">
              {{ link.attributes }} attribute(s) sent
              <template v-if="link.completed">
                · {{ verdicts(link).positive }} confirmed,
                {{ verdicts(link).falsePositive }} false positive(s)
              </template>
            </div>
          </template>
          <div v-else class="text-muted">Not sent yet.</div>
        </div>
        <button
          v-if="canSend"
          type="button"
          class="btn btn-outline-primary btn-sm text-nowrap"
          :disabled="sending === sink.id"
          :title="
            link
              ? 'Add what is new in this event to its case'
              : 'Open a case for this event'
          "
          @click="send(sink)"
        >
          <span
            v-if="sending === sink.id"
            class="spinner-border spinner-border-sm"
            aria-hidden="true"
          ></span>
          {{ link ? "Update case" : "Send" }}
        </button>
      </li>
    </ul>
  </div>
</template>
