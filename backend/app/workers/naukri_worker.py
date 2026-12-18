"""Naukri worker: searches fresh jobs, scores them, applies with the in-site Apply button and answers
the recruiter chatbot questionnaire truthfully from the candidate profile."""
import re

from playwright.async_api import Page

from ..services.llm_engine import BudgetExceeded
from ..services.llm_pool import AllKeysExhausted
from .base import CheckpointError, answer_fields, pace, past
from .ai_navigator import apply_with_ai
from .common import RunContext, score_job


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def _check_wall(page: Page):
    if any(x in page.url for x in ("/nlogin", "/login", "captcha")):
        raise CheckpointError("Naukri asked for login - refresh your Naukri cookies in Settings")


async def verify_session(page: Page) -> bool:
    await page.goto("https://www.naukri.com/mnjuser/homepage", wait_until="domcontentloaded", timeout=45000)
    await page.wait_for_timeout(4000)
    return "mnjuser" in page.url and "login" not in page.url


async def scrape_profile_text(page: Page, url: str) -> str:
    await page.goto(url or "https://www.naukri.com/mnjuser/profile", wait_until="domcontentloaded", timeout=45000)
    await page.wait_for_timeout(3000)
    _check_wall(page)
    return (await page.inner_text("body"))[:15000]


async def _collect(page: Page, role: str, location: str) -> list[tuple[str, str]]:
    url = f"https://www.naukri.com/{_slug(role)}-jobs-in-{_slug(location)}?jobAge=1"
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)
    await page.wait_for_timeout(5000)
    out: list[tuple[str, str]] = []
    hrefs = await page.locator('a[href*="job-listings-"]').evaluate_all("els => els.map(e => e.href)")
    for h in hrefs:
        m = re.search(r"-(\d{8,})(?:\?|$)", h or "")
        if m and m.group(1) not in [x[0] for x in out]:
            out.append((m.group(1), h.split("?")[0]))
    return out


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


async def _chatbot(page: Page, ctx: RunContext, title: str) -> tuple[str, str]:
    drawer = '[class*="chatbot_Drawer"], [class*="chatbot_container"]'
    for _ in range(12):
        if past(ctx.deadline):
            return "failed", "Deadline reached mid-questionnaire"
        if await page.locator('text=/successfully applied|Applied to/i').count():
            return "applied", "Applied via Naukri questionnaire"
        if not await page.locator(drawer).count():
            break
        bot_msgs = page.locator(f'{drawer} [class*="botMsg"], {drawer} li[class*="bot"]')
        n = await bot_msgs.count()
        question = (await bot_msgs.nth(n - 1).inner_text()).strip() if n else ""
        chips = page.locator(f'{drawer} [class*="chatbot_Chip"], {drawer} .ssrc__radio-btn-container label, {drawer} [class*="multicheckbox"] label')
        options = [(await chips.nth(i).inner_text()).strip() for i in range(await chips.count())]
        field = {"key": "q", "kind": "radio" if options else "text", "label": question, "options": options, "filled": False, "required": True}
        ans = (await answer_fields(ctx.llm, ctx.profile_json, ctx.extra_facts, title, [field])).get("q")
        if ans in (None, "", "null"):
            return "needs_attention", f"Could not answer truthfully: {question[:120]}"
        if options:
            idx = next((i for i, o in enumerate(options) if o.lower() == str(ans).lower()), None)
            if idx is None:
                idx = next((i for i, o in enumerate(options) if str(ans).lower() in o.lower()), None)
            if idx is None:
                return "needs_attention", f"No matching option for: {question[:120]}"
            await chips.nth(idx).click()
        else:
            box = page.locator(f'{drawer} [contenteditable="true"], {drawer} input[type="text"]').first
            if not await box.count():
                return "needs_attention", "Unrecognised questionnaire input"
            await box.click()
            await box.fill(str(ans)) if await box.evaluate("e => e.tagName") == "INPUT" else await page.keyboard.type(str(ans), delay=40)
        save = page.locator(f'{drawer} [class*="sendMsg"], {drawer} button:has-text("Save")').first
        if await save.count():
            await save.click()
        await page.wait_for_timeout(2500)
    if await page.locator('text=/successfully applied|Applied to/i').count():
        return "applied", "Applied on Naukri"
    return "failed", "Questionnaire did not complete"


async def _apply(page: Page, ctx: RunContext, title: str) -> tuple[str, str]:
    if await page.locator('button:has-text("Apply on company site"), #company-site-button').count():
        return "skipped", "External application (company site)"
    if await page.locator('#already-applied, button:has-text("Applied")').count():
        return "skipped", "Already applied"
    btn = page.locator('#apply-button, button:has-text("Apply")').first
    if not await btn.count():
        return "skipped", "No Apply button"
    # AI-guided: reads the page and decides what to click/fill (handles the recruiter questionnaire too)
    return await apply_with_ai(page, ctx.llm, ctx.profile_json, ctx.extra_facts, title, ctx.resume_path,
                               ctx.auto_submit, ctx.log, deadline_check=lambda: past(ctx.deadline))


async def run(pages, ctx: RunContext):
    ctx.log("Naukri: searching fresh jobs")
    page = await pages.get()
    if not await verify_session(page):
        raise CheckpointError("Naukri session is not logged in - refresh your Naukri cookies in Settings")
    queue: list[tuple[str, str]] = []
    for role in ctx.roles or ["Software Engineer"]:
        for loc in ctx.locations or ["India"]:
            if past(ctx.deadline):
                break
            for jid, url in await _collect(page, role, loc):
                if jid not in [q[0] for q in queue] and not await ctx.seen("naukri", jid):
                    queue.append((jid, url))
            await pace(3, 7)
    ctx.log(f"Naukri: {len(queue)} new jobs found")
    for jid, url in queue:
        if past(ctx.deadline) or ctx.applied >= ctx.max_apply:
            break
        title = company = ""
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(3500)
            _check_wall(page)
            title = await _text(page, ["h1"])
            company = await _text(page, ['[class*="jd-header-comp-name"] a', '[class*="jd-header-comp-name"]'])
            location = await _text(page, ['[class*="location"]'])
            desc = await _text(page, ['[class*="job-desc"]', "section.job-desc", '[class*="dang-inner-html"]'])
            if not desc:
                desc = (await page.inner_text("body"))[:7000]
            m = await score_job(ctx, title, company, location, desc)
            score, why = m["match_score"], m.get("reasoning", "")
            if score < ctx.min_score or not m.get("should_apply", True):
                await ctx.record("naukri", jid, title, company, url, score, why, "low_score", "")
                ctx.log(f"Naukri: skip {title} @ {company} ({score})")
                continue
            status, detail = await _apply(page, ctx, title)
            await ctx.record("naukri", jid, title, company, url, score, why, status, detail)
            if status == "applied":
                ctx.applied += 1
            ctx.log(f"Naukri: {status} - {title} @ {company} ({score}) {detail}")
        except (CheckpointError, BudgetExceeded):
            raise
        except Exception as e:
            await ctx.record("naukri", jid, title, company, url, 0, "", "failed", str(e)[:300])
            ctx.log(f"Naukri: error on {jid}: {str(e)[:150]}")
        await pace()
