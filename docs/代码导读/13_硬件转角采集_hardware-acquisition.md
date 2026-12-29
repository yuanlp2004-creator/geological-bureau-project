# 硬件转角采集（历史记录与样品转存）导读（`hardware-acquisition`）

> 本页对应已转入**历史只读兼容**状态的硬件转角记录查询，以及将已确认历史转角结果安全转存为正式分析样品的能力；它与现行 `acquisition` 模块配对（共用 `ACQUISITION_MANIFEST`），**不承担**当前实时逐角摄谱、采集故障处置、有限重采或人工接管（这些现行能力统一由 [12 样品采集](12_样品采集_acquisition.md) 中的 `AcquisitionService` + `turns.py` + `monitoring.py` 提供）。历史转角记录保留既有监测结果。新任务的光谱提示见 [15 分析与标准曲线](15_分析与标准曲线_analysis.md)。

| 清单键 | 对应步骤 | 后端入口 | 前端入口 | 核心数据表 | 核心验证测试 |
| --- | --- | --- | --- | --- | --- |
| `acquisition`（配对历史子边界，权限 `hardware-acquisition.read/execute`） | 历史硬件转角记录查询与已确认结果转存（无独立现行导航页） | [`api/hardware_acquisition.py`](../../app/backend/api/hardware_acquisition.py)<br>[`modules/acquisition/legacy_hardware.py`](../../app/backend/modules/acquisition/legacy_hardware.py) | 无独立控制页（现行逐角采集在 [`AcquisitionWorkspace.tsx`](../../app/frontend/src/pages/acquisition/AcquisitionWorkspace.tsx)） | `hardware_tasks`、`hardware_plan_steps`、`hardware_frames`、`hardware_exposure_frames`、`hardware_exposure_results`、`hardware_traces`、`hardware_decisions`、`hardware_messages` | [`test_legacy_read_parity.py`](../../app/tests/test_legacy_read_parity.py)<br>[`test_legacy_d05_contract.py`](../../app/tests/test_legacy_d05_contract.py) |

---

## 1. 模块定位与边界

- **历史记录定位**：早期的独立硬件转角采集流程（见 [S14 验收报告](../acceptance-reports/S14/验收报告.md)）已收口为**只读兼容接口 + 一次性转存通道**，并归入 [`ACQUISITION_MANIFEST`](../../app/backend/modules/manifest.py)（清单键 `acquisition`）管理，不再注册独立模块清单或前端实时控制入口。
- **与 `acquisition` 的配对关系**：
  - `ACQUISITION_MANIFEST.diagnostic_tables` 同时包含 `acquisition_*` 与 `hardware_tasks`、`hardware_plan_steps`、`hardware_frames`。
  - `ACQUISITION_MANIFEST.permissions` 声明 `hardware-acquisition.read` 与 `hardware-acquisition.execute`；`audit_actions` 包含 `hardware.sample.save`。
  - 转存产生的正式样品落入 `acquisition_tasks` / `acquisition_samples` / `acquisition_sample_bands` / `acquisition_frames`，并在 `simulator_json` 中标记 `source_kind = 'confirmed_hardware_turn'`；下游分析通过 [`modules/acquisition/turns.py`](../../app/backend/modules/acquisition/turns.py) 的 `_read_plan()` 回读其已确认角度与方法快照。
- **边界约束**：
  - **负责**：查询历史任务/计划/帧/通信轨迹/决策证据、校验并幂等转存已确认多转角结果为正式分析样品。
  - **不负责**：新建历史硬件任务（独立创建返回 `405`）、执行/暂停/停止历史控制路径（返回 `404`）、任何现行实时采集或硬件连接操作。

---

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 清单契约 | [`modules/manifest.py`](../../app/backend/modules/manifest.py) | 在 `ACQUISITION_MANIFEST` 中声明 `hardware-acquisition.read/execute`、`hardware.sample.save` 及 `hardware_*` 诊断表 |
| API 路由 | [`api/hardware_acquisition.py`](../../app/backend/api/hardware_acquisition.py) | `/api/v1/hardware-acquisitions/*`：6 个只读 `GET` 接口与 1 个转存 `POST` 接口 |
| 请求模型 | [`schemas/hardware_acquisition.py`](../../app/backend/schemas/hardware_acquisition.py) | `HardwareAnalysisSample`：`sample_name`（1–20 字符）、`sample_kind`（`test`/`standard`）、`name_length`（`12`/`20`） |
| 历史服务 | [`modules/acquisition/legacy_hardware.py`](../../app/backend/modules/acquisition/legacy_hardware.py) | `LegacyHardwareService`：历史表读取、哈希校验、手动曝光帧合并及 `save_analysis_sample()` |
| 事务导入 | [`modules/acquisition_import.py`](../../app/backend/modules/acquisition_import.py)<br>[`modules/acquisition/confirmed_import.py`](../../app/backend/modules/acquisition/confirmed_import.py) | `AcquisitionRecordImporter.bind(db).confirmed_source()` / `import_confirmed()`，在调用方事务内幂等落库 |
| 下游回读 | [`modules/acquisition/turns.py`](../../app/backend/modules/acquisition/turns.py) | `_read_plan()` 与 `line_location()`：校验并回读 `confirmed_hardware_turn` 样品的转角与方法关联 |
| 恢复演练 | [`tests/test_legacy_read_parity.py`](../../app/tests/test_legacy_read_parity.py) | 历史 v1 数据迁移、只读兼容、转存与恢复验证 |
| 契约测试 | [`tests/test_legacy_d05_contract.py`](../../app/tests/test_legacy_d05_contract.py) | 已确认转角 → 正式谱图 → 曲线 → 报告端到端契约测试 |

