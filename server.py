"""Shim：允许 ``uvicorn server:app`` 或 ``from server import app``。"""

from app.main import app  # noqa: F401

__all__ = ["app"]
