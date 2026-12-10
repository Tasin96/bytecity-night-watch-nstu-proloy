"""End-to-end pytest verification of /health and Night_Watch_Night_0.json."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

import app as root_app_module
from nightwatch.app import create_app
from tests.replay_night0 import replay_night0


@pytest.mark.asyncio
async def test_health_and_night0_e2e():
    assert root_app_module.app is not None
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        root_get = await client.get("/")
        assert root_get.status_code == 200
        assert root_get.json()["status"] == "ok"

        root_head = await client.head("/")
        assert root_head.status_code == 200

        root_html = await client.get("/", headers={"Accept": "text/html,application/xhtml+xml"})
        assert root_html.status_code == 200
        assert "text/html" in root_html.headers["content-type"]
        assert "Night Watch Fraud Engine" in root_html.text

        ui_page = await client.get("/ui")
        assert ui_page.status_code == 200
        assert "text/html" in ui_page.headers["content-type"]
        assert "/decide" in ui_page.text

        fav = await client.get("/favicon.ico")
        assert fav.status_code == 204

        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        health_head = await client.head("/health")
        assert health_head.status_code == 200

        failures = await replay_night0(client, base_url="http://test")
        assert failures == []
