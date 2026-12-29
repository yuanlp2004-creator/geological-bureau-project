# 分析与标准曲线模块导读（`analysis`）

> **TL;DR**：`analysis` 是定量计算、重复样质控与标准曲线工作的核心模块，负责把采集波段转为谱线强度、执行慢进检查点干预、生成版本化 QC/曲线/最终合并快照，并向后处理与报告提供不可变依据；**不负责**硬件采集控制、方法定义编辑或正式报告排版导出。

## 速查卡片

| 维度 | 内容 |
| --- | --- |
| **清单键** | `analysis`（版本 `0.2.0`，路由 `/analysis`，API 前缀 `/api/v1`；见 [`manifest.py`](../../app/backend/modules/manifest.py)） |
| **对应步骤** | 选样/导入旧谱 → 校参考线(`F5`)/校正谱线(`F6`) → 开始/慢进测量(`F9`) → 重复质控(QC) → 标准曲线拟合/参考漂移校正/发布 → 结果合并与打印 |
| **后端入口** | [`api/analysis.py`](../../app/backend/api/analysis.py) → [`analysis/service.py`](../../app/backend/modules/analysis/service.py)（组合 `QualityService`、`CurveService`、`CurvePrintingService`、`AnalysisRepository`） |
| **前端入口** | [`AnalysisPage.tsx`](../../app/frontend/src/pages/analysis/AnalysisPage.tsx)（主控）、[`AnalysisDesk.tsx`](../../app/frontend/src/pages/analysis/AnalysisDesk.tsx)（工作台与慢进干预）、[`StandardCurveWorkspace.tsx`](../../app/frontend/src/pages/analysis/StandardCurveWorkspace.tsx)（曲线工作区） |
| **核心数据表** | `analysis_runs`、`analysis_run_samples`、`analysis_line_results`、`analysis_checkpoints`、`analysis_interventions`、`analysis_messages`、`analysis_qc_decisions`、`analysis_qc_snapshots`、`analysis_curve_adjustment_sets`、`analysis_curve_snapshots`、`analysis_active_curves`、`analysis_curve_results`、`analysis_control_adaptations`、`analysis_curve_actions`、`analysis_result_merges`、`analysis_curve_print_jobs` |
| **核心验证测试** | [`test_s16_analysis.py`](../../app/tests/test_s16_analysis.py)、[`test_s17_quality_curves.py`](../../app/tests/test_s17_quality_curves.py) |

## 1. 模块定位与边界

`analysis` 是业务规则最密集的模块，同时保留两套计算档案：
- **`legacy_2_0_2`（旧版兼容）**：复现 SpecDirect 单精度 `float32` 量化、对数平滑、低端线性外推与上限封顶分支（`legacy_curves.py`）。
- **`modern_v1`（新版定量，支持峰面积）**：使用归一化多项式/样条求解与现代范围判定。

阅读时请把模块划分为五层，避免把一次页面操作误认为一次原地数据库更新：
1. **原始强度分析**：锁定方法版本、样品与谱带哈希，逐样逐线计算峰位、背景、内标比值与定量信号；支持慢进检查点与人工干预。
2. **质量判定（QC）**：按样品/组位和谱线聚合重复测量，计算统计与超限预警；每次接受/剔除/恢复都会写入新的不可变 `analysis_qc_snapshots`。
3. **曲线工作区**：维护可编辑的标准点启用状态、强度微调、拟合模式和坐标类型，并支持管理样倍率适配与本批参考样漂移校正。
4. **发布曲线**：仅允许发布基于最新有效 QC 且来源档案一致的不可变 `analysis_curve_snapshots`，更新 `analysis_active_curves` 指针。
5. **最终结果与对外输出**：`merge_results()` 固化最终元素结果快照（`analysis_result_merges`），供报告模块与后处理模块消费；另提供无副作用的即时测量与单谱浓度预览。

