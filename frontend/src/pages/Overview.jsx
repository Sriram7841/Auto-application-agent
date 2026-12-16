import { useEffect, useState } from 'react'
import { api } from '../api'
import { windowText } from '../timezones'

const Step = ({ done, children, onClick }) => (
  <li className="flex items-center gap-3 py-1.5">
    <span className={`w-5 h-5 rounded-full grid place-items-center text-xs ${done ? 'bg-emerald-500 text-white' : 'bg-slate-200 text-slate-500'}`}>{done ? '✓' : ''}</span>
    <button onClick={onClick} className={`text-sm text-left ${done ? 'text-slate-500' : 'text-slate-800 hover:text-indigo-700 underline-offset-2 hover:underline'}`}>{children}</button>
  </li>
)

export default function Overview({ settings: s, go }) {
  const [status, setStatus] = useState(null)
  const [runs, setRuns] = useState([])
  const [msg, setMsg] = useState('')
  const [open, setOpen] = useState(null)

  const [updated, setUpdated] = useState(null)
  const [offline, setOffline] = useState(false)
  const load = async () => {
    try {
      const [st, rs] = await Promise.all([api('/agent/status'), api('/runs')])
      setStatus(st); setRuns(rs); setUpdated(new Date()); setOffline(false)
      const live = rs.find(r => r.status === 'running')
      if (live) setOpen(o => o ?? live.id)  // open the live log automatically
    } catch { setOffline(true) }
  }
  const running = !!status?.running || runs.some(r => r.status === 'running')
  useEffect(() => { load() }, [])
  useEffect(() => { const t = setInterval(load, running ? 4000 : 15000); return () => clearInterval(t) }, [running])

  const runNow = async () => {
    setMsg('')
    try { await api('/agent/run-now', { method: 'POST' }); setMsg('Test run started. The log below updates live; it stops by itself after 60 minutes.'); setOpen(null); setTimeout(load, 1500) }
    catch (e) { setMsg(e.message) }
  }

  const c = status?.counts || {}
  const stats = [['Applied', c.applied || 0, 'text-emerald-600'], ['Needs you', c.needs_attention || 0, 'text-amber-600'],
    ['Low match', c.low_score || 0, 'text-slate-500'], ['Failed', c.failed || 0, 'text-red-600']]

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <div className="lg:col-span-2 space-y-6">
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
          {stats.map(([l, v, cls]) => (
            <div key={l} className="card !p-4"><div className="text-xs text-slate-500">{l}</div><div className={`text-2xl font-bold ${cls}`}>{v}</div></div>
          ))}
        </div>
        <div className="card">
          <div className="flex items-center justify-between">
            <h2 className="font-semibold">Recent runs</h2>
            <button className="btn-ghost !py-1" onClick={load}>Refresh</button>
          </div>
          {running && <div className="mt-3 flex items-center gap-2 rounded-lg bg-indigo-50 border border-indigo-200 px-3 py-2 text-sm text-indigo-800">
            <span className="h-3 w-3 rounded-full bg-indigo-600 animate-pulse" /> Agent is running — this page updates every few seconds.</div>}
          {offline && <p className="mt-2 text-sm text-amber-700">Can't reach the server right now (it may be restarting). Retrying automatically…</p>}
          {updated && <p className="text-xs text-slate-400 mt-1">Updated {updated.toLocaleTimeString()}</p>}
          {!runs.length && <p className="text-sm text-slate-500 mt-3">No runs yet.</p>}
          <ul className="divide-y mt-2">
            {runs.map(r => (
              <li key={r.id} className="py-2">
                <button className="w-full flex flex-wrap justify-between gap-x-3 gap-y-1 text-sm text-left" onClick={() => setOpen(open === r.id ? null : r.id)}>
                  <span>{new Date(r.started_at).toLocaleString(undefined, { timeZone: s?.timezone })} · <span className="text-slate-500">{r.trigger}</span></span>
                  <span className="flex flex-wrap gap-x-3"><span className="text-emerald-700">{r.applied_count} applied</span>
                    <span className="text-slate-500">{r.tokens_used.toLocaleString()} tokens</span>
                    <span className={`font-medium ${r.status === 'done' ? 'text-slate-700' : r.status === 'running' ? 'text-indigo-600' : 'text-amber-700'}`}>{r.status.replace(/_/g, ' ')}</span>
                    <span className="text-indigo-600">{open === r.id ? '▲ hide log' : '▼ log'}</span></span>
                </button>
                {open === r.id && <pre className="mt-2 text-xs bg-slate-900 text-slate-100 rounded-lg p-3 max-h-80 overflow-auto whitespace-pre-wrap">{r.log || '(no log yet)'}</pre>}
              </li>
            ))}
          </ul>
        </div>
      </div>
      <div className="space-y-6">
        <div className="card">
          <h2 className="font-semibold">Agent</h2>
          <p className="text-sm text-slate-600 mt-1">
            Daily window <b>{windowText(s)}</b>: {s?.agent_enabled ? <span className="text-emerald-700 font-medium">ON</span> : <span className="text-red-600 font-medium">OFF</span>}
            {s?.next_run && <span className="block text-slate-500 mt-1">Next run: {new Date(s.next_run).toLocaleString(undefined, { timeZone: s.timezone, dateStyle: 'medium', timeStyle: 'short' })} ({s.timezone.replace(/_/g, ' ')})</span>}
            {s && !s.auto_submit && <span className="block text-amber-700 mt-1">Dry-run mode: forms are filled but not submitted.</span>}
          </p>
          <button className="btn-primary w-full mt-4" disabled={status?.running} onClick={runNow}>
            {status?.running ? 'Running…' : 'Run now (test)'}
          </button>
          {msg && <p className="text-sm mt-2 text-slate-600">{msg}</p>}
          {s && <p className="hint mt-3">LLM tokens today: {s.tokens_used_today.toLocaleString()} / {s.daily_token_budget.toLocaleString()}</p>}
        </div>
        <div className="card">
          <h2 className="font-semibold mb-2">Setup checklist</h2>
          <ul>
            <Step done={s?.has_api_key} onClick={() => go('settings')}>Add your LLM API key</Step>
            <Step done={!!s?.target_roles} onClick={() => go('settings')}>Set target roles & locations</Step>
            <Step done={!!s?.resume_filename} onClick={() => go('connections')}>Upload resume (PDF)</Step>
            <Step done={s?.linkedin_connected || s?.naukri_connected} onClick={() => go('connections')}>Connect LinkedIn and/or Naukri session</Step>
            <Step done={s?.has_profile} onClick={() => go('connections')}>Sync candidate profile</Step>
          </ul>
          {(s?.linkedin_session_status === 'expired' || s?.naukri_session_status === 'expired') &&
            <p className="mt-3 text-sm text-amber-700">A session expired or hit a security check. Paste fresh cookies in Profile &amp; Sessions.</p>}
        </div>
      </div>
    </div>
  )
}
