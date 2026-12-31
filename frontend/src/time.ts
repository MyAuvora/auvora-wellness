let studioTimeZone: string | undefined

export function setStudioTimeZone(timeZone: string | undefined) {
  studioTimeZone = timeZone || undefined
}

function format(value: string | Date, options: Intl.DateTimeFormatOptions) {
  return new Intl.DateTimeFormat(undefined, { ...options, timeZone: studioTimeZone }).format(new Date(value))
}

export function formatStudioDate(value: string) {
  return format(value, { month: 'short', day: 'numeric', year: 'numeric' })
}

export function formatStudioDateTime(value: string) {
  return format(value, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
}

export function formatStudioTime(value: string) {
  return format(value, { hour: 'numeric', minute: '2-digit' })
}

export function studioDateKey(value: string | Date = new Date()) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: studioTimeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(new Date(value))
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find((entry) => entry.type === type)?.value ?? ''
  return `${part('year')}-${part('month')}-${part('day')}`
}
