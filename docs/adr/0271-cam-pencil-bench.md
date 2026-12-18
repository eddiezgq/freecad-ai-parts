# ADR-0271：问渠CAM 清根对标补全——双切角与偏置上面板、加厚找圆角、里外顺序、顺逆铣、只下坡/只上坡（对标清单 B7）

- 状态：已接受（2026-12-17；项目负责人 12-15“好，继续”：P0 的 ◐ 项往 ● 推；B6 之后做 B7）
- 日期：2026-12-17
- 补充：ADR-0168（清根 `finish3d.pencil`：双切角判内凹、可多次偏置）、ADR-0173（区域）、ADR-0268（加工边界）、ADR-0270（等残高的顺逆铣约定）

## 背景

对标清单 B7“清根（Pencil）”是 ◐：内核能找刀同时碰两个面的内凹折痕、二分定到公差、串成线，可以在两侧各加 N 条偏置；
但工序上一个参数都没开出来——双切角（缺省 20°）、偏置次数（缺省 0）只能在 spec 里写，面板里没有。
对照 Fusion Pencil 参考页（出处见文末），主流清根的参数有：

- **Bitangency Angle**：双切角；**Overthickness**：把刀“加厚”去找比刀尖圆角大的圆角（圆角比刀大时，刀在圆角里滚得过去，找不到折痕）。
- **Limit Number of Stepovers** + **Number of Stepovers** + **Stepover**：两侧各偏几条、间距多少。
- **Inside/Outside Direction**、**Link from Inside to Outside**：从中线往外 / 从外往中线 / 最短路程。
- **Direction**：One Way（顺铣）/ Other Way（逆铣）/ Both Ways（哪边近走哪边）。
- **Up/Down Milling**：每条刀路拆成只往下或只往上切的段（给只能单向切的刀片用）。
- Geometry 页的 From/To Slope Angle、加工边界、余量，Linking 页的连接方式，Smoothing（圆弧拟合）。

问渠现状：顺序是最近邻（`order_paths`，折线可以反着走），走向不定，没有加厚，偏置只能在 spec 里写。
加工边界、余量、连接、G 代码去点 / 圆弧已有（ADR-0268、ADR-0168、ADR-0247）。

## 决策

1. **双切角** `PencilAngle`（度，缺省 20）、**偏置次数** `PencilOffsets`（缺省 0）开到工序属性和面板；偏置间距用工序的行距（不填按残留高度，原样）。
2. **加厚** `PencilOverthick`（mm，缺省 0）：找折痕时用半径、刀尖圆角都加上这个值的假想刀（球头仍是球头），折痕线的 XY 位置按假想刀定；
   出刀路时按真刀在这些 XY 上落 Z、按公差加密（刀位只落在零件上，不过切）。这样半径 rf 的内圆角，只要 刀尖圆角 + 加厚 > rf 就能找到；
   清根线在假想刀同时碰两面的位置（圆角外侧），真刀在那里只碰到圆角旁边的面，要往圆角里铣就配偏置（第 1 条）、偏置朝圆角一侧逐条往里。
   长度下限、偏置间距仍按真刀。
3. **里外顺序** `PencilOrder`：`shortest`（缺省，原样：最近邻）/ `inside_out`（每条清根线先中线，再往外一对一对：+1、−1、+2、−2…）/
   `outside_in`（反过来，最外一对先，中线最后）。一条清根线的所有偏置走完再换下一条。
4. **走刀方向** `PencilDir`：`any`（缺省，原样）/ `climb` / `conventional` / `both`。约定同 ADR-0270（主轴正转，顺铣 = 没铣的一侧在走刀方向右边）：
   从中线往外铣时没铣的是外侧，从外往中线铣时没铣的是靠中线一侧；最短路程按从中线往外的约定。中线两边都是壁，不定走向（`any` 的方向）。
   逆铣反过来。`both` = 每条从离上一条终点近的一端开始（往复，少回程）。定了走向时，最短路程排顺序不再把折线反过来走。
