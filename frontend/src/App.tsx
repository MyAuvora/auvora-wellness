import { ClerkProvider, OrganizationSwitcher, RedirectToSignIn, SignedIn, SignedOut, useAuth, useClerk, useOrganizationList } from '@clerk/clerk-react'
import { lazy, type ReactNode, Suspense, useCallback, useEffect, useMemo, useState } from 'react'
import { BrowserRouter, Navigate, NavLink, Route, Routes, useLocation, useNavigate, useParams } from 'react-router-dom'
import { CreateStudioPage, GettingStartedPanel } from './StudioSetup'
import './App.css'
import { apiRequest, type ApiContext, type DailyBriefing, type Dashboard, type OrganizationRole, type Service, type SessionDetails } from './api'
import { AskAuvoraPanel } from './AskAuvoraPanel'
import { formatStudioTime, setStudioTimeZone } from './time'

const ClientPortalPage = lazy(() => import('./CustomerExperience').then((module) => ({ default: module.ClientPortalPage })))
const PublicBookingPage = lazy(() => import('./CustomerExperience').then((module) => ({ default: module.PublicBookingPage })))
const InboxPage = lazy(() => import('./InboxPage').then((module) => ({ default: module.InboxPage })))
const InsightsPage = lazy(() => import('./InsightsPage').then((module) => ({ default: module.InsightsPage })))
const CalendarPage = lazy(() => import('./OperationsPages').then((module) => ({ default: module.CalendarPage })))
const ClientsPage = lazy(() => import('./OperationsPages').then((module) => ({ default: module.ClientsPage })))
const ResourcesPage = lazy(() => import('./OperationsPages').then((module) => ({ default: module.ResourcesPage })))
const SalesPage = lazy(() => import('./OperationsPages').then((module) => ({ default: module.SalesPage })))
const TodayPage = lazy(() => import('./OperationsPages').then((module) => ({ default: module.TodayPage })))
const LeadsPage = lazy(() => import('./LeadsPage').then((module) => ({ default: module.LeadsPage })))
const SettingsPage = lazy(() => import('./SettingsPage').then((module) => ({ default: module.SettingsPage })))
const TeamPage = lazy(() => import('./TeamPage').then((module) => ({ default: module.TeamPage })))

const navigation = [
  ['/', 'Home'],
  ['/today', 'Today'],
  ['/calendar', 'Calendar'],
  ['/clients', 'Patients'],
  ['/leads', 'Leads'],
  ['/sales', 'Billing'],
  ['/messages', 'Inbox'],
  ['/resources', 'Rooms'],
  ['/team', 'Team'],
  ['/insights', 'Insights'],
  ['/settings', 'Settings'],
] as const

const pageDescriptions: Record<string, string> = {
  Today: 'Run patient check-in, intake readiness, and treatment room turnaround from one live queue.',
  Calendar: 'Provider and treatment-room scheduling with visit durations and reset buffers.',
  Patients: 'Patient charts, intake forms, health flags, care plans, visit credits, and visit history.',
  Leads: 'Capture and convert prospective chiropractic and physical therapy patients.',
  Billing: 'Care plans, visit packages, point of sale, copays, payments, and credits.',
  Inbox: 'Patient conversations, appointment reminders, campaigns, and consent-aware messaging.',
  Rooms: 'Treatment rooms, rehab bays, equipment, sanitation, and maintenance tracking.',
  Team: 'Doctors, front desk, managers, location assignments, schedules, and pay reports.',
  Insights: 'Revenue, provider utilization, patient retention, care plans, and clinic performance.',
  Settings: 'Clinic profile, locations, visit types, policies, QuickBooks, and online booking settings.',
}

function ShellIcon({ label }: { label: string }) {
  const letter = label === 'Settings' ? 'S' : label.slice(0, 1)
  return <span className="nav-icon" aria-hidden="true">{letter}</span>
}

