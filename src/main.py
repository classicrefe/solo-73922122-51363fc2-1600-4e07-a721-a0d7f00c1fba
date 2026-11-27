"""Shim：允许 ``from src.main import app``。"""

from app.main import app  # noqa: F401

__all__ = ["app"]
