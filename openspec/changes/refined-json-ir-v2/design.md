# Design

## Context

Minerva v1 已在单进程宿主机 Python + 双常驻 Docker 容器（PostgreSQL 17 + 预热 Wolfram Engine 15.0 Kernel 池）架构下落地了 13 算子闭环。但 v1 的 IR 仅采用薄封装 `{"head", "args"}`（`_allowed_name` 放行任意合法标识符作 `head`），编译阶段采用 Wolfram 源码字符串拼接，输出仅以 `ToString[res, InputForm]` 字符串入库，缺乏 Wolfram → IR 反解析、独立 `symbol_id` 隔离、类型化数学结果对象、假设版本化与适用条件蕴含门控。动机与范围见 `proposal.md`，外部行为契约见 `specs/*/spec.md`。

本次 v2 在**保持单进程同步 Worker + 13 算子 + 单 Kernel 池边界**的前提下，将 JSON IR 升级为“带上下文版本与数学条件的计算契约”，并落地基于非压缩 WXF 的双向语义 parser/un-parse 与有界 CAS 三态条件判定引擎。因项目处于开发阶段，直接演进到 v2，不维护 v1/v2 双协议兼容层。

## Goals / Non-Goals

**Goals:**
- 将任务模型拆分为 `TaskRequest`（意图）、`ExecutionManifest`（复现快照）与 `TaskResult` / `Record`（不可变数学对象），移除 `Task.define_function` 侧通道。
- 建立闭合、强类型的 Minerva JSON AST 与非压缩 WXF 双向语义编解码器（`wolframclient` 仅做 Python WL 对象构造与 WXF 编码，反解析与安全审计使用自研无坍缩流式解析器），彻底消除 Wolfram 源码字符串拼接与 `ToExpression`。
- 将 13 个算子迁移至 5 个命名空间并引入契约版本 `"1"`，落实类型化输出契约（`series` + `series_semantics`、`eigensystem` 无序带重数、`solution_set` 区分确定空解集与未求解、ODE 积分常数与 PDE 任意函数参数、`ConditionalExpression`/`Piecewise`）。
- 落地不可变 `context_revisions`、无下划线隔离 WL Context、RFC 8785 (JCS) 三层哈希，以及基于 $\operatorname{SAT}(A)$ / $\operatorname{SAT}(A \land \neg D)$ 的有界 CAS 三态条件门控引擎。
- 升级 PostgreSQL Harness 与 `wolfram-pool`（`minerva.runtime/2` 精确单层 `HoldComplete` 非压缩 WXF 通道，宿主机 Python 生成全部只读展示文本），并用目标 Wolfram Engine 15.0 容器上的往返与故障测试完成闭环验收。

**Non-Goals & Deferred 清单（显式延后，避免上下文丢失）:**
1. **多 Worker 分布式调度、Attempt 租约与 fencing token**：v2 仍为单进程同步 Worker，`attempts` 表仅记录单次执行尝试元数据并预留扩展位；并发防重由 PostgreSQL `(session_id, task_id)` 唯一约束保证。
2. **后台自动重试调度器与消息队列**：重复提交直接幂等返回已有任务状态/结果，不自动新建 Attempt；显式重试仅提供单进程同步方法 `worker.retry(session_id, task_id)`（仅面向瞬态故障复用原 `ExecutionManifest`）。
3. **跨 Kernel 盲算核查与独立核查 Task**：v2 继续在单次领用的同一个干净 Kernel 内完成计算与算子自带核查；独立核查任务与 ARC 式盲算延后（但 Harness 读取接口已提前区分 `role="premise"` 与 `role="verification_subject"` 以免未来死锁）。
4. **请求侧自定义核查（`TaskRequest.checks`）**：保持算子独占核查安全约束，不允许请求方注入或关闭核查规则。
5. **用户账号与 RBAC 鉴权**：现有 spec 无用户系统，Session 边界保持“Session 存在、未关闭、禁止跨 Session 引用”。
6. **单 Task 内任意多步程序 / 循环 / 条件分支**：一 Task 严格对应单算子调用（允许多输出端口），多步推导通过记录依赖图表达。
7. **递归函数、任意模式匹配（`DownValues`/`SetDelayed`）与有副作用函数**：v2 纯函数仅支持无递归、显式形参/自由符号与白名单 AST。
8. **跨 Session 共享对象与环境合并**：坚持严格跨 Session 隔离。
9. **人类文本 / LaTeX / `.tex` / `.pdf` → IR 解析器**：v2 仅做 `Minerva JSON IR ↔ Wolfram (WXF)` 双向语义编解码及宿主机 Python 只读展示文本生成。
10. **压缩 WXF（`8C:`）流式解压**：v2 直接拒绝压缩 WXF，降低攻击面与复杂度，后续按需引入有界流式解压。
11. **自动求最弱适用条件与完整形式化证明证书**：v2 为“基于 CAS 的有界条件判定”，不生成可独立检查的形式化证明证书。
12. **覆盖全部 Wolfram 返回类型与通用 `engine_object` 消费适配器**：v2 对未映射 `engine_object` 仅隔离归档（零消费适配器），按需逐步扩展公共 AST 或注册结构化适配器。
13. **Planner / LLM / LangGraph 多 Agent 编排**：属于后续上层系统。

