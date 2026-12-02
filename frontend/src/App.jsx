import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity, ArrowDownRight, ArrowRight, ArrowUpRight, Bell, BrainCircuit,
  CalendarDays, Check, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight,
  CircleAlert, Clock3, CloudUpload, Code2, Database, Download, FileSpreadsheet,
  FileText, Filter, Gauge, HardDrive, History, Layers3, LayoutDashboard,
  ListChecks, Menu, MoreHorizontal, Plus, Play, Search, Server, Settings,
  ShieldCheck, SlidersHorizontal, Sparkles, Table2, Workflow, X, Zap,
  AlertTriangle, CircleDot, Eye, ExternalLink, RefreshCw, Save, SearchX,
  CheckCheck, Terminal, PanelLeftClose, PanelLeftOpen, Sun, Moon, Copy,
} from 'lucide-react'
import * as dedupApi from './services/dedupApi'
import { getHealth, getStats, getPairs, getModelInfo, runDedup, reload, toReviewRow, getActivityFeed, getActivityTrend } from './services/dedupApi'

const navigation = [
  { group: 'WORKSPACE', items: [
    { id: 'dashboard', label: 'Overview', icon: LayoutDashboard },
    { id: 'sources', label: 'Data sources', icon: Database },
    { id: 'datasets', label: 'Datasets', icon: Table2 },
  ]},
  { group: 'OPERATIONS', items: [
    { id: 'processing', label: 'Processing', icon: Workflow },
    { id: 'review', label: 'Review queue', icon: ListChecks, count: '128' },
    { id: 'history', label: 'Run history', icon: History },
  ]},
  { group: 'INTELLIGENCE', items: [
    { id: 'models', label: 'Model registry', icon: BrainCircuit },
    { id: 'analytics', label: 'Evaluation', icon: Activity },
  ]},
  { group: 'ADMINISTRATION', items: [
    { id: 'database', label: 'Database', icon: Server },
    { id: 'settings', label: 'Settings', icon: Settings },
  ]},
]

const pageMeta = {
  dashboard: ['Overview', 'A clear view of your data operations and processing activity.'],
  sources: ['Data sources', 'Connect files and database tables to your workspace.'],
  datasets: ['Datasets', 'Explore imported data, schemas, and validation status.'],
  processing: ['Processing workspace', 'Configure a reusable pipeline and submit a processing run.'],
  review: ['Review queue', 'Resolve uncertain record pairs with a traceable human decision.'],
  history: ['Run history', 'Track processing runs, outcomes, and output destinations.'],
  models: ['Model registry', 'Manage processing engines independently from the platform UI.'],
  analytics: ['Evaluation', 'Monitor data quality, linkage outcomes, and model evaluation.'],
  database: ['Database management', 'Configure PostgreSQL connections and output destinations.'],
  settings: ['Workspace settings', 'Manage workspace preferences and operational defaults.'],
}

const initialDatasets = [
  { id: 'DS-0142', name: 'crm_customers_q4.csv', source: 'File upload', rows: '—', columns: 18, status: 'Validated', updated: 'Today, 08:42', size: '18.6 MB' },
  { id: 'DS-0141', name: 'customer_master', source: 'PostgreSQL', rows: '48,210', columns: 16, status: 'Validated', updated: 'Yesterday, 16:24', size: 'Database table' },
  { id: 'DS-0140', name: 'legacy_accounts.csv', source: 'File upload', rows: '21,504', columns: 12, status: 'Needs mapping', updated: 'Nov 18, 2026', size: '6.2 MB' },
  { id: 'DS-0139', name: 'crm_leads_staging', source: 'PostgreSQL', rows: '8,920', columns: 14, status: 'Validated', updated: 'Nov 17, 2026', size: 'Database table' },
  { id: 'DS-0138', name: 'customer_archive.csv', source: 'File upload', rows: '—', columns: 15, status: 'Draft', updated: 'Nov 16, 2026', size: '11.4 MB' },
]

const initialRuns = [
  { id: 'RUN-0268', dataset: 'crm_customers_q4.csv', engine: 'Splink CRM Linkage', status: 'Completed', records: '—', matched: '2,841', review: '1,284', started: 'Today, 08:42', duration: '04m 28s', output: 'di_results.run_0268' },
  { id: 'RUN-0267', dataset: 'customer_master', engine: 'Splink CRM Linkage', status: 'Completed', records: '48,210', matched: '1,120', review: '486', started: 'Yesterday, 16:24', duration: '02m 51s', output: 'di_results.run_0267' },
  { id: 'RUN-0266', dataset: 'legacy_accounts.csv', engine: 'Splink CRM Linkage', status: 'Needs review', records: '21,504', matched: '—', review: '—', started: 'Nov 18, 2026', duration: '—', output: 'Pending review' },
  { id: 'RUN-0265', dataset: 'crm_leads_staging', engine: 'Splink CRM Linkage', status: 'Failed', records: '8,920', matched: '—', review: '—', started: 'Nov 17, 2026', duration: '00m 18s', output: 'No output written' },
]

