<script setup>
import { computed, ref, watch } from "vue";
import { storeToRefs } from "pinia";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { faTag, faXmark } from "@fortawesome/free-solid-svg-icons";
import Timestamp from "@/components/misc/Timestamp.vue";
import IndicatorGraph from "@/components/indicators/IndicatorGraph.vue";
import TagsSelect from "@/components/tags/TagsSelect.vue";
import { authHelper } from "@/helpers";
import {
  useAuthStore,
  useIndicatorsStore,
  useLocalWarninglistsStore,
  useToastsStore,
} from "@/stores";

// Everything an indicator carries: how its score was reached, where it comes
// from, its tags, sightings and the warninglists it hits.
const props = defineProps({ indicator: { type: Object, required: true } });
const emit = defineEmits(["updated"]);

// Tags on the value itself (local), apart from those its attributes and
// events give it; the indicator as last fetched after a change.
const { scopes } = storeToRefs(useAuthStore());
const canTag = computed(() =>
  authHelper.hasScope(scopes.value, "indicators:tag"),
);
const indicatorsStore = useIndicatorsStore();
const toastsStore = useToastsStore();
const current = ref(props.indicator);
watch(
  () => props.indicator,
  (indicator) => (current.value = indicator),
);
const localTags = computed(() => current.value.local_tags || []);
const derivedTags = computed(() =>
  (current.value.tags || []).filter((t) => !localTags.value.includes(t)),
);
const adding = ref(false);
const picked = ref([]);
// TagsSelect takes tag objects and emits names, again on every new array
// it is given: assigning only a change keeps that from looping.
function setPicked(names) {
  if (names.join("\n") !== picked.value.join("\n")) picked.value = names;
}
const pickedTags = computed(() =>
  picked.value.map((name) => ({ id: null, name, colour: "#6c757d" })),
);
const savingTags = ref(false);

async function changeTags(change) {
  savingTags.value = true;
  try {
    await change();
    current.value = await indicatorsStore.get(current.value.uuid);
    emit("updated", current.value);
    return true;
  } catch (error) {
    toastsStore.push(`${error}`, "danger");
    return false;
  } finally {
    savingTags.value = false;
  }
}

async function addTags() {
  if (!picked.value.length) return;
  const added = await changeTags(() =>
    indicatorsStore.addTags(current.value.uuid, picked.value),
  );
  if (added) {
    picked.value = [];
    adding.value = false;
  }
}

function removeTag(tag) {
  changeTags(() => indicatorsStore.removeTags(current.value.uuid, [tag]));
}

// Your organisation's lists it is on (others' lists are never told).
const localListsStore = useLocalWarninglistsStore();
const { byId: localLists } = storeToRefs(localListsStore);
const yourLists = ref([]);
// Its graph (attributes, objects, events) is fetched only when asked for.
const showGraph = ref(false);
watch(
  () => props.indicator.uuid,
  async (uuid) => {
    showGraph.value = false;
    yourLists.value = [];
    try {
      await localListsStore.ensureLoaded();
      yourLists.value = (await localListsStore.hits([uuid]))[uuid] || [];
    } catch {
      yourLists.value = [];
    }
  },
  { immediate: true },
);

function sourceLabel(source) {
  return source.type === "feed" || source.type === "server"
    ? `${source.type}: ${source.name}`
    : source.name || source.type;
}
</script>

