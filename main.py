"""仓库根入口垫片：允许 ``uvicorn main:app`` 与测试 ``from main import app``。

容器默认使用 ``uvicorn app.main:app``（见 Dockerfile）。
"""

from app.main import app  # noqa: F401

__all__ = ["app"]
