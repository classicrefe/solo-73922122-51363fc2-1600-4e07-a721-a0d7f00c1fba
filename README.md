# 纸雕工坊 · 共边续切 API

一张纸上切多件纸样，相邻两件的**共边只切一次**。本服务用 FastAPI + SQLite
管理实切进度，并给出**额外起刀次数最少**的续切顺序与每条刀线的方向；
当某件纸样因误切（外廓先于镂空切完）而脱落时，保留实切记录、指出受阻纸样并停发刀路。

另支持**图稿换版迁移**：操作员提交新图稿与换版请求号，系统只沿用“线号仍存在
且两端点未变”的实切记录；发现缺线或端点变化时整次拒绝并保留旧稿；成功后
新图稿、实切记录与刀尖一起落库，受阻状态与续切方案按新图稿重算；同一请求号
重复提交只返回首次结果，不产生第二份迁移记录。

- 交互式文档 / 在线试发请求：`http://localhost:8000/docs`
- 可视化演示页：`http://localhost:8000/demo`
- 健康检查：`GET /health`
---

## 1. Docker Compose 启动

```bash
docker compose up --build
# 或旧版：docker-compose up --build
```

启动后：

| 入口 | 地址 |
| --- | --- |
| Swagger UI（演示 / 试请求） | http://localhost:8000/docs |
| 可视化演示页 | http://localhost:8000/demo |
| 健康检查 | http://localhost:8000/health |
| OpenAPI Schema | http://localhost:8000/openapi.json |

SQLite 数据库放在命名卷 `papercut-data` 的 `/data/cutting.db`，容器重启实切进度不丢。

停止并清掉演示数据卷：

```bash
docker compose down          # 保留数据
docker compose down -v       # 删除 SQLite 卷，恢复全新演示稿
```

### 本地裸跑（不用 Docker）

```bash
python3 -m pip install -r requirements.txt
DB_PATH=./data/cutting.db python3 -m uvicorn app.main:app --reload --port 8000
```

跑测试与实测脚本：

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m pytest
python3 scripts/smoke_test.py                 # 默认打 http://127.0.0.1:8000
BASE_URL=http://127.0.0.1:8013 python3 scripts/smoke_test.py
```

---

## 2. 在 /docs 演示三个关键场景

服务首次启动会自动写入内置演示图稿（9 条刀线 ≤ 14，甲乙两件共用刀线 `L2`）：

```
        1 ──L1── 2 ──L5── 5
        │        │        │
       L4       L2 共边   L6
        │        │        │
        4 ──L3── 3 ──L7── 6
