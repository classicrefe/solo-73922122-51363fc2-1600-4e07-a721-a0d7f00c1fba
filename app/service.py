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
from .status import all_piece_statuses, current_blockers, latch_payload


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
            payload = latch_payload(art, s, trigger_line_id=line.id)
            if payload["piece_key"] not in known_piece_keys:
                new_latched.append(payload)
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
# 图稿换版迁移
# --------------------------------------------------------------------------- #

_REQUEST_ID_KEYS = (
    "request_id", "change_request_id", "migration_id", "migration_request_id",
    "request_no", "换版请求号", "请求号", "换版单号",
)
_NEW_ARTWORK_KEYS = (
    "artwork", "new_artwork", "new_design", "design", "graph",
    "新图稿", "图稿", "data", "payload",
)


class MigrationConflict(Exception):
    """新图稿与现有实切记录不兼容，整次迁移被拒。"""

    def __init__(self, message: str, details: dict[str, Any]):
        super().__init__(message)
        self.message = message
        self.details = details


def _endpoint_pair(art: Artwork, line_key: str) -> tuple[Any, Any] | None:
    ln = art.line_by_key.get(line_key)
    if ln is None:
        return None
    return (ln.u_key, ln.v_key)


def canonical_payload(art: Artwork) -> dict[str, Any]:
    """把已解析图稿序列化成干净的规范图稿载荷（不含请求包装字段）。"""
    return {
        "id": art.id,
        "name": art.name,
        "lines": [{"id": ln.id, "endpoints": [ln.u, ln.v]} for ln in art.lines],
        "pieces": [
            {
                "id": p.id,
                "name": p.name,
                "outer_lines": [art.line_by_key[k].id for k in p.outer_keys],
                "hole_lines": [art.line_by_key[k].id for k in p.hole_keys],
            }
            for p in art.pieces
        ],
    }


