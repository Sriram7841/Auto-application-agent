import logging
import os
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import get_settings
from .db import init_db
from .routers.api import router
from .services.agent import daily_run, weekly_profile_sync

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
s = get_settings()
scheduler = AsyncIOScheduler(timezone="Asia/Kolkata")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    if s.enable_scheduler:
        scheduler.add_job(daily_run, CronTrigger(hour=s.run_hour, minute=s.run_minute, timezone="Asia/Kolkata"),
                          id="daily_run", replace_existing=True, misfire_grace_time=900, coalesce=True)
        scheduler.add_job(weekly_profile_sync, CronTrigger(day_of_week="sun", hour=6, minute=0, timezone="Asia/Kolkata"),
                          id="weekly_sync", replace_existing=True, misfire_grace_time=3600)
        scheduler.start()
        logging.getLogger("autoapply").info("Scheduler started: daily %02d:%02d IST", s.run_hour, s.run_minute)
    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)


app = FastAPI(title="AutoApply-Agent", lifespan=lifespan)
origins = [o.strip() for o in s.frontend_origins.split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=origins or ["*"], allow_credentials=False,
                   allow_methods=["*"], allow_headers=["*"])
app.include_router(router)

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
