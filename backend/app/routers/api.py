import asyncio
import io
import json
import re
from zoneinfo import available_timezones
from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from google.auth.transport import requests as grequests
from google.oauth2 import id_token
from pydantic import BaseModel
from pypdf import PdfReader
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import IST, get_settings
from datetime import timezone


def iso(d):
    if d is None:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.isoformat()

from ..db import get_db
from ..models import Application, RunLog, User, UserConfig
from ..security import create_token, current_user, decrypt, encrypt, encrypt_json
from ..services import agent
from ..services.llm_engine import PROVIDERS, LLMEngine, LLMError, resolve_key
from ..workers.base import parse_cookies

router = APIRouter(prefix="/api")
_bg: set[asyncio.Task] = set()


def _spawn(coro):
    t = asyncio.create_task(coro)
    _bg.add(t)
    t.add_done_callback(_bg.discard)


async def _cfg(db: AsyncSession, user: User) -> UserConfig:
    cfg = await db.get(UserConfig, user.id)
    if not cfg:
        cfg = UserConfig(user_id=user.id)
        db.add(cfg)
        await db.flush()
    return cfg


@router.get("/health")
async def health():
    return {"ok": True, "time_ist": datetime.now(IST).isoformat()}


@router.api_route("/cron/tick", methods=["GET", "POST"])
async def cron_tick():
    """Keep-alive + catch-up trigger for hosts that sleep (e.g. Render free tier). Safe to call publicly:
    it only starts users whose own run window is open, once per local day."""
    started = await agent.scheduler_tick()
    return {"ok": True, "started_users": len(started), "running_users": len(agent.RUNNING)}


@router.get("/public-config")
async def public_config():
    s = get_settings()
    return {"google_client_id": s.google_client_id,
            "provider_options": {"auto": "Auto-detect from key", **{k: v["label"] for k, v in PROVIDERS.items()}},
            "default_timezone": s.default_timezone, "default_run_start": s.default_run_start,
            "default_run_minutes": s.default_run_minutes,
            }


class GoogleLogin(BaseModel):
    credential: str


@router.post("/auth/google")
async def google_login(body: GoogleLogin, db: AsyncSession = Depends(get_db)):
    cid = get_settings().google_client_id
    if not cid:
        raise HTTPException(500, "GOOGLE_CLIENT_ID is not configured on the server")
    try:
        info = await asyncio.to_thread(id_token.verify_oauth2_token, body.credential, grequests.Request(), cid)
    except ValueError as e:
        raise HTTPException(401, f"Invalid Google token: {e}")
    except Exception as e:
        raise HTTPException(502, f"Could not verify with Google: {e}")
    if not info.get("email_verified", False):
        raise HTTPException(401, "Google email not verified")
    res = await db.execute(select(User).where(User.google_sub == info["sub"]))
    user = res.scalar_one_or_none()
    if not user:
        user = User(google_sub=info["sub"], email=info["email"])
        db.add(user)
    user.name = info.get("name", "")
    user.picture = info.get("picture", "")
    await db.commit()
    return {"token": create_token(user.id), "user": {"email": user.email, "name": user.name, "picture": user.picture}}


@router.get("/me")
async def me(user: User = Depends(current_user)):
    return {"email": user.email, "name": user.name, "picture": user.picture}


def _settings_out(cfg: UserConfig, used: int) -> dict:
    key = decrypt(cfg.api_key_enc)
    return {
        "provider": cfg.provider, "provider_label": PROVIDERS.get(cfg.provider, {}).get("label", ""),
        "provider_choice": cfg.provider_choice or "auto", "resolved_model": cfg.resolved_model,
        "key_status": cfg.key_status,
        "has_api_key": bool(key), "api_key_hint": ("…" + key[-4:]) if key else "",
        "base_url": cfg.base_url, "model": cfg.model,
        "default_model": cfg.resolved_model or PROVIDERS.get(cfg.provider, {}).get("fallback", ""),
        "daily_token_budget": cfg.daily_token_budget, "tokens_used_today": used,
        "linkedin_url": cfg.linkedin_url, "naukri_url": cfg.naukri_url,
        "target_roles": cfg.target_roles, "locations": cfg.locations,
        "min_score": cfg.min_score, "max_per_platform": cfg.max_per_platform,
        "agent_enabled": cfg.agent_enabled, "auto_submit": cfg.auto_submit,
        "use_linkedin": cfg.use_linkedin, "use_naukri": cfg.use_naukri,
        "linkedin_connected": bool(cfg.linkedin_cookies_enc), "naukri_connected": bool(cfg.naukri_cookies_enc),
        "linkedin_session_status": cfg.linkedin_session_status, "naukri_session_status": cfg.naukri_session_status,
        "resume_filename": cfg.resume_filename, "extra_facts": cfg.extra_facts,
        "has_profile": bool(cfg.candidate_profile),
        "timezone": cfg.timezone, "run_start": cfg.run_start, "run_minutes": cfg.run_minutes,
        "schedule_configured": cfg.schedule_configured,
        "next_run": iso(agent.next_run(cfg)) if cfg.agent_enabled else None,
        "profile_synced_at": iso(cfg.profile_synced_at),
    }


