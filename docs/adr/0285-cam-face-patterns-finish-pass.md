# ADR-0285：问渠CAM 面铣走刀方式（之字形 / 单向、角度）+ 最后一刀精铣（对标清单 A1）

- 状态：已接受（2026-12-20；项目负责人 12-15“好，继续”、12-18“好”：P0 的 ◐ 项往 ● 推）
- 日期：2026-12-20
- 补充：ADR-0106 Q2（面铣之字形 + 沿边一圈）、ADR-0274（连接）、ADR-0284（毛坯四周余量）

## 背景

问渠面铣原来只有一种走法：FreeCAD MillFace 的“之字形 + 最后沿边一圈”（`ZigZagOffset`），方向固定 45°，
每层吃刀一样深，没有最后一刀精铣。对标清单 A1 写着“之字形、单向、螺旋，边界外延，最后一刀精铣 ◐”。

主流做法：
- Mastercam 平面铣（Facing）切削方式：双向（Zigzag）、单向（One way）、单刀（One pass）、动态；
  有“切削角度”、两端“超出量”（刀具完全切出毛坯再换行）、“深度切削 → 精切次数 / 精切量”。
- Fusion 面铣（Face）：Passes 页“Pass Direction”（角度）、“Pass Extension”（行两端伸出毛坯）、
  “Direction”（顺铣 / 逆铣 / 双向）、Multiple Depths 的“Finishing Stepdown”（最后一刀的吃刀量）。

FreeCAD 帮不上：试过 FreeCAD 1.0 MillFace 的 `ClearingPattern`——`Line` 也是来回走（没有单向），
`Offset`（偏置）在面铣上一刀都不出，层深只能等分。

## 决策

1. 面铣加走刀方式：**沿用原来**（缺省，FreeCAD 之字形 + 沿边一圈，刀路与原来完全一样）、**之字形**、**单向**；
   加“走刀角度”（度，0 = 沿 X）。选了之字形 / 单向，或者填了最后一刀精铣，刀路由问渠自己算（`face_moves`，纯函数）：
   - 区域 = 毛坯顶面的长方形（零件包围盒四周放大毛坯四周余量 `StockSide`，ADR-0284）；
   - 行沿走刀角度，行距 = `step_over_pct` × 刀径（缺省 70 %）；行的中心从毛坯一边排到另一边，最边上两行刀心压在毛坯边上，
     行与行之间间距不超过行距；每行裁到“毛坯四周各放大刀半径 + 1 mm”的长方形，刀进出时整个刀在毛坯外（Mastercam 超出量、Fusion Pass Extension 的做法）；
   - 之字形：行与行在毛坯外面用进给连起来；单向：每行顺着同一个方向，走完抬到退刀高度、快移回下一行起点；
   - 每层：从毛坯顶面到零件顶面（+ 底面余量）；粗铣层按 `step_down_mm` 等分；
   - **最后一刀精铣**：填了“精铣吃刀量”就先粗铣到“零件顶面 + 精铣吃刀量”，最后单走一层到尺寸，可填单独的“精铣进给”。
   - 高度：退刀 = 毛坯顶面 + 3 mm、安全高度 = 毛坯顶面 + 5 mm（与 FreeCAD 缺省相同），设了安全高度 / 快移高度就用设的；连接页（ADR-0274）照样起作用。
2. 倾斜面（3+2）上的面铣只能用“沿用原来”，选了别的报错（不悄悄改走法）。
3. 工序窗口“连接”页、面铣才显示：“走刀方式”“走刀角度 °”“精铣吃刀量 mm（0 = 不单独精铣）”“精铣进给 mm/min（0 = 同粗铣）”。

不在这次范围：螺旋 / 偏置面铣（FreeCAD 出不了刀路，以后问渠自己算）、动态面铣。

## 验证

- `tests/test_cam_face_patterns_0285.py`（纯 python，不要 FreeCAD 的部分直接测 `face_moves`）：
  - 120 × 100 毛坯、顶面高 2、φ50 面铣刀行距 70 %、吃刀 1、精铣 0.3：仿真后毛坯顶面全部铣到 0（±0.01），层深 = 0.85、0.85、0.3；
    精铣层用精铣进给；之字形行间连接都在毛坯外；单向每行方向一样、行间是抬刀快移；登记 CAM-459。
  - 走刀角度 30°：切削段方向都是 30° / 210°（之字形）或都是 30°（单向），仍全部铣到 0。
  - 行距不超过设定：相邻行中心距 ≤ 行距。
- FreeCAD 测试：`program` 走同一面铣，缺省“沿用原来”刀路与改动前一样；选单向 + 毛坯四周余量 12 时铣满放大的毛坯顶面；倾斜面选单向报错。

## 后果

- 面铣有了主流软件常用的单向 / 之字形、角度、最后一刀精铣；问渠自己算的面铣刀路行两端都切出毛坯，不用再补沿边一圈。
- 单向抬刀回程变多，时间变长（换来全程顺铣）；缺省仍是原来的走法。
- 对标清单 A1 仍 ◐（螺旋 / 偏置面铣没有，未与主流同件并排比较）。

## 出处

- Mastercam 帮助：Facing（Cutting method: Zigzag / One way / One pass / Dynamic；Across / Along overlap；Depth cuts: finish cuts）
- Autodesk Fusion 帮助：Face → Passes（Pass Direction、Pass Extension、Direction）、Multiple Depths（Finishing Stepdown）
- FreeCAD 源码 `src/Mod/CAM/Path/Op/PocketBase.py`（`ClearingPattern`：ZigZag / Offset / ZigZagOffset / Line / Grid）、`Path/Op/MillFace.py`