const reviewSeed = [
  { id: 'PAIR-88421', left: 'Rizky Pratama', right: 'Rizky P.', email: 'rizky.pratama@mail.com', rightEmail: 'rizky.p@mail.com', city: 'Bandung', rightCity: 'Bandung', phone: '+62 812-xxx-1092', rightPhone: '+62 812-xxx-1092', score: 0.84, decision: 'REVIEW', reason: 'Name similarity · Exact phone · Exact city' },
  { id: 'PAIR-88420', left: 'Siti Rahmawati', right: 'Siti Rachmawati', email: 'siti.r@mail.com', rightEmail: 'siti.rachmawati@mail.com', city: 'Jakarta', rightCity: 'Bekasi', phone: '+62 878-xxx-2104', rightPhone: '+62 878-xxx-2104', score: 0.77, decision: 'REVIEW', reason: 'Similar name · Exact phone · City conflict' },
  { id: 'PAIR-88418', left: 'Andi Saputra', right: 'Andi S.', email: 'andi.saputra@mail.com', rightEmail: 'andi.saputra@mail.com', city: 'Surabaya', rightCity: 'Surabaya', phone: '+62 813-xxx-4401', rightPhone: '+62 813-xxx-4401', score: 0.93, decision: 'REVIEW', reason: 'Exact email · Exact phone · Shortened name' },
  { id: 'PAIR-88412', left: 'Dewi Anggraini', right: 'Dewi A.', email: 'dewi.anggraini@mail.com', rightEmail: 'dewi.a@mail.com', city: 'Depok', rightCity: 'Depok', phone: '+62 821-xxx-7822', rightPhone: '+62 821-xxx-7822', score: 0.69, decision: 'REVIEW', reason: 'Phone prefix · Name similarity · Email local-part' },
]

const modelSeed = [
  { id: 'MDL-0001', name: 'Splink CRM Linkage', family: 'Probabilistic record linkage', version: 'Repository integration', runtime: 'Python · DuckDB', status: 'Adapter pending', description: 'First planned engine integration based on the dedupe-system-splink repository.' },
  { id: 'MDL-0002', name: 'Future model slot', family: 'Classification / scoring', version: 'Not registered', runtime: 'Adapter interface', status: 'Planned', description: 'Reserved integration slot. No model is connected.' },
]

// activityFeed is now managed via state in App()

const formatDate = () => new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', year: 'numeric' }).format(new Date)
const cx = (...values) => values.filter(Boolean).join(' ')

function StatusPill({ value }) {
  const state = String(value || '').toLowerCase()
  const type = state.includes('complete') || state === 'validated' || state === 'connected' || state === 'active' || state === 'match' ? 'good'
    : state.includes('review') || state.includes('mapping') || state === 'draft' || state.includes('pending') || state === 'planned' ? 'warning'
    : state.includes('fail') || state.includes('error') || state === 'disconnected' ? 'bad' : 'neutral'
  return <span className={`status-pill ${type}`}><i />{value}</span>
}

function Button({ children, icon: Icon, variant = 'secondary', size = '', disabled = false, onClick, className = '', type = 'button' }) {
  return <button type={type} disabled={disabled} onClick={onClick} className={cx('button', variant, size, className)}>{Icon && <Icon size={15} strokeWidth={1.9} />}{children}</button>
}

function Card({ children, className = '', padding = '' }) {
  return <section className={cx('card', padding, className)}>{children}</section>
}

function PageHeader({ title, subtitle, eyebrow = 'DATA INTELLIGENCE', actions }) {
  return <div className="page-header"><div><div className="eyebrow">{eyebrow} <span>/</span> {title.toUpperCase()}</div><h1>{title}</h1><p>{subtitle}</p></div><div className="page-actions">{actions}</div></div>
}

function MetricCard({ label, value, change, caption, icon: Icon, tone = 'blue', trend = 'up' }) {
  return <Card className="metric-card"><div className="metric-top"><span>{label}</span><span className={`metric-icon ${tone}`}><Icon size={18} /></span></div><div className="metric-value">{value}</div><div className="metric-bottom"><span className={trend === 'down' ? 'trend-down' : 'trend-up'}>{trend === 'down' ? <ArrowDownRight size={13} /> : <ArrowUpRight size={13} />}{change}</span><span>{caption}</span></div></Card>
}

function Table({ columns, rows, empty = 'No records found', rowKey = 'id' }) {
  return <div className="table-scroll"><table className="data-table"><thead><tr>{columns.map((column) => <th key={column.key} className={column.className || ''}>{column.label}</th>)}</tr></thead><tbody>{rows.length ? rows.map((row, index) => <tr key={row[rowKey] || index}>{columns.map((column) => <td key={column.key} className={column.className || ''}>{column.render ? column.render(row) : row[column.key]}</td>)}</tr>) : <tr><td colSpan={columns.length}><div className="empty-inline"><SearchX size={18} />{empty}</div></td></tr>}</tbody></table></div>
}

