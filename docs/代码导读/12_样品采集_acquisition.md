# 样品采集与蒸发摄谱模块导读（`acquisition`）

> 统一承担样品摄谱与蒸发摄谱两条业务线的任务编排、CCD 采集状态机、多转角快照、采集故障处置与有限重采、单次缺帧补偿、原始帧与均值谱带持久化及跨模块只读查询；不负责设备串口协议实现（交由 `devices`）、方法与色散标定管理（交由 `methods`/`dispersion`）或正式定量分析运行与曲线拟合（交由 `analysis`）。历史硬件转角记录与已确认样品转存见配对导读 [13 硬件转角采集](13_硬件转角采集_hardware-acquisition.md)。

| 清单键 | 对应步骤 | 后端入口 | 前端入口 | 核心数据表 | 核心验证测试 |
| --- | --- | --- | --- | --- | --- |
| `acquisition`（含历史 `hardware_*` 诊断表） | 蒸发摄谱（`evaporation-acquisition`）、样品摄谱（`sample-acquisition`）、蒸发曲线（`evaporation-curves`） | [`api/acquisition.py`](../../app/backend/api/acquisition.py)<br>[`modules/acquisition/service.py`](../../app/backend/modules/acquisition/service.py) | [`SpectroscopyWorkbench.tsx`](../../app/frontend/src/pages/acquisition/SpectroscopyWorkbench.tsx)<br>[`AcquisitionWorkspace.tsx`](../../app/frontend/src/pages/acquisition/AcquisitionWorkspace.tsx) | `acquisition_tasks`、`acquisition_samples`、`acquisition_frames`、`acquisition_sample_bands`、`acquisition_turn_*`、`acquisition_saved_line_positions`、`acquisition_sample_numbers` | [`test_s13_acquisition.py`](../../app/tests/test_s13_acquisition.py) |

---

## 1. 模块定位与边界

本模块在 [`modules/manifest.py`](../../app/backend/modules/manifest.py) 中以 `ACQUISITION_MANIFEST`（键 `acquisition`）注册，路由前缀 `/api/v1/acquisitions`，声明了 `acquisition.read/write/execute` 与配对的 `hardware-acquisition.read/execute` 权限，并挂接 3 个导航入口：

- **蒸发摄谱**（`analysis-tests.evaporation`，页面 `evaporation-acquisition`，需 `current_method`）：固定单次全时保存（`repeat_count=1`、`storage_mode="full_interval"`），不能绑定样品队列，用于研究完整时间序列、蒸发曲线与有效区间。
- **样品摄谱**（`analysis-tests.acquisition`，页面 `sample-acquisition`，需 `current_method`）：绑定已发布方法版本及可选样品队列项，支持重复测量（1–10 次）、`averaged` / `full_interval` 两种保存模式、方法转角计划、采集故障保护与人工接管、即时定量观察及异常样品处置。
- **蒸发曲线**（`analysis-tests.evaporation-curves`，页面 `evaporation-curves`）：查看已保存蒸发帧的强度随时间变化，对应样式见 [`evaporation-curves.css`](../../app/frontend/src/pages/acquisition/evaporation-curves.css)。

**职责边界：**
- **负责**：任务草稿校验与条件固化、设备所有权与任务锁协调、采集状态机推进与安全收尾、原始帧/隔离尝试帧/均值谱带持久化与 SHA-256 校验、单次短收缺帧补偿、谱线校正位置与正式样号归档、预热/重测/下一谱带创建、跨模块只读快照投影。
- **不负责**：真实串口/蓝牙帧协议解析与电机控制（委托 `devices`）、方法修订与色散标定拟合（委托 `methods` / `dispersion`）、正式定量分析运行与标准曲线发布（委托 `analysis`）。旧版独立页面 `SampleAcquisitionPage.tsx` / `EvaporationAcquisitionPage.tsx` 已不再存在，前端统一由 `SpectroscopyWorkbench` + `AcquisitionWorkspace` 按 `taskKind` 分流渲染。

