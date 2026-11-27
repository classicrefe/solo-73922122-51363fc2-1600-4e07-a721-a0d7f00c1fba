import os
import tempfile
import uuid

import pytest

# 必须在导入 app 之前指定独立测试数据库
_TMPDIR = tempfile.mkdtemp(prefix="papercut-pytest-")
os.environ["DB_PATH"] = os.path.join(_TMPDIR, "pytest-session.db")

from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import ensure_seed  # noqa: E402


@pytest.fixture()
def client():
    """每个用例一个干净的 SQLite 文件并写入默认演示稿。

    不使用 ``with TestClient(app)``：lifespan 会把 DB 重置到会话级路径。
    数据库初始化 / 种子数据直接由本 fixture 完成，请求照常可用。
    """
    path = os.path.join(_TMPDIR, f"case-{uuid.uuid4().hex}.db")
    db.init_db(path)
    ensure_seed()
    return TestClient(app)
