# 样品分析比较复跑

在项目目录运行下列命令。脚本复用项目的正式旧 PDT/DAT 解析器和本轮归档结果。

```powershell
app/.local/build-venv/Scripts/python.exe 'docs/acceptance-reports/S24/artifacts/2026-12-03-seven-same-file/analysis/replay/compare.py'
```

命令验证旧版全批日志、PDT 与 DAT 的 SHA-256，并重新计算 1200 对峰值和背景、36 行日志舍入差异，以及 270 格浓度。预期峰值和背景 1200 对精确一致，按旧舍入口径的日志差异为 0。浓度精确一致 204 格，按报告位数一致 270 格。[逐线记录](../full-cmt-new.json) · [合并值](../native-full-curves.json) · [DAT 比较](../full-concentrations-dat.json)

`new-peak-background.f32` 是从本轮隔离 SQLite 读出的 9600 字节小端单精度数列。每连续两个数依次为峰值和背景，行与 `full-cmt-new.json` 的 `rows` 顺序相同。文件 SHA-256 为 `1e4aea568661e73a53939d448f881cf3452a101f42f52ae435db0844e282d273`。

在命令末尾加 `--from-review-db` 可从 `app/.local/runtime/same-file-new-20261203/geospectrum.sqlite3` 以只读方式重新生成此数列。脚本按完成批次的结果哈希读取。归档模式可独立复算，即使隔离窗口已关闭或隔离库以后被清理也能使用。[持久库和原生窗口](../native-review.json)

原生窗口当前已打开。关闭后可运行 [打开同文件审阅.ps1](../../../../../../../app/.local/diagnostics/same-file-new-20261203/打开同文件审阅.ps1)，在样品分析选择「同一 CMT 全批复核（120 条）」。隔离库保留全批谱图、峰背景、质控与合并结果。[审阅截图](../new-native-review.png)