**v2 工程极简边界（防过度设计）:**
- 不引入 ORM、事件总线或复杂投影框架：继续使用原生 `psycopg` 直白 SQL，在同一个短事务内写入 `record_acceptance_events` 并更新 `session_records` 投影。
- 不引入用户鉴权/RBAC 或分布式协调器。
- 非压缩 WXF（`8:`）流式解析器聚焦十余种核心单字节 token，代码精简、透明、可全覆盖单测。
- 规格是实现基线而非“纸面完备证明”，正确性由目标 Wolfram Engine 15.0 容器上的往返、算子与故障测试闭环验证。

## Decisions

### 1. 三对象 IR、JCS 规范化与三层内容哈希

- **`TaskRequest`**（`ir_version: "minerva.task/2"`，绑定固定 `canonicalization_version: "minerva.jcs/1"` 与 `defaults_version: "minerva.defaults/2"`）：
  - `task_id`（可选，缺省时生成 UUID；与 `session_id` 联合作为幂等键）
  - `session_id`（可为 `null`，用于无 Session 的独立算子测试）
  - `context`: `{revision?: int | null, symbols?: dict, local_assumptions?: list[AST]}`（缺省 `revision` 与显式 `null` 规范化为同一标记，表示“首次接纳时锁定最新 revision”）
  - `inputs`: `dict[slot_name, {"record_id": str}]`（仅允许固定 `record_id`，禁止 `"latest:alias"`）
  - `operator`: `{"id": "<ns>.<name>", "version": "1"}`
  - `arguments`: 算子强类型参数字典，通过 `{"input": "<slot_name>"}` 引用槽位
  - `evaluation`: `{arithmetic: "exact" | "approximate", working_precision?: int, tolerance?: str, seed?: int}`
  - `policies`: `{input_validity: "require_implied" | "narrow_scope", assumption_consistency: "require_satisfiable", generated_conditions: "preserve"}`
  - `publish`: `{"ports": list[str]}`
  - `limits`: `{wall_time_ms?, memory_mb?, output_bytes?, condition_total_ms?, condition_query_ms?}`（只能收紧，不得突破硬上限）
  - 严禁出现 `checks` 或 `define_function` 字段。
- **`ExecutionManifest`**（不可变持久化快照）：固化请求规范内容、固定 `canonicalization_version` / `defaults_version`、动态锁定的 `context_revision`、服务端收紧后的有效限额、全部输入 `(record_id, record_hash)`、原始共享假设/局部假设/算子条件义务/最终有效假设 $A_{\text{effective}}$、完整符号表与隔离 WL 符号映射、重建依赖列表、编译器与算子实现版本、Engine 版本、随机种子以及可完整还原的执行程序材料。
- **RFC 8785 (JCS) 与三层 SHA-256 哈希**（显式声明：哈希判定结构/字节身份，不判定数学等价）：
  1. `request_hash`：按该任务绑定的 `canonicalization_version` 与 `defaults_version` 展开与数据库状态无关的静态默认值（保留原始 `context.revision` 显式值或 `null`，且不因服务端动态收紧限额反向改写），经 JCS 计算 SHA-256；JSON 解码阶段拒绝重复键。
  2. `payload_hash`：对原始 WXF 字节（`engine_object` 或保留原始载荷时）或 JCS 规范化结构载荷计算 SHA-256。
  3. `record_hash`（两步法）：将 `payload_hash` 与 `kind`、`type`、`validity`、`relation`、`series_semantics`、`symbol_map` 及固定的 `reconstruction` 依赖 `(record_id, record_hash)` 列表组成 JCS 对象计算 SHA-256；**明确排除**可变的 `acceptance_status`、`acceptance_basis`、`checks` 与消费授权。

