"""FastAPI HTTP entrypoint for Night Watch (/health and /decide)."""

from __future__ import annotations

import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from nightwatch.compiler import RuleCompiler
from nightwatch.session import Session
from nightwatch.validate import validate_envelope, validate_event

load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("nightwatch.app")
_UI_PATH = Path(__file__).parent / "ui.html"
_UI_HTML = _UI_PATH.read_text(encoding="utf-8") if _UI_PATH.exists() else ""


def _reject_nonstandard_json_const(arg: str) -> Any:
    raise ValueError(f"Invalid JSON constant: {arg}")


def _err(status: int, code: str) -> JSONResponse:
    return JSONResponse(content={"error": code}, status_code=status)


def create_app(compiler: RuleCompiler | None = None) -> FastAPI:
    """Create a self-contained Night Watch FastAPI instance with isolated state."""
    active_compiler = compiler or RuleCompiler()
    sessions: dict[str, Session] = {}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        import asyncio
        warm_task = asyncio.create_task(active_compiler.warm_connection())
        try:
            yield
        finally:
            warm_task.cancel()
            await active_compiler.aclose()

    fastapi_app = FastAPI(title="Night Watch Rule Engine", lifespan=lifespan)
    fastapi_app.state.sessions = sessions
    fastapi_app.state.compiler = active_compiler

    @fastapi_app.api_route("/", methods=["GET", "HEAD"])
    async def root(req: Request) -> Response:
        accept = req.headers.get("accept", "").lower()
        if req.method == "GET" and "text/html" in accept and _UI_HTML:
            return HTMLResponse(content=_UI_HTML)
        return JSONResponse(content={"status": "ok", "service": "night-watch"})

    @fastapi_app.api_route("/ui", methods=["GET", "HEAD"])
    async def ui_workbench() -> HTMLResponse:
        return HTMLResponse(content=_UI_HTML)

    @fastapi_app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        return Response(status_code=204)

    @fastapi_app.api_route("/health", methods=["GET", "HEAD"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @fastapi_app.post("/decide")
    async def decide(req: Request) -> JSONResponse:
        t0 = time.perf_counter()
        raw_body = await req.body()
        try:
            ev = json.loads(
                raw_body,
                parse_constant=_reject_nonstandard_json_const,
            )
        except Exception:
            return _err(400, "MALFORMED_JSON")

        if not isinstance(ev, dict):
            return _err(400, "MALFORMED_JSON")

        if err_code := validate_envelope(ev):
            return _err(400, err_code)

        sid: str = ev["session_id"]
        typ: str = ev["type"]
        sess = sessions.get(sid)

        if typ != "SESSION_START" and sess is None:
            return _err(400, "UNKNOWN_SESSION")

        if err_code := validate_event(ev, sess):
            return _err(400, err_code)

        if sess is None:
            sess = sessions.setdefault(
                sid,
                Session(sid=sid, config=ev["config"], compiler=active_compiler),
            )

        status, body = await sess.submit(ev)
        ms = (time.perf_counter() - t0) * 1000.0
        logger.info("session=%s seq=%s type=%s status=%d ms=%.1f", sid, ev["seq"], typ, status, ms)
        return JSONResponse(content=body, status_code=status)

    return fastapi_app


app = create_app()
