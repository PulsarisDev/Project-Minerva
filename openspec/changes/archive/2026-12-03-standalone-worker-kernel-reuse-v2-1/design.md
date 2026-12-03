# Design

## Context

动机见 [proposal](proposal.md)。本设计基于代码提交 `c472d11cb4b7801d637ebbb6433cb6b591f92c94` 与 [最新设计的固定快照](design-snapshot/manifest.json)。快照包含完整 docs 文件和逐文件 SHA-256；后续 docs 演进不自动改变本 change。

已核查的现状：

- `deploy/wolfram-pool/server.py` 的真实部署 Pool 每次在 finally 终止 kernel 并异步补充；`backend/src/minerva/runtime/pool.py` 另有一套同步替换实现。两者尚非同一实现。
- `deploy/docker-compose.yml` 是一个 Wolfram 容器内多个 kernel 子进程，并非每个 kernel 一个容器；已有非 root、许可挂载、2 CPU、4 GiB 和 128 PID 服务级配置。
- `worker/__init__.py` 构造器要求 Harness，混合 `_context`、Manifest / Attempt 登记、求值、`_accept` 和持久化；返回的 outputs 主要是记录摘要。`Runtime` 已可注入，无强制 HTTP 的数学依赖。
- `runtime/client.py` 把上游 5xx 降为字符串；Worker 依靠 timeout / wall 文本判断错误。`api/__init__.py` 只有目录 API / 页面，没有计算入口或 Worker 组装。
- Compiler 每次从固定的 Minerva S/P/Q/G Context 名称开始；Manifest 在程序完全构造前只收集 S 映射，retry 也只恢复 S。解析器和 DSolve 生成参数处有固定名称假设。
- `programs.py` 外层 Module 遗漏 `minervaStarted`；`derivative_check.py` 的 `mdF`、`mdCand` 等赋值以及 `mdApprox` 定义未完整局部化。条件查询已使用 `Block[{$Assumptions=True}, ...]`，不能声称 assumptions 没有被管理。
- precision / tolerance / seed、memory_mb 和 condition_total_ms 存在接受后未完整执行的路径；毫秒预算在首次执行与 retry 中分别被放大至一秒或截断成零。
- 测试有写死 capacity=2、成功后必销毁的断言；两个请求都完成不证明真实并发；没有当前已测性能基线。本设计不声称任何加速倍数或已通过真实复用验收。

## Goals / Non-Goals

**Goals:** 独立数学执行与池生命周期各自封装；一个服务内共享唯一池；协议、预算、结果和重放材料可独立测试；原数学与证据语义在 n=1 / n=2 下保持。

**Non-Goals:** 不实现完整 v3 Session HTTP / 恢复服务、Planner、分布式调度、持久后台任务、自动重算、任意 Wolfram 沙箱、跨版本 Manifest 迁移、数学等价去重、逐任务内存硬隔离。自定义数值配置暂时拒绝，但完整配置能力是明确后续目标。

## Decisions

### 1. 一个计算服务，两个内部模块

标准部署采用一个 ASGI 服务进程，生命周期建立唯一 KernelPool，再注入数学 Worker。kernel 是该容器内独立子进程。阻塞 Wolfram 调用在受控执行线程中进行，事件循环保持可处理健康、排队和取消；等待请求用异步等待对象表达，不为每个 waiter 占用执行线程。

保留 `worker/` 与 `runtime/` 代码边界，合并两套 Pool 实现，移除内部 HTTP Handler 与 HttpKernelRuntime。原 `deploy/wolfram-pool/` 改为计算服务镜像构建入口（可重命名 `deploy/compute/`），打包 backend、Registry 及所需依赖，非 root 启动。计算服务对外端口是 8080；不再发布内部 8088。数据库保留为可选 Harness 开发依赖，compute 不以其健康为启动条件。

标准启动固定单服务进程、单副本；部署配置检查禁止 `--workers > 1` 及无协调扩容。进程内 singleton 不能防止外部手工多次部署，运维契约必须明确单一许可容量所有者。n 仅可在该所有者内配置。退出时停止接纳、取消等待并有界终止所有所属 kernel，不把旧进程遗留给新服务形成重叠。

