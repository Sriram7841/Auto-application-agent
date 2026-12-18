# ⚡ AutoApply-Agent

An open-source AI agent that applies to jobs for you on **LinkedIn (Easy Apply)** and **Naukri** every day in a **time window each user chooses, in their own time zone** (for example 07:00–08:00 in Asia/Kolkata, America/New_York or Europe/London). Users sign in with Google and bring their own LLM API key. The agent works from their resume and profiles.

- **Sign in with Google**: multi-user, with each user's data kept separate
- **Any LLM key**: Google AI Studio (Gemini), OpenAI, Anthropic Claude, Groq, OpenRouter, xAI, DeepSeek, Mistral, Together, Cerebras, Fireworks and Perplexity, plus any OpenAI-compatible endpoint (Base URL). The provider is detected from the key prefix, or by probing for prefix-less keys. A working model is picked from the provider's live model list, and errors are shown in plain language (bad key, no quota, no billing).
- **Multi-key failover**: add keys from several providers (for example Gemini, OpenAI, Claude, Grok, Groq) in priority order. Each key uses all of its chat models (for example every Gemini Flash and Pro model on a Google AI Studio key), each with its own quota. If a model runs out of quota or fails, the same request moves to the next model on that key, then to the next key, and the task keeps going. Exhausted keys rest (2 minutes for rate limits, about 6 hours for daily quota or billing) and come back automatically. Token use is tracked per key.
- **Encrypted at rest**: API keys and session cookies are stored with Fernet encryption
- **Fast background profile sync**: uploading a resume starts the sync automatically. Phase 1 builds the profile from the resume alone in seconds. Phase 2 opens the LinkedIn and Naukri pages and merges them in. Progress is shown live, and the user can leave the page. It re-syncs every Sunday.
- **Per-user schedule**: each user picks a time zone (any IANA zone), a start time and a run length of 15 minutes to 4 hours. New users default to their browser's time zone. The server checks every minute who is due, and daylight-saving changes are handled automatically.
- **AI-guided applying (no hard-coded buttons)**: at every step the agent reads the page's buttons, links and form fields and sends them, with the profile, to the user's AI model. The model decides what to click, fill, select or upload, and the agent repeats this until the application is sent. It adapts to LinkedIn and Naukri layout changes. In dry-run mode a hard guard stops before any final Submit.
- **Daily pipeline**: discover jobs → skip duplicates → AI match score → apply → answer screening questions → log the result
- **Truthful answers only**: the agent never invents experience, salary or legal status. If it can't answer a question truthfully, the job is marked *Needs attention* and isn't submitted.
- **Safety rails**: a hard kill-switch when each user's window ends, a daily token budget, per-platform daily caps, a dry-run mode and human-paced delays of 8–22 s. On a login wall or security checkpoint the agent **stops** and asks the user for fresh cookies. It does not try to bypass these.

## Omni API (one key for all your AI keys)
The app also works as an **LLM gateway**. Add AI keys (Gemini, OpenAI, Claude, Grok, Groq, OpenRouter, GitHub Models and others), then create an **Omni key** (`omni-sk-…`) on the *Omni API* tab. You can use it with any OpenAI-compatible client:

```python
from openai import OpenAI
client = OpenAI(base_url="https://autoapply-agent.onrender.com/v1", api_key="omni-sk-...")
r = client.chat.completions.create(model="omni-auto", messages=[{"role": "user", "content": "Hello"}])
print(r.choices[0].message.content, r.model)   # r.model shows which provider/model answered
```

- `GET /v1/models` lists `omni-auto` plus every model on your keys, named `provider/model`.
- `POST /v1/chat/completions` supports multi-turn messages, `temperature`, `max_tokens`, `stop`, JSON mode and streaming.
- With `omni-auto`, the gateway tries the best available model first. If a model runs out of quota, is rate-limited or fails, the next model or key answers.
- A named model is tried first, then the gateway falls back to others. Send `X-Omni-Fallback: false` to stop it falling back.
- Each Omni key has an optional daily request limit, a 60 requests/minute guard, and a usage dashboard. Keys are stored hashed, and the full key is shown only once.
- Tool/function calling isn't supported yet.

## Architecture

```
AutoApply-Agent/
├── backend/              FastAPI + SQLAlchemy (async) + APScheduler + Playwright
│   └── app/
│       ├── main.py               app, per-minute scheduler tick (per-user time zones), serves built frontend
│       ├── routers/api.py        REST API
│       ├── services/llm_engine.py  multi-provider LLM layer + prompts
│       ├── services/agent.py     profile sync, daily run, kill-switch
│       └── workers/              linkedin_worker.py, naukri_worker.py, shared form filling
├── frontend/             React + Vite + Tailwind (vercel.json, netlify.toml)
├── Dockerfile            one image: builds frontend, runs API + Chromium
├── docker-compose.yml    local app + Postgres
├── railway.json / render.yaml
```

