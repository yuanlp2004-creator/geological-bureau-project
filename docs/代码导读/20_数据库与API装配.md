# 20 数据库与 API 装配

> 本文梳理 GeoSpectrum 后端的组合根、每应用运行容器 `Runtime`、FastAPI 生命周期与中间件、静态路由装配、错误转换协议以及 SQLite 连接/事务/v11–v39 迁移体系。本文只说明跨层装配与持久化机制，具体业务规则请按对应模块导读（01–18）查看。

## 速查卡片

| 维度 | 核心事实 |
|---|---|
| 组合根入口 | [`main.py`](../../app/backend/main.py)（`create_app()` 装配，`lifespan()` 初始化与启停） |
| 运行容器 | [`runtime.py`](../../app/backend/runtime.py)（隔离数据库、服务工厂、3 个有状态设备/采集单例与事件订阅） |
| API 静态装配 | [`api/__init__.py`](../../app/backend/api/__init__.py)（`_MODULE_ROUTERS` 绑定 16 个清单键） |
| 认证与门禁 | 桌面进程密钥 `X-GeoSpectrum-Process-Key` + 用户会话 `Authorization: Bearer <token>` |
| 实时事件通道 | [`api/events.py`](../../app/backend/api/events.py)（WebSocket `/ws/events`，每连接队列上限 100） |
| 数据库网关 | [`db.py`](../../app/backend/db.py)（WAL、`foreign_keys=ON`、`busy_timeout=5000`、进程级写锁） |
| Schema 版本 | 基线 `SCHEMA_BASELINE_VERSION = 10`；显式迁移 **`v11–v39`**，`SCHEMA_VERSION = 39` |
| 契约生成工具 | [`generate_manifest.py`](../../app/tools/generate_manifest.py) / [`generate_api_contract.py`](../../app/tools/generate_api_contract.py) |
| 核心验证测试 | [`test_api.py`](../../app/tests/test_api.py)、[`test_schema_migrations.py`](../../app/tests/test_schema_migrations.py)、[`test_auth.py`](../../app/tests/test_auth.py)、[`test_architecture.py`](../../app/tests/test_architecture.py)、[`test_module_boundaries.py`](../../app/tests/test_module_boundaries.py) |

## 1. 装配分层总览

后端业务拆在 `app/backend/modules/` 下，HTTP 边界拆在 `app/backend/api/` 下，请求/响应模型拆在 `app/backend/schemas/` 下，数据库结构与历史迁移集中在 `app/backend/migrations/`。跨层请求链路如下：

```text
HTTP / WebSocket 客户端
  │
  ▼
FastAPI 应用 (main.py: create_app)
  ├─ 异常处理: RequestValidationError → 422 request_validation_failed
  ├─ HTTP 中间件 (api/middleware.py: require_process_key)
  │    ├─ 校验 X-GeoSpectrum-Process-Key (仅在 runtime.process_key 非空且非 OPTIONS 时)
  │    └─ 写请求 (非 GET/HEAD/OPTIONS) 登记 sidecar_recovery.begin_request/end_request
  ├─ CORSMiddleware (允许 127.0.0.1:5173 / localhost:5173 / tauri://localhost / http://tauri.localhost)
  ├─ 路由表 (api/__init__.py: register_api ← manifest.py 16 个模块键静态校验)
  │    ├─ HTTP 依赖 (api/dependencies.py: get_runtime / require_session / require_permission)
  │    ├─ 错误翻译 (api/errors.py: translate_errors ← errors.py: DomainError)
  │    └─ WebSocket (api/events.py: /ws/events)
  ▼
Runtime (app.state.runtime)
  ├─ 无状态工厂: methods / spectral_lines / method_print / legacy_migration /
  │              sample_queue / spectrum_migration / result_migration /
  │              spectrum_viewer / analysis / postprocessing / reports / maintenance
  ├─ 有状态单例 (_service_lock 保护): devices / dispersion / acquisition
  ├─ 硬件协作: device_exit_gate + device_ownership + active_serial_captures()
  └─ 基础设施: Database / AppService / RuntimeMessages / AuthService /
               ActivationService / SupportDiagnostics / SidecarRecovery
  ▼
SQLite (geospectrum.sqlite3, WAL)
```

