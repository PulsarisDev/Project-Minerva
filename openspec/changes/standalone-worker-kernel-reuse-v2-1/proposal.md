# Proposal

## Why

当前 v1/v2 运行时每次求值后销毁 kernel，预热池耗尽后小任务仍承担冷启动成本；Worker 同时负责数学执行和会话持久化，缺乏无需数据库的完整结果交付。v2.1 将计算能力收敛为可独立调用、可重放的计算服务，以有界、可验证的 kernel 复用支持 n=1，并为 v3 Harness 提供稳定交接。

## What Changes

- **BREAKING**：数学 Worker 与唯一共享 KernelPool 合并部署在一个计算服务进程 / 容器内，kernel 仍是独立子进程；移除内部 `/eval` HTTP 和旧运行时客户端，不提供旧部署兼容层。
- **BREAKING**：Worker 改为无数据库的 `prepare / execute`，输入含完整数学材料与必要重建闭包，输出含数学 payload、条件、核查、映射及证据；持久身份、Attempt 登记和原子提交归 Harness 调用方。
- 新增同步 `POST /api/v1/compute`；API 主版本独立于项目、IR 和 Manifest 版本。明确区分数学结局与 4xx / 500 / 503 / 504 服务错误，无后台任务找回或任意 WXF 执行入口。
- **BREAKING**：正常完成并确认任务符号回收后复用 kernel；淘汰异常实例，确认旧进程退出才有限补充。n 默认 2 且必须完整支持 1，存活进程与启动预留均受 n 约束。
- 有界 FIFO 等待队列默认 2*n，排队默认 30 秒；执行预算独立，清理与终止确认各有期限。暂时零 ready 可以排队，补充耗尽与队列满 / 超时分别报告。
- 修复 `minervaStarted`、`mdF`、`mdCand`、`mdApprox` 等模板变量和辅助函数的局部化；Block 恢复 assumptions，显式清理只回收未自动释放的任务符号。结果取得后清理失败不撤销正常数学结局，内部记录并替换实例。
- Manifest 冻结作用域、完整 S/P/Q/G 映射、程序及严格匹配的引擎 / 平台和契约版本；不做跨 Manifest 数学去重，不保证数值结果逐字节相同。
- **BREAKING**：拒绝尚未兑现的显式精度、容差、种子及逐任务 `memory_mb`，删除虚假的内存默认保证；记录实际默认数值策略。完整数值配置能力列为明确后续工作。
- 默认不定期退休健康 kernel。建立旧重启与新复用的固定对照、n=1/n=2 故障验收和连续运行观测，基线测量后确定性能门槛。

## Capabilities

### New Capabilities

- `computation-api`: 独立同步计算 HTTP 入口、完整结果信封、错误映射与请求取消。

### Modified Capabilities

- `computation-worker`: 自包含准备 / 执行、持久化解耦、完整结果、作用域与严格重放、诚实配置及模板局部化。
- `wolfram-kernel-pool`: 进程内接口、独占复用、硬容量、有界队列、分阶段期限、有限恢复与健康观测。
- `session-harness`: 将已有执行登记、输入解析和原子提交职责明确归调用方，接入新 Worker 契约；不扩展完整 v3 会话服务。
- `operator-registry`: 声明版本化默认数值策略与配置能力，保留算子拥有核查规则和现有 13 个算子。

## Impact

- 影响 `backend/src/minerva/{worker,runtime,ir,api,registry,harness}`、`backend/registry/operators.yaml`、对应测试和 `deploy/` 构建 / 启动配置。合并两套 Pool 实现，避免多 Web 进程各建 n 个 kernel。
- 更新 docs 的最新目标设计；本 change 使用 [设计快照清单](design-snapshot/manifest.json) 中的完整副本与 SHA-256，不依赖浮动文档。具体版本和 DTO 由 design.md 固定。
- 不修改共享数学 AST 的既有含义，不新增 Planner、完整 Session HTTP 服务、自动重试平台、跨版本迁移、任意程序沙箱或逐任务内存硬隔离。正常路径不保留重启模式开关；旧实现仅作为隔离的性能对照。
- 本次产物仅为设计、规格与实施任务；代码、基准数据和验收结论尚未产生。
