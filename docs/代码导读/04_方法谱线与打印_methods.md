# 方法、谱线与打印模块导读（`methods`）

现状更新：2026-10-17。方法页维护转角及其存储方式，谱线页顶部维护逐线曝光区间；方法页统一“保存”在单事务内校验并生成新有效版本，历史版本保留；界面不再要求单独发布，后台 draft/published 契约兼容。重复摄谱按旧版六项呈现，已隐藏的工作类型、四项额外条件、数值类型/容差等仍保存在兼容载荷，参数打印在末尾兼容附节保留原值。三种分析单位为 `ug/g / mg/g / %`。当前保存与打印规则见 [使用说明](../使用与说明/GeoSpectrum_使用说明.md)，验证见 [当前验收状态](../acceptance-reports/README.md)。

## 1. 模块定位

清单中的 `methods` 实际覆盖三个紧密相关的服务：

- `MethodService`：方法生命周期、条件、版本和当前方法。
- `SpectralLineService`：分析谱线、内标、标准点和排序。
- `MethodPrintService`：方法参数预览、PDF 和打印任务。

对应步骤是 S03–S05。权限为 `methods.read/write`。

## 2. 代码入口

- [`methods/service.py`](../../app/backend/modules/methods/service.py)：方法创建、编辑、统一保存、发布、复制的完整版本事务和兼容入口。
- [`methods/runtime.py`](../../app/backend/modules/methods/runtime.py)：当前方法打开、暂停、删除和状态查询。
- [`methods/validation.py`](../../app/backend/modules/methods/validation.py)：条件校验；[`methods/geometry.py`](../../app/backend/modules/methods/geometry.py)：CCD/波长换算。
- [`methods/repository.py`](../../app/backend/modules/methods/repository.py)：版本查询、序号、选项与事务内审计。
- [`methods/values.py`](../../app/backend/modules/methods/values.py)：名称、默认条件、归一化和稳定序列化；错误在 methods/errors.py。
- [`methods/__init__.py`](../../app/backend/modules/methods/__init__.py)：原服务和消费者使用的显式导出。
- [`modules/spectral_lines.py`](../../app/backend/modules/spectral_lines.py)
- [谱线规则](../../app/backend/modules/methods/lines.py)、[校验](../../app/backend/modules/methods/line_validation.py)和[编辑事务](../../app/backend/modules/methods/line_editing.py)分开维护。已发布方法通过 [MethodSnapshotReader](../../app/backend/modules/methods/snapshots.py) 读取，CCD 布局和色散系数从 [OpticalCatalog](../../app/backend/modules/methods/catalog.py) 读取。
- 前端的 [useMethodLibrary](../../app/frontend/src/pages/methods/useMethodLibrary.ts) 负责列表与选中项。[useMethodDraft](../../app/frontend/src/pages/methods/useMethodDraft.ts) 负责未保存内容和提交状态。
- [`modules/method_printing/service.py`](../../app/backend/modules/method_printing/service.py)
- API：[`api/methods.py`](../../app/backend/api/methods.py) 的 `/api/v1/methods`、`/api/v1/spectral-lines`、`/api/v1/method-print`
- 请求/响应模型：[`schemas/methods.py`](../../app/backend/schemas/methods.py)，包含方法、谱线、方法打印模型。
- 前端：`pages/methods/MethodsPage.tsx、SpectralLinesPanel.tsx、MethodPrintPanel.tsx`（相对于 frontend/src/）。
- 测试：`test_methods.py`、`test_spectral_lines.py`、`test_method_printing.py`

## 3. 方法版本模型

`methods` 保存稳定身份和当前状态；`method_versions` 保存不可变版本载荷。方法状态为 `active/paused/deleted`，版本状态为 `draft/published`。

主要规则：

- 创建方法时建立首个草稿版本。
- 修改条件或谱线时生成新的草稿版本，不覆盖旧版本载荷。
- 发布前必须通过条件与谱线校验。
- 已参与采集或分析的发布版本不得原地修改。
- `method_runtime_state` 只记录当前方法、当前版本和动作状态。
- 删除是软删除；删除当前方法时清空当前引用。

方法名称按 GB18030 字节长度限制为 20 字节，并拒绝 Windows 文件名保留字符。这是旧版兼容口径，不是普通 Unicode 字符数限制。

## 4. 条件校验

`validate_conditions()` 交叉检查：

- CCD 布局和启用的色散校准。
- 波长范围和参考位置。
- 采样、预激发、燃烧、暗场与重复条件。
- 转角列表、存储模式和关键波段。
- 旧版/现代计算档案。

波长到 CCD 点位的换算依赖布局几何和色散系数。参考线落在 CCD 边缘漂移保护区时会被判为不可安全检测。

## 5. 谱线载荷

谱线不是独立数据库表，而是保存在方法版本 `payload_json` 中。`SpectralLineService` 每次变更都读取当前载荷、规范化谱线集合、写入新草稿版本并审计。

