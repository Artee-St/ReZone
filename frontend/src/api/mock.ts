/**
 * In-browser fake of the ReZone backend (REST + WebSocket), enabled with
 * `?mock=1` or `VITE_MOCK=1`. State lives in memory and resets on reload.
 *
 * What it simulates: transcript lines arriving every few seconds while
 * recording, answers after a delay (with queueing and cancel), file upload
 * progress, scope, model switching, rename/delete, export, and error codes
 * from the contract (409/415/404/400/422).
 *
 * Model status demo. The mock starts with a missing local model and an
 * untested API key (a pretend AGNES_API_KEY), so the active model is Cloud API:
 *   - Re-check tests the API (about 0.7 s). The second press also finds the
 *     local model file.
 *   - Save the key `bad` and the API reports "Key rejected". An endpoint whose
 *     host contains `offline` gives "Cannot reach server". Any other key is
 *     accepted after about 0.7 s.
 *   - With the local model found, saving `bad` makes the active API provider
 *     unavailable, so the mock switches to Local and sends the system event.
 *   - "Remove saved key" falls back to the pretend environment key.
 * The mock never keeps a readable API key. It remembers only the "••••xxxx"
 * hint and whether the key was `bad`.
 *
 * Extra query params for testing only:
 *   mockLatency=<ms>  delay before POST /api/questions resolves (default 150).
 *                     Set it above the answer delay to exercise the case where
 *                     the `answer` event arrives before the POST response.
 *   mockModel=none    start with `model: null` (no provider). The first
 *                     Re-check creates the providers.
 *   mockKey=none      start without the pretend AGNES_API_KEY, so the API
 *                     provider is "No API key" (unconfigured).
 */
import { KEY_MAX, MODEL_MAX, MODEL_NAMES, validateEndpoint } from '../lib/model'
import type {
  ApiConfig,
  ApiConfigUpdate,
  ConnStatus,
  ModelInfo,
  ModelName,
  ProviderStatus,
  ScopeBody,
  ServerEvent,
  ServerState,
  Source,
  TranscriptEntry,
  Workspace,
} from '../types'
import { ApiError, type Api, type ExportedFile, type Realtime } from './types'

const SUPPORTED = ['.mp3', '.wav', '.m4a', '.ogg', '.flac', '.opus']

const LECTURE_LINES = [
  'A process is a program in execution, and the kernel tracks it with a process control block.',
  'The scheduler decides which ready process gets the CPU next. Round robin uses a fixed time quantum.',
  'If the quantum is too small you pay for context switches. If it is too large you lose responsiveness.',
  'A context switch saves registers and the program counter of the old process and restores those of the new one.',
  'Virtual memory gives each process its own address space, divided into fixed-size pages.',
  'The page table maps virtual pages to physical frames, and the TLB caches recent translations.',
  'A page fault happens when the page is not in memory. The OS loads it from disk and restarts the instruction.',
  'Thrashing means the system spends more time paging than executing, usually because the working sets do not fit in RAM.',
  'Mutual exclusion on a shared counter needs a lock, otherwise two threads can read the same old value.',
  'A deadlock needs four conditions: mutual exclusion, hold and wait, no preemption, and circular wait.',
  'Banker\'s algorithm checks whether granting a request keeps the system in a safe state.',
  'For next week, read chapter nine on file systems and try the inode exercise.',
]

const ANSWERS = [
  (names: string[]) =>
    `Based on ${names.join(' and ')}, the main point is that the scheduler trades responsiveness against overhead. A small time quantum feels snappy but burns time on context switches, while a large one behaves more like first come, first served.`,
  () =>
    'A page fault occurs when a process touches a virtual page that is not currently mapped to a physical frame. The OS finds the page on disk, loads it into a free frame, updates the page table, and restarts the faulting instruction.',
  () =>
    'Deadlock requires all four conditions at once: mutual exclusion, hold and wait, no preemption, and circular wait. Breaking any one of them prevents it.\n\nThe lecture also mentioned Banker\'s algorithm as a way to avoid it by only granting requests that keep the system in a safe state.',
]

