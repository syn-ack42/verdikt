import { useState, useEffect, useRef } from 'react'
import { api } from '../api/client'
import type { LLMCallEvent } from '../api/types'

function fmt(ms: number | null): string {
  if (ms === null) return ''
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`
}

function shortModel(model: string): string {
  // Strip common prefixes/suffixes to keep the label compact
  return model.replace(/^[^/]+\//, '').replace(/:latest$/, '')
}

function StatusDot({ event }: { event: LLMCallEvent }) {
  if (event.error) return <span style={{ color: '#c00', fontSize: 12 }}>✕</span>
  if (event.response === null) return (
    <span style={{
      display: 'inline-block', width: 8, height: 8, borderRadius: '50%',
      background: '#e8a020', animation: 'llm-pulse 1s ease-in-out infinite',
    }} />
  )
  return <span style={{ display: 'inline-block', width: 8, height: 8, borderRadius: '50%', background: '#2e7d32' }} />
}

function EventRow({ event }: { event: LLMCallEvent }) {
  const [expanded, setExpanded] = useState(false)

  const running = event.response === null && !event.error
  const summaryColor = event.error ? '#c00' : 'var(--text)'

  return (
    <div style={{ borderBottom: '1px solid var(--border)' }}>
      <div
        onClick={() => setExpanded(e => !e)}
        style={{
          display: 'flex', alignItems: 'center', gap: 8, padding: '6px 12px',
          cursor: 'pointer', userSelect: 'none',
        }}
      >
        <StatusDot event={event} />
        <span style={{ fontSize: 12, fontWeight: 600, color: summaryColor, flex: '0 0 auto' }}>
          {event.context}
        </span>
        <span style={{ fontSize: 11, color: 'var(--text-muted)', flex: '0 0 auto' }}>
          {event.provider} · {shortModel(event.model)}
        </span>
        {event.image_count > 0 && (
          <span style={{ fontSize: 11, color: '#4755b8', flex: '0 0 auto' }}>
            📎 {event.image_count}
          </span>
        )}
        <span style={{ flex: 1 }} />
        {running ? (
          <span style={{ fontSize: 11, color: '#e8a020' }}>running…</span>
        ) : event.error ? (
          <span style={{ fontSize: 11, color: '#c00', maxWidth: 200, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{event.error}</span>
        ) : (
          <>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>{fmt(event.duration_ms)}</span>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>{event.prompt_tokens}↑ {event.completion_tokens}↓</span>
          </>
        )}
        <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>{expanded ? '▲' : '▼'}</span>
      </div>

      {expanded && (
        <div style={{ padding: '0 12px 10px', display: 'flex', flexDirection: 'column', gap: 8 }}>
          <Section label="Prompt">
            {event.image_count > 0 && (
              <div style={{ fontSize: 11, color: '#4755b8', marginBottom: 4 }}>
                📎 {event.image_count} image{event.image_count > 1 ? 's' : ''} attached
              </div>
            )}
            <pre style={preStyle}>{event.prompt}</pre>
          </Section>
          {event.response !== null && (
            <Section label="Response">
              <pre style={preStyle}>{tryPretty(event.response)}</pre>
            </Section>
          )}
          {event.error && (
            <Section label="Error">
              <pre style={{ ...preStyle, color: '#c00' }}>{event.error}</pre>
            </Section>
          )}
        </div>
      )}
    </div>
  )
}

function Section({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <div style={{ fontSize: 10, fontWeight: 700, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.06em', marginBottom: 3 }}>{label}</div>
      {children}
    </div>
  )
}

const preStyle: React.CSSProperties = {
  margin: 0,
  fontSize: 11,
  fontFamily: '"SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace',
  whiteSpace: 'pre-wrap',
  wordBreak: 'break-all',
  background: 'var(--bg)',
  border: '1px solid var(--border)',
  borderRadius: 4,
  padding: '6px 8px',
  maxHeight: 300,
  overflow: 'auto',
  color: 'var(--text)',
}

function tryPretty(s: string): string {
  try { return JSON.stringify(JSON.parse(s), null, 2) } catch { return s }
}

export default function LLMActivityPanel() {
  const [open, setOpen] = useState(false)
  const [events, setEvents] = useState<LLMCallEvent[]>([])
  const [panelHeight, setPanelHeight] = useState(300)
  const listRef = useRef<HTMLDivElement>(null)

  const startResize = (e: React.MouseEvent) => {
    e.preventDefault()
    const startY = e.clientY
    const startHeight = panelHeight
    const onMove = (ev: MouseEvent) => {
      const delta = startY - ev.clientY
      setPanelHeight(Math.max(80, Math.min(window.innerHeight * 0.85, startHeight + delta)))
    }
    const onUp = () => {
      document.removeEventListener('mousemove', onMove)
      document.removeEventListener('mouseup', onUp)
    }
    document.addEventListener('mousemove', onMove)
    document.addEventListener('mouseup', onUp)
  }

  useEffect(() => {
    if (!open) return
    let active = true
    async function poll() {
      try {
        const data = await api.llmActivity.get()
        if (active) setEvents(data.events)
      } catch { /* ignore auth/network errors */ }
    }
    poll()
    const iv = setInterval(poll, 2000)
    return () => { active = false; clearInterval(iv) }
  }, [open])

  const hasRunning = events.some(e => e.response === null && !e.error)
  const runningCount = events.filter(e => e.response === null && !e.error).length

  return (
    <>
      <style>{`
        @keyframes llm-pulse {
          0%, 100% { opacity: 1; }
          50% { opacity: 0.3; }
        }
      `}</style>

      <div style={{
        position: 'fixed', bottom: 0, left: 0, right: 0,
        zIndex: 200,
        background: 'var(--bg)',
        borderTop: open ? 'none' : '1px solid var(--border)',
        boxShadow: open ? '0 -4px 16px rgba(0,0,0,0.12)' : 'none',
      }}>
        {/* Resize handle — only when open, at the very top of the panel */}
        {open && (
          <div
            onMouseDown={startResize}
            style={{
              height: 5,
              cursor: 'ns-resize',
              background: 'transparent',
              borderTop: '2px solid var(--border)',
            }}
          />
        )}
        {/* Toggle bar */}
        <div
          onClick={() => setOpen(o => !o)}
          style={{
            display: 'flex', alignItems: 'center', gap: 8,
            padding: '0 12px', height: 32,
            cursor: 'pointer', userSelect: 'none',
            fontSize: 12,
          }}
        >
          <span style={{ color: 'var(--text-muted)' }}>{open ? '▼' : '▲'}</span>
          <span style={{ fontWeight: 600, color: 'var(--text)' }}>LLM Activity</span>
          {events.length > 0 && (
            <span style={{
              fontSize: 11, padding: '1px 6px', borderRadius: 10,
              background: 'var(--border)', color: 'var(--text-muted)',
            }}>
              {events.length}
            </span>
          )}
          {hasRunning && (
            <span style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 11, color: '#e8a020' }}>
              <span style={{
                display: 'inline-block', width: 7, height: 7, borderRadius: '50%',
                background: '#e8a020', animation: 'llm-pulse 1s ease-in-out infinite',
              }} />
              {runningCount} running
            </span>
          )}
          <span style={{ flex: 1 }} />
          {open && events.length > 0 && (
            <button
              onClick={e => { e.stopPropagation(); api.llmActivity.clear().then(() => setEvents([])) }}
              style={{
                fontSize: 11, padding: '2px 8px', borderRadius: 4,
                border: '1px solid var(--border)', background: 'none',
                color: 'var(--text-muted)', cursor: 'pointer',
              }}
            >
              Clear
            </button>
          )}
        </div>

        {/* Event list */}
        {open && (
          <>
          <div
            ref={listRef}
            style={{
              height: panelHeight,
              overflowY: 'auto',
              borderTop: '1px solid var(--border)',
            }}
          >
            {events.length === 0 ? (
              <p style={{ padding: '16px 12px', fontSize: 12, color: 'var(--text-muted)', margin: 0 }}>
                No LLM calls yet this session. Start AI rating, crystallise, or run discovery to see activity here.
              </p>
            ) : (
              events.map(e => <EventRow key={e.id} event={e} />)
            )}
          </div>
          </>
        )}
      </div>

      {/* Push page content up so the toggle bar doesn't cover anything */}
      <div style={{ height: open ? panelHeight + 32 + 5 : 32 }} />
    </>
  )
}
