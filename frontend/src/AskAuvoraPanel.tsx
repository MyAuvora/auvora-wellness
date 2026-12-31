import { type FormEvent, useEffect, useRef, useState } from 'react'
import { apiRequest, type ApiContext } from './api'

export interface AssistantAction {
  tool: string
  summary: string
  ok: boolean
  status: 'done' | 'failed' | 'needs_confirmation' | 'dismissed'
  arguments?: Record<string, unknown> | null
}

interface AssistantReply {
  reply: string
  actions: AssistantAction[]
}

interface ChatEntry {
  role: 'user' | 'assistant'
  content: string
  actions?: AssistantAction[]
}

const managementSuggestions = [
  'What does today look like?',
  'Which rooms or equipment need attention?',
  'Summarize revenue and utilization for the last 30 days.',
  'Which leads need a follow-up this week?',
]

const roleSuggestions: Record<string, string[]> = {
  owner: managementSuggestions,
  manager: managementSuggestions,
  front_desk: [
    "Who's booked for the rest of today?",
    'What open times are there for an adjustment tomorrow?',
    'How many visit credits does a patient have left?',
    'Which leads need a follow-up today?',
  ],
  specialist: ['What are my next patient visits?', 'Which treatment rooms need attention?'],
  maintenance: ['Which treatment rooms or equipment need attention?', 'What maintenance tasks are open?'],
}

const roleIntro: Record<string, string> = {
  owner: 'Ask about your schedule, patients, care plans, billing, team, revenue, or rooms, or tell me what to do.',
  manager: 'Ask about your schedule, patients, billing, team, revenue, or rooms at your clinics, or tell me what to do.',
  front_desk: 'Ask about the schedule, bookings, patients, credits, intake forms, leads, or messages, or tell me what to do.',
  specialist: 'Ask about your patient schedule, intake readiness, or treatment rooms.',
}

function withActionOutcomes(message: string, actions?: AssistantAction[]) {
  const outcomes = (actions ?? []).map((action) => {
    const outcome = { done: 'confirmed and done', failed: 'not done', needs_confirmation: 'still awaiting confirmation', dismissed: 'cancelled by the user' }[action.status]
    return `[${action.tool}: ${action.summary} (${outcome})]`
  })
  return [message || '(no reply)', ...outcomes].join('\n')
}

interface SpeechRecognitionLike {
  lang: string
  interimResults: boolean
  continuous: boolean
  onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null
  onend: (() => void) | null
  onerror: (() => void) | null
  start: () => void
  stop: () => void
}

type SpeechWindow = Window & {
  SpeechRecognition?: new () => SpeechRecognitionLike
  webkitSpeechRecognition?: new () => SpeechRecognitionLike
}

const READ_ALOUD_KEY = 'auvora-read-aloud'

