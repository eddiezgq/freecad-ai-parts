# 案例 B2 双侧支撑：缝纫车间裁片上下料机器人——改用双侧支撑龙门（ADR-0115 44.5.7）

需求原话 `requirement.txt` 与案例 B2（`../sewing-loader-xyz/`）**一字不变**，构型回放同一份录制、不重新调用 AI。
B2 采用 AI 推荐的悬臂龙门，三维装配后判不通过（放料定位精度 2.59 mm > ±1 mm，Y 悬臂把横梁扭转）；
项目负责人 2026-11-28 同意改用 AI 同一轮提的另一个构型“桌面双侧支撑龙门”（Y 横梁两端都架在 X 上）。

`gantry.json` 是人定的两件事（不是 AI 填的数）：

| 项 | 值 | 意思 |
| --- | --- | --- |
| `candidate` | `[2, 1]` | 由人选第 2 轮构型 1（`assist.robot_design --candidate 2.1`） |
| `chosen_by` | 项目负责人 | 写进 `out/concept-result.json` 的 `chosen_by` |
| `x_support` | `both_sides` | X 两边各一根模组，Y 横梁两端各接一个 X 滑台（选件、装配读它；44.5.7.2 起） |

现在做到 **44.5.7.2 选件与节拍**（人选构型 → X 两边各一根的选件）：

```bash
python -m assist.robot_design examples/robots/sewing-loader-xyz-bridge/requirement.txt --replay tests/recordings/robot_design --screen-only --candidate 2.1 --chosen-by "项目负责人（…）" -o examples/robots/sewing-loader-xyz-bridge/out/concept-result.json
```

```bash
python -m assist.gantry_build examples/robots/sewing-loader-xyz-bridge/out/concept-result.json --x-support both_sides -o examples/robots/sewing-loader-xyz-bridge/out/build-result.json
```

`out/concept-result.json` 与 B2 的条件、两轮构型与初筛完全相同，只是采用第 2 轮构型 1（双侧支撑），并记着由谁选的。

选件（`out/build-result.json`）：X EGC-120 × 2（每根 46.5 kg）、Y EGC-70、Z EGC-50、C XM540；节拍 2.96 s，重复定位 ±0.24 mm。
两 X 滑台中心距取 Y 模组总长 1246 mm；X 总反力按简支分给两边（每根推力 358 N、法向力 283 N，滚转、偏摆为 0）。
这一步反力从方案的 X 关节原点搬到两滑台中点是按绝对值上界加的（偏保守），三维装配后在真实中点复核。
