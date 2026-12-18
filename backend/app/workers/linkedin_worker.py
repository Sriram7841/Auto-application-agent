"""LinkedIn Easy Apply worker. Selectors are text/ARIA based where possible because LinkedIn's CSS
class names change often; if LinkedIn changes its UI, update the locators in this file."""
import asyncio
import random
import re
from html import unescape

import httpx
from urllib.parse import quote_plus

from playwright.async_api import Page

from ..services.llm_engine import BudgetExceeded
from ..services.llm_pool import AllKeysExhausted
from .base import CheckpointError, answer_fields, extract_fields, fill_fields, pace, past
from .ai_navigator import apply_with_ai
from .common import RunContext, score_job

DIALOG = 'div[role="dialog"]'


def _check_wall(page: Page):
    u = page.url
    if any(x in u for x in ("/checkpoint", "/authwall", "/login", "/uas/login", "/signup")):
        raise CheckpointError("LinkedIn asked for login/verification - refresh your li_at cookie in Settings")


async def verify_session(page: Page) -> bool:
    await page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=45000)
    await page.wait_for_timeout(3000)
    return not any(x in page.url for x in ("/checkpoint", "/authwall", "/login", "/uas/login"))


async def scrape_profile_text(page: Page, url: str) -> str:
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)
    await page.wait_for_timeout(2500)
    _check_wall(page)
    for _ in range(3):
        await page.mouse.wheel(0, 3000)
        await page.wait_for_timeout(800)
    main = page.locator("main").first
    txt = await (main.inner_text() if await main.count() else page.inner_text("body"))
    return txt[:15000]


async def _collect_ids(page: Page, role: str, location: str) -> list[str]:
    url = (f"https://www.linkedin.com/jobs/search/?keywords={quote_plus(role)}&location={quote_plus(location)}"
           f"&f_AL=true&f_TPR=r86400&sortBy=DD")
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)
    await page.wait_for_timeout(5000)
    _check_wall(page)
    ids: list[str] = []
    for _ in range(5):
        for v in await page.locator("[data-job-id]").evaluate_all("els => els.map(e => e.getAttribute('data-job-id'))"):
            if v and v.isdigit() and v not in ids:
                ids.append(v)
        for h in await page.locator('a[href*="/jobs/view/"]').evaluate_all("els => els.map(e => e.href)"):
            m = re.search(r"/jobs/view/(\d+)", h or "")
            if m and m.group(1) not in ids:
                ids.append(m.group(1))
        lst = page.locator(".jobs-search-results-list, .scaffold-layout__list > div").first
        if await lst.count():
            await lst.evaluate("e => e.scrollBy(0, 1500)")
        else:
            await page.mouse.wheel(0, 1500)
        await page.wait_for_timeout(1500)
    return ids


async def _text(page: Page, selectors: list[str]) -> str:
    for s in selectors:
        loc = page.locator(s).first
        if await loc.count():
            try:
                t = (await loc.inner_text(timeout=3000)).strip()
                if t:
                    return t
            except Exception:
                pass
    return ""


async def _discard(page: Page):
    try:
        await page.locator(f'{DIALOG} button[aria-label*="Dismiss"]').first.click(timeout=4000)
        await page.wait_for_timeout(1000)
        btn = page.locator('button:has-text("Discard")').first
        if await btn.count():
            await btn.click(timeout=4000)
    except Exception:
        pass