<template>
  <dl class="row small mb-0 mx-0">
    <template v-if="indicator.score !== null">
      <dt class="col-sm-2">score</dt>
      <dd class="col-sm-10">
        <strong>{{ indicator.score }}</strong> / 100
        <ul class="list-unstyled mb-0">
          <li
            v-for="component in indicator.score_breakdown"
            :key="component.factor"
          >
            <span
              class="font-monospace d-inline-block text-end me-2"
              style="min-width: 3em"
              >{{
                component.points > 0 && component.factor !== "base" ? "+" : ""
              }}{{ component.points }}</span
            >{{ component.factor }}
            <span class="text-muted">— {{ component.detail }}</span>
          </li>
        </ul>
      </dd>
    </template>
    <dt class="col-sm-2">attributes</dt>
    <dd class="col-sm-10">
      {{ indicator.attribute_count }} ({{ indicator.ids_attribute_count }} for
      IDS) ·
      {{ indicator.categories.join(", ") || "no category" }}
    </dd>
    <dt class="col-sm-2">organisations</dt>
    <dd class="col-sm-10">
      <span
        v-for="org in indicator.organisations"
        :key="`${org.id}-${org.name}`"
        class="me-2"
        >{{ org.name }} ({{ org.event_count }})</span
      >
    </dd>
    <dt class="col-sm-2">sources</dt>
    <dd class="col-sm-10">
      <span
        v-for="source in indicator.sources"
        :key="`${source.type}-${source.id}-${source.name}`"
        class="me-2"
        >{{ sourceLabel(source) }} ({{ source.event_count }})</span
      >
    </dd>
    <dt class="col-sm-2">sightings</dt>
    <dd class="col-sm-10">
      <span class="text-success">+{{ indicator.sightings.positive }}</span>
      <span class="text-danger ms-2"
        >fp {{ indicator.sightings.false_positive }}</span
      >
      <span class="text-muted ms-2"
        >expired {{ indicator.sightings.expiration }}</span
      >
      <span v-if="indicator.sightings.last_at" class="text-muted ms-2"
        >· last <Timestamp :timestamp="indicator.sightings.last_at"
      /></span>
    </dd>
    <template v-if="indicator.warninglist_hits.length">
      <dt class="col-sm-2">warninglists</dt>
      <dd class="col-sm-10">
        <span
          v-for="hit in indicator.warninglist_hits"
          :key="hit"
          class="badge text-bg-warning me-1 text-wrap text-start"
          >{{ hit }}</span
        >
      </dd>
    </template>
    <template v-if="yourLists.length">
      <dt class="col-sm-2">your lists</dt>
      <dd class="col-sm-10">
        <RouterLink
          v-for="id in yourLists"
          :key="id"
          :to="`/settings/warninglists/local/${id}`"
          class="badge text-bg-warning text-decoration-none me-1"
          @click.stop
          >{{ localLists[id]?.name || `list ${id}` }}</RouterLink
        >
      </dd>
    </template>
    <template v-if="(indicator.validation_issues || []).length">
      <dt class="col-sm-2">validation</dt>
      <dd class="col-sm-10">
        <span
          v-for="issue in indicator.validation_issues"
          :key="issue"
          class="badge text-bg-danger me-1"
          >{{ issue }}</span
        >
      </dd>
    </template>
    <template v-if="indicator.review">
      <dt class="col-sm-2">review</dt>
      <dd class="col-sm-10">
        {{ indicator.review.status }}
        <template v-if="indicator.review.until">
          until <Timestamp :timestamp="indicator.review.until" />
        </template>
        <span class="text-muted">
          · <Timestamp :timestamp="indicator.review.at"
        /></span>
      </dd>
    </template>
    <dt class="col-sm-2">tags</dt>
    <dd class="col-sm-10" @click.stop>
      <span
        v-for="tag in localTags"
        :key="`local-${tag}`"
        class="badge text-bg-primary me-1 text-truncate mw-100"
        title="Local tag: on the value itself, kept through rebuilds"
        ><FontAwesomeIcon :icon="faTag" class="me-1" />{{ tag
        }}<button
          v-if="canTag"
          type="button"
          class="btn btn-link btn-sm p-0 ms-1 text-reset align-baseline"
          :aria-label="`Remove the local tag ${tag}`"
          :title="`Remove ${tag}`"
          :disabled="savingTags"
          @click="removeTag(tag)"
        >
          <FontAwesomeIcon :icon="faXmark" /></button
      ></span>
      <span
        v-for="tag in derivedTags"
        :key="tag"
        class="badge text-bg-light border me-1 text-truncate mw-100"
        >{{ tag }}</span
      >
      <button
        v-if="canTag && !adding"
        type="button"
        class="btn btn-outline-primary btn-sm py-0"
        title="Tag the value itself, whichever sources report it"
        @click="adding = true"
      >
        + tag
      </button>
      <div v-if="adding" class="d-flex gap-2 align-items-start mt-2">
        <div class="flex-grow-1">
          <TagsSelect
            modelClass="indicator"
            :persist="false"
            :selectedTags="pickedTags"
            @update:selectedTags="setPicked"
          />
        </div>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="!picked.length || savingTags"
          @click="addTags"
        >
          Add
        </button>
        <button
          type="button"
          class="btn btn-outline-secondary btn-sm"
          @click="((adding = false), (picked = []))"
        >
          Cancel
        </button>
      </div>
      <div v-if="adding" class="form-text">
        Local tags are on the value: they survive rebuilds, reach any source
        that reports it later, and stay off its attributes and events. TLP tags
        come from the sources.
      </div>
    </dd>
    <dt class="col-sm-2">events</dt>
    <dd class="col-sm-10">
      <RouterLink
        v-for="eventUuid in indicator.events"
        :key="eventUuid"
        :to="`/events/${eventUuid}`"
        class="font-monospace me-2"
        @click.stop
        >{{ eventUuid.slice(0, 8) }}</RouterLink
      >
      <span
        v-if="indicator.event_count > indicator.events.length"
        class="text-muted"
        >and {{ indicator.event_count - indicator.events.length }} more</span
      >
    </dd>
    <dt class="col-sm-2">graph</dt>
    <dd class="col-sm-10" @click.stop>
      <button
        type="button"
        class="btn btn-link btn-sm p-0"
        :aria-expanded="showGraph"
        @click="showGraph = !showGraph"
      >
        {{
          showGraph
            ? "Hide graph"
            : "Show the attributes, objects and events it is derived from"
        }}
      </button>
      <IndicatorGraph
        v-if="showGraph"
        class="mt-2"
        :indicator-uuid="indicator.uuid"
      />
    </dd>
    <dt class="col-sm-2">uuid</dt>
    <dd class="col-sm-10 font-monospace">{{ indicator.uuid }}</dd>
  </dl>
</template>
