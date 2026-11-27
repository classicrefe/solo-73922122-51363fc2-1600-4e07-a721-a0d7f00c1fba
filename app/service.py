"""用例编排：图稿入库、上报、续切查询、状态视图、重置、直算。"""

from __future__ import annotations

from typing import Any

from . import db
from .artwork import (
    Artwork,
    ArtworkError,
    first_key,
    parse_artwork,
    scalar_key,
    unwrap_body,
)
from .planner import optimize_plan
from .status import all_piece_statuses, current_blockers


class NotFound(LookupError):
    pass


# --------------------------------------------------------------------------- #
# 图稿
# --------------------------------------------------------------------------- #

def create_artwork(body: Any, artwork_id: str | None = None) -> Artwork:
    art = parse_artwork(body, artwork_id=artwork_id)
    # parse 内部已 unwrap；art.raw 即规范化输入 dict
    db.save_artwork(art.id, art.name, art.raw if art.raw else body if isinstance(body, dict) else {})
    return art


def load_artwork(artwork_id: str | None = None) -> Artwork:
    aid = artwork_id or db.get_current_artwork_id()
    if not aid:
        raise NotFound("当前还没有图稿，请先 POST /api/artworks 提交图稿")
    payload = db.load_artwork_payload(aid)
    if payload is None:
        raise NotFound(f"找不到图稿 {aid!r}")
    return parse_artwork(payload, artwork_id=aid)


def list_artworks() -> list[dict[str, Any]]:
    return db.list_artwork_ids()


# --------------------------------------------------------------------------- #
# 上报
# --------------------------------------------------------------------------- #

_LINE_ID_KEYS = (
    "line_id", "id", "line_no", "line_number", "no", "line",
    "刀线", "线号", "刀线号",
)
_RETRACT_KEYS = (
    "retract_end", "retract_endpoint", "retract_endpoint_id",
    "retract", "retract_point", "end", "endpoint", "end_point",
    "endpoint_id", "tip_end", "shoudao",
    "收刀端", "收刀端点", "收刀端点编号",
)
_ART_ID_KEYS = ("artwork_id", "artwork", "图稿编号", "图稿id")


