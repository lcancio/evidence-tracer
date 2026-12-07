"""Provider-agnostic language-model client with disk cache, retries and cost accounting.

Providers: "anthropic" (Claude API) and "gemini" (Google Gemini API).
Keys are read from the environment only (ANTHROPIC_API_KEY / GEMINI_API_KEY); never from files.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

DEFAULT_MODELS = {"anthropic": "claude-sonnet-5-5", "gemini": "gemini-3.7-flash"}
# USD per million tokens (input, output) from the providers' price pages; override with
# PRICE_IN_PER_MTOK / PRICE_OUT_PER_MTOK. gemini-3.7-flash: introductory price through 2026-12-31.
KNOWN_PRICES = {"gemini-3.7-flash": (0.75, 3.75)}
# If the main model is overloaded (503) or rate-limited, later attempts switch to these models.
FALLBACK_MODELS = {"gemini-3.7-flash": ["gemini-3.6-flash", "gemini-3.5-flash"],
                   "claude-sonnet-5-5": ["claude-haiku-5-5"]}
MAX_ATTEMPTS = 6
CALL_TIMEOUT_S = 240   # a single model call that takes longer is abandoned and retried (or sent to a fallback model)
# Reasoning effort per call ("low" | "medium" | "high" | None = model default).
# Mapped to Gemini thinking_level (new SDKs) or thinking_budget (older SDKs).
THINKING_BUDGETS = {"low": 1024, "medium": 4096, "high": 12288}


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self, provider: str, model: str | None = None, cache_dir: Path | None = None,
                 price_in: float | None = None, price_out: float | None = None, temperature: float = 0.0):
        self.provider = provider
        self.model = model or DEFAULT_MODELS[provider]
        self.cache_dir = cache_dir
        self.temperature = temperature
        # USD per million tokens; set them from your provider's price page for accurate cost
        known = KNOWN_PRICES.get(self.model, (None, None))
        self.price_in = price_in if price_in is not None else (_env_float("PRICE_IN_PER_MTOK") or known[0])
        self.price_out = price_out if price_out is not None else (_env_float("PRICE_OUT_PER_MTOK") or known[1])
        self.usage = {"calls": 0, "cached_calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0.0,
                      "fallback_calls": 0, "models_used": {}}
        env_fb = os.environ.get("LLM_FALLBACK_MODELS")
        self.fallbacks = [m.strip() for m in env_fb.split(",") if m.strip()] if env_fb is not None \
            else FALLBACK_MODELS.get(self.model, [])
        self._lock = threading.Lock()
        self._client = None
        self._thinking_ok = os.environ.get("LLM_THINKING", "auto") != "off"

    # ------------------------------------------------------------------
    def _connect(self):
        with self._lock:          # papers run in parallel: create ONE shared client, never several
            if self._client is None:
                self._client = self._make_client()

    def _make_client(self):
        if self.provider == "anthropic":
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise LLMError("ANTHROPIC_API_KEY is not set")
            import anthropic
            return anthropic.Anthropic(max_retries=2, timeout=CALL_TIMEOUT_S)
        elif self.provider == "gemini":
            if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
                raise LLMError("GEMINI_API_KEY is not set")
            from google import genai
            from google.genai import types
            try:
                return genai.Client(http_options=types.HttpOptions(timeout=CALL_TIMEOUT_S * 1000))
            except Exception:
                return genai.Client()
        raise LLMError(f"unknown provider {self.provider}")

    def _thinking_config(self, effort):
        from google.genai import types
        if not effort or not self._thinking_ok:
            return None
        try:
            return types.ThinkingConfig(thinking_level=effort)
        except Exception:
            try:
                return types.ThinkingConfig(thinking_budget=THINKING_BUDGETS[effort])
            except Exception:
                return None

    def _raw(self, system: str, prompt: str, max_tokens: int, effort: str | None = None,
             model: str | None = None) -> tuple[str, int, int]:
        self._connect()
        client = self._client or self._make_client()
        model = model or self.model
        if self.provider == "anthropic":
            msg = client.messages.create(
                model=model, max_tokens=max_tokens, temperature=self.temperature,
                system=system, messages=[{"role": "user", "content": prompt}])
            text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
            return text, msg.usage.input_tokens, msg.usage.output_tokens
        from google.genai import types
        kwargs = dict(system_instruction=system, temperature=self.temperature,
                      max_output_tokens=max_tokens, response_mime_type="application/json")
        thinking = self._thinking_config(effort)
        if thinking is not None:
            kwargs["thinking_config"] = thinking
        try:
            resp = client.models.generate_content(
                model=model, contents=prompt, config=types.GenerateContentConfig(**kwargs))
        except Exception as exc:
            if thinking is not None and "think" in str(exc).lower():
                self._thinking_ok = False          # model/SDK does not accept it: use the default
                kwargs.pop("thinking_config")
                resp = client.models.generate_content(
                    model=model, contents=prompt, config=types.GenerateContentConfig(**kwargs))
            else:
                raise
        um = resp.usage_metadata
        # thinking tokens are billed as output tokens, so they are counted as output here
        thoughts = getattr(um, "thoughts_token_count", 0) or 0
        with self._lock:
            self.usage["thinking_tokens"] = self.usage.get("thinking_tokens", 0) + thoughts
        return resp.text or "", um.prompt_token_count or 0, (um.candidates_token_count or 0) + thoughts

    # ------------------------------------------------------------------
    def json(self, system: str, prompt: str, max_tokens: int = 8000, label: str = "", effort: str | None = None) -> dict:
        key = hashlib.sha256(json.dumps([self.provider, self.model, system, prompt, max_tokens]).encode()).hexdigest()
        path = self.cache_dir / f"{key}.json" if self.cache_dir else None
        if path and path.exists():
            with self._lock:
                self.usage["cached_calls"] += 1
            return json.loads(path.read_text())["parsed"]

        last_err = None
        overloaded = 0
        for attempt in range(MAX_ATTEMPTS):
            t0 = time.time()
            # after 2 overload errors, rotate through the fallback models (then back to the main one)
            chain = [self.model] + self.fallbacks
            model = chain[(overloaded - 1) % len(chain)] if overloaded >= 2 and self.fallbacks else self.model
            try:
                extra = "" if not isinstance(last_err, ValueError) else "\n\nIMPORTANT: your previous answer was not valid JSON. Reply with ONE valid JSON object only."
                text, tin, tout = self._raw(system, prompt + extra, max_tokens, effort, model)
            except LLMError:
                raise  # configuration problem (e.g. missing key): fail fast
            except Exception as exc:  # network / rate limit / overload
                last_err = exc
                msg = str(exc)
                if "402" in msg or "credits are depleted" in msg or "billing" in msg.lower() and "quota" not in msg.lower():
                    raise LLMError("API credits exhausted for this key: add credit to the provider account") from exc
                if "PerDay" in msg or "per day" in msg.lower():
                    raise LLMError(f"daily request quota exhausted for {self.model} (free tier?): enable billing "
                                   f"or wait until the quota resets") from exc
                if "client has been closed" in msg:
                    with self._lock:
                        self._client = None          # reconnect on the next attempt
                transient = any(k in msg for k in ("429", "503", "500", "UNAVAILABLE", "RESOURCE_EXHAUSTED",
                                                   "overloaded", "timeout", "Timeout", "timed out", "Connection", "ReadTimeout",
                                                   "client has been closed"))
                if not transient or attempt == MAX_ATTEMPTS - 1:
                    break
                overloaded += 1
                time.sleep(5 if overloaded >= 2 and self.fallbacks else min(120, 15 * 2 ** attempt))
                continue
            with self._lock:
                self.usage["calls"] += 1
                self.usage["input_tokens"] += tin
                self.usage["output_tokens"] += tout
                self.usage["seconds"] += time.time() - t0
                self.usage["models_used"][model] = self.usage["models_used"].get(model, 0) + 1
                if model != self.model:
                    self.usage["fallback_calls"] += 1
            try:
                parsed = parse_json(text)
            except ValueError as exc:
                last_err = exc
                continue
            if path:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"label": label, "raw": text, "parsed": parsed}, ensure_ascii=False))
            return parsed
        raise LLMError(f"{label}: failed after retries: {str(last_err)[:300]}")

    def cost(self) -> float | None:
        if self.price_in is None or self.price_out is None:
            return None
        return round(self.usage["input_tokens"] / 1e6 * self.price_in
                     + self.usage["output_tokens"] / 1e6 * self.price_out, 4)


def _env_float(name):
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return None


def parse_json(text: str) -> dict:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON: {exc}") from exc
    raise ValueError("no JSON object in response")
