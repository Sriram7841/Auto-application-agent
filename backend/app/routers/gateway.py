"""Omni API: one OpenAI-compatible key in front of all of a user's AI keys and models.

Clients call  POST {base}/v1/chat/completions  with  Authorization: Bearer omni-sk-...
Model "omni-auto" (or "auto") lets Omni pick; a specific model such as "groq/llama-3.3-70b-versatile"
is tried first and, unless the header  X-Omni-Fallback: false  is sent, other models take over if it fails.
"""
import asyncio
import hashlib
import json
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import SessionLocal, get_db
from ..models import LLMKey, OmniKey, OmniUsage, User, UserConfig
from ..security import current_user
from ..services import agent
from ..services.llm_engine import PROVIDERS, BudgetExceeded, LLMError
from ..services.llm_pool import AllKeysExhausted, _models_of

v1 = APIRouter(prefix="/v1", tags=["omni"])
manage = APIRouter(prefix="/api/omni", tags=["omni"])
AUTO = {"", "auto", "omni-auto", "omni", "default"}
_RATE: dict[int, deque] = defaultdict(deque)  # per-key request timestamps (simple 60 req/min guard)


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _err(status: int, message: str, code: str = "error", etype: str = "invalid_request_error"):
    return JSONResponse({"error": {"message": message, "type": etype, "code": code}}, status_code=status)


def _iso(d):
    if d is None:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).isoformat()


async def _auth(request: Request, db: AsyncSession) -> OmniKey | JSONResponse:
    raw = request.headers.get("authorization", "").removeprefix("Bearer ").strip() or request.headers.get("x-api-key", "")
    if not raw.startswith("omni-sk-"):
        return _err(401, "Missing or invalid Omni API key (expected 'Authorization: Bearer omni-sk-...')", "invalid_api_key")
    k = (await db.execute(select(OmniKey).where(OmniKey.key_hash == _hash(raw)))).scalar_one_or_none()
    if not k or k.revoked:
        return _err(401, "Invalid or revoked Omni API key", "invalid_api_key")
    q = _RATE[k.id]
    now = time.monotonic()
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= 60:
        return _err(429, "Omni rate limit: max 60 requests per minute per key", "rate_limit_exceeded", "rate_limit_error")
    q.append(now)
    today = datetime.now(timezone.utc).date().isoformat()
    if k.usage_day != today:
        k.usage_day, k.requests_today = today, 0
    if k.daily_limit and k.requests_today >= k.daily_limit:
        return _err(429, f"This Omni key's daily limit of {k.daily_limit} requests is reached", "daily_limit", "rate_limit_error")
    k.requests_today += 1
    k.last_used_at = datetime.now(timezone.utc)
    await db.commit()
    return k


async def _run_chat(user_id: int, key_id: int | None, body: dict, fallback: bool = True) -> dict:
    """Core used by /v1/chat/completions and the dashboard playground."""
    messages = body.get("messages") or []
    if not messages and body.get("prompt"):
        messages = [{"role": "user", "content": str(body["prompt"])}]
    if not messages:
        raise LLMError("'messages' is required", 400)
    requested = str(body.get("model") or "omni-auto")
    started = time.monotonic()
    pool = None
    rec = OmniUsage(user_id=user_id, key_id=key_id, requested_model=requested[:160])
    try:
        async with SessionLocal() as db:
            cfg = await db.get(UserConfig, user_id)
            if not cfg:
                raise LLMError("Add at least one AI key in AutoApply → AI & Preferences first", 400)
            pool = await agent.make_llm(db, cfg)
        rf = body.get("response_format") or {}
        kw = dict(max_tokens=body.get("max_tokens") or body.get("max_completion_tokens"),
                  temperature=body.get("temperature"), top_p=body.get("top_p"), stop=body.get("stop"),
                  json_mode=isinstance(rf, dict) and rf.get("type") in ("json_object", "json_schema"))
        prefer = "" if requested.lower() in AUTO else requested
        switches_before = len(pool.dead) + len(pool.dead_keys)
        res, slot = await pool.chat(messages, prefer=prefer, only=not fallback, wait_on_busy=False, **kw)
        rec.provider, rec.model = slot.engine.provider, slot.engine.model
        rec.prompt_tokens, rec.completion_tokens, rec.total_tokens = res["prompt_tokens"], res["completion_tokens"], res["total_tokens"]
        rec.switches = len(pool.dead) + len(pool.dead_keys) - switches_before
        return {"res": res, "provider": slot.engine.provider, "model": slot.engine.model, "key_label": slot.label,
                "switches": rec.switches}
    except Exception as e:
        rec.status, rec.error = "error", str(e)[:500]
        raise
    finally:
        rec.latency_ms = int((time.monotonic() - started) * 1000)
        if pool:
            await agent.add_tokens(user_id, pool.tokens_used)
            await pool.flush()
        async with SessionLocal() as db:
            db.add(rec)
            await db.commit()


