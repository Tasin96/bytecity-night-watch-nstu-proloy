"""Strict Rule Language evaluator and ruleset execution engine (Rule Language §1.2–1.4)."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Any, Callable

from nightwatch.features import FactContext
from nightwatch.keywords import ECHOABLE_KEYWORDS, is_strict_int, type_tag
from nightwatch.models import CompiledRule, Ruleset

_SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


@dataclass(frozen=True, slots=True)
class EngineResult:
    """Result of evaluating a compiled ruleset on one money-out event."""

    decision: str
    reason_codes: list[str]
    matched_rules: list[str]
    freeze: bool
    facts: dict[str, Any]


def _norm_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(fact_val: Any, op: str, target_val: Any) -> bool:
    """Evaluate a single leaf condition with strict JSON type semantics."""
    if op == "is_missing":
        return fact_val is None
    if fact_val is None:
        return False

    if op in ("eq", "neq"):
        if type_tag(fact_val) != type_tag(target_val):
            return False
        return (fact_val == target_val) if op == "eq" else (fact_val != target_val)

    if op in ("gt", "gte", "lt", "lte"):
        if not (is_strict_int(fact_val) and is_strict_int(target_val)):
            return False
        if op == "gt":
            return fact_val > target_val
        if op == "gte":
            return fact_val >= target_val
        if op == "lt":
            return fact_val < target_val
        return fact_val <= target_val

    if op in ("in", "not_in"):
        if not isinstance(target_val, list):
            return False
        f_tag = type_tag(fact_val)
        hit = any(type_tag(el) == f_tag and el == fact_val for el in target_val)
        return hit if op == "in" else not hit

    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(target_val, list):
            return False
        haystack = _norm_lower(fact_val)
        return any(isinstance(el, str) and _norm_lower(el) in haystack for el in target_val)

    return False


def eval_condition(cond: Any, get_fact: Callable[[str], Any]) -> bool:
    """Recursively evaluate a compiled condition AST."""
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        children = cond["all"]
        return isinstance(children, list) and all(eval_condition(c, get_fact) for c in children)
    if "any" in cond:
        children = cond["any"]
        return isinstance(children, list) and any(eval_condition(c, get_fact) for c in children)
    if "not" in cond:
        return not eval_condition(cond["not"], get_fact)
    fact = cond.get("fact")
    op = cond.get("op")
    if not isinstance(fact, str) or not isinstance(op, str):
        return False
    return eval_leaf(get_fact(fact), op, cond.get("value"))


def collect_echoable_facts(cond: dict[str, Any]) -> frozenset[str]:
    """Walk a condition AST and return all echoable (non-event.*, known) keywords."""
    found: set[str] = set()

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if "all" in node and isinstance(node["all"], list):
            for c in node["all"]:
                walk(c)
        elif "any" in node and isinstance(node["any"], list):
            for c in node["any"]:
                walk(c)
        elif "not" in node:
            walk(node["not"])
        else:
            f = node.get("fact")
            if isinstance(f, str) and f in ECHOABLE_KEYWORDS:
                found.add(f)

    walk(cond)
    return frozenset(found)


def combine_matched(
    matched: list[CompiledRule],
    default_decision: str,
    default_reason: str,
) -> tuple[str, list[str], bool]:
    """Combine matched rules into final (decision, reason_codes, freeze)."""
    if not matched:
        return default_decision, [default_reason], False

    dec = max((r.then.decision for r in matched), key=_SEVERITY.__getitem__)
    reasons: list[str] = []
    for r in matched:
        if r.then.decision == dec and r.then.reason not in reasons:
            reasons.append(r.then.reason)
    freeze = dec == "DECLINE" and any(
        r.then.freeze for r in matched if r.then.decision == "DECLINE"
    )
    return dec, reasons, freeze


def evaluate_ruleset(ruleset: Ruleset, ctx: FactContext) -> EngineResult:
    """Evaluate all enabled rules of the live ruleset and collect echoed facts."""
    enabled_rules = [r for r in ruleset.rules if r.enabled]

    echo_keys: set[str] = set()
    for r in enabled_rules:
        echo_keys.update(r.referenced_facts)

    matched: list[CompiledRule] = []
    matched_ids: list[str] = []

    for r in enabled_rules:
        if eval_condition(r.when, ctx.get):
            matched.append(r)
            matched_ids.append(r.id)
            if r.stop:
                break

    decision, reason_codes, freeze = combine_matched(
        matched, ruleset.default_decision, ruleset.default_reason
    )
    facts = {k: ctx.get(k) for k in sorted(echo_keys)}

    return EngineResult(
        decision=decision,
        reason_codes=reason_codes,
        matched_rules=matched_ids,
        freeze=freeze,
        facts=facts,
    )
