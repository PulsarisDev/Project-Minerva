# 数学 IR

本文定义共享数学语言。保真与类型要求约束实现；第 9 节列出仍需定稿的细节。TaskRequest / TaskResult 由 [Gap 1](../contracts/01-planner-harness.md) 定义，执行快照由 [Gap 2](../contracts/02-harness-worker.md) 定义，WXF 传输由 [Gap 3](../contracts/03-worker-pool.md) 定义。

## 1. 范围

本语言描述数学对象、条件、符号身份和内容身份。Planner 组织它，Harness 保存它，Worker 校验并编译它。IR 不依赖特定 Session 或 kernel 的存活。

`Expr` 表示一个表达式节点，`SymbolId` 表示符号表内的身份标识，`Slot` 表示 Task 输入槽名。这些是文档记号，不是额外 JSON 节点。

## 2. JSON 与兼容标识

| 项目 | 值 |
| --- | --- |
| Task 请求 / 结果 | 使用各自的 schema 标识，由 Gap 1 定义 |
| 规范化标识 | 标识固定的规范化规则，随请求身份和 Manifest 保存 |
| 引擎传输 | 使用运行时协议标识及未压缩 WXF，见 Gap 3 |

数学 JSON 使用 UTF-8；拒绝重复对象键、未知判别键和未声明字段。原生 JSON 数值只用于整数元数据，拒绝浮点数、NaN 和 Infinity。数学整数、有理数和近似数使用专门节点，其数值内容以字符串保存。

布尔值和 null 可以作为元数据。数学逻辑真值使用 const 节点。请求 JSON 与数学 AST 都必须有界读取；请求体、表达式与引擎传输的预算分别由三个边界契约规定。

## 3. 符号与作用域

符号表以 SymbolId 为键。display_name 仅供展示，kind 表示 scalar 或 function_symbol 等类别，domain 可声明 reals、complexes、integers，函数符号可声明 arity。

```json
{
  "sym_x": {"display_name": "x", "kind": "scalar", "domain": "reals"},
  "sym_t": {"display_name": "t", "kind": "scalar", "domain": "reals"},
  "sym_u": {"display_name": "u", "kind": "function_symbol", "arity": 2, "domain": "reals"}
}
```

不同 ID 可以共享 display_name。公开标识不直接用作 Wolfram 符号名，不能因与 D、E、I、C、N 等名字相同而改变身份。公开声明符号使用 sym_ 前缀，内部作用域映射必须独立、可逆并保存在执行快照中。

sym、param、branch_param 分属全局声明符号、函数形参和解分支参数，不能互相代替。局部绑定必须避免捕获；定义的自由符号由服务端提取。符号域参与条件判断，其意义必须显式进入有效条件，不能依赖 kernel 的默认假设。

数学身份不受展示名改变影响；渲染时必须转义 display_name。通用类型 schema、函数元数及 tensor 类型规则的进一步细化见第 9 节。

## 4. 表达式 AST

### 4.1 节点总表

每个表达式是一个 JSON 对象，必须且只能含下列 16 个判别键之一。`args`、`basis` 等附属字段不算额外判别键。裸 JSON 数字、字符串或数组不能代替 `Expr`。

| 判别键 | 形状 | 含义 |
| --- | --- | --- |
| `int` | `{"int": "-12"}` | 精确整数 |
| `rational` | `{"rational": ["1", "3"]}` | 精确分数 |
| `approx` | `{"approx": {"value": "1.25", "precision": 30}}` | 近似数及其精度元数据 |
| `const` | `{"const": "pi"}` | 固定常量 |
| `domain` | `{"domain": "reals"}` | 数域 |
| `sym` | `{"sym": "sym_x"}` | 已声明数学符号 |
| `param` | `{"param": "u"}` | 函数 payload 的局部形参 |
| `branch_param` | `{"branch_param": "g_1"}` | 解分支自己的积分常数或任意函数 |
| `input` | `{"input": "previous"}` | 本次 Task 的输入槽 |
| `call` | `{"call": "add", "args": [Expr, Expr]}` | 第 5 节白名单调用 |
| `apply` | `{"apply": {"func": Expr, "args": [Expr]}}` | 函数应用 |
| `derivative_at` | `{"derivative_at": {"func": Expr, "orders": [1, 0], "args": [Expr, Expr]}}` | 函数偏导在参数处的值 |
| `vector` | `{"vector": [Expr, ...]}` | 向量 |
| `row_vector` | `{"row_vector": [Expr, ...]}` | 行向量 |
| `matrix` | `{"matrix": [[Expr, ...], ...]}` | 矩阵 |
| `piecewise` | `{"piecewise": {"branches": [{"expr": Expr, "condition": Expr}], "default": Expr}}` | 分段表达式 |

