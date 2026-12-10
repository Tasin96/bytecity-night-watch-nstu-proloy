"""Stress tests for >32-bit integers, Dhaka midnight boundaries, and multi-session chaos."""

from __future__ import annotations

import asyncio
import random

import pytest
from httpx import ASGITransport, AsyncClient

from nightwatch.app import create_app
from tests.helpers import DEFAULT_CUSTOMER, make_login, make_ruleset, make_session_start, make_transfer


@pytest.mark.asyncio
async def test_64bit_amounts_and_dhaka_midnight_rollover():
    rules = make_ruleset(
        rules=[
            {
                "id": "R-BIG",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 5000000000000 Taka or more, then hold it for the analysts as mule activity, and keep checking the rest.",
            },
            {
                "id": "R-DAYS",
                "priority": 20,
                "enabled": True,
                "text": "If the customer first paid this payee 1 days ago or more, and the hour in Dhaka when this event happened is 0, then approve it with no fraud reason, and keep checking the rest.",
            },
        ]
    )
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        big_bal = 20_000_000_000_000  # > 32-bit integer (20 trillion)
        big_amt = 6_000_000_000_000   # 6 trillion
        await client.post(
            "/decide",
            json=make_session_start(
                session_id="S-BIG",
                hold_capacity_per_hour=1,
                accounts=[{"account_id": "A-BIG", "customer_id": "C-BIG", "balance": big_bal}],
                rules=rules,
            ),
        )
        cust = {**DEFAULT_CUSTOMER, "id": "C-BIG", "avg_monthly_out": 100}

        # 23:55 Dhaka: same calendar day as 2026-12-10 -> first_seen_days == 0, txn.hour == 23, HOLD uses 23:xx cap
        r2 = (
            await client.post(
                "/decide",
                json=make_transfer(
                    session_id="S-BIG",
                    seq=2,
                    ts="2026-12-10T23:55:00+06:00",
                    account_id="A-BIG",
                    amount=big_amt,
                    first_seen="2026-12-10",
                    customer=cust,
                ),
            )
        ).json()
        assert r2["decision"] == "HOLD"
        assert r2["balance_after"] == big_bal - big_amt
        assert r2["facts"]["txn.hour"] == 23
        assert r2["facts"]["counterparty.first_seen_days"] == 0

        # 23:59 Dhaka: same hour cap exhausted -> HOLD_CAPACITY_EXCEEDED
        r3 = (
            await client.post(
                "/decide",
                json=make_transfer(
                    session_id="S-BIG",
                    seq=3,
                    ts="2026-12-10T23:59:00+06:00",
                    account_id="A-BIG",
                    amount=big_amt,
                    first_seen="2026-12-10",
                    customer=cust,
                ),
            )
        ).json()
        assert r3["decision"] == "APPROVE"
        assert r3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]

        # 00:05 next Dhaka day: hour resets capacity (HOLD succeeds again!), first_seen_days == 1, txn.hour == 0
        r4 = (
            await client.post(
                "/decide",
                json=make_transfer(
                    session_id="S-BIG",
                    seq=4,
                    ts="2026-12-11T00:05:00+06:00",
                    account_id="A-BIG",
                    amount=big_amt,
                    first_seen="2026-12-10",
                    customer=cust,
                ),
            )
        ).json()
        assert r4["decision"] == "HOLD"
        assert r4["matched_rules"] == ["R-BIG", "R-DAYS"]
        assert r4["facts"]["txn.hour"] == 0
        assert r4["facts"]["counterparty.first_seen_days"] == 1
        assert r4["balance_after"] == big_bal - 3 * big_amt


@pytest.mark.asyncio
async def test_5_concurrent_nights_with_ooo_duplicates_and_400s():
    app = create_app()
    rules = make_ruleset(
        rules=[
            {
                "id": "R-FAIL",
                "priority": 10,
                "enabled": True,
                "text": "If the customer has failed to log in 2 or more times in the 30 minutes before this event, then hold it for the analysts as account takeover, and keep checking the rest.",
            }
        ]
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sids = [f"S-CHAOS-{i}" for i in range(5)]
        await asyncio.gather(
            *(
                client.post(
                    "/decide",
                    json=make_session_start(
                        session_id=sid,
                        gap_timeout_ms=150,
                        accounts=[{"account_id": "A-100", "customer_id": "C-100", "balance": 20000}],
                        rules=rules,
                    ),
                )
                for sid in sids
            )
        )

        async def run_night(sid: str, seed: int):
            ev2 = make_login(session_id=sid, seq=2, ts="2026-12-10T22:05:00+06:00", success=False)
            ev3 = make_login(session_id=sid, seq=3, ts="2026-12-10T22:10:00+06:00", success=False)
            ev4 = make_transfer(session_id=sid, seq=4, ts="2026-12-10T22:15:00+06:00", amount=4000)
            ev_bad = make_transfer(session_id=sid, seq=4, ts="2026-12-10T22:15:00+06:00", amount=-100)

            # Invalid 400 first must not consume seq 4
            rb = await client.post("/decide", json=ev_bad)
            assert rb.status_code == 400

            wave = [ev4, ev2, ev3, {**ev4, "received_at": "2026-12-10T22:15:59+06:00"}]
            random.Random(seed).shuffle(wave)
            resps = await asyncio.gather(*(client.post("/decide", json=e) for e in wave))
            for r in resps:
                assert r.status_code == 200

            # Duplicate check on seq 4
            r4_dup = await client.post("/decide", json=ev4)
            assert r4_dup.status_code == 200
            body4 = r4_dup.json()
            assert body4["decision"] == "HOLD"
            assert body4["balance_after"] == 16000
            assert body4["facts"]["f.failed_logins_30m"] == 2

        await asyncio.gather(*(run_night(sid, idx) for idx, sid in enumerate(sids)))
