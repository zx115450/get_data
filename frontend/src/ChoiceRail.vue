<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { ChoiceRailModel, RailOption } from './choiceRail'

const props = defineProps<{ model: ChoiceRailModel; cursor: number }>()
const emit = defineEmits<{ 'update:cursor': [number]; confirm: [id: string] }>()

const root = ref<HTMLElement>()
const optionEls = ref<HTMLElement[]>([])
const enabled = computed(() => props.model.options.filter(item => !item.disabled))
const activeOption = computed(() => props.model.options[props.cursor])

watch(() => props.model.id, () => {
  const prefer = props.model.options.findIndex(item => item.recommend && !item.disabled)
  const first = props.model.options.findIndex(item => !item.disabled)
  emit('update:cursor', prefer >= 0 ? prefer : Math.max(0, first))
  void nextTick(() => root.value?.focus({ preventScroll: true }))
}, { immediate: true })

watch(() => props.cursor, async (index) => {
  await nextTick()
  optionEls.value[index]?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
})

function setOptionEl(el: Element | null, index: number) {
  if (el instanceof HTMLElement) optionEls.value[index] = el
}

function preview(option: RailOption, index: number) {
  if (props.model.disabled || option.disabled || props.cursor === index) return
  emit('update:cursor', index)
}

function select(option: RailOption, index: number) {
  if (props.model.disabled || option.disabled) return
  emit('update:cursor', index)
  emit('confirm', option.id)
}

function adoptActive(event?: Event) {
  event?.preventDefault()
  event?.stopPropagation()
  if (props.model.disabled) return
  const option = props.model.options[props.cursor]
  if (option && !option.disabled) emit('confirm', option.id)
}

function move(delta: number) {
  const list = enabled.value
  if (!list.length) return
  const current = props.model.options[props.cursor]
  const at = Math.max(0, list.findIndex(item => item.id === current?.id))
  const next = list[(at + delta + list.length) % list.length]
  emit('update:cursor', props.model.options.findIndex(item => item.id === next.id))
}

function jumpTo(index: number) {
  const option = props.model.options[index]
  if (!option || option.disabled || props.model.disabled) return false
  emit('update:cursor', index)
  return true
}

function onKey(event: KeyboardEvent) {
  if (props.model.disabled || event.isComposing) return
  if (event.key === 'ArrowDown' || event.key === 'ArrowRight') {
    event.preventDefault()
    move(1)
  } else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') {
    event.preventDefault()
    move(-1)
  } else if (event.key === 'Enter' || event.key === 'NumpadEnter' || event.key === ' ') {
    event.preventDefault()
    const option = props.model.options[props.cursor]
    if (option && !option.disabled) emit('confirm', option.id)
  } else if (/^[1-9]$/.test(event.key)) {
    const index = Number(event.key) - 1
    if (jumpTo(index)) {
      event.preventDefault()
      const option = props.model.options[index]
      if (option && !option.disabled) emit('confirm', option.id)
    }
  }
}

defineExpose({ move, focus: () => root.value?.focus({ preventScroll: true }) })
</script>

<template>
  <div ref="root" class="choice-rail" tabindex="0" role="listbox"
    :aria-label="model.question"
    :aria-activedescendant="activeOption ? `rail-opt-${model.id}-${activeOption.id}` : undefined"
    :aria-disabled="model.disabled || undefined"
    @keydown="onKey">
    <div class="rail-copy">
      <p class="rail-question">{{ model.question }}</p>
      <p v-if="model.hint" class="rail-hint muted">{{ model.hint }}</p>
    </div>
    <div class="rail-options">
      <button
        v-for="(option, index) in model.options"
        :id="`rail-opt-${model.id}-${option.id}`"
        :key="option.id"
        :ref="el => setOptionEl(el as Element | null, index)"
        type="button"
        class="rail-option"
        role="option"
        :aria-selected="cursor === index"
        :disabled="model.disabled || option.disabled"
        :class="{ active: cursor === index, recommend: option.recommend && !option.disabled }"
        @mouseenter="preview(option, index)"
        @focus="preview(option, index)"
        @click="select(option, index)"
      >
        <span class="rail-index" aria-hidden="true">{{ index + 1 }}</span>
        <span class="rail-label">
          <span class="rail-title-row">
            <strong>{{ option.label }}</strong>
            <span v-if="option.recommend && !option.disabled" class="rail-badge">推荐</span>
          </span>
          <small v-if="option.hint">{{ option.hint }}</small>
        </span>
        <span class="rail-action" aria-hidden="true">{{ cursor === index ? '↵' : '' }}</span>
      </button>
    </div>
    <div class="rail-foot">
      <p class="rail-keys muted">
        <kbd>↑</kbd><kbd>↓</kbd> 切换 · <kbd>1</kbd>–<kbd>{{ Math.min(9, model.options.length) }}</kbd> 直达 ·
        <kbd>Enter</kbd> 确认
      </p>
      <button type="button" class="rail-adopt" :disabled="model.disabled || !activeOption || activeOption.disabled"
        @click="adoptActive">
        {{ model.actionLabel || '采用' }}「{{ activeOption?.label || '当前项' }}」
      </button>
    </div>
  </div>
</template>