const sleep = (ms: number) => new Promise<void>((r) => window.setTimeout(r, ms))

const LOCAL_FILE = 'models/Qwen3-8B-Q4_K_M.gguf'
const LABELS: Record<ModelName, string> = { local: 'Qwen3 8B Q4_K_M (local)', api: 'Agnes API' }
const DEFAULT_ENDPOINT = 'https://apihub.agnes-ai.com/v1/chat/completions'
const DEFAULT_API_MODEL = 'agnes-2.0-flash'
const TEST_MS = 700
const PROVIDER_ORDER: ModelName[] = ['local', 'api']

/** What the mock remembers about a key. Never the key itself. */
interface KeyFacts {
  hint: string
  rejected: boolean
}

function keyFacts(key: string): KeyFacts {
  return { hint: `••••${key.slice(-4)}`, rejected: key === 'bad' }
}

type ApiTest =
  | { ok: true; at: number }
  | { ok: false; at: number; title: string; detail: string }

function hostOf(endpoint: string): string {
  try {
    return new URL(endpoint).hostname
  } catch {
    return ''
  }
}

interface Job {
  id: string
  text: string
  scopeIds: string[]
}

class MockBackend {
  private workspaces: Workspace[] = []
  private activeId: string | null = null
  private scopeIds: string[] = []
  private recording = false
  private active: ModelName = 'api'
  private noModel: boolean
  private localReady = false
  private refreshes = 0
  private refreshing: Promise<ServerState> | null = null
  private apiEndpoint = DEFAULT_ENDPOINT
  private apiModel = DEFAULT_API_MODEL
  private settingsKey: KeyFacts | null = null
  // Pretends AGNES_API_KEY is set in the environment.
  private envKey: KeyFacts | null = { hint: '••••demo', rejected: false }
  private apiTest: ApiTest | null = null
  private fileProgress: { file: string; progress: number } | null = null
  private warnings: string[] = ['Running Whisper on CPU. Transcription will lag behind speech.']
  private transcripts = new Map<string, TranscriptEntry[]>()
  private queue: Job[] = []
  private current: Job | null = null
  private answerTimer: number | undefined
  private lineIndex = 0
  private nextId = 1
  private listeners = new Set<(event: ServerEvent) => void>()
  readonly askLatency: number

  constructor(askLatency: number, noModel: boolean, noEnvKey: boolean) {
    this.askLatency = askLatency
    this.noModel = noModel
    if (noEnvKey) this.envKey = null
    const now = Date.now() / 1000
    const seed = (name: string, ago: number, lines: string[], source: Workspace['source']) => {
      const id = `ws${this.nextId++}`
      this.workspaces.push({ id, name, createdAt: now - ago, source, chunkCount: lines.length })
      this.transcripts.set(
        id,
        lines.map((text, i) => ({ text, t: now - ago + i * 40, source: 'live' })),
      )
      return id
    }
    this.activeId = seed('CS 301 Operating Systems', 1800, LECTURE_LINES.slice(0, 4), 'live')
    this.lineIndex = 4
    seed('Product sync', 86400, [
      'We agreed to ship the onboarding changes behind a flag first.',
      'Maya will draft the rollout plan by Thursday.',
    ], 'live')
    seed('Reading group', 172800, [], 'none')
    this.recording = true

    window.setInterval(() => this.tickTranscript(), 3200)
    window.setInterval(() => {
      if (this.recording || this.current || this.fileProgress) this.emitState()
    }, 500)
  }

  subscribe(listener: (event: ServerEvent) => void): () => void {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }

  private emit(event: ServerEvent): void {
    this.listeners.forEach((l) => l(event))
  }

  snapshot(): ServerState {
    return structuredClone({
      workspaces: this.workspaces,
      activeId: this.activeId,
      scopeIds: this.scopeIds,
      recording: this.recording,
      processing: this.current !== null,
      queue: this.queue.map((j) => ({ text: j.text })),
      model: this.modelInfo(),
      fileProgress: this.fileProgress,
      warnings: this.warnings,
    })
  }

  emitState(): void {
    this.emit({ type: 'state', data: this.snapshot() })
  }

