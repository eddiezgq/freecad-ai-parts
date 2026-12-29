# AI 设计伺服电机安装支架（ADR-0331）

`requirement.txt` 是需求原话（示意数据）。`python -m assist.bracket_design -o result.json --model-dir out` 回放录制
（`tests/recordings/bracket_design/`，在 CI 上用真实模型录），不调用 AI；有限元用录制时算的结论。

真实模型的录制：CI 运行 51862997777，4 轮，采用第 4 轮，结论“通过”：

| 轮 | 质量 kg | 结果 |
| --- | --- | --- |
| 1 | 0.482 | 通过 |
| 2 | 0.192 | 不通过（位移） |
| 3 | 0.320 | 不通过（底面离缝安全系数 1.17） |
| 4 | 0.356 | 通过，采用；急加速时有限元位移 0.047 mm（限值 0.05） |
