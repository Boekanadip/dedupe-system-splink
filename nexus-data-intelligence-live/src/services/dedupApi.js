import { getAccessToken } from "./authSession";

const BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");
const GET_CACHE = new Map();
const GET_CACHE_TTL_MS = 20000;

function target(path) {
  return `${BASE}${path}`;
}

function getCache(path) {
  const item = GET_CACHE.get(path);
  if (!item) return null;
  if (Date.now() > item.exp) {
    GET_CACHE.delete(path);
    return null;
  }
  return item.value;
}

function setCache(path, value) {
  GET_CACHE.set(path, { exp: Date.now() + GET_CACHE_TTL_MS, value });
}

async function apiRequest(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const useCache = method === "GET" && !options.noCache;
  if (useCache) {
    const cached = getCache(path);
    if (cached !== null) return cached;
  }

  const accessToken = getAccessToken();
  const headers = {
    ...(options.body instanceof FormData
      ? {}
      : { "Content-Type": "application/json" }),
    ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}),
    ...options.headers,
  };

  const response = await fetch(target(path), {
    ...options,
    headers,
  });

  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new Error(
      payload?.detail || payload?.message || `HTTP ${response.status}`,
    );
  }
  const data = response.status === 204 ? null : await response.json();
  if (method !== "GET") {
    GET_CACHE.clear();
  } else if (useCache && data !== null) {
    setCache(path, data);
  }
  return data;
}