### 关键文件索引

| 层级 | 文件 | 核心职责 |
|---|---|---|
| 入口装配 | [`main.py`](../../app/backend/main.py) | `create_app()` 工厂（不打开 DB）、`lifespan()` 启动顺序与 `refresh_recovery_state` 后台轮询 |
| 运行容器 | [`runtime.py`](../../app/backend/runtime.py) | 独立 `Database`、服务工厂、3 个设备/采集单例、跨模块交接 `_release_alignment()`、安全关停 `shutdown()` |
| 配置模型 | [`config.py`](../../app/backend/config.py) | `AppConfig`、默认数据目录解析（`SPECTRUM_DATA_DIR` > `%LOCALAPPDATA%\cn.geospectrum.desktop` > `~/.geospectrum`） |
| 路由绑定 | [`api/__init__.py`](../../app/backend/api/__init__.py) | `_MODULE_ROUTERS` 静态映射 16 个清单键，校验无重复路由且每个 `diagnostic_path` 有 GET 入口 |
| 系统接口 | [`api/system.py`](../../app/backend/api/system.py) | `/health`、`/about`、`/api/v1/about`、`/api/v1/capabilities`、`/api/v1/diagnostics` 等系统接口 |
| 请求依赖 | [`api/dependencies.py`](../../app/backend/api/dependencies.py) | 从 `connection.app.state.runtime` 取容器；解析 Bearer token 并校验权限 |
| 中间件 | [`api/middleware.py`](../../app/backend/api/middleware.py) | 进程密钥校验、`sidecar_recovery` 写请求栅栏、CORS、422 校验错误格式化 |
| 错误协议 | [`errors.py`](../../app/backend/errors.py) / [`api/errors.py`](../../app/backend/api/errors.py) | `DomainError` 定义稳定错误码/详情/状态码；`translate_errors()` 仅转换显式列出的 `PublicError` |
| 事件推送 | [`api/events.py`](../../app/backend/api/events.py) | `/ws/events` 握手鉴权、bounded `asyncio.Queue(maxsize=100)` 注册与断开清理 |
| 模型导出 | [`schemas/__init__.py`](../../app/backend/schemas/__init__.py) | 显式兼容重导出各业务模块请求/响应模型（定义位于同目录业务文件） |
| 数据库网关 | [`db.py`](../../app/backend/db.py) | `connect()` pragma 设置、`initialize()` 迁移调度、`read()` / `write(background_checkpoint=...)` |
| 迁移清单 | [`migrations/__init__.py`](../../app/backend/migrations/__init__.py) | `SCHEMA_BASELINE_VERSION = 10`、`SCHEMA_VERSION = 39`、`MIGRATIONS`（v11–v39 显式顺序） |
| 基线与默认 | [`migrations/baseline.py`](../../app/backend/migrations/baseline.py) / [`migrations/defaults.py`](../../app/backend/migrations/defaults.py) | S10 及以前基线建表与索引；默认记录、`DEFAULTS_SHA256` 指纹、不可变触发器与帮助主题刷新 |
| 迁移辅助 | [`migrations/sql.py`](../../app/backend/migrations/sql.py) | `_execute_sql_script()`（避免 `executescript()` 隐式提交）、`_columns()`、`_require_tables()` |

## 2. FastAPI 生命周期与 Runtime 装配

`create_app(config=None, *, runtime=None)` 只装配 FastAPI、中间件和路由，**不会打开或初始化数据库**；`config` 与 `runtime` 互斥。测试可以为每个用例创建独立 `Runtime`，避免污染模块级 `app`。

`lifespan()` 启动与退出顺序固定：