### 2. 闭合类型化 Minerva AST、空间语义与符号作用域

废除 v1 的 `{"head", "args"}` 与裸数组，公共 AST 严格限定为闭合节点集合：

| 类别 | JSON 形态 | 说明 |
|---|---|---|
| 整数 | `{"int": "123456789012345678901234"}` | 字符串存储，防 JSON 浮点截断 |
| 有理数 | `{"rational": ["1", "3"]}` | 规范约分分子/分母字符串 |
| 近似数 | 输入：`{"approx": {"value": "1.25", "precision": 16 \| "machine"}}`<br>输出：`{"approx": {"value": "...", "precision"?: str \| "machine", "accuracy"?: str}}` | 区分输入声明精度与输出无损 `precision`/`accuracy` 保真（支持非整数精度与近似零准确度） |
| 常量 | `{"const": "pi" \| "e" \| "i" \| "inf" \| "neg_inf" \| "complex_inf" \| "true" \| "false"}` | 精确数学常数与布尔常量 |
| 域 | `{"domain": "reals" \| "complexes" \| "integers"}` | 仅用于域声明与量词域 |
| 符号 | `{"sym": "sym_delta"}` | 必须在上下文符号表声明 |
| 形参 | `{"param": "u"}` | 仅允许出现在 `kind: "function"` 函数体内 |
| 解分支局部参数 | `{"branch_param": "c_1"}` | 仅引用所在 `solution_set` 分支的 `branch_parameters`（`integration_constant` 或 `arbitrary_function`） |
| 槽位引用 | `{"input": "energy"}` | 仅允许出现在 `TaskRequest.arguments`，必须命中 `inputs` |
| 受控构造 | `{"call": "<op>", "args": [...]}` | 仅允许注册纯数学构造（禁止任意 Wolfram 符号） |
| 函数应用 | `{"apply": {"func": {"input": "..."} \| {"sym": "..."} \| {"branch_param": "..."}, "args": [...]}}` | 覆盖已定义纯函数、未知函数符号（ODE/PDE）与 PDE 任意函数参数 `F(y)` |
| 函数导数求值 | `{"derivative_at": {"func": {"sym": "sym_u"}, "orders": [1, 0], "args": [x0, t0]}}` | 严格区分于表达式求导 `diff`，映射 `Derivative[1, 0][u][x0, t0]` |
| 列向量 / 行向量 | `{"vector": [...], "space_id"?: ..., "basis"?: ...}`<br>`{"row_vector": [...], ...}` | 禁止空向量（$n \ge 1$）；`vector` 默认列向量坐标 |
| 矩阵 | `{"matrix": [[...]], "domain_space_id"?: ..., "domain_basis"?: ..., "codomain_space_id"?: ..., "codomain_basis"?: ...}` | 禁止空矩阵（$m, n \ge 1$，阶数 ≤ 64）；方阵自同态允许简写 `space_id`/`basis` |
| 分段 | `{"piecewise": {"branches": [{"expr": AST, "condition": AST}, ...], "default": AST}}` | 保留各分支局部条件，绝不合取进全局 `validity` |

