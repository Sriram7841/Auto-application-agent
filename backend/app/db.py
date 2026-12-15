import os

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import get_settings, normalize_db_url

_url = normalize_db_url(get_settings().database_url)
if _url.startswith("sqlite"):
    path = _url.split(":///", 1)[1]
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)

_args = {}
if "pooler.supabase.com" in _url or "pgbouncer" in _url:
    _args = {"statement_cache_size": 0}  # transaction poolers don't support prepared statements
engine = create_async_engine(_url, pool_pre_ping=True, connect_args=_args)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


class Base(DeclarativeBase):
    pass


async def get_db():
    async with SessionLocal() as s:
        yield s


async def init_db():
    from . import models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
