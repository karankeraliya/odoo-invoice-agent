"""Concrete Gemini provider.

Single responsibility: send PDF bytes + a prompt to Gemini and return parsed
JSON. Owns all SDK specifics and *transport-level* resilience (429 / 5xx /
network -> exponential backoff with jitter, honouring Retry-After when present).

It does NOT know about prompts versioning, repair loops, or business validation
- that lives in llm_service. Swap this file to change provider.
"""
from __future__ import annotations

import json
import logging
import random
import re
import time
from dataclasses import dataclass

from agent.config import settings

log = logging.getLogger(__name__)


# --- typed errors so llm_service can react differently --------------------- #
class ProviderError(Exception):
    """Transport/availability failure after retries (429, 5xx, network)."""


class OutputParseError(Exception):
    """Model returned something that isn't valid JSON."""


@dataclass
class RawResult:
    data: dict
    model: str
    input_tokens: int = 0       # prompt tokens (PDF + text prompt)
    output_tokens: int = 0      # response tokens (answer + any thinking tokens)
    total_tokens: int = 0


def _extract_usage(resp) -> dict:
    """Pull token counts off a Gemini response, defensively (SDK fields vary by
    model/version; thinking models also report thoughts_token_count). Output is
    derived as total - prompt so thinking tokens (billed as output) are counted
    even when candidates_token_count omits them."""
    um = getattr(resp, "usage_metadata", None)
    if not um:
        return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    prompt = int(getattr(um, "prompt_token_count", 0) or 0)
    total = int(getattr(um, "total_token_count", 0) or 0)
    cand = int(getattr(um, "candidates_token_count", 0) or 0)
    thoughts = int(getattr(um, "thoughts_token_count", 0) or 0)
    output = (total - prompt) if total >= prompt > 0 else (cand + thoughts)
    if total <= 0:
        total = prompt + output
    return {"input_tokens": prompt, "output_tokens": max(output, 0),
            "total_tokens": total}


def _is_rate_limit(exc: Exception) -> bool:
    s = f"{getattr(exc, 'code', '')} {getattr(exc, 'status', '')} {exc}".lower()
    return "429" in s or "resource_exhausted" in s or "rate" in s or "quota" in s


def _is_transient(exc: Exception) -> bool:
    s = f"{getattr(exc, 'code', '')} {getattr(exc, 'status', '')} {exc}".lower()
    # Preview Gemini endpoints intermittently return a spurious
    # "API key not valid" (400 API_KEY_INVALID) under load even for a valid key.
    # We require a non-empty key before running (config.has_api_key), so treat
    # this as transient and retry with backoff rather than failing the document.
    spurious_auth = "api_key_invalid" in s or "api key not valid" in s
    return _is_rate_limit(exc) or spurious_auth or any(
        t in s for t in ("500", "502", "503", "504", "unavailable", "deadline",
                         "timeout", "connection")
    )


def _retry_after_seconds(exc: Exception) -> float | None:
    """Best-effort parse of a server-suggested delay from the error text."""
    m = re.search(r"retry.{0,3}after['\":\s]+(\d+(?:\.\d+)?)", str(exc), re.I)
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*s(?:econds)?", str(exc), re.I)
    return float(m.group(1)) if m else None


def _strip_to_json(text: str) -> dict:
    """Parse model text to a dict, tolerating stray code fences."""
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t).strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        # last resort: grab the outermost {...}. Guard this parse too, so a
        # truncated/malformed body raises OutputParseError (-> repair re-prompt)
        # instead of leaking a raw JSONDecodeError that gets misread as a
        # transport/provider error.
        start, end = t.find("{"), t.rfind("}")
        if 0 <= start < end:
            try:
                return json.loads(t[start:end + 1])
            except json.JSONDecodeError as e:
                raise OutputParseError(
                    f"Model output was not valid JSON ({e}): {text[:200]!r}") from e
        raise OutputParseError(f"Model output was not valid JSON: {text[:200]!r}")


class GeminiService:
    """Thin wrapper over google-genai. Lazily creates the client so importing
    this module never requires a key (tests import freely)."""

    def __init__(self, api_key: str | None = None):
        self._api_key = api_key or settings.gemini_api_key
        self._client = None

    def _client_or_raise(self):
        if self._client is not None:
            return self._client
        if not self._api_key:
            log.error("GEMINI_API_KEY is empty - cannot create Gemini client.")
            raise ProviderError("GEMINI_API_KEY is not set (.env). Cannot call Gemini.")
        try:
            from google import genai  # imported lazily
        except ImportError as e:  # pragma: no cover
            log.error("google-genai not installed: %s", e)
            raise ProviderError(
                "google-genai not installed. Run: pip install -r requirements.txt"
            ) from e
        # Log (masked) which key the client is built with - this is the line that
        # makes a wrong/stale key obvious instead of a vague 'provider error'.
        from agent.logging_setup import mask
        log.info("Creating Gemini client with key=%s", mask(self._api_key))
        self._client = genai.Client(api_key=self._api_key)
        return self._client

    def generate(self, pdf_bytes: bytes, prompt: str, model: str,
                 temperature: float = 0.0) -> RawResult:
        """One logical call with transport retries. Raises ProviderError or
        OutputParseError."""
        from google.genai import types

        client = self._client_or_raise()
        contents = [
            types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
            prompt,
        ]
        cfg = types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=temperature,
            max_output_tokens=8192,   # headroom so JSON is never truncated mid-object
        )

        last_exc: Exception | None = None
        for attempt in range(settings.max_retries + 1):
            try:
                log.debug("Gemini call: model=%s temp=%.1f attempt=%d/%d "
                          "(pdf=%d bytes, prompt=%d chars)", model, temperature,
                          attempt + 1, settings.max_retries + 1,
                          len(pdf_bytes), len(prompt))
                resp = client.models.generate_content(
                    model=model, contents=contents, config=cfg
                )
                usage = _extract_usage(resp)
                result = RawResult(data=_strip_to_json(resp.text), model=model, **usage)
                log.debug("Gemini call ok: model=%s returned %d JSON field(s); "
                          "tokens in=%d out=%d total=%d", model, len(result.data),
                          result.input_tokens, result.output_tokens,
                          result.total_tokens)
                return result
            except OutputParseError as exc:
                # not a transport problem; let llm_service repair-retry
                log.warning("Gemini model=%s returned non-JSON: %s", model, exc)
                raise
            except Exception as exc:  # noqa: BLE001 - SDK raises varied types
                last_exc = exc
                transient = _is_transient(exc)
                # Full exception text at WARNING so the *root cause* (e.g.
                # API_KEY_INVALID, 429, 503) is always in the log, not hidden.
                log.warning("Gemini call error: model=%s attempt=%d/%d "
                            "transient=%s: %s", model, attempt + 1,
                            settings.max_retries + 1, transient, exc)
                if attempt >= settings.max_retries or not transient:
                    break
                delay = _retry_after_seconds(exc) if _is_rate_limit(exc) else None
                if delay is None:
                    delay = settings.retry_base_delay * (2 ** attempt)
                delay += random.uniform(0, settings.retry_base_delay)  # jitter
                log.info("Retrying model=%s in %.1fs (attempt %d failed)",
                         model, delay, attempt + 1)
                time.sleep(delay)
        log.error("Gemini exhausted retries on model='%s': %s", model, last_exc)
        raise ProviderError(f"Gemini call failed on model '{model}': {last_exc}")