```text
启动阶段:
  1. runtime.config.ensure_directories()             # 创建数据目录与日志目录
  2. runtime.database.initialize()                   # 建表、校验连续历史、执行 v11–v39、刷默认数据与触发器
  3. runtime.auth_service.synchronize_builtin_permissions()
  4. runtime.start_sidecar_recovery()                # 若挂有 SidecarRecovery：对账中断采集或确认空闲后置 ready
     └─ 若 recovery 非空，启动 refresh_recovery_state 后台任务（每 0.4s 刷新 idle/busy 状态）
  5. runtime.service.append_event("本地服务已启动")

退出阶段 (finally):
  1. 取消并等待 refresh_recovery_state 任务
  2. runtime.shutdown()                              # 关诊断会话、置 device_exit_gate、停采集与设备、关消息器
  3. runtime.service.append_event("本地服务已停止")
```

### Runtime 的依赖组织

- **无状态服务工厂**：每次调用按当前 `self.database` 组装新实例。需要跨模块协同时显式注入依赖，例如：
  - `methods_service()` 注入 `DispersionService.archived_calibration_ids`；
  - `postprocessing_service()` 同时注入 `analysis_service()`、`methods_service()` 与 `AcquisitionRecordImporter()`；
  - `reports_service()` 注入 `SystemPrinters()`、`analysis_service()` 与 `result_migration_service()`。
- **3 个有状态单例**：`devices_service()`、`dispersion_service()`、`acquisition_service()` 通过 `_stateful_service()` 在 `_service_lock` 下懒加载，共享同一个 `device_exit_gate`（`threading.Event`）与 `device_ownership`（`DeviceOwnership`）。采集启动时通过 `_release_alignment()` 协调释放调光/对准占用；`disconnect_devices()` 与 `shutdown()` 在 `_shutdown_lock` 下串行停机。
- **事件广播**：`Runtime.publish()` 仅向 `event_subscribers` 推送 `category` 属于 `{"acquisition", "analysis", "import", "export"}` 的事件，队列满（`QueueFull`）时直接丢弃，避免慢消费者阻塞业务线程。

## 3. 双重认证、请求栅栏与错误协议

### 3.1 HTTP 与 WebSocket 门禁

```text
X-GeoSpectrum-Process-Key   → 证明请求来自本次桌面 Tauri 启动的 sidecar（runtime.process_key）
Authorization: Bearer <tok> → 证明当前用户身份与具体权限（AuthService.get_session）
```

两者**不能互相替代**：

- **HTTP**：`require_process_key` 中间件先用 `secrets.compare_digest()` 校验进程密钥（`OPTIONS` 预检除外），不匹配返回 `403 PROCESS_KEY_REQUIRED`；浏览器开发模式 `process_key` 为空时不启用该门禁，但路由层的 Bearer 认证依然生效。
- **更新栅栏**：挂有 `SidecarRecovery` 时，除 `GET/HEAD/OPTIONS` 外的请求在进入路由前调用 `recovery.begin_request()`（若正在更新返回 `409 update_in_progress`），在 `finally` 中 `end_request()`，防止准备更新期间并发写入。
- **WebSocket (`/ws/events`)**：`accept()` 后依次检查进程密钥（支持请求头 `X-GeoSpectrum-Process-Key` 或查询参数 `process_key`，失败关闭码 `4403`）、查询参数 `access_token`（失败 `4401`）以及权限 `runtime-events.read`（失败 `4403`），随后发送 `{"type": "ready", "api_version": "v1"}`。

### 3.2 路由职责与统一错误格式

`api/<module>.py` 中的每个路由原则上只做四件事：解析 Pydantic 输入、`Depends(require_permission(...))` 鉴权、调用服务方法、用 `translate_errors(...)` 把显式列出的 `DomainError` 子类转为 `HTTPException`。

- `RequestValidationError` 被统一格式化为 HTTP 422：

```json
{
  "detail": {
    "code": "request_validation_failed",
    "message": "输入数据无效，请检查字段格式和范围",
    "errors": [{ "field": "name", "code": "string_too_short" }]
  }
}
```

- `DomainError` 的 `detail()` 输出 `{"code": ..., "message": ..., "details": ...}`，`status_code` 默认 `422`。未在 `translate_errors(...)` 中列出的意外异常不会被吞掉，直接交给框架处理。

### 3.3 清单绑定与响应契约

`register_api()` 在应用装配期做 4 项静态检查，任意一项失败即阻止启动：

