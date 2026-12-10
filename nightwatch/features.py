"""Table-driven feature engine and built-in fact computation (Rule Language §1.5, §1.6, §2)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from nightwatch.keywords import (
    BUILTIN_FACTS,
    FEATURE_SPECS,
    MONEY_OUT,
    VALID_EVENT_FIELDS,
    FeatureSpec,
    get_event_field,
    get_path,
    is_strict_int,
    type_tag,
)


@dataclass(slots=True)
class FactContext:
    """Immutable per-event view of session state used to compute facts and features."""

    cur: dict[str, Any]
    cur_dt: datetime
    cur_t: int
    hist: list[dict[str, Any]]
    bal_before: int | None
    fraud_payees: set[str]
    ts_monotonic: bool = False
    _cache: dict[str, Any] = field(default_factory=dict)

    def get(self, fact_name: str) -> Any:
        """Resolve any keyword (event.*, built-in fact, or f.* feature) with memoization."""
        if fact_name in self._cache:
            return self._cache[fact_name]
        val = self._compute(fact_name)
        self._cache[fact_name] = val
        return val

    def _compute(self, fact_name: str) -> Any:
        if fact_name.startswith("event."):
            if fact_name not in VALID_EVENT_FIELDS:
                return None
            return get_event_field(self.cur, fact_name[6:])
        if fact_name in BUILTIN_FACTS:
            return compute_builtin_fact(fact_name, self)
        spec = FEATURE_SPECS.get(fact_name)
        if spec is not None:
            return compute_feature(spec, self)
        return None


def compute_builtin_fact(name: str, ctx: FactContext) -> Any:
    """Compute one of the 8 built-in facts from Rule Language §2."""
    cur = ctx.cur
    typ = cur["type"]

    if name == "account.balance":
        return ctx.bal_before if typ in MONEY_OUT else None

    if name == "txn.hour":
        return ctx.cur_dt.hour if typ in MONEY_OUT else None

    if name == "txn.geo_is_home":
        if typ not in ("TRANSFER", "MFS_CASHOUT"):
            return None
        geo = cur.get("geo")
        home = get_path(cur, "customer.home_geo")
        if geo is None or home is None:
            return None
        return geo == home

    if name == "txn.amount_pct_of_monthly_avg":
        if typ not in MONEY_OUT:
            return None
        amount = cur.get("amount")
        avg = get_path(cur, "customer.avg_monthly_out")
        if amount is None or avg is None:
            return None
        return (amount * 100) // max(1, avg)

    if name == "counterparty.is_new":
        if typ != "TRANSFER":
            return None
        return get_path(cur, "counterparty.first_seen") is None

    if name == "counterparty.first_seen_days":
        if typ != "TRANSFER":
            return None
        fs = get_path(cur, "counterparty.first_seen")
        if fs is None:
            return None
        return (ctx.cur_dt.date() - date.fromisoformat(fs)).days

    if name == "counterparty.confirmed_fraud":
        if typ != "TRANSFER":
            return None
        cp_id = get_path(cur, "counterparty.account_id")
        return cp_id in ctx.fraud_payees

    if name == "counterparty.mins_since_beneficiary_add":
        if typ != "TRANSFER":
            return None
        cid = get_path(cur, "customer.id")
        cp_id = get_path(cur, "counterparty.account_id")
        if cid is None or cp_id is None:
            return None
        for past in reversed(ctx.hist):
            if (
                past["type"] == "BENEFICIARY_ADD"
                and get_path(past, "customer.id") == cid
                and get_path(past, "beneficiary.account_id") == cp_id
            ):
                return (ctx.cur_t - past["_t"]) // 60
        return None

    return None


def _keys_equal(a: Any, b: Any) -> bool:
    return type_tag(a) == type_tag(b) and a == b


def compute_feature(spec: FeatureSpec, ctx: FactContext) -> Any:
    """Compute one of the 48 table-driven f.* features."""
    cur = ctx.cur
    kv: Any = None
    if spec.key is not None:
        kv = get_event_field(cur, spec.key)
        if kv is None:
            return None

    def matches(ev: dict[str, Any]) -> bool:
        if ev["type"] not in spec.types:
            return False
        if spec.key is not None:
            ev_kv = get_event_field(ev, spec.key)
            if ev_kv is None or not _keys_equal(ev_kv, kv):
                return False
        if spec.flt is not None and not spec.flt(ev):
            return False
        return True

    if spec.agg in ("latest", "mins"):
        for past in reversed(ctx.hist):
            if matches(past):
                if spec.agg == "latest":
                    return get_event_field(past, spec.field) if spec.field else None
                return (ctx.cur_t - past["_t"]) // 60
        return None

    assert spec.window_mins is not None
    t = ctx.cur_t
    lo = t - spec.window_mins * 60
    if ctx.ts_monotonic:
        rows: list[dict[str, Any]] = []
        for e in reversed(ctx.hist):
            et = e["_t"]
            if et < lo:
                break
            if et <= t and matches(e):
                rows.append(e)
    else:
        rows = [e for e in ctx.hist if lo <= e["_t"] <= t and matches(e)]
    if spec.include_current and matches(cur):
        rows.append(cur)

    if spec.agg == "count":
        return len(rows)

    assert spec.field is not None
    vals = [v for e in rows if (v := get_event_field(e, spec.field)) is not None]

    if spec.agg == "sum":
        return sum(v for v in vals if is_strict_int(v))
    if spec.agg == "max":
        num_vals = [v for v in vals if is_strict_int(v)]
        return max(num_vals) if num_vals else None
    if spec.agg == "distinct":
        return len({(type_tag(v), v) for v in vals})

    return None
