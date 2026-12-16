const Row = ({ label, value }) => value ? (
  <div className="flex gap-2 text-sm"><span className="text-slate-500 w-32 shrink-0">{label}</span><span className="text-slate-800">{value}</span></div>
) : null

const str = v => Array.isArray(v) ? v.filter(Boolean).join(', ') : (v && typeof v === 'object' ? Object.values(v).filter(Boolean).join(' · ') : v)

export default function ProfilePreview({ p }) {
  if (!p) return null
  const skills = Array.isArray(p.skills) ? p.skills : []
  const exp = Array.isArray(p.experience) ? p.experience : []
  const edu = Array.isArray(p.education) ? p.education : []
  return (
    <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 space-y-4">
      <div>
        <div className="text-lg font-bold">{p.full_name || 'Name not found'}</div>
        {(p.headline || p.current_title) && <div className="text-slate-600 text-sm">{p.headline || `${p.current_title}${p.current_company ? ' at ' + p.current_company : ''}`}</div>}
      </div>
      <div className="space-y-1">
        <Row label="Experience" value={p.total_experience_years != null ? `${p.total_experience_years} years` : null} />
        <Row label="Location" value={p.current_location} />
        <Row label="Preferred" value={str(p.preferred_locations)} />
        <Row label="Current CTC" value={p.current_ctc} />
        <Row label="Expected CTC" value={p.expected_ctc} />
        <Row label="Notice period" value={p.notice_period} />
        <Row label="Email" value={p.email} />
        <Row label="Phone" value={p.phone} />
      </div>
      {skills.length > 0 && <div>
        <div className="text-xs font-semibold text-slate-500 uppercase mb-1">Skills ({skills.length})</div>
        <div className="flex flex-wrap gap-1.5">{skills.map((s, i) => <span key={i} className="text-xs bg-indigo-100 text-indigo-800 rounded-full px-2 py-0.5">{s}</span>)}</div>
      </div>}
      {exp.length > 0 && <div>
        <div className="text-xs font-semibold text-slate-500 uppercase mb-1">Experience</div>
        <ul className="space-y-2">{exp.map((e, i) => (
          <li key={i} className="text-sm"><b>{e.title}</b>{e.company && <> · {e.company}</>}
            {(e.start || e.end) && <span className="text-slate-500"> ({e.start || '?'} – {e.end || 'present'})</span>}
            {Array.isArray(e.highlights) && e.highlights.length > 0 && <div className="text-slate-600 text-xs mt-0.5">{e.highlights.join(' · ')}</div>}
          </li>))}</ul>
      </div>}
      {edu.length > 0 && <div>
        <div className="text-xs font-semibold text-slate-500 uppercase mb-1">Education</div>
        <ul className="text-sm space-y-1">{edu.map((e, i) => <li key={i}>{[e.degree, e.institution, e.year].filter(Boolean).join(' · ')}</li>)}</ul>
      </div>}
      <p className="text-xs text-slate-500">Missing CTC, notice period or similar? Add them under <b>AI &amp; Preferences → Extra facts</b>; the agent only answers from what's here.</p>
    </div>
  )
}
