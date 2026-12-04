// Types mirror docs/api-contract.md. Keep them in sync with that file.

export type WorkspaceSource = 'none' | 'live' | 'file' | 'both'

export interface Workspace {
  id: string
  name: string
  /** epoch seconds */
  createdAt: number
  source: WorkspaceSource
  chunkCount: number
}

export interface TranscriptEntry {
  text: string
  /** epoch seconds, wall clock */
  t: number
  /** "live" or "file:<name>" */
  source: string
}

export interface Source {
  workspace: string
  text: string
  /** epoch seconds */
  t: number
}

export type ModelName = 'local' | 'api'

export type ProviderState = 'ready' | 'unverified' | 'unconfigured' | 'missing' | 'error'

export interface ProviderStatus {
  name: ModelName
  state: ProviderState
  /** Selectable and usable: state is "ready" or "unverified". */
  available: boolean
  /** Short UI text, e.g. "Ready", "Key saved, not tested", "No API key". */
  title: string
  /** One or two plain sentences: what is wrong and how to fix it. */
  detail: string
  /** epoch seconds of the last live connection test (api only), else null */
  checkedAt: number | null
}

export type KeySource = 'settings' | 'env' | 'none'

export interface ApiConfig {
  /** chat-completions URL */
  endpoint: string
  model: string
  hasKey: boolean
  /** "" or "••••" + last 4 characters. The full key is never returned. */
  keyHint: string
  /** settings.json wins over the AGNES_API_KEY environment variable */
  keySource: KeySource
}

export interface ModelInfo {
  active: ModelName
  label: string
  /** names whose ProviderStatus.available is true */
  available: ModelName[]
  /** both providers, order: local, api */
  providers: ProviderStatus[]
  apiConfig: ApiConfig
}

/** Body of PUT /api/model/api. Omitted fields stay unchanged. */
export interface ApiConfigUpdate {
  endpoint?: string
  model?: string
  /** Write-only. Lives only in the input and the request. */
  apiKey?: string
  /** Remove the saved key. A key from the environment, if any, applies again. */
  clearKey?: boolean
}

export type SaveApiResult =
  | { ok: true; model: ModelInfo | null }
  | { ok: false; status: number; message: string }

export interface FileProgress {
  file: string
  /** 0..1 */
  progress: number
}

/** `State` in the contract. Renamed to avoid confusion with React state. */
export interface ServerState {
  workspaces: Workspace[]
  activeId: string | null
  /** [] means "current workspace only" */
  scopeIds: string[]
  recording: boolean
  processing: boolean
  queue: { text: string }[]
  model: ModelInfo | null
  fileProgress: FileProgress | null
  warnings: string[]
}

export type ScopeBody = { ids: string[] } | { all: true }

export type ServerEvent =
  | { type: 'state'; data: ServerState }
  | { type: 'transcript'; workspaceId: string; entry: TranscriptEntry }
  | { type: 'answer'; id: string; text: string; sources: Source[]; scopeNames: string[] }
  | { type: 'answer_cancelled'; id: string }
  | { type: 'answer_error'; id: string; message: string }
  | { type: 'system'; level: 'info' | 'error'; text: string }

export type ConnStatus = 'connecting' | 'open' | 'reconnecting'

/** One question and its answer, kept client-side per workspace. */
export type TurnStatus = 'sending' | 'waiting' | 'done' | 'cancelled' | 'error'

export interface Turn {
  /** Local key, stable from the moment the user presses send. */
  key: string
  /** Server id from POST /api/questions. Unset until the POST resolves. */
  id?: string
  workspaceId: string
  text: string
  /** epoch ms */
  askedAt: number
  status: TurnStatus
  answer?: { text: string; sources: Source[]; scopeNames: string[]; answeredAt: number }
  error?: string
}
