import { useCallback, useEffect, useMemo, useState } from 'react'
import { apiRequest, type ApiContext, type InsightsReport } from './api'

interface InsightsPageProps {
  apiContext: ApiContext
}

type RangePreset = 7 | 30 | 90

function dateInputValue(date: Date) {
  return date.toISOString().slice(0, 10)
}

function presetStart(days: RangePreset) {
  const date = new Date()
  date.setUTCDate(date.getUTCDate() - (days - 1))
  return dateInputValue(date)
}

export function InsightsPage({ apiContext }: InsightsPageProps) {
  const [report, setReport] = useState<InsightsReport | null>(null)
  const [preset, setPreset] = useState<RangePreset | null>(30)
  const [startDate, setStartDate] = useState(presetStart(30))
  const [endDate, setEndDate] = useState(dateInputValue(new Date()))
  const [locationId, setLocationId] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      setBusy(true)
      setError('')
      const params = new URLSearchParams({ start_date: startDate, end_date: endDate })
      if (locationId) params.set('location_id', locationId)
      setReport(
        await apiRequest<InsightsReport>(
          `/api/v1/reports/insights?${params.toString()}`,
          apiContext,
        ),
      )
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to load insights')
    } finally {
      setBusy(false)
    }
  }, [apiContext, endDate, locationId, startDate])

  useEffect(() => {
    void load()
  }, [load])

  function selectPreset(days: RangePreset) {
    setPreset(days)
    setStartDate(presetStart(days))
    setEndDate(dateInputValue(new Date()))
  }

  const appointmentPeak = useMemo(
    () => Math.max(1, ...(report?.trend.map((point) => point.appointments) ?? [])),
    [report],
  )
  const revenuePeak = useMemo(
    () => Math.max(1, ...(report?.trend.map((point) => Math.max(0, point.net_revenue_cents)) ?? [])),
    [report],
  )

  return (
    <div className="page insights-page">
      <section className="insights-heading">
        <div>
          <span className="eyebrow">Studio intelligence</span>
          <h1>Insights</h1>
          <p>Track collected revenue, visit outcomes, resource capacity, retention, memberships, and message delivery from authoritative operational records.</p>
        </div>
        <div className="report-range-pills" aria-label="Reporting period">
          {([7, 30, 90] as RangePreset[]).map((days) => (
            <button
              className={preset === days ? 'active' : ''}
              key={days}
              onClick={() => selectPreset(days)}
            >
              {days} days
            </button>
          ))}
        </div>
      </section>

      <section className="report-filter-bar">
        <label>
          <span>From</span>
          <input
            type="date"
            value={startDate}
            max={endDate}
            onChange={(event) => {
              setPreset(null)
              setStartDate(event.target.value)
            }}
          />
        </label>
        <label>
          <span>Through</span>
          <input
            type="date"
            value={endDate}
            min={startDate}
            onChange={(event) => {
              setPreset(null)
              setEndDate(event.target.value)
            }}
          />
        </label>
        <label>
          <span>Location</span>
          <select value={locationId} onChange={(event) => setLocationId(event.target.value)}>
            <option value="">All assigned locations</option>
            {report?.locations.map((location) => (
              <option key={location.id} value={location.id}>{location.name}</option>
            ))}
          </select>
        </label>
        <button className="secondary-button" disabled={busy} onClick={() => void load()}>
          {busy ? 'Refreshing…' : 'Refresh'}
        </button>
      </section>

      {error && (
        <div className="inline-error">
          <span>{error}</span>
          <button onClick={() => void load()}>Retry</button>
        </div>
      )}

      {!report && busy ? (
        <section className="panel report-loading"><span className="loading-ring" /><strong>Calculating studio performance</strong></section>
      ) : !report ? (
        <section className="panel"><EmptyReport text="Adjust the filters or retry to load studio insights." /></section>
      ) : (
        <>
          <section className="insights-metrics">
            <MetricCard label="Net collected" value={formatMoney(report.financial.net_revenue_cents)} detail={`${report.financial.successful_payments} successful payments`} />
            <MetricCard label="Appointments" value={formatNumber(report.appointments.total)} detail={`${report.appointments.completed} completed · ${report.appointments.no_show} no-shows`} />
            <MetricCard label="Resource utilization" value={formatRate(report.appointments.utilization_rate)} detail={`${report.operations.resources_needing_attention} resources need attention`} />
            <MetricCard label="Returning clients" value={formatRate(report.clients.returning_rate)} detail={`${report.clients.returning_clients} returning · ${report.clients.new_clients} new`} />
            <MetricCard label="Estimated monthly recurring" value={formatMoney(report.memberships.estimated_monthly_recurring_cents)} detail={`${report.memberships.active_memberships} active memberships`} />
            <MetricCard label="Message delivery" value={formatRate(report.communications.delivery_rate)} detail={`${report.communications.delivered} delivered · ${report.communications.failed} failed`} />
          </section>

          <section className="report-dashboard-grid">
            <article className="panel report-trend-panel">
              <div className="panel-heading">
                <div><span className="eyebrow">Daily performance</span><h2>Bookings and collected revenue</h2></div>
                <span className="report-date-label">{formatDate(report.start_date)} – {formatDate(report.end_date)}</span>
              </div>
              <div className="trend-legend">
                <span><i className="legend-bookings" /> Appointments</span>
                <span><i className="legend-revenue" /> Net collected</span>
              </div>
              <div className="trend-chart">
                {report.trend.map((point, index) => (
                  <div className="trend-column" key={point.date} title={`${formatDate(point.date)} · ${point.appointments} appointments · ${formatMoney(point.net_revenue_cents)}`}>
                    <div className="trend-bars">
                      <span className="appointment-bar" style={{ height: `${Math.max(3, (point.appointments / appointmentPeak) * 100)}%` }} />
                      <span className="revenue-bar" style={{ height: `${Math.max(3, (Math.max(0, point.net_revenue_cents) / revenuePeak) * 100)}%` }} />
                    </div>
                    {(index === 0 || index === report.trend.length - 1 || index % Math.ceil(report.trend.length / 5) === 0) && <small>{shortDate(point.date)}</small>}
                  </div>
                ))}
              </div>
            </article>

            <article className="panel report-health-panel">
              <div className="panel-heading"><div><span className="eyebrow">Business health</span><h2>Retention and recurring access</h2></div></div>
              <HealthRow label="Clients served" value={report.clients.clients_seen} detail={`${report.clients.new_clients} first-time in range`} />
              <HealthRow label="Active memberships" value={report.memberships.active_memberships} detail={`${report.memberships.outstanding_credits} outstanding credits`} />
              <HealthRow label="Appointment completion" value={formatRate(report.appointments.completion_rate)} detail={`${report.appointments.canceled} cancellations`} />
              <HealthRow label="Blocking operation tasks" value={report.operations.open_blocking_tasks} detail={`${report.operations.resources_needing_attention} resources unavailable`} />
              <HealthRow label="Refunds" value={formatMoney(report.financial.refunds_cents)} detail={`${formatMoney(report.financial.gross_revenue_cents)} gross collected`} />
            </article>
          </section>

          <section className="report-breakdown-grid">
            <article className="panel">
              <div className="panel-heading"><div><span className="eyebrow">Capacity</span><h2>Resource utilization</h2></div></div>
              {report.resource_utilization.length === 0 ? <EmptyReport text="No resources are available for this scope." /> : report.resource_utilization.map((resource) => (
                <div className="report-progress-row" key={resource.resource_id}>
                  <div><strong>{resource.resource_name}</strong><span>{resource.location_name} · {resource.reserved_minutes} of {resource.available_minutes} min</span></div>
                  <strong>{formatRate(resource.utilization_rate)}</strong>
                  <div className="progress-track"><span style={{ width: `${Math.min(100, resource.utilization_rate)}%` }} /></div>
                  <small className={`status-dot status-${resource.status}`}>{humanize(resource.status)}{resource.open_tasks ? ` · ${resource.open_tasks} open tasks` : ''}</small>
                </div>
              ))}
            </article>

            <article className="panel">
              <div className="panel-heading"><div><span className="eyebrow">Demand mix</span><h2>Modality performance</h2></div></div>
              {report.modality_performance.length === 0 ? <EmptyReport text="No appointment activity exists in this range." /> : report.modality_performance.map((modality) => (
                <div className="modality-report-row" key={modality.modality_id}>
                  <span className="modality-report-mark" style={{ backgroundColor: modality.accent_color }} />
                  <div><strong>{modality.modality_name}</strong><span>{modality.completed} completed of {modality.appointments} appointments</span></div>
                  <strong>{formatRate(modality.completion_rate)}</strong>
                </div>
              ))}
            </article>
          </section>
        </>
      )}
    </div>
  )
}

function MetricCard({ label, value, detail }: { label: string; value: string; detail: string }) {
  return <article className="insight-metric-card"><span>{label}</span><strong>{value}</strong><p>{detail}</p></article>
}

function HealthRow({ label, value, detail }: { label: string; value: string | number; detail: string }) {
  return <div className="report-health-row"><div><strong>{label}</strong><span>{detail}</span></div><strong>{value}</strong></div>
}

function EmptyReport({ text }: { text: string }) {
  return <div className="empty-state compact"><strong>No report data</strong><span>{text}</span></div>
}

function formatMoney(value: number) {
  return new Intl.NumberFormat(undefined, { style: 'currency', currency: 'USD', maximumFractionDigits: 0 }).format(value / 100)
}

function formatNumber(value: number) {
  return new Intl.NumberFormat().format(value)
}

function formatRate(value: number) {
  return `${value.toFixed(1)}%`
}

function formatDate(value: string) {
  return new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' }).format(new Date(`${value}T00:00:00Z`))
}

function shortDate(value: string) {
  return new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' }).format(new Date(`${value}T00:00:00Z`))
}

function humanize(value: string) {
  return value.replace(/_/g, ' ')
}
