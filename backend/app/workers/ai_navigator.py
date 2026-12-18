"""AI-driven browser navigation for job applications.

Instead of hard-coding where buttons are, each step:
  1. reads the page: every visible button, link and form field (with its label, options and value),
     plus any dialog title and error messages;
  2. sends that compact list + the candidate profile to the user's AI model;
  3. the model replies with the next actions (click / fill / select / check / upload resume) and a status;
  4. the actions are performed, and the loop repeats until the application is sent or cannot continue.
Works on any layout, so LinkedIn/Naukri redesigns don't break it."""
import asyncio
import json
import re

from playwright.async_api import Page

SNAPSHOT_JS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = el => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && st.visibility !== 'hidden' && st.display !== 'none'; };
  const dialogs = [...document.querySelectorAll('[role=dialog],[aria-modal=true],dialog[open]')].filter(vis);
  const root = dialogs.length ? dialogs[dialogs.length - 1] : document.body;
  const labelOf = el => {
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    const lb = el.getAttribute('aria-labelledby');
    if (lb) { const t = lb.split(' ').map(id => document.getElementById(id)).filter(Boolean).map(x => x.innerText).join(' '); if (clean(t)) return clean(t); }
    if (el.labels && el.labels.length) return clean(el.labels[0].innerText);
    const fs = el.closest('fieldset'); if (fs && fs.querySelector('legend')) return clean(fs.querySelector('legend').innerText);
    const wrap = el.closest('label'); if (wrap) return clean(wrap.innerText);
    return clean(el.placeholder || el.name || '');
  };
  const sel = 'button, a[href], input, textarea, select, [role=button], [role=radio], [role=checkbox], [role=combobox], [role=option], [contenteditable=true]';
  const out = []; let n = 0;
  document.querySelectorAll('[data-aa-n]').forEach(e => e.removeAttribute('data-aa-n'));
  for (const el of root.querySelectorAll(sel)) {
    const type = (el.type || '').toLowerCase();
    if (['hidden', 'submit', 'image', 'reset'].includes(type) && el.tagName === 'INPUT' && type !== 'submit') continue;
    const box = type === 'radio' || type === 'checkbox' || ['radio', 'checkbox'].includes(el.getAttribute('role'));
    // custom radios/checkboxes hide the real input: count them visible when their label is visible
    const shown = vis(el) || (box && ((el.labels && [...el.labels].some(vis)) || (el.closest('label') && vis(el.closest('label')))));
    if (type !== 'file' && !shown) continue;
    if (type === 'file' && el.closest('[role=dialog]') === null && root !== document.body) continue;
    if (el.disabled) continue;
    const tag = el.tagName.toLowerCase();
    let text = clean(el.innerText || el.value || '').slice(0, 90);
    if (tag === 'a' && !text && !el.getAttribute('aria-label')) continue;
    const item = { id: ++n, tag, type: type || el.getAttribute('role') || '', text, label: labelOf(el).slice(0, 140) };
    if (tag === 'select') { item.options = [...el.options].map(o => clean(o.text)).slice(0, 25); item.value = clean(el.options[el.selectedIndex]?.text || ''); }
    else if (type === 'radio' || type === 'checkbox') { item.checked = el.checked; item.label = labelOf(el).slice(0, 140);
      const g = el.closest('fieldset'); if (g && g.querySelector('legend')) item.question = clean(g.querySelector('legend').innerText).slice(0, 160); }
    else if (['input', 'textarea'].includes(tag)) { item.value = clean(el.value).slice(0, 60); }
    if (el.required || el.getAttribute('aria-required') === 'true') item.required = true;
    if (tag === 'a') item.href = (el.getAttribute('href') || '').slice(0, 80);
    el.setAttribute('data-aa-n', String(n));
    out.push(item);
    if (n >= 90) break;
  }
  const errors = [...root.querySelectorAll('[role=alert], .artdeco-inline-feedback--error, [class*=error]')]
    .filter(vis).map(e => clean(e.innerText)).filter(Boolean).slice(0, 6);
  const heading = clean((root.querySelector('h1, h2, h3') || {}).innerText || '').slice(0, 150);
  const text = clean(root.innerText).slice(0, 900);
  return { url: location.href, title: document.title, in_dialog: dialogs.length > 0, heading, errors, text, elements: out };
}
"""

NAV_SYSTEM = """You control a web browser to submit ONE job application for a candidate. You get the current page:
its URL, title, visible text excerpt, error messages, and a numbered list of interactive elements.

