"""Failover across a user's keys. Every request goes to the highest-priority healthy key; if it fails for
quota, rate limit, billing, auth, model or server reasons, the same request is retried on the next key,
so a task never fails just because one provider ran out."""
import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

from ..db import SessionLocal
from ..models import LLMKey
from ..security import decrypt
from .llm_engine import BudgetExceeded, LLMEngine, LLMError, extract_json

log = logging.getLogger("autoapply.pool")


# Only real "no money on the account" signals. (Google's free-tier 429 says "exceeded your current quota ...
# billing details" - that is a per-model rate/day limit, not a billing problem.)
BILLING_PHRASES = ("insufficient_quota", "credit balance", "no credits", "credit_balance", "payment required",
                   "billing_hard_limit", "add credits", "purchase credits")


class AllKeysExhausted(LLMError):
    pass


def retry_after(e: Exception) -> float | None:
    """Seconds the provider asked us to wait (e.g. Groq 'Please try again in 8.25s')."""
    raw = getattr(e, "raw", "") or str(e)
    m = (re.search(r"try again in\s*(?:(\d+)m)?\s*([\d.]+)\s*s", raw, re.I)
         or re.search(r'retry[_ -]?(?:after|delay)["\s:=]*"?([\d.]+)', raw, re.I))
    if not m:
        return None
    if m.lastindex == 2:
        return (float(m.group(1) or 0) * 60) + float(m.group(2))
    return float(m.group(1))


def classify(e: Exception) -> tuple[str, timedelta | None]:
    """Returns (kind, cooldown). cooldown None = disable until the user re-tests the key."""
    if isinstance(e, httpx.TimeoutException):
        return "timeout", timedelta(minutes=3)
    if isinstance(e, httpx.TransportError):
        return "network", timedelta(minutes=1)
    if not isinstance(e, LLMError):
        return "unknown", timedelta(minutes=2)
    st, low = e.status, (e.raw or str(e)).lower()
    if st in (401, 403) or "api key not valid" in low or "invalid api key" in low or "invalid x-api-key" in low:
        return "auth", None
    if st == 402 or any(p in low for p in BILLING_PHRASES):
        return "billing", timedelta(hours=6)
    if st == 429 or "rate limit" in low or "resource_exhausted" in low or "quota" in low:
        daily = any(w in low for w in ("per day", "perday", "requests per day", "tokens per day", "(rpd)", "(tpd)", "daily"))
        if not daily and (retry_after(e) or 0) > 120:
            daily = True
        return ("quota_daily", timedelta(hours=6)) if daily else ("rate_limit", timedelta(minutes=2))
    if st == 404 or "model_not_found" in low or "does not exist" in low or "no longer available" in low:
        return "model", None
    if st >= 500 or "overloaded" in low or "high demand" in low:
        return "server", timedelta(minutes=2)
    return "bad_request", timedelta(0)  # skip for this call only


KEY_WIDE = {"auth", "billing", "network"}
WHY = {"auth": "key rejected", "billing": "no credits/billing on this account", "network": "network problem",
       "rate_limit": "rate limit", "quota_daily": "daily quota used up", "server": "provider overloaded",
       "timeout": "no reply in time", "model": "model not available"}


def _why(kind: str) -> str:
    return WHY.get(kind, kind)  # these affect every model on the key


@dataclass
class _Slot:
    key_id: int
    label: str
    engine: LLMEngine
    used: int = 0

    @property
    def sid(self):
        return (self.key_id, self.engine.model)