async def _easy_apply(page: Page, ctx: RunContext, title: str) -> tuple[str, str]:
    btn = page.locator('button.jobs-apply-button, button[aria-label*="Easy Apply"]').first
    if not await btn.count():
        return "skipped", "No Easy Apply button (already applied or external)"
    await btn.click(timeout=10000)
    await page.wait_for_timeout(2500)
    for step in range(15):
        if past(ctx.deadline):
            await _discard(page)
            return "failed", "Deadline reached mid-application"
        dialog = page.locator(DIALOG).first
        if not await dialog.count():
            break
        # resume upload if a file input is present and nothing is selected
        fi = page.locator(f'{DIALOG} input[type="file"]').first
        if ctx.resume_path and await fi.count():
            chosen = page.locator(f'{DIALOG} [aria-label*="Selected"], {DIALOG} .jobs-document-upload-redesign-card__container--selected')
            if not await chosen.count():
                try:
                    await fi.set_input_files(ctx.resume_path)
                    await page.wait_for_timeout(2500)
                except Exception:
                    pass
        fields = await extract_fields(page, DIALOG)
        if any(not f["filled"] for f in fields):
            answers = await answer_fields(ctx.llm, ctx.profile_json, ctx.extra_facts, title, fields)
            missing = await fill_fields(page, fields, answers)
            if missing:
                await _discard(page)
                return "needs_attention", "Could not answer truthfully: " + "; ".join(m[:80] for m in missing[:4])
        await pace(1.5, 4)
        submit = page.locator(f'{DIALOG} button[aria-label*="Submit application"]').first
        review = page.locator(f'{DIALOG} button[aria-label*="Review"]').first
        nxt = page.locator(f'{DIALOG} button[aria-label*="Continue to next step"], {DIALOG} button:has-text("Next")').first
        if await submit.count():
            if not ctx.auto_submit:
                await _discard(page)
                return "matched", "Dry run: form completed, not submitted"
            follow = page.locator(f'{DIALOG} label[for*="follow-company"]').first
            if await follow.count():
                try:
                    await follow.click(timeout=2000)
                except Exception:
                    pass
            await submit.click(timeout=10000)
            await page.wait_for_timeout(4000)
            try:
                await page.locator(f'{DIALOG} button[aria-label*="Dismiss"]').first.click(timeout=4000)
            except Exception:
                pass
            return "applied", "Submitted via Easy Apply"
        target = review if await review.count() else nxt
        if not await target.count():
            await _discard(page)
            return "failed", "Unrecognised Easy Apply step"
        await target.click(timeout=10000)
        await page.wait_for_timeout(2000)
        err = page.locator(f'{DIALOG} .artdeco-inline-feedback--error').first
        if await err.count() and step > 0:
            # one more pass will try to answer the flagged fields; repeated errors end the attempt
            fields2 = await extract_fields(page, DIALOG)
            if all(f["filled"] for f in fields2):
                await _discard(page)
                return "needs_attention", "Form validation error: " + (await err.inner_text())[:150]
    await _discard(page)
    return "failed", "Too many steps"


# ---------- lightweight discovery (no browser: plain HTTPS, ~1 MB of memory instead of ~400 MB) ----------
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
GUEST = "https://www.linkedin.com/jobs-guest/jobs/api"


def _clean(html: str) -> str:
    html = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html or "", flags=re.S | re.I)
    html = re.sub(r"<br\s*/?>|</(p|li|div|h\d)>", "\n", html, flags=re.I)
    txt = unescape(re.sub(r"<[^>]+>", " ", html))
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", txt)).strip()


def _first(pattern: str, html: str) -> str:
    m = re.search(pattern, html, re.S | re.I)
    return _clean(m.group(1)) if m else ""


async def _guest_search(client: httpx.AsyncClient, role: str, location: str, pages: int = 3) -> list[dict] | None:
    """Returns job cards, or None if LinkedIn refused (then the browser fallback is used)."""
    out: list[dict] = []
    for start in range(0, pages * 25, 25):
        r = await client.get(f"{GUEST}/seeMoreJobPostings/search", params={
            "keywords": role, "location": location, "f_AL": "true", "f_TPR": "r86400", "sortBy": "DD", "start": start})
        if r.status_code in (429, 999, 403):
            return out or None
        if r.status_code != 200 or not r.text.strip():
            break
        cards = re.split(r'<li[ >]', r.text)
        for c in cards:
            m = re.search(r"urn:li:jobPosting:(\d+)", c)
            if not m:
                continue
            out.append({"id": m.group(1),
                        "title": _first(r'base-search-card__title[^>]*>(.*?)</h3>', c),
                        "company": _first(r'base-search-card__subtitle[^>]*>(.*?)</h4>', c),
                        "location": _first(r'job-search-card__location[^>]*>(.*?)</span>', c)})
        await asyncio.sleep(random.uniform(2, 4))
    return out


async def _guest_detail(client: httpx.AsyncClient, jid: str) -> dict:
    r = await client.get(f"{GUEST}/jobPosting/{jid}")
    if r.status_code != 200:
        return {}
    h = r.text
    return {"title": _first(r'top-card-layout__title[^>]*>(.*?)</h\d>', h),
            "company": _first(r'topcard__org-name-link[^>]*>(.*?)</a>', h) or _first(r'topcard__flavor[^>]*>(.*?)</span>', h),
            "location": _first(r'topcard__flavor--bullet[^>]*>(.*?)</span>', h),
            "description": _first(r'show-more-less-html__markup[^>]*>(.*?)</div>', h)[:8000]}


def _http(cookies: list[dict]) -> httpx.AsyncClient:
    jar = httpx.Cookies()
    for c in cookies:
        jar.set(c["name"], c["value"], domain=c.get("domain", ".linkedin.com"))
    return httpx.AsyncClient(timeout=30, follow_redirects=False, cookies=jar,
                             headers={"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"})


