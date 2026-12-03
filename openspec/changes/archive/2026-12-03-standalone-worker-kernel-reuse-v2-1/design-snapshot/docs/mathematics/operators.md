# 算子契约

本目录定义 13 个单次计算算子。TaskRequest 从 Registry 选择一个固定 `(id, version)`，具体契约标识由 OpenSpec 规定；Planner 通过声明选择方法，Harness 与 Worker 按同一契约准入和执行。

Registry 是声明目录，不执行计算。每个条目必须包含描述、参数类型、命名端口、条件义务、级数准入与固定核查规则。未知或重复的算子版本不得进入可用目录。

## 1. 参数与端口

参数中的数学内容使用 [IR AST](ir.md)，变量使用符号 ID 字符串，variables 使用 ID 数组，order / max_power 使用整数控制值。缺少必填字段或传入未知参数均为请求错误。

| 参数类别 | 编码 |
| --- | --- |
| expression、equations、equation、conditions、lower、upper、point | Expr；记录引用通过 input 槽节点表达 |
| variable、function_symbol、frequency_variable | SymbolId 字符串 |
| variables | SymbolId 数组 |
| matrix、rhs | 分别为矩阵、向量数学对象，或可解析到对应类型的输入槽 |
| order、max_power | 整数控制值，不包装成 int 节点 |
| direction | 方向字符串；单侧值为 left / right |
| rules | target_sym / replacement 对象数组 |
| fourier_parameters | 恰有两个数值 Expr 的 vector |

| 算子 | 必填参数 | 可选参数 | 端口 | 输出种类 | relation |
| --- | --- | --- | --- | --- | --- |
| `algebra.simplify` | `expression` | 无 | `result` | `expression`, `series` | `preserves_input_relation` |
| `algebra.substitute` | `expression`, `rules` | 无 | `result` | `expression` | `substituted` |
| `algebra.solve` | `equations`, `variables` | 无 | `solutions` | `solution_set` | `solution_set` |
| `calculus.differentiate` | `expression`, `variable` | `order` | `derivative` | `expression` | `derivative` |
| `calculus.integrate` | `expression`, `variable` | `lower`, `upper` | `integral` | `expression` | `integral` |
| `calculus.series` | `expression`, `variable`, `point`, `max_power` | `direction` | `series` | `series` | `asymptotic_expansion` / `formal_expansion`，按语义 |
| `calculus.limit` | `expression`, `variable`, `point` | `direction` | `limit` | `expression` | `limit_value` |
| `calculus.extrema` | `expression`, `variables` | 无 | `critical_points` | `solution_set` | `critical_points` |
| `linalg.linear_solve` | `matrix`, `rhs` | 无 | `solution` | `vector` | `linear_solution` |
| `linalg.eigensystem` | `matrix` | 无 | `eigensystem` | `eigensystem` | `eigensystem` |
| `diffeq.ode` | `equation`, `function_symbol`, `variable` | `conditions` | `solutions` | `solution_set` | `differential_solution` |
| `diffeq.pde` | `equation`, `function_symbol`, `variables`, `conditions` | 无 | `solutions` | `solution_set` | `differential_solution` |
| `transform.fourier` | `expression`, `variable`, `frequency_variable` | `fourier_parameters` | `transform` | `expression` | `fourier_transform` |

## 2. 参数与数学语义