---

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 清单契约 | [`modules/manifest.py`](../../app/backend/modules/manifest.py) | `ACQUISITION_MANIFEST`：权限、审计动作、能力声明、导航入口与诊断表 |
| API 路由 | [`api/acquisition.py`](../../app/backend/api/acquisition.py) | `/api/v1/acquisitions/*`：会话创建、任务控制、帧/观察读取、校线位置保存、重命名、处置与即时测量 |
| API 辅助 | [`api/preliminary.py`](../../app/backend/api/preliminary.py) | `create_preliminary_session()`：蒸发/色散预备摄谱会话编排与 `band_name` 校验 |
| 请求模型 | [`schemas/acquisition.py`](../../app/backend/schemas/acquisition.py) | `AcquisitionMonitoringOptions`、`SampleSessionCreate`、`AcquisitionTaskCreate` 等校验模型 |
| 服务协调 | [`modules/acquisition/service.py`](../../app/backend/modules/acquisition/service.py) | `AcquisitionService`：任务锁、硬件占用与适配器生命周期、`start/start_sequence/step/pause/resume/stop/intervene/retest/next_band/preheat/discard_session` |
| 草稿校验 | [`modules/acquisition/drafts.py`](../../app/backend/modules/acquisition/drafts.py) | `AcquisitionDrafts`：样号/队列/方法/设备布局/曝光/时间/监测参数校验，单事务创建草稿及续测草稿 |
| 状态推进 | [`modules/acquisition/progress.py`](../../app/backend/modules/acquisition/progress.py) | `CaptureProgress`：调用方事务内推进状态、写入帧与故障记录、补偿缺帧、固化重复与完成任务 |
| 状态规划 | [`modules/acquisition/execution.py`](../../app/backend/modules/acquisition/execution.py) | `StepAction`、`AttemptAction`、`plan_step()`、`resolve_attempt()` 纯决策函数 |
| 帧存储 | [`modules/acquisition/frame_store.py`](../../app/backend/modules/acquisition/frame_store.py) | `store_event()`、`verified_frames()`、`attempt_complete()`、`store_damaged()`、`virtual_time()` |
| 仓储读写 | [`modules/acquisition/repository.py`](../../app/backend/modules/acquisition/repository.py) | `AcquisitionRepository`：任务上下文组装、`_finalize_sample()`、`rename()`、分页筛选与分析选项查询 |
| 记录与观察 | [`modules/acquisition/records.py`](../../app/backend/modules/acquisition/records.py) | `CaptureRecords`：帧读取、区间标记、蒸发分析、正式谱带、谱图索引 SQL 与 `interval_band()` |
| 谱线校正 | [`modules/acquisition/observations.py`](../../app/backend/modules/acquisition/observations.py) | `CaptureObservation` 与 `saved_line_positions()`：单转角观察谱带、分时帧提取、校线计算与持久化 |
| 多转角管理 | [`modules/acquisition/turns.py`](../../app/backend/modules/acquisition/turns.py) | 多转角计划上下文、分角帧写入/读取、分角谱带固化；兼容读取 `confirmed_hardware_turn` |
| 缺帧补偿 | [`modules/acquisition/compensation.py`](../../app/backend/modules/acquisition/compensation.py) | 遵循 `TCcdBand.FillErrCcdCyc` 的单次串口短收补偿、证据保留与 `describe_frame()` |
| 异常监测 | [`modules/acquisition/monitoring.py`](../../app/backend/modules/acquisition/monitoring.py)<br>[`modules/acquisition/monitoring_repository.py`](../../app/backend/modules/acquisition/monitoring_repository.py) | 采集故障策略（`warn`/`stop`/`manual`、重试上限 0–5）、尝试隔离及决策持久化。基线和定位峰窗口供样品分析时复核 |
| 编码算法 | [`modules/acquisition/codec.py`](../../app/backend/modules/acquisition/codec.py) | `uint16`/`float32` 打包解包与 `average_points()`（`LOW_AVERAGE = 0.1`） |
| 确定性模拟 | [`modules/acquisition/simulation.py`](../../app/backend/modules/acquisition/simulation.py) | `replay_request()` 与 `_seeded_acquisition_event()`：可复现信号生成 |
| 值对象 | [`modules/acquisition/values.py`](../../app/backend/modules/acquisition/values.py) | `AcquisitionState`、`AcquisitionError`、`COMPENSATED` 常量与通用校验 |
| 跨模块查询 | [`modules/acquisition/samples.py`](../../app/backend/modules/acquisition/samples.py) | `SampleQueries`：供质控/重算模块使用的已固化样品只读投影 |
| 记录导入 | [`modules/acquisition_import.py`](../../app/backend/modules/acquisition_import.py)<br>[`modules/acquisition/confirmed_import.py`](../../app/backend/modules/acquisition/confirmed_import.py) | 在调用方事务内导入已有谱带/帧及已确认转角光谱（不独立提交） |
| 外部依赖 | [`modules/devices/service.py`](../../app/backend/modules/devices/service.py)<br>[`modules/devices/catalog.py`](../../app/backend/modules/devices/catalog.py)<br>[`modules/sample_queues.py`](../../app/backend/modules/sample_queues.py) | 适配器与串口会话管理、CCD 选择校验、样品队列状态联动与重命名 |
| 迁移脚本 | [`v37_saved_capture_positions.py`](../../app/backend/migrations/v37_saved_capture_positions.py)<br>[`v38_capture_sample_numbers.py`](../../app/backend/migrations/v38_capture_sample_numbers.py)<br>[`v39_sample_list.py`](../../app/backend/migrations/v39_sample_list.py) | 保存校正线位、正式样号（含 v36 历史标签）、列表顺序、隐藏状态和线位继承来源 |
| 前端工作台 | [`SpectroscopyWorkbench.tsx`](../../app/frontend/src/pages/acquisition/SpectroscopyWorkbench.tsx)<br>[`AcquisitionWorkspace.tsx`](../../app/frontend/src/pages/acquisition/AcquisitionWorkspace.tsx) | 统一摄谱页签切换、状态保留与模式分流（仅样品摄谱挂载样号工具栏） |
| 前端 Hooks | [`useCaptureRun.ts`](../../app/frontend/src/pages/acquisition/useCaptureRun.ts)<br>[`useSampleSelection.tsx`](../../app/frontend/src/pages/acquisition/useSampleSelection.tsx)<br>[`useCaptureAlerts.tsx`](../../app/frontend/src/pages/acquisition/useCaptureAlerts.tsx) | 任务锁/自动推进/停止锁保护、样号录入/插入/清除、实时停止未确认与人工接管弹窗 |
| 补偿提示组件 | [`SampleCompensation.tsx`](../../app/frontend/src/components/SampleCompensation.tsx) | `SampleNumber`、`CompensationNotice`、`briefCompensation()`、`repeatNotices()` |
| 蒸发曲线样式 | [`evaporation-curves.css`](../../app/frontend/src/pages/acquisition/evaporation-curves.css) | 蒸发曲线视图（`data-viewing='evaporation'`）专用界面样式 |
| 历史配对 | [`api/hardware_acquisition.py`](../../app/backend/api/hardware_acquisition.py)<br>[`modules/acquisition/legacy_hardware.py`](../../app/backend/modules/acquisition/legacy_hardware.py) | 历史硬件转角只读查询与已确认样品转存（详见 [13 硬件转角采集](13_硬件转角采集_hardware-acquisition.md)） |

