"""LinkedIn Easy Apply worker. Selectors are text/ARIA based where possible because LinkedIn's CSS
class names change often; if LinkedIn changes its UI, update the locators in this file."""
import re
from urllib.parse import quote_plus

from playwright.async_api import Page

from ..services.llm_engine import BudgetExceeded
from .base import CheckpointError, answer_fields, extract_fields, fill_fields, pace, past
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
    await page.wait_for_timeout(4000)
    _check_wall(page)
    for _ in range(4):
        await page.mouse.wheel(0, 2500)
        await page.wait_for_timeout(1200)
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


async def run(page: Page, ctx: RunContext):
    ctx.log("LinkedIn: searching Easy Apply jobs")
    ok = await verify_session(page)
    if not ok:
        raise CheckpointError("LinkedIn session is not logged in - refresh your li_at cookie in Settings")
    queue: list[str] = []
    for role in ctx.roles or ["Software Engineer"]:
        for loc in ctx.locations or ["India"]:
            if past(ctx.deadline):
                break
            for jid in await _collect_ids(page, role, loc):
                if jid not in queue and not await ctx.seen("linkedin", jid):
                    queue.append(jid)
            await pace(3, 7)
    ctx.log(f"LinkedIn: {len(queue)} new jobs found")
    for jid in queue:
        if past(ctx.deadline) or ctx.applied >= ctx.max_apply:
            break
        url = f"https://www.linkedin.com/jobs/view/{jid}/"
        title = company = ""
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(3500)
            _check_wall(page)
            more = page.locator('button[aria-label*="see more description"], button:has-text("See more")').first
            if await more.count():
                try:
                    await more.click(timeout=2000)
                except Exception:
                    pass
            title = await _text(page, ["h1", ".job-details-jobs-unified-top-card__job-title"])
            company = await _text(page, [".job-details-jobs-unified-top-card__company-name", 'a[href*="/company/"]'])
            location = await _text(page, [".job-details-jobs-unified-top-card__primary-description-container",
                                          ".job-details-jobs-unified-top-card__tertiary-description-container"])
            desc = await _text(page, ["#job-details", ".jobs-description__content", ".jobs-box__html-content"])
            if not desc:
                desc = (await page.inner_text("main"))[:7000]
            m = await score_job(ctx, title, company, location, desc)
            score, why = m["match_score"], m.get("reasoning", "")
            if score < ctx.min_score or not m.get("should_apply", True):
                await ctx.record("linkedin", jid, title, company, url, score, why, "low_score", "")
                ctx.log(f"LinkedIn: skip {title} @ {company} ({score})")
                continue
            status, detail = await _easy_apply(page, ctx, title)
            await ctx.record("linkedin", jid, title, company, url, score, why, status, detail)
            if status == "applied":
                ctx.applied += 1
            ctx.log(f"LinkedIn: {status} - {title} @ {company} ({score}) {detail}")
        except (CheckpointError, BudgetExceeded):
            raise
        except Exception as e:  # keep going on per-job errors
            await ctx.record("linkedin", jid, title, company, url, 0, "", "failed", str(e)[:300])
            ctx.log(f"LinkedIn: error on {jid}: {str(e)[:150]}")
        await pace()