**理由与替代项：** 合并所有代码到一个类会混合一次数学执行与跨请求资源状态；保留独立 Pool HTTP 可隔离容器资源并支持 Worker 独立发布，但目前没有这一部署需求，且增加取消 / 期限协调。此次选择同服务模块边界。合并并非性能提升的主要机制，收益来自正常复用。

### 2. 公共 HTTP 与可信执行边界

`POST /api/v1/compute` 同步调用准备和执行。保留目录页面与只读算子查询的已有行为，不顺带把它们全部改路由。`GET /health` 迁到同一服务用于 Pool 健康。无 `/api/compute` 别名、无 `/eval`、无公开上传 WXF / Manifest 的 execute 或 replay 接口。

公共请求是数学定义；可信 Harness 可以传入冻结记录、来源和证据。两者必须经不同适配函数构造内部 ExecutionInput，不能把一个公共 `trusted=true` 字段当授权。哈希校验不是来源认证。Python Manifest 重放是拥有本地执行权限的可信调用，不宣称任意外部 Manifest 安全。

**版本固定：**

| 对象 | 本次标识 |
| --- | --- |
| API | `/api/v1`；不是项目 v1 |
| ComputeRequest / ComputeResponse | `minerva.compute-request/1` / `minerva.compute-response/1` |
| ExecutionInput / PreparationResult | `minerva.execution-input/1` / `minerva.preparation/1` |
| ExecutionManifest / ExecutionOutcome | `minerva.manifest/1` / `minerva.outcome/1` |
| 内部运行时及结果封装 | `minerva.runtime/3`，不作为网络协议 |
| 编译 / 解析约定 | `minerva.compiler/3` / `minerva.parser/3` |
| 默认值 / 规范化 | `minerva.defaults/3` / 继续 `minerva.jcs/1` |
| 接纳策略 | `minerva.acceptance/1` |

保持现有 13 个 operator ID 与契约版本；核查 method_version 使用实际方法（包括已有导数核查版本），不因换部署改算法版本。Manifest 同时固定算子定义摘要、编译 / 解析实现摘要、核查配置摘要；语义变化必须显式改版本。API、数据格式和引擎版本互不代替。

### 3. 自包含 DTO 与身份规则（HW-01 / HW-02 / HW-06）

下表固定新增外层字段；数学别名 Expr、SymbolTable、KindPayload、RecordType、Relation、SeriesSemantics、CheckScope 的合法取值复用快照中的 IR / operators 以及上述基线已有校验，不引入自由 Wolfram 表达式。所有边界拒绝未知字段；对象键唯一；整数不可用 bool 代替。固定长度哈希为小写 SHA-256 十六进制。

#### 3.1 公共 ComputeRequest

| 字段 | 类型 / 默认 |
| --- | --- |
| schema_version | 必填，`minerva.compute-request/1` |
| operator | 必填 `{id: string, version: string}` |
| symbols | SymbolTable，默认 `{}` |
| assumptions | Expr 数组，默认 `[]`；调用方显式给出的前提，不代表已证明 |
| inputs | 槽名 → InputDefinition，默认 `{}` |
| definitions | 本地 definition_id → InputDefinition，默认 `{}`，只供重建闭包 |
| arguments | 必填，按算子闭合参数 schema；`input` 节点仍引用槽名 |
| publish | 必填 `{ports: nonempty string[]}`，必须是算子声明的端口 |
| evaluation | 默认 `{arithmetic: exact}`；保留 arithmetic 意图；未支持的非 null working_precision / tolerance / seed 拒绝 |
| policies | 缺省展开 require_implied / require_satisfiable / preserve |
| limits | 四项正整数预算，默认值见第 6 节；无 memory_mb |

