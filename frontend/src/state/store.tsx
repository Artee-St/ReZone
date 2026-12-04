import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { api, ApiError, errorMessage } from '../api'
import { downloadBlob, uid } from '../lib/format'
import { redact } from '../lib/model'
import type {
  ApiConfigUpdate,
  ConnStatus,
  ModelName,
  SaveApiResult,
  ServerEvent,
  ServerState,
  TranscriptEntry,
  Turn,
  Workspace,
} from '../types'
import {
  chatReducer,
  deleteTurns,
  initialChat,
  loadTurns,
  pruneTurns,
  saveTurns,
} from './chat'
import { toast } from './toast'

export type ScopeMode = 'current' | 'selected' | 'all'

interface TranscriptSlot {
  entries: TranscriptEntry[]
  loaded: boolean
}

type TranscriptAction =
  | { type: 'push'; wsId: string; entry: TranscriptEntry }
  | { type: 'loaded'; wsId: string; entries: TranscriptEntry[] }
  | { type: 'drop'; wsId: string }

const MAX_ENTRIES = 5000
const entryKey = (e: TranscriptEntry) => `${e.t}|${e.source}|${e.text}`

function transcriptReducer(
  state: Record<string, TranscriptSlot>,
  action: TranscriptAction,
): Record<string, TranscriptSlot> {
  switch (action.type) {
    case 'push': {
      const slot = state[action.wsId] ?? { entries: [], loaded: false }
      const key = entryKey(action.entry)
      if (slot.entries.slice(-50).some((e) => entryKey(e) === key)) return state
      const entries = [...slot.entries, action.entry].slice(-MAX_ENTRIES)
      return { ...state, [action.wsId]: { ...slot, entries } }
    }
    case 'loaded': {
      // Entries pushed over the WebSocket while the GET was in flight may or
      // may not be in the response. Keep the ones that are not.
      const slot = state[action.wsId]
      const seen = new Set(action.entries.map(entryKey))
      const extras = (slot?.entries ?? []).filter((e) => !seen.has(entryKey(e)))
      const entries = [...action.entries, ...extras].slice(-MAX_ENTRIES)
      return { ...state, [action.wsId]: { entries, loaded: true } }
    }
    case 'drop': {
      const { [action.wsId]: _gone, ...rest } = state
      return rest
    }
  }
}

function deriveScopeMode(s: ServerState): ScopeMode {
  if (s.scopeIds.length === 0) return 'current'
  if (s.workspaces.length > 1 && s.scopeIds.length >= s.workspaces.length) return 'all'
  return 'selected'
}

export interface Store {
  conn: ConnStatus
  isMock: boolean
  server: ServerState | null
  loadError: string | null
  activeWs: Workspace | null
  transcript: TranscriptSlot
  turns: Turn[]
  /** A question is running or this client is waiting for an answer. */
  busy: boolean
  queued: number
  scopeMode: ScopeMode
  /** A model re-check (POST /api/model/refresh) is running. */
  modelRefreshing: boolean
  retryLoad: () => void
  activate: (id: string) => Promise<void>
  createWorkspace: (name: string) => Promise<boolean>
  renameWorkspace: (id: string, name: string) => Promise<boolean>
  deleteWorkspace: (id: string) => Promise<void>
  setRecording: (on: boolean) => Promise<void>
  setModel: (name: ModelName) => Promise<void>
  /** Re-check both providers. Toasts the outcome. */
  refreshModels: () => Promise<void>
  /**
   * Save API settings. Failures come back as a result, not as a toast, for the
   * modal dialog to show inline. The update, including any key, is passed
   * through and not kept.
   */
  saveApiConfig: (update: ApiConfigUpdate) => Promise<SaveApiResult>
  setScopeMode: (mode: ScopeMode) => Promise<void>
  toggleScopeId: (id: string) => Promise<void>
  ask: (text: string) => Promise<boolean>
  cancel: () => Promise<void>
  upload: (file: File) => Promise<void>
  exportTranscript: () => Promise<void>
}

const StoreContext = createContext<Store | null>(null)

export function useStore(): Store {
  const store = useContext(StoreContext)
  if (!store) throw new Error('useStore must be used inside <StoreProvider>')
  return store
}

const EMPTY_SLOT: TranscriptSlot = { entries: [], loaded: false }
const EMPTY_TURNS: Turn[] = []

