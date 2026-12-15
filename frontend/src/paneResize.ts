import { onUnmounted, ref, type Ref } from 'vue'

type AxisOptions = {
  key: string
  min: number
  max: number
  /** When true, dragging toward the positive axis shrinks the pane. */
  invert?: boolean
}

type WidthOptions = AxisOptions & { defaultWidth: number }
type HeightOptions = AxisOptions & { defaultHeight: number }

function clamp(value: number, min: number, max: number) {
  return Math.min(max, Math.max(min, value))
}

function readStored(key: string, fallback: number, min: number, max: number) {
  try {
    const raw = localStorage.getItem(key)
    if (raw == null) return fallback
    const value = Number(raw)
    return Number.isFinite(value) ? clamp(Math.round(value), min, max) : fallback
  } catch {
    return fallback
  }
}

function usePaneAxis(options: AxisOptions & {
  defaultSize: number
  axis: 'x' | 'y'
  className: string
}): {
  size: Ref<number>
  dragging: Ref<boolean>
  onPointerDown: (event: PointerEvent) => void
  onKeyDown: (event: KeyboardEvent) => void
} {
  const size = ref(readStored(options.key, options.defaultSize, options.min, options.max))
  const dragging = ref(false)
  let startCoord = 0
  let startSize = 0
  let pointerId: number | null = null
  const decreaseKey = options.axis === 'x' ? 'ArrowLeft' : 'ArrowUp'
  const increaseKey = options.axis === 'x' ? 'ArrowRight' : 'ArrowDown'

  function persist() {
    try { localStorage.setItem(options.key, String(size.value)) } catch { /* ignore quota / private mode */ }
  }

  function setSize(next: number) {
    size.value = clamp(Math.round(next), options.min, options.max)
  }

  function onPointerMove(event: PointerEvent) {
    if (pointerId !== event.pointerId) return
    const coord = options.axis === 'x' ? event.clientX : event.clientY
    const delta = coord - startCoord
    setSize(options.invert ? startSize - delta : startSize + delta)
  }

  function endDrag(event?: PointerEvent) {
    if (pointerId == null) return
    if (event && event.pointerId !== pointerId) return
    pointerId = null
    dragging.value = false
    window.removeEventListener('pointermove', onPointerMove)
    window.removeEventListener('pointerup', endDrag)
    window.removeEventListener('pointercancel', endDrag)
    document.body.classList.remove('pane-resizing', options.className)
    persist()
  }

  function onPointerDown(event: PointerEvent) {
    if (event.button !== 0) return
    event.preventDefault()
    pointerId = event.pointerId
    startCoord = options.axis === 'x' ? event.clientX : event.clientY
    startSize = size.value
    dragging.value = true
    document.body.classList.add('pane-resizing', options.className)
    window.addEventListener('pointermove', onPointerMove)
    window.addEventListener('pointerup', endDrag)
    window.addEventListener('pointercancel', endDrag)
  }

  function onKeyDown(event: KeyboardEvent) {
    const step = event.shiftKey ? 32 : 16
    if (event.key === decreaseKey) {
      event.preventDefault()
      setSize(size.value + (options.invert ? step : -step))
      persist()
    } else if (event.key === increaseKey) {
      event.preventDefault()
      setSize(size.value + (options.invert ? -step : step))
      persist()
    } else if (event.key === 'Home') {
      event.preventDefault()
      setSize(options.min)
      persist()
    } else if (event.key === 'End') {
      event.preventDefault()
      setSize(options.max)
      persist()
    }
  }

  onUnmounted(() => endDrag())

  return { size, dragging, onPointerDown, onKeyDown }
}

export function usePaneWidth(options: WidthOptions): {
  width: Ref<number>
  dragging: Ref<boolean>
  onPointerDown: (event: PointerEvent) => void
  onKeyDown: (event: KeyboardEvent) => void
} {
  const pane = usePaneAxis({
    key: options.key,
    min: options.min,
    max: options.max,
    defaultSize: options.defaultWidth,
    invert: options.invert,
    axis: 'x',
    className: 'pane-resizing-col',
  })
  return {
    width: pane.size,
    dragging: pane.dragging,
    onPointerDown: pane.onPointerDown,
    onKeyDown: pane.onKeyDown,
  }
}

export function usePaneHeight(options: HeightOptions): {
  height: Ref<number>
  dragging: Ref<boolean>
  onPointerDown: (event: PointerEvent) => void
  onKeyDown: (event: KeyboardEvent) => void
} {
  const pane = usePaneAxis({
    key: options.key,
    min: options.min,
    max: options.max,
    defaultSize: options.defaultHeight,
    invert: options.invert,
    axis: 'y',
    className: 'pane-resizing-row',
  })
  return {
    height: pane.size,
    dragging: pane.dragging,
    onPointerDown: pane.onPointerDown,
    onKeyDown: pane.onKeyDown,
  }
}