Reply with JSON: {"actions": [...], "status": "...", "reason": "short explanation"}
actions (up to 8, performed in order on THIS page; use the element "id"):
  {"do":"click","id":N} | {"do":"fill","id":N,"value":"text"} | {"do":"select","id":N,"value":"exact option text"}
  {"do":"check","id":N} (radio/checkbox) | {"do":"upload_resume","id":N} (file input) | {"do":"scroll"} | {"do":"wait"}
status: "continue" (more steps after these actions) | "submitted" (the page confirms the application was sent)
  | "ready_to_submit" (only the final Submit remains and SUBMIT_ALLOWED is false) | "already_applied"
  | "external" (only a company-website apply is offered) | "need_human" (a required answer is not supported by
  the profile, or a login/CAPTCHA/verification appears) | "cannot_apply" (no way to apply on this page).

Rules:
- Goal: start the in-site application (e.g. "Easy Apply" / "Apply"), fill every required field, go through
  Next/Continue/Review, then Submit - but only click the final Submit/Send application button if SUBMIT_ALLOWED is true.
- Answer ONLY from the candidate profile and extra facts. Never invent experience, numbers, salary, visas or legal
  status. If a required answer is unknown, return status "need_human" and name the question in "reason".
- Keep fields that are already correctly filled. Choose options by their exact text.
- Never click: follow/connect/message buttons, ads, premium/upsell, "save job", sign-out, or anything that pays.
  Never type passwords. A login page, CAPTCHA or security check => "need_human".
