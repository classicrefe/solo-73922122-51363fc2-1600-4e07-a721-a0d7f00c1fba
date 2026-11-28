"""SQLite 持久化：图稿、实切记录、刀尖位置、受阻闭锁。

每次操作开一个短连接；写事务由进程内 RLock 串行化（单机工坊场景足够）。
DB 文件位置由环境变量 ``DB_PATH`` 控制，Docker 中为 ``/data/cutting.db``。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

_lock = threading.RLock()
_DB_PATH: str | None = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS artworks (
    id         TEXT PRIMARY KEY,
    name       TEXT,
    payload    TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS line_cuts (
    artwork_id        TEXT NOT NULL,
    line_key          TEXT NOT NULL,
    retract_key       TEXT NOT NULL,
    retract_value     TEXT NOT NULL,
    report_count      INTEGER NOT NULL DEFAULT 1,
    first_reported_at TEXT NOT NULL,
    last_reported_at  TEXT NOT NULL,
    PRIMARY KEY (artwork_id, line_key)
);
CREATE TABLE IF NOT EXISTS report_events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    artwork_id    TEXT NOT NULL,
    line_key      TEXT NOT NULL,
    retract_value TEXT NOT NULL,
    duplicate     INTEGER NOT NULL,
    tip_before    TEXT,
    tip_after     TEXT,
    note          TEXT,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tip_state (
    artwork_id TEXT PRIMARY KEY,
    tip_key    TEXT,
    tip_value  TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS blocks (
    artwork_id TEXT NOT NULL,
    piece_key  TEXT NOT NULL,
    payload    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (artwork_id, piece_key)
);
CREATE TABLE IF NOT EXISTS migrations (
    request_id       TEXT PRIMARY KEY,
    artwork_id       TEXT NOT NULL,
    from_artwork     TEXT,
    status           TEXT NOT NULL,
    response         TEXT NOT NULL,
    previous_payload TEXT,
    created_at       TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_db(path: str) -> None:
    global _DB_PATH
    _DB_PATH = path
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with _lock, sqlite3.connect(path) as conn:
        conn.executescript(_SCHEMA)
        conn.commit()


def _connect() -> sqlite3.Connection:
    if _DB_PATH is None:
        raise RuntimeError("数据库尚未初始化，请先调用 init_db()")
    conn = sqlite3.connect(_DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


# --------------------------------------------------------------------------- #
# kv / 当前图稿
# --------------------------------------------------------------------------- #

def set_kv(key: str, value: str) -> None:
    with _lock, _connect() as conn:
        conn.execute(
            "INSERT INTO kv(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        conn.commit()


def get_kv(key: str) -> str | None:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None


def set_current_artwork(artwork_id: str) -> None:
    set_kv("current_artwork_id", artwork_id)


def get_current_artwork_id() -> str | None:
    return get_kv("current_artwork_id")


# --------------------------------------------------------------------------- #
# 图稿
# --------------------------------------------------------------------------- #

def save_artwork(artwork_id: str, name: str, payload: dict[str, Any]) -> None:
    with _lock, _connect() as conn:
        conn.execute(
            "INSERT INTO artworks(id,name,payload,created_at) VALUES(?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, "
            "payload=excluded.payload, created_at=excluded.created_at",
            (artwork_id, name, json.dumps(payload, ensure_ascii=False), now_iso()),
        )
        # 图稿被替换：旧实切进度不再匹配新拓扑，清掉该稿进度与闭锁
        conn.execute("DELETE FROM line_cuts WHERE artwork_id=?", (artwork_id,))
        conn.execute("DELETE FROM report_events WHERE artwork_id=?", (artwork_id,))
        conn.execute("DELETE FROM tip_state WHERE artwork_id=?", (artwork_id,))
        conn.execute("DELETE FROM blocks WHERE artwork_id=?", (artwork_id,))
        conn.commit()
    set_current_artwork(artwork_id)


def load_artwork_payload(artwork_id: str) -> dict[str, Any] | None:
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT payload FROM artworks WHERE id=?", (artwork_id,)
        ).fetchone()
        return json.loads(row["payload"]) if row else None


def list_artwork_ids() -> list[dict[str, Any]]:
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT id,name,created_at FROM artworks ORDER BY created_at"
        ).fetchall()
        return [dict(r) for r in rows]


# --------------------------------------------------------------------------- #
# 上报 / 实切进度
# --------------------------------------------------------------------------- #

def apply_report(
    artwork_id: str,
    line_key: str,
    retract_key: str,
    retract_value: Any,
) -> dict[str, Any]:
    """落一条上报。同线重报：只追加事件，不改进度与刀尖。

    返回处理后的完整实切状态（cut_keys / tip / 是否重报等）。
    """
    ts = now_iso()
    retract_json = json.dumps(retract_value, ensure_ascii=False)
    with _lock, _connect() as conn:
        tip_row = conn.execute(
            "SELECT tip_key,tip_value FROM tip_state WHERE artwork_id=?",
            (artwork_id,),
        ).fetchone()
        tip_before_key = tip_row["tip_key"] if tip_row else None
        tip_before = json.loads(tip_row["tip_value"]) if tip_row and tip_row["tip_value"] else None

        cut_row = conn.execute(
            "SELECT * FROM line_cuts WHERE artwork_id=? AND line_key=?",
            (artwork_id, line_key),
        ).fetchone()

        if cut_row is not None:
            # —— 同一条线重报：刀尖位置不变 ——
            original_retract = json.loads(cut_row["retract_value"])
            endpoint_conflict = cut_row["retract_key"] != retract_key
            conn.execute(
                "UPDATE line_cuts SET report_count=report_count+1, "
                "last_reported_at=? WHERE artwork_id=? AND line_key=?",
                (ts, artwork_id, line_key),
            )
            conn.execute(
                "INSERT INTO report_events(artwork_id,line_key,retract_value,"
                "duplicate,tip_before,tip_after,note,created_at) "
                "VALUES(?,?,?,1,?,?,?,?)",
                (
                    artwork_id, line_key, retract_json,
                    tip_before_key, tip_before_key,
                    "duplicate_report_tip_unchanged", ts,
                ),
            )
            tip_after_key = tip_before_key
            duplicate = True
        else:
            endpoint_conflict = False
            original_retract = None
            conn.execute(
                "INSERT INTO line_cuts(artwork_id,line_key,retract_key,"
                "retract_value,report_count,first_reported_at,last_reported_at) "
                "VALUES(?,?,?,?,1,?,?)",
                (artwork_id, line_key, retract_key, retract_json, ts, ts),
            )
            conn.execute(
                "INSERT INTO report_events(artwork_id,line_key,retract_value,"
                "duplicate,tip_before,tip_after,note,created_at) "
                "VALUES(?,?,?,0,?,?,?,?)",
                (
                    artwork_id, line_key, retract_json,
                    tip_before_key, retract_key, "effective_cut", ts,
                ),
            )
            conn.execute(
                "INSERT INTO tip_state(artwork_id,tip_key,tip_value,updated_at) "
                "VALUES(?,?,?,?) ON CONFLICT(artwork_id) DO UPDATE SET "
                "tip_key=excluded.tip_key, tip_value=excluded.tip_value, "
                "updated_at=excluded.updated_at",
                (artwork_id, retract_key, retract_json, ts),
            )
            tip_after_key = retract_key
            duplicate = False

        conn.commit()

        cut_rows = conn.execute(
            "SELECT line_key FROM line_cuts WHERE artwork_id=?", (artwork_id,)
        ).fetchall()
        cut_keys = {r["line_key"] for r in cut_rows}

    return {
        "duplicate": duplicate,
        "endpoint_conflict": endpoint_conflict,
        "original_retract_end": original_retract,
        "tip_before_key": tip_before_key,
        "tip_after_key": tip_after_key,
        "tip_before": tip_before,
        "tip_after_value": (
            retract_value if not duplicate else tip_before
        ),
        "cut_keys": cut_keys,
    }


def get_progress(artwork_id: str) -> dict[str, Any]:
    with _lock, _connect() as conn:
        tip_row = conn.execute(
            "SELECT tip_key,tip_value,updated_at FROM tip_state WHERE artwork_id=?",
            (artwork_id,),
        ).fetchone()
        cut_rows = conn.execute(
            "SELECT line_key,retract_key,retract_value,report_count,"
            "first_reported_at,last_reported_at FROM line_cuts "
            "WHERE artwork_id=? ORDER BY first_reported_at, rowid",
            (artwork_id,),
        ).fetchall()
        event_rows = conn.execute(
            "SELECT id,line_key,retract_value,duplicate,tip_before,tip_after,"
            "note,created_at FROM report_events WHERE artwork_id=? ORDER BY id",
            (artwork_id,),
        ).fetchall()
        block_rows = conn.execute(
            "SELECT piece_key,payload,created_at FROM blocks WHERE artwork_id=?",
            (artwork_id,),
        ).fetchall()

    tip_key = tip_row["tip_key"] if tip_row else None
    tip_value = json.loads(tip_row["tip_value"]) if tip_row and tip_row["tip_value"] else None
    cuts = []
    for r in cut_rows:
        cuts.append(
            {
                "line_key": r["line_key"],
                "retract_key": r["retract_key"],
                "retract_end": json.loads(r["retract_value"]),
                "report_count": r["report_count"],
                "first_reported_at": r["first_reported_at"],
                "last_reported_at": r["last_reported_at"],
            }
        )
    events = []
    for r in event_rows:
        events.append(
            {
                "id": r["id"],
                "line_key": r["line_key"],
                "retract_end": json.loads(r["retract_value"]),
                "duplicate": bool(r["duplicate"]),
                "tip_before_key": r["tip_before"],
                "tip_after_key": r["tip_after"],
                "note": r["note"],
                "created_at": r["created_at"],
            }
        )
    blocks = [json.loads(r["payload"]) | {"latched_at": r["created_at"]} for r in block_rows]
    return {
        "tip_key": tip_key,
        "tip_value": tip_value,
        "cuts": cuts,
        "events": events,
        "cut_keys": {c["line_key"] for c in cuts},
        "blocks": blocks,
    }


def latch_blocks(artwork_id: str, blocks: list[dict[str, Any]]) -> None:
    ts = now_iso()
    with _lock, _connect() as conn:
        for b in blocks:
            pkey = str(b.get("piece_key") or b.get("piece_id"))
            payload = dict(b)
            payload.setdefault("latched", True)
            conn.execute(
                "INSERT INTO blocks(artwork_id,piece_key,payload,created_at) "
                "VALUES(?,?,?,?) ON CONFLICT(artwork_id,piece_key) DO NOTHING",
                (artwork_id, pkey, json.dumps(payload, ensure_ascii=False), ts),
            )
        conn.commit()


# --------------------------------------------------------------------------- #
# 图稿换版迁移（动态换版）
# --------------------------------------------------------------------------- #

def get_migration(request_id: str) -> dict[str, Any] | None:
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT request_id,artwork_id,from_artwork,status,response,"
            "previous_payload,created_at FROM migrations WHERE request_id=?",
            (request_id,),
        ).fetchone()
    if row is None:
        return None
    return {
        "request_id": row["request_id"],
        "artwork_id": row["artwork_id"],
        "from_artwork": row["from_artwork"],
        "status": row["status"],
        "response": json.loads(row["response"]),
        "previous_payload": (
            json.loads(row["previous_payload"]) if row["previous_payload"] else None
        ),
        "created_at": row["created_at"],
    }


def apply_migration(
    *,
    request_id: str,
    artwork_id: str,
    from_artwork: str | None,
    payload: dict[str, Any],
    name: str,
    carried_cuts: list[dict[str, Any]],
    tip_key: str | None,
    tip_value: Any = None,
    blocks: list[dict[str, Any]],
    response: dict[str, Any],
) -> dict[str, Any]:
    """把换版结果一次事务落库。

    同一个 ``request_id`` 已存在时直接返回原记录（``replayed=True``），
    不再写入第二份迁移记录，也不改动当前图稿与实切进度。

    事务内容：
    1. 覆盖书写新图稿 payload；
    2. 用迁移后的有效实切记录、刀尖、重新计算的闭锁替换该稿进度；
    3. 写入迁移记录（含旧稿 payload 以便审计/回滚）。
    """
    ts = now_iso()
    with _lock, _connect() as conn:
        existing = conn.execute(
            "SELECT request_id,artwork_id,from_artwork,status,response,"
            "previous_payload,created_at FROM migrations WHERE request_id=?",
            (request_id,),
        ).fetchone()
        if existing is not None:
            return {
                "request_id": existing["request_id"],
                "artwork_id": existing["artwork_id"],
                "from_artwork": existing["from_artwork"],
                "status": existing["status"],
                "response": json.loads(existing["response"]),
                "previous_payload": (
                    json.loads(existing["previous_payload"])
                    if existing["previous_payload"] else None
                ),
                "created_at": existing["created_at"],
                "replayed": True,
            }

        prev_row = conn.execute(
            "SELECT payload FROM artworks WHERE id=?", (artwork_id,)
        ).fetchone()
        previous_payload = json.loads(prev_row["payload"]) if prev_row else None

        conn.execute(
            "INSERT INTO artworks(id,name,payload,created_at) VALUES(?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, "
            "payload=excluded.payload, created_at=excluded.created_at",
            (artwork_id, name, json.dumps(payload, ensure_ascii=False), ts),
        )

        # 旧进度整体清掉，再按迁移结果重建（同一事务内，失败即回滚）
        conn.execute("DELETE FROM line_cuts WHERE artwork_id=?", (artwork_id,))
        conn.execute("DELETE FROM report_events WHERE artwork_id=?", (artwork_id,))
        conn.execute("DELETE FROM tip_state WHERE artwork_id=?", (artwork_id,))
        conn.execute("DELETE FROM blocks WHERE artwork_id=?", (artwork_id,))

        for cut in carried_cuts:
            conn.execute(
                "INSERT INTO line_cuts(artwork_id,line_key,retract_key,"
                "retract_value,report_count,first_reported_at,last_reported_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (
                    artwork_id,
                    cut["line_key"],
                    cut["retract_key"],
                    json.dumps(cut["retract_value"], ensure_ascii=False),
                    cut.get("report_count", 1),
                    cut.get("first_reported_at", ts),
                    cut.get("last_reported_at", ts),
                ),
            )
            conn.execute(
                "INSERT INTO report_events(artwork_id,line_key,retract_value,"
                "duplicate,tip_before,tip_after,note,created_at) "
                "VALUES(?,?,?,0,NULL,?,?,?)",
                (
                    artwork_id, cut["line_key"],
                    json.dumps(cut["retract_value"], ensure_ascii=False),
                    cut["retract_key"], "migrated_cut_carried_over", ts,
                ),
            )

        if tip_key is not None:
            conn.execute(
                "INSERT INTO tip_state(artwork_id,tip_key,tip_value,updated_at) "
                "VALUES(?,?,?,?)",
                (artwork_id, tip_key,
                 json.dumps(tip_value, ensure_ascii=False), ts),
            )

        for b in blocks:
            pkey = str(b.get("piece_key") or b.get("piece_id"))
            stored = dict(b)
            stored.setdefault("latched", True)
            conn.execute(
                "INSERT INTO blocks(artwork_id,piece_key,payload,created_at) "
                "VALUES(?,?,?,?) ON CONFLICT(artwork_id,piece_key) DO NOTHING",
                (artwork_id, pkey, json.dumps(stored, ensure_ascii=False), ts),
            )

        conn.execute(
            "INSERT INTO migrations(request_id,artwork_id,from_artwork,status,"
            "response,previous_payload,created_at) VALUES(?,?,?,?,?,?,?)",
            (
                request_id, artwork_id, from_artwork, "applied",
                json.dumps(response, ensure_ascii=False),
                json.dumps(previous_payload, ensure_ascii=False)
                if previous_payload is not None else None,
                ts,
            ),
        )
        conn.commit()

    set_current_artwork(artwork_id)
    return {
        "request_id": request_id,
        "artwork_id": artwork_id,
        "from_artwork": from_artwork,
        "status": "applied",
        "response": response,
        "previous_payload": previous_payload,
        "created_at": ts,
        "replayed": False,
    }


def record_rejected_migration(
    *,
    request_id: str,
    artwork_id: str,
    from_artwork: str | None,
    response: dict[str, Any],
) -> dict[str, Any]:
    """记录一次被拒的换版请求（不改动任何图稿与实切进度）。

    与成功迁移共用 ``migrations`` 表，保证同一请求号重复提交时直接返回
    首次的拒绝结果，而不是按事后状态重新判定。
    """
    ts = now_iso()
    with _lock, _connect() as conn:
        existing = conn.execute(
            "SELECT response FROM migrations WHERE request_id=?",
            (request_id,),
        ).fetchone()
        if existing is None:
            conn.execute(
                "INSERT INTO migrations(request_id,artwork_id,from_artwork,"
                "status,response,previous_payload,created_at) "
                "VALUES(?,?,?,?,?,NULL,?)",
                (
                    request_id, artwork_id, from_artwork, "rejected",
                    json.dumps(response, ensure_ascii=False), ts,
                ),
            )
            conn.commit()
        else:
            return json.loads(existing["response"])
    return response


def reset_progress(artwork_id: str) -> dict[str, int]:
    with _lock, _connect() as conn:
        c1 = conn.execute(
            "DELETE FROM line_cuts WHERE artwork_id=?", (artwork_id,)
        ).rowcount
        c2 = conn.execute(
            "DELETE FROM report_events WHERE artwork_id=?", (artwork_id,)
        ).rowcount
        c3 = conn.execute(
            "DELETE FROM tip_state WHERE artwork_id=?", (artwork_id,)
        ).rowcount
        c4 = conn.execute(
            "DELETE FROM blocks WHERE artwork_id=?", (artwork_id,)
        ).rowcount
        conn.commit()
    return {"line_cuts": c1, "report_events": c2, "tip_state": c3, "blocks": c4}
