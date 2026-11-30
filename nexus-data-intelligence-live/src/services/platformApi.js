/**
 * Thin API client boundary for the FastAPI integration.
 * The UI connects to FastAPI directly or via Vite proxy.
 */
const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '')
const API_KEY = import.meta.env.VITE_DEDUP_API_KEY || ''

export const isApiConfigured = Boolean(API_BASE_URL || true)

export async function apiRequest(path, options = {}) {
  const headers = {
    ...(options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
    ...(API_KEY ? { 'x-api-key': API_KEY } : {}),
    ...options.headers,
  }

  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers,
  })

  if (!response.ok) {
    const body = await response.text().catch(() => '')
    throw new Error(body || `API request failed with status ${response.status}`)
  }

  if (response.status === 204) return null
  return response.json()
}

export const platformApi = {
  // Support both /health and /api/health
  getHealth: () => apiRequest('/health'),
  getDatasets: () => apiRequest('/api/datasets'),
  getModelInfo: () => apiRequest('/api/model/info'),
  getModelVersions: () => apiRequest('/api/model/versions'),
  getModels: () => apiRequest('/api/model/info'),
  getJobs: (page = 1, perPage = 50) => apiRequest(`/api/jobs?page=${page}&per_page=${perPage}`),
  createJob: (payload) => apiRequest('/api/jobs', { method: 'POST', body: JSON.stringify(payload) }),
  getJob: (jobId) => apiRequest(`/api/jobs/${encodeURIComponent(jobId)}`),
  getResults: (jobId, params = '') => apiRequest(`/api/jobs/${encodeURIComponent(jobId)}/results${params}`),
}
