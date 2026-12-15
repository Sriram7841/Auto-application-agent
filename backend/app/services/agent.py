"""Orchestrates profile sync and the daily autonomous run for each user."""
import asyncio
import json
import logging
import os
import tempfile
from datetime import datetime, timedelta, timezone

from playwright.async_api import async_playwright
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..config import IST, get_settings
from ..db import SessionLocal
from ..models import Application, DailyUsage, RunLog, User, UserConfig
from ..security import decrypt, decrypt_json
from ..workers import linkedin_worker, naukri_worker
from ..workers.base import CheckpointError, new_context
from ..workers.common import RunContext
from .llm_engine import PROFILE_SYSTEM, BudgetExceeded, LLMEngine

log = logging.getLogger("autoapply")
RUNNING: set[int] = set()
PLATFORMS = {"linkedin": linkedin_worker, "naukri": naukri_worker}


def today_ist():
    return datetime.now(IST).date()


async def tokens_used_today(db, user_id: int) -> int:
    row = await db.get(DailyUsage, (user_id, today_ist()))
    return row.tokens if row else 0


async def add_tokens(user_id: int, n: int):
    if not n:
        return
    async with SessionLocal() as db:
        row = await db.get(DailyUsage, (user_id, today_ist()))
        if row:
            row.tokens += n
        else:
            db.add(DailyUsage(user_id=user_id, day=today_ist(), tokens=n))
        await db.commit()


async def make_llm(db, cfg: UserConfig) -> LLMEngine:
    key = decrypt(cfg.api_key_enc)
    if not key:
        raise ValueError("Add your LLM API key in Settings first")
    remaining = max(0, cfg.daily_token_budget - await tokens_used_today(db, cfg.user_id))
    if remaining <= 0:
        raise BudgetExceeded("Daily token budget already used")
    return LLMEngine(key, cfg.provider, cfg.model, cfg.base_url, budget_remaining=remaining)


def _launch_args():
    return {"headless": get_settings().headless, "args": ["--no-sandbox", "--disable-dev-shm-usage"]}


async def sync_profile(user_id: int) -> dict:
    """Build CandidateProfile JSON from resume + LinkedIn + Naukri profile text."""
    async with SessionLocal() as db:
        cfg = await db.get(UserConfig, user_id)
        if not cfg:
            raise ValueError("Save your settings first")
        llm = await make_llm(db, cfg)
        sources = []
        if cfg.resume_text:
            sources.append("RESUME:\n" + cfg.resume_text[:15000])
        notes = []
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**_launch_args())
            try:
                for plat, url, enc in (("linkedin", cfg.linkedin_url, cfg.linkedin_cookies_enc),
                                       ("naukri", cfg.naukri_url, cfg.naukri_cookies_enc)):
                    cookies = decrypt_json(enc, [])
                    if not cookies or (plat == "linkedin" and not url):
                        continue
                    ctx = await new_context(browser, cookies)
                    page = await ctx.new_page()
                    try:
                        txt = await PLATFORMS[plat].scrape_profile_text(page, url)
                        sources.append(f"{plat.upper()} PROFILE PAGE TEXT:\n{txt}")
                        setattr(cfg, f"{plat}_session_status", "ok")
                    except Exception as e:
                        notes.append(f"{plat}: {str(e)[:150]}")
                        setattr(cfg, f"{plat}_session_status", "expired" if isinstance(e, CheckpointError) else "error")
                    finally:
                        await ctx.close()
            finally:
                await browser.close()
        if not sources:
            raise ValueError("Upload a resume or connect LinkedIn/Naukri first")
        profile = await llm.complete_json(PROFILE_SYSTEM, "\n\n".join(sources), max_tokens=4000)
        cfg.candidate_profile = json.dumps(profile, indent=2, ensure_ascii=False)
        cfg.profile_synced_at = datetime.now(timezone.utc)
        await db.commit()
        await add_tokens(user_id, llm.tokens_used)
        return {"profile": profile, "notes": notes, "tokens": llm.tokens_used}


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

    def logline(msg: str):
        stamp = datetime.now(IST).strftime("%H:%M:%S")
        lines.append(f"[{stamp}] {msg}")
        log.info("user %s: %s", user_id, msg)

    status, applied, tokens = "done", 0, 0
    llm = None
    try:
        async with SessionLocal() as db:
            cfg = await db.get(UserConfig, user_id)
            if not cfg:
                raise ValueError("No settings saved")
            llm = await make_llm(db, cfg)
            profile_json = cfg.candidate_profile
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
                    Application.user_id == user_id, Application.platform == platform, Application.job_id == job_id))
                return r.first() is not None

        async def record(platform, job_id, title, company, url, score, reasoning, st, detail):
            async with SessionLocal() as s:
                s.add(Application(user_id=user_id, platform=platform, job_id=job_id, title=title[:500],
                                  company=company[:300], url=url, match_score=score, reasoning=reasoning,
                                  status=st, detail=detail))
                try:
                    await s.commit()
                except IntegrityError:
                    await s.rollback()

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**_launch_args())
            try:
                for plat, cookies in plats:
                    if datetime.now(IST) >= deadline:
                        break
                    rc = RunContext(seen=seen, record=record, **base)
                    bctx = await new_context(browser, cookies)
                    page = await bctx.new_page()
                    try:
                        await PLATFORMS[plat].run(page, rc)
                        await _set_session(user_id, plat, "ok")
                    except CheckpointError as e:
                        logline(f"STOPPED {plat}: {e}")
                        await _set_session(user_id, plat, "expired")
                        status = "needs_attention"
                    finally:
                        applied += rc.applied
                        await bctx.close()
            finally:
                await browser.close()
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
        RUNNING.discard(user_id)


