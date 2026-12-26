import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import type { IgnoredSource } from '../api/types'

interface Props {
  projectId: string
  ignored: IgnoredSource[]
  onClose: () => void
}

/** Lists deleted works that ingests skip, and lets the user allow them again. */
export default function IgnoredWorksDialog({ projectId, ignored, onClose }: Props) {
  const qc = useQueryClient()
  const forget = useMutation({
    mutationFn: (id?: string) => api.works.forgetIgnored(projectId, id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['ignored-works', projectId] }),
  })
  const btn = { background: 'none', border: '1px solid var(--border)', color: 'var(--text)', borderRadius: 4, padding: '4px 10px', fontSize: 12, cursor: 'pointer', flexShrink: 0 }

  return (
    <div
      style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.55)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1100 }}
      onClick={e => { if (e.target === e.currentTarget) onClose() }}
    >
      <div role="dialog" aria-modal="true" aria-label="Skipped works" style={{ background: 'var(--modal-bg)', border: '1px solid var(--border)', borderRadius: 12, padding: 24, width: 480, maxWidth: '90vw', maxHeight: '80vh', boxSizing: 'border-box', display: 'flex', flexDirection: 'column' }}>
        <div style={{ fontWeight: 700, fontSize: 16, marginBottom: 6 }}>Skipped works</div>
        <p style={{ fontSize: 13, color: 'var(--text-muted)', margin: '0 0 12px', lineHeight: 1.5 }}>
          You deleted these for good, so Ingest and Update skip them. Allowing one does not restore it; the next ingest can import it again.
        </p>
        <div style={{ overflowY: 'auto', flex: 1, minHeight: 0 }}>
          {ignored.length === 0 && <p style={{ fontSize: 13 }}>Nothing is skipped.</p>}
          {ignored.map(i => (
            <div key={i.id} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '6px 0', borderBottom: '1px solid var(--border)', fontSize: 13 }}>
              <span title={i.source_path} style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{i.work_title ?? i.source_path}</span>
              <span style={{ color: 'var(--text-muted)', fontSize: 12 }}>{i.source_plugin}</span>
              <button onClick={() => forget.mutate(i.id)} disabled={forget.isPending} style={btn}>Allow again</button>
            </div>
          ))}
        </div>
        {forget.isError && <p style={{ color: '#c00', fontSize: 13, margin: '10px 0 0' }}>{forget.error.message}</p>}
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 14 }}>
          {ignored.length > 1 && <button onClick={() => forget.mutate(undefined)} disabled={forget.isPending} style={btn}>Allow all again</button>}
          <button onClick={onClose} style={btn}>Close</button>
        </div>
      </div>
    </div>
  )
}
