# 04 方法、谱线与打印模块导读（`methods`）

> **TL;DR**：`methods` 模块负责分析方法的生命周期与不可变版本管理、谱线集合与光学几何定位校验、以及方法参数的 HTML 预览 / PDF / 文本导出与打印任务调度；它不负责硬件采集执行、定量曲线拟合或历史旧数据解析（旧版解析见 `legacy-migration`，本模块仅提供快照与事务导入边界）。

## 速查卡片

| 项目 | 内容 |
| --- | --- |
| 清单键 / 版本 | `methods` / `0.5.0`（权限：`methods.read` / `methods.write`；依赖：`core`, `auth`） |
| 对应步骤 | S03–S05（方法条件、分析谱线、预览与打印） |
| 后端入口 | [`app/backend/api/methods.py`](../../app/backend/api/methods.py)（`/api/v1/methods`、`/api/v1/spectral-lines`、`/api/v1/method-print`） |
| 前端入口 | [`MethodsPage.tsx`](../../app/frontend/src/pages/methods/MethodsPage.tsx)（含 `SpectralLinesPanel.tsx`、`MethodPrintPanel.tsx`） |
| 核心数据表 | `methods`、`method_versions`、`method_runtime_state`、`ccd_layouts`、`dispersion_calibrations`、`method_print_jobs`、`audit_events` |
| 核心验证测试 | [`test_methods.py`](../../app/tests/test_methods.py)、[`test_spectral_lines.py`](../../app/tests/test_spectral_lines.py)、[`test_method_printing.py`](../../app/tests/test_method_printing.py) |

## 1. 模块定位与边界

清单键 `methods` 在后端拆为三个紧耦合但职责清晰的领域服务：

- **`MethodService`**（[`modules/methods/service.py`](../../app/backend/modules/methods/service.py)）：维护方法身份、版本演进（`draft`/`published`）、条件校验、乐观并发统一保存、当前运行方法切换、日间校线草稿（`save_calibrated_positions`）与采样转角计划（`sample_plan` / `preliminary_turns`）。
- **`SpectralLineService`**（[`modules/spectral_lines.py`](../../app/backend/modules/spectral_lines.py)）：维护保存在 `method_versions.payload_json` 中的谱线集合（参考基线、分析线、内标线、定位线）、可检测性计算、增删改排序及标准点约束。
- **`MethodPrintService`**（[`modules/method_printing/service.py`](../../app/backend/modules/method_printing/service.py)）：固定方法版本快照，通过统一分页模型输出 HTML 预览、PDF、UTF-8 BOM 文本，并创建打印任务调度系统打印机。

**模块边界**：

- **负责**：不可变版本快照（`MethodSnapshotReader`）、CCD 布局与色散目录（`OpticalCatalog`）、旧方法导入事务入口（`MethodImport`）、单事务校验并发布（`/methods/{id}/save`）、受控打印任务留痕。
- **不负责**：直接读写采集/分析业务表；硬件串口通信；直接解析旧版 Access/MDB 源数据；打印默认设置的独立建表（打印设置存于全局 `app_settings["printing"]`，经 `AppService` 读写）。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| API 边界 | [`api/methods.py`](../../app/backend/api/methods.py) | 方法、谱线、方法打印与 `/api/v1/workspace/state` 的 HTTP 路由与权限校验 |
| 方法门面 | [`modules/methods/__init__.py`](../../app/backend/modules/methods/__init__.py) | 显式导出 `MethodService`、`OpticalCatalog`、`MethodImport`、`MethodDomainError`、`DEFAULT_CONDITIONS` 等公共契约 |
| 方法服务 | [`modules/methods/service.py`](../../app/backend/modules/methods/service.py) | 方法创建、编辑、统一保存（`save`）、发布、复制、校线草稿及旧语义修复编排 |
| 运行状态 | [`modules/methods/runtime.py`](../../app/backend/modules/methods/runtime.py) | 当前方法 `open`（支持 `resume_paused`）、`pause`、`delete`（软删）及 `current()` 动作可用性 |
| 仓储与目录 | [`modules/methods/repository.py`](../../app/backend/modules/methods/repository.py)、[`catalog.py`](../../app/backend/modules/methods/catalog.py) | 版本序号、最新/已发布行查询、事务内审计、`ccd_layouts` 与 `dispersion_calibrations` 只增不改访问 |
| 快照读取 | [`modules/methods/snapshots.py`](../../app/backend/modules/methods/snapshots.py) | `MethodSnapshotReader`：绑定调用方连接读取脱离式 `MethodSnapshot`，绝不自行提交 |
| 光学几何 | [`modules/methods/geometry.py`](../../app/backend/modules/methods/geometry.py)、[`modules/wavelength.py`](../../app/backend/modules/wavelength.py) | `MethodGeometry` / `MethodLineLocator`：波长↔步数换算、CCD 漂移边界判断、`check_legacy_layout` |
| 条件与单位 | [`modules/methods/validation.py`](../../app/backend/modules/methods/validation.py)、[`values.py`](../../app/backend/modules/methods/values.py)、[`units.py`](../../app/backend/modules/methods/units.py) | 方法名 GB18030 校验、条件交叉校验、别名归一化、质量比单位（`ug/g`、`mg/g`、`%`）换算 |
| 谱线规则与编辑 | [`modules/spectral_lines.py`](../../app/backend/modules/spectral_lines.py)、[`lines.py`](../../app/backend/modules/methods/lines.py)、[`line_validation.py`](../../app/backend/modules/methods/line_validation.py)、[`line_editing.py`](../../app/backend/modules/methods/line_editing.py) | `canonical_lines`、`exposure_interval`、可检测性与引用成环校验、`MethodLineEditor` 事务边界及信号失效传播 |
| 转角与旧值 | [`modules/methods/sample_plan.py`](../../app/backend/modules/methods/sample_plan.py)、[`legacy_values.py`](../../app/backend/modules/methods/legacy_values.py)、[`importing.py`](../../app/backend/modules/methods/importing.py) | 多转角与谱线绑定解析、基于导入台账恢复旧版曝光语义（`pdt_method_payload` 无损只读恢复）、`MethodImport` |
| 方法打印 | [`modules/method_printing/service.py`](../../app/backend/modules/method_printing/service.py)、[`document.py`](../../app/backend/modules/method_printing/document.py)、[`rendering.py`](../../app/backend/modules/method_printing/rendering.py) | 打印设置校验、文档行与兼容附节、统一分页模型、HTML/PDF 渲染（ReportLab + CJK 字体回退）与任务记录 |
| 前端编排 | [`MethodsPage.tsx`](../../app/frontend/src/pages/methods/MethodsPage.tsx)、[`useMethodLibrary.ts`](../../app/frontend/src/pages/methods/useMethodLibrary.ts)、[`useMethodDraft.ts`](../../app/frontend/src/pages/methods/useMethodDraft.ts) | 方法列表与选中项、唯一条件/谱线草稿、脏状态守卫、统一保存与错误定位 |

