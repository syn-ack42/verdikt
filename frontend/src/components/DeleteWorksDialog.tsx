import { useState } from 'react'

interface Props {
  count: number
  /** How many of the selected works are not visible on the current page. */
  hiddenCount?: number
  pending: boolean
  error: string | null
  onConfirm: (remember: boolean) => void
  onClose: () => void
}

export default function DeleteWorksDialog({ count, hiddenCount = 0, pending, error, onConfirm, onClose }: Props) {
  const [remember, setRemember] = useState(true)
  const btn = { borderRadius: 4, padding: '6px 14px', fontSize: 13, cursor: pending ? 'default' : 'pointer', background: 'none' }

  const option = (value: boolean, title: string, hint: string) => (
    <label style={{ display: 'flex', gap: 8, alignItems: 'flex-start', cursor: 'pointer', marginBottom: 12, fontSize: 14 }}>
      <input type="radio" name="remember" checked={remember === value} onChange={() => setRemember(value)} disabled={pending} style={{ marginTop: 4 }} />
      <span>
        {title}
        <span style={{ display: 'block', fontSize: 12, color: 'var(--text-muted)', lineHeight: 1.4 }}>{hint}</span>
      </span>
    </label>
  )

  return (
    <div
      style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.55)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1100 }}
      onClick={e => { if (e.target === e.currentTarget && !pending) onClose() }}
    >
      <div role="dialog" aria-modal="true" aria-label="Delete works" style={{ background: 'var(--modal-bg)', border: '1px solid var(--border)', borderRadius: 12, padding: 24, width: 420, maxWidth: '90vw', boxSizing: 'border-box' }}>
        <div style={{ fontWeight: 700, fontSize: 16, marginBottom: 6 }}>Delete {count} work{count === 1 ? '' : 's'}?</div>
        <p style={{ fontSize: 13, color: 'var(--text-muted)', margin: '0 0 16px', lineHeight: 1.5 }}>
          Associated chunks and ratings are deleted too. This cannot be undone. The originals at the source are kept.
          {hiddenCount > 0 && <strong style={{ display: 'block', marginTop: 6 }}>{hiddenCount} of them {hiddenCount === 1 ? 'is' : 'are'} not shown on this page.</strong>}
        </p>
        {option(true, 'Remember, and don’t import again', 'For works you don’t want in this project. Ingest and Update will skip them.')}
        {option(false, 'Just delete', 'For works imported by mistake, e.g. by a wrong search. A later ingest can import them again.')}
        {error && <p style={{ color: '#c00', fontSize: 13, margin: '0 0 12px' }}>Delete failed: {error}</p>}
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <button onClick={onClose} disabled={pending} style={{ ...btn, border: '1px solid var(--border)', color: 'var(--text)' }}>Cancel</button>
          <button onClick={() => onConfirm(remember)} disabled={pending} style={{ ...btn, border: '1px solid #c00', color: '#c00' }}>
            {pending ? 'Deleting…' : 'Delete'}
          </button>
        </div>
      </div>
    </div>
  )
}
