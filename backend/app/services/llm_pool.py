"""Failover across a user's keys. Every request goes to the highest-priority healthy key; if it fails for
quota, rate limit, billing, auth, model or server reasons, the same request is retried on the next key,
so a task never fails just because one provider ran out."""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

from ..db import SessionLocal
from ..models import LLMKey
from ..security import decrypt
from .llm_engine import BudgetExceeded, LLMEngine, LLMError, extract_json

log = logging.getLogger("autoapply.pool")


def classify(e: Exception) -> tuple[str, timedelta | None]:
    """Returns (kind, cooldown). cooldown None = disable until the user re-tests the key."""
    if isinstance(e, httpx.TimeoutException):
        return "timeout", timedelta(minutes=5)
    if isinstance(e, httpx.TransportError):
        return "network", timedelta(minutes=1)
    if not isinstance(e, LLMError):
        return "unknown", timedelta(minutes=2)
    st, low = e.status, (e.raw or str(e)).lower()
    if st in (401, 403) or "api key not valid" in low or "invalid api key" in low:
        return "auth", None
    if st == 402 or "billing" in low or "insufficient" in low or "credit" in low:
        return "billing", timedelta(hours=6)
    if st == 429 or "quota" in low or "rate limit" in low or "resource_exhausted" in low:
        daily = any(w in low for w in ("per day", "perday", "daily", "requests per day", "tokens per day", "rpd", "tpd"))
        return ("quota_daily", timedelta(hours=6)) if daily else ("rate_limit", timedelta(minutes=2))
    if st == 404 or "model_not_found" in low or "does not exist" in low:
        return "model", None
    if st >= 500:
        return "server", timedelta(minutes=2)
    return "bad_request", timedelta(0)  # skip for this call only


@dataclass
class _Slot:
    key_id: int
    label: str
    engine: LLMEngine
    used: int = 0


class LLMPool:
    """Same interface as LLMEngine (complete / complete_json / tokens_used)."""

    def __init__(self, slots: list[_Slot], budget_remaining: int | None, log_fn=None):
        if not slots:
            raise LLMError("No working AI key. Add a key (or wait for rested keys) in AI & Preferences.")
        self.slots = slots
        self.budget_remaining = budget_remaining
        self.log_fn = log_fn or (lambda m: None)
        self.dead: set[int] = set()
        self.active: _Slot | None = None

    @property
    def tokens_used(self) -> int:
        return sum(s.used for s in self.slots)

    @property
    def provider(self):
        return (self.active or self.slots[0]).engine.provider

    @property
    def model(self):
        return (self.active or self.slots[0]).engine.model

    async def complete(self, system: str, user: str, want_json: bool = True, max_tokens: int = 2048,
                       skip: set[int] | None = None) -> str:
        if self.budget_remaining is not None and self.tokens_used >= self.budget_remaining:
            raise BudgetExceeded("Daily token budget reached")
        errors = []
        for slot in self.slots:
            if slot.key_id in self.dead or (skip and slot.key_id in skip):
                continue
            before = slot.engine.tokens_used
            try:
                out = await slot.engine.complete(system, user, want_json, max_tokens)
                slot.used += slot.engine.tokens_used - before
                if self.active is not slot:
                    if self.active is not None:
                        self.log_fn(f"AI: switched to key '{slot.label}' ({slot.engine.provider} · {slot.engine.model})")
                    self.active = slot
                return out
            except BudgetExceeded:
                raise
            except Exception as e:  # noqa: BLE001 - every failure moves on to the next key
                slot.used += slot.engine.tokens_used - before
                kind, cool = classify(e)
                errors.append(f"{slot.label}: {str(e)[:140]}")
                if kind != "bad_request":
                    self.dead.add(slot.key_id)
                    await _mark(slot.key_id, kind, str(e), cool)
                    self.log_fn(f"AI key '{slot.label}' unavailable ({kind}); trying the next key")
        raise LLMError("All your AI keys failed for this request. " + " | ".join(errors[-4:]))

    async def complete_json(self, system: str, user: str, max_tokens: int = 2048) -> dict:
        tried: set[int] = set()
        last = None
        for _ in range(len(self.slots)):
            text = await self.complete(system, user, True, max_tokens, skip=tried)
            try:
                return extract_json(text)
            except LLMError as e:  # model returned junk: ask the next key
                last = e
                if self.active:
                    tried.add(self.active.key_id)
                if len(tried) >= len([s for s in self.slots if s.key_id not in self.dead]):
                    break
        raise last or LLMError("No valid JSON from any key")

    async def flush(self):
        """Persist per-key token usage."""
        today = datetime.now(timezone.utc).date().isoformat()
        async with SessionLocal() as db:
            for s in self.slots:
                if not s.used:
                    continue
                k = await db.get(LLMKey, s.key_id)
                if not k:
                    continue
                if k.usage_day != today:
                    k.usage_day, k.tokens_today = today, 0
                k.tokens_today += s.used
                k.tokens_total += s.used
                if s.key_id not in self.dead:
                    k.status, k.last_error = "ok", ""
            await db.commit()


async def _mark(key_id: int, kind: str, err: str, cool: timedelta | None):
    async with SessionLocal() as db:
        k = await db.get(LLMKey, key_id)
        if not k:
            return
        k.last_error = f"[{kind}] {err}"[:500]
        if cool is None:
            k.status, k.cooldown_until = "error", None
        else:
            k.status, k.cooldown_until = "cooldown", datetime.now(timezone.utc) + cool
        await db.commit()


def _aware(d):
    return d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)


async def build_pool(db, user_id: int, budget_remaining: int | None, log_fn=None) -> LLMPool:
    from sqlalchemy import select

    rows = (await db.execute(select(LLMKey).where(LLMKey.user_id == user_id, LLMKey.enabled.is_(True))
                             .order_by(LLMKey.priority, LLMKey.id))).scalars().all()
    now = datetime.now(timezone.utc)
    slots, resting = [], []
    for k in rows:
        if k.status == "error":
            continue
        if k.cooldown_until and _aware(k.cooldown_until) > now:
            resting.append(k)
            continue
        key = decrypt(k.api_key_enc)
        if not key:
            continue
        try:
            eng = LLMEngine(key, k.provider or "", k.model or k.resolved_model,
                            k.base_url if (k.provider_choice == "custom" or k.provider == "custom") else "")
        except LLMError:
            continue
        slots.append(_Slot(k.id, k.label or f"{eng.provider} key", eng))
    if not slots and resting:  # everything is resting: use the one that recovers first rather than fail
        k = min(resting, key=lambda r: _aware(r.cooldown_until))
        eng = LLMEngine(decrypt(k.api_key_enc), k.provider or "", k.model or k.resolved_model,
                        k.base_url if k.provider_choice == "custom" else "")
        slots.append(_Slot(k.id, k.label or f"{eng.provider} key", eng))
    return LLMPool(slots, budget_remaining, log_fn)
