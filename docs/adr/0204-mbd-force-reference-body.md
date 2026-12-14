# ADR-0204：力、力矩的参考零件 ref_body（对标 Adams 1.10 力的参考坐标系）

- 状态：已接受（Eddie 2026-12-08 21:07“好，开始”；wenquest-cad docs/细则-0.7.6.md 第九节第 5 项）
- 日期：2026-12-08

## 背景

对标 Adams 表 1.10“力：单分量、矢量力 / 力矩，作用点任意”还缺一样：力的方向跟着另一个零件转。Adams 的力有参考坐标系（RM 标记），可以挂在任何零件上。

mbd-model/1 的 `forces[]` 里，`type: force` 和 `type: torque` 只有 `frame`：
- `ground`：方向在地面系里不变；
- `body`：方向跟着受力零件自己转。

做不出的典型例子：
- 转盘上的滑块受沿转盘径向的力；
- 小车上的推杆推另一个零件，推力方向跟着小车走。

## 决策

`type: force` 和 `type: torque` 加可选字段 `ref_body`（构件 id，或 `ground`）：

- 分量方向跟着 `ref_body` 转；
- 和其他方向一样，分量按装配好时（t = 0）的地面系写；t = 0 时各构件坐标系与地面同向，所以写法不变，只是“跟谁转”换了；
- 作用点仍在 `body` 上（力）；
- 写了 `ref_body` 就不能再写 `frame: body`（两者都说“跟谁转”，schema 用 `dependentSchemas` 拒绝）。`frame: ground` 或不写可以；
- `ref_body: ground` 等同 `frame: ground`；`ref_body` 等于 `body` 时等同 `frame: body`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `forces[].ref_body`（force、torque） | 构件 id 或 ground | 分量方向跟着它转 |

## 理由

- 不改 `frame` 的枚举：已有模型文件和读它的代码都不受影响；
- 用一个构件 id，而不是新造“标记”：mbd-model/1 里方向都按地面系写、构件系在 t = 0 时与地面同向，标记的朝向信息是多余的。界面里也只要多一个下拉框。

## 影响

- schema：`schema/mbd-model.schema.json` 加字段（本 PR，只改 schema，附测试）。
- 实现另一个 PR：
  - 求解器：力的方向在每个时刻乘 `ref_body` 的转动矩阵。力矩同样处理；
  - 雅可比：力随 `ref_body` 的转角变化，对它的欧拉参数有导数。和 `frame: body` 一样，按数值或解析处理；
  - 加力 / 加力矩对话框：“方向随零件转”改成下拉：地面 / 受力零件 / 其他零件；
  - 中英文、帮助。
- 验收（服务器 bench-mbd）：
  - 转盘匀速 ω 转，盘上滑块沿径向移动副，受随转盘转的径向恒力 F：滑块相对转盘的径向运动对手算（r̈ = F/m + ω²r）；
  - 方向恒指向径向（与转盘转角一致）。
