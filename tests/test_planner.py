"""优化器纯逻辑测试。"""

from app.artwork import parse_artwork
from app.planner import optimize_plan


def make_plan(lines, pieces=None, cut=None, tip=None):
    art = parse_artwork({"lines": lines, "pieces": pieces or []}, artwork_id="t")
    return optimize_plan(art, set(cut or []), tip)


def assert_cost_matches_flags(plan):
    starts = 0
    tip = None if plan.get("current_tip") is None else str(plan["current_tip"])
    for s in plan["steps"]:
        need = tip is None or tip != str(s["start"])
        assert s["start_required"] is need
        assert s["continuous"] is not need
        if need:
            starts += 1
        tip = str(s["end"])
    assert starts == plan["extra_starts"] == plan["start_count"]


def test_single_edge_untouched_counts_one_start():
    p = make_plan([{"id": "a", "endpoints": [1, 2]}])
    assert p["status"] == "ok"
    assert p["extra_starts"] == 1
    assert len(p["steps"]) == 1
    assert p["steps"][0]["start_required"] is True
    assert_cost_matches_flags(p)


def test_connected_pair_chains_with_zero_extra_starts():
    p = make_plan(
        [{"id": "a", "endpoints": [1, 2]}, {"id": "b", "endpoints": [2, 3]}],
        tip="1",
    )
    assert p["extra_starts"] == 0
    assert [s["line_id"] for s in p["steps"]] == ["a", "b"]
    assert (p["steps"][0]["start"], p["steps"][0]["end"]) == (1, 2)
    assert (p["steps"][1]["start"], p["steps"][1]["end"]) == (2, 3)
    assert_cost_matches_flags(p)


def test_disjoint_edges_need_two_starts():
    p = make_plan([
        {"id": "a", "endpoints": [1, 2]},
        {"id": "b", "endpoints": [3, 4]},
    ])
    assert p["extra_starts"] == 2
    assert_cost_matches_flags(p)


def test_square_cycle_one_start():
    lines = [
        {"id": 1, "endpoints": [1, 2]},
        {"id": 2, "endpoints": [2, 3]},
        {"id": 3, "endpoints": [3, 4]},
        {"id": 4, "endpoints": [4, 1]},
    ]
    p = make_plan(lines)
    assert p["extra_starts"] == 1
    assert len(p["steps"]) == 4
    assert_cost_matches_flags(p)


def test_two_squares_sharing_edge_one_euler_chain():
    # 7 条外廓 + 中间共边，奇度点恰为 2、3 -> 一条欧拉迹
    lines = [
        {"id": "L1", "endpoints": [1, 2]},
        {"id": "L2", "endpoints": [2, 3]},
        {"id": "L3", "endpoints": [3, 4]},
        {"id": "L4", "endpoints": [4, 1]},
        {"id": "L5", "endpoints": [2, 5]},
        {"id": "L6", "endpoints": [5, 6]},
        {"id": "L7", "endpoints": [6, 3]},
    ]
    p = make_plan(lines)
    assert p["extra_starts"] == 1
    ids = [s["line_id"] for s in p["steps"]]
    assert sorted(ids) == sorted(["L1", "L2", "L3", "L4", "L5", "L6", "L7"])
    assert_cost_matches_flags(p)


def test_hole_must_precede_completion_of_outer():
    lines = [
        {"id": "O1", "endpoints": [1, 2]},
        {"id": "O2", "endpoints": [2, 3]},
        {"id": "O3", "endpoints": [3, 4]},
        {"id": "O4", "endpoints": [4, 1]},
        {"id": "H", "endpoints": [5, 6]},
    ]
    pieces = [{"id": "P", "outer_lines": ["O1", "O2", "O3", "O4"],
               "hole_lines": ["H"]}]
    p = make_plan(lines, pieces)
    ids = [s["line_id"] for s in p["steps"]]
    h = ids.index("H")
    last_outer = max(ids.index(x) for x in ["O1", "O2", "O3", "O4"])
    assert h < last_outer  # 镂空必须在“最后一条外廓”之前
    assert_cost_matches_flags(p)


def test_partial_outer_can_be_cut_early_then_hole_then_last_outer():
    # 已切 O1、O2（外廓尚未合龙），刀尖在 3；剩余 O3(3-4),O4(4-1),H(5-6)
    lines = [
        {"id": "O1", "endpoints": [1, 2]},
        {"id": "O2", "endpoints": [2, 3]},
        {"id": "O3", "endpoints": [3, 4]},
        {"id": "O4", "endpoints": [4, 1]},
        {"id": "H", "endpoints": [5, 6]},
    ]
    pieces = [{"id": "P", "outer_lines": ["O1", "O2", "O3", "O4"],
               "hole_lines": ["H"]}]
    p = make_plan(lines, pieces, cut={"O1", "O2"}, tip="3")
    ids = [s["line_id"] for s in p["steps"]]
    # O3/O4 不能在 H 之前把外廓合龙：因此 H 必须先于 O3、O4 中收尾的那条
    h = ids.index("H")
    assert h < ids.index("O4") if ids.index("O3") < ids.index("O4") else h < ids.index("O3")
    assert not p["blocked"]
    assert_cost_matches_flags(p)


def test_blocked_when_outer_done_but_hole_missing():
    lines = [
        {"id": "O1", "endpoints": [1, 2]},
        {"id": "O2", "endpoints": [2, 3]},
        {"id": "H", "endpoints": [5, 6]},
    ]
    pieces = [{"id": "P", "outer_lines": ["O1", "O2"], "hole_lines": ["H"]}]
    p = make_plan(lines, pieces, cut={"O1", "O2"}, tip="3")
    assert p["blocked"] is True
    assert p["steps"] == []
    assert p["toolpath_issued"] is False
    assert p["blocked_pieces"][0]["piece_id"] == "P"


def test_complete_state_zero_starts():
    p = make_plan([{"id": "a", "endpoints": [1, 2]}], cut={"a"}, tip="2")
    assert p["status"] == "complete"
    assert p["extra_starts"] == 0
    assert p["steps"] == []


def test_tip_at_non_endpoint_forces_start():
    p = make_plan([{"id": "a", "endpoints": [1, 2]}], tip="99")
    assert p["extra_starts"] == 1
    assert p["steps"][0]["start_required"] is True