---

## 3. 核心对象与数据表

### 任务与样品主表
- `acquisition_tasks`：任务草稿及运行时状态，固化 `method_version_id`、`device_profile_id`、`ccd_layout_id`、`storage_mode`、`repeat_count`、帧数、周期、`excitation_condition_json`（含 `monitoring`、`capture_turn`、`sample_session_id`、`band_name`）与 `simulator_json`。
- `acquisition_samples`：每次重复对应一条样品记录，含 `finalized`、`result_sha256`、`sample_name_original`、`sample_name`、`storage_mode`。
- `acquisition_frames`：正式采集的原始帧（`uint16` 小端 `points_blob`、`points_sha256`、峰/积分摘要、损坏标记与 `interval_label`）。
- `acquisition_sample_bands`：固化后的 CCD 均值谱带（`float32` 小端 `mean_blob`、`mean_sha256`）；`full_interval` 模式额外保存 `burn_frames_blob` / `dark_frames_blob` 及其哈希。
- `acquisition_intervals`、`acquisition_messages`：蒸发区间标记与任务级运行消息。
- `acquisition_task_options`、`acquisition_management_tasks`、`acquisition_sample_disposals`：样号长度选项、管理样标记与软删除处置记录。

### 多转角与监测隔离表
- `acquisition_turn_tasks`：保存不可变多转角计划 `config_json` 与当前转角运行时 `runtime_json`（`turn_index`、`completed_turns`、`positioned`、`awaiting_turn`、`turn_closed`、`single_turn`）。
- `acquisition_turn_frames` / `acquisition_turn_bands`：多转角按 `(task_id, repeat_index, turn_index, attempt, ...)` 隔离存储帧，并在重复完成时将胜出尝试（`accepted=1`）汇总固化为转角谱带。
- `acquisition_attempt_frames`：启用监测隔离（`isolated=true`）的单角任务临时尝试帧表，避免异常重采污染正式帧表。
- `acquisition_monitoring_state` / `acquisition_monitoring_decisions`：监测状态机（含 `accepted_attempts`、`pending_gap_id`、`frame_gaps`、`awaiting_intervention`）与不可变异常/补偿/人工接管决策日志。

