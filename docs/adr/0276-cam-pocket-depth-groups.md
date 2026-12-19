# ADR-0276：问渠CAM 型腔底面深浅不一时按深度分组出刀路（对标清单 A2）

- 状态：已接受（2026-12-19；项目负责人 12-15“好，继续”、12-18“好”：P0 的 ◐ 项往 ● 推；A5 之后做 A2）
- 日期：2026-12-19
- 补充：ADR-0104（2.5 轴铣用 FreeCAD CAM 出刀路）、ADR-0106 Q3b（型腔底面自动找）、ADR-0275（测出这个问题）

## 背景

做 ADR-0275 时在双腔件（120 × 80，左腔 40 × 40 深 12、右腔 30 × 20 深 8）上量出：铣型腔（`pocket`）、残料清角（`rest`）
不点选底面时，问渠把零件上所有型腔底面一起交给一个 FreeCAD 型腔工序（PocketShape），左腔**只铣到 −8**，少铣 4 mm，
仿真与零件比对时这 4 mm 是“欠切”（多留料），不会报过切，所以以前的测试没有查出来。

查 FreeCAD 源码（`Mod/CAM/Path/Op/PocketShape.py`，`areaOpShapes`）：选中的水平面合并后，每个面都
`translate(0, 0, FinalDepth − ZMin)` 挪到**同一个最终深度**再往上拉伸成切除体；最终深度缺省取选中面里最高的那个。
所以一次给它深浅不一的底面，深的只铣到浅的那层。

主流软件选几个不同深度的轮廓时各按各的深度铣：Fusion 的底面高度（Bottom height）缺省“From Contours”，
选了几个 Z 高度的轮廓就在各自的高度出刀路，只有把底面高度改成固定值才全挪到同一高度（Autodesk 论坛 Fusion CAM 团队答复，出处见文末）。

## 决策

型腔、残料清角在建 FreeCAD 作业时，先把底面（点选的或自动找的）**按高度分组**（ZMax 相差不超过 `DEPTH_GROUP_TOL` = 1e-4 mm 算同一组），
**浅的组在前**，每组建一个 PocketShape，各自按本组底面定最终深度；余量、层深、步距、残料、连接设置每组一样。
这几个 FreeCAD 工序在问渠里仍算**一道工序**：刀路按组的先后接起来（每组开头 FreeCAD 自己从安全高度下刀），
工序名取第一组的。底面同深时只有一组，刀路与原来完全相同。

- 台阶腔（外圈浅、中间再深）：浅的那组底面是带内孔的环形面，PocketShape 只铣环形区域到浅的深度；深的那组从毛坯顶面
  一直拉伸到深底，中间整块从上到下都铣掉，不漏料。
- FreeCAD 残料清角（`UseRestMachining`）按作业里排在前面的工序算残料，分组后前面多了本工序的浅组，深组照样只铣剩下的。
- 自适应开粗（FreeCAD Adaptive）不动：它本来按每个区域自己的深度算（这次没发现问题，留到 A3 对标时实测）。

## 验证

- `tests/test_cam_pocket_depth_0276.py`
  - 双腔件 φ10（EM10）层深 3：底面分两组、浅的在前；切削层 −2、−5、−8（两腔）与 −11、−12（只在左腔）；
    仿真（格宽 0.2）左腔中间铣到 −12（原来 −8）、右腔中间 −8、型腔内与零件比无过切（≥ −0.02）。登记 CAM-455。
  - 台阶腔（外 60 × 60 深 5、中间 20 × 20 深 12）：中间 −12、台阶面 −5、无过切；两个同深的腔仍是一组。
- ADR-0275 残料清角测试、ADR-0274 连接测试照样通过。
- 原有 2.5 轴测试（freecad25d、links2d、pocket_wear_comp、mill_k4a、small_l、small_p1j、process、holes_k2、benchmarks）全部通过。

## 后果

- 深浅不一的型腔不再欠切；切削时间比原来长（左腔多铣两层），这是原来少铣的部分。
  ADR-0275 测试里“残料来源 = 前面的工序”（FreeCAD 残料清角）的切削时间随之从 457.6 s 变成 591.1 s（左腔现在铣到底）；在制毛坯 297.9 s、参考刀 128.2 s 不变，比值仍在限值内。
- 每组之间多一次抬刀回安全高度、换到下一组下刀；连接设置（ADR-0274）按接起来的刀路处理，照样生效。
- 对标清单 A2 仍 ◐：岛屿、开放边型腔、底与壁分开精修还没逐项对过主流。

## 出处

- FreeCAD 源码 `src/Mod/CAM/Path/Op/PocketShape.py`（`ObjectPocket.areaOpShapes`：水平面挪到 FinalDepth 后拉伸）
- Autodesk Fusion 帮助：Bottom height（https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/MFG-REF-BOTTOM-HEIGHT.htm）
- Autodesk 论坛 Fusion Manufacture “One level pocket”（https://forums.autodesk.com/t5/fusion-manufacture/one-level-pocket/td-p/5468004）：缺省底面 From Contours，各 Z 高度分别出刀路