const DEMO_ROLE_KEY = 'auvora-demo-role'
const DEMO_ROLES: [OrganizationRole, string][] = [
  ['owner', 'Owner'],
  ['manager', 'Manager'],
  ['specialist', 'Doctor'],
  ['front_desk', 'Front desk'],
  ['client', 'Patient'],
]

function formatRoleLabel(role: OrganizationRole | undefined) {
  if (!role) return 'Secure workspace'
  if (role === 'specialist') return 'Doctor'
  if (role === 'client') return 'Patient'
  return role.replace(/_/g, ' ')
}

function DemoRoleSelect({ value, onChange }: { value: OrganizationRole; onChange: (role: OrganizationRole) => void }) {
  return (
    <label className="demo-role-select">
      <span>View as</span>
      <select value={value} onChange={(event) => onChange(event.target.value as OrganizationRole)} aria-label="View the demo studio as">
        {DEMO_ROLES.map(([role, label]) => <option key={role} value={role}>{label}</option>)}
      </select>
    </label>
  )
}

function DemoWorkspace({ apiContext, onSignOut, studioSwitcher, studioId = 'local' }: { apiContext: ApiContext; onSignOut?: () => void; studioSwitcher?: ReactNode; studioId?: string }) {
  const storageKey = `${DEMO_ROLE_KEY}:${studioId}`
  const navigate = useNavigate()
  const [demoRole, setDemoRole] = useState<OrganizationRole>(() => {
    const stored = sessionStorage.getItem(storageKey)
    return DEMO_ROLES.some(([role]) => role === stored) ? stored as OrganizationRole : 'owner'
  })
  const changeRole = useCallback((role: OrganizationRole) => {
    if (role === 'owner') sessionStorage.removeItem(storageKey)
    else sessionStorage.setItem(storageKey, role)
    setDemoRole(role)
    navigate('/')
  }, [navigate, storageKey])
  const context = useMemo<ApiContext>(() => (demoRole === 'owner' ? apiContext : { ...apiContext, demoRole }), [apiContext, demoRole])
  const selector = <DemoRoleSelect value={demoRole} onChange={changeRole} />
  if (demoRole === 'client') {
    return (
      <>
        <div className="demo-bar"><span>Demo clinic: you are viewing the patient portal as a sample patient.</span>{selector}</div>
        <ClientPortalPage key="client" apiContext={context} />
      </>
    )
  }
  return <Application key={demoRole} apiContext={context} onSignOut={onSignOut} studioSwitcher={studioSwitcher} demoSwitcher={selector} />
}

