import {
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
  type RefObject,
} from 'react'
import { createPortal } from 'react-dom'
import { checkedText } from '../lib/format'
import {
  MODEL_NAMES,
  fieldOfDetail,
  providerOf,
  toneOf,
  validateEndpoint,
  validateKey,
  validateModel,
  type ApiField,
} from '../lib/model'
import { Squircle } from '../squircle/Squircle'
import {
  closeApiSettings,
  takeReturnTarget,
  useApiSettingsOpen,
} from '../state/apiSettings'
import { useStore } from '../state/store'
import type { ApiConfigUpdate, ModelInfo } from '../types'
import { ConfirmDialog } from './ConfirmDialog'
import { Icon } from './Icon'
import { StatusDot } from './StatusDot'

interface FieldProps {
  id: string
  label: string
  error: string | null
  help?: string
  children: ReactNode
}

function Field({ id, label, error, help, children }: FieldProps) {
  return (
    <div className="field" data-invalid={error ? 'true' : undefined}>
      <label className="field-label" htmlFor={id}>
        {label}
      </label>
      {children}
      {error ? (
        <p id={`${id}-error`} className="field-error" role="alert">
          {error}
        </p>
      ) : null}
      {help ? (
        <p id={`${id}-help`} className="field-help">
          {help}
        </p>
      ) : null}
    </div>
  )
}

function describedBy(id: string, error: string | null, help: string | undefined): string | undefined {
  const ids = [error ? `${id}-error` : '', help ? `${id}-help` : ''].filter(Boolean)
  return ids.length ? ids.join(' ') : undefined
}

function keyHelp(model: ModelInfo): string {
  const { keySource, hasKey, keyHint } = model.apiConfig
  const current = hasKey && keyHint ? `Current key ${keyHint}. ` : ''
  if (keySource === 'settings')
    return `${current}Saved in settings.json. Leave this empty to keep it, or type a new key to replace it.`
  if (keySource === 'env')
    return `${current}From the AGNES_API_KEY environment variable. A key saved here takes priority over it.`
  return 'No key is set. A key saved here is stored in settings.json on this computer.'
}

interface Saved {
  note: string
  switchedTo: string | null
}

