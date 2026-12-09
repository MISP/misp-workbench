<script setup>
import { ref } from "vue";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { faTriangleExclamation } from "@fortawesome/free-solid-svg-icons";
import { useServiceStatusStore } from "@/stores";

const serviceStatus = useServiceStatusStore();
const checking = ref(false);

async function retry() {
  checking.value = true;
  try {
    if (await serviceStatus.checkOpensearch()) window.location.reload();
  } finally {
    checking.value = false;
  }
}
</script>

<template>
  <div
    v-if="serviceStatus.opensearchDown"
    class="alert alert-danger d-flex align-items-center rounded-0 mb-0"
    role="alert"
  >
    <FontAwesomeIcon :icon="faTriangleExclamation" class="me-2" />
    <div class="flex-grow-1">
      <strong>Search backend unavailable.</strong>
      OpenSearch can't be reached, so events, attributes, objects and search
      results can't be loaded or saved. Ask an administrator to check the
      OpenSearch service. This message clears itself once it's back.
    </div>
    <button
      type="button"
      class="btn btn-sm btn-outline-danger ms-3"
      :disabled="checking"
      @click="retry"
    >
      {{ checking ? "Checking…" : "Retry" }}
    </button>
  </div>
</template>