InputDefinition 为 `{kind, type, payload, validity, relation, series_semantics, reconstruction, defines_symbol}`：kind / payload 必填；type 默认 `{}`，validity 默认 `[]`，relation / series_semantics / defines_symbol 默认 null，reconstruction 默认 `[]`（引用 definitions 的本地键）。被重建闭包引用的 definition 必须以 `defines_symbol` 指向请求中已声明的 `sym_` 符号；同一闭包不得由两个 definition 定义同一符号。顶层 inputs 不定义符号，`defines_symbol` 必须为 null。绑定是独立字段，不可塞进数学 payload；definition_id 仍为本地身份，不充当符号 ID。适配器按引用关系拓扑排序，验证引用、绑定、无环和有界性，再生成编译绑定。仅接收共享 IR 可验证的数学定义，不接收原始 WXF、engine_object、接纳字段、检查记录或持久 record_id。函数沿用纯数学定义验证，series 等带保证的标签不能由调用方伪造；未获规则依据的保证必须拒绝或按已声明的弱语义显式输入，不能静默降级。

公共适配器生成局部对象身份与内容哈希，赋予 input_definition 来源。定义作为题设可用不等于其物理正确性或被验证；普通等式不自动进入 assumptions。重建闭包须完整、无环、身份一致且有界；provenance 不必装入 kernel。
`defines_symbol` 参与记录内容身份；同 payload 绑定到不同符号须产生不同 record_hash。可信重放保留该绑定与拓扑顺序，不从可变接纳证据反推绑定。

#### 3.2 内部 ExecutionInput

| 字段 | 类型 / 来源 |
| --- | --- |
| schema_version | `minerva.execution-input/1` |
| request_hash | 适配器对原始规范请求计算；不受后续服务器生成 ID 或限额收紧影响 |
| source_request | 通过对应版本校验的原始请求快照（公共 ComputeRequest 或可信 Harness TaskRequest） |
| correlation | `{request_id, task_id, session_id, context_revision}`；request_id 必填，其余可 null；不用于查询数据库 |
| context | `{symbols, shared_assumptions, local_assumptions}`，完整冻结 |
| operator, arguments, publish, evaluation, policies, limits | 解析后的对应字段 |
| inputs | 槽名 → FrozenInput |
| reconstruction | object_id → FrozenInput 的必要闭包 |

FrozenInput 的必需字段为 `object_id, record_hash, payload_hash, kind, type, payload, validity, relation, series_semantics, defines_symbol, role, origin, symbol_map, reconstruction, provenance, evidence`。无内容字段使用空集合或 null，不凭缺省补充“已验证”。`defines_symbol` 在重建记录上冻结为已声明符号 ID，其余为 null；可信 Harness 适配器须从受信快照读取并核对同一绑定。role 为 premise / verification_subject；origin 为 input_definition / declared_assumption / verified_record。引用对象为 `{object_id, record_hash}`。可信记录才可携带原始 WXF 和已核实的接纳依据；未注册 adapter 的 engine_object 仍不可执行。当前 13 算子的普通输入需要 premise，不因此新增独立复核算子。

EvidenceSummary 固定 `{basis, acceptance_status, policy_version, claims, check_refs}`，每个 claim 为 `{claim_id, proposition, assumptions, evidence_kind, scope, depends_on, independent_check_refs}`；引用指向本次已提供摘要中的固定身份，不能用引用触发 DB 查询。numeric 支持的上游主张不会被下游 symbolic 等价检查自动升级。缺少用途所需范围时明确阻断，不从 accepted 推断全域证明。完整会话后续资格变化处理仍归 v3。

#### 3.3 准备与执行

Python 接口约定 `prepare(ExecutionInput) -> PreparationResult`，`execute(ExecutionManifest, ExecutionContext) -> ExecutionOutcome`。ExecutionContext 仅含本次 `request_id, attempt_id, cancellation`，不得覆盖 Manifest 数学输入、预算、程序或作用域。独立调用生成本地 Attempt UUID；Harness 自行登记其持久 Attempt，Worker 不生成 DB 记录。

PreparationResult 为 `{schema_version, status, manifest, outcome, error}`，status 仅 ready / precondition_blocked / rejected。ready 必须有 Manifest，outcome / error 为 null；宿主确定的数学阻断有 preparation-phase Outcome、manifest / error 为 null；输入拒绝有 ErrorInfo、其余为 null。prepare 不借 kernel、不执行主算子；需要 CAS 的判断编入程序。

