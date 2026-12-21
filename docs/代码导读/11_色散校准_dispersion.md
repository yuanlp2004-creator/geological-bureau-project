# 11 · 色散校准（`dispersion`）

> **TL;DR**：`dispersion` 负责色散校准光谱的采集任务生命周期、压缩分时帧存储、参考谱线定位/微调、像素-波长多项式拟合、不可变校准版本发布与方法修订绑定；**不负责**样品定量分析（`analysis`）或设备底层协议实现（`devices`）。

| 清单键 | 对应步骤 | 后端入口 | 前端入口 | 核心数据表 | 核心验证测试 |
| --- | --- | --- | --- | --- | --- |
| `dispersion` | 色散摄谱、谱线定位、拟合发布与绑定 | [`modules/dispersion/service.py`](../../app/backend/modules/dispersion/service.py)、[`api/dispersion.py`](../../app/backend/api/dispersion.py) | [`DispersionPage.tsx`](../../app/frontend/src/pages/dispersion/DispersionPage.tsx)（含 `view="curve"`） | `dispersion_tasks`、`dispersion_task_frames`、`dispersion_task_lines`、`dispersion_calibration_versions`、`dispersion_calibration_metadata`、`method_calibration_bindings` | [`tests/test_s12_dispersion.py`](../../app/tests/test_s12_dispersion.py) |

## 1. 模块定位与边界

- **模块负责**：
  - 色散摄谱草稿创建、预热、重测/下一条谱带复制（`DispersionDrafts`）及多转角连续摄谱协调（`CaptureSequence`）。
  - 采集任务状态机推进（`start_task` / `step_task` / `pause_task` / `resume_task` / `stop_task` / `_fail_task`），统一协调模拟器与串口适配器。
  - 燃烧/空白帧的 `uint16` + `zlib` + SHA-256 压缩落库与读取校验。
  - 谱线增删、单条/批量峰位定位、左右微调、人工设点、位置保存/恢复、CCD 间隔修正与波长修改。
  - 一/二/三次多项式拟合（含旧版 Delphi `Single` 二次拟合口径）、残差检查、校准版本发布、重命名/归档/恢复及绑定至已发布方法修订。
- **模块不负责**：
  - 不直接管理设备连接参数或串口字节协议（由 `devices` 提供 `AcqSimulatorAdapter` / `SerialAcqAdapter`）。
  - 不直接改写已发布方法修订或历史谱图坐标；归档校准仅阻止新增绑定，不破坏已有历史引用。
