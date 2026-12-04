import type { Tone } from '../lib/model'

/** Colour cue only. Always place the status in words next to it. */
export function StatusDot({ tone }: { tone: Tone }) {
  return <span className="status-dot" data-tone={tone} aria-hidden="true" />
}
