# 06 平缝机整机 · 典型案例 / Lockstitch machine · whole-machine case

问渠平缝机 WQ-LS（《缝纫机设计与制造》网页书第 3–8 章的虚拟样机，示意设计）在问渠多体动力学里只用界面搭起来、算、和独立手算逐项对照。
来由：wenquest-cad `docs/细则-0.7.6.md` 第十五节（Eddie 2026-12-12）。服务器实测（GitHub Windows、发布版问渠 CAD）由 wenquest-cad
`tools/bench_lockstitch.py` 完成，即最终验收。

The WenQuest WQ-LS lockstitch machine (the virtual prototype of the web book *Sewing Machine Design and Manufacturing*, chapters 3–8; an
illustrative design) built, solved and checked item by item against independent hand calculations, using the WenQuest MBD panel only.

## 文件 / Files

| 文件 File | 内容 Contents |
| --- | --- |
| `step/*.step` | 机壳、上轴（含曲柄盘、平衡块、挑线曲柄、带轮、手轮）、针杆连杆、针杆、挑线杆、挑线连杆、下轴、旋梭，摆在针杆上止点（φ = 0）。由 wenquest `textbook/web-editions/sewing/models/export_step.py` 从 `proto_lockstitch.py` 导出，尺寸不改 / parts at needle top dead centre, exported unchanged from the prototype |
| `lockstitch-case.json` | 转轴、铰点坐标（mm，y 向上、x 沿上轴）、曲柄滑块与挑线四连杆参数、钩线时刻 / axes, pin points, mechanism parameters |
| `handcalc.py` | 与求解器无关的手算（只用 numpy）：曲柄滑块、四连杆闭合式；牛顿—欧拉逐件铰点力；两轴承静力分解（含上轴动不平衡力偶）；能量法起动时间；ISO 281 L10；切片梁单元 / solver-independent hand calculations |

## 怎么搭 / How it is built

- 运动副（装配工作台关节）：上轴、下轴、旋梭转动副；针杆机构 曲柄销圆柱副 + 连杆下销球副 + 针杆移动副；挑线四连杆 转动副 + 球副 + 圆柱副；
  下轴—旋梭齿轮关节（节圆半径按齿数 36:18 取 20.667 / 10.333 mm）。平面机构在三维里全用转动副会多出冗余约束，把弹性支承的轴锁住——这样搭冗余为 0。
- 面板：同步带（“加皮带…”，每段 200 N/mm、初拉力 60 N，示意）、两个 NSK 6201（“加轴承…”，弹性支承）、电机 SGM7J-04A（“加电机…”，零件库特性）、
  柔性联轴器（衬套，只传扭矩）、上轴柔性体（45 钢）。

## 结果（本机 FreeCAD 1.0.2；服务器结果见 wenquest-cad 细则十五“验收”）/ Results

| 项 Item | 问渠 WenQuest | 手算 Hand | 差 Diff |
| --- | --- | --- | --- |
| ① 针杆行程、位移、速度（5000 r/min） | 31.000000 mm | 2r = 31 mm；曲柄滑块闭合式 | 位移 9e-12 mm、速度 4e-12 m/s |
| ② 挑线供线量 | 最大 81.5527 mm | 书里四连杆算法（LK0） | 3.5e-11 mm |
| ③ 旋梭转角 / 下轴 | −2.000000 | 外啮合 36:18 | 9e-13 rad |
| ④ 上轴驱动力矩峰值 | 3.3860 N·m | 功率平衡 dE/dθ | 8e-7 N·m |
| 上轴总径向力峰值 | 440.067 N | 牛顿—欧拉逐件 | 3e-5 N |
| ⑦ 电机起动到 5000 r/min | 89.13 ms | 能量法 89.14 ms | −0.02 % |
| ⑤ 前 6201 径向载荷（5000–5600 r/min 峰值） | 471.7 N | 静力分解 + 动不平衡力偶 | 均方根 1.1 % |
| ⑥ 同步带起动拉力差 | 26.374 N | J_下轴·α / r = 26.371 N | 0.003 N |
| ⑨ 上轴一阶弯曲（前固定、后铰支） | 236.1 Hz | 切片梁单元 231.9 Hz | +1.8 % |
| 前轴承 L10（5000 r/min 稳态，手算） | — | 当量 258.1 N → 81 768 h | 面板判 unknown（有轴向力、零件库缺 f0，不估） |

## 查出的问题 / Findings

1. HHT 缺省 α = −0.1 对转得快、主惯量不等的零件只有一阶精度：起动算例动能多算 12 %（ADR-0233）——已根治（ADR-0238，广义 α 加速度平均形式）：HHT 起动动能/电机做功 0.9995，与 DOP853 的 0.99957 一致；本例起动仍用 DOP853 作参照。
2. 柔性零件上有转动副时整个装配体算不了（自动测量量）——已修（#1197）。
3. 虚拟样机自身：外啮合使旋梭与上轴反转，钩线时刻梭尖在 256°（书里要 0°）；齿轮节圆半径 20.7 / 10.3 是取整（比 2.0097，每转错 3.5°）。
4. 柔性上轴（3.7 万节点）每个积分步约 1 s，整段升速 + 一转要两个多小时；本例柔体整机只算升速前 6 ms——已提速（ADR-0242，惯性不变量）：每步约 0.055 s，升速 + 一转 82 s；补做 5000 / 5500 r/min 柔体应力，稳速段最大 66.4 / 82.9 MPa，比 1.248 对转速平方 1.21 差 +3.1 %。
5. 柔性上轴模态阻尼比为 0（界面做柔性零件时一律是 0）：5000 r/min 的两倍转频 166.7 Hz 紧挨整机固有频率约 166 Hz，近共振的振动不衰减，0.02 s 快升速时 5000 / 5500 r/min 应力比只有 1.12，结果里没有任何提示——已加提示（ADR-0245）：末段应力里这个频率附近的振动约占平均值 26–35 %，并指出可能是共振；填阻尼比 0.02 后快升速的应力比 1.247（平均 1.221）、不再提示。界面“按柔性体算”表已加“阻尼比”一栏。
