<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { faArrowRight } from "@fortawesome/free-solid-svg-icons";
import ApiError from "@/components/misc/ApiError.vue";
import UUID from "@/components/misc/UUID.vue";
import { enrichmentHelper, fetchWrapper } from "@/helpers";
import { useEventsStore, useToastsStore } from "@/stores";

// Runs enrichment modules on an attribute, or on an object's attributes, and
// adds what the user picks from the answers to the event.
const props = defineProps({
  id: { type: String, required: true },
  // Either one.
  attribute: { type: Object, default: null },
  object: { type: Object, default: null },
  modal: { type: Object, default: null },
});
const emit = defineEmits(["object-created", "enriched"]);

const API = import.meta.env.VITE_API_URL;
// Each query can take a module a while, and an object can have many.
const PARALLEL = 4;

const root = ref(null);
const modules = ref(null);
const modulesError = ref(null);
const chosenAttributes = ref([]);
const chosenModules = ref([]);
const answers = ref([]);
const pending = ref(0);
const adding = ref(false);
const addErrors = ref([]);
// Answers to a query of an earlier opening are dropped.
let run = 0;
// What was added since opening, told to the page once closed: it reloads its
// list, which takes this modal off the page.
let created = { count: 0, objects: [] };

const attributes = computed(() =>
  props.attribute
    ? [props.attribute]
    : (props.object?.attributes || []).filter((a) => !a.deleted),
);
const applicable = computed(() =>
  enrichmentHelper.applicable(
    modules.value || [],
    attributes.value,
    props.object,
  ),
);
const queries = computed(() =>
  enrichmentHelper.queries(
    applicable.value.filter((m) => chosenModules.value.includes(m.name)),
    attributes.value,
    chosenAttributes.value,
    props.object,
  ),
);
const results = computed(() =>
  answers.value.flatMap((a) => [...a.attributes, ...a.objects]),
);
const selected = computed(() => results.value.filter((r) => r.selected));
const allModules = computed({
  get: () =>
    applicable.value.length > 0 &&
    chosenModules.value.length === applicable.value.length,
  set: (all) =>
    (chosenModules.value = all ? applicable.value.map((m) => m.name) : []),
});
const allAttributes = computed({
  get: () => chosenAttributes.value.length === attributes.value.length,
  set: (all) =>
    (chosenAttributes.value = all ? attributes.value.map((a) => a.uuid) : []),
});
const allResults = computed({
  get: () =>
    results.value.length > 0 && selected.value.length === results.value.length,
  set: (all) => results.value.forEach((r) => (r.selected = all)),
});

function sourceUuids() {
  return [props.object?.uuid, ...attributes.value.map((a) => a.uuid)].filter(
    Boolean,
  );
}

// Not through the stores: creating there marks the page as loading and makes
// the new object the one on display.
async function create(path, entity) {
  const response = await fetchWrapper.post(`${API}/${path}/`, entity);
  useEventsStore().markUnpublished(response.event_uuid);
  created.count += 1;
  return response;
}

function closed() {
  const { count, objects } = created;
  created = { count: 0, objects: [] };
  objects.forEach((object) => emit("object-created", { object }));
  if (count) emit("enriched");
}

async function open() {
  run += 1;
  pending.value = 0;
  answers.value = [];
  addErrors.value = [];
  chosenModules.value = [];
  chosenAttributes.value = attributes.value.map((a) => a.uuid);
  modulesError.value = null;
  try {
    modules.value = await fetchWrapper.get(`${API}/modules/?enabled=true`);
  } catch (error) {
    modules.value = [];
    modulesError.value = error;
  }
}

onMounted(() => {
  root.value.addEventListener("show.bs.modal", open);
  root.value.addEventListener("hidden.bs.modal", closed);
});
onBeforeUnmount(() => {
  run += 1;
  root.value?.removeEventListener("show.bs.modal", open);
  root.value?.removeEventListener("hidden.bs.modal", closed);
});

function ask(query) {
  if (query.object) {
    return fetchWrapper.post(`${API}/objects/${query.object.uuid}/enrich`, {
      module: query.module,
    });
  }
  return fetchWrapper.post(`${API}/modules/query`, query);
}

