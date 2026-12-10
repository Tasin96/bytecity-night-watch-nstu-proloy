"""Tests for out-of-order sequencing, gap timeout, idempotency, and 30-way concurrency."""

from __future__ import annotations

import asyncio
import random

import pytest
from httpx import ASGITransport, AsyncClient

from nightwatch.app import create_app
from nightwatch.compiler import RuleCompiler
from tests.helpers import make_login, make_ruleset, make_session_start, make_transfer


@pytest.mark.asyncio
async def test_gap_timeout_stale_seq_idempotency_and_payload_mismatch():
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        rules_v1 = make_ruleset(
            rules=[
                {
                    "id": "R-1",
                    "priority": 10,
                    "enabled": True,
                    "text": "If the amount is 5000 Taka or more, then hold it for the analysts as mule activity, and don't check any further rules.",
                }
            ],
            version="V1",
        )
        await client.post("/decide", json=make_session_start(gap_timeout_ms=150, rules=rules_v1))

        # Send seq=3 while seq=2 is lost -> waits ~150ms, gives up seq=2, processes seq=3
        ev3 = make_transfer(seq=3, ts="2026-12-10T22:05:00+06:00", amount=5000)
        r3 = await client.post("/decide", json=ev3)
        assert r3.status_code == 200
        first_body = r3.json()
        assert first_body["decision"] == "HOLD"

        # Late arrival of dropped seq=2 -> 409 STALE_SEQ
        r2_late = await client.post("/decide", json=make_login(seq=2))
        assert r2_late.status_code == 409
        assert r2_late.json() == {"error": "STALE_SEQ"}

        # Rules update at seq=4
        rules_v2 = make_ruleset(version="V2", rules=[])
        r4 = await client.post(
            "/decide",
            json={
                "session_id": "S-1",
                "seq": 4,
                "ts": "2026-12-10T22:06:00+06:00",
                "received_at": "2026-12-10T22:06:00+06:00",
                "type": "RULES_UPDATE",
                "rules": rules_v2,
            },
        )
        assert r4.status_code == 200

        # Duplicate of seq=3 (even with delayed received_at AND after rules change) returns exact first response!
        dup3 = {**ev3, "received_at": "2026-12-10T22:09:59+06:00"}
        r3_dup = await client.post("/decide", json=dup3)
        assert r3_dup.status_code == 200
        assert r3_dup.json() == first_body

        # Same seq=3 with modified payload -> 409 PAYLOAD_MISMATCH
        bad_dup3 = {**ev3, "amount": 5001}
        r3_bad = await client.post("/decide", json=bad_dup3)
        assert r3_bad.status_code == 409
        assert r3_bad.json() == {"error": "PAYLOAD_MISMATCH"}


@pytest.mark.asyncio
async def test_in_flight_duplicate_does_not_hang():
    """Verify duplicate arriving while seq is mid-compilation returns exact same response cleanly."""

    class SlowCompiler(RuleCompiler):
        async def compile_ruleset(self, raw_ruleset):
            await asyncio.sleep(0.2)
            return await super().compile_ruleset(raw_ruleset)

    app = create_app(compiler=SlowCompiler())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        start_ev = make_session_start(gap_timeout_ms=300)
        t1 = asyncio.create_task(client.post("/decide", json=start_ev))
        await asyncio.sleep(0.05)  # start_ev is now in-flight inside SlowCompiler
        t2 = asyncio.create_task(client.post("/decide", json=start_ev))
        r1, r2 = await asyncio.gather(t1, t2)
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r1.json() == r2.json()


@pytest.mark.asyncio
async def test_30_concurrent_shuffled_withdrawals_never_overspend():
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post(
            "/decide",
            json=make_session_start(
                accounts=[{"account_id": "A-100", "customer_id": "C-100", "balance": 25000}],
                gap_timeout_ms=500,
            ),
        )
        events = [
            make_transfer(
                seq=i + 2,
                ts=f"2026-12-10T22:{10 + i // 2:02d}:{(i % 2) * 30:02d}+06:00",
                account_id="A-100",
                amount=2000,
            )
            for i in range(30)
        ]
        shuffled = list(events)
        random.Random(42).shuffle(shuffled)

        responses = await asyncio.gather(*(client.post("/decide", json=ev) for ev in shuffled))
        by_seq = {ev["seq"]: r.json() for ev, r in zip(shuffled, responses)}

        # Balance=25000, each=2000 -> first 12 approved (24000 spent, 1000 left), remaining 18 declined INSUFFICIENT_FUNDS
        for seq in range(2, 14):
            assert by_seq[seq]["decision"] == "APPROVE"
            assert by_seq[seq]["balance_after"] == 25000 - (seq - 1) * 2000
        for seq in range(14, 32):
            assert by_seq[seq]["decision"] == "DECLINE"
            assert by_seq[seq]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            assert by_seq[seq]["balance_after"] == 1000


