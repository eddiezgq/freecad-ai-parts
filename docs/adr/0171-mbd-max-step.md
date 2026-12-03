# ADR-0171：多体分析加“最大步长” max_step_s（对标 Adams 求解器设置 HMAX）

- 状态：提议
- 日期：2026-12-03

## 背景

问渠 CAD 0.7.3 细则（wenquest-cad `docs/细则-0.7.3.md`，Eddie 12-03 确认）第 2.3 行：求解器设置要和 Adams 一样能设积分器、相对 / 绝对误差、最大步长，并存进文档。现在 schema 里 `analysis` 已有 `integrator`、`rtol`、`atol`，没有最大步长。

Adams 的动力学设置里 HMAX 是常用项：短时冲击、窄脉冲驱动、接触只在很短距离里出现时，变步长积分器可能一步跨过去，看不到事件。用户限制最大步长是公认做法（Adams 帮助 INTEGRATOR/HMAX）。

## 决策

`analysis` 加可选字段 `max_step_s`（数，> 0，单位 s）：

- DOP853、Radau、BDF：作为 `solve_ivp` 的 `max_step` 传入，与已有的“时间函数过渡区间宽度”限制取小者。
- HHT：每步步长不超过 `max_step_s`。
- 不写：与现在一样（不限制）。
- 报告的“求解器”一栏记下用到的最大步长。

## 理由

- 只加一个可选字段，现有模型结果不变。
- 单位用 s，字段名带单位后缀（项目规矩）。
- 考虑过用“最小输出点数”代替：输出点只决定记录，不限制积分器内部步长，挡不住跨过窄脉冲，不采用。

## 影响

- schema：`analysis.max_step_s`；新增非法用例 `max_step_not_positive.json`。
- 实现（单独 PR）：`analysis/mbd/dae/solve.py`、`hht.py` 读这个值；面板“求解器设置”加积分器（含 Radau、BDF）、相对误差、绝对误差、最大步长，存进分析设置对象。
