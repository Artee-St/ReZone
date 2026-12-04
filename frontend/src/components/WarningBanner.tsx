import { useEffect, useState } from 'react'
import { Squircle } from '../squircle/Squircle'
import { useStore } from '../state/store'
import { Icon } from './Icon'

/** Startup warnings from the server. Dismissal lasts until the warnings change. */
export function WarningBanner() {
  const warnings = useStore().server?.warnings ?? []
  const signature = warnings.join('\n')
  const [dismissed, setDismissed] = useState<string | null>(null)

  useEffect(() => {
    if (dismissed !== null && dismissed !== signature) setDismissed(null)
  }, [signature, dismissed])

  if (warnings.length === 0 || dismissed === signature) return null

  return (
    <Squircle radius={20} className="banner-slot" surfaceClassName="banner" role="alert">
      <Icon name="warning" size={18} />
      <ul>
        {warnings.map((w, i) => (
          <li key={i}>{w}</li>
        ))}
      </ul>
      <button
        type="button"
        className="btn btn-icon btn-ghost btn-sm sq"
        aria-label="Dismiss warnings"
        onClick={() => setDismissed(signature)}
      >
        <Icon name="x" size={14} />
      </button>
    </Squircle>
  )
}