**明确不负责**：
- 不直接驱动串口/CCD 采集（依赖 `acquisition` 与 `devices`）。
- 不直接修改已发布方法（校线结果仅通过 `methods.save_calibrated_positions()` 写入新方法草稿）。
- 不负责正式报告模板渲染与批量矩阵重算（由 `reports`、`postprocessing` 读取本模块的不可变快照完成）。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| **契约与 API** | [`manifest.py`](../../app/backend/modules/manifest.py) | 定义 `ANALYSIS_MANIFEST`、权限、审计动作与诊断表（`analysis_runs` 等） |
| **契约与 API** | [`api/analysis.py`](../../app/backend/api/analysis.py) | `/api/v1/analyses/*` HTTP 路由、样号文件读写、校线/谱图/点位明细/曲线预览与 PDF 打印入口 |
| **公共出口** | [`analysis/__init__.py`](../../app/backend/modules/analysis/__init__.py) | 导出 `AnalysisService`、`AnalysisError`、`method_curve_options` 与核心纯算法 |
| **运行主服务** | [`analysis/service.py`](../../app/backend/modules/analysis/service.py) | `create_run`、`start`、`step`、`intervene`、`cancel` 及委托质控/曲线/打印/预览/旧谱导入 |
| **仓储与组装** | [`analysis/repository.py`](../../app/backend/modules/analysis/repository.py) | 共享读查询、`_context`、`_current_qc`、`_current_line_qc_ids`、`_curve_workspace` 与 `_run_dict` 结果装配 |
| **业务规则** | [`analysis/rules.py`](../../app/backend/modules/analysis/rules.py) | `_operational_lines`、`_legacy_interval_lines`、`_analysis_lines`、`_base_curve_points`、`method_baseline` 与无效测量标记 |
| **质控事务** | [`analysis/quality.py`](../../app/backend/modules/analysis/quality.py) | `QualityService`：重复分组、ID/RSD 预警、`build_quality()`、`decide_quality()` 生成新 QC 快照 |
| **曲线与合并** | [`analysis/curves.py`](../../app/backend/modules/analysis/curves.py) | `CurveService`：`curve_action`、`fit_standard_curve`、`publish_standard_curve`、`merge_results`、`curve_evaluators`、`recalculation_curve` |
| **曲线数学** | [`analysis/curve_math.py`](../../app/backend/modules/analysis/curve_math.py) | `_float32`、`polynomial_basis`、`evaluate_fit`（无 I/O 基础数值原语） |
| **旧版曲线** | [`analysis/legacy_curves.py`](../../app/backend/modules/analysis/legacy_curves.py) | SpecDirect 兼容拟合与求值、`fit_legacy_curve`、`evaluate_legacy_standard`、`legacy_result`、`merge_legacy_lines` |
| **档案来源校验** | [`analysis/curve_sources.py`](../../app/backend/modules/analysis/curve_sources.py) | `CurveSources`：校验异档历史曲线是否可追溯至同版本同档案实测强度，防止跨档案混用 |
| **参考漂移校正** | [`analysis/reference_correction.py`](../../app/backend/modules/analysis/reference_correction.py) | 基于本批实测参考样估算线性/对数漂移（`corrected_points`），并用重拟合结果复核（`verify_correction`） |
| **管理样适配** | [`analysis/control_adaptation.py`](../../app/backend/modules/analysis/control_adaptation.py) | 单管理样倍率适配（`adapt_control`）、曲线单调性与转折点检查（`_turning_points`）、回算核验（`verify_control`） |
| **每日校线与时序** | [`analysis/daily_operations.py`](../../app/backend/modules/analysis/daily_operations.py) | `F5/F6` 校线预览、启动回执核验（`measurement_calibration`）、完成态校线草稿与全时归一化 CSV 导出 |
| **谱图与观察** | [`analysis/spectrum.py`](../../app/backend/modules/analysis/spectrum.py) | 先核验锁定谱带 SHA-256，再按观察曝光区间计算展示谱图与 legacy 参考偏移投影 |
| **旧谱导入** | [`analysis/legacy_import.py`](../../app/backend/modules/analysis/legacy_import.py) | 校验 CDT/CMT 布局、重复组连续性（≤10 次）、帧数与 `S0→S1` 命名，单事务导入并审计 |
| **即时与预览** | [`analysis/measurement.py`](../../app/backend/modules/analysis/measurement.py) | 摄谱过程中的只读即时强度/浓度计算（仅复用已发布曲线，不写正式分析表） |
| **即时与预览** | [`analysis/concentration_preview.py`](../../app/backend/modules/analysis/concentration_preview.py) | 单谱记录只读浓度估算（优先已发布曲线，否则回退方法内有效标准点） |
| **测量日志** | [`analysis/measurement_log.py`](../../app/backend/modules/analysis/measurement_log.py) | 样品分析按曝光区间复核基线强度、基线和定位峰位置。校线未就绪时可预览，正式测量后可回看。保留 `legacy_2_0_2` 参考线偏移 > 3 点的飞样复核 |
| **强度输出** | [`analysis/intensity_output.py`](../../app/backend/modules/analysis/intensity_output.py) | 生成峰值/背景宽表，导出 Excel/PDF/JSON/TXT，并支持保存校正波长草稿 |
| **报告输入契约** | [`analysis/report_inputs.py`](../../app/backend/modules/analysis/report_inputs.py) | `AnalysisReportReader`：在调用方连接内只读提供已完成运行、最新合并结果及曲线 QC 有效性 |
| **前端主控** | [`AnalysisPage.tsx`](../../app/frontend/src/pages/analysis/AnalysisPage.tsx) | 统一管理当前运行、视图切换、批次加载、曲线动作、发布/合并与对话框编排 |
| **前端工作台** | [`AnalysisDesk.tsx`](../../app/frontend/src/pages/analysis/AnalysisDesk.tsx) | 谱图观察、`F5/F6` 校线、`F9` 开始/继续、慢进检查点拖动/键盘微调与样品列表 |
| **前端曲线区** | [`StandardCurveWorkspace.tsx`](../../app/frontend/src/pages/analysis/StandardCurveWorkspace.tsx) | 标准列表、标尺 `1/5` 微调、拟合方式切换、曲线图与残差视图 |
| **前端参考预览** | [`CurveReferencePreview.tsx`](../../app/frontend/src/pages/analysis/CurveReferencePreview.tsx) | 曲线区“数据预览”页签：勾选本批实测样并填写标准值，执行一键漂移校正 |
| **前端样号标签** | [`analysisSampleNames.ts`](../../app/frontend/src/pages/analysis/analysisSampleNames.ts) | `analysisSampleLabel` / `groupSampleLabel`：仅读取本批冻结快照中的样号标签，防止跨批串组 |