ExecutionManifest 为 `{schema_version, manifest_hash, execution_input, effective_limits, numeric_policy, contracts, environment, scope, symbol_map, generated_parameter_rules, obligations, program_wxf_base64}`。Manifest 静态映射在完整程序构造后收集，覆盖 S/P/Q/G；运行时新参数的具体映射进入 Outcome。contracts 包括所需格式、operator、compiler、parser、核查及接纳策略标识和摘要。environment 固定完整引擎版本与平台（Wolfram SystemID），来源为预先固定的部署环境清单；kernel 预热探测实际值并校验。prepare 使用清单，不因环境探测借 kernel。禁止未固定环境清单时接受可执行准备请求。

manifest_hash 是移除自身字段后完整 Manifest 的 JCS SHA-256，包含编译 WXF 字符串，不等于 request_hash。JSON 保存可重放材料采用 Base64，进程内运行时只使用 bytes。新请求的 scope 可随机生成；同一 Manifest 的每次执行使用原 scope 和字节。修改映射、预算或程序均是另一 Manifest，不能作为旧 Manifest 的 retry。

ExecutionOutcome 为 `{schema_version, request_id, attempt_id, manifest_hash, phase, execution_status, solver_outcome, error, outputs, checks, support, environment, effective_numeric_config, timings_ms}`。phase 为 preparation / execution；preparation 没有 attempt_id / manifest_hash，environment 为 null。outputs 为发布端口 → OutputRecord，缺少数学输出时为空对象；不得伪造接纳。execution_status 使用 succeeded / precondition_blocked / validation_failed / timed_out / resource_exceeded / engine_failed / cancelled / not_executed；排队失败使用 not_executed，不伪装成引擎已运行。solver_outcome 使用现有四种结果或 null。不得设置 output_commit_status=committed。

OutputRecord 为 `{object_id, kind, type, payload, raw_wxf_base64, payload_hash, record_hash, validity, relation, series_semantics, symbol_map, reconstruction, provenance, acceptance}`。raw_wxf_base64 对 engine_object 必填，其余可 null；acceptance 为 `{status, basis, policy_version, check_ids}`，它是数学评估而非数据库提交。check 必须包含 `{check_id, method, method_version, proposition, assumptions, status, evidence_kind, scope, numeric_config, subjects, diagnostics}`；subject 为 `{object_id, record_hash, role}`，覆盖全部比较对象。support 使用前述 claim 摘要区分本次关系与继承的目标主张支持。

候选及 check 的 UUID 在宿主端分配；Harness 可以直接持久保存这些身份，若映射则必须同时改写 subjects / 依赖并重新生成受身份约束的哈希，不能留下悬空引用。数学内容、版本化策略与内容哈希先在 Worker 确定；Harness 仅核对资格和关联并原子提交。接纳评估使用单一纯函数策略组件，不允许 Harness 另写一套数学判断。

公共 ComputeResponse 为 `{schema_version, request_id, manifest, outcome, error}`。正常计算或数学阻断 error 为 null；输入失败 manifest / outcome 可 null；执行失败保留已准备的 Manifest 和不含部分数学输出的 Outcome。外层请求身份由服务生成，不声明幂等。

**理由与替代项：** 直接暴露旧 TaskRequest 会迫使 Worker 查询 DB；直接把完整外部 Record 当可信会允许伪造证据；只返回 IDs 无法独立使用。双适配器共用数学执行，保留完整材料且不引入第二套数学语义。

### 4. 作用域、模板局部化与有限回收（WP-03）

scope 格式固定为 ``Minerva`Task<32个小写十六进制字符>` ``；S/P/Q/G 使用其下子 Context，所有名字无下划线。Worker 生成、Manifest 冻结，Pool 验证后使用固定清理封装；不接受外部任意 prefix、全局通配符或清理程序。Compiler 与 parser 同时改造，移除固定全名假设，并覆盖 DSolve 的生成函数名及动态分支参数。

先修复模板本身：`minervaStarted` 放入覆盖条件、主计算、核查的共享外层局部作用域；`mdF`、`mdVar`、`mdCand`、`mdAssumptions`、`mdOrder`、`mdVars`、`mdCenters`、`mdWall`、`mdBudgetSeconds`、`mdCap`、`mdDiag`、`mdApprox` 及所有同类内部符号均局部化。辅助函数定义和其引用必须整体替换，不能只改赋值处。需要动态访问外层任务时钟的模板不得意外建立另一个计时起点。

