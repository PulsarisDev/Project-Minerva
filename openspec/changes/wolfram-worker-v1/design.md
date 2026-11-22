# Design

## Context

Minerva 第一版从 0 到 1 构建确定性计算 Worker 底座（动机与范围见 `proposal.md`，各模块外部行为契约见 `specs/*/spec.md`）。本仓库目前为空白项目，没有历史代码或数据库迁移包袱。

核心架构约束：
- **单进程宿主机 + 双常驻容器**：宿主机单个 Python 进程承载算子登记表、Session Harness、Worker、FastAPI 只读名录和 `pytest`；`docker compose` 统一管理两个常驻容器（Wolfram Kernel 池容器 + PostgreSQL 容器）。
- **逻辑与物理彻底解耦**：逻辑 Session（计算上下文、共享物理假设、白名单函数、依赖图）全部保存在确定性 Harness + PostgreSQL 中；物理 Wolfram Kernel 无状态，按 task 独占领用、用完即毁并异步补新。
- **确定性边界（无 LLM）**：Worker 与 Harness 全部由规则代码实现，不接入 LLM、不引入 LangGraph 或消息队列。

## Goals / Non-Goals

**Goals:**
- 设计统一的声明式算子登记表格式与加载校验机制，完整覆盖 13 个理论物理基础算子及其非循环的内置验算策略。
- 设计安全的参数化 JSON IR 与受限表达式表示（白名单校验 + 五维资源预算），杜绝任意 Wolfram 源码注入和未受保护的 `ToExpression` 求值。
- 设计基于 PostgreSQL 的不可变版本化 Session Harness 数据模型，支持共享假设自动注入、白名单函数定义、未通过记录门控与跨 Session 隔离。
- 设计常驻非 root Docker 容器内的可配置预热 Wolfram Kernel 池（默认 `N=2`），确保单 task 零符号泄漏、硬超时/输出截断与崩溃自动补新。
- 设计可直接由 FastAPI 服务端渲染的只读名录页，以及覆盖四组通过线的 `pytest` 分层测试方案（测试库与开发库隔离）。

**Non-Goals:**
- 不实现 Planner、LLM 调用、LangGraph 状态图、`.tex`/`.pdf` 解析、图表/引用处理或验证报告/原文批注。
- 不实现跨 Session 环境合并、Session 分支 UI、换第二个 kernel 二次复核或消息队列异步任务调度。
- 不引入前端 SPA 框架（如 React/Vite），不支持通过网页增删改算子，不设用户账号与鉴权。

## Decisions

### 1. 整体部署拓扑与模块边界

```text
Host (single Python process: pytest / FastAPI / Worker)
 ├── minerva.registry   ── reads ──▶ registry/operators.yaml (13 operators)
 ├── minerva.web        ── reads ──▶ minerva.registry (NO runtime import)
 ├── minerva.harness    ── psycopg ─▶ [Docker: postgres (named volume)]
 └── minerva.worker     ── orchestrates registry + harness + runtime client
                                      └── HTTP (127.0.0.1) ─▶ [Docker: wolfram-pool]
                                                               └── N pre-warmed WolframKernel
                                                                   (default N=2, destroy-on-release)
```

- **理由**：将 Kernel 池封装在常驻 Docker 容器内的薄运行时服务中，既复用预热好的 `WolframKernel` 避免每次冷启动等待，又把 Wolfram Engine 二进制、许可证和进程销毁隔离在非 root 容器边界内；宿主机 Python 保持单一进程，满足第一版无消息队列、pytest 直接注入调用的极简拓扑，同时为未来接入 LangGraph Planner 留出干净的进程内 Python 接口。
- **备选方案**：在宿主机每次 `docker exec wolframscript` 冷启动。被否决的原因是无法维护预热池、扩容接口不统一，且每次启动开销不可控。

### 2. 参数化 JSON IR 与安全表达式 AST

