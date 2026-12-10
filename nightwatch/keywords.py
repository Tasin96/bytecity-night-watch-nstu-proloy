"""Single source of truth for Night Watch schema constants and Rule Language §2 keyword table."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


def get_path(obj: Any, path: str) -> Any:
    """Safely traverse a dotted path in nested dicts; returns None if missing."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def is_strict_int(val: Any) -> bool:
    """Return True iff val is an int and not a bool."""
    return isinstance(val, int) and not isinstance(val, bool)


def type_tag(val: Any) -> str:
    """Return canonical Rule Language JSON type tag for strict comparisons."""
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, (int, float)):
        return "num"
    return type(val).__name__


EVENT_TYPES: frozenset[str] = frozenset({
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "BILL_PAY",
    "CARD_TXN",
    "DEVICE_CHANGE",
    "LOGIN",
    "MFS_CASHOUT",
    "PASSWORD_RESET",
    "REMITTANCE_IN",
    "RULES_UPDATE",
    "SALARY_CREDIT",
    "SESSION_END",
    "SESSION_START",
    "SIM_SWAP",
    "TRANSFER",
})

MONEY_IN: frozenset[str] = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT: frozenset[str] = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_EVENTS: frozenset[str] = MONEY_IN | MONEY_OUT
OUT4: tuple[str, ...] = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")

# Top-level event fields defined per event type in Problem Statement §7.3.
# Unlisted fields that appear on an event must be ignored (§7.2).
EVENT_ALLOWED_TOP_FIELDS: dict[str, frozenset[str]] = {
    "ANALYST_VERDICT": frozenset({"type", "ref_seq", "verdict"}),
    "BENEFICIARY_ADD": frozenset({"type", "customer", "beneficiary"}),
    "BILL_PAY": frozenset({"type", "customer", "account_id", "amount", "biller_category"}),
    "CARD_TXN": frozenset({"type", "customer", "account_id", "amount", "card_id", "merchant", "entry_mode"}),
    "DEVICE_CHANGE": frozenset({"type", "customer", "old_device_id", "new_device_id"}),
    "LOGIN": frozenset({"type", "customer", "device_id", "geo", "success"}),
    "MFS_CASHOUT": frozenset({"type", "customer", "account_id", "amount", "agent_id", "geo", "memo"}),
    "PASSWORD_RESET": frozenset({"type", "customer", "device_id", "method"}),
    "REMITTANCE_IN": frozenset({"type", "customer", "account_id", "amount", "source_country"}),
    "RULES_UPDATE": frozenset({"type", "rules"}),
    "SALARY_CREDIT": frozenset({"type", "customer", "account_id", "amount", "source"}),
    "SESSION_END": frozenset({"type"}),
    "SESSION_START": frozenset({"type", "config"}),
    "SIM_SWAP": frozenset({"type", "customer"}),
    "TRANSFER": frozenset({"type", "customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty", "memo"}),
}

def get_event_field(ev: dict[str, Any], dotted_path: str) -> Any:
    """Read an event field only if its top-level key belongs to ev['type'] per §7.3."""
    top = dotted_path.split(".", 1)[0]
    allowed = EVENT_ALLOWED_TOP_FIELDS.get(ev.get("type", ""))
    if allowed is not None and top not in allowed:
        return None
    return get_path(ev, dotted_path)

ENUMS: dict[str, frozenset[str]] = {
    "rail": frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"}),
    "entry_mode": frozenset({"ONLINE", "POS"}),
    "verdict": frozenset({"FRAUD", "LEGIT"}),
    "customer.segment": frozenset({
        "STUDENT",
        "SALARIED",
        "BUSINESS",
        "ELDERLY",
        "EXPAT_FAMILY",
        "GENERAL",
    }),
    "customer.age_band": frozenset({"18-25", "26-35", "36-45", "46-59", "60+"}),
}

RULE_EVENT_TYPES: frozenset[str] = frozenset({
    "LOGIN",
    "DEVICE_CHANGE",
    "SIM_SWAP",
    "PASSWORD_RESET",
    "BENEFICIARY_ADD",
    "TRANSFER",
    "MFS_CASHOUT",
    "CARD_TXN",
    "BILL_PAY",
    "SALARY_CREDIT",
    "REMITTANCE_IN",
    "ANALYST_VERDICT",
})

REASON_CODES: frozenset[str] = frozenset({
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
})

DECISIONS: frozenset[str] = frozenset({"APPROVE", "HOLD", "DECLINE"})
OPERATORS: frozenset[str] = frozenset({
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "contains_any",
    "is_missing",
})

