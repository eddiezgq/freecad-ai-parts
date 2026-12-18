# ADR-0272：问渠CAM 三维残料精加工对标补全——指定参考刀、检测下限、顺角 / 横角两种刀路、参数面板（对标清单 B8）

- 状态：已接受（2026-12-17；项目负责人 12-15“好，继续”：P0 的 ◐ 项往 ● 推；B7 之后做 B8）
- 日期：2026-12-17
- 补充：ADR-0168（三维残料精加工 `finish3d.rest_finish`：按参考刀算残料区、区内陡缓分区）、ADR-0169（外缘误判、提速）、
  ADR-0173（逐级换刀）、ADR-0266（三维残料开粗的参考刀属性）、ADR-0269（陡缓分区参数对 rest_finish 也生效）、ADR-0271（清根）

## 背景

对标清单 B8“三维残料精加工”是 ◐：按前面最后一把精加工刀（参考刀）走完留下的表面与本刀走完留下的表面之差找残料区，区里按陡缓分区出刀路；
陡缓分区的分界角、重叠、缓区平行 / 等残高、先陡后缓等参数已在 ADR-0269 开出来。
对照 Fusion 的 Corner（三维残料精加工）页（出处见文末），主流的参数有：

- **Reference Tool**：参考刀（必须比本刀大），按它铣不到的地方找残料。
- **Detection Limit**：检测下限，值越大找出的残料越少，用来不理会很小、不值得花时间的残料。
- **Threshold Angle**、**Priority**、Steep / Shallow Passes 的 **Type** 和 **Stepover**：陡缓分界、先后、两区的刀路样式。
- 刀路样式（Choice of passes 页）：**Along**（顺着角走，例如沿内角；分 with maximum stepover / with constant stepover）、
  **Across**（横着角走，一般用在陡处，免得刀顺着竖直内角直上直下）。
- 加工边界、上下高度、Contact Point Boundary。

问渠现状：参考刀只能是“本装夹排在前面的最后一把精加工刀”，不能指定；检测下限（`rest_thickness_mm`，缺省 5 × 公差）内核有、工序上没有；
刀路只有陡缓分区一种（陡区等高、缓区平行或等残高），没有顺角、横角。加工边界、高度已有（ADR-0268）。

## 决策

1. **指定参考刀**：三维残料开粗的 `RestSource` / `RefDiameter` / `RefCornerR`（ADR-0266）对三维残料精加工也生效：`RestSource = ref` 时按
   直径 + 刀尖圆角定参考刀（0 = 平底，等于半径 = 球头），缺省 `ops` = 原来的做法（本装夹排在前面的最后一把精加工刀）。参考刀不比本刀大时报错
   （与 Fusion 相同，残料区只会是空的）。
2. **检测下限** `RestThickness`（mm，0 = 缺省 5 × 公差）：两把刀留下的表面差超过它才算残料。
3. **刀路样式** `RestPattern`：`steep_shallow`（缺省，原样）/ `along`（顺角）/ `across`（横角）。两种新样式都按**参考刀的折痕线**定“角”：
   参考刀同时碰两个面的地方（与清根同一套找法，ADR-0168 / ADR-0271，双切角 `PencilAngle`），残料就在这些线两侧。
   - **顺角**（Along with constant stepover）：每条折痕线两侧按行距一条条偏置，偏置量不超过 参考刀半径 − 本刀半径（直角内角时残料带
     正好这么宽），每条偏置线只留落在残料区里的部分（断开处分成几段），按真刀落 Z、按公差加密。一条线从中线往外（同 ADR-0271 第 3 条），
     相邻两条往复走。
   - **横角**（Across）：沿折痕线每隔一个行距取一点，过这点作垂直于折痕线的横线，半宽同上，只留残料区里含这一点的那一段，按真刀落 Z、
     按公差加密，相邻两条往复走。
   刀位只落在零件上，出刀路后照样逐点查过切。折痕线以外的残料（参考刀没有双切的地方，如参考刀与本刀都能进、只是刀尖圆角不同的平底残料）
   这两种样式不管，写进说明，要全都铣用缺省的陡缓分区。
4. **参数面板**：三维残料精加工的设置页加一页“残料”：参考刀来源（前面的工序 / 指定）、参考刀直径、刀尖圆角、检测下限、刀路样式
   （陡缓分区 / 顺角 / 横角）；顺角、横角时陡缓分区页不起作用。新属性旧文档打开时补上，缺省值 = 原来的行为。复制工序带着走。
5. **不做**：Along with maximum stepover（按残料带宽度变行距）；五轴的 Along 全区域；陡区、缓区分别选样式（问渠由第 3 条整道工序选一种代替）。

## 对标验收（ADR-0166 三条）

- **行为对照**（Fusion Corner 页、Choice of passes for the Corner toolpath 页）：

  | Fusion 参数 | 问渠CAM | 说明 |
  |---|---|---|
  | Reference Tool | 有（`RestSource` = ref + 直径 + 刀尖圆角） | 原来只能自动取前一把精加工刀 |
  | Detection Limit | 有（`RestThickness`） | |
  | Threshold Angle、Priority、Steep / Shallow Type（等高 / 平行 / 等残高） | 原来就有 | ADR-0269 |
  | Along with constant stepover | 有（`RestPattern = along`） | |
  | Along with maximum stepover | 无 | |
  | Across | 有（`RestPattern = across`） | |
  | Machining Boundary、Heights、Contact Point Boundary | 原来就有 | ADR-0268 |

- **结果对照**（拿不到主流软件的实际输出，用解析解对照）：标准题见 `tests/test_cam_rest_finish_0272.py`：
  1. 平板上立方块，参考刀球头 Ø6、本刀球头 Ø2，行距 0.4：顺角——方块直边旁的刀路离墙的 XY 距离为常数（每条变化 ≤ 公差），
     各条的距离 = 3 − k × 0.4（k = 0…5，≥ 1），即落在 [R本, R参]；横角——直边旁每条刀路是垂直于墙的直线（沿墙方向坐标不变）、
     相邻两条间距 = 行距（± 网格误差），离墙距离在 [R本, R参] 里。
  2. 覆盖：两种样式下残料区（未外扩）里每个结点离最近刀路的 XY 距离不超过 半个行距 + 网格步长。
  3. 检测下限：取大于最大残料厚度时没有残料区（报“没有刀路”）；缺省与原来的结果完全相同。
  4. 指定参考刀 Ø6 与“前面有一道 Ø6 精加工”算出的刀路完全相同；参考刀不比本刀大时报错。
  5. 过切自查通过；FreeCAD 端到端：缺省参数与不给这些参数时出的动作表相同、各选项都出得来、工序属性改了重算、复制工序带着走。
- **用时**（60×60 平板上立 20×20×10 方块，参考刀球头 Ø6、本刀球头 Ø2、行距 0.3 mm，整道工序含出刀路、查过切，单线程）：陡缓分区 3.8 s（3907 个动作）；顺角 2.0 s（432）；横角 2.0 s（676）。
- **实机**：没有机床，未做。

B8 做完这些仍记 ◐：没有与主流软件并排出刀路，按带宽变行距的顺角没做。

## 出处

- Autodesk Fusion：Corner milling strategy：https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/3D-CORNER-READ.htm
- Autodesk Fusion：Generate a Corner toolpath：https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/3D-CORNER-FINISHING-TASK.htm
- Autodesk Fusion：Choice of passes for the Corner toolpath：https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/3D-CORNER-CHOICE-OF-TOOLPATH.htm