  // Model status. Computed from cached facts, like the real server.

  private apiKeyFacts(): KeyFacts | null {
    return this.settingsKey ?? this.envKey
  }

  private providers(): ProviderStatus[] {
    const local: ProviderStatus = this.localReady
      ? {
          name: 'local',
          state: 'ready',
          available: true,
          title: 'Ready',
          detail: `The model file ${LOCAL_FILE} was found.`,
          checkedAt: null,
        }
      : {
          name: 'local',
          state: 'missing',
          available: false,
          title: 'Model file not found',
          detail: `Expected a GGUF model file at ${LOCAL_FILE}. Put the file there, then re-check.`,
          checkedAt: null,
        }

    const key = this.apiKeyFacts()
    const test = this.apiTest
    let api: ProviderStatus
    if (!key) {
      api = {
        name: 'api',
        state: 'unconfigured',
        available: false,
        title: 'No API key',
        detail: 'Add an API key in the API settings, or set the AGNES_API_KEY environment variable.',
        checkedAt: null,
      }
    } else if (!test) {
      api = {
        name: 'api',
        state: 'unverified',
        available: true,
        title: 'Key saved, not tested',
        detail: 'The key has not been tried against the server yet. Re-check to test the connection.',
        checkedAt: null,
      }
    } else if (test.ok) {
      api = {
        name: 'api',
        state: 'ready',
        available: true,
        title: 'Connected',
        detail: 'The server accepted the key.',
        checkedAt: test.at,
      }
    } else {
      api = {
        name: 'api',
        state: 'error',
        available: false,
        title: test.title,
        detail: test.detail,
        checkedAt: test.at,
      }
    }
    return [local, api]
  }

  private apiConfig(): ApiConfig {
    const key = this.apiKeyFacts()
    return {
      endpoint: this.apiEndpoint,
      model: this.apiModel,
      hasKey: key !== null,
      keyHint: key?.hint ?? '',
      keySource: this.settingsKey ? 'settings' : this.envKey ? 'env' : 'none',
    }
  }

  private modelInfo(): ModelInfo | null {
    if (this.noModel) return null
    const providers = this.providers()
    return {
      active: this.active,
      label: LABELS[this.active],
      available: providers.filter((p) => p.available).map((p) => p.name),
      providers,
      apiConfig: this.apiConfig(),
    }
  }

  /** The connection test the real server runs against the API endpoint. */
  private async testApi(): Promise<void> {
    const key = this.apiKeyFacts()
    if (!key) {
      this.apiTest = null
      return
    }
    await sleep(TEST_MS)
    const at = Date.now() / 1000
    const host = hostOf(this.apiEndpoint)
    if (host.includes('offline')) {
      this.apiTest = {
        ok: false,
        at,
        title: 'Cannot reach server',
        detail: `Could not connect to ${host}. Check the endpoint and your network connection.`,
      }
    } else if (key.rejected) {
      this.apiTest = {
        ok: false,
        at,
        title: 'Key rejected',
        detail: 'The server answered 401 and does not accept this key. Save a different key in the API settings.',
      }
    } else {
      this.apiTest = { ok: true, at }
    }
  }

  /** Never switches while the active provider is available. */
  private autoSwitch(): void {
    const providers = this.providers()
    const current = providers.find((p) => p.name === this.active)
    if (current?.available) return
    const next = PROVIDER_ORDER.find((n) => providers.find((p) => p.name === n)?.available)
    if (!next) return
    const old = this.active
    this.active = next
    this.emit({
      type: 'system',
      level: 'info',
      text: `Switched to ${LABELS[next]} because ${LABELS[old]} is unavailable.`,
    })
  }

  refreshModels(): Promise<ServerState> {
    this.refreshing ??= (async () => {
      try {
        await sleep(400)
        this.refreshes += 1
        this.noModel = false
        // The local model file shows up on the second re-check.
        if (this.refreshes >= 2) this.localReady = true
        await this.testApi()
        this.autoSwitch()
        this.emitState()
        return this.snapshot()
      } finally {
        this.refreshing = null
      }
    })()
    return this.refreshing
  }

