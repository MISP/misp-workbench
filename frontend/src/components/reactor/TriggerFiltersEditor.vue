<script setup>
import { ref, reactive, watch } from "vue";
import { useAlertReceiversStore } from "@/stores";
import TagsSelect from "@/components/tags/TagsSelect.vue";
import OrganisationsMultiSelect from "@/components/organisations/OrganisationsMultiSelect.vue";
import AttributeTypeMultiSelect from "@/components/enums/AttributeTypeMultiSelect.vue";
import ObjectTemplateMultiSelect from "@/components/enums/ObjectTemplateMultiSelect.vue";

const props = defineProps({
  modelValue: { type: [Object, null], default: () => ({}) },
  modelClass: { type: String, default: "event" },
  resourceType: { type: String, default: "event" },
});
const emit = defineEmits(["update:modelValue"]);

const mode = ref("basic");

const basic = reactive({
  tags: { enabled: false, tags: [] },
  orgs: { enabled: false, orgs: [] },
  types: { enabled: false, types: [] },
  templates: { enabled: false, templates: [] },
  // alert_webhook triggers
  receivers: { enabled: false, receivers: [] },
  presets: { enabled: false, presets: [] },
  sightingTypes: { enabled: false, types: [] },
  onlyKnown: false,
});

const isAlert = props.resourceType === "alert_webhook";
const SIGHTING_TYPES = ["positive", "false-positive", "expiration"];
const receiversStore = useAlertReceiversStore();
if (isAlert) {
  receiversStore.getAll();
  receiversStore.getPresets().catch(() => {});
}

const advancedJson = ref("");
const jsonError = ref(null);

const existing = props.modelValue ?? {};
if (Array.isArray(existing.tags) && existing.tags.length) {
  basic.tags.enabled = true;
  basic.tags.tags = [...existing.tags];
}
if (Array.isArray(existing.orgs) && existing.orgs.length) {
  basic.orgs.enabled = true;
  basic.orgs.orgs = [...existing.orgs];
}
if (Array.isArray(existing.types) && existing.types.length) {
  basic.types.enabled = true;
  basic.types.types = [...existing.types];
}
if (Array.isArray(existing.templates) && existing.templates.length) {
  basic.templates.enabled = true;
  basic.templates.templates = [...existing.templates];
}
if (Array.isArray(existing.receivers) && existing.receivers.length) {
  basic.receivers.enabled = true;
  basic.receivers.receivers = [...existing.receivers];
}
if (Array.isArray(existing.presets) && existing.presets.length) {
  basic.presets.enabled = true;
  basic.presets.presets = [...existing.presets];
}
if (Array.isArray(existing.sighting_types) && existing.sighting_types.length) {
  basic.sightingTypes.enabled = true;
  basic.sightingTypes.types = [...existing.sighting_types];
}
basic.onlyKnown = Boolean(existing.only_known);
if (Object.keys(existing).length) {
  advancedJson.value = JSON.stringify(existing, null, 2);
}

watch(
  [mode, basic, advancedJson],
  () => {
    let rules = {};

    if (mode.value === "basic" && isAlert) {
      if (basic.receivers.enabled && basic.receivers.receivers.length > 0) {
        rules.receivers = basic.receivers.receivers;
      }
      if (basic.presets.enabled && basic.presets.presets.length > 0) {
        rules.presets = basic.presets.presets;
      }
      if (basic.sightingTypes.enabled && basic.sightingTypes.types.length > 0) {
        rules.sighting_types = basic.sightingTypes.types;
      }
      if (basic.onlyKnown) rules.only_known = true;
      jsonError.value = null;
    } else if (mode.value === "basic") {
      if (basic.tags.enabled && basic.tags.tags.length > 0) {
        rules.tags = basic.tags.tags;
      }
      if (basic.orgs.enabled && basic.orgs.orgs.length > 0) {
        rules.orgs = basic.orgs.orgs;
      }
      if (
        props.resourceType === "attribute" &&
        basic.types.enabled &&
        basic.types.types.length > 0
      ) {
        rules.types = basic.types.types;
      }
      if (
        props.resourceType === "object" &&
        basic.templates.enabled &&
        basic.templates.templates.length > 0
      ) {
        rules.templates = basic.templates.templates;
      }
      jsonError.value = null;
    } else {
      try {
        rules = advancedJson.value ? JSON.parse(advancedJson.value) : {};
        jsonError.value = null;
      } catch (e) {
        jsonError.value = e.message;
        return;
      }
    }
    emit("update:modelValue", rules);
  },
  { deep: true },
);
</script>