function ApiSettingsForm({ model }: { model: ModelInfo }) {
  const { saveApiConfig } = useStore()
  const cfg = model.apiConfig
  const base = useId()
  const ids = { endpoint: `${base}-endpoint`, model: `${base}-model`, key: `${base}-key` }
  const introId = `${base}-intro`

  // The key lives only in this input state. It is cleared after a save and
  // dropped when the form unmounts on close.
  const [endpoint, setEndpoint] = useState(cfg.endpoint)
  const [modelName, setModelName] = useState(cfg.model)
  const [key, setKey] = useState('')
  const [show, setShow] = useState(false)
  const [saving, setSaving] = useState(false)
  const [serverErrors, setServerErrors] = useState<Partial<Record<ApiField, string>>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [saved, setSaved] = useState<Saved | null>(null)
  const [confirmRemove, setConfirmRemove] = useState(false)

  const endpointRef = useRef<HTMLInputElement>(null)
  const modelRef = useRef<HTMLInputElement>(null)
  const keyRef = useRef<HTMLInputElement>(null)
  const fieldRefs: Record<ApiField, RefObject<HTMLInputElement | null>> = {
    endpoint: endpointRef,
    model: modelRef,
    apiKey: keyRef,
  }

  const endpointValue = endpoint.trim()
  const modelValue = modelName.trim()
  const keyValue = key.trim()
  const endpointChanged = endpointValue !== cfg.endpoint
  const modelChanged = modelValue !== cfg.model
  const keyEntered = keyValue !== ''
  const changed = endpointChanged || modelChanged || keyEntered

  // Only fields the user changed are checked, so a stored value that the
  // rules would reject never blocks saving another field.
  const clientErrors: Record<ApiField, string | null> = {
    endpoint: endpointChanged ? validateEndpoint(endpointValue) : null,
    model: modelChanged ? validateModel(modelValue) : null,
    apiKey: keyEntered ? validateKey(keyValue) : null,
  }
  const errors: Record<ApiField, string | null> = {
    endpoint: clientErrors.endpoint ?? serverErrors.endpoint ?? null,
    model: clientErrors.model ?? serverErrors.model ?? null,
    apiKey: clientErrors.apiKey ?? serverErrors.apiKey ?? null,
  }
  const hasClientError = Object.values(clientErrors).some(Boolean)
  const canSave = changed && !hasClientError

  const edited = (field: ApiField) => {
    setSaved(null)
    setFormError(null)
    setServerErrors((prev) => {
      if (!prev[field]) return prev
      const { [field]: _gone, ...rest } = prev
      return rest
    })
  }

  const finish = (note: string, before: ModelInfo['active'], next: ModelInfo | null) => {
    // Clear the key at once and show what the server now has for the rest.
    setKey('')
    setShow(false)
    setEndpoint(next?.apiConfig.endpoint ?? ((v) => v.trim()))
    setModelName(next?.apiConfig.model ?? ((v) => v.trim()))
    setSaved({
      note,
      switchedTo: next && next.active !== before ? MODEL_NAMES[next.active] : null,
    })
  }

  const run = async (update: ApiConfigUpdate, note: string) => {
    if (saving) return
    setSaving(true)
    setServerErrors({})
    setFormError(null)
    setSaved(null)
    const before = model.active
    const result = await saveApiConfig(update)
    setSaving(false)
    if (result.ok) {
      finish(note, before, result.model)
      return
    }
    const field = result.status === 422 ? fieldOfDetail(result.message) : null
    if (field) {
      setServerErrors({ [field]: result.message })
      fieldRefs[field].current?.focus()
    } else {
      setFormError(result.message)
    }
  }

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!canSave || saving) return
    const update: ApiConfigUpdate = {}
    if (endpointChanged) update.endpoint = endpointValue
    if (modelChanged) update.model = modelValue
    if (keyEntered) update.apiKey = keyValue
    void run(update, 'Settings saved.')
  }

  const remove = async () => {
    setConfirmRemove(false)
    setKey('')
    await run({ clearKey: true }, 'Saved key removed.')
    keyRef.current?.focus()
  }

  const status = providerOf(model, 'api')
  const keyHelpText = keyHelp(model)
  const keyPlaceholder = cfg.hasKey && cfg.keyHint ? cfg.keyHint : 'Paste your API key'

  return (
    <form className="api-form" noValidate onSubmit={onSubmit} aria-busy={saving}>
      <h2 id={`${base}-title`}>API settings</h2>
      <p id={introId} className="api-intro">
        Used by the Cloud API model. Changes are saved to settings.json and tested right away.
      </p>

      <Field id={ids.endpoint} label="Endpoint" error={errors.endpoint}>
        <input
          ref={endpointRef}
          id={ids.endpoint}
          className="field-input"
          type="text"
          inputMode="url"
          autoComplete="off"
          autoCapitalize="off"
          spellCheck={false}
          value={endpoint}
          readOnly={saving}
          aria-invalid={errors.endpoint ? true : undefined}
          aria-describedby={describedBy(ids.endpoint, errors.endpoint, undefined)}
          onChange={(e) => {
            setEndpoint(e.target.value)
            edited('endpoint')
          }}
        />
      </Field>

      <Field id={ids.model} label="Model" error={errors.model}>
        <input
          ref={modelRef}
          id={ids.model}
          className="field-input"
          type="text"
          autoComplete="off"
          autoCapitalize="off"
          spellCheck={false}
          value={modelName}
          readOnly={saving}
          aria-invalid={errors.model ? true : undefined}
          aria-describedby={describedBy(ids.model, errors.model, undefined)}
          onChange={(e) => {
            setModelName(e.target.value)
            edited('model')
          }}
        />
      </Field>

      <Field id={ids.key} label="API key" error={errors.apiKey} help={keyHelpText}>
        <div className="field-secret">
          <input
            ref={keyRef}
            id={ids.key}
            className="field-input"
            type={show ? 'text' : 'password'}
            autoComplete="off"
            autoCapitalize="off"
            autoCorrect="off"
            spellCheck={false}
            data-1p-ignore=""
            data-lpignore="true"
            value={key}
            readOnly={saving}
            placeholder={keyPlaceholder}
            aria-invalid={errors.apiKey ? true : undefined}
            aria-describedby={describedBy(ids.key, errors.apiKey, keyHelpText)}
            onChange={(e) => {
              setKey(e.target.value)
              edited('apiKey')
            }}
          />
          <button
            type="button"
            className="btn btn-icon btn-ghost btn-sm sq"
            aria-label="Show what I typed"
            aria-pressed={show}
            title={show ? 'Hide key' : 'Show key'}
            disabled={key === ''}
            onClick={() => setShow((v) => !v)}
          >
            <Icon name={show ? 'eyeOff' : 'eye'} size={16} />
          </button>
        </div>
      </Field>

      <div className="api-status" data-tone={status ? toneOf(status.state) : undefined}>
        <p className="api-status-caption">Cloud API status</p>
        <div role="status" aria-live="polite">
          {saving ? (
            <p className="api-status-line">
              <Icon name="refresh" size={15} className="spin" />
              <span>Saving and testing the connection...</span>
            </p>
          ) : status ? (
            <>
              {saved ? <p className="api-status-saved">{saved.note}</p> : null}
              <p className="api-status-line">
                <StatusDot tone={toneOf(status.state)} />
                <span>
                  {MODEL_NAMES.api}: {status.title}
                </span>
              </p>
              <p className="api-status-detail">{status.detail}</p>
              {status.checkedAt !== null ? (
                <p className="api-status-meta">{checkedText(status.checkedAt)}</p>
              ) : null}
              {saved?.switchedTo ? (
                <p className="api-status-meta">The active model is now {saved.switchedTo}.</p>
              ) : null}
            </>
          ) : null}
        </div>
      </div>

      {formError ? (
        <p className="field-error api-form-error" role="alert">
          {formError}
        </p>
      ) : null}

      <div className="api-actions">
        {cfg.keySource === 'settings' ? (
          <button
            type="button"
            className="btn btn-quiet-danger sq api-remove"
            aria-disabled={saving}
            onClick={() => {
              if (!saving) setConfirmRemove(true)
            }}
          >
            Remove saved key
          </button>
        ) : null}
        <button type="button" className="btn sq" onClick={closeApiSettings}>
          {changed ? 'Cancel' : 'Close'}
        </button>
        <button
          type="submit"
          className="btn btn-accent sq"
          disabled={!canSave}
          aria-disabled={saving}
          aria-busy={saving}
        >
          {saving ? (
            <>
              <Icon name="refresh" size={15} className="spin" />
              Testing...
            </>
          ) : (
            'Save and test'
          )}
        </button>
      </div>

      <ConfirmDialog
        open={confirmRemove}
        title="Remove the saved API key?"
        message="The key is deleted from settings.json. If the AGNES_API_KEY environment variable is set, that key is used instead. Otherwise the Cloud API stops working until you add a key."
        confirmLabel="Remove key"
        onCancel={() => setConfirmRemove(false)}
        onConfirm={() => void remove()}
      />
    </form>
  )
}