# All 36 event fields defined in Rule Language §2
EVENT_FIELD_DESCRIPTIONS: dict[str, str] = {
    "event.type": "The event type, one of: LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT.",
    "event.amount": "The amount in whole Taka (money events).",
    "event.account_id": "The customer's own account at the bank (money events).",
    "event.customer.id": "The customer identifier.",
    "event.customer.segment": "The customer's segment: STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY or GENERAL.",
    "event.customer.age_band": "The customer's age band: 18-25, 26-35, 36-45, 46-59 or 60+.",
    "event.customer.account_age_days": "Days since the customer's account was opened.",
    "event.customer.last_active_days": "Days since the customer was last active before tonight.",
    "event.customer.avg_monthly_out": "The customer's average monthly outgoing amount in Taka.",
    "event.customer.home_geo": "The customer's usual city or district.",
    "event.geo": "Where this event was made (transfer, MFS cash-out, login).",
    "event.device_id": "The device used (transfer, login, password reset).",
    "event.rail": "The transfer rail: NPSB, BEFTN, RTGS or INTERNAL.",
    "event.memo": "Free text the customer wrote on a transfer or MFS cash-out; may be absent or null.",
    "event.counterparty.account_id": "The payee's account (transfer).",
    "event.counterparty.bank": "The payee's bank (transfer).",
    "event.counterparty.name": "The payee's name (transfer).",
    "event.counterparty.first_seen": "The date this customer first paid this payee, or null if never (transfer).",
    "event.agent_id": "The MFS agent who paid the cash out.",
    "event.card_id": "The card used (card payment).",
    "event.merchant.id": "The merchant (card payment).",
    "event.merchant.category": "What the merchant sells, e.g. GROCERY (card payment).",
    "event.merchant.country": "The merchant's country, e.g. BD (card payment).",
    "event.entry_mode": "How the card was used: ONLINE or POS.",
    "event.biller_category": "What kind of bill, e.g. ELECTRICITY (bill payment).",
    "event.source": "Who paid the salary (salary credit).",
    "event.source_country": "Where the remittance came from (incoming remittance).",
    "event.success": "Whether the login worked (login).",
    "event.old_device_id": "The device before the change (device change).",
    "event.new_device_id": "The device after the change (device change).",
    "event.method": "How the password was reset, e.g. SMS_OTP or CALL_CENTER (password reset).",
    "event.beneficiary.account_id": "The account saved as a payee (beneficiary add).",
    "event.beneficiary.bank": "The saved payee's bank (beneficiary add).",
    "event.beneficiary.name": "The saved payee's name (beneficiary add).",
    "event.ref_seq": "The seq of the earlier event the verdict is about (analyst verdict).",
    "event.verdict": "FRAUD or LEGIT (analyst verdict).",
}
VALID_EVENT_FIELDS: frozenset[str] = frozenset(EVENT_FIELD_DESCRIPTIONS.keys())

# All 8 built-in facts defined in Rule Language §2
BUILTIN_FACT_DESCRIPTIONS: dict[str, str] = {
    "account.balance": "integer — What the customer could still spend from account_id just before this event. Money-out events only.",
    "txn.hour": "integer — The hour a clock in Dhaka showed when the event happened, 0-23. Money-out events only.",
    "txn.geo_is_home": "boolean — Whether geo is exactly customer.home_geo. Money-out events that carry a geo; missing on the others.",
    "txn.amount_pct_of_monthly_avg": "integer — floor(amount * 100 / max(1, avg_monthly_out)). Money-out events only.",
    "counterparty.is_new": "boolean — Whether this is a transfer to a payee this customer has never paid before: first_seen is null. Transfers only; missing on every other event.",
    "counterparty.first_seen_days": "integer — How many days ago, counted on a calendar in Dhaka, the customer first paid this payee. Missing if first_seen is null. Transfers only.",
    "counterparty.confirmed_fraud": "boolean — Whether the bank's analysts have confirmed this payee as a fraudster (a FRAUD verdict on an earlier transfer to it). Transfers only.",
    "counterparty.mins_since_beneficiary_add": "integer — Full minutes that had passed, when this event happened, since this customer last added this payee as a beneficiary (beneficiary.account_id == counterparty.account_id). Missing if never. Transfers only.",
}
BUILTIN_FACTS: frozenset[str] = frozenset(BUILTIN_FACT_DESCRIPTIONS.keys())


@dataclass(frozen=True, slots=True)
class FeatureSpec:
    """Declarative specification for a history-derived feature in Rule Language §2."""

    name: str
    agg: str  # count | sum | max | distinct | latest | mins
    types: tuple[str, ...]
    key: str | None = None
    window_mins: int | None = None
    include_current: bool = False
    field: str | None = None
    flt: Callable[[dict[str, Any]], bool] | None = None
    description: str = ""


