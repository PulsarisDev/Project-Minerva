# Minerva 设计文档

本目录维护系统的最新目标设计，覆盖共享数学契约、独立 Worker、常驻 Wolfram Pool，以及持久的 Session Harness 服务。Planner 的职责边界保留在架构中，自主规划能力属于后续扩展。

设计描述系统应如何工作。roadmap 按版本组织交付目标与依赖；其余文档统一维护最新设计，不并列保留多套版本说明。实现进度、兼容迁移和历史差异由 OpenSpec 追踪。

## docs 与 OpenSpec 的关系

依赖方向为 **最新设计 → OpenSpec 变更规格 → 实现与验收**。

| 位置 | 职责 |
| --- | --- |
| docs/architecture.md、docs/mathematics/、docs/contracts/ | 定义最新架构、共享数学语义和层间契约 |
| docs/roadmap.md | 按版本组织交付目标、依赖和验收，包括必要的小版本 |
| openspec/specs/ | 保存已纳入主线的规范基线 |
| openspec/changes/ | 追踪设计快照、版本、规格差异、兼容方案、实施任务与验收记录 |
| 代码与验证结果 | 落实规格并提供完成证据 |

### 工作规则

1. 先在 docs 更新设计。OpenSpec 基于最新设计与主线规格之间的差异生成 change，记录采用的文档路径及可复现快照；可以引用 Git 提交，也可以随 change 保存所需内容与哈希。
2. 同一设计只维护一处完整定义。OpenSpec 引用固定的设计快照，并明确本次行为变化及验收场景，不依赖未来会继续变化的浮动文档内容。
3. 实现依据本次 change 与未被修改的主线要求。设计继续演进时，先更新受影响的 change 及任务，再调整实现；已有交付不因 docs 更新而自动改变。
4. 完成变更后同步主线规格并归档实施记录。设计文档保持最新设计，roadmap 维护版本规划；具体发布历史和实施记录保存在 OpenSpec。
5. 明确标为“待定”的项仍是设计空缺。OpenSpec 应把它列为需定稿的依赖，不把概念名称、示意流程或内容清单直接当成完整 API schema。

### 文档与数据中的标识

roadmap 保留交付版本编号；其余文档不写死发布、协议、算子或核查方法的版本号。`ir_version`、`protocol_version`、`operator.version`、`method_version`、`policy_version`、`engine_version` 等兼容与重放字段保留；具体标识、兼容范围和迁移由 OpenSpec 固定。JSON 模板中的 `<task_schema>`、`<result_schema>`、`<operator_contract>` 必须替换为相应规格或 Registry 声明的值后使用。

Session 的 `context.revision` 是不可变上下文的数据身份，仍需保存和比较。WXF 的 `8:` 与 `8C:` 是解析器识别的字节头，属于传输约束。

## 文档结构

```text
docs/
├── README.md
├── architecture.md
├── contracts/
│   ├── 01-planner-harness.md       # Gap 1：会话、逻辑任务与观察
│   ├── 02-harness-worker.md        # Gap 2：冻结输入、执行与结果交付
│   └── 03-worker-pool.md           # Gap 3：WXF 求值与 kernel 生命周期
├── mathematics/
│   ├── README.md                   # 共享数学契约的范围
│   ├── ir.md                       # 数学语言与内容身份
│   └── operators.md                # 算子语义与固定核查
└── roadmap.md                      # 版本目标、依赖与验收
```

## 阅读顺序

1. [架构与子层](architecture.md)：主要职责、计算服务内部模块、执行模式和状态归属。
2. [数学 IR](mathematics/ir.md) 与 [算子契约](mathematics/operators.md)：共同使用的数学内容。
3. [Gap 1](contracts/01-planner-harness.md)、[Gap 2](contracts/02-harness-worker.md)、[Gap 3](contracts/03-worker-pool.md)：一次逻辑任务如何执行、提交并被继续使用。
4. [版本路线图](roadmap.md)：各版本的目标、依赖、验收与后续研究方向。

## 三个层间 Gap

| 边界 | 已确定的设计 | 仍需定稿 |
| --- | --- | --- |
| Planner ↔ Harness | 逻辑任务、记录读取、会话生命周期、上下文、幂等、恢复与复核原则 | 服务信封、查询投影、错误编码、最小复核方法 |
| Harness ↔ Worker | 自包含输入、准备与执行分离、不可变 Manifest、完整结果交付、严格重放匹配、未支持配置明确拒绝 | 执行 DTO 和版本由 OpenSpec 固定；持久会话提交竞态仍在对应 Gap 收敛 |
| Worker ↔ Pool | 进程内调用、独占复用、有界 FIFO、分阶段期限、取消竞态、有限补充、任务符号回收 | OpenSpec 固定具体字段、错误码及配置；真实 kernel 验证清理实现与连续运行效果 |

每个 Gap 的待定项和验收场景在对应文档维护。完整服务契约需要同时满足三个边界，不能由某层自行填入未经定稿的解释。

## 共享数学契约与接口的分工

[mathematics](mathematics/README.md) 定义 AST、数学 payload、符号、内容身份与算子语义，供多个边界共同引用。例如同一个矩阵在注册、执行和读取时具有同一数学含义。

- TaskRequest、TaskResult、Record view、request_hash 和会话操作由 Gap 1 定义。
- 解析后的输入、ExecutionManifest、ExecutionOutcome 和持久化交接由 Gap 2 定义。
- 编译后 WXF、运行限制和 kernel 管理由 Gap 3 定义。

ProblemSpec 描述整个研究问题和完成标准，属于 Planner 的输入，其详细设计随自主规划能力展开。
