import { useState } from 'react'
import { api } from '../api'

export const PROVIDERS = [['auto', 'Auto-detect from key (recommended)'], ['gemini', 'Google AI Studio (Gemini)'], ['openai', 'OpenAI'],
  ['anthropic', 'Anthropic Claude'], ['xai', 'xAI Grok'], ['groq', 'Groq'], ['openrouter', 'OpenRouter'], ['deepseek', 'DeepSeek'],
  ['mistral', 'Mistral'], ['together', 'Together AI'], ['cerebras', 'Cerebras'], ['fireworks', 'Fireworks AI'],
  ['perplexity', 'Perplexity'], ['custom', 'Other (OpenAI-compatible Base URL)']]

const BADGE = {
  ok: ['Key OK', 'bg-emerald-100 text-emerald-800'],
  untested: ['Not tested', 'bg-slate-100 text-slate-600'],
  cooldown: ['Resting', 'bg-amber-100 text-amber-800'],
  error: ['Not working', 'bg-red-100 text-red-700'],
}

function KeyRow({ k, i, n, onChange, busy, setBusy }) {
  const [model, setModel] = useState(k.model)
  const [msg, setMsg] = useState(null)
  const [b, cls] = k.enabled ? (BADGE[k.status] || BADGE.untested) : ['Off', 'bg-slate-100 text-slate-500']
  const act = async (fn) => { setBusy(true); try { await fn() } catch (e) { setMsg({ ok: false, t: e.message }) } finally { setBusy(false) } }
  const test = () => act(async () => {
    setMsg({ ok: true, t: 'Testing…' })
    const r = await api(`/llm-keys/${k.id}/test`, { method: 'POST' })
    setMsg(r.ok ? { ok: true, t: `✓ Works — ${r.provider_label} · ${r.model}` } : { ok: false, t: '⚠ ' + r.error })
    onChange(await api('/llm-keys'))
  })
  return (
    <li className={`rounded-xl border p-3 space-y-2 ${k.enabled ? 'border-slate-200' : 'border-dashed border-slate-300 opacity-70'}`}>
      <div className="flex items-center gap-2">
        <span className="w-6 h-6 rounded-full bg-indigo-600 text-white text-xs font-bold grid place-items-center shrink-0">{i + 1}</span>
        <div className="min-w-0 flex-1">
          <div className="font-medium text-sm truncate">{k.label || k.provider_label} <span className="text-slate-400 font-mono">{k.hint}</span></div>
          <div className="text-xs text-slate-500 truncate">{k.provider_label} · {(k.models || []).length > 1 ? `${k.models.length} models` : (k.model || k.resolved_model || 'auto model')} · {k.tokens_today.toLocaleString()} tokens today</div>
        </div>
        <span className={`text-xs px-2 py-0.5 rounded-full whitespace-nowrap ${cls}`}>{b}</span>
      </div>
      {(k.models || []).length > 0 && <div className="flex flex-wrap gap-1">
        {k.models.map((m, j) => <span key={m.name} title={m.resting ? `Resting until ${new Date(m.until).toLocaleTimeString()}` : 'Available'}
          className={`text-[11px] rounded-full px-2 py-0.5 border ${m.resting ? 'border-amber-300 bg-amber-50 text-amber-700 line-through' : j === 0 ? 'border-indigo-300 bg-indigo-50 text-indigo-800' : 'border-slate-200 bg-white text-slate-600'}`}>{j + 1}. {m.name}</span>)}
      </div>}
      {k.status === 'cooldown' && k.cooldown_until && <p className="text-xs text-amber-700">Out of quota/rate-limited — resting until {new Date(k.cooldown_until).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}. Other keys are used meanwhile.</p>}
      {k.status === 'error' && k.last_error && <p className="text-xs text-red-600">{k.last_error}</p>}
      {msg && <p className={`text-xs ${msg.ok ? 'text-emerald-700' : 'text-red-600'}`}>{msg.t}</p>}
      <div className="flex flex-wrap gap-1.5 items-center">
        <button className="btn-ghost !px-2 !py-1 text-xs" disabled={busy || i === 0} onClick={() => act(async () => onChange(await api(`/llm-keys/${k.id}`, { method: 'PATCH', body: { move: 'up' } })))}>↑</button>
        <button className="btn-ghost !px-2 !py-1 text-xs" disabled={busy || i === n - 1} onClick={() => act(async () => onChange(await api(`/llm-keys/${k.id}`, { method: 'PATCH', body: { move: 'down' } })))}>↓</button>
        <button className="btn-ghost !px-2 !py-1 text-xs" disabled={busy} onClick={test}>Test</button>
        <button className="btn-ghost !px-2 !py-1 text-xs" disabled={busy} onClick={() => act(async () => onChange(await api(`/llm-keys/${k.id}`, { method: 'PATCH', body: { enabled: !k.enabled } })))}>{k.enabled ? 'Turn off' : 'Turn on'}</button>
        <button className="btn-ghost !px-2 !py-1 text-xs text-red-600" disabled={busy} onClick={() => { if (confirm('Remove this key?')) act(async () => onChange(await api(`/llm-keys/${k.id}`, { method: 'DELETE' }))) }}>Remove</button>
        <input className="input !py-1 !text-xs flex-1 min-w-[120px]" value={model} onChange={e => setModel(e.target.value)} placeholder="Pin one model (optional; blank = use all)" />
        {model !== k.model && <button className="btn-primary !px-2 !py-1 text-xs" disabled={busy} onClick={() => act(async () => { onChange(await api(`/llm-keys/${k.id}`, { method: 'PATCH', body: { model } })) })}>Save model</button>}
      </div>
    </li>
  )
}