export function StoreProvider({ children }: { children: ReactNode }) {
  const [conn, setConn] = useState<ConnStatus>(api.realtime.getStatus())
  const [server, setServer] = useState<ServerState | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [scopeMode, setScopeModeState] = useState<ScopeMode>('current')
  const [reconnects, setReconnects] = useState(0)
  const [modelRefreshing, setModelRefreshing] = useState(false)
  const modelRefreshingRef = useRef(false)
  const [chat, dispatchChat] = useReducer(chatReducer, initialChat)
  const [transcripts, dispatchTranscript] = useReducer(transcriptReducer, {})

  const serverRef = useRef<ServerState | null>(null)
  serverRef.current = server
  const scopeModeRef = useRef<ScopeMode>(scopeMode)
  scopeModeRef.current = scopeMode

  // State fetch. Runs at start and after every (re)connect.
  const refresh = useCallback(async (resync: boolean) => {
    try {
      const next = await api.getState()
      setServer(next)
      setLoadError(null)
      if (resync || serverRef.current === null) setScopeModeState(deriveScopeMode(next))
    } catch (e) {
      if (serverRef.current === null) setLoadError(errorMessage(e))
      else toast.error(errorMessage(e))
    }
  }, [])

  // Realtime connection.
  useEffect(() => {
    const onEvent = (event: ServerEvent) => {
      switch (event.type) {
        case 'state':
          setServer(event.data)
          setLoadError(null)
          break
        case 'transcript':
          dispatchTranscript({ type: 'push', wsId: event.workspaceId, entry: event.entry })
          break
        case 'answer':
        case 'answer_cancelled':
        case 'answer_error':
          dispatchChat({ type: 'event', event })
          break
        case 'system':
          if (event.level === 'error') toast.error(event.text)
          else toast.info(event.text)
          break
      }
    }
    const offEvent = api.realtime.onEvent(onEvent)
    const offStatus = api.realtime.onStatus((status) => {
      setConn(status)
      if (status === 'open') {
        setReconnects((n) => n + 1)
        void refresh(true)
      }
    })
    api.realtime.start()
    void refresh(false)
    return () => {
      offEvent()
      offStatus()
      api.realtime.stop()
    }
  }, [refresh])

  // Chat history: load per workspace from localStorage, save on change.
  const loadedChats = useRef(new Set<string>())
  const prunedRef = useRef(false)
  useEffect(() => {
    if (!server) return
    if (!prunedRef.current && server.workspaces.length > 0) {
      prunedRef.current = true
      pruneTurns(server.workspaces.map((w) => w.id))
    }
    for (const ws of server.workspaces) {
      if (loadedChats.current.has(ws.id)) continue
      loadedChats.current.add(ws.id)
      dispatchChat({ type: 'load', wsId: ws.id, turns: loadTurns(ws.id) })
    }
  }, [server])

  const savedChats = useRef<Record<string, Turn[]>>({})
  useEffect(() => {
    for (const [id, turns] of Object.entries(chat.byWs)) {
      if (savedChats.current[id] === turns) continue
      savedChats.current[id] = turns
      saveTurns(id, turns)
    }
  }, [chat.byWs])

  // Transcript of the active workspace: GET, then WebSocket pushes.
  const activeId = server?.activeId ?? null
  useEffect(() => {
    if (!activeId) return
    let cancelled = false
    api
      .getTranscript(activeId)
      .then((entries) => {
        if (!cancelled) dispatchTranscript({ type: 'loaded', wsId: activeId, entries })
      })
      .catch((e: unknown) => {
        if (cancelled) return
        dispatchTranscript({ type: 'loaded', wsId: activeId, entries: [] })
        toast.error(errorMessage(e))
      })
    return () => {
      cancelled = true
    }
  }, [activeId, reconnects])

  const activeWs = useMemo(
    () => server?.workspaces.find((w) => w.id === activeId) ?? null,
    [server, activeId],
  )
  const turns = (activeId ? chat.byWs[activeId] : undefined) ?? EMPTY_TURNS
  const transcript = (activeId ? transcripts[activeId] : undefined) ?? EMPTY_SLOT

  const waitingTurns = useMemo(
    () =>
      Object.values(chat.byWs).some((list) =>
        list.some((t) => t.status === 'sending' || t.status === 'waiting'),
      ),
    [chat.byWs],
  )
  const processing = server?.processing ?? false
  const queued = server?.queue.length ?? 0
  const busy = processing || waitingTurns
  const connOpen = conn === 'open'

  // If the server is idle but a turn is still waiting, its answer was lost
  // (WebSocket gap or reload). Give a fresh question a few seconds of grace.
  useEffect(() => {
    if (!server || !connOpen || processing || queued > 0 || !waitingTurns) return
    const timer = window.setTimeout(() => {
      dispatchChat({ type: 'server_idle', before: Date.now() - 4000 })
    }, 4500)
    return () => window.clearTimeout(timer)
  }, [server, connOpen, processing, queued, waitingTurns])

  const run = useCallback(async <T,>(action: () => Promise<T>): Promise<T | undefined> => {
    try {
      return await action()
    } catch (e) {
      toast.error(errorMessage(e))
      return undefined
    }
  }, [])

  const store = useMemo<Store>(() => {
    const applyState = (next: ServerState | undefined) => {
      if (next) setServer(next)
    }
    const currentActive = () => serverRef.current?.activeId ?? null

    return {
      conn,
      isMock: api.isMock,
      server,
      loadError,
      activeWs,
      transcript,
      turns,
      busy,
      queued,
      scopeMode,
      modelRefreshing,

      retryLoad: () => void refresh(true),

      activate: async (id) => {
        if (id === currentActive()) return
        applyState(await run(() => api.activateWorkspace(id)))
      },

      createWorkspace: async (name) => {
        const created = await run(() => api.createWorkspace(name))
        if (!created) return false
        await refresh(false)
        if (scopeModeRef.current === 'all') {
          applyState(await run(() => api.setScope({ all: true })))
        }
        return true
      },

      renameWorkspace: async (id, name) => {
        const renamed = await run(() => api.renameWorkspace(id, name))
        if (!renamed) return false
        await refresh(false)
        return true
      },

      deleteWorkspace: async (id) => {
        const next = await run(() => api.deleteWorkspace(id))
        if (!next) return
        setServer(next)
        loadedChats.current.delete(id)
        delete savedChats.current[id]
        dispatchChat({ type: 'forget', wsId: id })
        dispatchTranscript({ type: 'drop', wsId: id })
        deleteTurns(id)
        if (next.workspaces.length < 2 && scopeModeRef.current !== 'current') {
          if (next.scopeIds.length === 0) setScopeModeState('current')
        }
      },

      setRecording: async (on) => applyState(await run(() => api.setRecording(on))),

      setModel: async (name) => applyState(await run(() => api.setModel(name))),

      refreshModels: async () => {
        if (modelRefreshingRef.current) return
        modelRefreshingRef.current = true
        setModelRefreshing(true)
        try {
          setServer(await api.refreshModels())
          toast.info('Models re-checked')
        } catch (e) {
          toast.error(errorMessage(e))
        } finally {
          modelRefreshingRef.current = false
          setModelRefreshing(false)
        }
      },

      saveApiConfig: async (update) => {
        try {
          const next = await api.saveApiConfig(update)
          setServer(next)
          return { ok: true, model: next.model }
        } catch (e) {
          // No toast here. The caller is a modal dialog that covers the toast
          // layer and shows the message inline. The key must never reach one.
          const status = e instanceof ApiError ? e.status : 0
          return { ok: false, status, message: redact(errorMessage(e), update.apiKey) }
        }
      },

      setScopeMode: async (mode) => {
        const s = serverRef.current
        if (!s) return
        setScopeModeState(mode)
        if (mode === 'current') applyState(await run(() => api.setScope({ ids: [] })))
        else if (mode === 'all') applyState(await run(() => api.setScope({ all: true })))
        else {
          const ids = s.scopeIds.length > 0 ? s.scopeIds : s.activeId ? [s.activeId] : []
          applyState(await run(() => api.setScope({ ids })))
        }
      },

      toggleScopeId: async (id) => {
        const s = serverRef.current
        if (!s) return
        const has = s.scopeIds.includes(id)
        const ids = has ? s.scopeIds.filter((x) => x !== id) : [...s.scopeIds, id]
        applyState(await run(() => api.setScope({ ids })))
      },

      ask: async (text) => {
        const wsId = currentActive()
        if (!wsId) return false
        const key = uid()
        dispatchChat({
          type: 'ask',
          turn: { key, workspaceId: wsId, text, askedAt: Date.now(), status: 'sending' },
        })
        try {
          const { id } = await api.ask(text)
          dispatchChat({ type: 'ask_id', wsId, key, id })
          return true
        } catch (e) {
          dispatchChat({ type: 'ask_failed', wsId, key })
          toast.error(errorMessage(e))
          return false
        }
      },

      cancel: async () => applyState(await run(() => api.cancel())),

      upload: async (file) => {
        const wsId = currentActive()
        if (!wsId) {
          toast.error('Create a workspace before uploading audio.')
          return
        }
        const result = await run(() => api.uploadAudio(wsId, file))
        if (result) toast.info(`Transcribing ${result.file}`)
      },

      exportTranscript: async () => {
        const wsId = currentActive()
        if (!wsId) return
        const file = await run(() => api.exportTranscript(wsId))
        if (file) downloadBlob(file.blob, file.filename)
      },
    }
  }, [
    conn,
    server,
    loadError,
    activeWs,
    transcript,
    turns,
    busy,
    queued,
    scopeMode,
    modelRefreshing,
    refresh,
    run,
  ])

  return <StoreContext value={store}>{children}</StoreContext>
}