支持的线型包括：

- `baseline`
- `analysis`
- `internal_standard`
- `positioning`

固定参考基线 ID 为 `reference-baseline`。分析线可配置实际波长、扫描宽度、峰值模式、拟合方式、坐标方式、单位、超限参数、标准点和内标引用。

关键约束：谱线 ID 唯一、波长不能在容差内重复、引用不能成环、分析线数量不超过 300、标准点数量与值域合法。

## 6. 当前方法流程

```text
方法编辑 → save（同事务 update + 校验 + publish）
  → open → 打开为当前方法
  → 历史 pause/resume API 保留兼容，方法页不展示按钮
  → acquisition/analysis 引用确切 method_version_id
```

前端导航是否可用依赖 `current()` 返回的状态，但真正创建采集或分析任务时仍会在后端再次校验。

## 7. 预览与打印

`MethodPrintService` 先用 `_snapshot()` 固定方法版本，再把条件和谱线转换为统一文档行，执行分页。HTML 预览和 PDF 渲染使用同一个分页模型。

打印有两种目标：

- 内置 `geospectrum-pdf` 虚拟打印机：把 PDF 保存到受控输出目录，适合自动验收。
- Windows 系统打印机：渲染临时 PDF 后调度系统打印。

每次打印创建 `method_print_jobs`，保存输入、页数、字段数、PDF 路径、状态和失败信息。失败不修改默认打印设置。

## 8. 数据表

- `methods`
- `method_versions`
- `method_runtime_state`
- `ccd_layouts`
- `dispersion_calibrations`
- `method_print_settings`
- `method_print_jobs`
- `audit_events`

## 9. 推荐阅读顺序

`DEFAULT_CONDITIONS` → `validate_method_name()` → `validate_conditions()` → `create/update/publish/open` → `canonical_lines()` → `SpectralLineService._commit()` → `MethodPrintService._snapshot()` → `_paginate()` → `render_pdf()` → `print_method()`。

## 10. 修改检查

- 是否仍通过新版本表达编辑。
- 条件、谱线、预览和采集引用是否是同一版本。
- `legacy_2_0_2` 与 `modern_v1` 是否明确保留。
- PDF 与 HTML 的字段和分页是否一致。
- 写操作是否记录审计。
- 运行三组方法相关测试和受影响的采集/分析测试。

## 实现分工

谱线的 create/update/delete/reorder 继续在一个外层写事务中执行。`MethodService.bind_line_editor(db)` 返回 [MethodLineEditor](../../app/backend/modules/methods/line_editing.py)：load 提供普通草稿数据，save 统一创建方法版本、更新时间、写入谱线审计并装配方法返回值。谱线服务保留操作规则和先行校验，不再自行更新方法表或调用版本写入私有入口。

方法条件由 `pages/methods/MethodIdentity.tsx`、`MethodGeometry.tsx`、`MethodExcitation.tsx`、`MethodAngles.tsx`、`MethodQuality.tsx` 呈现，`MethodsPage` 持有唯一条件草稿、方法选择、保存和错误状态。`MethodAngles` 将转角和存储方式放在同一行，统一保存方法；原高级存储组件已移除。界面保存时仍沿用 `angle_exposures` 兼容结构，但在提交前将各项 `start_frame/end_frame` 设为1至总帧数，避免隐藏的旧自定义范围继续裁剪新配置；统一保存通过 `/methods/{id}/save` 在一个事务内完成 update、校验及 publish；`expected_latest_version` 阻止覆盖并发的新版本，失败全部回滚。旧 PATCH/publish 保持兼容，不改写历史快照。谱线页没有采集存储表，`SpectralLineEditor` 顶部独立展示“谱线曝光区间”；`SpectralLinesPanel` 保留谱线草稿、创建/保存请求身份与选中项，列表在 `SpectralLineList.tsx`，纯草稿转换及选项在 `spectralLineDraft.tsx`。

方法快照由 `methods/snapshots.py`提供；`method_printing/service.py`控制预览与打印任务，`document.py`组织分页，`rendering.py`输出HTML/PDF，公共打印调度在 `backend/printing/`。`exposure_interval()`向即时测量、分析及重算提供有效区间，旧发布版本按其载荷解释。

## 2026-10-17 方法操作简化

方法页使用新建、打开方法、保存、另存为、删除和打印；移除暂停/恢复按钮。`POST /methods/{id}/save` 复用同事务 update/publish 实现，沿用原 method.update/method.publish 审计，不新增数据库迁移。保存当前方法更新运行引用，保存其他方法不切换当前方法。旧 open 默认仍拒绝停用状态；方法页显式带 `resume_paused=true`，在原打开事务中恢复并审计，历史版本不变。谱线独立确认后仍需点击方法顶部“保存”使整体配置生效。
