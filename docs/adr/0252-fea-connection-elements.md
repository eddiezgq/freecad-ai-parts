# ADR-0252：有限元算例加弹簧、衬套、轴承、关节四种连接

- 状态：已接受（2026-12-14，Eddie 确认细则-F4）
- 日期：2026-12-14

## 背景

《对标-ANSYS》6.4“关节、轴承、衬套等连接单元”是**无**。现在零件之间只能绑定、接触或螺栓预紧；轴承只能当“柱面支承”接地，不能把轴连到壳体上；弹簧只有夹具用的点弹簧（`point_spring`，接地、只推不拉）。机器人关节、传动轴、减振垫、铰链这些装配都建不出来。

细则-F4 决定 6 定了做法：两组面各用分布耦合连到一个参考点（不把面变硬），参考点之间写弹簧单元或约束方程。施工第 2 步在 CalculiX 2.21 和 2.24 上核实了分布耦合带转动自由度可用（悬臂实体梁端部加弯矩，C3D8I 单元端部挠度与梁理论差 −0.6 %；2.21 要求耦合面写成单元面，不能写成节点集）。

## 决策

`schema/fea-study.schema.json` 的 `connections` 加四种类型，都是“a 组面连 b 组面”，不写 `b` 就是接地：

| 类型 | 必填 | 可选 | 含义 |
| --- | --- | --- | --- |
| `spring` | `a`、`direction`、`stiffness_n_per_mm` | `b`、`preload_n` | 沿一个方向的弹簧，可带装配预压 |
| `bushing` | `a`、`translational_stiffness_n_per_mm`[3]、`rotational_stiffness_nmm_per_rad`[3] | `b`、`axis_dir`、`ref_dir` | 6 个方向各一个刚度（局部坐标：z = axis_dir，x = ref_dir 的投影；不写 = 全局）；某方向 0 = 放开 |
| `bearing` | `a`（轴颈）、`axis_dir` | `b`（座孔）、`radial_stiffness_n_per_mm`、`axial`（free / fixed）、`axial_stiffness_n_per_mm` | 转动和偏摆不限；刚度不写 = 理想刚性 |
| `joint` | `kind`、`a`；`revolute`、`cylindrical`、`translational` 还要 `axis_dir` | `b`、`point_mm` | fixed / revolute / cylindrical / translational / spherical |

刚度字段带单位后缀（N/mm、N·mm/rad），只在仓库标准单位下使用。

## 理由

- **刚度只能由人给或从零件库读，不估**：弹簧、衬套刚度是必填；轴承刚度不写时按“理想刚性”算，这是建模选择（和现在柱面支承的做法一样）、会在结果里写明，不是按轴承尺寸套公式估一个数。
- **四种分开写，不做一个通用“连接”加一堆开关**：每种的必填字段不同，分开写 schema 能直接拦住缺字段（比如转动关节没给轴线）；界面上也是四个不同的东西。
- **关节只做五种**：fixed、revolute、cylindrical、translational、spherical 覆盖机器人关节、滑轨、球头、铰链。万向节、平面、槽、通用关节留到以后，加的时候扩 `kind` 枚举、另写 ADR。
- **轴承不单列“深沟球 / 圆锥 / 角接触”**：本轮只关心它在结构里约束什么、刚度多大；轴承选型和寿命在零件库那一侧（`engine/`）。
- **接地用“不写 b”表示**，不另加类型：和点弹簧、柱面支承的区别是这四种连的是零件对零件，接地只是 b 缺省的特例。

## 影响

- 本 ADR 只改 schema（单独一个 PR）；求解器写法、结果里的连接力、可信度检查在细则-F4 的 PR ③。
- 正例 `tests/fixtures/fea-study/valid/connections_f4.json` 覆盖四种类型；反例 8 个（缺刚度、刚度为 0、刚度个数不对、ref_dir 没有 axis_dir、轴承缺轴线、轴向刚度没说轴向限不限、转动关节缺轴线、关节类型不认识）。
- 本 PR 合进去以后、PR ③ 之前，界面不会生成这四种连接；紧接着的 PR ②（接触诊断）第一件事就是在读入算例时对这四种报“暂不支持（细则-F4 PR ③）”——否则现有代码会把它们当成接触对写进求解器（不是“接触”的连接都走接触分支），属于悄悄算错。
