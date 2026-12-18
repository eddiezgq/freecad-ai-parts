# ADR-0269：问渠CAM 陡缓分区精加工对标补全——缓区等残高、陡区连续螺旋、先陡后缓 / 先缓后陡、陡区按墙加工、参数面板（对标清单 B5）

- 状态：已接受（2026-12-17；项目负责人 12-15“好，继续”：P0 的 ◐ 项往 ● 推；B3、B4、B11、B2 之后做 B5）
- 日期：2026-12-17
- 补充：ADR-0168（陡缓分区 `finish3d.steep_shallow`）、ADR-0169（提速）、ADR-0183（墙根层）、ADR-0184（层深不超过规则切深）、ADR-0188（平坦区让给平坦区工序）、
  ADR-0264（等高精加工）、ADR-0268（加工边界）

## 背景

对标清单 B5“陡缓分区”是 ◐，缺口写的是“三参数联动面板未做”。对照 Fusion Steep and Shallow 参考页（出处见文末），主流陡缓分区的参数有：

- **Shallow pass type**（缓区刀路）：Parallel（平行）/ Scallop（等残高，从外形往里一圈圈偏置）。
- **Wall Clearance**（墙边间隙，平行时）、**Threshold Angle**（分界角）、**Overlap Distance**（重叠距离）。
- **Stepdown Mode**（层深方式）：Constant stepdown（固定层深）/ Constant Cusp（按坡度恒残高）；**Cusp Height**（残留高度，反算行距、层深）。
- **Continuous**（连续）：陡区的闭合等高环换成螺旋下降，少抬刀。
- **Steep First**（先陡后缓）与默认的先缓后陡；**Maximum Remaining Stock**（同一高度附近的墙一起铣，否则一面墙铣到底再换下一面）。
- Smooth Offsets（等残高尖角倒圆）、Remove Cusps at Junctions（等残高交汇处补一刀）。

问渠现状（ADR-0168）：分界角、重叠距离、墙边间隙、恒残高 / 固定层深、残留高度反算行距都在内核里，但工序属性和设置页一个都没有，用户只能用缺省值；
缓区只有平行；陡区每层一个个闭环、每层抬刀；陡区、缓区的顺序是“陡区按最近邻、再缓区”，不能改。

## 决策

1. **缓区刀路** `ShallowType`：`parallel`（缺省，原样）/ `scallop`（等残高）。等残高用 `finish3d.scallop`，区域 = 缓区外扩重叠距离（同平行），
   行距同平行（残留高度反算或填的行距）；墙边间隙只对平行有用（同 Fusion）。三维残料精加工（`rest_finish`）共用这一项。
2. **陡区连续螺旋** `Continuous`：相邻两层各一个闭环、一一对应（下层环的每点离上层环不超过“2 倍行距 + 层深 / tan 分界角”，且两边都只有这一个候选）时，
   把这两层接成一圈螺旋：两环按弧长等分成同样点数，下层环从离上层环起点最近的点开始、走向一致；第 k 点的 XY 是两环第 k 点按 t = k/N 插值，
   Z = 上层 + t ×（下层 − 上层），再与该 XY 处的精确刀位（`drop`）取大——只会抬、不会过切。一串对应的环接成一条螺旋，最后一层再整圈走一遍（清底）。
   对不上的环照旧一圈一圈走。
3. **先后顺序** `SteepFirst`：勾 = 先陡后缓（缺省，与原来一致）；不勾 = 先缓后陡。
4. **陡区顺序** `SteepOrder`：`level`（缺省：同原来，按最近邻）/ `region`（一面墙铣到底再换下一面：陡区外扩带按连通区分组，组内从上往下，
   组按最近邻排；对应 Fusion Maximum Remaining Stock 取小值时的效果）。
