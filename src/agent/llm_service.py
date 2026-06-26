"""Provider-agnostic LLM extraction interface.

This is the swap point: the pipeline only ever calls `LLMService`. Today it
delegates to `GeminiService`; tomorrow you could point it at another provider
without touching the pipeline.

Responsibilities:
  - load the active versioned prompt (prompts/registry.yaml).
  - orchestrate the repair / model-escalation policy on bad output:
        primary model            (clean)
        primary model + repair   (feeds back the guard's format errors)
        fallback model           (clean)
        fallback model + repair
    The injected `validator` (validate.guard) decides whether output is
    *retryable* (a format violation worth re-prompting) vs. acceptable.
  - never raise into the pipeline: returns an ExtractionOutcome, ok or error.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Optional

import yaml

from agent.config import settings
from agent.gemini_service import GeminiService, OutputParseError, ProviderError
from agent.schema import ExtractedInvoice, GuardResult

log = logging.getLogger(__name__)


@dataclass
class ExtractionOutcome:
    ok: bool
    extraction: Optional[ExtractedInvoice] = None
    guard: Optional[GuardResult] = None
    model_used: str = ""
    prompt_version: str = ""
    attempts: int = 0
    error: str = ""
    trace: list = field(default_factory=list)   # human-readable attempt log
    # Token accounting (summed over every attempt that reached the model, since
    # each one costs money). `usages` keeps per-attempt detail so cost can be
    # computed at the correct per-model rate even when models were mixed.
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    usages: list = field(default_factory=list)  # [{model, input_tokens, output_tokens}]


def load_active_prompt() -> tuple[str, str]:
    """Return (prompt_text, version) for the active extraction prompt."""
    reg = yaml.safe_load(settings.registry_path.read_text(encoding="utf-8"))
    version = str(reg["active"])
    rel = reg["prompts"]["extraction"][version]["file"]
    text = (settings.prompts_dir / rel).read_text(encoding="utf-8")
    return text, version


class LLMService:
    def __init__(
        self,
        validator: Callable[[dict], GuardResult],
        provider: Optional[GeminiService] = None,
    ):
        self._validate = validator
        self._provider = provider or GeminiService()
        self._prompt, self._version = load_active_prompt()
        log.info("LLMService ready: prompt v%s (%d chars)",
                 self._version, len(self._prompt))

    def _attempt_plan(self):
        """(model, use_repair) attempts in escalation order."""
        plan = [(settings.gemini_model, False)]
        for _ in range(settings.max_repair_attempts):
            plan.append((settings.gemini_model, True))
        if settings.gemini_fallback_model and (
            settings.gemini_fallback_model != settings.gemini_model
        ):
            plan.append((settings.gemini_fallback_model, False))
            for _ in range(settings.max_repair_attempts):
                plan.append((settings.gemini_fallback_model, True))
        return plan

    def extract_invoice(self, pdf_bytes: bytes) -> ExtractionOutcome:
        trace: list[str] = []
        last_guard: Optional[GuardResult] = None
        last_raw: Optional[dict] = None
        repair_hint = ""
        attempts = 0
        usages: list[dict] = []         # one entry per model call that returned

        plan = self._attempt_plan()
        log.debug("Extraction plan (%d step(s)): %s", len(plan),
                  [f"{m}{'+repair' if r else ''}" for m, r in plan])
        for model, use_repair in plan:
            attempts += 1
            label = f"{model}{' +repair' if use_repair else ''}"
            log.info("Extraction attempt %d: %s", attempts, label)
            prompt = self._prompt
            if use_repair and repair_hint:
                prompt = (
                    f"{self._prompt}\n\n## CORRECTION REQUIRED\n"
                    f"Your previous output had these formatting problems. Fix them and "
                    f"return corrected JSON only:\n{repair_hint}"
                )
            # On a repair attempt, nudge temperature up so a deterministic bad
            # generation (e.g. truncated JSON at temp 0) isn't simply repeated.
            temperature = 0.3 if use_repair else 0.0
            try:
                raw_result = self._provider.generate(pdf_bytes, prompt, model,
                                                     temperature=temperature)
            except OutputParseError as e:
                log.warning("Attempt %d (%s): bad JSON - %s", attempts, label, e)
                trace.append(f"{label}: bad JSON ({e})")
                repair_hint = "Return ONLY a single valid JSON object, no prose or fences."
                continue
            except ProviderError as e:
                log.warning("Attempt %d (%s): provider error - %s", attempts, label, e)
                trace.append(f"{label}: provider error ({e})")
                continue  # escalate to next model in plan

            # The call returned (tokens were spent) - account for it regardless of
            # whether validation accepts the content.
            usages.append({
                "model": model,
                "input_tokens": raw_result.input_tokens,
                "output_tokens": raw_result.output_tokens,
            })

            last_raw = raw_result.data
            guard = self._validate(raw_result.data)
            last_guard = guard

            if guard.parsed and not guard.retryable:
                # Structurally good. (Business gaps like a missing invoice number
                # are NOT retryable - they flow to decide.py as REVIEW_*.)
                log.info("Attempt %d (%s): accepted", attempts, label)
                trace.append(f"{label}: accepted")
                tin = sum(u["input_tokens"] for u in usages)
                tout = sum(u["output_tokens"] for u in usages)
                return ExtractionOutcome(
                    ok=True,
                    extraction=ExtractedInvoice(**raw_result.data),
                    guard=guard,
                    model_used=model,
                    prompt_version=self._version,
                    attempts=attempts,
                    trace=trace,
                    input_tokens=tin,
                    output_tokens=tout,
                    total_tokens=tin + tout,
                    usages=usages,
                )

            log.warning("Attempt %d (%s): format issues %s", attempts, label,
                        guard.hard_errors)
            trace.append(f"{label}: format issues {guard.hard_errors}")
            repair_hint = "; ".join(guard.hard_errors) or "Fix formatting per the schema."

        # Exhausted the plan.
        log.error("Extraction failed after %d attempt(s); last guard errors=%s",
                  attempts, last_guard.hard_errors if last_guard else None)
        extraction = None
        if last_raw is not None:
            try:
                extraction = ExtractedInvoice(**last_raw)
            except Exception:  # noqa: BLE001
                extraction = None
        tin = sum(u["input_tokens"] for u in usages)
        tout = sum(u["output_tokens"] for u in usages)
        return ExtractionOutcome(
            ok=False,
            extraction=extraction,
            guard=last_guard,
            model_used="",
            prompt_version=self._version,
            attempts=attempts,
            error="Extraction failed after all retries/fallbacks. "
                  + (f"Last errors: {last_guard.hard_errors}" if last_guard else "No usable output."),
            trace=trace,
            input_tokens=tin,
            output_tokens=tout,
            total_tokens=tin + tout,
            usages=usages,
        )
