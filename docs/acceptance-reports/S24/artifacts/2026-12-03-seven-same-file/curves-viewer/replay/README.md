# 三页专项回放

需要本项目现有的前后端开发依赖、Python 3.11、Node.js 24、Playwright、Microsoft Edge、32 位 Jet 读取器和 `pypdf`。从项目根目录运行。Playwright 位于独立安装目录时，将 `PLAYWRIGHT_MODULE_PATH` 设为该安装的 `node_modules/playwright` 目录。浏览器需要使用其他 Python 环境时，可设置 `GEOSPECTRUM_PYTHON`。

```powershell
$replay = 'docs/acceptance-reports/S24/artifacts/2026-12-03-seven-same-file/curves-viewer/replay'
python "$replay/read_legacy.py"
node "$replay/replay.mjs"
node "$replay/overlay-and-turn.mjs"
node "$replay/curve-gestures.mjs"
python "$replay/readback_pdf.py"
```

安装了 NumPy 时，可直接运行全量强度复核。它对四份原谱分别只调用一次 Jet 读取，运行约一到两分钟。

```powershell
python -B "$replay/compare_all_points.py"
```

- `read_legacy.py` 读取 `Spec Source/Bin/DATA` 的四份原件，由 32 位 Jet 在临时副本上导出字段和强度块，按旧版积分算法独立复算。生成 `old-angle-schema.json` 和 `raw-points.json`。
- `replay.mjs` 用页面真实入口打开四份谱文件，核对图谱、帧和区间并复测 WDT 四点拟合保存。可用 `--only=WDT` 或 `--only=EDT,CDT,CMT` 缩小范围。
- `overlay-and-turn.mjs` 核对 CMT 两条记录叠加、单样 PDF 下载，以及原始 CMT 的转角检索。它随后调用 `tag_angles.py` 给隔离数据库的两条原始记录加测试角度，再通过页面筛选。脚本校验 CMT 指纹和修改前后的原始 ADC 块哈希。
- `curve-gestures.mjs` 复测同一 WDT 的跨 CCD 拟合、5 μm 间隔调整、波长编辑、谱线位置保存和还原、删除与版本回读，以及同一 EDT 的曝光窗边界、点 101 的 23 帧逐帧读数和鼠标暂冻、单击锁定。可用 `--only=WDT` 或 `--only=EDT` 单独复跑。
- 在旧版同 WDT 的 D13-1 添加点 (1,101)、(1,601)、(2,153)、(2,353)，分别填入 250、255、278、280 nm。拟合后选 CCD 1–2、标尺 5 μm、按增大一次，从 9809 到 9814 μm，直接保存到隔离方法库的 `ZGapStale260603`。把该方法库复制到临时目录后，用 `python -B "$replay/read_saved_wstc.py" <隔离DIRECT.MTD的临时副本>` 读单条 WSTC，核对新布局、调整前的系数和 Delphi 单精度复算。报告已经归档 Jet 原始记录、BLOB 及快照摘要。 [旧方法库读数](../old-wdt-saved-stale.json)
- 复核旧 WDT 的手工标线时，在 D13-1 输入 `1,101` 并回车，点击「增加谱线」，再点击右侧列表该行让列表获得焦点。Ctrl+→、Ctrl+← 依次得到 (1,102)、(1,101)。右键图上的橙色标记查看旧菜单。关闭并重新打开 WDT 后，右侧谱线列表为空。 [旧移动和菜单截图](../实测记录.md#色散间隔谱线编辑和蒸发曝光窗专项)
- `readback_pdf.py` 从实际下载的 PDF 提取标题、样品、页脚及绘图指令，核对单页 A3、峰形、灰度和可见点数。
- `compare_all_points.py` 用独立数组计算得到旧口径强度，同时经新版真实导入服务提交同一批记录，逐条调用画谱接口使用的观察服务。生成 `bulk-spectrum-compare.json`，包含覆盖点数、差异数、最大绝对差、强度数组哈希和旧图锚点。
- 用 `python -B "$replay/compare_cmt_copy.py"` 复查旧版录入三行样号后的两表字段和 BLOB。首次工作副本清理后，脚本从正式原件和归档的五个变更页在系统临时目录恢复，核对整文件 SHA-256 后再读表，退出后自动清理。可加 `--from-archive` 强制复跑恢复路径，实测恢复结果与直接读取首次工作副本的两表对照完全一致。 [本轮工作副本对照](../../legacy/旧CMT工作副本前后.json) · [变更页 ZIP](../../legacy/旧CMT工作副本变更页.zip)

默认输出到 `app/.local/test-runs/seven-same-file-curves/`。可用 `CURVES_REPLAY_OUTPUT` 指定其他输出目录。新版用源码 FastAPI 和 Vite 启动两个仅监听本机的端口，Edge 全程无头。每个浏览器回放使用独立的临时库，退出后清理。回放期间请保持 Bin 内源方法库处于可复制状态。浏览器回放均使用本批核对的实际方法库指纹。
