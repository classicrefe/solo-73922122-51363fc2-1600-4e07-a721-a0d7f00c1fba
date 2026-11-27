"""最少额外起刀的续切顺序 / 方向规划。

建模
----
- 刀线是无向边，方向（起刀端→收刀端）可任选；
- 续切开始前刀尖位于 ``tip_key``（上次实切的收刀端），未动刀时为 ``None``；
- 下一条线的起刀端等于当前刀尖 → 接切，不起刀（代价 0）；
  否则需要一次额外起刀（代价 1）；未动刀时首刀恒计 1；
- 工艺约束：每件纸样的镂空线必须在其外廓“最后一条线”之前全部切完
  （外廓一旦全部切完纸样就脱落）。允许先切部分外廓。

n ≤ 14，用 ``2^n × 端点数`` 的子集 DP 求精确最优解，并通过 parent 回溯
出一条最优顺序与方向。
"""

from __future__ import annotations

from array import array
from typing import Any

from .artwork import Artwork
from .status import all_piece_statuses, current_blockers

_INF = 255
_NOWHERE = None  # 内部用顶点编号 V 表示“刀尖未知”


def _feasibility_masks(art: Artwork) -> tuple[list[int], list[int]]:
    """返回每条刀线作为“外廓末刀”时需要已切完的镂空掩码映射。

    这里直接给出：
    - ``outer_of[i]``：以第 i 条线为外廓线的纸样索引掩码（暂不用）；
    - 每个纸样的 outer/hole 全局位掩码。
    """
    n = len(art.lines)
    key_to_idx = {ln.key: i for i, ln in enumerate(art.lines)}
    outer_masks: list[int] = []
    hole_masks: list[int] = []
    for p in art.pieces:
        om = 0
        hm = 0
        for k in p.outer_keys:
            if k in key_to_idx:
                om |= 1 << key_to_idx[k]
        for k in p.hole_keys:
            if k in key_to_idx:
                hm |= 1 << key_to_idx[k]
        if om:
            outer_masks.append(om)
            hole_masks.append(hm)
    return outer_masks, hole_masks