- **受控 `call` 白名单分组**：
  - 算术与代数：`add`, `sub`, `neg`, `mul`, `div`, `pow`（恒为主值幂）, `surd`（显式实根）, `sqrt`（主值）, `abs`, `sign`, `re`, `im`, `conjugate`, `factorial`
  - 线性代数：`matmul`, `transpose`, `dagger`（`transpose`/`dagger` 仅执行坐标操作；v2 物理内积约定标准欧氏/Hermitian 内积且对应基底为正交归一基）
  - 初等/特殊/广义函数：`sin`, `cos`, `tan`, `sec`, `csc`, `cot`, `asin`, `acos`, `atan`, `sinh`, `cosh`, `tanh`, `sech`, `csch`, `coth`, `exp`, `log`, `gamma`, `bessel_j`, `dirac_delta`, `heaviside_theta`, `unit_step`
  - 表达式求导与关系逻辑：`diff(expr, var, order)`、`eq`, `neq`, `gt`, `ge`, `lt`, `le`, `element`, `and`, `or`, `not`
  - `algebra.substitute` 替换规则使用显式结构化参数 `rules: [{"target_sym": "sym_x", "replacement": AST}, ...]`（默认同时、捕获规避替换已声明符号），不向普通 AST 暴露任意 `Rule`。
- **空间/基底校验规则**：若两对象声明了不同 `space_id`，即使 `basis` 均为 `null` 也直接拒绝；基底为 `null`（未知）时绝不凭尺寸相同认为与已声明基底兼容；仅允许“双方均无空间/基底标注的纯坐标线代”或“空间与基底显式匹配”。
- **无下划线隔离 WL Context 与词法作用域栈**：
  - Wolfram 符号名中下划线具模式语法意义，因此内部隔离符号统一使用独立子 Context 且**不含下划线**：`Minerva\`S\`s0`（声明符号）、`Minerva\`P\`p0`（纯函数形参）、`Minerva\`Q\`q0`（量词/积分/极限绑定变量）、`Minerva\`G\`g0`（`DSolve` `GeneratedParameters` 生成的分支参数）。
  - 编译器维护词法作用域栈，为每个绑定位置分配唯一内部符号并执行捕获规避替换；反解析时将局部参数恢复为 `param` / `branch_param`，不污染全局符号表。

### 3. 非压缩 WXF 双向语义编解码、精确单层 `HoldComplete` 传输与安全审计

1. **职责分工**：
   - `wolframclient`（宿主机纯 Python 依赖）：**仅**用于构造 WL 对象（`wl` / `System`）与导出非压缩 WXF（`export(..., target_format="wxf")`）；**禁用**其默认 `WXFConsumer` 做安全审计（避免 `Rule`/`RuleDelayed` 等结构坍缩）。
   - `minerva.ir.wxf_reader`（自研无坍缩流式 WXF 解析器）：直接读取非压缩 WXF（`8:`）字节流，构造保真不可变节点（区分 `WLRule` vs `WLRuleDelayed`、`WLAssociation`、带完整 Context 的 `WLSymbol`、复合 Head `WLFunction`、`WLBigInteger`、`WLBigReal`、`WLPackedArray`/`WLNumericArray`）。
     - **系统符号编码规范化**：严格按 WXF 规范，名称中不含 `` ` `` 的 Symbol 规范化为 `System\`<name>`，含 `` ` `` 的必须匹配完整 Context；绝不只按末段名称匹配（防止 `Global\`HoldComplete` 绕过），也不拒绝省略 `System\`` 的合法原生系统符号。
     - **拒绝压缩与分配前防 DoS 限额**：首版直接拒绝压缩 WXF（`8C:`）；所有限额均为可配置服务参数（初始值：HTTP Body / 原始 WXF ≤ 1 MiB、嵌套深度 ≤ 64、结构节点数 ≤ 50,000、数组声明元素内存 ≤ 8 MiB、错误文本上限），在 Base64 解码前与数组/节点分配前即拦截，节点数与 packed array 元素数分别计数。