class LLMPool:
    """Same interface as LLMEngine (complete / complete_json / tokens_used)."""

    def __init__(self, slots: list[_Slot], budget_remaining: int | None, log_fn=None):
        if not slots:
            raise LLMError("No working AI key. Add a key (or wait for rested keys) in AI & Preferences.")
        self.slots = slots
        self.budget_remaining = budget_remaining
        self.log_fn = log_fn or (lambda m: None)
        self.dead: set = set()       # (key_id, model) slots out for this run
        self.dead_keys: set[int] = set()
        self.transient_dead: set = set()
        self.active: _Slot | None = None
        self.active_try: _Slot | None = None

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
                       skip: set | None = None) -> str:
        return await self._run(lambda e: e.complete(system, user, want_json, max_tokens), skip)

    async def chat(self, messages: list[dict], prefer: str = "", only: bool = False, wait_on_busy: bool = True,
                   **kw) -> tuple[dict, "_Slot"]:
        """Gateway entry: multi-turn chat with failover. `prefer` = a model id (or provider/model) to try first;
        `only` = don't fall back to other models. Returns (result, slot used)."""
        holder = {}

        async def call(e):
            r = await e.chat(messages, **kw)
            holder["slot"] = self.active_try
            return r

        order = self.slots
        if prefer:
            p = prefer.lower()
            match = lambda sl: p in (sl.engine.model.lower(), f"{sl.engine.provider}/{sl.engine.model}".lower())
            order = [sl for sl in self.slots if match(sl)] + ([] if only else [sl for sl in self.slots if not match(sl)])
            if not order:
                raise AllKeysExhausted(f"Model '{prefer}' isn't available right now: it's not on any of your keys, or it is "
                                       "resting after hitting its limit. Use model 'omni-auto' or allow fallback.", 429)
        saved, self.slots = self.slots, order
        try:
            r = await self._run(call, None, wait_on_busy)
        finally:
            self.slots = saved
        return r, holder.get("slot") or self.active

    async def _run(self, fn, skip, wait_on_busy: bool = True):
        for round_ in range(2):
            try:
                return await self._complete_once(fn, skip)
            except AllKeysExhausted as e:
                # every key failed only for temporary reasons (rate limit / overload): wait once, then retry all
                if round_ == 0 and wait_on_busy and getattr(e, "transient", False):
                    self.log_fn("AI: all keys busy or rate-limited - waiting 45 s and retrying")
                    self.dead -= self.transient_dead
                    self.transient_dead.clear()
                    await asyncio.sleep(45)
                    continue
                raise

    async def _complete_once(self, fn, skip):
        if self.budget_remaining is not None and self.tokens_used >= self.budget_remaining:
            raise BudgetExceeded("Daily token budget reached")
        errors, transient_only = [], True
        for slot in self.slots:
            if slot.key_id in self.dead_keys or slot.sid in self.dead or (skip and slot.sid in skip):
                continue
            for attempt in range(3):
                before = slot.engine.tokens_used
                try:
                    self.active_try = slot
                    out = await fn(slot.engine)
                    slot.used += slot.engine.tokens_used - before
                    if self.active is not slot:
                        if self.active is not None:
                            self.log_fn(f"AI: now using '{slot.label}' · {slot.engine.model}")
                        self.active = slot
                    return out
                except BudgetExceeded:
                    raise
                except Exception as e:  # noqa: BLE001
                    slot.used += slot.engine.tokens_used - before
                    kind, cool = classify(e)
                    wait = retry_after(e)
                    # short waits: retry the same model instead of giving it up
                    if attempt < 2 and ((kind == "rate_limit" and (wait or 0) <= 30) or kind == "server"):
                        await asyncio.sleep(min(max(wait or 0, 3 if kind == "server" else 5) + 0.5, 31))
                        continue
                    errors.append(f"{slot.label}/{slot.engine.model}: {str(e)[:120]}")
                    if kind == "bad_request":
                        self.log_fn(f"AI: {slot.engine.model} rejected the request ({str(e)[:100]}); trying the next model")
                        break
                    if kind not in ("rate_limit", "server", "timeout", "network"):
                        transient_only = False
                    if kind in KEY_WIDE:
                        self.dead_keys.add(slot.key_id)
                        self.log_fn(f"AI key '{slot.label}' unavailable ({_why(kind)}); trying the next key")
                    else:
                        self.dead.add(slot.sid)
                        if kind in ("rate_limit", "server", "timeout"):
                            self.transient_dead.add(slot.sid)
                        self.log_fn(f"AI model {slot.engine.model} on '{slot.label}' unavailable ({_why(kind)}); trying the next model")
                    await _mark(slot.key_id, slot.engine.model, kind, str(e), cool)
                    break
        err = AllKeysExhausted("All your AI keys/models are unavailable right now. " + " | ".join(errors[-4:]))
        err.transient = transient_only and bool(errors)
        raise err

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
                    tried.add(self.active.sid)
                if len(tried) >= len([s for s in self.slots if s.sid not in self.dead and s.key_id not in self.dead_keys]):
                    break
        raise last or LLMError("No valid JSON from any key")

    async def flush(self):
        """Persist per-key token usage."""
        today = datetime.now(timezone.utc).date().isoformat()
        per_key: dict[int, int] = {}
        for s in self.slots:
            per_key[s.key_id] = per_key.get(s.key_id, 0) + s.used
        async with SessionLocal() as db:
            for kid, used in per_key.items():
                if not used:
                    continue
                k = await db.get(LLMKey, kid)
                if not k:
                    continue
                if k.usage_day != today:
                    k.usage_day, k.tokens_today = today, 0
                k.tokens_today += used
                k.tokens_total += used
                if kid not in self.dead_keys and k.status != "error":
                    k.status = "ok"
            await db.commit()


