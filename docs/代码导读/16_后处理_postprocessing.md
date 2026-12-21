# 后处理模块导读（`postprocessing`）

> **一句话定位**：本模块负责处理**已有数据**而不驱动设备——涵盖 EDT 原始帧区间查看与转换、预备摄谱导入、基于固定版本与曲线快照的重新计算（含旧版 PDT 严格校验与时间确认）、全时批次 Excel 导出以及结果矩阵/强度表导出；**不负责**设备采集控制、报告版本确认或分析核心算法的底层所有权。

## 速查卡片

| 维度 | 内容 |
| --- | --- |
| 清单键 | `postprocessing`（路由 `/postprocessing`，API 前缀 `/api/v1`） |
| 对应步骤 | 导航 `data.recalculate`（数据处理 → 重新计算）与 `tools.prepared-import`（工具 → 导入预备摄谱文件） |
| 后端入口 | [`app/backend/api/postprocessing.py`](../../app/backend/api/postprocessing.py) / [`modules/postprocessing/service.py`](../../app/backend/modules/postprocessing/service.py) |
| 前端入口 | [`PostProcessingPage.tsx`](../../app/frontend/src/pages/postprocessing/PostProcessingPage.tsx)（组合 `pdtConfirmation.ts`、`recalculationSelection.ts`、`useRecalculationCatalog.ts`、`useRecalculationCurves.ts`） |
| 核心数据表 | `postprocessing_recalculation_runs`、`postprocessing_conversion_runs`、`postprocessing_exports`、`postprocessing_prepared_targets`、`postprocessing_prepared_dispersion` |
| 核心验证测试 | [`app/tests/test_s18_postprocessing.py`](../../app/tests/test_s18_postprocessing.py) |

## 1. 模块定位与边界

- **本模块拥有**：
  - 统一来源标识编解码（`raw:<id>` / `sample:<id>` / `result:<id>` / `recalc:<id>`）与 EDT/CMT 原始帧区间读取。
  - EDT 区间转换（`averaged` / `full_interval`）及预备摄谱工作流（`PreparedImportService`），通过同事务写入采集导入表。
  - 固定方法版本、计算档案与曲线快照的批量重算，包含旧版 PDT 的全矩阵行校验（`pdt.py`）和纯计算口径（`legacy_calculation.py`）。
  - 原始强度/处理后强度/结果矩阵的文件导出（TXT/CSV/Excel 原子替换），全时批次 Excel 导出（`FullTimeExport`），以及统一输出源目录与最近使用排序（`OutputSources`）。
- **本模块不拥有**：
  - 底层定量分析算法、曲线拟合与求值规则（委托给 `RecalculationAnalysis` / `modules/analysis/`）。
  - 方法版本快照与几何定位（委托给 `MethodService` / `OpticalCatalog`）。
  - 报告草稿、确认、PDF 预览与系统打印调度（归 `reports` 模块）。
  - 旧库源记录（只读查询 `SpectrumSources` / `ResultSources`，转换生成副本而不篡改旧数据）。