FEATURE_SPECS: dict[str, FeatureSpec] = {}


def _reg(
    name: str,
    agg: str,
    types: tuple[str, ...],
    key: str | None = None,
    window_mins: int | None = None,
    include_current: bool = False,
    field: str | None = None,
    flt: Callable[[dict[str, Any]], bool] | None = None,
    description: str = "",
) -> None:
    FEATURE_SPECS[name] = FeatureSpec(
        name=name,
        agg=agg,
        types=types,
        key=key,
        window_mins=window_mins,
        include_current=include_current,
        field=field,
        flt=flt,
        description=description,
    )


def _login_failed(e: dict[str, Any]) -> bool:
    return e.get("success") is False


def _login_ok(e: dict[str, Any]) -> bool:
    return e.get("success") is True


def _is_new_transfer(e: dict[str, Any]) -> bool:
    return get_path(e, "counterparty.first_seen") is None


def _amt_ge_10000(e: dict[str, Any]) -> bool:
    amt = e.get("amount")
    return is_strict_int(amt) and amt >= 10000


def _amt_le_100(e: dict[str, Any]) -> bool:
    amt = e.get("amount")
    return is_strict_int(amt) and amt <= 100


# Register all 48 feature keywords from Rule Language §2 (alphabetical order)
_reg(
    "f.agents_90m",
    agg="distinct",
    types=("MFS_CASHOUT",),
    key="account_id",
    window_mins=90,
    include_current=True,
    field="agent_id",
    description="Distinct event.agent_id among earlier MFS_CASHOUT of same account_id in last 90m (inclusive; current counts too). 0 if none.",
)
_reg(
    "f.bills_20m",
    agg="count",
    types=("BILL_PAY",),
    key="account_id",
    window_mins=20,
    description="Count of earlier BILL_PAY of same account_id in last 20m (current does NOT count). 0 if none.",
)
_reg(
    "f.card_30m",
    agg="count",
    types=("CARD_TXN",),
    key="card_id",
    window_mins=30,
    description="Count of earlier CARD_TXN of same card_id in last 30m (current does NOT count). 0 if none.",
)
_reg(
    "f.card_cnt_5m",
    agg="count",
    types=("CARD_TXN",),
    key="card_id",
    window_mins=5,
    description="Count of earlier CARD_TXN of same card_id in last 5m (current does NOT count). 0 if none.",
)
_reg(
    "f.card_count_10m",
    agg="count",
    types=("CARD_TXN",),
    key="card_id",
    window_mins=10,
    description="Count of earlier CARD_TXN of same card_id in last 10m (current does NOT count). 0 if none.",
)
_reg(
    "f.card_max_120m",
    agg="max",
    types=("CARD_TXN",),
    key="card_id",
    window_mins=120,
    include_current=True,
    field="amount",
    description="Max event.amount among earlier CARD_TXN of same card_id in last 120m (current ALSO counts). Missing if none.",
)
_reg(
    "f.card_max_30m",
    agg="max",
    types=("CARD_TXN",),
    key="card_id",
    window_mins=30,
    field="amount",
    description="Max event.amount among earlier CARD_TXN of same card_id in last 30m (current does NOT count). Missing if none.",
)
_reg(
    "f.card_txn_15m",
    agg="count",
    types=("CARD_TXN",),
    key="card_id",
    window_mins=15,
    description="Count of earlier CARD_TXN of same card_id in last 15m (current does NOT count). 0 if none.",
)
_reg(
    "f.cash_count_60m",
    agg="count",
    types=("MFS_CASHOUT",),
    key="customer.id",
    window_mins=60,
    description="Count of earlier MFS_CASHOUT of same customer.id in last 60m (current does NOT count). 0 if none.",
)
_reg(
    "f.cash_max_45m",
    agg="max",
    types=("MFS_CASHOUT",),
    key="account_id",
    window_mins=45,
    field="amount",
    description="Max event.amount among earlier MFS_CASHOUT of same account_id in last 45m (current does NOT count). Missing if none.",
)
_reg(
    "f.cashouts_10m",
    agg="count",
    types=("MFS_CASHOUT",),
    key="account_id",
    window_mins=10,
    description="Count of earlier MFS_CASHOUT of same account_id in last 10m (current does NOT count). 0 if none.",
)
_reg(
    "f.cp_senders_30m",
    agg="distinct",
    types=("TRANSFER",),
    key="counterparty.account_id",
    window_mins=30,
    include_current=True,
    field="account_id",
    description="Distinct event.account_id among earlier TRANSFER to same counterparty.account_id in last 30m (current ALSO counts). 0 if none.",
)
_reg(
    "f.cust_amt_60m",
    agg="sum",
    types=("TRANSFER", "LOGIN"),
    key="customer.id",
    window_mins=60,
    field="amount",
    description="Sum of event.amount over earlier TRANSFER or LOGIN of same customer.id in last 60m (events without amount skipped; current does NOT count). 0 if none.",
)
_reg(
    "f.dev_big_60m",
    agg="count",
    types=("TRANSFER", "MFS_CASHOUT"),
    key="device_id",
    window_mins=60,
    flt=_amt_ge_10000,
    description="Count of earlier TRANSFER or MFS_CASHOUT of same device_id with event.amount >= 10000 in last 60m (current does NOT count). 0 if none.",
)
_reg(
    "f.dev_fail_30m",
    agg="count",
    types=("LOGIN",),
    key="device_id",
    window_mins=30,
    flt=_login_failed,
    description="Count of earlier failed LOGIN (success=false) of same device_id in last 30m (current does NOT count). 0 if none.",
)
_reg(
    "f.dev_people_60m",
    agg="distinct",
    types=("LOGIN", "TRANSFER"),
    key="device_id",
    window_mins=60,
    field="customer.id",
    description="Distinct event.customer.id among earlier LOGIN or TRANSFER of same device_id in last 60m (current does NOT count). 0 if none.",
)
_reg(
    "f.devices_60m",
    agg="distinct",
    types=("LOGIN",),
    key="customer.id",
    window_mins=60,
    field="device_id",
    description="Distinct event.device_id among earlier LOGIN of same customer.id in last 60m (current does NOT count). 0 if none.",
)
_reg(
    "f.failed_25m",
    agg="count",
    types=("LOGIN",),
    key="customer.id",
    window_mins=25,
    flt=_login_failed,
    description="Count of earlier failed LOGIN (success=false) of same customer.id in last 25m (current does NOT count). 0 if none.",
)
for _n in (20, 30, 45, 60):
    _reg(
        f"f.failed_logins_{_n}m",
        agg="count",
        types=("LOGIN",),
        key="customer.id",
        window_mins=_n,
        flt=_login_failed,
        description=f"Count of earlier failed LOGIN (success=false) of same customer.id in last {_n}m (current does NOT count). 0 if none.",
    )
