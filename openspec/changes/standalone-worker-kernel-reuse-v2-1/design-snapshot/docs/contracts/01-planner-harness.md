# Gap 1：Planner ↔ Session Harness

本文定义完整计算会话服务的行为：上下文与记录管理、任务准入、提交、查询、恢复和受控复核。Planner 或开发者调用方通过此边界使用计算能力。操作名称表示语义，尚未冻结的服务信封与错误编码在待补充表中列出。

## 1. 职责与范围

Planner 提交计算意图、读取观察结果并决定下一步；Harness 管理 Session、上下文版本、记录、任务准入与提交状态。

本边界使用 TaskRequest 和 TaskResult，分别携带其 schema 标识。表达式与数学对象复用 [数学 IR](../mathematics/ir.md)，算子使用 [算子契约](../mathematics/operators.md)。Planner 不提交 WXF 或 kernel 进程标识。

## 2. 会话服务操作

以下名称表示语义操作，不预设 HTTP 路径或客户端方法名。

| 操作 | 输入与行为 | 返回内容 | 设计状态 |
| --- | --- | --- | --- |
| 创建 / 查询 / 关闭会话 | 建立持久计算范围；关闭后的会话只读 | Session 身份、状态、上下文版本 | 生命周期见 2.1；精确信封待补充 |
| 读取 / 更新上下文 | symbols、shared_assumptions、aliases；更新携带 expected_revision | 不可变的新 revision，或版本冲突 | 行为已定义，操作信封待补充 |
| 注册初始数学对象 | kind、payload、type、validity、重建依赖；函数须为受限纯数学定义 | 固定 record_id、内容身份、服务端接纳依据 | 注册语义已确定；统一服务信封待补充 |
| 查询算子 | 读取目录或指定算子版本；筛选能力不预设 | 受版本管理的参数、端口、条件与核查契约 | 目录内容已确定；服务信封待补充 |
| 提交任务 | TaskRequest | TaskResult 或已存在任务的状态 | 核心信封已定义 |
| 查询任务 / 执行历史 | 固定任务身份 | 当前状态、Manifest 与 Attempt 摘要、结果引用 | 观察与查询 schema 待补充 |
| 读取记录 | 固定 record_id 和读取角色 | 数学 payload、条件、证据及依赖信息 | 内容已定义，投影与分页待补充 |
| 显式重试 | 已失败任务的固定身份 | 新 Attempt 的状态；复用原 Manifest | 重试原则已定义，错误分类待补充 |
| 追加核查 / 更新接纳投影 | 固定的候选与比较对象、受版本管理的核查操作 | 新的证据与接纳事件 | 追加证据原则已确定；独立复核信封及最小方法集待定 |

ProblemSpec 描述整个研究问题，位于 Planner 输入端。它不替代这些会话操作，也不扩大单个 Task 的执行能力。

### 2.1 会话生命周期

会话创建后允许写入，关闭后保留历史并只允许读取。关闭不删除记录、撤回结论或终止其他 Session 的 kernel 请求。

- 新上下文、初始对象、任务、显式重试和追加核查都需要可写会话。
- 存在已接纳但尚未结束或待恢复的执行时，关闭返回“会话忙”，不隐式取消或遗弃任务。活动判定与关闭、任务准入使用同一并发约束。
- 关闭成功后可继续查询上下文、记录、证据和任务历史。相同请求的重复提交若只读取既有结果，不产生新写入。
- 重复关闭已关闭会话是幂等操作。重新开放会话不属于当前服务契约。
- 会话状态持久保存，独立于调用进程和 kernel 的存活。

具体状态编码、返回信封和错误码在 PH-01 / PH-03 定稿，以上行为不依赖 HTTP 路径或后台调度器。

## 3. TaskRequest

### 3.1 字段

