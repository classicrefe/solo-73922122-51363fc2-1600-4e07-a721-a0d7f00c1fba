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
