"""Unified LLM layer. Accepts practically any API key:
Google AI Studio (Gemini), Anthropic Claude, OpenAI, Groq, OpenRouter, xAI, DeepSeek, Mistral, Together,
Cerebras, Fireworks, Perplexity, or any OpenAI-compatible endpoint (base URL + model).

How a key is resolved:
1. Explicit provider chosen by the user wins.
2. Otherwise the key prefix is used (AIza, sk-ant-, gsk_, sk-or-, xai-, ...).
3. Ambiguous keys (plain "sk-..." or no prefix) are probed against candidate providers' /models endpoints.
4. If no model is set, the best available model is picked from the provider's live model list, so a
   retired default model name can never break the app.
Plain HTTPS calls are used, so no provider SDK version drift can break the agent."""
import json
import logging
import re

import httpx

log = logging.getLogger("autoapply.llm")

PROVIDERS = {
    "gemini": {"label": "Google AI Studio (Gemini)", "base": "https://generativelanguage.googleapis.com/v1beta",
               "prefer": [], "fallback": "gemini-flash-lite-latest"},
    "anthropic": {"label": "Anthropic Claude", "base": "https://api.anthropic.com/v1",
                  "prefer": ["haiku", "sonnet"], "fallback": "claude-sonnet-4-5"},
    "openai": {"label": "OpenAI", "base": "https://api.openai.com/v1",
               "prefer": ["gpt-5-mini", "gpt-4.1-mini", "gpt-4o-mini", "gpt-5", "gpt-4.1", "gpt-4o"], "fallback": "gpt-4o-mini"},
    "groq": {"label": "Groq", "base": "https://api.groq.com/openai/v1",
             "prefer": ["llama-3.3-70b-versatile", "openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.1-8b-instant"],
             "fallback": "llama-3.3-70b-versatile"},
    "openrouter": {"label": "OpenRouter", "base": "https://openrouter.ai/api/v1", "prefer": [], "fallback": "openrouter/auto"},
    "xai": {"label": "xAI Grok", "base": "https://api.x.ai/v1", "prefer": ["mini", "grok"], "fallback": "grok-3-mini"},
    "deepseek": {"label": "DeepSeek", "base": "https://api.deepseek.com/v1", "prefer": ["deepseek-chat"], "fallback": "deepseek-chat"},
    "mistral": {"label": "Mistral", "base": "https://api.mistral.ai/v1",
                "prefer": ["mistral-small-latest", "mistral-medium-latest", "mistral-large-latest"], "fallback": "mistral-small-latest"},
    "together": {"label": "Together AI", "base": "https://api.together.xyz/v1",
                 "prefer": ["Llama-3.3-70B-Instruct-Turbo", "Llama-3.1-8B"], "fallback": "meta-llama/Llama-3.3-70B-Instruct-Turbo"},
    "cerebras": {"label": "Cerebras", "base": "https://api.cerebras.ai/v1", "prefer": ["llama-3.3-70b", "llama3.1-8b"], "fallback": "llama-3.3-70b"},
    "fireworks": {"label": "Fireworks AI", "base": "https://api.fireworks.ai/inference/v1", "prefer": ["llama-v3p3-70b"],
                  "fallback": "accounts/fireworks/models/llama-v3p3-70b-instruct"},
    "perplexity": {"label": "Perplexity", "base": "https://api.perplexity.ai", "prefer": ["sonar"], "fallback": "sonar"},
    "github": {"label": "GitHub Models", "base": "https://models.github.ai/inference",
               "prefer": ["openai/gpt-4.1-mini", "openai/gpt-4o-mini", "meta/llama-3.3-70b-instruct"], "fallback": "openai/gpt-4.1-mini"},
    "custom": {"label": "Custom OpenAI-compatible", "base": "", "prefer": [], "fallback": ""},
}

PREFIXES = [("AIza", "gemini"), ("sk-ant-", "anthropic"), ("sk-or-", "openrouter"), ("gsk_", "groq"),
            ("xai-", "xai"), ("csk-", "cerebras"), ("fw_", "fireworks"), ("pplx-", "perplexity"),
            ("sk-proj-", "openai"), ("sk-svcacct-", "openai"), ("ghp_", "github"), ("github_pat_", "github"),
            ("gho_", "github")]
