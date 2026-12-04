import { useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react'
import { sendBlock } from '../lib/model'
import { Squircle } from '../squircle/Squircle'
import { openApiSettings } from '../state/apiSettings'
import { useStore } from '../state/store'
import { Icon } from './Icon'
import { StatusDot } from './StatusDot'

export function Composer() {
  const { server, activeWs, busy, ask, cancel, refreshModels, modelRefreshing } = useStore()
  const [text, setText] = useState('')
  const area = useRef<HTMLTextAreaElement>(null)
  const composing = useRef(false)
  const block = sendBlock(server?.model ?? null)
  const reasonId = 'composer-reason'

  // Grow with content up to a cap.
  useLayoutEffect(() => {
    const el = area.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 168)}px`
  }, [text])

  const disabled = !activeWs
  // The draft stays editable while the model is down. Only sending is blocked.
  const canSend = !disabled && block === null && text.trim().length > 0

  const send = () => {
    const value = text.trim()
    if (!value || disabled || block) return
    setText('')
    void ask(value).then((ok) => {
      // Give the text back if the question was rejected.
      if (!ok) setText((current) => current || value)
    })
  }

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key !== 'Enter' || e.shiftKey || composing.current || e.nativeEvent.isComposing) return
    e.preventDefault()
    send()
  }

  return (
    <form
      className="composer-form"
      onSubmit={(e) => {
        e.preventDefault()
        send()
      }}
    >
      {block ? (
        <Squircle radius={20} className="composer-block-slot" surfaceClassName="composer-block" data-tone={block.tone}>
          <div className="composer-block-text" id={reasonId} role="status">
            <p className="composer-block-title">
              <StatusDot tone={block.tone} />
              <span>Cannot send: {block.headline}</span>
            </p>
            <p className="composer-block-detail">{block.detail}</p>
          </div>
          <div className="composer-block-actions">
            <button
              type="button"
              className="btn btn-compact sq"
              aria-busy={modelRefreshing}
              aria-disabled={modelRefreshing}
              onClick={() => {
                if (!modelRefreshing) void refreshModels()
              }}
            >
              <Icon name="refresh" size={14} className={modelRefreshing ? 'spin' : undefined} />
              {modelRefreshing ? 'Checking...' : 'Re-check'}
            </button>
            {server?.model ? (
              <button
                type="button"
                className="btn btn-compact sq"
                onClick={(e) => openApiSettings(e.currentTarget)}
              >
                Configure API...
              </button>
            ) : null}
          </div>
        </Squircle>
      ) : null}
      <Squircle radius={28} className="composer-slot" surfaceClassName="composer glass">
        <label htmlFor="composer-input" className="visually-hidden">
          Ask a question
        </label>
        <textarea
          id="composer-input"
          ref={area}
          rows={1}
          value={text}
          disabled={disabled}
          aria-describedby={block ? reasonId : undefined}
          placeholder={disabled ? 'Create a workspace to ask questions' : 'Ask about what was said'}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
          onCompositionStart={() => (composing.current = true)}
          onCompositionEnd={() => (composing.current = false)}
        />
        <div className="composer-actions">
          {busy ? (
            <button
              type="button"
              className="btn btn-icon btn-cancel sq"
              aria-label="Cancel the current question"
              title="Cancel"
              onClick={() => void cancel()}
            >
              <Icon name="stop" size={16} />
            </button>
          ) : null}
          <button
            type="submit"
            className="btn btn-icon btn-accent sq"
            aria-label="Send"
            title={block ? `Cannot send: ${block.headline}` : 'Send (Enter)'}
            disabled={!canSend}
            aria-describedby={block ? reasonId : undefined}
          >
            <Icon name="arrowUp" size={18} strokeWidth={2.2} />
          </button>
        </div>
      </Squircle>
      <p className="composer-hint" aria-hidden="true">
        Enter to send, Shift+Enter for a new line
      </p>
    </form>
  )
}
