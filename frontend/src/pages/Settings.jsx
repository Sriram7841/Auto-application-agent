import { useEffect, useState } from 'react'
import { api } from '../api'
import { addMinutes, allTimeZones, browserTimeZone, tzLabel } from '../timezones'

const ZONES = allTimeZones()
const PROVIDERS = [['auto', 'Auto-detect from key (recommended)'], ['gemini', 'Google AI Studio (Gemini)'], ['openai', 'OpenAI'],
  ['anthropic', 'Anthropic Claude'], ['groq', 'Groq'], ['openrouter', 'OpenRouter'], ['xai', 'xAI Grok'], ['deepseek', 'DeepSeek'],
  ['mistral', 'Mistral'], ['together', 'Together AI'], ['cerebras', 'Cerebras'], ['fireworks', 'Fireworks AI'],
  ['perplexity', 'Perplexity'], ['custom', 'Other (OpenAI-compatible Base URL)']]

const Toggle = ({ checked, onChange, label, hint }) => (
  <label className="flex items-start gap-3 cursor-pointer">
    <input type="checkbox" className="mt-1 h-4 w-4 accent-indigo-600" checked={!!checked} onChange={e => onChange(e.target.checked)} />
    <span><span className="text-sm font-medium">{label}</span>{hint && <span className="hint block !mt-0">{hint}</span>}</span>
  </label>
)