## 3. 核心对象与数据表

- **方法与版本模型**：`methods` 保存稳定身份（`name`、`work_type`、`status`：`active`/`paused`/`deleted`、`current_version`）；`method_versions` 保存不可变载荷（`state`：`draft`/`published`、`payload_json`、`validation_errors_json`）。每次修改条件或谱线都插入新版本，不覆盖历史载荷。
- **运行态指针**：`method_runtime_state` 单行表（`id=1`）记录 `current_method_id`、`current_version` 与 `action_state`；软删除当前方法时会同步清空引用。
- **光学目录**：`ccd_layouts` 与 `dispersion_calibrations` 只增不改；修正 CCD 间隙或新增标定都会创建新记录，确保历史采集仍可回溯原始几何。
- **谱线载荷（无独立表）**：谱线数组存放在 `method_versions.payload_json["lines"]`，由 `canonical_lines()` 统一规范化。支持四种线型：`baseline`（固定参考基线 `reference-baseline`，`order=0`，不可删）、`analysis`、`internal_standard`、`positioning`。
- **打印数据**：`method_print_jobs` 保存任务 `id`、`method_id`、`method_version`、`printer_name`、`status`（`rendered`/`queued`/`failed`）、`pdf_path`、`page_count`、`field_count` 及错误信息；打印默认配置存放在 `app_settings["printing"]`，不设独立表。

## 4. 主流程与关键机制

```text
方法编辑（条件草稿 + 谱线 pendingEdit）
  └─> POST /api/v1/methods/{id}/save  [BEGIN IMMEDIATE]
        ├─ 校验 expected_latest_version（防并发覆盖 -> 409）
        ├─ _apply_edits()：应用谱线编辑、条件归一化、单位换算、信号变更失效传播
        ├─ _insert_payload_draft()：规范化 + 校验条件/谱线 + 拦截已归档色散引用
        └─ _publish_in_transaction()：校验通过后写入新 published 版本
              ├─ 更新 methods.current_version
              └─ 若为当前方法，同步更新 method_runtime_state.current_version

当前方法切换与下游消费
  ├─ POST /api/v1/methods/{id}/open?resume_paused=true -> 恢复停用方法并写入运行态
  ├─ MethodSnapshotReader.by_id(..., published_only=True) -> 采集/分析绑定确切 version_id
  └─ MethodService.sample_plan(conn, version_id) -> 解析多转角、CCD、色散与关键波段排序

预览与打印
  └─ MethodPrintService.prepare() -> _snapshot() -> _document_rows() -> _paginate()
        ├─ preview() -> HTML（与 PDF 共用同一分页结构）
        ├─ pdf()     -> PDF 字节流
        ├─ text()    -> UTF-8 BOM 制表符文本
        └─ print_method() -> 写 pdf 与 render-input.json -> 建任务 -> dispatch_pdf()
```