function readSetting(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function writeSetting(key: string, value: string) {
  try {
    localStorage.setItem(key, value)
  } catch {
    // Storage can be blocked; the toggle still works for this visit.
  }
}

function speechRecognition(): (new () => SpeechRecognitionLike) | undefined {
  if (typeof window === 'undefined') return undefined
  const speechWindow = window as SpeechWindow
  return speechWindow.SpeechRecognition ?? speechWindow.webkitSpeechRecognition
}

function speak(text: string) {
  if (typeof window === 'undefined' || !('speechSynthesis' in window)) return
  window.speechSynthesis.cancel()
  window.speechSynthesis.speak(new SpeechSynthesisUtterance(text))
}

export function AskAuvoraPanel({
  apiContext,
  role,
  open,
  onClose,
  onDataChanged,
  endpoint = '/api/v1/assistant',
  intro,
  confirmNote = 'I list every change I make, and refunds, credit changes, cancellations, and team or pricing changes wait for you to click Confirm.',
  customSuggestions,
  placeholder = 'Ask Auvora anything about your studio',
  onActionConfirmed,
  prompt,
}: {
  apiContext: ApiContext
  role: string
  open: boolean
  onClose: () => void
  onDataChanged: () => void
  endpoint?: string
  intro?: string
  confirmNote?: string
  customSuggestions?: string[]
  placeholder?: string
  onActionConfirmed?: (action: AssistantAction) => void
  prompt?: { id: number; text: string }
}) {
  const [entries, setEntries] = useState<ChatEntry[]>([])
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [confirming, setConfirming] = useState('')
  const suggestions = customSuggestions ?? roleSuggestions[role] ?? managementSuggestions
  const logRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight })
  }, [entries, busy])

  const [listening, setListening] = useState(false)
  const [readAloud, setReadAloud] = useState(() => readSetting(READ_ALOUD_KEY) === 'on')
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null)
  const Recognition = speechRecognition()

  function toggleReadAloud() {
    const next = !readAloud
    writeSetting(READ_ALOUD_KEY, next ? 'on' : 'off')
    if (!next) window.speechSynthesis?.cancel()
    setReadAloud(next)
  }

  function toggleListening() {
    if (listening) {
      recognitionRef.current?.stop()
      return
    }
    if (!Recognition) return
    const recognition = new Recognition()
    recognition.lang = navigator.language || 'en-US'
    recognition.interimResults = false
    recognition.continuous = false
    recognition.onresult = (event) => {
      if (recognitionRef.current !== recognition) return
      const transcript = Array.from(event.results).map((result) => result[0]?.transcript ?? '').join(' ').trim()
      if (transcript) void send(transcript)
    }
    recognition.onend = () => setListening(false)
    recognition.onerror = () => setListening(false)
    recognitionRef.current = recognition
    setListening(true)
    recognition.start()
  }

  useEffect(() => {
    if (open) return
    recognitionRef.current?.stop()
    recognitionRef.current = null
    if (typeof window !== 'undefined') window.speechSynthesis?.cancel()
  }, [open])

  useEffect(() => () => recognitionRef.current?.stop(), [])

  const sentPrompt = useRef(0)
  useEffect(() => {
    if (!open || !prompt || prompt.id === sentPrompt.current || busy) return
    sentPrompt.current = prompt.id
    void send(prompt.text)
  })

  async function send(text: string) {
    const content = text.trim()
    if (!content || busy) return
    const history: ChatEntry[] = [...entries, { role: 'user', content }]
    setEntries(history)
    setDraft('')
    setBusy(true)
    setError('')
    try {
      const response = await apiRequest<AssistantReply>(`${endpoint}/chat`, apiContext, {
        method: 'POST',
        body: { messages: history.slice(-30).map(({ role: speaker, content: message, actions }) => ({ role: speaker, content: speaker === 'assistant' ? withActionOutcomes(message, actions) : message })) },
      })
      setEntries([...history, { role: 'assistant', content: response.reply, actions: response.actions }])
      if (readAloud) speak(response.reply)
      if (response.actions.some((action) => action.ok)) onDataChanged()
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Ask Auvora is unavailable')
    } finally {
      setBusy(false)
    }
  }

  function updateAction(entryIndex: number, actionIndex: number, action: AssistantAction) {
    setEntries((current) => current.map((entry, index) => index !== entryIndex ? entry : {
      ...entry,
      actions: entry.actions?.map((item, itemIndex) => itemIndex === actionIndex ? action : item),
    }))
  }

  async function confirm(entryIndex: number, actionIndex: number, action: AssistantAction) {
    setConfirming(`${entryIndex}:${actionIndex}`)
    setError('')
    try {
      const result = await apiRequest<AssistantAction>(`${endpoint}/confirm`, apiContext, {
        method: 'POST',
        body: { tool: action.tool, arguments: action.arguments ?? {} },
      })
      updateAction(entryIndex, actionIndex, result)
      if (result.ok) {
        onDataChanged()
        onActionConfirmed?.(action)
      }
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'The action could not be confirmed')
    } finally {
      setConfirming('')
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    void send(draft)
  }

  return (
    <aside className={open ? 'ask-auvora open' : 'ask-auvora'} aria-label="Ask Auvora" aria-hidden={!open}>
      <header className="ask-auvora-header">
        <div><span className="eyebrow">AI assistant</span><strong>Ask Auvora</strong></div>
        <div className="ask-auvora-header-actions">
          {'speechSynthesis' in window && <button className={readAloud ? 'chip active' : 'chip'} onClick={toggleReadAloud} aria-pressed={readAloud} title="Read replies out loud">{readAloud ? 'Voice on' : 'Voice off'}</button>}
          {entries.length > 0 && <button className="chip" onClick={() => { setEntries([]); setError('') }}>New chat</button>}
          <button className="ask-auvora-close" onClick={onClose} aria-label="Close Ask Auvora">×</button>
        </div>
      </header>
      <div className="ask-auvora-log" ref={logRef}>
        {entries.length === 0 && (
          <div className="ask-auvora-empty">
            <p>{intro ?? roleIntro[role] ?? 'Ask about your work today, or tell me what to do.'} {confirmNote}</p>
            <div className="ask-auvora-suggestions">{suggestions.map((suggestion) => <button key={suggestion} onClick={() => void send(suggestion)}>{suggestion}</button>)}</div>
          </div>
        )}
        {entries.map((entry, index) => (
          <div key={index} className={`ask-auvora-message ${entry.role}`}>
            <p>{entry.content}</p>
            {entry.actions && entry.actions.length > 0 && (
              <ul className="ask-auvora-actions">{entry.actions.map((action, actionIndex) => action.status === 'needs_confirmation' ? (
                <li key={actionIndex} className="pending">
                  <span>Needs your confirmation · {action.summary}</span>
                  <span className="ask-auvora-confirm">
                    <button className="primary-button" disabled={confirming !== ''} onClick={() => void confirm(index, actionIndex, action)}>{confirming === `${index}:${actionIndex}` ? 'Confirming…' : 'Confirm'}</button>
                    <button className="secondary-button" disabled={confirming !== ''} onClick={() => updateAction(index, actionIndex, { ...action, status: 'dismissed', ok: false })}>Cancel</button>
                  </span>
                </li>
              ) : <li key={actionIndex} className={action.ok ? 'ok' : 'failed'}>{action.ok ? 'Done' : action.status === 'dismissed' ? 'Cancelled' : 'Not done'} · {action.summary}</li>)}</ul>
            )}
          </div>
        ))}
        {busy && <div className="ask-auvora-message assistant pending"><p>Working on it…</p></div>}
        {error && <div className="ask-auvora-error">{error}</div>}
      </div>
      <form className="ask-auvora-form" onSubmit={submit}>
        <textarea
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); void send(draft) } }}
          placeholder={placeholder}
          rows={2}
          maxLength={4000}
          disabled={busy}
        />
        {Recognition && <button type="button" className={listening ? 'ask-auvora-mic listening' : 'ask-auvora-mic'} onClick={toggleListening} disabled={busy} aria-pressed={listening} aria-label={listening ? 'Stop listening' : 'Speak to Ask Auvora'}>{listening ? 'Listening…' : 'Speak'}</button>}
        <button className="primary-button" type="submit" disabled={busy || !draft.trim()}>Send</button>
      </form>
    </aside>
  )
}
