<script setup>
import { computed } from "vue";
import { storeToRefs } from "pinia";
import { useAuthStore } from "@/stores";

const authStore = useAuthStore();
const { scopes } = storeToRefs(authStore);

// Only a full admin acts outside their own organisation.
const canCreate = computed(() => scopes.value.includes("*"));
</script>

<style></style>
<template>
  <div v-if="canCreate" class="d-flex justify-content-center mx-auto">
    <RouterLink to="/organisations/add" class="nav-item nav-link"
      ><button type="button" class="btn btn-outline-primary">
        Add Organisation
      </button></RouterLink
    >
  </div>
</template>
