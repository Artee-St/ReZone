import { useEffect, useRef, useState, type DragEvent } from 'react'
import { ApiSettingsDialog } from './components/ApiSettingsDialog'
import { Composer } from './components/Composer'
import { Conversation } from './components/Conversation'
import { Header } from './components/Header'
import { Icon } from './components/Icon'
import { Toasts } from './components/Toasts'
import { TranscriptPanel } from './components/TranscriptPanel'
import { WarningBanner } from './components/WarningBanner'
import { WorkspaceSidebar } from './components/WorkspaceSidebar'
import { useMediaQuery } from './hooks/useMediaQuery'
import { useTheme } from './hooks/useTheme'
import { Squircle } from './squircle/Squircle'
import { useStore } from './state/store'
import { toast } from './state/toast'

const NARROW = '(max-width: 960px)'

function ThemeToggle() {
  const { theme, toggle } = useTheme()
  const next = theme === 'dark' ? 'light' : 'dark'
  return (
    <button
      type="button"
      className="btn btn-icon btn-ghost sq"
      aria-label={`Switch to ${next} theme`}
      title={`Switch to ${next} theme`}
      onClick={toggle}
    >
      <Icon name={theme === 'dark' ? 'sun' : 'moon'} />
    </button>
  )
}

function Boot({ error, onRetry }: { error: string | null; onRetry: () => void }) {
  if (!error) {
    return (
      <div className="empty" role="status">
        <h2>Connecting</h2>
        <p>Reaching the ReZone server.</p>
      </div>
    )
  }
  return (
    <div className="empty" role="alert">
      <h2>Cannot load ReZone</h2>
      <p>{error}</p>
      <button type="button" className="btn btn-accent sq" onClick={onRetry}>
        Try again
      </button>
    </div>
  )
}

export default function App() {
  const store = useStore()
  const narrow = useMediaQuery(NARROW)
  const [leftOpen, setLeftOpen] = useState(!narrow)
  const [rightOpen, setRightOpen] = useState(!narrow)
  const [prevNarrow, setPrevNarrow] = useState(narrow)
  const [dragging, setDragging] = useState(false)
  const dragDepth = useRef(0)

  // Crossing the breakpoint resets both sidebars: open when inline, closed as drawers.
  if (prevNarrow !== narrow) {
    setPrevNarrow(narrow)
    setLeftOpen(!narrow)
    setRightOpen(!narrow)
  }

  const activeId = store.server?.activeId ?? null
  useEffect(() => {
    if (narrow) setLeftOpen(false)
  }, [activeId, narrow])

  useEffect(() => {
    if (!narrow) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      setLeftOpen(false)
      setRightOpen(false)
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [narrow])

  const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer.types).includes('Files')
  const dropHandlers = {
    onDragEnter: (e: DragEvent) => {
      if (!hasFiles(e)) return
      dragDepth.current += 1
      setDragging(true)
    },
    onDragOver: (e: DragEvent) => {
      if (!hasFiles(e)) return
      e.preventDefault()
      e.dataTransfer.dropEffect = 'copy'
    },
    onDragLeave: (e: DragEvent) => {
      if (!hasFiles(e)) return
      dragDepth.current = Math.max(0, dragDepth.current - 1)
      if (dragDepth.current === 0) setDragging(false)
    },
    onDrop: (e: DragEvent) => {
      if (!hasFiles(e)) return
      e.preventDefault()
      dragDepth.current = 0
      setDragging(false)
      const files = e.dataTransfer.files
      const file = files[0]
      if (!file) return
      if (files.length > 1) toast.info('Only one file is processed at a time. Uploading the first.')
      void store.upload(file)
    },
  }

  const booting = !store.server
  const drawerOpen = narrow && (leftOpen || rightOpen)

  return (
    <div className="app" data-left={leftOpen} data-right={rightOpen} data-narrow={narrow}>
      <Squircle
        as="aside"
        radius={34}
        className="panel panel-left"
        surfaceClassName="panel-surface glass"
        aria-label="Workspaces"
        inert={!leftOpen}
      >
        <WorkspaceSidebar />
        <div className="sidebar-foot">
          <ThemeToggle />
          {store.isMock ? <span className="mock-tag sq">Demo data</span> : null}
        </div>
      </Squircle>

      <Squircle
        as="main"
        radius={34}
        className="panel panel-main"
        surfaceClassName="panel-surface main-surface glass"
        {...dropHandlers}
      >
        <Header
          leftOpen={leftOpen}
          rightOpen={rightOpen}
          onToggleLeft={() => setLeftOpen((v) => !v)}
          onToggleRight={() => setRightOpen((v) => !v)}
        />
        <WarningBanner />
        {booting ? (
          <Boot error={store.loadError} onRetry={store.retryLoad} />
        ) : (
          <>
            <Conversation />
            <Composer />
          </>
        )}
        {dragging ? (
          <div className="drop-overlay" aria-hidden="true">
            <Icon name="upload" size={28} />
            <p>Drop audio to transcribe it</p>
          </div>
        ) : null}
      </Squircle>

      <Squircle
        as="aside"
        radius={34}
        className="panel panel-right"
        surfaceClassName="panel-surface glass"
        aria-label="Live transcript"
        inert={!rightOpen}
      >
        <TranscriptPanel />
      </Squircle>

      <div
        className="scrim"
        data-show={drawerOpen}
        aria-hidden="true"
        onClick={() => {
          setLeftOpen(false)
          setRightOpen(false)
        }}
      />
      <Toasts />
      <ApiSettingsDialog />
    </div>
  )
}
