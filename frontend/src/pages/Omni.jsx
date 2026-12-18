import { useEffect, useState } from 'react'
import { api } from '../api'

const BASE = ((import.meta.env.VITE_API_BASE_URL || window.location.origin).replace(/\/$/, '')) + '/v1'

function Copy({ text, label = 'Copy' }) {
  const [ok, setOk] = useState(false)
  return <button className="btn-ghost !px-2 !py-1 text-xs" onClick={async () => { try { await navigator.clipboard.writeText(text); setOk(true); setTimeout(() => setOk(false), 1500) } catch {} }}>{ok ? 'Copied ✓' : label}</button>
}

const Stat = ({ label, value, cls = '' }) => (
  <div className="card !p-4"><div className="text-xs text-slate-500">{label}</div><div className={`text-2xl font-bold ${cls}`}>{value}</div></div>
)

export default function Omni({ settings, go }) {
  const [keys, setKeys] = useState([])
  const [usage, setUsage] = useState(null)
  const [models, setModels] = useState([])
  const [name, setName] = useState('')
  const [limit, setLimit] = useState('')
  const [fresh, setFresh] = useState(null)
  const [msg, setMsg] = useState('')
  const [play, setPlay] = useState({ prompt: 'Write one sentence about why fallback between AI providers is useful.', model: 'omni-auto' })
  const [out, setOut] = useState(null)
  const [busy, setBusy] = useState(false)
  const [tab, setTab] = useState('python')

  const load = () => {
    api('/omni/keys').then(setKeys).catch(() => {})
    api('/omni/usage').then(setUsage).catch(() => {})
    api('/omni/models').then(setModels).catch(() => {})
  }
  useEffect(() => { load(); const t = setInterval(() => api('/omni/usage').then(setUsage).catch(() => {}), 10000); return () => clearInterval(t) }, [])

  const create = async () => {
    setMsg('')
    try { const k = await api('/omni/keys', { method: 'POST', body: { name, daily_limit: Number(limit) || 0 } }); setFresh(k.key); setName(''); setLimit(''); load() }
    catch (e) { setMsg(e.message) }
  }
  const revoke = async id => { if (!confirm('Revoke this Omni key? Apps using it will stop working.')) return; await api(`/omni/keys/${id}`, { method: 'DELETE' }); load() }
  const run = async () => {
    setBusy(true); setOut(null)
    try { setOut(await api('/omni/playground', { method: 'POST', body: play })) }
    catch (e) { setOut({ error: e.message }) } finally { setBusy(false); api('/omni/usage').then(setUsage).catch(() => {}) }
  }

  const keyText = fresh || 'omni-sk-YOUR_KEY'
  const snippets = {
    python: `from openai import OpenAI\n\nclient = OpenAI(base_url="${BASE}", api_key="${keyText}")\nr = client.chat.completions.create(\n    model="omni-auto",  # or e.g. "groq/llama-3.3-70b-versatile"\n    messages=[{"role": "user", "content": "Hello!"}],\n)\nprint(r.choices[0].message.content, r.model)`,
    javascript: `import OpenAI from "openai";\n\nconst client = new OpenAI({ baseURL: "${BASE}", apiKey: "${keyText}" });\nconst r = await client.chat.completions.create({\n  model: "omni-auto",\n  messages: [{ role: "user", content: "Hello!" }],\n});\nconsole.log(r.choices[0].message.content, r.model);`,
    curl: `curl ${BASE}/chat/completions \\\n  -H "Authorization: Bearer ${keyText}" \\\n  -H "Content-Type: application/json" \\\n  -d '{"model":"omni-auto","messages":[{"role":"user","content":"Hello!"}]}'`,
  }
  const aiKeys = settings?.keys || []
  const t = usage?.today
  const maxDay = Math.max(1, ...(usage?.week || []).map(d => d.requests))

  return (
    <div className="space-y-6">
      <div className="card bg-gradient-to-br from-indigo-600 to-violet-600 !border-0 text-white">
        <h2 className="text-xl font-bold">Omni API — one key for all your AI keys</h2>
        <p className="text-indigo-100 text-sm mt-1">Use a single OpenAI-compatible key in any app. Each request goes to the first available model across all your keys; if one runs out of quota or fails, the next one answers automatically.</p>
        <div className="mt-3 flex flex-wrap items-center gap-2 bg-white/10 rounded-lg px-3 py-2">
          <span className="text-xs text-indigo-100">Base URL</span><code className="text-sm font-mono break-all">{BASE}</code>
          <span className="ml-auto"><Copy text={BASE} /></span>
        </div>
        <p className="text-xs text-indigo-100 mt-2">
          Routing across <b>{aiKeys.filter(k => k.enabled).length}</b> AI key(s) and <b>{Math.max(0, models.length - 1)}</b> model(s).{' '}
          <button className="underline" onClick={() => go('settings')}>Manage AI keys</button>
        </p>
      </div>

      {t && <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
        <Stat label="Requests today" value={t.requests} />
        <Stat label="Tokens today" value={t.tokens.toLocaleString()} />
        <Stat label="Auto-switches" value={t.switches} cls="text-indigo-600" />
        <Stat label="Errors" value={t.errors} cls={t.errors ? 'text-red-600' : ''} />
      </div>}

      <div className="grid gap-6 lg:grid-cols-2">
        <div className="card space-y-3">
          <h3 className="font-semibold">Your Omni keys</h3>
          {fresh && <div className="rounded-lg border border-emerald-300 bg-emerald-50 p-3 space-y-2">
            <p className="text-sm font-medium text-emerald-800">Copy your new key now — it won't be shown again.</p>
            <div className="flex gap-2 items-center"><code className="text-xs font-mono break-all flex-1">{fresh}</code><Copy text={fresh} /></div>
            <button className="text-xs text-emerald-700 underline" onClick={() => setFresh(null)}>I've saved it</button>
          </div>}
          {keys.length === 0 && <p className="text-sm text-slate-500">No Omni keys yet.</p>}
          <ul className="divide-y">{keys.map(k => (
            <li key={k.id} className="py-2 flex items-center gap-2 text-sm">
              <div className="flex-1 min-w-0"><div className="font-medium truncate">{k.name}</div>
                <div className="text-xs text-slate-500 font-mono">{k.prefix}</div>
                <div className="text-xs text-slate-500">{k.requests_today} requests today{k.daily_limit ? ` / ${k.daily_limit}` : ''} · last used {k.last_used_at ? new Date(k.last_used_at).toLocaleString() : 'never'}</div></div>
              <button className="btn-ghost !px-2 !py-1 text-xs text-red-600" onClick={() => revoke(k.id)}>Revoke</button>
            </li>))}</ul>
          <div className="grid gap-2 sm:grid-cols-[1fr_9rem_auto]">
            <input className="input" value={name} onChange={e => setName(e.target.value)} placeholder="Key name (e.g. My laptop)" />
            <input className="input" type="number" min="0" value={limit} onChange={e => setLimit(e.target.value)} placeholder="Daily request limit (0 = none)" />
            <button className="btn-primary" onClick={create}>Create key</button>
          </div>
          {msg && <p className="text-sm text-red-600">{msg}</p>}
        </div>

        <div className="card space-y-3">
          <h3 className="font-semibold">Playground</h3>
          <select className="input" value={play.model} onChange={e => setPlay({ ...play, model: e.target.value })}>
            {models.map(m => <option key={m.id} value={m.id}>{m.id === 'omni-auto' ? 'omni-auto (best available, with fallback)' : m.id}</option>)}
          </select>
          <textarea className="input h-24" value={play.prompt} onChange={e => setPlay({ ...play, prompt: e.target.value })} />
          <button className="btn-primary w-full" disabled={busy || !play.prompt.trim()} onClick={run}>{busy ? 'Asking…' : 'Send'}</button>
          {out && (out.error ? <p className="text-sm text-red-600">⚠ {out.error}</p> :
            <div className="rounded-lg bg-slate-50 border border-slate-200 p-3 space-y-2">
              <div className="flex flex-wrap gap-1.5 text-[11px]">
                <span className="bg-indigo-100 text-indigo-800 rounded-full px-2 py-0.5">{out.provider_label} · {out.model}</span>
                <span className="bg-slate-200 rounded-full px-2 py-0.5">{out.tokens} tokens</span>
                <span className="bg-slate-200 rounded-full px-2 py-0.5">{(out.latency_ms / 1000).toFixed(1)} s</span>
                {out.switches > 0 && <span className="bg-amber-100 text-amber-800 rounded-full px-2 py-0.5">switched {out.switches}×</span>}
              </div>
              <p className="text-sm whitespace-pre-wrap">{out.text}</p>
            </div>)}
        </div>
      </div>

      <div className="card space-y-3">
        <div className="flex items-center justify-between"><h3 className="font-semibold">Use it in your code</h3><Copy text={snippets[tab]} /></div>
        <div className="flex gap-1">{['python', 'javascript', 'curl'].map(x => <button key={x} onClick={() => setTab(x)} className={`text-xs px-3 py-1 rounded-full border ${tab === x ? 'bg-indigo-600 text-white border-indigo-600' : 'border-slate-300 text-slate-600'}`}>{x}</button>)}</div>
        <pre className="text-xs bg-slate-900 text-slate-100 rounded-lg p-3 overflow-x-auto">{snippets[tab]}</pre>
        <p className="hint">Model: <code>omni-auto</code> lets Omni choose, or name one like <code>groq/llama-3.3-70b-versatile</code> (falls back if it fails; send header <code>X-Omni-Fallback: false</code> to disable). Works with any tool that accepts an OpenAI base URL. Streaming supported; tool/function calling not yet.</p>
      </div>

      {usage && <div className="grid gap-6 lg:grid-cols-2">
        <div className="card">
          <h3 className="font-semibold mb-2">Last 7 days</h3>
          {usage.week.length === 0 ? <p className="text-sm text-slate-500">No requests yet.</p> :
            <div className="flex items-end gap-2 h-32">{usage.week.map(d => (
              <div key={d.day} className="flex-1 flex flex-col items-center gap-1">
                <span className="text-[10px] text-slate-500">{d.requests}</span>
                <div className="w-full bg-indigo-500 rounded-t" style={{ height: `${Math.max(4, (d.requests / maxDay) * 90)}px` }} />
                <span className="text-[10px] text-slate-500">{d.day.slice(5)}</span>
              </div>))}</div>}
          {usage.by_model.length > 0 && <div className="mt-4 space-y-1">
            <div className="text-xs font-semibold text-slate-500 uppercase">Today by model</div>
            {usage.by_model.map(b => <div key={b.model} className="flex justify-between text-sm"><span className="truncate">{b.model}</span><span className="text-slate-500 whitespace-nowrap">{b.requests} req · {b.tokens.toLocaleString()} tok</span></div>)}
          </div>}
        </div>
        <div className="card">
          <h3 className="font-semibold mb-2">Recent requests</h3>
          {usage.recent.length === 0 && <p className="text-sm text-slate-500">No requests yet.</p>}
          <ul className="divide-y text-sm">{usage.recent.map((r, i) => (
            <li key={i} className="py-1.5">
              <div className="flex justify-between gap-2"><span className="truncate">{r.status === 'ok' ? `${r.provider}/${r.model}` : `✗ ${r.requested}`}</span>
                <span className="text-xs text-slate-500 whitespace-nowrap">{new Date(r.at).toLocaleTimeString()} · {r.via}</span></div>
              <div className="text-xs text-slate-500">{r.status === 'ok' ? `${r.tokens} tok · ${(r.latency_ms / 1000).toFixed(1)} s${r.switches ? ` · switched ${r.switches}×` : ''}` : <span className="text-red-600">{r.error}</span>}</div>
            </li>))}</ul>
        </div>
      </div>}
    </div>
  )
}