> 注：早期用于慢进干预的 `AnalysisIntervention.tsx` **已删除**；当前慢进检查点的可视化拖动、微调与继续操作统一内聚在 [`AnalysisDesk.tsx`](../../app/frontend/src/pages/analysis/AnalysisDesk.tsx) 中，配合 `AnalysisPage.tsx` 与 `useAnalysisRunActions` 驱动 `step` / `intervene` API。其余底层支撑文件（如 `algorithms.py`、`candidate.py`、`inputs.py`、`printing.py`、`curve_range.py`、`errors.py`、`serialization.py`）位于同一目录 `app/backend/modules/analysis/`。

## 3. 核心对象与数据表

- **运行与输入锁**：`analysis_runs`（固化 `method_version_id`、`calculation_profile`、`input_snapshot_json`、`input_sha256`、`measurement_calibration_json`、`result_sha256`）和 `analysis_run_samples`（按 `position` 固定样品顺序及单样 `result_matrix_json`）。
- **逐谱线测量与慢进干预**：`analysis_line_results`（保存峰位、背景、净信号、高斯参数、定量信号与 `intermediates_json`）、`analysis_checkpoints`（`pending`/`accepted`/`discarded`/`cancelled` 及 `deadline_at`）、`analysis_interventions`（记录人工前后位置与理由）、`analysis_messages`（过程日志、光谱提示与飞样预警。关闭普通日志仍记录光谱提示，提示不参与定量或校线签名）。
- **重复质控快照**：`analysis_qc_decisions`（组级 `accept` 或重复级 `exclude`/`restore` 决定）与 `analysis_qc_snapshots`（不可变序列快照，含各组统计、预警与 `publishable` 标记）。
- **曲线工作区与不可变快照**：
  - `analysis_curve_adjustment_sets`：可演进的工作区状态（拟合模式、坐标、点启用与修正强度）。
  - `analysis_curve_snapshots`：不可变拟合快照（含 `fit_json`、`diagnostics_json`、`chart_json`、`result_sha256`），记录 `source_snapshot_id` 与参考记忆。
  - `analysis_control_adaptations`、`analysis_curve_actions`：管理样倍率适配证据与工作区动作审计。
  - `analysis_active_curves`：`(run_id, line_id) -> curve_snapshot_id` 的发布指针。
  - `analysis_curve_results`：发布曲线时固化的各组反算结果（区分 `is_standard`）。
- **最终结果与输出**：`analysis_result_merges`（固化同元素选线合并后的试样结果与所引用曲线快照 ID）与 `analysis_curve_print_jobs`（曲线 PDF 打印留痕）。