- algebra.simplify 的 expression 为表达式或准入的级数；级数必须走保留余项的受限路径。
- algebra.substitute 的 rules 恰为 `{target_sym: SymbolId, replacement: Expr}` 数组。代换目标须已声明，采用同时、捕获规避代换，不暴露任意模式匹配。
- algebra.solve 的 equations 为方程或由 vector 表示的方程列表，variables 为符号 ID 数组；求解域为实数域。
- calculus.differentiate 的 order 缺省为 1，必须是正整数且不能用布尔值代替；不直接接受 series 记录。
- calculus.integrate 省略上下限表示不定积分；定积分必须同时提供 lower 和 upper。
- calculus.series 指定展开变量、point 和 max_power；解析或渐近展开的方向及局部邻域必须与有效条件一致，形式幂级数按第 3 节的形式运算规则处理。
- calculus.limit 的 direction 可用 left / right 表达单侧趋近；未指定时按无显式单侧要求处理，不能根据输入结果反推方向。
- calculus.extrema 返回实域梯度为零的临界点，不承诺已经分类为极大、极小或鞍点。
- linalg.linear_solve 接收兼容的 matrix 与 rhs vector；linalg.eigensystem 接收方阵并返回无序本征系统。
- diffeq.ode / diffeq.pde 只执行符号求解。未知函数使用已声明 function_symbol，方程与条件使用受限 AST；PDE 的 conditions 必填。
- transform.fourier 的变量与频率变量都须声明。默认 FourierParameters 为 `{1,1}`；显式参数使用恰含两个数值 Expr 的 vector，变换与逆变换核查采用同一约定。

代换参数示例：

```json
{
  "expression": {"call": "add", "args": [{"sym": "sym_x"}, {"sym": "sym_t"}]},
  "rules": [
    {"target_sym": "sym_x", "replacement": {"sym": "sym_t"}},
    {"target_sym": "sym_t", "replacement": {"int": "1"}}
  ]
}
```

## 3. 级数准入

| 消费算子 | 允许语义 | 允许操作 |
| --- | --- | --- |
| algebra.simplify | formal_power_series | 加、减、乘与系数化简；检查形式展开变量、系数运算与截断规则的兼容性，不要求收敛邻域 |
| algebra.simplify | analytic_taylor、asymptotic_big_o | 加、减、乘与系数化简；要求共同有效局部邻域并保留余项 |
| calculus.limit | analytic_taylor、满足余项趋零条件的 asymptotic_big_o | 展开点处相容方向的极限 |
| 其余算子 | 不允许直接输入 series 记录 | 需另行定义适配或新的算子版本 |

形式幂级数的运算须使用相同的形式展开变量（包括 point 所定义的移位约定）、兼容的系数域及运算规则，并保留系数所依赖的 validity。有限截断只保证已知阶数内的系数；加、减、乘和抵消后的截断阶数按已知信息传播，不能把未保存的高阶系数视为零。此时 remainder_order 表示未确定的高阶项起点，不构成函数值误差界，也不要求 direction 或收敛邻域。

解析或渐近展开的共同有效邻域必须与展开变量、展开点、方向和 validity 相容；相应余项保留其解析或渐近含义。形式幂级数不能直接用于函数极限，也不能仅凭有限系数相同转换为 analytic_taylor 或 asymptotic_big_o。不同语义之间的混合运算需要单独声明转换依据与输出语义，未声明时拒绝。

以上各类操作都不能通过删除余项，把有限截断多项式当成原对象的精确结果。

