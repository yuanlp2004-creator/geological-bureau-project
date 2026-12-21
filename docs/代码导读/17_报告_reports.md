# 报告模块导读（`reports`）

> **一句话定位**：本模块负责把已完成分析运行（或旧 DAT 结果矩阵）固化为不可变、带 SHA-256 的版本化报告模型，并提供草稿新鲜度校验、确认、HTML 预览、多格式文件导出与系统打印调度；**不负责**定量分析计算、直接查询分析/方法内部表，或由前端直接访问系统打印机。

## 速查卡片

| 维度 | 内容 |
| --- | --- |
| 清单键 | `reports`（路由 `/reports`，API 前缀 `/api/v1`） |
| 对应步骤 | 导航 `data.reports`（数据处理 → 打印与导出） |
| 后端入口 | [`app/backend/api/reports.py`](../../app/backend/api/reports.py) / [`modules/reports/service.py`](../../app/backend/modules/reports/service.py) |
| 前端入口 | [`ReportsPage.tsx`](../../app/frontend/src/pages/reports/ReportsPage.tsx)（组合 `ReportBuilder.tsx`、`ReportOutput.tsx`、`ReportExportPanel.tsx`） |
| 核心数据表 | `reports`、`report_templates`、`report_exports` |
| 核心验证测试 | [`app/tests/test_s19_reports.py`](../../app/tests/test_s19_reports.py) |

## 1. 模块定位与边界

- **本模块拥有**：
  - 报告模型构建与冻结（支持新版已完成 `analysis_runs` 与只读 `legacy_dat` 两种互斥来源，二者不可混选）。
  - 报告编号、版本号、草稿状态机（`draft` → `confirmed`/`published`）与 `model_sha256` 完整性校验。
  - `standard` / `exchange` 排列及 `legacy_matrix` / `detail` 两种表格布局渲染（HTML 预览、TXT、CSV、Excel、PDF 统一消费同一冻结模型）。
  - 报告导出（服务端原子落盘或 `download=True` base64 返回）及通过统一打印适配完成的打印任务调度与失败留痕。
- **本模块不拥有**：
  - 分析运行、质控状态、曲线快照与最终合并结果的存储与查询（经由 `AnalysisService.bind_report_inputs(db)` 返回的 [`AnalysisReportReader`](../../app/backend/modules/analysis/report_inputs.py) 读取）。
  - 旧 DAT 文件的解析与验真（委托给注入的 `results` / `result_migration` 服务）。
  - 系统打印机枚举与 PDF 下发底层实现（委托给公共打印适配 [`printing/__init__.py`](../../app/backend/printing/__init__.py)）。
  - 确认后重新计算：输入事实变化必须创建新报告版本，不能覆盖已确认报告的模型。
