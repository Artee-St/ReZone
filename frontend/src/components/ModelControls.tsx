import {
  useEffect,
  useId,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
} from 'react'
import { createPortal } from 'react-dom'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { checkedText } from '../lib/format'
import {
  MODEL_NAMES,
  activeProvider,
  activeUsable,
  chipWord,
  statusPhrase,
  toneOf,
  type Tone,
} from '../lib/model'
import { Squircle } from '../squircle/Squircle'
import { openApiSettings } from '../state/apiSettings'
import { useStore } from '../state/store'
import type { ProviderStatus } from '../types'
import { Icon } from './Icon'
import { StatusDot } from './StatusDot'

const SHEET_QUERY = '(max-width: 520px)'
const POP_WIDTH = 440
const EDGE = 12

interface PopPos {
  top: number
  left: number
  width: number
  maxHeight: number
}

/** Fixed position under the anchor, kept inside the viewport. Ignored in sheet mode. */
function placePop(anchor: HTMLElement): PopPos {
  const rect = anchor.getBoundingClientRect()
  const vw = document.documentElement.clientWidth
  const width = Math.min(POP_WIDTH, vw - EDGE * 2)
  const left = Math.max(EDGE, Math.min(rect.right - width, vw - width - EDGE))
  const top = rect.bottom + 8
  return { top, left, width, maxHeight: Math.max(240, window.innerHeight - top - EDGE) }
}

function ProviderRow({
  status,
  active,
  onUse,
}: {
  status: ProviderStatus
  active: boolean
  onUse: () => void
}) {
  const detailId = useId()
  const tone = toneOf(status.state)
  return (
    <li className="model-row sq" data-tone={tone} data-active={active}>
      <div className="model-row-main">
        <p className="model-row-name">{MODEL_NAMES[status.name]}</p>
        <p className="model-row-state">
          <StatusDot tone={tone} />
          <span>{status.title}</span>
        </p>
        <p id={detailId} className="model-row-detail">
          {status.detail}
        </p>
        {status.checkedAt !== null ? (
          <p className="model-row-checked">
            <time dateTime={new Date(status.checkedAt * 1000).toISOString()}>
              {checkedText(status.checkedAt)}
            </time>
          </p>
        ) : null}
      </div>
      <div className="model-row-action">
        {active ? (
          <span className="model-row-badge" data-usable={status.available}>
            <Icon name="check" size={14} />
            {status.available ? 'In use' : 'Selected, not usable'}
          </span>
        ) : (
          <button
            type="button"
            className="btn btn-compact sq"
            disabled={!status.available}
            aria-describedby={detailId}
            onClick={onUse}
          >
            Use
          </button>
        )}
      </div>
    </li>
  )
}

/**
 * Header model controls: a chip with the model name and its status in words,
 * a small re-check button, and a popover with one row per provider. Under
 * 520 px the popover becomes a bottom sheet.
 */
