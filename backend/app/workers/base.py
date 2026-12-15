"""Shared Playwright helpers: cookie parsing, browser context, pacing, form extraction/filling."""
import asyncio
import json
import random
from datetime import datetime
from typing import Callable

from playwright.async_api import BrowserContext, Page

from ..config import IST, get_settings

DOMAINS = {"linkedin": ".linkedin.com", "naukri": ".naukri.com"}


def parse_cookies(platform: str, raw: str) -> list[dict]:
    """Accepts: a bare li_at value, a 'k=v; k2=v2' Cookie header, a JSON list of cookies,
    or a Playwright storage_state.json ({"cookies": [...]})."""
    raw = (raw or "").strip()
    domain = DOMAINS[platform]
    if not raw:
        raise ValueError("Empty cookie input")
    if raw[0] in "[{":
        data = json.loads(raw)
        items = data.get("cookies", []) if isinstance(data, dict) else data
        out = []
        for c in items:
            if not c.get("name"):
                continue
            ck = {"name": c["name"], "value": str(c.get("value", "")),
                  "domain": c.get("domain") or domain, "path": c.get("path") or "/",
                  "secure": bool(c.get("secure", True)), "httpOnly": bool(c.get("httpOnly", False))}
            if c.get("expires") or c.get("expirationDate"):
                ck["expires"] = float(c.get("expires") or c.get("expirationDate"))
            ss = c.get("sameSite")
            if ss in ("Strict", "Lax", "None"):
                ck["sameSite"] = ss
            out.append(ck)
        if not out:
            raise ValueError("No cookies found in JSON")
        return out
    if "=" not in raw:
        if platform != "linkedin":
            raise ValueError("For Naukri paste the full Cookie header or a cookies JSON export")
        raw = f"li_at={raw}"
    out = []
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            out.append({"name": k.strip(), "value": v.strip().strip('"'), "domain": domain, "path": "/",
                        "secure": True, "httpOnly": False})
    return out


async def new_context(browser, cookies: list[dict]) -> BrowserContext:
    ctx = await browser.new_context(locale="en-IN", timezone_id="Asia/Kolkata",
                                    viewport={"width": 1366, "height": 900})
    await ctx.add_cookies(cookies)
    return ctx


async def pace(lo: float | None = None, hi: float | None = None):
    s = get_settings()
    await asyncio.sleep(random.uniform(lo if lo is not None else s.min_delay, hi if hi is not None else s.max_delay))


def past(deadline: datetime) -> bool:
    return datetime.now(IST) >= deadline


class CheckpointError(Exception):
    """Login wall / security checkpoint / CAPTCHA. The agent stops and asks the user to refresh the session."""


EXTRACT_JS = r"""
(root) => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const labelOf = el => {
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    if (el.id) { const l = root.ownerDocument.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return clean(l.innerText); }
    const fs = el.closest('fieldset'); if (fs) { const lg = fs.querySelector('legend'); if (lg) return clean(lg.innerText); }
    const wrap = el.closest('label'); if (wrap) return clean(wrap.innerText);
    const grp = el.closest('div'); if (grp) { const l = grp.querySelector('label, span'); if (l) return clean(l.innerText); }
    return clean(el.placeholder || el.name || '');
  };
  const out = []; const seen = new Set(); let i = 0;
  root.querySelectorAll('input, textarea, select').forEach(el => {
    const t = (el.type || el.tagName).toLowerCase();
    if (['hidden','submit','button','file','search','image','reset'].includes(t)) return;
    const visible = !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
    if (!visible && t !== 'radio' && t !== 'checkbox') return;
    if (t === 'radio') {
      if (seen.has('r:' + el.name)) return; seen.add('r:' + el.name);
      const group = Array.from(root.querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`));
      const opts = group.map(r => { const l = r.id && root.ownerDocument.querySelector(`label[for="${CSS.escape(r.id)}"]`); return clean(l ? l.innerText : r.value); });
      const key = 'aa' + (i++); group.forEach((r, j) => r.setAttribute('data-aa', key + '_' + j));
      const fs = el.closest('fieldset'); const lg = fs && fs.querySelector('legend');
      const gl = lg ? clean(lg.innerText) : (fs && fs.getAttribute('aria-label')) || clean((el.closest('[role=radiogroup]') || {}).ariaLabel || '') || labelOf(el);
      out.push({key, kind: 'radio', label: gl, options: opts, filled: group.some(r => r.checked), required: true});
      return;
    }
    const key = 'aa' + (i++); el.setAttribute('data-aa', key);
    if (el.tagName === 'SELECT') {
      const opts = Array.from(el.options).map(o => clean(o.text));
      const v = clean(el.options[el.selectedIndex] ? el.options[el.selectedIndex].text : '');
      out.push({key, kind: 'select', label: labelOf(el), options: opts, filled: !!v && !/^select/i.test(v), required: true});
    } else if (t === 'checkbox') {
      out.push({key, kind: 'checkbox', label: labelOf(el), options: [], filled: el.checked, required: el.required || el.getAttribute('aria-required') === 'true'});
    } else {
      out.push({key, kind: el.tagName === 'TEXTAREA' ? 'textarea' : t, label: labelOf(el), options: [], filled: !!el.value, required: el.required || el.getAttribute('aria-required') === 'true'});
    }
  });
  return out;
}
"""


