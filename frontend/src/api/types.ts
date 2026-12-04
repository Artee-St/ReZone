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

/** Live connection to the backend (WebSocket, or the in-browser fake). */
export interface Realtime {
  start(): void
  stop(): void
  getStatus(): ConnStatus
  onEvent(listener: (event: ServerEvent) => void): () => void
  onStatus(listener: (status: ConnStatus) => void): () => void
}

export interface ExportedFile {
  blob: Blob
  filename: string
}

/**
 * Everything the UI needs from the backend. The real HTTP client and the
 * in-browser mock both implement this, so components cannot tell them apart.
 */
export interface Api {
  readonly isMock: boolean
  readonly realtime: Realtime
  getState(): Promise<ServerState>
  createWorkspace(name: string): Promise<Workspace>
  activateWorkspace(id: string): Promise<ServerState>
  renameWorkspace(id: string, name: string): Promise<Workspace>
  deleteWorkspace(id: string): Promise<ServerState>
  getTranscript(id: string): Promise<TranscriptEntry[]>
  exportTranscript(id: string): Promise<ExportedFile>
  uploadAudio(id: string, file: File): Promise<{ file: string }>
  setRecording(on: boolean): Promise<ServerState>
  setScope(body: ScopeBody): Promise<ServerState>
  setModel(name: ModelName): Promise<ServerState>
  /** Re-check both providers. Takes up to about 8 s. */
  refreshModels(): Promise<ServerState>
  /** Save API settings, apply them, then test the connection. 422 on invalid values. */
  saveApiConfig(update: ApiConfigUpdate): Promise<ServerState>
  ask(text: string): Promise<{ id: string }>
  cancel(): Promise<ServerState>
}

/** Error carrying the `{detail}` message of a failed REST call. */
export class ApiError extends Error {
  readonly status: number

  constructor(status: number, detail: string) {
    super(detail)
    this.name = 'ApiError'
    this.status = status
  }
}

export function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message
  return 'Something went wrong.'
}