export default function KeysCard({ settings, onKeys }) {
  const keys = settings?.keys || []
  const [busy, setBusy] = useState(false)
  const [nk, setNk] = useState({ api_key: '', provider_choice: 'auto', base_url: '', model: '' })
  const [msg, setMsg] = useState(null)
  const add = async () => {
    setBusy(true); setMsg({ ok: true, t: 'Checking your key (a second or two)…' })
    try {
      const k = await api('/llm-keys', { method: 'POST', body: nk })
      setMsg(k.status === 'ok' ? { ok: true, t: `✓ Added — ${k.provider_label} · ${k.resolved_model || k.model}` } : { ok: false, t: '⚠ Added, but: ' + k.last_error })
      setNk({ api_key: '', provider_choice: 'auto', base_url: '', model: '' })
      onKeys(await api('/llm-keys'))
    } catch (e) { setMsg({ ok: false, t: '⚠ ' + e.message }) } finally { setBusy(false) }
  }
  const working = keys.filter(k => k.enabled && k.status === 'ok').length
  return (
    <div className="card space-y-4">
      <div>
        <h2 className="font-semibold">AI keys — automatic failover</h2>
        <p className="text-sm text-slate-600 mt-1">Add keys from any providers. Each key can use <b>all</b> its chat models. If a model runs out of quota or fails, the same request moves to the <b>next model on that key</b>, then to your <b>next key</b>, without stopping the task. Exhausted models rest and come back automatically.</p>
      </div>
      {keys.length > 0 ? (
        <>
          <ul className="space-y-2">{keys.map((k, i) => <KeyRow key={k.id} k={k} i={i} n={keys.length} onChange={onKeys} busy={busy} setBusy={setBusy} />)}</ul>
          <p className="text-xs text-slate-500">{working} of {keys.length} key{keys.length > 1 ? 's' : ''} working. Use ↑ ↓ to set the order.</p>
        </>
      ) : <p className="text-sm text-amber-700">No keys yet. Add at least one below.</p>}
      <div className="rounded-xl bg-slate-50 border border-slate-200 p-3 space-y-2">
        <div className="text-sm font-medium">+ Add a key</div>
        <select className="input" value={nk.provider_choice} onChange={e => setNk({ ...nk, provider_choice: e.target.value })}>
          {PROVIDERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
        <input className="input font-mono" type="password" autoComplete="off" value={nk.api_key} onChange={e => setNk({ ...nk, api_key: e.target.value })}
          placeholder="Paste key: AIza… · sk-… · sk-ant-… · xai-… · gsk_… · sk-or-…" />
        {nk.provider_choice === 'custom' && <input className="input" value={nk.base_url} onChange={e => setNk({ ...nk, base_url: e.target.value })} placeholder="Base URL, e.g. https://api.example.com/v1" />}
        <input className="input" value={nk.model} onChange={e => setNk({ ...nk, model: e.target.value })} placeholder="Pin one model (optional; blank = use all its models)" />
        <button className="btn-primary w-full" disabled={busy || !nk.api_key.trim()} onClick={add}>{busy ? 'Checking…' : 'Add key'}</button>
        {msg && <div className={`text-sm rounded-lg px-3 py-2 ${msg.ok ? 'bg-emerald-50 text-emerald-800 border border-emerald-200' : 'bg-red-50 text-red-700 border border-red-200'}`}>{msg.t}</div>}
      </div>
    </div>
  )
}
