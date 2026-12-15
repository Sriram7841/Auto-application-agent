import { useEffect, useRef, useState } from 'react'
import { api, setToken } from '../api'

export default function Login({ onLogin }) {
  const btn = useRef(null)
  const [err, setErr] = useState('')
  const [cfg, setCfg] = useState(null)

  useEffect(() => { api('/public-config').then(setCfg).catch(e => setErr(e.message)) }, [])

  useEffect(() => {
    if (!cfg) return
    if (!cfg.google_client_id) { setErr('Google sign-in is not configured yet (GOOGLE_CLIENT_ID missing on server).'); return }
    let tries = 0
    const init = () => {
      if (!window.google?.accounts?.id) { if (tries++ < 50) setTimeout(init, 200); return }
      window.google.accounts.id.initialize({
        client_id: cfg.google_client_id,
        callback: async ({ credential }) => {
          try {
            const r = await api('/auth/google', { method: 'POST', body: { credential } })
            setToken(r.token); onLogin(r.user)
          } catch (e) { setErr(e.message) }
        },
      })
      window.google.accounts.id.renderButton(btn.current, { theme: 'filled_blue', size: 'large', shape: 'pill', width: 280 })
    }
    init()
  }, [cfg])

  return (
    <div className="min-h-screen bg-gradient-to-br from-indigo-50 via-white to-sky-50 grid place-items-center px-4">
      <div className="max-w-md w-full card text-center !p-8">
        <div className="text-4xl mb-2">⚡</div>
        <h1 className="text-2xl font-bold">AutoApply-Agent</h1>
        <p className="text-slate-600 mt-2 text-sm">
          Your AI job-application agent. Bring any LLM key, connect LinkedIn &amp; Naukri, and it applies to matching jobs
          every day in a time window you choose, <b>in your own time zone</b>.
        </p>
        <div className="flex justify-center mt-6"><div ref={btn} /></div>
        {err && <p className="mt-4 text-sm text-red-600">{err}</p>}
        <p className="hint mt-6">Your API key and session cookies are encrypted at rest. You can delete your account anytime.</p>
      </div>
    </div>
  )
}
