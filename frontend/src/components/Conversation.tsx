import { useStickToBottom } from '../hooks/useStickToBottom'
import { formatStamp, plural } from '../lib/format'
import { Squircle } from '../squircle/Squircle'
import { useStore } from '../state/store'
import type { Turn } from '../types'
import { Icon } from './Icon'

function Thinking({ queued, sending }: { queued: number; sending: boolean }) {
  return (
    <div className="msg msg-assistant" role="status">
      <Squircle flat radius={22} surfaceClassName="bubble bubble-assistant bubble-thinking">
        <span className="dots" aria-hidden="true">
          <i />
          <i />
          <i />
        </span>
        <span className="thinking-text">
          {sending ? 'Sending' : 'Thinking'}
          {queued > 0 ? `, ${plural(queued, 'question')} queued` : ''}
        </span>
      </Squircle>
    </div>
  )
}

function Sources({ turn }: { turn: Turn }) {
  const sources = turn.answer?.sources ?? []
  if (sources.length === 0) return null
  return (
    <details className="sources">
      <summary className="sq">
        {plural(sources.length, 'source')}
        <Icon name="chevronDown" size={14} />
      </summary>
      <ul>
        {sources.map((s, i) => (
          <li key={i}>
            <div className="source-meta">
              <span className="source-ws">{s.workspace}</span>
              <time dateTime={new Date(s.t * 1000).toISOString()}>{formatStamp(s.t)}</time>
            </div>
            <p>{s.text}</p>
          </li>
        ))}
      </ul>
    </details>
  )
}

function TurnView({ turn, thinking, queued }: { turn: Turn; thinking: boolean; queued: number }) {
  return (
    <>
      <div className="msg msg-user">
        <Squircle flat radius={22} surfaceClassName="bubble bubble-user">
          {turn.text}
        </Squircle>
      </div>

      {turn.status === 'sending' || turn.status === 'waiting' ? (
        thinking ? (
          <Thinking queued={queued} sending={turn.status === 'sending'} />
        ) : (
          <div className="msg msg-assistant">
            <Squircle flat radius={22} surfaceClassName="bubble bubble-assistant bubble-note">
              {turn.status === 'sending' ? 'Sending...' : 'Waiting in the queue.'}
            </Squircle>
          </div>
        )
      ) : null}

      {turn.status === 'done' && turn.answer ? (
        <div className="msg msg-assistant">
          <Squircle flat radius={22} surfaceClassName="bubble bubble-assistant">
            {turn.answer.text}
          </Squircle>
          {turn.answer.scopeNames.length > 1 ? (
            <p className="scope-note">Across {turn.answer.scopeNames.join(', ')}</p>
          ) : null}
          <Sources turn={turn} />
        </div>
      ) : null}

      {turn.status === 'cancelled' ? (
        <div className="msg msg-assistant">
          <Squircle flat radius={22} surfaceClassName="bubble bubble-assistant bubble-note">
            Cancelled.
          </Squircle>
        </div>
      ) : null}

      {turn.status === 'error' ? (
        <div className="msg msg-assistant">
          <Squircle flat radius={22} surfaceClassName="bubble bubble-assistant bubble-error">
            {turn.error ?? 'The question failed.'}
          </Squircle>
        </div>
      ) : null}
    </>
  )
}

export function Conversation() {
  const { turns, activeWs, server, queued } = useStore()
  const last = turns[turns.length - 1]
  const stick = useStickToBottom(`${turns.length}:${last?.status}`, activeWs?.id)
  // Only the oldest unfinished turn is the one being processed.
  const firstOpen = turns.findIndex((t) => t.status === 'sending' || t.status === 'waiting')
  const processing = server?.processing ?? false

  return (
    <div className="conversation-wrap">
      <div
        ref={stick.ref}
        className="scroll conversation"
        onScroll={stick.onScroll}
        tabIndex={0}
        role="log"
        aria-live="polite"
        aria-relevant="additions"
        aria-label="Conversation"
      >
        {!activeWs ? (
          <Empty
            title="Welcome to ReZone"
            body="Create a workspace to start listening. ReZone transcribes what it hears and answers your questions about it."
          />
        ) : turns.length === 0 ? (
          <Empty
            title={`Ask about ${activeWs.name}`}
            body="Turn on recording or upload an audio file, then ask a question. Answers cite the transcript they came from."
          />
        ) : (
          <div className="thread">
            {turns.map((t, i) => (
              <TurnView
                key={t.key}
                turn={t}
                thinking={i === firstOpen && (processing || t.status === 'sending')}
                queued={i === firstOpen ? queued : 0}
              />
            ))}
          </div>
        )}
      </div>
      {!stick.atBottom && turns.length > 0 ? (
        <button
          type="button"
          className="jump-pill glass sq"
          onClick={() => stick.scrollToBottom(true)}
        >
          <Icon name="arrowDown" size={14} /> Latest
        </button>
      ) : null}
    </div>
  )
}

function Empty({ title, body }: { title: string; body: string }) {
  return (
    <div className="empty">
      <div className="empty-mark sq" aria-hidden="true">
        <Icon name="waves" size={26} />
      </div>
      <h2>{title}</h2>
      <p>{body}</p>
    </div>
  )
}