# For keys whose prefix is shared or missing, probe these in order
PROBE_SK = ["openai", "deepseek", "together"]
PROBE_ANY = ["gemini", "anthropic", "mistral", "together", "openai", "groq", "deepseek", "openrouter"]
NON_CHAT = re.compile(r"embed|tts|whisper|audio|image|vision-preview|dall-e|moderation|transcribe|realtime|search|"
                      r"guard|rerank|live|computer-use|codex|instruct-0|babbage|davinci|veo|imagen|aqa|learnlm|gemma", re.I)


def _text(content) -> str:
    """OpenAI message content may be a string or a list of parts; keep the text parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") in ("text", "input_text"))
    return str(content or "")


def detect_provider(api_key: str, base_url: str = "") -> str:
    k = (api_key or "").strip()
    if base_url:
        return "custom"
    for p, prov in PREFIXES:
        if k.startswith(p):
            return prov
    if k.startswith("sk-"):
        return "openai"
    return "custom"


def is_ambiguous(api_key: str) -> bool:
    k = (api_key or "").strip()
    return not any(k.startswith(p) for p, _ in PREFIXES)


class BudgetExceeded(Exception):
    pass


class LLMError(Exception):
    def __init__(self, msg: str, status: int = 0, raw: str = ""):
        super().__init__(msg)
        self.status, self.raw = status, raw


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


def friendly_error(provider: str, status: int, body: str) -> str:
    label = PROVIDERS.get(provider, {}).get("label", provider)
    low = body.lower()
    if status in (401, 403) or "api key not valid" in low or "invalid api key" in low or "invalid x-api-key" in low:
        return f"{label} rejected this API key. Check that it was copied completely and is active."
    if status == 429 or "quota" in low or "rate limit" in low:
        return f"{label}: quota or rate limit reached for this key (free tier?). Try again later or add billing."
    if status == 402 or "credit" in low or "billing" in low or "insufficient" in low:
        return f"{label}: the account has no credits/billing for this key."
    if status == 404 or "not found" in low or "does not exist" in low or "model_not_found" in low:
        return f"{label}: model not available for this key. Clear the Model field to auto-select one."
    return f"{label} error {status}: {body[:250]}"


async def _list_models(client: httpx.AsyncClient, provider: str, key: str, base: str) -> list[str] | None:
    """Returns model ids, [] if listing isn't supported, or None if the key is rejected."""
    try:
        return await _list_models_inner(client, provider, key, base)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:  # timeouts, non-JSON pages, odd shapes
        log.warning("model list for %s failed: %s", provider, str(e)[:200])
        return []


async def _list_models_inner(client: httpx.AsyncClient, provider: str, key: str, base: str) -> list[str] | None:
    if True:
        if provider == "gemini":
            r = await client.get(f"{base}/models", headers={"x-goog-api-key": key}, params={"pageSize": 200})
            log.info("probe gemini -> %s", r.status_code)
            if r.status_code in (400, 401, 403):
                return None
            r.raise_for_status()
            return [m["name"].split("/", 1)[-1] for m in r.json().get("models", [])
                    if "generateContent" in m.get("supportedGenerationMethods", [])]
        if provider == "anthropic":
            r = await client.get(f"{base}/models", headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
                                 params={"limit": 100})
            if r.status_code in (401, 403):
                return None
            r.raise_for_status()
            return [m["id"] for m in r.json().get("data", [])]
        url = "https://models.github.ai/catalog/models" if provider == "github" else f"{base}/models"
        r = await client.get(url, headers={"Authorization": f"Bearer {key}"})
        log.info("probe %s -> %s", provider, r.status_code)
        if r.status_code in (401, 403):
            return None
        if r.status_code >= 400:
            return []
        data = r.json()
        items = data if isinstance(data, list) else data.get("data", [])
        return [m.get("id") for m in items if isinstance(m, dict) and m.get("id")]


def _version_key(mid: str):
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", mid)]
    return nums or [0]


