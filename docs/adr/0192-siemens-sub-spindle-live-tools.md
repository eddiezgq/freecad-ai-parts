# ADR-0192：问渠CAM 西门子双主轴背面（副主轴一侧）的动力刀工序——变换数据组号写进后处理配置

- 状态：已接受（2026-12-07；项目负责人 12-07“接着做”，ADR-0106 F4 剩余项）
- 日期：2026-12-07
- 补充：
  - ADR-0151（副主轴一侧的动力刀：C 角、Y、极坐标按副主轴自己的坐标换算；只做了 FANUC 系）
  - ADR-0106 C2b（西门子车铣：TRANSMIT、TRACYL）、ADR-0121（twin 程序行按机床说明书填）

## 背景

ADR-0151 让 FANUC 系能出背面的动力刀工序，西门子拒出：“副主轴上做 TRANSMIT / TRACYL 用第几组变换由机床数据定”。

## 出处

西门子官网《SINUMERIK 840D sl / 828D Job Planning》Programming Manual 08/2018，第 7.8 节：

- `TRANSMIT(<n>)`：用第 n 组 TRANSMIT 数据；不带 n 是第 1 组（§7.8.1）。
- `TRACYL(<d>, <n>)`：工作直径 d、第 n 组 TRACYL 数据，n 只能是 1、2（§7.8.2）。
- 每组数据对应哪根回转轴（主主轴的 C 还是副主轴的 C）由机床厂在机床数据里配，程序看不出来。
- 轴名带数字的写法：`X1=100 X2=200`（第 2.x 节“Indirectly programming an axis”例 4）。

## 决策

1. **后处理配置加一项** `twin.sub_trafo`（本 PR 只改 schema）：
   - `transmit`：副主轴端面铣用的 TRANSMIT 组号（≥ 1）；
   - `tracyl`：副主轴圆柱面铣用的 TRACYL 组号（1 或 2）；
   - 按机床说明书填。背面有端面铣而没写 `transmit`、有圆柱面铣而没写 `tracyl`，程序不出，写明缺哪一项。
2. **换算与 FANUC 相同**（ADR-0151）：C 角、Y、极坐标先按副主轴自己的坐标换好，再按西门子写法写：
   - 端面：`DIAMOF`、`TRANSMIT(n)`、`G17`，X = x/2、Y = c；
   - 圆柱面：`DIAMOF`、`TRACYL(d, n)`、`G19`，Y 是工作直径上的展开弧长；
   - 分度 + Y 轴铣：C 轴用机床文件里副主轴 C 轴的名字（`sub_spindle.c_axis`，如 `C2`），名字带数字时写成 `C2=90`。
   - 主主轴一侧照旧写 `TRANSMIT`、`TRACYL(d)`（第 1 组）。
3. **回读**：`TRANSMIT(n)`、`TRACYL(d, n)` 与不带 n 的一样换回 G12.1 / G7.1；`C<数字>=` 换回 C。
   正式程序换回 FANUC 写法后与仿真逐段比，一致才出（照旧）。
4. **检查清单提示**照 ADR-0151 第 4 条，另加一句：“西门子背面用第 n 组变换（后处理配置 twin.sub_trafo），首件确认这一组配的是副主轴的 C 轴”。

## 不在本 ADR

两个刀架的机床（背面由下刀架做）的动力刀，仍拒出（ADR-0106 F4 余项）：下刀架 X2 朝 −X，C 角、极坐标要再推一遍，另写 ADR。

## 验收

1. schema：带 `twin.sub_trafo` 的配置通过；组号 0、TRACYL 组号 3 不通过。
2. 西门子双主轴背面端面铣 + 圆柱面键槽（ADR-0151 的标准零件）：写了 `sub_trafo` 能出、回读一致，程序里是 `TRANSMIT(2)`、`TRACYL(…, 2)`；C 角与 FANUC 程序同一换算。
3. 没写 `sub_trafo`、只写了一项而另一种铣削也有：不出，写明缺哪一项。
4. 分度铣写副主轴 C 轴的名字（`C2=`），回读一致。

## 影响

- 本 PR：`schema/cam-post.schema.json`（`twin.sub_trafo`）、本 ADR。
- 实现另一个 PR：`analysis/cam/postproc.py`（`render_twin` 去掉西门子拒出、回读认 `TRANSMIT(n)`、`TRACYL(d, n)`、`C2=`）、`analysis/cam/post.py`（`millturn_lines_siemens` 写组号、C 轴名）、测试、帮助、en.json、ADR-0106 F4。