- **边界依赖**（见 [`manifest.py`](../../app/backend/modules/manifest.py#L718-L776)）：依赖 `core`、`auth`、`spectrum-migration`、`result-migration`、`methods`、`analysis`、`acquisition`、`legacy-migration`、`devices`。
- **权限与审计**：权限为 `postprocessing.read` / `write` / `execute` / `export`；审计覆盖 `postprocessing.interval.view`、`postprocessing.edt.convert`、`postprocessing.recalculate`、`postprocessing.recalculate.retained`、`postprocessing.export`、`postprocessing.intensity.output`、`postprocessing.full_time.export`、`postprocessing.source.select`、`postprocessing.prepared.import`、`postprocessing.prepared.dispersion`。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 清单契约 | [`app/backend/modules/manifest.py`](../../app/backend/modules/manifest.py#L718-L776) | 定义 `POSTPROCESSING_MANIFEST`、权限、审计动作、能力与双导航入口 |
| API 路由 | [`app/backend/api/postprocessing.py`](../../app/backend/api/postprocessing.py) | 暴露 `/api/v1/postprocessing/*`（重算、曲线草稿拟合、EDT 转换、预备摄谱、全时导出、强度表、输出源目录） |
| 请求模型 | [`app/backend/schemas/postprocessing.py`](../../app/backend/schemas/postprocessing.py) | Pydantic `extra="forbid"` 入参校验 |
| 公共导出 | [`app/backend/modules/postprocessing/__init__.py`](../../app/backend/modules/postprocessing/__init__.py) | 汇总 `PostProcessingService`、`OutputSources`、`PostProcessingError` 及工具函数 |
| 应用门面 | [`app/backend/modules/postprocessing/service.py`](../../app/backend/modules/postprocessing/service.py) | 组合仓库、转换、预备导入、重算、导出、全时导出与 `intensity_table` / `legacy_intensity_output` |
| 源与记录仓库 | [`app/backend/modules/postprocessing/repository.py`](../../app/backend/modules/postprocessing/repository.py) | `_id`/`_split`、`edt_records`、`_raw_frames`（uint16 解包与 SHA 校验）、`interval`、分页目录 `recalculation_options` |
| EDT 转换 | [`app/backend/modules/postprocessing/conversion.py`](../../app/backend/modules/postprocessing/conversion.py) | `ConversionUnitOfWork` 同事务写入转换记录、采集导入与审计，校验点数禁止隐式重采样 |
| 预备摄谱 | [`app/backend/modules/postprocessing/prepared.py`](../../app/backend/modules/postprocessing/prepared.py) | 蒸发记录/任务筛选、几何一致性检查、工作色散副本保存与输出样品集（追加/替换） |
| 重算编排 | [`app/backend/modules/postprocessing/recalculation.py`](../../app/backend/modules/postprocessing/recalculation.py) | 固定方法与曲线快照、`sample_inputs` 漂移检测、顺序调用分析运行、三类来源装配与阻断回滚记录 |
| PDT 严格校验 | [`app/backend/modules/postprocessing/pdt.py`](../../app/backend/modules/postprocessing/pdt.py) | 校验区间曝光模式、内标展开行数与 IEEE float32 波长/元素/区间唯一映射；筛选候选方法版本 |
| 旧 PDT 纯计算 | [`app/backend/modules/postprocessing/legacy_calculation.py`](../../app/backend/modules/postprocessing/legacy_calculation.py) | `match_source_line`、`legacy_net`（净强度/背景比）与 `recalculate_legacy` |
| 矩阵导出 | [`app/backend/modules/postprocessing/exporting.py`](../../app/backend/modules/postprocessing/exporting.py) | 支持 `raw_intensity` / `processed_intensity` / `result_matrix`，编码 TXT/CSV/Excel 并调用 `publish_export` 原子写 |
| 全时导出 | [`app/backend/modules/postprocessing/full_time.py`](../../app/backend/modules/postprocessing/full_time.py) | `FullTimeExport` 按 `raw:` / `task:` / `prepared:` 批次生成逐帧强度与峰位 Excel（64 MiB 上限） |
| 旧 CMT 追踪 | [`app/backend/modules/postprocessing/legacy_full_time.py`](../../app/backend/modules/postprocessing/legacy_full_time.py) | `LegacyCmtMeasurement` 复刻旧 F5/F6 首谱带校线与顺序峰追踪、单精度累加与舍入 |
| 旧 PDT 强度输出 | [`app/backend/modules/postprocessing/intensity_output.py`](../../app/backend/modules/postprocessing/intensity_output.py) | 复用公共 Windows 输出契约导出旧 PDT 强度表 Excel/PDF/打印 |
| 输出源目录 | [`app/backend/modules/postprocessing/output_sources.py`](../../app/backend/modules/postprocessing/output_sources.py) | 统一提供 `reports` / `intensity` / `full-time` 数据源列表，并按审计事件最近使用排序 |
| 错误模型 | [`app/backend/modules/postprocessing/errors.py`](../../app/backend/modules/postprocessing/errors.py) | `PostProcessingError(DomainError)` |
| 前端主页面 | [`app/frontend/src/pages/postprocessing/PostProcessingPage.tsx`](../../app/frontend/src/pages/postprocessing/PostProcessingPage.tsx) | 编排重算工作台、曲线草稿与导出面板，处理 dirty guard 与打开旧文件联动 |
| PDT 时间确认 | [`app/frontend/src/pages/postprocessing/pdtConfirmation.ts`](../../app/frontend/src/pages/postprocessing/pdtConfirmation.ts) | 识别早于方法修改时间或时间待核对的 PDT 来源，驱动前端显式勾选确认 |
| 前端选择状态 | [`app/frontend/src/pages/postprocessing/recalculationSelection.ts`](../../app/frontend/src/pages/postprocessing/recalculationSelection.ts) | 管理方法、档案、源记录与曲线选择，校验 `pdtStatus` 与未加载项 `unloadedChoices` |
| 前端目录 Hook | [`app/frontend/src/pages/postprocessing/useRecalculationCatalog.ts`](../../app/frontend/src/pages/postprocessing/useRecalculationCatalog.ts) | 游标分页加载重算选项与历史运行，避免覆盖已选曲线 |
| 前端曲线 Hook | [`app/frontend/src/pages/postprocessing/useRecalculationCurves.ts`](../../app/frontend/src/pages/postprocessing/useRecalculationCurves.ts) | 维护曲线快照详情、草稿调整与 `fitDraft` 重拟合状态 |
| 前端子组件 | [`RecalculationSettings.tsx`](../../app/frontend/src/pages/postprocessing/RecalculationSettings.tsx) / [`RecalculationOutput.tsx`](../../app/frontend/src/pages/postprocessing/RecalculationOutput.tsx) / [`OutputSources.tsx`](../../app/frontend/src/pages/postprocessing/OutputSources.tsx) | 重算设置弹窗、最近运行与矩阵导出面板、输出源下拉与刷新控件 |
| 回归测试 | [`app/tests/test_s18_postprocessing.py`](../../app/tests/test_s18_postprocessing.py) | 覆盖转换、重算、PDT 校验、幂等性与原子导出边界 |

## 3. 核心对象与数据表

- **数据库表**：
  - `postprocessing_conversion_runs`：EDT 转换批次（`input_sha256` 幂等键、源记录/哈希、区间、目标布局、生成的 `sample_ids_json`/`task_ids_json`、`report_json`）。
  - `postprocessing_recalculation_runs`：重算批次（`input_sha256` 幂等键、`status` 含 `completed`/`blocked`、`method_version_id`、`calculation_profile`、`curve_snapshot_ids_json`、`result_json`、`result_sha256`、`error_code`/`error_message`）。
  - `postprocessing_exports`：文件导出留痕（`input_sha256` 幂等键、`kind`、`format`、`actual_path`、`same_name_strategy`、`content_sha256`、`byte_length`）。
  - `postprocessing_prepared_targets` / `postprocessing_prepared_dispersion`：预备摄谱输出样品集（含乐观锁 `revision`、`storage_mode`、`records_json`）及工作副本色散布局（不改动旧 EDT 原件）。
- **关键内存对象**：
  - `_RecalculationInputs`（`recalculation.py`）：冻结一次重算的源 ID、方法快照、曲线评估器、`sample_inputs`、`curve_variants`、`allow_older_method` 与 `method_modified_at`。
  - `_SampleAnalysis`（`recalculation.py`）：记录样品分析阶段已独立提交的 `created_runs`、成功结果与阻断项。
  - `LegacyIntensity`（`legacy_calculation.py`）：已验证并解码后的旧 PDT 谱线元数据与 Peak/Back 矩阵。

## 4. 主流程与关键机制

```text
统一来源 ID (raw: / sample: / result: / recalc:)
        │
        ├─[EDT 转换 / 预备摄谱]─→ ConversionService.convert_edt()
        │     校验布局点数(禁重采样) + 帧区间 ─→ 同事务写采集副本 + conversion_runs + 审计
        │
        ├─[精确重算]─→ RecalculationService.recalculate()
        │     1. 读取 sample_inputs + 计算 input_sha256 (幂等查重)
        │     2. 绑定已发布方法与曲线评估器 (含负 ID 方法标准点草稿)
        │     3. sample 来源顺序创建并运行独立 AnalysisRun (先提交不可变)
        │     4. BEGIN IMMEDIATE 复核 sample_inputs 未漂移，装配 result/sample/recalc
        │        └─ PDT 走 pdt_layout() 严格校验 + 时间确认检查 + legacy_net() 计算
        │     5. 有任意 blocked 则清空 sources 并标记 atomic_rollback=True，写入 batch + 审计
        │
        ├─[矩阵/强度导出]─→ ExportService.export()
        │     BEGIN IMMEDIATE 幂等键校验 ─→ _rows_for_export() ─→ _encode() ─→ _atomic_write() ─→ 写库 + 审计
        │
        └─[全时批次导出]─→ FullTimeExport.export()
              按 raw:(CMT) / task: / prepared: 取共同燃烧帧 ─→ 峰位追踪 (legacy 走 LegacyCmtMeasurement)
              ─→ WriteOnly Workbook (<= 64 MiB) ─→ 审计 postprocessing.full_time.export
```

1. **统一来源与分页目录**：`recalculation_options()` 按 `page`（`all`/`results`/`samples`/`curves`）和游标（`before_result`/`before_sample`/`before_curve`）分页返回，并支持 `focus_result` 将刚打开的 PDT 置顶；曲线快照 ID 为负数时表示从方法标准点即时生成的旧版兼容曲线。
2. **PDT 全矩阵校验（`pdt.py`）**：`pdt_layout()` 强制校验区间曝光模式与方法一致、按 `TExpSegMap.Build` 规则展开内标谱线后行数与文件一致，并用 `(element, IEEE float32 wavelength, interval)` 唯一匹配每一行（哪怕多出或模糊一行也拒绝）。`pdt_targets()` 与 `pdt_candidates()` 仅在存在证据的同键导入时放宽历史单目标猜测。
3. **PDT 时间确认（`pdtConfirmation.ts` + `_legacy_source()`）**：当 PDT 测量时间早于方法 `legacy_migration.modified_at`（无时区时间戳均按 UTC 解释）或任一时间缺失待核对时，前端提示并禁用“执行精确重算”直到用户显式勾选确认（提交 `allow_older_method: true`）；后端 `_legacy_source()` 对早于修改时间且未确认的请求返回 `postprocessing_older_pdt_confirmation_required` 阻断。
4. **全时导出双模式（`full_time.py` + `legacy_full_time.py`）**：CMT 且计算档案为 `legacy_2_0_2` 时走 `LegacyCmtMeasurement` 生成旧版 `Sheet1` + `批次信息` + `谱线峰位`；其他批次生成 `批次信息` + `逐帧强度` + `谱线峰位`，并统一执行 `data_type='s'` 防公式注入与 64 MiB 体积保护。
5. **输出源协同（`output_sources.py`）**：`OutputSources` 根据会话权限（`analysis.read` / `postprocessing.export`）动态组装 `reports` / `intensity` / `full-time` 候选列表，并按 `audit_events` 中最近操作倒序排列。

## 5. 关键约束与避坑点

- **事务边界不是“全局一揽子回滚”**：
  - `convert_edt()`：转换记录、采集导入与审计共享同一 `ConversionTransaction`，原子提交。
  - `recalculate()`：分析运行在 `_analyse_samples()` 中**独立先行提交且不可变**；批次事务只做复核与装配，遇到阻断或并发重复时通过 `retained_analysis_run_ids` 和 `postprocessing.recalculate.retained` 审计保留记录。
  - `export()`：先执行 `_atomic_write()` 发布文件，再写数据库记录与审计；文件发布与数据库写入不构成单一分布式事务。
- **严禁隐式重采样或插值**：源与目标 CCD 点数不一致或目标 CCD 无法映射到源索引时，分别抛 `postprocessing_no_resample` / `postprocessing_ccd_mapping_invalid`（409）。
- **旧 PDT 只能使用 `legacy_2_0_2`**：因为 PDT 不保存 `modern_v1` 所需的峰面积；`pdt_layout()` 使用 IEEE Single (`<f`) 比较波长，不能直接用 Python `float` 相等判断。
- **负 ID 曲线快照仅限旧 PDT**：`curve_snapshot_ids` 中小于 `0` 的方法标准点拟合曲线只允许用于 `legacy_2_0_2` 且来源为 `result`/`recalc`。
- **游标分页防隐藏提交**：`PostProcessingPage` 通过 `unloadedChoices()` 检查已选来源/曲线是否仍在当前已加载目录内，缺失时禁止执行重算，避免静默缩小批次。
- **输出入口权限与历史兼容**：后端仍保留 `legacy-intensity-output`、`intensity-table` 和 `full-time` 等 API 以兼容既有调用与 `OutputSources` 联动；报告只读用户不会在 `output-sources/reports` 中请求无权读取的分析批次。

## 6. 推荐阅读顺序与修改自检

**推荐阅读链**：
[`manifest.py`](../../app/backend/modules/manifest.py#L718-L776) → [`api/postprocessing.py`](../../app/backend/api/postprocessing.py) → [`repository.py`](../../app/backend/modules/postprocessing/repository.py)（`_id`/`_split`/`_raw_frames`/`recalculation_options`）→ [`pdt.py`](../../app/backend/modules/postprocessing/pdt.py) → [`conversion.py`](../../app/backend/modules/postprocessing/conversion.py) → [`prepared.py`](../../app/backend/modules/postprocessing/prepared.py) → [`recalculation.py`](../../app/backend/modules/postprocessing/recalculation.py) → [`legacy_calculation.py`](../../app/backend/modules/postprocessing/legacy_calculation.py) → [`exporting.py`](../../app/backend/modules/postprocessing/exporting.py) → [`full_time.py`](../../app/backend/modules/postprocessing/full_time.py) / [`legacy_full_time.py`](../../app/backend/modules/postprocessing/legacy_full_time.py) → [`PostProcessingPage.tsx`](../../app/frontend/src/pages/postprocessing/PostProcessingPage.tsx) / [`pdtConfirmation.ts`](../../app/frontend/src/pages/postprocessing/pdtConfirmation.ts)。

**修改自检清单**：
- [ ] 是否保持旧迁移源记录只读，并在转换/重算/导出中固定并持久化 `input_sha256` 幂等键？
- [ ] 修改 PDT 逻辑时，是否同步检查 `pdt.py` 的曝光模式/内标展开校验、`legacy_calculation.py` 的净强度口径与前端 `pdtConfirmation.ts` 的 UTC 时间比较？
- [ ] 修改重算流程时，是否正确处理 `sample_inputs` 漂移、`retained_analysis_run_ids` 与 `blocked` 批次状态？
- [ ] 修改导出时，是否保留 `publish_export` 原子写、同名策略、公式注入防护（全时 Excel）以及正确的扩展名/MIME？
- [ ] 修改目录分页或曲线草稿时，是否避免提交未加载的 `selectedSources`/`selectedCurves` 或跨访问释放旧请求的 busy 状态？

**最小验证命令**（在 `app/` 目录下执行）：

```powershell
pytest tests/test_s18_postprocessing.py
```

---

← 上一篇：[15 分析与标准曲线](15_分析与标准曲线_analysis.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[17 报告](17_报告_reports.md) →
