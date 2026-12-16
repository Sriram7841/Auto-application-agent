import { useEffect, useState } from 'react'
import { api } from '../api'
import ProfilePreview from './ProfilePreview.jsx'

function SessionCard({ platform, title, connected, status, reload, guide }) {
  const [val, setVal] = useState('')
  const [msg, setMsg] = useState('')
  const save = async () => {
    setMsg('')
    try { const r = await api(`/sessions/${platform}`, { method: 'POST', body: { cookies: val } }); setVal(''); setMsg(`Saved ${r.cookie_count} cookie(s) ✓`); reload() }
    catch (e) { setMsg(e.message) }
  }
  const remove = async () => { await api(`/sessions/${platform}`, { method: 'DELETE' }); reload() }
  const badge = !connected ? ['Not connected', 'bg-slate-100 text-slate-600'] : status === 'expired' ? ['Expired', 'bg-amber-100 text-amber-800'] : status === 'ok' ? ['Working', 'bg-emerald-100 text-emerald-800'] : ['Saved', 'bg-indigo-100 text-indigo-800']
  return (
    <div className="card space-y-3">
      <div className="flex items-center justify-between"><h3 className="font-semibold">{title} session</h3>
        <span className={`text-xs px-2 py-1 rounded-full ${badge[1]}`}>{badge[0]}</span></div>
      <details className="text-sm text-slate-600"><summary className="cursor-pointer text-indigo-700">How to get it</summary>
        <ol className="list-decimal ml-5 mt-2 space-y-1">{guide.map((g, i) => <li key={i}>{g}</li>)}</ol></details>
      <textarea className="input h-24 font-mono text-xs" value={val} onChange={e => setVal(e.target.value)}
        placeholder={platform === 'linkedin' ? 'li_at value, Cookie header, or cookies JSON' : 'Full Cookie header or cookies JSON export'} />
      <div className="flex gap-2"><button className="btn-primary" disabled={!val} onClick={save}>Save session</button>
        {connected && <button className="btn-ghost" onClick={remove}>Disconnect</button>}</div>
      {msg && <p className="text-sm">{msg}</p>}
    </div>
  )
}

