import type {
  ApiConfigUpdate,
  ConnStatus,
  ModelName,
  ScopeBody,
  ServerEvent,
  ServerState,
  TranscriptEntry,
  Workspace,
} from '../types'
import { ApiError, type Api, type ExportedFile, type Realtime } from './types'

async function readDetail(res: Response): Promise<string> {
  try {
    const body: unknown = await res.json()
    if (body && typeof body === 'object' && 'detail' in body) {
      const detail = (body as { detail: unknown }).detail
      if (typeof detail === 'string') return detail
      // FastAPI validation errors come as a list of {msg}.
      if (Array.isArray(detail)) {
        const msgs = detail
          .map((d: unknown) =>
            d && typeof d === 'object' && 'msg' in d ? String((d as { msg: unknown }).msg) : '',
          )
          .filter(Boolean)
        if (msgs.length) return msgs.join('; ')
      }
    }
  } catch {
    /* not JSON */
  }
  return `${res.status} ${res.statusText || 'Request failed'}`
}

async function request(path: string, init?: RequestInit): Promise<Response> {
  let res: Response
  try {
    res = await fetch(path, init)
  } catch {
    throw new ApiError(0, 'Cannot reach the ReZone server.')
  }
  if (!res.ok) throw new ApiError(res.status, await readDetail(res))
  return res
}

async function json<T>(path: string, method: string, body?: unknown): Promise<T> {
  const res = await request(path, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  return (await res.json()) as T
}

function filenameFrom(disposition: string | null, fallback: string): string {
  if (!disposition) return fallback
  const star = /filename\*=UTF-8''([^;]+)/i.exec(disposition)
  if (star?.[1]) {
    try {
      return decodeURIComponent(star[1])
    } catch {
      /* fall through */
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(disposition)
  return plain?.[1] ?? fallback
}

/** WebSocket with exponential backoff reconnect. */
class WsRealtime implements Realtime {
  private socket: WebSocket | null = null
  private status: ConnStatus = 'connecting'
  private attempts = 0
  private timer: number | undefined
  private stopped = true
  private eventListeners = new Set<(event: ServerEvent) => void>()
  private statusListeners = new Set<(status: ConnStatus) => void>()

  start(): void {
    if (!this.stopped) return
    this.stopped = false
    this.connect()
  }

  stop(): void {
    this.stopped = true
    window.clearTimeout(this.timer)
    this.socket?.close()
    this.socket = null
  }

  getStatus(): ConnStatus {
    return this.status
  }

  onEvent(listener: (event: ServerEvent) => void): () => void {
    this.eventListeners.add(listener)
    return () => this.eventListeners.delete(listener)
  }

  onStatus(listener: (status: ConnStatus) => void): () => void {
    this.statusListeners.add(listener)
    return () => this.statusListeners.delete(listener)
  }

  private setStatus(status: ConnStatus): void {
    if (this.status === status) return
    this.status = status
    this.statusListeners.forEach((l) => l(status))
  }

  private connect(): void {
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws'
    const socket = new WebSocket(`${scheme}://${location.host}/ws`)
    this.socket = socket

    socket.onopen = () => {
      if (this.socket !== socket) return
      this.attempts = 0
      this.setStatus('open')
    }
    socket.onmessage = (message: MessageEvent<unknown>) => {
      if (this.socket !== socket) return
      if (typeof message.data !== 'string') return
      try {
        const event = JSON.parse(message.data) as ServerEvent
        this.eventListeners.forEach((l) => l(event))
      } catch {
        /* ignore malformed frames */
      }
    }
    socket.onclose = () => {
      if (this.socket !== socket) return
      this.socket = null
      if (this.stopped) return
      this.setStatus('reconnecting')
      const delay = Math.min(8000, 400 * 2 ** this.attempts) * (0.75 + Math.random() * 0.5)
      this.attempts += 1
      this.timer = window.setTimeout(() => this.connect(), delay)
    }
    socket.onerror = () => socket.close()
  }
}

export function createHttpApi(): Api {
  return {
    isMock: false,
    realtime: new WsRealtime(),
    getState: () => json<ServerState>('/api/state', 'GET'),
    createWorkspace: (name) => json<Workspace>('/api/workspaces', 'POST', { name }),
    activateWorkspace: (id) =>
      json<ServerState>(`/api/workspaces/${encodeURIComponent(id)}/activate`, 'POST'),
    renameWorkspace: (id, name) =>
      json<Workspace>(`/api/workspaces/${encodeURIComponent(id)}`, 'PATCH', { name }),
    deleteWorkspace: (id) =>
      json<ServerState>(`/api/workspaces/${encodeURIComponent(id)}`, 'DELETE'),
    getTranscript: (id) =>
      json<TranscriptEntry[]>(`/api/workspaces/${encodeURIComponent(id)}/transcript`, 'GET'),
    async exportTranscript(id): Promise<ExportedFile> {
      const res = await request(`/api/workspaces/${encodeURIComponent(id)}/export`)
      return {
        blob: await res.blob(),
        filename: filenameFrom(res.headers.get('Content-Disposition'), 'transcript.md'),
      }
    },
    async uploadAudio(id, file) {
      const form = new FormData()
      form.append('file', file)
      const res = await request(`/api/workspaces/${encodeURIComponent(id)}/upload`, {
        method: 'POST',
        body: form,
      })
      return (await res.json()) as { file: string }
    },
    setRecording: (on) => json<ServerState>('/api/recording', 'PUT', { on }),
    setScope: (body: ScopeBody) => json<ServerState>('/api/scope', 'PUT', body),
    setModel: (name: ModelName) => json<ServerState>('/api/model', 'PUT', { name }),
    refreshModels: () => json<ServerState>('/api/model/refresh', 'POST'),
    saveApiConfig: (update: ApiConfigUpdate) => json<ServerState>('/api/model/api', 'PUT', update),
    ask: (text) => json<{ id: string }>('/api/questions', 'POST', { text }),
    cancel: () => json<ServerState>('/api/cancel', 'POST'),
  }
}