2. **精确单层传输 `HoldComplete` 协议（`minerva.runtime/2`）**：
   - **请求方向（`0 → 1 → 0`）**：宿主机可信编译器将受限数学数据嵌入固定控制模板，导出 **0 层**传输 `HoldComplete` 的 `8:` WXF 发往 `POST /eval`（`/eval` 仅面向可信 Worker，不把用户输入 WXF 直接当作可信程序）。容器内 `BinaryDeserialize[bytes, HoldComplete]` 生成精确 1 层 `HoldComplete[program]`，剥离精确 1 层并在内层 `TimeConstrained` 中求值。
   - **响应方向（`1 → 0`）**：容器内必须用词法代入把**实际结果包**放进 `HoldComplete`，避免序列化变量名 `res`：
     ```wolfram
     With[{value = res},
       BinarySerialize[HoldComplete[value], PerformanceGoal -> "Speed"]
     ]
     ```
     容器检查输出字节头为 `8:`（否则报协议错误），返回 `{"status": "ok"|"error", "wxf_base64"?: "...", "engine_version"?: "...", "error_code"?: "...", "error"?: "..."}`（**移除 `display` 字段**；`status: "ok"` 仅表示运行时成功返回结果包，不代表数学接纳）。宿主机 `wxf_reader` 校验 `8:` 头、外层规范化后为 `System\`HoldComplete`、**恰好 1 个参数**且内部为约定结果 `Association`（0 层、双层、多参数或 `Global\`HoldComplete` 一律判协议错误，绝不循环 `ReleaseHold`）。
   - **全路径外部截止时间与销毁**：`wolfram-pool` 的外层线程截止时间覆盖解码、执行、序列化与清理全过程，并在成功、错误、超时与客户端断开全路径保证 `terminate()` + `kill` 销毁并异步补新。
3. **`engine_object` 三权分离与宿主机展示**：
   - **归档 / 展示 / 执行严格分离**：未映射对象以原始 WXF `BYTEA` 归档为 `kind: "engine_object"`，v2 服务端适配器注册表对其默认开放**零消费适配器**（禁止载荷自声明 `allowed_consumers`，禁止放行全部 `System\``）。
   - **全部展示文本在宿主机 Python 生成**：已映射 AST 根据符号表 `display_name`（经安全转义，不当作原始 LaTeX 注入）生成 LaTeX 与纯文本；未知 `engine_object` 仅由 Python 从结构树生成有界摘要与元数据，绝不发回 Kernel 做 `TeXForm`；展示生成失败降级为“暂无预览”，绝不丢弃已完成的计算结果。

### 4. 13 个命名空间算子、级数白名单与分层状态模型

登记表 `backend/registry/operators.yaml` 声明 13 个 `(id, version: "1")` 算子（保留 `diffeq.ode` 与 `diffeq.pde`）：
`algebra.simplify`、`algebra.substitute`、`algebra.solve`、`calculus.differentiate`、`calculus.integrate`、`calculus.series`、`calculus.limit`、`calculus.extrema`、`linalg.linear_solve`、`linalg.eigensystem`、`diffeq.ode`、`diffeq.pde`、`transform.fourier`。

- **级数语义与克制下游白名单（`series_semantics`）**：
  - 区分 `analytic_taylor` / `formal_power_series` / `asymptotic_big_o`（三种不同数学解释，非线性等级）。
  - `calculus.series@1` 默认保守产出 `asymptotic_big_o`；`analytic_taylor` 仅由服务端按小范围正面解析规则授予（多项式、展开点已证明非零的有理式、在满足避支割邻域条件下组合的已注册解析函数，或显式依赖用户声明的解析假设），绝非客户端自由标签。
  - `algebra.simplify@1` 对 `series` 输入走专门受限路径：只允许加、减、乘与系数化简，要求同变量、同展开点且存在**共同局部趋近邻域**（非仅在远离展开点处有交点），禁止除法/复合/根式变换，返回后校验 `SeriesData` 语义与余项完整。
  - `calculus.limit@1` 仅对 `analytic_taylor` 或已证明余项在展开点消失的 `asymptotic_big_o` 允许展开点极限（可合法输出精确标量），**拒绝** `formal_power_series`。
  - v2 **拒绝**对 `kind: "series"` 直接执行 `calculus.differentiate@1` 与 `algebra.substitute@1`。
- **方程/微分方程解集（`solution_set`）**：
  - 确定解集为空（如实域 $x^2+1=0$）产出正式记录 `kind: "solution_set", branches: []` + `solver_outcome: "empty_solution_set"`，与求解器未求出（`no_symbolic_solution_found` / `unevaluated`）严格区分。
  - `diffeq.ode`/`diffeq.pde` 通过 `GeneratedParameters -> Minerva\`G\`g` 捕获 `DSolve` 生成的常数 `g[k]` 与 PDE 任意函数 `g[k][...]`，分别映射为分支局部 `branch_parameters`（`integration_constant` / `arbitrary_function` + arity）并在解体内用 `branch_param` / `apply` 显式引用；超出支持结构的复杂输出按规则退回 `engine_object`。
