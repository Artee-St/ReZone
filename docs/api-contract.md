# ReZone web API contract

Shared contract between `assistant/server.py` (FastAPI backend) and `frontend/` (React client). Change it only by editing this file and telling both sides.

Backend: `http://127.0.0.1:8765`. REST under `/api`, one WebSocket at `/ws`. JSON everywhere, camelCase keys. In dev, Vite proxies `/api` and `/ws` to the backend. In production the backend serves `frontend/dist` at `/`.

## Types

```ts
type Workspace = { id: string; name: string; createdAt: number /* epoch s */; source: "none"|"live"|"file"|"both"; chunkCount: number }
type TranscriptEntry = { text: string; t: number /* epoch seconds, wall clock; render as local time */; source: string /* "live" | "file:<name>" */ }
type Source = { workspace: string; text: string; t: number /* epoch s */ }
type ProviderName = "local" | "api"
type ProviderState = "ready" | "unverified" | "unconfigured" | "missing" | "error"
type ProviderStatus = {
  name: ProviderName
  state: ProviderState
  available: boolean           // selectable and usable: state is "ready" or "unverified"
  title: string                // short UI text, e.g. "Ready", "Key saved, not tested", "No API key"
  detail: string               // one or two plain sentences: what is wrong and how to fix it
  checkedAt: number | null     // epoch s of the last live connection test (api only), else null
}
type ApiConfig = {
  endpoint: string             // chat-completions URL
  model: string
  hasKey: boolean
  keyHint: string              // "" or "••••" + last 4 chars. The full key is never returned.
  keySource: "settings" | "env" | "none"   // settings.json wins over AGNES_API_KEY
}
type ModelInfo = {
  active: ProviderName
  label: string
  available: ProviderName[]    // names whose ProviderStatus.available is true
  providers: ProviderStatus[]  // always both, order: local, api
  apiConfig: ApiConfig
}
type State = {
  workspaces: Workspace[]
  activeId: string | null
  scopeIds: string[]            // [] means "current workspace only"
  recording: boolean
  processing: boolean           // a question is being answered
  queue: { text: string }[]     // pending questions, not including the one in progress
  model: ModelInfo | null       // null if no provider could be created
  fileProgress: { file: string; progress: number /* 0..1 */ } | null
  warnings: string[]            // startup warnings from validate_environment()
}
```

## REST

| Method and path | Body | Result | Effect |
|---|---|---|---|
| `GET /api/state` | | `State` | |
| `POST /api/workspaces` | `{name}` | `Workspace` | Create, activate, start recording (same as TUI `/new`). Name is auto-suffixed if taken. |
| `POST /api/workspaces/{id}/activate` | | `State` | Switch active workspace. Recording continues and follows the new active workspace. |
| `PATCH /api/workspaces/{id}` | `{name}` | `Workspace` | Rename. 409 if the name is taken. |
| `DELETE /api/workspaces/{id}` | | `State` | Delete workspace and its Chroma collection. Removes it from scope. |
| `GET /api/workspaces/{id}/transcript` | | `TranscriptEntry[]` | In-memory log for this session only (empty after a restart). |
| `GET /api/workspaces/{id}/export` | | `text/markdown` download | Same format as the TUI `/export`. 404 if the transcript is empty. |
| `POST /api/workspaces/{id}/upload` | multipart `file` | `{file: string}` | Start ingestion into that workspace. 409 if one is already running. 415 for unsupported extensions (`FileIngestion.SUPPORTED_EXTENSIONS`). |
| `PUT /api/recording` | `{on: boolean}` | `State` | Start or stop the mic. Starting needs an active workspace (409 otherwise). |
| `PUT /api/scope` | `{ids: string[]}` or `{all: true}` | `State` | `ids: []` resets to current workspace only. |
| `PUT /api/model` | `{name: "local"\|"api"}` | `State` | 400 unknown, 409 if that provider is unavailable. The 409 `detail` is `"<Provider> is unavailable: <ProviderStatus.detail>"`. |
| `POST /api/model/refresh` | | `State` | Re-check both providers: local file present, API connection test. Re-creates providers if none exist. Synchronous, takes at most about 8 s. See "Model status". |
| `PUT /api/model/api` | `{endpoint?, model?, apiKey?, clearKey?}` | `State` | Save API settings to `settings.json`, apply them to the running provider, then run the connection test (synchronous). Omitted fields stay unchanged. `clearKey: true` removes the saved key (the env key, if any, applies again). 422 on invalid values, with the field name in `detail`. |
| `POST /api/questions` | `{text}` | `{id: string}` | Ask against the current scope. Runs now if idle, else queues. 409 with no model or no workspace. The answer arrives over the WebSocket. |
| `POST /api/cancel` | | `State` | Cancel the in-progress question. |