任务边界显式 Block 有效 $Assumptions；独立条件证明继续隔离为 $Assumptions=True。正确 Block 自动还原，不在任务后重复清空 assumptions。Module 临时对象由其生命周期管理，不用全局清扫补救漏局部化。禁止受控模板修改未声明的全局设置；新增随机算法必须单独声明局部随机性策略。没有证据表明当前代码污染 cwd / options，不据此增加通用回滚框架。

取得 kernel 后，在 held 解码创建任务符号之前的边界已开始计时。正常流程为：执行并把实际结果词法代入 HoldComplete → 序列化 → 宿主收到完整 bytes 并检查协议 → 固定回收程序移除 scope 下普通符号及定义 → 检查该 scope 下无剩余任务符号 → 归还。回收针对作用域内符号（包括嵌套 Context），不要求把整个引擎内部状态或缓存复原成刚启动。

未知结果的 raw WXF 和静态 / 动态解释材料必须在删除前封存；不得对仍待序列化的表达式先 Remove。Pool 取得 bytes 后、归还之前调用 Worker 注入的受控有界结果验证器，完成传输 / 结构解析并保存解析结果与动态映射。验证器仅为进程内受信代码，不进入 Manifest 或公共请求；Pool 不解释数学 schema，也不运行接纳策略。验证失败直接走 protocol_error / 淘汰，不得先归还再迟到判坏。验证通过后回收 task scope，再把已缓存的结果交给 Worker 完成数学评估；数学 acceptance 不参与 kernel 健康判断。

为了支持“完整结果后清理失败仍成功”，结果 bytes 必须存放在宿主持有区，不能让回收异常覆盖它。结果是否先完成与取消通过同一锁 / 状态转换裁决。检查只能证明受控任务契约下的回收，不构成任意程序沙箱。

真实 Engine 上先做受控验证：S/P/Q/G 嵌套名称、生成参数、残留 helper、未知 WXF 对象、Remove 后映射可读以及清理超时。若具体 WL 封装不能通过这些验证，不得降低确认标准后直接复用；先修正实现。不使用全局 ClearAll 或周期重启来掩盖局部化失败。唯一任务表达式会进入 Derivative、Numeric、Simplify、Symbolic 缓存；表长上限不能阻止 `MemoryInUse` 按次增长，按任务 `ClearSystemCache` 又与“不用缓存重置代替局部化”冲突。内核启动时关闭这四类缓存并读回确认，清理路径不调用 `ClearSystemCache`。通过界限定为：1002 次全部成功且同一 PID，任务 25 与任务 1001 的 Global 符号数相同，这两次采样之间 `MemoryInUse` 增量不超过 256 KiB、RSS 增量不超过 1024 KiB，任务 902–1001 的成功 p50 不超过任务 25–124 的成功 p50 的 1.25 倍。该界限写在 `c49d72d`，随后的实测记录见 `verification/8.4.md`。

### 5. Pool 状态、容量与恢复（WP-04 / WP-05）

槽状态为 starting / ready / leased / cleaning / retiring / quarantined / unavailable。槽管理进程句柄、generation、启动预留、最近故障和本轮补充次数。锁保护状态转换，FIFO waiter 只在获得 ready 槽时转入 leased。

```text
starting → ready → leased → result_captured → cleaning → ready
    │                 │                         │
    └─失败────────────┴─运行故障/取消─────────────┘
                                ↓
                             retiring
                    已确认退出 /      \ 未确认退出
                         starting     quarantined
                   尝试耗尽 ↓
                       unavailable
```

result_captured 是请求状态，不额外增加一个进程槽。取消只有在 acquired-result 转换之前才能把当前执行裁定为取消；之后仅结束响应交付，仍继续有界回收。lease return / retire / replenish 都按 generation 幂等处理。

