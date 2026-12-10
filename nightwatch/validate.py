"""Strict boundary validation for Night Watch /decide payloads.

Every 400 error returns one of:
- MALFORMED_JSON
- MISSING_FIELD
- INVALID_FIELD
- UNKNOWN_TYPE
- UNKNOWN_SESSION
- UNKNOWN_ACCOUNT
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from nightwatch.keywords import ENUMS, EVENT_TYPES, MONEY_EVENTS, is_strict_int

if TYPE_CHECKING:
    from nightwatch.session import Session

_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_ENVELOPE_FIELDS = ("session_id", "seq", "type", "ts", "received_at")

_REQUIRED_BY_TYPE: dict[str, tuple[str, ...]] = {
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "RULES_UPDATE": ("rules",),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "SESSION_END": (),
    "SESSION_START": ("config",),
    "SIM_SWAP": ("customer",),
    "TRANSFER": ("customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"),
}

_CUSTOMER_FIELDS = (
    "id",
    "segment",
    "age_band",
    "account_age_days",
    "last_active_days",
    "avg_monthly_out",
    "home_geo",
)
_COUNTERPARTY_FIELDS = ("account_id", "bank", "name", "first_seen")
_BENEFICIARY_FIELDS = ("account_id", "bank", "name")
_MERCHANT_FIELDS = ("id", "category", "country")
_CONFIG_FIELDS = (
    "night_start",
    "night_end",
    "hold_capacity_per_hour",
    "gap_timeout_ms",
    "accounts",
    "rules",
)


def parse_dhaka_ts(value: Any) -> datetime | None:
    """Parse strict YYYY-MM-DDTHH:MM:SS+06:00 timestamp, returning None if invalid."""
    if not isinstance(value, str) or not _TS_RE.match(value):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def is_valid_date(value: Any) -> bool:
    """Return True iff value is a valid YYYY-MM-DD calendar date string."""
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def _missing_keys(obj: dict[str, Any], keys: tuple[str, ...], allow_null: set[str] | None = None) -> bool:
    allow = allow_null or set()
    for key in keys:
        if key not in obj:
            return True
        if key not in allow and obj[key] is None:
            return True
    return False


def validate_envelope(ev: dict[str, Any]) -> str | None:
    """Validate common envelope fields before session lookup."""
    if _missing_keys(ev, _ENVELOPE_FIELDS):
        return "MISSING_FIELD"

    typ = ev["type"]
    if not isinstance(typ, str):
        return "INVALID_FIELD"
    if typ not in EVENT_TYPES:
        return "UNKNOWN_TYPE"

    sid = ev["session_id"]
    if not isinstance(sid, str) or not sid:
        return "INVALID_FIELD"

    seq = ev["seq"]
    if not is_strict_int(seq) or seq < 1:
        return "INVALID_FIELD"

    if parse_dhaka_ts(ev["ts"]) is None:
        return "INVALID_FIELD"
    if parse_dhaka_ts(ev["received_at"]) is None:
        return "INVALID_FIELD"

    return None


def _validate_customer(cust: Any) -> str | None:
    if not isinstance(cust, dict):
        return "INVALID_FIELD"
    if _missing_keys(cust, _CUSTOMER_FIELDS):
        return "MISSING_FIELD"
    if not isinstance(cust["id"], str) or not cust["id"]:
        return "INVALID_FIELD"
    if not isinstance(cust["segment"], str) or cust["segment"] not in ENUMS["customer.segment"]:
        return "INVALID_FIELD"
    if not isinstance(cust["age_band"], str) or cust["age_band"] not in ENUMS["customer.age_band"]:
        return "INVALID_FIELD"
    for int_field in ("account_age_days", "last_active_days", "avg_monthly_out"):
        if not is_strict_int(cust[int_field]) or cust[int_field] < 0:
            return "INVALID_FIELD"
    if not isinstance(cust["home_geo"], str):
        return "INVALID_FIELD"
    return None


def _validate_ruleset_shape(rules: Any) -> str | None:
    if not isinstance(rules, dict):
        return "INVALID_FIELD"
    if _missing_keys(rules, ("version", "default", "rules")):
        return "MISSING_FIELD"
    if not isinstance(rules["version"], str):
        return "INVALID_FIELD"
    default = rules["default"]
    if not isinstance(default, dict):
        return "INVALID_FIELD"
    if _missing_keys(default, ("decision", "reason")):
        return "MISSING_FIELD"
    if not isinstance(rules["rules"], list):
        return "INVALID_FIELD"
    for r in rules["rules"]:
        if not isinstance(r, dict):
            return "INVALID_FIELD"
        if _missing_keys(r, ("id", "priority", "enabled", "text")):
            return "MISSING_FIELD"
        if not isinstance(r["id"], str) or not is_strict_int(r["priority"]):
            return "INVALID_FIELD"
        if not isinstance(r["enabled"], bool) or not isinstance(r["text"], str):
            return "INVALID_FIELD"
    return None


def _validate_config(cfg: Any) -> str | None:
    if not isinstance(cfg, dict):
        return "INVALID_FIELD"
    if _missing_keys(cfg, _CONFIG_FIELDS):
        return "MISSING_FIELD"
    if parse_dhaka_ts(cfg["night_start"]) is None or parse_dhaka_ts(cfg["night_end"]) is None:
        return "INVALID_FIELD"
    if not is_strict_int(cfg["hold_capacity_per_hour"]) or cfg["hold_capacity_per_hour"] < 0:
        return "INVALID_FIELD"
    if not is_strict_int(cfg["gap_timeout_ms"]) or cfg["gap_timeout_ms"] < 0:
        return "INVALID_FIELD"
    accounts = cfg["accounts"]
    if not isinstance(accounts, list):
        return "INVALID_FIELD"
    for acct in accounts:
        if not isinstance(acct, dict):
            return "INVALID_FIELD"
        if _missing_keys(acct, ("account_id", "customer_id", "balance")):
            return "MISSING_FIELD"
        if not isinstance(acct["account_id"], str) or not acct["account_id"]:
            return "INVALID_FIELD"
        if not isinstance(acct["customer_id"], str) or not acct["customer_id"]:
            return "INVALID_FIELD"
        if not is_strict_int(acct["balance"]) or acct["balance"] < 0:
            return "INVALID_FIELD"
    return _validate_ruleset_shape(cfg["rules"])


def validate_event(ev: dict[str, Any], sess: Session | None) -> str | None:
    """Validate event fields, nested blocks, enums, and account membership."""
    typ = ev["type"]
    req = _REQUIRED_BY_TYPE[typ]
    if _missing_keys(ev, req):
        return "MISSING_FIELD"

    if "customer" in req:
        if err := _validate_customer(ev["customer"]):
            return err

    if typ == "SESSION_START":
        return _validate_config(ev["config"])

    if typ == "RULES_UPDATE":
        return _validate_ruleset_shape(ev["rules"])

    if typ == "SESSION_END":
        return None

    if typ == "ANALYST_VERDICT":
        if not is_strict_int(ev["ref_seq"]) or ev["ref_seq"] < 1:
            return "INVALID_FIELD"
        if not isinstance(ev["verdict"], str) or ev["verdict"] not in ENUMS["verdict"]:
            return "INVALID_FIELD"
        return None

    if typ == "LOGIN":
        if not isinstance(ev["device_id"], str) or not isinstance(ev["geo"], str):
            return "INVALID_FIELD"
        if not isinstance(ev["success"], bool):
            return "INVALID_FIELD"
        return None

    if typ == "DEVICE_CHANGE":
        if not isinstance(ev["old_device_id"], str) or not isinstance(ev["new_device_id"], str):
            return "INVALID_FIELD"
        return None

    if typ == "PASSWORD_RESET":
        if not isinstance(ev["device_id"], str) or not isinstance(ev["method"], str):
            return "INVALID_FIELD"
        return None

    if typ == "BENEFICIARY_ADD":
        ben = ev["beneficiary"]
        if not isinstance(ben, dict):
            return "INVALID_FIELD"
        if _missing_keys(ben, _BENEFICIARY_FIELDS):
            return "MISSING_FIELD"
        for k in _BENEFICIARY_FIELDS:
            if not isinstance(ben[k], str):
                return "INVALID_FIELD"
        return None

    if typ == "SIM_SWAP":
        return None

    if typ in MONEY_EVENTS:
        acct = ev["account_id"]
        if not isinstance(acct, str) or not acct:
            return "INVALID_FIELD"
        amt = ev["amount"]
        if not is_strict_int(amt) or amt <= 0:
            return "INVALID_FIELD"

        if typ == "SALARY_CREDIT":
            if not isinstance(ev["source"], str):
                return "INVALID_FIELD"

        elif typ == "REMITTANCE_IN":
            if not isinstance(ev["source_country"], str):
                return "INVALID_FIELD"

        elif typ == "BILL_PAY":
            if not isinstance(ev["biller_category"], str):
                return "INVALID_FIELD"

        elif typ == "CARD_TXN":
            if not isinstance(ev["card_id"], str):
                return "INVALID_FIELD"
            if not isinstance(ev["entry_mode"], str) or ev["entry_mode"] not in ENUMS["entry_mode"]:
                return "INVALID_FIELD"
            merch = ev["merchant"]
            if not isinstance(merch, dict):
                return "INVALID_FIELD"
            if _missing_keys(merch, _MERCHANT_FIELDS):
                return "MISSING_FIELD"
            for k in _MERCHANT_FIELDS:
                if not isinstance(merch[k], str):
                    return "INVALID_FIELD"

        elif typ == "MFS_CASHOUT":
            if not isinstance(ev["agent_id"], str) or not isinstance(ev["geo"], str):
                return "INVALID_FIELD"
            if "memo" in ev and ev["memo"] is not None and not isinstance(ev["memo"], str):
                return "INVALID_FIELD"

        elif typ == "TRANSFER":
            if not isinstance(ev["rail"], str) or ev["rail"] not in ENUMS["rail"]:
                return "INVALID_FIELD"
            if not isinstance(ev["device_id"], str) or not isinstance(ev["geo"], str):
                return "INVALID_FIELD"
            if "memo" in ev and ev["memo"] is not None and not isinstance(ev["memo"], str):
                return "INVALID_FIELD"
            cp = ev["counterparty"]
            if not isinstance(cp, dict):
                return "INVALID_FIELD"
            if _missing_keys(cp, _COUNTERPARTY_FIELDS, allow_null={"first_seen"}):
                return "MISSING_FIELD"
            for k in ("account_id", "bank", "name"):
                if not isinstance(cp[k], str):
                    return "INVALID_FIELD"
            if not cp["account_id"]:
                return "INVALID_FIELD"
            fs = cp["first_seen"]
            if fs is not None and not is_valid_date(fs):
                return "INVALID_FIELD"

        if sess is not None:
            if acct not in sess.bal:
                return "UNKNOWN_ACCOUNT"
            if typ == "TRANSFER" and ev["rail"] == "INTERNAL":
                if ev["counterparty"]["account_id"] not in sess.bal:
                    return "UNKNOWN_ACCOUNT"

    return None
