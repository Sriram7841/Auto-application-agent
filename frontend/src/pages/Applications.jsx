import { useEffect, useState } from 'react'
import { api } from '../api'

const COLORS = { applied: 'bg-emerald-100 text-emerald-800', matched: 'bg-indigo-100 text-indigo-800', needs_attention: 'bg-amber-100 text-amber-800',
  low_score: 'bg-slate-100 text-slate-600', skipped: 'bg-slate-100 text-slate-600', failed: 'bg-red-100 text-red-700' }

export default function Applications() {
  const [rows, setRows] = useState([])
  const [filter, setFilter] = useState('all')
  const load = () => api('/applications?limit=500').then(setRows).catch(() => {})
  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t) }, [])
  const shown = rows.filter(r => filter === 'all' || r.status === filter)
  return (
    <div className="card">
      <div className="flex items-center justify-between mb-3"><h2 className="font-semibold">Jobs the agent checked</h2>
        <button className="btn-ghost !py-1" onClick={load}>Refresh</button></div>
      <div className="flex flex-wrap gap-2 mb-4">
        {['all', 'applied', 'needs_attention', 'matched', 'low_score', 'skipped', 'failed'].map(k => (
          <button key={k} onClick={() => setFilter(k)} className={`text-xs px-3 py-1 rounded-full border ${filter === k ? 'bg-indigo-600 text-white border-indigo-600' : 'border-slate-300 text-slate-600'}`}>
            {k.replace('_', ' ')} ({k === 'all' ? rows.length : rows.filter(r => r.status === k).length})
          </button>
        ))}
      </div>
      {!shown.length && <p className="text-sm text-slate-500">Nothing here yet.</p>}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead><tr className="text-left text-slate-500 border-b"><th className="py-2 pr-3">Job</th><th className="pr-3">Platform</th><th className="pr-3">Score</th><th className="pr-3">Status</th><th>When</th></tr></thead>
          <tbody>
            {shown.map(r => (
              <tr key={r.id} className="border-b last:border-0 align-top">
                <td className="py-2 pr-3"><a href={r.url} target="_blank" rel="noreferrer" className="font-medium text-indigo-700 hover:underline">{r.title || r.job_id}</a>
                  <div className="text-slate-500">{r.company}</div>
                  {r.reasoning && <div className="text-xs text-slate-500 mt-1">{r.reasoning}</div>}
                  {r.detail && <div className="text-xs text-slate-400 mt-1">{r.detail}</div>}</td>
                <td className="pr-3 capitalize">{r.platform}</td>
                <td className="pr-3 font-semibold">{Math.round(r.match_score)}</td>
                <td className="pr-3"><span className={`text-xs px-2 py-1 rounded-full whitespace-nowrap ${COLORS[r.status] || ''}`}>{r.status.replace('_', ' ')}</span></td>
                <td className="text-slate-500 whitespace-nowrap">{new Date(r.created_at).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' })}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