async function queryModules() {
  const current = (run += 1);
  const queue = [...queries.value];
  const sent = sourceUuids();
  answers.value = [];
  addErrors.value = [];
  pending.value = queue.length;

  async function work() {
    while (queue.length && current === run) {
      const query = queue.shift();
      let answer;
      try {
        answer = enrichmentHelper.readResponse(await ask(query), sent);
      } catch (error) {
        answer = { attributes: [], objects: [], error: String(error) };
      }
      if (current !== run) return;
      answers.value.push({ ...query, ...answer });
      pending.value -= 1;
    }
  }
  await Promise.all(Array.from({ length: PARALLEL }, work));
}

async function add() {
  adding.value = true;
  addErrors.value = [];
  const known = [...sourceUuids(), ...selected.value.map((r) => r.uuid)];
  let added = 0;

  // Takes each one off the list once created, so that after an error "Add"
  // only tries what is left.
  async function addAll(answer, kind, add) {
    for (const found of answer[kind].filter((r) => r.selected)) {
      try {
        await add(found, answer.object || answer.attribute);
        answer[kind] = answer[kind].filter((r) => r !== found);
        added += 1;
      } catch (error) {
        addErrors.value.push({ name: found.name || found.value, error });
      }
    }
  }
  for (const answer of answers.value) {
    await addAll(answer, "attributes", (found, source) =>
      create(
        "attributes",
        enrichmentHelper.toAttribute(found, source, props.object),
      ),
    );
    await addAll(answer, "objects", async (found, source) =>
      created.objects.push(
        await create(
          "objects",
          enrichmentHelper.toObject(found, source, known, props.object),
        ),
      ),
    );
  }
  adding.value = false;

  if (added) {
    useToastsStore().push(
      `Added ${added} enrichment${added === 1 ? "" : "s"} to the event.`,
      "success",
    );
  }
  if (!addErrors.value.length) props.modal?.hide();
}
</script>

