# ADR-0283：问渠CAM 型腔底面、侧壁分开精修（对标清单 A2）

- 状态：已接受（2026-12-19；项目负责人 12-15“好，继续”、12-18“好”：P0 的 ◐ 项往 ● 推；A2 剩下的底壁分开精修接着做）
- 日期：2026-12-19
- 补充：ADR-0106 Q3b（余量）、ADR-0276（型腔按深度分组）、ADR-0277（开放边）

## 背景

ADR-0277 之后对标清单 A2 只剩“底与壁分开精修”。问渠的型腔工序原来只有一道：之字形清中间、最后贴壁一圈，
每层都铣到尺寸；要留余量只能整道工序留（`allow_side` 侧壁余量、`allow_floor` 底面余量），精修得另建工序、自己点面。

主流做法：Fusion 2D 型腔（2D Pocket）“Passes”页有“Stock to Leave”（径向、轴向余量）、“Finishing Passes”
（精修刀数、精修行距：开粗留下的侧壁料最后沿壁铣掉）、“Multiple Depths”里的“Finishing Step-downs”
（最后几层轴向精修）——同一道工序里先粗后精，底面、侧壁各精修一次。Mastercam 型腔（Pocket）同样有“Finish”页
（精修次数、精修量、只在最后深度精修）和“Depth Cuts”的精修层。

## 决策

型腔工序（`pocket`）加精修设置 `finish = {"wall_mm": 侧壁精修量, "floor_mm": 底面精修量, "wall_step_down_mm": 侧壁精修每层切深（可选）}`，
两个精修量都 > 0 时才生效（0 或没给 = 原来的一道工序）。同一道问渠工序里按顺序出三段 FreeCAD 刀路（各深度组都出，ADR-0276）：

1. **开粗**：原来的型腔工序，侧壁余量、底面余量各加上精修量（`allow_side + wall_mm`、`allow_floor + floor_mm`）。
2. **底面精修**：同样的型腔工序（之字形 + 贴壁一圈），只铣最后一层：起始深度 = 底面 + `allow_floor + floor_mm`，
   最终深度 = 底面 + `allow_floor`；侧壁仍让开 `allow_side + wall_mm`（底面精修不碰侧壁，刀不受侧向力）。开放边照 ADR-0277 往外扩。
3. **侧壁精修**：FreeCAD 外轮廓工序（Profile）取同一个底面，`Side = Inside`、外圈和内孔都走（`processPerimeter`、`processHoles`）：
   刀沿型腔外壁、岛屿四周各走一圈，侧壁留 `allow_side`、最低铣到底面 + `allow_floor`；每层切深 `wall_step_down_mm`，
   没给 = 整个深度一刀（φ10 铣 15 深常见；刀不够长、壁深的件由用户给层深）。底面精修留下的贴壁那一条（宽 `wall_mm`）也在这一刀里铣掉。

三段用同一把刀、同一个刀具控制器、同样的转速进给；刀路按“开粗 → 底面精修 → 侧壁精修”接成一道问渠工序。

CAM 工作台工序加属性“侧壁精修量”（`FinishWall`）、“底面精修量”（`FinishFloor`）（mm，缺省 0 = 不分开精修），
工序窗口“连接”页对型腔多两行。

不在这次范围：精修刀数多于一刀、精修单独的进给（Fusion 的 Finishing Feedrate）、残料清角 / 自适应的精修。

## 验证

- `tests/test_cam_pocket_finish_0283.py`（φ10，100 × 80 × 30 方块上 60 × 40 深 15 的方腔，中间 10 × 10 凸台到顶面）：
  - 精修 侧壁 0.5、底面 0.3：底面全部铣到 −15（±0.01），外壁、凸台四周贴壁那一条铣到，没铣到的格子与不精修时一样只在内角
    （差别 < 0.2 个百分点），零件范围内无过切（≥ −0.02），凸台顶面没碰。登记 CAM-457。
  - 只开粗（同一刀路的第一段）时底面停在 −14.7、外壁贴壁 0.5 一条没铣：说明精修那两段真的铣了精修量。
  - 精修 + 最终余量 `allow_side 0.2`、`allow_floor 0.1`：侧壁留 0.2、底面停在 −14.9。
- ADR-0276、0277、0275、0274 和原有 2.5 轴测试照样通过。

## 后果

- 型腔可以一道工序粗精分开：开粗受力大时侧壁、底面不直接成形，精修只切 0.3 ~ 0.5 的量，壁面、底面质量和尺寸更稳。
- 刀路变长（多一层底面、一圈侧壁）；精修量 0（缺省）时刀路与原来完全一样。
- 对标清单 A2 的功能项补齐；仍差与主流软件同一零件并排比刀路和时间，比完才能标 ●。

## 出处

- Autodesk Fusion 帮助：2D Pocket 参数（Passes：Stock to Leave、Finishing Passes、Multiple Depths / Finishing Step-downs）
- FreeCAD 源码 `src/Mod/CAM/Path/Op/Profile.py`（`Side`、`processPerimeter`、`processHoles`、`OffsetExtra`）、`PocketShape.py`