```

- 甲件 `A`：外廓 `L1 L2 L3 L4`，镂空 `L8`（端点 7–8）
- 乙件 `B`：外廓 `L2 L5 L6 L7`，镂空 `L9`（端点 9–10）
- `L2(2-3)` 是共边，全局只有一条刀线，只切一次。

### 场景一：共边续切（含同线重报）

在 `/docs` 的 **演示场景** 分组调用：

- `POST /api/demo/shared-edge`（或浏览器直接开 `GET /api/demo/shared-edge`）

脚本会自动：重置 → 上报 `L8 收刀端8`（先切甲镂空）→ `L4 收刀端1` →
`L1 收刀端2`（刀尖停在 2）→ **重报 `L1 收刀端1`**。

可观察到：

- 重报响应 `"duplicate": true`、`"endpoint_conflict": true`，但
  `"current_tip": 2` —— **同线重报刀尖位置不变**；
- `plan.extra_starts = 2`，`L2` 在续切顺序中只出现 1 次；
- 第一步 `L2: 2 → 3` 与刀尖重合，`start_required=false`（接切，不计起刀）。

也可在 `POST /api/reports` 的 **Request body examples** 下拉里选
「正常上报 / 接切上报 / 同线重报」亲手重放，然后调 `GET /api/plan`。

### 场景二：误切 → 脱落受阻、停发刀路

调用 `POST /api/demo/miscut`（或 `GET /api/demo/miscut`）。

脚本不切镂空 `L8`，直接沿 `1→2→3→4→1` 连续切完甲件外廓 `L1–L4`：

- 最后一刀 `L4` 的响应里 `new_blocked_pieces=[{"piece_id":"A", ...}]`；
- `plan.blocked=true`，`blocked_pieces` 指出甲件及缺失镂空 `L8`；
- `plan.steps=[]`、`toolpath_issued=false` —— **停发刀路**；
- `GET /api/state` 仍可看到全部 4 条 `report_events` 与 `cut_lines`
  —— **实切记录保留在 SQLite，不回滚**；
- `POST /api/reset`（body `{}`）清空实切进度后可重新演示。

### 场景三：图稿换版迁移（成功 / 冲突回滚 / 重复请求）

调用 `POST /api/demo/migration`（或浏览器直接开 `GET /api/demo/migration`）。
脚本先造 4 条实切：`L8→8`、`L4→1`、`L1→2`、`L2→3`（刀尖 `3`），然后：

1. **成功迁移**：提交「换版 B」（与演示稿拓扑一致，仅把乙件镂空 `L9` 换成
   `L10(9–11)`）。`L8/L4/L1/L2` 四线线号仍在且端点未变 → 4 条实切全部沿用，
   刀尖 `3` 保留，`plan` 按新图稿重算；响应 `applied=true`、
   `carried_cut_count=4`。
2. **冲突回滚**：提交删掉已切线 `L2` 的新稿 → `409`，
   `details.missing_lines=["L2"]`，`ok=false`；`GET /api/state` 仍是 4 条记录、
   刀尖 `3`，`GET /api/artworks/current` 仍是旧稿 —— **整次迁移未执行**。
   另演示把已切线 `L1` 端点改成 `1–4` → `409`，
   `details.endpoint_changed_lines=["L1"]`。
3. **重复请求**：用成功那次的同一 `request_id` 再提交 → `replayed=true`，
   原样返回首次结果，**不产生第二份迁移记录**（`GET /api/migrations/{request_id}`
   只有一份）。

也可在 `POST /api/artworks/migrate` 的 **Request body examples** 下拉里选
「兼容换版 / 缺线冲突 / 端点变化冲突」亲手重放。

---

## 3. API 速览

规范路径以 `/api` 开头，同时注册了 `/plan`、`/resume`、`/report`、`/status`
等常见别名（完整列表见 `/openapi.json`，别名默认不在 Swagger 重复展示）。

| 方法 & 路径 | 作用 |
| --- | --- |
| `POST /api/artworks` | 提交/替换当前图稿（>14 条刀线返回 422） |
| `PUT/POST /api/artworks/{id}` | 按指定 ID 提交图稿 |
| `POST /api/artworks/migrate` | **图稿换版迁移**（请求号 + 新图稿；冲突返回 409，旧稿保留） |
| `GET /api/migrations/{request_id}` | 按换版请求号查询迁移记录（成功 / 被拒的首次结果） |
| `GET /api/artworks/current` | 当前图稿与共边识别结果 |
| `GET /api/artworks/{id}` / `GET /api/artworks` | 查询图稿 / 列表 |
| `POST /api/reports` | 上报一条实切：`line_id` + `retract_end`（收刀端） |
| `GET /api/plan` | 读 SQLite 实切进度，返回最优续切顺序与方向 |
| `POST /api/plan` | 空体=读库；带 `artwork/lines` 与 `reports/cut_lines/current_tip` 可无状态试算 |
| `GET /api/state` | 实切记录、上报事件、刀尖、各件状态、闭锁记录 |
| `POST /api/reset` | 清空当前（或指定）图稿的实切进度 |
| `POST/GET /api/demo/shared-edge` | 一键共边续切演示 |
| `POST/GET /api/demo/miscut` | 一键误切受阻演示 |
| `POST/GET /api/demo/migration` | 一键换版迁移演示（成功 / 冲突 / 重复请求） |

### 换版迁移

```json
POST /api/artworks/migrate
{
  "request_id": "ECR-2026-0001",
  "artwork_id": "demo",            // 可省略，默认当前稿
  "artwork": { "lines": [...], "pieces": [...] }   // 也可平铺 lines/pieces
}
```

规则与响应：

- **只沿用**实切记录中「线号仍存在且两个端点未变」的那些；端点顺序调换
  （`[1,2]` → `[2,1]`）不算变化。
- 只要有一条已切实线在新稿中**缺线**或**端点变化**，整次迁移拒绝：
  HTTP `409`，`details.kind` 区分 `missing_line / endpoint_changed`，
  旧图稿、实切记录、刀尖全部原样保留（`preserved_old_artwork=true`）。
- 成功时新图稿、沿用的实切记录、刀尖在**同一事务**内落库；受阻状态与新续切
  方案按新图稿重算，响应内 `plan` 即为迁移后的续切方案。
- 同一 `request_id` 重复提交（含并发）返回 `replayed=true` 与首次结果，不写
  第二份迁移记录；被拒请求的重复提交同样回放首次 `409` 结果。
- 迁移记录存 `migrations` 表，另存一份旧稿 payload 供审计/回滚。

### 图稿提交格式（字段名兼容多种常见写法）

```json
{
  "id": "demo",
  "name": "双件共边",
  "lines": [
    {"id": "L1", "endpoints": [1, 2]},
    {"id": "L2", "endpoints": [2, 3]}
  ],
  "pieces": [
    {"id": "A", "name": "甲件",
     "outer_lines": ["L1", "L2"],
     "hole_lines": []}
  ]
}
```

兼容别名：刀线 `lines / knife_lines / cuts / 刀线`；端点
`endpoints / ends / points / [a,b] / 端点`；外廓
`outer_lines / outer / outline / contour / 外廓线`；镂空
`hole_lines / holes / hollow_lines / inner_lines / 镂空线` 等。
线号/端点编号整数或字符串均可（`1` 与 `"1"` 视为同一编号点）。

### 上报

```json
POST /api/reports
{"line_id": "L2", "retract_end": 3}
```

收刀端必须是该线两个端点之一，否则 `422`。同线重报返回 `duplicate=true`，
只追加审计事件、递增 `report_count`，**不更新刀尖**。

### 续切方案（关键字段）

```json
{
  "blocked": false,
  "status": "ok",
  "current_tip": 2,
  "extra_starts": 2,
  "start_count": 2,
  "order": ["L2", "L9", "L3", "L7", "L6", "L5"],
  "directions": {"L2": [2, 3], "L9": [10, 9]},
  "steps": [
    {"order": 1, "line_id": "L2", "start": 2, "end": 3,
     "direction": [2, 3], "start_required": false, "continuous": true}
  ]
}
```

- `extra_starts`（同义字段 `start_count / starts / min_extra_starts`）：
  本续切方案需要的起刀次数。未动刀时首刀恒计 1；当前刀尖等于下一步起点时
  `start_required=false`（接切，不计起刀），否则计 1。
- `directions[line_id]=[起刀端, 收刀端]`；每个 step 同时给 `from/to`、
  `retract_end` 等别名字段。
- 受阻时：`blocked=true`、`blocked_pieces=[...]`、`steps=[]`、
  `toolpath_issued=false`。

---

## 4. 规划算法（为什么次数最少）

`app/planner.py` 使用子集动态规划求**精确最优解**，不是贪心：

- 状态 `dp[mask][v]`：已切集合为 `mask`、刀尖位于端点 `v` 时的最少起刀次数；
- 转移：加入一条未切刀线 `i`，任选两个方向之一；若该方向起点等于当前刀尖，
  代价 `0`（接切），否则代价 `1`；
- 工艺约束：若这一刀会让某件外廓集合第一次变完整（纸样脱落），则该件所有
  镂空线必须已经在之前切完；允许先切部分外廓；
- `n ≤ 14`，状态上界 `2^14 × 29`，用 `bytearray/array` 紧凑存储，
  最坏随机图实测约 3 秒内出结果；常规图毫秒级；
- 沿 parent 指针回溯一条最优顺序与方向，并逐 step 重算
  `start_required`，保证返回的次数与步骤严格自洽。

共边是全局唯一刀线，被两件同时列为外廓也只切一次，因此规划与实切集合中
都只出现一次。

### 受阻判定与闭锁

- 当前状态下，任一件满足 `外廓全部已切 && 存在未切镂空` 即
  “已脱落但镂空没切完”；
- 造成该状态的上报会把受阻纸样写入 SQLite `blocks` 表**闭锁**
  （之后即使补报镂空，闭锁与提示仍保留，因为物理脱落已经发生），
  直到 `POST /api/reset` 或删除 Compose 数据卷；
- 所有原始上报保存在 `report_events`（含重报事件与 tip 前后值），
  首报收刀端保存在 `line_cuts`。

---

## 5. 目录结构

```
workspace/
├── app/
│   ├── main.py       # FastAPI 实例、/、/health、/demo 页面
│   ├── routes.py     # HTTP 路由 + 路径别名 + Swagger 示例
│   ├── service.py    # 用例编排 / 无状态试算 / 上报逻辑
│   ├── artwork.py    # 宽容解析、校验（14 上限）、领域模型
│   ├── planner.py    # 最少起刀子集 DP + 受阻停发
│   ├── status.py     # 纸样状态 / 脱落判定
│   ├── db.py         # SQLite 表结构与读写（含换版迁移记录表）
│   └── seed.py       # 内置演示图稿与三个演示脚本
├── tests/            # pytest：优化器 + HTTP 关键路径（34 用例）
├── scripts/smoke_test.py
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── pytest.ini
```

---

## 6. 交付前验证结果

已在交付环境实际执行（非仅静态检查）：

1. `python3 -m pytest`：**34 passed**（优化器 10 + HTTP 24），在原有 22 项之上
   新增 12 项换版迁移用例：成功沿用、缺线整次拒绝并保留旧稿、端点变化拒绝、
   端点顺序调换视为兼容、同请求号幂等、被拒请求重复提交回放 409、
   受阻状态按新稿重算、缺 `request_id` 422、5 线程并发只落 1 条迁移记录、
   迁移记录查询 404、一键演示脚本、`/api/demo/reset` 换版后恢复出厂稿等。
2. 用 uvicorn 真实起服务后运行 `scripts/smoke_test.py`：
   **31 项关键请求断言全部通过**（原有共边 / 重报 / 误切 / 上限 / 直算，加上
   换版成功沿用 4 条、刀尖保留、缺线与端点变化 409、冲突前后记录不变、
   同请求号幂等、被拒请求回放等）。
3. **重启进程 + 同一个 SQLite 文件**后：成功换版的“新图稿 + 2 条沿用实切 +
   刀尖”仍在；被拒迁移记录仍可查询；同一请求号在新进程里再次提交仍返回
   `replayed=true` —— 迁移与幂等跨重启持久化实测通过。
4. `GET /docs`、`/openapi.json`、`/demo` 均实测 `200`；换版路由与 3 个
   Request body examples 已出现在 OpenAPI schema；`docker-compose.yml` 通过
   YAML 解析检查。

## 7. 已知限制 / 未在本环境完成项

- **本次交付沙箱内没有 Docker CLI / daemon**（`docker: command not found`），
  因此 `docker compose build/up` 未能在该沙箱实跑；Dockerfile、compose 文件
  与启动命令保持不变，已在同版本 Python 3.11 环境用真实 uvicorn 起服务并跑通
  全部 smoke 断言。首次在目标机运行 `docker compose up -d --build` 即为真正的
  容器验证。
- 换版迁移目前**只支持沿用的记录**，不做“端点发生变化时自动重映射/按几何
  等价改写”；按需求，这类情况一律整次拒绝。旧稿 payload 已存于 `migrations`
  表，但**没有提供自动回滚接口**（回滚需再次提交旧稿或直接改库）。
- 暂无鉴权 / 多租户；定位为工坊内网单机工具。支持多图稿记录，但
  “当前图稿”指针全局唯一（也可在请求中带 `artwork_id` 操作指定稿）。
- 端点只有编号、不含几何坐标，因此不做几何相交/共边自动发现；共边通过
  “多件引用同一条全局线号”表达（内置稿与提交格式均如此）。
- 受阻采用**闭锁**策略（物理脱落后补报镂空不自动解锁），需 reset / 换板；
  换版迁移会**丢弃旧闭锁并按新图稿重算**（这是换版的预期语义）。
  若业务希望“补报齐镂空即恢复”，可把 `planner` 中合并 `blocks` 的闭锁
  改为仅用 `current_blockers`。