- **`linalg.eigensystem@1`**：按重数归组 `[{eigenvalue, multiplicity, eigenspace_basis}]`，显式标注 `ordering: "unordered"`、`normalization: "unspecified"`、`phase_fixed: false`。
- **分层状态与记录级接纳投影**：
  - `execution_status`: `succeeded` | `precondition_blocked` | `validation_failed` | `timed_out` | `resource_exceeded` | `engine_failed`（`insufficient_parameters` 置于结构化 `reason_code`）。
  - `solver_outcome`: `computed` | `empty_solution_set` | `no_symbolic_solution_found` | `unevaluated`（替代过度宣称的 `no_closed_form`）。
  - `output_commit_status`: `committed` | `not_committed`（明确仅表示是否提交了数学输出记录，而非任务/Manifest 是否入库）。
  - 记录级 `acceptance_status`（`accepted` | `rejected` | `needs_review`）与服务端分配的 `acceptance_basis`（`input_definition` | `declared_assumption` | `verification_passed`）：无输出记录时不伪造记录级接纳状态；`verification_checks` 通过 `verification_check_subjects` 绑定全部参与比较的 `(record_id, record_hash, role)`；`record_acceptance_events` 追加记录 `policy_version` 与 `check_ids` 并同步更新记录投影。

### 5. 有界 CAS 三态条件判定引擎与同 Kernel 四阶段组合执行

1. **统一逻辑查询与健全分层**：
   - `check_satisfiable(formula, symbol_domains, budget)` 求解 $\operatorname{SAT}(A)$ → `satisfiable` / `inconsistent` / `unknown(reason)`。
   - `check_implied(assumptions, obligation, symbol_domains, budget)` 在 $A$ 一致后求解 $\operatorname{SAT}(A \land \neg D)$ → `implied` / `not_implied` / `unknown(reason)`。
   - Python 快速通道仅用健全规则（`SAT(True)`、顶层合取含 `False`、$D$ 为 $A$ 的完整顶层合取项）；Wolfram 侧使用显式域量化的 `Resolve` / `Reduce` / `FindInstance`（仅在正常完成且无超时/报错/未求值时将 `{}` 视为无解），**剥夺 `FullSimplify` 普遍证明资格**。
2. **逐分支、逐作用域的化简前 AST 定义域提取**：
   - 普通严格求值算术节点组合子表达式定义域（`div` 分母非零、`pow` 负指数底数非零 + 主值分支语义、`surd` 显式实根、`log` 避零/实域正、`tan`/`sec` 等列明对应奇点规则）；`piecewise` 保留分支守卫（如 $1/x\ (x\ne 0), 0\ (x=0)$ 绝不误加全局 $x\ne 0$）；函数体定义域保留在形参作用域；未覆盖构造显式报 `unknown` 而绝不默认处处有定义。
3. **算子专属证明义务与联合 `narrow_scope`**：
   - `algebra.substitute`：同时捕获规避替换 $Q = D_r[\sigma]$ + 替换项定义域；`calculus.integrate`（实数定积分）：闭区间全覆盖 $\forall t\,(a \le t \le b \Rightarrow D_r(t, \mathbf p))$；`calculus.limit`：趋近方向去心邻域；`calculus.series`：对应 `series_semantics` 与方向邻域。
   - `narrow_scope` 构造联合公式 $A_{\text{effective}} = A_{\text{task}} \land \bigwedge_i Q_i$ 并检查联合可满足性，通过后同时用于主算子、Manifest、输出 `validity` 与核查。
   - 提取并检查顶层、嵌套及解分支的 `ConditionalExpression[expr, C]`（在对应作用域校验 $A_{\text{effective}} \land C$ 可满足性）。
4. **单次干净 Kernel 内四阶段组合 WXF 程序**：
   - 宿主机可信编译器将四阶段组装为带早退分支的单次组合 WL 程序（`Block[{$Assumptions = True}, TimeConstrained[...]]` 保证条件判定不受 `$Assumptions` 污染，受总条件子预算 15s / 单查询 5s 约束，阻断则早退不跑主算子），经单次 `/eval` 执行，宿主机收到 WXF 后做最终权威解析与接纳判定。

