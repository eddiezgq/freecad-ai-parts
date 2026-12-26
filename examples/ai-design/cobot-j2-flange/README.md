# AI 设计协作机器人 J2 连接法兰（ADR-0330）

`requirement.txt` 是需求原话（示意数据）。`python -m assist.flange_design -o result.json --model-dir out` 回放录制
（`tests/recordings/flange_design/`，2026-12-25 在 CI 上用真实模型录，运行 51844849085），不调用 AI；有限元用录制时算的结论。

结果：4 轮，质量 0.631 → 0.348 → 0.290 → 0.275 kg，采用第 4 轮；手算与有限元全部通过。