async def extract_fields(page: Page, root_selector: str) -> list[dict]:
    root = page.locator(root_selector).first
    if not await root.count():
        return []
    return await root.evaluate(EXTRACT_JS)


def _best_option(answer: str, options: list[str]) -> int | None:
    a = str(answer).strip().lower()
    for i, o in enumerate(options):
        if o.strip().lower() == a:
            return i
    for i, o in enumerate(options):
        ol = o.strip().lower()
        if ol and (a in ol or ol in a):
            return i
    return None


async def fill_fields(page: Page, fields: list[dict], answers: dict) -> list[str]:
    """Fill fields from answers. Returns labels of required fields left unanswered."""
    missing = []
    for f in fields:
        if f["filled"]:
            continue
        ans = answers.get(f["key"])
        if ans is None or str(ans).strip() == "" or str(ans).lower() == "null":
            if f["required"] and f["kind"] != "checkbox":
                missing.append(f["label"])
            continue
        try:
            if f["kind"] == "radio":
                idx = _best_option(ans, f["options"])
                if idx is None:
                    missing.append(f["label"]); continue
                await page.locator(f'[data-aa="{f["key"]}_{idx}"]').check(force=True)
            elif f["kind"] == "select":
                idx = _best_option(ans, f["options"])
                if idx is None:
                    missing.append(f["label"]); continue
                await page.locator(f'[data-aa="{f["key"]}"]').select_option(index=idx)
            elif f["kind"] == "checkbox":
                if str(ans).lower() in ("yes", "true", "1", "checked"):
                    await page.locator(f'[data-aa="{f["key"]}"]').check(force=True)
            else:
                loc = page.locator(f'[data-aa="{f["key"]}"]')
                await loc.fill(str(ans))
                # typeahead (e.g. city) suggestions
                await asyncio.sleep(1)
                sugg = page.locator('[role="listbox"] [role="option"]').first
                if await sugg.count() and await sugg.is_visible():
                    await sugg.click()
        except Exception:
            missing.append(f["label"])
    return missing


async def answer_fields(llm, profile_json: str, extra_facts: str, job_title: str, fields: list[dict]) -> dict:
    from ..services.llm_engine import ANSWER_SYSTEM
    todo = [{"id": f["key"], "question": f["label"], "type": f["kind"], "options": f["options"]}
            for f in fields if not f["filled"]]
    if not todo:
        return {}
    user = (f"JOB: {job_title}\n\nCANDIDATE PROFILE JSON:\n{profile_json}\n\nEXTRA FACTS FROM CANDIDATE:\n"
            f"{extra_facts or '(none)'}\n\nQUESTIONS:\n{json.dumps(todo, ensure_ascii=False)}")
    data = await llm.complete_json(ANSWER_SYSTEM, user, max_tokens=1500)
    return data.get("answers", {}) or {}


LogFn = Callable[[str], None]