5. **参数面板**：陡缓分区、三维残料精加工的设置页加一页“陡缓分区”：分界角、重叠距离（0 = 行距）、墙边间隙、层深方式（恒残高 / 固定层深 + 层深值）、
   缓区刀路、陡区连续螺旋、先陡后缓、陡区顺序。对应工序属性 `Threshold`、`OverlapDist`、`WallClear`、`StepDownMode`、`StepDownFix`、`ShallowType`、
   `Continuous`、`SteepFirst`、`SteepOrder`，旧文档打开时补上（缺省值 = 原来的行为，已有工序算出的刀路不变）。
6. **不做**：Smooth Offsets、Remove Cusps at Junctions（等残高交汇处补刀）——B6 等残高对标时一起做；Maximum Remaining Stock 的连续数值（问渠只给“按层 / 按墙”两档）。

## 对标验收（ADR-0166 三条）

- **行为对照**（Fusion Steep and Shallow Passes 页）：

  | Fusion 参数 | 问渠CAM | 说明 |
  |---|---|---|
  | Shallow pass type：Parallel / Scallop | 有（`ShallowType`） | |
  | Wall Clearance | 有（`WallClear`，平行时） | 原来内核有、没有属性 |
  | Threshold Angle | 有（`Threshold`） | 原来内核有、没有属性 |
  | Overlap Distance | 有（`OverlapDist`，0 = 行距） | 原来内核有、没有属性 |
  | Stepdown Mode：Constant stepdown / Constant Cusp | 有（`StepDownMode` + `StepDownFix`） | 恒残高另受规则切深限制（ADR-0184） |
  | Cusp Height | 有（工序的残留高度 / 行距） | |
  | Continuous | 陡区有（`Continuous`） | 缓区等残高的连续螺旋未做 |
  | Steep First | 有（`SteepFirst`） | 问渠缺省先陡后缓（与原来一致），Fusion 缺省先缓后陡 |
  | Maximum Remaining Stock | 两档（`SteepOrder` = level / region） | 不是连续数值 |
  | Smooth Offsets、Remove Cusps at Junctions | 无 | B6 一起做 |

- **结果对照**（拿不到主流软件的实际输出，用解析解对照）：标准题见 `tests/test_cam_steep_shallow_0269.py`：
  1. 65° 锥面（偏置后刀位面仍是锥面）陡区连续螺旋：相邻层环接成一条螺旋，Z 一路下降（三角面片处被精确刀位抬起不超过 0.02 mm），
     从最上一层降到最下一层；螺旋每点不低于精确刀位、离它不超过 0.05 mm；整条刀路过切自查通过。
  2. 缓区等残高：平顶和 20° 缓坡上的环是同心圆，相邻环半径差在 行距 × cos20° 到 行距之间（± 5 %）；接触点坡度都小于分界角（重叠带除外）；过切自查通过。
  3. 两座火山并排按墙加工：陡区刀路只换一次墙，墙内层号不倒退；按层时与原来的最近邻顺序完全相同。
  4. 平板上 60° 锥台（FreeCAD 实体，球头 Ø6、行距 1）：缺省参数与不给这些参数时出的动作表完全相同；连续螺旋后往下跨一大步的动作少 10 个以上；
     等残高、先缓后陡、按墙都出得来且过了逐点过切自查；工序属性改了重算、复制工序带着走。
- **用时**（上面的锥台件，整道工序含出刀路、查过切，单线程）：原来 6.6 s；连续螺旋 7.5 s；缓区等残高 13.6 s；按墙 7.8 s；先缓后陡 6.7 s。
- **实机**：没有机床，未做。

B5 做完这些仍记 ◐：Smooth Offsets、交汇处补刀没做，没有与主流软件并排出刀路。

## 出处

- Autodesk Fusion：Steep and Shallow reference：https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUID-A6933B73-D98F-43AD-BCFD-A450D91C4E61.htm
- Autodesk Fusion：Steep and Shallow milling strategy：https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/3D-STEEP-AND-SHALLOW-READ.htm
