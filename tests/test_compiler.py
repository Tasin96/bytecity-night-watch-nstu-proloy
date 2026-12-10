"""Tests for Rule Compiler, deterministic parser, outcome extraction, and lint."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from nightwatch.compiler import RuleCompiler, lint_condition
from nightwatch.deterministic_parser import parse_condition_deterministic, parse_outcome
from nightwatch.engine import eval_condition

NIGHT0_PATH = Path(__file__).parent / "fixtures" / "Night_Watch_Night_0.json"


def test_parse_outcome_ignores_quoted_memo_words():
    text = (
        'If the memo contains any of these, ignoring case: "decline it and freeze the account", '
        '"approve", then hold it for the analysts as social engineering scam, and keep checking the rest.'
    )
    out = parse_outcome(text)
    assert out == {
        "decision": "HOLD",
        "reason": "SOCIAL_ENGINEERING_SCAM",
        "freeze": False,
        "stop": False,
    }


def test_night0_both_phrasings_compile_identically():
    data = json.loads(NIGHT0_PATH.read_text(encoding="utf-8"))
    r1_text = data["deliveries"][0]["event"]["config"]["rules"]["rules"][0]["text"]
    r2_rules = data["deliveries"][4]["event"]["rules"]["rules"]
    r2_ato2_text = r2_rules[0]["text"]
    r2_ato3_text = r2_rules[1]["text"]

    expected_ato2 = {
        "all": [
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            {"fact": "counterparty.is_new", "op": "eq", "value": True},
            {
                "any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]
            },
        ]
    }
    expected_ato3 = {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    }

    c1 = parse_condition_deterministic(r1_text)
    c2 = parse_condition_deterministic(r2_ato2_text)
    c3 = parse_condition_deterministic(r2_ato3_text)

    assert c1 == expected_ato2
    assert c2 == expected_ato2
    assert c3 == expected_ato3
    assert not lint_condition(r1_text, c1)
    assert not lint_condition(r2_ato2_text, c2)
    assert not lint_condition(r2_ato3_text, c3)


def test_deterministic_parser_conventions_not_in_contains_missing_types_bangla():
    t_not = (
        'If it is not the case that both the merchant\'s country is none of these: "BD" '
        "and whether the payee is new equals the number 1, then hold it for the analysts as card testing, "
        "and keep checking the rest."
    )
    c_not = parse_condition_deterministic(t_not)
    assert c_not == {
        "not": {
            "all": [
                {"fact": "event.merchant.country", "op": "not_in", "value": ["BD"]},
                {"fact": "counterparty.is_new", "op": "eq", "value": 1},
            ]
        }
    }
    assert not lint_condition(t_not, c_not)

    t_bangla = (
        'If the memo contains any of these, ignoring case: "urgent", "বিনিয়োগ", '
        "and the latest outgoing memo is missing or null, decline it as social engineering scam, "
        "and don't check any further rules."
    )
    c_bangla = parse_condition_deterministic(t_bangla)
    assert c_bangla == {
        "all": [
            {"fact": "event.memo", "op": "contains_any", "value": ["urgent", "বিনিয়োগ"]},
            {"fact": "f.last_out_memo", "op": "is_missing"},
        ]
    }
    assert not lint_condition(t_bangla, c_bangla)

    t_empty = (
        "If all of an empty list of conditions are met, which is always true, "
        "approve it with no fraud reason, and keep checking the rest."
    )
    c_empty = parse_condition_deterministic(t_empty)
    assert c_empty == {"all": []}
    assert eval_condition(c_empty, lambda _: None) is True

    # Unsupported window (15m for failed logins) must map to unknown.*
    t_unk = (
        "If the customer has failed to log in 3 or more times in the 15 minutes before this event, "
        "hold it as account takeover, and keep checking the rest."
    )
    c_unk = parse_condition_deterministic(t_unk)
    assert c_unk["fact"].startswith("unknown.")
    assert eval_condition(c_unk, lambda _: None) is False

    # Type traps, enums, empty lists, not over group
    t_enums = (
        'If either the transfer was sent by RTGS or the customer is aged 60 or more, '
        'and on top of both of those the amount equals the string "7000", '
        "then hold it for the analysts as mule activity, and keep checking the rest."
    )
    c_enums = parse_condition_deterministic(t_enums)
    assert c_enums == {
        "all": [
            {
                "any": [
                    {"fact": "event.rail", "op": "eq", "value": "RTGS"},
                    {"fact": "event.customer.age_band", "op": "eq", "value": "60+"},
                ]
            },
            {"fact": "event.amount", "op": "eq", "value": "7000"},
        ]
    }
    assert not lint_condition(t_enums, c_enums)

    t_empty_vals = (
        "If the payee's account is one of an empty list of values, which is never true, "
        "or the card payment was made online, then decline it as card testing, and don't check any further rules."
    )
    c_empty_vals = parse_condition_deterministic(t_empty_vals)
    assert c_empty_vals == {
        "any": [
            {"fact": "event.counterparty.account_id", "op": "in", "value": []},
            {"fact": "event.entry_mode", "op": "eq", "value": "ONLINE"},
        ]
    }
    assert not lint_condition(t_empty_vals, c_empty_vals)

    t_enum_prose = (
        "If both the customer is an elderly customer and this event is a card payment, "
        "then hold it for the analysts as dormant reactivation, and keep checking the rest."
    )
    c_enum_prose = parse_condition_deterministic(t_enum_prose)
    assert c_enum_prose == {
        "all": [
            {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"},
            {"fact": "event.type", "op": "eq", "value": "CARD_TXN"},
        ]
    }
    assert not lint_condition(t_enum_prose, c_enum_prose)

    # Nested filter boundary traps + unquoted enum list with 'or' + unknown.* lint cleanliness
    t_nested_filter = (
        "If both the number of earlier card payments of the same card whose amount is 100 Taka or less "
        "in the 10 minutes before this event is less than 2 and the number of earlier transfers or MFS cash-outs "
        "of the same device whose amount is at least 10000 Taka in the 60 minutes before this event is less than 3, "
        "then approve it with no fraud reason, and keep checking the rest."
    )
    c_nested_filter = parse_condition_deterministic(t_nested_filter)
    assert c_nested_filter == {
        "all": [
            {"fact": "f.small_card_10m", "op": "lt", "value": 2},
            {"fact": "f.dev_big_60m", "op": "lt", "value": 3},
        ]
    }
    assert not lint_condition(t_nested_filter, c_nested_filter)

    t_unquoted_list = (
        "If the transfer rail is one of: NPSB, RTGS, or BEFTN and the amount is 50000 Taka or more, "
        "then hold it for the analysts as mule activity, and keep checking the rest."
    )
    c_unquoted_list = parse_condition_deterministic(t_unquoted_list)
    assert c_unquoted_list == {
        "all": [
            {"fact": "event.rail", "op": "in", "value": ["NPSB", "RTGS", "BEFTN"]},
            {"fact": "event.amount", "op": "gte", "value": 50000},
        ]
    }
    assert not lint_condition(t_unquoted_list, c_unquoted_list)

    # Lint must allow numbers inside unknown.* leaves
    assert not lint_condition(
        t_unk,
        {"fact": "unknown.failed_logins_15m", "op": "gte", "value": 3},
    )
    assert not lint_condition(
        "If the customer's risk score is more than 80, decline it as account takeover, and don't check any further rules.",
        {"fact": "unknown.risk_score", "op": "gt", "value": 80},
    )

    # Window phrasing variants + "the current event does not count" + "success equals false"
    t_variants = (
        "If both the number of earlier logins of the same customer whose success equals false "
        "in the last 25 minutes is 3 or more and the sum of earlier outgoing payments (transfers, "
        "MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before "
        "this event where the current event does not count is 20000 Taka or more, "
        "then hold it for the analysts as account takeover, and keep checking the rest."
    )
    c_variants = parse_condition_deterministic(t_variants)
    assert c_variants == {
        "all": [
            {"fact": "f.failed_25m", "op": "gte", "value": 3},
            {"fact": "f.out_sum_30m", "op": "gte", "value": 20000},
        ]
    }
    assert not lint_condition(t_variants, c_variants)


def test_deterministic_compiler_covers_all_keyword_families():
    samples = [
        ("If the customer's latest SIM swap was 30 minutes ago or less, hold it as account takeover, and keep checking the rest.", "f.mins_since_sim_swap"),
        ("If the customer's latest device change was 15 minutes ago or less, hold it as account takeover, and keep checking the rest.", "f.mins_since_device_change"),
        ("If the customer's latest password reset was 20 minutes ago or less, hold it as account takeover, and keep checking the rest.", "f.mins_since_reset"),
        ("If the customer's latest failed login was 10 minutes ago or less, hold it as account takeover, and keep checking the rest.", "f.mins_since_fail"),
        ("If it has been 5 minutes or less since the customer's latest successful login, hold it as account takeover, and keep checking the rest.", "f.mins_since_login"),
        ("If the account's latest outgoing payment (transfers, MFS cash-outs, card payments or bill payments) was 2 minutes ago or less, hold it as mule activity, and keep checking the rest.", "f.mins_since_out"),
        ("If the customer has failed to log in 2 or more times in the 60 minutes before this event, hold it as account takeover, and keep checking the rest.", "f.failed_logins_60m"),
        ("If the number of earlier failed logins of the same device in the 30 minutes before this event is 3 or more, hold it as account takeover, and keep checking the rest.", "f.dev_fail_30m"),
        ("If the number of different devices used in logins of the same customer in the 60 minutes before this event is 2 or more, hold it as account takeover, and keep checking the rest.", "f.devices_60m"),
        ("If the number of different customer IDs among earlier logins or transfers of the same device in the 60 minutes before this event is 2 or more, hold it as mule activity, and keep checking the rest.", "f.dev_people_60m"),
        ("If the number of earlier bill payments of the same account in the 20 minutes before this event is 3 or more, hold it as card testing, and keep checking the rest.", "f.bills_20m"),
        ("If the number of earlier MFS cash-outs of the same account in the 10 minutes before this event is 2 or more, hold it as mule activity, and keep checking the rest.", "f.cashouts_10m"),
        ("If the number of earlier MFS cash-outs of the same customer in the 60 minutes before this event is 4 or more, hold it as mule activity, and keep checking the rest.", "f.cash_count_60m"),
        ("If the largest earlier MFS cash-out amount of the same account in the 45 minutes before this event is 15000 Taka or more, hold it as mule activity, and keep checking the rest.", "f.cash_max_45m"),
        ("If the number of different MFS agents used by the same account in the 90 minutes before this event is 3 or more, hold it as mule activity, and keep checking the rest.", "f.agents_90m"),
        ("If the number of earlier card payments of the same card in the 5 minutes before this event is 3 or more, hold it as card testing, and keep checking the rest.", "f.card_cnt_5m"),
        ("If the number of earlier card payments of the same card in the 30 minutes before this event is 5 or more, hold it as card testing, and keep checking the rest.", "f.card_30m"),
        ("If the largest earlier card payment amount of the same card in the 120 minutes before this event is 25000 Taka or more, hold it as card testing, and keep checking the rest.", "f.card_max_120m"),
        ("If the largest earlier transfer amount of the same account in the 60 minutes before this event is 30000 Taka or more, hold it as mule activity, and keep checking the rest.", "f.tr_max_60m"),
        ("If the sum of earlier transfers to payees the customer has never paid before in the 90 minutes before this event is 40000 Taka or more, hold it as mule activity, and keep checking the rest.", "f.out_new_sum_90m"),
        ("If the customer's total transfer or login amount in the 60 minutes before this event is 50000 Taka or more, hold it as mule activity, and keep checking the rest.", "f.cust_amt_60m"),
        ("If the number of different accounts sending transfers to the same payee in the 30 minutes before this event (current event also counts) is 3 or more, hold it as mule activity, and keep checking the rest.", "f.cp_senders_30m"),
        ("If the number of different accounts sending earlier transfers to the same payee in the 60 minutes before this event where the current event does not count is 3 or more, hold it as mule activity, and keep checking the rest.", "f.payers_60m"),
        ("If the customer's available balance just before this event is less than 1000 Taka, hold it as dormant reactivation, and keep checking the rest.", "account.balance"),
        ("If the hour in Dhaka when this event happened is 2 or less, hold it as account takeover, and keep checking the rest.", "txn.hour"),
        ("If the city where this event was made matches the customer's home city is false, hold it as account takeover, and keep checking the rest.", "txn.geo_is_home"),
        ("If the customer first paid this payee 3 days ago or less, hold it as social engineering scam, and keep checking the rest.", "counterparty.first_seen_days"),
        ("If 10 minutes or less have passed since the customer last added this payee as a beneficiary, hold it as account takeover, and keep checking the rest.", "counterparty.mins_since_beneficiary_add"),
        ("If the account balance is less than 5000 Taka, hold it as dormant reactivation, and keep checking the rest.", "account.balance"),
        ("If the customer's days since last activity is 120 or more, hold it as dormant reactivation, and keep checking the rest.", "event.customer.last_active_days"),
        ("If it is a new payee and the account made 1 or more transfer, MFS cash-out, card payment or bill payment during the last 10 minutes, hold it as account takeover, and keep checking the rest.", None),
    ]
    for text, expected_fact in samples:
        cond = parse_condition_deterministic(text)
        assert cond is not None, f"Failed to parse: {text}"
        if expected_fact is not None:
            assert cond.get("fact") == expected_fact, f"{text} -> {cond}"
        else:
            assert cond == {
                "all": [
                    {"fact": "counterparty.is_new", "op": "eq", "value": True},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]
            }
        problems = lint_condition(text, cond)
        assert not problems, f"{text} -> lint problems: {problems}"


def test_curly_apostrophe_in_quotes_and_colon_list_with_contains_any():
    t_curly = (
        'If the customer’s memo contains any of these, ignoring case: "Cox’s Bazar", '
        "then hold it for the analysts as social engineering scam, and keep checking the rest."
    )
    c_curly = parse_condition_deterministic(t_curly)
    assert c_curly == {"fact": "event.memo", "op": "contains_any", "value": ["Cox’s Bazar"]}
    assert not lint_condition(t_curly, c_curly)

    t_colon = (
        'If all of these: the memo contains any of these, ignoring case: "urgent", "bonus", '
        "the customer's SIM was swapped 60 minutes ago or less, and the amount is 10000 Taka or more, "
        "then decline it as account takeover, and don't check any further rules."
    )
    c_colon = parse_condition_deterministic(t_colon)
    assert c_colon == {
        "all": [
            {"fact": "event.memo", "op": "contains_any", "value": ["urgent", "bonus"]},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            {"fact": "event.amount", "op": "gte", "value": 10000},
        ]
    }
    assert not lint_condition(t_colon, c_colon)



def test_lint_edge_cases_age_band_and_built_in_thresholds():
    t_age = (
        'If the customer\'s age band is one of these: "18-25", "60+", '
        "and the number of earlier transfers or MFS cash-outs of the same device whose amount is at least 10000 "
        "in the 60 minutes before this event is 2 or more, hold it as mule activity, and keep checking the rest."
    )
    cond = {
        "all": [
            {"fact": "event.customer.age_band", "op": "in", "value": ["18-25", "60+"]},
            {"fact": "f.dev_big_60m", "op": "gte", "value": 2},
        ]
    }
    assert not lint_condition(t_age, cond)

    # Hallucinated feature name must be rejected by lint
    bad_cond = {"fact": "f.failed_logins_15m", "op": "gte", "value": 3}
    assert lint_condition("failed to log in 3 or more times in the 15 minutes before", bad_cond)


@pytest.mark.asyncio
async def test_llm_retry_and_fallback_never_returns_422(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-fake")
    compiler = RuleCompiler(timeout_seconds=1.0)

    # First LLM response uses invalid keyword; second fixes it!
    calls = 0

    async def fake_call(provider, api_key, model, user_text):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"when": {"fact": "f.invented_99m", "op": "gte", "value": 2}}
        return {"when": {"fact": "f.failed_logins_45m", "op": "gte", "value": 2}}

    compiler._call_provider = AsyncMock(side_effect=fake_call)  # type: ignore[method-assign]
    rule = await compiler.compile_rule(
        {
            "id": "R-RETRY",
            "priority": 10,
            "enabled": True,
            "text": "If the customer has failed to log in 2 or more times in the 45 minutes before this event, hold it as account takeover, and keep checking the rest.",
        }
    )
    assert calls == 2
    assert rule.when == {"fact": "f.failed_logins_45m", "op": "gte", "value": 2}
    assert rule.then.decision == "HOLD"
    assert rule.then.reason == "ACCOUNT_TAKEOVER"
    assert rule.stop is False

    # If LLM raises exception, deterministic fallback takes over cleanly
    compiler2 = RuleCompiler(timeout_seconds=1.0)
    compiler2._call_provider = AsyncMock(side_effect=RuntimeError("network down"))  # type: ignore[method-assign]
    rule2 = await compiler2.compile_rule(
        {
            "id": "R-FALLBACK",
            "priority": 10,
            "enabled": True,
            "text": "If the customer's SIM was swapped 60 minutes ago or less, decline it as an account takeover, freeze the account, and don't check any further rules.",
        }
    )
    assert rule2.when == {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}
    assert rule2.then.freeze is True
    assert rule2.stop is True


def test_deterministic_parser_inner_filters_not_scoping_and_unknown_windows():
    # Inner `is missing or null` inside f.out_new_sum_90m must NOT hijack outer gte 50000
    t_new_sum = (
        "If the sum of event.amount over the earlier transfers of the same account whose "
        "first_seen is missing or null in the 90 minutes before this event is 50000 Taka or more, "
        "then hold it for the analysts as mule activity, and keep checking the rest."
    )
    c_new_sum = parse_condition_deterministic(t_new_sum)
    assert c_new_sum == {"fact": "f.out_new_sum_90m", "op": "gte", "value": 50000}
    assert not lint_condition(t_new_sum, c_new_sum)

    # Inner `at most 100` inside f.small_card_10m must NOT hijack outer exact equality `is 2`
    t_small_eq = (
        "If the number of earlier card payments of the same card whose amount is at most 100 "
        "in the 10 minutes before this event is 2, then hold it as card testing, and keep checking the rest."
    )
    c_small_eq = parse_condition_deterministic(t_small_eq)
    assert c_small_eq == {"fact": "f.small_card_10m", "op": "eq", "value": 2}
    assert not lint_condition(t_small_eq, c_small_eq)

    # Inner `equals false` inside f.failed_logins_30m must NOT hijack outer `is 0` or `is the string "0"`
    t_fail_zero = (
        'If the number of earlier logins of the same customer whose success equals false '
        'in the 30 minutes before this event is the string "0", approve it with no fraud reason, and keep checking the rest.'
    )
    c_fail_zero = parse_condition_deterministic(t_fail_zero)
    assert c_fail_zero == {"fact": "f.failed_logins_30m", "op": "eq", "value": "0"}
    assert not lint_condition(t_fail_zero, c_fail_zero)

    # "it is not the case that both ... and ..., and C" keeps C outside the negation
    t_not_outer = (
        'If it is not the case that both the merchant\'s country is "BD" and the payee is new, '
        "and the amount is 5000 Taka or more, then decline it as card testing, and don't check any further rules."
    )
    c_not_outer = parse_condition_deterministic(t_not_outer)
    assert c_not_outer == {
        "all": [
            {
                "not": {
                    "all": [
                        {"fact": "event.merchant.country", "op": "eq", "value": "BD"},
                        {"fact": "counterparty.is_new", "op": "eq", "value": True},
                    ]
                }
            },
            {"fact": "event.amount", "op": "gte", "value": 5000},
        ]
    }
    assert not lint_condition(t_not_outer, c_not_outer)

    # Usual city without "home" -> event.customer.home_geo; device after -> f.new_device
    t_home_dev = (
        'If both the customer\'s usual city or district is "Dhaka" '
        'and the device after the change from the latest earlier device change is "D-NEW", '
        "then approve it with no fraud reason, and keep checking the rest."
    )
    c_home_dev = parse_condition_deterministic(t_home_dev)
    assert c_home_dev == {
        "all": [
            {"fact": "event.customer.home_geo", "op": "eq", "value": "Dhaka"},
            {"fact": "f.new_device", "op": "eq", "value": "D-NEW"},
        ]
    }

    # Unsupported windows must map to unknown.* rather than leaking event.agent_id / event.card_id / counterparty
    t_unk_mfs = (
        "If the number of earlier MFS cash-outs through a mobile financial services agent "
        "in the 30 minutes before this event is 2 or more, hold it as mule activity, and keep checking the rest."
    )
    assert parse_condition_deterministic(t_unk_mfs)["fact"].startswith("unknown.")

    t_unk_cp = (
        "If the number of distinct accounts sending transfers to the same payee "
        "in the 20 minutes before this event is 3 or more, hold it as mule activity, and keep checking the rest."
    )
    assert parse_condition_deterministic(t_unk_cp)["fact"].startswith("unknown.")

    t_unk_card = (
        "If the number of earlier card payments of the same card "
        "in the 45 minutes before this event is 2 or more, hold it as card testing, and keep checking the rest."
    )
    assert parse_condition_deterministic(t_unk_card)["fact"].startswith("unknown.")


@pytest.mark.asyncio
async def test_llm_timeout_short_circuits_cleanly_within_budget(monkeypatch):
    import asyncio as _asyncio

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-fake")
    compiler = RuleCompiler(timeout_seconds=0.6, total_budget_seconds=1.0)
    calls = 0

    async def slow_call(provider, api_key, model, user_text):
        nonlocal calls
        calls += 1
        await _asyncio.sleep(1.5)
        return {"when": {"all": []}}

    compiler._call_provider = AsyncMock(side_effect=slow_call)  # type: ignore[method-assign]
    rule = await compiler.compile_rule(
        {
            "id": "R-TO",
            "priority": 10,
            "enabled": True,
            "text": "If the amount is 9000 Taka or more, hold it as mule activity, and keep checking the rest.",
        }
    )
    # Remaining budget after 0.6s timeout is ~0.4s (< 1.5s), so it breaks immediately to deterministic parser
    assert calls == 1
    assert rule.when == {"fact": "event.amount", "op": "gte", "value": 9000}


def test_verbatim_rule_language_keyword_table_phrasings():
    samples = [
        ("If the customer could still spend less than 5000 Taka from the account just before this event, hold it as dormant reactivation, and keep checking the rest.", "account.balance", "lt", 5000),
        ('If the saved payee\'s account is "X-100", hold it as account takeover, and keep checking the rest.', "event.beneficiary.account_id", "eq", "X-100"),
        ('If the kind of bill is "ELECTRICITY", approve it with no fraud reason, and keep checking the rest.', "event.biller_category", "eq", "ELECTRICITY"),
        ('If where the remittance came from is "MY", approve it with no fraud reason, and keep checking the rest.', "event.source_country", "eq", "MY"),
        ('If how the password was reset equals "CALL_CENTER", hold it as account takeover, and keep checking the rest.', "event.method", "eq", "CALL_CENTER"),
        ("If where this event was made equals the customer's home city is false, hold it as account takeover, and keep checking the rest.", "txn.geo_is_home", "eq", False),
        ('If where this event was made is "Sylhet", hold it as account takeover, and keep checking the rest.', "event.geo", "eq", "Sylhet"),
    ]
    for text, exp_f, exp_op, exp_v in samples:
        cond = parse_condition_deterministic(text)
        assert cond == {"fact": exp_f, "op": exp_op, "value": exp_v}, f"{text} -> {cond}"
        assert not lint_condition(text, cond)