表中的 `Expr` 和 `...` 是记号；下面的代码块才是完整 JSON 示例。

### 4.2 数值、常量与数域

`int` 的字符串可带 `+` 或 `-`，主体必须是数字；空字符串和单独的符号被拒绝。`rational` 恰有两个这样的字符串，分母不能为零。结构身份不自动等于数学等价；数字字符串的规范化与哈希遵守第 7 节。

```json
{
  "call": "add",
  "args": [
    {"int": "10000000000000000000000000000000000000000"},
    {"rational": ["1", "3"]},
    {"approx": {"value": "1.250", "precision": "16.5", "accuracy": "2.0"}}
  ]
}
```

`approx` 内部字段：

- `value`：必填字符串。输入采用普通带符号十进制文本，例如 `"1.25"`、`"-0.5"`；有理数使用 rational 节点，不以 `"1/3"` 充当十进制文本。
- `precision`：可省略；允许整数或字符串，`"machine"` 表示机器精度。缺省编译为机器精度，其他值经 `SetPrecision` 处理。
- `accuracy`：可省略；必须是字符串，经 `SetAccuracy` 处理；与 precision 不是同一概念。
- 编译器先从十进制字符串构造精确分数，再进行数值化和精度设置。

输出必须无损保留数值的 precision / accuracy，允许以文本表达非整数精度与近似零的准确度。输出文本再次作为输入时必须经过合法数值表示转换；不能通过执行字符串完成转换。科学计数法等文本的统一往返形式列入第 9 节。

全部常量：`pi`、`e`、`i`、`inf`、`neg_inf`、`complex_inf`、`true`、`false`。没有独立的复数字面量节点，可以用实部、`i`、加法和乘法组合。

全部数域：`reals`、`complexes`、`integers`。例如实数条件写作：

```json
{"call": "element", "args": [{"sym": "sym_x"}, {"domain": "reals"}]}
```

### 4.3 绑定、引用与函数应用

- `sym` 查符号表；`param` 查函数形参作用域；`branch_param` 查解分支参数作用域。
- 普通 Task 参数的初始形参集合、分支参数集合为空，不能在其中提交未绑定的 `param` 或 `branch_param`。
- `input` 的值必须是 `inputs` 对象的键，不能直接填记录 ID。
- `input` 必须在执行输入内可解析，Worker 不得通过它访问外部 Session 存储。
- `apply` 的 `func` 和 `args` 都递归解析；函数应用的参数个数与类型必须符合所引用函数的声明；完整的函数类型规则见第 9 节待补充项。

函数应用：

```json
{
  "apply": {
    "func": {"sym": "sym_u"},
    "args": [{"sym": "sym_x"}, {"sym": "sym_t"}]
  }
}
```

函数在参数处的导数：

```json
{
  "derivative_at": {
    "func": {"sym": "sym_u"},
    "orders": [1, 0],
    "args": [{"int": "0"}, {"sym": "sym_t"}]
  }
}
```

`orders` 必须非空，元素为非负整数；`func` 必须是已声明且 `kind="function_symbol"` 的 sym。表示函数导数求值时，orders 与实际参数列表应对应其元数。args 必须明确给出；其他函数值或偏应用形式须另行定义。

它与表达式求导不同：`{"call":"diff","args":[Expr,{"sym":"sym_x"},{"int":"2"}]}` 编译为 `D[Expr,{x,2}]`，而 `derivative_at` 编译为 `Derivative[...][f][...]`。表达式求导与函数导数求值不能互相混用；无法表示的引擎结果按 engine_object 契约保留。