<style scoped>
.choice-rail {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-height: 0;
  height: 100%;
  padding: 8px 12px 8px;
  outline: none;
  background: linear-gradient(180deg, color-mix(in srgb, var(--accent-soft) 42%, #fff), #fff);
  border-top: 1px solid color-mix(in srgb, var(--border) 80%, var(--accent-border));
  animation: rail-in .22s var(--ease, ease) both;
}
.choice-rail:focus-visible {
  box-shadow: inset 0 0 0 2px color-mix(in srgb, var(--accent) 35%, transparent);
}
.rail-copy { flex: none; display: grid; gap: 1px; min-width: 0; }
.rail-question {
  margin: 0;
  color: #243447;
  font-size: .84rem;
  font-weight: 650;
  line-height: 1.3;
}
.rail-hint { margin: 0; font-size: .72rem; }
.rail-options {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  flex-wrap: nowrap;
  gap: 4px;
  min-width: 0;
  overflow-x: hidden;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 2px;
  scroll-behavior: smooth;
}
.rail-options::-webkit-scrollbar { width: 6px; }
.rail-options::-webkit-scrollbar-thumb {
  background: color-mix(in srgb, var(--control-border) 80%, transparent);
  border-radius: 999px;
}
.rail-option {
  flex: none;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  gap: 6px;
  align-items: center;
  width: 100%;
  max-width: 100%;
  padding: 6px 8px 6px 6px;
  border: 1px solid color-mix(in srgb, var(--border) 80%, transparent);
  border-radius: 8px;
  background: color-mix(in srgb, var(--subtle) 55%, #fff);
  color: #314456;
  text-align: left;
  cursor: pointer;
  transition:
    background .14s ease,
    border-color .14s ease,
    color .14s ease,
    box-shadow .16s ease,
    transform .12s ease;
}
.rail-option:hover:not(:disabled):not(.active) {
  border-color: color-mix(in srgb, var(--accent-border) 85%, transparent);
  background: #f4f8ff;
  transform: translateX(1px);
}
.rail-option.active,
.rail-option[aria-selected='true'] {
  border-color: color-mix(in srgb, var(--accent) 55%, transparent);
  background: linear-gradient(100deg, color-mix(in srgb, var(--accent-soft) 92%, #fff), #fff);
  color: var(--accent-strong);
  box-shadow:
    0 0 0 1px color-mix(in srgb, var(--accent) 16%, transparent),
    0 4px 10px color-mix(in srgb, var(--accent) 10%, transparent);
  transform: translateX(1px);
}
.rail-option.recommend:not(.active):not(:disabled) {
  border-color: color-mix(in srgb, var(--accent-border) 75%, transparent);
}
.rail-option:active:not(:disabled) {
  transform: translateX(1px) scale(.995);
}
.rail-option:disabled {
  opacity: .45;
  cursor: not-allowed;
  transform: none;
}
.rail-index {
  width: 1.2rem;
  height: 1.2rem;
  border-radius: 999px;
  display: grid;
  place-items: center;
  background: color-mix(in srgb, var(--accent-soft) 90%, #dfe9ff);
  color: #2f5fbf;
  font-size: .68rem;
  font-weight: 700;
  transition: background .14s ease, color .14s ease, transform .14s ease;
}
.rail-option.active .rail-index {
  background: var(--accent-strong);
  color: #fff;
  transform: scale(1.04);
}
.rail-label {
  display: grid;
  gap: 1px;
  min-width: 0;
}
.rail-title-row {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}
.rail-label strong {
  min-width: 0;
  font-size: .8rem;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rail-badge {
  flex: none;
  padding: 0 5px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent) 12%, #fff);
  border: 1px solid color-mix(in srgb, var(--accent-border) 80%, transparent);
  color: var(--accent-strong);
  font-size: .64rem;
  font-weight: 650;
  line-height: 1.35;
}
.rail-label small {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 1;
  overflow: hidden;
  color: #6a7c90;
  font-size: .68rem;
  line-height: 1.3;
}
.rail-option.active .rail-label small {
  color: color-mix(in srgb, var(--accent-strong) 70%, #6a7c90);
}
.rail-action {
  min-width: 1rem;
  color: color-mix(in srgb, var(--accent-strong) 75%, #6a7c90);
  font-size: .8rem;
  font-weight: 650;
  text-align: right;
  opacity: 0;
  transition: opacity .14s ease;
}
.rail-option.active .rail-action { opacity: 1; }
.rail-foot {
  flex: none;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding-top: 2px;
  border-top: 1px solid color-mix(in srgb, var(--border) 70%, transparent);
}
.rail-keys {
  margin: 0;
  font-size: .68rem;
  letter-spacing: .01em;
}
.rail-adopt {
  margin: 0;
  padding: 5px 10px;
  border: 1px solid color-mix(in srgb, var(--accent) 45%, transparent);
  border-radius: 7px;
  background: var(--accent-strong);
  color: #fff;
  font-size: .76rem;
  font-weight: 650;
  cursor: pointer;
}
.rail-adopt:hover:not(:disabled) {
  filter: brightness(1.05);
}
.rail-adopt:disabled {
  opacity: .45;
  cursor: not-allowed;
}
.rail-keys kbd {
  display: inline-block;
  min-width: 1rem;
  padding: 0 3px;
  border: 1px solid var(--border);
  border-radius: 3px;
  background: #fff;
  font-size: .64rem;
  line-height: 1.35;
  text-align: center;
  box-shadow: 0 1px 0 color-mix(in srgb, var(--border) 80%, transparent);
}
@keyframes rail-in {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: none; }
}
@media (prefers-reduced-motion: reduce) {
  .choice-rail,
  .rail-option,
  .rail-index,
  .rail-action { animation: none; transition: none; }
  .rail-options { scroll-behavior: auto; }
  .rail-option:hover:not(:disabled),
  .rail-option.active { transform: none; }
}
@media (max-width: 600px) {
  .rail-label strong { white-space: normal; }
  .rail-label small { -webkit-line-clamp: 2; }
  .rail-action { display: none; }
  .rail-foot { flex-direction: column; align-items: stretch; }
  .rail-adopt { width: 100%; }
}
</style>