@pytest.mark.asyncio
async def test_consecutive_missing_seqs_and_ooo_rules_update_before_transfer():
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/decide", json=make_session_start(gap_timeout_ms=120, rules=make_ruleset()))

        # seq 2 and 3 both missing; seq 4 arrives -> waits once, skips 2 & 3, processes 4
        r4 = await client.post("/decide", json=make_transfer(seq=4, ts="2026-12-10T22:05:00+06:00", amount=1000))
        assert r4.status_code == 200
        assert r4.json()["decision"] == "APPROVE"

        for dropped_seq in (2, 3):
            late = await client.post("/decide", json=make_login(seq=dropped_seq))
            assert late.status_code == 409
            assert late.json() == {"error": "STALE_SEQ"}

        # OOO wave: seq 6 (TRANSFER) arrives before seq 5 (RULES_UPDATE); seq 6 must use seq 5's ruleset!
        ev6 = make_transfer(seq=6, ts="2026-12-10T22:10:00+06:00", amount=2000)
        ev5 = {
            "session_id": "S-1",
            "seq": 5,
            "ts": "2026-12-10T22:08:00+06:00",
            "received_at": "2026-12-10T22:08:00+06:00",
            "type": "RULES_UPDATE",
            "rules": make_ruleset(
                version="V2",
                rules=[
                    {
                        "id": "R-NEW",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the amount is 2000 Taka or more, then hold it for the analysts as mule activity, and don't check any further rules.",
                    }
                ],
            ),
        }

        async def send_delayed(ev, delay):
            await asyncio.sleep(delay)
            return await client.post("/decide", json=ev)

        res6, res5 = await asyncio.gather(send_delayed(ev6, 0.0), send_delayed(ev5, 0.04))
        assert res5.status_code == 200
        assert res6.status_code == 200
        assert res6.json()["decision"] == "HOLD"
        assert res6.json()["matched_rules"] == ["R-NEW"]


@pytest.mark.asyncio
async def test_speculative_prewarm_and_budget_stay_well_under_5s():
    import time

    class TimedCompiler(RuleCompiler):
        def __init__(self):
            super().__init__(timeout_seconds=0.8, total_budget_seconds=1.2)
            self.calls = 0

        async def _compile_text(self, text: str):
            self.calls += 1
            await asyncio.sleep(0.25)
            return await super()._compile_text(text)

    compiler = TimedCompiler()
    app = create_app(compiler=compiler)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/decide", json=make_session_start(gap_timeout_ms=300, rules=make_ruleset()))

        # seq=2 missing (300ms gap), seq=3 is RULES_UPDATE with 2 identical texts -> prewarms & deduplicates during gap!
        t0 = time.perf_counter()
        r3 = await client.post(
            "/decide",
            json={
                "session_id": "S-1",
                "seq": 3,
                "ts": "2026-12-10T22:08:00+06:00",
                "received_at": "2026-12-10T22:08:00+06:00",
                "type": "RULES_UPDATE",
                "rules": make_ruleset(
                    version="V2",
                    rules=[
                        {"id": "R-A", "priority": 10, "enabled": True, "text": "If the amount is 2000 Taka or more, then hold it for the analysts as mule activity, and keep checking the rest."},
                        {"id": "R-B", "priority": 20, "enabled": True, "text": "If the amount is 2000 Taka or more, then hold it for the analysts as mule activity, and keep checking the rest."},
                    ],
                ),
            },
        )
        elapsed = time.perf_counter() - t0
        assert r3.status_code == 200
        assert compiler.calls == 1  # deduplicated + prewarmed during the 300ms gap wait!
        assert elapsed < 0.45       # did NOT add 250ms on top of 300ms gap!


@pytest.mark.asyncio
async def test_client_disconnect_mid_compile_does_not_abort_session():
    class SlowCompiler(RuleCompiler):
        async def compile_ruleset(self, raw_ruleset):
            await asyncio.sleep(0.15)
            return await super().compile_ruleset(raw_ruleset)

    app = create_app(compiler=SlowCompiler())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        start_ev = make_session_start(
            gap_timeout_ms=200,
            rules=make_ruleset(
                rules=[
                    {
                        "id": "R-1",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the amount is 5000 Taka or more, then hold it for the analysts as mule activity, and keep checking the rest.",
                    }
                ]
            ),
        )
        t1 = asyncio.create_task(client.post("/decide", json=start_ev))
        await asyncio.sleep(0.03)
        t1.cancel()  # Simulate caller cancelling mid-compilation
        with pytest.raises(asyncio.CancelledError):
            await t1

        # Wait briefly for shielded _pump to complete seq=1, then send seq=2
        await asyncio.sleep(0.2)
        r2 = await client.post("/decide", json=make_transfer(seq=2, amount=6000))
        assert r2.status_code == 200
        assert r2.json()["decision"] == "HOLD"
        assert r2.json()["matched_rules"] == ["R-1"]



