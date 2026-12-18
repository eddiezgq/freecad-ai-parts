# ADR-0270：问渠CAM 等残高精加工对标补全——里外顺序、顺逆铣、限圈数、坡度范围、偏置倒圆、交汇处补刀、参数面板（对标清单 B6）

- 状态：已接受（2026-12-17；项目负责人 12-15“好，继续”：P0 的 ◐ 项往 ● 推；B5 之后做 B6）
- 日期：2026-12-17
- 补充：ADR-0168（等残高 `finish3d.scallop`）、ADR-0169（提速）、ADR-0263（平行精加工的坡度范围）、ADR-0268（加工边界）、ADR-0269（陡缓分区；
  当时把 Smooth Offsets、Remove Cusps at Junctions 留给 B6）

## 背景

对标清单 B6“等残高 / 三维偏置（Scallop）”是 ◐：内核从区域边界往里一圈圈偏置，相邻圈距离 = 行距，但工序上除了行距 / 残留高度什么都不能设。
对照 Fusion Scallop 参考页（出处见文末），主流等残高的参数有：

- **Inside/Outside Direction**：从外往里 / 从里往外 / 按最短路程；**Link from Inside to Outside**。
- **Direction**：顺铣 / 逆铣 / 两种都要（往复）。
- **Limit Number of Stepovers** + **Number of Stepovers**：只沿边界走几圈（不限时铺满）。
- **From/To Slope Angle**：只铣坡度在这个范围里的面。
- **Contact Only**、加工边界、余量、光顺（Smoothing，出 G 代码时把短线并成圆弧）。
- Steep and Shallow 页的等残高缓区另有 **Smooth Offsets**（偏置圈尖角倒圆）和 **Remove Cusps at Junctions**（几股偏置交汇处补刀）。

问渠现状：圈的顺序是从外往里（内核算出的顺序），走向是等值线算出来的方向（没有顺逆铣的概念），圈数不限，没有坡度范围；
交汇处（几股偏置碰头的地方）最后一圈到中线的距离可以接近一个行距，那里的残留高度可到设定值的约 4 倍；圈在区域凹角处的尖角原样走。
加工边界、余量、只在接触处（`kind != 0`）已有（ADR-0268 / ADR-0168）；G 代码的圆弧拟合另有（ADR-0247 去点）。

## 决策

1. **里外顺序** `ScallopOrder`：`outside_in`（缺省，原样）/ `inside_out`（整组圈倒过来）/ `shortest`（按最近邻排，同其他精加工）。
2. **走刀方向** `ScallopDir`：`any`（缺省，原样：等值线算出来的方向）/ `climb` / `conventional` / `both`。
   约定（主轴正转）：顺铣 = 还没铣的一侧在走刀方向右边。从外往里铣时没铣的是圈里面，顺铣 = 顺时针；从里往外铣时没铣的是圈外面，顺铣 = 逆时针；
   按最短路程时按从外往里的约定。逆铣反过来。`both` = 相邻两圈方向交替（第一圈顺铣），少一段回程。
3. **限圈数** `ScallopPasses`：0（缺省）= 不限；N > 0 只出离边界最近的 N 层圈（一层可以有几个圈）。
4. **坡度范围** `SlopeFrom` / `SlopeTo`（与平行、等高共用属性）：区域再与“接触点坡度在范围里”求交，偏置从这个新区域的边界起算。
   起始坡度大于 0 时，刀下没零件的地方也不铣（同 ADR-0263）。
5. **偏置倒圆** `SmoothDist`（mm，0 = 不倒，缺省）：出刀路前把每一圈在 XY 里做拉普拉斯光顺，每点离原位置不超过这个距离（逐次限位），
   再按精确刀位落 Z、按公差加密——刀位只会落在零件上，不会过切；相邻两圈的距离因此最多变 2 × 倒圆距离（写进说明）。
   只用来出刀路，下一圈仍按没倒圆的圈推距离，行距不累计偏。
6. **交汇处补刀** `ScallopJunction`（缺省不勾）：铺满（不限圈数）时，最后一圈推完，若区域里还有结点离已铣圈的距离超过半个行距，
   就在“已走距离 + 半个行距”处再出一层圈（同样做牛顿修正）。这样区域里每个结点离最近的刀路不超过半个行距（加网格误差），
   交汇处的残留高度不超过设定值。
