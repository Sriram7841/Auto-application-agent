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
        await conn.run_sync(_add_missing_columns)


def _add_missing_columns(sync_conn):
    """Tiny forward-only migration: add any model column missing from an existing table."""
    from sqlalchemy import inspect, text

    insp = inspect(sync_conn)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        have = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in have:
                continue
            ddl_type = col.type.compile(dialect=sync_conn.dialect)
            default = ""
            d = col.default.arg if col.default is not None and not callable(col.default.arg) else None
            if isinstance(d, bool):
                default = f" DEFAULT {'TRUE' if d else 'FALSE'}" if sync_conn.dialect.name == "postgresql" else f" DEFAULT {int(d)}"
            elif isinstance(d, (int, float)):
                default = f" DEFAULT {d}"
            elif isinstance(d, str):
                default = " DEFAULT '" + d.replace("'", "''") + "'"
            sync_conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl_type}{default}'))