async def _mark(key_id: int, model: str, kind: str, err: str, cool: timedelta | None):
    async with SessionLocal() as db:
        k = await db.get(LLMKey, key_id)
        if not k:
            return
        now = datetime.now(timezone.utc)
        k.last_error = f"[{kind}] {model}: {err}"[:500]
        if kind in KEY_WIDE:
            if cool is None:
                k.status, k.cooldown_until = "error", None
            else:
                k.status, k.cooldown_until = "cooldown", now + cool
        else:  # only this model rests; other models on the key keep working
            cds = _load(k.model_cooldowns_json)
            cds[model] = (now + (cool or timedelta(hours=24))).isoformat()
            k.model_cooldowns_json = json.dumps(cds)
            models = _models_of(k)
            live = [m for m in models if not _resting(cds, m, now)]
            if not live:
                k.status = "cooldown"
                k.cooldown_until = min(datetime.fromisoformat(cds[m]) for m in models if m in cds)
        await db.commit()


def _load(js: str) -> dict:
    try:
        return json.loads(js) if js else {}
    except ValueError:
        return {}


def _models_of(k: LLMKey) -> list[str]:
    models = []
    try:
        models = json.loads(k.models_json) if k.models_json else []
    except ValueError:
        pass
    from .llm_engine import rank_models
    if models and k.provider:
        models = rank_models(k.provider, models) or models  # always use the current best-first order
    primary = k.model or (models[0] if models else k.resolved_model)
    if primary:
        models = [primary] + [m for m in models if m != primary]
    if k.model:  # a user-pinned model means: only that model on this key
        models = [k.model]
    return models or [""]


def _resting(cds: dict, model: str, now) -> bool:
    t = cds.get(model)
    return bool(t) and datetime.fromisoformat(t) > now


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
        key = decrypt(k.api_key_enc)
        if not key:
            continue
        base = k.base_url if (k.provider_choice == "custom" or k.provider == "custom") else ""
        label = k.label or f"{k.provider} key"
        if not k.models_json and not k.model:  # older key: discover all its models once
            try:
                from .llm_engine import resolve_key
                r = await resolve_key(key, k.provider or "", "", base)
                k.models_json, k.resolved_model = json.dumps(r.get("models") or [r["model"]]), k.resolved_model or r["model"]
                await db.commit()
            except Exception:
                pass
        key_resting = bool(k.cooldown_until and _aware(k.cooldown_until) > now)
        cds = _load(k.model_cooldowns_json)
        for m in _models_of(k):
            try:
                eng = LLMEngine(key, k.provider or "", m, base)
            except LLMError:
                continue
            if key_resting or _resting(cds, eng.model, now):
                until = _aware(k.cooldown_until) if key_resting else datetime.fromisoformat(cds[eng.model])
                resting.append((until, _Slot(k.id, label, eng)))
            else:
                slots.append(_Slot(k.id, label, eng))
    if not slots and resting:  # everything is resting: try whatever recovers first rather than fail
        slots = [sl for _, sl in sorted(resting, key=lambda x: x[0])[:2]]
    return LLMPool(slots, budget_remaining, log_fn)
