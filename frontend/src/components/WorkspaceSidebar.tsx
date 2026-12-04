import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { createPortal } from 'react-dom'
import { plural } from '../lib/format'
import { Squircle } from '../squircle/Squircle'
import { useStore } from '../state/store'
import type { Workspace } from '../types'
import { ConfirmDialog } from './ConfirmDialog'
import { Icon } from './Icon'
import { ScopeControl } from './ScopeControl'

function NameEditor({
  initial,
  placeholder,
  label,
  onSubmit,
  onCancel,
}: {
  initial: string
  placeholder?: string
  label: string
  onSubmit: (name: string) => Promise<boolean>
  onCancel: () => void
}) {
  const [value, setValue] = useState(initial)
  const [saving, setSaving] = useState(false)
  const ref = useRef<HTMLInputElement>(null)
  const done = useRef(false)

  useEffect(() => {
    ref.current?.focus()
    ref.current?.select()
  }, [])

  const submit = async () => {
    if (done.current) return
    const name = value.trim()
    if (!name || name === initial) return onCancel()
    done.current = true
    setSaving(true)
    const ok = await onSubmit(name)
    if (ok) return
    done.current = false
    setSaving(false)
    ref.current?.focus()
  }

  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') void submit()
    if (e.key === 'Escape') {
      done.current = true
      onCancel()
    }
  }

  return (
    <input
      ref={ref}
      className="name-input"
      aria-label={label}
      placeholder={placeholder}
      value={value}
      disabled={saving}
      maxLength={80}
      onChange={(e) => setValue(e.target.value)}
      onKeyDown={onKey}
      onBlur={() => void submit()}
    />
  )
}

function Row({ ws, active, recording }: { ws: Workspace; active: boolean; recording: boolean }) {
  const store = useStore()
  const [menu, setMenu] = useState<{ top: number; right: number } | null>(null)
  const [renaming, setRenaming] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const buttonRef = useRef<HTMLButtonElement>(null)
  const popRef = useRef<HTMLDivElement>(null)
  const menuOpen = menu !== null

  useEffect(() => {
    if (!menuOpen) return
    const close = (e: Event) => {
      const target = e.target as Node
      if (popRef.current?.contains(target) || buttonRef.current?.contains(target)) return
      setMenu(null)
    }
    const esc = (e: globalThis.KeyboardEvent) => e.key === 'Escape' && setMenu(null)
    const dismiss = () => setMenu(null)
    window.addEventListener('resize', dismiss)
    document.addEventListener('scroll', dismiss, true)
    document.addEventListener('pointerdown', close)
    document.addEventListener('keydown', esc)
    return () => {
      document.removeEventListener('pointerdown', close)
      document.removeEventListener('keydown', esc)
      window.removeEventListener('resize', dismiss)
      document.removeEventListener('scroll', dismiss, true)
    }
  }, [menuOpen])

  return (
    <li className="ws-item" data-active={active || undefined}>
      {renaming ? (
        <div className="ws-row ws-row-edit sq">
          <NameEditor
            initial={ws.name}
            label={`Rename ${ws.name}`}
            onSubmit={async (name) => {
              const ok = await store.renameWorkspace(ws.id, name)
              if (ok) setRenaming(false)
              return ok
            }}
            onCancel={() => setRenaming(false)}
          />
        </div>
      ) : (
        <button
          type="button"
          className="ws-row sq"
          aria-current={active ? 'true' : undefined}
          onClick={() => void store.activate(ws.id)}
        >
          <span className="ws-name">{ws.name}</span>
          <span className="ws-meta">
            {active && recording ? (
              <span className="rec-dot" role="img" aria-label="Recording" title="Recording" />
            ) : null}
            <span>{plural(ws.chunkCount, 'chunk')}</span>
          </span>
        </button>
      )}

      {!renaming ? (
        <div className="ws-menu">
          <button
            ref={buttonRef}
            type="button"
            className="btn btn-icon btn-ghost btn-sm sq ws-more"
            aria-label={`Actions for ${ws.name}`}
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            onClick={(e) => {
              if (menuOpen) return setMenu(null)
              const r = e.currentTarget.getBoundingClientRect()
              setMenu({ top: r.bottom + 6, right: window.innerWidth - r.right })
            }}
          >
            <Icon name="more" size={16} />
          </button>
          {menu
            ? createPortal(
                <div className="menu-pop" ref={popRef} style={{ top: menu.top, right: menu.right }}>
                  <Squircle radius={18} surfaceClassName="menu glass" role="menu">
              <button
                type="button"
                role="menuitem"
                className="menu-item sq"
                onClick={() => {
                  setMenu(null)
                  setRenaming(true)
                }}
              >
                <Icon name="pencil" size={16} /> Rename
              </button>
              <button
                type="button"
                role="menuitem"
                className="menu-item menu-danger sq"
                onClick={() => {
                  setMenu(null)
                  setConfirming(true)
                }}
              >
                <Icon name="trash" size={16} /> Delete
              </button>
                  </Squircle>
                </div>,
                document.body,
              )
            : null}
        </div>
      ) : null}

      <ConfirmDialog
        open={confirming}
        title={`Delete "${ws.name}"?`}
        message="This removes the workspace, its indexed transcript and this browser's chat history for it. It cannot be undone."
        confirmLabel="Delete"
        onCancel={() => setConfirming(false)}
        onConfirm={() => {
          setConfirming(false)
          void store.deleteWorkspace(ws.id)
        }}
      />
    </li>
  )
}

export function WorkspaceSidebar() {
  const store = useStore()
  const [creating, setCreating] = useState(false)
  const list = store.server?.workspaces ?? []

  return (
    <div className="sidebar-body">
      <div className="sidebar-head">
        <h2 className="sidebar-title">Workspaces</h2>
        <button
          type="button"
          className="btn btn-icon btn-sm sq"
          aria-label="New workspace"
          title="New workspace"
          onClick={() => setCreating(true)}
        >
          <Icon name="plus" size={16} />
        </button>
      </div>

      <div className="scroll sidebar-scroll">
        {creating ? (
          <div className="ws-row ws-row-edit sq">
            <NameEditor
              initial=""
              placeholder="Workspace name"
              label="New workspace name"
              onSubmit={async (name) => {
                const ok = await store.createWorkspace(name)
                if (ok) setCreating(false)
                return ok
              }}
              onCancel={() => setCreating(false)}
            />
          </div>
        ) : null}

        {list.length === 0 && !creating ? (
          <div className="quiet-empty">
            <p>No workspaces yet.</p>
            <button type="button" className="btn btn-accent sq" onClick={() => setCreating(true)}>
              <Icon name="plus" size={16} /> New workspace
            </button>
          </div>
        ) : (
          <ul className="ws-list">
            {list.map((ws) => (
              <Row
                key={ws.id}
                ws={ws}
                active={ws.id === store.server?.activeId}
                recording={store.server?.recording ?? false}
              />
            ))}
          </ul>
        )}
      </div>

      <ScopeControl />
    </div>
  )
}
