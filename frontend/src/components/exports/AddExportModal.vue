<script setup>
import ExportForm from "@/components/exports/ExportForm.vue";

// Explore's "Save as export…": the export form, on the query as it stands.
defineProps({
  initialQuery: { type: String, default: "" },
  initialIndexTarget: { type: String, default: "attributes" },
});

const emit = defineEmits(["created", "close"]);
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
  width: 880px;
  max-width: calc(100% - 2rem);
  max-height: calc(100vh - 4rem);
  display: flex;
  flex-direction: column;
}
.modal-card > .card {
  max-height: 100%;
  display: flex;
  flex-direction: column;
}
.modal-card .card-body {
  overflow-y: auto;
}
</style>

<template>
  <div class="modal-backdrop" @click.self="emit('close')">
    <div
      class="modal-card"
      role="dialog"
      aria-modal="true"
      aria-labelledby="modal-export-title"
    >
      <div class="card">
        <div
          class="card-header d-flex justify-content-between align-items-center"
        >
          <strong id="modal-export-title">New Export</strong>
          <button
            type="button"
            class="btn-close"
            aria-label="Close"
            @click="emit('close')"
          />
        </div>
        <div class="card-body">
          <ExportForm
            id-prefix="modal-export"
            :initial-query="initialQuery"
            :initial-index-target="initialIndexTarget"
            @saved="emit('created', $event)"
            @cancel="emit('close')"
          />
        </div>
      </div>
    </div>
  </div>
</template>
