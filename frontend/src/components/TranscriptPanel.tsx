import { useStickToBottom } from '../hooks/useStickToBottom'
import { formatStamp, sourceFile } from '../lib/format'
import { useStore } from '../state/store'
import { Icon } from './Icon'

export function TranscriptPanel() {
  const { activeWs, transcript, server } = useStore()
  const { entries, loaded } = transcript
  const stick = useStickToBottom(entries.length, activeWs?.id)

  return (
    <div className="sidebar-body">
      <div className="sidebar-head">
        <h2 className="sidebar-title">Live transcript</h2>
        {server?.recording && activeWs ? (
          <span className="live-tag">
            <span className="rec-dot" aria-hidden="true" /> Live
          </span>
        ) : null}
      </div>

      <div className="transcript-wrap">
        <div
          ref={stick.ref}
          className="scroll sidebar-scroll transcript"
          onScroll={stick.onScroll}
          tabIndex={0}
          role="log"
          aria-label={activeWs ? `Transcript of ${activeWs.name}` : 'Transcript'}
        >
          {entries.length === 0 ? (
            <div className="quiet-empty">
              {!activeWs ? (
                <p>Create a workspace to start a transcript.</p>
              ) : !loaded ? (
                <p>Loading...</p>
              ) : server?.recording ? (
                <p>Listening. Speech will appear here as it is transcribed.</p>
              ) : (
                <p>Nothing transcribed yet. Turn on recording or upload audio.</p>
              )}
            </div>
          ) : (
            <ol className="lines">
              {entries.map((e, i) => {
                const file = sourceFile(e.source)
                return (
                  <li key={`${e.t}-${i}`} className="line">
                    <div className="line-meta">
                      <time dateTime={new Date(e.t * 1000).toISOString()}>{formatStamp(e.t, true)}</time>
                      {file ? (
                        <span className="line-file" title={file}>
                          <Icon name="file" size={12} /> {file}
                        </span>
                      ) : null}
                    </div>
                    <p>{e.text}</p>
                  </li>
                )
              })}
            </ol>
          )}
        </div>

        {!stick.atBottom && entries.length > 0 ? (
          <button
            type="button"
            className="jump-pill glass sq"
            onClick={() => stick.scrollToBottom(true)}
          >
            <Icon name="arrowDown" size={14} /> Jump to latest
          </button>
        ) : null}
      </div>
    </div>
  )
}
