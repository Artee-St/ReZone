import { useRef } from 'react'
import { useStore } from '../state/store'
import type { ConnStatus } from '../types'
import { Icon } from './Icon'
import { ModelControls } from './ModelControls'

const CONN_TEXT: Record<ConnStatus, string> = {
  open: 'Connected',
  connecting: 'Connecting',
  reconnecting: 'Reconnecting',
}

export function ConnectionDot() {
  const { conn } = useStore()
  return (
    <span className="conn" data-state={conn} role="status" title={CONN_TEXT[conn]}>
      <span className="conn-dot" aria-hidden="true" />
      <span className={conn === 'open' ? 'visually-hidden' : 'conn-text'}>{CONN_TEXT[conn]}</span>
    </span>
  )
}

interface HeaderProps {
  onToggleLeft: () => void
  onToggleRight: () => void
  leftOpen: boolean
  rightOpen: boolean
}

export function Header({ onToggleLeft, onToggleRight, leftOpen, rightOpen }: HeaderProps) {
  const store = useStore()
  const { server, activeWs } = store
  const fileInput = useRef<HTMLInputElement>(null)
  const recording = server?.recording ?? false
  const progress = server?.fileProgress ?? null

  return (
    <header className="header">
      <button
        type="button"
        className="btn btn-icon btn-ghost sq"
        aria-label="Workspaces"
        aria-pressed={leftOpen}
        title="Workspaces"
        onClick={onToggleLeft}
      >
        <Icon name="panelLeft" />
      </button>

      <div className="header-title">
        <h1>{activeWs?.name ?? 'ReZone'}</h1>
        <ConnectionDot />
      </div>

      <div className="header-actions">
        <ModelControls />

        <button
          type="button"
          className="btn sq rec-toggle"
          aria-pressed={recording}
          disabled={!activeWs}
          onClick={() => void store.setRecording(!recording)}
        >
          {recording ? <span className="rec-dot" aria-hidden="true" /> : <Icon name="mic" size={16} />}
          <span className="btn-text">{recording ? 'Stop' : 'Record'}</span>
        </button>

        <button
          type="button"
          className="btn btn-icon sq"
          aria-label="Upload audio"
          title="Upload audio"
          disabled={!activeWs || progress !== null}
          onClick={() => fileInput.current?.click()}
        >
          <Icon name="upload" size={17} />
        </button>
        <input
          ref={fileInput}
          type="file"
          hidden
          accept=".mp3,.wav,.m4a,.ogg,.flac,.opus,audio/*"
          onChange={(e) => {
            const file = e.target.files?.[0]
            e.target.value = ''
            if (file) void store.upload(file)
          }}
        />

        <button
          type="button"
          className="btn btn-icon sq"
          aria-label="Export transcript"
          title="Export transcript"
          disabled={!activeWs || store.transcript.entries.length === 0}
          onClick={() => void store.exportTranscript()}
        >
          <Icon name="download" size={17} />
        </button>
      </div>

      <button
        type="button"
        className="btn btn-icon btn-ghost sq"
        aria-label="Transcript"
        aria-pressed={rightOpen}
        title="Transcript"
        onClick={onToggleRight}
      >
        <Icon name="panelRight" />
      </button>

      {progress ? (
        <div
          className="file-progress"
          role="progressbar"
          aria-label={`Transcribing ${progress.file}`}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(progress.progress * 100)}
        >
          <span className="file-progress-name">{progress.file}</span>
          <span className="file-progress-track">
            <span style={{ transform: `scaleX(${Math.max(0.02, progress.progress)})` }} />
          </span>
          <span className="file-progress-pct">{Math.round(progress.progress * 100)}%</span>
        </div>
      ) : null}
    </header>
  )
}