<template>
  <div>
    <div class="mb-3">
      <div class="form-check form-check-inline">
        <input
          class="form-check-input"
          type="radio"
          :name="`filterMode-${$.uid}`"
          value="basic"
          v-model="mode"
          :id="`filterBasic-${$.uid}`"
        />
        <label class="form-check-label" :for="`filterBasic-${$.uid}`">
          Basic
        </label>
      </div>
      <div class="form-check form-check-inline">
        <input
          class="form-check-input"
          type="radio"
          :name="`filterMode-${$.uid}`"
          value="advanced"
          v-model="mode"
          :id="`filterAdvanced-${$.uid}`"
        />
        <label class="form-check-label" :for="`filterAdvanced-${$.uid}`">
          Advanced (JSON)
        </label>
      </div>
    </div>

    <div v-if="mode === 'basic' && isAlert" class="border rounded p-3">
      <div class="form-check mb-3">
        <input
          class="form-check-input"
          type="checkbox"
          v-model="basic.receivers.enabled"
          :id="`filterReceivers-${$.uid}`"
        />
        <label class="form-check-label" :for="`filterReceivers-${$.uid}`">
          Only fire for specific webhooks
        </label>
        <div v-if="basic.receivers.enabled" class="mt-2">
          <div
            v-for="r in receiversStore.receivers"
            :key="r.id"
            class="form-check"
          >
            <input
              class="form-check-input"
              type="checkbox"
              :value="r.id"
              v-model="basic.receivers.receivers"
              :id="`filterReceiver-${$.uid}-${r.id}`"
            />
            <label
              class="form-check-label"
              :for="`filterReceiver-${$.uid}-${r.id}`"
            >
              {{ r.name }}
              <span class="text-muted small">({{ r.preset }})</span>
            </label>
          </div>
          <div v-if="!receiversStore.receivers.length" class="text-muted small">
            No webhook yet.
          </div>
        </div>
      </div>

      <div class="form-check mb-3">
        <input
          class="form-check-input"
          type="checkbox"
          v-model="basic.presets.enabled"
          :id="`filterPresets-${$.uid}`"
        />
        <label class="form-check-label" :for="`filterPresets-${$.uid}`">
          Only fire for webhooks of specific senders
        </label>
        <div v-if="basic.presets.enabled" class="mt-2">
          <div
            v-for="p in receiversStore.presets"
            :key="p.preset"
            class="form-check form-check-inline"
          >
            <input
              class="form-check-input"
              type="checkbox"
              :value="p.preset"
              v-model="basic.presets.presets"
              :id="`filterPreset-${$.uid}-${p.preset}`"
            />
            <label
              class="form-check-label"
              :for="`filterPreset-${$.uid}-${p.preset}`"
            >
              {{ p.name }}
            </label>
          </div>
        </div>
      </div>

      <div class="form-check mb-3">
        <input
          class="form-check-input"
          type="checkbox"
          v-model="basic.sightingTypes.enabled"
          :id="`filterSightingTypes-${$.uid}`"
        />
        <label class="form-check-label" :for="`filterSightingTypes-${$.uid}`">
          Only fire for specific sighting types
        </label>
        <div v-if="basic.sightingTypes.enabled" class="mt-2">
          <div
            v-for="t in SIGHTING_TYPES"
            :key="t"
            class="form-check form-check-inline"
          >
            <input
              class="form-check-input"
              type="checkbox"
              :value="t"
              v-model="basic.sightingTypes.types"
              :id="`filterSightingType-${$.uid}-${t}`"
            />
            <label
              class="form-check-label"
              :for="`filterSightingType-${$.uid}-${t}`"
            >
              {{ t }}
            </label>
          </div>
        </div>
      </div>

      <div class="form-check mb-0">
        <input
          class="form-check-input"
          type="checkbox"
          v-model="basic.onlyKnown"
          :id="`filterOnlyKnown-${$.uid}`"
        />
        <label class="form-check-label" :for="`filterOnlyKnown-${$.uid}`">
          Only fire when at least one value is known
        </label>
      </div>
    </div>

    <div v-else-if="mode === 'basic'" class="border rounded p-3">
      <div class="form-check mb-3">
        <input
          class="form-check-input"
          type="checkbox"
          v-model="basic.tags.enabled"
          :id="`filterTags-${$.uid}`"
        />
        <label class="form-check-label" :for="`filterTags-${$.uid}`">
          Only fire when matching specific tags
        </label>
        <div class="row g-2 mt-2" v-if="basic.tags.enabled">
          <TagsSelect
            :modelClass="modelClass"
            :model="basic.tags.tags"
            :persist="false"
            @update:selectedTags="basic.tags.tags = $event"
          />
        </div>
      </div>

      <div class="form-check mb-3">
        <input
          class="form-check-input"
          type="checkbox"
          v-model="basic.orgs.enabled"
          :id="`filterOrgs-${$.uid}`"
        />
        <label class="form-check-label" :for="`filterOrgs-${$.uid}`">
          Only fire for specific organisations
        </label>
        <div class="row g-2 mt-2" v-if="basic.orgs.enabled">
          <OrganisationsMultiSelect
            :selectedOrgs="basic.orgs.orgs"
            @update:selectedOrgs="basic.orgs.orgs = $event"
          />
        </div>
      </div>

      <div v-if="resourceType === 'attribute'" class="form-check mb-0">
        <input
          class="form-check-input"
          type="checkbox"
          v-model="basic.types.enabled"
          :id="`filterTypes-${$.uid}`"
        />
        <label class="form-check-label" :for="`filterTypes-${$.uid}`">
          Only fire for specific attribute types
        </label>
        <div class="row g-2 mt-2" v-if="basic.types.enabled">
          <AttributeTypeMultiSelect
            :selected="basic.types.types"
            @update:selected="basic.types.types = $event"
          />
        </div>
      </div>

      <div v-if="resourceType === 'object'" class="form-check mb-0">
        <input
          class="form-check-input"
          type="checkbox"
          v-model="basic.templates.enabled"
          :id="`filterTemplates-${$.uid}`"
        />
        <label class="form-check-label" :for="`filterTemplates-${$.uid}`">
          Only fire for specific object templates
        </label>
        <div class="row g-2 mt-2" v-if="basic.templates.enabled">
          <ObjectTemplateMultiSelect
            :selected="basic.templates.templates"
            @update:selected="basic.templates.templates = $event"
          />
        </div>
      </div>
    </div>

    <div v-else>
      <textarea
        class="form-control font-monospace small"
        rows="6"
        v-model="advancedJson"
        spellcheck="false"
        placeholder='{"tags": ["tlp:red"], "orgs": ["CIRCL"]}'
      />
      <div v-if="jsonError" class="text-danger small mt-1">
        Invalid JSON: {{ jsonError }}
      </div>
      <div v-if="isAlert" class="alert alert-info small mt-2 mb-0">
        Supported keys: <code>receivers</code> (array of webhook ids),
        <code>presets</code> (array of presets: <code>splunk</code>,
        <code>elastic</code>, <code>graylog</code>, <code>wazuh</code>,
        <code>sentinel</code>, <code>generic</code>),
        <code>sighting_types</code> (array of <code>positive</code>,
        <code>false-positive</code>, <code>expiration</code>),
        <code>only_known</code> (<code>true</code> to fire only when a value is
        known).
      </div>
      <div v-else class="alert alert-info small mt-2 mb-0">
        Supported keys:
        <code>tags</code> (array of tag names), <code>orgs</code> (array of
        organisation names)<span v-if="resourceType === 'attribute'"
          >, <code>types</code> (array of attribute types)</span
        ><span v-if="resourceType === 'object'"
          >, <code>templates</code> (array of object template names)</span
        >.
      </div>
    </div>
  </div>
</template>
