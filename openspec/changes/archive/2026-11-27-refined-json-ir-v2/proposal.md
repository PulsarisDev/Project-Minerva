# Proposal

## Why

第一版（v1）打通了单进程确定性 Worker、13 算子登记表、PostgreSQL Session Harness 与常驻预热 Wolfram Kernel 池的闭环，但 JSON IR 与编解码层过于薄弱：输入表达式采用 `{"head", "args"}` 且放行任意合法标识符作为 `head`，编译采用 Wolfram 源码字符串拼接，输出仅以 `ToString[res, InputForm]` 字符串保存且缺少 Wolfram → IR 反解析，亦缺少独立 `symbol_id`、精确/近似数精度保真、级数余项/条件表达式/分段分支保留以及假设版本化与适用条件蕴含门控。在引入上游 Planner 之前，必须在现有架构边界内完成 v2 精细化 JSON IR、基于 WXF 的双向语义 parser/un-parse 与严谨的数学条件契约，避免未来改动破坏已有记录的数学解释。

## What Changes

- **BREAKING：拆分请求、执行清单与结果记录**：将单层任务 JSON 拆分为 `TaskRequest`（`minerva.task/2`，意图）、`ExecutionManifest`（复现快照）与 `TaskResult` / `Record`（`minerva.result/2`，不可变数学对象），移除 `Task.define_function` 侧通道；一 Task 严格对应单算子调用，支持命名多输出端口（`publish.ports`），严格分离 `inputs`（固定 `record_id` 槽位，禁止动态别名）与 `arguments`（强类型参数）。
- **BREAKING：闭合类型化 Minerva JSON AST 与双向 WXF 语义编解码**：
  - 废除 v1 的 `{"head", "args"}` 与裸数组，改用闭合 AST 节点集（字符串大整数 `int`、有理数 `rational`、区分输入精度声明与输出精度/准确度保真的 `approx`、常量 `const`、域 `domain`、符号 `sym`、形参 `param`、解分支局部参数 `branch_param`、槽位 `input`、受控数学构造 `call`、函数应用 `apply`、函数导数求值 `derivative_at`、非空显式 `vector`/`row_vector`/`matrix` 与分支局部 `piecewise`）。
  - 宿主机引入 `wolframclient` 仅用于 Python 侧 WL 表达式构造与 WXF 编码；反解析与安全审计使用 Minerva 自研无坍缩流式 WXF 解析器（拒绝压缩 `8C:`、按 WXF 规范正确归一化省略 `System\`` 的系统符号、在对象/数组分配前执行防 DoS 限额），彻底消除表达式源码字符串拼接与 `ToExpression`。
  - 未映射到公共 AST 的受控 Wolfram 对象按“归档保存 / 纯 Python 摘要展示 / 服务端适配器授权执行”三权分离原则归档为 `engine_object`（v2 默认零消费适配器），原始 WXF 独立存于 `BYTEA`。
  - 所有只读展示文本（LaTeX/纯文本与未知对象结构摘要）统一由宿主机 Python 生成并转义 `display_name`，展示失败降级为“暂无预览”，不发往 Kernel 做格式化求值。
- **BREAKING：13 算子命名空间化与类型化结果契约**：将 13 个算子迁移至 5 个命名空间并引入契约版本号 `"1"`：`algebra.{simplify,substitute,solve}`、`calculus.{differentiate,integrate,series,limit,extrema}`、`linalg.{linear_solve,eigensystem}`、`diffeq.{ode,pde}`、`transform.fourier`。补齐强类型参数、命名输出端口、算子级条件义务、`series`（显式 `series_semantics` 与克制下游白名单）、无序带重数 `eigensystem`、`solution_set`（含 `completeness`、区分确定空解集与未求解、支持 ODE 积分常数与 PDE 任意函数参数）以及算子独占核查配置；FastAPI 只读名录同步展示。
- **BREAKING：不可变上下文版本、三层 JCS 哈希与有界 CAS 三态条件门控**：
  - Session 维护不可变 `context_revisions`（固定 `symbols`、`shared_assumptions`、`aliases`，经 `expected_revision` 乐观锁更新）；无 Session 任务支持内联声明 `symbols` 与 `local_assumptions`；内部 WL 符号隔离至无下划线独立子 Context（`Minerva\`S\`s0` 等）并配作用域栈与捕获规避替换。
  - 采用 RFC 8785 (JCS) 与固定默认值版本，分离 `request_hash`、`payload_hash` 与 `record_hash`（`record_hash` 覆盖重建依赖且排除可变接纳状态）。
  - 在健全 Python 结构快速通道与同 Kernel 有界 CAS 查询上，将条件检查统一为 $\operatorname{SAT}(A)$ 与 $\operatorname{SAT}(A \land \neg D)$ 三态逻辑门控，剥夺 `FullSimplify` 的普遍证明资格；按分支与作用域在化简前提取 AST 定义域约束（区分主值 `pow` 与实根 `surd`）；由算子生成专属证明义务；`narrow_scope` 联合检验 $A_{\text{effective}} = A_{\text{task}} \land \bigwedge_i Q_i$ 并用于计算与核查；对顶层及嵌套/分支 `ConditionalExpression` 校验 $A_{\text{effective}} \land C$ 可满足性。
