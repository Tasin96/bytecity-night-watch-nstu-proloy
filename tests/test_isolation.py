"""Tests for complete isolation across concurrent sessions."""

from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from nightwatch.app import create_app
from tests.helpers import make_ruleset, make_session_start, make_transfer


@pytest.mark.asyncio
async def test_interleaved_sessions_share_no_state():
    app = create_app()
    freeze_rules = make_ruleset(
        rules=[
            {
                "id": "R-F",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 5000 Taka or more, then decline it as an account takeover, freeze the account, and don't check any further rules.",
            }
        ]
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Both sessions use identical account_id A-100, customer id C-100, and overlapping seqs!
        await asyncio.gather(
            client.post(
                "/decide",
                json=make_session_start(
                    session_id="S-A",
                    accounts=[{"account_id": "A-100", "customer_id": "C-100", "balance": 10000}],
                    rules=freeze_rules,
                ),
            ),
            client.post(
                "/decide",
                json=make_session_start(
                    session_id="S-B",
                    accounts=[{"account_id": "A-100", "customer_id": "C-100", "balance": 90000}],
                    rules=make_ruleset(),
                ),
            ),
        )

        # S-A freezes A-100 at seq=2; S-B approves 20000 on A-100 at seq=2
        ra, rb = await asyncio.gather(
            client.post("/decide", json=make_transfer(session_id="S-A", seq=2, account_id="A-100", amount=5000)),
            client.post("/decide", json=make_transfer(session_id="S-B", seq=2, account_id="A-100", amount=20000)),
        )
        assert ra.json()["decision"] == "DECLINE"
        assert ra.json()["actions"] == [{"type": "FREEZE", "account_id": "A-100"}]
        assert rb.json()["decision"] == "APPROVE"
        assert rb.json()["balance_after"] == 70000

        # S-A is frozen on seq=3; S-B is NOT frozen and sees only its own history
        ra3, rb3 = await asyncio.gather(
            client.post("/decide", json=make_transfer(session_id="S-A", seq=3, account_id="A-100", amount=100)),
            client.post("/decide", json=make_transfer(session_id="S-B", seq=3, account_id="A-100", amount=10000)),
        )
        assert ra3.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
        assert rb3.json()["decision"] == "APPROVE"
        assert rb3.json()["balance_after"] == 60000
