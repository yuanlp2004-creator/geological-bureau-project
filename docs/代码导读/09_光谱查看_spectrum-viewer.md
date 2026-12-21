# 09 · 光谱查看（`spectrum-viewer`）

> **TL;DR**：`spectrum-viewer` 为四类来源（迁入旧谱 `raw:`、结果矩阵 `result:`、本机采集 `sample:` 与色散采集 `dispersion:`）提供统一的只读目录、单记录/叠加读取、点位积分明细、只读校线/含量预览、可见范围 CSV 导出与 PDF/CCD 比例打印；**不负责**改写原始 BLOB 或持久化分析结果（仅在 `samples.write` 授权下保存视图样号覆盖）。

| 清单键 | 对应步骤 | 后端入口 | 前端入口 | 核心数据表 | 核心验证测试 |
| --- | --- | --- | --- | --- | --- |
| `spectrum-viewer` | 统一只读查看、输出与样号编号 | [`modules/spectrum_viewer.py`](../../app/backend/modules/spectrum_viewer.py)、[`api/spectrum_viewer.py`](../../app/backend/api/spectrum_viewer.py) | [`SpectrumViewerPage.tsx`](../../app/frontend/src/pages/spectra/SpectrumViewerPage.tsx) | `spectrum_bands`、`result_matrices`、`spectrum_viewer_sample_numbers`（只读联查采集/色散任务表） | [`tests/test_s10_spectrum_viewer.py`](../../app/tests/test_s10_spectrum_viewer.py) |

## 1. 模块定位与边界

- **模块负责**：
  - 跨源目录索引与逻辑文件分组（`/api/v1/spectra/records`、`/api/v1/spectra/files`），支持关键词、来源类型、转角与 `scope=evaporation` 筛选。
  - 统一的只读谱图读取与 `raw:` 2–8 条多曲线叠加（`overlay()`，列式 `ccd_columns` 返回）。
  - 曝光区间重算、旧版 2.0.2 单精度积分强度口径（`intensity_mode=legacy_2_0_2`）、单点/全 CCD 原始燃烧与空白积分明细（`point_details()`）。
  - 只读峰值校线（`calibrate()`）、只读参考含量估算（`concentrations()`）与打开 CMT 大文件时的首条预览（`first_band_preview()`）。
  - 严格对齐“当前可见范围”的 CSV 导出、可见区域 PDF 与 CCD 物理比例（`fit_long` / `fit_short` / `ccd_10x`）及灰度/峰形图层打印。
  - 逻辑文件维度的样号录入（带 `revision` 乐观并发校验）。
- **模块不负责**：
  - 不修改任何已提交的原始 BLOB、平均曲线或历史分析结果矩阵。
  - 不执行设备控制或采集状态机推进；摄谱与色散采集分别由 `acquisition`、`dispersion` 拥有。