def migrate_artwork(body: Any) -> dict[str, Any]:
    """把当前图稿换版为新图稿，并迁移仍然兼容的实切记录。

    规则：
    - 只沿用“线号仍存在且两个端点未变（顺序不限）”的实切记录；
    - 只要有一条实切记录缺线或端点变化，整次迁移拒绝，旧稿与进度原样保留；
    - 成功后新图稿、可沿用的实切记录、刀尖一起落库，受阻状态按新图稿重算；
    - 同一 ``request_id`` 重复提交只返回首次结果，不产生第二份迁移记录。
    """
    if not isinstance(body, dict):
        raise ArtworkError("换版请求体必须是 JSON 对象")

    request_id_raw = first_key(body, _REQUEST_ID_KEYS)
    if request_id_raw is None or str(request_id_raw).strip() == "":
        raise ArtworkError(
            "换版请求缺少 request_id（换版请求号）",
            [{"missing_field": "request_id"}],
        )
    request_id = str(request_id_raw).strip()

    # 幂等：先查请求号，命中则原样返回首次结果（含被拒/成功），不再写库。
    existing = db.get_migration(request_id)
    if existing is not None:
        original = existing["response"]
        replay = dict(original)
        replay.update(
            ok=original.get("ok", True),
            replayed=True,
            duplicate_request=True,
            idempotent_replay=True,
            request_id=request_id,
            message="该换版请求号已处理过，返回首次结果（未产生新的迁移记录）。",
        )
        replay["original_message"] = original.get("message")
        return replay

    # 目标图稿：沿用当前稿的 ID（换版替换同一张图稿），也可显式指定。
    explicit_aid = first_key(body, _ART_ID_KEYS)
    if isinstance(explicit_aid, (dict, list)):
        explicit_aid = None
    target_aid = (
        str(explicit_aid) if explicit_aid is not None
        else db.get_current_artwork_id()
    )
    old_art = load_artwork(target_aid)
    target_aid = old_art.id
    old_progress = db.get_progress(target_aid)

    new_payload = first_key(body, _NEW_ARTWORK_KEYS)
    if new_payload is None:
        # 允许图稿字段直接平铺在请求体里
        new_payload = body
    new_art = parse_artwork(new_payload, artwork_id=target_aid)

    # ---- 逐条比对实切记录 ----
    carried: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    old_index = {ln.key: i for i, ln in enumerate(old_art.lines)}
    for cut in old_progress["cuts"]:
        lk = cut["line_key"]
        old_pair = _endpoint_pair(old_art, lk)
        new_pair = _endpoint_pair(new_art, lk)
        old_line = old_art.line_by_key.get(lk)
        line_id = old_line.id if old_line is not None else lk

        if new_pair is None:
            conflicts.append(
                {
                    "kind": "missing_line",
                    "line_id": line_id,
                    "old_endpoints": list(old_pair) if old_pair else None,
                    "reason": "新图稿中已没有该线号",
                }
            )
            continue
        if old_pair is not None and set(old_pair) != set(new_pair):
            conflicts.append(
                {
                    "kind": "endpoint_changed",
                    "line_id": line_id,
                    "old_endpoints": [old_art.endpoint_value(k) for k in old_pair],
                    "new_endpoints": [new_art.endpoint_value(k) for k in new_pair],
                    "reason": "该线号的两个端点发生变化",
                }
            )
            continue

        # 收刀端必须是新图稿里该线的端点（端点未变时必然成立）
        if cut["retract_key"] not in (new_pair[0], new_pair[1]):
            conflicts.append(
                {
                    "kind": "endpoint_changed",
                    "line_id": line_id,
                    "old_endpoints": [old_art.endpoint_value(k) for k in old_pair] if old_pair else None,
                    "new_endpoints": [new_art.endpoint_value(k) for k in new_pair],
                    "reason": "该线的收刀端已不是新图稿中的端点",
                }
            )
            continue

        new_line = new_art.line_by_key[lk]
        carried.append(
            {
                "line_key": lk,
                "line_id": new_line.id,
                "retract_key": cut["retract_key"],
                "retract_value": new_art.endpoint_value(cut["retract_key"]),
                "report_count": cut["report_count"],
                "first_reported_at": cut["first_reported_at"],
                "last_reported_at": cut["last_reported_at"],
            }
        )

    if conflicts:
        missing = [c["line_id"] for c in conflicts if c["kind"] == "missing_line"]
        changed = [c["line_id"] for c in conflicts if c["kind"] == "endpoint_changed"]
        parts = []
        if missing:
            parts.append(f"缺线 {missing}")
        if changed:
            parts.append(f"端点变化 {changed}")
        message = (
            "换版被拒绝：" + "；".join(parts)
            + "。整次迁移未执行，旧图稿与全部实切记录保持原样。"
        )
        rejected_response: dict[str, Any] = {
            "ok": False,
            "applied": False,
            "rejected": True,
            "replayed": False,
            "duplicate_request": False,
            "request_id": request_id,
            "artwork_id": target_aid,
            "from_artwork": old_art.id,
            "preserved_old_artwork": True,
            "conflict_count": len(conflicts),
            "missing_lines": missing,
            "endpoint_changed_lines": changed,
            "conflicts": conflicts,
            "message": message,
        }
        db.record_rejected_migration(
            request_id=request_id,
            artwork_id=target_aid,
            from_artwork=old_art.id,
            response=rejected_response,
        )
        raise MigrationConflict(message, rejected_response)

    # ---- 刀尖：端点仍存在于新图稿则沿用 ----
    old_tip_key = old_progress["tip_key"]
    tip_key = old_tip_key if old_tip_key in new_art.vertex_value else None
    tip_value = new_art.endpoint_value(tip_key) if tip_key is not None else None

    # ---- 受阻状态按新图稿重算（不沿用旧闭锁） ----
    carried_cut_keys = {c["line_key"] for c in carried}
    recomputed_blockers = current_blockers(new_art, carried_cut_keys)
    new_blocks = [
        latch_payload(new_art, s) for s in recomputed_blockers
    ]

    # 迁移后的续切方案在落库前算好，与迁移记录一次写入，
    # 避免并发重复请求读到“缺 plan”的中间态。
    plan = optimize_plan(
        new_art,
        carried_cut_keys,
        tip_key,
        latched_blockers=new_blocks,
    )
    plan["persisted"] = True

    response: dict[str, Any] = {
        "ok": True,
        "applied": True,
        "rejected": False,
        "replayed": False,
        "duplicate_request": False,
        "request_id": request_id,
        "artwork_id": new_art.id,
        "from_artwork": old_art.id,
        "from_artwork_name": old_art.name,
        "artwork": new_art.to_summary(),
        "carried_cut_count": len(carried),
        "carried_cuts": carried,
        "dropped_cut_count": 0,
        "current_tip": plan["current_tip"],
        "tip": plan["current_tip"],
        "tip_before_plan": tip_value,
        "blocked": plan["blocked"],
        "blocked_pieces": plan["blocked_pieces"],
        "recomputed_blocks": new_blocks,
        "plan": plan,
        "message": (
            f"换版成功：沿用 {len(carried)} 条实切记录"
            + ("；按新图稿重算后存在受阻纸样，停发刀路。"
               if plan["blocked"] else "；刀路已按新图稿更新。")
        ),
    }

    applied = db.apply_migration(
        request_id=request_id,
        artwork_id=new_art.id,
        from_artwork=old_art.id,
        payload=canonical_payload(new_art),
        name=new_art.name,
        carried_cuts=carried,
        tip_key=tip_key,
        tip_value=tip_value,
        blocks=new_blocks,
        response=response,
    )

    if applied.get("replayed"):
        # 并发下被同请求号抢先写入：返回先落地的那份结果
        original = dict(applied["response"])
        original.update(replayed=True, duplicate_request=True,
                        idempotent_replay=True)
        original["original_message"] = original.get("message")
        original["message"] = "该换版请求号已处理过，返回首次结果（未产生新的迁移记录）。"
        return original

    return response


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