输出标签遵守 [级数语义的授予条件](ir.md#63-级数-series)。Registry 须声明支持的标签及授予路径；formal_power_series 输出使用 formal_expansion 关系，具有相应依据的解析 / 渐近输出才使用 asymptotic_expansion。algebra.simplify 保留输入关系及其证据限制，不能因系数化简通过而升级级数语义。形式关系的具体契约标识和兼容迁移由 OpenSpec 固定。

## 4. 固定核查

TaskRequest 不能注入、禁用或修改必需核查。Registry 绑定允许的核查路径、方法与 method_version；每条实际核查记录按所执行的路径填写 evidence_kind 与 scope。数值吻合不能升级为全域符号证明，也不能仅依据算子名称或结果是否为精确表达式决定证据类别。

| 算子 | 核查方法 / 路径 | 实际证据类别 | 作用范围 |
| --- | --- | --- | --- |
| `algebra.simplify` | `symbolic_identity` | symbolic | `full_expression` |
| `algebra.substitute` | `symbolic_identity` | symbolic | `substituted_expression` |
| `algebra.solve` | `residual`；按注册路径检查精确恒等式或数值残差 | symbolic / numeric，按实际路径 | 各解分支；数值路径同时记录实际检查点与条件 |
| `calculus.differentiate` | `numeric_derivative` | numeric | `sample_point` |
| `calculus.integrate` | `integral_check`：原函数求导后的符号恒等式检查 | symbolic | 给定条件和定义域下的原函数关系 |
| `calculus.integrate` | `integral_check`：定积分结果与数值积分对照 | numeric | 指定参数、积分区间、精度与容差下的数值一致性 |
| `calculus.series` | `series_coefficients` | symbolic | `coefficients_through_requested_order` |
| `calculus.limit` | `limit_probe` | numeric | `approach_samples` |
| `calculus.extrema` | `residual`；按注册路径检查精确恒等式或数值残差 | symbolic / numeric，按实际路径 | 梯度条件；数值路径同时记录实际检查点与条件 |
| `linalg.linear_solve` | `residual` | numeric | `residual_infinity_norm` |
| `linalg.eigensystem` | `residual` | numeric | `each_eigenpair` |
| `diffeq.ode` | `residual`；按注册路径检查精确恒等式或数值残差 | symbolic / numeric，按实际路径 | 方程及初始 / 边界条件；数值路径限于实际检查点 |
| `diffeq.pde` | `residual`；按注册路径检查精确恒等式或数值残差 | symbolic / numeric，按实际路径 | 方程及初始 / 边界条件；数值路径限于实际检查点 |
| `transform.fourier` | `inverse_transform` | symbolic | `inverse_identity` |

符号残差核查要求在声明的条件与作用范围内精确证明残差为零；不能以小于数值阈值替代符号恒等式。数值残差核查的基线阈值为最大绝对残差 `≤ 1e-6`，必须记录实际参数或采样点、精度、容差与作用范围；通过仅表示相应范围内的数值支持。

表中的 symbolic / numeric 表示不同路径，每条核查记录只能填写实际采用的类别。具体路径和选择规则由版本化 Registry 契约固定；符号核查无法判定时返回 unknown，仅在契约明确允许时才可另行执行数值路径，并分别保存两条检查。混合使用符号和数值检查时，也须分别保存证据，不能将其合并标成 symbolic。Outcome 保留这些实际记录，Harness 不按算子目录的默认值覆盖证据类别。

`series_coefficients` 的 passed 只支持指定阶数内的系数关系，不单独证明收敛性或渐近余项。输出解析 / 渐近保证所需的标签依据须另行记录，按 [IR 标签规则](ir.md#63-级数-series) 和固定接纳策略检查；依据不足不能仅凭该检查通过就接纳相应保证。

单个算子的检查范围与上游证据共同约束其后续用途，按 [Gap 2 的跨任务规则](../contracts/02-harness-worker.md#61-跨任务证据范围与接纳) 传递。局部符号等价检查不自动提升其所依赖的数值支持。

遇到不可判定、不适用或未运行的检查，使用 unknown / not_run 并说明原因。

未映射引擎对象默认没有消费 adapter。新增 adapter 必须声明允许结构、符号、重建方式与用途，不能仅按对象自报的允许列表执行。

## 5. 待补充

1. 将所有参数的类型、方向取值、函数元数与数值范围补成统一 schema；不能以自由对象替代约束。
2. 统一核查返回的 proposition、scope、subjects 与 numeric_config，以及上游证据范围和用途准入的交接，见 Gap 2 的 HW-06。
3. 当前算子使用版本化默认数值与核查策略，未支持的显式 working_precision / tolerance / seed 由 prepare 明确拒绝；记录实际生效设置。后续必须逐算子补全配置能力、作用范围及验收，见 [路线图](../roadmap.md#明确保留的后续工作)，不能将暂时拒绝解释为永久不支持。
4. 为增加的级数操作、复杂解分支和 engine_object adapter 单独定义版本化扩展；级数契约须固定标签授予路径、依据不足时的结局与 relation，和 IR-04 / HW-06 一致。