- **权限与路由**：前缀 `/api/v1/spectra`，权限 `spectra.read`、`spectra.export`（保存样号额外要求 `samples.write`，打印临时采集曝光区间额外要求 `acquisition.read`）。审计动作：`spectrum.view`、`spectrum.export`、`spectrum.print`、`spectrum.sample_numbers.save`。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 模块清单 | [`modules/manifest.py`](../../app/backend/modules/manifest.py) | 定义 `SPECTRUM_VIEWER_MANIFEST`、权限、审计动作与 `/spectra` 导航项 |
| API 路由 | [`api/spectrum_viewer.py`](../../app/backend/api/spectrum_viewer.py) | 暴露目录、详情、叠加、校线、含量预览、明细复制/打印、CSV 与 PDF 端点，执行权限校验、列式打包 `_pack_columns` 与审计写入 |
| 输出响应 | [`api/spectrum_output.py`](../../app/backend/api/spectrum_output.py) | `spectrum_print_response()` 将 `pdf` / `queued` / `cancelled` / `printer_not_found` 映射为统一 HTTP 状态码 |
| 请求契约 | [`schemas/spectrum_viewer.py`](../../app/backend/schemas/spectrum_viewer.py) | 校线、打印、样号保存请求模型 |
| 应用入口 | [`modules/spectrum_viewer.py`](../../app/backend/modules/spectrum_viewer.py) | `SpectrumViewerService` 门面：协调目录、记录、解释、CSV 导出与 PDF/CCD 打印参数校验 |
| 目录与样号 | [`modules/spectra/catalog.py`](../../app/backend/modules/spectra/catalog.py) | `SpectrumCatalog` 跨源 `UNION ALL` 分页、逻辑文件聚合 `files()` 及带修订哈希的 `sample_numbers()` / `save_sample_numbers()` |
| 记录读取 | [`modules/spectra/records.py`](../../app/backend/modules/spectra/records.py) | `SpectrumRecords` 分发 `raw:` / `result:` / `sample:` / `dispersion:` 读取，执行布局相容检查 `checked_legacy_locator()` 与原始积分溯源 `point_details()` |
| 二进制解码 | [`modules/spectra/decoding.py`](../../app/backend/modules/spectra/decoding.py) | 无 DB 依赖的 `decode_raw()` 与 `decode_result_matrix()`，校验字节序、形状、SHA-256 与坏帧 |
| 校线与含量 | [`modules/spectra/interpretation.py`](../../app/backend/modules/spectra/interpretation.py) | `SpectrumInterpretation` 实现只读峰值校线 `calibrate()` 与参考含量预览 `concentrations()` |
| 标识与错误 | [`modules/spectra/values.py`](../../app/backend/modules/spectra/values.py) | `SpectrumViewerError`、`parse_record_id()` 与剪贴板格式化 `point_details_text()` |
| 峰位算法 | [`modules/spectrum_calibration.py`](../../app/backend/modules/spectrum_calibration.py) | `LegacyLineLocator`、`find_peak()`、`locate_peaks()`、`correct_workbench_positions()` 等共享只读定位逻辑 |
| 旧版观察口径 | [`modules/spectrum_observation.py`](../../app/backend/modules/spectrum_observation.py) | `ExposureFrames` 与 `legacy_exposure_source()` 按 Delphi `Single` 精度与单 `ErrIndex` 相邻修复规则计算均值与积分强度 |
| PDF 渲染 | [`modules/spectrum_pdf.py`](../../app/backend/modules/spectrum_pdf.py) | `render_spectrum_pdf()`、`render_point_details_pdf()` 负责中文字体加载、峰形/灰度图层绘制与物理宽度越界检查 |
| 前端主页面 | [`SpectrumViewerPage.tsx`](../../app/frontend/src/pages/spectra/SpectrumViewerPage.tsx) | 持有工作区作用域、打开流程、光标/锁定点、校线结果、对话框与快捷键状态 |
| 前端状态与请求 | [`spectrumSelection.ts`](../../app/frontend/src/pages/spectra/spectrumSelection.ts)、[`useSpectrumDetails.ts`](../../app/frontend/src/pages/spectra/useSpectrumDetails.ts)、[`useSpectrumOutput.ts`](../../app/frontend/src/pages/spectra/useSpectrumOutput.ts) | 分别维护选择/叠加 reducer、带缓存与口径投射的详情加载、CSV/PDF 导出防重入 |
| 前端列表与工具栏 | [`SpectrumRecordList.tsx`](../../app/frontend/src/pages/spectra/SpectrumRecordList.tsx)、[`SpectrumViewToolbar.tsx`](../../app/frontend/src/pages/spectra/SpectrumViewToolbar.tsx) | 渲染来源记录列表、选择/叠加操作与视图工具栏 |
| CMT 首条预览 | [`cmtOpening.ts`](../../app/frontend/src/api/cmtOpening.ts)、[`CmtOpeningPreview.tsx`](../../app/frontend/src/pages/spectra/CmtOpeningPreview.tsx) | 解析 `application/x-ndjson` 流式事件（`header` / `preview` / `opened` / `error`），在完整文件落库前仅展示首条只读预览 |

## 3. 核心对象与数据表

