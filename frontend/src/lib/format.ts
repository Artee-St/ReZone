const clock = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' })
const clockSeconds = new Intl.DateTimeFormat(undefined, {
  hour: 'numeric',
  minute: '2-digit',
  second: '2-digit',
})
const day = new Intl.DateTimeFormat(undefined, { weekday: 'short', month: 'short', day: 'numeric' })

function sameDay(a: Date, b: Date): boolean {
  return (
    a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate()
  )
}

/** Local time from epoch seconds. Adds the date when it is not today. */
export function formatStamp(epochSeconds: number, withSeconds = false): string {
  const date = new Date(epochSeconds * 1000)
  const time = (withSeconds ? clockSeconds : clock).format(date)
  return sameDay(date, new Date()) ? time : `${day.format(date)}, ${time}`
}

/** "Checked 2:03 PM", or with the date when it was not today. `epochSeconds` is ProviderStatus.checkedAt. */
export function checkedText(epochSeconds: number): string {
  return `Checked ${formatStamp(epochSeconds)}`
}

/** "lecture.mp3" for "file:lecture.mp3", null for live entries. */
export function sourceFile(source: string): string | null {
  return source.startsWith('file:') ? source.slice(5) || 'audio file' : null
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`
}

export function uid(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`
}

export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.append(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000)
}
