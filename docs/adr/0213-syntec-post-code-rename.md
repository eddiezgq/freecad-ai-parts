# ADR-0213：新代（Syntec）后处理与“整码改名”（dialect.g_rename）

- 状态：已接受（2026-12-09；项目负责人 12-09“你自己找”，此前“请适配所有主流数控系统”“别依赖哪些资料，网上到处都是，自己找就是了”）
- 日期：2026-12-09
- 补充：ADR-0124（方言）、ADR-0125（手册代码表）、ADR-0143（攻丝整段模板）、ADR-0211（转载原厂说明书可作依据）

## 背景

对标清单 G2“主流系统覆盖”还缺大隈、新代。新代（台湾，国内中小型加工中心、车床装机量很大）的编程说明书网上就有：
新代泰国（Syntec Thailand，代理商）技术资料页挂着原厂英文版，封面 SYNTEC、版本与日期齐全。

两本说明书与 FANUC 的差别不在格式，而在**几个 G 代码换了号**：

- 铣床《Mill Machine Program Manual》V8.20（2015-11-13）1.1：“SYNTEC 900M G code uses RS274D standards, and the only differences with FANUC 0M are G70, G71 respective to G20, G21”——公制是 **G71**，代码表里没有 G21。
- 车床《Instruction Guide of Lathe Programming》V7.13（2015-11-13）1.1 代码表分 A / B / C 三型；说明书正文与例子都按 **B 型**写：
  每转进给 **G95**、每分进给 **G94**（A 型 G99 / G98）、车螺纹 **G33**（A 型 G32）、限速 **G92 S**（A 型 G50 S，1.40 例 `G92 S2000` / `G96 S130 M03`）；
  A 型那一列 G96 / G97 是“-”，按 A 型写有出处问题。

现有 dialect（ADR-0124）只能换整行模板（换刀、限速、极坐标……），程序头 `G21 G17 G40 G49 G80 G90 G94` 这样的行里单个代码换号没有写法。

## 决策

1. **schema 加 `dialect.g_rename`**（本 PR 只改 schema）：`{"FANUC 的 G 号": "这家的 G 号"}`，例如 `{"21": "71"}`。
   - 键、值都是代码表的写法（`^\d{1,3}(\.\d)?$`）。
   - 语义：按 FANUC 写好以后，程序里每个**独立的 G 字**（`G21`，不含 `G210`、`G21.1`）换成对应号；回读前反过来换回，回读仍按 FANUC 读。
   - 换号以后的代码仍要在 `codes.g` 里（ADR-0125），所以代码表照手册原样填。
   - 实现（下一个 PR）要拦：值与别的键重复、一个值对应两个键、值在家族本来会写的代码里（回读分不清）——配置校验报错，不出程序。
   - 和别的 dialect 项一样要写出处（`sources` 里 item `g_rename`）。
2. **新代加工中心 `syntec-mill`**（family fanuc）：`g_rename {"21": "71"}`；代码表按 V8.20 1.1 照抄；
   M 代码按第 2 章 M function table（M00、M01、M02、M03、M04、M05、M06、M08、M09、M19、M30、M98、M99）；
   换刀 `T1 M06`（第 2 章 7：M06 不含选刀，要与 T 一起用）；
   攻丝 1.2.39：“G95: perform speed (F mm/rev) = pitch”——与三菱、凯恩帝、马扎克同法 `tap = ["G95", "G98 G84 X{x} Y{y} Z{z} R{r} F{p} S{s}", "G80", "G94"]`（ADR-0143），不写 M29（代码表没有）。
   倾斜面 G68.2、五轴 G43.4 不在代码表里 → 不出。
3. **新代车床 `syntec-lathe`**（family fanuc，B 型）：`g_rename {"99": "95", "98": "94", "32": "33"}`，`spindle_limit "G92 S{s}"`；
   代码表按 V7.13 1.1 的 B 型列；M 代码按第 2 章 M Function Table；T0101 四位刀号（说明书例子 `T0101`、`T0202`）；
   复合循环 B 型 G71 / G76 的地址没逐个核对，`turn_cycles: none` 出直线段（与马扎克车床同，ADR-0211）。
4. **出处**：两本说明书来自 syntecthailand.com 技术资料页（代理商网站，不是新代官网），按 ADR-0211 第 1 条记手册名、版本、日期、网址、SHA-256，写明“非官网下载”，`verified` 仍为 false。

## 理由

- 新代与 FANUC 差别小、集中在几个代码号；一条可回读的整码改名规则，比给新代另起一个家族省得多，也能给以后同类系统（例如 A / B / C 型车床）用。
- 换号后仍要过代码表、回读要与 FANUC 写法逐行一致，换错一个号标准题就红，不会悄悄出错程序。

## 影响

- 本 PR：`schema/cam-post.schema.json` 的 dialect 加 `g_rename`；ADR-0213。
- 下一个 PR：`analysis/cam/postcfg.py` 换号与回读、配置校验；`analysis/cam/posts/syntec-mill.json`、`syntec-lathe.json`；标准题；帮助中英、对标清单 G2、STATUS。