- **不透明记录标识 `record_id`**：由 `parse_record_id()` 严格解析为 `kind:id`，`kind` 仅允许 `raw`、`result`、`sample`、`dispersion`（`id > 0`），前端与调用方不得自行拼接或推断数字主键。
- **跨源目录排序与来源表**：
  - `raw:<id>`（rank 0）：`spectrum_bands`（迁入 `cdt` / `cmt` / `edt` / `wdt`），`details_json` 携带 `angle_deg`、`ignition_json`、`bad_frame_indices_json`。
  - `result:<id>`（rank 1）：`result_matrices`（迁入 `pdt` / `dat`），按 `line` 解码单条分析谱线结果。
  - `sample:<id>`（rank 2）：本机 `acquisition` 样品记录索引（`AcquisitionService.spectrum_index_sql()`），支持多转角 `turn_bands` 与 `full_interval` / `averaged` 存储模式。
  - `dispersion:<id>`（rank 3）：本机 `dispersion` 已完成任务索引（`DispersionService.spectrum_index_sql()`），多转角按 `capture_turn.group` 聚合。
- **样号覆盖表**：`spectrum_viewer_sample_numbers`（以及 `acquisition` 侧采集样号）。`sample_numbers(group)` 返回基于当前列表计算的 SHA-256 `revision`；`save_sample_numbers()` 在 `BEGIN IMMEDIATE` 事务内校验 `revision` 一致性，仅允许 `raw:`（`cdt`/`cmt`）、`task:`、`prepared:`、`session:` 分组，单批上限 1000 条。
- **异常对象**：`SpectrumViewerError(code, message, status_code, details)`，通过 `translate_errors` 原样透传稳定错误码（如 `spectrum_ccd_invalid`、`spectrum_exposure_invalid`、`spectrum_frame_integrity_failed`、`spectrum_overlay_incompatible`、`spectrum_print_physical_size_exceeds_page`）。

## 4. 主流程与关键机制

```text
前端请求 (/api/v1/spectra/*)
   │
   ├─ 目录列表 ──► SpectrumCatalog._catalog_rows() [page_ids 窄查询 + 4 源 UNION ALL]
   │
   ├─ 单条/叠加 ──► SpectrumRecords.get() / overlay()
   │                   ├─ raw:       SpectrumSources.trace() ─► decode_raw() (+ legacy_exposure_source)
   │                   ├─ result:    ResultSources.get()     ─► decode_result_matrix()
   │                   ├─ sample:    AcquisitionService.spectrum_snapshot()
   │                   └─ dispersion: DispersionService.spectrum_snapshot()
   │
   ├─ 校线/含量 ──► SpectrumInterpretation.calibrate() / concentrations()
   │                   └─ checked_legacy_locator() + LegacyLineLocator (严格校验 CCD/色散相容性)
   │
   └─ 导出/打印 ──► export_csv() / render_visible_pdf() ─► render_curves_pdf()
                       └─ spectrum_pdf.render_spectrum_pdf() ─► spectrum_print_response()
```

1. **窄分页与大记录保护**：`SpectrumCatalog._catalog_rows()` 在分页查询时先仅取 `sort_id / kind / rank` 组成 `WITH page_ids AS (...)`，避免扫过全时谱带的大体积 `details_json` 溢出页；当按 `raw:` 文件组拉取超过 200 条记录时，仅在只读连接上临时开启 `PRAGMA mmap_size`。
2. **列式传输与坐标一致**：`/overlay` 与带 `point_columns=true` 的 `raw:` 摘要通过 `_pack_columns()` 打包为 `ccd_columns`（`steps` / `wavelengths_nm` / `values`），保留原始 `null` 波长不伪造插值。前端 `projectReference()` 仅在手动偏移参考线时基于服务端原始响应重新投影波长，不改强度值。
3. **旧版积分口径与坏帧修复**：当 `intensity_mode=legacy_2_0_2` 时，`legacy_exposure_source()` 校验小端字节序、BLOB 长度与 SHA-256，对旧版单 `ErrIndex` 坏帧按相邻积分插值修复，暗电流扣除后按 Delphi `Single` 截断并应用 `LOW_AVERAGE` 下限。
4. **CMT 打开流式预览**：打开旧 CMT 文件时，[`readCmtOpen()`](../../app/frontend/src/api/cmtOpening.ts) 逐行读取 `application/x-ndjson`；`preview` 事件仅驱动 [`CmtOpeningPreview`](../../app/frontend/src/pages/spectra/CmtOpeningPreview.tsx) 显示首条探测器曲线，绝不替代 `opened` 事件（含 `run_id`、`source_sha256`、`record_ids`）确认落库完成。
5. **导出与打印同源模型**：`export_csv()` 与 `render_visible_pdf()` 均以 `verify_source=True` 重新读取服务端数据并按当前可见 X/Y 范围过滤。CCD 物理十倍比例（`ccd_10x`）校验所有叠加曲线拥有一致的 `point_width_um > 0`，按 `(visible_x_max - visible_x_min + 1) * point_width_um * 10 / 1000` 计算纸面毫米宽度，超纸宽直接返回 422。

