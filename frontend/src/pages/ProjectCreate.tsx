import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import DimensionEditor from '../components/DimensionEditor'
import ModelPickerTable from '../components/ModelPickerTable'
import type { RatingDimension } from '../api/types'

type Domain = 'text' | 'image'

const DOMAIN_OPTIONS: { value: Domain; label: string; description: string }[] = [
  { value: 'text', label: 'Text', description: 'Prose, articles, stories, documents' },
  { value: 'image', label: 'Image', description: 'Photos, illustrations, artwork' },
]

const DEFAULT_DIMS: Record<Domain, RatingDimension[]> = {
  text: [
    { name: 'Prose Quality', description: 'Clarity, style and craft of the writing', weight: 1.0 },
    { name: 'Pacing', description: 'Narrative flow and engagement', weight: 1.0 },
    { name: 'Atmosphere', description: 'World-building, setting and mood', weight: 1.0 },
    { name: 'Character', description: 'Depth and authenticity of characterisation', weight: 1.0 },
    { name: 'Originality', description: 'Freshness of ideas and subversion of expectations', weight: 1.0 },
  ],
  image: [
    { name: 'Composition', description: 'Balance, framing and use of space', weight: 1.0 },
    { name: 'Lighting', description: 'Quality and mood of light', weight: 1.0 },
    { name: 'Colour', description: 'Palette harmony and emotional impact', weight: 1.0 },
    { name: 'Subject', description: 'Clarity and interest of the subject matter', weight: 1.0 },
    { name: 'Originality', description: 'Freshness and distinctiveness of the image', weight: 1.0 },
  ],
}

const inputStyle: React.CSSProperties = {
  width: '100%',
  padding: '8px 10px',
  borderRadius: 6,
  border: '1px solid var(--border)',
  background: 'var(--bg)',
  color: 'var(--text)',
  fontSize: 14,
  boxSizing: 'border-box',
}

const labelStyle: React.CSSProperties = {
  display: 'block',
  fontSize: 13,
  fontWeight: 600,
  marginBottom: 6,
  color: 'var(--text-muted)',
}

const fieldStyle: React.CSSProperties = {
  marginBottom: 20,
}