### 4.4 向量、行向量、矩阵与坐标元数据

```json
{
  "matrix": [
    [{"int": "1"}, {"int": "0"}],
    [{"int": "0"}, {"int": "2"}]
  ],
  "domain_space_id": "spin",
  "domain_basis": "sz",
  "codomain_space_id": "spin",
  "codomain_basis": "sz"
}
```

- 向量和行向量必须非空；可带 `space_id`、`basis`，值为字符串或 `null`。
- 矩阵必须有至少一行、每行至少一项，所有行等长。
- 矩阵可带 `domain_space_id`、`domain_basis`、`codomain_space_id`、`codomain_basis`，也接受兼容字段 `space_id`、`basis`。这些元数据为字符串或 null；兼容简写用于同一空间上的方阵。
- `matmul` 要求两个形状与空间兼容的张量操作数。`mul` 不允许结合两个张量，但允许一个张量与标量相乘。
- `transpose`、`dagger` 要求一个张量操作数。
- `add` / `sub` 的张量操作数必须具有兼容形状、空间与基底。
- 两侧明确的 space_id 或 basis 冲突时拒绝操作；不能只因尺寸相同，就把未知基底与声明的基底视为兼容。
- 矩阵乘法要求左侧定义域与右侧值域匹配；矩阵作用于向量时要求向量所在空间与矩阵定义域匹配。无空间和基底标注的对象只表达纯坐标运算。
- 本征系统算子另外检查矩阵必须为方阵。

张量可使用 Wolfram List 作为引擎表示，但类型、形状、行列方向及空间元数据必须由 IR 与端口契约保存；不得仅根据 List 的外形丢弃或猜测这些语义。转置与伴随是坐标操作；物理内积采用标准欧氏 / Hermitian 约定，其他度量须另行定义。

### 4.5 分段表达式

```json
{
  "piecewise": {
    "branches": [
      {
        "expr": {"call": "div", "args": [{"int": "1"}, {"sym": "sym_x"}]},
        "condition": {"call": "neq", "args": [{"sym": "sym_x"}, {"int": "0"}]}
      }
    ],
    "default": {"int": "0"}
  }
}
```

分支顺序保留。`branches` 必须是列表，但允许为空；分支中的 `expr`、`condition` 都是表达式。省略 default 的值为 `{"const":"false"}`，不能解读为数值零。规范请求应显式填写所需 default，避免数学默认值歧义。

定义域义务必须保留分支条件与分支内部约束的对应关系，不把所有分支约束合并为全局合取。无法判定的定义域返回 unknown，不默认表达式处处有定义。

## 5. call 白名单

数学语言定义 **50** 个调用名，区分大小写。`call` 必须搭配 `args` 数组，不接受 Wolfram 原始 head 或自由文本代码。

| IR 调用 | 编译目标或规则 |
| --- | --- |
| `add`, `sub`, `mul`, `div`, `pow` | `Plus`, `Subtract`, `Times`, `Divide`, `Power` |
| `neg` | `Times[-1, arg]` |
| `surd`, `sqrt` | `Surd`, `Sqrt` |
| `abs`, `sign`, `re`, `im`, `conjugate`, `factorial` | `Abs`, `Sign`, `Re`, `Im`, `Conjugate`, `Factorial` |
| `matmul`, `transpose`, `dagger` | `Dot`, `Transpose`, `ConjugateTranspose` |
| `sin`, `cos`, `tan`, `sec`, `csc`, `cot` | `Sin`, `Cos`, `Tan`, `Sec`, `Csc`, `Cot` |
| `asin`, `acos`, `atan` | `ArcSin`, `ArcCos`, `ArcTan` |
| `sinh`, `cosh`, `tanh`, `sech`, `csch`, `coth` | `Sinh`, `Cosh`, `Tanh`, `Sech`, `Csch`, `Coth` |
| `exp`, `log`, `gamma`, `bessel_j` | `Exp`, `Log`, `Gamma`, `BesselJ` |
| `dirac_delta`, `heaviside_theta`, `unit_step` | `DiracDelta`, `HeavisideTheta`, `UnitStep` |
| `diff` | 三个参数 `[expression, variable, order]` → `D[expression,{variable,order}]` |
| `eq`, `neq`, `gt`, `ge`, `lt`, `le` | `Equal`, `Unequal`, `Greater`, `GreaterEqual`, `Less`, `LessEqual` |
| `element` | `Element`；数域用 `domain` 节点 |
| `and`, `or`, `not` | `And`, `Or`, `Not` |