硬上限计算包含活进程与已预留但未确定成功的启动。start 超时也必须处理其可能已经创建但尚未返回的子进程；没有确认整个启动尝试结束前不能释放预留并开始另一次。session.terminate() 可能阻塞，不能在请求线程无限等待；进程句柄的强制终止和 exit wait 由独立、有界监督路径完成。达到 exit 确认期限则保留隔离槽，迟到事件只能以匹配 generation 更新，不能复活已退出或已隔离的旧实例。

每个恢复周期最多 3 次启动尝试（含第一次），单次 180 秒，失败间隔 2 秒；这三项是沿用现有数量级的可配置工程默认值，不是已测最优值。每次重试前必须确认前一次没有活进程。耗尽后 unavailable，不开启无穷后台重试；显式重启服务恢复。quarantined 需确认退出后才释放容量；本轮无法安全继续则保持不可用，不能绕过确认新建备用。

有健康槽即继续服务；全部 leased / cleaning 并不表示不可用。starting / retiring 中可继续有限恢复时允许有界排队。全部槽 unavailable / 无法继续恢复的 quarantined 时，新请求与现有 waiter 收到 pool_unavailable。健康端点保持运行，记录原因，不把进程异常只写日志。

### 6. 预算、错误与结果交付（HW-03 / WP-01 / WP-02）

| 配置 | 默认 / 上限及来源 |
| --- | --- |
| n | 2；配置正整数，n=1 为必测 |
| max_pending | 2*n；仅等待执行的请求，不包含已取得 kernel 的请求 |
| queue_timeout_ms | 30000，服务端可配置 |
| wall_time_ms | 120000 / 120000；任务只能收紧 |
| condition_total_ms / condition_query_ms | 15000 / 5000；缺省随父预算收紧；显式值须 query ≤ total ≤ wall |
| output_bytes | 1048576 / 1048576；分别限制 WXF 与聚合数学 payload JSON |
| cleanup_timeout_ms / terminate_timeout_ms | 5000 / 5000；服务端可配置 |
| max_request_bytes / max_response_bytes | 1048576 / 16777216；后者是包含 Manifest 和证据的完整 HTTP 信封上限，不扩大数学输出上限 |
| WXF depth / nodes / array bytes | 64 / 50000 / 8388608；与原字节边界一起检查 |
| error message | 最长 500 字符 |

独立请求的默认值改用 minerva.defaults/3，不再展开 memory_mb。非 null precision / tolerance / seed 在当前不支持覆盖的算子上拒绝；null 表示不覆盖。任何显式 memory_mb（包括 null）拒绝。默认算法策略写入 Manifest，实际选定精度、容差、采样点和随机性进入 check.numeric_config；默认核查阈值及导数方法维持已有契约，不能借此更改验算意义。arithmetic 的每个接受值必须有明确既有路径；未兑现的组合同样拒绝，不能仅根据数值核查就声称主算子按 approximate 求解。

lease 时建立独立执行单调期限，条件查询、数学、核查和序列化共享其剩余时间。子预算既有单次也有累计耗时账本，耗尽是 unknown / 对应数学阻断，不能伪造证据；整个执行期限耗尽才是 execution_timeout。内核协作限时与外部监督同时存在；不把毫秒向上取整到整数秒。

清理和退出确认分别在进入对应阶段时启动自己的期限。请求等待不包括补充预热的整轮 3*180 秒；收尾达到期限后可以返回故障或保留完整结果，但实例的安全状态仍受隔离约束。服务调用总期限需要覆盖 queue + execution + cleanup + termination，并给有界 prepare / parse / transport 留余量；不再存在内部 HTTP 客户端的 wall+30 秒独立超时。

ErrorInfo 固定 `{code, stage, reason_code, message, field}`，stage 为 validation / preparation / queue / execution / serialization / cleanup / termination / replay，field 和更细的 reason_code 可 null；缺参数等使用 reason_code=insufficient_parameters，HTTP 映射只依赖稳定 code。无自动 retry 指令，调用方根据显式业务规则决定新 Attempt。