_reg(
    "f.last_memo",
    agg="latest",
    types=("TRANSFER",),
    key="account_id",
    field="memo",
    description="event.memo of latest earlier TRANSFER of same account_id. Missing if none or no memo.",
)
_reg(
    "f.last_out_memo",
    agg="latest",
    types=("TRANSFER", "MFS_CASHOUT"),
    key="account_id",
    field="memo",
    description="event.memo of latest earlier TRANSFER or MFS_CASHOUT of same account_id. Missing if none or no memo.",
)
_reg(
    "f.last_reset_method",
    agg="latest",
    types=("PASSWORD_RESET",),
    key="customer.id",
    field="method",
    description="event.method of latest earlier PASSWORD_RESET of same customer.id. Missing if none or no method.",
)
_reg(
    "f.mins_since_device_change",
    agg="mins",
    types=("DEVICE_CHANGE",),
    key="customer.id",
    description="Whole minutes rounded down from latest earlier DEVICE_CHANGE of same customer.id to this event. Missing if none.",
)
_reg(
    "f.mins_since_fail",
    agg="mins",
    types=("LOGIN",),
    key="customer.id",
    flt=_login_failed,
    description="Whole minutes rounded down from latest earlier failed LOGIN (success=false) of same customer.id to this event. Missing if none.",
)
_reg(
    "f.mins_since_login",
    agg="mins",
    types=("LOGIN",),
    key="customer.id",
    flt=_login_ok,
    description="Whole minutes rounded down from latest earlier successful LOGIN (success=true) of same customer.id to this event. Missing if none.",
)
_reg(
    "f.mins_since_out",
    agg="mins",
    types=OUT4,
    key="account_id",
    description="Whole minutes rounded down from latest earlier outgoing payment (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of same account_id to this event. Missing if none.",
)
_reg(
    "f.mins_since_reset",
    agg="mins",
    types=("PASSWORD_RESET",),
    key="customer.id",
    description="Whole minutes rounded down from latest earlier PASSWORD_RESET of same customer.id to this event. Missing if none.",
)
_reg(
    "f.mins_since_sim_swap",
    agg="mins",
    types=("SIM_SWAP",),
    key="customer.id",
    description="Whole minutes rounded down from latest earlier SIM_SWAP of same customer.id to this event. Missing if none.",
)
_reg(
    "f.new_device",
    agg="latest",
    types=("DEVICE_CHANGE",),
    key="customer.id",
    field="new_device_id",
    description="event.new_device_id of latest earlier DEVICE_CHANGE of same customer.id. Missing if none or no new_device_id.",
)
_reg(
    "f.out_cnt_60m",
    agg="count",
    types=OUT4,
    key="account_id",
    window_mins=60,
    description="Count of earlier outgoing payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of same account_id in last 60m (current does NOT count). 0 if none.",
)
for _n in (10, 15, 20, 25, 30):
    _reg(
        f"f.out_count_{_n}m",
        agg="count",
        types=OUT4,
        key="account_id",
        window_mins=_n,
        description=f"Count of earlier outgoing payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of same account_id in last {_n}m (current does NOT count). 0 if none.",
    )