- **BREAKING：分层状态、记录级接纳投影、四重门控与幂等持久化**：
  - 拆分 `execution_status`、求解结果类别（用 `unevaluated` / `no_symbolic_solution_found` / `empty_solution_set` 替代过度宣称的 `no_closed_form`）、`output_commit_status`、记录级 `acceptance_status` + 服务端分配的 `acceptance_basis`（`input_definition` / `declared_assumption` / `verification_passed`），并通过追加写 `verification_checks`（多主体关联）与 `record_acceptance_events` 维护当前投影。
  - 下游消费遵循四重准入（已提交 ∧ 已接纳 ∧ 输入条件满足 ∧ 算子兼容），Harness 读取接口区分 `role="premise"` 与 `role="verification_subject"`。
  - 非计算写入统一走 `create_context_revision` 与 `register_record`（不含 `alias?`）。
  - PostgreSQL 分离 `reconstruction` 与 `provenance` 依赖边，按“有界 JSON 解析与 Session 检查 → 幂等键查询与哈希比对 → 首次完整校验与 `REPEATABLE READ` 锁定 Manifest → 释放事务后执行 → 短事务原子提交”执行；重复提交失败任务直接返回原状态，显式重试通过 `worker.retry` 对瞬态故障复用 Manifest 新建 `Attempt`。
- **BREAKING：Worker ↔ `wolfram-pool` 切换为精确单层 `HoldComplete` 非压缩 WXF 通道**：`/eval` 移除 `display` 字段与原始字符串求值，采用“请求 `0→1→0`、响应 `With` 词法代入 `1→0`（单参数系统 `HoldComplete` 包裹 `Association`）”的非压缩 WXF 协议，保持无状态、全路径销毁与容器隔离边界不变。
- **明确延后项（记录于 `design.md` Deferred 清单）**：多 Worker 分布式租约与 fencing token 调度、后台自动重试调度器、跨 Kernel 盲算与独立核查 Task、请求侧自定义 `checks`、用户账号/RBAC 鉴权、任意多步 Task、递归/模式函数、跨 Session 共享、LaTeX/文本到 IR 解析器、压缩 WXF 流式解压、自动求最弱适用条件与 LLM/LangGraph 编排。

## Capabilities

### New Capabilities

<!-- 本次迭代在现有 4 个核心能力边界内做深做实，不新增冗余顶层能力目录 -->

### Modified Capabilities

- `operator-registry`: 13 个算子升级为命名空间 `(id, version)` 契约，补齐强类型参数/输出端口、条件义务与级数语义白名单、保持算子独占核查与只读名录同步。
- `computation-worker`: 升级为三对象 IR、闭合类型化 AST、无坍缩 WXF 双向语义编解码、Python 侧展示生成、三层 JCS 哈希、有界 CAS 三态条件门控、分层执行/求解/接纳状态与多主体核查证据、五维预算收紧与条件子预算。
- `session-harness`: 升级为不可变 `context_revisions`（CAS）、确定性 `register_record`（无 `alias?`、服务端分配 `acceptance_basis`）、双依赖图（重建/来源）、追加写核查主体与接纳事件投影、`premise`/`verification_subject` 读取角色、`(session_id, task_id)` 幂等（重复提交不新建 Attempt）与 `REPEATABLE READ` + 短事务语义。
- `wolfram-kernel-pool`: 本地受控评估协议由原始 Wolfram 字符串升级为精确单层 `HoldComplete` 非压缩 WXF（`8:`）双向载荷（响应经 `With` 词法代入实际值，去掉 `display` 字段），保留全路径销毁、外层截止时间与容器隔离。

## Impact

- **受影响代码**：`backend/registry/operators.yaml`、`backend/src/minerva/{ir,registry,worker,harness,runtime,api}`、`deploy/wolfram-pool/server.py` 及全部 `backend/tests/`（开发期直接切新至 v2，不维护双协议兼容）。
- **新增依赖**：`backend/pyproject.toml` 新增 `wolframclient`（仅做 Python WL 对象构造与 WXF 编码，不启用宿主机 Kernel，也不用其默认 `WXFConsumer` 做安全审计）。
- **数据库与运行时**：PostgreSQL Schema 重建为 v2 表结构，`wolfram-pool` 容器重新构建以启用 `minerva.runtime/2` WXF `/eval` 协议。
- **验收体系**：覆盖原四组验收、13 算子单测、WXF 往返与安全测试、6 条必验 Kernel 往返与幂等回归测试以及 7 个协议漏洞验收场景。