/**
 * Modal for the Cloud API endpoint, model and key. Mounted once in App and
 * opened with openApiSettings(). The form is only rendered while open, so
 * closing discards everything typed, including the key.
 */
export function ApiSettingsDialog() {
  const open = useApiSettingsOpen()
  const { server } = useStore()
  const model = server?.model ?? null
  const ref = useRef<HTMLDialogElement>(null)
  const pressedBackdrop = useRef(false)

  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    if (open && !dialog.open) dialog.showModal()
    if (!open && dialog.open) {
      dialog.close()
      takeReturnTarget()?.focus()
    }
  }, [open])

  return createPortal(
    <dialog
      ref={ref}
      className="dialog dialog-api"
      aria-label="API settings"
      onCancel={(e) => {
        e.preventDefault()
        closeApiSettings()
      }}
      onPointerDown={(e) => {
        pressedBackdrop.current = e.target === e.currentTarget
      }}
      onClick={(e) => {
        // A drag that starts in a field and ends on the backdrop must not close it.
        if (e.target === e.currentTarget && pressedBackdrop.current) closeApiSettings()
      }}
    >
      {open ? (
        <Squircle radius={30} surfaceClassName="dialog-card">
          {model ? (
            <ApiSettingsForm model={model} />
          ) : (
            <div className="api-form">
              <h2>API settings</h2>
              <p className="api-intro">
                No model is set up yet. Close this, press Re-check models, then open the settings
                again.
              </p>
              <div className="api-actions">
                <button type="button" className="btn sq" onClick={closeApiSettings}>
                  Close
                </button>
              </div>
            </div>
          )}
        </Squircle>
      ) : null}
    </dialog>,
    document.body,
  )
}