Errors use FastAPI's `{detail: string}` with the status codes above.

## WebSocket `/ws` (server to client only)

Every message is `{type, ...}`.

- `{type:"state", data: State}`: sent on connect, after every state change, and at least every 0.5 s while recording, processing or ingesting (so `fileProgress` stays live).
- `{type:"transcript", workspaceId, entry: TranscriptEntry}`: pushed from the indexing callback as each chunk is indexed (no polling).
- `{type:"answer", id, text, sources: Source[], scopeNames: string[]}`
- `{type:"answer_cancelled", id}`
- `{type:"answer_error", id, message}`
- `{type:"system", level: "info"|"error", text}`: for things like ingestion finished or failed.

`id` is the value returned by `POST /api/questions`. Chat history is kept by the client (in memory, and `localStorage` per workspace). The server stores none.

## Model status

Statuses are computed on every `State`, without network I/O, from cached facts. Only `POST /api/model/refresh`, `PUT /api/model/api`, and one background test after startup (only when a key is set) touch the network.

| name | state | available | title | when |
|---|---|---|---|---|
| local | `ready` | yes | `Ready` | GGUF file exists |
| local | `missing` | no | `Model file not found` | file absent. `detail` names the expected path and says to put a GGUF file there, then re-check |
| api | `unconfigured` | no | `No API key` | no real key (empty or the `"yourkey"` placeholder) |
| api | `unverified` | yes | `Key saved, not tested` | key set, never tested. Also `Key saved, could not test` when the test was inconclusive (the server has no model-list URL, answered 404/405, or the URL could not be derived) |
| api | `ready` | yes | `Connected` | last test succeeded |
| api | `error` | no | `Key rejected` (HTTP 401/403), `Cannot reach server` (DNS, connect, TLS, timeout, redirect), `Server error` (5xx) | last test failed. `detail` has the reason |

The connection test is `GET <models URL>` with `Authorization: Bearer <key>`, 6 s timeout, redirects not followed (so the key never goes to another host). The models URL is the endpoint with a trailing `/chat/completions` replaced by `/models`. Any other endpoint shape gives an inconclusive result.

After a refresh or an API save, if the active provider is not available and another one is, the service switches to the first available (order local, api) and sends `{type:"system", level:"info", text:"Switched to <label> because <old label> is unavailable."}`. It never switches while the active provider is available.

`ask` returns 409 with `"<label> is unavailable: <detail>"` when the active provider is not available.

The startup warning `LLM model not found at ...` is no longer put in `State.warnings`. The local provider status replaces it, and it stays correct after a refresh.

## API key handling

- The key is write-only. It is never returned by any endpoint, never put in an event, error message or log line. Only `keyHint` is shown.
- It is stored in `settings.json` in the project root (git-ignored), written atomically, owner-only permissions on a best-effort basis. The frontend never stores it (no `localStorage`) and clears the field after saving.
- `endpoint` must be `https://`, or `http://` only for `localhost`, `127.0.0.1` or `::1` (local OpenAI-compatible servers). It must have a host. `model` is 1 to 200 characters. `apiKey` is 1 to 512 characters, no whitespace or control characters.

## Constraints

- Bind to `127.0.0.1` only.
- Reject any request or WebSocket whose `Origin` header is present and is not `http://localhost:<port>` or `http://127.0.0.1:<port>` (this includes the Vite dev port 5173). This blocks other web pages from driving the mic.
- Answers are not token-streamed. `RAGPipeline.ask` returns the full text.