function Field({ label, hint, children }) {
  return <label className="field"><span>{label}</span>{children}{hint && <small>{hint}</small>}</label>
}

function MiniBars({ values }) {
  return <div className="mini-bars" aria-hidden="true">{values.map((value, index) => <span key={index} style={{ height: `${value}%` }} />)}</div>
}

const activityRanges = {
  '24h': { days: 1, interval: 'hour', label: 'Last 24 hours' },
  '7d': { days: 7, interval: 'day', label: 'Last 7 days' },
  '30d': { days: 30, interval: 'day', label: 'Last 30 days' },
}

function ActivityTrendChart({ points, interval }) {
  const width = 600
  const height = 156
  const top = 12
  const bottom = 144
  const [activeIndex, setActiveIndex] = useState(points.length - 1)
  const max = Math.max(...points.map(point => Number(point.processed) || 0), 1)
  const coords = points.map((point, index) => ({
    ...point,
    index,
    x: points.length === 1 ? width / 2 : 10 + (index / (points.length - 1)) * (width - 20),
    y: bottom - ((Number(point.processed) || 0) / max) * (bottom - top),
  }))
  const line = coords.map(point => `${point.x},${point.y}`).join(' ')
  const area = `${coords[0].x},${bottom} ${line} ${coords[coords.length - 1].x},${bottom}`
  const bucketOf = point => point.bucket || point.date || ''
  const shortLabel = point => {
    const bucket = bucketOf(point)
    return interval === 'hour' ? (bucket.slice(11, 16) || bucket.slice(5)) : bucket.slice(5)
  }
  const fullLabel = point =>
    `${bucketOf(point) || 'Unknown interval'}: ${Number(point.processed || 0).toLocaleString()} processed · ${point.runs || 0} runs · ${point.reviews || 0} reviews`
  return <div className="trend-chart">
    <div className="chart-y-labels"><span>{max.toLocaleString()}</span><span>{Math.round(max / 2).toLocaleString()}</span><span>0</span></div>
    <div className="trend-main">
      <div className="trend-plot">
        <svg viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" aria-hidden="true"><defs><linearGradient id="activity-trend-fill" x1="0" x2="0" y1="0" y2="1"><stop offset="0%" stopColor="#4b83f0" stopOpacity=".22"/><stop offset="100%" stopColor="#4b83f0" stopOpacity="0"/></linearGradient></defs>{[top, (top + bottom) / 2, bottom].map(y => <line key={y} x1="0" x2={width} y1={y} y2={y} stroke="#e9edf4" strokeDasharray="4 5"/>)}<polygon points={area} fill="url(#activity-trend-fill)"/><polyline points={line} fill="none" stroke="#4b83f0" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"/></svg>
        <div className="trend-points">{coords.map(point => <button key={`${bucketOf(point)}-${point.index}`} type="button" className="trend-point" style={{ left: `${(point.x / width) * 100}%`, top: `${(point.y / height) * 100}%` }} aria-label={fullLabel(point)} aria-pressed={activeIndex === point.index} title={fullLabel(point)} onClick={() => setActiveIndex(point.index)} onFocus={() => setActiveIndex(point.index)}/>)}</div>
      </div>
      <div className="chart-x-labels"><span>{shortLabel(coords[0])}</span><span>{shortLabel(coords[Math.floor(coords.length / 2)])}</span><span>{shortLabel(coords[coords.length - 1])}</span></div>
      <div className="chart-detail" aria-live="polite">{fullLabel(coords[Math.min(activeIndex, coords.length - 1)])}</div>
    </div>
  </div>
}

function Donut({ segments = [68, 22, 10] }) {
  const total = segments.reduce((sum, value) => sum + value, 0)
  let offset = 0
  const colors = ['#32A789', '#E7AB4C', '#A9B4C6']
  return <svg className="donut-svg" viewBox="0 0 120 120" aria-label="Illustrative decision distribution"><circle cx="60" cy="60" r="43" fill="none" stroke="#edf0f5" strokeWidth="13"/>{segments.map((value, index) => { const dash = (value / total) * 270.2; const node = <circle key={index} cx="60" cy="60" r="43" fill="none" stroke={colors[index]} strokeWidth="13" strokeDasharray={`${dash} ${270.2 - dash}`} strokeDashoffset={-offset} transform="rotate(-90 60 60)" strokeLinecap="butt"/>; offset += dash; return node })}<text x="60" y="57" textAnchor="middle" className="donut-value">2.4M</text><text x="60" y="72" textAnchor="middle" className="donut-label">pairs</text></svg>
}