- **导航与权限**：前端挂载两个导航入口——**色散摄谱**（`/dispersion`）与**色散曲线**（`/dispersion` 且 `view="curve"`）。权限：`dispersion.read`、`dispersion.write`、`dispersion.execute`（导出观测 PDF 另需 `spectra.export`）。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 模块清单 | [`modules/manifest.py`](../../app/backend/modules/manifest.py) | 定义 `DISPERSION_MANIFEST`、权限、审计动作与两个导航入口 |
| API 路由 | [`api/dispersion.py`](../../app/backend/api/dispersion.py) | 暴露 `/api/v1/dispersion/*` 会话、任务控制、观测、谱线编辑、拟合/发布/绑定端点 |
| 输出响应 | [`api/spectrum_output.py`](../../app/backend/api/spectrum_output.py) | 复用统一的 PDF/打印队列响应转换 `spectrum_print_response()` |
| 请求契约 | [`schemas/dispersion.py`](../../app/backend/schemas/dispersion.py) | 任务创建、观测打印、谱线/点位、移动、拟合与绑定请求模型 |
| 门面与控制 | [`modules/dispersion/service.py`](../../app/backend/modules/dispersion/service.py) | `DispersionService` 控制任务锁 `_task_command`、适配器生命周期、状态机推进、停止协调与中断恢复 |
| 草稿与复制 | [`modules/dispersion/drafts.py`](../../app/backend/modules/dispersion/drafts.py) | `DispersionDrafts` 在事务内创建草稿、校验参数范围、复制整组重测/下一条谱带（不启动设备） |
| 观测快照 | [`modules/dispersion/observation.py`](../../app/backend/modules/dispersion/observation.py) | `DispersionObservations` 基于一致 SQLite 快照提供 `spectrum_snapshot()`、`point_details()` 与 `observation_spectrum()` |
| 校准业务 | [`modules/dispersion/calibration.py`](../../app/backend/modules/dispersion/calibration.py) | `CalibrationService` 拥有谱线增删/定位/移动/保存恢复、间隔与波长修改、拟合、发布、绑定及归档管理 |
| 拟合数学 | [`modules/dispersion/fitting.py`](../../app/backend/modules/dispersion/fitting.py) | `validate_calibration_points()`、`_gaussian_solve()`、`_fit_polynomial()`、`legacy_quadratic_fit()` 与 `legacy_results()` |
| 帧编解码 | [`modules/dispersion/codec.py`](../../app/backend/modules/dispersion/codec.py) | `_pack_points()` / `_unpack_points()` 负责 `uint16` 打包、`zlib` 解压与长度/SHA-256 完整性校验 |
| 仓储装配 | [`modules/dispersion/repository.py`](../../app/backend/modules/dispersion/repository.py) | `DispersionRepository` 负责任务/谱线/校准行解码、WDT 导入、帧写入、审计与只读谱图索引 `spectrum_index_sql()` |
| 公共导出 | [`modules/dispersion/__init__.py`](../../app/backend/modules/dispersion/__init__.py) | 导出 `DispersionService`、`DispersionState`、`DispersionError` 及编解码/拟合辅助函数 |
| 前端主页面 | [`DispersionPage.tsx`](../../app/frontend/src/pages/dispersion/DispersionPage.tsx) | 协调摄谱工作区与色散曲线工作区、快捷键、任务列表与拟合/版本弹窗 |
| 前端任务状态 | [`useDispersionTasks.ts`](../../app/frontend/src/pages/dispersion/useDispersionTasks.ts) | 管理任务列表、当前任务选择、创建、重测、删除与条件刷新 |
| 前端谱线交互 | [`useDispersionLines.tsx`](../../app/frontend/src/pages/dispersion/useDispersionLines.tsx) | 管理谱线定位请求代次（避免旧响应覆盖新任务/新点位）、增删、微调与曝光区间选择 |
| 前端子组件 | [`DispersionSetup.tsx`](../../app/frontend/src/pages/dispersion/DispersionSetup.tsx)、[`DispersionMonitor.tsx`](../../app/frontend/src/pages/dispersion/DispersionMonitor.tsx)、[`DispersionCurveDialog.tsx`](../../app/frontend/src/pages/dispersion/DispersionCurveDialog.tsx) | 分别承担激发条件表单、采集中监控/停机重试与色散拟合/发布/绑定弹窗 |

## 3. 核心对象与数据表

- **`dispersion_tasks`**：任务主表，保存状态、设备档案、CCD 布局、帧数/周期/残差阈值及 `condition_json`（含 `capture_turn`、`preheat`、`band_name`、`reference_coefficients`、`original_layout_id`）。
- **`dispersion_task_frames`**：压缩分时帧表，按 `(task_id, ccd_index, phase, frame_index)` 组织，存储 `points_blob`、`compression`（`zlib`）、`points_count` 与 `points_sha256`。
- **`dispersion_task_lines`**：任务参考谱线表，区分 `expected_position`（理论估算）、`locate_anchor_position`（定位搜索锚点）、`located_position`（当前定位值）与 `saved_position`（已确认保存值），`wavelength_nm = 0` 表示刚从 CCD 点位新增、尚未填写已知波长。
- **`dispersion_calibration_versions`**：拟合生成的版本记录（`state`: `draft` / `published`），包含系数、逐点残差、波长范围、`residual_rms`、`residual_max`、`residual_limit_points` 与发布后创建的光学目录引用 `calibration_id`。
- **`dispersion_calibration_metadata`**：校准版本的可变元数据（`display_name`、`archived`），使已发布版本在不改写系数与残差的前提下支持重命名与归档/恢复。
- **`method_calibration_bindings`**：绑定 `method_version_id` 与确切的 `calibration_version_id`，确保每个方法修订可追溯到唯一的不可变校准版本。

## 4. 主流程与关键机制

```text
draft ──► pre_excitation ──► burn ──► dark ──► completed
                ↕ paused (仅模拟器)
                └──► stopping ──► stopped
任意执行态 ──► failed (设备故障 / 会话丢失 / 服务中断)

已采集谱图 ──► 增删/定位/微调谱线 ──► fit_calibration() [draft]
                                        └─► publish_calibration() [published, 写光学目录]
                                               └─► bind_calibration() [绑定 method_version_id]
```

