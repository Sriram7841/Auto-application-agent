from dataclasses import dataclass, field
from datetime import datetime
from typing import Awaitable, Callable

from ..services.llm_engine import MATCH_SYSTEM


@dataclass
class RunContext:
    llm: object
    profile_json: str
    extra_facts: str
    roles: list[str]
    locations: list[str]
    min_score: int
    max_apply: int
    auto_submit: bool
    resume_path: str | None
    deadline: datetime
    log: Callable[[str], None]
    seen: Callable[[str, str], Awaitable[bool]]
    record: Callable[..., Awaitable[None]]
    applied: int = 0
    stats: dict = field(default_factory=dict)


async def score_job(ctx: RunContext, title: str, company: str, location: str, description: str) -> dict:
    user = (f"CANDIDATE PROFILE:\n{ctx.profile_json}\n\nTARGET ROLES: {', '.join(ctx.roles)}\n"
            f"PREFERRED LOCATIONS: {', '.join(ctx.locations)}\n\nJOB TITLE: {title}\nCOMPANY: {company}\n"
            f"LOCATION: {location}\n\nJOB DESCRIPTION:\n{description[:7000]}")
    d = await ctx.llm.complete_json(MATCH_SYSTEM, user, max_tokens=400)
    try:
        d["match_score"] = int(float(d.get("match_score", 0)))
    except (TypeError, ValueError):
        d["match_score"] = 0
    return d
