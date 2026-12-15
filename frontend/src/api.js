const BASE = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '')

export function getToken() { return localStorage.getItem('aa_token') }
export function setToken(t) { t ? localStorage.setItem('aa_token', t) : localStorage.removeItem('aa_token') }

export async function api(path, { method = 'GET', body, form } = {}) {
  const headers = {}
  const t = getToken()
  if (t) headers.Authorization = `Bearer ${t}`
  let payload
  if (form) payload = form
  else if (body !== undefined) { headers['Content-Type'] = 'application/json'; payload = JSON.stringify(body) }
  const r = await fetch(`${BASE}/api${path}`, { method, headers, body: payload })
  if (r.status === 401) { setToken(null); window.dispatchEvent(new Event('aa-logout')) }
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(data.detail || `Request failed (${r.status})`)
  return data
}
