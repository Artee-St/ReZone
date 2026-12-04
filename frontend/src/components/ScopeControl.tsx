import { useId } from 'react'
import { useStore, type ScopeMode } from '../state/store'

const MODES: { value: ScopeMode; label: string }[] = [
  { value: 'current', label: 'Current' },
  { value: 'selected', label: 'Selected' },
  { value: 'all', label: 'All' },
]

const HINTS: Record<ScopeMode, string> = {
  current: 'Questions use the active workspace only.',
  selected: 'Questions use the workspaces you tick below.',
  all: 'Questions use every workspace.',
}

/** Chooses which workspaces a question is asked against (PUT /api/scope). */
export function ScopeControl() {
  const store = useStore()
  const name = useId()
  const { server, scopeMode } = store
  if (!server || server.workspaces.length === 0) return null

  return (
    <fieldset className="scope">
      <legend className="scope-legend">Ask across</legend>
      <div className="segmented sq" role="radiogroup" aria-label="Question scope">
        {MODES.map((m) => (
          <label key={m.value} className="seg sq" data-on={scopeMode === m.value || undefined}>
            <input
              type="radio"
              name={name}
              value={m.value}
              checked={scopeMode === m.value}
              onChange={() => void store.setScopeMode(m.value)}
            />
            <span>{m.label}</span>
          </label>
        ))}
      </div>
      <p className="scope-hint">{HINTS[scopeMode]}</p>

      {scopeMode === 'selected' ? (
        <ul className="scope-list">
          {server.workspaces.map((ws) => (
            <li key={ws.id}>
              <label className="check">
                <input
                  type="checkbox"
                  checked={server.scopeIds.includes(ws.id)}
                  onChange={() => void store.toggleScopeId(ws.id)}
                />
                <span className="check-box sq" aria-hidden="true" />
                <span className="check-label">{ws.name}</span>
              </label>
            </li>
          ))}
        </ul>
      ) : null}
    </fieldset>
  )
}
