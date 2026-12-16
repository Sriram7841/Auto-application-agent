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
from ..models import Application, LLMKey, RunLog, User, UserConfig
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


def _key_out(k: LLMKey) -> dict:
    raw = decrypt(k.api_key_enc)
    cool = k.cooldown_until
    if cool is not None and cool.tzinfo is None:
        cool = cool.replace(tzinfo=timezone.utc)
    resting = bool(cool and cool > datetime.now(timezone.utc))
    return {"id": k.id, "label": k.label, "priority": k.priority, "provider_choice": k.provider_choice,
            "provider": k.provider, "provider_label": PROVIDERS.get(k.provider, {}).get("label", k.provider or "Unknown"),
            "hint": ("…" + raw[-4:]) if raw else "", "model": k.model, "resolved_model": k.resolved_model,
            "base_url": k.base_url, "enabled": k.enabled,
            "models": _models_view(k),
            "status": "cooldown" if resting else ("ok" if k.status == "cooldown" else k.status),
            "cooldown_until": iso(cool) if resting else None, "last_error": k.last_error,
            "tokens_today": k.tokens_today if k.usage_day == datetime.now(timezone.utc).date().isoformat() else 0,
            "tokens_total": k.tokens_total}


def _models_view(k: LLMKey) -> list[dict]:
    from ..services.llm_pool import _load, _models_of, _resting
    now = datetime.now(timezone.utc)
    cds = _load(k.model_cooldowns_json)
    return [{"name": m, "resting": _resting(cds, m, now), "until": cds.get(m) if _resting(cds, m, now) else None}
            for m in _models_of(k) if m]


async def _keys(db: AsyncSession, user_id: int) -> list[LLMKey]:
    cfg = await db.get(UserConfig, user_id)
    if cfg:
        await agent.ensure_keys(db, cfg)
    rows = await db.execute(select(LLMKey).where(LLMKey.user_id == user_id).order_by(LLMKey.priority, LLMKey.id))
    return list(rows.scalars())