export const dedupApi = {
  getHealth: () => apiRequest("/health"),
  getStats: () => apiRequest("/api/stats"),
  getModelInfo: () => apiRequest("/api/model/info"),

  saveModelThresholds: ({ threshold_match, threshold_review }) =>
    apiRequest("/api/model/thresholds", {
      method: "POST",
      body: JSON.stringify({ threshold_match, threshold_review }),
    }),

  getPredictions: ({ decision, q, page = 1, perPage = 50 } = {}) => {
    const query = new URLSearchParams({ page: String(page), per_page: String(perPage) });
    if (decision) query.set("decision", decision);
    if (q) query.set("q", q);
    return apiRequest(`/api/predictions?${query}`);
  },

  getPredictionSource: () => apiRequest("/api/predictions/source"),

  refreshPredictions: () =>
    apiRequest("/api/predictions/refresh", { method: "POST" }),

  getGoldLabels: (split) => {
    const query = split ? `?split=${encodeURIComponent(split)}` : "";
    return apiRequest(`/api/gold-labels${query}`);
  },

  saveGoldLabel: (payload) =>
    apiRequest("/api/gold-labels", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getPairs: (page = 1, perPage = 50, status) => {
    const query = new URLSearchParams({
      page: String(page),
      per_page: String(perPage),
    });
    if (status) query.set("status", status);
    return apiRequest(`/api/pairs?${query}`);
  },

  search: (q) => apiRequest(`/api/search?q=${encodeURIComponent(q)}`),

  getPairDetail: (id1, id2) =>
    apiRequest(
      `/api/pair/${encodeURIComponent(id1)}/${encodeURIComponent(id2)}`,
    ),


  runDedup: (columns, scope = "sample", datasetId = null) => {
    const query = new URLSearchParams({ scope });
    if (datasetId) query.set("dataset_id", datasetId);
    for (const column of columns || [])
      query.append("selected_columns", column);
    return apiRequest(`/api/run-dedup?${query}`, { method: "POST" });
  },

  reload: (scope = "full") =>
    apiRequest(`/api/reload?scope=${encodeURIComponent(scope)}`, {
      method: "POST",
    }),

  getDatasets: () => apiRequest("/api/datasets"),
  getDataset: (id) => apiRequest(`/api/datasets/${encodeURIComponent(id)}`),
  getDatasetSchema: (id) => apiRequest(`/api/datasets/${encodeURIComponent(id)}/schema`),
  remapDataset: (id, mapping = {}) =>
    apiRequest(`/api/datasets/${encodeURIComponent(id)}/remap`, {
      method: "POST",
      body: JSON.stringify({ column_mapping: mapping }),
    }),

  inspectUpload: async (file) => {
    const form = new FormData();
    form.append("file", file);
    return apiRequest("/api/datasets/inspect", { method: "POST", body: form });
  },

  uploadDataset: async (file, mapping = {}) => {
    const form = new FormData();
    form.append("file", file);
    if (mapping && Object.keys(mapping).length) {
      form.append("column_mapping", JSON.stringify(mapping));
    }
    return apiRequest("/api/datasets/upload", { method: "POST", body: form });
  },

  submitReviewDecision: (
    id1,
    id2,
    decision,
    scope = "full",
    reviewer = "dashboard",
    reason = "",
    split = "",
  ) =>
    apiRequest(
      `/api/pair/${encodeURIComponent(id1)}/${encodeURIComponent(id2)}/decision?scope=${encodeURIComponent(scope)}`,
      {
        method: "POST",
        body: JSON.stringify({
          decision,
          reviewer,
          reason,
          ...(split ? { split } : {}),
          request_id: crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`,
        }),
      },
    ),

  submitBulkReview: (pairIds, decision, reviewer = "dashboard", reason = "") =>
    apiRequest("/api/reviews/bulk", {
      method: "POST",
      body: JSON.stringify({
        pair_ids: pairIds,
        decision,
        reviewer,
        reason,
        request_id: crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`,
      }),
    }),

  getReviewHistory: (page = 1, perPage = 50) =>
    apiRequest(`/api/reviews/history?page=${page}&per_page=${perPage}`),

  getReviewSummary: () => apiRequest("/api/reviews/summary"),

  getWorkspaceSettings: () => apiRequest("/api/settings/workspace"),

  saveWorkspaceSettings: (settings) =>
    apiRequest("/api/settings/workspace", {
      method: "PUT",
      body: JSON.stringify(settings),
    }),

  createJob: (payload) =>
    apiRequest("/api/jobs", { method: "POST", body: JSON.stringify(payload) }),

  getJobs: (page = 1, perPage = 50) =>
    apiRequest(`/api/jobs?page=${page}&per_page=${perPage}`),

  getJob: (jobId) => apiRequest(`/api/jobs/${encodeURIComponent(jobId)}`),

  getJobResults: (jobId, page = 1, perPage = 50) =>
    apiRequest(`/api/jobs/${encodeURIComponent(jobId)}/results?page=${page}&per_page=${perPage}`),

  downloadUrl: () => target("/api/download"),

  uploadBatch: async (file) => {
    const form = new FormData();
    form.append("file", file);
    return apiRequest("/api/batch-predict", { method: "POST", body: form });
  },

  // --- Database endpoints (/api/database/*) ---
  getDatabaseConnections: () => apiRequest("/api/database/connections"),

  createDatabaseConnection: (payload) =>
    apiRequest("/api/database/connections", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  deleteDatabaseConnection: (connectionId) =>
    apiRequest(`/api/database/connections/${encodeURIComponent(connectionId)}`, {
      method: "DELETE",
    }),

  testDatabaseConnection: (connectionId) =>
    apiRequest(`/api/database/connections/${encodeURIComponent(connectionId)}/test`, {
      method: "POST",
    }),

  getDatabaseStatus: () => apiRequest("/api/database/status"),

  getDatabaseTables: () => apiRequest("/api/database/tables"),

  getDatabaseTableColumns: (table) =>
    apiRequest(`/api/database/tables/${encodeURIComponent(table)}/columns`),

  ingestDatabaseTable: (table, limit = 5000) =>
    apiRequest("/api/database/ingest", {
      method: "POST",
      body: JSON.stringify({ table, limit }),
    }),

  // --- Supabase endpoints (/api/supabase/*) ---

  getActivityFeed: (limit = 15) =>
    apiRequest(`/api/activity?limit=${encodeURIComponent(limit)}`),

  getEvaluation: () => apiRequest("/api/evaluation"),

  getActivityTrend: async (days = 30, interval = "day") => {
    const payload = await apiRequest(
      `/api/activity/trend?days=${encodeURIComponent(days)}&interval=${encodeURIComponent(interval)}`,
    );
    return {
      ...payload,
      trend: (payload?.trend || []).map((point) => ({
        ...point,
        bucket: point.bucket || point.date,
      })),
    };
  },

  getOutputDestinations: () => apiRequest("/api/output/destinations"),
  getPipelineHealth: () => apiRequest("/api/pipeline/health"),
  getDataQuality: () => apiRequest("/api/data/quality"),
  getDataLineage: () => apiRequest("/api/data/lineage"),
  getMlHealth: () => apiRequest("/api/ml/health"),

  getModelVersions: () => apiRequest("/api/model/versions"),

  getRetrainLog: (offset = 0) =>
    apiRequest(`/api/model/retrain/log?offset=${offset}`),

  getRetrainStatus: () => apiRequest("/api/model/retrain/status"),

  startRetrain: (payload = {}) =>
    apiRequest("/api/model/retrain", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  rollbackModel: (version) =>
    apiRequest("/api/model/rollback", {
      method: "POST",
      body: JSON.stringify({ version }),
    }),

  saveThresholds: (thresholdMatch, thresholdReview) =>
    apiRequest("/api/model/thresholds", {
      method: "POST",
      body: JSON.stringify({
        threshold_match: thresholdMatch,
        threshold_review: thresholdReview,
      }),
    }),

  rebuildEntityMap: (runId) =>
    apiRequest(
      `/api/entity-map/rebuild${runId ? `?run_id=${encodeURIComponent(runId)}` : ""}`,
      { method: "POST" },
    ),

  getEngines: () => apiRequest("/api/engines"),

  testConnection: (payload = {}) =>
    apiRequest("/api/connections/test", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getSupabaseEntities: ({ limit = 50, minMembers = 2, runId } = {}) => {
    const query = new URLSearchParams({
      limit: String(limit),
      min_members: String(minMembers),
    });
    if (runId) query.set("run_id", runId);
    return apiRequest(`/api/supabase/entities?${query}`);
  },

  getSupabaseEntityMembers: (entityId, runId) => {
    const query = runId ? `?run_id=${encodeURIComponent(runId)}` : "";
    return apiRequest(
      `/api/supabase/entities/${encodeURIComponent(entityId)}/members${query}`,
    );
  },

  getSupabaseConflicts: ({ status, conflict_type } = {}) => {
    const query = new URLSearchParams();
    if (status) query.set("status", status);
    if (conflict_type) query.set("conflict_type", conflict_type);
    const suffix = query.toString();
    return apiRequest(`/api/supabase/conflicts${suffix ? `?${suffix}` : ""}`);
  },

  resolveSupabaseConflict: (conflictId, status = "RESOLVED") =>
    apiRequest(
      `/api/supabase/conflicts/${encodeURIComponent(conflictId)}/resolve`,
      {
        method: "POST",
        body: JSON.stringify({ status }),
      },
    ),

  getSupabaseStatus: () => apiRequest("/api/supabase/status"),
  getSupabaseTables: () => apiRequest("/api/supabase/tables"),
  getSupabaseDatasets: () => apiRequest("/api/supabase/datasets"),
  
  getSupabaseTableColumns: (table) =>
    apiRequest(`/api/supabase/tables/${encodeURIComponent(table)}/columns`),

  getSupabaseTablePreview: (table, limit = 25) =>
    apiRequest(
      `/api/supabase/tables/${encodeURIComponent(table)}/preview?limit=${encodeURIComponent(limit)}`,
    ),

  ingestSupabaseTable: (table, limit = 5000) =>
    apiRequest("/api/supabase/ingest", {
      method: "POST",
      body: JSON.stringify({ table, limit }),
    }),

  saveOutputs: (records, table = "splink_data.dedup_outputs") =>
    apiRequest("/api/save-outputs", {
      method: "POST",
      body: JSON.stringify({ records, table }),
    }),
};

export function toReviewRow(pair, detail = null) {
  const leftId = pair.record_id_l;
  const rightId = pair.record_id_r;
  const recordA = detail?.record_a;
  const recordB = detail?.record_b;
  const probability = Number(
    detail?.match_probability ?? pair.match_probability,
  );

  return {
    id: `${leftId}__${rightId}`,
    left: leftId,
    right: rightId,
    leftName:
      [recordA?.first_name, recordA?.last_name].filter(Boolean).join(" ") ||
      leftId,
    rightName:
      [recordB?.first_name, recordB?.last_name].filter(Boolean).join(" ") ||
      rightId,
    dob: recordA?.dob || "-",
    rightDob: recordB?.dob || "-",
    address:
      [recordA?.address, recordA?.city, recordA?.state, recordA?.country]
        .filter(Boolean)
        .join(", ") || "-",
    rightAddress:
      [recordB?.address, recordB?.city, recordB?.state, recordB?.country]
        .filter(Boolean)
        .join(", ") || "-",
    email: recordA?.email || "-",
    rightEmail: recordB?.email || "-",
    city: recordA?.city || "-",
    rightCity: recordB?.city || "-",
    phone: recordA?.phone_number || "-",
    rightPhone: recordB?.phone_number || "-",
    score: Number.isFinite(probability) ? probability : 0,
    decision: detail?.decision ?? pair.decision,
    reason: `Match probability: ${Number.isFinite(probability) ? probability.toFixed(4) : "N/A"
      } · Live Splink evidence`,
  };
}