1. **统一保存单事务**：`save()` 在同一 `BEGIN IMMEDIATE` 事务内完成 `_update_in_transaction()` 与 `_publish_in_transaction()`；若校验失败，原样抛出 `invalid_method_save` 并整事务回滚，不留脏草稿。
2. **信号依赖失效传播**：`invalidate_changed_signals()`（[`line_editing.py`](../../app/backend/modules/methods/line_editing.py)）只比较影响取谱、寻峰、积分与比值的条件；一旦某条谱线（或其所属转角/参考线）信号定义变化，沿 `internal_standard_line_id`、`alignment_line_id`、`background_line_id` 依赖图传播，将受影响标准点的 `adjusted_intensity` 清空并置 `intensity_valid=False`；显示单位和拟合参数变更不抹去实测信号。
3. **光学几何与近线性保护**：`wavelength.py` 的 `step_to_wavelength()` 在二次项系数 `A` 极小时采用线性近似或有理化公式避免 `sqrt(D)` 浮点放大误差；`MethodLineLocator.check_legacy_layout()` 同时校验 CCD 间隙、截距偏移、局部分辨率斜率及实际启用谱线像素偏移。
4. **旧版语义无损补全**：`legacy_values.py` 中的 `legacy_payload()` 在读取 `legacy_2_0_2` 快照时，按 `ImportLedger` 证据用 `setdefault` 补齐缺失的曝光区间与标准点强度；`pdt_method_payload()` 仅在脱离副本上执行 `restore_imported_exposure()`，不产生新数据库版本。
5. **打印一致性与失败留痕**：预览 HTML 与导出 PDF 均来自 `MethodDocument._paginate()`；`print_method()` 先将 PDF 与 `render-input.json` 落盘并写入 `rendered` 任务行，调度失败则标记 `failed`（保留文件供排查）且不修改默认打印设置。

## 5. 关键约束与避坑点

- **GB18030 字节限制**：方法名按 GB18030 编码不超过 **20 字节**，元素符号不超过 **4 字节**，并拒绝 Windows 文件名保留字符 `\/:*?<>|`；不要用 `len(str)` 代替字节长度检查。
- **波长与谱线约束**：理论波长范围 `160–800 nm`；实际与理论偏差 `≤ 0.3 nm`；非基线谱线 `±0.01 nm` 内不可重复；单方法谱线总数 `≤ 300`；分析线标准点数 `4–50`，标准点名与折算到 `ug/g` 后的数值不可重复；谱线引用不得自引、引用停用线或成环。
- **参考基线与归档标定**：`reference-baseline` 不可删除或通过谱线接口直接编辑，由方法条件维护；新建/发布草稿不得新引入已归档的色散曲线（`_check_archived_calibrations()`）。
- **多转角显式映射**：`angle_exposures` 超过 1 个转角时，每个转角必须明确配置 `ccd_indices`（当前已选 CCD 子集）和 `dispersion_calibration_id`（同布局已启用标定）；每条启用谱线必须唯一命中一个转角，否则报错 `sample_line_turn_missing` 或 `sample_line_turn_ambiguous`。
- **标准点改名追溯**：`apply_line_input()` 在标准点改名时会按未变的原始/校正强度追溯旧点；若值发生实质变更（经 `UNIT_POWERS` 换算后超出容差），则清空强度并置 `intensity_valid=False`。
- **暂停/恢复入口**：方法页界面已移除暂停/恢复按钮，改为“打开方法”时显式传入 `resume_paused=true` 自动恢复；但后端 `/pause` 与 `/resume` 接口仍保留兼容。
- **打印边距与字体**：`MethodDocument._validate_geometry()` 强制保证可用宽度 `≥ 80 mm`、可用高度 `≥ 100 mm`；PDF 渲染优先加载系统黑体/微软雅黑/Noto CJK，失败时回退至 ReportLab 内置 `STSong-Light`。

## 6. 推荐阅读顺序与修改自检

**推荐阅读链**：`values.py`（`DEFAULT_CONDITIONS` / `validate_method_name`）→ `wavelength.py` → `geometry.py` → `validation.py` → `lines.py` & `line_validation.py` → `line_editing.py` → `service.py`（`save` / `copy` / `sample_plan`）→ `runtime.py` → `method_printing/{document,rendering,service}.py`。

**修改自检清单**：

- [ ] 编辑条件或谱线是否仍通过新增不可变版本表达，未原地篡改历史 `method_versions`？
- [ ] 下游采集/分析/打印是否通过 `MethodSnapshotReader` 绑定确切 `method_version_id`？
- [ ] 若修改影响信号的定义，是否已验证 `invalidate_changed_signals()` 依赖传播正确？
- [ ] `legacy_2_0_2` 与 `modern_v1` 档案以及兼容附节是否在保存和打印中完整保留？
- [ ] HTML 预览与 PDF 导出是否仍共用 `_paginate()` 分页结果且字段一致？
- [ ] 所有写操作是否记录了对应 `audit_events`？

**最小验证命令**（在 `E:\地质局\app` 下执行）：

```powershell
pytest tests/test_methods.py tests/test_spectral_lines.py tests/test_method_printing.py -q
```

← 上一篇：[03 身份与审计](03_身份与审计_auth.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[05 旧方法与配置迁移](05_旧方法与配置迁移_legacy-migration.md) →
