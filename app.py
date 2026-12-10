"""Root ASGI entrypoint alias allowing `uvicorn app:app` as well as `uvicorn nightwatch.app:app`."""

from nightwatch.app import app, create_app

__all__ = ["app", "create_app"]