Worker 接收的 JSON IR 采用严格强类型结构（Pydantic 校验），顶层字段为：
- `operator`: 算子名（必须命中登记表中的 13 个算子之一）
- `session_id`: 可选逻辑 Session ID（单测无上下文场景可省略或使用单 task 临时 Session）
- `inputs`: 算子专属参数字典，字段值支持字面标量、受限数学表达式树（或经白名单语法解析器解析为受限 AST 的规范表达式）、矩阵嵌套数组、以及显式记录引用 `{"ref": "<record_ref>"}`
- `parameters`: 可选数值/求解参数（如 `working_precision`、`fourier_parameters`、`order` 等，仅允许该算子登记表白名单中声明的参数键）
- `define_function`: 可选结构化函数定义（`name`, `args`, `body`），仅允许由白名单运算和已声明符号构成
- `save_as`: 可选可读别名标签，方便后续 task 引用

**防注入设计（核心安全决策）**：
- Worker 在宿主机侧将所有数学表达式解析为内部受限 AST（禁止 `ToExpression` 直接对原始字符串求值），递归校验：
  1. **白名单头/函数集**：仅允许数学常数（`Pi`, `E`, `I`, `Infinity`）、算术与代数运算、微积分/特殊函数/广义函数（`Sin`, `Cos`, `Exp`, `Log`, `Sqrt`, `DiracDelta`, `HeavisideTheta`, `Gamma`, `BesselJ` 等物理常用纯数学头）、关系与逻辑假设头（`Equal`, `Greater`, `Less`, `Element`, `Reals`, `Complexes`, `Integers` 等）以及合法数学变量符号。严禁任何 I/O、进程、系统、包加载、动态求值或元编程符号（如 `Run`, `RunProcess`, `Import`, `Export`, `Get`, `Needs`, `ToExpression`, `SetDirectory`, `FileNames`, `URLFetch`, `PacletInstall` 等）。
  2. **静态预算校验**：在进入 Kernel 池之前即检查 `expression_depth <= 32`、`matrix_order <= 64`、`working_precision <= 64`。
- 通过校验后，Worker 将 AST 确定性序列化为纯 Wolfram Language 表达式代码（由可信模板拼接，绝不拼接未经解析的原始文本）。
- **备选方案**：把用户字符串直接传给 Wolfram 用 `ToExpression[str, StandardForm, HoldComplete]` 再在 Wolfram 侧做白名单过滤。缺点是解析逻辑分散在容器内、且仍暴露解析器攻击面。改为宿主机 Python 侧完成严格语法解析与白名单 AST 校验，容器侧只执行已构造的受控表达式，并在 Wolfram 侧辅以符号拦截作为纵深防御。

### 3. 统一算子登记表与 13 个算子的内置验算策略

算子声明统一存放于仓库内 `registry/operators.yaml`，启动时由 `minerva.registry` 加载并经严格 Schema 校验（唯一名称、必填参数规范、Wolfram 模板 ID/结构、内置验算模式 `verification`）。任务 JSON IR **不能**指定或覆盖验算方式。

13 个算子的参数契约与默认内置验算策略如下：