1. `validate_manifests(registered_manifests())` 通过。
2. `manifest.key` 集合与 `_MODULE_ROUTERS` 的键集合完全一致（当前 16 个模块键：`core`、`about-diagnostics`、`auth`、`methods`、`legacy-migration`、`sample-queues`、`spectrum-migration`、`result-migration`、`spectrum-viewer`、`devices`、`dispersion`、`acquisition`、`analysis`、`postprocessing`、`reports`、`maintenance`）。其中 `core` 绑定 `system_router` + `events_router`，`about-diagnostics` 绑定 `about_router` + `deployment_access_router`，`devices` 绑定 `devices_router` + `mercury_calibration_router`，`acquisition` 绑定 `acquisition_router` + `hardware_acquisition_router`。
3. 每个声明了 `diagnostic_path` 的模块都存在对应的 `GET` 路由。
4. 不存在重复的 `(METHOD, path)`（含 `WEBSOCKET`）。

此外，[`tools/generate_manifest.py`](../../app/tools/generate_manifest.py) 生成 `app/manifest.generated.json` 与 `app/frontend/src/manifestPages.generated.ts`；[`tools/generate_api_contract.py`](../../app/tools/generate_api_contract.py) 从 OpenAPI 抽取标有 `x-geospectrum-contract: true` 的核心 2xx 响应，生成 `coreResponses.schema.json` 与 `coreResponses.generated.ts`，并在前端构建时检测漂移及破坏性变更。

## 4. SQLite 连接、事务与后台检查点

`Database.connect()` 为每个连接固定启用：

- `check_same_thread=False`（配合 `row_factory = sqlite3.Row`）
- `PRAGMA foreign_keys = ON`
- `PRAGMA journal_mode = WAL`
- `PRAGMA busy_timeout = 5000`

并发控制边界：

- `read()`：打开连接并在退出时关闭，无进程级写锁（WAL 下允许并发读）。
- `write(*, background_checkpoint: bool = False)`：持有进程级 `self._write_lock`，正常返回 `commit()`、异常 `rollback()`。业务表、审计记录和运行消息应尽量在同一短事务内提交。
- 当 `background_checkpoint=True`（如大批量导入）时，仅在连接级设置 `PRAGMA wal_autocheckpoint = 0`，事务**提交边界不变**；提交后把连接交给全局单线程执行器 `_checkpoints` 执行 `PRAGMA wal_checkpoint(PASSIVE)` 并关闭。关机阶段若线程池拒绝提交，则在当前线程直接关闭连接。

## 5. Schema 初始化与 v11–v39 迁移清单

`Database.initialize()` 在持有 `_write_lock` 时执行以下流程：

```text
initialize()
  ├─ _initialization_versions():
  │    ├─ current > SCHEMA_VERSION (39)           → 拒绝启动 (OperationalError)
  │    ├─ not contiguous_schema_history(versions) → 拒绝启动（须先经 upgrade.py 修复开发标记）
  │    └─ 12 in versions 且存在旧 points_json 列  → 拒绝启动（须经 upgrade.py 副本升级）
  ├─ 若 SCHEMA_VERSION (39) 已存在 → 仅执行 initialize_defaults()（按 DEFAULTS_SHA256 决定是否重写种子，但总是调用 _refresh_help()）
  ├─ 若任一待执行迁移标记了 requires_foreign_keys_off=True（当前为 v25）→ 先执行 PRAGMA foreign_keys = OFF
  ├─ BEGIN IMMEDIATE（单一原子事务）
  │    ├─ 二次检查 _initialization_versions()（防止并发初始化竞争）
  │    ├─ create_baseline()，若未记录则写入 schema_migrations(version=10)
  │    ├─ 按 migrations/__init__.py 顺序执行未应用的 v11–v39，每步写入 schema_migrations
  │    ├─ initialize_defaults(connection, now, force=True) + install_triggers()
  │    ├─ 更新 app_metadata(schema_version='39', app_name='GeoSpectrum') 并删除 builtin_roles_sha256
  │    └─ 若曾关闭外键：执行 PRAGMA foreign_key_check，有错则抛 IntegrityError 回滚
  └─ 退出上下文自动提交（异常回滚）
```