  async saveApiConfig(update: ApiConfigUpdate): Promise<ServerState> {
    if (this.noModel) throw new ApiError(409, 'No model provider is set up. Re-check models first.')
    const endpoint = update.endpoint?.trim()
    const model = update.model?.trim()
    const apiKey = update.apiKey
    if (endpoint !== undefined) {
      const problem = validateEndpoint(endpoint)
      if (problem) throw new ApiError(422, `endpoint: ${problem}`)
    }
    if (model !== undefined && (model.length < 1 || model.length > MODEL_MAX))
      throw new ApiError(422, `model must be 1 to ${MODEL_MAX} characters.`)
    if (apiKey !== undefined) {
      if (apiKey.length < 1 || apiKey.length > KEY_MAX)
        throw new ApiError(422, `apiKey must be 1 to ${KEY_MAX} characters.`)
      if (/[\s\p{Cc}]/u.test(apiKey))
        throw new ApiError(422, 'apiKey must not contain whitespace or control characters.')
    }

    if (endpoint !== undefined) this.apiEndpoint = endpoint
    if (model !== undefined) this.apiModel = model
    if (update.clearKey) this.settingsKey = null
    if (apiKey !== undefined) this.settingsKey = keyFacts(apiKey)

    this.apiTest = null
    await this.testApi()
    this.autoSwitch()
    this.emitState()
    return this.snapshot()
  }

  /** Throws the 409 the real server sends when the active provider cannot be used. */
  private assertActiveUsable(): void {
    if (this.noModel) throw new ApiError(409, 'No model is available. Re-check models and try again.')
    const status = this.providers().find((p) => p.name === this.active)
    if (status && !status.available)
      throw new ApiError(409, `${LABELS[this.active]} is unavailable: ${status.detail}`)
  }

  private ws(id: string): Workspace {
    const ws = this.workspaces.find((w) => w.id === id)
    if (!ws) throw new ApiError(404, 'Workspace not found.')
    return ws
  }

  private addEntry(wsId: string, text: string, source: string): void {
    const ws = this.ws(wsId)
    const entry: TranscriptEntry = { text, t: Date.now() / 1000, source }
    const list = this.transcripts.get(wsId) ?? []
    list.push(entry)
    this.transcripts.set(wsId, list)
    ws.chunkCount += 1
    ws.source = ws.source === 'none' ? (source === 'live' ? 'live' : 'file') : ws.source
    if (ws.source === 'live' && source !== 'live') ws.source = 'both'
    if (ws.source === 'file' && source === 'live') ws.source = 'both'
    this.emit({ type: 'transcript', workspaceId: wsId, entry })
  }

  private tickTranscript(): void {
    if (!this.recording || !this.activeId) return
    const text = LECTURE_LINES[this.lineIndex % LECTURE_LINES.length]
    this.lineIndex += 1
    if (text) this.addEntry(this.activeId, text, 'live')
    this.emitState()
  }

  // REST handlers

  createWorkspace(name: string): Workspace {
    const base = name.trim() || 'Untitled'
    let candidate = base
    for (let n = 2; this.workspaces.some((w) => w.name === candidate); n++) candidate = `${base} (${n})`
    const ws: Workspace = {
      id: `ws${this.nextId++}`,
      name: candidate,
      createdAt: Date.now() / 1000,
      source: 'none',
      chunkCount: 0,
    }
    this.workspaces.push(ws)
    this.transcripts.set(ws.id, [])
    this.activeId = ws.id
    this.recording = true
    this.emitState()
    return structuredClone(ws)
  }

  activate(id: string): ServerState {
    this.ws(id)
    this.activeId = id
    this.emitState()
    return this.snapshot()
  }

  rename(id: string, name: string): Workspace {
    const ws = this.ws(id)
    const next = name.trim()
    if (!next) throw new ApiError(422, 'Name must not be empty.')
    if (this.workspaces.some((w) => w.id !== id && w.name === next))
      throw new ApiError(409, `A workspace named "${next}" already exists.`)
    ws.name = next
    this.emitState()
    return structuredClone(ws)
  }

