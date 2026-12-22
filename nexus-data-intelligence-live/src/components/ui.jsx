import React from 'react'
import {
  AlertTriangle,
  ArrowDownRight,
  ArrowUpRight,
  Check,
  CheckCircle2,
  CircleAlert,
  Loader2,
  SearchX,
} from 'lucide-react'

export const cx = (...values) => values.filter(Boolean).join(' ')

export function StatusPill({ value }) {
  const state = String(value || '').toLowerCase()
  const type =
    state === 'healthy' || state === 'ok' || state === 'available' || state === 'evaluated' || state === 'enabled' || state === 'aman' || state === 'green'
      ? 'good'
      : state.includes('complete') || state === 'validated' || state === 'connected' || state === 'active' || state === 'match'
        ? 'good'
        : state.includes('review') || state.includes('mapping') || state === 'draft' || state === 'pending' || state === 'planned' || state === 'warning' || state === 'stale' || state === 'success' || state === 'perlu dicek' || state === 'yellow'
          ? 'warning'
          : state.includes('fail') || state.includes('error') || state === 'disconnected' || state === 'missing' || state === 'unknown' || state === 'invalid' || state === 'disabled' || state === 'belum bisa dipakai' || state === 'red'
            ? 'bad'
            : state === 'rebuilt' || state === 'ingested' || state === 'uploaded' || state === 'saved'
              ? 'good'
              : state === 'duplicate' || state === 'not_run'
                ? 'warning'
                : 'neutral'
  return (
    <span className={`status-pill ${type}`}>
      <i />
      {value}
    </span>
  )
}

export function AlertBanner({ tone = 'info', title, children }) {
  const Icon = tone === 'success' ? CheckCircle2 : tone === 'warning' ? AlertTriangle : CircleAlert
  return (
    <div className={`alert-banner alert-${tone}`} role="status">
      <span className="alert-icon">
        <Icon size={18} />
      </span>
      <div className="alert-copy">
        {title && <b>{title}</b>}
        {children && <p>{children}</p>}
      </div>
    </div>
  )
}

export function Button({ children, icon: Icon, variant = 'secondary', size = '', disabled = false, onClick, className = '', type = 'button' }) {
  return (
    <button type={type} disabled={disabled} onClick={onClick} className={cx('button', variant, size, className)}>
      {Icon && <Icon size={15} strokeWidth={1.9} />}
      {children}
    </button>
  )
}

export function Card({ children, className = '', padding = '' }) {
  return <section className={cx('card', padding, className)}>{children}</section>
}

export function PageHeader({ title, subtitle, eyebrow = 'HYPERDATA', actions }) {
  return (
    <div className="page-header">
      <div>
        <div className="eyebrow">
          {eyebrow} <span>/</span> {title.toUpperCase()}
        </div>
        <h1>{title}</h1>
        <p>{subtitle}</p>
      </div>
      <div className="page-actions">{actions}</div>
    </div>
  )
}

export function Table({ columns, rows, empty = 'No records found', rowKey = 'id' }) {
  return (
    <div className="table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            {columns.map((column) => (
              <th key={column.key} className={column.className || ''}>
                {column.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.length ? (
            rows.map((row, index) => (
              <tr key={row[rowKey] || index}>
                {columns.map((column) => (
                  <td key={column.key} className={column.className || ''}>
                    {column.render ? column.render(row) : row[column.key]}
                  </td>
                ))}
              </tr>
            ))
          ) : (
            <tr>
              <td colSpan={columns.length}>
                <div className="empty-inline">
                  <SearchX size={18} />
                  {empty}
                </div>
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}

export function Field({ label, hint, children }) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint && <small>{hint}</small>}
    </label>
  )
}

export function MiniBars({ values }) {
  return (
    <div className="mini-bars" aria-hidden="true">
      {values.map((value, index) => (
        <span key={index} style={{ height: `${value}%` }} />
      ))}
    </div>
  )
}

export function Donut({ segments, total, hoveredIndex, onHoverChange }) {
  let offset = 0
  const colors = ['#32A789', '#E7AB4C', '#A9B4C6']
  const labels = ['Matched', 'Review', 'Non-match']
  const centerValue = hoveredIndex === null ? total : segments[hoveredIndex]
  const centerLabel = hoveredIndex === null ? 'pairs' : labels[hoveredIndex]
  const safeTotal = total > 0 ? total : 1
  return (
    <svg className="donut-svg" viewBox="0 0 120 120" role="img" aria-label="Decision distribution from prediction data" onMouseLeave={() => onHoverChange(null)}>
      {segments.map((value, index) => {
        const dash = (value / safeTotal) * 270.2
        const node = (
          <circle
            key={index}
            cx="60"
            cy="60"
            r="43"
            fill="none"
            stroke={colors[index]}
            strokeWidth={hoveredIndex === null || hoveredIndex === index ? 13 : 9}
            opacity={hoveredIndex === null || hoveredIndex === index ? 1 : 0.32}
            strokeDasharray={`${dash} ${270.2 - dash}`}
            strokeDashoffset={-offset}
            transform="rotate(-90 60 60)"
            strokeLinecap="butt"
            onMouseEnter={() => onHoverChange(index)}
          />
        )
        offset += dash
        return node
      })}
      <text x="60" y="57" textAnchor="middle" className="donut-value">
        {centerValue.toLocaleString()}
      </text>
      <text x="60" y="72" textAnchor="middle" className="donut-label">
        {centerLabel}
      </text>
    </svg>
  )
}