_reg(
    "f.out_new_sum_90m",
    agg="sum",
    types=("TRANSFER",),
    key="account_id",
    window_mins=90,
    field="amount",
    flt=_is_new_transfer,
    description="Sum of event.amount over earlier TRANSFER of same account_id whose counterparty.first_seen is missing or null in last 90m (current does NOT count). 0 if none.",
)
_reg(
    "f.out_sum_30m_inc",
    agg="sum",
    types=OUT4,
    key="account_id",
    window_mins=30,
    include_current=True,
    field="amount",
    description="Sum of event.amount over earlier outgoing payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of same account_id in last 30m (current ALSO counts). 0 if none.",
)
for _n in (15, 30, 60, 90):
    _reg(
        f"f.out_sum_{_n}m",
        agg="sum",
        types=OUT4,
        key="account_id",
        window_mins=_n,
        field="amount",
        description=f"Sum of event.amount over earlier outgoing payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of same account_id in last {_n}m (current does NOT count). 0 if none.",
    )
_reg(
    "f.payers_60m",
    agg="distinct",
    types=("TRANSFER",),
    key="counterparty.account_id",
    window_mins=60,
    field="account_id",
    description="Distinct event.account_id among earlier TRANSFER to same counterparty.account_id in last 60m (current does NOT count). 0 if none.",
)
_reg(
    "f.senders_15m",
    agg="distinct",
    types=("TRANSFER",),
    key="counterparty.account_id",
    window_mins=15,
    include_current=True,
    field="account_id",
    description="Distinct event.account_id among earlier TRANSFER to same counterparty.account_id in last 15m (current ALSO counts). 0 if none.",
)
_reg(
    "f.senders_to_cp_60m",
    agg="distinct",
    types=("TRANSFER",),
    key="counterparty.account_id",
    window_mins=60,
    include_current=True,
    field="account_id",
    description="Distinct event.account_id among earlier TRANSFER to same counterparty.account_id in last 60m (current ALSO counts). 0 if none.",
)
_reg(
    "f.small_card_10m",
    agg="count",
    types=("CARD_TXN",),
    key="card_id",
    window_mins=10,
    flt=_amt_le_100,
    description="Count of earlier CARD_TXN of same card_id with event.amount <= 100 in last 10m (current does NOT count). 0 if none.",
)
_reg(
    "f.tr_max_60m",
    agg="max",
    types=("TRANSFER",),
    key="account_id",
    window_mins=60,
    field="amount",
    description="Max event.amount among earlier TRANSFER of same account_id in last 60m (current does NOT count). Missing if none.",
)

ALL_KEYWORDS: frozenset[str] = VALID_EVENT_FIELDS | BUILTIN_FACTS | frozenset(FEATURE_SPECS.keys())
ECHOABLE_KEYWORDS: frozenset[str] = BUILTIN_FACTS | frozenset(FEATURE_SPECS.keys())


def format_keyword_table_for_prompt() -> str:
    """Generate the compact, authoritative keyword table for the LLM compiler prompt."""
    lines: list[str] = ["### Event Fields"]
    for k, desc in EVENT_FIELD_DESCRIPTIONS.items():
        lines.append(f"- `{k}`: {desc}")
    lines.append("\n### Built-in Facts")
    for k, desc in BUILTIN_FACT_DESCRIPTIONS.items():
        lines.append(f"- `{k}`: {desc}")
    lines.append("\n### Features")
    for k in sorted(FEATURE_SPECS):
        lines.append(f"- `{k}`: {FEATURE_SPECS[k].description}")
    return "\n".join(lines)
