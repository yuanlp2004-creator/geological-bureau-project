# 运行基础模块导读（`core`）

> `core` 提供所有业务模块共同依赖的本地运行基础：启动期路径配置、单应用 `Runtime` 服务装配、健康检查、软件设置、结构化运行事件与 JSONL 日志、以及工作台概览入口。它不负责用户认证、具体业务数据或桌面进程（Tauri/sidecar）生命周期管理。

| 维度 | 内容 |
| --- | --- |
| **清单键** | `core`（定义于 [`CORE_MANIFEST`](../../app/backend/modules/manifest.py#L88-L112)） |
| **对应步骤** | 系统运行基础与工作台入口（`workspace.overview`） |
| **后端入口** | [`config.py`](../../app/backend/config.py)、[`runtime.py`](../../app/backend/runtime.py)、[`services.py`](../../app/backend/services.py)、[`api/system.py`](../../app/backend/api/system.py)（`/health`、`/api/v1/settings`、`/api/v1/logs`） |
| **前端入口** | [`WorkspacePage.tsx`](../../app/frontend/src/pages/workspace/WorkspacePage.tsx)、[`WorkspaceMessages.tsx`](../../app/frontend/src/components/WorkspaceMessages.tsx)、[`SoftwareParameters.tsx`](../../app/frontend/src/pages/devices/SoftwareParameters.tsx)、[`MaintenancePage.tsx`](../../app/frontend/src/pages/maintenance/MaintenancePage.tsx) |
| **核心数据表** | `app_metadata`、`app_settings`、`runtime_events`、`audit_events` |
| **核心验证测试** | [`test_config.py`](../../app/tests/test_config.py)、[`test_api.py`](../../app/tests/test_api.py)、[`test_architecture.py`](../../app/tests/test_architecture.py) |

---

## 1. 模块定位与边界

- **主要职责**：
  - 管理显式或默认的本地数据目录、数据库路径与日志文件路径。
  - 通过 `Runtime` 装配当前 FastAPI 应用实例的全部服务、异步事件订阅队列与设备退出门禁。
  - 提供 `/health` 健康检查、`app_settings` 分类验证与持久化、以及面向状态反馈的 `runtime_events` + `logs/runtime.jsonl`。
- **权限与审计动作**（见 [`CORE_MANIFEST`](../../app/backend/modules/manifest.py#L97-L98)）：
  - 权限：`settings.read`、`settings.write`、`runtime-events.read`、`runtime-events.write`。
  - 审计动作：`settings.update`、`settings.reset`、`runtime_event.create`、`runtime_event.clear`。
- **明确边界**：
  - 不负责账户登录与会话鉴权（见 [`03 身份与审计`](03_身份与审计_auth.md)）。
  - 不提供独立的全局“设置页”组件；软件设置分散在真实业务归属页中编辑或读取（例如分析软件参数在 [`SoftwareParameters.tsx`](../../app/frontend/src/pages/devices/SoftwareParameters.tsx)，备份目录在 [`MaintenancePage.tsx`](../../app/frontend/src/pages/maintenance/MaintenancePage.tsx)）。
  - 运行事件（`runtime_events`）面向操作反馈，审计事件（`audit_events`）面向责任追踪；清空运行消息不会删除审计记录。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 环境配置 | [`app/backend/config.py`](../../app/backend/config.py) | `AppConfig` 解析 `SPECTRUM_DATA_DIR` / `LOCALAPPDATA` / `GEOSPECTRUM_ACTIVATION_PUBLIC_KEY`，派生 SQLite 与日志路径 |
| 运行容器 | [`app/backend/runtime.py`](../../app/backend/runtime.py) | `Runtime` 持有单应用 `Database`、`AppService`、`AuthService`、设备归属权与停机/恢复协调，不含 FastAPI 导入 |
| 依赖注入 | [`app/backend/api/dependencies.py`](../../app/backend/api/dependencies.py) | `get_runtime()` 从 `connection.app.state.runtime` 提取当前容器 |
| 核心服务 | [`app/backend/services.py`](../../app/backend/services.py) | `AppService` 实现 `get_settings()`、`update_settings()`、`reset_settings()`、`append_event()`、`_redact()`、`health()` |
| 请求模型 | [`app/backend/schemas/system.py`](../../app/backend/schemas/system.py) | `HealthResponse`、各 `Settings*` / `*Patch` 严格校验模型、`RuntimeEventCreate` |
| API 路由 | [`app/backend/api/system.py`](../../app/backend/api/system.py) | `/health`、`/api/v1/settings`、`/api/v1/settings/reset`、`/api/v1/logs`（别名 `/api/v1/events`） |
| 模块清单 | [`app/backend/modules/manifest.py`](../../app/backend/modules/manifest.py) | `CORE_MANIFEST` 声明权限、审计动作、能力与 `workspace.overview` 导航 |
| 前端工作台 | [`app/frontend/src/pages/workspace/WorkspacePage.tsx`](../../app/frontend/src/pages/workspace/WorkspacePage.tsx) | 展示本地服务在线状态、当前方法、模块数量、设备通道与快捷入口 |
| 前端消息区 | [`app/frontend/src/components/WorkspaceMessages.tsx`](../../app/frontend/src/components/WorkspaceMessages.tsx) | 运行消息按状态筛选、多选、复制、导出与清空（受 `runtime-events.write` 控制） |
| 前端设置入口 | [`app/frontend/src/pages/devices/SoftwareParameters.tsx`](../../app/frontend/src/pages/devices/SoftwareParameters.tsx) | 通过 `api.settings` / `api.saveSettings` 编辑 `analysis` 组软件参数（测量信息、监控谱带、暂停等待与空白传输时间） |
| 前端备份目录读取 | [`app/frontend/src/pages/maintenance/MaintenancePage.tsx`](../../app/frontend/src/pages/maintenance/MaintenancePage.tsx) | 加载时读取 `settings.directories.backups` 作为默认备份目录 |
| 自动化测试 | [`app/tests/test_config.py`](../../app/tests/test_config.py) / [`app/tests/test_api.py`](../../app/tests/test_api.py) / [`app/tests/test_architecture.py`](../../app/tests/test_architecture.py) | 覆盖配置路径派生、设置读写与健康检查接口、模块清单与依赖边界 |

## 3. 核心对象与数据表

### 两类配置区分

- **启动期环境配置（`AppConfig`）**：决定 `geospectrum.sqlite3`、`logs/runtime.jsonl` 的实际路径与激活公钥（`GEOSPECTRUM_ACTIVATION_PUBLIC_KEY`）。
- **用户软件设置（`app_settings`）**：由 `AppService` 按 `group.name` 扁平存储 JSON 值。修改用户设置**不会**重新定位已经打开的数据库。

### `DEFAULT_SETTINGS` 8 个分组与冻结项

| 分组 | 可编辑性 | 说明 |
| --- | --- | --- |
| `directories` | 可编辑 | `data`、`methods`、`samples`、`exports`、`backups` 默认相对目录 |
| `logging` | **已冻结** | 列入 `FIXED_SETTING_NAMES`；保留 API 形状兼容旧客户端，运行时固定使用默认值 |
| `display` | **部分冻结** | `theme`、`density`、`show_status_bar` 已冻结（主题等界面偏好由前端管理）；`screen_width_mm`、`screen_resolution_px` 仍可编辑 |
| `printing` | 可编辑 | 纸张、方向、边距、每行元素数、每页样品数、默认打印机等 |
| `time` | **已冻结** | 保留 API 形状兼容旧客户端，运行时固定使用默认值（`Asia/Shanghai`） |
| `analysis` | 可编辑 | 由 `SettingsAnalysis` 定义，前端在 `SoftwareParameters.tsx` 中维护 |
| `intensity_output` | 可编辑 | 由 `SettingsIntensityOutput` 定义 |
| `preliminary` | 可编辑 | 由 `SettingsPreliminary` 定义；摄谱流程通过 `save_preliminary_conditions()` 按独立权限保存 |

### 核心数据表

- `app_metadata`：schema 版本与应用级元数据（如内置角色指纹）。
- `app_settings`：`key`（如 `analysis.wait_time_ms`）、`value_json`、`updated_at`。
- `runtime_events`：`category`、`severity`、`message`、`details_json`、`correlation_id`、`created_at`。
- `audit_events`：记录 `settings.update`、`settings.reset`、`runtime_event.create`、`runtime_event.clear` 等不可编辑审计记录。

## 4. 主流程与关键机制

```text
HTTP 请求 -> api/system.py -> Depends(get_runtime)
  │
  ├─ GET /health ──────────────> AppService.health() -> SELECT 1 & MAX(version) FROM schema_migrations
  │
  ├─ GET /api/v1/settings ─────> AppService.get_settings()
  │                                └─ 默认值副本 -> 覆盖 app_settings(跳过冻结项/未知键) -> Pydantic 逐组校验(非法字段内存回退默认值)
  │
  ├─ PATCH /api/v1/settings ───> SettingsPatch 校验 -> 单事务写入 app_settings + audit_events('settings.update', 脱敏)
  │                                └─ 非外部事务时 append_event('软件设置已保存')
  │
  └─ POST/DELETE /api/v1/logs ─> append_event() / clear_events()
                                   ├─ 写入 runtime_events (+ 可选 audit_events)
                                   ├─ _append_file_log(): 按固定阈值过滤 -> _redact() -> 轮转 -> 写入 runtime.jsonl
                                   └─ Runtime.publish() 推送给订阅队列 (仅 acquisition/analysis/import/export)
```

### 关键步骤说明

1. **设置读取与回退**：`get_settings()` 跳过未知键、非法 JSON 及 `FIXED_SETTING_NAMES` 中已冻结字段；若 `model_validate()` 失败，仅将出错的顶层字段在**内存**中回退为 `DEFAULT_SETTINGS[group][name]` 后重新校验，不删除数据库行、也不写审计。
2. **设置原子更新**：`update_settings()` 先校验未知分组与字段，再在单个写事务中更新 `app_settings` 并写入脱敏后的 `settings.update` 审计事件；支持传入外部 `connection` 参与调用方事务（如 `save_preliminary_conditions()`）。
3. **运行事件与文件日志**：`append_event()` 总是先落库 `runtime_events`；若提供 `audit_action` 则同事务写入 `audit_events`。随后 `_append_file_log()` 使用 `DEFAULT_SETTINGS["logging"]` 的级别、大小上限（`max_bytes`）与保留天数（`retention_days`）过滤、递归脱敏（匹配 `password|passwd|token|secret|authorization|api[_-]?key|private[_-]?key` 与 `Bearer ...`）、执行单文件轮转（`.jsonl.1`）并清理过期归档。
4. **健康检查**：`health()` 仅验证 `SELECT 1` 与 `schema_migrations` 最大版本号，返回 `status`、`app`、`version`、`schema_version`、`database`、`uptime_seconds`；不代表业务模块或真实硬件已就绪。

## 5. 关键约束与避坑点

- **不要假设存在 `SettingsPage.tsx`**：设置项由各归属页直接调用 `/api/v1/settings` 维护；前端工作台仅负责状态概览和消息面板。
- **区分 `FIXED_SETTING_NAMES`**：修改 `logging`、`time` 或 `display.theme/density/show_status_bar` 的数据库记录不会改变后端行为，且 `_append_file_log()` 直接读取 `DEFAULT_SETTINGS["logging"]`。
- **事务边界与 `Runtime.publish()`**：`publish()` 只向内存订阅队列推送 `category` 为 `acquisition`、`analysis`、`import`、`export` 的事件；普通 `action`/`system` 事件依赖前端轮询 `/api/v1/logs`（工作台显示 1.5 秒刷新）。
- **脱敏要求**：新增设置字段或运行事件 `details` 时，确保凭据、令牌等敏感键名能被 `_redact()` 命中，不得明文落入 `runtime.jsonl` 或 `audit_events`。
- **单应用容器**：不要在路由或服务中引入全局单例；统一通过 `get_runtime` 获取 `app.state.runtime`。

## 6. 推荐阅读顺序与修改自检

### 推荐阅读顺序

`AppConfig`（`config.py`）→ `Runtime`（`runtime.py`）→ `DEFAULT_SETTINGS` / `FIXED_SETTING_NAMES` → `get_settings()` → `update_settings()` → `_redact()` / `_append_file_log()` → `append_event()` → `health()` → `api/system.py` → `WorkspacePage.tsx` / `WorkspaceMessages.tsx` / `SoftwareParameters.tsx`。

### 修改自检清单

- [ ] 新增设置字段是否同步更新了 `DEFAULT_SETTINGS`、`schemas/system.py` 对应模型、前端类型与归属页面。
- [ ] 非法值或未知键是否按预期被拒绝，且不会发生部分写入或误记成功审计。
- [ ] 敏感信息是否会被 `_redact()` 正确掩码，不会进入 `runtime.jsonl` 或 `audit_events`。
- [ ] 外部事务调用 `update_settings(..., connection=...)` 时是否避免重复发 `action` 运行事件。
- [ ] 文档与代码引用是否使用相对路径且文件真实存在。

最小验证命令（在 `app/` 目录下执行）：

```powershell
pytest tests/test_config.py tests/test_api.py tests/test_architecture.py
```

---

[返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[02 关于与诊断](02_关于与诊断_about-diagnostics.md) →