| 算子 | 主要参数 | 求解方式 | 内置验算策略 |
|---|---|---|---|
| `simplify` | `expr` | `FullSimplify[expr, assum]` | **符号恒等**：`FullSimplify[res - expr, assum] === 0` |
| `substitute` | `expr`, `rules` | `FullSimplify[expr /. rules, assum]` | **符号恒等 / 数值抽检**：`FullSimplify[res - (expr /. rules), assum] === 0`，必要时在有效点位抽检绝对残差 `<= 1e-6` |
| `differentiate` | `expr`, `var`, `order` (默认 1) | `D[expr, {var, order}]` | **独立数值/步长校验 + 符号检查**：在满足假设的通用采样点计算高阶中心差分或复步导数对比 `res`，最大绝对残差 `<= 1e-6`（避免用 `D` 验 `D` 的循环验证）；若含纯符号未定函数且无法采样，按配置降级或记 `unverified` |
| `integrate` | `expr`, `var`, `lower?`, `upper?` | `Integrate`（含高斯积分与 `DiracDelta` 积分） | **不定积分**：`FullSimplify[D[res, var] - expr, assum] === 0`；**定积分**：优先用独立高阶数值积分 `NIntegrate` 对比（含参数时对满足假设的参数代入典型数值点测试），绝对残差 `<= 1e-6`；对含 `DiracDelta` 的分布积分通过筛分性质与符号代入验证 |
| `solve` | `equations`, `variables` | `Solve[eqs, vars]`（结合假设域） | **代回残差**：将每组候选解代回所有 `lhs - rhs`，验证 `FullSimplify` 为 `0` 或数值最大绝对残差 `<= 1e-6` |
| `linear_solve` | `matrix`, `rhs`, `variables?` | `LinearSolve[A, b]` | **代回残差**：计算 `A . x - b`，验证符号为零向量或无穷范数 `<= 1e-6` |
| `eigensystem` | `matrix` | `Eigensystem[A]` | **代回残差**：对每对 `(λ_i, v_i)` 验证 `v_i ≠ 0` 且 `A . v_i - λ_i v_i` 符号为零或无穷范数 `<= 1e-6` |
| `series` | `expr`, `var`, `point`, `order` | `Normal[Series[expr, {var, point, order}]]` | **余项阶数校验**：验证 `FullSimplify[Normal[Series[expr - res, {var, point, order}]]] === 0` 且余项满足 `Limit[(expr - res)/(var - point)^order, var -> point] === 0` |
| `limit` | `expr`, `var`, `point`, `direction?` | `Limit[expr, var -> point, Direction -> ...]` | **逼近数值探针**：在趋近方向取多组逼近点（有限点取 `point ± 10^-k`，无穷远取 `±10^k`）验证趋近值与 `res` 差值 `<= 1e-6`（符号发散/无穷情形验证发散符号一致） |
| `ode` | `equation`, `func`, `var`, `conditions?` | `DSolve` | **代回残差**：将候选解及其各阶导数代回原 ODE 与全部初值条件，验证符号为零或最大绝对残差 `<= 1e-6`；若 `DSolve` 未给出闭合形式返回 `no_closed_form` |
| `extrema` | `expr`, `variables` | 求解 `Grad[expr, vars] == 0` | **梯度归零残差**：将每个驻点代回 `Grad[expr, vars]`，验证各分量符号为零或最大绝对残差 `<= 1e-6` |
| `fourier` | `expr`, `var`, `freq_var`, `fourier_parameters?` | `FourierTransform` | **逆变换恒等**：用相同 `FourierParameters` 计算 `InverseFourierTransform[res, freq_var, var]`，验证与 `expr` 符号恒等（或采样点残差 `<= 1e-6`） |
| `pde` | `equation`, `func`, `vars`, `conditions` | 符号 `DSolve`（不退化为 `NDSolve`） | **缺参判定**：缺少必需初/边值或关键字段返回 `insufficient_parameters`；**无闭合解**：结果仍含未求值 `DSolve` 返回 `no_closed_form`；**代回残差**：闭合解代回原 PDE 及初/边值，验证符号为零或最大绝对残差 `<= 1e-6` |

- 所有验算均在同一次 task 领用的同一个干净 Kernel 局部作用域中执行（第一版不做换第二个 Kernel 复核）。
- 统一五种规范结论状态：`verified`、`failed`、`unverified`、`no_closed_form`、`insufficient_parameters`。

### 4. Session Harness 与 PostgreSQL 持久化模型

使用 Docker PostgreSQL（命名卷 `minerva_pgdata`）+ 宿主机 `psycopg`（v3），采用极简三表不可变追加模型：

1. **`sessions`**
   - `session_id` (UUID / TEXT PK)
   - `status` (`active` | `closed`)
   - `active_assumptions_record_id` (FK nullable，指向当前最新生效的共享假设版本记录)
   - `created_at`, `closed_at`
2. **`session_records`**（所有提交对象均不可变，修改产生新版本号与新 `record_ref`）
   - `record_id` (UUID PK)
   - `session_id` (FK -> `sessions.session_id`)
   - `record_ref` (TEXT，Session 内唯一，如 `r1`、`v1` 或 `alias@v2`)
   - `version` (INT，单调递增)
   - `record_kind` (`expression` | `assumption_set` | `function_def`)
   - `operator` (TEXT nullable，产生该记录的算子名)
   - `verification_status` (`verified` | `failed` | `unverified` | `no_closed_form` | `insufficient_parameters`)
   - `payload_json` (JSONB：规范化 AST、Wolfram 规范表达式字符串、函数体或假设列表)
   - `validity_conditions_json` (JSONB：计算时生效的共享假设快照 + 继承的上游成立条件)
   - `provenance_json` (JSONB：task 输入摘要、参数、算子版本、验算残差/详情)
   - `created_at`
   - 唯一约束：`(session_id, record_ref)`
