"""纸样状态与“脱落受阻”判定。"""

from __future__ import annotations

from typing import Any

from .artwork import Artwork, Piece


def _line_ids(art: Artwork, keys: list[str]) -> list[Any]:
    return [art.line_by_key[k].id for k in keys if k in art.line_by_key]


def piece_status(art: Artwork, piece: Piece, cut_keys: set[str]) -> dict[str, Any]:
    outer_cut_keys = [k for k in piece.outer_keys if k in cut_keys]
    hole_cut_keys = [k for k in piece.hole_keys if k in cut_keys]
    outer_missing = [k for k in piece.outer_keys if k not in cut_keys]
    hole_missing = [k for k in piece.hole_keys if k not in cut_keys]

    outer_complete = len(outer_missing) == 0 and len(piece.outer_keys) > 0
    holes_complete = len(hole_missing) == 0  # 没有镂空线视为已完成
    fallen_off = outer_complete              # 外廓切完就算脱落
    blocked_now = fallen_off and not holes_complete

    if not piece.outer_keys:
        state = "no_outer"
    elif outer_complete and holes_complete:
        state = "done"
    elif blocked_now:
        state = "blocked"
    elif outer_complete:
        state = "fallen"  # 脱落但镂空已齐（正常完成态）
    elif outer_cut_keys or hole_cut_keys:
        state = "cutting"
    else:
        state = "pending"

    return {
        "piece_id": piece.id,
        "name": piece.name,
        "state": state,
        "fallen_off": fallen_off,
        "outer_complete": outer_complete,
        "holes_complete": holes_complete,
        "blocked": blocked_now,
        "outer_total": len(piece.outer_keys),
        "outer_cut": len(outer_cut_keys),
        "holes_total": len(piece.hole_keys),
        "holes_cut": len(hole_cut_keys),
        "cut_outer_lines": _line_ids(art, outer_cut_keys),
        "missing_outer_lines": _line_ids(art, outer_missing),
        "cut_hole_lines": _line_ids(art, hole_cut_keys),
        "missing_hole_lines": _line_ids(art, hole_missing),
    }


def all_piece_statuses(art: Artwork, cut_keys: set[str]) -> list[dict[str, Any]]:
    return [piece_status(art, p, cut_keys) for p in art.pieces]


def current_blockers(art: Artwork, cut_keys: set[str]) -> list[dict[str, Any]]:
    """当前时刻满足“已脱落但镂空未切完”的纸样。"""
    return [s for s in all_piece_statuses(art, cut_keys) if s["blocked"]]


def latch_payload(
    art: Artwork, status: dict[str, Any], trigger_line_id: Any = None
) -> dict[str, Any]:
    """把一条受阻纸样状态转成写入 ``blocks`` 表的闭锁载荷。

    上报与换版迁移共用，保证两边闭锁记录字段一致。
    """
    piece = next(
        (
            p
            for p in art.pieces
            if p.key == str(status["piece_id"]) or str(p.id) == str(status["piece_id"])
        ),
        None,
    )
    payload: dict[str, Any] = {
        "piece_key": piece.key if piece is not None else str(status["piece_id"]),
        "piece_id": status["piece_id"],
        "name": status["name"],
        "missing_hole_lines": status["missing_hole_lines"],
        "state": status["state"],
        "reason": "outer_complete_but_holes_unfinished",
    }
    if trigger_line_id is not None:
        payload["trigger_line_id"] = trigger_line_id
    return payload