  remove(id: string): ServerState {
    this.ws(id)
    this.workspaces = this.workspaces.filter((w) => w.id !== id)
    this.transcripts.delete(id)
    this.scopeIds = this.scopeIds.filter((s) => s !== id)
    if (this.activeId === id) {
      this.activeId = this.workspaces[0]?.id ?? null
      if (!this.activeId) this.recording = false
    }
    this.emitState()
    return this.snapshot()
  }

  transcript(id: string): TranscriptEntry[] {
    this.ws(id)
    return structuredClone(this.transcripts.get(id) ?? [])
  }

  export(id: string): ExportedFile {
    const ws = this.ws(id)
    const entries = this.transcripts.get(id) ?? []
    if (!entries.length) throw new ApiError(404, 'The transcript is empty.')
    const body = entries
      .map((e) => `- ${new Date(e.t * 1000).toLocaleTimeString()} ${e.text}`)
      .join('\n')
    const blob = new Blob([`# ${ws.name}\n\n${body}\n`], { type: 'text/markdown' })
    return { blob, filename: `${ws.name.replace(/[^\w-]+/g, '_')}.md` }
  }

  upload(id: string, file: File): { file: string } {
    this.ws(id)
    if (this.fileProgress) throw new ApiError(409, 'A file is already being processed.')
    const dot = file.name.lastIndexOf('.')
    const ext = dot >= 0 ? file.name.slice(dot).toLowerCase() : ''
    if (!SUPPORTED.includes(ext))
      throw new ApiError(415, `Unsupported file type. Use ${SUPPORTED.join(', ')}.`)
    const name = file.name
    this.fileProgress = { file: name, progress: 0 }
    let step = 0
    const steps = 10
    const run = () => {
      step += 1
      if (step % 2 === 0) {
        const text = LECTURE_LINES[(this.lineIndex + step) % LECTURE_LINES.length]
        if (text && this.workspaces.some((w) => w.id === id)) this.addEntry(id, text, `file:${name}`)
      }
      if (step >= steps) {
        this.fileProgress = null
        this.emit({ type: 'system', level: 'info', text: `Finished transcribing ${name}.` })
      } else {
        this.fileProgress = { file: name, progress: step / steps }
        window.setTimeout(run, 700)
      }
      this.emitState()
    }
    window.setTimeout(run, 700)
    this.emitState()
    return { file: name }
  }

  setRecording(on: boolean): ServerState {
    if (on && !this.activeId) throw new ApiError(409, 'Create a workspace first.')
    this.recording = on
    this.emitState()
    return this.snapshot()
  }

  setScope(body: ScopeBody): ServerState {
    if ('all' in body) this.scopeIds = this.workspaces.map((w) => w.id)
    else this.scopeIds = body.ids.filter((id) => this.workspaces.some((w) => w.id === id))
    this.emitState()
    return this.snapshot()
  }

  setModel(name: ModelName): ServerState {
    if (name !== 'local' && name !== 'api') throw new ApiError(400, 'Unknown model.')
    if (this.noModel) throw new ApiError(409, 'No model is available. Re-check models and try again.')
    const status = this.providers().find((p) => p.name === name)
    if (status && !status.available)
      throw new ApiError(409, `${MODEL_NAMES[name]} is unavailable: ${status.detail}`)
    this.active = name
    this.emitState()
    return this.snapshot()
  }

  ask(text: string): { id: string } {
    if (!this.activeId) throw new ApiError(409, 'Create a workspace first.')
    this.assertActiveUsable()
    const scope = this.scopeIds.length ? [...this.scopeIds] : [this.activeId]
    const job: Job = { id: `q${this.nextId++}`, text, scopeIds: scope }
    if (this.current) this.queue.push(job)
    else this.start(job)
    this.emitState()
    return { id: job.id }
  }

  private start(job: Job): void {
    this.current = job
    const delay = 2200 + Math.random() * 1500
    this.answerTimer = window.setTimeout(() => this.finish(job), delay)
  }