def optimize_plan(
    art: Artwork,
    cut_keys: set[str],
    tip_key: str | None,
    *,
    latched_blockers: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """计算续切方案。

    ``latched_blockers`` 是历史上已经触发、需要人工/重置才能解除的受阻事件；
    与当前状态判定出的 blocker 取并集，任一非空则停发刀路。
    """
    n = len(art.lines)
    key_to_idx = {ln.key: i for i, ln in enumerate(art.lines)}

    cut_mask = 0
    for k in cut_keys:
        if k in key_to_idx:
            cut_mask |= 1 << key_to_idx[k]

    statuses = all_piece_statuses(art, cut_keys)
    now_blocked = [s for s in statuses if s["blocked"]]

    # 合并“当前受阻”与“历史闭锁”，按 piece_id 去重
    status_by_id = {str(s["piece_id"]): s for s in statuses}
    blocked_map: dict[str, dict[str, Any]] = {}
    for b in latched_blockers or []:
        item = dict(b)
        fresh = status_by_id.get(str(b.get("piece_id")))
        if fresh is not None:
            # 用最新实切状态刷新缺口进度，但闭锁本身不自动解除
            item.update({
                "state": "blocked_latched" if not fresh["blocked"] else fresh["state"],
                "holes_cut": fresh["holes_cut"],
                "holes_total": fresh["holes_total"],
                "missing_hole_lines": fresh["missing_hole_lines"],
                "holes_now_complete": fresh["holes_complete"],
            })
        item.setdefault("latched", True)
        blocked_map[str(b.get("piece_key") or b.get("piece_id"))] = item
    for s in now_blocked:
        blocked_map[str(s["piece_id"])] = {
            "piece_id": s["piece_id"],
            "name": s["name"],
            "state": s["state"],
            "missing_hole_lines": s["missing_hole_lines"],
            "reason": "outer_complete_but_holes_unfinished",
            "latched": False,
        }
    blockers = list(blocked_map.values())

    base: dict[str, Any] = {
        "artwork_id": art.id,
        "artwork_name": art.name,
        "current_tip": art.endpoint_value(tip_key),
        "tip": art.endpoint_value(tip_key),
        "tip_position": art.endpoint_value(tip_key),
        "tip_known": tip_key is not None,
        "cut_line_count": (cut_mask.bit_count()),
        "total_line_count": n,
        "piece_statuses": statuses,
        "blocked_pieces": blockers,
        "blocked_piece": blockers[0] if blockers else None,
        "blocked_piece_id": (blockers[0].get("piece_id") if blockers else None),
        "blocked": bool(blockers),
        "is_blocked": bool(blockers),
        "can_continue": not blockers,
        "toolpath_issued": False,
        "steps": [],
        "order": [],
        "directions": {},
        "direction_list": [],
        "extra_starts": None,
        "start_count": None,
        "starts": None,
        "status": "ok",
        "message": "",
    }

    if blockers:
        names = "、".join(str(b.get("name") or b.get("piece_id")) for b in blockers)
        base.update(
            status="blocked",
            can_continue=False,
            message=(
                f"纸样 {names} 外廓已切完（已脱落）但镂空线尚未切完，"
                "实切记录已保留；该件受阻，停发刀路。请处理/重置后再续切。"
            ),
        )
        return base

    remaining = [i for i in range(n) if not (cut_mask >> i) & 1]
    if not remaining:
        base.update(
            status="complete",
            toolpath_issued=True,
            extra_starts=0,
            start_count=0,
            starts=0,
            min_extra_starts=0,
            min_starts=0,
            additional_starts=0,
            message="全部刀线均已切完，无需续切。",
        )
        return base

    outer_masks, hole_masks = _feasibility_masks(art)

    # 顶点编号
    vkeys = list(art.vertex_value.keys())
    v_index = {k: i for i, k in enumerate(vkeys)}
    v_count = len(vkeys)
    nowhere = v_count
    width = v_count + 1

    m = len(remaining)
    line_objs = art.lines

    # 每条剩余线的局部端点下标
    ui = [v_index[line_objs[g].u_key] for g in remaining]
    vi = [v_index[line_objs[g].v_key] for g in remaining]

    # 每个局部 j 的“外廓末刀”约束：
    # (该件外廓去掉 j 后的其余位掩码, 该件镂空掩码)
    # 当 rest_om 已全部在 prior 中时，j 就是末刀，此时要求 hm 已切完。
    constraints: list[list[tuple[int, int]]] = [[] for _ in range(m)]
    for j, gi in enumerate(remaining):
        bit_G = 1 << gi
        for om, hm in zip(outer_masks, hole_masks):
            if om & bit_G:
                constraints[j].append((om & ~bit_G, hm))

    total_masks = 1 << m
    # prior_full[mask] = cut_mask | 已规划局部 mask 对应的全局位
    prior_full = [0] * total_masks
    for mask in range(1, total_masks):
        lb = mask & -mask
        j0 = lb.bit_length() - 1
        prior_full[mask] = prior_full[mask ^ lb] | (1 << remaining[j0])
    if cut_mask:
        for mask in range(total_masks):
            prior_full[mask] |= cut_mask

    size = total_masks * width
    costs = bytearray([_INF]) * size
    parents = array("i", [-1]) * size
    choices = bytearray([_INF]) * size  # 2*j + orient

    if tip_key is not None and tip_key in v_index:
        start_tip = v_index[tip_key]
    else:
        start_tip = nowhere
    costs[start_tip] = 0  # mask=0 的基址为 0

    full_mask = total_masks - 1

    # 热循环：尽量局部化变量
    _costs = costs
    _parents = parents
    _choices = choices
    _width = width
    _cons = constraints
    _ui = ui
    _vi = vi

    for mask in range(total_masks):
        base_state = mask * _width
        prior = prior_full[mask]
        remaining_bits = full_mask ^ mask

        for ti in range(_width):
            c = _costs[base_state + ti]
            if c == _INF:
                continue

            rb = remaining_bits
            while rb:
                bit = rb & -rb
                rb -= bit
                j = bit.bit_length() - 1

                feasible = True
                for rest_om, hm in _cons[j]:
                    if (prior & rest_om) == rest_om and (prior & hm) != hm:
                        feasible = False
                        break
                if not feasible:
                    continue

                uj = _ui[j]
                vj = _vi[j]
                new_base = (mask | bit) * _width

                # 方向 0：uj -> vj
                nc = c if ti == uj else c + 1
                ns = new_base + vj
                if nc < _costs[ns]:
                    _costs[ns] = nc
                    _parents[ns] = base_state + ti
                    _choices[ns] = (j << 1)  # 2*j + 0

                # 方向 1：vj -> uj
                nc = c if ti == vj else c + 1
                ns = new_base + uj
                if nc < _costs[ns]:
                    _costs[ns] = nc
                    _parents[ns] = base_state + ti
                    _choices[ns] = (j << 1) | 1

    full = full_mask
    goal = -1
    best = _INF
    goal_base = full * width
    for ti in range(v_count):
        c = costs[goal_base + ti]
        if c < best:
            best = c
            goal = goal_base + ti

    if goal < 0 or best == _INF:
        # 理论上不会发生：约束只限制外廓末刀，先切镂空总是可行。
        base.update(
            status="no_feasible_plan",
            message="在“先镂空后脱外廓”的约束下找不到可行续切顺序。",
        )
        return base

    # -- 回溯 --
    rev_steps: list[dict[str, Any]] = []
    cur = goal
    while True:
        ch = choices[cur]
        if ch == _INF:
            break
        j = ch // 2
        orient = ch % 2
        gi = remaining[j]
        ln = line_objs[gi]
        if orient == 0:
            s_val, e_val = ln.u, ln.v
            s_key, e_key = ln.u_key, ln.v_key
        else:
            s_val, e_val = ln.v, ln.u
            s_key, e_key = ln.v_key, ln.u_key
        rev_steps.append(
            {
                "global_index": gi,
                "line_id": ln.id,
                "start_key": s_key,
                "end_key": e_key,
                "start": s_val,
                "end": e_val,
                "orientation": "forward" if orient == 0 else "reverse",
            }
        )
        cur = parents[cur]

    rev_steps.reverse()

    steps: list[dict[str, Any]] = []
    order: list[Any] = []
    directions: dict[str, list[Any]] = {}
    direction_list: list[list[Any]] = []
    cumulative = 0
    tip_before_key = tip_key if (tip_key in v_index) else None

    for idx, st in enumerate(rev_steps, start=1):
        need_start = tip_before_key != st["start_key"]
        if need_start:
            cumulative += 1
        steps.append(
            {
                "order": idx,
                "line_id": st["line_id"],
                "id": st["line_id"],
                "start": st["start"],
                "end": st["end"],
                "start_endpoint": st["start"],
                "end_endpoint": st["end"],
                "retract_end": st["end"],
                "retract_endpoint": st["end"],
                "direction": [st["start"], st["end"]],
                "from": st["start"],
                "to": st["end"],
                "orientation": st["orientation"],
                "need_start": need_start,
                "start_required": need_start,
                "continuous": not need_start,
                "chained": not need_start,
                "start_number_after_step": cumulative,
            }
        )
        order.append(st["line_id"])
        directions[str(st["line_id"])] = [st["start"], st["end"]]
        direction_list.append([st["start"], st["end"]])
        tip_before_key = st["end_key"]

    base.update(
        status="ok",
        toolpath_issued=True,
        steps=steps,
        sequence=steps,
        order=order,
        line_order=order,
        directions=directions,
        direction_list=direction_list,
        extra_starts=int(best),
        start_count=int(best),
        starts=int(best),
        min_extra_starts=int(best),
        min_starts=int(best),
        additional_starts=int(best),
        restart_count=int(best),
        remaining_lines=m,
        remaining_line_ids=[line_objs[i].id for i in remaining],
        message=(
            f"最优续切方案需额外起刀 {int(best)} 次，共 {m} 条未切刀线"
            + ("，首刀计一次起刀。" if tip_key is None else "。")
        ),
    )
    return base
