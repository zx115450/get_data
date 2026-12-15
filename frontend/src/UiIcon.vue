<script setup lang="ts">
withDefaults(defineProps<{
  name: 'brand' | 'file' | 'folder' | 'plus' | 'list' | 'arrow' | 'check' | 'download' | 'logout' | 'lock' | 'note' | 'chat' | 'send'
  size?: number
}>(), { size: 18 })
</script>

<template>
  <svg class="ui-icon" :width="size" :height="size" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
    <template v-if="name === 'brand'">
      <rect x="4" y="3.5" width="16" height="17" rx="2.5" />
      <path d="M4 9h16m-11.5 5h3m-3 3.5h7" />
    </template>
    <template v-else-if="name === 'file'">
      <path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9Zm0 0v6h6M8 13h8m-8 4h5" />
    </template>
    <path v-else-if="name === 'folder'" d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" />
    <path v-else-if="name === 'plus'" d="M12 5v14M5 12h14" />
    <path v-else-if="name === 'list'" d="M9 5h11M9 12h11M9 19h11M4 5h.01M4 12h.01M4 19h.01" />
    <path v-else-if="name === 'arrow'" d="m9 6 6 6-6 6" />
    <path v-else-if="name === 'check'" d="m5 12 4 4L19 6" />
    <path v-else-if="name === 'chat'" d="M20 12a7 7 0 0 1-7 7H8l-5 3 1.4-5A7.5 7.5 0 0 1 3 12V9a6 6 0 0 1 6-6h5a6 6 0 0 1 6 6Zm-12-3h7m-7 4h4" />
    <path v-else-if="name === 'send'" d="m4 12 15-8-4.5 16L11 13Zm7 1 8-9" />
    <path v-else-if="name === 'download'" d="M12 3v12m-4-4 4 4 4-4M5 16v3a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3" />
    <path v-else-if="name === 'logout'" d="M11 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5m-1-8h10m-4-4 4 4-4 4" />
    <template v-else-if="name === 'lock'">
      <rect x="5" y="10" width="14" height="11" rx="2" />
      <path d="M8 10V7a4 4 0 0 1 8 0v3m-4 4.5v2" />
    </template>
    <path v-else-if="name === 'note'" d="M7 4h10a2 2 0 0 1 2 2v9l-5 5H7a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Zm7 16v-5h5M9 9h6m-6 4h3" />
  </svg>
</template>
