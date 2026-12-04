import { useEffect, useId, useRef } from 'react'
import { createPortal } from 'react-dom'
import { Squircle } from '../squircle/Squircle'

interface ConfirmDialogProps {
  open: boolean
  title: string
  message: string
  confirmLabel: string
  onConfirm: () => void
  onCancel: () => void
}

/** Modal confirmation on a native <dialog>: focus trap, Esc and top layer for free. */
export function ConfirmDialog({
  open,
  title,
  message,
  confirmLabel,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const ref = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const messageId = useId()

  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    if (open && !dialog.open) dialog.showModal()
    if (!open && dialog.open) dialog.close()
  }, [open])

  return createPortal(
    <dialog
      ref={ref}
      className="dialog"
      aria-labelledby={titleId}
      aria-describedby={messageId}
      onCancel={(e) => {
        e.preventDefault()
        onCancel()
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onCancel()
      }}
    >
      {open ? (
        <Squircle radius={30} surfaceClassName="dialog-card">
          <h2 id={titleId}>{title}</h2>
          <p id={messageId}>{message}</p>
          <div className="dialog-actions">
            <button type="button" className="btn sq" onClick={onCancel}>
              Cancel
            </button>
            <button type="button" className="btn btn-danger sq" onClick={onConfirm}>
              {confirmLabel}
            </button>
          </div>
        </Squircle>
      ) : null}
    </dialog>,
    document.body,
  )
}