> 关键区别：`upgrade.py`（桌面 sidecar 启动前调用）处理旧版快照备份、早期开发库单一标记修复（v12–v16）及旧 JSON 帧迁移；`db.py` 只接受连续、干净的历史记录。详见 [21 Tauri 与发布链](21_Tauri与发布链.md)。

### v11–v39 显式迁移总表

所有迁移文件位于 `app/backend/migrations/`，登记顺序以 [`migrations/__init__.py`](../../app/backend/migrations/__init__.py) 为准：

| 版本 | 逻辑归属键 | 迁移文件 | 主要内容 |
|---|---|---|---|
| v10 | `baseline` | [`baseline.py`](../../app/backend/migrations/baseline.py) | S10 及以前基线表、索引及前置兼容结构 |
| v11 | `devices` | [`v11_devices.py`](../../app/backend/migrations/v11_devices.py) | 校验 `device_profiles` 基线表存在 |
| v12 | `dispersion` | [`v12_dispersion.py`](../../app/backend/migrations/v12_dispersion.py) | 校验色散表并将历史 `points_json` 帧转换为压缩二进制存储 |
| v13 | `acquisition` | [`v13_acquisition.py`](../../app/backend/migrations/v13_acquisition.py) | 校验 `acquisition_*` 相关基线表存在 |
| v14 | `hardware_acquisition` | [`v14_hardware_acquisition.py`](../../app/backend/migrations/v14_hardware_acquisition.py) | 校验 `hardware_*` 转角采集相关表存在 |
| v15 | `mercury_calibration` | [`v15_mercury_calibration.py`](../../app/backend/migrations/v15_mercury_calibration.py) | 校验 `mercury_*` 汞灯校准相关表存在 |
| v16 | `analysis` | [`v16_analysis.py`](../../app/backend/migrations/v16_analysis.py) | 校验 `analysis_*` 基础分析表存在 |
| v17 | `analysis_quality_curves` | [`v17_analysis_quality_curves.py`](../../app/backend/migrations/v17_analysis_quality_curves.py) | 校验分析质控与标准曲线表存在 |
| v18 | `postprocessing` | [`v18_postprocessing.py`](../../app/backend/migrations/v18_postprocessing.py) | 校验 `postprocessing_*` 相关表存在 |
| v19 | `reports` | [`v19_reports.py`](../../app/backend/migrations/v19_reports.py) | 校验 `reports` / 报告导出与模板表存在 |
| v20 | `maintenance` | [`v20_maintenance.py`](../../app/backend/migrations/v20_maintenance.py) | 校验维护与帮助主题相关表存在 |
| v21 | `calibration_metadata` | [`v21_calibration_metadata.py`](../../app/backend/migrations/v21_calibration_metadata.py) | 新增 `dispersion_calibration_metadata`；添加队列项引用保护触发器 |
| v22 | `contract_samples` | [`v22_contract_samples.py`](../../app/backend/migrations/v22_contract_samples.py) | 新增 `sample_queue_options`、`acquisition_task_options`、`acquisition_sample_disposals` 及不可变/分析引用守卫触发器 |
| v23 | `contract_closure` | [`v23_contract_closure.py`](../../app/backend/migrations/v23_contract_closure.py) | 新增 `acquisition_management_tasks`、`hardware_exposure_frames`、`hardware_exposure_results` 等合同闭环表 |
| v24 | `acquisition` | [`v24_acquisition_turns.py`](../../app/backend/migrations/v24_acquisition_turns.py) | 新增 `acquisition_turn_tasks`、`acquisition_turn_frames` 等转角采集证据表 |
| v25 | `hardware_acquisition` | [`v25_manual_turns.py`](../../app/backend/migrations/v25_manual_turns.py) | `hardware_tasks` 增加 `execution_mode`（`automatic`/`manual`）与不可变触发器；重建 `hardware_plan_steps` 允许 `wavelength_nm` 为空（标记 **`requires_foreign_keys_off = True`**） |
| v26 | `dispersion` | [`v26_dispersion_locate_anchor.py`](../../app/backend/migrations/v26_dispersion_locate_anchor.py) | `dispersion_task_lines` 增加 `locate_anchor_position` 稳定寻峰原点 |
| v27 | `capture_context` | [`v27_capture_context.py`](../../app/backend/migrations/v27_capture_context.py) | 新增 `device_runtime_state`、`sample_queue_runtime_state` 持久化选择上下文 |
| v28 | `postprocessing` | [`v28_prepared_import.py`](../../app/backend/migrations/v28_prepared_import.py) | 新增 `postprocessing_prepared_targets` 准备输出集合与源色散工作副本 |
| v29 | `devices` | [`v29_bluetooth_hidden.py`](../../app/backend/migrations/v29_bluetooth_hidden.py) | 新增 `device_bluetooth_hidden` 隐藏设备清单 |
| v30 | `acquisition` | [`v30_sample_turn_bands.py`](../../app/backend/migrations/v30_sample_turn_bands.py) | 新增 `acquisition_turn_bands` 角度限定光谱段表 |
| v31 | `analysis` | [`v31_analysis_numbering.py`](../../app/backend/migrations/v31_analysis_numbering.py) | `analysis_qc_decisions` 增加 `sample_group_position`；新增 `analysis_curve_results_numbered` |
| v32 | `capture_context` | [`v32_capture_disposals.py`](../../app/backend/migrations/v32_capture_disposals.py) | `acquisition_tasks`/`dispersion_tasks` 增加 `discarded_at` 软移除字段；增加准备集合保护触发器 `acquisition_disposals_prepared_guard` |
| v33 | `acquisition` | [`v33_acquisition_monitoring.py`](../../app/backend/migrations/v33_acquisition_monitoring.py) | 新增 `acquisition_monitoring_state`、`acquisition_monitoring_decisions` 及不可变/单调确认的 `acquisition_attempt_frames` 触发器 |
| v34 | `devices` | [`v34_device_ccd_drift.py`](../../app/backend/migrations/v34_device_ccd_drift.py) | `device_profiles` 增加 `allow_ccd_drift_um`（200–500 整数，默认 300） |
| v35 | `analysis` | [`v35_analysis_calibration.py`](../../app/backend/migrations/v35_analysis_calibration.py) | `analysis_runs` 增加 `measurement_calibration_json` |
| v36 | `spectrum-viewer` | [`v36_spectrum_sample_numbers.py`](../../app/backend/migrations/v36_spectrum_sample_numbers.py) | 新增 `spectrum_viewer_sample_numbers` 可编辑样号标签表 |
| v37 | `acquisition` | [`v37_saved_capture_positions.py`](../../app/backend/migrations/v37_saved_capture_positions.py) | 新增 `acquisition_saved_line_positions`（按 `(sample_id, turn_index)` 存保存的谱线位置 JSON，与不可变原始光谱分离） |
| v38 | `acquisition` | [`v38_capture_sample_numbers.py`](../../app/backend/migrations/v38_capture_sample_numbers.py) | 新增 `acquisition_sample_numbers`（采集边界确认样号），并将 `v36` 中 `record_key LIKE 'sample:%'` 的记录迁入，分组标记为 `'legacy:task:' \|\| s.task_id` |
| v39 | `acquisition` | [`v39_sample_list.py`](../../app/backend/migrations/v39_sample_list.py) | 新增 `acquisition_sample_list` 保存样品顺序和隐藏状态，`acquisition_saved_line_positions` 增加 `inherited_from_sample_id` 记录继承线位的来源样品 |

