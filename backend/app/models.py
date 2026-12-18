from datetime import date, datetime, timezone

from sqlalchemy import (
    Boolean, Date, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def utcnow():
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    google_sub: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(255), default="")
    picture: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserConfig(Base):
    __tablename__ = "user_configs"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)

    # LLM (bring your own key)
    provider: Mapped[str] = mapped_column(String(32), default="")  # resolved provider
    provider_choice: Mapped[str] = mapped_column(String(32), default="auto")  # what the user picked
    resolved_model: Mapped[str] = mapped_column(String(128), default="")
    key_status: Mapped[str] = mapped_column(Text, default="")  # "" ok, else last error message
    api_key_enc: Mapped[str] = mapped_column(Text, default="")
    base_url: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(128), default="")
    daily_token_budget: Mapped[int] = mapped_column(Integer, default=300000)

    # Job preferences
    linkedin_url: Mapped[str] = mapped_column(Text, default="")
    naukri_url: Mapped[str] = mapped_column(Text, default="")
    target_roles: Mapped[str] = mapped_column(Text, default="")  # comma separated
    locations: Mapped[str] = mapped_column(Text, default="")  # comma separated
    min_score: Mapped[int] = mapped_column(Integer, default=70)
    max_per_platform: Mapped[int] = mapped_column(Integer, default=15)
    agent_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_submit: Mapped[bool] = mapped_column(Boolean, default=True)
    use_linkedin: Mapped[bool] = mapped_column(Boolean, default=True)
    use_naukri: Mapped[bool] = mapped_column(Boolean, default=True)

    # Per-user schedule (any IANA time zone)
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    run_start: Mapped[str] = mapped_column(String(5), default="07:00")  # HH:MM local time
    run_minutes: Mapped[int] = mapped_column(Integer, default=60)
    schedule_configured: Mapped[bool] = mapped_column(Boolean, default=False)
    last_run_local_date: Mapped[str] = mapped_column(String(10), default="")

    # Sessions (encrypted Playwright cookie lists)
    linkedin_cookies_enc: Mapped[str] = mapped_column(Text, default="")
    naukri_cookies_enc: Mapped[str] = mapped_column(Text, default="")
    linkedin_session_status: Mapped[str] = mapped_column(String(32), default="")
    naukri_session_status: Mapped[str] = mapped_column(String(32), default="")

    # Resume + structured profile
    resume_filename: Mapped[str] = mapped_column(String(255), default="")
    resume_bytes: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    resume_text: Mapped[str] = mapped_column(Text, default="")
    extra_facts: Mapped[str] = mapped_column(Text, default="")
    candidate_profile: Mapped[str] = mapped_column(Text, default="")  # JSON
    profile_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (UniqueConstraint("user_id", "platform", "job_id", name="uq_user_platform_job"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(16))
    job_id: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(Text, default="")
    company: Mapped[str] = mapped_column(Text, default="")
    url: Mapped[str] = mapped_column(Text, default="")
    match_score: Mapped[float] = mapped_column(Float, default=0)
    reasoning: Mapped[str] = mapped_column(Text, default="")
    # applied | matched (dry run) | low_score | skipped | failed | needs_attention
    status: Mapped[str] = mapped_column(String(32), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RunLog(Base):
    __tablename__ = "run_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    trigger: Mapped[str] = mapped_column(String(16), default="scheduled")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="running")
    applied_count: Mapped[int] = mapped_column(Integer, default=0)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0)
    log: Mapped[str] = mapped_column(Text, default="")


class DailyUsage(Base):
    __tablename__ = "daily_usage"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    tokens: Mapped[int] = mapped_column(Integer, default=0)


class LLMKey(Base):
    """One of a user's AI keys. Keys are tried in priority order; on quota/rate/auth errors the agent
    switches to the next key automatically."""
    __tablename__ = "llm_keys"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    label: Mapped[str] = mapped_column(String(80), default="")
    provider_choice: Mapped[str] = mapped_column(String(32), default="auto")
    provider: Mapped[str] = mapped_column(String(32), default="")
    api_key_enc: Mapped[str] = mapped_column(Text, default="")
    base_url: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(128), default="")  # user override
    resolved_model: Mapped[str] = mapped_column(String(128), default="")
    models_json: Mapped[str] = mapped_column(Text, default="")  # ranked chat models this key can use
    model_cooldowns_json: Mapped[str] = mapped_column(Text, default="")  # {model: iso time}
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(24), default="untested")  # ok | error | cooldown | untested
    last_error: Mapped[str] = mapped_column(Text, default="")
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    usage_day: Mapped[str] = mapped_column(String(10), default="")
    tokens_today: Mapped[int] = mapped_column(Integer, default=0)
    tokens_total: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OmniKey(Base):
    """A user's single 'Omni' API key. Requests made with it are routed across all of the user's AI keys/models."""
    __tablename__ = "omni_keys"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80), default="")
    prefix: Mapped[str] = mapped_column(String(24), default="")
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    daily_limit: Mapped[int] = mapped_column(Integer, default=0)  # requests/day, 0 = unlimited
    usage_day: Mapped[str] = mapped_column(String(10), default="")
    requests_today: Mapped[int] = mapped_column(Integer, default=0)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OmniUsage(Base):
    __tablename__ = "omni_usage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    key_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # null = dashboard playground
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    requested_model: Mapped[str] = mapped_column(String(160), default="")
    provider: Mapped[str] = mapped_column(String(32), default="")
    model: Mapped[str] = mapped_column(String(160), default="")
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    switches: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="ok")
    error: Mapped[str] = mapped_column(Text, default="")