### 采集后保存的样品信息
- `acquisition_saved_line_positions`（[`v37_saved_capture_positions.py`](../../app/backend/migrations/v37_saved_capture_positions.py)）：
  - 主键 `(sample_id, turn_index)`，外键引用 `acquisition_samples(id)`；保存 `positions_json` 与 `updated_at`。
  - 将操作员在已完成样品谱图上显式保存的谱线校正点位与**不可变的原始光谱快照**分开存放，避免改写已采谱带。
- `acquisition_sample_numbers`（[`v38_capture_sample_numbers.py`](../../app/backend/migrations/v38_capture_sample_numbers.py)）：
  - 主键 `sample_id`，外键引用 `acquisition_samples(id)`；字段 `number_name`、`number_position`、`number_group`，约束 `CHECK((number_name IS NULL) = (number_position = 0))`。
  - 将正式样号归属收口到采集边界；迁移时把 v36 `spectrum_viewer_sample_numbers` 中 `record_key LIKE 'sample:%'` 的记录迁入，并以 `'legacy:task:' || s.task_id` 作为分组键，避免跨任务猜测合并。
  - 注意：`repository.rename()` 执行整任务后命名时，会删除该任务下旧的 `acquisition_sample_numbers` 记录，由显式后命名结果接管。
- [`v39_sample_list.py`](../../app/backend/migrations/v39_sample_list.py) 把列表调整与已采谱带、队列分配和历史分析分开保存。
  - [`sample_list.py`](../../app/backend/modules/acquisition/sample_list.py) 在 `acquisition_sample_list` 中按 `sample_id` 记录位置和隐藏时间。排序调整 `sort_slot` 指向的样品，移除写入 `hidden_at`，均保留原始测量时间和谱带。
  - [`observations.py`](../../app/backend/modules/acquisition/observations.py) 在 `acquisition_saved_line_positions.inherited_from_sample_id` 中记录继承线位的来源样品。操作员手动保存后，该字段清空。

---

## 4. 主流程与关键机制

```text
draft ──start()──▶ countdown (可选) ──▶ pre_excitation ──▶ burn ──▶ dark
  ▲                                                          │        │
  │                                                          ▼        ▼
  │                 [监测隔离/多转角?] ◀──── 帧保存与故障记录 ◀─┘        │
  │                       │                                           │
  │       ┌───────────────┼───────────────┐                           │
  │       ▼               ▼               ▼                           │
  │  正常/warn/补偿   retry(<=limit)   manual / stop                  │
  │       │               │               │                           │
  │       ▼               └──▶ advance_attempt ──▶ pre_excitation     │
  │  还有下一转角?                                                     │
  │   ├─ 是 ──▶ awaiting_turn(paused) 或连续转角 ──▶ pre_excitation    │
  │   └─ 否 ──▶ _finalize_sample()                                    │
  │                ├─ more repeats ──▶ between_repeats ──start()──┐   │
  │                └─ last repeat  ──▶ completed (写队列哈希/审计) │   │
  └────────────────────────────────────────────────────────────────┘   │
                                                                       │
执行态 ↔ paused（仅模拟模式）  |  任意异常 → failed  |  停止 → stopping → stopped
```

