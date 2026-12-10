"""Hybrid LLM + deterministic rule compiler with strict validation and caching."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from nightwatch.deterministic_parser import (
    mask_quotes,
    parse_condition_deterministic,
    parse_outcome,
)
from nightwatch.engine import collect_echoable_facts
from nightwatch.keywords import (
    ALL_KEYWORDS,
    DECISIONS,
    OPERATORS,
    REASON_CODES,
    format_keyword_table_for_prompt,
    is_strict_int,
)
from nightwatch.models import CompiledRule, RuleOutcome, Ruleset

logger = logging.getLogger("nightwatch.compiler")

_PROMPT_PATH = Path(__file__).parent / "prompts" / "condition.md"
_AGE_BAND_NUMS = {"18", "25", "26", "35", "36", "45", "46", "59", "60"}
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])(-?\d+)(?![A-Za-z0-9_])")


def _load_system_prompt() -> str:
    raw = _PROMPT_PATH.read_text(encoding="utf-8")
    return raw.replace("{{KEYWORD_TABLE}}", format_keyword_table_for_prompt())


def lint_condition(text: str, cond: Any, max_depth: int = 8) -> list[str]:
    """Validate structure, keywords, numeric bounds, and quoted strings of a compiled condition."""
    problems: list[str] = []
    used_facts: set[str] = set()
    used_nums: set[int] = set()
    used_strs: set[str] = set()

    def walk(node: Any, depth: int) -> None:
        if depth > max_depth:
            problems.append("nesting depth exceeded")
            return
        if not isinstance(node, dict):
            problems.append("condition node must be an object")
            return
        if "all" in node:
            children = node["all"]
            if not isinstance(children, list):
                problems.append("'all' must be a list")
                return
            for ch in children:
                walk(ch, depth + 1)
            return
        if "any" in node:
            children = node["any"]
            if not isinstance(children, list):
                problems.append("'any' must be a list")
                return
            for ch in children:
                walk(ch, depth + 1)
            return
        if "not" in node:
            walk(node["not"], depth + 1)
            return

        fact = node.get("fact")
        op = node.get("op")
        if not isinstance(fact, str) or not fact:
            problems.append("leaf missing string 'fact'")
            return
        if not isinstance(op, str) or op not in OPERATORS:
            problems.append(f"invalid operator '{op}' on {fact}")
            return

        is_unknown = fact.startswith("unknown.")
        if not is_unknown and fact not in ALL_KEYWORDS:
            problems.append(f"unknown keyword '{fact}' not in keyword table")

        used_facts.add(fact)

        if op == "is_missing":
            return

        if "value" not in node:
            problems.append(f"missing 'value' on {fact} {op}")
            return

        val = node["value"]
        if op in ("gt", "gte", "lt", "lte") and not is_strict_int(val):
            problems.append(f"operator {op} on {fact} requires integer value")
        elif op in ("in", "not_in") and not isinstance(val, list):
            problems.append(f"operator {op} on {fact} requires list value")
        elif op == "contains_any":
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                problems.append(f"operator contains_any on {fact} requires list of strings")

        if is_strict_int(val):
            used_nums.add(val)
        elif not is_unknown:
            if isinstance(val, str):
                used_strs.add(val)
            elif isinstance(val, list):
                for item in val:
                    if is_strict_int(item):
                        used_nums.add(item)
                    elif isinstance(item, str):
                        used_strs.add(item)
        elif isinstance(val, list):
            for item in val:
                if is_strict_int(item):
                    used_nums.add(item)

    walk(cond, 1)

    if problems:
        return problems

    masked, quotes = mask_quotes(text)
    unquoted = re.sub(r"__Q\d+__", " ", masked)

    # Check quoted string literals from text exist in condition string values
    # (Skip strict check if condition has unknown.* leaves that may hold quoted strings)
    has_unknown = any(f.startswith("unknown.") for f in used_facts)
    if not has_unknown:
        for q in quotes:
            if q not in used_strs:
                problems.append(f"quoted string {q!r} missing from condition values")

    # Collect numbers present in text outside quotes (mask age bands & digit list headers)
    num_scan_text = re.sub(r"\b\d+\s+things(?:\s+come\s+together)?\s*:", " ", unquoted, flags=re.IGNORECASE)
    if "event.customer.age_band" in used_facts:
        num_scan_text = re.sub(
            r"\b(?:18-25|26-35|36-45|46-59)\b|(?<!\w)60\+(?!\w)",
            " ",
            num_scan_text,
        )

    text_nums: set[int] = set()
    for m in _NUMBER_RE.finditer(num_scan_text):
        text_nums.add(int(m.group(1)))

    # Numbers embedded in used fact names (e.g. f.out_count_10m -> 10)
    fact_nums: set[int] = set()
    for f in used_facts:
        for m in re.findall(r"\d+", f):
            fact_nums.add(int(m))

    if "f.dev_big_60m" in used_facts:
        fact_nums.add(10000)
    if "f.small_card_10m" in used_facts:
        fact_nums.add(100)
    if "txn.amount_pct_of_monthly_avg" in used_facts and (
        "100" in unquoted and ("*" in unquoted or "x 100" in unquoted.lower() or "times 100" in unquoted.lower())
    ):
        fact_nums.add(100)
        if "max(1" in unquoted.lower():
            fact_nums.add(1)
    if "event.customer.age_band" in used_facts:
        for ab in _AGE_BAND_NUMS:
            if ab in unquoted:
                fact_nums.add(int(ab))

    # Every numeric value used in leaves should come from text
    for n in used_nums:
        if n not in text_nums:
            problems.append(f"numeric value {n} does not appear in rule text")

    # Every number in unquoted text should be accounted for in values or fact names
    if not has_unknown:
        for n in text_nums:
            if n not in used_nums and n not in fact_nums:
                problems.append(f"number {n} from rule text not accounted for in condition")

    return problems


class RuleCompiler:
    """Compiles spoken English rules into executable CompiledRule ASTs."""

    def __init__(
        self,
        timeout_seconds: float | None = None,
        total_budget_seconds: float | None = None,
    ) -> None:
        self._system_prompt = _load_system_prompt()
        self._cache: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        self._inflight: dict[str, asyncio.Future[tuple[dict[str, Any], dict[str, Any]]]] = {}
        self._timeout = timeout_seconds or float(os.getenv("LLM_TIMEOUT_SECONDS", "3.2"))
        self._total_budget = total_budget_seconds or float(
            os.getenv("LLM_TOTAL_BUDGET_SECONDS", "3.8")
        )
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            timeout = httpx.Timeout(
                timeout=self._timeout,
                connect=min(1.0, self._timeout),
                read=self._timeout,
                write=1.0,
                pool=0.5,
            )
            self._client = httpx.AsyncClient(timeout=timeout)
        return self._client

    async def warm_connection(self) -> None:
        """Warm TCP/TLS connection to the configured LLM provider without blocking startup."""
        provider_info = self._detect_provider()
        if provider_info is None:
            return
        provider, api_key, _ = provider_info
        client = self._get_client()
        try:
            if provider == "openai":
                await client.get(
                    "https://api.openai.com/v1/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                    timeout=1.5,
                )
            elif provider == "anthropic":
                await client.get("https://api.anthropic.com/", timeout=1.5)
            elif provider == "gemini":
                await client.get("https://generativelanguage.googleapis.com/", timeout=1.5)
            elif provider == "openrouter":
                await client.get("https://openrouter.ai/api/v1/models", timeout=1.5)
        except Exception:
            pass

    def _detect_provider(self) -> tuple[str, str, str] | None:
        """Return (provider, api_key, model) or None if no LLM API key is configured."""
        explicit = os.getenv("LLM_PROVIDER", "").strip().lower()
        model_override = os.getenv("LLM_MODEL", "").strip()

        providers = {
            "gemini": (
                os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "",
                model_override or "gemini-2.5-flash",
            ),
            "anthropic": (
                os.getenv("ANTHROPIC_API_KEY") or "",
                model_override or "claude-haiku-4-5-20251001",
            ),
            "openai": (
                os.getenv("OPENAI_API_KEY") or "",
                model_override or "gpt-4.1-mini",
            ),
            "openrouter": (
                os.getenv("OPENROUTER_API_KEY") or "",
                model_override or "google/gemini-2.5-flash",
            ),
        }

        if explicit and explicit in providers and providers[explicit][0]:
            key, mod = providers[explicit]
            return explicit, key, mod

        for name in ("gemini", "anthropic", "openai", "openrouter"):
            key, mod = providers[name]
            if key:
                return name, key, mod
        return None

    async def prewarm_ruleset(self, raw_ruleset: dict[str, Any]) -> None:
        """Speculatively compile enabled rules into the text cache while an event is buffered."""
        try:
            raw_rules = raw_ruleset.get("rules", [])
            await asyncio.gather(
                *(self.compile_rule(r) for r in raw_rules if isinstance(r, dict) and r.get("enabled"))
            )
        except Exception:
            pass

    async def compile_ruleset(self, raw_ruleset: dict[str, Any]) -> Ruleset:
        """Compile all rules in a ruleset concurrently, returning sorted immutable Ruleset."""
        raw_rules: list[dict[str, Any]] = raw_ruleset["rules"]
        compiled_list = await asyncio.gather(
            *(self.compile_rule(r) for r in raw_rules)
        )
        sorted_rules = tuple(sorted(compiled_list, key=lambda r: (r.priority, r.id)))
        default = raw_ruleset["default"]
        return Ruleset(
            version=raw_ruleset["version"],
            default_decision=default["decision"],
            default_reason=default["reason"],
            rules=sorted_rules,
        )

    async def compile_rule(self, raw_rule: dict[str, Any]) -> CompiledRule:
        """Compile a single spoken English rule with caching, in-flight dedup, lint, and fallback."""
        rule_id: str = raw_rule["id"]
        priority: int = raw_rule["priority"]
        enabled: bool = raw_rule["enabled"]
        text: str = raw_rule["text"]

        if not enabled:
            return CompiledRule(
                id=rule_id,
                priority=priority,
                enabled=False,
                when={"all": []},
                then=RuleOutcome(decision="APPROVE", reason="NONE", freeze=False),
                stop=False,
                text=text,
                referenced_facts=frozenset(),
            )

        cached = self._cache.get(text)
        if cached is not None:
            when, outcome = cached
        elif text in self._inflight:
            when, outcome = await asyncio.shield(self._inflight[text])
        else:
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[tuple[dict[str, Any], dict[str, Any]]] = loop.create_future()
            self._inflight[text] = fut
            try:
                res = await self._compile_text(text)
                self._cache[text] = res
                if not fut.done():
                    fut.set_result(res)
                when, outcome = res
            except BaseException as exc:
                if not fut.done():
                    fut.set_exception(exc)
                raise
            finally:
                self._inflight.pop(text, None)

        dec = outcome["decision"] if outcome["decision"] in DECISIONS else "APPROVE"
        reason = outcome["reason"] if outcome["reason"] in REASON_CODES else "NONE"
        freeze = bool(outcome.get("freeze")) and dec == "DECLINE"
        stop = bool(outcome.get("stop", False))

        return CompiledRule(
            id=rule_id,
            priority=priority,
            enabled=True,
            when=when,
            then=RuleOutcome(decision=dec, reason=reason, freeze=freeze),
            stop=stop,
            text=text,
            referenced_facts=collect_echoable_facts(when),
        )

    async def _compile_text(self, text: str) -> tuple[dict[str, Any], dict[str, Any]]:
        outcome = parse_outcome(text)
        if outcome["decision"] is None:
            outcome["decision"] = "APPROVE"
        if outcome["reason"] is None:
            outcome["reason"] = "NONE"
        if outcome["stop"] is None:
            outcome["stop"] = False

        provider_info = self._detect_provider()
        if provider_info is not None:
            when = await self._compile_via_llm(text, provider_info)
            if when is not None:
                return when, outcome

        det_when = parse_condition_deterministic(text)
        if det_when is not None and not lint_condition(text, det_when):
            return det_when, outcome
        if det_when is not None:
            logger.warning("Deterministic parse had lint warnings, using best effort: %s", lint_condition(text, det_when))
            return det_when, outcome

        # Ultimate never-match fallback: never emit 422
        logger.error("Failed to compile rule text; using never-match fallback for rule.")
        return {"fact": "unknown.uncompiled", "op": "eq", "value": True}, outcome

    async def _compile_via_llm(
        self,
        text: str,
        provider_info: tuple[str, str, str],
    ) -> dict[str, Any] | None:
        provider, api_key, model = provider_info
        start = time.monotonic()
        prompt_text = text
        best_candidate: dict[str, Any] | None = None

        for attempt in range(2):
            elapsed = time.monotonic() - start
            remaining = min(self._timeout, self._total_budget - elapsed)
            if remaining < 0.55:
                break
            try:
                raw_json = await asyncio.wait_for(
                    self._call_provider(provider, api_key, model, prompt_text),
                    timeout=remaining,
                )
            except Exception as exc:
                logger.warning("LLM compile attempt %d failed (%s): %s", attempt + 1, provider, exc)
                if isinstance(exc, asyncio.TimeoutError) and (self._total_budget - (time.monotonic() - start)) < 1.5:
                    break
                continue

            when = raw_json.get("when") if isinstance(raw_json, dict) else None
            if not isinstance(when, dict):
                prompt_text = f"{text}\n\n[Validator feedback: Output must be {{\"when\": <condition_object>}}]"
                continue

            problems = lint_condition(text, when)
            if not problems:
                return when

            best_candidate = when
            prompt_text = (
                f"{text}\n\n[Validator feedback: Fix these issues in `when`: {'; '.join(problems)}]"
            )

        # If LLM had minor lint mismatch (e.g. unknown keyword handling), check deterministic parser first
        det = parse_condition_deterministic(text)
        if det is not None and not lint_condition(text, det):
            return det
        return best_candidate

    async def _call_provider(
        self,
        provider: str,
        api_key: str,
        model: str,
        user_text: str,
    ) -> dict[str, Any]:
        client = self._get_client()

        if provider == "gemini":
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            gen_cfg: dict[str, Any] = {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            }
            if "2.5-flash" in model.lower():
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
            payload = {
                "system_instruction": {"parts": [{"text": self._system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_text}]}],
                "generationConfig": gen_cfg,
            }
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
            parts = data["candidates"][0]["content"]["parts"]
            txt = "".join(
                p["text"] for p in parts if isinstance(p, dict) and "text" in p and not p.get("thought")
            )
            return _extract_json_object(txt)

        if provider == "anthropic":
            url = "https://api.anthropic.com/v1/messages"
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            payload = {
                "model": model,
                "max_tokens": 1024,
                "temperature": 0.0,
                "system": self._system_prompt,
                "messages": [{"role": "user", "content": user_text}],
                "tools": [
                    {
                        "name": "emit_condition",
                        "description": "Emit the compiled Rule Language condition AST.",
                        "input_schema": {
                            "type": "object",
                            "properties": {"when": {"type": "object"}},
                            "required": ["when"],
                        },
                    }
                ],
                "tool_choice": {"type": "tool", "name": "emit_condition"},
            }
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            for block in data.get("content", []):
                if block.get("type") == "tool_use" and block.get("name") == "emit_condition":
                    return block["input"]
            raise ValueError("Anthropic response missing emit_condition tool_use")

        # OpenAI & OpenRouter compatible chat completions
        if provider == "openai":
            url = "https://api.openai.com/v1/chat/completions"
        else:
            url = "https://openrouter.ai/api/v1/chat/completions"

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": model,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": self._system_prompt},
                {"role": "user", "content": user_text},
            ],
        }
        low_model = model.lower()
        if provider == "openai" and low_model.startswith("gpt-5"):
            # gpt-5* models cut latency >3x with reasoning_effort="none" and support temperature=0.0 only with "none"
            payload["reasoning_effort"] = "none"
            payload["temperature"] = 0.0
        elif not (provider == "openai" and low_model.startswith(("o1", "o3", "o4"))):
            payload["temperature"] = 0.0
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        txt = data["choices"][0]["message"]["content"]
        return _extract_json_object(txt)

    async def aclose(self) -> None:
        """Close underlying HTTP client cleanly."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()


def _extract_json_object(raw: str) -> dict[str, Any]:
    """Parse JSON object from LLM text, stripping optional markdown fences."""
    s = raw.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    return json.loads(s)