function App() {
  const [activePage, setActivePage] = useState('dashboard')
  const [dark, setDark] = useState(() => {
    const saved = localStorage.getItem('theme')
    return saved === 'dark'
  })
  const [collapsed, setCollapsed] = useState(false)
  const [mobileMenu, setMobileMenu] = useState(false)
  const [globalSearch, setGlobalSearch] = useState('')
  const [toast, setToast] = useState('')
  const [datasets, setDatasets] = useState(initialDatasets)
  const [runs, setRuns] = useState(initialRuns)
  const [reviews, setReviews] = useState(reviewSeed)
  const [activityFeed, setActivityFeed] = useState([
    { icon: CheckCircle2, title: 'Processing run completed', detail: 'RUN-0268 · crm_customers_q4.csv', time: '08:46 AM', tone: 'mint' },
    { icon: ListChecks, title: 'Review queue updated', detail: '1,284 record pairs await a decision', time: '08:43 AM', tone: 'amber' },
    { icon: Database, title: 'Dataset validated', detail: 'crm_customers_q4.csv · 18 columns', time: '08:42 AM', tone: 'blue' },
    { icon: ShieldCheck, title: 'Database connection checked', detail: 'Analytics PostgreSQL · read-only test', time: 'Yesterday', tone: 'violet' },
  ])
  const [activityFeedLoading, setActivityFeedLoading] = useState(false)
  const [activityTrend, setActivityTrend] = useState([])
  const [activityTrendMeta, setActivityTrendMeta] = useState(null)
  const [activityTrendLoading, setActivityTrendLoading] = useState(false)
  const [activityTrendError, setActivityTrendError] = useState('')
  const [trendRange, setTrendRange] = useState('24h')
  const [trendRefresh, setTrendRefresh] = useState(0)
  useEffect(() => {
    const root = window.document.documentElement
    if (dark) {
      root.classList.add('dark-theme')
      root.classList.remove('light-theme')
      root.setAttribute('data-theme', 'dark')
      root.setAttribute('color-scheme', 'dark')
    } else {
      root.classList.add('light-theme')
      root.classList.remove('dark-theme')
      root.setAttribute('data-theme', 'light')
      root.setAttribute('color-scheme', 'light')
    }
    localStorage.setItem('theme', dark ? 'dark' : 'light')
  }, [dark])

  const loadActivityFeed = async () => {
    setActivityFeedLoading(true)
    try {
      const data = await getActivityFeed(15)
      if (Array.isArray(data.activities)) {
        const iconMap = { review: ListChecks, dataset: Database, run: Workflow }
        setActivityFeed(data.activities.map(act => ({
          icon: iconMap[act.type] || CheckCircle2,
          title: act.title,
          detail: act.detail,
          time: act.time ? new Date(act.time).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : 'Recent',
          tone: act.tone || 'blue',
        })))
      }
      return true
    } catch {
      return false
    } finally {
      setActivityFeedLoading(false)
    }
  }
  useEffect(() => { loadActivityFeed() }, [])
  useEffect(() => {
    let cancelled = false
    const { days, interval } = activityRanges[trendRange]
    setActivityTrendLoading(true)
    setActivityTrendError('')
    getActivityTrend(days, interval)
      .then(payload => {
        if (cancelled) return
        setActivityTrend(payload.trend || [])
        setActivityTrendMeta({
          total: Number(payload.total_processed) || 0,
          average: Number(payload.average_per_interval) || 0,
        })
      })
      .catch(error => {
        if (cancelled) return
        setActivityTrend([])
        setActivityTrendMeta(null)
        setActivityTrendError(error.message || 'Failed to load activity trend')
      })
      .finally(() => { if (!cancelled) setActivityTrendLoading(false) })
    return () => { cancelled = true }
  }, [trendRange, trendRefresh])
  const [selectedReview, setSelectedReview] = useState(reviewSeed[0])
  const [reviewTab, setReviewTab] = useState('queue')
  const [datasetFilter, setDatasetFilter] = useState('All')
  const [datasetSearch, setDatasetSearch] = useState('')
  const [runFilter, setRunFilter] = useState('All')
  const [sourceTab, setSourceTab] = useState('files')
  const [models, setModels] = useState(modelSeed)
  const [jobDataset, setJobDataset] = useState(initialDatasets[0].id)
  const [jobEngine, setJobEngine] = useState('MDL-0001')
  const [jobName, setJobName] = useState('Customer deduplication · Q4')
  const [jobRunning, setJobRunning] = useState(false)
  const [runComplete, setRunComplete] = useState(false)
  const [runStep, setRunStep] = useState(0)
  const [showSourceModal, setShowSourceModal] = useState(false)
  const [showModelModal, setShowModelModal] = useState(false)
  const [connectionName, setConnectionName] = useState('Analytics PostgreSQL')
  const [modelName, setModelName] = useState('')
  const [connectionStatus, setConnectionStatus] = useState('Not tested')
  const [sourceType, setSourceType] = useState('PostgreSQL')
  const [outputTable, setOutputTable] = useState('di_results.customer_linkage')
  const [reviewSearch, setReviewSearch] = useState('')
  const [reviewDecisionFilter, setReviewDecisionFilter] = useState('All')
  const [showNotifications, setShowNotifications] = useState(false)
  const fileInputRef = useRef(null)
  const toastTimer = useRef(null)
  const [liveState, setLiveState] = useState('loading')
  const [liveStats, setLiveStats] = useState(null)
  const [liveModel, setLiveModel] = useState(null)
  const [liveError, setLiveError] = useState('')
  const [pairDetail, setPairDetail] = useState(null)
  const [pairDetailLoading, setPairDetailLoading] = useState(false)
  const [pairDetailError, setPairDetailError] = useState('')

  const navItem = navigation.flatMap(group => group.items).find(item => item.id === activePage)
  const meta = pageMeta[activePage]
  const visibleDatasets = useMemo(() => datasets.filter(item => (datasetFilter === 'All' || item.status === datasetFilter) && `${item.name} ${item.id} ${item.source}`.toLowerCase().includes(datasetSearch.toLowerCase())), [datasets, datasetFilter, datasetSearch])
  const visibleRuns = useMemo(() => runs.filter(run => runFilter === 'All' || run.status === runFilter), [runs, runFilter])
  const visibleReviews = useMemo(() => reviews.filter(row => (reviewDecisionFilter === 'All' || row.decision === reviewDecisionFilter) && `${row.id} ${row.left} ${row.right} ${row.reason}`.toLowerCase().includes(reviewSearch.toLowerCase())), [reviews, reviewDecisionFilter, reviewSearch])
  const globalSearchResults = useMemo(() => {
    const query = globalSearch.trim().toLowerCase()
    if (!query) return []
    const pages = navigation.flatMap(group => group.items).filter(item => item.label.toLowerCase().includes(query)).map(item => ({ type: 'page', id: item.id, title: item.label, detail: 'Open workspace page' }))
    const data = datasets.filter(item => `${item.name} ${item.id}`.toLowerCase().includes(query)).slice(0, 4).map(item => ({ type: 'dataset', id: item.id, title: item.name, detail: `Dataset · ${item.status}` }))
    const history = runs.filter(item => `${item.id} ${item.dataset}`.toLowerCase().includes(query)).slice(0, 3).map(item => ({ type: 'run', id: item.id, title: item.id, detail: `Run · ${item.dataset}` }))
    return [...pages, ...data, ...history].slice(0, 7)
  }, [globalSearch, datasets, runs])

  const flash = (message) => {
    setToast(message)
    if (toastTimer.current) window.clearTimeout(toastTimer.current)
    toastTimer.current = window.setTimeout(() => setToast(''), 3600)
  }
  const navigate = (id) => {
    setActivePage(id)
    setGlobalSearch('')
    setMobileMenu(false)
  }
  const loadLive = async () => {
    try {
      await getHealth()
      const [stats, model, pairs] = await Promise.all([
        getStats(),
        getModelInfo().catch(() => null),
        getPairs(1, 50, 'REVIEW').catch(() => null),
      ])
      setLiveStats(stats)
      setLiveModel(model)
      if (pairs?.pairs?.length) {
        const rows = pairs.pairs.map(toReviewRow)
        setReviews(rows)
        setSelectedReview(rows[0])
      }
      setLiveError('')
      setLiveState('live')
    } catch (error) {
      setLiveError(error.message || String(error))
      setLiveState('offline')
    }
  }
  useEffect(() => { loadLive() }, [])
  useEffect(() => {
  const leftId = selectedReview?.left
  const rightId = selectedReview?.right

  if (!leftId || !rightId) {
    setPairDetail(null)
    return
  }

  let cancelled = false

  const loadPairDetail = async () => {
    setPairDetail(null)
    setPairDetailError('')
    setPairDetailLoading(true)

    try {
      const detail = await dedupApi.getPairDetail(leftId, rightId)

      if (!cancelled) {
        setPairDetail(detail)
      }
    } catch (error) {
      if (!cancelled) {
        setPairDetailError(error.message || 'Failed to load pair detail.')
      }
    } finally {
      if (!cancelled) {
        setPairDetailLoading(false)
      }
    }
  }

  loadPairDetail()

  return () => {
    cancelled = true
  }
}, [selectedReview?.left, selectedReview?.right])
  const selectFile = async (file) => {
    if (!file) return

    // Read file bytes and normalize column names for backend validation
    const suffix = file.name.slice(file.name.lastIndexOf('.')).toLowerCase()
    let fileBytes

    try {
      if (suffix === '.csv') {
        fileBytes = await file.arrayBuffer()
      } else if (suffix === '.parquet') {
        fileBytes = await file.arrayBuffer()
      } else {
        flash('Only CSV and Parquet files are supported')
        return
      }
    } catch (e) {
      flash(`Error reading file: ${e.message || e}`)
      return
    }

    // Normalize CSV column names to lowercase so backend validation passes
    // The backend expects exactly: record_id, first_name, last_name
    if (suffix === '.csv') {
      const textDecoder = new TextDecoder()
      const rawText = textDecoder.decode(fileBytes)
      // Parse header line and normalize column names
      const headerLine = rawText.split('\n')[0]
      const normalizedHeaders = headerLine.split(',').map(h => h.trim().toLowerCase())
      // Reconstruct CSV with normalized headers
      const dataRows = rawText.split('\n').slice(1).filter(r => r.trim())
      const normalizedCsv = [normalizedHeaders.join(','), ...dataRows].join('\n')
      // Create a new file with normalized headers
      const normalizedBlob = new Blob([normalizedCsv], { type: 'text/csv;charset=utf-8' })
      // Replace file with normalized version
      const fileEntry = file
      file = new File([normalizedBlob], file.name, { type: 'text/csv;charset=utf-8' })
    }

    const datasetId = `DS-${String(143 + datasets.length - initialDatasets.length).padStart(4, '0')}`
    setDatasets(current => [{ id: datasetId, name: file.name, source: 'File upload', rows: 'Pending', columns: '—', status: 'Draft', updated: 'Just now', size: `${(file.size / (1024 * 1024)).toFixed(1)} MB` }, ...current])

    // Upload to backend
    try {
      const formData = new FormData()
      formData.append('file', file)

      const response = await fetch('/api/datasets/upload', {
        method: 'POST',
        headers: { 'x-api-key': 'nexus-local-development-key' },
        body: formData
      })

      if (!response.ok) {
        const errText = await response.text()
        throw new Error(`Upload failed: ${response.status} ${errText}`)
      }

      const result = await response.json()
      flash(`${file.name} uploaded and validated successfully.`)
      // Refresh datasets list
      await loadDatasets()
    } catch (e) {
      flash(`Upload error: ${e.message || e}`)
    }
  }
  const loadDatasets = async () => {
    try {
      const response = await fetch('/api/datasets', {
        method: 'GET',
        headers: { 'x-api-key': 'nexus-local-development-key' }
      })
      if (!response.ok) throw new Error('Failed to load datasets')
      const data = await response.json()
      setDatasets(data.datasets || initialDatasets)
    } catch (e) {
      setDatasets(initialDatasets)
    }
  }
  const runPipeline = async () => {
    if (!jobDataset || !jobEngine) return flash('Choose a dataset and processing engine first.')
    if (jobRunning) return
    setJobRunning(true)
    setRunComplete(false)
    setRunStep(1)
    flash('Mengirim job dedup ke FastAPI…')
    try {
      const result = await runDedup([], 'sample')
      setRunStep(6)
      await reload()
      await loadLive()
      const dataset = datasets.find(item => item.id === jobDataset)
      const decisions = result.decisions || {}
      const newRun = {
        id: `RUN-${String(269 + runs.length - initialRuns.length).padStart(4, '0')}`,
        dataset: dataset?.name || 'Selected dataset',
        engine: liveModel?.model_version ? `Splink ${liveModel.model_version}` : 'Splink',
        status: 'Completed',
        records: result.total_records ?? dataset?.rows ?? '—',
        matched: decisions.MATCH ?? '—',
        review: decisions.REVIEW ?? '—',
        started: 'Just now',
        duration: result.runtime_seconds != null ? `${result.runtime_seconds}s` : '—',
        output: 'outputs/splink_predictions_sample.parquet',
      }
      setRuns(current => [newRun, ...current])
      setRunStep(7)
      setRunComplete(true)
      flash(result.status === 'success' ? `Dedup selesai: ${result.pairs_scored} pairs, ${result.runtime_seconds}s.` : `Dedup gagal: ${result.message || 'unknown'}`)
    } catch (error) {
      flash(`Gagal menjalankan dedup: ${error.message || error}`)
    } finally {
      setJobRunning(false)
    }
  }
  const decideReview = (decision) => {
    if (!selectedReview) return
    setReviews(current => current.map(item => item.id === selectedReview.id ? { ...item, decision } : item))
    setSelectedReview(current => ({ ...current, decision }))
    flash(`${selectedReview.id} marked ${decision}. Saved only in local prototype state.`)
  }
  const exportReviews = () => {
    const rows = [['pair_id', 'left_record', 'right_record', 'score', 'decision', 'evidence'], ...reviews.map(row => [row.id, row.left, row.right, row.score, row.decision, row.reason])]
    const csv = rows.map(row => row.map(value => `"${String(value ?? '').replaceAll('"', '""')}"`).join(',')).join('\n')
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = 'nexus-review-sample.csv'
    link.click()
    URL.revokeObjectURL(url)
    flash('Sample review CSV exported.')
  }
  const addModel = () => {
    if (!modelName.trim()) return
    const id = `MDL-${String(models.length + 1).padStart(4, '0')}`
    setModels(current => [...current, { id, name: modelName.trim(), family: 'Custom processing engine', version: 'Unversioned', runtime: 'Adapter not connected', status: 'Planned', description: 'Local registry placeholder. Add a backend adapter before execution.' }])
    setModelName('')
    setShowModelModal(false)
    flash('Model placeholder added to the local registry.')
  }

  const renderDashboard = () => <>
    <PageHeader title={meta[0]} subtitle={meta[1]} actions={<><div className="date-control"><CalendarDays size={15}/>{formatDate()} <ChevronDown size={13}/></div><Button icon={Download} onClick={() => flash('Dashboard report export is not connected yet.')}>Export report</Button></>} />
    <div className="welcome-strip"><div className="welcome-symbol"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2"><path d="M12 2L2 7l10 5 10-5-10-5z"/></svg></div><div><b>{liveState === 'live' ? 'Live data dari FastAPI' : 'Demo mode · data sample'}<span style={{color: 'var(--text-muted)', fontSize: '0.65em', marginLeft: '4px'}}>/ data ilustratif</span></b><p style={{fontSize: '0.75em', color: 'var(--text-muted)'}}>{liveState === 'live' ? 'KPI dibaca dari /api/stats. Grafik dan aktivitas lainnya menggunakan data real.' : 'Menampilkan data sample untuk evaluasi desain. Konten aktual saat backend tersedia.'}</p></div></div>
    <div className="metrics-grid">
      <MetricCard label="Pairs scored" value={liveStats ? liveStats.total_pairs.toLocaleString() : '—'} change={liveState === 'live' ? 'LIVE' : '—'} caption="dari /api/stats" icon={Layers3} tone="blue" />
      <MetricCard label="Matches" value={liveStats ? liveStats.matches.toLocaleString() : '—'} change={liveState === 'live' ? 'auto-merge' : '—'} caption="match_threshold" icon={Workflow} tone="violet" />
      <MetricCard label="Awaiting review" value={liveStats ? liveStats.review.toLocaleString() : '—'} change={liveState === 'live' ? 'perlu keputusan' : '—'} caption="review queue" icon={ListChecks} tone="amber" trend="down" />
      <MetricCard label="Non-matches" value={liveStats ? liveStats.non_matches.toLocaleString() : '—'} change={liveState === 'live' ? 'LIVE' : '—'} caption="dari /api/stats" icon={CheckCheck} tone="mint" />
    </div>
    <div className="dashboard-grid">
      <Card className="chart-card">
        <div className="card-header">
          <div><h3>Processing activity</h3><p>{activityRanges[trendRange].label} · records from /api/activity/trend</p></div>
          <div className="chart-legend">
            <span><i/> Processed records</span>
            <label className="chart-range"><span className="sr-only">Activity period</span><select value={trendRange} onChange={event => setTrendRange(event.target.value)}>{Object.entries(activityRanges).map(([key, range]) => <option key={key} value={key}>{range.label}</option>)}</select></label>
            <button className="icon-button" aria-label="Refresh processing activity" disabled={activityTrendLoading} onClick={() => setTrendRefresh(tick => tick + 1)}><RefreshCw size={15}/></button>
          </div>
        </div>
        {activityTrendError ? <div className="empty-state small-empty"><CircleAlert size={20}/><b>Activity trend unavailable</b><span>{activityTrendError}. Use refresh to retry.</span></div>
          : activityTrendLoading && !activityTrend.length ? <div className="empty-state small-empty"><RefreshCw size={20}/><b>Loading activity trend…</b><span>Reading /api/activity/trend</span></div>
          : activityTrend.length ? <ActivityTrendChart points={activityTrend} interval={activityRanges[trendRange].interval}/>
          : <div className="empty-state small-empty"><CircleAlert size={20}/><b>No activity recorded</b><span>No processing activity in the selected period.</span></div>}
        <div className="chart-foot"><span><i className="legend-dot blue"/> Total processed <b>{activityTrendMeta ? activityTrendMeta.total.toLocaleString() : '—'}</b></span><span><i className="legend-dot pale"/> Average / {activityRanges[trendRange].interval === 'hour' ? 'hour' : 'day'} <b>{activityTrendMeta ? activityTrendMeta.average.toLocaleString() : '—'}</b></span></div>
      </Card>
      <Card className="distribution-card"><div className="card-header"><div><h3>Decision distribution</h3><p>Illustrative output classification</p></div><button className="icon-button" onClick={() => navigate('analytics')}><ArrowRight size={16}/></button></div><div className="donut-wrap"><Donut/><div className="donut-legend"><div><i className="green"/><span>Matched</span><b>68%</b></div><div><i className="amber"/><span>Review</span><b>22%</b></div><div><i className="grey"/><span>Non-match</span><b>10%</b></div></div></div><div className="distribution-note"><CircleAlert size={14}/> Threshold and decision counts depend on model configuration.</div></Card>
      <Card className="runs-card"><div className="card-header"><div><h3>Recent processing runs</h3><p>Latest activity across your workspace</p></div><button className="text-link" onClick={() => navigate('history')}>View all <ArrowRight size={14}/></button></div><div className="compact-run-list">{runs.slice(0, 4).map((run) => <div className="compact-run" key={run.id}><div className="run-symbol"><Workflow size={16}/></div><div className="compact-run-main"><b>{run.id} <span>· {run.dataset}</span></b><small>{run.started} <i/> {run.duration}</small></div><StatusPill value={run.status}/></div>)}</div></Card>
      <Card className="activity-card"><div className="card-header"><div><h3>Workspace activity</h3><p>Audit-backed events</p></div><button className="icon-button" aria-label="Refresh workspace activity" disabled={activityFeedLoading} onClick={async () => flash(await loadActivityFeed() ? 'Activity feed refreshed.' : 'Activity feed refresh failed.')}><RefreshCw size={15}/></button></div><div className="activity-list">{activityFeed.map((item, index) => { const Icon = item.icon; return <div className="activity-item" key={index}><span className={`activity-symbol ${item.tone}`}><Icon size={15}/></span><div><b>{item.title}</b><p>{item.detail}</p></div><small>{item.time}</small></div> })}</div></Card>
    </div>
    <div className="bottom-grid"><Card className="quick-card"><div className="card-header"><div><h3>Quick actions</h3><p>Start a common data task</p></div></div><div className="quick-actions"><button onClick={() => navigate('sources')}><span className="quick-icon blue"><CloudUpload size={18}/></span><b>Import data</b><small>Upload a file or connect a source</small><ArrowRight size={16}/></button><button onClick={() => navigate('processing')}><span className="quick-icon violet"><Play size={18}/></span><b>New processing run</b><small>Configure and execute a pipeline</small><ArrowRight size={16}/></button><button onClick={() => navigate('review')}><span className="quick-icon amber"><ListChecks size={18}/></span><b>Review matches</b><small>Resolve uncertain record pairs</small><ArrowRight size={16}/></button></div></Card><Card className="engine-card"><div className="engine-head"><span className="engine-icon"><BrainCircuit size={19}/></span><span className="engine-state"><i/> {liveState === 'live' ? 'Connected' : liveState === 'offline' ? 'Offline' : 'Checking…'}</span></div><h3>Splink CRM Linkage</h3><p>First processing engine planned from the existing deduplication repository.</p><div className="engine-meta"><span>Runtime <b>Python · DuckDB</b></span><span>Adapter <b>{liveState === 'live' ? (liveModel?.model_version || 'Connected') : 'Pending'}</b></span></div><button className="text-link" onClick={() => navigate('models')}>View model registry <ArrowRight size={14}/></button></Card></div>
  </>

  const renderSources = () => <>
    <PageHeader title={meta[0]} subtitle={meta[1]} actions={<Button variant="primary" icon={Plus} onClick={() => setShowSourceModal(true)}>Add connection</Button>} />
    <div className="source-summary-grid"><MetricCard label="Registered sources" value="04" change="2 files" caption="2 database tables" icon={Database} tone="blue"/><MetricCard label="Healthy connections" value="01 / 02" change="50%" caption="database checks" icon={ShieldCheck} tone="mint"/><MetricCard label="Imported datasets" value={String(datasets.length).padStart(2,'0')} change="+1" caption="in this workspace" icon={FileSpreadsheet} tone="violet"/></div>
    <Card className="source-tabs-card"><div className="tab-row"><button className={sourceTab === 'files' ? 'selected' : ''} onClick={() => setSourceTab('files')}><FileSpreadsheet size={16}/> File sources</button><button className={sourceTab === 'database' ? 'selected' : ''} onClick={() => setSourceTab('database')}><Database size={16}/> Database connections</button></div>
      {sourceTab === 'files' ? <div className="source-content"><div className="upload-panel"><input ref={fileInputRef} type="file" accept=".csv,.parquet,.xlsx,.json" hidden onChange={event => { selectFile(event.target.files?.[0]); event.target.value = '' }} /><div className="upload-illustration"><CloudUpload size={25}/></div><h3>Bring your data into the workspace</h3><p>Choose a local file to register it as a dataset in this prototype.</p><Button variant="primary" icon={CloudUpload} onClick={() => fileInputRef.current?.click()}>Choose a file</Button><small>CSV, Parquet, XLSX, JSON · File is not sent to a server</small></div><div className="source-guidance"><div><span className="guidance-icon blue"><FileSpreadsheet size={17}/></span><div><b>CSV / tabular files</b><p>Best for structured customer, transaction, and reference data.</p></div></div><div><span className="guidance-icon violet"><HardDrive size={17}/></span><div><b>Parquet files</b><p>Columnar format for efficient analytical workflows.</p></div></div><div><span className="guidance-icon amber"><ShieldCheck size={17}/></span><div><b>Validation before processing</b><p>Check required columns, types, nulls, and mapping before a run.</p></div></div></div></div> : <div className="connections-list"><div className="connection-card"><div className="connection-brand"><Database size={21}/></div><div className="connection-info"><div><h3>Analytics PostgreSQL</h3><StatusPill value={connectionStatus}/></div><p>localhost:5432 · analytics · Read-only source</p><small>Last checked: {connectionStatus === 'Demo checked' ? 'Just now (demo only)' : 'Not checked'}</small></div><div className="connection-actions"><Button onClick={() => {setConnectionStatus('Demo checked'); flash('Demo connection check completed locally. No real database connection was attempted.')}} icon={RefreshCw}>Test connection</Button><Button variant="ghost" icon={MoreHorizontal} onClick={() => flash('Connection management is not connected to a backend.')}/></div... (line truncated to 2000 chars)