3. **`record_dependencies`**（构成显式计算 DAG）
   - `record_id` (FK -> `session_records.record_id`)
   - `depends_on_record_id` (FK -> `session_records.record_id`)

**关键不变量（由 Harness 代码 + 数据库约束双重保证）**：
- **跨 Session 隔离**：解析任何 `record_ref` 时强制按 `WHERE session_id = %s AND record_ref = %s` 查询，禁止跨 Session 读取。
- **未通过记录门控**：解析输入引用时，若目标记录的 `verification_status != 'verified'`，Harness 直接抛出门控拒绝错误，阻止该记录作为已验证事实进入下游 task（失败/未验算记录本身仍可保留在 `session_records` 中作为诊断证据）。
- **原子提交**：Worker 仅在 Kernel 计算与验算完成后，在单个 PostgreSQL 事务中写入新 `session_records`、更新 `record_dependencies`（及按需推进 `active_assumptions_record_id`）。预算超限、校验失败或 Kernel 崩溃时不开启提交事务，确保无半成品落库。
- **测试隔离**：`pytest` 通过独立测试数据库（如 `minerva_test`）或按测试生命周期自动建删的独立 PostgreSQL schema 运行，与开发数据库完全隔离。

### 5. 常驻 Docker 预热 Wolfram Kernel 池设计

容器基于官方 `wolframresearch/wolframengine` 镜像构建，内置轻量 Python 运行时服务（使用 `wolframclient` 的 `WolframLanguageSession`）：
- **预热池队列**：容器启动时根据环境变量 `WOLFRAM_POOL_SIZE`（默认 `2`）异步启动 `N` 个干净的 `WolframLanguageSession` 放入可用队列；暴露 `GET /health`（返回池容量、当前就绪数、补新中数量）和 `POST /eval`（仅绑定宿主机 `127.0.0.1`）。
- **单 task 独占 + 用完即毁 + 异步补新**：
  1. `/eval` 收到请求后，从队列阻塞获取一个就绪的干净 `WolframLanguageSession`（领用即独占，其他并发请求只能领取队列中其余 Kernel 或等待）。
  2. 在独立工作线程中执行受控 Wolfram 载荷：外层包裹 `TimeConstrained[..., wall_clock_sec]`，并将输出序列化为 UTF-8 JSON 字符串检查字节大小 `<= max_output_bytes`（默认 `1048576`，即 1 MiB）。
  3. 无论求值成功、超时、输出超限还是进程崩溃，`finally` 块**无条件强制销毁**该 `WolframLanguageSession`（`terminate()` 并在必要时 `kill` 底层 `WolframKernel` 子进程），随后立即投递后台补新任务启动一个新的干净 Kernel 放回队列。
- **纵深安全与容器隔离**：
  - `docker-compose.yml` 为 `wolfram-pool` 配置非 root 用户、`cap_drop: [ALL]`、`security_opt: [no-new-privileges:true]`、明确 `cpus`、`mem_limit` 与 `pids_limit`、内部无外网访问（`internal` 网络或禁外网，仅通过本机回环端口暴露给宿主机 Worker）。
  - 仅挂载仓库外部的 Wolfram 许可证目录（由环境变量 `WOLFRAM_LICENSE_DIR` 指定），严禁挂载宿主机项目代码或 Postgres 数据目录；容器内不安装额外 paclet。

### 6. 只读算子名录网页（FastAPI）

- 模块 `minerva.web` 仅依赖 `minerva.registry`，在模块导入和依赖注入层与 `minerva.worker`、`minerva.runtime_client` 完全隔离（静态和单测可验证名录服务启动时无需 Kernel 池在线）。
- 提供两个只读端点：
  - `GET /`：服务端渲染简洁 HTML 页面，列出所有已注册算子的名称、简介、参数结构（名称、类型、必填/可选、说明）和内置验算模式说明。
  - `GET /api/operators`：返回同一份登记表的结构化只读 JSON（便于自动化测试校验网页与登记表一致性）。
- 不提供任何 `POST`/`PUT`/`PATCH`/`DELETE` 路由，也不设登录鉴权。

