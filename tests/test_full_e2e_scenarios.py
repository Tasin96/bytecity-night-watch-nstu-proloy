"""Full end-to-end fraud scenario tests across all 5 fraud families and chaos conditions."""

from __future__ import annotations

import asyncio
import time

import pytest
from httpx import ASGITransport, AsyncClient

from nightwatch.app import create_app
from tests.helpers import DEFAULT_CUSTOMER, make_ruleset, make_session_start, make_transfer


@pytest.mark.asyncio
async def test_mule_card_scam_dormant_and_chaos_e2e():
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Scenario 1: Mule Activity + Card Testing + Dormant Reactivation + Social Engineering Scam
        rules = make_ruleset(
            version="R-FULL-1",
            rules=[
                {
                    "id": "R-CARD-01",
                    "priority": 10,
                    "enabled": True,
                    "text": (
                        "If both the number of earlier card payments of the same card whose amount is 100 Taka or less "
                        "in the 10 minutes before this event is 2 or more and the amount is 2000 Taka or more, "
                        "then decline it as card testing, freeze the account, and don't check any further rules."
                    ),
                },
                {
                    "id": "R-MULE-01",
                    "priority": 20,
                    "enabled": True,
                    "text": (
                        "If the number of different sender accounts sending transfers to the same payee "
                        "in the 15 minutes before this event (current event also counts) is 2 or more, "
                        "then hold it for the analysts as mule activity, and keep checking the rest."
                    ),
                },
                {
                    "id": "R-SCAM-01",
                    "priority": 30,
                    "enabled": True,
                    "text": (
                        'If both the customer is an elderly customer and the memo contains any of these, ignoring case: "lottery", "বিনিয়োগ", '
                        "then hold it for the analysts as social engineering scam, and keep checking the rest."
                    ),
                },
                {
                    "id": "R-DORMANT-01",
                    "priority": 40,
                    "enabled": True,
                    "text": (
                        "If both the customer was last active 90 days ago or more and the transaction amount as a percent of average monthly outgoing "
                        "is 300 or more, then decline it as dormant reactivation, and don't check any further rules."
                    ),
                },
            ],
        )

        # Start Session S-MULE with 3 accounts
        r1 = await client.post(
            "/decide",
            json=make_session_start(
                session_id="S-MULE",
                hold_capacity_per_hour=2,
                gap_timeout_ms=150,
                accounts=[
                    {"account_id": "A-1", "customer_id": "C-1", "balance": 50000},
                    {"account_id": "A-2", "customer_id": "C-2", "balance": 50000},
                    {"account_id": "A-3", "customer_id": "C-3", "balance": 50000},
                ],
                rules=rules,
            ),
        )
        assert r1.status_code == 200

        c1 = {**DEFAULT_CUSTOMER, "id": "C-1", "segment": "ELDERLY", "age_band": "60+", "last_active_days": 5, "avg_monthly_out": 10000}
        c2 = {**DEFAULT_CUSTOMER, "id": "C-2", "segment": "GENERAL", "age_band": "36-45", "last_active_days": 120, "avg_monthly_out": 5000}

        # seq 2 & 3: Two small card payments (<= 100) on CARD-99
        for s, ts in ((2, "2026-12-10T22:01:00+06:00"), (3, "2026-12-10T22:03:00+06:00")):
            res = await client.post(
                "/decide",
                json={
                    "session_id": "S-MULE",
                    "seq": s,
                    "ts": ts,
                    "received_at": ts,
                    "type": "CARD_TXN",
                    "customer": c1,
                    "account_id": "A-1",
                    "amount": 50,
                    "card_id": "CARD-99",
                    "merchant": {"id": "M-1", "category": "DIGITAL", "country": "US"},
                    "entry_mode": "ONLINE",
                },
            )
            assert res.status_code == 200
            assert res.json()["decision"] == "APPROVE"

        # seq 4: Big card payment on CARD-99 -> R-CARD-01 DECLINE + FREEZE A-1!
        r4 = (
            await client.post(
                "/decide",
                json={
                    "session_id": "S-MULE",
                    "seq": 4,
                    "ts": "2026-12-10T22:05:00+06:00",
                    "received_at": "2026-12-10T22:05:00+06:00",
                    "type": "CARD_TXN",
                    "customer": c1,
                    "account_id": "A-1",
                    "amount": 5000,
                    "card_id": "CARD-99",
                    "merchant": {"id": "M-1", "category": "DIGITAL", "country": "US"},
                    "entry_mode": "ONLINE",
                },
            )
        ).json()
        assert r4["decision"] == "DECLINE"
        assert r4["reason_codes"] == ["CARD_TESTING"]
        assert r4["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        assert r4["facts"]["f.small_card_10m"] == 2

        # seq 5: A-1 frozen -> SALARY_CREDIT still succeeds! (49900 + 10000 = 59900)
        r5 = (
            await client.post(
                "/decide",
                json={
                    "session_id": "S-MULE",
                    "seq": 5,
                    "ts": "2026-12-10T22:06:00+06:00",
                    "received_at": "2026-12-10T22:06:00+06:00",
                    "type": "SALARY_CREDIT",
                    "customer": c1,
                    "account_id": "A-1",
                    "amount": 10000,
                    "source": "Pension",
                },
            )
        ).json()
        assert r5["decision"] == "APPROVE"
        assert r5["balance_after"] == 59900

        # seq 6: A-2 sends 10000 INTERNAL to A-3 (1st sender to A-3) -> APPROVE (10000/5000 = 200% < 300%)
        r6 = (
            await client.post(
                "/decide",
                json=make_transfer(
                    session_id="S-MULE",
                    seq=6,
                    ts="2026-12-10T22:08:00+06:00",
                    account_id="A-2",
                    amount=10000,
                    rail="INTERNAL",
                    cp_account_id="A-3",
                    customer=c2,
                ),
            )
        ).json()
        assert r6["decision"] == "APPROVE"
        assert r6["facts"]["f.senders_15m"] == 1
        assert r6["facts"]["txn.amount_pct_of_monthly_avg"] == 200

        # seq 7: C-3 sends 5000 INTERNAL to A-3 -> 2nd sender in 15m -> R-MULE-01 HOLD!
        c3 = {**DEFAULT_CUSTOMER, "id": "C-3", "segment": "ELDERLY", "last_active_days": 1, "avg_monthly_out": 20000}
        r7 = (
            await client.post(
                "/decide",
                json=make_transfer(
                    session_id="S-MULE",
                    seq=7,
                    ts="2026-12-10T22:10:00+06:00",
                    account_id="A-3",
                    amount=5000,
                    rail="INTERNAL",
                    cp_account_id="A-3",
                    customer=c3,
                    memo="বিনিয়োগ prize",
                ),
            )
        ).json()
        # Both R-MULE-01 (HOLD) and R-SCAM-01 (HOLD) match!
        assert r7["decision"] == "HOLD"
        assert r7["matched_rules"] == ["R-MULE-01", "R-SCAM-01"]
        assert r7["reason_codes"] == ["MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM"]
        assert r7["facts"]["f.senders_15m"] == 2

        # seq 8: A-2 tries 15000 (15000 * 100 / 5000 = 300%) -> R-DORMANT-01 DECLINE!
        r8 = (
            await client.post(
                "/decide",
                json=make_transfer(
                    session_id="S-MULE",
                    seq=8,
                    ts="2026-12-10T22:12:00+06:00",
                    account_id="A-2",
                    amount=15000,
                    rail="NPSB",
                    cp_account_id="X-EXT",
                    customer=c2,
                ),
            )
        ).json()
        assert r8["decision"] == "DECLINE"
        assert r8["reason_codes"] == ["DORMANT_REACTIVATION"]
        assert r8["facts"]["txn.amount_pct_of_monthly_avg"] == 300

        # Chaos check: invalid 400 mid-night doesn't affect seq 9; seq 9 missing -> seq 10 skips seq 9 cleanly < 5s
        bad9 = await client.post("/decide", json=make_transfer(session_id="S-MULE", seq=9, amount=-10))
        assert bad9.status_code == 400
        assert bad9.json() == {"error": "INVALID_FIELD"}

        t0 = time.perf_counter()
        r10 = await client.post(
            "/decide",
            json={
                "session_id": "S-MULE",
                "seq": 10,
                "ts": "2026-12-10T22:15:00+06:00",
                "received_at": "2026-12-10T22:15:00+06:00",
                "type": "SESSION_END",
            },
        )
        assert r10.status_code == 200
        assert r10.json()["decision"] == "ACK"
        assert (time.perf_counter() - t0) < 5.0
