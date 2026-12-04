import { useSyncExternalStore } from 'react'

export interface Toast {
  id: number
  kind: 'info' | 'error'
  message: string
}

const MAX_TOASTS = 4
let items: readonly Toast[] = []
let nextId = 1
const listeners = new Set<() => void>()
const timers = new Map<number, number>()

function emit(): void {
  listeners.forEach((l) => l())
}

function dismiss(id: number): void {
  window.clearTimeout(timers.get(id))
  timers.delete(id)
  items = items.filter((t) => t.id !== id)
  emit()
}

function show(kind: Toast['kind'], message: string): void {
  const existing = items.find((t) => t.kind === kind && t.message === message)
  if (existing) dismiss(existing.id)
  const id = nextId++
  items = [...items, { id, kind, message }].slice(-MAX_TOASTS)
  timers.set(id, window.setTimeout(() => dismiss(id), kind === 'error' ? 7000 : 4500))
  emit()
}

export const toast = {
  info: (message: string) => show('info', message),
  error: (message: string) => show('error', message),
  dismiss,
}

export function useToasts(): readonly Toast[] {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l)
      return () => listeners.delete(l)
    },
    () => items,
  )
}