def _settings_out(cfg: UserConfig, used: int, keys: list | None = None) -> dict:
    keys = keys or []
    first = keys[0] if keys else None
    key = decrypt(first.api_key_enc) if first else decrypt(cfg.api_key_enc)
    return {"keys": [_key_out(k) for k in keys], "key_count": len(keys),
        "provider": first.provider if first else cfg.provider,
        "provider_label": PROVIDERS.get(first.provider if first else cfg.provider, {}).get("label", ""),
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
    keys = await _keys(db, user.id)
    await db.commit()
    return _settings_out(cfg, await agent.tokens_used_today(db, user.id), keys)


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
    if key:  # legacy single-key field: add it as another key in the failover list
        await _add_key(db, user.id, key, cfg.provider_choice, cfg.model, cfg.base_url)
    await db.commit()
    keys = await _keys(db, user.id)
    await db.commit()
    return _settings_out(cfg, await agent.tokens_used_today(db, user.id), keys)


async def _resolve(k: LLMKey) -> bool:
    """Detect provider + a working model for one key. Stores a friendly error on the key."""
    choice = k.provider_choice or "auto"
    if choice != "custom":
        k.base_url = ""
    try:
        r = await resolve_key(decrypt(k.api_key_enc), "" if choice == "auto" else choice, k.model, k.base_url)
        k.provider, k.resolved_model, k.last_error = r["provider"], r["model"], ""
        k.models_json = json.dumps(r.get("models") or [r["model"]])
        k.status, k.cooldown_until, k.model_cooldowns_json = "untested", None, ""
        if r["base_url"]:
            k.base_url = r["base_url"]
        if not k.label or k.label.startswith("Key "):
            k.label = PROVIDERS[r["provider"]]["label"].split(" (")[0]
        return True
    except LLMError as e:
        k.status, k.last_error = "error", str(e)
        return False
    except Exception as e:
        k.status, k.last_error = "error", f"Could not reach the provider: {e}"[:300]
        return False


async def _test(k: LLMKey) -> dict:
    if not await _resolve(k):
        return {"ok": False, "error": k.last_error}
    try:
        eng = LLMEngine(decrypt(k.api_key_enc), k.provider, k.model or k.resolved_model, k.base_url, timeout=25)
        await eng.complete_json("You are a health check.", 'Return {"ok": true}', max_tokens=50)
        k.status, k.last_error, k.cooldown_until = "ok", "", None
        return {"ok": True, "provider_label": PROVIDERS[eng.provider]["label"], "model": eng.model}
    except Exception as e:
        from ..services.llm_pool import classify
        kind, cool = classify(e)
        k.last_error = str(e)[:400]
        if kind in ("rate_limit", "quota_daily", "billing", "server", "network") and cool:
            k.status, k.cooldown_until = "cooldown", datetime.now(timezone.utc) + cool
        else:
            k.status = "error"
        return {"ok": False, "error": str(e)}


async def _add_key(db, user_id: int, api_key: str, provider_choice: str = "auto", model: str = "",
                   base_url: str = "", label: str = "") -> LLMKey:
    keys = await _keys(db, user_id)
    raw = api_key.strip()
    for k in keys:  # same key pasted twice: update instead of duplicating
        if decrypt(k.api_key_enc) == raw:
            k.provider_choice, k.model, k.base_url = provider_choice or "auto", model or "", base_url or ""
            if await _resolve(k):
                k.status = "ok"
            return k
    if len(keys) >= 20:
        raise HTTPException(400, "Up to 20 keys per account")
    k = LLMKey(user_id=user_id, priority=(max([x.priority for x in keys]) + 1) if keys else 1,
               label=label or f"Key {len(keys) + 1}", provider_choice=provider_choice or "auto",
               api_key_enc=encrypt(raw), base_url=base_url or "", model=model or "")
    db.add(k)
    await db.flush()
    if await _resolve(k):  # fast: one model-list request validates the key and picks a model
        k.status = "ok"
    return k


class KeyIn(BaseModel):
    api_key: str
    provider_choice: str = "auto"
    model: str = ""
    base_url: str = ""
    label: str = ""


class KeyPatch(BaseModel):
    label: str | None = None
    model: str | None = None
    enabled: bool | None = None
    move: str | None = None  # "up" | "down"


async def _own_key(db, user: User, key_id: int) -> LLMKey:
    k = await db.get(LLMKey, key_id)
    if not k or k.user_id != user.id:
        raise HTTPException(404, "Key not found")
    return k


@router.get("/llm-keys")
async def list_keys(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    keys = await _keys(db, user.id)
    await db.commit()
    return [_key_out(k) for k in keys]


@router.post("/llm-keys")
async def add_key(body: KeyIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    if not body.api_key.strip():
        raise HTTPException(400, "Paste an API key")
    if body.provider_choice not in ("auto", *PROVIDERS.keys()):
        raise HTTPException(400, "Unknown provider")
    k = await _add_key(db, user.id, body.api_key, body.provider_choice, body.model.strip(),
                       body.base_url.strip() if body.provider_choice == "custom" else "", body.label.strip())
    await db.commit()
    return _key_out(k)


@router.patch("/llm-keys/{key_id}")
async def patch_key(key_id: int, body: KeyPatch, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    k = await _own_key(db, user, key_id)
    if body.label is not None:
        k.label = body.label.strip()[:80]
    if body.enabled is not None:
        k.enabled = body.enabled
    if body.model is not None and body.model.strip() != k.model:
        k.model = body.model.strip()
        if await _resolve(k):
            k.status = "ok"
    if body.move in ("up", "down"):
        keys = await _keys(db, user.id)
        i = [x.id for x in keys].index(k.id)
        j = i - 1 if body.move == "up" else i + 1
        if 0 <= j < len(keys):
            keys[i], keys[j] = keys[j], keys[i]
        for n, x in enumerate(keys, 1):
            x.priority = n
    await db.commit()
    return [_key_out(x) for x in await _keys(db, user.id)]


@router.post("/llm-keys/{key_id}/test")
async def test_key(key_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    k = await _own_key(db, user, key_id)
    res = await _test(k)
    await db.commit()
    return {**res, "key": _key_out(k)}


@router.delete("/llm-keys/{key_id}")
async def delete_key(key_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    k = await _own_key(db, user, key_id)
    await db.delete(k)
    cfg = await db.get(UserConfig, user.id)
    if cfg and cfg.api_key_enc and decrypt(cfg.api_key_enc) == decrypt(k.api_key_enc):
        cfg.api_key_enc = ""  # don't let the legacy field re-create it
    await db.commit()
    return [_key_out(x) for x in await _keys(db, user.id)]


@router.post("/settings/test-llm")
async def test_llm(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Tests every enabled key; succeeds if at least one works (the failover chain is usable)."""
    keys = [k for k in await _keys(db, user.id) if k.enabled]
    if not keys:
        raise HTTPException(400, "No API key saved")
    results = []
    for k in keys:
        r = await _test(k)
        results.append({"label": k.label, **r})
    await db.commit()
    working = [r for r in results if r["ok"]]
    if not working:
        raise HTTPException(400, "No key works: " + " | ".join(f"{r['label']}: {r.get('error', '')[:120]}" for r in results))
    return {"ok": True, "working": len(working), "total": len(results), "results": results,
            "provider_label": working[0]["provider_label"], "model": working[0]["model"]}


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
    auto = bool(await _keys(db, user.id)) and not agent.sync_running(user.id)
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
    for model in (Application, RunLog, LLMKey):
        rows = await db.execute(select(model).where(model.user_id == user.id))
        for r in rows.scalars():
            await db.delete(r)
    cfg = await db.get(UserConfig, user.id)
    if cfg:
        await db.delete(cfg)
    await db.delete(user)
    await db.commit()
    return {"ok": True}
