"""End-to-end pytest verification of /health and Night_Watch_Night_0.json."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from nightwatch.app import create_app
from tests.replay_night0 import replay_night0


@pytest.mark.asyncio
async def test_health_and_night0_e2e():
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        failures = await replay_night0(client, base_url="http://test")
        assert failures == []
