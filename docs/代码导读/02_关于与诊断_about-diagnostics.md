# 关于软件、能力清单与诊断模块导读（`about-diagnostics`）

> `about-diagnostics` 负责对外提供软件版本/版权信息（`/about`）、前后端统一的模块能力与导航契约（`/api/v1/capabilities`）、只读本地诊断（`/api/v1/diagnostics`），以及离线激活与限时只读远程支持诊断。它不执行数据库修复、迁移或任何设备写入操作。

| 维度 | 内容 |
| --- | --- |
| **清单键** | `about-diagnostics`（定义于 [`ABOUT_MANIFEST`](../../app/backend/modules/manifest.py#L114-L131)） |
| **对应步骤** | 帮助菜单“关于软件”、系统能力发现、管理员诊断与部署访问管理 |
| **后端入口** | [`api/system.py`](../../app/backend/api/system.py)、[`api/module_diagnostics.py`](../../app/backend/api/module_diagnostics.py)、[`api/deployment_access.py`](../../app/backend/api/deployment_access.py)、[`modules/activation.py`](../../app/backend/modules/activation.py)、[`modules/support_diagnostics.py`](../../app/backend/modules/support_diagnostics.py) |
| **前端入口** | [`AboutPage.tsx`](../../app/frontend/src/pages/about/AboutPage.tsx)、[`DeploymentAccess.tsx`](../../app/frontend/src/pages/about/DeploymentAccess.tsx) |
| **核心数据表** | 无专属业务表；只读查询 `sqlite_master`、`schema_migrations`、`runtime_events` 及各模块清单声明表 |
| **核心验证测试** | [`test_api.py`](../../app/tests/test_api.py)、[`test_auth.py`](../../app/tests/test_auth.py)、[`test_architecture.py`](../../app/tests/test_architecture.py) |

---

## 1. 模块定位与边界

- **主要职责**：
  - **关于软件**：展示产品名称、版本与版权（依据开发合同归属“湖北华祥地质环境检测科技有限公司”），以及软件更新组件。
  - **能力契约**：从 `registered_manifests()` 输出全量模块、权限、审计动作和导航条目，作为前端导航的唯一事实来源。
  - **只读诊断**：检查 SQLite 元信息、清单表结构，并按需（`probe=true`）通过应用内 ASGI 传输探测各模块只读接口。
  - **离线激活与限时远程诊断**：提供基于 Ed25519 签名的离线授权管理，以及绑定当前操作员会话、只读回环监听的限时支持快照共享。
- **权限与审计动作**（见 [`ABOUT_MANIFEST`](../../app/backend/modules/manifest.py#L123-L124)）：
  - 权限：`about.read`、`activation.manage`、`support.manage`（诊断端点 `/api/v1/diagnostics` 另行要求 `maintenance.write`）。
  - 审计动作：`about.view`、`activation.install`、`support.open`、`support.refresh`、`support.close`。
- **明确边界**：
  - 诊断不会启动设备、不会写入业务数据，也不执行 `PRAGMA integrity_check`（常规诊断返回 `sqlite_integrity="unchecked"`）。
  - `enabled` 仅代表模块已注册构建，不代表真实硬件已就绪。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 模块清单 | [`app/backend/modules/manifest.py`](../../app/backend/modules/manifest.py) | `ModuleManifest`、`NavigationEntry`、`ABOUT_MANIFEST`、`registered_manifests()`、`validate_manifests()` |
| 系统 API | [`app/backend/api/system.py`](../../app/backend/api/system.py) | `/about`（别名 `/api/v1/about`）、`/api/v1/capabilities`、`/api/v1/diagnostics` |
| 模块探测 | [`app/backend/api/module_diagnostics.py`](../../app/backend/api/module_diagnostics.py) | `database_tables()`、`summarize_modules()`、`inspect_modules()` |
| 部署访问 API | [`app/backend/api/deployment_access.py`](../../app/backend/api/deployment_access.py) | `/api/v1/activation`、`/api/v1/support/session` 及 `require_activation()` 门禁辅助函数 |
| 离线激活服务 | [`app/backend/modules/activation.py`](../../app/backend/modules/activation.py) | `ActivationService` 管理 `activation-installation.id` / `activation.json` 与 Ed25519 验签 |
| 远程诊断服务 | [`app/backend/modules/support_diagnostics.py`](../../app/backend/modules/support_diagnostics.py) | `diagnostic_snapshot()` 脱敏快照、`SupportSession` 独立只读回环 HTTP 服务、`SupportDiagnostics` 会话管理 |
| 请求模型 | [`app/backend/schemas/system.py`](../../app/backend/schemas/system.py) | `AboutResponse`、`ModuleDiagnostic`、`DiagnosticsResponse`、`CapabilitiesResponse` |
| 前端关于页 | [`app/frontend/src/pages/about/AboutPage.tsx`](../../app/frontend/src/pages/about/AboutPage.tsx) | 展示软件名称/版本/版权、更新设置，并按权限挂载 `ActivationPanel` / `SupportPanel` |
| 前端部署面板 | [`app/frontend/src/pages/about/DeploymentAccess.tsx`](../../app/frontend/src/pages/about/DeploymentAccess.tsx) | 实现激活文件导入、安装标识展示、远程诊断开启/刷新/结束与一次性令牌展示 |
| 自动化测试 | [`app/tests/test_api.py`](../../app/tests/test_api.py) / [`app/tests/test_auth.py`](../../app/tests/test_auth.py) / [`app/tests/test_architecture.py`](../../app/tests/test_architecture.py) | 覆盖接口响应、权限边界与清单校验 |

## 3. 核心对象与数据表

### 三类核心系统响应

1. **`AboutResponse`**（`/about`、`/api/v1/about`，需要 `about.read`）：
   - 对所有拥有 `about.read` 的账号返回 `name`、`display_name`、`version`、`api_version`、`stage`、`description`、`copyright`。
   - 仅当会话同时包含 `maintenance.write` 时填充 `runtime`、`database`、`modules`、`license`、`build`；其他账号收到空值。
2. **`CapabilitiesResponse`**（`/api/v1/capabilities`）：
   - 直接由 `registered_manifests()` 转换生成，包含每个模块的 `key`、`version`、`title`、`api_prefix`、`route`、`enabled`、`permissions`、`audit_actions`、`navigation_entries`。
3. **`DiagnosticsResponse`**（`/api/v1/diagnostics?probe=false`，需要 `maintenance.write`）：
   - 返回 `database_path`、`runtime_log_path`、`schema_version`、`sqlite_integrity`（固定 `"unchecked"`）、`journal_mode`、`foreign_keys`、`event_count`、`manifest_valid`、`checked_at` 与 `modules` 列表。
   - `ModuleDiagnostic.status` 取值：`active`、`disabled`、`error`、`restricted`、`unchecked`。

### 离线激活与远程诊断文件/状态

- **激活文件**（位于 `AppConfig.data_dir`）：
  - `activation-installation.id`：UUID 格式安装标识。
  - `activation.json`：上限 4096 字节的 `{payload, signature}`，使用上下文 `b"GeoSpectrum activation v1\0"` 进行 Ed25519 验签。
  - 状态枚举：`unmanaged`、`pending`、`active`、`expired`、`invalid`、`configuration_error`。
- **远程支持快照**：仅保留固定类别中文文本及受控白名单字段（`source`、`event_type`、`stage`、`phase`、`code`），剥离原始消息文本、任意 `details`、操作者身份与 `correlation_id`。

## 4. 主流程与关键机制

```text
GET /api/v1/diagnostics?probe=true  (Require: maintenance.write)
  │
  ├─ read_database() [threadpool] ──> 读取 sqlite_master / journal_mode / foreign_keys / schema_version / event_count
  │
  ├─ summarize_modules() ───────────> 对比 manifest.diagnostic_tables；缺失则标 error，未启用标 disabled，其余标 unchecked
  │
  └─ inspect_modules() [probe=true]
       ├─ 仅转发 authorization 与 x-geospectrum-process-key 到 httpx.ASGITransport(app)
       ├─ 校对路由已注册 -> Semaphore(4) 并发 GET，单项 timeout=3s
       ├─ 状态判定: 401/403 -> restricted; 非200/超时/格式不符 -> error; 200且类型匹配 -> active
       └─ 按拓扑依赖顺序 _PROBE_ORDER 传播上游非 active 状态
```

### 远程支持诊断生命周期

1. **开启**（`POST /api/v1/support/session`，需要 `support.manage`）：先采集模块探测快照与最近 40 条脱敏运行事件，写入 `support.open` 审计，再在 `127.0.0.1:0`（随机回环端口）启动独立 `HTTPServer` 守护线程。
2. **有效期与联动失效**：有效期 `1~30` 分钟且不超过当前操作员会话过期时间；每次访问 `GET /api/v1/support/snapshot` 都校验 `Origin` 为空、`Authorization: Bearer <token>`（`compare_digest`）以及操作员会话是否仍有效且拥有 `support.manage`。
3. **刷新与关闭**：`POST /api/v1/support/session/refresh` 更新快照并记录 `support.refresh`；`DELETE /api/v1/support/session`、操作员登出、停机或用户/角色变更均会立即停止或使会话失效。

## 5. 关键约束与避坑点

- **关于页与诊断页权限分离**：普通用户（具备 `about.read`）打开关于页不会触发诊断或读取 `runtime`/`database`/`modules`；`/api/v1/diagnostics` 强制要求 `maintenance.write`，仅有 `maintenance.read` 的只读审计员会收到 403。
- **清单是单一事实来源**：前端导航缺少模块时，先核对 `/api/v1/capabilities` 与 `manifest.py`，不要在前端硬编码第二份模块列表。
- **诊断不等于完整性校验**：`/api/v1/diagnostics` 的 `sqlite_integrity` 固定返回 `"unchecked"`，避免日常查询阻塞数据库；实际完整性检查属于维护模块操作。
- **激活续期防回退**：`ActivationService.install()` 拒绝已过期文件及到期时间早于当前授权的续期文件；相同到期时间幂等返回 `changed=False` 且不重复写审计。
- **远程诊断一次性令牌**：`access_token` 仅在 `POST /api/v1/support/session` 创建响应中返回一次，带 `Cache-Control: no-store`；前端不持久化该令牌。

## 6. 推荐阅读顺序与修改自检

### 推荐阅读顺序

`ABOUT_MANIFEST`（`manifest.py`）→ `api/system.py`（`about` / `_capabilities` / `diagnostics`）→ `api/module_diagnostics.py` → `api/deployment_access.py` → `modules/activation.py` → `modules/support_diagnostics.py` → `AboutPage.tsx` / `DeploymentAccess.tsx`。

### 修改自检清单

- [ ] 新增模块诊断声明时，`diagnostic_path` 必须以 `/api/v1/`、`/health` 或 `/about` 开头且不能指向 `/api/v1/diagnostics`。
- [ ] 新诊断字段与远程快照不得泄露密码、令牌、进程密钥、原始消息或操作者身份。
- [ ] 版本信息变化时同步核对 `backend/__init__.py`、`AboutResponse` 与桌面端发布元数据。
- [ ] 修改 `Capability` 或诊断响应结构时同步前端 `api/index.ts` 与相关调用方。
- [ ] 文档仅使用相对路径且所有链接文件真实存在。

最小验证命令（在 `app/` 目录下执行）：

```powershell
pytest tests/test_api.py tests/test_auth.py tests/test_architecture.py
```

---

← 上一篇：[01 运行基础](01_运行基础_core.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[03 身份与审计](03_身份与审计_auth.md) →
