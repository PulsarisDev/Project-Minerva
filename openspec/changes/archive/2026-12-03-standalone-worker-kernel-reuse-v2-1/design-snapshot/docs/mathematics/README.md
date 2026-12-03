# 共享数学契约

本目录定义 Planner、Session Harness、Worker 共同理解的数学对象、表示方式、算子及核查语义。名称 mathematics 覆盖这些共享数学契约；IR 是其中的表示语言。层间交互由三个 Gap 定义。

- [数学 IR](ir.md)：表达式语法、符号与作用域、类型化数学 payload、规范化与数学内容身份。
- [算子契约](operators.md)：算子参数、端口、数学语义、输入适用范围和固定核查。

## 与三个 Gap 的分工

| 内容 | 唯一定义位置 |
| --- | --- |
| Expr、函数、级数、解集、本征系统等数学 payload | 本目录；各 Gap 引用相同定义 |
| 算子目录的数学声明 | 本目录；查询服务由 Gap 1 提供 |
| TaskRequest、TaskResult、Record view、request_hash、会话操作 | [Gap 1：Planner ↔ Harness](../contracts/01-planner-harness.md) |
| 解析后的输入、ExecutionManifest、完整执行结果、持久化交接 | [Gap 2：Harness ↔ Worker](../contracts/02-harness-worker.md) |
| WXF 请求与响应、截止时间、kernel 独占与清理 | [Gap 3：Worker ↔ Pool](../contracts/03-worker-pool.md) |

例如 `{"matrix":[[{"int":"1"}]]}` 在注册、执行和读取时具有相同数学含义；它周围的 Session 身份、输入槽、运行预算或接纳状态由相应 Gap 定义。共享语法不能替代层间调用契约，层间调用也不能私自扩展共享语法。

本目录维护最新数学定义，不在文件名或正文中固定版本号。新增字段、改变默认值或扩大执行能力时，先更新对应设计，由 OpenSpec 明确兼容标识、迁移和验收；执行记录仍须保存实际采用的契约与方法标识。

返回 [设计文档首页](../README.md) 或阅读 [架构与职责边界](../architecture.md)。
