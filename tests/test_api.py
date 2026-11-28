"""端到端 HTTP 关键请求测试（FastAPI TestClient + 临时 SQLite）。"""

from fastapi.testclient import TestClient

from app.seed import DEMO_ARTWORK


def test_health_and_root(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert client.get("/").status_code == 200
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200


def test_seed_artwork_present(client):
    r = client.get("/api/artworks/current")
    assert r.status_code == 200
    data = r.json()
    assert data["line_count"] == 9
    assert "L2" in data["shared_lines"]


def test_reject_more_than_14_lines(client):
    body = {
        "lines": [{"id": i, "endpoints": [2 * i - 1, 2 * i]} for i in range(1, 16)]
    }
    r = client.post("/api/artworks", json=body)
    assert r.status_code == 422
    assert "14" in r.json()["error"]


def test_create_and_get_artwork_with_alias_fields(client):
    # 使用 outer / holes 等别名字段
    body = {
        "id": "x1",
        "knife_lines": [
            {"line_id": "a", "ends": [1, 2]},
            {"line_id": "b", "ends": [2, 3]},
        ],
        "patterns": [{"id": "p", "outer": ["a", "b"], "holes": []}],
    }
    r = client.post("/api/artwork", json=body)  # 别名路径
    assert r.status_code == 200, r.text
    assert r.json()["artwork"]["line_count"] == 2
    r2 = client.get("/api/plan?artwork_id=x1")
    assert r2.status_code == 200
    assert r2.json()["extra_starts"] == 1  # 未动刀，两条相连边一条迹


def test_report_unknown_line_and_bad_endpoint(client):
    r = client.post("/api/reports", json={"line_id": "NOPE", "retract_end": 1})
    assert r.status_code == 422
    r = client.post("/api/reports", json={"line_id": "L1", "retract_end": 999})
    assert r.status_code == 422


def test_duplicate_report_keeps_tip_unchanged(client):
    r = client.post("/api/reports", json={"line_id": "L1", "retract_end": 2})
    assert r.status_code == 200
    assert r.json()["current_tip"] == 2

    # 重报同一线，且收刀端给另一端：刀尖仍为 2
    r2 = client.post("/api/report", json={"line_id": "L1", "retract_end": 1})
    assert r2.status_code == 200
    j2 = r2.json()
    assert j2["duplicate"] is True
    assert j2["tip_position_unchanged"] is True
    assert j2["current_tip"] == 2
    assert j2["endpoint_conflict"] is True

    state = client.get("/api/state").json()
    l1 = [c for c in state["cut_lines"] if c["line_id"] == "L1"][0]
    assert l1["report_count"] == 2
    assert state["current_tip"] == 2
    # 两条事件都留痕
    assert len(state["report_events"]) == 2


def test_shared_edge_demo_endpoint(client):
    r = client.post("/api/demo/shared-edge")
    assert r.status_code == 200, r.text
    body = r.json()
    plan = body["plan"]
    assert plan["blocked"] is False
    ids = [s["line_id"] for s in plan["steps"]]
    # 共边 L2 全局只出现一次，未切的 6 条线都在方案里
    assert ids.count("L2") == 1
    assert len(ids) == 6
    assert len(set(ids)) == 6
    # 该脚本构造出的最优值为 2
    assert plan["extra_starts"] == 2
    # 第一步必须能从刀尖 2 接切
    assert plan["steps"][0]["start"] == 2
    assert plan["steps"][0]["start_required"] is False
    # 每个方向的收刀端与下一步起刀关系自洽
    for a, b in zip(plan["steps"], plan["steps"][1:]):
        if b["start_required"] is False:
            assert a["end"] == b["start"]


def test_miscut_demo_blocks_and_holds_records(client):
    r = client.get("/api/demo/miscut")  # GET 版也应可用
    assert r.status_code == 200
    body = r.json()
    plan = body["plan"]
    assert plan["blocked"] is True
    assert plan["toolpath_issued"] is False
    assert plan["steps"] == []
    blockers = plan["blocked_pieces"]
    assert any(b["piece_id"] == "A" and "L8" in b["missing_hole_lines"]
               for b in blockers)

    # 实切记录保留：4 条有效上报 + 事件
    state = client.get("/api/status").json()  # 别名
    assert state["cut_count"] == 4
    assert len(state["report_events"]) == 4
    assert any(b.get("piece_id") == "A" for b in state["latched_blocks"])

    # 再查一次刀路仍然停发
    again = client.get("/resume").json()  # 别名
    assert again["blocked"] is True
    assert again["steps"] == []


def test_reset_clears_progress(client):
    client.post("/api/demo/miscut")
    r = client.post("/api/reset", json={})
    assert r.status_code == 200
    state = client.get("/api/state").json()
    assert state["cut_count"] == 0
    assert state["latched_blocks"] == []
    plan = client.get("/api/plan").json()
    assert plan["blocked"] is False
    assert plan["status"] == "ok"
    assert plan["extra_starts"] == 3  # 全新演示稿最优 3 次起刀


def test_post_plan_stateless_with_reports(client):
    # 不依赖任何库内状态：直接给完整图稿 + reports
    payload = {
        "artwork": DEMO_ARTWORK,
        "reports": [
            {"line_id": "L8", "retract_end": 8},
            {"line_id": "L4", "retract_end": 1},
            {"line_id": "L1", "retract_end": 2},
            {"line_id": "L1", "retract_end": 1},  # 重报不改变推导刀尖
        ],
    }
    r = client.post("/api/plan", json=payload)
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["current_tip"] == 2
    assert p["extra_starts"] == 2
    assert p["persisted"] is False


def test_post_plan_blocked_inline(client):
    payload = {
        "artwork": DEMO_ARTWORK,
        "cut_lines": ["L1", "L2", "L3", "L4"],
        "current_tip": 1,
    }
    r = client.post("/optimize", json=payload)  # 别名
    assert r.status_code == 200
    p = r.json()
    assert p["blocked"] is True
    assert p["steps"] == []
    assert p["blocked_pieces"][0]["piece_id"] == "A"


def test_persistence_between_requests(client):
    # 两次独立 HTTP 请求之间靠 SQLite 文件保存进度
    client.post("/api/reports", json={"line_id": "L8", "retract_end": 8})
    s1 = client.get("/api/state").json()
    assert s1["cut_count"] == 1
    # 新建一个 TestClient（不触发 lifespan）模拟新连接，DB 文件相同
    c2 = TestClient(client.app)
    s2 = c2.get("/api/state").json()
    assert s2["cut_count"] == 1
    assert s2["current_tip"] == 8

    # 直接用全新 sqlite3 连接读文件，模拟进程重启后的恢复
    import sqlite3
    from app import db
    conn = sqlite3.connect(db._DB_PATH)
    n = conn.execute("SELECT COUNT(*) FROM line_cuts").fetchone()[0]
    tip = conn.execute("SELECT tip_key FROM tip_state").fetchone()[0]
    conn.close()
    assert n == 1 and tip == "8"


# --------------------------------------------------------------------------- #
# 图稿换版迁移
# --------------------------------------------------------------------------- #

def _new_artwork_b_endpoint_variant(lines=None, pieces=None):
    from app.seed import MIGRATION_ARTWORK_B
    import copy
    art = copy.deepcopy(MIGRATION_ARTWORK_B)
    if lines is not None:
        art["lines"] = lines
    if pieces is not None:
        art["pieces"] = pieces
    return art


def _seed_progress(client):
    """切过 L8(8)、L4(1)、L1(2)、L2(3)，刀尖停在 3。"""
    for line_id, end in [("L8", 8), ("L4", 1), ("L1", 2), ("L2", 3)]:
        assert client.post("/api/reports",
                           json={"line_id": line_id, "retract_end": end}).status_code == 200


def test_migration_success_carries_compatible_cuts(client):
    _seed_progress(client)
    art = _new_artwork_b_endpoint_variant()
    r = client.post("/api/artworks/migrate",
                    json={"request_id": "ECR-1", "artwork": art})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["applied"] is True and body["request_id"] == "ECR-1"
    assert body["carried_cut_count"] == 4
    assert {c["line_id"] for c in body["carried_cuts"]} == {"L8", "L4", "L1", "L2"}
    assert body["current_tip"] == 3
    assert body["plan"]["blocked"] is False
    # 新图稿已写入：L10 取代 L9
    cur = client.get("/api/artworks/current").json()
    line_ids = [ln["line_id"] for ln in cur["lines"]]
    assert "L10" in line_ids and "L9" not in line_ids
    # 进度按新稿保留
    state = client.get("/api/state").json()
    assert state["cut_count"] == 4
    assert state["current_tip"] == 3


def test_migration_rejects_missing_line_and_preserves_old(client):
    _seed_progress(client)
    before = client.get("/api/state").json()
    before_art = client.get("/api/artworks/current").json()

    lines = [ln for ln in _new_artwork_b_endpoint_variant()["lines"]
             if ln["id"] != "L2"]
    r = client.post("/api/artworks/migrate", json={
        "request_id": "ECR-BAD-1",
        "artwork": {"lines": lines, "pieces": [
            {"id": "A", "name": "甲件",
             "outer_lines": ["L1", "L3", "L4"], "hole_lines": ["L8"]},
            {"id": "B", "name": "乙件",
             "outer_lines": ["L5", "L6", "L7"], "hole_lines": ["L10"]},
        ]},
    })
    assert r.status_code == 409, r.text
    det = r.json()["details"]
    assert det["rejected"] is True and det["preserved_old_artwork"] is True
    assert "L2" in det["missing_lines"]

    # 旧稿与全部实切记录原样保留
    after = client.get("/api/state").json()
    after_art = client.get("/api/artworks/current").json()
    assert after["cut_count"] == before["cut_count"] == 4
    assert after["current_tip"] == before["current_tip"] == 3
    assert after_art["name"] == before_art["name"]
    assert "L9" in [ln["line_id"] for ln in after_art["lines"]]


def test_migration_rejects_endpoint_change(client):
    _seed_progress(client)
    lines = _new_artwork_b_endpoint_variant()["lines"]
    # 把已切线 L1 端点从 [1,2] 改为 [1,4]
    lines = [{"id": "L1", "endpoints": [1, 4]} if ln["id"] == "L1" else ln
             for ln in lines]
    r = client.post("/api/artworks/migrate", json={
        "request_id": "ECR-BAD-2",
        "artwork": {"lines": lines, "pieces": [
            {"id": "A", "name": "甲件",
             "outer_lines": ["L1", "L2", "L3", "L4"], "hole_lines": ["L8"]},
            {"id": "B", "name": "乙件",
             "outer_lines": ["L2", "L5", "L6", "L7"], "hole_lines": ["L10"]},
        ]},
    })
    assert r.status_code == 409, r.text
    det = r.json()["details"]
    assert "L1" in det["endpoint_changed_lines"]
    conflicts = [c for c in det["conflicts"] if c["line_id"] == "L1"]
    assert conflicts[0]["kind"] == "endpoint_changed"
    assert sorted(conflicts[0]["new_endpoints"]) == [1, 4]
    state = client.get("/api/state").json()
    assert state["cut_count"] == 4 and state["current_tip"] == 3


def test_migration_endpoint_order_swap_is_compatible(client):
    """端点顺序调换（1,2 -> 2,1）不算变化，记录应沿用。"""
    client.post("/api/reports", json={"line_id": "L1", "retract_end": 2})
    lines = [{"id": "L1", "endpoints": [2, 1]}]
    lines += [{"id": "X", "endpoints": [3, 4]}]
    r = client.post("/api/artworks/migrate", json={
        "request_id": "ECR-SWAP",
        "artwork": {"lines": lines,
                    "pieces": [{"id": "P", "outer_lines": ["L1", "X"]}]},
    })
    assert r.status_code == 200, r.text
    assert r.json()["carried_cut_count"] == 1
    assert r.json()["current_tip"] == 2


def test_migration_duplicate_request_is_idempotent(client):
    _seed_progress(client)
    art = _new_artwork_b_endpoint_variant()
    payload = {"request_id": "ECR-DUP", "artwork": art}
    r1 = client.post("/api/artworks/migrate", json=payload)
    assert r1.status_code == 200
    # 再提交一次（内容故意换成会冲突的稿，也应直接返回首次结果）
    payload2 = dict(payload)
    payload2["artwork"] = {"lines": [{"id": "Z", "endpoints": [90, 91]}],
                            "pieces": []}
    r2 = client.post("/api/artworks/migrate", json=payload2)
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["replayed"] is True and b2["duplicate_request"] is True
    assert b2["request_id"] == "ECR-DUP"
    assert b2["carried_cut_count"] == 4
    # 查询迁移记录：同一请求号只有一份
    rec = client.get("/api/migrations/ECR-DUP")
    assert rec.status_code == 200
    assert rec.json()["request_id"] == "ECR-DUP"
    # 当前图稿仍是首次迁移结果，没被第二次的冲突稿覆盖
    cur = client.get("/api/artworks/current").json()
    assert "L10" in [ln["line_id"] for ln in cur["lines"]]
    assert client.get("/api/state").json()["cut_count"] == 4


def test_migration_recomputes_blocked_state(client):
    # 先切完甲件外廓导致受阻
    client.post("/api/demo/miscut")
    before = client.get("/api/state").json()
    assert any(b["piece_id"] == "A" for b in before["latched_blocks"])

    # 换版：给甲件补一条已切镂空？此处仅验证受阻按新稿保留（L8 仍未切）
    art = _new_artwork_b_endpoint_variant()
    r = client.post("/api/artworks/migrate",
                    json={"request_id": "ECR-BLOCK", "artwork": art})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["blocked"] is True
    assert body["plan"]["steps"] == []
    assert any(b["piece_id"] == "A" for b in body["plan"]["blocked_pieces"])


def test_migration_requires_request_id(client):
    r = client.post("/api/artworks/migrate", json={"artwork": {
        "lines": [{"id": "A", "endpoints": [1, 2]}], "pieces": []}})
    assert r.status_code == 422
    assert "request_id" in r.json()["error"]


def test_migration_demo_endpoint(client):
    r = client.post("/api/demo/migration")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["migration_success"]["applied"] is True
    assert body["conflict_rejected"]["status"] == 409
    assert body["endpoint_conflict_rejected"]["status"] == 409
    assert body["duplicate_request_replay"]["replayed"] is True
    assert (body["state_before_conflict"]["cut_count"]
            == body["state_after_conflict"]["cut_count"] == 4)


def test_migration_unknown_request_id_404(client):
    assert client.get("/api/migrations/NOPE").status_code == 404


def test_migration_rejected_request_replay_is_stable(client):
    """被拒请求重复提交：仍返回 409，且回放首次拒绝结果，不重新计算。"""
    _seed_progress(client)
    lines = [ln for ln in _new_artwork_b_endpoint_variant()["lines"]
             if ln["id"] != "L2"]
    bad = {"request_id": "ECR-REJ", "artwork": {"lines": lines, "pieces": [
        {"id": "A", "name": "甲件",
         "outer_lines": ["L1", "L3", "L4"], "hole_lines": ["L8"]},
        {"id": "B", "name": "乙件",
         "outer_lines": ["L5", "L6", "L7"], "hole_lines": ["L10"]},
    ]}}
    r1 = client.post("/api/artworks/migrate", json=bad)
    assert r1.status_code == 409
    # 第二次用一个“已修好”的新稿，同样带同一请求号：必须原样回放拒绝
    fixed = {"request_id": "ECR-REJ",
             "artwork": _new_artwork_b_endpoint_variant()}
    r2 = client.post("/api/artworks/migrate", json=fixed)
    assert r2.status_code == 409
    det = r2.json()["details"]
    assert det["replayed"] is True and det["rejected"] is True
    assert "L2" in det["missing_lines"]
    # 图稿没被“已修好”的稿覆盖
    cur = client.get("/api/artworks/current").json()
    assert "L9" in [ln["line_id"] for ln in cur["lines"]]
    rec = client.get("/api/migrations/ECR-REJ").json()
    assert rec["record_status"] == "rejected"


def test_migration_concurrent_same_request_id_single_record(client):
    """并发/连续重复提交同一请求号：只应产生一份迁移记录。"""
    import threading
    _seed_progress(client)
    art = _new_artwork_b_endpoint_variant()
    payload = {"request_id": "ECR-RACE", "artwork": art}
    results = []

    def fire():
        results.append(client.post("/api/artworks/migrate", json=payload))

    threads = [threading.Thread(target=fire) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert all(r.status_code == 200 for r in results)
    assert sum(1 for r in results if not r.json()["replayed"]) == 1
    assert sum(1 for r in results if r.json()["replayed"]) == 4

    # 直接数迁移表：该请求号恰好一行
    import sqlite3
    from app import db
    conn = sqlite3.connect(db._DB_PATH)
    n = conn.execute(
        "SELECT COUNT(*) FROM migrations WHERE request_id='ECR-RACE'"
    ).fetchone()[0]
    conn.close()
    assert n == 1
    # 实切记录没有被重复插入
    state = client.get("/api/state").json()
    assert state["cut_count"] == 4


def test_demo_reset_restores_seed_after_migration(client):
    client.post("/api/demo/migration")          # 默认稿被换成“换版 B”
    assert "L10" in [ln["line_id"]
                     for ln in client.get("/api/artworks/current").json()["lines"]]
    r = client.post("/api/demo/reset")
    assert r.status_code == 200
    cur = client.get("/api/artworks/current").json()
    ids = [ln["line_id"] for ln in cur["lines"]]
    assert ids == ["L1", "L2", "L3", "L4", "L5", "L6", "L7", "L8", "L9"]
    assert client.get("/api/state").json()["cut_count"] == 0