async def _set_session(user_id: int, plat: str, st: str):
    async with SessionLocal() as db:
        cfg = await db.get(UserConfig, user_id)
        setattr(cfg, f"{plat}_session_status", st)
        await db.commit()


def todays_deadline() -> datetime:
    s = get_settings()
    now = datetime.now(IST)
    return now.replace(hour=s.deadline_hour, minute=s.deadline_minute, second=0, microsecond=0)


async def run_with_deadline(user_ids: list[int], deadline: datetime, trigger: str):
    sem = asyncio.Semaphore(get_settings().max_concurrent_users)

    async def one(uid):
        async with sem:
            if datetime.now(IST) < deadline:
                await run_for_user(uid, deadline, trigger)

    seconds = (deadline - datetime.now(IST)).total_seconds()
    if seconds <= 0:
        return
    try:
        # hard kill-switch: cancels any worker still running at the deadline (+ small grace for DB writes)
        await asyncio.wait_for(asyncio.gather(*(one(u) for u in user_ids)), timeout=seconds + 30)
    except asyncio.TimeoutError:
        log.warning("Kill-switch fired at deadline")


DAILY_STARTED: dict = {"day": None}


def in_window() -> bool:
    s = get_settings()
    now = datetime.now(IST)
    start = now.replace(hour=s.run_hour, minute=s.run_minute, second=0, microsecond=0)
    return start <= now < todays_deadline() - timedelta(minutes=5)


async def daily_run():
    """Started by APScheduler at 07:00 IST, or by /api/cron/tick if the server was asleep at 07:00."""
    if DAILY_STARTED["day"] == today_ist():
        return
    DAILY_STARTED["day"] = today_ist()
    deadline = todays_deadline()
    async with SessionLocal() as db:
        rows = await db.execute(select(UserConfig.user_id).where(UserConfig.agent_enabled.is_(True)))
        ids = [r[0] for r in rows]
    log.info("Daily run for %d users, deadline %s", len(ids), deadline)
    await run_with_deadline(ids, deadline, "scheduled")


async def weekly_profile_sync():
    async with SessionLocal() as db:
        rows = await db.execute(select(UserConfig.user_id).where(UserConfig.agent_enabled.is_(True)))
        ids = [r[0] for r in rows]
    for uid in ids:
        try:
            await sync_profile(uid)
        except Exception as e:
            log.warning("weekly sync failed for %s: %s", uid, e)


def manual_deadline() -> datetime:
    return datetime.now(IST) + timedelta(minutes=get_settings().run_now_minutes)