export function ModelControls() {
  const { server, setModel, refreshModels, modelRefreshing } = useStore()
  const model = server?.model ?? null
  const sheet = useMediaQuery(SHEET_QUERY)
  const [pop, setPop] = useState<PopPos | null>(null)
  const open = pop !== null
  const wrapRef = useRef<HTMLDivElement>(null)
  const chipRef = useRef<HTMLButtonElement>(null)
  const popRef = useRef<HTMLDivElement>(null)
  const popId = useId()
  const titleId = useId()

  useEffect(() => {
    if (!open) return
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target
      if (!(target instanceof Node)) return
      if (wrapRef.current?.contains(target) || popRef.current?.contains(target)) return
      setPop(null)
    }
    const onKeyDown = (e: globalThis.KeyboardEvent) => {
      if (e.key !== 'Escape') return
      setPop(null)
      chipRef.current?.focus()
    }
    const dismiss = () => setPop(null)
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    window.addEventListener('resize', dismiss)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
      window.removeEventListener('resize', dismiss)
    }
  }, [open])

  // The popover is portaled, so focus has to be moved into it.
  useEffect(() => {
    if (open) popRef.current?.querySelector<HTMLElement>('button')?.focus()
  }, [open])

  const trapTab = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== 'Tab') return
    const items = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('button:not([disabled])'))
    const first = items[0]
    const last = items.at(-1)
    if (!first || !last) return
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault()
      last.focus()
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault()
      first.focus()
    }
  }

  const provider = activeProvider(model)
  const usable = activeUsable(model)
  const tone: Tone = provider ? toneOf(provider.state) : 'bad'

  // aria-disabled instead of disabled: keeps keyboard focus on the button
  // while the check runs, which matters inside the popover's focus loop.
  const recheck = () => {
    if (!modelRefreshing) void refreshModels()
  }
  const spin = modelRefreshing ? 'spin' : undefined

  const layerStyle: CSSProperties | undefined =
    pop && !sheet
      ? ({
          top: pop.top,
          left: pop.left,
          width: pop.width,
          '--pop-max': `${pop.maxHeight}px`,
        } as CSSProperties)
      : undefined

  return (
    <div className="chip-wrap" ref={wrapRef}>
      <button
        ref={chipRef}
        type="button"
        className="chip sq"
        data-model-chip=""
        data-tone={tone}
        data-alert={!usable}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? popId : undefined}
        title={model ? `${model.label}: ${provider?.title ?? 'Unknown'}` : 'No model is set up'}
        onClick={() => setPop(open ? null : placePop(wrapRef.current ?? chipRef.current!))}
      >
        {usable ? <StatusDot tone={tone} /> : <Icon name="warning" size={14} />}
        <span className="visually-hidden">Model: </span>
        <span className="chip-text">
          <span className="chip-name">{model ? MODEL_NAMES[model.active] : 'No model'}</span>
          {model ? (
            <span className="chip-status">
              <span aria-hidden="true"> · </span>
              {chipWord(provider)}
            </span>
          ) : null}
        </span>
        <Icon name="chevronDown" size={14} />
      </button>

      <button
        type="button"
        className="btn btn-icon btn-sm sq refresh-btn"
        aria-label="Re-check models"
        title="Re-check models"
        aria-busy={modelRefreshing}
        aria-disabled={modelRefreshing}
        onClick={recheck}
      >
        <Icon name="refresh" size={16} className={spin} />
      </button>

      {/* Announces the re-check and the resulting status. */}
      <span className="visually-hidden" role="status" aria-live="polite" aria-atomic="true">
        {modelRefreshing ? 'Re-checking models' : statusPhrase(model)}
      </span>

      {open
        ? createPortal(
            <>
              <div className="pop-scrim" aria-hidden="true" onClick={() => setPop(null)} />
              <div
                ref={popRef}
                className="model-pop-layer"
                style={layerStyle}
                onKeyDown={trapTab}
              >
                <Squircle
                  radius={sheet ? 30 : 26}
                  surfaceClassName="model-pop glass"
                  role="dialog"
                  aria-labelledby={titleId}
                  id={popId}
                >
                  <div className="model-pop-head">
                    <div className="model-pop-heading">
                      <h2 id={titleId}>Models</h2>
                      <p>{model ? `Active: ${model.label}` : 'No model is set up'}</p>
                    </div>
                    <button
                      type="button"
                      className="btn btn-compact sq"
                      aria-busy={modelRefreshing}
                      aria-disabled={modelRefreshing}
                      onClick={recheck}
                    >
                      <Icon name="refresh" size={15} className={spin} />
                      {modelRefreshing ? 'Checking...' : 'Re-check'}
                    </button>
                  </div>

                  {model ? (
                    <ul className="model-rows">
                      {model.providers.map((status) => (
                        <ProviderRow
                          key={status.name}
                          status={status}
                          active={model.active === status.name}
                          onUse={() => {
                            setPop(null)
                            chipRef.current?.focus()
                            void setModel(status.name)
                          }}
                        />
                      ))}
                    </ul>
                  ) : (
                    <div className="model-empty" data-tone="bad">
                      <p className="model-row-name">No model</p>
                      <p className="model-row-detail">
                        The server could not set up a local or cloud model, so questions cannot be
                        answered. Press Re-check to try again.
                      </p>
                    </div>
                  )}

                  {model ? (
                    <button
                      type="button"
                      className="menu-item model-config sq"
                      onClick={() => {
                        setPop(null)
                        openApiSettings(chipRef.current)
                      }}
                    >
                      <Icon name="sliders" size={16} />
                      Configure API...
                    </button>
                  ) : null}
                </Squircle>
              </div>
            </>,
            document.body,
          )
        : null}
    </div>
  )
}
