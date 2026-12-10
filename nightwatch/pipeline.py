"""Money pipeline (Problem Statement §10) and per-event state transitions."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from nightwatch.engine import evaluate_ruleset
from nightwatch.features import FactContext
from nightwatch.keywords import MONEY_IN, MONEY_OUT
from nightwatch.models import Hold

if TYPE_CHECKING:
    from nightwatch.session import Session

PLAIN_ACK: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def _ack_copy() -> dict[str, Any]:
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def _record_history(sess: Session, ev: dict[str, Any], dt: datetime, t: int) -> None:
    if sess.history and t < sess.history[-1]["_t"]:
        sess.ts_monotonic = False
    sess.history.append({**ev, "_t": t, "_dt": dt})
    sess.processed_events[ev["seq"]] = ev


async def process_event(sess: Session, ev: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Process a validated event strictly in seq order under the session lock."""
    typ = ev["type"]
    dt = datetime.fromisoformat(ev["ts"])
    t = int(dt.timestamp())

    if typ == "SESSION_START":
        sess.ruleset = await sess.compiler.compile_ruleset(ev["config"]["rules"])
        _record_history(sess, ev, dt, t)
        return 200, _ack_copy()

    if typ == "RULES_UPDATE":
        sess.ruleset = await sess.compiler.compile_ruleset(ev["rules"])
        _record_history(sess, ev, dt, t)
        return 200, _ack_copy()

    if typ == "ANALYST_VERDICT":
        _apply_analyst_verdict(sess, ev["ref_seq"], ev["verdict"])
        _record_history(sess, ev, dt, t)
        return 200, _ack_copy()

    if typ in MONEY_IN:
        acct = ev["account_id"]
        amt = ev["amount"]
        sess.bal[acct] += amt
        bal_after = sess.bal[acct]
        _record_history(sess, ev, dt, t)
        return 200, {
            "decision": "APPROVE",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
            "balance_after": bal_after,
            "explanation": f"APPROVE {typ} (+{amt} Taka) credited to {acct}; balance_after={bal_after}.",
        }

    if typ in MONEY_OUT:
        return _process_money_out(sess, ev, dt, t)

    # All other valid non-money events (LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, SESSION_END)
    _record_history(sess, ev, dt, t)
    return 200, _ack_copy()


def _apply_analyst_verdict(sess: Session, ref_seq: int, verdict: str) -> None:
    hold = sess.holds.get(ref_seq)
    if hold is not None and hold.open:
        hold.open = False
        if verdict == "FRAUD":
            sess.bal[hold.account_id] += hold.amount
        else:  # LEGIT -> capture: reservation becomes final debit
            if hold.rail == "INTERNAL" and hold.counterparty_account_id is not None:
                sess.bal[hold.counterparty_account_id] += hold.amount

    ref_ev = sess.processed_events.get(ref_seq)
    if verdict == "FRAUD" and ref_ev is not None and ref_ev["type"] == "TRANSFER":
        sess.fraud_payees.add(ref_ev["counterparty"]["account_id"])


def _process_money_out(
    sess: Session,
    ev: dict[str, Any],
    dt: datetime,
    t: int,
) -> tuple[int, dict[str, Any]]:
    acct = ev["account_id"]
    amt = ev["amount"]
    typ = ev["type"]

    # Step 2: Frozen account check
    if acct in sess.frozen:
        bal_after = sess.bal[acct]
        _record_history(sess, ev, dt, t)
        return 200, {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_FROZEN"],
            "matched_rules": [],
            "actions": [],
            "balance_after": bal_after,
            "explanation": f"DECLINE {typ} ({amt} Taka): account {acct} is frozen.",
        }

    # Step 3: Available balance check
    if sess.bal[acct] < amt:
        bal_after = sess.bal[acct]
        _record_history(sess, ev, dt, t)
        return 200, {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": bal_after,
            "explanation": (
                f"DECLINE {typ} ({amt} Taka): available balance {bal_after} is lower than {amt}."
            ),
        }

    # Step 4: Rule engine evaluation
    ctx = FactContext(
        cur=ev,
        cur_dt=dt,
        cur_t=t,
        hist=sess.history,
        bal_before=sess.bal[acct],
        fraud_payees=sess.fraud_payees,
        ts_monotonic=sess.ts_monotonic,
    )
    eng = evaluate_ruleset(sess.ruleset, ctx)
    decision = eng.decision
    reason_codes = list(eng.reason_codes)
    matched_rules = list(eng.matched_rules)
    freeze = eng.freeze
    facts = eng.facts

    # Step 5: Hold capacity check (Dhaka calendar hour)
    hour_key = (dt.year, dt.month, dt.day, dt.hour)
    if decision == "HOLD" and sess.hold_used.get(hour_key, 0) >= sess.cap:
        decision = "APPROVE"
        reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
        freeze = False

    # Step 6: Freeze action
    if decision == "DECLINE" and freeze:
        actions = [{"type": "FREEZE", "account_id": acct}]
        sess.frozen.add(acct)
    else:
        actions = []

    # Step 7: Apply ledger mutation and store
    cp_acct = ev["counterparty"]["account_id"] if typ == "TRANSFER" else None
    rail = ev["rail"] if typ == "TRANSFER" else None

    if decision == "APPROVE":
        sess.bal[acct] -= amt
        if rail == "INTERNAL" and cp_acct is not None:
            sess.bal[cp_acct] += amt
    elif decision == "HOLD":
        sess.bal[acct] -= amt
        sess.hold_used[hour_key] = sess.hold_used.get(hour_key, 0) + 1
        sess.holds[ev["seq"]] = Hold(
            seq=ev["seq"],
            account_id=acct,
            amount=amt,
            counterparty_account_id=cp_acct,
            rail=rail,
            open=True,
        )

    bal_after = sess.bal[acct]
    _record_history(sess, ev, dt, t)

    rule_desc = ", ".join(matched_rules) if matched_rules else "default"
    reason_desc = ", ".join(reason_codes)
    fact_desc = ", ".join(f"{k}={v}" for k, v in facts.items())
    explanation = f"{decision} by {rule_desc} ({reason_desc})"
    if fact_desc:
        explanation += f"; facts: {fact_desc}"
    explanation += "."

    return 200, {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": bal_after,
        "facts": facts,
        "explanation": explanation,
    }
