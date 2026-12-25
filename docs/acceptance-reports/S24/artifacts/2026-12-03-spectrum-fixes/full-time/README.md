# 全时 Excel 导出

「打印与导出 → 全时数据」打开 CMT 后，当前发布方法使用旧计算档案时，导出先按方法采样次数在首条谱带执行旧版 F5 和重复 F6，再顺序测量全批。通过参考线和定位线偏移跟踪逐条峰位。峰值检查未通过时沿用校正点。逐帧值、均值和首帧行背景均写成一位小数。对第 2–3 帧这类选区，校线及背景仍使用方法的完整采样区间，均值按所选帧计算。

新版 `.xlsx` 的 `Sheet1` 按旧表顺序写出基线、谱线、区间背景和均值，另有批次信息及谱线峰位供复核。现代方法和新版采集批次继续采用原逐帧强度表。

| 输入 | 旧表对照尺寸 | 一致单元格 | 一致 CCD／峰位 | 最大数值差 |
| --- | ---: | ---: | ---: | ---: |
| 历史 120 条，每条 15 帧 | 1922 × 13 | 24,986 | 840 | 0 |
| S0 三条，每条 15 帧 | 50 × 13 | 650 | 21 | 0 |

对照覆盖表头、样号和值类型、空格位置、帧强度、基线、背景和均值。S0 只导出第 2–3 帧时，21 个峰位、42 个帧强度和 15 个背景均与全帧结果相同，21 个均值按选段计算。两份 CMT 和导入的方法库 SHA-256 前后一致。详见[实际下载逐格读回](verification.json)和[原方法库导出的旧工作簿](../../2026-12-03-seven-same-file/legacy/original-mtd-xls/旧版原方法全时复导.md)。

## 复跑

在项目根目录执行。需要项目 Python/前端依赖、Windows 32 位 Jet 和 Edge。回放使用隔离数据库，按正常页面路径打开 CMT、设置帧范围并下载，再分别用 xlrd 和 openpyxl 读回。命令所用方法库副本已核验与旧版原库完全一致。原件可读时，可将参数换成 `Spec Source/Bin/DIRECT.MTD`。

```powershell
python -m pip install --target app/.local/tmp/full-time-verifier-deps xlrd==2.0.2
npm.cmd install --prefix app/.local/tmp/full-time-verifier-deps --no-package-lock playwright
$env:PYTHONPATH = (Resolve-Path 'app/.local/tmp/full-time-verifier-deps').Path
$env:PLAYWRIGHT_MODULE_PATH = (Resolve-Path 'app/.local/tmp/full-time-verifier-deps/node_modules/playwright').Path
node 'docs/acceptance-reports/S24/artifacts/2026-12-03-spectrum-fixes/full-time/verify.mjs' 'app/.local/diagnostics/legacy-analysis-20261201/specdirect/DIRECT.MTD'
```
