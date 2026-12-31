import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { apiRequest, type ApiContext, type StaffPayReport, type StaffPayRow } from './api'

function isoDate(value: Date) {
  return `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, '0')}-${String(value.getDate()).padStart(2, '0')}`
}

function presets(studioToday: string) {
  const [year, month, day] = studioToday.split('-').map(Number)
  const today = new Date(year, month - 1, day)
  const firstOfMonth = new Date(today.getFullYear(), today.getMonth(), 1)
  const lastMonthStart = new Date(today.getFullYear(), today.getMonth() - 1, 1)
  const lastMonthEnd = new Date(today.getFullYear(), today.getMonth(), 0)
  const twoWeeks = new Date(today)
  twoWeeks.setDate(today.getDate() - 13)
  return [
    { label: 'This month', start: isoDate(firstOfMonth), end: isoDate(today) },
    { label: 'Last 2 weeks', start: isoDate(twoWeeks), end: isoDate(today) },
    { label: 'Last month', start: isoDate(lastMonthStart), end: isoDate(lastMonthEnd) },
  ]
}

function csvCell(value: string | number) {
  if (typeof value === 'number') return String(value)
  const text = value
  const safe = /^[=+\-@\t\r]/.test(text) ? `'${text}` : text
  return `"${safe.replace(/"/g, '""')}"`
}

const money = (cents: number) => new Intl.NumberFormat(undefined, { style: 'currency', currency: 'USD' }).format(cents / 100)

export function StaffPayPanel({ apiContext }: { apiContext: ApiContext }) {
  const [period, setPeriod] = useState<{ label: string; start: string; end: string } | null>(null)
  const [studioToday, setStudioToday] = useState('')
  const [report, setReport] = useState<StaffPayReport | null>(null)
  const [editing, setEditing] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    try {
      setError('')
      const query = period ? `?start_date=${period.start}&end_date=${period.end}` : ''
      const result = await apiRequest<StaffPayReport>(`/api/v1/staff-pay${query}`, apiContext)
      if (!period) setStudioToday(result.end_date)
      setReport(result)
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to load staff pay')
    }
  }, [apiContext, period])

  useEffect(() => { void load() }, [load])

  async function saveRates(row: StaffPayRow, event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const cents = (name: string) => Math.round(Number(form.get(name) || 0) * 100)
    try {
      setBusy(true)
      setError('')
      await apiRequest<void>(`/api/v1/staff-pay/rates/${row.user_id}`, apiContext, {
        method: 'PUT',
        body: { hourly_rate_cents: cents('hourly'), session_rate_cents: cents('session'), commission_percent: Number(form.get('commission') || 0) },
      })
      setEditing('')
      await load()
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to save pay rates')
    } finally {
      setBusy(false)
    }
  }

  function downloadCsv() {
    if (!report) return
    const header = ['Team member', 'Role', 'Sessions', 'Hours', 'Sales rung up', 'Hourly pay', 'Session pay', 'Commission', 'Estimated pay']
    const lines = report.staff.map((row) => [row.name, row.role, row.sessions, row.hours, row.sales_cents / 100, row.hourly_pay_cents / 100, row.session_pay_cents / 100, row.commission_cents / 100, row.total_pay_cents / 100])
    const csv = [header, ...lines].map((line) => line.map(csvCell).join(',')).join('\n')
    const link = document.createElement('a')
    link.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }))
    link.download = `staff-pay-${report.start_date}-to-${report.end_date}.csv`
    link.click()
    URL.revokeObjectURL(link.href)
  }

  const shown = period ?? { start: report?.start_date ?? '', end: report?.end_date ?? '' }

  return (
    <section className="panel staff-pay">
      <div className="panel-heading">
        <div><span className="eyebrow">Payroll estimate</span><h2>Staff pay and commission</h2></div>
        <div className="staff-pay-controls">
          {studioToday && presets(studioToday).map((preset) => (
            <button key={preset.label} className={preset.start === shown.start && preset.end === shown.end ? 'chip active' : 'chip'} onClick={() => setPeriod(preset)}>{preset.label}</button>
          ))}
          <input type="date" aria-label="Start date" value={shown.start} max={shown.end} onChange={(event) => event.target.value && setPeriod({ label: 'Custom', start: event.target.value, end: shown.end })} />
          <input type="date" aria-label="End date" value={shown.end} min={shown.start} onChange={(event) => event.target.value && setPeriod({ label: 'Custom', start: shown.start, end: event.target.value })} />
          <button className="secondary-button" disabled={!report?.staff.length} onClick={downloadCsv}>Download CSV</button>
        </div>
      </div>
      {error && <p className="form-error" role="alert">{error}</p>}
      {!report ? <span className="loading-ring" /> : report.staff.length === 0 ? <p className="staff-pay-note">No team members to pay yet.</p> : (
        <div className="staff-pay-table-wrap">
          <table className="staff-pay-table">
            <thead><tr><th>Team member</th><th>Sessions</th><th>Hours</th><th>Sales rung up</th><th>Rates</th><th>Estimated pay</th><th /></tr></thead>
            <tbody>
              {report.staff.map((row) => editing === row.user_id ? (
                <tr key={row.user_id}>
                  <td colSpan={7}>
                    <form className="staff-pay-rate-form" onSubmit={(event) => void saveRates(row, event)}>
                      <strong>{row.name}</strong>
                      <label>$/hour<input name="hourly" type="number" min="0" max="1000" step="any" defaultValue={row.hourly_rate_cents / 100} /></label>
                      <label>$/session<input name="session" type="number" min="0" max="1000" step="any" defaultValue={row.session_rate_cents / 100} /></label>
                      <label>Commission %<input name="commission" type="number" min="0" max="100" step="any" defaultValue={row.commission_percent} /></label>
                      <button className="primary-button" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button>
                      <button type="button" className="secondary-button" onClick={() => setEditing('')}>Cancel</button>
                    </form>
                  </td>
                </tr>
              ) : (
                <tr key={row.user_id}>
                  <td><strong>{row.name}</strong><small>{row.role.replace(/_/g, ' ')}</small></td>
                  <td>{row.sessions}</td>
                  <td>{row.hours.toFixed(1)}</td>
                  <td>{money(row.sales_cents)}</td>
                  <td><small>{money(row.hourly_rate_cents)}/hr · {money(row.session_rate_cents)}/session · {row.commission_percent}%</small></td>
                  <td><strong>{money(row.total_pay_cents)}</strong><small>{money(row.hourly_pay_cents)} hourly · {money(row.session_pay_cents)} sessions · {money(row.commission_cents)} commission</small></td>
                  <td>{row.can_edit_rate && <button className="chip" onClick={() => setEditing(row.user_id)}>Edit rates</button>}</td>
                </tr>
              ))}
            </tbody>
            <tfoot><tr><td>Total</td><td>{report.total_sessions}</td><td>{report.total_hours.toFixed(1)}</td><td /><td /><td><strong>{money(report.total_pay_cents)}</strong></td><td /></tr></tfoot>
          </table>
        </div>
      )}
      {report && <p className="staff-pay-note">{report.note}</p>}
    </section>
  )
}