export default function Connections({ settings: s, reload }) {
  const [profile, setProfile] = useState('')
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)

  const [sync, setSync] = useState(null)
  const [editJson, setEditJson] = useState(false)
  const [resume, setResume] = useState(null)
  const loadResume = () => api('/resume/preview').then(setResume).catch(() => {})
  useEffect(() => { loadResume() }, [])
  let parsed = null
  try { parsed = profile ? JSON.parse(profile) : null } catch { parsed = null }
  const loadProfile = () => api('/profile').then(r => setProfile(r.profile ? JSON.stringify(r.profile, null, 2) : '')).catch(() => {})
  useEffect(() => { loadProfile(); api('/profile/sync-status').then(setSync).catch(() => {}) }, [])

  // Poll while a background sync runs; refresh the profile as soon as each phase saves it
  useEffect(() => {
    if (sync?.state !== 'running') return
    const t = setInterval(async () => {
      try {
        const st = await api('/profile/sync-status'); setSync(st)
        if (st.has_profile) loadProfile()
        if (st.state !== 'running') { reload(); setBusy(false)
          setMsg(st.state === 'done' ? 'Profile synced ✓' + (st.notes?.length ? ' — ' + st.notes.join('; ') : '') : (st.error || 'Sync failed')) }
      } catch {}
    }, 2500)
    return () => clearInterval(t)
  }, [sync?.state])

  const upload = async e => {
    const file = e.target.files[0]; if (!file) return
    const form = new FormData(); form.append('file', file)
    setMsg('')
    try {
      const r = await api('/resume', { method: 'POST', form })
      setMsg(r.warning || (r.sync_started ? `Resume uploaded ✓ — building your profile now…` : `Resume uploaded (${r.chars} characters read) ✓`))
      if (r.sync_started) { setBusy(true); setSync({ state: 'running', step: 'Reading your resume with AI' }) }
      reload(); loadResume()
    }
    catch (err) { setMsg(err.message) }
  }
  const startSync = async () => {
    setBusy(true); setMsg('')
    try { const r = await api('/profile/sync', { method: 'POST' }); setSync(r.status || { state: 'running' }) }
    catch (e) { setMsg(e.message); setBusy(false) }
  }
  const running = sync?.state === 'running'
  const saveProfile = async () => {
    try { await api('/profile', { method: 'PUT', body: { profile: JSON.parse(profile) } }); setMsg('Profile saved ✓') }
    catch (e) { setMsg(e.message.includes('JSON') ? 'Profile is not valid JSON' : e.message) }
  }

  if (!s) return <p className="text-slate-500">Loading…</p>
  return (
    <div className="space-y-6">
      <div className="grid gap-6 lg:grid-cols-2">
        <SessionCard platform="linkedin" title="LinkedIn" connected={s.linkedin_connected} status={s.linkedin_session_status} reload={reload}
          guide={['Log in to linkedin.com in Chrome on your computer.', 'Press F12 → Application → Cookies → https://www.linkedin.com.',
            'Copy the value of the cookie named li_at (and optionally JSESSIONID) and paste it here.',
            'Cookies expire or get revoked if LinkedIn sees unusual activity. If the badge turns "Expired", paste a fresh one.']} />
        <SessionCard platform="naukri" title="Naukri" connected={s.naukri_connected} status={s.naukri_session_status} reload={reload}
          guide={['Log in to naukri.com in Chrome.', 'F12 → Network tab → reload → click any request to www.naukri.com.',
            'Under Request Headers copy the entire "cookie:" value and paste it here (or export cookies as JSON with a cookie-editor extension).']} />
      </div>
      <div className="card space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div><h3 className="font-semibold">Resume & candidate profile</h3>
            <p className="text-sm text-slate-600">Resume: {s.resume_filename || 'none'} · Last sync: {s.profile_synced_at ? new Date(s.profile_synced_at).toLocaleString('en-IN') : 'never'} (auto-resyncs weekly)</p></div>
          <div className="flex gap-2">
            <label className="btn-ghost cursor-pointer">Upload PDF<input type="file" accept="application/pdf" className="hidden" onChange={upload} /></label>
            <button className="btn-primary" disabled={running || !s.has_api_key} onClick={startSync}>{running ? 'Syncing…' : 'Sync profile with AI'}</button>
          </div>
        </div>
        {!s.has_api_key && <p className="text-sm text-amber-700">Add your API key first (AI & Preferences tab).</p>}
        {running && <div className="flex items-center gap-3 rounded-lg bg-indigo-50 border border-indigo-200 px-3 py-2 text-sm text-indigo-800">
          <span className="h-4 w-4 rounded-full border-2 border-indigo-600 border-t-transparent animate-spin" />
          <span>{sync.step || 'Working…'} <span className="text-indigo-500">— runs in the background, you can leave this page.</span></span></div>}
        {msg && <p className={`text-sm ${/fail|error|rejected|could not|invalid|⚠/i.test(msg) ? 'text-red-600' : 'text-slate-700'}`}>{msg}</p>}
        {sync?.state === 'error' && !running && <p className="text-sm text-red-600">⚠ {sync.error}</p>}

        {resume?.chars > 0 && <details className="rounded-lg border border-slate-200 p-3">
          <summary className="cursor-pointer text-sm font-medium">📄 Text read from your resume ({resume.chars.toLocaleString()} characters) — tap to preview</summary>
          <pre className="mt-2 text-xs whitespace-pre-wrap text-slate-700 max-h-72 overflow-auto">{resume.text}</pre>
        </details>}

        {parsed && !editJson && <ProfilePreview p={parsed} />}
        {!parsed && !running && <p className="text-sm text-slate-500">Your profile preview appears here after syncing.</p>}
        {(editJson || (profile && !parsed)) && <textarea className="input h-96 font-mono text-xs" value={profile} onChange={e => setProfile(e.target.value)} />}
        {profile && <div className="flex gap-2">
          <button className="btn-ghost" onClick={() => setEditJson(!editJson)}>{editJson ? 'Show preview' : 'Edit details (JSON)'}</button>
          {editJson && <button className="btn-primary" onClick={async () => { await saveProfile(); setEditJson(false) }}>Save edits</button>}
        </div>}
      </div>
    </div>
  )
}
