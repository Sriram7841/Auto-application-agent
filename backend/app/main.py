import logging
import os

import httpx
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import get_settings
from .db import init_db
from .routers.api import router
from .routers.gateway import manage as omni_manage, v1 as omni_v1
from .services.agent import mark_interrupted_runs, scheduler_tick, weekly_profile_sync

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
s = get_settings()
scheduler = AsyncIOScheduler(timezone="UTC")


async def _ping(url: str):
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            await c.get(url)
    except Exception:
        pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await mark_interrupted_runs()
    if s.enable_scheduler:
        # Every minute: start any user whose own local run window has opened (per-user time zones)
        scheduler.add_job(scheduler_tick, IntervalTrigger(minutes=1), id="tick", replace_existing=True,
                          max_instances=1, coalesce=True)
        scheduler.add_job(weekly_profile_sync, CronTrigger(day_of_week="sun", hour=0, minute=30, timezone="UTC"),
                          id="weekly_sync", replace_existing=True, misfire_grace_time=3600)
        ka = os.getenv("KEEPALIVE_URL") or os.getenv("RENDER_EXTERNAL_URL")
        if ka:  # stop free hosts (Render free tier) from idling out once the app is awake
            scheduler.add_job(_ping, IntervalTrigger(minutes=10), args=[ka.rstrip("/") + "/api/health"],
                              id="keepalive", replace_existing=True, max_instances=1, coalesce=True)
        scheduler.start()
        logging.getLogger("autoapply").info("Scheduler started (per-user time zones)")
    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)


app = FastAPI(title="AutoApply-Agent", lifespan=lifespan)
origins = [o.strip() for o in s.frontend_origins.split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=origins or ["*"], allow_credentials=False,
                   allow_methods=["*"], allow_headers=["*"])
app.include_router(router)
app.include_router(omni_manage)
app.include_router(omni_v1)

# Serve the built React app from the same service (single-URL deployment)
dist = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", s.frontend_dist))
if os.path.isdir(dist):
    if os.path.isdir(os.path.join(dist, "assets")):
        app.mount("/assets", StaticFiles(directory=os.path.join(dist, "assets")), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        f = os.path.join(dist, path)
        if path and os.path.isfile(f) and os.path.abspath(f).startswith(dist):
            return FileResponse(f)
        return FileResponse(os.path.join(dist, "index.html"))