## 4. 主流程与关键机制

```text
[采集样品 / 旧谱 CDT·CMT]
          │
          ▼
   create_run()  ──► 锁定方法版本、谱带哈希、样号与 calculation_profile (draft)
          │
          ▼
   F5 参考线 / F6 谱线校正  ──► 生成 measurement_calibration 回执
          │
          ▼
     start() ──► step() 逐样逐线计算候选 (running)
                   │
                   ├─ (slow_mode / monitor) ─► 写入 analysis_checkpoints (paused)
                   │                              ├─ 未超时且继续 ─► 提交自动候选
                   │                              ├─ intervene(accept/discard) ─► 审计后推进
                   │                              └─ 超时 ─► _expire_checkpoint() (failed)
                   └─ 全部样品完成 ─► 固化 result_sha256 (completed)
          │
          ▼
   build_quality() / decide_quality() ──► 不可变 analysis_qc_snapshots
          │
          ▼
   曲线工作区 (curve_action) ──► 手调/启停 / adapt_control / auto_correct / restore_method
          │
          ▼
   fit_standard_curve() ──► 不可变 analysis_curve_snapshots
          │
          ▼
   publish_standard_curve() ──► 更新 analysis_active_curves + 写入 analysis_curve_results
          │
          ▼
   merge_results() ──► 不可变 analysis_result_merges ──► 供 reports / postprocessing 使用
```

1. **创建与校线准入**：`create_run()` 通过 `BEGIN IMMEDIATE` 事务锁定输入快照与 `input_sha256`。`api/analysis.py` 调用 `start(..., require_calibration=True)` 时，必须携带 `F5` 参考线与 `F6` 谱线的稳定校线回执；若存在跨线冲突或 `>0.3 nm` 偏差会被拦截。
2. **推进与慢进检查点**：`step()` 串行化检查待处理检查点。在 `slow_mode` 或 `monitor` 模式下会插入 `pending` 检查点并暂停运行；超时由 `_expire_checkpoint()` 在事务内直接标记 `failed` 并返回（不抛异常以免回滚状态更新）。`intervene()` 必须针对当前检查点且接受人工位置时必填理由。
3. **重复质控与动态复核**：`QualityService` 按组和谱线计算统计及 ID/RSD/缺峰/内标无效预警。`AnalysisRepository._current_qc()` 会在读取时按决定记录重新校验 `warning_accepted` 状态；某条谱线的 QC 未变动时，其他谱线的决定不会使其已拟合曲线过期（`_current_line_qc_ids()`）。
4. **标准点来源与档案隔离**：`CurveSources` 确保异档历史曲线不能仅凭运行标签被复用——必须沿 `source_snapshot_id` 链验证强度来自同版本、同 `calculation_profile` 的可发布实测快照。新工作区会在点上标记 `intensity_profile`，防止后续手调或校正丢失来源。
5. **参考样漂移校正与管理样适配**：
   - `auto_correct`（[`reference_correction.py`](../../app/backend/modules/analysis/reference_correction.py)）：从本批有效参考样反解理论信号并估算线性/对数漂移（`reference_signal_affine_v1`），仅移动原标准点强度轴；重拟合后由 `verify_correction()` 复核误差确实下降且方向未反转，否则拒绝保存。
   - `adapt_control`（[`control_adaptation.py`](../../app/backend/modules/analysis/control_adaptation.py)）：使用单个管理样在单调曲线内反算倍率（`control_signal_scale_v2`），写入 `analysis_control_adaptations` 并核验回算精度。
6. **发布、合并与重算**：`publish_standard_curve()` 要求曲线 `publishable=1`、QC 未过期且通过 `CurveSources.accepts()`；`merge_results()` 要求全部启用分析线均已发布且未过期，`legacy_2_0_2` 走 `merge_legacy_lines()`，`modern_v1` 走 `merge_modern_lines()`。对后处理重算，正整数快照 ID 指向 `analysis_curve_snapshots`，负 ID（步长 `_METHOD_STRIDE=1024`）仅用于旧版方法内建标准点。

## 5. 关键约束与避坑点

