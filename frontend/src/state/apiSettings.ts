import { useSyncExternalStore } from 'react'

// Open state of the API settings dialog. It lives outside React so the model
// menu and the composer notice can both open the one dialog mounted in App.
// Nothing about the form, and never the API key, is kept here.

let isOpen = false
let returnTo: HTMLElement | null = null
const listeners = new Set<() => void>()

function emit(): void {
  listeners.forEach((l) => l())
}

/** `trigger` gets focus back when the dialog closes (default: the focused element). */
export function openApiSettings(trigger?: HTMLElement | null): void {
  const active = document.activeElement
  returnTo = trigger ?? (active instanceof HTMLElement ? active : null)
  isOpen = true
  emit()
}

export function closeApiSettings(): void {
  if (!isOpen) return
  isOpen = false
  emit()
}

/** The element to focus after closing. Read once, then cleared. */
export function takeReturnTarget(): HTMLElement | null {
  const target = returnTo
  returnTo = null
  return target
}

export function useApiSettingsOpen(): boolean {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l)
      return () => listeners.delete(l)
    },
    () => isOpen,
  )
}
