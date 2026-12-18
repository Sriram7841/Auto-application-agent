"""Orchestrates profile sync and the daily autonomous run for each user."""
import asyncio
import json
import logging
import os
import tempfile
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from playwright.async_api import async_playwright
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..config import IST, get_settings
from ..db import SessionLocal
from ..models import Application, DailyUsage, LLMKey, RunLog, User, UserConfig
from ..security import decrypt, decrypt_json
from ..workers import linkedin_worker, naukri_worker
from ..workers.base import CheckpointError, LazyPage, launch_args, new_context
from ..workers.common import RunContext
from .llm_engine import MERGE_SYSTEM, PROFILE_SYSTEM, BudgetExceeded
from .llm_pool import AllKeysExhausted, LLMPool, build_pool

log = logging.getLogger("autoapply")
RUNNING: set[int] = set()
_SEM: asyncio.Semaphore | None = None


def _sem() -> asyncio.Semaphore:
    global _SEM
    if _SEM is None:
        _SEM = asyncio.Semaphore(get_settings().max_concurrent_users)
    return _SEM
PLATFORMS = {"linkedin": linkedin_worker, "naukri": naukri_worker}


def tz_of(cfg: UserConfig | None) -> ZoneInfo:
    try:
        return ZoneInfo((cfg.timezone if cfg else "") or get_settings().default_timezone)
    except Exception:
        return IST


def parse_hhmm(v: str) -> tuple[int, int]:
    h, m = (v or "07:00").split(":")
    return int(h), int(m)


def window_for(cfg: UserConfig, now: datetime | None = None) -> tuple[datetime, datetime]:
    """Today's run window (start, deadline) in the user's own time zone."""
    tz = tz_of(cfg)
    now = (now or datetime.now(tz)).astimezone(tz)
    h, m = parse_hhmm(cfg.run_start)
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return start, start + timedelta(minutes=cfg.run_minutes or 60)


def next_run(cfg: UserConfig) -> datetime:
    start, end = window_for(cfg)
    now = datetime.now(tz_of(cfg))
    if now >= end - timedelta(minutes=5) or cfg.last_run_local_date == start.date().isoformat():
        start = start + timedelta(days=1)
    return start


async def _user_day(db, user_id: int):
    cfg = await db.get(UserConfig, user_id)
    return datetime.now(tz_of(cfg)).date()


async def tokens_used_today(db, user_id: int) -> int:
    row = await db.get(DailyUsage, (user_id, await _user_day(db, user_id)))
    return row.tokens if row else 0


async def add_tokens(user_id: int, n: int):
    if not n:
        return
    async with SessionLocal() as db:
        day = await _user_day(db, user_id)
        row = await db.get(DailyUsage, (user_id, day))
        if row:
            row.tokens += n
        else:
            db.add(DailyUsage(user_id=user_id, day=day, tokens=n))
        await db.commit()


async def ensure_keys(db, cfg: UserConfig):
    """Move a key saved with the old single-key settings into the multi-key table (once)."""
    from sqlalchemy import func

    n = (await db.execute(select(func.count()).select_from(LLMKey).where(LLMKey.user_id == cfg.user_id))).scalar()
    if n == 0 and cfg.api_key_enc:
        db.add(LLMKey(user_id=cfg.user_id, priority=1, label="Key 1", provider_choice=cfg.provider_choice or "auto",
                      provider=cfg.provider, api_key_enc=cfg.api_key_enc, base_url=cfg.base_url, model=cfg.model,
                      resolved_model=cfg.resolved_model, status="untested"))
        await db.flush()


async def make_llm(db, cfg: UserConfig, log_fn=None) -> LLMPool:
    await ensure_keys(db, cfg)
    remaining = None  # 0 / empty budget = no limit
    if cfg.daily_token_budget and cfg.daily_token_budget > 0:
        used = await tokens_used_today(db, cfg.user_id)
        remaining = cfg.daily_token_budget - used
        if remaining <= 0:
            raise BudgetExceeded(f"Daily token budget reached ({used:,} of {cfg.daily_token_budget:,} tokens used today). "
                                 "Raise it or set 0 for no limit in AI & Preferences.")
    await db.commit()
    return await build_pool(db, cfg.user_id, remaining, log_fn)


def _launch_args():
    return launch_args()


SYNC_STATUS: dict[int, dict] = {}