function Application({ apiContext, onSignOut, studioSwitcher, demoSwitcher }: { apiContext: ApiContext; onSignOut?: () => void; studioSwitcher?: ReactNode; demoSwitcher?: ReactNode }) {
  const [session, setSession] = useState<SessionDetails | null>(null)
  const [dashboard, setDashboard] = useState<Dashboard | null>(null)
  const [error, setError] = useState('')
  const [menuOpen, setMenuOpen] = useState(false)
  const { pathname } = useLocation()
  const [assistantOpen, setAssistantOpen] = useState(false)
  const [refreshKey, setRefreshKey] = useState(0)
  const [assistantPrompt, setAssistantPrompt] = useState<{ id: number; text: string }>()
  const askAuvora = useCallback((text: string) => {
    setAssistantPrompt((current) => ({ id: (current?.id ?? 0) + 1, text }))
    setAssistantOpen(true)
  }, [])

  const load = useCallback(async () => {
    try {
      setError('')
      const nextSession = await apiRequest<SessionDetails>('/api/v1/session', apiContext)
      setStudioTimeZone(nextSession.timezone)
      setSession(nextSession)
      if (nextSession.role !== 'owner' && nextSession.role !== 'manager') setDashboard(null)
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to load workspace')
    }
  }, [apiContext])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    if (pathname !== '/' || (session?.role !== 'owner' && session?.role !== 'manager')) return
    let cancelled = false
    apiRequest<Dashboard>('/api/v1/dashboard', apiContext)
      .then((nextDashboard) => { if (!cancelled) setDashboard(nextDashboard) })
      .catch((requestError: unknown) => {
        if (!cancelled) setError(requestError instanceof Error ? requestError.message : 'Unable to load dashboard')
      })
    return () => { cancelled = true }
  }, [apiContext, pathname, refreshKey, session?.role])

  const canViewReports = session?.role === 'owner' || session?.role === 'manager'
  const visibleNavigation = navigation.filter(
    ([path]) => path !== '/insights' || canViewReports,
  )

  return (
      <div className="app-shell">
        <aside className={menuOpen ? 'sidebar open' : 'sidebar'}>
          <div className="brand">
            <img src="/auvora-logo.png" alt="Auvora" />
            <div><strong>Wellness CRM</strong><span>Chiropractic & PT Practice Management</span></div>
          </div>
          <nav aria-label="Primary navigation">
            {visibleNavigation.map(([path, label]) => (
              <NavLink key={path} to={path} end={path === '/'} onClick={() => setMenuOpen(false)}>
                <ShellIcon label={label} />
                <span>{label}</span>
              </NavLink>
            ))}
          </nav>
          <div className="sidebar-footer">
            <span className="avatar">{session?.organization_name.slice(0, 2).toUpperCase() ?? 'AW'}</span>
            <div><strong>{session?.organization_name ?? 'Loading clinic'}</strong><span>{formatRoleLabel(session?.role)}</span></div>
            {onSignOut && <button className="sign-out-button" onClick={onSignOut}>Sign out</button>}
          </div>
          {studioSwitcher}
        </aside>

        <main>
          <header className="topbar">
            <button className="menu-button" onClick={() => setMenuOpen((open) => !open)} aria-label="Toggle navigation">Menu</button>
            <div><span className="eyebrow">Operations workspace</span><strong>{session?.organization_name ?? 'Auvora Wellness'}</strong></div>
            <div className="topbar-actions">{session?.demo_available && demoSwitcher}{session && <button className="secondary-button ask-auvora-button" onClick={() => setAssistantOpen((value) => !value)} aria-expanded={assistantOpen}>Ask Auvora</button>}<NavLink className="primary-button link-button" to="/calendar">New booking</NavLink></div>
          </header>

          {error ? <ErrorState message={error} onRetry={() => void load()} /> : !session ? <LoadingState /> : (
            <Suspense fallback={<div className="page-loading" role="status">Loading…</div>}><Routes key={refreshKey}>
              <Route path="/" element={session.role === 'owner' || session.role === 'manager' ? <DashboardPage dashboard={dashboard} apiContext={apiContext} onAsk={askAuvora} refreshKey={refreshKey} /> : <TodayPage apiContext={apiContext} />} />
              <Route path="/today" element={<TodayPage apiContext={apiContext} />} />
              <Route path="/calendar" element={<CalendarPage apiContext={apiContext} />} />
              <Route path="/clients" element={<ClientsPage apiContext={apiContext} sessionRole={session?.role} />} />
              <Route path="/sales" element={<SalesPage apiContext={apiContext} canManage={session?.role === 'owner' || session?.role === 'manager'} />} />
              <Route path="/messages" element={<InboxPage apiContext={apiContext} canManage={session.role === 'owner' || session.role === 'manager'} />} />
              <Route path="/resources" element={<ResourcesPage apiContext={apiContext} sessionRole={session.role} />} />
              <Route path="/leads" element={<LeadsPage apiContext={apiContext} />} />
              <Route path="/settings" element={<SettingsPage apiContext={apiContext} />} />
              <Route path="/team" element={<TeamPage apiContext={apiContext} sessionRole={session.role} />} />
              <Route path="/insights" element={canViewReports ? <InsightsPage apiContext={apiContext} /> : <Navigate to="/" replace />} />
              {navigation.filter(([path]) => !['/', '/today', '/calendar', '/clients', '/sales', '/messages', '/resources', '/insights', '/team', '/settings', '/leads'].includes(path)).map(([path, label]) => (
                <Route key={path} path={path} element={<FoundationPage title={label} />} />
              ))}
            </Routes></Suspense>
          )}
        </main>
        {session && <AskAuvoraPanel apiContext={apiContext} role={session.role} open={assistantOpen} onClose={() => setAssistantOpen(false)} onDataChanged={() => setRefreshKey((value) => value + 1)} prompt={assistantPrompt} />}
      </div>
  )
}