def report_cut(body: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ArtworkError("上报请求体必须是 JSON 对象")

    artwork_id = first_key(body, _ART_ID_KEYS)
    art = load_artwork(str(artwork_id) if artwork_id is not None else None)

    raw_line_id = first_key(body, _LINE_ID_KEYS)
    if raw_line_id is None:
        raise ArtworkError("上报缺少 line_id（线号）")
    line_key = art.resolve_line_key(raw_line_id)
    if line_key is None:
        raise ArtworkError(
            f"线号 {raw_line_id!r} 不在图稿 {art.id!r} 中",
            [{"unknown_line": raw_line_id,
              "valid_line_ids": [ln.id for ln in art.lines]}],
        )
    line = art.line_by_key[line_key]

    raw_end = first_key(body, _RETRACT_KEYS)
    if raw_end is None:
        raise ArtworkError("上报缺少 retract_end（收刀端编号）")
    end_key = art.resolve_endpoint_key(raw_end)
    if end_key is None or end_key not in (line.u_key, line.v_key):
        raise ArtworkError(
            f"收刀端 {raw_end!r} 不是刀线 {line.id!r} 的端点 "
            f"{[line.u, line.v]}",
            [{"line_id": line.id, "retract_end": raw_end,
              "valid_endpoints": [line.u, line.v]}],
        )
    end_value = art.endpoint_value(end_key)

    result = db.apply_report(art.id, line_key, end_key, end_value)

    # 用最新实切集合判定脱落受阻，并闭锁新出现的受阻纸样
    blockers = current_blockers(art, result["cut_keys"])
    new_latched: list[dict[str, Any]] = []
    if blockers:
        progress = db.get_progress(art.id)
        known_piece_keys = {str(b.get("piece_key")) for b in progress["blocks"]}
        for s in blockers:
            p = next(p for p in art.pieces if str(p.id) == str(s["piece_id"]) or p.key == str(s["piece_id"]))
            if p.key not in known_piece_keys:
                new_latched.append(
                    {
                        "piece_key": p.key,
                        "piece_id": s["piece_id"],
                        "name": s["name"],
                        "missing_hole_lines": s["missing_hole_lines"],
                        "state": s["state"],
                        "reason": "outer_complete_but_holes_unfinished",
                        "trigger_line_id": line.id,
                    }
                )
        if new_latched:
            db.latch_blocks(art.id, new_latched)

    plan = stored_plan(art.id)

    return {
        "ok": True,
        "artwork_id": art.id,
        "line_id": line.id,
        "reported_line_id": raw_line_id,
        "retract_end": end_value,
        "duplicate": result["duplicate"],
        "rereported": result["duplicate"],
        "tip_position_unchanged": result["duplicate"],
        "endpoint_conflict": result["endpoint_conflict"],
        "original_retract_end": result["original_retract_end"],
        "current_tip": plan["current_tip"],
        "tip": plan["current_tip"],
        "tip_position": plan["current_tip"],
        "knife_tip": plan["current_tip"],
        "new_blocked_pieces": [
            {"piece_id": b["piece_id"], "name": b["name"],
             "missing_hole_lines": b["missing_hole_lines"]}
            for b in new_latched
        ],
        "blocked": plan["blocked"],
        "blocked_pieces": plan["blocked_pieces"],
        "piece_statuses": plan["piece_statuses"],
        "plan": plan,
    }


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #

def _latched_for_planner(progress: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for b in progress["blocks"]:
        out.append(
            {
                "piece_key": b.get("piece_key") or scalar_key(b.get("piece_id")),
                "piece_id": b.get("piece_id"),
                "name": b.get("name"),
                "missing_hole_lines": b.get("missing_hole_lines", []),
                "reason": b.get("reason", "latched_block"),
                "latched": True,
            }
        )
    return out


def stored_plan(
    artwork_id: str | None = None, tip_override: Any = None
) -> dict[str, Any]:
    art = load_artwork(artwork_id)
    progress = db.get_progress(art.id)
    tip_key = progress["tip_key"]
    if tip_override is not None:
        tip_key = art.resolve_endpoint_key(tip_override)
    plan = optimize_plan(
        art,
        progress["cut_keys"],
        tip_key,
        latched_blockers=_latched_for_planner(progress),
    )
    plan["persisted"] = True
    return plan


def state_view(artwork_id: str | None = None) -> dict[str, Any]:
    art = load_artwork(artwork_id)
    progress = db.get_progress(art.id)
    key_line = art.line_by_key

    cut_lines = []
    for c in progress["cuts"]:
        ln = key_line.get(c["line_key"])
        cut_lines.append(
            {
                "line_id": ln.id if ln else c["line_key"],
                "retract_end": c["retract_end"],
                "report_count": c["report_count"],
                "first_reported_at": c["first_reported_at"],
                "last_reported_at": c["last_reported_at"],
            }
        )

    events = []
    for e in progress["events"]:
        ln = key_line.get(e["line_key"])
        events.append(
            {
                "id": e["id"],
                "line_id": ln.id if ln else e["line_key"],
                "retract_end": e["retract_end"],
                "duplicate": e["duplicate"],
                "tip_changed": e["tip_before_key"] != e["tip_after_key"],
                "note": e["note"],
                "created_at": e["created_at"],
            }
        )

    return {
        "artwork_id": art.id,
        "artwork_name": art.name,
        "current_tip": art.endpoint_value(progress["tip_key"]),
        "tip": art.endpoint_value(progress["tip_key"]),
        "cut_count": len(progress["cut_keys"]),
        "total_lines": len(art.lines),
        "cut_lines": cut_lines,
        "report_events": events,
        "piece_statuses": all_piece_statuses(art, progress["cut_keys"]),
        "latched_blocks": progress["blocks"],
        "shared_lines": [key_line[k].id for k in art.shared_line_keys()],
    }


def reset(artwork_id: str | None = None) -> dict[str, Any]:
    art = load_artwork(artwork_id)
    deleted = db.reset_progress(art.id)
    return {"ok": True, "artwork_id": art.id, "reset": True, "deleted": deleted}


# --------------------------------------------------------------------------- #
# POST /api/plan：允许请求体直接携带图稿与进度进行无状态直算
# --------------------------------------------------------------------------- #

_CUT_LIST_KEYS = (
    "cut_lines", "completed_lines", "finished_lines", "done_lines",
    "already_cut", "cut", "completed", "finished", "done",
    "已切线", "实切线",
)
_REPORT_LIST_KEYS = ("reports", "cut_reports", "events", "上报记录", "实切记录")
_TIP_KEYS = ("current_tip", "tip", "knife_tip", "tip_endpoint", "刀尖", "当前刀尖")


def derive_state_from_reports(
    art: Artwork, reports: list[Any]
) -> tuple[set[str], str | None]:
    """按真实上报顺序推导：首次有效上报为准，重报不移动刀尖。"""
    cut_keys: set[str] = set()
    tip_key: str | None = None
    for item in reports:
        if not isinstance(item, dict):
            continue
        raw_line_id = first_key(item, _LINE_ID_KEYS)
        lk = art.resolve_line_key(raw_line_id) if raw_line_id is not None else None
        if lk is None:
            continue
        raw_end = first_key(item, _RETRACT_KEYS)
        ek = art.resolve_endpoint_key(raw_end) if raw_end is not None else None
        if ek is None:
            continue
        if lk in cut_keys:
            continue  # 重报：刀尖不变
        cut_keys.add(lk)
        tip_key = ek
    return cut_keys, tip_key


def transient_plan(body: Any) -> dict[str, Any]:
    """根据请求体直算方案。

    - 带 ``artwork_id`` 且体内没有图稿拓扑 → 读库；
    - 体内含 ``lines``/``pieces``（或 ``artwork`` 包装）→ 临时图稿直算，不写库；
    - 进度可用 ``cut_lines`` 或 ``reports`` 给出。
    """
    if not isinstance(body, dict):
        # 空 POST：等价于查询当前库内状态
        return stored_plan()

    artwork_id = first_key(body, _ART_ID_KEYS)
    # 注意：不能把 cut_lines 这类进度字段误当成图稿刀线，因此直算入口只认
    # 显式 artwork 包装或规范的 lines/knife_lines/刀线 字段。
    inline: dict[str, Any] | None = None
    wrapper = body.get("artwork")
    if isinstance(wrapper, dict):
        inline = wrapper
    elif any(k in body for k in ("lines", "knife_lines", "blade_lines", "刀线", "刀线列表")):
        inline = body

    if inline is not None:
        art = parse_artwork(
            inline,
            artwork_id=str(artwork_id) if artwork_id else first_key(inline, ("id",), "transient"),
        )
    else:
        art = load_artwork(str(artwork_id) if artwork_id is not None else None)

    cut_keys: set[str] = set()
    tip_key: str | None = None

    reports = first_key(body, _REPORT_LIST_KEYS)
    if isinstance(reports, list) and reports:
        cut_keys, tip_key = derive_state_from_reports(art, reports)

    cut_list = first_key(body, _CUT_LIST_KEYS)
    if isinstance(cut_list, list):
        for lid in cut_list:
            # 支持 [1,2] 或 [{line_id:1, retract_end:2}, ...]
            if isinstance(lid, dict):
                lk = art.resolve_line_key(first_key(lid, _LINE_ID_KEYS))
                ek_raw = first_key(lid, _RETRACT_KEYS)
                if lk:
                    cut_keys.add(lk)
                    if ek_raw is not None:
                        ek = art.resolve_endpoint_key(ek_raw)
                        if ek:
                            tip_key = ek
            else:
                lk = art.resolve_line_key(lid)
                if lk:
                    cut_keys.add(lk)

    explicit_tip = first_key(body, _TIP_KEYS)
    if explicit_tip is not None:
        tip_key = art.resolve_endpoint_key(explicit_tip)

    # 若给了 cut_lines 但没有任何刀尖信息，尝试从库内状态补刀尖（仅当使用库稿）
    if tip_key is None and inline is None and artwork_id is None:
        progress = db.get_progress(art.id)
        if not reports and not cut_list:
            cut_keys = progress["cut_keys"]
            tip_key = progress["tip_key"]
        # 若显式给了 cut_lines 则不偷偷用库 tip，避免意外

    plan = optimize_plan(art, cut_keys, tip_key)
    plan["persisted"] = False
    plan["transient"] = inline is not None or bool(reports or cut_list or explicit_tip is not None)
    return plan