def _set_sync(user_id: int, **kw):
    st = SYNC_STATUS.setdefault(user_id, {})
    st.update(kw, updated_at=datetime.now(timezone.utc).isoformat())


def sync_running(user_id: int) -> bool:
    return SYNC_STATUS.get(user_id, {}).get("state") == "running"


async def sync_profile(user_id: int) -> dict:
    """Two fast phases so the user sees a profile quickly:
    1) resume only -> profile saved in ~10-30 s;  2) LinkedIn/Naukri pages (headless browser) -> merged in."""
    _set_sync(user_id, state="running", step="Reading your resume with AI", notes=[], error=None)
    llm = None
    try:
        async with SessionLocal() as db:
            cfg = await db.get(UserConfig, user_id)
            if not cfg:
                raise ValueError("Save your settings first")
            llm = await make_llm(db, cfg)
            resume_text = (cfg.resume_text or "")[:12000]
            sessions = []
            for plat, url, enc in (("linkedin", cfg.linkedin_url, cfg.linkedin_cookies_enc),
                                   ("naukri", cfg.naukri_url, cfg.naukri_cookies_enc)):
                cookies = decrypt_json(enc, [])
                if cookies and (plat != "linkedin" or url):
                    sessions.append((plat, url, cookies))
            existing = cfg.candidate_profile
        if not resume_text and not sessions and not existing:
            raise ValueError("Upload a resume or connect LinkedIn/Naukri first")

        profile = json.loads(existing) if existing else None
        if resume_text:
            profile = await llm.complete_json(PROFILE_SYSTEM, "RESUME:\n" + resume_text, max_tokens=3000)
            await _save_profile(user_id, profile)
            _set_sync(user_id, step="Resume done. Profile saved", has_profile=True)

        notes = []
        if sessions:
            pages = []
            _set_sync(user_id, step="Opening LinkedIn/Naukri profile pages")
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(**_launch_args())
                try:
                    for plat, url, cookies in sessions:
                        _set_sync(user_id, step=f"Reading your {plat.title()} profile")
                        ctx = await new_context(browser, cookies)
                        page = await ctx.new_page()
                        try:
                            txt = await asyncio.wait_for(PLATFORMS[plat].scrape_profile_text(page, url), timeout=75)
                            pages.append(f"{plat.upper()} PROFILE PAGE TEXT:\n{txt[:8000]}")
                            await _set_session(user_id, plat, "ok")
                        except Exception as e:
                            msg = "timed out" if isinstance(e, asyncio.TimeoutError) else str(e)[:150]
                            notes.append(f"{plat}: {msg}")
                            await _set_session(user_id, plat, "expired" if isinstance(e, CheckpointError) else "error")
                        finally:
                            await ctx.close()
                finally:
                    await browser.close()
            if pages:
                _set_sync(user_id, step="Merging profile pages with AI")
                if profile:
                    profile = await llm.complete_json(
                        MERGE_SYSTEM, "CURRENT PROFILE JSON:\n" + json.dumps(profile, ensure_ascii=False)
                        + "\n\n" + "\n\n".join(pages), max_tokens=3000)
                else:
                    profile = await llm.complete_json(PROFILE_SYSTEM, "\n\n".join(pages), max_tokens=3000)
                await _save_profile(user_id, profile)
        if profile is None:
            raise ValueError("Could not read any profile source: " + "; ".join(notes))
        _set_sync(user_id, state="done", step="Profile ready", notes=notes, has_profile=True)
        return {"profile": profile, "notes": notes, "tokens": llm.tokens_used}
    except Exception as e:
        _set_sync(user_id, state="error", error=str(e)[:400])
        raise
    finally:
        if llm:
            await add_tokens(user_id, llm.tokens_used)
            await llm.flush()


async def _save_profile(user_id: int, profile: dict):
    async with SessionLocal() as db:
        cfg = await db.get(UserConfig, user_id)
        cfg.candidate_profile = json.dumps(profile, indent=2, ensure_ascii=False)
        cfg.profile_synced_at = datetime.now(timezone.utc)
        await db.commit()