def _completion_json(out: dict, cid: str, created: int) -> dict:
    r = out["res"]
    fr = r["finish_reason"] if r["finish_reason"] in ("stop", "length", "content_filter") else "stop"
    return {
        "id": cid, "object": "chat.completion", "created": created, "model": f"{out['provider']}/{out['model']}",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": r["text"]}, "finish_reason": fr}],
        "usage": {"prompt_tokens": r["prompt_tokens"], "completion_tokens": r["completion_tokens"],
                  "total_tokens": r["total_tokens"]},
        "omni": {"provider": out["provider"], "model": out["model"], "key": out["key_label"], "switches": out["switches"]},
    }


@v1.post("/chat/completions")
async def chat_completions(request: Request, db: AsyncSession = Depends(get_db)):
    k = await _auth(request, db)
    if isinstance(k, JSONResponse):
        return k
    try:
        body = await request.json()
    except ValueError:
        return _err(400, "Request body must be JSON")
    if body.get("tools") or body.get("functions"):
        return _err(400, "Tool/function calling is not supported by Omni yet", "unsupported_parameter")
    fallback = request.headers.get("x-omni-fallback", "true").lower() != "false"
    try:
        out = await _run_chat(k.user_id, k.id, body, fallback)
    except BudgetExceeded as e:
        return _err(429, str(e), "budget_exceeded", "rate_limit_error")
    except AllKeysExhausted as e:
        return _err(429, str(e), "all_keys_exhausted", "rate_limit_error")
    except LLMError as e:
        return _err(e.status if 400 <= (e.status or 0) < 500 else 502, str(e), "upstream_error")
    cid, created = "chatcmpl-omni-" + secrets.token_hex(8), int(time.time())
    headers = {"x-omni-provider": out["provider"], "x-omni-model": out["model"], "x-omni-switches": str(out["switches"])}
    data = _completion_json(out, cid, created)
    if not body.get("stream"):
        return JSONResponse(data, headers=headers)

    async def sse():  # OpenAI-style streaming (the answer is generated first, then streamed in pieces)
        base = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": data["model"]}
        yield f"data: {json.dumps(base | {'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': ''}, 'finish_reason': None}]})}\n\n"
        text = out["res"]["text"]
        for i in range(0, len(text), 60):
            yield f"data: {json.dumps(base | {'choices': [{'index': 0, 'delta': {'content': text[i:i + 60]}, 'finish_reason': None}]})}\n\n"
            await asyncio.sleep(0)
        final = base | {"choices": [{"index": 0, "delta": {}, "finish_reason": data["choices"][0]["finish_reason"]}]}
        if (body.get("stream_options") or {}).get("include_usage"):
            final["usage"] = data["usage"]
        yield f"data: {json.dumps(final)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(sse(), media_type="text/event-stream", headers=headers)


async def _available_models(db, user_id: int) -> list[dict]:
    rows = (await db.execute(select(LLMKey).where(LLMKey.user_id == user_id, LLMKey.enabled.is_(True))
                             .order_by(LLMKey.priority, LLMKey.id))).scalars().all()
    out, seen = [], set()
    for k in rows:
        for m in _models_of(k):
            mid = f"{k.provider}/{m}"
            if m and mid not in seen:
                seen.add(mid)
                out.append({"id": mid, "object": "model", "owned_by": k.provider,
                            "omni": {"key": k.label, "provider_label": PROVIDERS.get(k.provider, {}).get("label", k.provider),
                                     "status": k.status}})
    return out


@v1.get("/models")
async def list_models(request: Request, db: AsyncSession = Depends(get_db)):
    k = await _auth(request, db)
    if isinstance(k, JSONResponse):
        return k
    models = await _available_models(db, k.user_id)
    return {"object": "list", "data": [{"id": "omni-auto", "object": "model", "owned_by": "omni"}] + models}


# ---------------- dashboard management (signed-in user) ----------------

class NewKey(BaseModel):
    name: str = ""
    daily_limit: int = 0


def _key_out(k: OmniKey) -> dict:
    today = datetime.now(timezone.utc).date().isoformat()
    return {"id": k.id, "name": k.name, "prefix": k.prefix, "daily_limit": k.daily_limit, "revoked": k.revoked,
            "requests_today": k.requests_today if k.usage_day == today else 0,
            "created_at": _iso(k.created_at), "last_used_at": _iso(k.last_used_at)}


