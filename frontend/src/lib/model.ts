import type { ModelInfo, ModelName, ProviderState, ProviderStatus } from '../types'

export const MODEL_NAMES: Record<ModelName, string> = { local: 'Local', api: 'Cloud API' }

/** Colour class of a status. The words always come with it, never the colour alone. */
export type Tone = 'ok' | 'warn' | 'bad'

export function toneOf(state: ProviderState): Tone {
  switch (state) {
    case 'ready':
      return 'ok'
    case 'unverified':
    case 'unconfigured':
      return 'warn'
    case 'error':
    case 'missing':
      return 'bad'
  }
}

export function providerOf(model: ModelInfo | null, name: ModelName): ProviderStatus | null {
  return model?.providers.find((p) => p.name === name) ?? null
}

/** Status of the provider the server is set to use. */
export function activeProvider(model: ModelInfo | null): ProviderStatus | null {
  return model ? providerOf(model, model.active) : null
}

/** Short status word for the header chip. The menu shows the full `title` and `detail`. */
export function chipWord(provider: ProviderStatus | null): string {
  if (!provider) return 'Unknown'
  switch (provider.state) {
    case 'unverified':
      return 'Not tested'
    case 'missing':
      return 'No model file'
    default:
      return provider.title
  }
}

export interface SendBlock {
  tone: Tone
  /** "Cloud API: Key rejected" */
  headline: string
  /** The provider's `detail`, or an explanation when there is no model. */
  detail: string
}

/** True when the provider the server is set to use can answer questions. */
export function activeUsable(model: ModelInfo | null): boolean {
  if (!model) return false
  const provider = activeProvider(model)
  return provider ? provider.available : model.available.includes(model.active)
}

/** Why a question cannot be sent right now, or null when it can. */
export function sendBlock(model: ModelInfo | null): SendBlock | null {
  if (!model) {
    return {
      tone: 'bad',
      headline: 'No model',
      detail: 'The server could not set up a local or cloud model. Re-check models to try again.',
    }
  }
  if (activeUsable(model)) return null
  const provider = activeProvider(model)
  return {
    tone: provider ? toneOf(provider.state) : 'bad',
    headline: `${MODEL_NAMES[model.active]}: ${provider?.title ?? 'Unavailable'}`,
    detail: provider?.detail ?? 'This model cannot be used right now. Pick another one or re-check.',
  }
}

/** One short phrase for screen readers and tooltips, e.g. "Cloud API: Key rejected". */
export function statusPhrase(model: ModelInfo | null): string {
  if (!model) return 'No model'
  const provider = activeProvider(model)
  return `${MODEL_NAMES[model.active]}: ${provider?.title ?? 'Unknown'}`
}

// Validation below mirrors "API key handling" in docs/api-contract.md.

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]', '::1'])
export const MODEL_MAX = 200
export const KEY_MAX = 512

export function validateEndpoint(raw: string): string | null {
  const value = raw.trim()
  if (!value) return 'Enter the chat-completions URL.'
  let url: URL
  try {
    url = new URL(value)
  } catch {
    return 'Enter a full URL, for example https://host/v1/chat/completions.'
  }
  if (url.protocol !== 'https:' && url.protocol !== 'http:') return 'The URL must start with https://.'
  if (!url.hostname) return 'The URL needs a host name.'
  if (url.protocol === 'http:' && !LOCAL_HOSTS.has(url.hostname)) {
    return 'Plain http:// is only allowed for localhost, 127.0.0.1 and ::1. Use https:// for other hosts.'
  }
  return null
}

export function validateModel(raw: string): string | null {
  const value = raw.trim()
  if (!value) return 'Enter a model name.'
  if (value.length > MODEL_MAX) return `The model name can be at most ${MODEL_MAX} characters.`
  return null
}

/** `raw` is what was typed. Leading and trailing blanks are ignored, as a paste often has them. */
export function validateKey(raw: string): string | null {
  const value = raw.trim()
  if (!value) return null
  if (value.length > KEY_MAX) return `The key can be at most ${KEY_MAX} characters.`
  if (/[\s\p{Cc}]/u.test(value)) return 'The key must not contain spaces, tabs or line breaks.'
  return null
}

export type ApiField = 'endpoint' | 'model' | 'apiKey'

/** Replaces every occurrence of `secret` in `text`, in case a server message echoes it. */
export function redact(text: string, secret: string | undefined): string {
  return secret ? text.split(secret).join('••••') : text
}

/** Which field a server 422 `detail` is about. The contract puts the field name in the text. */
export function fieldOfDetail(detail: string): ApiField | null {
  const text = detail.toLowerCase()
  const hits: [ApiField, number][] = [
    ['endpoint', text.search(/\bendpoint\b/)],
    ['model', text.search(/\bmodel\b/)],
    ['apiKey', text.search(/\bapi[\s_-]?key\b|\bkey\b/)],
  ]
  const found = hits.filter(([, at]) => at >= 0).sort((a, b) => a[1] - b[1])
  return found[0]?.[0] ?? null
}