export default function SettingsPage({ settings, onSaved }) {
  const [f, setF] = useState(null)
  const [key, setKey] = useState('')
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  const [aiMsg, setAiMsg] = useState(null)
  useEffect(() => { if (settings) setF(settings) }, [settings])
  if (!f) return <p className="text-slate-500">Loading…</p>
  const set = (k, v) => setF(p => ({ ...p, [k]: v }))

  const save = async () => {
    setBusy(true); setMsg('')
    try {
      const body = { provider_choice: f.provider_choice, base_url: f.provider_choice === 'custom' ? f.base_url : '', model: f.model, daily_token_budget: Number(f.daily_token_budget) || 0,
        linkedin_url: f.linkedin_url, naukri_url: f.naukri_url, target_roles: f.target_roles, locations: f.locations,
        min_score: Number(f.min_score), max_per_platform: Number(f.max_per_platform), agent_enabled: f.agent_enabled,
        auto_submit: f.auto_submit, use_linkedin: f.use_linkedin, use_naukri: f.use_naukri, extra_facts: f.extra_facts,
        timezone: f.timezone, run_start: f.run_start, run_minutes: Number(f.run_minutes) }
      if (key) body.api_key = key
      const r = await api('/settings', { method: 'PUT', body }); onSaved(r); setKey('')
      setAiMsg(r.key_status ? { ok: false, text: '⚠ ' + r.key_status } : (r.has_api_key && r.provider_label ? { ok: true, text: `✓ Saved — ${r.provider_label} · model ${r.model || r.resolved_model}` } : null))
      setMsg(r.key_status ? '' : (r.has_api_key && r.provider_label ? `Saved ✓ — ${r.provider_label} · ${r.model || r.resolved_model}` : 'Saved ✓'))
    } catch (e) { setMsg(e.message) } finally { setBusy(false) }
  }
  const test = async () => {
    setBusy(true); setMsg('')
    setAiMsg({ ok: true, text: 'Testing your key…' })
    try { const r = await api('/settings/test-llm', { method: 'POST' }); setAiMsg({ ok: true, text: `✓ Key works — ${r.provider_label} · model ${r.model}` }); onSaved(await api('/settings')) }
    catch (e) { setAiMsg({ ok: false, text: '⚠ ' + e.message }); api('/settings').then(onSaved).catch(() => {}) } finally { setBusy(false) }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <div className="card space-y-4">
        <h2 className="font-semibold">AI provider (bring your own key)</h2>
        <div>
          <label className="label">Provider</label>
          <select className="input" value={f.provider_choice || 'auto'} onChange={e => set('provider_choice', e.target.value)}>
            {PROVIDERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </div>
        <div>
          <label className="label">API key</label>
          <input className="input font-mono" type="password" autoComplete="off" value={key} onChange={e => setKey(e.target.value)}
            placeholder={f.has_api_key ? `Saved ${f.api_key_hint} — paste a new key to replace` : 'Paste any key: AIza… · sk-… · sk-ant-… · gsk_… · sk-or-…'} />
          <p className="hint">Works with Google AI Studio, OpenAI, Claude, Groq, OpenRouter, xAI, DeepSeek, Mistral, Together, Cerebras, Fireworks, Perplexity, or any OpenAI-compatible service. The provider and a working model are picked automatically.</p>
          {f.has_api_key && !f.key_status && f.provider_label && <p className="text-sm text-emerald-700 mt-1">✓ {f.provider_label} · {f.model || f.resolved_model || 'auto model'}</p>}
          {f.key_status && !aiMsg && <p className="text-sm text-red-600 mt-1">⚠ {f.key_status}</p>}
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div><label className="label">Model (optional)</label>
            <input className="input" value={f.model} onChange={e => set('model', e.target.value)} placeholder={f.resolved_model ? `auto: ${f.resolved_model}` : 'auto-select'} /></div>
          <div><label className="label">Daily token budget</label>
            <input className="input" type="number" min="0" value={f.daily_token_budget} onChange={e => set('daily_token_budget', e.target.value)} placeholder="0 = no limit" />
            <p className="hint">A safety cap on your own key. 0 = no limit. ~3–5k tokens per job checked.</p></div>
        </div>
        {f.provider_choice === 'custom' && <div><label className="label">Base URL (OpenAI-compatible, usually ends in /v1)</label>
          <input className="input" value={f.base_url} onChange={e => set('base_url', e.target.value)} placeholder="https://your-provider.com/v1" /></div>}
        <div className="flex gap-2"><button className="btn-primary" disabled={busy} onClick={save}>{busy ? 'Working…' : 'Save'}</button>
          <button className="btn-ghost" disabled={busy || (!f.has_api_key && !key)} onClick={async () => { if (key) await save(); await test() }}>{busy ? 'Testing…' : 'Test key'}</button></div>
        {aiMsg && <div className={`text-sm rounded-lg px-3 py-2 ${aiMsg.ok ? 'bg-emerald-50 text-emerald-800 border border-emerald-200' : 'bg-red-50 text-red-700 border border-red-200'}`}>{aiMsg.text}</div>}
      </div>

      <div className="card space-y-4">
        <h2 className="font-semibold">Job preferences</h2>
        <div><label className="label">Target roles / keywords (comma separated)</label>
          <input className="input" value={f.target_roles} onChange={e => set('target_roles', e.target.value)} placeholder="Python Developer, ML Engineer" /></div>
        <div><label className="label">Preferred locations (comma separated)</label>
          <input className="input" value={f.locations} onChange={e => set('locations', e.target.value)} placeholder="Bengaluru, Hyderabad, Remote" /></div>
        <div className="grid grid-cols-2 gap-3">
          <div><label className="label">Min match score: {f.min_score}</label>
            <input type="range" min="0" max="100" className="w-full accent-indigo-600" value={f.min_score} onChange={e => set('min_score', e.target.value)} /></div>
          <div><label className="label">Max applications / platform / day</label>
            <input className="input" type="number" min="0" max="100" value={f.max_per_platform} onChange={e => set('max_per_platform', e.target.value)} /></div>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div><label className="label">LinkedIn profile URL</label>
            <input className="input" value={f.linkedin_url} onChange={e => set('linkedin_url', e.target.value)} placeholder="https://www.linkedin.com/in/you" /></div>
          <div><label className="label">Naukri profile URL</label>
            <input className="input" value={f.naukri_url} onChange={e => set('naukri_url', e.target.value)} placeholder="https://www.naukri.com/mnjuser/profile" /></div>
        </div>
        <div><label className="label">Extra facts for screening questions</label>
          <textarea className="input h-24" value={f.extra_facts} onChange={e => set('extra_facts', e.target.value)}
            placeholder={'Current CTC: 8 LPA\nExpected CTC: 12 LPA\nNotice period: 30 days\nWilling to relocate: Yes\nAuthorized to work in India: Yes'} />
          <p className="hint">The agent answers only from your profile and these facts. Questions it can't answer truthfully are left for you.</p></div>
        <div className="space-y-2">
          <Toggle checked={f.agent_enabled} onChange={v => set('agent_enabled', v)} label="Run automatically every day (see Daily schedule)" />
          <Toggle checked={f.auto_submit} onChange={v => set('auto_submit', v)} label="Auto-submit applications" hint="Turn off for dry-run: jobs are scored and forms filled, but nothing is submitted." />
          <div className="flex gap-6">
            <Toggle checked={f.use_linkedin} onChange={v => set('use_linkedin', v)} label="LinkedIn" />
            <Toggle checked={f.use_naukri} onChange={v => set('use_naukri', v)} label="Naukri" />
          </div>
        </div>
        <button className="btn-primary" disabled={busy} onClick={save}>Save preferences</button>
      </div>

      <div className="card space-y-4 lg:col-span-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-semibold">Daily schedule</h2>
          <span className="text-sm text-slate-600">Runs every day <b>{f.run_start}–{addMinutes(f.run_start, f.run_minutes)}</b> in <b>{f.timezone.replace(/_/g, ' ')}</b></span>
        </div>
        <div className="grid gap-3 sm:grid-cols-3">
          <div className="sm:col-span-1">
            <label className="label">Time zone</label>
            <select className="input" value={f.timezone} onChange={e => set('timezone', e.target.value)}>
              <optgroup label="Popular">{ZONES.popular.map(z => <option key={z} value={z}>{tzLabel(z)}</option>)}</optgroup>
              {!ZONES.popular.includes(f.timezone) && !ZONES.rest.includes(f.timezone) && <option value={f.timezone}>{tzLabel(f.timezone)}</option>}
              {ZONES.rest.length > 0 && <optgroup label="All time zones">{ZONES.rest.map(z => <option key={z} value={z}>{tzLabel(z)}</option>)}</optgroup>}
            </select>
            <button type="button" className="text-xs text-indigo-700 mt-1 hover:underline" onClick={() => set('timezone', browserTimeZone())}>Use my device time zone ({browserTimeZone()})</button>
          </div>
          <div>
            <label className="label">Start time</label>
            <input className="input" type="time" value={f.run_start} onChange={e => set('run_start', e.target.value)} />
          </div>
          <div>
            <label className="label">Run length</label>
            <select className="input" value={f.run_minutes} onChange={e => set('run_minutes', e.target.value)}>
              {[15, 30, 45, 60, 90, 120, 180, 240].map(m => <option key={m} value={m}>{m < 60 ? `${m} minutes` : `${m / 60} hour${m > 60 ? 's' : ''}`}</option>)}
            </select>
          </div>
        </div>
        <p className="hint">The agent starts at your chosen local time and is stopped automatically when the window ends. Daylight-saving changes are handled for you.</p>
        <button className="btn-primary" disabled={busy} onClick={save}>Save schedule</button>
      </div>
      {msg && <div className="lg:col-span-2 text-sm text-slate-700">{msg}</div>}
    </div>
  )
}