5. **只下坡 / 只上坡** `PencilUpDown`：`both`（缺省，原样）/ `down` / `up`。每条刀路在 Z 的拐点处拆开，每段都调成往下切（`down`）或往上切（`up`）；
   平的段不动。拆开后的段按原来的先后排；这一条优先于第 4 条（与 Fusion 相同：只能单向切时顺逆铣顾不上）。
6. **参数面板**：清根工序加一页“清根”：双切角、加厚、偏置次数、里外顺序、走刀方向、只下坡/只上坡。新属性旧文档打开时补上，
   缺省值 = 原来的行为（已有工序算出的刀路不变）。复制工序带着走。
7. **不做**：不限偏置次数（Fusion 不勾 Limit 时一直偏到铺满整个面——问渠由等残高 / 残料精加工做）；清根的坡度范围（清根线上的接触点在两个面上，
   坡度不唯一，主流的取法查不到，不编）；Link from Inside to Outside 的单独开关（由第 3 条三档代替）。

## 对标验收（ADR-0166 三条）

- **行为对照**（Fusion Pencil 参考页）：

  | Fusion 参数 | 问渠CAM | 说明 |
  |---|---|---|
  | Bitangency Angle | 有（`PencilAngle`） | 原来内核就有，这次开到面板 |
  | Overthickness | 有（`PencilOverthick`） | |
  | Limit Number of Stepovers / Number of Stepovers / Stepover | 有（`PencilOffsets` + 行距） | 不限（铺满）不做 |
  | Inside/Outside Direction | 有（`PencilOrder` 三档） | |
  | Direction：One Way / Other Way / Both Ways | 有（`PencilDir`：顺铣 / 逆铣 / 往复） | 另有“不限”保持原来的方向 |
  | Up/Down Milling | 有（`PencilUpDown`） | |
  | Boundaries、Stock to Leave、Linking、Smoothing | 原来就有 | ADR-0268、ADR-0168、ADR-0247 |
  | From / To Slope Angle | 无 | 见第 7 条 |

- **结果对照**（拿不到主流软件的实际输出，用解析解对照）：标准题见 `tests/test_cam_pencil_0271.py`：
  1. R5 内圆角（底面 → 圆角 → 竖直壁 x = 10）、R3 球头：不加厚找不到清根线；加厚 2.5 mm（假想球 R5.5）时清根线在 x = 10 − 5.5 = 4.5，
     加厚 4 mm 时在 x = 3（± 公差）；真刀在 x = 4.5 时球心离圆角轴 √(0.5² + 2²) > 5 − 3，碰不到圆角，刀尖落在底面 z = 0；过切自查通过。
  2. V 形槽偏置 2 次：从中线往外 = 中线、+1、−1、+2、−2；从外往中线 = 倒过来；顺铣时每条偏置刀路“外侧”（从中线往外时）在走刀方向右边，
     逆铣都在左边；往复时每条从离上一条终点近的一端开始。
  3. 槽底起伏的 V 形槽（槽底 z = 2 sin(y/5)）：只下坡时每段 Z 不增、只上坡时不减；拆出的段数 ≥ 起伏的拐点数 + 1；总长与不拆时相同。
  4. 缺省参数与原来的结果完全相同（逐点相等）。
  5. FreeCAD 端到端：缺省参数与不给这些参数时出的动作表完全相同；各选项都出得来、过了逐点过切自查；工序属性改了重算、复制工序带着走。
- **用时**（60×60 平板上立 20×20×10 方块、球头 Ø6、行距 0.6 mm，整道工序含出刀路、查过切，单线程）：缺省 0.4 s（94 个动作）；偏置 2 次 + 从中线往外 + 顺铣 0.4 s（517）；偏置 1 次 + 往复 + 只下坡 0.7 s（957，拆段后抬刀多）；加厚 1 mm 0.3 s（112）。
- **实机**：没有机床，未做。

B7 做完这些仍记 ◐：没有与主流软件并排出刀路，不限偏置（铺满）和清根坡度范围没做。

## 出处

- Autodesk Fusion：Pencil reference：https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUIDD7ECF22F-BEAA-4B6A-A2CE-DA6F2C08D787.htm
- Autodesk Fusion：Bitangency Angle reference：https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUIDDD8E0248-1CA0-4860-B252-E3FAE2C40EB6.htm