async def run_for_user(user_id: int, deadline: datetime, trigger: str = "scheduled"):
    if user_id in RUNNING:
        return
    RUNNING.add(user_id)
    lines: list[str] = []
    resume_file = None
    async with SessionLocal() as db:
        run = RunLog(user_id=user_id, trigger=trigger)
        db.add(run)
        await db.commit()
        run_id = run.id

    user_tz = deadline.tzinfo or IST

    def logline(msg: str):
        stamp = datetime.now(user_tz).strftime("%H:%M:%S")
        lines.append(f"[{stamp}] {msg}")
        log.info("user %s: %s", user_id, msg)

    async def _flush_loop():  # save the log every few seconds so it is visible live and survives crashes
        saved = -1
        while True:
            await asyncio.sleep(4)
            if len(lines) != saved:
                saved = len(lines)
                try:
                    async with SessionLocal() as db2:
                        r = await db2.get(RunLog, run_id)
                        r.log = "\n".join(lines)[-20000:]
                        await db2.commit()
                except Exception:
                    pass

    flusher = asyncio.create_task(_flush_loop())
    logline("Run started" + (" (manual test)" if trigger == "manual" else ""))

    status, applied, tokens = "done", 0, 0
    llm = None
    try:
        async with SessionLocal() as db:
            cfg = await db.get(UserConfig, user_id)
            if not cfg:
                raise ValueError("No settings saved")
            llm = await make_llm(db, cfg, logline)
            profile_json = cfg.candidate_profile
            try:  # compact JSON = fewer tokens per request (matters on free tiers)
                profile_json = json.dumps(json.loads(profile_json), ensure_ascii=False, separators=(",", ":"))
            except ValueError:
                pass
            if not profile_json:
                raise ValueError("No candidate profile yet - run 'Sync profile' first")
            if cfg.resume_bytes:
                fd, resume_file = tempfile.mkstemp(suffix="_" + (cfg.resume_filename or "resume.pdf"))
                with os.fdopen(fd, "wb") as f:
                    f.write(cfg.resume_bytes)
            plats = []
            if cfg.use_linkedin and cfg.linkedin_cookies_enc:
                plats.append(("linkedin", decrypt_json(cfg.linkedin_cookies_enc, [])))
            if cfg.use_naukri and cfg.naukri_cookies_enc:
                plats.append(("naukri", decrypt_json(cfg.naukri_cookies_enc, [])))
            if not plats:
                raise ValueError("Connect at least one platform session (LinkedIn or Naukri)")
            base = dict(
                llm=llm, profile_json=profile_json, extra_facts=cfg.extra_facts,
                roles=[r.strip() for r in cfg.target_roles.split(",") if r.strip()],
                locations=[l.strip() for l in cfg.locations.split(",") if l.strip()],
                min_score=cfg.min_score, max_apply=cfg.max_per_platform, auto_submit=cfg.auto_submit,
                resume_path=resume_file, deadline=deadline, log=logline,
            )

        async def seen(platform, job_id):
            async with SessionLocal() as s:
                r = await s.execute(select(Application.id).where(
                    Application.user_id == user_id, Application.platform == platform, Application.job_id == job_id,
                    Application.status != "failed"))  # failed attempts are retried on later runs
                return r.first() is not None

        async def record(platform, job_id, title, company, url, score, reasoning, st, detail):
            async with SessionLocal() as s:
                old = (await s.execute(select(Application).where(
                    Application.user_id == user_id, Application.platform == platform,
                    Application.job_id == job_id))).scalar_one_or_none()
                if old:  # retry of an earlier failed attempt: update it
                    old.title, old.company, old.url = title[:500] or old.title, company[:300] or old.company, url
                    old.match_score, old.reasoning, old.status, old.detail = score, reasoning, st, detail
                    old.created_at = datetime.now(timezone.utc)
                else:
                    s.add(Application(user_id=user_id, platform=platform, job_id=job_id, title=title[:500],
                                      company=company[:300], url=url, match_score=score, reasoning=reasoning,
                                      status=st, detail=detail))
                try:
                    await s.commit()
                except IntegrityError:
                    await s.rollback()

        async with async_playwright() as pw:
            for plat, cookies in plats:
                if datetime.now(IST) >= deadline:
                    break
                rc = RunContext(seen=seen, record=record, **base)
                pages = LazyPage(pw, cookies)  # Chromium starts only when needed
                try:
                    await PLATFORMS[plat].run(pages, rc)
                    await _set_session(user_id, plat, "ok")
                except CheckpointError as e:
                    logline(f"STOPPED {plat}: {e}")
                    await _set_session(user_id, plat, "expired")
                    status = "needs_attention"
                except AllKeysExhausted as e:
                    logline(f"STOPPED: {e} Remaining jobs will be checked on the next run.")
                    status = "ai_unavailable"
                    break
                finally:
                    applied += rc.applied
                    await pages.close()
        if datetime.now(IST) >= deadline:
            logline("Deadline reached - run stopped")
    except BudgetExceeded as e:
        status = "budget_reached"
        logline(str(e))
    except asyncio.CancelledError:
        status = "killed_at_deadline"
        logline("Killed at deadline")
    except Exception as e:
        status = "error"
        logline(f"Error: {e}")
    finally:
        tokens = llm.tokens_used if llm else 0
        await add_tokens(user_id, tokens)
        if llm:
            await llm.flush()
        logline(f"Finished: {status}, {applied} applied, {tokens:,} AI tokens")
        async with SessionLocal() as db:
            run = await db.get(RunLog, run_id)
            run.finished_at = datetime.now(timezone.utc)
            run.status = status
            run.applied_count = applied
            run.tokens_used = tokens
            run.log = "\n".join(lines)[-20000:]
            await db.commit()
        if resume_file and os.path.exists(resume_file):
            os.remove(resume_file)
        flusher.cancel()
        RUNNING.discard(user_id)