### 7. 仓库目录规划

```text
Minerva/
├── pyproject.toml                 # uv/Python 依赖 (fastapi, uvicorn, pydantic, psycopg, pytest, httpx, pyyaml)
├── docker-compose.yml             # 编排 wolfram-pool + postgres (命名卷 + 隔离网络/资源上限)
├── registry/
│   └── operators.yaml             # 13 个算子的唯一声明式登记表
├── runtime/
│   └── wolfram_pool/
│       ├── Dockerfile             # 基于 wolframresearch/wolframengine，非 root + wolframclient 服务
│       └── server.py              # 预热 Kernel 池管理、单 task 独占、销毁补新与 /eval /health 接口
├── src/
│   └── minerva/
│       ├── registry/              # 加载、Schema 校验与只读查询
│       ├── ir/                    # JSON IR 模型、受限数学表达式 AST 解析器、白名单与静态预算校验
│       ├── harness/               # PostgreSQL Session Harness、版本化记录、门控与依赖 DAG
│       ├── runtime/               # Kernel 池 HTTP 客户端与预算/故障错误映射
│       ├── worker/                # 13 算子 Wolfram 生成、验算执行与原子提交编排
│       └── web/                   # FastAPI 只读名录页（仅依赖 registry）
└── tests/
    ├── unit/                      # 离线单测：登记表、白名单/注入拦截、静态预算、只读名录
    ├── operators/                 # 13 个算子 × 3-5 个真实 Wolfram 验算用例（不经 Planner）
    ├── harness/                   # Session 引用、共享假设、函数定义、版本演进、未通过门控、跨 Session 隔离
    └── runtime/                   # Kernel 池扩容配置、零符号泄漏、五维预算超限、崩溃自愈
```

## Risks / Trade-offs

- **[Wolfram 开发者许可证并发上限为 2，频繁销毁补新可能出现短暂排队]** → 通过预热池掩盖单次冷启动延迟，当两路同时用尽时阻塞等待后台补新完成；第一版无时延通过线，且池大小通过 `WOLFRAM_POOL_SIZE` 配置化，更换商业/多核许可后改配置即可线性扩容。
- **[部分特殊符号计算难以构造完全独立的验算方式，例如含纯未定符号函数的 `differentiate` 或含高维参数的 `integrate`]** → 登记表为每个算子明确区分主验算策略与数值抽检策略；确实无法独立验算的算子配置显式返回 `unverified` 而绝不伪报 `verified`。
- **[容器内 `wolframclient` 底层进程在极端死循环下可能不响应软终止]** → 在容器运行时服务中同时采用 Wolfram 内层 `TimeConstrained` 与 Python 进程级硬超时（`kill -9` 该子进程 PID），再由池管理器异步拉起全新进程，防止僵尸进程占满许可证槽位。
- **[宿主侧自定义表达式解析器可能与理论物理常用记号存在覆盖盲区]** → 第一版以 13 个算子覆盖的基础数学物理记号（微积分、矩阵、初等与常见特殊函数、DiracDelta、复数与不等式假设）为准，采用清晰可扩展的 AST 白名单表，测试集覆盖各算子典型物理表达式。
- **[Docker Wolfram Engine 激活依赖宿主机外部许可证路径]** → 许可证路径通过 `.env` / 环境变量 `WOLFRAM_LICENSE_DIR` 注入，不进仓库；提供启动前检查脚本与清晰文档，CI/离线单测与需真实 Wolfram 的测试通过 pytest marker 清晰分层，同时提供一键全量验收命令。

## Migration Plan

本项目为全新仓库（Greenfield），无线上迁移或旧数据兼容需求。本地启动与验收流程如下：
1. 准备宿主机外部 Wolfram Engine 许可证目录，并在 `.env`（已被 `.gitignore` 忽略）中设置 `WOLFRAM_LICENSE_DIR` 与数据库连接串。
2. 运行 `docker compose up -d --build` 启动 `postgres` 与 `wolfram-pool` 两个常驻容器，等待 `/health` 返回就绪。
3. 运行数据库表结构初始化（幂等建表脚本），并在宿主机运行 `uv run pytest` 执行四组完整通过线验收。
4. 启动 FastAPI 只读名录服务验证网页展示与登记表一致。