| code | HTTP | 结果与实例处理 |
| --- | --- | --- |
| malformed_json / duplicate_key | 400 | 未执行 |
| request_too_large | 413 | 有界拒绝 |
| validation_failed / unsupported_configuration | 422 | 未执行，带 field |
| manifest_invalid / replay_incompatible | 422（可信调用适配时） | 程序不执行；不新增公共 replay 路由 |
| queue_full / queue_timeout / pool_unavailable | 503 | 不生成部分结果；原因分开 |
| execution_timeout | 504 | 无完整可信结果，淘汰 |
| kernel_failed / protocol_error / internal_error | 500 | 无可信完整结果；运行实例按故障类型淘汰 |
| output_limit_exceeded | 500 | 不返回截断的数学成功结果；运行中超限淘汰，宿主响应装配超限不伪称 kernel 已损坏 |
| cancelled | 无连接时不强行响应；可信调用返回 cancelled | 执行中终止；排队中移除 |
| cleanup_failed / cleanup_timeout | 完整可信结果先取得时不改变原正常响应 | 内部日志、健康、淘汰 |
| termination_unconfirmed | 保留原请求错误或完整正常结果 | 内部标记隔离，容量不释放 |

输出 bytes 在回收前保存并经必要协议验证；若 Worker 的解析之后发现无效结构，则按 protocol_error 返回，不能援用“清理失败不影响结果”来放行。有限终止不能保证 OS 一定按时结束进程，这也是 quarantined 状态存在的原因。

### 7. 健康、观测与验收

`GET /health` 响应 `{status, capacity, ready, busy, cleaning, replenishing, quarantined, unavailable_slots, pending, last_error}`，status 为 starting / available / degraded / unavailable；正常健康查询返回有界 200 内容，计算端点自身仍承担 503 的正确映射。replenishing 含启动尝试 / 可继续的有限恢复；busy 不是 unavailable。各计数含义互斥或明确派生，不能把累计次数当当前槽数。

内部日志关联 request / attempt / manifest 哈希、slot generation、PID 及原因，不写数学大对象或许可证。记录 prepare、queue、decode、evaluate、serialize、cleanup、terminate、cold_start、parse 与 total 阶段；引擎阶段无法精确拆分时不得编造为零，先完成可测 instrumentation。成功响应只提供正常执行事实，回收故障详细信息进入内部观测。

验收采用固定输入和比较规则，详见各 spec 场景及 tasks：

1. 无 DB 运行现有 13 个算子；数学、条件、未知对象、证据与精度语义回归。可信调用保存 / 新调用方读取 / 不同匹配 kernel 重放。
2. n=1 连续交错不同假设、同名符号、导数阶数 / 候选、S/P/Q/G 生成参数；记录 PID 证明复用，并与逐任务新 kernel 对照。
3. n=2 以受控屏障 / 时间区间证明两实例实际同时运行，采样存活进程数始终 ≤n。n=1 故障替换期间同样采样，禁止临时 n+1。
4. 故障注入覆盖排队取消、运行取消、结果先完成、超时、崩溃、回收失败、终止不确认、启动失败和耗尽；每例验证当前错误、后续请求以及没有重复释放 / 补充。
5. 旧代码基线固定为上述 commit，在隔离 checkout / 镜像运行，不给新服务增加“每次重启”生产开关。相同硬件、引擎、n、任务序列、并发与采样方式，分别记录冷启动和稳态；小任务至少重复 30 次，连续复用序列至少 1000 次，具体输入在测量前冻结。
6. 先记录旧基线与波动，再在版本化的基准说明中确定稳态 p50/p95 和吞吐门槛，随后进行最终新版本对照；不得根据新结果事后挑门槛。报告全阶段时间、失败率、symbol count、RSS 趋势与 PID，而不只报一次总耗时。资源累积或结果差异须解决或更新设计，不能直接标验收通过。

这些重复次数与启动默认值是实施可调整的测量配置；调整须在测量前记录理由，不能省略已承诺的场景。硬性行为边界（n、隔离、预算、结果完整性）不能由性能调参放宽。

### 8. 设计决定的追踪

