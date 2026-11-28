"""首次启动写入的演示图稿与两个一键演示脚本。

拓扑（端点只有编号，不依赖坐标）::

        1 ──L1── 2 ──L5── 5
        │        │        │
       L4       L2 共边   L6
        │        │        │
        4 ──L3── 3 ──L7── 6

    甲件外廓 = L1 L2 L3 L4（方形），镂空 = L8（端点 7-8）
    乙件外廓 = L2 L5 L6 L7（方形），镂空 = L9（端点 9-10）

L2(2-3) 是甲乙共边，全局只有一条刀线，只切一次。合计 9 条刀线 ≤ 14。
"""

from __future__ import annotations

import time
from typing import Any

from . import service

DEFAULT_ARTWORK_ID = "default"

DEMO_ARTWORK: dict[str, Any] = {
    "id": DEFAULT_ARTWORK_ID,
    "name": "双件共边演示图稿",
    "lines": [
        {"id": "L1", "endpoints": [1, 2]},
        {"id": "L2", "endpoints": [2, 3]},    # 甲乙共边
        {"id": "L3", "endpoints": [3, 4]},
        {"id": "L4", "endpoints": [4, 1]},
        {"id": "L5", "endpoints": [2, 5]},
        {"id": "L6", "endpoints": [5, 6]},
        {"id": "L7", "endpoints": [6, 3]},
        {"id": "L8", "endpoints": [7, 8]},    # 甲件镂空
        {"id": "L9", "endpoints": [9, 10]},   # 乙件镂空
    ],
    "pieces": [
        {
            "id": "A",
            "name": "甲件",
            "outer_lines": ["L1", "L2", "L3", "L4"],
            "hole_lines": ["L8"],
        },
        {
            "id": "B",
            "name": "乙件",
            "outer_lines": ["L2", "L5", "L6", "L7"],
            "hole_lines": ["L9"],
        },
    ],
}


def ensure_seed() -> None:
    """确保内置演示稿存在；不破坏调用方已切换的 current 图稿指针。"""
    from .artwork import parse_artwork

    if service.db.load_artwork_payload(DEFAULT_ARTWORK_ID) is None:
        art = parse_artwork(DEMO_ARTWORK, artwork_id=DEFAULT_ARTWORK_ID)
        # save_artwork 会把 current 设为 default，仅在库内还没有图稿时发生
        service.db.save_artwork(
            art.id, art.name, art.raw if art.raw else DEMO_ARTWORK
        )
    elif service.db.get_current_artwork_id() is None:
        service.db.set_current_artwork(DEFAULT_ARTWORK_ID)


def restore_seed_artwork() -> None:
    """把默认演示稿恢复成出厂图稿（换版演示后再次演示其它场景时用）。"""
    from .artwork import parse_artwork

    art = parse_artwork(DEMO_ARTWORK, artwork_id=DEFAULT_ARTWORK_ID)
    service.db.save_artwork(art.id, art.name, art.raw if art.raw else DEMO_ARTWORK)


def _report(line_id: str, end: Any) -> dict[str, Any]:
    resp = service.report_cut(
        {"artwork_id": DEFAULT_ARTWORK_ID, "line_id": line_id, "retract_end": end}
    )
    # 精简上报响应，便于演示输出
    return {
        "line_id": resp["line_id"],
        "retract_end": resp["retract_end"],
        "duplicate": resp["duplicate"],
        "endpoint_conflict": resp["endpoint_conflict"],
        "current_tip": resp["current_tip"],
        "blocked": resp["blocked"],
        "new_blocked_pieces": resp["new_blocked_pieces"],
    }


def run_shared_edge_demo() -> dict[str, Any]:
    """共边续切 + 同线重报刀尖不变。"""
    ensure_seed()
    restore_seed_artwork()
    service.reset(DEFAULT_ARTWORK_ID)

    log: list[dict[str, Any]] = []
    # 先正确切完甲件镂空 L8（任意方向，报收刀端 8）
    log.append(_report("L8", 8))
    # 沿 4 -> 1 -> 2 连续接切 L4、L1，刀尖最后停在 2
    log.append(_report("L4", 1))
    log.append(_report("L1", 2))
    # 操作员/网络重报 L1，且收刀端写成另一端 1：刀尖必须仍是 2
    log.append(_report("L1", 1))

    plan = service.stored_plan(DEFAULT_ARTWORK_ID)
    state = service.state_view(DEFAULT_ARTWORK_ID)
    return {
        "scenario": "shared-edge-resume",
        "title": "共边续切：甲件镂空先切，外廓切了一半，L1 被重报一次",
        "artwork": DEMO_ARTWORK,
        "operator_log": log,
        "key_points": [
            "L2 是甲乙共边，全图只有一条，续切顺序中最多出现一次",
            "最后一条是 L1 的重复上报，duplicate=true，current_tip 仍为 2",
            "从刀尖 2 出发，/api/plan 给出额外起刀最少的方向序列",
        ],
        "state": state,
        "plan": plan,
    }


