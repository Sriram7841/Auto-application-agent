import { useEffect, useState } from 'react'
import { api, getToken, setToken } from './api'
import { browserTimeZone } from './timezones'
import Login from './pages/Login.jsx'
import Overview from './pages/Overview.jsx'
import SettingsPage from './pages/Settings.jsx'
import Connections from './pages/Connections.jsx'
import Applications from './pages/Applications.jsx'
import Omni from './pages/Omni.jsx'

const TABS = [
  ['overview', 'Dashboard'],
  ['settings', 'AI & Preferences'],
  ['connections', 'Profile & Sessions'],
  ['applications', 'Applications'],
  ['omni', 'Omni API'],
]

export default function App() {
  const [user, setUser] = useState(null)
  const [ready, setReady] = useState(false)
  const [tab, setTab] = useState('overview')
  const [settings, setSettings] = useState(null)

  const loadSettings = () => api('/settings').then(s => {
    // First visit: default the schedule to the user's own time zone
    if (!s.schedule_configured) return api('/settings', { method: 'PUT', body: { timezone: browserTimeZone() } }).then(setSettings).catch(() => setSettings(s))
    setSettings(s)
  }).catch(() => {})

  useEffect(() => {
    const out = () => { setUser(null); setSettings(null) }
    window.addEventListener('aa-logout', out)
    if (getToken()) api('/me').then(u => { setUser(u); loadSettings() }).catch(() => {}).finally(() => setReady(true))
    else setReady(true)
    return () => window.removeEventListener('aa-logout', out)
  }, [])

  if (!ready) return <div className="min-h-screen grid place-items-center text-slate-500">Loading…</div>
  if (!user) return <Login onLogin={u => { setUser(u); loadSettings() }} />

  return (
    <div className="min-h-screen">
      <header className="bg-white border-b border-slate-200">
        <div className="max-w-6xl mx-auto px-4 h-16 flex items-center justify-between">
          <div className="flex items-center gap-2 font-bold text-lg"><span>⚡</span> AutoApply-Agent</div>
          <div className="flex items-center gap-3">
            {user.picture && <img src={user.picture} alt="" className="w-8 h-8 rounded-full" referrerPolicy="no-referrer" />}
            <span className="text-sm text-slate-600 hidden sm:block">{user.email}</span>
            <button className="btn-ghost !py-1" onClick={() => { setToken(null); setUser(null) }}>Sign out</button>
          </div>
        </div>
        <nav className="max-w-6xl mx-auto px-4 flex gap-1 overflow-x-auto">
          {TABS.map(([k, label]) => (
            <button key={k} onClick={() => setTab(k)}
              className={`px-4 py-3 text-sm font-medium border-b-2 whitespace-nowrap ${tab === k ? 'border-indigo-600 text-indigo-700' : 'border-transparent text-slate-500 hover:text-slate-800'}`}>
              {label}
            </button>
          ))}
        </nav>
      </header>
      <main className="max-w-6xl mx-auto px-4 py-6">
        {tab === 'overview' && <Overview settings={settings} go={setTab} />}
        {tab === 'settings' && <SettingsPage settings={settings} onSaved={setSettings} />}
        {tab === 'connections' && <Connections settings={settings} reload={loadSettings} />}
        {tab === 'applications' && <Applications />}
        {tab === 'omni' && <Omni settings={settings} go={setTab} />}
      </main>
    </div>
  )
}