### 兼容 API 清单

- `GET /api/v1/hardware-acquisitions/options`（`hardware-acquisition.read`）：查询历史参数选项（状态、策略、设备档案、CCD 布局与已发布方法转角）。
- `GET /api/v1/hardware-acquisitions/tasks`（`hardware-acquisition.read`）：查询历史任务列表（默认 `limit=50`，上限 `200`）。
- `GET /api/v1/hardware-acquisitions/tasks/{task_id}`（`hardware-acquisition.read`）：查询任务详情、步骤、追踪、决策、帧摘要及曝光结果（支持 `include_points=true`）。
- `GET /api/v1/hardware-acquisitions/tasks/{task_id}/frames`（`hardware-acquisition.read`）：按可选 `step_id` 查询帧（支持 `include_points=true`；`execution_mode='manual'` 时合并最新有效曝光帧与损坏帧）。
- `GET /api/v1/hardware-acquisitions/tasks/{task_id}/traces`（`hardware-acquisition.read`）：按 `sequence_no` 查询通信轨迹（自动剔除 `raw_payload`）。
- `GET /api/v1/hardware-acquisitions/tasks/{task_id}/decisions`（`hardware-acquisition.read`）：按 `id` 查询异常决策记录。
- `POST /api/v1/hardware-acquisitions/tasks/{task_id}/analysis-sample`（**同时需要** `hardware-acquisition.execute` 与 `acquisition.write`）：将已确认结果转存为正式分析样品。

---

## 3. 核心对象与数据表

### 历史只读表（`hardware_*`）
- `hardware_tasks`：历史转角任务主表，含 `status`、`execution_mode`、`plan_json`、`ccd_indices_json`、`method_id`/`method_version`、`result_sha256`。
- `hardware_plan_steps`：不可变转角步骤与确认状态（`confirmed`、`last_attempt`）。
- `hardware_frames`：步骤原始 CCD 帧及基线/峰位/损坏/确认字段。
- `hardware_exposure_frames`：单帧级曝光原始帧（`uint16` BLOB 与 `points_sha256`）。
- `hardware_exposure_results`：步骤/尝试/CCD 维度的区间均值（`float32` BLOB）及可选全时帧 BLOB 与哈希。
- `hardware_traces`、`hardware_decisions`、`hardware_messages`：通信追踪、异常判定与任务消息日志。

### 转存落库目标（`acquisition` 域）
- 通过 `ConfirmedSpectrum` + `AcquisitionRecordImporter.import_confirmed()` 写入 `acquisition_tasks`、`acquisition_samples`、`acquisition_sample_bands`（及全时帧时的 `acquisition_frames`）。
- 来源标识固定为 `hardware-task:{task_id}`，防止重复导入；`mean_blob` 按字节原样保留而不重新计算。
- 与 `v37_saved_capture_positions` / `v38_capture_sample_numbers` 的关系：历史转存样品进入 `acquisition_samples` 后，遵循同一套采集边界表约束；转存本身不创建校正点位或历史样号覆盖记录。

---

## 4. 主流程与关键机制

```text
历史 hardware_tasks / hardware_exposure_*（只读保留）
  │
  ├── GET /api/v1/hardware-acquisitions/...（hardware-acquisition.read）
  │      └─ LegacyHardwareService 读取摘要；include_points=true 时校验 SHA-256 并解包
  │
  └── POST /api/v1/hardware-acquisitions/tasks/{task_id}/analysis-sample
         （hardware-acquisition.execute + acquisition.write）
         1. control_scope(task_id) + BEGIN IMMEDIATE 写事务
         2. 校验 task.status == 'completed' 且 completed_steps == total_steps
         3. 校验绑定方法为 published，且布局与 method.content_sha256 一致
         4. 幂等检查 source_id = "hardware-task:{task_id}"
            ├─ 已存在且 source_sha256 一致 ──▶ 返回 already_saved=true
            └─ 已存在但哈希不一致         ──▶ 409 hardware_sample_source_changed
         5. 逐 CCD 校验已确认曝光结果、无重复 CCD、原始帧连续且哈希一致
         6. 校验所选 CCD 完整覆盖方法全部启用谱线及逐线曝光区间
         7. import_confirmed() 写入 acquisition_* 表（保留原始 mean_blob 字节）
         8. 同事务写入 audit_events (action='hardware.sample.save', target_type='hardware')
```

