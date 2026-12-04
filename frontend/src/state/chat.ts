import type { ServerEvent, Turn } from '../types'
import { listKeys, readJSON, removeKey, writeJSON } from './storage'
import { api } from '../api'

type AnswerEvent = Extract<ServerEvent, { type: 'answer' | 'answer_cancelled' | 'answer_error' }>

export interface ChatState {
  byWs: Record<string, Turn[]>
  /** Answer events that arrived before POST /api/questions resolved, by server id. */
  orphans: Record<string, AnswerEvent>
}

export type ChatAction =
  | { type: 'load'; wsId: string; turns: Turn[] }
  | { type: 'ask'; turn: Turn }
  | { type: 'ask_id'; wsId: string; key: string; id: string }
  | { type: 'ask_failed'; wsId: string; key: string }
  | { type: 'event'; event: AnswerEvent }
  | { type: 'forget'; wsId: string }
  | { type: 'server_idle'; before: number }

export const initialChat: ChatState = { byWs: {}, orphans: {} }

const MAX_TURNS = 200
const MAX_ORPHANS = 20
const STALE_MESSAGE = 'No answer arrived. The connection was interrupted. Ask again.'

function applyEvent(turn: Turn, event: AnswerEvent): Turn {
  switch (event.type) {
    case 'answer':
      return {
        ...turn,
        status: 'done',
        answer: {
          text: event.text,
          sources: event.sources,
          scopeNames: event.scopeNames,
          answeredAt: Date.now(),
        },
      }
    case 'answer_cancelled':
      return { ...turn, status: 'cancelled' }
    case 'answer_error':
      return { ...turn, status: 'error', error: event.message }
  }
}

function mapTurns(state: ChatState, wsId: string, fn: (turns: Turn[]) => Turn[]): ChatState {
  const current = state.byWs[wsId]
  if (!current) return state
  return { ...state, byWs: { ...state.byWs, [wsId]: fn(current) } }
}

export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  switch (action.type) {
    case 'load': {
      // A question that was still being sent when the page closed is lost.
      // An answer that arrived before the history was loaded is applied now.
      const orphans = { ...state.orphans }
      const turns = action.turns.map((t) => {
        if (t.status === 'sending')
          return { ...t, status: 'error' as const, error: 'The question was not sent.' }
        const orphan = t.id ? orphans[t.id] : undefined
        if (t.id && orphan) {
          delete orphans[t.id]
          return applyEvent(t, orphan)
        }
        return t
      })
      return { ...state, orphans, byWs: { ...state.byWs, [action.wsId]: turns } }
    }

    case 'ask': {
      const wsId = action.turn.workspaceId
      const existing = state.byWs[wsId] ?? []
      return {
        ...state,
        byWs: { ...state.byWs, [wsId]: [...existing, action.turn].slice(-MAX_TURNS) },
      }
    }

    case 'ask_id': {
      // The answer may already have arrived over the WebSocket.
      const orphan = state.orphans[action.id]
      const next = mapTurns(state, action.wsId, (turns) =>
        turns.map((t) => {
          if (t.key !== action.key) return t
          const withId: Turn = { ...t, id: action.id, status: 'waiting' }
          return orphan ? applyEvent(withId, orphan) : withId
        }),
      )
      if (!orphan) return next
      const { [action.id]: _used, ...rest } = next.orphans
      return { ...next, orphans: rest }
    }

    case 'ask_failed':
      return mapTurns(state, action.wsId, (turns) => turns.filter((t) => t.key !== action.key))

    case 'event': {
      const { event } = action
      let matched = false
      const byWs: Record<string, Turn[]> = {}
      for (const [wsId, turns] of Object.entries(state.byWs)) {
        if (!turns.some((t) => t.id === event.id)) {
          byWs[wsId] = turns
          continue
        }
        matched = true
        byWs[wsId] = turns.map((t) => (t.id === event.id ? applyEvent(t, event) : t))
      }
      if (matched) return { ...state, byWs }
      const orphans = { ...state.orphans, [event.id]: event }
      const ids = Object.keys(orphans)
      if (ids.length > MAX_ORPHANS) {
        for (const id of ids.slice(0, ids.length - MAX_ORPHANS)) delete orphans[id]
      }
      return { ...state, orphans }
    }

    case 'forget': {
      const { [action.wsId]: _gone, ...rest } = state.byWs
      return { ...state, byWs: rest }
    }

    case 'server_idle': {
      // The server has nothing running or queued, so a turn that has been
      // waiting for a while lost its answer (page reload or WebSocket gap).
      const stale = (t: Turn) => t.status === 'waiting' && t.askedAt < action.before
      let changed = false
      const byWs: Record<string, Turn[]> = {}
      for (const [wsId, turns] of Object.entries(state.byWs)) {
        if (!turns.some(stale)) {
          byWs[wsId] = turns
          continue
        }
        changed = true
        byWs[wsId] = turns.map((t) =>
          stale(t) ? { ...t, status: 'error' as const, error: STALE_MESSAGE } : t,
        )
      }
      return changed ? { ...state, byWs } : state
    }
  }
}

// Persistence. Mock and real data use separate keys so ids never collide.

const PREFIX = api.isMock ? 'rezone.mock.chat.' : 'rezone.chat.'

export function loadTurns(wsId: string): Turn[] {
  const value = readJSON<unknown>(PREFIX + wsId, [])
  return Array.isArray(value) ? (value as Turn[]) : []
}

export function saveTurns(wsId: string, turns: Turn[]): void {
  writeJSON(PREFIX + wsId, turns)
}

export function deleteTurns(wsId: string): void {
  removeKey(PREFIX + wsId)
}

/** Remove chat history of workspaces that no longer exist. */
export function pruneTurns(existingIds: string[]): void {
  const keep = new Set(existingIds.map((id) => PREFIX + id))
  for (const key of listKeys(PREFIX)) if (!keep.has(key)) removeKey(key)
}
