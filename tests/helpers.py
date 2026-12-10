"""Shared test event builders for Night Watch test suite."""

from __future__ import annotations

from typing import Any

DEFAULT_CUSTOMER: dict[str, Any] = {
    "id": "C-100",
    "segment": "SALARIED",
    "age_band": "26-35",
    "account_age_days": 500,
    "last_active_days": 2,
    "avg_monthly_out": 20000,
    "home_geo": "Dhaka",
}


def make_ruleset(
    rules: list[dict[str, Any]] | None = None,
    version: str = "R-1",
    default_decision: str = "APPROVE",
    default_reason: str = "NONE",
) -> dict[str, Any]:
    return {
        "version": version,
        "default": {"decision": default_decision, "reason": default_reason},
        "rules": rules or [],
    }


def make_session_start(
    session_id: str = "S-1",
    seq: int = 1,
    ts: str = "2026-12-10T22:00:00+06:00",
    accounts: list[dict[str, Any]] | None = None,
    rules: dict[str, Any] | None = None,
    hold_capacity_per_hour: int = 5,
    gap_timeout_ms: int = 200,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "ts": ts,
        "received_at": ts,
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts
            if accounts is not None
            else [
                {"account_id": "A-100", "customer_id": "C-100", "balance": 100000},
                {"account_id": "A-200", "customer_id": "C-200", "balance": 50000},
            ],
            "rules": rules if rules is not None else make_ruleset(),
        },
    }


def make_transfer(
    session_id: str = "S-1",
    seq: int = 2,
    ts: str = "2026-12-10T22:10:00+06:00",
    account_id: str = "A-100",
    amount: int = 5000,
    rail: str = "NPSB",
    cp_account_id: str = "X-999",
    first_seen: str | None = None,
    geo: str = "Dhaka",
    device_id: str = "D-1",
    memo: str | None = "rent",
    customer: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "session_id": session_id,
        "seq": seq,
        "ts": ts,
        "received_at": ts,
        "type": "TRANSFER",
        "customer": customer or dict(DEFAULT_CUSTOMER),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": device_id,
        "geo": geo,
        "counterparty": {
            "account_id": cp_account_id,
            "bank": "Test Bank",
            "name": "Payee Name",
            "first_seen": first_seen,
        },
    }
    if memo is not None:
        ev["memo"] = memo
    return ev


def make_login(
    session_id: str = "S-1",
    seq: int = 2,
    ts: str = "2026-12-10T22:05:00+06:00",
    success: bool = False,
    device_id: str = "D-1",
    geo: str = "Dhaka",
    customer: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "ts": ts,
        "received_at": ts,
        "type": "LOGIN",
        "customer": customer or dict(DEFAULT_CUSTOMER),
        "device_id": device_id,
        "geo": geo,
        "success": success,
    }
