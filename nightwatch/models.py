"""Typed core domain models for Night Watch."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class RuleOutcome:
    """Outcome action of a compiled fraud rule."""

    decision: str  # APPROVE | HOLD | DECLINE
    reason: str
    freeze: bool = False


@dataclass(frozen=True, slots=True)
class CompiledRule:
    """Compiled representation of a single rule in a ruleset."""

    id: str
    priority: int
    enabled: bool
    when: dict[str, Any]
    then: RuleOutcome
    stop: bool
    text: str = ""
    referenced_facts: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class Ruleset:
    """Compiled ruleset in effect for a session."""

    version: str
    default_decision: str
    default_reason: str
    rules: tuple[CompiledRule, ...]  # already sorted by (priority, id)


@dataclass(slots=True)
class Hold:
    """Active or resolved analyst hold reservation on an account."""

    seq: int
    account_id: str
    amount: int
    counterparty_account_id: str | None
    rail: str | None
    open: bool = True