<template>
  <div :id="id" ref="root" class="modal">
    <div class="modal-dialog modal-xl">
      <div class="modal-content">
        <div class="modal-header">
          <h5 class="modal-title">
            Enrich {{ object ? "Object" : "Attribute" }}
            {{ (object || attribute).uuid }}
          </h5>
          <button
            type="button"
            class="btn-close"
            data-bs-dismiss="modal"
            aria-label="Discard"
          ></button>
        </div>
        <div class="modal-body text-start">
          <div class="card m-2">
            <div class="card-header">
              {{ object ? "Object" : "Attribute" }}
              <span class="badge badge-pill bg-info">
                {{ object ? object.name : attribute.type }}
              </span>
              <UUID :uuid="(object || attribute).uuid" />
            </div>
            <div class="card-body table-responsive">
              <table class="table mb-0" data-test="sources">
                <thead>
                  <tr>
                    <th v-if="object" scope="col" style="width: 1%">
                      <input
                        v-model="allAttributes"
                        class="form-check-input"
                        type="checkbox"
                        aria-label="Enrich all attributes"
                      />
                    </th>
                    <th v-if="object" scope="col">relation</th>
                    <th scope="col">value</th>
                    <th scope="col">type</th>
                    <th scope="col">to_ids</th>
                    <th scope="col">disable_correlation</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="source in attributes" :key="source.uuid">
                    <td v-if="object">
                      <input
                        v-model="chosenAttributes"
                        class="form-check-input"
                        type="checkbox"
                        :value="source.uuid"
                        :aria-label="`Enrich ${source.value}`"
                      />
                    </td>
                    <td v-if="object">{{ source.object_relation }}</td>
                    <td class="text-break">{{ source.value }}</td>
                    <td>{{ source.type }}</td>
                    <td>{{ source.to_ids }}</td>
                    <td>{{ source.disable_correlation }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <h5>enabled modules</h5>
          <div v-if="modulesError" class="alert alert-danger">
            <ApiError :errors="modulesError" />
          </div>
          <div
            v-else-if="modules !== null && !applicable.length"
            class="alert alert-info"
          >
            No enabled module takes
            {{ object ? "any of this object's attributes" : attribute.type }}.
          </div>
          <table v-if="applicable.length" class="table" data-test="modules">
            <thead>
              <tr>
                <th scope="col">name</th>
                <th scope="col">description</th>
                <th scope="col">version</th>
                <th scope="col">
                  <div class="form-check float-end">
                    <input
                      v-model="allModules"
                      class="form-check-input"
                      type="checkbox"
                      aria-label="Query all modules"
                    />
                  </div>
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="module in applicable" :key="module.name">
                <td>{{ module.name }}</td>
                <td>{{ module.meta.description }}</td>
                <td>
                  <span class="badge badge-pill bg-info">
                    v{{ module.meta.version }}
                  </span>
                </td>
                <td>
                  <div class="form-check form-switch">
                    <input
                      v-model="chosenModules"
                      class="form-check-input"
                      type="checkbox"
                      :value="module.name"
                      :aria-label="`Query ${module.name}`"
                    />
                  </div>
                </td>
              </tr>
            </tbody>
          </table>

          <button
            type="button"
            class="btn btn-outline-primary"
            :disabled="!queries.length || pending > 0 || adding"
            @click="queryModules"
          >
            <span
              v-if="pending"
              class="spinner-border spinner-border-sm"
              role="status"
              aria-hidden="true"
            ></span>
            Query
          </button>
          <span v-if="pending" class="text-muted ms-2">
            {{ pending }} {{ pending === 1 ? "query" : "queries" }} left
          </span>

          <div class="text-start m-3" data-test="results">
            <div class="d-flex justify-content-between">
              <h4>preview enrichment results</h4>
              <div v-if="results.length" class="form-check fs-5">
                <label :for="`${id}_all`">Select All Enrichments</label>
                <input
                  :id="`${id}_all`"
                  v-model="allResults"
                  class="form-check-input"
                  type="checkbox"
                />
              </div>
            </div>
            <div v-if="!answers.length && !pending" class="alert alert-info">
              No enrichment results available.
            </div>
            <div v-for="(answer, index) in answers" :key="index" class="mb-3">
              <h5>
                {{ answer.module }}
                <small v-if="object" class="text-muted text-break">
                  {{ answer.attribute ? answer.attribute.value : object.name }}
                </small>
              </h5>
              <div v-if="answer.error" class="alert alert-warning">
                {{ answer.error }}
              </div>
              <div
                v-else-if="!answer.attributes.length && !answer.objects.length"
                class="alert alert-info"
              >
                No enrichment results available.
              </div>
              <div
                v-for="found in [...answer.attributes, ...answer.objects]"
                :key="found.uuid"
                class="card mt-2"
              >
                <div class="card-header">
                  {{ found.Attribute ? "Object" : "Attribute" }}
                  <span class="badge badge-pill bg-info">
                    {{ found.Attribute ? found.name : found.type }}
                  </span>
                  <div class="form-check float-end fs-4">
                    <input
                      v-model="found.selected"
                      class="form-check-input"
                      type="checkbox"
                      :aria-label="`Add ${found.name || found.value}`"
                    />
                  </div>
                </div>
                <div class="card-body table-responsive">
                  <div v-if="found.ObjectReference?.length">
                    <h6>references:</h6>
                    <div
                      v-for="reference in found.ObjectReference"
                      :key="reference.uuid"
                    >
                      <UUID :uuid="found.uuid" />
                      <FontAwesomeIcon :icon="faArrowRight" />
                      {{ reference.relationship_type }}
                      <FontAwesomeIcon :icon="faArrowRight" />
                      <UUID :uuid="reference.referenced_uuid" />
                    </div>
                  </div>
                  <div
                    v-if="enrichmentHelper.attachmentCount(found)"
                    class="text-muted small"
                  >
                    {{ enrichmentHelper.attachmentCount(found) }} attached
                    file(s) won't be added.
                  </div>
                  <table class="table">
                    <thead>
                      <tr>
                        <th scope="col">value</th>
                        <th scope="col">type</th>
                        <th scope="col">to_ids</th>
                        <th scope="col">disable_correlation</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr
                        v-for="row in found.Attribute || [found]"
                        :key="row.uuid"
                      >
                        <td class="text-break">{{ row.value }}</td>
                        <td>{{ row.type }}</td>
                        <td>{{ row.to_ids }}</td>
                        <td>{{ row.disable_correlation }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
            <div v-if="addErrors.length" class="alert alert-danger mt-3">
              <div v-for="(failed, index) in addErrors" :key="index">
                <strong>{{ failed.name }}</strong> wasn't added:
                <ApiError :errors="failed.error" />
              </div>
            </div>
          </div>
        </div>
        <div class="modal-footer">
          <button
            type="button"
            data-bs-dismiss="modal"
            class="btn btn-secondary"
          >
            Discard
          </button>
          <button
            type="submit"
            class="btn btn-outline-primary"
            :disabled="!selected.length || adding"
            @click="add"
          >
            <span
              v-if="adding"
              class="spinner-border spinner-border-sm"
              role="status"
              aria-hidden="true"
            ></span>
            <span v-else>Add</span>
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