@manage.get("/keys")
async def list_keys(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    rows = await db.execute(select(OmniKey).where(OmniKey.user_id == user.id, OmniKey.revoked.is_(False))
                            .order_by(desc(OmniKey.created_at)))
    return [_key_out(k) for k in rows.scalars()]


@manage.post("/keys")
async def create_key(body: NewKey, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    n = (await db.execute(select(func.count()).select_from(OmniKey)
                          .where(OmniKey.user_id == user.id, OmniKey.revoked.is_(False)))).scalar()
    if n >= 10:
        raise HTTPException(400, "Up to 10 active Omni keys")
    raw = "omni-sk-" + secrets.token_urlsafe(32)
    k = OmniKey(user_id=user.id, name=(body.name or "My Omni key")[:80], prefix=raw[:14] + "…",
                key_hash=_hash(raw), daily_limit=max(0, body.daily_limit))
    db.add(k)
    await db.commit()
    return {"key": raw, **_key_out(k)}  # the full key is shown only once


@manage.delete("/keys/{key_id}")
async def revoke_key(key_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    k = await db.get(OmniKey, key_id)
    if not k or k.user_id != user.id:
        raise HTTPException(404, "Key not found")
    k.revoked = True
    await db.commit()
    return {"ok": True}


@manage.get("/usage")
async def usage(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    now = datetime.now(timezone.utc)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    base = select(OmniUsage).where(OmniUsage.user_id == user.id)
    today = (await db.execute(base.where(OmniUsage.created_at >= day0))).scalars().all()
    by: dict[str, dict] = {}
    for u in today:
        if u.status != "ok":
            continue
        b = by.setdefault(f"{u.provider}/{u.model}", {"model": f"{u.provider}/{u.model}", "requests": 0, "tokens": 0})
        b["requests"] += 1
        b["tokens"] += u.total_tokens
    week = (await db.execute(base.where(OmniUsage.created_at >= day0 - timedelta(days=6)))).scalars().all()
    days = {}
    for u in week:
        d = (u.created_at if u.created_at.tzinfo else u.created_at.replace(tzinfo=timezone.utc)).date().isoformat()
        x = days.setdefault(d, {"day": d, "requests": 0, "tokens": 0, "errors": 0})
        x["requests"] += 1
        x["tokens"] += u.total_tokens
        x["errors"] += u.status != "ok"
    recent = (await db.execute(base.order_by(desc(OmniUsage.created_at)).limit(25))).scalars().all()
    ok = [u for u in today if u.status == "ok"]
    return {
        "today": {"requests": len(today), "ok": len(ok), "errors": len(today) - len(ok),
                  "tokens": sum(u.total_tokens for u in today),
                  "avg_latency_ms": int(sum(u.latency_ms for u in ok) / len(ok)) if ok else 0,
                  "switches": sum(u.switches for u in today)},
        "by_model": sorted(by.values(), key=lambda b: -b["requests"]),
        "week": [days[d] for d in sorted(days)],
        "recent": [{"at": _iso(u.created_at), "requested": u.requested_model, "provider": u.provider, "model": u.model,
                    "tokens": u.total_tokens, "latency_ms": u.latency_ms, "status": u.status, "switches": u.switches,
                    "error": u.error[:200], "via": "playground" if u.key_id is None else "api"} for u in recent],
    }


@manage.get("/models")
async def dashboard_models(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return [{"id": "omni-auto"}] + await _available_models(db, user.id)


class Play(BaseModel):
    prompt: str
    model: str = "omni-auto"
    system: str = ""


@manage.post("/playground")
async def playground(body: Play, user: User = Depends(current_user)):
    msgs = ([{"role": "system", "content": body.system}] if body.system.strip() else []) + \
           [{"role": "user", "content": body.prompt}]
    started = time.monotonic()
    try:
        out = await _run_chat(user.id, None, {"messages": msgs, "model": body.model, "max_tokens": 800})
    except Exception as e:
        raise HTTPException(429 if isinstance(e, (AllKeysExhausted, BudgetExceeded)) else 400, str(e))
    r = out["res"]
    return {"text": r["text"], "provider": out["provider"], "provider_label": PROVIDERS.get(out["provider"], {}).get("label", ""),
            "model": out["model"], "key": out["key_label"], "switches": out["switches"], "tokens": r["total_tokens"],
            "latency_ms": int((time.monotonic() - started) * 1000)}