function BriefingPanel({ apiContext, onAsk, refreshKey }: { apiContext: ApiContext; onAsk: (text: string) => void; refreshKey: number }) {
  const [briefing, setBriefing] = useState<DailyBriefing | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let cancelled = false
    apiRequest<DailyBriefing>('/api/v1/assistant/briefing', apiContext)
      .then((next) => { if (!cancelled) setBriefing(next) })
      .catch(() => { if (!cancelled) setFailed(true) })
    return () => { cancelled = true }
  }, [apiContext, refreshKey])
  if (failed) return null
  if (!briefing) return <section className="panel briefing-panel"><span className="eyebrow">Ask Auvora briefing</span><p>Preparing today's briefing…</p></section>
  const stats: [string, string | number | undefined][] = [
    ['Sessions today', briefing.today?.sessions_booked],
    ['Revenue this month', briefing.revenue?.month_to_date],
    ['vs last month', briefing.revenue?.change_vs_last_month],
    ['Leads to follow up', briefing.leads ? briefing.leads.follow_ups_overdue_count + briefing.leads.new_not_contacted : undefined],
    ['Members at risk', briefing.retention?.members_not_seen_21_days_count],
    ['Maintenance blockers', briefing.operations ? (briefing.operations.overdue_tasks?.length ?? 0) + (briefing.operations.tasks_blocking_bookings?.length ?? 0) : undefined],
  ]
  return (
    <section className="panel briefing-panel">
      <div className="panel-heading">
        <div><span className="eyebrow">Ask Auvora briefing · {briefing.date}</span><h2>What needs you today</h2></div>
        <button className="secondary-button" onClick={() => onAsk('Brief me on today: what matters most and what should I do first?')}>Full briefing</button>
      </div>
      {briefing.alerts && briefing.alerts.length > 0 && (
        <ul className="briefing-alerts">
          {briefing.alerts.map((alert) => (
            <li key={alert.title + alert.detail} className={alert.level}>
              <div><strong>{alert.title}</strong><span>{alert.detail}</span></div>
              <button className="secondary-button" onClick={() => onAsk(alert.ask)}>Look into it</button>
            </li>
          ))}
        </ul>
      )}
      <div className="briefing-stats">
        {stats.filter(([, value]) => value !== undefined).map(([label, value]) => <div key={label}><span>{label}</span><strong>{value}</strong></div>)}
      </div>
      {briefing.recommended_actions.length === 0 ? <EmptyState text="Nothing urgent. A good day to be out with clients." /> : (
        <ol className="briefing-actions">
          {briefing.recommended_actions.map((action) => (
            <li key={action.title}>
              <div><strong>{action.title}</strong><span>{action.why}</span></div>
              <button className="primary-button" onClick={() => onAsk(action.ask)}>Handle it</button>
            </li>
          ))}
        </ol>
      )}
    </section>
  )
}