1. **创建草稿与条件固化**：`AcquisitionDrafts.create_task()` 在写事务内依次校验样号/队列可用性、绑定已发布方法快照、通过 `DeviceProfiles` 与 `OpticalCatalog` 校验 CCD 与点数一致性，并将曝光范围、采样周期（步进 0.01s）、多转角计划与监测配置写入任务。样品默认继承方法激发条件；蒸发只沿用方法布局，独立“保存激发条件”入口为 `PUT /api/v1/acquisitions/defaults`。
2. **启动、串行化锁与硬件占用**：`AcquisitionService.start()` / `start_sequence()` 通过 `_control_scope()` 持有任务锁并向 `CaptureDevice` 申请硬件独占。`_queue_start()` 防止同一队列项被两个草稿并发启动。
3. **帧采集与监测隔离**：`step()` 依据 `plan_step()` 决定倒计时、预激发完成、读真实串口或确定性模拟帧。启用监测或重采策略（`isolated=true`）时，帧写入 `acquisition_attempt_frames` 或 `acquisition_turn_frames`，仅由帧完整性和采集故障等条件触发重采、人工接管或停机。旧任务续采时忽略既有基线和定位峰标记，保留历史决策。分析阶段通过 `AcquisitionService.spectral_quality()` 读取已确认尝试的曝光区间，检查基线强度及基线、定位峰位置，不改变采集状态。
4. **单次短收缺帧补偿（`compensation.py`）**：严格对标旧版 `TCcdBand.FillErrCcdCyc`——仅针对正式串口样品任务、单轮单次 `serial_frame_incomplete` 短收且其余帧完整性校验通过时执行。端点或暗帧用相邻帧复制，燃烧中间帧用前后帧无符号整型截断平均 `(a + b) >> 1`。补偿后写入决策日志与 `COMPENSATED` 标记，而 `evidence=true` 证据接口仍还原物理短收事实（`describe_frame()`）。前端通过 [`SampleCompensation.tsx`](../../app/frontend/src/components/SampleCompensation.tsx) 展示警告图标与悬浮溯源说明。
5. **旧版均值算法（`codec.py`）**：`average_points()` 按像素执行 `燃烧帧均值 / burn_cycle_seconds - 暗电流帧均值 / dark_cycle_seconds`，最终结果设置下限 `LOW_AVERAGE = 0.1`（兼容旧版 `TCcdBand.CalAllAvgs`），均值以 `float32` 小端存储，原始帧以 `uint16` 小端存储。
6. **重复完成、任务收尾与队列关联**：`_finalize_sample()` 在调用方事务内校验完整帧网格与哈希，生成平均谱带并记录 `result_sha256`（预热任务只保留原始帧，不写正式谱带）。全部重复完成后 `_complete_task()` 汇总任务哈希并调用 `sample_queues.attach_acquisition()` 关联队列结果。
7. **前端实时协同与弹窗策略**：[`useCaptureRun.ts`](../../app/frontend/src/pages/acquisition/useCaptureRun.ts) 维护任务锁与自动推进，停止请求在途时保留控制权避免重复发停；[`useCaptureAlerts.tsx`](../../app/frontend/src/pages/acquisition/useCaptureAlerts.tsx) 仅针对**实时** `stop_unconfirmed` 或 `awaiting_intervention` 弹窗，查看历史失败任务不会重放对话框。

---

## 5. 关键约束与避坑点