1. **任务锁与设备所有权**：所有命令通过 `@_task_command` 按 `task_id` 加线程锁；`start_task()` 预留 `CaptureDevice` 所有权，多转角正式任务可通过 `start_sequence()` 串行调度各草稿转角。
2. **分步推进与中断恢复**：`step_task()` 每次仅推进一帧。模拟器在 `pre_excitation` 消耗首帧事件后进入 `burn` / `dark`；串口设备由后台 `monitor_capture()` 驱动。服务重启中断时 `fail_interrupted_captures()` 将未终态任务标记为 `failed` 并保留已收帧。
3. **帧完整性与一致快照**：读取帧必须经过 `_unpack_points()` 校验 `zlib` 解压长度与 SHA-256。观测读取 `DispersionObservations._source()` 在同一个 SQLite `BEGIN` 读事务中取任务状态、布局尺寸与帧数组，避免任务刚完成时出现状态与帧数错位。
4. **峰位定位**：`locate_line()` 基于归一化燃烧均值减去暗电流并截断在 `LowAvg=0.1` 的曲线寻找峰值；常规窗口为锚点 ±24 点，旧版兼容 `legacy_window=True` 使用 10 点窗口。平坦信号、贴边上升沿或多处等高双峰一律拒绝（`dispersion_peak_not_found`），不覆盖原位置。
5. **拟合、发布与绑定**：
   - 拟合要求有效定位点在 **4–8** 个之间，波长间隔 `> 0.01 nm` 且测量步数互异。
   - **仅一次/二次拟合（系数长度 3）可发布**：一次拟合会补前导零 `[0.0, B, C]`；三次拟合仅供查看残差。
   - 发布前重新校验 `calibration_inputs_current`（防谱线或布局变更后旧草稿被误发）与 `residual_max < residual_limit_points`。
   - 绑定要求目标校准为 `published` 且未归档、目标方法修订已发布且 `ccd_layout_id` 完全一致。

## 5. 关键约束与避坑点

- **真实表名是 `dispersion_task_frames`**：编写 SQL 或排查数据库时不要误写成 `dispersion_frames`。
- **串口模式不支持暂停**：`context.profile["transport"] == "serial"` 时调用 `pause_task()` 会直接返回 409 `serial_pause_unsupported`，只能使用停止。
- **预热谱图不可用于校准**：`condition.preheat == True` 的任务仅供观察，禁止增加正式谱线、制作色散曲线或直接删除（随正式任务生命周期管理）。
- **改间距不污染旧布局**：`update_gap()` 会新建一条带修正间距的 CCD 布局并把任务指向新布局，同时将原系数写入 `condition_json.reference_coefficients`，已发布的旧校准与布局保持不可变。
- **重测与下一条谱带不继承实测点位**：`DispersionDrafts.copy_group()` 仅复制 `wavelength_nm > 0` 的理论谱线定义，绝不复制旧谱图的 `located_position` / `saved_position`。
- **仅未引用草稿可删除**：已发布校准版本不可删除，只能归档（`archive`）以阻止新增方法绑定。

## 6. 推荐阅读顺序与修改自检

- **阅读顺序**：[`DispersionState`](../../app/backend/modules/dispersion/__init__.py) → [`_pack_points()` / `_unpack_points()`](../../app/backend/modules/dispersion/codec.py) → [`DispersionDrafts.insert()`](../../app/backend/modules/dispersion/drafts.py) → [`DispersionService.start_task()` / `_advance_once()`](../../app/backend/modules/dispersion/service.py) → [`DispersionObservations._source()`](../../app/backend/modules/dispersion/observation.py) → [`CalibrationService.locate_line()` / `fit_calibration()` / `publish_calibration()` / `bind_calibration()`](../../app/backend/modules/dispersion/calibration.py) → [`useDispersionLines.tsx`](../../app/frontend/src/pages/dispersion/useDispersionLines.tsx)。
- **修改自检**：
  - [ ] 任务状态迁移是否经过 `@_task_command` 与状态校验，未绕过状态机？
  - [ ] 帧读取是否必经 `_unpack_points()` 校验长度与 SHA-256？
  - [ ] 谱线定位失败时是否保持原位置不变并区分 `located_position` / `saved_position`？
  - [ ] 拟合是否严格校验 4–8 点、无重复波长/步数，且发布前校验输入未变更与 `len(coefficients) == 3`？
  - [ ] 绑定是否校验校准已发布、未归档且与方法修订的 `ccd_layout_id` 一致？
- **最小验证命令**：`pytest app/tests/test_s12_dispersion.py`（在 `E:\地质局` 根目录执行；涉及前端曲线交互时补跑前端构建与类型检查）。

← 上一篇：[10 设备配置与模拟器](10_设备配置与模拟器_devices.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[12 样品采集](12_样品采集_acquisition.md) →