## 6. 不可变触发器与现实边界

### 6.1 触发器保护矩阵

[`migrations/defaults.py`](../../app/backend/migrations/defaults.py) 中的 `install_triggers()` 安装了两类触发器：

- **`IMMUTABLE_TABLES` 全表禁止 UPDATE/DELETE（共 25 张）**：
  - 方法与校准：`method_versions`、`method_calibration_bindings`
  - 采集与色散：`acquisition_sample_bands`、`dispersion_task_frames`
  - 分析链路：`analysis_line_results`、`analysis_interventions`、`analysis_qc_decisions`、`analysis_qc_snapshots`、`analysis_curve_actions`、`analysis_curve_adjustment_sets`、`analysis_curve_snapshots`、`analysis_curve_results`、`analysis_result_merges`、`analysis_curve_print_jobs`
  - 后处理与报告：`postprocessing_conversion_runs`、`postprocessing_recalculation_runs`、`postprocessing_exports`、`report_exports`
  - 硬件转角与汞灯：`hardware_traces`、`hardware_decisions`、`mercury_frames`、`mercury_alignment_versions`、`mercury_traces`
  - 维护审计：`maintenance_backups`、`maintenance_operations`
- **细粒度条件/契约触发器（10 组）**：已发布的 `dispersion_calibration_versions` 禁止改删、`acquisition_frames` 原始载荷不可改、`dispersion_task_frames` 插入前 zlib/哈希契约检查、已定稿 `acquisition_samples` 禁止删除、`reports` 模型字段不可改与禁止删除、`hardware_frames` 原始载荷不可改与禁止删除、`hardware_plan_steps` 核心转角计划不可改、`mercury_reference_lines` 物理事实不可改、`mercury_session_lines` 选线核心不可改。