@router.get("/settings")
async def get_settings_ep(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    cfg = await _cfg(db, user)
    await db.commit()
    return _settings_out(cfg, await agent.tokens_used_today(db, user.id))


class SettingsIn(BaseModel):
    api_key: str | None = None  # only sent when changed
    provider_choice: str | None = None
    base_url: str | None = None
    model: str | None = None
    daily_token_budget: int | None = None
    linkedin_url: str | None = None
    naukri_url: str | None = None
    target_roles: str | None = None
    locations: str | None = None
    min_score: int | None = None
    max_per_platform: int | None = None
    agent_enabled: bool | None = None
    auto_submit: bool | None = None
    use_linkedin: bool | None = None
    use_naukri: bool | None = None
    extra_facts: str | None = None
    timezone: str | None = None
    run_start: str | None = None
    run_minutes: int | None = None


@router.put("/settings")
async def put_settings(body: SettingsIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    cfg = await _cfg(db, user)
    data = body.model_dump(exclude_none=True)
    key = data.pop("api_key", None)
    if "timezone" in data:
        if data["timezone"] not in available_timezones():
            raise HTTPException(400, f"Unknown time zone: {data['timezone']}")
        cfg.schedule_configured = True
    if "run_start" in data:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", data["run_start"]):
            raise HTTPException(400, "Start time must be HH:MM (24-hour)")
    if "run_minutes" in data:
        data["run_minutes"] = max(15, min(240, int(data["run_minutes"])))
    if data.get("timezone", cfg.timezone) != cfg.timezone or data.get("run_start", cfg.run_start) != cfg.run_start:
        cfg.last_run_local_date = ""  # schedule moved: allow a run in the new window today
    for k, v in data.items():
        if isinstance(v, str):
            v = v.strip()
        setattr(cfg, k, v)
    cfg.min_score = max(0, min(100, cfg.min_score))
    cfg.max_per_platform = max(0, min(100, cfg.max_per_platform))
    if cfg.provider_choice not in ("auto", *PROVIDERS.keys()):
        cfg.provider_choice = "auto"
    if cfg.provider_choice != "custom":
        cfg.base_url = ""  # a stray Base URL must never hijack a normal key
    if cfg.daily_token_budget is None or cfg.daily_token_budget < 0:
        cfg.daily_token_budget = 0
    llm_changed = bool(key) or any(k in data for k in ("provider_choice", "base_url", "model"))
    if key:
        cfg.api_key_enc = encrypt(key.strip())
    if llm_changed and cfg.api_key_enc:
        await _resolve_llm(cfg)
    await db.commit()
    return _settings_out(cfg, await agent.tokens_used_today(db, user.id))


async def _resolve_llm(cfg: UserConfig) -> bool:
    """Detect provider + pick a working model for the saved key. Stores a friendly error in key_status."""
    choice = cfg.provider_choice or "auto"
    try:
        if choice != "custom":
            cfg.base_url = ""
        r = await resolve_key(decrypt(cfg.api_key_enc), "" if choice == "auto" else choice, cfg.model, cfg.base_url)
        cfg.provider, cfg.resolved_model, cfg.key_status = r["provider"], r["model"], ""
        if r["base_url"]:
            cfg.base_url = r["base_url"]
        return True
    except LLMError as e:
        cfg.key_status = str(e)
        return False
    except Exception as e:  # network trouble etc.
        cfg.key_status = f"Could not reach the provider: {e}"[:300]
        return False


@router.post("/settings/test-llm")
async def test_llm(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    cfg = await _cfg(db, user)
    key = decrypt(cfg.api_key_enc)
    if not key:
        raise HTTPException(400, "No API key saved")
    ok = await _resolve_llm(cfg)
    await db.commit()
    if not ok:
        raise HTTPException(400, cfg.key_status)
    try:
        llm = LLMEngine(key, cfg.provider, cfg.model or cfg.resolved_model, cfg.base_url)
        out = await llm.complete_json("You are a health check.", 'Return {"ok": true}', max_tokens=50)
        await agent.add_tokens(user.id, llm.tokens_used)
        cfg.key_status = ""
        await db.commit()
        return {"ok": True, "provider": llm.provider, "provider_label": PROVIDERS[llm.provider]["label"],
                "model": llm.model, "response": out}
    except Exception as e:
        cfg.key_status = str(e)[:400]
        await db.commit()
        raise HTTPException(400, str(e))


class SessionIn(BaseModel):
    cookies: str


@router.post("/sessions/{platform}")
async def set_session(platform: str, body: SessionIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    if platform not in ("linkedin", "naukri"):
        raise HTTPException(404)
    try:
        cookies = parse_cookies(platform, body.cookies)
    except (ValueError, json.JSONDecodeError) as e:
        raise HTTPException(400, f"Could not read cookies: {e}")
    cfg = await _cfg(db, user)
    setattr(cfg, f"{platform}_cookies_enc", encrypt_json(cookies))
    setattr(cfg, f"{platform}_session_status", "saved")
    await db.commit()
    return {"ok": True, "cookie_count": len(cookies)}


@router.delete("/sessions/{platform}")
async def del_session(platform: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    cfg = await _cfg(db, user)
    setattr(cfg, f"{platform}_cookies_enc", "")
    setattr(cfg, f"{platform}_session_status", "")
    await db.commit()
    return {"ok": True}


@router.post("/resume")
async def upload_resume(file: UploadFile = File(...), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    data = await file.read()
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(400, "Resume must be under 5 MB")
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "Please upload a PDF")
    try:
        text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
    except Exception as e:
        raise HTTPException(400, f"Could not read PDF: {e}")
    cfg = await _cfg(db, user)
    cfg.resume_bytes, cfg.resume_filename, cfg.resume_text = data, file.filename or "resume.pdf", text
    await db.commit()
    auto = bool(cfg.api_key_enc) and not cfg.key_status and not agent.sync_running(user.id)
    if auto:  # build the profile straight away in the background
        agent._set_sync(user.id, state="running", step="Starting", error=None, notes=[])
        _spawn(_sync_bg(user.id))
    if len(text.strip()) < 200:
        return {"ok": True, "chars": len(text), "sync_started": auto,
                "warning": "Very little text could be read from this PDF (scanned image?). Use a text-based PDF for best results."}
    return {"ok": True, "chars": len(text), "sync_started": auto}


async def _sync_bg(user_id: int):
    try:
        await agent.sync_profile(user_id)
    except Exception:
        pass  # error is kept in SYNC_STATUS for the UI


@router.get("/resume/preview")
async def resume_preview(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    cfg = await _cfg(db, user)
    text = (cfg.resume_text or "").strip()
    return {"filename": cfg.resume_filename, "chars": len(text), "text": text[:4000]}


@router.post("/profile/sync")
async def profile_sync(user: User = Depends(current_user)):
    """Starts the sync in the background and returns immediately; poll /profile/sync-status."""
    if agent.sync_running(user.id):
        return {"started": False, "status": agent.SYNC_STATUS.get(user.id)}
    agent._set_sync(user.id, state="running", step="Starting", error=None, notes=[])
    _spawn(_sync_bg(user.id))
    return {"started": True, "status": agent.SYNC_STATUS.get(user.id)}


@router.get("/profile/sync-status")
async def profile_sync_status(user: User = Depends(current_user)):
    return agent.SYNC_STATUS.get(user.id, {"state": "idle"})


@router.get("/profile")
async def get_profile(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    cfg = await _cfg(db, user)
    return {"profile": json.loads(cfg.candidate_profile) if cfg.candidate_profile else None}


class ProfileIn(BaseModel):
    profile: dict


@router.put("/profile")
async def put_profile(body: ProfileIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    cfg = await _cfg(db, user)
    cfg.candidate_profile = json.dumps(body.profile, indent=2, ensure_ascii=False)
    await db.commit()
    return {"ok": True}


@router.post("/agent/run-now")
async def run_now(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    if user.id in agent.RUNNING:
        raise HTTPException(409, "A run is already in progress")
    deadline = agent.manual_deadline(await db.get(UserConfig, user.id))
    _spawn(agent.run_with_deadline([user.id], deadline, "manual"))
    return {"ok": True, "deadline": deadline.isoformat()}


@router.get("/agent/status")
async def agent_status(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    q = await db.execute(select(Application.status, func.count()).where(Application.user_id == user.id).group_by(Application.status))
    return {"running": user.id in agent.RUNNING, "counts": {k: v for k, v in q.all()}}


@router.get("/applications")
async def applications(limit: int = 200, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    q = await db.execute(select(Application).where(Application.user_id == user.id).order_by(desc(Application.created_at)).limit(min(limit, 1000)))
    return [{"id": a.id, "platform": a.platform, "job_id": a.job_id, "title": a.title, "company": a.company,
             "url": a.url, "match_score": a.match_score, "reasoning": a.reasoning, "status": a.status,
             "detail": a.detail, "created_at": iso(a.created_at)} for a in q.scalars()]


@router.get("/runs")
async def runs(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    q = await db.execute(select(RunLog).where(RunLog.user_id == user.id).order_by(desc(RunLog.started_at)).limit(30))
    return [{"id": r.id, "trigger": r.trigger, "started_at": iso(r.started_at),
             "finished_at": iso(r.finished_at), "status": r.status,
             "applied_count": r.applied_count, "tokens_used": r.tokens_used, "log": r.log} for r in q.scalars()]


@router.delete("/account")
async def delete_account(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    for model in (Application, RunLog):
        rows = await db.execute(select(model).where(model.user_id == user.id))
        for r in rows.scalars():
            await db.delete(r)
    cfg = await db.get(UserConfig, user.id)
    if cfg:
        await db.delete(cfg)
    await db.delete(user)
    await db.commit()
    return {"ok": True}
