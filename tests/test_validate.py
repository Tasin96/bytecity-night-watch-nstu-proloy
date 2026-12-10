"""Tests for strict request validation (Problem Statement §7, §8.4)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from nightwatch.app import create_app
from tests.helpers import make_session_start, make_transfer


@pytest.mark.asyncio
async def test_all_400_error_codes_and_non_consumption_of_seq():
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. MALFORMED_JSON: invalid syntax, non-object, NaN
        for bad_body in (b"{not json", b"[]", b"123", b'"str"', b'{"a": NaN}'):
            r = await client.post("/decide", content=bad_body, headers={"content-type": "application/json"})
            assert r.status_code == 400
            assert r.json() == {"error": "MALFORMED_JSON"}

        # 2. MISSING_FIELD on envelope
        r = await client.post("/decide", json={"session_id": "S-1", "seq": 1, "type": "SESSION_START"})
        assert r.status_code == 400
        assert r.json() == {"error": "MISSING_FIELD"}

        # 3. UNKNOWN_TYPE
        ev = make_session_start()
        ev["type"] = "NO_SUCH_EVENT"
        r = await client.post("/decide", json=ev)
        assert r.status_code == 400
        assert r.json() == {"error": "UNKNOWN_TYPE"}

        # 4. UNKNOWN_SESSION before SESSION_START
        r = await client.post("/decide", json=make_transfer(session_id="S-MISSING", seq=1))
        assert r.status_code == 400
        assert r.json() == {"error": "UNKNOWN_SESSION"}

        # 5. Invalid SESSION_START does NOT create session
        bad_start = make_session_start()
        bad_start["config"]["gap_timeout_ms"] = True  # bool != int
        r = await client.post("/decide", json=bad_start)
        assert r.status_code == 400
        assert r.json() == {"error": "INVALID_FIELD"}

        r = await client.post("/decide", json=make_transfer(session_id="S-1", seq=2))
        assert r.status_code == 400
        assert r.json() == {"error": "UNKNOWN_SESSION"}

        # Valid SESSION_START succeeds on seq=1
        r = await client.post("/decide", json=make_session_start(session_id="S-1"))
        assert r.status_code == 200
        assert r.json()["decision"] == "ACK"

        # 6. INVALID_FIELD traps: bool seq, float amount, <=0 amount, bad ts, bad enum, bad date
        bad_seq = make_transfer(seq=True)  # type: ignore[arg-type]
        assert (await client.post("/decide", json=bad_seq)).json() == {"error": "INVALID_FIELD"}

        bad_amt_float = make_transfer(seq=2, amount=100.0)  # type: ignore[arg-type]
        assert (await client.post("/decide", json=bad_amt_float)).json() == {"error": "INVALID_FIELD"}

        bad_amt_zero = make_transfer(seq=2, amount=0)
        assert (await client.post("/decide", json=bad_amt_zero)).json() == {"error": "INVALID_FIELD"}

        bad_ts = make_transfer(seq=2, ts="2026-12-10T22:10:00Z")
        assert (await client.post("/decide", json=bad_ts)).json() == {"error": "INVALID_FIELD"}

        bad_rail = make_transfer(seq=2, rail="SWIFT")
        assert (await client.post("/decide", json=bad_rail)).json() == {"error": "INVALID_FIELD"}

        bad_date = make_transfer(seq=2, first_seen="2026-02-30")
        assert (await client.post("/decide", json=bad_date)).json() == {"error": "INVALID_FIELD"}

        # 7. MISSING_FIELD: counterparty.first_seen key omitted vs null
        no_fs = make_transfer(seq=2)
        del no_fs["counterparty"]["first_seen"]
        assert (await client.post("/decide", json=no_fs)).json() == {"error": "MISSING_FIELD"}

        # 8. UNKNOWN_ACCOUNT: source account and INTERNAL counterparty account
        unk_src = make_transfer(seq=2, account_id="A-999")
        r = await client.post("/decide", json=unk_src)
        assert r.status_code == 400
        assert r.json() == {"error": "UNKNOWN_ACCOUNT"}

        unk_cp = make_transfer(seq=2, account_id="A-100", rail="INTERNAL", cp_account_id="X-999")
        r = await client.post("/decide", json=unk_cp)
        assert r.status_code == 400
        assert r.json() == {"error": "UNKNOWN_ACCOUNT"}

        # 9. Valid transfer with seq=2 STILL succeeds (earlier 400s never consumed seq 2!)
        ok_ev = make_transfer(seq=2, memo=None)
        ok_ev["memo"] = None  # explicit null memo is allowed
        ok_ev["extra_unknown_field"] = {"ignored": True}
        r = await client.post("/decide", json=ok_ev)
        assert r.status_code == 200
        assert r.json()["decision"] == "APPROVE"