### 6. PostgreSQL Harness 存储（10 表）、幂等顺序与重试分离

采用原生 `psycopg` 管理 10 张直白表结构：
1. `sessions` (`session_id`, `status`, `current_context_revision`, `created_at`, `closed_at`)
2. `context_revisions` (`session_id`, `revision`, `symbols_json`, `assumptions_json`, `aliases_json`, `created_at`, PK `(session_id, revision)`) —— `expected_revision` 乐观锁 CAS。
3. `tasks` (`session_id`, `task_id`, `canonicalization_version`, `defaults_version`, `request_hash`, `manifest_id`, `execution_status`, `solver_outcome`, `output_commit_status`, `result_json`, `created_at`, `updated_at`, UNIQUE `(session_id, task_id)`)
4. `execution_manifests` (`manifest_id`, `session_id`, `task_id`, `context_revision`, `manifest_json`, `content_hash`, `created_at`)
5. `attempts` (`attempt_id`, `session_id`, `task_id`, `manifest_id`, `attempt_number`, `execution_status`, `diagnostics_json`, `started_at`, `finished_at`)
6. `session_records` (`record_id`, `session_id`, `kind`, `type_json`, `payload_json`, `payload_wxf` `BYTEA` nullable, `payload_hash`, `record_hash`, `validity_json`, `relation_json`, `series_semantics`, `acceptance_status`, `acceptance_basis`, `manifest_id`, `display_json`, `created_at`)
7. `record_dependencies` (`record_id`, `depends_on_record_id`, `dependency_kind` CHECK IN (`'reconstruction'`, `'provenance'`), PK `(record_id, depends_on_record_id, dependency_kind)`)
8. `verification_checks` (`check_id`, `session_id`, `manifest_id`, `attempt_id`, `operator_id`, `method`, `method_version`, `proposition_json`, `assumptions_json`, `status`, `evidence_kind`, `scope`, `numeric_config_json`, `diagnostics_json`, `created_at`)
9. `verification_check_subjects` (`check_id`, `record_id`, `record_hash`, `role`, PK `(check_id, record_id, role)`)
10. `record_acceptance_events` (`event_id`, `session_id`, `record_id`, `record_hash`, `acceptance_status`, `acceptance_basis`, `policy_version`, `check_ids_json`, `created_at`)

**严格执行顺序（幂等优先 + 重试分离 + 无长事务）**：
1. 有界解析 JSON（拒绝重复键），检查 `session_id` 存在且未关闭。
2. 读取最小请求头（`ir_version`、`session_id`、`task_id`），查询 `tasks` 是否已存在 `(session_id, task_id)`：
   - **命中**：按该已有任务固定的 `canonicalization_version` 与 `defaults_version` 计算本次 `request_hash`：相同则**直接返回已有任务状态/结果（即使原任务失败，也不新建 `Attempt`）**；不同则抛 `IDEMPOTENCY_CONFLICT`。
   - **未命中**：进入完整静态校验（失败直接返回 `validation_failed` 且不占幂等键）。
3. 在 `REPEATABLE READ` 短事务内锁定 `context_revision`、按 `role="premise"` 解析全部输入记录（四重门控 + 跨 Session 隔离）并仅加载 `reconstruction` 依赖，持久化不可变 `ExecutionManifest`、`tasks` 登记与首条 `Attempt`，**立即提交并释放事务**。
4. 在无数据库事务状态下通过 `wolfram-pool` 执行组合 WXF 程序。
5. 宿主机流式反解析与展示生成后，开启单个短事务原子提交输出记录、`record_dependencies`、`verification_checks`、`verification_check_subjects`、`record_acceptance_events`（同事务更新投影）、`attempts` 与 `tasks`；失败/阻断未产候选记录时只更新 `attempts`/`tasks`（`output_commit_status = "not_committed"`，仍保留幂等键）。
6. 显式重试：`worker.retry(session_id, task_id)` 仅允许瞬态失败（`timed_out` / `engine_failed` 等，禁止确定性 `precondition_blocked`）复用原 `ExecutionManifest` 新建 `Attempt` 执行一次。

