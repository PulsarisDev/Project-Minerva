# Proposal

## Why

Minerva 的长期目标是验证理论物理手稿中的逻辑与公式计算，其中计算结论必须由可信的确定性引擎作为唯一真相源（source of truth），而不是依赖大模型的符号推导或上下文复述。为了从 0 到 1 建立这一可信计算底座，第一版聚焦于交付不接入 LLM 的确定性计算 Worker：将统一管理的物理算子登记表、外部确定性 Session 上下文管理（Harness），以及常驻 Docker 内的无状态预热 Wolfram Kernel 池完整落地并验证通过，为后续接入 Planner（LangGraph）、手稿解析与验证报告奠定解耦边界。

## What Changes

- 引入**统一算子登记表与只读名录**：在仓库中以统一声明机制管理 13 个理论物理基础算子（`simplify`、`substitute`、`differentiate`、`integrate`、`solve`、`linear_solve`、`eigensystem`、`series`、`limit`、`ode`、`extrema`、`fourier`、`pde`），每个算子独立定义参数规范、Wolfram 模板与自带验算方式；提供 FastAPI 服务端渲染的只读网页名录展示当前支持的算子（不支持网页新增）。
- 引入**确定性 Session Harness（无 LLM）**：由规则代码管理逻辑 Session，持久化存储不可变版本化记录（表达式结果、共享物理假设、Worker 按白名单构造的函数、核查状态与依赖来源）于 Docker PostgreSQL；支持跨 Session 隔离，禁止将核查未通过的记录作为已验证事实供下游引用。
- 引入**常驻 Docker 预热 Wolfram Kernel 池**：在非 root、资源受限的常驻 Docker 容器内运行薄运行时服务，维护可配置大小（默认 2，对应开发者许可证上限）的干净 `WolframKernel` 预热池；每个 task 独占领用并在执行完毕后立即销毁该 kernel、后台异步补起干净 kernel，彻底消除 task 间隐式符号污染与崩溃恢复分叉。
- 引入**确定性计算 Worker（无 LLM）**：在宿主机单个 Python 进程内提供可调用的 Worker，接收参数化 JSON IR 与 Session 记录引用，执行白名单校验与单 task 预算控制（墙钟 120s、工作精度 64、矩阵阶数 64、表达式深度 32、输出 1 MiB），拼装受控 Wolfram 求值请求交给 Kernel 池，按算子自带配置完成验算（含符号恒等、残差 ≤ 1e-6、已计算未验算、无闭合形式、参数不足）并原子提交新版本记录。
- 引入**开发期 pytest 验收体系与本地 Docker Compose 编排**：提供 `docker compose` 统一管理 Wolfram Kernel 池容器与 PostgreSQL 容器；为每个算子提供 3–5 个不经 Planner 的单元测试，并覆盖 Session 引用、版本演进、失败门控、隔离、预算超限与内核异常恢复测试。
- **第一版明确不包含**：Planner、LLM 调用、LangGraph、消息队列、账号系统、`.tex`/`.pdf` 解析、图表/曲线/文献引用处理、验证报告与原文批注（上述属于后续全局版本范围）；第一版也不做换 kernel 二次复核与跨 Session 环境合并。

## Capabilities

### New Capabilities

- `operator-registry`: 统一声明与加载 13 个基础算子（参数结构、Wolfram 模板、自带验算配置），并提供与登记表严格一致的只读名录查询与 FastAPI 网页展示。
- `session-harness`: 确定性逻辑 Session 与版本化计算上下文管理（结果对象、共享物理假设、白名单构造的函数、核查状态、依赖来源、跨 Session 隔离与未通过记录门控），基于 PostgreSQL 持久化。
- `wolfram-kernel-pool`: 常驻非 root Docker 容器内的可配置预热 Wolfram Kernel 池运行时服务，负责受控本地求值接口、单 task 独占领用、执行后立即销毁并异步补新、零符号泄漏及异常自愈。
- `computation-worker`: 确定性 JSON IR 计算执行与验算流水线，负责引用解析、白名单与五维资源预算校验、受控 Wolfram 生成与调度、算子内置验算结论判定以及向 Harness 原子提交记录。

### Modified Capabilities

<!-- Greenfield project; no existing specs modified. -->

## Impact

- **仓库结构（新建）**：Python 后端包（登记表、Session Harness、Worker、FastAPI 只读名录）、Wolfram Kernel 池容器镜像与运行时服务、`docker-compose.yml`、13 个算子声明数据与 `pytest` 测试套件。
- **关键依赖**：Python、`pytest`、`FastAPI`、`psycopg`、Docker & Docker Compose、Wolfram Engine 官方镜像、`wolframclient`、PostgreSQL 官方镜像。
- **外部运行前提**：Wolfram Engine 许可证文件保留在仓库外部，启动容器时挂载注入；PostgreSQL 数据落在命名卷，测试使用独立测试库/schema 与开发数据隔离。
- **验收标准**：无时延通过线；以四组自动化验收全部通过为准（13 算子各 3–5 单测、只读名录一致性、Harness/Session 行为、Kernel 池隔离与预算/异常恢复）。