def run_miscut_demo() -> dict[str, Any]:
    """误切：漏切镂空，直接连续切完甲件外廓 → 脱落受阻、停发刀路。"""
    ensure_seed()
    restore_seed_artwork()
    service.reset(DEFAULT_ARTWORK_ID)

    log: list[dict[str, Any]] = []
    # 沿 1 -> 2 -> 3 -> 4 -> 1 一刀接一刀切完甲件外廓（含共边 L2）
    for line_id, end in [("L1", 2), ("L2", 3), ("L3", 4), ("L4", 1)]:
        log.append(_report(line_id, end))

    plan = service.stored_plan(DEFAULT_ARTWORK_ID)
    state = service.state_view(DEFAULT_ARTWORK_ID)
    return {
        "scenario": "miscut-detached-with-holes-left",
        "title": "误切：未切甲件镂空 L8，先把甲件外廓 L1-L4 全部切完",
        "artwork": DEMO_ARTWORK,
        "operator_log": log,
        "key_points": [
            "最后一刀 L4 使甲件外廓全部切完，甲件脱落，但镂空 L8 未切",
            "四条实切上报与事件全部保留在 SQLite，不回滚",
            "/api/plan 返回 blocked=true、指出甲件、steps=[]（停发刀路）",
            "调用 POST /api/reset 可清空实切进度后重新演示",
        ],
        "state": state,
        "plan": plan,
    }


# --------------------------------------------------------------------------- #
# 演示三：图稿换版迁移（成功 / 冲突回滚 / 重复请求）
# --------------------------------------------------------------------------- #

MIGRATION_ARTWORK_B: dict[str, Any] = {
    # 换版 B：与演示稿基本一致，但把乙件镂空从 L9(9-10) 换成 L10(9-11)
    "id": DEFAULT_ARTWORK_ID,
    "name": "双件共边演示图稿 · 换版 B",
    "lines": [
        {"id": "L1", "endpoints": [1, 2]},
        {"id": "L2", "endpoints": [2, 3]},
        {"id": "L3", "endpoints": [3, 4]},
        {"id": "L4", "endpoints": [4, 1]},
        {"id": "L5", "endpoints": [2, 5]},
        {"id": "L6", "endpoints": [5, 6]},
        {"id": "L7", "endpoints": [6, 3]},
        {"id": "L8", "endpoints": [7, 8]},
        {"id": "L10", "endpoints": [9, 11]},
    ],
    "pieces": [
        {"id": "A", "name": "甲件",
         "outer_lines": ["L1", "L2", "L3", "L4"], "hole_lines": ["L8"]},
        {"id": "B", "name": "乙件",
         "outer_lines": ["L2", "L5", "L6", "L7"], "hole_lines": ["L10"]},
    ],
}


def _conflict_artwork_missing_l2() -> dict[str, Any]:
    """新图稿删掉 L2（已切过的共边），会触发“缺线”冲突。"""
    lines = [ln for ln in MIGRATION_ARTWORK_B["lines"] if ln["id"] != "L2"]
    return {
        "id": DEFAULT_ARTWORK_ID,
        "name": "换版 B · 缺 L2（应被拒）",
        "lines": lines,
        "pieces": [
            {"id": "A", "name": "甲件",
             "outer_lines": ["L1", "L3", "L4"], "hole_lines": ["L8"]},
            {"id": "B", "name": "乙件",
             "outer_lines": ["L5", "L6", "L7"], "hole_lines": ["L10"]},
        ],
    }