def pick_model(provider: str, models: list[str]) -> str:
    meta = PROVIDERS[provider]
    chat = [m for m in models if not NON_CHAT.search(m)]
    if provider == "gemini":
        # newest stable Flash-Lite first: fastest, least overloaded and the most generous free-tier limits
        for pool in ([m for m in chat if "flash-lite" in m], [m for m in chat if "flash" in m and "lite" not in m]):
            pool = [m for m in pool if not re.search(r"exp|preview|omni|thinking|live|robotics", m)] or \
                   [m for m in pool if not re.search(r"omni|live|robotics", m)]
            if pool:
                return sorted(pool, key=_version_key, reverse=True)[0]
    for pref in meta["prefer"]:
        exact = [m for m in chat if m == pref]
        if exact:
            return exact[0]
        partial = [m for m in chat if pref.lower() in m.lower()]
        if partial:
            # Anthropic lists newest first; others: highest version
            return partial[0] if provider == "anthropic" else sorted(partial, key=_version_key, reverse=True)[0]
    return chat[0] if chat else meta["fallback"]


def rank_models(provider: str, models: list[str], limit: int = 8) -> list[str]:
    """All usable chat models for a key, best/fastest first: the auto-picked one, then same family by
    newest version (stable before preview), then the rest. Used for per-model failover."""
    chat = [m for m in dict.fromkeys(models) if m and not NON_CHAT.search(m)]
    if not chat:
        return []
    first = pick_model(provider, chat)

    def score(m: str):
        low = m.lower()
        tier = 0
        if provider == "gemini":
            tier = 0 if "flash-lite" in low else 1 if "flash" in low else 2 if "pro" in low else 3
            if re.search(r"omni|live|robotics", low):
                tier = 4
        elif provider == "anthropic":
            tier = 0 if "haiku" in low else 1 if "sonnet" in low else 2
        elif provider == "openai":
            tier = 0 if "mini" in low else 1 if low.startswith(("gpt-5", "gpt-4.1", "gpt-4o")) else 2
            if "nano" in low:
                tier = 1
        unstable = 1 if any(w in low for w in ("preview", "exp", "beta", "-0", "latest")) else 0
        return (tier, unstable, [-x for x in _version_key(m)])

    rest = sorted([m for m in chat if m != first], key=score)
    if provider == "openrouter":
        rest = [m for m in rest if m.endswith(":free")][:limit - 1]
    return ([first] + rest)[:limit]


async def resolve_key(api_key: str, provider: str = "", model: str = "", base_url: str = "") -> dict:
    """Work out provider + a working model for a key. Raises LLMError with a friendly message."""
    key = (api_key or "").strip()
    if not key:
        raise LLMError("Paste an API key first")
    async with httpx.AsyncClient(timeout=httpx.Timeout(10, connect=5)) as c:
        if provider == "custom":
            if not base_url:
                raise LLMError("Custom provider needs a Base URL (OpenAI-compatible, ending in /v1)")
            models = await _list_models(c, "custom", key, base_url.rstrip("/"))
            if models is None:
                raise LLMError("The custom endpoint rejected this key")
            chosen = model or (models[0] if models else "")
            if not chosen:
                raise LLMError("Enter a model name for your custom endpoint")
            return {"provider": "custom", "model": chosen, "base_url": base_url.rstrip("/"), "models": [chosen]}

        if provider and provider != "auto":
            candidates = [provider]
        elif not is_ambiguous(key):
            candidates = [detect_provider(key)]
        else:
            candidates = PROBE_SK if key.startswith("sk-") else PROBE_ANY
        last = None
        for prov in candidates:
            base = PROVIDERS[prov]["base"]
            models = await _list_models(c, prov, key, base)
            if models is None:
                last = f"{PROVIDERS[prov]['label']} rejected this key"
                continue
            chosen = model if model else (pick_model(prov, models) if models else PROVIDERS[prov]["fallback"])
            ranked = rank_models(prov, models) if models else []
            ranked = [chosen] + [m for m in ranked if m != chosen]
            return {"provider": prov, "model": chosen, "base_url": "", "models": ranked[:8]}
        if len(candidates) > 1:
            raise LLMError("Couldn't match this key to a known provider (tried: "
                           + ", ".join(PROVIDERS[p]["label"] for p in candidates)
                           + "). Pick the provider manually, or choose Custom and enter its Base URL.")
        raise LLMError((last or "Key rejected") + ". Check that it was copied completely and is active.")