- **不要原地修改历史快照**：QC、曲线拟合、合并结果全部是追加式不可变快照；任何决策变更都必须生成新快照并推进版本指针，以免破坏已发布曲线或已生成报告的证据链。
- **区分两套计算档案**：`legacy_2_0_2` 的 `float32` 量化、对数平滑、低端外推和上限封顶不能与 `modern_v1` 混用；反算参考样/管理样时（`verify_correction`、`verify_control`、`signal_for_value`）必须使用未封顶值 `evaluate_legacy_standard()` 检查，避免封顶制造“误差下降”假象。
- **曲线区旧组件已移除**：`AnalysisIntervention.tsx` 已删除，切勿在文档或新代码中引用；慢进干预统一走 `AnalysisDesk.tsx`，本批参考样校正走 `CurveReferencePreview.tsx`，样号显示必须走 `analysisSampleNames.ts`（只读本批冻结快照，不读采集端后来改过的名称）。
- **观察不回写结果**：`analysis_spectrum()`、`concentration_preview()` 与 `measurement_results()` 均为只读视图/观察计算；修改观察曝光区间或临时预览不会改写 `analysis_line_results`。
- **事务内失败状态不能靠抛异常保存**：如 `_expire_checkpoint()` 注释所示，超时将运行置为 `failed` 后必须正常返回以提交事务，否则 `pending` 检查点会永久卡死。
- **多谱线同名标样冲突**：当同一批存在多组同名标样时，`_base_curve_points()` 与 `check_standard_sources()` 会拒绝模糊匹配（`analysis_standard_number_duplicate`），必须明确归组或重新选择来源。
- **报告准入边界**：仅完成原始强度分析还不能生成正式报告，必须完成 QC、全部分析线曲线发布并执行 `merge_results()`。

## 6. 推荐阅读顺序与修改自检

**推荐阅读链**：
1. 数值原语与规则：[`curve_math.py`](../../app/backend/modules/analysis/curve_math.py) → [`legacy_curves.py`](../../app/backend/modules/analysis/legacy_curves.py) → [`rules.py`](../../app/backend/modules/analysis/rules.py)
2. 运行与校线：[`service.py`](../../app/backend/modules/analysis/service.py) → [`daily_operations.py`](../../app/backend/modules/analysis/daily_operations.py) → [`spectrum.py`](../../app/backend/modules/analysis/spectrum.py)
3. 质控与曲线事务：[`quality.py`](../../app/backend/modules/analysis/quality.py) → [`repository.py`](../../app/backend/modules/analysis/repository.py) → [`curve_sources.py`](../../app/backend/modules/analysis/curve_sources.py) → [`curves.py`](../../app/backend/modules/analysis/curves.py)
4. 漂移校正与适配：[`reference_correction.py`](../../app/backend/modules/analysis/reference_correction.py) → [`control_adaptation.py`](../../app/backend/modules/analysis/control_adaptation.py)
5. 对外只读与前端：[`report_inputs.py`](../../app/backend/modules/analysis/report_inputs.py) → [`AnalysisPage.tsx`](../../app/frontend/src/pages/analysis/AnalysisPage.tsx) → [`AnalysisDesk.tsx`](../../app/frontend/src/pages/analysis/AnalysisDesk.tsx) → [`StandardCurveWorkspace.tsx`](../../app/frontend/src/pages/analysis/StandardCurveWorkspace.tsx) → [`CurveReferencePreview.tsx`](../../app/frontend/src/pages/analysis/CurveReferencePreview.tsx)

**修改自检清单**：
- [ ] `create_run()` / `start()` 是否继续锁定方法、谱带哈希、样号与校线回执。
- [ ] `legacy_2_0_2` 与 `modern_v1` 是否严格分流，未发生跨档案曲线复用（检查 `CurveSources`）。
- [ ] 慢进检查点超时、接受、丢弃是否都写入审计且不损坏结果哈希。
- [ ] QC 决定变更后是否生成新快照，且仅使受影响谱线的旧曲线过期。
- [ ] `auto_correct` 与 `adapt_control` 是否经过单调性检查与未封顶重拟合复核。
- [ ] 预览、PDF 打印、后处理重算和报告是否均读取不可变快照而非可变工作区。
- [ ] 前端样号展示是否仍通过 `analysisSampleNames.ts` 读取冻结快照。

**最小验证命令**（在项目根目录执行）：
```powershell
pytest app/tests/test_s16_analysis.py app/tests/test_s17_quality_curves.py
```

---
← 上一篇：[14 汞灯校准](14_汞灯校准_mercury-calibration.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[16 后处理](16_后处理_postprocessing.md) →