1. **只读按需解包**：`get_task()` 与 `frames()` 默认只返回帧摘要与哈希，避免轮询反复传输全部点值；显式传入 `include_points=true` 时才验证 `points_sha256` 并解包 `<{N}H` / `<{N}f`。
2. **手动模式帧合并**：当 `execution_mode == 'manual'` 时，`_manual_frames()` 取每个 `(step_id, attempt, ccd_index)` 的最新原始帧（返回负 `id` 区分于 `hardware_frames`）并与损坏帧合并展示。
3. **转存与分析回读闭环**：转存完成后，`simulator_json` 记录 `source_kind='confirmed_hardware_turn'`、`method_content_sha256` 及每个 CCD 的 `confirmed_exposures` 证据链；后续分析读取时，`turns._read_plan()` 会重新核对这些哈希与方法计划，保证历史结果可追溯、不可篡改。

---

## 5. 关键约束与避坑点

- **禁止恢复历史执行路由**：历史控制路径已移除（新建返回 `405`、旧控制路径返回 `404`），不要在 `api/hardware_acquisition.py` 重新挂载采集控制逻辑；现行多转角采集全部走 `api/acquisition.py`。
- **转存需要双权限**：`POST .../analysis-sample` 同时依赖 `hardware-acquisition.execute` 和 `acquisition.write`，少任意一项都会被拒绝。
- **同事务原子提交**：`save_analysis_sample()` 在 `BEGIN IMMEDIATE` 事务内完成来源校验、`import_confirmed()` 和 `hardware.sample.save` 审计写入；任何校验失败都会整体回滚，不会留下半成品样品。
- **同一 CCD 不可混合多角结果**：若同一个 `ccd_index` 存在多个已确认转角结果，转存直接抛出 `hardware_sample_duplicate_ccd`。
- **原样保留均值字节**：`ConfirmedSpectrum` 不重算 `mean_blob`，必须确保 `hardware_exposure_results` 中的 `mean_sha256` 与 `hardware_exposure_frames` 的 `points_sha256` 均通过校验。
- **哈希变更拒绝幂等复用**：如果同一 `hardware-task:{task_id}` 已转存但 `task.result_sha256` 发生变化，返回 `409 hardware_sample_source_changed`。

---

## 6. 推荐阅读顺序与修改自检

**推荐阅读顺序**：
1. [`api/hardware_acquisition.py`](../../app/backend/api/hardware_acquisition.py) 与 [`schemas/hardware_acquisition.py`](../../app/backend/schemas/hardware_acquisition.py)（路由与权限契约）
2. [`modules/acquisition/legacy_hardware.py`](../../app/backend/modules/acquisition/legacy_hardware.py)（历史查询与 `save_analysis_sample()`）
3. [`modules/acquisition/confirmed_import.py`](../../app/backend/modules/acquisition/confirmed_import.py)（`ConfirmedSpectrum` 与幂等写入）
4. [`modules/acquisition/turns.py`](../../app/backend/modules/acquisition/turns.py) 的 `_read_plan()`（分析侧证据核对与回读）
5. [`tests/test_legacy_d05_contract.py`](../../app/tests/test_legacy_d05_contract.py)（转存到报告的完整契约）

**修改自检清单**：
- [ ] 所有历史 `GET` 接口是否仍严格校验 `hardware-acquisition.read`，转存 `POST` 是否同时校验 `hardware-acquisition.execute` 和 `acquisition.write`。
- [ ] 是否未新增任何绕过现行 `acquisition` 状态机的历史创建或控制接口。
- [ ] 转存时是否仍校验方法 `published` 状态、`method_content_sha256`、CCD 布局、逐线曝光区间及全部帧哈希。
- [ ] 重复调用转存接口是否幂等返回 `already_saved=true`，且 `hardware.sample.save` 审计与样品记录仍在同一事务提交。
- [ ] `turns._read_plan()` 能否正确回读 `source_kind='confirmed_hardware_turn'` 样品并拒绝证据不一致的记录。

**最小验证命令**（在 `app/` 目录下执行）：

```powershell
pytest tests/test_legacy_read_parity.py tests/test_legacy_d05_contract.py
```

---

← 上一篇：[12 样品采集](12_样品采集_acquisition.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[14 汞灯校准](14_汞灯校准_mercury-calibration.md) →
