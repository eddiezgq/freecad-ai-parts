# ADR-0217：多段仿真脚本 analysis.stages

- 状态：已接受（Eddie 2026-12-10 09:00“好”；wenquest-cad docs/细则-0.7.6.md 第十二节 ③，对标 Adams 2.4 仿真脚本）
- 日期：2026-12-10

## 背景

分析类型只有固定组合：运动学、动力学、静平衡、先静后动、线性化。Adams 的仿真脚本（ACF / Simulation Script）能按顺序写“静平衡 → 动力学到 0.5 s → 停用一个驱动 → 改一个参数 → 再算到 2 s”，每段接着上一段的状态。常见用法：先找平衡再加载；电机断电后自由滑行；中途换弹簧刚度看响应。

## 决策

`analysis.type = "stages"` 时按 `analysis.stages` 依次算，每段：

| 字段 | 说明 |
|---|---|
| `type` | `static`（从当前状态求静平衡，时刻不变，速度清零）、`kinematic`、`dynamic`（算到 `end_time_s`） |
| `end_time_s` | 这一段算到的绝对时刻（同 Adams SIMULATE 的 END），要比上一段晚；`kinematic`、`dynamic` 必须写 |
| `output_steps` | 这一段的输出点数（缺省按时长与 `analysis.output_steps` 的比例） |
| `set` | 这一段开始前改的参数：`[{path, value}]`，JSON 指针同参数研究（ADR-0097 补充十九），改了一直有效 |
| `deactivate` | 这一段起停用的驱动（motions 的 id），之后都不再起作用 |

- 每段接着上一段结束时的位置、速度算（构件的广义坐标不变，只换约束和力），时刻连续；输出把各段接起来，每段的第一个点不重复。
- 某段停用的驱动，之后那几段的驱动力矩记 NaN；运动副、力元不能在段间增删（要增删改模型，另开分析）。
- 同一时刻改参数造成的力突变照算，不做平滑；`static` 段只在当前结构下求平衡。
- 结果里 `stages` 记每段起止时刻和输出点范围，曲线上能标出分段。

## 标准题（实现 PR）

弹簧（k）挂钢块：第一段静平衡，伸长 m·g/k；第二段把刚度改成 4k，动力学算 3 个周期：绕新平衡位置 m·g/(4k) 振动，振幅 3m·g/(4k)，周期 2π√(m/4k)。另一题：驱动转动副 60 rpm 到 0.5 s，停用驱动再自由转到 1 s，后一段角速度保持 360°/s（无摩擦）。

## 影响

- schema PR（本 ADR）：`analysis.type` 加 `stages`、加 `analysis.stages`；实现前求解器遇到 `stages` 报“不支持的分析类型”，所以 schema PR 等实现 PR 过 CI 后紧接着合并；
- 实现 PR：run_model 分段、结果拼接、面板“计算步骤”表、帮助。
