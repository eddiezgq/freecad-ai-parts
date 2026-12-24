# ADR-0304：问渠CAM 型腔精修多刀、光刀、精修进给、侧壁精修层深（对标清单 A2）

- 状态：已接受（2026-12-24；项目负责人 12-23“好，继续”：P0 的 ◐ 项往 ● 推）
- 日期：2026-12-24
- 补充：ADR-0283（型腔底面、侧壁分开精修）

## 背景

ADR-0283 让型腔一道工序里“开粗 → 底面精修 → 侧壁精修”，但当时明确不做三件事，对标清单 A2 记着“精修只一刀、无单独精修进给”：

- 侧壁精修只有一圈，精修量 0.5 以上或刀长径比大时一刀吃完让刀明显；
- 没有光刀（spring pass：同一位置再空走一圈，把让刀弹回的那点料刮掉）；
- 精修和开粗同一个进给。

另外引擎早就认的“侧壁精修每层切深”（`wall_step_down_mm`）工作台没有入口，深壁只能一刀到底。

主流做法：Fusion 2D 型腔“Passes”页 Finishing Passes 有 Number of Finishing Passes、Finishing Stepover、Finishing Feedrate、
Repeat Finishing Pass（再走一遍最后一刀）；Mastercam 型腔 Finish 页有 Passes（次数）、Spacing（每刀量）、Spring passes（光刀次数）、
“Override feed speed”（精修进给）。

## 决策

`finish` 设置（ADR-0283）加三个可选键，没给时刀路与原来完全一样：

- `passes`：侧壁精修刀数 N（整数 ≥ 1，缺省 1）。侧壁精修量 `wall_mm` 平均分 N 刀，由外往里第 i 刀（i = 1…N）侧壁留
  `allow_side + wall_mm·(N − i)/N`——最后一刀留到最终余量。每刀都是 ADR-0283 的那种 FreeCAD 外轮廓工序（外壁、岛屿四周都走），
  照用侧壁精修层深。
- `spring`：true 时最后一刀原样再走一遍（光刀，切削量 0）。
- `feed_mm_min`：底面精修、侧壁精修（含光刀）的水平进给；下刀（只沿 Z）仍用下刀进给。0 或没给 = 同开粗。

CAM 工作台型腔工序加属性 `FinishPasses`（整数，缺省 1）、`FinishSpring`（缺省否）、`FinishFeed`（mm/min，缺省 0）、
`FinishWallStepDown`（侧壁精修每层切深 mm，缺省 0 = 整个深度一刀），工序窗口“连接”页型腔多四行。
只在侧壁、底面精修量都 > 0（分开精修打开）时才生效；刀数小于 1、进给或层深小于 0 报错。

不在这次范围：底面精修多刀（底面精修量一般 0.1 ~ 0.3，一刀够）、精修单独的转速、残料清角 / 自适应的精修。

## 验证

`tests/test_cam_pocket_finish_passes_0304.py`（同 ADR-0283 的件：100 × 80 × 30 方块上 60 × 40 深 15 的方腔，中间 10 × 10 凸台；φ10）：

- 精修 侧壁 0.6、底面 0.3、3 刀：侧壁精修刀路沿 X 方向离外壁的距离依次 5.4、5.2、5.0（刀半径 + 0.4 / 0.2 / 0），
  每刀切 0.2；仿真结果与一刀精修相同（底面 −15 ±0.01、贴壁铣到、无过切）。标准题登记验证手册。
- 光刀：最后一圈刀位在刀路里出现两遍，仿真结果不变。
- 精修进给 600（开粗 1500）：底面精修、侧壁精修的水平进给都是 600，开粗段仍 1500，下刀段仍是下刀进给。
- 工作台：属性写进规格、刀数 0 报错，不开分开精修时这几个属性不进规格；面板四行能改能回写。
- ADR-0283 原测试照样通过。

## 后果

- 型腔精修可以多刀分摊、带光刀、单独慢进给，侧壁尺寸和表面更稳，补齐对标清单 A2 记的两条缺口。
- 刀路变长（多刀、光刀）；缺省设置下与原来逐点相同。
- A2 仍差与主流软件同一零件并排比刀路和时间，比完才能标 ●。

## 出处

- Autodesk Fusion 帮助：2D Pocket 参数（Passes：Finishing Passes、Number of Finishing Passes、Finishing Stepover、Finishing Feedrate、Repeat Finishing Pass）
- Mastercam 帮助：Pocket Finish 页（Passes、Spacing、Spring passes、Override feed speed）
- FreeCAD 源码 `src/Mod/CAM/Path/Op/Profile.py`（`OffsetExtra`、`StepDown`）
