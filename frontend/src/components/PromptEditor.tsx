import { useRef } from 'react'

interface TokenDef {
  name: string
  description: string
}

interface PromptEditorProps {
  value: string
  onChange: (v: string) => void
  tokens: TokenDef[]
  rows?: number
}

const TOKEN_RE = /\{\{([A-Z_]+)\}\}/g

export default function PromptEditor({ value, onChange, tokens, rows = 10 }: PromptEditorProps) {
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  const usedTokens = new Set<string>()
  let m: RegExpExecArray | null
  TOKEN_RE.lastIndex = 0
  while ((m = TOKEN_RE.exec(value)) !== null) usedTokens.add(m[1])

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <textarea
        ref={textareaRef}
        value={value}
        onChange={e => onChange(e.target.value)}
        rows={rows}
        spellCheck={false}
        style={{
          fontFamily: '"SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace',
          fontSize: 13,
          lineHeight: 1.55,
          padding: '8px 10px',
          margin: 0,
          width: '100%',
          boxSizing: 'border-box',
          whiteSpace: 'pre-wrap',
          wordBreak: 'break-word',
          overflowWrap: 'break-word',
          tabSize: 4,
          borderRadius: 6,
          border: '1px solid var(--border)',
          background: 'var(--bg)',
          color: 'var(--text)',
          resize: 'vertical',
          outline: 'none',
        }}
      />

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5 }}>
        {tokens.map(tok => {
          const used = usedTokens.has(tok.name)
          return (
            <span
              key={tok.name}
              onClick={() => {
                if (!textareaRef.current) return
                const ta = textareaRef.current
                const start = ta.selectionStart
                const end = ta.selectionEnd
                const insert = `{{${tok.name}}}`
                onChange(value.slice(0, start) + insert + value.slice(end))
                requestAnimationFrame(() => {
                  ta.focus()
                  ta.setSelectionRange(start + insert.length, start + insert.length)
                })
              }}
              style={{
                cursor: 'pointer',
                display: 'inline-flex',
                flexDirection: 'column',
                gap: 1,
                padding: '3px 7px 4px',
                borderRadius: 4,
                border: `1px solid ${used ? '#4755b8' : 'var(--border)'}`,
                background: used ? 'rgba(107,125,224,0.12)' : 'var(--bg)',
                userSelect: 'none',
              }}
            >
              <span style={{ fontFamily: 'monospace', fontSize: 11, color: used ? '#4755b8' : 'var(--text-muted)', fontWeight: 600 }}>
                {`{{${tok.name}}}`}
              </span>
              <span style={{ fontSize: 10, color: 'var(--text-muted)', fontWeight: 400 }}>
                {tok.description}
              </span>
            </span>
          )
        })}
      </div>
    </div>
  )
}
