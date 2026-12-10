<script setup>
import { computed } from "vue";
import { router } from "@/router";
import ExportForm from "@/components/exports/ExportForm.vue";

// With an id, the page edits that export instead of creating one.
const props = defineProps({
  id: { type: String, default: null },
});
const isEdit = computed(() => props.id !== null);

function done() {
  router.push("/exports");
}
</script>

<template>
  <div class="card mx-auto" style="max-width: 880px">
    <div class="card-header border-bottom">
      <h4 class="mb-0">{{ isEdit ? "Edit Export" : "New Export" }}</h4>
    </div>
    <div class="card-body">
      <ExportForm :id="id" @saved="done" @cancel="done" />
    </div>
  </div>
</template>
