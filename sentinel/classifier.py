"""Two-stage email classifier.

Stage 1: the fast model classifies every email from the facts plus the start of the body.
Stage 2: the careful model takes a second look with the full body only where an alert is
at stake: stage 1 says urgent or suspicious, or calls mail from a college/platform on your
lists merely important, or the pre-filter warned. (Since 2026-12-16 only alerts matter, and
the careful model is ~40x the cost per email, so it no longer double-checks important mail.)
Its answer is final. Then a hard guard: anything urgent whose sender doesn't check out
becomes suspicious (CLAUDE.md: a fake college or boss is NEVER urgent).
"""

from __future__ import annotations

import threading
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

import anthropic
from pydantic import BaseModel, ValidationError

from .categories import CATEGORIES
from .config import Config
from .prefilter import EmailFacts
from .prompt import OUTPUT_SCHEMA, build_system_prompt, build_user_message

ESCALATE = {"urgent", "suspicious"}  # stage-1 answers that would push an alert
BODY_CHARS = {1: 3000, 2: 8000}
MAX_TOKENS = {1: 4000, 2: 12000}  # room for adaptive thinking plus the JSON answer
# Models that accept the server-side refusal fallback. Haiku doesn't.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# List prices, $ per 1M tokens (input, output), for cost estimates only.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}


class Classification(BaseModel):
    category: Literal[CATEGORIES]  # type: ignore[valid-type]
    written_by_person: bool
    action_needed: str | None
    reason: str
    one_line_summary: str


class ClassificationError(Exception):
    """The model gave no usable answer, even after one retry."""


@dataclass
class Usage:
    calls: Counter = field(default_factory=Counter)
    input_tokens: Counter = field(default_factory=Counter)
    output_tokens: Counter = field(default_factory=Counter)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, model: str, usage) -> None:
        with self._lock:
            self.calls[model] += 1
            self.input_tokens[model] += (
                (getattr(usage, "input_tokens", 0) or 0)
                + (getattr(usage, "cache_read_input_tokens", 0) or 0)
                + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
            )
            self.output_tokens[model] += getattr(usage, "output_tokens", 0) or 0

    def cost(self) -> float | None:
        """Upper-bound estimate in dollars (ignores cache discounts); None if a price is unknown."""
        total = 0.0
        for model in self.calls:
            if model not in PRICES:
                return None
            price_in, price_out = PRICES[model]
            total += self.input_tokens[model] * price_in / 1e6 + self.output_tokens[model] * price_out / 1e6
        return total


@dataclass
class Result:
    final: Classification
    stage1: Classification | None
    escalation_reasons: list[str]
    guard: str | None = None       # why the guard changed urgent to suspicious
    stage2_failed: bool = False    # fell back to the stage 1 answer

    @property
    def escalated(self) -> bool:
        return bool(self.escalation_reasons)


def apply_guard(c: Classification, facts: EmailFacts) -> tuple[Classification, str | None]:
    """A sender whose identity doesn't check out can't produce an urgent alert."""
    if c.category != "urgent":
        return c, None
    if facts.auth.verdict == "fail":
        why = "failed sender authentication"
    elif facts.warnings:
        why = facts.warnings[0]
    else:
        return c, None
    return c.model_copy(update={"category": "suspicious", "reason": f"[guard: {why}] {c.reason}"}), why


def escalation_reasons(stage1: Classification | None, facts: EmailFacts) -> list[str]:
    reasons = []
    if stage1 is None:
        reasons.append("stage 1 failed")
    elif stage1.category in ESCALATE:
        reasons.append(f"stage 1 said {stage1.category}")
    elif stage1.category == "important" and facts.sender_match:
        # Where stage 1's one miss in testing was: a college's portal login called important.
        reasons.append(f"stage 1 said important, sender on "
                       f"{facts.sender_match.kind.replace('_', ' ')} list")
    if facts.warnings:
        reasons.append("pre-filter warning")
    return reasons


class Classifier:
    def __init__(self, cfg: Config, client: anthropic.Anthropic | None = None):
        if not cfg.models.fast or not cfg.models.careful:
            raise ValueError("Set models.fast and models.careful in config.yaml")
        self.models = cfg.models
        self.client = client if client is not None else anthropic.Anthropic(max_retries=5)
        self.system = build_system_prompt(cfg.personal)
        self.usage = Usage()

    def check(self) -> str | None:
        """Free preflight (Models API): None if the login and model IDs work, else why not."""
        try:
            for model in {self.models.fast, self.models.careful}:
                self.client.models.retrieve(model)
        except TypeError as exc:  # the SDK found no API key or sign-in at all
            if "authentication" in str(exc).lower():
                return "No Anthropic API key found. Add ANTHROPIC_API_KEY to .env (see README)."
            raise
        except anthropic.AuthenticationError:
            return "Anthropic rejected the API key in .env. Check it at console.anthropic.com."
        except anthropic.NotFoundError:
            return "A model ID in config.yaml wasn't found. Check models.fast / models.careful."
        except anthropic.APIConnectionError:
            return "Couldn't reach Anthropic. Check the internet connection."
        return None

    def _call(self, stage: int, user_message: str) -> Classification:
        model = self.models.fast if stage == 1 else self.models.careful
        effort = self.models.fast_effort if stage == 1 else self.models.careful_effort
        params = dict(
            model=model,
            max_tokens=MAX_TOKENS[stage],
            # The system prompt is identical for every email: cache it.
            system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user_message}],
            output_config={
                "effort": effort,
                "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
            },
        )
        if model in FALLBACK_MODELS:
            # If the model declines for policy reasons, the API retries on a fallback model.
            response = self.client.beta.messages.create(
                betas=[FALLBACK_BETA], fallbacks="default", **params
            )
        else:
            response = self.client.messages.create(**params)
        self.usage.add(model, response.usage)

        if response.stop_reason == "refusal":
            raise ClassificationError("model declined")
        if response.stop_reason == "max_tokens":
            raise ClassificationError("answer cut off")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise ClassificationError("no answer text")
        try:
            return Classification.model_validate_json(text)
        except ValidationError as exc:
            raise ClassificationError("answer didn't match the schema") from exc

    def _ask(self, stage: int, facts: EmailFacts, folder: str, body: str) -> Classification:
        message = build_user_message(facts, folder, body, BODY_CHARS[stage])
        try:
            return self._call(stage, message)
        except ClassificationError:
            return self._call(stage, message)  # retry once (CLAUDE.md)

    def classify(self, facts: EmailFacts, folder: str, body: str) -> Result:
        try:
            stage1 = self._ask(1, facts, folder, body)
        except ClassificationError:
            stage1 = None
        reasons = escalation_reasons(stage1, facts)

        final, stage2_failed = stage1, False
        if reasons:
            try:
                final = self._ask(2, facts, folder, body)
            except ClassificationError:
                if stage1 is None:
                    raise
                stage2_failed = True  # keep stage 1's answer rather than drop the email

        final, why = apply_guard(final, facts)
        return Result(final=final, stage1=stage1, escalation_reasons=reasons,
                      guard=why, stage2_failed=stage2_failed)