| 字段 | 类型 | 必填 / 默认 | 语义 |
| --- | --- | --- | --- |
| `ir_version` | 字符串 | 必填 | TaskRequest 的 schema 标识；具体值由 OpenSpec 固定 |
| `task_id` | 字符串或 null | null | 缺省时生成；与 session_id 一起标识任务 |
| `session_id` | 字符串或 null | null | 会话操作使用实际 Session；独立执行由 Gap 2 的调用方提供完整输入 |
| `context` | 对象 | 空上下文 | 见下文 |
| `inputs` | 槽名 → `{record_id: string}` | `{}` | 固定记录引用 |
| `operator` | `{id: string, version: string}` | 必填 | 一次调用一个已注册算子版本 |
| `arguments` | 参数名 → 参数值 | 必填 | 数学项使用 IR AST，控制项按算子契约编码 |
| `evaluation` | 对象 | `arithmetic=exact` | 计算设置，见 3.3 |
| `policies` | 对象 | 见 3.4 | 输入成立条件和生成条件策略 |
| `publish` | `{ports: string[]}` | 必填 | 非空，端口必须由该算子声明 |
| `limits` | 对象 | 见 3.5 | 请求预算，只能收紧上限 |

拒绝未知字段、未知算子、未知参数及未注册端口。请求不能携带 `checks`、`define_function` 或原始 Wolfram 代码。多步推导由多个 Task 及其记录依赖表达。

### 3.2 上下文与引用

`context` 的字段为 `revision: integer|null`、`symbols: object`、`local_assumptions: Expr[]`，默认分别为 null、`{}`、`[]`。

- 有 Session 时，显式 revision 必须存在；省略或 null 表示首次接纳时锁定当前 revision。重复提交和重试不重新解释为更新后的版本。
- Session 的版本冻结 symbols、shared_assumptions 和 aliases。任务内 symbols 不用于覆盖会话符号表。
- local_assumptions 只作用于本次任务，不修改共享假设。
- 无 Session 的请求使用内联符号与假设；不能凭空解析会话记录引用。独立执行时由 Gap 2 的调用方提供完整材料。
- `inputs` 仅接受固定 record_id，禁止 `latest:H` 等动态别名。别名应先解析为固定身份。
- AST 的 `{"input":"slot"}` 引用槽名；这个节点不是记录 payload。

```json
{
  "ir_version": "<task_schema>",
  "task_id": "task_next",
  "session_id": "session_example",
  "context": {"revision": 1},
  "inputs": {"previous": {"record_id": "rec_previous"}},
  "operator": {"id": "algebra.simplify", "version": "<operator_contract>"},
  "arguments": {
    "expression": {"call": "add", "args": [{"input": "previous"}, {"int": "1"}]}
  },
  "publish": {"ports": ["result"]}
}
```

以上为 JSON 模板，尖括号值须替换为规格与 Registry 声明的兼容标识；会话、context revision 和记录 ID 必须由先前操作建立。

### 3.3 计算设置

| 字段 | 值 / 默认 | 约束 |
| --- | --- | --- |
| `arithmetic` | `exact` / `approximate`，默认 exact | 表达计算意图，不允许把近似输入伪装成精确数据 |
| `working_precision` | 整数或 null | 尚未支持的显式配置必须拒绝；受支持算法的工作精度不得超过 64 |
| `tolerance` | 数值字符串或 null | 尚未支持的显式配置必须拒绝；不授权绕过必需核查或任意放宽标准 |
| `seed` | 整数或 null | 尚未支持的显式配置必须拒绝；受支持随机过程必须记录实际设置 |