function DashboardPage({ dashboard, apiContext, onAsk, refreshKey }: { dashboard: Dashboard | null; apiContext: ApiContext; onAsk: (text: string) => void; refreshKey: number }) {
  const [serviceNames, setServiceNames] = useState<Record<string, string>>({})
  useEffect(() => {
    apiRequest<Service[]>('/api/v1/services', apiContext)
      .then((services) => setServiceNames(Object.fromEntries(services.map((service) => [service.id, service.name]))))
      .catch(() => setServiceNames({}))
  }, [apiContext])
  if (!dashboard) return <LoadingState />
  return (
    <div className="page">
      <section className="welcome-row">
        <div><span className="eyebrow">Owner dashboard</span><h1>Good morning. Your studio is ready.</h1><p>Monitor bookings, client activity, and resource readiness across {dashboard.location_count} {dashboard.location_count === 1 ? 'location' : 'locations'}.</p></div>
        <button className="secondary-button">View operating day</button>
      </section>

      <GettingStartedPanel apiContext={apiContext} />

      <BriefingPanel apiContext={apiContext} onAsk={onAsk} refreshKey={refreshKey} />

      <section className="metrics-grid">
        {dashboard.metrics.map((metric) => (
          <article className="metric-card" key={metric.label}><span>{metric.label}</span><strong>{metric.value}</strong><p>{metric.detail}</p></article>
        ))}
      </section>

      <section className="dashboard-grid">
        <article className="panel schedule-panel">
          <div className="panel-heading"><div><span className="eyebrow">Live schedule</span><h2>Upcoming sessions</h2></div><NavLink to="/calendar">Open calendar</NavLink></div>
          {dashboard.upcoming.length === 0 ? <EmptyState text="No upcoming sessions are scheduled." /> : (
            <div className="appointment-list">{dashboard.upcoming.map((appointment) => (
              <div className="appointment" key={appointment.id}><time>{formatTime(appointment.starts_at)}</time><span className="modality-dot" /><div><strong>{serviceNames[appointment.service_id] ?? 'Recovery session'}</strong><span>{appointment.status.replace('_', ' ')} · {formatDuration(appointment.starts_at, appointment.ends_at)}{appointment.staff_user_id && dashboard.staff_names[appointment.staff_user_id] ? ` · with ${dashboard.staff_names[appointment.staff_user_id]}` : ''}</span></div><span className="status-pill">{appointment.status.replace('_', ' ')}</span></div>
            ))}</div>
          )}
        </article>

        <article className="panel attention-panel">
          <div className="panel-heading"><div><span className="eyebrow">Operations</span><h2>Resource attention</h2></div><NavLink to="/resources">Manage</NavLink></div>
          {dashboard.resource_attention.length === 0 ? <EmptyState text="All active resources are ready." /> : dashboard.resource_attention.map((resource) => (
            <div className="resource-row" key={resource.id}><span className="resource-mark">{resource.name.slice(0, 1)}</span><div><strong>{resource.name}</strong><span>{resource.kind.replace('_', ' ')}</span></div><span className="warning-pill">{resource.status.replace('_', ' ')}</span></div>
          ))}
        </article>
      </section>

      <section className="quick-actions">
        <div><span className="eyebrow">Quick actions</span><h2>Keep the day moving</h2></div>
        <div className="action-grid"><NavLink to="/calendar">Create booking<span>Reserve the right room or equipment</span></NavLink><NavLink to="/clients">Add client<span>Start a secure client profile</span></NavLink><NavLink to="/resources">Log turnaround<span>Mark sanitation and readiness</span></NavLink></div>
      </section>
    </div>
  )
}

function FoundationPage({ title }: { title: string }) {
  return <div className="page"><section className="foundation-hero"><span className="eyebrow">Production foundation</span><h1>{title}</h1><p>{pageDescriptions[title]}</p><div className="foundation-note"><strong>Secure foundation connected</strong><span>This workspace is routed and permission-ready. Its operational workflow will be implemented in the next product increment.</span></div></section></div>
}

function LoadingState() {
  return <div className="state-card"><span className="loading-ring" /><strong>Loading your recovery workspace</strong><p>Resolving organization, role, locations, and live operations.</p></div>
}

