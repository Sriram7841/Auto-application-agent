// Popular zones shown first; the full IANA list follows (from the browser when supported).
export const POPULAR = [
  'Asia/Kolkata', 'Asia/Dubai', 'Asia/Singapore', 'Asia/Tokyo', 'Asia/Shanghai', 'Asia/Karachi', 'Asia/Dhaka',
  'Europe/London', 'Europe/Berlin', 'Europe/Paris', 'Europe/Moscow', 'Africa/Lagos', 'Africa/Nairobi',
  'America/New_York', 'America/Chicago', 'America/Denver', 'America/Los_Angeles', 'America/Toronto',
  'America/Sao_Paulo', 'America/Mexico_City', 'Australia/Sydney', 'Pacific/Auckland', 'UTC',
]

export function browserTimeZone() {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC' } catch { return 'UTC' }
}

export function allTimeZones() {
  let list = []
  try { list = Intl.supportedValuesOf('timeZone') } catch { list = [] }
  const rest = list.filter(z => !POPULAR.includes(z))
  return { popular: POPULAR, rest }
}

export function tzLabel(tz) {
  try {
    const parts = new Intl.DateTimeFormat('en-US', { timeZone: tz, timeZoneName: 'shortOffset' }).formatToParts(new Date())
    const off = (parts.find(p => p.type === 'timeZoneName')?.value || '').replace('GMT', 'UTC')
    return `${tz.replace(/_/g, ' ')} (${off === 'UTC' ? 'UTC+0' : off})`
  } catch { return tz }
}

export function addMinutes(hhmm, mins) {
  const [h, m] = (hhmm || '07:00').split(':').map(Number)
  const t = (h * 60 + m + Number(mins || 0)) % 1440
  return `${String(Math.floor(t / 60)).padStart(2, '0')}:${String(t % 60).padStart(2, '0')}`
}

export function windowText(s) {
  if (!s) return ''
  return `${s.run_start}–${addMinutes(s.run_start, s.run_minutes)} ${s.timezone.replace(/_/g, ' ')}`
}
