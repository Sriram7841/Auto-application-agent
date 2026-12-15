"""Unified LLM layer. Accepts any API key: Gemini, Anthropic, or any OpenAI-compatible endpoint
(OpenAI, Groq, OpenRouter, DeepSeek, Together, Mistral, local Ollama...). Uses plain HTTPS calls so
no provider SDK version drift can break the agent."""
import json
import re

import httpx

PROVIDERS = {
    "gemini": {"label": "Google Gemini (AI Studio)", "model": "gemini-flash-latest", "base": "https://generativelanguage.googleapis.com/v1beta"},
    "anthropic": {"label": "Anthropic Claude", "model": "claude-haiku-5-5", "base": "https://api.anthropic.com/v1"},
    "openai": {"label": "OpenAI", "model": "gpt-5-mini", "base": "https://api.openai.com/v1"},
    "groq": {"label": "Groq", "model": "llama-3.3-70b-versatile", "base": "https://api.groq.com/openai/v1"},
    "openrouter": {"label": "OpenRouter", "model": "openrouter/auto", "base": "https://openrouter.ai/api/v1"},
    "xai": {"label": "xAI Grok", "model": "grok-3-mini", "base": "https://api.x.ai/v1"},
    "custom": {"label": "Custom OpenAI-compatible", "model": "", "base": ""},
}


def detect_provider(api_key: str, base_url: str = "") -> str:
    k = (api_key or "").strip()
    if base_url:
        return "custom"
    if k.startswith("AIza"):
        return "gemini"
    if k.startswith("sk-ant-"):
        return "anthropic"
    if k.startswith("sk-or-"):
        return "openrouter"
    if k.startswith("gsk_"):
        return "groq"
    if k.startswith("xai-"):
        return "xai"
    if k.startswith("sk-"):
        return "openai"
    return "custom"


class BudgetExceeded(Exception):
    pass


class LLMError(Exception):
    pass


def extract_json(text: str):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise LLMError(f"Model did not return JSON: {text[:200]}")


class LLMEngine:
    def __init__(self, api_key: str, provider: str = "", model: str = "", base_url: str = "",
                 budget_remaining: int | None = None):
        self.api_key = api_key.strip()
        self.provider = provider or detect_provider(api_key, base_url)
        meta = PROVIDERS.get(self.provider, PROVIDERS["custom"])
        self.model = model or meta["model"]
        self.base_url = (base_url or meta["base"]).rstrip("/")
        self.tokens_used = 0
        self.budget_remaining = budget_remaining
        if not self.base_url:
            raise LLMError("Unknown key type: set a Base URL (OpenAI-compatible) and model name in Settings.")
        if not self.model:
            raise LLMError("Set a model name for your custom endpoint in Settings.")

    def _charge(self, n: int):
        self.tokens_used += int(n or 0)

    def _check_budget(self):
        if self.budget_remaining is not None and self.tokens_used >= self.budget_remaining:
            raise BudgetExceeded("Daily token budget reached")

    async def complete(self, system: str, user: str, want_json: bool = True, max_tokens: int = 2048) -> str:
        self._check_budget()
        async with httpx.AsyncClient(timeout=90) as c:
            if self.provider == "gemini":
                body = {
                    "systemInstruction": {"parts": [{"text": system}]},
                    "contents": [{"role": "user", "parts": [{"text": user}]}],
                    "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_tokens},
                }
                if want_json:
                    body["generationConfig"]["responseMimeType"] = "application/json"
                r = await c.post(f"{self.base_url}/models/{self.model}:generateContent",
                                 headers={"x-goog-api-key": self.api_key}, json=body)
                self._raise(r)
                d = r.json()
                self._charge(d.get("usageMetadata", {}).get("totalTokenCount", 0))
                parts = d.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                return "".join(p.get("text", "") for p in parts)

            if self.provider == "anthropic":
                r = await c.post(f"{self.base_url}/messages", headers={
                    "x-api-key": self.api_key, "anthropic-version": "2023-06-01", "content-type": "application/json",
                }, json={
                    "model": self.model, "max_tokens": max_tokens, "temperature": 0.2,
                    "system": system + ("\nRespond with a single JSON object only." if want_json else ""),
                    "messages": [{"role": "user", "content": user}],
                })
                self._raise(r)
                d = r.json()
                u = d.get("usage", {})
                self._charge(u.get("input_tokens", 0) + u.get("output_tokens", 0))
                return "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")

            # OpenAI-compatible
            headers = {"Authorization": f"Bearer {self.api_key}"}
            if self.provider == "openrouter":
                headers["X-Title"] = "AutoApply-Agent"
            body = {"model": self.model, "messages": [
                {"role": "system", "content": system + ("\nRespond with a single JSON object only." if want_json else "")},
                {"role": "user", "content": user}]}
            if want_json:
                body["response_format"] = {"type": "json_object"}
            r = await c.post(f"{self.base_url}/chat/completions", headers=headers, json=body)
            if r.status_code == 400 and want_json:  # some endpoints reject response_format
                body.pop("response_format", None)
                r = await c.post(f"{self.base_url}/chat/completions", headers=headers, json=body)
            self._raise(r)
            d = r.json()
            self._charge(d.get("usage", {}).get("total_tokens", 0))
            return d["choices"][0]["message"]["content"] or ""

    async def complete_json(self, system: str, user: str, max_tokens: int = 2048) -> dict:
        return extract_json(await self.complete(system, user, True, max_tokens))

    @staticmethod
    def _raise(r: httpx.Response):
        if r.status_code >= 400:
            try:
                msg = json.dumps(r.json())[:400]
            except Exception:
                msg = r.text[:400]
            raise LLMError(f"LLM API error {r.status_code}: {msg}")


# ---------- Prompts ----------

PROFILE_SYSTEM = """You turn a job seeker's resume and profile pages into a structured JSON profile.
Use ONLY facts present in the inputs. Use null for anything not stated. Never invent numbers.
Return JSON with keys: full_name, email, phone, headline, summary, current_title, current_company,
total_experience_years (number|null), skills (list of strings), current_ctc, expected_ctc, notice_period,
current_location, preferred_locations (list), education (list of {degree, institution, year}),
experience (list of {title, company, start, end, highlights}), certifications (list), languages (list),
work_authorization, links (object)."""

MATCH_SYSTEM = """You are a strict technical recruiter scoring how well a candidate fits a job.
Score 0-100 using skills overlap, seniority/experience fit, location fit and role fit.
Return JSON: {"match_score": int, "should_apply": bool, "reasoning": "one or two sentences"}"""

ANSWER_SYSTEM = """You fill job application form questions for a candidate, using ONLY the candidate profile
and extra facts provided. Rules:
- Be truthful. If the profile does not support an answer, return null for that question. Never fabricate
  experience, skills, certifications, salaries or legal status.
- For numeric questions (years of experience with X) give a whole number derived from the profile; use 0 only
  if the profile clearly shows no experience with X.
- For choice questions, answer with the exact text of one of the given options.
- For yes/no questions answer "Yes" or "No".
Return JSON: {"answers": {"<question id>": "<answer or null>"}}"""
