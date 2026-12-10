"""Tests for money pipeline steps 1-7, ledger, holds, verdicts, capacity, and freeze."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from nightwatch.app import create_app
from tests.helpers import make_ruleset, make_session_start, make_transfer


@pytest.mark.asyncio
async def test_money_pipeline_hold_verdict_capacity_freeze_and_internal_credit():
    rules = make_ruleset(
        rules=[
            {
                "id": "R-FREEZE",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 40000 Taka or more, then decline it as an account takeover, freeze the account, and don't check any further rules.",
            },
            {
                "id": "R-HOLD",
                "priority": 20,
                "enabled": True,
                "text": "If the amount is 10000 Taka or more, then hold it for the analysts as mule activity, and keep checking the rest.",
            },
        ]
    )
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post(
            "/decide",
            json=make_session_start(
                hold_capacity_per_hour=1,
                accounts=[
                    {"account_id": "A-100", "customer_id": "C-100", "balance": 60000},
                    {"account_id": "A-200", "customer_id": "C-200", "balance": 10000},
                ],
                rules=rules,
            ),
        )

        # seq 2: HOLD 15000 INTERNAL to A-200 -> A-100 reserved to 45000, A-200 still 10000!
        r2 = (
            await client.post(
                "/decide",
                json=make_transfer(seq=2, ts="2026-12-10T22:10:00+06:00", account_id="A-100", amount=15000, rail="INTERNAL", cp_account_id="A-200"),
            )
        ).json()
        assert r2["decision"] == "HOLD"
        assert r2["balance_after"] == 45000

        # seq 3: another HOLD in same hour (22:xx) -> capacity=1 used up! Becomes APPROVE HOLD_CAPACITY_EXCEEDED!
        r3 = (
            await client.post(
                "/decide",
                json=make_transfer(seq=3, ts="2026-12-10T22:20:00+06:00", account_id="A-100", amount=12000, rail="INTERNAL", cp_account_id="A-200"),
            )
        ).json()
        assert r3["decision"] == "APPROVE"
        assert r3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert r3["matched_rules"] == ["R-HOLD"]
        assert r3["balance_after"] == 33000  # 45000 - 12000; A-200 now 22000

        # seq 4: ANALYST_VERDICT LEGIT on seq 2 -> captures hold, credits A-200 (+15000 -> 37000)
        r4 = (
            await client.post(
                "/decide",
                json={
                    "session_id": "S-1",
                    "seq": 4,
                    "ts": "2026-12-10T22:25:00+06:00",
                    "received_at": "2026-12-10T22:25:00+06:00",
                    "type": "ANALYST_VERDICT",
                    "ref_seq": 2,
                    "verdict": "LEGIT",
                },
            )
        ).json()
        assert r4["decision"] == "ACK"

        # seq 5: Next Dhaka hour (23:xx) resets hold capacity! HOLD 10000 on A-100 (33000 -> 23000)
        r5 = (
            await client.post(
                "/decide",
                json=make_transfer(seq=5, ts="2026-12-10T23:05:00+06:00", account_id="A-100", amount=10000, rail="NPSB", cp_account_id="X-1"),
            )
        ).json()
        assert r5["decision"] == "HOLD"
        assert r5["balance_after"] == 23000

        # seq 6: ANALYST_VERDICT FRAUD on seq 5 -> refunds 10000 (A-100 -> 33000) AND marks X-1 confirmed_fraud!
        await client.post(
            "/decide",
            json={
                "session_id": "S-1",
                "seq": 6,
                "ts": "2026-12-10T23:10:00+06:00",
                "received_at": "2026-12-10T23:10:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 5,
                "verdict": "FRAUD",
            },
        )
        # Repeat verdict on seq 5 changes nothing
        await client.post(
            "/decide",
            json={
                "session_id": "S-1",
                "seq": 7,
                "ts": "2026-12-10T23:11:00+06:00",
                "received_at": "2026-12-10T23:11:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 5,
                "verdict": "FRAUD",
            },
        )

        # seq 8: A-200 transfer 37000 succeeds exactly (equal balance 37000 is allowed!) -> remaining 0.
        # Capacity in 23:xx was already used by seq 5 (resolving seq 5 does NOT restore capacity!), so HOLD -> APPROVE HOLD_CAPACITY_EXCEEDED!
        r8 = (
            await client.post(
                "/decide",
                json=make_transfer(seq=8, ts="2026-12-10T23:12:00+06:00", account_id="A-200", amount=37000, rail="NPSB", cp_account_id="X-2"),
            )
        ).json()
        assert r8["decision"] == "APPROVE"
        assert r8["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert r8["matched_rules"] == ["R-HOLD"]
        assert r8["balance_after"] == 0

        # seq 9: A-100 INSUFFICIENT_FUNDS (available=33000 < 35000)
        r9 = (
            await client.post(
                "/decide",
                json=make_transfer(seq=9, ts="2026-12-10T23:13:00+06:00", account_id="A-100", amount=35000, rail="NPSB", cp_account_id="X-3"),
            )
        ).json()
        assert r9["decision"] == "DECLINE"
        assert r9["reason_codes"] == ["INSUFFICIENT_FUNDS"]
        assert r9["balance_after"] == 33000

        # seq 10: SALARY_CREDIT +20000 to A-100 -> 53000
        r10 = (
            await client.post(
                "/decide",
                json={
                    "session_id": "S-1",
                    "seq": 10,
                    "ts": "2026-12-10T23:14:00+06:00",
                    "received_at": "2026-12-10T23:14:00+06:00",
                    "type": "SALARY_CREDIT",
                    "customer": {"id": "C-100", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 500, "last_active_days": 2, "avg_monthly_out": 20000, "home_geo": "Dhaka"},
                    "account_id": "A-100",
                    "amount": 20000,
                    "source": "Employer",
                },
            )
        ).json()
        assert r10["decision"] == "APPROVE"
        assert r10["balance_after"] == 53000

        # seq 11: 45000 triggers R-FREEZE -> DECLINE + FREEZE action
        r11 = (
            await client.post(
                "/decide",
                json=make_transfer(seq=11, ts="2026-12-10T23:15:00+06:00", account_id="A-100", amount=45000, rail="NPSB", cp_account_id="X-3"),
            )
        ).json()
        assert r11["decision"] == "DECLINE"
        assert r11["actions"] == [{"type": "FREEZE", "account_id": "A-100"}]
        assert r11["balance_after"] == 53000

        # seq 12: later money-out on frozen account -> step 2 ACCOUNT_FROZEN
        r12 = (
            await client.post(
                "/decide",
                json=make_transfer(seq=12, ts="2026-12-10T23:16:00+06:00", account_id="A-100", amount=100, rail="NPSB", cp_account_id="X-3"),
            )
        ).json()
        assert r12["decision"] == "DECLINE"
        assert r12["reason_codes"] == ["ACCOUNT_FROZEN"]

        # seq 13: money-in STILL credits frozen account!
        r13 = (
            await client.post(
                "/decide",
                json={
                    "session_id": "S-1",
                    "seq": 13,
                    "ts": "2026-12-10T23:17:00+06:00",
                    "received_at": "2026-12-10T23:17:00+06:00",
                    "type": "REMITTANCE_IN",
                    "customer": {"id": "C-100", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 500, "last_active_days": 2, "avg_monthly_out": 20000, "home_geo": "Dhaka"},
                    "account_id": "A-100",
                    "amount": 5000,
                    "source_country": "UAE",
                },
            )
        ).json()
        assert r13["decision"] == "APPROVE"
        assert r13["balance_after"] == 58000


@pytest.mark.asyncio
async def test_declined_step3_transfer_in_history_and_marks_fraud_payee():
    rules = make_ruleset(
        rules=[
            {
                "id": "R-CF",
                "priority": 10,
                "enabled": True,
                "text": "If the payee is confirmed as a fraudster, then decline it as social engineering scam, and don't check any further rules.",
            }
        ]
    )
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post(
            "/decide",
            json=make_session_start(
                accounts=[{"account_id": "A-100", "customer_id": "C-100", "balance": 5000}],
                rules=rules,
            ),
        )
        # seq 2: 9000 > 5000 -> INSUFFICIENT_FUNDS at step 3 (still recorded in history!)
        r2 = (
            await client.post(
                "/decide",
                json=make_transfer(seq=2, ts="2026-12-10T22:10:00+06:00", amount=9000, cp_account_id="X-SCAM"),
            )
        ).json()
        assert r2["reason_codes"] == ["INSUFFICIENT_FUNDS"]

        # seq 3: ANALYST_VERDICT FRAUD on seq 2 -> marks X-SCAM as confirmed fraudster!
        await client.post(
            "/decide",
            json={
                "session_id": "S-1",
                "seq": 3,
                "ts": "2026-12-10T22:12:00+06:00",
                "received_at": "2026-12-10T22:12:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 2,
                "verdict": "FRAUD",
            },
        )

        # seq 4: valid 1000 transfer to X-SCAM hits R-CF!
        r4 = (
            await client.post(
                "/decide",
                json=make_transfer(seq=4, ts="2026-12-10T22:15:00+06:00", amount=1000, cp_account_id="X-SCAM"),
            )
        ).json()
        assert r4["decision"] == "DECLINE"
        assert r4["reason_codes"] == ["SOCIAL_ENGINEERING_SCAM"]
        assert r4["facts"]["counterparty.confirmed_fraud"] is True


@pytest.mark.asyncio
async def test_verdict_future_dropped_non_money_and_rule_disable_facts():
    rules_v1 = make_ruleset(
        version="V1",
        rules=[
            {
                "id": "R-HOLD",
                "priority": 10,
                "enabled": True,
                "text": "If the payee is confirmed as a fraudster, decline it as mule activity, and don't check any further rules.",
            },
            {
                "id": "R-IDLE",
                "priority": 20,
                "enabled": True,
                "text": "If the number of earlier bill payments of the same account in the 20 minutes before this event is 5 or more, hold it as card testing, and keep checking the rest.",
            },
        ],
    )
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post(
            "/decide",
            json=make_session_start(
                gap_timeout_ms=120,
                accounts=[{"account_id": "A-100", "customer_id": "C-100", "balance": 20000}],
                rules=rules_v1,
            ),
        )
        # seq 2 LOGIN
        await client.post(
            "/decide",
            json={
                "session_id": "S-1",
                "seq": 2,
                "ts": "2026-12-10T22:02:00+06:00",
                "received_at": "2026-12-10T22:02:00+06:00",
                "type": "LOGIN",
                "customer": {"id": "C-100", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 500, "last_active_days": 1, "avg_monthly_out": 20000, "home_geo": "Dhaka"},
                "device_id": "D-1",
                "geo": "Dhaka",
                "success": True,
            },
        )
        # Verdict referencing non-money seq 2 AND future seq 99 -> no effects
        for s, ref in ((3, 2), (4, 99)):
            rv = await client.post(
                "/decide",
                json={
                    "session_id": "S-1",
                    "seq": s,
                    "ts": f"2026-12-10T22:0{s}:00+06:00",
                    "received_at": f"2026-12-10T22:0{s}:00+06:00",
                    "type": "ANALYST_VERDICT",
                    "ref_seq": ref,
                    "verdict": "FRAUD",
                },
            )
            assert rv.json() == {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

        # seq 5 skipped/dropped when seq 6 arrives
        r6 = (
            await client.post(
                "/decide",
                json=make_transfer(seq=6, ts="2026-12-10T22:06:00+06:00", amount=1000, cp_account_id="X-FUT"),
            )
        ).json()
        assert r6["decision"] == "APPROVE"
        assert r6["facts"] == {"counterparty.confirmed_fraud": False, "f.bills_20m": 0}

        # Verdict on given-up seq 5 -> no effect
        r7 = await client.post(
            "/decide",
            json={
                "session_id": "S-1",
                "seq": 7,
                "ts": "2026-12-10T22:07:00+06:00",
                "received_at": "2026-12-10T22:07:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 5,
                "verdict": "FRAUD",
            },
        )
        assert r7.status_code == 200

        # Disable R-IDLE on RULES_UPDATE seq 8 -> f.bills_20m must STOP being echoed!
        rules_v2 = make_ruleset(
            version="V2",
            rules=[
                rules_v1["rules"][0],
                {**rules_v1["rules"][1], "enabled": False},
            ],
        )
        await client.post(
            "/decide",
            json={
                "session_id": "S-1",
                "seq": 8,
                "ts": "2026-12-10T22:08:00+06:00",
                "received_at": "2026-12-10T22:08:00+06:00",
                "type": "RULES_UPDATE",
                "rules": rules_v2,
            },
        )
        r9 = (
            await client.post(
                "/decide",
                json=make_transfer(seq=9, ts="2026-12-10T22:09:00+06:00", amount=1000, cp_account_id="X-FUT"),
            )
        ).json()
        assert r9["facts"] == {"counterparty.confirmed_fraud": False}

