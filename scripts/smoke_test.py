#!/usr/bin/env python3
"""交付实测脚本：对运行中的服务打关键请求并断言。

用法：
    python3 scripts/smoke_test.py                 # 默认 http://127.0.0.1:8000
    BASE_URL=http://127.0.0.1:8011 python3 scripts/smoke_test.py

只依赖标准库。退出码 0 表示全部关键断言通过。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
PASS = 0


def call(method: str, path: str, body=None, allow_fail: bool = False):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if allow_fail:
            return e.code, json.loads(e.read().decode("utf-8"))
        raise


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS
    if not cond:
        print(f"  ✗ {name} {extra}")
        sys.exit(1)
    PASS += 1
    print(f"  ✓ {name}")


def main() -> None:
    print(f"[smoke] target = {BASE}")

    s, h = call("GET", "/health")
    check("GET /health 200 ok", s == 200 and h["status"] == "ok")

    s, d = call("GET", "/api/artworks/current")
    check("内置演示稿 9 条刀线", s == 200 and d["line_count"] == 9)
    check("识别共边 L2", "L2" in d["shared_lines"], str(d["shared_lines"]))

    # ---- 共边续切 ----
    s, d = call("POST", "/api/demo/shared-edge")
    check("共边演示脚本 200", s == 200)
    p = d["plan"]
    ids = [x["line_id"] for x in p["steps"]]
    check("共边 L2 只出现一次", ids.count("L2") == 1, str(ids))
    check("6 条未切线全部排入", len(ids) == 6 and len(set(ids)) == 6, str(ids))
    check("最优额外起刀 = 2", p["extra_starts"] == 2, str(p["extra_starts"]))
    check("首步从刀尖 2 接切",
          p["steps"][0]["start"] == 2 and p["steps"][0]["start_required"] is False)
    # 重报记录
    dup = [x for x in d["operator_log"] if x["duplicate"]]
    check("包含一次同线重报且刀尖仍为 2",
          len(dup) == 1 and dup[0]["current_tip"] == 2)

    # ---- 手工重放：重报刀尖不变 ----
    call("POST", "/api/reset", {})
    call("POST", "/api/reports", {"line_id": "L1", "retract_end": 2})
    s, r = call("POST", "/api/reports", {"line_id": "L1", "retract_end": 1})
    check("同线重报 duplicate=true", r["duplicate"] is True)
    check("重报后刀尖不变 (=2)", r["current_tip"] == 2, str(r["current_tip"]))

    # ---- 误切受阻 ----
    s, d = call("POST", "/api/demo/miscut")
    p = d["plan"]
    check("误切后 blocked=true", p["blocked"] is True)
    check("指出受阻纸样 A（甲件）",
          any(b["piece_id"] == "A" for b in p["blocked_pieces"]))
    check("缺失镂空为 L8",
          "L8" in (p["blocked_pieces"][0].get("missing_hole_lines") or []))
    check("停发刀路 steps=[]", p["steps"] == [] and p["toolpath_issued"] is False)
    s, st = call("GET", "/api/state")
    check("4 条实切记录保留", st["cut_count"] == 4 and len(st["report_events"]) == 4)
    s, p2 = call("GET", "/api/plan")
    check("再次查询仍受阻且无刀路", p2["blocked"] is True and p2["steps"] == [])

    # ---- 图稿换版迁移 ----
    from_mig = call("POST", "/api/demo/migration")
    s, d = from_mig
    check("换版演示脚本 200", s == 200)
    ok = d["migration_success"]
    check("成功换版沿用 4 条实切记录", ok["applied"] is True and ok["carried_cut_count"] == 4)
    check("换版后刀尖仍为 3", ok["current_tip"] == 3)
    check("冲突换版被拒（缺线 L2）",
          d["conflict_rejected"]["status"] == 409
          and "L2" in d["conflict_rejected"]["details"]["missing_lines"])
    check("冲突前后实切记录不变",
          d["state_before_conflict"]["cut_count"] == d["state_after_conflict"]["cut_count"] == 4)
    check("同请求号重复提交幂等", d["duplicate_request_replay"]["replayed"] is True)
    check("端点变化冲突被拒",
          d["endpoint_conflict_rejected"]["status"] == 409
          and "L1" in d["endpoint_conflict_rejected"]["details"]["endpoint_changed_lines"])

    # 手写一次换版：缺线应整次拒绝，旧稿仍为 9 条线
    call("POST", "/api/demo/shared-edge")  # 该脚本会先把默认稿恢复成出厂 9 条线
    call("POST", "/api/reset", {})
    call("POST", "/api/reports", {"line_id": "L2", "retract_end": 3})
    bad = {
        "request_id": "SMOKE-BAD-1",
        "artwork": {
            # 出厂稿 9 条线中删掉已切的 L2
            "lines": [
                {"id": "L1", "endpoints": [1, 2]},
                {"id": "L3", "endpoints": [3, 4]},
                {"id": "L4", "endpoints": [4, 1]},
                {"id": "L5", "endpoints": [2, 5]},
                {"id": "L6", "endpoints": [5, 6]},
                {"id": "L7", "endpoints": [6, 3]},
                {"id": "L8", "endpoints": [7, 8]},
                {"id": "L9", "endpoints": [9, 10]},
            ],
            "pieces": [
                {"id": "A", "name": "甲件",
                 "outer_lines": ["L1", "L3", "L4"], "hole_lines": ["L8"]},
                {"id": "B", "name": "乙件",
                 "outer_lines": ["L5", "L6", "L7"], "hole_lines": ["L9"]},
            ],
        },
    }
    s, e = call("POST", "/api/artworks/migrate", bad, allow_fail=True)
    check("手写缺线换版 409", s == 409)
    check("拒绝结果指出缺线 L2",
          "L2" in e["details"]["missing_lines"], str(e.get("details")))
    s, cur = call("GET", "/api/artworks/current")
    check("旧图稿保留（仍为 9 条线）", cur["line_count"] == 9)
    s, st = call("GET", "/api/state")
    check("冲突后实切记录保留", st["cut_count"] == 1)

    # 同请求号再次提交：回放首次拒绝结果
    s, e2 = call("POST", "/api/artworks/migrate", bad, allow_fail=True)
    check("缺线请求重复提交仍 409 且回放", s == 409 and e2["details"]["replayed"] is True)

    # ---- 14 条上限 ----
    body = {"lines": [{"id": i, "endpoints": [2 * i - 1, 2 * i]} for i in range(1, 16)]}
    s, e = call("POST", "/api/artworks", body, allow_fail=True)
    check("15 条刀线被拒 (422)", s == 422 and "14" in e["error"])

    # ---- 无状态直算 ----
    s, p = call("POST", "/api/plan", {
        "lines": [
            {"id": "a", "endpoints": [1, 2]},
            {"id": "b", "endpoints": [2, 3]},
        ],
        "current_tip": 1,
    })
    check("POST /api/plan 直算相连两线 0 起刀",
          s == 200 and p["extra_starts"] == 0, str(p.get("extra_starts")))

    # 还原到干净演示态
    call("POST", "/api/reset", {})
    print(f"\n[smoke] ALL {PASS} CHECKS PASSED")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"\n[smoke] FAILED: {exc!r}", file=sys.stderr)
        sys.exit(1)