In the default deployment, **one container serves both the website and the API**. That gives you one URL, with no CORS setup and no second host. If you prefer, you can still host the frontend separately on Vercel or Netlify.

## Run locally

```bash
cp .env.example .env        # set SECRET_KEY and GOOGLE_CLIENT_ID
docker compose up --build   # http://localhost:8000
```

Without Docker:

```bash
cd backend && pip install -r requirements.txt && playwright install --with-deps chromium
uvicorn app.main:app --reload            # API on :8000
cd ../frontend && npm install && npm run dev   # UI on :5173 (proxies /api)
```

## Google sign-in setup (required)

1. Go to [Google Cloud Console](https://console.cloud.google.com/) → **APIs & Services → OAuth consent screen**. Configure it as *External*, add your app name, and publish it (or add test users).
2. Go to **Credentials → Create credentials → OAuth client ID → Web application**.
3. Under **Authorized JavaScript origins**, add your app URL (for example `https://autoapply-agent-production.up.railway.app`) and `http://localhost:8000`. No redirect URI is needed.
4. Copy the Client ID into the `GOOGLE_CLIENT_ID` environment variable.

## Deploy

### Railway (recommended: the service stays awake, so the scheduler fires reliably)
1. **New Project → Deploy from GitHub repo** → pick this repo. `railway.json` makes Railway build the `Dockerfile`.
2. **+ New → Database → PostgreSQL**. In the app service, add the variable `DATABASE_URL=${{Postgres.DATABASE_URL}}`.
3. Add `SECRET_KEY` (a long random string) and `GOOGLE_CLIENT_ID`.
4. **Settings → Networking → Generate Domain**. Add that domain to your Google OAuth origins.

### Render
1. **New → Blueprint** → select this repo. `render.yaml` creates the Docker web service and a Postgres database.
2. Set `GOOGLE_CLIENT_ID` when prompted. On the free plan, the included GitHub Actions workflow (`.github/workflows/agent-window.yml`) pings the app every 10 minutes so it stays awake. A paid instance is more reliable.

### Frontend on Vercel / Netlify (optional split hosting)
- Root directory: `frontend`. Build command: `npm run build`. Output directory: `dist`.
- Set the env var `VITE_API_BASE_URL=https://<your-backend-domain>`.
- On the backend, set `FRONTEND_ORIGINS=https://<your-frontend-domain>`. Add the frontend domain to your Google OAuth origins.

## Using the app
1. **AI & Preferences**: paste any LLM key and click **Test key**. Set roles, locations, minimum score and daily cap. Add extra facts such as CTC, notice period and relocation.
2. **Profile & Sessions**: upload your resume PDF and paste your LinkedIn `li_at` cookie and/or your Naukri cookie header. Then click **Sync profile with AI** and review the JSON.
3. **AI & Preferences → Daily schedule**: pick your time zone, start time and run length.
4. **Dashboard → Run now** starts a test run of up to 60 minutes. After that, the agent runs automatically every day in your window.

> Tip: start with **Auto-submit off** (dry run). Check the scores and answers in *Applications*, then switch it on.

## Runs without you
Everything runs on the server. The browser tab, your phone or your computer can be closed or switched off. On Render's free plan, the app pings itself every 10 minutes (using `RENDER_EXTERNAL_URL`) to stay awake, and the GitHub Actions workflow is a backup wake-up. For guaranteed uptime, use a paid instance or an external monitor such as UptimeRobot or cron-job.org hitting `/api/cron/tick`.

## Important limitations (please read)
- **Platform terms**: LinkedIn's User Agreement forbids bots and automated activity, and Naukri restricts automation too. Using this tool can get an account **restricted or banned**. You use it at your own risk and are responsible for your own account.
- **Sessions expire**: if a cookie is used from a cloud server IP, LinkedIn may revoke it or ask for verification. The agent detects this, stops, and marks the session *Expired* so the user can paste a fresh one.
- **UI changes**: LinkedIn and Naukri change their page markup often. The locators live in `backend/app/workers/*_worker.py` and may need updates.
- **External applications** (jobs that send you to a company site) are skipped.
- Scale: each user's run launches one headless Chromium. `MAX_CONCURRENT_USERS` (default 2) controls how many run in parallel; users whose windows overlap wait their turn, so size your instance accordingly (about 1 GB RAM per concurrent user).

## License
MIT