- **边界依赖**（见 [`manifest.py`](../../app/backend/modules/manifest.py#L778-L812)）：依赖 `core`、`auth`、`analysis`、`result-migration`。
- **权限与审计**：权限为 `reports.read` / `reports.write` / `reports.export`；审计覆盖 `report.create`、`report.preview`、`report.confirm`、`report.export`、`report.export.prepare`、`report.print`。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 清单契约 | [`app/backend/modules/manifest.py`](../../app/backend/modules/manifest.py#L778-L812) | 定义 `REPORTS_MANIFEST`、权限、审计动作、能力与 `data.reports` 导航入口 |
| API 路由 | [`app/backend/api/reports.py`](../../app/backend/api/reports.py) | 暴露 `/api/v1/reports/*`（模板、旧源、列表分页、打印机、创建、详情、HTML 预览、确认、导出/打印记录） |
| 请求模型 | [`app/backend/schemas/reports.py`](../../app/backend/schemas/reports.py) | `ReportCreate` 与 `ReportExport` Pydantic `extra="forbid"` 入参校验 |
| 公共导出 | [`app/backend/modules/reports/__init__.py`](../../app/backend/modules/reports/__init__.py) | 暴露 `ReportService`、`ReportError`、`_json`、`_sha`、`_xml` |
| 核心服务 | [`app/backend/modules/reports/service.py`](../../app/backend/modules/reports/service.py) | 模型准入（`_build_model` / `_legacy_model`）、草稿新鲜度校验（`_check_draft`）、确认、原子导出、打印调度与预览 |
| 呈现渲染 | [`app/backend/modules/reports/rendering.py`](../../app/backend/modules/reports/rendering.py) | `_headers`、`_table`、`_encode_table`、`_page_tables`、`_pdf`、`render_html`（纯消费冻结模型，不访问数据库） |
| 值与错误 | [`app/backend/modules/reports/values.py`](../../app/backend/modules/reports/values.py) | `ReportError` 与稳定 JSON / SHA-256 工具函数 |
| 分析读取边界 | [`app/backend/modules/analysis/report_inputs.py`](../../app/backend/modules/analysis/report_inputs.py) | `AnalysisReportReader` 与 `ReportResultSnapshot`：在调用方事务内提供运行、质控、合并结果、曲线与样号历史 |
| 打印适配 | [`app/backend/printing/__init__.py`](../../app/backend/printing/__init__.py) | 公共 `SystemPrinters`、`VIRTUAL_PDF_PRINTER` 与 `PrintCancelled` |
| 前端主页面 | [`app/frontend/src/pages/reports/ReportsPage.tsx`](../../app/frontend/src/pages/reports/ReportsPage.tsx) | 协调输出源目录（复用 `useOutputSources`）、报告列表分页、详情、预览与导出状态锁 |
| 报告构建器 | [`app/frontend/src/pages/reports/ReportBuilder.tsx`](../../app/frontend/src/pages/reports/ReportBuilder.tsx) | 选择模板、表格形式（`legacy_matrix` / `detail`）、排列（`standard` / `exchange`）与样品/元素筛选条件 |
| 版本与预览 | [`app/frontend/src/pages/reports/ReportOutput.tsx`](../../app/frontend/src/pages/reports/ReportOutput.tsx) | 版本选择器、`ReportSampleNumbers` 样号复核条与预览容器 |
| 导出确认面板 | [`app/frontend/src/pages/reports/ReportExportPanel.tsx`](../../app/frontend/src/pages/reports/ReportExportPanel.tsx) | 草稿确认按钮、基于权限与状态控制的 `PrintExportPanel` 及 `report_results_stale` 闭窗提示 |
| 回归测试 | [`app/tests/test_s19_reports.py`](../../app/tests/test_s19_reports.py) | 覆盖报告模型准入、版本、排列、PDF/纸张/字体、确认与打印/导出边界 |

## 3. 核心对象与数据表

- **数据库表**：
  - `report_templates`：可用报告模板（`key`、`name`、`version`、`schema_json`、`enabled`）。
  - `reports`：报告主记录（`report_number`、`version`、`template_id`、`source_run_ids_json`、`filter_json`、`arrangement`、`model_json`、`model_sha256`、`status`）。
  - `report_exports`：导出与打印留痕（`id`、`report_id`、`format`、`status` 含 `completed`/`failed`、`actual_path`、`content_sha256`、`byte_length`、`page_count`、`report_json`、`error_code`/`error_message`）。
- **关键内存对象**：
  - `ReportResultSnapshot`（`analysis/report_inputs.py`）：封装一次分析运行的最新 QC、最新合并结果 ID、曲线 ID 列表及活性曲线 ID 集合；`rows()` 在通过有效性检查后才反序列化并标注曲线范围提示。
  - 冻结 `model` 字典（写入 `reports.model_json`）：包含 `columns`、`rows`、`runs`（或 `legacy_sources`）、`arrangement`、`table_layout`、`source_order`、`filters`、`analysis_times` 及可选 `provenance_note`。

## 4. 主流程与关键机制

```text
选择来源: 已完成 analysis_runs 或 legacy_dat (二选一)
        │
        ▼
POST /api/v1/reports ──→ ReportService.create()
   ├─ 新版: AnalysisReportReader 校验 completed + 存在 merge + QC publishable + 曲线未过期
   ├─ 旧版: results.report_inputs() 读取只读 DAT 并标注"旧文件未提供"溯源说明
   └─ _arrange_model() 冻结源顺序与同名样品显示后缀 ─→ 计算 model_sha256 ─→ 写入 draft
        │
        ▼
GET /api/v1/reports/{id}/preview ──→ ReportService.preview()
   └─ draft 态先执行 _check_draft() ─→ 审计 report.preview ─→ render_html()
        │
        ▼
POST /api/v1/reports/{id}/confirm ──→ ReportService.confirm()
   └─ BEGIN IMMEDIATE ─→ _check_draft() 严格比对 current == model 且 SHA 一致 ─→ 置为 confirmed
        │
        ▼
POST /api/v1/reports/{id}/exports ──→ ReportService.export()
   ├─ 仅允许 confirmed / published
   ├─ format=pdf/print: _pdf() (ReportLab STSong-Light + _page_tables 横纵向分页)
   ├─ format=txt/csv/excel: _encode_table(_table(model))
   ├─ download=True: 审计 report.export.prepare 并返回 base64
   ├─ 文件导出: _atomic() (publish_export 原子写) ─→ 写 report_exports + report.export 审计
   └─ 打印: 落盘 print-jobs/<id>/analysis-report.pdf ─→ dispatch_pdf() ─→ 成功/取消/失败均留痕
```

1. **事务内分析输入边界**：`ReportService` 绝不直接查询分析或方法内部表，而是在原数据库连接上调用 `self.analysis.bind_report_inputs(db)`，通过 `AnalysisReportReader` 获取普通数据快照（不新开连接、不提交）。
2. **新鲜度与过期拒绝**：创建时要求分析运行为 `completed`、存在最终合并结果（`merge_id`）、QC 可发布（`publishable`），且合并使用的曲线快照集合与当前活动曲线集合一致且 `qc_current=True`。草稿在 `preview()` 和 `confirm()`（`BEGIN IMMEDIATE`）阶段都会执行 `_check_draft()` 重建并逐字段比对模型与 `model_sha256`，防止并发变更导致“审核的不是确认的”。
3. **行列布局与同名消歧**：`_arrange_model()` 默认保留源顺序（`source_order=True`），并对同名但不同组/运行的样品追加 `（第N组）` 显示后缀（先预留全部原始名称避免碰撞）；`legacy_matrix` 布局下遇到重复 `(sample, element)` 会抛错并提示改用 `detail` 明细长表。
4. **范围提示与数值显示**：`_display_analysis_value()` 使用 `ROUND_HALF_UP` 定点舍入（极端外推 `>= 1e15` 或非零舍入归零时改用 `.5E` 科学计数法）；带范围提示的结果会追加“兼容值/估计值”并在 `provenance_note` 提醒复核。
5. **单一模型多端分页呈现**：`rendering.py` 的 `_page_tables()` 同时服务 HTML 预览与 PDF；交换排列且矩阵列数过多时自动横向分页，避免单元格被压缩丢字。

## 5. 关键约束与避坑点

- **来源互斥且不可回改**：`create()` 强制 `analysis_run_ids` 与 `legacy_result_ids` 二选一；`legacy_dat` 不含方法/波长/质控，单位仅来自用户显式填写或留空。
- **未确认报告不可导出或打印**：`export()` 拒绝 `draft` 状态的报告（抛 `report_not_confirmed` 409）。前端在 `ReportExportPanel.tsx` 中配合 `confirmBeforeOutput` 与权限（`canWrite` / `canExport`）做引导。
- **已确认报告不可变**：重复调用 `confirm()` 对 `confirmed`/`published` 报告为幂等；任何上游变化都必须建立新版本报告，而不是修改旧报告记录。
- **打印取消与失败必须留痕**：`dispatch_pdf()` 抛 `PrintCancelled` 或其他异常时，仍保留 `print-jobs/<export_id>/analysis-report.pdf`、写入 `status='failed'` 的 `report_exports` 记录及 `report.print` 审计事件。
- **前端预览与请求竞态防护**：`ReportsPage` 通过 `detailRequest`、`previewRequest` 和 `outputLock` 防止快速切换数据源或报告版本时旧响应覆盖当前预览或重复提交确认/导出。
- **文件导出与数据库非单一事务**：`_atomic()` 先将文件通过 `publish_export` 原子写入磁盘，再写入 `report_exports` 与审计事件。

## 6. 推荐阅读顺序与修改自检

**推荐阅读链**：
[`manifest.py`](../../app/backend/modules/manifest.py#L778-L812) → [`api/reports.py`](../../app/backend/api/reports.py) → [`analysis/report_inputs.py`](../../app/backend/modules/analysis/report_inputs.py) → [`reports/service.py`](../../app/backend/modules/reports/service.py)（`_build_model` / `_legacy_model` / `_arrange_model` → `create` → `_check_draft` / `confirm` → `export` / `preview`）→ [`reports/rendering.py`](../../app/backend/modules/reports/rendering.py) → [`ReportsPage.tsx`](../../app/frontend/src/pages/reports/ReportsPage.tsx) / [`ReportExportPanel.tsx`](../../app/frontend/src/pages/reports/ReportExportPanel.tsx)。

**修改自检清单**：
- [ ] 是否仍通过 `AnalysisReportReader` 读取分析/方法数据，而未绕过边界直查分析内部表？
- [ ] 创建、预览和确认草稿时，是否完整保留了 QC `publishable`、活性曲线匹配、`_check_draft()` 与 `model_sha256` 校验？
- [ ] `standard` / `exchange` 排列及 `legacy_matrix` / `detail` 布局在 HTML、TXT、CSV、Excel、PDF 中是否完全来自同一冻结模型？
- [ ] 范围提示（`range_label`）和样号历史（`sample_number_history`）在显示、导出和 `ReportSampleNumbers` 中是否一致？
- [ ] 原子写、同名策略、下载审计（`report.export.prepare`）以及打印取消/失败留痕是否完整？
- [ ] 修改 PDF 呈现后，是否人工复核了一份包含中文、范围提示及多页横纵向分页的 PDF 预览？

**最小验证命令**（在 `app/` 目录下执行）：

```powershell
pytest tests/test_s19_reports.py
```

---

← 上一篇：[16 后处理](16_后处理_postprocessing.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[18 维护与帮助](18_维护与帮助_maintenance.md) →