- Prefer the element inside the dialog when a dialog is open. Be concise."""


async def snapshot(page: Page) -> dict:
    try:
        return await page.evaluate(SNAPSHOT_JS)
    except Exception as e:
        return {"url": page.url, "title": "", "in_dialog": False, "heading": "", "errors": [str(e)[:120]],
                "text": "", "elements": []}


def _compact(snap: dict) -> str:
    els = []
    for e in snap["elements"]:
        d = {k: v for k, v in e.items() if v not in ("", None, False, [])}
        els.append(d)
    return json.dumps({k: snap[k] for k in ("url", "title", "in_dialog", "heading", "errors", "text")}
                      | {"elements": els}, ensure_ascii=False, separators=(",", ":"))


def _best(options: list[str], value: str) -> int | None:
    v = str(value).strip().lower()
    for i, o in enumerate(options):
        if o.strip().lower() == v:
            return i
    for i, o in enumerate(options):
        if v and (v in o.lower() or o.lower() in v) and o.strip():
            return i
    return None


async def _act(page: Page, a: dict, snap: dict, resume_path: str | None) -> str:
    do, n = a.get("do"), a.get("id")
    if do == "wait":
        await page.wait_for_timeout(2500)
        return "waited"
    if do == "scroll":
        await page.mouse.wheel(0, 900)
        return "scrolled"
    el = next((e for e in snap["elements"] if e["id"] == n), None)
    if el is None:
        return f"unknown element {n}"
    loc = page.locator(f'[data-aa-n="{n}"]').first
    if do == "click":
        try:
            await loc.scroll_into_view_if_needed(timeout=4000)
        except Exception:
            pass
        try:
            await loc.click(timeout=8000)
        except Exception:  # covered by an overlay or still animating: trigger it directly
            await loc.evaluate("e => e.click()")
        return f"clicked '{el.get('text') or el.get('label')}'"
    if do == "fill":
        val = str(a.get("value", ""))
        await loc.fill(val, timeout=8000)
        await page.wait_for_timeout(700)
        sugg = page.locator('[role="listbox"] [role="option"]').first  # typeahead (city etc.)
        if await sugg.count() and await sugg.is_visible():
            await sugg.click()
        return f"filled '{el.get('label')}'"
    if do == "select":
        idx = _best(el.get("options", []), a.get("value", ""))
        if idx is None:
            return f"no option '{a.get('value')}'"
        await loc.select_option(index=idx, timeout=8000)
        return f"selected '{el['options'][idx]}'"
    if do == "check":
        try:
            await loc.check(timeout=5000)
        except Exception:  # real input hidden behind a styled label: click the label instead
            await loc.evaluate("e => { const t = (e.labels && e.labels[0]) || e.closest('label') || e; t.click(); }")
            await page.wait_for_timeout(300)
        return f"checked '{el.get('label')}'"
    if do == "upload_resume":
        if not resume_path:
            return "no resume file"
        target = loc if el.get("type") == "file" else page.locator('input[type="file"]').first
        await target.set_input_files(resume_path, timeout=10000)
        await page.wait_for_timeout(2500)
        return "uploaded resume"
    return f"ignored '{do}'"


FINAL = re.compile(r"\bsubmit\b|send application|submit application|apply now and send", re.I)
SUCCESS = re.compile(r"application (was )?sent|application submitted|successfully applied|you applied|applied to|"
                     r"your application has been", re.I)


async def apply_with_ai(page: Page, llm, profile_json: str, extra_facts: str, job_title: str,
                        resume_path: str | None, submit_allowed: bool, log, max_steps: int = 14,
                        deadline_check=None) -> tuple[str, str]:
    """Returns (status, detail): applied | matched (dry run) | already_applied | skipped | needs_attention | failed."""
    history: list[str] = []
    last_sig, same = None, 0
    for step in range(1, max_steps + 1):
        if deadline_check and deadline_check():
            return "failed", "Time window ended mid-application"
        await page.wait_for_timeout(1500)
        snap = await snapshot(page)
        if SUCCESS.search(snap.get("text", "")) and step > 1:
            return "applied", "Application sent (confirmed on page)"
        sig = (snap["url"], len(snap["elements"]), snap["heading"], tuple(snap["errors"]))
        same = same + 1 if sig == last_sig else 0
        last_sig = sig
        if same >= 3:
            return "failed", f"Stuck on the same step ({snap['heading'] or snap['title']})"
        user = (f"SUBMIT_ALLOWED: {str(submit_allowed).lower()}\nJOB: {job_title}\n"
                f"CANDIDATE PROFILE: {profile_json}\nEXTRA FACTS: {extra_facts or '(none)'}\n"
                f"PREVIOUS STEPS: {' | '.join(history[-8:]) or '(none)'}\n\nPAGE: {_compact(snap)}")
        plan = await llm.complete_json(NAV_SYSTEM, user, max_tokens=900)
        status = plan.get("status", "continue")
        reason = str(plan.get("reason", ""))[:200]
        actions = plan.get("actions") or []
        done = []
        if not submit_allowed:
            for a in actions:
                el = next((e for e in snap["elements"] if e["id"] == a.get("id")), {}) if a.get("do") == "click" else {}
                if FINAL.search(f"{el.get('text', '')} {el.get('label', '')}"):
                    log(f"  AI step {step}: reached the final Submit - dry run, not submitting")
                    return "matched", "Dry run: form completed, not submitted"
        for a in actions[:8]:
            try:
                done.append(await _act(page, a, snap, resume_path))
            except Exception as e:
                done.append(f"failed {a.get('do')} #{a.get('id')}: {str(e).splitlines()[0][:80]}")
                break
        history.append(f"step {step}: {', '.join(done) or 'no action'} ({status}: {reason})")
        log(f"  AI step {step}: {', '.join(done)[:160] or 'no action'} -> {status}" + (f" ({reason[:90]})" if reason else ""))
        if status == "submitted":
            await page.wait_for_timeout(2500)
            return "applied", "Application sent"
        if status == "ready_to_submit":
            return "matched", "Dry run: form completed, not submitted"
        if status == "already_applied":
            return "skipped", "Already applied"
        if status == "external":
            return "skipped", "Only a company-website application is offered"
        if status == "need_human":
            return "needs_attention", reason or "Needs your input"
        if status == "cannot_apply":
            return "failed", reason or "No way to apply on this page"
        if not actions:
            return "failed", reason or "AI found nothing to do"
    return "failed", "Too many steps"
