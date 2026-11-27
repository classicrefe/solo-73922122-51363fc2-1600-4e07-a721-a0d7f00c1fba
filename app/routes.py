"""HTTP 路由。规范路径以 ``/api/...`` 为主，同时注册一批常见别名。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query
from fastapi.responses import JSONResponse

from . import service
from .artwork import ArtworkError
from .seed import (
    DEFAULT_ARTWORK_ID,
    run_miscut_demo,
    run_shared_edge_demo,
)

router = APIRouter()


# --------------------------------------------------------------------------- #
# 异常 -> HTTP
# --------------------------------------------------------------------------- #

def _error(status: int, message: str, details: Any = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"ok": False, "error": message, "detail": message, "details": details or []},
    )


# --------------------------------------------------------------------------- #
# 图稿
# --------------------------------------------------------------------------- #

_ARTWORK_EXAMPLE = {
    "id": "demo",
    "name": "两件共边示例",
    "lines": [
        {"id": "L1", "endpoints": [1, 2]},
        {"id": "L2", "endpoints": [2, 3]},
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
         "outer_lines": ["L1", "L2", "L3", "L4"], "hole_lines": ["L8"]},
        {"id": "B", "name": "乙件",
         "outer_lines": ["L2", "L5", "L6", "L7"], "hole_lines": ["L9"]},
    ],
}


@router.post("/api/artworks", tags=["图稿"], summary="提交/替换图稿（最多 14 条刀线）")
def create_artwork(
    payload: dict[str, Any] = Body(
        ...,
        openapi_examples={
            "default": {
                "summary": "双件共边 + 镂空（9 条线）",
                "value": _ARTWORK_EXAMPLE,
            },
            "minimal": {
                "summary": "最小示例：一件四边形",
                "value": {
                    "lines": [
                        {"id": 1, "endpoints": [1, 2]},
                        {"id": 2, "endpoints": [2, 3]},
                        {"id": 3, "endpoints": [3, 4]},
                        {"id": 4, "endpoints": [4, 1]},
                        {"id": 5, "endpoints": [5, 6]},
                    ],
                    "pieces": [
                        {"id": "P1", "outer_lines": [1, 2, 3, 4], "hole_lines": [5]}
                    ],
                },
            },
        },
    )
):
    try:
        art = service.create_artwork(payload)
    except ArtworkError as e:
        return _error(422, e.message, e.details)
    return {"ok": True, "artwork": art.to_summary()}


@router.put("/api/artworks/{artwork_id}", tags=["图稿"], summary="按指定 ID 提交/替换图稿")
@router.post("/api/artworks/{artwork_id}", tags=["图稿"], include_in_schema=False)
def put_artwork(artwork_id: str, payload: dict[str, Any] = Body(...)):
    try:
        art = service.create_artwork(payload, artwork_id=artwork_id)
    except ArtworkError as e:
        return _error(422, e.message, e.details)
    return {"ok": True, "artwork": art.to_summary()}


@router.get("/api/artworks", tags=["图稿"], summary="列出图稿")
def list_artworks():
    return {"artworks": service.list_artworks(),
            "current": service.db.get_current_artwork_id()}


@router.get("/api/artworks/current", tags=["图稿"], summary="当前图稿详情")
def current_artwork():
    try:
        art = service.load_artwork()
    except service.NotFound as e:
        return _error(404, str(e))
    return art.to_summary()


@router.get("/api/artworks/{artwork_id}", tags=["图稿"], summary="按 ID 获取图稿详情")
def get_artwork(artwork_id: str):
    try:
        art = service.load_artwork(artwork_id)
    except service.NotFound as e:
        return _error(404, str(e))
    except ArtworkError as e:
        return _error(422, e.message, e.details)
    return art.to_summary()


# --------------------------------------------------------------------------- #
# 上报实切
# --------------------------------------------------------------------------- #

_REPORT_EXAMPLES = {
    "normal": {
        "summary": "正常上报：L1 切完，收刀端为 2",
        "value": {"line_id": "L1", "retract_end": 2},
    },
    "continue-chain": {
        "summary": "接切上报：L2 从 2 切到 3，收刀端为 3",
        "value": {"line_id": "L2", "retract_end": 3},
    },
    "duplicate": {
        "summary": "同线重报：即使收刀端写成另一端，刀尖位置也不变",
        "value": {"line_id": "L1", "retract_end": 1},
    },
    "miscut_last": {
        "summary": "误切末刀：未切镂空就切完外廓 L4（收刀端 1），将触发受阻",
        "value": {"line_id": "L4", "retract_end": 1},
    },
}


@router.post("/api/reports", tags=["实切进度"], summary="上报一条已切刀线（线号 + 收刀端，同线重报刀尖不变）")
def create_report(
    payload: dict[str, Any] = Body(..., openapi_examples=_REPORT_EXAMPLES)
):
    try:
        return service.report_cut(payload)
    except ArtworkError as e:
        return _error(422, e.message, e.details)
    except service.NotFound as e:
        return _error(404, str(e))


# --------------------------------------------------------------------------- #
# 续切规划
# --------------------------------------------------------------------------- #

@router.get("/api/plan", tags=["续切刀路"], summary="查询额外起刀次数最少的续切顺序与刀线方向")
def get_plan(
    artwork_id: str | None = Query(default=None),
    tip: str | int | None = Query(default=None, description="可选：覆盖当前刀尖端点编号"),
):
    try:
        return service.stored_plan(artwork_id, tip_override=tip)
    except service.NotFound as e:
        return _error(404, str(e))
    except ArtworkError as e:
        return _error(422, e.message, e.details)


@router.post("/api/plan", tags=["续切刀路"],
             summary="查询续切方案；请求体为空时读 SQLite 实切进度，带图稿/进度时直接试算")
def post_plan(payload: dict[str, Any] | None = Body(default=None)):
    try:
        return service.transient_plan(payload or {})
    except ArtworkError as e:
        return _error(422, e.message, e.details)
    except service.NotFound as e:
        return _error(404, str(e))


# --------------------------------------------------------------------------- #
# 状态 / 重置
# --------------------------------------------------------------------------- #

@router.get("/api/state", tags=["实切进度"], summary="查看实切进度、刀尖、纸样状态与受阻记录")
def get_state(artwork_id: str | None = Query(default=None)):
    try:
        return service.state_view(artwork_id)
    except service.NotFound as e:
        return _error(404, str(e))


@router.post("/api/reset", tags=["实切进度"], summary="清空某张图稿（默认当前稿）的实切进度与闭锁")
def reset_state(payload: dict[str, Any] | None = Body(default=None)):
    payload = payload or {}
    aid = payload.get("artwork_id") or payload.get("artwork")
    try:
        return service.reset(str(aid) if aid is not None else None)
    except service.NotFound as e:
        return _error(404, str(e))


# --------------------------------------------------------------------------- #
# /docs 一键演示
# --------------------------------------------------------------------------- #

@router.post("/api/demo/shared-edge", tags=["演示场景"],
             summary="演示一：共边续切 + 同线重报（自动重置默认演示稿并造数）")
def demo_shared_edge_post():
    return run_shared_edge_demo()


@router.get("/api/demo/shared-edge", tags=["演示场景"],
            summary="演示一（GET 版，浏览器/curl 可直接打开）")
def demo_shared_edge_get():
    return run_shared_edge_demo()


@router.post("/api/demo/miscut", tags=["演示场景"],
             summary="演示二：误切——镂空未切就切完外廓，纸样脱落受阻、停发刀路")
def demo_miscut_post():
    return run_miscut_demo()


@router.get("/api/demo/miscut", tags=["演示场景"],
            summary="演示二（GET 版）")
def demo_miscut_get():
    return run_miscut_demo()


@router.post("/api/demo/reset", tags=["演示场景"], summary="把默认演示稿恢复到全新未切状态")
def demo_reset():
    return service.reset(DEFAULT_ARTWORK_ID)


# --------------------------------------------------------------------------- #
# 常见路径别名（无独立 schema，避免 /docs 重复）
# --------------------------------------------------------------------------- #

_POST_ALIASES = {
    create_artwork: [
        "/artwork", "/artworks", "/api/artwork",
        "/api/graph", "/graph", "/api/design", "/design",
        "/api/artwork/upload", "/api/upload-artwork",
    ],
    put_artwork: [],  # 路径带参数，不另注册
    create_report: [
        "/report", "/reports", "/api/report",
        "/cut", "/cuts", "/api/cut", "/api/cuts",
        "/api/cutting/report", "/api/line-cut",
        "/api/report-cut", "/report-cut", "/api/operator/report",
        "/api/cut-complete", "/api/complete-line",
    ],
    post_plan: [
        "/plan", "/resume", "/api/resume",
        "/next", "/api/next", "/next-cut", "/api/next-cut",
        "/sequence", "/api/sequence", "/optimize", "/api/optimize",
        "/api/continue", "/continue",
        "/api/resume-cut", "/resume-cut", "/api/resume_cutting",
        "/api/toolpath", "/toolpath", "/api/knife-path",
        "/api/cutting/plan", "/api/cutting/resume",
    ],
    reset_state: [
        "/reset", "/api/progress/reset", "/api/state/reset",
        "/api/reset-progress",
    ],
}

_GET_ALIASES = {
    list_artworks: ["/artwork", "/artworks"],
    current_artwork: ["/artwork/current", "/api/artwork/current",
                      "/artworks/current", "/api/artworks/current"],
    get_plan: [
        "/plan", "/resume", "/api/resume",
        "/next", "/api/next", "/next-cut", "/api/next-cut",
        "/sequence", "/api/sequence", "/optimize", "/api/optimize",
        "/api/continue", "/continue",
        "/api/resume-cut", "/resume-cut",
        "/api/toolpath", "/toolpath", "/api/knife-path",
        "/api/cutting/plan", "/api/cutting/resume",
    ],
    get_state: ["/state", "/status", "/api/status",
                "/progress", "/api/progress", "/api/cutting/progress"],
}

for _fn, _paths in _POST_ALIASES.items():
    for _p in _paths:
        router.add_api_route(
            _p, _fn, methods=["POST"], include_in_schema=False,
            summary=f"alias POST {_p}",
        )

for _fn, _paths in _GET_ALIASES.items():
    for _p in _paths:
        router.add_api_route(
            _p, _fn, methods=["GET"], include_in_schema=False,
            summary=f"alias GET {_p}",
        )

# 同一批规划别名也支持 POST 空体以外的 GET 已在上面；DELETE 风格重置
router.add_api_route(
    "/api/reports", reset_state, methods=["DELETE"],
    include_in_schema=False, summary="alias DELETE /api/reports",
)
router.add_api_route(
    "/reports", reset_state, methods=["DELETE"],
    include_in_schema=False,
)
router.add_api_route(
    "/api/state", reset_state, methods=["DELETE"],
    include_in_schema=False,
)