class LLMEngine:
    def __init__(self, api_key: str, provider: str = "", model: str = "", base_url: str = "",
                 budget_remaining: int | None = None, timeout: float = 45):
        self.timeout = timeout
        self.api_key = api_key.strip()
        self.provider = provider if provider in PROVIDERS else detect_provider(api_key, base_url)
        meta = PROVIDERS[self.provider]
        self.model = model or meta["fallback"]
        self.base_url = (base_url or meta["base"]).rstrip("/")
        self.tokens_used = 0
        self.budget_remaining = budget_remaining
        if not self.base_url:
            raise LLMError("Unknown key type: choose the provider, or set a Base URL (OpenAI-compatible) and model.")
        if not self.model:
            raise LLMError("Set a model name for your custom endpoint in Settings.")

    def _charge(self, n: int):
        self.tokens_used += int(n or 0)

    def _check_budget(self):
        if self.budget_remaining is not None and self.tokens_used >= self.budget_remaining:
            raise BudgetExceeded("Daily token budget reached")

    async def _post(self, c: httpx.AsyncClient, url: str, headers: dict, body: dict, optional: list[tuple]) -> httpx.Response:
        """POST, and if the provider rejects an optional speed/format parameter (400), retry without it."""
        r = await c.post(url, headers=headers, json=body)
        for path in optional:
            if r.status_code != 400:
                break
            target = body
            for p in path[:-1]:
                target = target.get(p, {})
            if path[-1] in target:
                target.pop(path[-1])
                r = await c.post(url, headers=headers, json=body)
        return r

    async def complete(self, system: str, user: str, want_json: bool = True, max_tokens: int = 2048) -> str:
        r = await self.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                            max_tokens=max_tokens, temperature=0.2, json_mode=want_json, fast=True)
        return r["text"]

    async def chat(self, messages: list[dict], max_tokens: int | None = None, temperature: float | None = None,
                   json_mode: bool = False, top_p: float | None = None, stop=None, fast: bool = False) -> dict:
        """Multi-turn chat in OpenAI message format, for any provider.
        Returns {text, prompt_tokens, completion_tokens, total_tokens, finish_reason}."""
        self._check_budget()
        system = "\n\n".join(_text(m.get("content")) for m in messages if m.get("role") in ("system", "developer"))
        turns = [{"role": "assistant" if m.get("role") == "assistant" else "user", "text": _text(m.get("content"))}
                 for m in messages if m.get("role") not in ("system", "developer")]
        merged: list[dict] = []
        for t in turns:  # merge consecutive same-role turns (Gemini/Claude need alternation)
            if merged and merged[-1]["role"] == t["role"]:
                merged[-1]["text"] += "\n\n" + t["text"]
            else:
                merged.append(dict(t))
        if not merged or merged[0]["role"] != "user":
            merged.insert(0, {"role": "user", "text": "(continue)"})
        max_tokens = max_tokens or 2048
        async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout, connect=10)) as c:
            if self.provider == "gemini":
                gen = {"maxOutputTokens": max_tokens}
                if temperature is not None:
                    gen["temperature"] = temperature
                if top_p is not None:
                    gen["topP"] = top_p
                if stop:
                    gen["stopSequences"] = [stop] if isinstance(stop, str) else list(stop)[:5]
                if json_mode:
                    gen["responseMimeType"] = "application/json"
                if fast and self.model.startswith("gemini-2"):
                    gen["thinkingConfig"] = {"thinkingBudget": 0}  # no hidden "thinking": much faster
                elif fast and ("flash" in self.model or "lite" in self.model):
                    gen["thinkingConfig"] = {"thinkingLevel": "low"}  # Gemini 3+: keep thinking short
                body = {"contents": [{"role": "model" if t["role"] == "assistant" else "user", "parts": [{"text": t["text"]}]}
                                     for t in merged], "generationConfig": gen}
                if system:
                    body["systemInstruction"] = {"parts": [{"text": system}]}
                r = await self._post(c, f"{self.base_url}/models/{self.model}:generateContent",
                                     {"x-goog-api-key": self.api_key}, body,
                                     [("generationConfig", "thinkingConfig"), ("generationConfig", "responseMimeType")])
                self._raise(r)
                d = r.json()
                um = d.get("usageMetadata", {})
                cand = (d.get("candidates") or [{}])[0]
                parts = cand.get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                return self._result(text, um.get("promptTokenCount", 0), um.get("candidatesTokenCount", 0),
                                    um.get("totalTokenCount", 0), (cand.get("finishReason") or "stop").lower())

            if self.provider == "anthropic":
                body = {"model": self.model, "max_tokens": max_tokens,
                        "messages": [{"role": t["role"], "content": t["text"]} for t in merged]}
                sys_txt = system + ("\nRespond with a single JSON object only." if json_mode else "")
                if sys_txt.strip():
                    body["system"] = sys_txt
                if temperature is not None:
                    body["temperature"] = temperature
                if top_p is not None and temperature is None:
                    body["top_p"] = top_p
                if stop:
                    body["stop_sequences"] = [stop] if isinstance(stop, str) else list(stop)
                r = await self._post(c, f"{self.base_url}/messages", {
                    "x-api-key": self.api_key, "anthropic-version": "2023-06-01", "content-type": "application/json",
                }, body, [("temperature",), ("top_p",)])
                self._raise(r)
                d = r.json()
                u = d.get("usage", {})
                text = "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
                fr = {"end_turn": "stop", "max_tokens": "length", "stop_sequence": "stop"}.get(d.get("stop_reason"), "stop")
                return self._result(text, u.get("input_tokens", 0), u.get("output_tokens", 0), None, fr)

            # OpenAI-compatible (OpenAI, Groq, OpenRouter, xAI, DeepSeek, Mistral, Together, GitHub Models, ...)
            headers = {"Authorization": f"Bearer {self.api_key}"}
            if self.provider == "openrouter":
                headers["X-Title"] = "Omni API"
            msgs = ([{"role": "system", "content": system + ("\nRespond with a single JSON object only." if json_mode else "")}]
                    if (system or json_mode) else []) + [{"role": t["role"], "content": t["text"]} for t in merged]
            body = {"model": self.model, "messages": msgs}
            optional = []
            if re.match(r"(openai/)?(gpt-5|o\d)", self.model):
                if fast:
                    body["reasoning_effort"] = "minimal"  # skip slow reasoning for extraction tasks
                    optional.append(("reasoning_effort",))
                body["max_completion_tokens"] = max_tokens + (2000 if fast else 0)
            else:
                body["max_tokens"] = max_tokens
                if temperature is not None:
                    body["temperature"] = temperature
            if top_p is not None:
                body["top_p"] = top_p
            if stop:
                body["stop"] = stop
            if json_mode:
                body["response_format"] = {"type": "json_object"}
                optional.append(("response_format",))
            r = await self._post(c, f"{self.base_url}/chat/completions", headers, body, optional)
            self._raise(r)
            d = r.json()
            u = d.get("usage") or {}
            ch = (d.get("choices") or [{}])[0]
            return self._result(ch.get("message", {}).get("content") or "", u.get("prompt_tokens", 0),
                                u.get("completion_tokens", 0), u.get("total_tokens"), ch.get("finish_reason") or "stop")

    def _result(self, text, pt, ct, tt, fr) -> dict:
        pt, ct = int(pt or 0), int(ct or 0)
        tt = int(tt or (pt + ct))
        self._charge(tt)
        return {"text": text, "prompt_tokens": pt, "completion_tokens": ct, "total_tokens": tt, "finish_reason": fr}

    async def complete_json(self, system: str, user: str, max_tokens: int = 2048) -> dict:
        return extract_json(await self.complete(system, user, True, max_tokens))

    def _raise(self, r: httpx.Response):
        if r.status_code >= 400:
            try:
                body = json.dumps(r.json())[:600]
            except Exception:
                body = r.text[:600]
            log.warning("LLM %s/%s failed %s: %s", self.provider, self.model, r.status_code, body[:300])
            raise LLMError(friendly_error(self.provider, r.status_code, body), r.status_code, body)


# ---------- Prompts ----------

PROFILE_SYSTEM = """You turn a job seeker's resume and profile pages into a structured JSON profile.
Use ONLY facts present in the inputs. Use null for anything not stated. Never invent numbers.
Return JSON with keys: full_name, email, phone, headline, summary, current_title, current_company,
total_experience_years (number|null), skills (list of strings), current_ctc, expected_ctc, notice_period,
current_location, preferred_locations (list), education (list of {degree, institution, year}),
experience (list of {title, company, start, end, highlights}), certifications (list), languages (list),
work_authorization, links (object). Keep highlights short (max 2 per role)."""

MERGE_SYSTEM = """You update an existing candidate profile JSON with extra facts from the candidate's LinkedIn and/or
Naukri profile pages. Keep every existing value unless the pages clearly add or correct it. Add missing skills,
roles, certifications, CTC, notice period and locations ONLY if stated on the pages. Never invent anything.
Return the full updated profile as one JSON object with the same keys."""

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
