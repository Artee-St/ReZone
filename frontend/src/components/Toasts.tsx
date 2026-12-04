import { Squircle } from '../squircle/Squircle'
import { toast, useToasts } from '../state/toast'
import { Icon } from './Icon'

export function Toasts() {
  const items = useToasts()
  return (
    <div className="toasts" role="region" aria-label="Notifications">
      {items.map((t) => (
        <Squircle
          key={t.id}
          radius={22}
          className="toast-slot"
          surfaceClassName={`toast toast-${t.kind}`}
          role={t.kind === 'error' ? 'alert' : 'status'}
        >
          <span className="toast-dot" aria-hidden="true" />
          <span className="toast-msg">{t.message}</span>
          <button
            type="button"
            className="btn btn-icon btn-ghost btn-sm sq"
            aria-label="Dismiss notification"
            onClick={() => toast.dismiss(t.id)}
          >
            <Icon name="x" size={14} />
          </button>
        </Squircle>
      ))}
    </div>
  )
}