## 5. 关键约束与避坑点

- **不能跳过 BLOB 校验**：即使迁移阶段已校验过，查看、导出 CSV、打印 PDF 和 `point_details()` 仍会重新校验长度、字节序、SHA-256 和坏帧标记；不要为了“提速”删掉 `verify_source=True`。
- **叠加来源必须坐标可比**：`overlay()` 仅接受 2–8 条 `raw:` 记录；`render_visible_pdf()` 发现叠加曲线 `coordinate_system` 不一致会直接抛 `spectrum_overlay_incompatible`，禁止把 `result:` 索引与 `raw:` 波长混画。
- **灰度与物理比例仅支持原始谱**：`grayscale` 图层、`print_scope=ccd` 与 `print_scale=ccd_10x` 对 `result:` 记录一律拒绝（`spectrum_raw_required`）。
- **预览不等于已保存**：`first_band_preview()` 不带持久化 ID，也不做方法校正；前端 `readCmtOpen()` 遇到流中断或超时（300 s）必须提示刷新核对，不得假定导入成功。
- **方法切换与样号并发**：校线传入 `method_version_id` 与当前方法不一致时会返回 409 `spectrum_calibration_method_changed`；保存样号时 `revision` 过期返回 409 `spectrum_numbering_changed`。

## 6. 推荐阅读顺序与修改自检

- **阅读顺序**：[`parse_record_id()`](../../app/backend/modules/spectra/values.py) → [`SpectrumCatalog._catalog_rows()`](../../app/backend/modules/spectra/catalog.py) → [`SpectrumRecords.get()`](../../app/backend/modules/spectra/records.py) → [`decode_raw()`](../../app/backend/modules/spectra/decoding.py) → [`legacy_exposure_source()`](../../app/backend/modules/spectrum_observation.py) → [`SpectrumInterpretation.calibrate()`](../../app/backend/modules/spectra/interpretation.py) → [`render_visible_pdf()`](../../app/backend/modules/spectrum_viewer.py) → [`render_spectrum_pdf()`](../../app/backend/modules/spectrum_pdf.py) → [`SpectrumViewerPage.tsx`](../../app/frontend/src/pages/spectra/SpectrumViewerPage.tsx)。
- **修改自检**：
  - [ ] 四类来源（`raw:` / `result:` / `sample:` / `dispersion:`）的摘要、详情与错误码语义是否保持一致？
  - [ ] 可见范围筛选、CSV 导出、PDF 打印是否共享同一坐标轴与 `reference_shift` 语义？
  - [ ] 叠加记录是否校验 `coordinate_system` 一致性且上限为 8 条？
  - [ ] 原始帧损坏、哈希不符或 `point_width_um` 缺失时是否明确返回 409/422？
  - [ ] `sample_numbers` 保存是否维持 `revision` 校验与审计记录？
- **最小验证命令**：`pytest app/tests/test_s10_spectrum_viewer.py`（在 `E:\地质局` 根目录执行；涉及前端交互时补跑前端构建与类型检查）。

← 上一篇：[08 旧结果迁移](08_旧结果迁移_result-migration.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[10 设备配置与模拟器](10_设备配置与模拟器_devices.md) →