async def _set_session(user_id: int, plat: str, st: str):
    async with SessionLocal() as db:
        cfg = await db.get(UserConfig, user_id)
        setattr(cfg, f"{plat}_session_status", st)
        await db.commit()


async def run_with_deadline(user_ids: list[int], deadline: datetime, trigger: str):
    """Runs users under a global concurrency limit with a hard kill-switch at the deadline."""

    async def one(uid):
        async with _sem():
            if datetime.now(timezone.utc) < deadline:
                await run_for_user(uid, deadline, trigger)

    seconds = (deadline - datetime.now(timezone.utc)).total_seconds()
    if seconds <= 0:
        return
    try:
        await asyncio.wait_for(asyncio.gather(*(one(u) for u in user_ids)), timeout=seconds + 30)
    except asyncio.TimeoutError:
        log.warning("Kill-switch fired at deadline for users %s", user_ids)


_BG: set[asyncio.Task] = set()


async def scheduler_tick() -> list[int]:
    """Called every minute (and by /api/cron/tick). Starts each user whose own local window is open
    and who has not run yet today in their time zone."""
    started = []
    async with SessionLocal() as db:
        rows = await db.execute(select(UserConfig).where(UserConfig.agent_enabled.is_(True)))
        for cfg in rows.scalars():
            if cfg.user_id in RUNNING:
                continue
            start, deadline = window_for(cfg)
            now = datetime.now(tz_of(cfg))
            today = start.date().isoformat()
            if start <= now < deadline - timedelta(minutes=5) and cfg.last_run_local_date != today:
                cfg.last_run_local_date = today
                started.append((cfg.user_id, deadline))
        await db.commit()
    for uid, deadline in started:
        t = asyncio.create_task(run_with_deadline([uid], deadline, "scheduled"))
        _BG.add(t)
        t.add_done_callback(_BG.discard)
        log.info("Scheduled run started for user %s (deadline %s)", uid, deadline.isoformat())
    return [u for u, _ in started]


async def weekly_profile_sync():
    async with SessionLocal() as db:
        rows = await db.execute(select(UserConfig.user_id).where(UserConfig.agent_enabled.is_(True)))
        ids = [r[0] for r in rows]
    for uid in ids:
        try:
            await sync_profile(uid)
        except Exception as e:
            log.warning("weekly sync failed for %s: %s", uid, e)


def manual_deadline(cfg: UserConfig | None = None) -> datetime:
    return datetime.now(tz_of(cfg)) + timedelta(minutes=get_settings().run_now_minutes)


async def mark_interrupted_runs():
    """At startup: runs left 'running' were cut off by a restart (usually out of memory)."""
    from sqlalchemy import update
    async with SessionLocal() as db:
        await db.execute(update(RunLog).where(RunLog.status == "running").values(
            status="interrupted", finished_at=datetime.now(timezone.utc),
            log=RunLog.log + "\n[server restarted - run interrupted, possibly out of memory]"))
        await db.commit()
