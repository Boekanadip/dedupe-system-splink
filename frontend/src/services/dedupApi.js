/**
 * Bridge tipis antara UI dan endpoint FastAPI (api/app.py).
 * Semua request lewat proxy Vite; VITE_API_BASE_URL kosong = pakai proxy.
 */
const API_BASE = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '')
const API_KEY = import.meta.env.VITE_DEDUP_API_KEY || ''

async function request(path, options = {}) {
  const headers = {
    ...(options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
    ...(API_KEY ? { 'x-api-key': API_KEY } : {}),
    ...options.headers,
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  })
  if (!res.ok) {
    const body = await res.text().catch(() => '')
    throw new Error(body || `HTTP ${res.status}`)
  }
  if (res.status === 204) return null
  return res.json()
}

export const getPairDetail = (id1, id2) => request(`/api/pair/${id1}/${id2}`)
export const getDatabaseStatus = () => request('/api/database/status').catch(() => null)
export const getDatabaseTables = () => request('/api/database/tables').catch(() => null)
export const ingestDatabaseTable = (table, limit = 5000) =>
  request('/api/database/ingest', { method: 'POST', body: JSON.stringify({ table, limit }) })

export const getSupabaseStatus = () => request('/api/supabase/status').catch(() => null)
export const getSupabaseTables = () => request('/api/supabase/tables').catch(() => null)
export const ingestSupabaseTable = (table, limit = 5000) =>
  request('/api/supabase/ingest', { method: 'POST', body: JSON.stringify({ table, limit }) })

export const getHealth = () => request('/health')
export const getStats = () => request('/api/stats')
export const getDatasets = () => request('/api/datasets').catch(() => null)
export const getActivityFeed = (limit = 15) => request(`/api/activity?limit=${limit}`)
export const getActivityTrend = async (days = 30, interval = 'day') => {
  const payload = await request(`/api/activity/trend?days=${days}&interval=${interval}`)
  return {
    ...payload,
    trend: (payload?.trend || []).map(point => ({ ...point, bucket: point.bucket || point.date })),
  }
}
export const getPairs = (page = 1, perPage = 50, status = 'REVIEW') =>
  request(`/api/pairs?page=${page}&per_page=${perPage}&status=${status}`)
export const getModelInfo = () => request('/api/model/info')

// POST wrappers
export const runDedup = (selectedColumns = [], scope = 'sample', datasetId = null) => {
  const params = new URLSearchParams({ scope })
  if (datasetId) params.set('dataset_id', datasetId)
  selectedColumns.forEach(c => params.append('selected_columns', c))
  return request(`/api/run-dedup?${params}`, { method: 'POST' })
}
export const reload = () => request('/api/reload', { method: 'POST' })

// Download
export const downloadCsv = () => {
  const url = `${API_BASE}/api/download`
  const link = document.createElement('a')
  link.href = url
  link.download = 'splink_predictions.csv'
  link.click()
}

/**
 * Ubah satu baris dari /api/pairs jadi bentuk yang dikenali oleh review UI.
 * Atribut sumber (email/city/phone) tidak tersedia di backend → '—'
 */
export function toReviewRow(p, index = 0) {
  const id = `PAIR-${p.record_id_l}-${p.record_id_r}`
  const score = Number(p.match_probability ?? 0)
  const reason = [
    score >= 0.90 ? 'High probability' : score >= 0.75 ? 'Moderate probability' : 'Low probability',
    p.decision === 'MATCH' ? 'Auto-match' : p.decision === 'REVIEW' ? 'Needs review' : '',
  ].filter(Boolean).join(' · ')
  return {
    id,
    left: p.record_id_l,
    right: p.record_id_r,
    email: '—',
    rightEmail: '—',
    city: '—',
    rightCity: '—',
    phone: '—',
    rightPhone: '—',
    score,
    decision: p.decision,
    reason: reason || 'Score-based decision',
    _index: index,
  }
}