  private finish(job: Job): void {
    const names = job.scopeIds
      .map((id) => this.workspaces.find((w) => w.id === id)?.name)
      .filter((n): n is string => Boolean(n))
    const sources: Source[] = []
    for (const id of job.scopeIds) {
      const ws = this.workspaces.find((w) => w.id === id)
      const entries = this.transcripts.get(id) ?? []
      for (const e of entries.slice(-2)) {
        if (ws) sources.push({ workspace: ws.name, text: e.text, t: e.t })
      }
    }
    const make = ANSWERS[(Number(job.id.slice(1)) || 0) % ANSWERS.length]
    this.current = null
    this.emit({
      type: 'answer',
      id: job.id,
      text: make ? make(names) : 'No answer.',
      sources: sources.slice(0, 3),
      scopeNames: names,
    })
    this.advance()
  }

  private advance(): void {
    const next = this.queue.shift()
    if (next) this.start(next)
    this.emitState()
  }

  cancel(): ServerState {
    if (this.current) {
      window.clearTimeout(this.answerTimer)
      const id = this.current.id
      this.current = null
      this.emit({ type: 'answer_cancelled', id })
      this.advance()
    }
    return this.snapshot()
  }
}

class MockRealtime implements Realtime {
  private status: ConnStatus = 'connecting'
  private statusListeners = new Set<(s: ConnStatus) => void>()
  private eventListeners = new Set<(e: ServerEvent) => void>()
  private unsubscribe: (() => void) | null = null
  private timer: number | undefined

  constructor(private readonly backend: MockBackend) {}

  start(): void {
    window.clearTimeout(this.timer)
    this.timer = window.setTimeout(() => {
      this.unsubscribe?.()
      this.unsubscribe = this.backend.subscribe((e) => this.eventListeners.forEach((l) => l(e)))
      this.set('open')
      this.backend.emitState()
    }, 250)
  }

  stop(): void {
    window.clearTimeout(this.timer)
    this.unsubscribe?.()
    this.unsubscribe = null
  }

  getStatus(): ConnStatus {
    return this.status
  }

  onEvent(listener: (e: ServerEvent) => void): () => void {
    this.eventListeners.add(listener)
    return () => this.eventListeners.delete(listener)
  }

  onStatus(listener: (s: ConnStatus) => void): () => void {
    this.statusListeners.add(listener)
    return () => this.statusListeners.delete(listener)
  }

  private set(status: ConnStatus): void {
    this.status = status
    this.statusListeners.forEach((l) => l(status))
  }
}

export function createMockApi(): Api {
  const params = new URLSearchParams(location.search)
  const latency = Number(params.get('mockLatency') ?? 150)
  const backend = new MockBackend(
    Number.isFinite(latency) ? latency : 150,
    params.get('mockModel') === 'none',
    params.get('mockKey') === 'none',
  )
  const lag = async <T>(fn: () => T, ms = 120): Promise<T> => {
    await sleep(ms)
    return fn()
  }
  return {
    isMock: true,
    realtime: new MockRealtime(backend),
    getState: () => lag(() => backend.snapshot()),
    createWorkspace: (name) => lag(() => backend.createWorkspace(name)),
    activateWorkspace: (id) => lag(() => backend.activate(id)),
    renameWorkspace: (id, name) => lag(() => backend.rename(id, name)),
    deleteWorkspace: (id) => lag(() => backend.remove(id)),
    getTranscript: (id) => lag(() => backend.transcript(id)),
    exportTranscript: (id) => lag(() => backend.export(id)),
    uploadAudio: (id, file) => lag(() => backend.upload(id, file)),
    setRecording: (on) => lag(() => backend.setRecording(on)),
    setScope: (body) => lag(() => backend.setScope(body)),
    setModel: (name) => lag(() => backend.setModel(name)),
    refreshModels: () => backend.refreshModels(),
    saveApiConfig: (update) => backend.saveApiConfig(update),
    // The server accepts the question at once, but the response can arrive after
    // the answer event when latency is high. This exercises the race.
    ask: async (text) => {
      const result = backend.ask(text)
      await sleep(backend.askLatency)
      return result
    },
    cancel: () => lag(() => backend.cancel()),
  }
}