| 讨论决定 | 对应实现边界 |
| --- | --- |
| Q1 / Q12 / Q15 | 独立 Worker、同步 API、同服务内部 Pool，第 1–3 节 |
| Q2 / Q3 / Q13 / 局部化补充 | n=1、受控隔离、固定 scope 回收，第 4–5 节 |
| Q4 / Q9 / Q10 | 队列与执行独立、2*n / 30 秒、分阶段期限，第 5–6 节 |
| Q5 / Q8 / Q11 | 有限恢复、暂时零 ready 等待、清理故障不撤销完整结果，第 5–7 节 |
| Q6 | 不保留旧部署 / 接口兼容，Migration Plan |
| Q7 / Q17 | 基线后定量门槛、默认不定期退休，第 7 节 |
| Q14 / Q16 | HTTP 错误映射、取消与完成竞争，第 5–6 节 |
| Q18 / Q19 | 固定 Manifest scope、具体材料哈希、严格版本匹配，第 2–3 节 |
| Q20 / Q21 | 暂时拒绝未兑现配置，后续补齐所有数值算法配置，第 6 节与路线图 |
| Q22 / endpoint 补充 | 本设计已获写入授权，`/api/v1/compute`；仅规划，不实施 |

## Risks / Trade-offs

- [同容器资源故障会影响整个计算服务] → 保留 kernel 子进程边界、容器限额及有界输出；不声称逐任务内存硬隔离。容器整体被杀时无法由已退出服务保证结构化响应，这与存活服务中的有限恢复失败 503 不同。
- [Worker 发布会丢失预热池] → 接受当前部署成本；若未来需要独立发布或跨服务共享许可资源，再评估独立 Pool 服务，保留进程内契约便于迁移。
- [启动 / 终止调用阻塞或迟到] → 预留容量、独立监督、generation 和隔离槽；未确认退出不再启动，牺牲可用性以守住 n。
- [清理误删或过早删除影响结果] → 封存 bytes 和映射后仅删合法 task scope；真实 Engine 用例验证；不以日志替代确认。
- [已有模板遗漏变量导致污染] → 修复完整模板及引用，不仅新增外围 Block；连续任务与 fresh-kernel 对照同时验证结果与命名空间。
- [长驻内存累积或清理成本抵消收益] → 连续运行观测和测量门槛；不承诺未测性能，不用默认周期重启遮蔽问题。
- [严格版本匹配限制旧材料重放] → 明确拒绝，不静默改写；开发阶段不建设兼容迁移，保留版本信息供后续方案使用。
- [公共输入伪造验证证据] → 与可信 Harness 输入分开适配；公共定义不获历史验证资格，来源与目标主张限制进入输出。
- [待补齐数值配置被遗忘] → 路线图列为明确后续能力，并要求逐算子配置生效、证据和重放验收；此次 422 只是过渡行为。

## Migration Plan

1. 先固定并测量旧提交基线，保留输入、环境与测量记录；不修改运行中的旧部署作为性能实验对象。
2. 新类型、Worker 解耦与唯一 Pool 依次实现；已有 Harness 编排迁到调用方，保留已有持久化不变量测试，不实现完整 v3 服务。
3. 新 compute 镜像包含 backend 与 Registry；只启动一个服务进程，移除旧内部 HTTP / 客户端及写死双核的测试假设。无需迁移旧数据库、Manifest 或接口。
4. 完成 fake runtime / API 测试后在真实 n=1/n=2 环境验收。部署前固定实际完整 Engine 版本 / SystemID 清单，并与启动探测严格比较。
5. 开发期不保留旧部署兼容层，也不把旧镜像当作回滚目标。旧镜像回滚命令已从 README 移除，旧镜像已清理。停止当前服务时仍须确认其 kernel 已退出，且不并行运行两套池。不承诺新 Manifest 可由已删除的旧版本读取。
6. 实施完成后再执行 OpenSpec verify / sync / archive，届时更新 computation-worker 与 wolfram-kernel-pool 主规格 Purpose 中的旧职责 / destroy-on-release 摘要。此次规划不提前改写已实现规范基线。

## Open Questions

没有阻塞范围或行为选择的未决项。以下需在实施中取得证据，不能预先标为通过：真实引擎的完整环境标识、固定回收封装的行为验证、旧基线与波动、数值默认策略的实际运行记录、连续执行的内存趋势和由基线导出的量化性能门槛。相关任务已列出，结果若推翻设计假设须先更新本 change，而不是静默扩大能力或降低验收。