export function MetricCard({ label, value, change, caption, icon: Icon, tone = 'blue', trend = 'up' }) {
  return (
    <Card className="metric-card">
      <div className="metric-top">
        <span>{label}</span>
        <span className={`metric-icon ${tone}`}>{Icon && <Icon size={18} />}</span>
      </div>
      <div className="metric-value">{value}</div>
      <div className="metric-bottom">
        <span className={trend === 'down' ? 'trend-down' : 'trend-up'}>
          {trend === 'down' ? <ArrowDownRight size={13} /> : <ArrowUpRight size={13} />}
          {change}
        </span>
        <span>{caption}</span>
      </div>
    </Card>
  )
}

const PIPELINE_STAGES = [
  { key: 'standardize', label: 'Standardize' },
  { key: 'block', label: 'Block' },
  { key: 'score', label: 'Score' },
  { key: 'cluster', label: 'Cluster' },
]

export function StageStepper({ status, activeStage }) {
  const normalized = String(status || '').toLowerCase()
  const isCompleted = ['completed', 'success', 'succeeded'].includes(normalized)
  const isFailed = normalized.includes('fail') || normalized.includes('error')
  const isRunning = normalized === 'running' || normalized === 'in_progress'
  const stageIdx = PIPELINE_STAGES.findIndex((s) => s.key === String(activeStage || '').toLowerCase())

  return (
    <div className="stage-stepper" aria-label="Pipeline stages">
      {PIPELINE_STAGES.map((stage, idx) => {
        const done = isCompleted || (stageIdx > idx)
        const current = isRunning && (stageIdx === idx || (stageIdx === -1 && idx === 0))
        const failed = isFailed && (stageIdx === idx || (stageIdx === -1 && idx === 0))
        const stateClass = done ? 'done' : failed ? 'failed' : current ? 'active' : 'pending'
        return (
          <div key={stage.key} className={`stage-step ${stateClass}`}>
            <span className="stage-dot">
              {done ? <Check size={11} strokeWidth={2.5} /> : current ? <Loader2 size={11} className="spin" /> : idx + 1}
            </span>
            <span className="stage-label">{stage.label}</span>
            {idx < PIPELINE_STAGES.length - 1 && <span className="stage-line" />}
          </div>
        )
      })}
    </div>
  )
}

export function FieldDiff({ value, compareTo }) {
  const a = String(value ?? '')
  const b = String(compareTo ?? '')
  if (!a || !b || a === b) {
    return <span>{a || '-'}</span>
  }
  const len = Math.max(a.length, b.length)
  const spans = []
  let buffer = ''
  let bufferDiff = false

  for (let i = 0; i < len; i++) {
    const ch = a[i]
    if (ch === undefined) break
    const isDiff = ch.toLowerCase() !== (b[i] ?? '').toLowerCase()
    if (i === 0) {
      buffer = ch
      bufferDiff = isDiff
    } else if (isDiff === bufferDiff) {
      buffer += ch
    } else {
      spans.push(
        bufferDiff ? (
          <mark key={i} className="diff-char">
            {buffer}
          </mark>
        ) : (
          <span key={i}>{buffer}</span>
        ),
      )
      buffer = ch
      bufferDiff = isDiff
    }
  }
  if (buffer) {
    spans.push(
      bufferDiff ? (
        <mark key="end" className="diff-char">
          {buffer}
        </mark>
      ) : (
        <span key="end">{buffer}</span>
      ),
    )
  }
  return <span className="field-diff">{spans}</span>
}

export function MatchWeightBar({ weight = 0, max = 10 }) {
  const numeric = Number(weight) || 0
  const pct = Math.min(100, Math.max(4, Math.round((Math.abs(numeric) / max) * 100)))
  const tone = numeric >= 0 ? 'positive' : 'negative'
  return (
    <div className="weight-bar-wrap" title={`Match weight: ${numeric.toFixed(2)}`}>
      <span className="weight-bar-track">
        <span className={`weight-bar-fill ${tone}`} style={{ width: `${pct}%` }} />
      </span>
      <small className="mono-id">{numeric >= 0 ? `+${numeric.toFixed(1)}` : numeric.toFixed(1)}</small>
    </div>
  )
}
