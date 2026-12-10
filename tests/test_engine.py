"""Tests for Rule Language operators, strict types, evaluation order, and fact echoing."""

from __future__ import annotations

from datetime import datetime

from nightwatch.engine import eval_condition, eval_leaf, evaluate_ruleset
from nightwatch.features import FactContext
from nightwatch.models import CompiledRule, RuleOutcome, Ruleset
from tests.helpers import make_transfer


def test_operators_strict_types_and_missing():
    # Missing fact: only is_missing is true; neq and not_in are FALSE
    assert eval_leaf(None, "is_missing", None) is True
    assert eval_leaf(None, "eq", None) is False
    assert eval_leaf(None, "neq", 1) is False
    assert eval_leaf(None, "not_in", ["A"]) is False
    assert eval_leaf(None, "gt", 0) is False
    assert eval_leaf(None, "contains_any", [""]) is False

    # Type strictness: bool vs int, str vs int
    assert eval_leaf(True, "eq", 1) is False
    assert eval_leaf(1, "eq", True) is False
    assert eval_leaf(True, "neq", 1) is False
    assert eval_leaf(1, "eq", "1") is False
    assert eval_leaf(True, "gt", 0) is False

    # Strings exact (case-sensitive, no trimming)
    assert eval_leaf("Dhaka", "eq", "Dhaka") is True
    assert eval_leaf("Dhaka", "eq", "dhaka") is False
    assert eval_leaf("Dhaka", "eq", "Dhaka ") is False

    # in / not_in with empty and mixed-type arrays
    assert eval_leaf(True, "in", [1, "true"]) is False
    assert eval_leaf(True, "not_in", [1, "true"]) is True
    assert eval_leaf("BD", "in", []) is False
    assert eval_leaf("BD", "not_in", []) is True

    # contains_any: NFC + lower-case, "" matches present string
    assert eval_leaf("Invest BONUS", "contains_any", ["bonus"]) is True
    assert eval_leaf("e\u0301", "contains_any", ["\u00e9"]) is True  # NFC normalization
    assert eval_leaf("abc", "contains_any", [""]) is True
    assert eval_leaf("", "contains_any", [""]) is True
    assert eval_leaf(123, "contains_any", ["1"]) is False

    # not over missing fact leaf flips False -> True; non-dict AST nodes never raise
    assert eval_condition({"not": {"fact": "f.last_memo", "op": "neq", "value": "x"}}, lambda _: None) is True
    assert eval_condition({"all": []}, lambda _: None) is True
    assert eval_condition({"any": []}, lambda _: None) is False
    assert eval_condition(None, lambda _: None) is False
    assert eval_condition({"not": None}, lambda _: None) is True


def test_rule_priority_tie_break_stop_and_facts_echo():
    ev = make_transfer(seq=2, ts="2026-12-10T23:15:00+06:00", amount=5000)
    dt = datetime.fromisoformat(ev["ts"])
    ctx = FactContext(cur=ev, cur_dt=dt, cur_t=int(dt.timestamp()), hist=[], bal_before=80000, fraud_payees=set())

    r_disabled = CompiledRule(
        id="R-00",
        priority=1,
        enabled=False,
        when={"fact": "f.card_30m", "op": "gte", "value": 1},
        then=RuleOutcome("DECLINE", "CARD_TESTING", freeze=True),
        stop=True,
        referenced_facts=frozenset({"f.card_30m"}),
    )
    r_stop = CompiledRule(
        id="R-B",
        priority=10,
        enabled=True,
        when={"fact": "counterparty.is_new", "op": "eq", "value": True},
        then=RuleOutcome("HOLD", "ACCOUNT_TAKEOVER", freeze=False),
        stop=True,
        referenced_facts=frozenset({"counterparty.is_new"}),
    )
    r_after_stop = CompiledRule(
        id="R-C",
        priority=20,
        enabled=True,
        when={"fact": "f.failed_logins_45m", "op": "gte", "value": 1},
        then=RuleOutcome("DECLINE", "MULE_ACTIVITY", freeze=True),
        stop=False,
        referenced_facts=frozenset({"f.failed_logins_45m"}),
    )
    # Test priority tie-breaking by id codepoint: "R-A" < "R-B"
    r_tie = CompiledRule(
        id="R-A",
        priority=10,
        enabled=True,
        when={"fact": "event.amount", "op": "gt", "value": 999999},  # won't match
        then=RuleOutcome("APPROVE", "NONE"),
        stop=False,
        referenced_facts=frozenset({"account.balance"}),
    )

    ruleset = Ruleset(
        version="V1",
        default_decision="APPROVE",
        default_reason="NONE",
        rules=tuple(sorted([r_disabled, r_stop, r_after_stop, r_tie], key=lambda r: (r.priority, r.id))),
    )
    res = evaluate_ruleset(ruleset, ctx)
    assert res.decision == "HOLD"
    assert res.reason_codes == ["ACCOUNT_TAKEOVER"]
    assert res.matched_rules == ["R-B"]
    assert res.freeze is False
    # Must echo enabled rules' non-event facts (even R-A non-matching & R-C after stop!), NOT disabled R-00's f.card_30m or event.amount
    assert res.facts == {
        "account.balance": 80000,
        "counterparty.is_new": True,
        "f.failed_logins_45m": 0,
    }