- **任务锁与真实串口禁止暂停**：真实串口模式（`transport == 'serial'`）调用 `pause()` 会返回 `serial_pause_unsupported`（409），只能使用停止。串口停止未确认前，`_close_adapter(strict=True)` 保留适配器供重试。
- **采集边界隔离，禁止绕过事务**：`drafts.py`、`progress.py`、`frame_store.py` 和 `acquisition_import.py` 均在调用方事务内执行，**不自行提交**；`repository.rename()` 会连带校验并更新关联队列项，并清除旧的 `acquisition_sample_numbers`。
- **单角拆分任务不可直接参与分析/重算**：`SampleQueries._RECALCULABLE` 与 `turns.line_location()` 会排除 `capture_turn.multiple=true` 的单角任务，避免缺少其余物理转角的谱带被误算；完整多转角样品使用其自身的组合谱带。
- **区间曝光强制 `full_interval`**：当方法任一谱线配置了 `exposure_interval` 或 `exposure_mode == 'line_interval'` 时，正式样品自动升级为 `full_interval` 并要求完整燃烧帧数。
- **不要改动 `average_points()` 的数值类型与下限**：`float32`、周期除法顺序与 `0.1` 下限直接影响历史结果哈希与旧版兼容性。
- **不要把 `acquisition_saved_line_positions` 混入光谱快照**：校正点位是可编辑辅助信息，必须留在 `v37` 独立表中，不能改写已固化的 `mean_blob` 或 `result_sha256`。
- **不要在色散/蒸发页挂载样号工具栏**：与旧版 `FmDockGuideIgnit.dfm` 一致，录入、插入、清除样号工具栏（[`useSampleSelection.tsx`](../../app/frontend/src/pages/acquisition/useSampleSelection.tsx)）仅传入样品摄谱。
- **旧响应防覆盖**：前端停止/切换样号时通过请求代数与归属保护防止旧响应清空新样号或提前释放停止锁。

---

## 6. 推荐阅读顺序与修改自检

**推荐阅读顺序**：
1. [`modules/acquisition/values.py`](../../app/backend/modules/acquisition/values.py) 与 [`execution.py`](../../app/backend/modules/acquisition/execution.py)（状态枚举与纯决策规则）
2. [`modules/acquisition/codec.py`](../../app/backend/modules/acquisition/codec.py) 与 [`simulation.py`](../../app/backend/modules/acquisition/simulation.py)（均值兼容口径与可复现模拟）
3. [`modules/acquisition/drafts.py`](../../app/backend/modules/acquisition/drafts.py)（创建与固化校验）
4. [`modules/acquisition/service.py`](../../app/backend/modules/acquisition/service.py) → [`progress.py`](../../app/backend/modules/acquisition/progress.py) → [`frame_store.py`](../../app/backend/modules/acquisition/frame_store.py)（启动、步进、隔离与收尾）
5. [`modules/acquisition/turns.py`](../../app/backend/modules/acquisition/turns.py)、[`monitoring.py`](../../app/backend/modules/acquisition/monitoring.py)、[`compensation.py`](../../app/backend/modules/acquisition/compensation.py)（多转角、监测与单次短收补偿）
6. [`modules/acquisition/records.py`](../../app/backend/modules/acquisition/records.py) → [`observations.py`](../../app/backend/modules/acquisition/observations.py) → [`samples.py`](../../app/backend/modules/acquisition/samples.py)（读路径与跨模块投影）
7. [`AcquisitionWorkspace.tsx`](../../app/frontend/src/pages/acquisition/AcquisitionWorkspace.tsx)、[`useCaptureRun.ts`](../../app/frontend/src/pages/acquisition/useCaptureRun.ts)、[`useCaptureAlerts.tsx`](../../app/frontend/src/pages/acquisition/useCaptureAlerts.tsx)

**修改自检清单**：
- [ ] 任务创建时是否固化方法版本、CCD 布局、设备配置、转角计划与重复次数，且 `GET /tasks?task_kind=...` 在分页前筛选。
- [ ] 同一 seed、重复、阶段和帧的模拟输出是否仍可复现。
- [ ] `average_points()` 的 `float32`、周期除法顺序和 `0.1` 下限是否未改变。
- [ ] `averaged` 与 `full_interval` 存储策略是否严格区分（含区间曝光自动升级）。
- [ ] 失败、暂停、安全停机和人工接管是否正确关闭/保留适配器并记录审计与消息。
- [ ] 单次短收补偿是否同时满足 `evidence=true` 还原物理短收、`SampleCompensation.tsx` 正常展示提示。
- [ ] `v37` 校正位置与 `v38` 正式样号是否仍与不可变谱带隔离，重命名与队列关联是否在同一事务提交。
- [ ] 历史硬件转角转存契约未受影响（必要时同步检查 [13 硬件转角采集](13_硬件转角采集_hardware-acquisition.md)）。

**最小验证命令**（在 `app/` 目录下执行）：

```powershell
pytest tests/test_s13_acquisition.py
```

---

← 上一篇：[11 色散校准](11_色散校准_dispersion.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[13 硬件转角采集](13_硬件转角采集_hardware-acquisition.md) →