export default function ProjectCreate() {
  const navigate = useNavigate()
  const qc = useQueryClient()

  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [domain, setDomain] = useState<Domain>('text')
  const [threshold, setThreshold] = useState<number | null>(null)
  const [passes, setPasses] = useState<number | null>(null)
  const [chunkMin, setChunkMin] = useState<number | null>(null)
  const [chunkMax, setChunkMax] = useState<number | null>(null)
  const [dims, setDims] = useState<RatingDimension[]>(DEFAULT_DIMS.text)
  const [llmModel, setLlmModel] = useState<string>('')
  const [llmKeySource, setLlmKeySource] = useState<string | null>(null)
  const [embModel, setEmbModel] = useState<string>('')
  const [embKeySource, setEmbKeySource] = useState<string | null>(null)
  const [judgeTemp, setJudgeTemp] = useState<string>('')

  const isImage = domain === 'image'

  function handleDomainChange(d: Domain) {
    setDomain(d)
    setDims(DEFAULT_DIMS[d])
    setEmbModel('')
    setEmbKeySource(null)
    setLlmModel('')
    setLlmKeySource(null)
  }

  const { data: projectDefaults } = useQuery({
    queryKey: ['projects', 'defaults'],
    queryFn: () => api.projects.defaults(),
  })

  useEffect(() => {
    if (projectDefaults && threshold === null) {
      setThreshold(projectDefaults.default_crystallisation_threshold)
      setPasses(projectDefaults.default_crystallisation_passes ?? 3)
      setChunkMin(projectDefaults.default_chunk_min_size)
      setChunkMax(projectDefaults.default_chunk_max_size)
    }
  }, [projectDefaults, threshold])

  const { data: domainAvailability } = useQuery({
    queryKey: ['models', 'domain-availability'],
    queryFn: () => api.models.domainAvailability(),
  })
  const { data: modelDefaults } = useQuery({
    queryKey: ['models', 'defaults'],
    queryFn: () => api.models.defaults(),
  })
  const { data: veniceKeyStatus } = useQuery({
    queryKey: ['venice-key-status'],
    queryFn: () => api.auth.veniceKeyStatus(),
  })
  const { data: openRouterKeyStatus } = useQuery({
    queryKey: ['openrouter-key-status'],
    queryFn: () => api.auth.openRouterKeyStatus(),
  })
  const hasPersonalKey = (veniceKeyStatus?.configured || openRouterKeyStatus?.configured) ?? false

  const { data: llmModels } = useQuery({
    queryKey: ['models', 'llm', domain, hasPersonalKey],
    queryFn: () => api.models.list('llm', domain, hasPersonalKey),
  })
  const { data: embModels } = useQuery({
    queryKey: ['models', 'embedding', domain, hasPersonalKey],
    queryFn: () => api.models.list('embedding', domain, hasPersonalKey),
    enabled: !isImage,
  })

  const defaultLlm = modelDefaults?.llm_by_domain?.[domain] ?? null
  const rangeMin = projectDefaults?.chunk_size_min_lower ?? 0
  const rangeMax = projectDefaults?.chunk_size_max_upper ?? 1000

  const selectedLlmModel = (llmModels ?? []).find(m => m.id === (llmModel || defaultLlm))
  const selectedEmbModel = (embModels ?? []).find(m => m.id === embModel)
  // Without this, the project would fall back to the server's text model
  const needsLlmChoice = isImage && !!modelDefaults && !!llmModels && (!selectedLlmModel || !!selectedLlmModel.single_image)
  const selectedLlmIsPersonal = llmKeySource === 'personal'
  const selectedEmbIsPersonal = embKeySource === 'personal'

  const create = useMutation({
    mutationFn: () => api.projects.create({
      name,
      description: description || undefined,
      domain,
      rating_dimensions: dims,
      crystallisation_threshold: threshold ?? projectDefaults?.default_crystallisation_threshold,
      crystallisation_passes: passes ?? 3,
      ...(!isImage ? {
        chunk_min_size: chunkMin ?? projectDefaults?.default_chunk_min_size,
        chunk_max_size: chunkMax ?? projectDefaults?.default_chunk_max_size,
      } : {}),
      llm_model: llmModel || defaultLlm || undefined,
      embedding_model: embModel || undefined,
      ...(judgeTemp !== '' ? { judge_temperature: parseFloat(judgeTemp) } : {}),
    }),
    onSuccess: (p) => {
      qc.invalidateQueries({ queryKey: ['projects'] })
      navigate(`/projects/${p.id}`)
    },
  })

  return (
    <div style={{ maxWidth: 680, margin: '0 auto', padding: 'clamp(16px, 4vw, 32px) clamp(12px, 4vw, 24px)' }}>
      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 32 }}>
        <button
          type="button"
          onClick={() => navigate('/')}
          style={{ background: 'none', border: 'none', cursor: 'pointer', color: 'var(--text-muted)', fontSize: 14, padding: 0, flexShrink: 0 }}
        >
          ← Projects
        </button>
        <h1 style={{ margin: 0, fontSize: 20, fontWeight: 700 }}>New Project</h1>
      </div>

      <form onSubmit={e => { e.preventDefault(); create.mutate() }}>
        {/* Name */}
        <div style={fieldStyle}>
          <label style={labelStyle}>Name</label>
          <input
            required
            value={name}
            onChange={e => setName(e.target.value)}
            style={inputStyle}
            placeholder="My project"
          />
        </div>

        {/* Description */}
        <div style={fieldStyle}>
          <label style={labelStyle}>
            Description <span style={{ fontWeight: 400, color: 'var(--text-muted)' }}>(optional)</span>
          </label>
          <input
            value={description}
            onChange={e => setDescription(e.target.value)}
            style={inputStyle}
            placeholder="What is this project about?"
          />
        </div>

        {/* Domain */}
        <div style={fieldStyle}>
          <label style={labelStyle}>Domain</label>
          <div style={{ display: 'flex', gap: 8 }}>
            {DOMAIN_OPTIONS.map(opt => {
              const available = domainAvailability == null || domainAvailability[opt.value] !== false
              return (
                <button
                  key={opt.value}
                  type="button"
                  title={available ? opt.description : 'No LLM model enabled for this domain — configure in Admin › Models'}
                  disabled={!available}
                  onClick={() => handleDomainChange(opt.value)}
                  style={{
                    flex: 1,
                    padding: '10px 12px',
                    borderRadius: 6,
                    fontSize: 14,
                    cursor: available ? 'pointer' : 'not-allowed',
                    border: domain === opt.value ? '2px solid #6b7de0' : '1px solid var(--border)',
                    background: domain === opt.value ? 'rgba(107,125,224,0.12)' : 'none',
                    color: domain === opt.value ? '#6b7de0' : available ? 'var(--text)' : 'var(--text-muted)',
                    fontWeight: domain === opt.value ? 600 : 400,
                    opacity: available ? 1 : 0.5,
                  }}
                >
                  {opt.label}{!available && ' (no model)'}
                </button>
              )
            })}
          </div>
          <p style={{ margin: '6px 0 0', fontSize: 12, color: 'var(--text-muted)' }}>
            {DOMAIN_OPTIONS.find(o => o.value === domain)?.description}
          </p>
        </div>

        {/* Rating Dimensions */}
        <div style={{ ...fieldStyle, marginBottom: 28 }}>
          <label style={labelStyle}>Rating Dimensions</label>
          <p style={{ margin: '0 0 10px', fontSize: 12, color: 'var(--text-muted)' }}>
            Define what matters when rating content. You can start with the defaults and refine later, or use{' '}
            <em>Discover</em> to let Verdikt suggest dimensions from your reactions.
          </p>
          <DimensionEditor dimensions={dims} onChange={setDims} />
        </div>

        {/* Models */}
        <div style={{ marginBottom: 20 }}>
          <label style={labelStyle}>Language model</label>
          {llmModels && llmModels.length > 0 ? (
            <>
              <ModelPickerTable
                models={llmModels}
                selectedId={llmModel || defaultLlm}
                isPersonalSelected={selectedLlmIsPersonal}
                onSelect={(id, isPersonal) => {
                  setLlmModel(id ?? '')
                  setLlmKeySource(isPersonal ? 'personal' : null)
                }}
                listMaxHeight={280}
                needsMultipleImages={isImage}
              />
              {needsLlmChoice && (
                <p style={{ margin: '6px 0 0', fontSize: 12, color: '#b45309', lineHeight: 1.4 }}>
                  There is no default model for image projects. Choose one.
                </p>
              )}
              {selectedLlmModel?.source === 'venice' && (
                <p style={{ margin: '6px 0 0', fontSize: 12, color: '#7c3aed', lineHeight: 1.4 }}>
                  {selectedLlmIsPersonal
                    ? 'Venice.ai — costs charged to your personal account.'
                    : 'Venice.ai — costs charged via site key.'}
                </p>
              )}
              {selectedLlmModel?.source === 'openrouter' && (
                <p style={{ margin: '6px 0 0', fontSize: 12, color: '#0ea5e9', lineHeight: 1.4 }}>
                  {selectedLlmIsPersonal
                    ? 'OpenRouter — costs charged to your personal account.'
                    : 'OpenRouter — costs charged via site key.'}
                </p>
              )}
            </>
          ) : (
            <p style={{ margin: 0, fontSize: 13, color: 'var(--text-muted)' }}>
              No LLM models enabled for this domain — go to Admin › Models to enable one.
            </p>
          )}
        </div>

        {!isImage && (
          <div style={{ marginBottom: 20 }}>
            <label style={labelStyle}>Embedding model</label>
            <ModelPickerTable
              models={embModels ?? []}
              selectedId={embModel || null}
              isPersonalSelected={selectedEmbIsPersonal}
              onSelect={(id, isPersonal) => {
                setEmbModel(id ?? '')
                setEmbKeySource(isPersonal ? 'personal' : null)
              }}
              noneLabel="Bundled default (sentence-transformers)"
              listMaxHeight={240}
            />
            {selectedEmbModel?.source === 'venice' && (
              <p style={{ margin: '6px 0 0', fontSize: 12, color: '#7c3aed', lineHeight: 1.4 }}>
                {selectedEmbIsPersonal
                  ? 'Venice.ai — costs charged to your personal account.'
                  : 'Venice.ai — costs charged via site key.'}
              </p>
            )}
          </div>
        )}

        {/* Advanced */}
        <details style={{ paddingTop: 20, borderTop: '1px solid var(--border)', marginBottom: 28 }}>
          <summary style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.07em', color: 'var(--text-muted)', cursor: 'pointer', userSelect: 'none', marginBottom: 0 }}>
            Advanced
          </summary>
          <div style={{ marginTop: 20, display: 'flex', flexDirection: 'column', gap: 18 }}>

            <div>
              <label style={labelStyle}>Crystallisation threshold</label>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <input
                  type="number"
                  min={1}
                  value={threshold ?? ''}
                  onChange={e => setThreshold(Number(e.target.value))}
                  style={{ ...inputStyle, width: 80 }}
                />
                <span style={{ fontSize: 12, color: 'var(--text-muted)', whiteSpace: 'nowrap' }}>ratings to build first profile</span>
              </div>
            </div>

            <div>
              <label style={labelStyle}>Crystallisation passes</label>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <input
                  type="number"
                  min={1}
                  max={10}
                  value={passes ?? ''}
                  onChange={e => setPasses(Math.max(1, Number(e.target.value)))}
                  style={{ ...inputStyle, width: 80 }}
                />
              </div>
              <p style={{ margin: '5px 0 0', fontSize: 12, color: 'var(--text-muted)', lineHeight: 1.5 }}>
                How many independent sample groups to analyse per dimension. Higher values cover more ratings at the cost of extra LLM calls; auto-reduces when ratings are too few.
              </p>
            </div>

            {!isImage && (
              <div>
                <label style={labelStyle}>Chunk size</label>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <input
                    type="number"
                    min={rangeMin}
                    max={rangeMax}
                    value={chunkMin ?? ''}
                    onChange={e => setChunkMin(Number(e.target.value))}
                    style={{ ...inputStyle, width: 80 }}
                  />
                  <span style={{ fontSize: 13, color: 'var(--text-muted)' }}>–</span>
                  <input
                    type="number"
                    min={rangeMin}
                    max={rangeMax}
                    value={chunkMax ?? ''}
                    onChange={e => setChunkMax(Number(e.target.value))}
                    style={{ ...inputStyle, width: 80 }}
                  />
                  <span style={{ fontSize: 12, color: 'var(--text-muted)', whiteSpace: 'nowrap' }}>words</span>
                </div>
              </div>
            )}

            <div>
              <label style={labelStyle}>AI scoring temperature</label>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                <input
                  type="number"
                  min={0}
                  max={2}
                  step={0.05}
                  value={judgeTemp}
                  placeholder="default (0.8)"
                  onChange={e => setJudgeTemp(e.target.value)}
                  style={{ ...inputStyle, width: 120 }}
                />
                {judgeTemp !== '' && (
                  <button
                    type="button"
                    onClick={() => setJudgeTemp('')}
                    style={{ fontSize: 12, color: 'var(--text-muted)', background: 'none', border: 'none', cursor: 'pointer', padding: 0 }}
                  >
                    reset to default
                  </button>
                )}
              </div>
              <p style={{ margin: '5px 0 0', fontSize: 12, color: 'var(--text-muted)', lineHeight: 1.5 }}>
                Controls how decisive the AI scorer is (0 = deterministic, 1 = creative). Leave blank to use the server default (0.8).
              </p>
            </div>

          </div>
        </details>

        {create.error && (
          <p style={{ margin: '0 0 16px', fontSize: 13, color: '#c00' }}>{String(create.error)}</p>
        )}

        <div style={{ display: 'flex', gap: 10 }}>
          <button
            type="submit"
            disabled={create.isPending || needsLlmChoice}
            style={{
              padding: '10px 24px',
              background: '#6b7de0',
              color: '#fff',
              border: 'none',
              borderRadius: 6,
              cursor: create.isPending || needsLlmChoice ? 'default' : 'pointer',
              fontSize: 14,
              fontWeight: 600,
              opacity: create.isPending || needsLlmChoice ? 0.7 : 1,
            }}
          >
            {create.isPending ? 'Creating…' : 'Create Project'}
          </button>
          <button
            type="button"
            onClick={() => navigate('/')}
            style={{
              padding: '10px 16px',
              background: 'none',
              border: '1px solid var(--border)',
              borderRadius: 6,
              cursor: 'pointer',
              fontSize: 14,
            }}
          >
            Cancel
          </button>
        </div>
      </form>
    </div>
  )
}
