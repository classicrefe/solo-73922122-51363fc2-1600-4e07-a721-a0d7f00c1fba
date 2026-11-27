"""图稿领域模型与宽容解析。

内部一律用字符串 key 关联（线号 / 端点编号都可能是整数或字符串），
输出时通过 ``Line.id`` / 顶点原始值尽量还原调用方上传的标量类型。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

MAX_LINES = 14


class ArtworkError(ValueError):
    """图稿不合法。``details`` 可携带结构化错误明细。"""

    def __init__(self, message: str, details: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or []


# --------------------------------------------------------------------------- #
# 取值辅助
# --------------------------------------------------------------------------- #

def first_key(d: dict[str, Any], keys: Iterable[str], default: Any = None) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def scalar_key(v: Any) -> str:
    """把线号 / 端点编号转成稳定字符串 key。

    ``1`` 与 ``"1"`` 视为同一个编号（端点编号在图上本来就是同一个点）。
    """
    if isinstance(v, bool):  # bool 是 int 子类，先挡掉
        return str(v)
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def canonical_scalar(v: Any) -> Any:
    """规整 JSON 标量：``1.0`` → ``1``，其余原样。"""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


# --------------------------------------------------------------------------- #
# 领域对象
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Line:
    key: str
    id: Any
    u_key: str
    v_key: str
    u: Any
    v: Any

    def endpoints(self) -> tuple[Any, Any]:
        return self.u, self.v

    def other_end_key(self, end_key: str) -> str:
        if end_key == self.u_key:
            return self.v_key
        if end_key == self.v_key:
            return self.u_key
        raise ArtworkError(f"收刀端 {end_key!r} 不是刀线 {self.id!r} 的端点")


@dataclass
class Piece:
    key: str
    id: Any
    name: str
    outer_keys: list[str] = field(default_factory=list)
    hole_keys: list[str] = field(default_factory=list)


@dataclass
class Artwork:
    id: str
    name: str
    lines: list[Line]
    pieces: list[Piece]
    vertex_value: dict[str, Any]
    raw: dict[str, Any] = field(default_factory=dict)

    # -- 索引 --
    @property
    def line_by_key(self) -> dict[str, Line]:
        return {ln.key: ln for ln in self.lines}

    def resolve_line_key(self, line_id: Any) -> str | None:
        key = scalar_key(line_id)
        return key if key in self.line_by_key else None

    def resolve_endpoint_key(self, ep: Any) -> str | None:
        key = scalar_key(ep)
        return key if key in self.vertex_value else None

    def endpoint_value(self, key: str | None) -> Any:
        if key is None:
            return None
        return self.vertex_value.get(key, key)

    def shared_line_keys(self) -> list[str]:
        """被 ≥2 件纸样同时列为外廓的刀线（共边）。"""
        count: dict[str, int] = {}
        for p in self.pieces:
            for k in set(p.outer_keys):
                count[k] = count.get(k, 0) + 1
        return sorted(k for k, c in count.items() if c >= 2)

    def to_summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "line_count": len(self.lines),
            "piece_count": len(self.pieces),
            "max_lines": MAX_LINES,
            "shared_lines": [self.line_by_key[k].id for k in self.shared_line_keys()],
            "lines": [
                {"line_id": ln.id, "endpoints": [ln.u, ln.v]} for ln in self.lines
            ],
            "pieces": [
                {
                    "piece_id": p.id,
                    "name": p.name,
                    "outer_lines": [self.line_by_key[k].id for k in p.outer_keys],
                    "hole_lines": [self.line_by_key[k].id for k in p.hole_keys],
                }
                for p in self.pieces
            ],
        }


# --------------------------------------------------------------------------- #
# 宽容解析
# --------------------------------------------------------------------------- #

_ART_WRAPPER_KEYS = ("artwork", "graph", "design", "spec", "图稿", "data", "payload")
_LINE_LIST_KEYS = (
    "lines", "knife_lines", "blade_lines", "cuts", "cut_lines",
    "edges", "edge_list", "刀线", "刀线列表",
)
_PIECE_LIST_KEYS = (
    "pieces", "patterns", "parts", "paper_pieces", "items",
    "件", "纸样", "纸件",
)
_LINE_ID_KEYS = ("id", "line_id", "line_no", "no", "number", "线号", "编号")
_EP_LIST_KEYS = (
    "endpoints", "ends", "points", "endpoint", "eps", "vertices",
    "vertex_ids", "point_ids", "端点", "端点编号",
)
_EP_A_KEYS = (
    "a", "u", "p1", "ep1", "endpoint_a", "from", "start",
    "端点1", "起点", "端点一",
)
_EP_B_KEYS = (
    "b", "v", "p2", "ep2", "endpoint_b", "to", "end",
    "端点2", "终点", "端点二",
)
_PIECE_ID_KEYS = ("id", "piece_id", "piece_no", "no", "件号", "编号")
_PIECE_NAME_KEYS = ("name", "title", "label", "名称", "件名")
_OUTER_KEYS = (
    "outer_lines", "outer", "outline", "outlines", "outer_edges",
    "outer_cuts", "outline_lines", "contour_lines", "contour",
    "外廓线", "外廓", "轮廓线",
)
_HOLE_KEYS = (
    "hole_lines", "holes", "hole", "hollow_lines", "hollows", "hollow",
    "inner_lines", "inner_cuts", "cutout_lines", "cutouts", "cutout",
    "inner", "inner_edges",
    "镂空线", "镂空", "挖孔线",
)


def _looks_like_line_defs(v: Any) -> bool:
    """判断一个字段值是否像“刀线定义列表”，而不是线号列表。

    - ``{"L1": [1,2]}`` 字典映射：像；
    - 元素是 dict / list 的列表：像；
    - 纯标量 id 列表（如 ``["L1","L2"]`` 实切线）：不像。
    """
    if isinstance(v, dict):
        return True
    if isinstance(v, list):
        if not v:
            return True
        return isinstance(v[0], (dict, list))
    return False


def detect_artwork_dict(body: Any) -> dict[str, Any] | None:
    """从任意请求体中找出真正的图稿 dict；找不到返回 None。

    允许 ``{"artwork": {...}, "reports": [...]}`` 这类包装，也避免把
    进度字段 ``cut_lines: ["L1", ...]`` 误判成刀线定义。
    """
    if not isinstance(body, dict):
        return None
    for k in ("lines", "knife_lines", "blade_lines", "刀线", "刀线列表"):
        if k in body:
            return body
    for k in _LINE_LIST_KEYS:
        if k in body and _looks_like_line_defs(body[k]):
            return body
    for w in _ART_WRAPPER_KEYS:
        inner = body.get(w)
        if isinstance(inner, dict):
            found = detect_artwork_dict(inner)
            if found is not None:
                return found
    return None


def unwrap_body(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ArtworkError("请求体必须是 JSON 对象")
    found = detect_artwork_dict(body)
    return found if found is not None else body


def _as_list(v: Any) -> list[Any]:
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return list(v)
    return [v]


def _normalize_line_entries(raw_lines: Any) -> list[dict[str, Any]]:
    """支持 list[dict] / list[[a,b]] / dict[id -> [a,b]] 等形态。"""
    out: list[dict[str, Any]] = []
    if isinstance(raw_lines, dict):
        for lid, val in raw_lines.items():
            d: dict[str, Any] = {"id": lid}
            if isinstance(val, dict):
                d.update(val)
            elif isinstance(val, (list, tuple)) and len(val) >= 2:
                d["endpoints"] = list(val)
            else:
                raise ArtworkError(f"刀线 {lid!r} 的定义无法识别: {val!r}")
            out.append(d)
        return out
    if not isinstance(raw_lines, list):
        raise ArtworkError("lines 必须是列表（或线号到端点的映射）")
    for idx, item in enumerate(raw_lines, start=1):
        if isinstance(item, (list, tuple)):
            if len(item) < 2:
                raise ArtworkError(f"第 {idx} 条刀线至少需要两个端点: {item!r}")
            out.append({"id": idx, "endpoints": [item[0], item[1]]})
        elif isinstance(item, dict):
            d = dict(item)
            if first_key(d, _LINE_ID_KEYS) is None:
                d["id"] = idx
            out.append(d)
        elif isinstance(item, (str, int)):
            # 只有线号没有端点，无意义
            raise ArtworkError(f"第 {idx} 条刀线缺少端点定义")
        else:
            raise ArtworkError(f"第 {idx} 条刀线定义无法识别: {item!r}")
    return out


def parse_artwork(body: Any, artwork_id: str | None = None) -> Artwork:
    raw = unwrap_body(body)

    aid = artwork_id or first_key(raw, ("id", "artwork_id", "图稿编号"), "default")
    aid = str(aid)
    name = first_key(raw, ("name", "title", "图稿名称"), "未命名图稿")

    raw_lines = first_key(raw, _LINE_LIST_KEYS)
    if raw_lines is None:
        raise ArtworkError("图稿缺少 lines / knife_lines / 刀线 字段")
    line_dicts = _normalize_line_entries(raw_lines)

    if len(line_dicts) == 0:
        raise ArtworkError("图稿至少需要 1 条刀线")
    if len(line_dicts) > MAX_LINES:
        raise ArtworkError(
            f"图稿最多 {MAX_LINES} 条刀线，当前提交了 {len(line_dicts)} 条",
            [{"line_count": len(line_dicts), "max_lines": MAX_LINES}],
        )

    vertex_value: dict[str, Any] = {}

    def remember(v: Any) -> str:
        cv = canonical_scalar(v)
        k = scalar_key(cv)
        # 第一次见到的标量类型作为规范输出
        vertex_value.setdefault(k, cv)
        return k

    lines: list[Line] = []
    seen_line_keys: set[str] = set()
    for idx, d in enumerate(line_dicts, start=1):
        lid = first_key(d, _LINE_ID_KEYS, idx)
        lk = scalar_key(lid)
        if lk in seen_line_keys:
            raise ArtworkError(f"刀线编号重复: {lid!r}")
        seen_line_keys.add(lk)

        eps = first_key(d, _EP_LIST_KEYS)
        a = b = None
        if isinstance(eps, dict):
            a = first_key(eps, _EP_A_KEYS)
            b = first_key(eps, _EP_B_KEYS)
        elif isinstance(eps, (list, tuple)) and len(eps) >= 2:
            a, b = eps[0], eps[1]
        if a is None:
            a = first_key(d, _EP_A_KEYS)
        if b is None:
            b = first_key(d, _EP_B_KEYS)
        if a is None or b is None:
            raise ArtworkError(
                f"刀线 {lid!r} 必须给出两个端点编号 endpoints=[a,b]"
            )
        uk = remember(a)
        vk = remember(b)
        lines.append(
            Line(
                key=lk,
                id=canonical_scalar(lid) if not isinstance(lid, str) else lid,
                u_key=uk,
                v_key=vk,
                u=vertex_value[uk],
                v=vertex_value[vk],
            )
        )

    art = Artwork(
        id=aid,
        name=str(name),
        lines=lines,
        pieces=[],
        vertex_value=vertex_value,
        raw=raw if isinstance(raw, dict) else {},
    )

    # -- 纸样 --
    raw_pieces = first_key(raw, _PIECE_LIST_KEYS, [])
    if isinstance(raw_pieces, dict):
        norm_pieces: list[Any] = []
        for pid, pval in raw_pieces.items():
            if isinstance(pval, dict):
                pd = dict(pval)
                pd.setdefault("id", pid)
                norm_pieces.append(pd)
            else:
                norm_pieces.append({"id": pid, "outer_lines": pval})
        raw_pieces = norm_pieces
    if not isinstance(raw_pieces, list):
        raise ArtworkError("pieces 必须是列表")

    errors: list[dict[str, Any]] = []
    for pidx, pitem in enumerate(raw_pieces, start=1):
        if not isinstance(pitem, dict):
            errors.append({"piece_index": pidx, "error": "纸样定义必须是对象"})
            continue
        pid = first_key(pitem, _PIECE_ID_KEYS, f"P{pidx}")
        pkey = scalar_key(pid)
        pname = first_key(pitem, _PIECE_NAME_KEYS, f"纸样{pidx}")

        outer_raw = first_key(pitem, _OUTER_KEYS, [])
        hole_raw = first_key(pitem, _HOLE_KEYS, [])
        outer_keys: list[str] = []
        hole_keys: list[str] = []
        for lid in _as_list(outer_raw):
            lk = art.resolve_line_key(lid) if lid is not None else None
            if lk is None:
                errors.append({"piece": pid, "unknown_outer_line": lid})
            elif lk not in outer_keys:
                outer_keys.append(lk)
        for lid in _as_list(hole_raw):
            lk = art.resolve_line_key(lid) if lid is not None else None
            if lk is None:
                errors.append({"piece": pid, "unknown_hole_line": lid})
            elif lk not in hole_keys:
                hole_keys.append(lk)
        pieces = Piece(
            key=pkey,
            id=canonical_scalar(pid) if not isinstance(pid, str) else pid,
            name=str(pname),
            outer_keys=outer_keys,
            hole_keys=hole_keys,
        )
        art.pieces.append(pieces)

    if errors:
        raise ArtworkError(
            f"图稿引用了不存在的刀线编号（共 {len(errors)} 处）", errors
        )

    return art