**非计算写入入口**：
- `Harness.create_context_revision(session_id, *, expected_revision, symbols, shared_assumptions, aliases=None)`
- `Harness.register_record(session_id, *, context_revision, kind, payload, type_spec, validity=None)`（不含 `alias?`；服务端自动分配 `acceptance_basis = "input_definition"`，提取纯函数 `free_symbols` 与已接纳的 `reconstruction` 依赖，禁止调用方自填核查或解析标签）。

### 7. 代码模块规划

```text
backend/src/minerva/
├── ir/
│   ├── __init__.py       # 公共导出与 IRError
│   ├── canonical.py      # RFC 8785 (JCS) 规范化、重复键拒绝与三层 SHA-256 哈希
│   ├── models.py         # TaskRequest / ExecutionManifest / TaskResult / Record / AST / Type 模型
│   ├── validator.py      # 闭合白名单、类型/空间/基底、分支作用域定义域提取、五维预算与级数白名单
│   ├── wxf_reader.py     # 自研无坍缩非压缩 WXF 流式解析器（系统符号归一化 + 分配前防 DoS 限额）
│   ├── unparser.py       # Minerva AST/Record -> WL 对象（无下划线子 Context + 作用域栈）+ WXF 编码
│   ├── parser.py         # WXF 结构树 -> Minerva AST/Series/Eigensystem/SolutionSet/engine_object
│   └── display.py        # 宿主机安全转义 LaTeX/纯文本与未知 engine_object 结构摘要（失败降级）
├── registry/
│   └── __init__.py       # 命名空间 (id, version) 登记表、端口/条件/级数/适配器契约
├── worker/
│   ├── __init__.py       # Worker.run / Worker.retry 编排
│   ├── conditions.py     # Python 健全快速通道 + SAT(A)/SAT(A∧¬D) + 算子证明义务 + 联合 narrow_scope
│   └── programs.py       # 纯 WL 对象组装四阶段组合程序与 13 算子求值/核查模板
├── harness/
│   └── __init__.py       # PostgreSQL 10 表、CAS 上下文、register_record、双依赖图、幂等与读取角色
├── runtime/
│   ├── client.py         # minerva.runtime/2 非压缩 Base64 WXF 客户端
│   └── pool.py           # 内存池抽象（单测注入）
└── api/
    └── __init__.py       # FastAPI 只读名录（不导入 runtime，与登记表严格同步）
```

## Risks / Trade-offs

- **[Wolfram Engine 15.0 上 WXF `With` 封装、系统符号编码与 `BigReal` 精度字段的实机细节差异]** → 通过在真实 `wolfram-pool` 容器上执行 6 条必验往返/协议测试（`res = 2` 封装、系统 vs 非系统 Context、0/2/多参数 Hold 拒绝等）及 13 算子测试直接验证，不依赖纸面推演。
- **[自研流式 WXF 解析器需完整覆盖 Wolfram 输出的实际 token 类型]** → 首版聚焦非压缩 `8:` 核心 token（含 `BigInteger`、`BigReal`、`PackedArray`、`NumericArray`、`Association`、`Rule`/`RuleDelayed`、`Symbol`、`Function`、`String`、`Integer8/16/32/64`、`Real64`），遇到未识别/压缩 token 立即确定性报协议错误。
- **[复杂非线性或超越条件在 `Resolve`/`FindInstance` 上可能超时或未求值]** → 独立条件子预算（15s/5s）+ 严格编码为 `unknown(reason)` 阻断默认严格路径，宁可保守阻断也不假阳性放行。
- **[全面破坏性重构影响全部既有代码与测试]** → 当前处于开发期无历史数据，按 8 组依赖顺序逐层落地并全量跑通离线单测与真实 PostgreSQL + Wolfram 容器集成测试。

## Migration Plan

1. 在 `backend/pyproject.toml` 添加 `wolframclient` 并更新 `backend/uv.lock`（仅用其 WL 构造与非压缩 WXF 编码）。
2. 升级并重建 `deploy/wolfram-pool` 容器（`docker compose up -d --build`）启用 `minerva.runtime/2` 精确单层 `HoldComplete` 非压缩 WXF `/eval` 协议。
3. 重建开发与测试 PostgreSQL Schema 为 v2 10 表模型。
4. 更新 `backend/registry/operators.yaml`、后端全部模块与分层测试套件，跑通全量 `uv run pytest` 验收。
