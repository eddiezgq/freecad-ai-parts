# ADR-0186：运动副驱动速度函数、加速度函数（问渠 CAD 0.7.6）

- 状态：已接受（wenquest-cad `docs/细则-0.7.6.md` 第 6 步；Eddie 2026-12-06 11:52 确认细则“好”，细则写明 1.9 的 schema 改动随细则一并同意）
- 日期：2026-12-06

## 背景

对标 Adams（wenquest-cad `docs/对标-Adams.md` 第 1.9 行）：Adams 的 Motion 可以给位移、速度或加速度随时间的函数，速度、加速度驱动要给初始条件。
问渠的 `motions[]` 现在只有两种写法：

- `speed`：匀速；
- `function`：位移随时间的函数，t = 0 时位移为 0（相对装配位置）。

电机按速度曲线（梯形速度、S 曲线）给、伺服按加速度给的机构，现在要用户自己积分成位移函数再填，容易错，也和 Adams 的用法对不上。

## 决策

`motions[]` 加两个可选字段，mbd-model/1 版本号不变：

- `kind`：`function` 给的是什么。
  - `displacement`：位移（缺省，照旧，旧模型结果不变）。
  - `velocity`：速度，rotation 是 °/s、translation 是 mm/s。求解时积分成位移，t = 0 时位移为 0。
  - `acceleration`：加速度，rotation 是 °/s²、translation 是 mm/s²。积分两次，t = 0 时位移为 0、速度为 `initial_velocity`。
- `initial_velocity`：只用于 `kind = acceleration`，单位同速度，缺省 0。

规则：

- `kind`、`initial_velocity` 只和 `function` 一起用，不和 `speed` 一起用（`speed` 本身就是匀速）。
- t = 0 的位移一律为 0，与现有约定（相对装配位置）一致，所以不加“初始位移”字段。
  Adams 的 ICDISP 在这里就是装配位置；要从别处开始，先把装配体摆到那里。

## 实现要点（下一个 PR）

- 约束仍是位移约束 Φ = q_rel − F(t)，F′、F″ 用于速度、加速度方程。
  - velocity：F = ∫₀ᵗ v，F′ = v，F″ = v′；
  - acceleration：F = v₀·t + ∫₀ᵗ (t − s)·a(s) ds，F′ = v₀ + ∫₀ᵗ a，F″ = a。
- 积分用自适应高斯积分，误差上限远小于约束容差；结果按时间缓存，积分器反复取同一时刻时不重算。
- 界面驱动表的“驱动”下拉加“速度函数”“加速度函数”，加速度函数可填初始速度；函数编辑器预览照用。
- 标准题：同一运动，分别按位移、速度、加速度三种写法给，三种结果的位移、速度、驱动力矩一致（差 < 1e-6）。

## 不做

- Adams 基本副里的“方向一致”（Orientation）：模型文件里也没有。细则第 1 步的偏差里建议并到这次 schema 改动，Eddie 还没定；定了再另写 ADR，本 ADR 不含。
- 恒速副：细则定本批不做。

## 后果

- 旧模型不受影响（不写 `kind` 就是位移）。
- schema 改动单独成 PR（本 PR），实现另一个 PR。