async def _session_ok(client: httpx.AsyncClient) -> bool | None:
    """True = logged in, False = cookie expired, None = couldn't tell (LinkedIn blocked the check)."""
    try:
        r = await client.get("https://www.linkedin.com/feed/")
    except httpx.HTTPError:
        return None
    loc = r.headers.get("location", "")
    if r.status_code in (301, 302, 303) and any(x in loc for x in ("login", "authwall", "checkpoint", "signup")):
        return False
    if r.status_code == 200:
        return True
    return None


async def run(pages, ctx: RunContext):
    ctx.log("LinkedIn: checking session")
    async with _http(pages.cookies) as client:
        ok = await _session_ok(client)
        if ok is False:
            raise CheckpointError("LinkedIn session is not logged in - paste a fresh li_at cookie in Profile & Sessions")
        ctx.log("LinkedIn: session OK" if ok else "LinkedIn: session check inconclusive, continuing")

        jobs: dict[str, dict] = {}
        blocked = False
        for role in ctx.roles or ["Software Engineer"]:
            for loc in ctx.locations or ["India"]:
                if past(ctx.deadline):
                    break
                found = await _guest_search(client, role, loc)
                if found is None:
                    blocked = True
                    break
                new = 0
                for j in found:
                    if j["id"] not in jobs and not await ctx.seen("linkedin", j["id"]):
                        jobs[j["id"]] = j
                        new += 1
                ctx.log(f"LinkedIn: '{role}' in {loc}: {len(found)} Easy Apply jobs (24h), {new} new")
            if blocked:
                break

        if blocked and not jobs:  # fall back to the browser search
            ctx.log("LinkedIn: quick search was refused, using the browser instead")
            page = await pages.get()
            if not await verify_session(page):
                raise CheckpointError("LinkedIn session is not logged in - paste a fresh li_at cookie in Profile & Sessions")
            for role in ctx.roles or ["Software Engineer"]:
                for loc in ctx.locations or ["India"]:
                    for jid in await _collect_ids(page, role, loc):
                        if jid not in jobs and not await ctx.seen("linkedin", jid):
                            jobs[jid] = {"id": jid, "title": "", "company": "", "location": ""}
            await pages.close()
        ctx.log(f"LinkedIn: {len(jobs)} new jobs to check")
        if not jobs:
            ctx.log("LinkedIn: nothing new right now. Try broader roles/locations, or a time when new jobs are posted.")

        for jid, j in jobs.items():
            if past(ctx.deadline) or ctx.applied >= ctx.max_apply:
                break
            url = f"https://www.linkedin.com/jobs/view/{jid}/"
            title, company = j.get("title", ""), j.get("company", "")
            score, why = 0, ""
            try:
                d = await _guest_detail(client, jid)
                title, company = d.get("title") or title, d.get("company") or company
                desc = d.get("description", "")
                if not desc:  # description not available without the browser
                    page = await pages.get()
                    await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    await page.wait_for_timeout(2500)
                    _check_wall(page)
                    title = title or await _text(page, ["h1"])
                    desc = await _text(page, ["#job-details", ".jobs-description__content"]) or \
                        (await page.locator("body").inner_text(timeout=10000))[:6000]
                m = await score_job(ctx, title, company, d.get("location") or j.get("location", ""), desc)
                score, why = m["match_score"], m.get("reasoning", "")
                if score < ctx.min_score or not m.get("should_apply", True):
                    await ctx.record("linkedin", jid, title, company, url, score, why, "low_score", "")
                    ctx.log(f"LinkedIn: skip ({score}) {title} @ {company}")
                    await asyncio.sleep(random.uniform(1, 3))
                    continue
                ctx.log(f"LinkedIn: match ({score}) {title} @ {company} - applying (AI-guided)")
                page = await pages.get()
                await page.goto(url, wait_until="domcontentloaded", timeout=60000)
                await page.wait_for_timeout(5000)  # LinkedIn is slow to render on small servers
                _check_wall(page)
                status, detail = await apply_with_ai(
                    page, ctx.llm, ctx.profile_json, ctx.extra_facts, f"{title} at {company}", ctx.resume_path,
                    ctx.auto_submit, ctx.log, deadline_check=lambda: past(ctx.deadline))
                await ctx.record("linkedin", jid, title, company, url, score, why, status, detail)
                if status == "applied":
                    ctx.applied += 1
                ctx.log(f"LinkedIn: {status} - {title} @ {company} ({score}) {detail}")
                await pages.close()  # free the browser's memory between applications
                await pace()
            except (CheckpointError, BudgetExceeded, AllKeysExhausted):
                raise
            except Exception as e:  # keep going on per-job errors
                await ctx.record("linkedin", jid, title, company, url, score, why, "failed", str(e)[:300])
                ctx.log(f"LinkedIn: error on {title or jid}: {str(e)[:150]} (will retry next run)")
                await pages.close()