function EmptyState({ text }: { text: string }) {
  return <div className="empty-state"><strong>Nothing needs attention</strong><span>{text}</span></div>
}

function ErrorState({ message, onRetry }: { message: string; onRetry: () => void }) {
  return <div className="state-card error-state"><strong>Workspace unavailable</strong><p>{message}</p><button className="primary-button" onClick={onRetry}>Try again</button></div>
}

function formatTime(value: string) {
  return formatStudioTime(value)
}

function formatDuration(start: string, end: string) {
  const minutes = Math.round((new Date(end).getTime() - new Date(start).getTime()) / 60_000)
  return `${minutes} min`
}

function ClerkPortal() {
  const { getToken } = useAuth()
  const { organizationSlug } = useParams()
  const apiContext = useMemo<ApiContext>(() => ({ getToken, studio: organizationSlug }), [getToken, organizationSlug])
  return <ClientPortalPage apiContext={apiContext} />
}

function ClerkApplication() {
  const { getToken, orgId } = useAuth()
  const { signOut } = useClerk()
  const { isLoaded, setActive, userMemberships } = useOrganizationList({ userMemberships: true })
  const apiContext = useMemo<ApiContext>(() => ({ getToken }), [getToken])
  const memberships = userMemberships.data ?? []
  const firstStudioId = memberships[0]?.organization.id

  useEffect(() => {
    if (isLoaded && !orgId && firstStudioId) void setActive({ organization: firstStudioId })
  }, [firstStudioId, isLoaded, orgId, setActive])

  const handleSignOut = () => void signOut({ redirectUrl: '/' })
  if (!isLoaded || userMemberships.isLoading || (!orgId && firstStudioId)) {
    return <div className="studio-gate"><span className="loading-ring" /><strong>Opening your studio</strong></div>
  }
  if (!orgId) {
    return <CreateStudioPage apiContext={apiContext} onCreated={(id) => setActive({ organization: id })} onSignOut={handleSignOut} />
  }
  const studioSwitcher = memberships.length > 1 ? (
    <div className="studio-switcher"><OrganizationSwitcher hidePersonal afterSelectOrganizationUrl="/" /></div>
  ) : undefined
  return <DemoWorkspace key={orgId} studioId={orgId} apiContext={apiContext} onSignOut={handleSignOut} studioSwitcher={studioSwitcher} />
}

function App() {
  const publishableKey = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY
  const developmentOrganization =
    import.meta.env.VITE_DEVELOPMENT_ORGANIZATION_ID ?? 'org_wellness_demo'
  if (!publishableKey) {
    return (
      <BrowserRouter>
        <Suspense fallback={<div className="page-loading" role="status">Loading…</div>}><Routes>
          <Route path="/book/:organizationSlug" element={<PublicBookingPage />} />
          <Route path="/portal/*" element={<ClientPortalPage apiContext={{ developmentOrganization, developmentRole: 'client', developmentUser: 'maya.brooks' }} />} />
          <Route path="*" element={<DemoWorkspace apiContext={{ developmentOrganization, developmentRole: 'owner' }} />} />
        </Routes></Suspense>
      </BrowserRouter>
    )
  }
  return (
    <ClerkProvider publishableKey={publishableKey}>
      <BrowserRouter>
        <Suspense fallback={<div className="page-loading" role="status">Loading…</div>}><Routes>
          <Route path="/book/:organizationSlug" element={<PublicBookingPage />} />
          <Route path="/portal/:organizationSlug?/*" element={<><SignedIn><ClerkPortal /></SignedIn><SignedOut><RedirectToSignIn /></SignedOut></>} />
          <Route path="*" element={<><SignedIn><ClerkApplication /></SignedIn><SignedOut><RedirectToSignIn /></SignedOut></>} />
        </Routes></Suspense>
      </BrowserRouter>
    </ClerkProvider>
  )
}

export default App