def _conflict_artwork_endpoint() -> dict[str, Any]:
    """把已切线 L1 的端点改成 1–4，会触发“端点变化”冲突。"""
    art = {
        "id": DEFAULT_ARTWORK_ID,
        "name": "换版 B · L1 端点变化（应被拒）",
        "lines": [
            {"id": "L1", "endpoints": [1, 4]},
            *[ln for ln in MIGRATION_ARTWORK_B["lines"] if ln["id"] != "L1"],
        ],
        "pieces": [
            {"id": "A", "name": "甲件",
             "outer_lines": ["L1", "L2", "L3", "L4"], "hole_lines": ["L8"]},
            {"id": "B", "name": "乙件",
             "outer_lines": ["L2", "L5", "L6", "L7"], "hole_lines": ["L10"]},
        ],
    }
    return art


def _migrate(request_id: str, artwork: dict[str, Any]) -> dict[str, Any]:
    try:
        return service.migrate_artwork(
            {"request_id": request_id, "artwork_id": DEFAULT_ARTWORK_ID,
             "artwork": artwork}
        )
    except service.MigrationConflict as e:
        return {"ok": False, "status": 409, "error": e.message,
                "details": e.details}


def run_migration_demo() -> dict[str, Any]:
    """图稿换版迁移：成功 → 冲突回滚 → 同请求号重复提交。"""
    ensure_seed()
    restore_seed_artwork()
    service.reset(DEFAULT_ARTWORK_ID)

    # 每次演示用独立请求号前缀，避免与历史演示记录相撞；同一次演示内仍复用
    stamp = format(int(time.time() * 1000) % 10**10, "010d")
    ok_rid = f"ECR-DEMO-OK-{stamp}"
    conflict_rid = f"ECR-DEMO-CONFLICT-{stamp}"
    endpoint_rid = f"ECR-DEMO-ENDPOINT-{stamp}"

    # 先造实切进度：切过 L8(收刀 8)、L4(收刀 1)、L1(收刀 2)、L2(收刀 3)
    first_cuts = [_report(x, e) for x, e in [("L8", 8), ("L4", 1), ("L1", 2), ("L2", 3)]]

    # ① 成功迁移：L8/L4/L1/L2 端点均未变 → 全部沿用；新稿换掉 L9
    ok = _migrate(ok_rid, MIGRATION_ARTWORK_B)

    # ② 冲突回滚：新稿删掉已切的 L2 → 整次拒绝，旧稿与 4 条记录原样
    state_before_conflict = service.state_view(DEFAULT_ARTWORK_ID)
    conflict = _migrate(conflict_rid, _conflict_artwork_missing_l2())
    state_after_conflict = service.state_view(DEFAULT_ARTWORK_ID)

    # ③ 重复提交同一请求号：直接返回 ① 的结果，不产生第二份迁移记录
    replay = service.migrate_artwork(
        {"request_id": ok_rid, "artwork_id": DEFAULT_ARTWORK_ID,
         "artwork": MIGRATION_ARTWORK_B}
    )

    # 二次冲突：端点变化
    endpoint_conflict = _migrate(endpoint_rid, _conflict_artwork_endpoint())

    final_plan = service.stored_plan(DEFAULT_ARTWORK_ID)
    return {
        "scenario": "artwork-migration",
        "title": "图稿换版：兼容实切记录迁移 → 冲突整次拒绝 → 同号重复提交幂等",
        "request_ids": {
            "success": ok_rid,
            "conflict": conflict_rid,
            "endpoint_conflict": endpoint_rid,
        },
        "operator_log": first_cuts,
        "key_points": [
            "成功换版：L1/L2/L4/L8 四个线号的端点未变，4 条实切记录全部沿用，"
            "刀尖 3 保留",
            "冲突换版：新稿缺 L2 → 409，整次拒绝；旧图稿、4 条实切记录、刀尖均不变",
            f"同请求号 {ok_rid} 再提交 → replayed=true，返回首次结果，"
            "不产生第二份迁移记录",
            "受阻状态与新续切方案按新图稿重算",
        ],
        "migration_success": ok,
        "plan_after_migration": ok.get("plan"),
        "conflict_rejected": conflict,
        "state_before_conflict": {
            "artwork": state_before_conflict["artwork_name"],
            "cut_count": state_before_conflict["cut_count"],
            "current_tip": state_before_conflict["current_tip"],
        },
        "state_after_conflict": {
            "artwork": state_after_conflict["artwork_name"],
            "cut_count": state_after_conflict["cut_count"],
            "current_tip": state_after_conflict["current_tip"],
        },
        "endpoint_conflict_rejected": endpoint_conflict,
        "duplicate_request_replay": replay,
        "final_plan": final_plan,
    }