当前执行契约使用版本化默认数值与核查策略；显式请求尚未支持的 working_precision、tolerance 或 seed 在 prepare 阶段拒绝，不能接受后忽略。缺省 / null 不表示覆盖默认策略；实际策略与运行值进入 Manifest / Outcome。输入近似数自身携带的精度仍按共享 IR 处理。完整算法配置能力是明确后续工作，见 [路线图](../roadmap.md#明确保留的后续工作)。

### 3.4 条件策略

| 字段 | 值与默认 | 语义 |
| --- | --- | --- |
| `input_validity` | 默认 `require_implied`；可选 `narrow_scope` | 前者要求本次条件蕴含输入义务；后者将全部输入义务并入有效条件，并验证联合可满足性 |
| `assumption_consistency` | 仅 `require_satisfiable` | 条件矛盾或无法确认时阻断主计算 |
| `generated_conditions` | 仅 `preserve` | 保留并核查计算产生的条件 |

记录在 Harness 中的读取资格与数学条件检查共同构成准入：记录必须已提交、可作为前提、满足本次适用条件，并与算子种类 / adapter 契约兼容。

### 3.5 资源预算

| limits 字段 | 静态默认值及上限 | 单位 |
| --- | --- | --- |
| `wall_time_ms` | 120000 | 毫秒 |
| `output_bytes` | 1048576 | 字节 |
| `condition_total_ms` | 15000 | 毫秒 |
| `condition_query_ms` | 5000 | 毫秒 |

条件预算满足 `condition_query_ms ≤ condition_total_ms ≤ wall_time_ms`；省略的条件预算随更紧的上层预算收紧。解析请求身份使用固定版本的静态默认值；服务端进一步收紧后的有效值写入 Manifest，不反向改写请求身份。

有效预算必须为正值；入口拒绝零、负值、布尔值和超出硬上限的值，并按执行契约兑现配置。毫秒期限使用单调时钟，不向上取整放宽为整秒。排队、执行、清理和终止确认的期限分别遵守 Gap 3。当前不支持逐任务 memory_mb，显式提供该键即拒绝，也不展开其默认值；容器共享内存上限只作为服务级配置。

### 3.6 请求身份

`request_hash` 是原始 TaskRequest 按固定的 defaults_version 展开后，以固定的 canonicalization_version 规范化并计算的 SHA-256。算法见 [共享 IR](../mathematics/ir.md#71-规范化)。哈希输入包含两个版本标记及原始 task_id / session_id；身份计算先于动态上下文绑定。

| 项目 | 固定展开规则 |
| --- | --- |
| task_id / session_id | 缺省记为 null；随后生成的身份不回写原请求哈希 |
| context | revision 缺省或 null 均为 null；symbols 缺省为 `{}`；local_assumptions 缺省为 `[]` |
| inputs | 缺省为 `{}` |
| evaluation | 填入 arithmetic=exact；保留显式提供的值，不额外填入其余可选键 |
| policies | 填入 3.4 的三个静态默认值，再由显式值覆盖 |
| limits | 填入 3.5 的四个静态默认值，再由显式值覆盖；不生成 memory_mb |
| operator / arguments / publish | 保留通过请求校验的调用内容和数组顺序 |

除已明确的 context.revision 外，不把字段缺省与显式 null 一概视为相同。例如缺省 `limits.wall_time_ms` 与显式 null 在请求身份上不同，即使二者最终采用相同有效预算。对可选 evaluation 字段同理。改变这些规则必须演进 defaults / canonicalization 版本，不能静默修改既有任务的幂等身份。

客户端需要重复提交去重时，应提供并复用同一 task_id；每次都省略 task_id 不构成同一任务身份。锁定的 revision、解析后的输入和服务端收紧的预算写入 Manifest，不改变 request_hash。

## 4. TaskResult 与观察结果

| 字段 | 类型 / 要求 |
| --- | --- |
| `ir_version` | 必填，TaskResult 的 schema 标识；具体值由 OpenSpec 固定 |
| `task_id` | 已接纳任务的固定字符串身份 |
| `session_id`, `attempt_id`, `manifest_id` | 字符串或 null |
| `execution_status` | 必填，执行状态 |
| `solver_outcome` | 求解状态或 null |
| `output_commit_status` | 必填：committed / not_committed |
| `reason_code` | 字符串或 null |
| `outputs` | 端口 → 记录引用与摘要，默认 `{}` |
| `checks` | 核查摘要列表，默认 `[]` |
| `diagnostics` | 诊断列表，默认 `[]` |

| 状态维度 | 值 |
| --- | --- |
| `execution_status` | succeeded、precondition_blocked、validation_failed、timed_out、resource_exceeded、engine_failed |
| `solver_outcome` | computed、empty_solution_set、no_symbolic_solution_found、unevaluated |
| `output_commit_status` | committed、not_committed |
| 记录 `acceptance_status` | accepted、rejected、needs_review |

`output_commit_status` 只表示数学输出是否已提交，不表示 Task 或 Manifest 是否已有持久记录。核查通过、计算成功和数据库提交成功必须分别表达。

```json
{
  "ir_version": "<result_schema>",
  "task_id": "task_next",
  "session_id": "session_example",
  "attempt_id": "attempt_example",
  "manifest_id": "manifest_example",
  "execution_status": "succeeded",
  "solver_outcome": "computed",
  "output_commit_status": "committed",
  "outputs": {
    "result": {"record_id": "rec_result", "kind": "expression", "relation": "equivalent", "acceptance_status": "accepted"}
  },
  "checks": [
    {"check_id": "check_example", "status": "passed", "scope": "result", "evidence_kind": "symbolic"}
  ]
}
```

Planner 必须能够进一步取得 payload、validity 与核查证据，而不能只获得不可解释的记录 ID。完整观察投影、内容截断及分页规则待补充。未接纳请求的错误信封与处理中任务的状态查询信封也需单独定义，不能随意把非终态塞进终态枚举。

结果示例中的 `<result_schema>` 是兼容标识占位，使用前须替换。

### 4.1 Record view

Record 的数学内容与只读接纳投影使用以下字段：

| 字段 | 类型 / 默认 |
| --- | --- |
| `record_id` | 必填字符串 |
| `session_id` | 字符串或 `null`，默认 `null` |
| `kind` | 必填字符串；须属于契约规定的数学对象种类 |
| `type` | 对象，默认 `{}`；通用类型 schema 待补充 |
| `payload` | 必填对象，按种类解释 |
| `payload_hash`, `record_hash` | 必填字符串 |
| `validity` | 条件列表，默认 `[]` |
| `relation` | 字符串或 `null` |
| `series_semantics` | 字符串或 `null` |
| `acceptance_status` | `accepted` / `rejected` / `needs_review` / `null` |
| `acceptance_basis` | `input_definition` / `declared_assumption` / `verification_passed` / `null` |
| `manifest_id` | 字符串或 `null` |

数学内容、成立条件及其内容身份不可变；acceptance_status / acceptance_basis 是可随追加证据更新的只读投影，不进入数学内容哈希。依赖、证据与原始 WXF 的交付方式由 [Gap 2](02-harness-worker.md) 定义。

数学 payload 使用 [共享 IR](../mathematics/ir.md) 的对应种类。注册不会把普通等式自动提升为共享假设。上述字段是基础记录视图，不是包含全部依赖、证据和原始 WXF 的完整查询响应；服务投影在 PH-02 定稿。

### 4.2 观察与查询的内容要求

任务查询须区分“尚未结束”与 TaskResult 表达的执行结局，并能取得已登记的 Manifest、Attempt 历史及诊断。处理中、待恢复和请求未接纳的表示单独定稿，不扩充或复用现有终态值来假装已经完成。

记录查询必须提供数学 payload、内容哈希、validity、relation、接纳依据，以及关联的 checks / subjects 和两类依赖。列表或摘要可以限制返回量，但须标记截断、提供继续读取方式，不能让缺省证据被解释为检查通过。显示文本始终只是数学内容的只读投影。

观察结果须按 [跨任务证据范围规则](02-harness-worker.md#61-跨任务证据范围与接纳) 分别呈现本次检查结论与目标主张的支持范围，保留相关上游证据限制及继续查询入口。Planner 不能仅凭 accepted 或最后一条 symbolic 检查宣称整条推导已获全域证明；使用资格须满足对应用途的证据要求。

## 5. 持久身份、读取与重试

- Session 与 kernel 解耦。kernel 重启不影响已提交记录的身份和可读性。
- 更新共享上下文必须携带 expected_revision；冲突不能静默覆盖。
- 数学内容及其有效条件不可变；新增核查与接纳事件采用追加方式。
- `premise` 读取要求 accepted；`verification_subject` 可以读取未接纳候选用于检查，不赋予前提资格。
- 不允许跨 Session 隐式读取、引用或合并数学记录。
- 相同 `(session_id, task_id)` 和 request_hash 重复提交返回已有状态，不产生新 Attempt。
- 同一任务身份对应不同 request_hash 时返回 `IDEMPOTENCY_CONFLICT`。
- 显式重试只针对允许的瞬态失败，复用原 Manifest。改变条件、方法或参数应提交新任务。
- 同一 Task 至多成功提交一组输出。Pool 补充 kernel 不等于任务重试。

重试使用已确认清理的健康 kernel，故障实例必须淘汰。重试复用原 Manifest，不放宽输入资格；相同请求的重复提交只读取已有状态。

### 中断恢复

恢复由 Harness 根据持久事实决定，不依赖保留原 kernel，也不默认自动重试：

| 可确认的事实 | 恢复行为 |
| --- | --- |
| 输出事务已提交 | 返回既有 TaskResult；不再执行或重复创建记录 |
| Manifest / Attempt 已登记，但未取得确定的执行结局 | 对外显示尚需恢复的状态；先确认原执行是否已结束 |
| 有完整、可信并与 Manifest 关联的执行结果 | 重新检查提交资格后，通过同一原子提交路径处理 |
| 原执行已终止且结果不可恢复 | 记录中断及原因；按瞬态失败规则允许显式重试原 Manifest |
| 无法确认原执行是否结束 | 保持待恢复，不启动可能与之重叠的新 Attempt |

宿主失去响应不能被当作“数学计算从未发生”。没有完整结果时不创建部分数学输出，恢复失败也不修改之前的记录。是否持久暂存 Outcome、执行确认方式及精确状态编码在 PH-03 / HW-04 定稿。

### 复核的设计边界

追加核查必须绑定固定 `(record_id, record_hash, role)` subjects、方法版本、适用条件和接纳策略版本。已有候选可以作为 verification_subject，不能借此绕过普通 Task 的 premise 准入。13 个计算算子不自动具备“核查任意候选”的接口；PH-05 须明确可执行的复核方法与交接方式。

上游接纳状态变化不等于所有下游数学命题为假。Harness 记录受影响的依赖和复核原因，按已定规则决定后续使用资格；自动级联改成 rejected、后台重算和旧证据覆盖均不作为默认方案。具体传播规则仍属 PH-05。

## 6. 待补充

| 编号 | Gap to fill | 必须回答的问题 |
| --- | --- | --- |
| PH-01 | 完整服务操作 schema | 创建、关闭、上下文更新、注册、查询和重试的请求 / 响应、命名与版本是什么？ |
| PH-02 | 观察与读取投影 | Planner 每步得到哪些数学内容、证据与截断标记？如何区分本次检查与目标主张的支持范围，并查询相关上游证据限制及剩余内容？ |
| PH-03 | 非终态与请求错误 | 未接纳、执行中、关闭后和进程恢复后的状态如何表达？错误信封如何与 TaskResult 区分？ |
| PH-04 | 计算设置与预算交接 | 未支持配置明确拒绝；服务信封如何向 Planner 交付能力范围和版本化默认策略？ |
| PH-05 | 追加核查与失效传播 | 如何提交受控核查？接纳投影改变后如何阻断或标记下游记录？ |
| PH-06 | Planner 的服务使用协议 | 后续自主规划如何将 ProblemSpec 转为有限步骤、消费观察、实施停止规则？此项不阻塞开发者调用会话服务。 |

## 7. 验收场景

1. 上下文从 revision 1 更新到 2 后，旧任务的重复提交和重试仍使用原冻结版本。
2. 带局部条件的任务不会污染下一任务或共享上下文。
3. rejected / needs_review 记录可以作为核查对象读取，但不能作为已成立前提使用。
4. 重复提交不重复计算；显式重试不重新绑定最新记录；并发提交不产生两份有效输出。
5. Planner 能从结果引用查询到对应数学内容、适用条件和证据，不能把未提交或未核查对象当作已证明结果。
6. 可写会话关闭后历史仍可查询，新的写入被拒绝；存在活动执行时关闭失败且不遗弃任务。
7. 执行登记后、求值期间和输出提交后的中断均可查询和恢复；已提交结果不会被再次执行或重复提交。
8. 查询摘要截断时有明确标记，调用方能继续取得完整数学内容、条件和证据。
9. 数值候选经下游符号化简后，观察结果同时展示局部符号等价与原始主张的数值支持范围；追加独立核查后，只更新其实际覆盖的支持结论，历史查询仍可复原此前依据。