此外，`v21`、`v22`、`v25`、`v32`、`v33` 也在各自迁移中安装了业务守卫触发器（如样号处置不可变、已分析/已入准备集合的样品禁止处置、`execution_mode` 不可变、尝试帧 `accepted` 单调递增）。

### 6.2 集中 Schema 的逻辑所有权与避坑点

- **集中物理定义 vs 逻辑所有权**：当前由 `db.py` 调度、`migrations/` 集中定义物理结构，并未拆成各模块独立迁移文件。但跨模块读取仍应通过所属模块的公开服务或只读查询完成。[`test_module_boundaries.py`](../../app/tests/test_module_boundaries.py) 会检查运行时导入、公共入口、循环依赖与字面量 SQL 的表归属（无法覆盖动态拼接 SQL）。
- **禁止原地改义已发布迁移**：新增表或字段时须按下一版本号新增迁移文件 并在 `migrations/__init__.py` 更新 `SCHEMA_VERSION` 与 `MIGRATIONS`；禁止在迁移里调用 `connection.executescript()`（会隐式提交破坏原子性），应使用 `migrations/sql.py` 的 `_execute_sql_script()`。
- **禁止绕过触发器**：遇到 `ABORT` 报错时应走版本化/新快照写入入口，绝不要删除或跳过触发器。
- **默认数据指纹**：修改 `defaults.py` 中的 `REPORT_TEMPLATE`、`CCD_LAYOUT`、`DEFAULT_CALIBRATION`、`SIMULATOR_PROFILE`、`MERCURY_LINES` 等会改变 `DEFAULTS_SHA256`，触发下次启动重刷；修改帮助文案则始终由 `_refresh_help()` 同步并自动停用 `HELP_TOPIC_ALIASES` 中的旧别名。

## 7. 修改自检清单与验证命令

### 修改自检

- [ ] 新增/修改 API 路由后：确认模块键已在 `_MODULE_ROUTERS` 对齐，`diagnostic_path` 对应 GET 存在，且没有业务规则只留在 `api/*.py`。
- [ ] 修改带 `x-geospectrum-contract` 的核心响应后：运行 `python tools/generate_api_contract.py --write` 并检查无破坏性变更。
- [ ] 修改模块清单或导航入口后：运行 `python tools/generate_manifest.py` 更新 `manifest.generated.json` 与 `manifestPages.generated.ts`。
- [ ] 新增数据库迁移后：同时验证全新数据库初始化和旧版本（如 v37/v38）升级至当前版本；若重建表涉及外键，显式设置 `requires_foreign_keys_off = True`。

### 验证命令

```powershell
cd app
python -m pytest -p no:cacheprovider tests/test_api.py tests/test_schema_migrations.py
python -m pytest -p no:cacheprovider tests/test_auth.py tests/test_architecture.py tests/test_module_boundaries.py
python tools/generate_manifest.py --check
python tools/generate_api_contract.py --check
```

---
← 上一篇：[19 前端架构](19_前端架构.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[21 Tauri 与发布链](21_Tauri与发布链.md) →