白名单规定可表达的数学构造，参数仍须符合相应数学签名。diff 要求 expression、variable、order 三个参数；neg 是一元取负。张量调用还必须满足第 4 节的空间与形状约束。完整的逐调用元数和重载规则见第 9 节待补充项。

pow 表示主值幂，sqrt 表示主值平方根，surd 表示显式实根。化简不能丢弃除法分母非零、负幂底数非零、实根定义域或函数奇点条件。各条件须在原有分支和绑定作用域内处理，不能跨分支提升为全局假设。

`Run`、`Import`、`ToExpression`、`Get`、`Needs`、`Set`、`Function`、`Solve` 等都不是公开 `call` 名。可信程序模板可以使用更广的 Wolfram 构造，这不扩大用户 AST 的白名单。

## 6. 类型化数学对象

### 6.1 Payload 与记录信封

本节只定义数学 payload。expression、vector、row_vector、matrix 使用对应 AST；其余种类见下文。Session 身份、读取角色和接纳投影属于 [Gap 1 的 Record view](../contracts/01-planner-harness.md#41-record-view)，执行结果交付属于 [Gap 2](../contracts/02-harness-worker.md)。

### 6.2 函数 `function`

函数 payload：`parameters`、`body`、`free_symbols` 均必填。

```json
{
  "parameters": [{"id": "u", "type": "scalar"}],
  "body": {"call": "add", "args": [{"param": "u"}, {"sym": "sym_x"}]},
  "free_symbols": ["sym_x"]
}
```

- 每个形参包含字符串 `id` 和字符串 `type`。
- `body` 使用 `param` 引用局部参数；不能用形参 ID 冒充全局 `sym`。
- 注册时自由符号由 Harness 从函数体计算，不能依赖调用方填写的列表覆盖实际结果。
- 重建依赖记录须定义一个已声明的 `sym_` 符号，由注册与重建契约显式保存绑定关系。
- 这是记录 payload；不是新增的表达式判别键，也不是 `TaskRequest.define_function`。

### 6.3 级数 `series`

```json
{
  "variable": "sym_x",
  "point": {"int": "0"},
  "direction": null,
  "series_semantics": "asymptotic_big_o",
  "order": 2,
  "terms": [
    {"power": {"int": "0"}, "coefficient": {"int": "1"}},
    {"power": {"int": "1"}, "coefficient": {"int": "1"}},
    {"power": {"int": "2"}, "coefficient": {"rational": ["1", "2"]}}
  ],
  "remainder_order": 3
}
```

`variable` 是符号 ID，`point` 为 Expr，`terms` 每项包含 `power` 和 `coefficient`。`direction` 可省略，默认 `null`；其余示例中的字段为必填项。

三种语义：`analytic_taylor`、`formal_power_series`、`asymptotic_big_o`。用户注册时不能自称 `analytic_taylor`；只有受支持的正面解析性检查或明确记录的解析前提才能赋予该标签。未获得解析标签不能自动回退为 asymptotic_big_o；各标签须有与其含义匹配的依据。

`asymptotic_big_o` 表达原对象与有限展开之间的渐近余项关系。将其作为成立前提使用前，必须绑定原对象或明确的关系主张、展开变量与点、趋近方向、有效局部邻域、参数条件和余项阶数，并具备以下受版本管理的依据之一：受支持的引擎结果契约及其适用条件、满足前提的数学规则或显式声明的渐近假设、直接支持该余项关系的符号核查。邻域可以由条件公式表达，不要求总能给出数值半径。

引擎返回 SeriesData 的外形、有限阶系数一致、有限点数值吻合，都不能单独作为渐近余项保证。使用显式假设时须保留 declared_assumption 来源，不能包装为已验证结论；调用方填写标签也不构成授予依据。已有 analytic_taylor 结果用于推出渐近关系时，同样要记录相应规则与条件。

渐近依据不足时，只有在形式系数与截断规则得到支持时才可输出 formal_power_series；否则保留候选及不足原因并标为 needs_review，或按保真规则归档 / 拒绝，不能捏造形式展开。待复核候选所声称的渐近标签不授予下游使用资格，必须与已建立的语义保证区分。形式输出不能继续携带声称与原函数已有渐近关系的 relation。

标签依据通过版本化规则 / 方法、固定 subjects、条件与作用范围进入执行证据及接纳评估，其精确编码在 IR-04 / HW-06 定稿。追加证据不修改原记录的 payload、series_semantics 或 record_hash；改变已发布的语义标签须创建带来源关联的新记录。

级数必须保留展开变量、展开点、方向、幂、系数与余项语义，不能通过删除余项变成精确表达式。三种 series_semantics 不是可信度高低的线性等级。形式幂级数的截断余项不声明函数收敛或数值误差界；形式运算与解析 / 渐近展开的不同准入条件见 [级数准入](operators.md#3-级数准入)。

基本交换形式使用整数幂；分数幂等扩展须明确其类型和重建规则。重建为 SeriesData 时必须保留 remainder_order，而不能由最后一个非零系数猜测余项。calculus.series 的常规有限阶展开保留到 max_power，并声明相应余项阶数。

### 6.4 解集 `solution_set`

```json
{
  "branches": [
    {
      "assignments": [
        {"target": {"sym": "sym_x"}, "value": {"branch_param": "g_1"}}
      ],
      "condition": {"call": "gt", "args": [{"branch_param": "g_1"}, {"int": "0"}]},
      "parameters": [
        {"id": "g_1", "kind": "integration_constant", "domain": "reals", "arity": null}
      ]
    }
  ],
  "completeness": "unknown"
}
```

- 顶层必填 `branches` 和 `completeness`；完整性枚举为 `complete`、`partial`、`unknown`。
- 每个分支的 `assignments` 默认 `[]`，`parameters` 默认 `[]`，`condition` 默认 `null`。
- assignment 的形状为 `{target: Expr, value: Expr}`；其参数引用必须受所在分支作用域约束。
- 参数必须有 `id` 和 `kind`；kind 为 `integration_constant` 或 `arbitrary_function`。可带 `domain`、`arity`。
- 任意函数通过 `apply.func = {branch_param: id}` 表示；参数的作用域属于其分支。
- 确定为空的解集使用 `branches=[]`、`completeness="complete"`；未找到解不能冒充空解集。非空解分支在缺乏完备性证据时使用 unknown；只有具备相应依据时才使用 complete 或 partial。

### 6.5 本征系统 `eigensystem`

```json
{
  "ordering": "unordered",
  "multiplicities_preserved": true,
  "normalization": "unspecified",
  "phase_fixed": false,
  "items": [
    {
      "eigenvalue": {"int": "1"},
      "multiplicity": 1,
      "eigenspace_basis": [{"vector": [{"int": "1"}, {"int": "0"}]}]
    }
  ]
}
```

`ordering` 必须为 `unordered`；`multiplicities_preserved=true`、`normalization="unspecified"`、`phase_fixed=false` 可以省略并采用这些默认值。`items` 必填，每项包含 `eigenvalue`、整数 `multiplicity`、`eigenspace_basis` 列表。

本征系统按本征值归组并保留重数与本征空间基底，不约定排序、归一化或相位。不能把 items 的第零项默认为基态；这些性质若需要使用，必须有额外的条件或核查。

### 6.6 保留对象 `engine_object`

无法映射到现有数学节点的输出可回退成 `engine_object`：

| payload 字段 | 语义 |
| --- | --- |
| `format` | 必须为 `wxf` |
| `format_version` | 与保存的原始 WXF 字节匹配的格式标识 |
| `content_hash` | 原始 WXF 字节的 SHA-256 |
| `unmapped_heads` | 未映射的 head / 符号名称列表 |
| `engine_version` | 来源引擎版本，未记录时为 null |
| `symbol_map` | 完整符号名到公开符号标识的映射，默认 `{}` |

原始 WXF 与元数据分开保存，元数据本身不是可执行对象。必须明确字节所表示的是单个数学对象还是完整传输包，并让 content_hash 对应实际保存的字节。对象抽取与再次消费的封装规则见 Gap 2 待补充项。

保留内容与允许再次执行是两回事：消费者须有注册的 adapter，所有未映射 head 都必须准入。默认开放零消费 adapter；payload 不能自行声明执行资格。未知对象可以归档与显示结构摘要，但没有 adapter 时必须拒绝下游求值。

## 7. 规范化与内容身份

所有内容哈希使用 SHA-256。哈希表示结构或字节身份，不判断数学等价。

### 7.1 规范化

- 对象键按 UTF-16BE 顺序排序，数组保持原顺序；不输出无意义空白。
- 字符串保留数值文本并进行必要转义，元数据整数输出十进制文本。
- 不通过规范化执行代数化简、交换律重排或浮点求值。
- 等价表达式、不同分数表示和不同数值字符串不自动共享哈希。

### 7.2 数学内容哈希

| 名称 | 内容 |
| --- | --- |
| payload_hash | 数学 payload 的规范化 JSON，或保留对象的原始 WXF 字节 |
| record_hash | payload_hash、kind、type、validity、relation、series_semantics、symbol_map 与固定重建依赖的 record_id / record_hash |

symbol_map 保留实际编译符号全名。任务作用域按 Manifest 生成并冻结，重放沿用原作用域；不同 Manifest 的作用域可以不同，因此即使数学内容相同，也不承诺相同 record_hash。此哈希标识具体材料，不实现跨任务数学等价去重。动态输出不同仍可能产生不同哈希，固定作用域不意味着数值结果必然逐字节一致。

record_hash 排除可变的接纳状态、接纳依据、核查集合和消费授权。来源依赖与执行来源应另外保存，不能以内容哈希代替完整 provenance。

请求幂等使用的 request_hash 及静态默认值展开由 [Gap 1](../contracts/01-planner-harness.md#36-请求身份) 定义；执行快照身份由 Gap 2 定义。它们复用这里的规范化算法，但不是数学 payload 的组成部分。

## 8. 显示与保真

结构化数学内容是事实来源。plain / latex 是只读投影，不能作为任务源代码或替代 payload。展示失败可以退化为无预览，但不能丢失数学结果。

输出转换必须保留整数与有理数、近似精度 / 准确度、无穷方向、分支条件、函数参数作用域、tensor 元数据及级数余项。无法可靠映射的内容应按 engine_object 规则保留或明确拒绝，不能生成看似合法却改变数学含义的 AST。

本规范不包含自然语言、LaTeX 或论文到 IR 的解析器，也不开放任意 Wolfram 返回对象的自动执行权限。

## 9. 待补充的共享语言细节

| 编号 | 待补充内容 | 关联边界 |
| --- | --- | --- |
| IR-01 | 符号、函数、tensor 和 Record.type 的完整 schema；call 的元数、重载与 shape 规则 | Gap 1 / Gap 2 |
| IR-02 | 近似数输入输出的科学计数法、精度文本与再次消费的统一形式 | Gap 2 |
| IR-03 | 函数与导数输出、tensor 方向及空间元数据的往返编码 | Gap 2 / Gap 3 |
| IR-04 | 分数幂、方向与级数余项的扩展表示及准入；第 6.3 节标签授予依据、邻域与原对象关联的编码，和 HW-06 共同定稿 | Gap 2 / 算子目录 |
| IR-05 | engine_object 的单对象封装、符号映射与 adapter 接口 | Gap 2 / Gap 3 |
| IR-06 | 数字字符串的进一步规范形式及其哈希兼容规则；请求默认值由 Gap 1 单独管理 | Gap 1 / Gap 2 |

新增语法必须明确输入校验、数学含义、编译、输出解释和重放要求。不能仅扩大一个白名单就宣称获得新的数学能力。