7. **陡缓分区的缓区等残高**（ADR-0269）也用第 5、6 条：陡缓分区、三维残料精加工的缓区选等残高时，`SmoothDist`、`ScallopJunction` 一起生效。
8. **参数面板**：等残高的设置页加一页“等残高”：里外顺序、走刀方向、限圈数、坡度范围、偏置倒圆、交汇处补刀；陡缓分区页加“偏置倒圆”“交汇处补刀”
   （缓区选等残高时可用）。新属性 `ScallopOrder`、`ScallopDir`、`ScallopPasses`、`SmoothDist`、`ScallopJunction`，旧文档打开时补上，
   缺省值 = 原来的行为（已有工序算出的刀路不变）。复制工序带着走。
9. **不做**：等残高的连续螺旋（Fusion 缓区 Continuous）；`Link from Inside to Outside` 的单独开关（问渠由第 1 条的三档代替）；
   Up/Down Milling（只给可转位刀片用）。

## 对标验收（ADR-0166 三条）

- **行为对照**（Fusion Scallop 参考页）：

  | Fusion 参数 | 问渠CAM | 说明 |
  |---|---|---|
  | Inside/Outside Direction | 有（`ScallopOrder` 三档） | |
  | Direction：Climb / Conventional / Both | 有（`ScallopDir`） | 另有“不限”保持原来的方向 |
  | Limit Number of Stepovers / Number of Stepovers | 有（`ScallopPasses`） | |
  | From / To Slope Angle | 有（`SlopeFrom` / `SlopeTo`） | |
  | Smooth Offsets（Steep and Shallow 页） | 有（`SmoothDist`） | |
  | Remove Cusps at Junctions（Steep and Shallow 页） | 有（`ScallopJunction`） | 按“离刀路不超过半个行距”补一层 |
  | Boundaries、Contact Only、Stock to Leave | 原来就有 | ADR-0268、ADR-0168 |
  | Smoothing（出 G 代码的圆弧拟合） | 原来就有 | ADR-0247 |
  | Continuous（缓区连续螺旋）、Up/Down Milling | 无 | |

- **结果对照**（拿不到主流软件的实际输出，用解析解对照）：标准题见 `tests/test_cam_scallop_0270.py`：
  1. 平顶上的方形区域：从里往外 = 从外往里的圈整组倒序；顺铣（从外往里）每圈有向面积都小于 0（顺时针），逆铣都大于 0，往复交替。
  2. 限 3 圈：只出前 3 层，与不限时的前 3 层完全相同。
  3. 半球（球面）只铣坡度 0–30°：刀路接触点坡度都在 30° + 网格误差以内；坡度 30–90° 时接触点都不小于 30° − 网格误差。
  4. 方形区域的交汇处：不补刀时有结点离刀路超过 0.6 个行距；补刀后所有结点离刀路不超过 0.5 个行距 + 网格步长。
  5. 偏置倒圆 0.3 mm：每点离未倒圆的圈不超过 0.3 mm（加公差）；圈上最大转角明显变小（方形区域的直角圈变圆）；过切自查通过。
  6. FreeCAD 端到端（平板上的锥台，球头 Ø6）：缺省参数与不给这些参数时出的动作表完全相同；各选项都出得来、过了逐点过切自查；
     工序属性改了重算、复制工序带着走。
- **用时**（上面的锥台件、行距 2 mm，整道工序含出刀路、查过切，单线程）：缺省 6.2 s；交汇处补刀 5.7 s（本件没有加圈，动作数相同）；
  偏置倒圆 0.3 mm 7.5 s（点多了约 35 %）；顺铣 + 最短路程 6.5 s。
- **实机**：没有机床，未做。

B6 做完这些仍记 ◐：没有与主流软件并排出刀路，缓区连续螺旋没做。

## 出处

- Autodesk Fusion：Scallop Finishing reference：https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUID77067110-3D88-4DA7-B171-6B27F04CF8B3.htm
- Autodesk Fusion：Steep and Shallow reference：https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUID-A6933B73-D98F-43AD-BCFD-A450D91C4E61.htm
