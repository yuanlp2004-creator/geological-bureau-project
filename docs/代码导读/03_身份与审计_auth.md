# 身份与审计模块导读（`auth`）

> `auth` 负责首次管理员初始化、本地账户与角色管理、Argon2id 密码校验、进程内 Bearer 会话以及不可编辑的审计事件查询。桌面端可通过当前 Windows 用户保护的票据恢复登录，全程不需要联网。

| 维度 | 内容 |
| --- | --- |
| **清单键** | `auth`（定义于 [`AUTH_MANIFEST`](../../app/backend/modules/manifest.py#L133-L159)） |
| **对应步骤** | 首次初始化、本地登录、用户与角色授权（`system.users`）及兼容审计查询 API |
| **后端入口** | [`auth.py`](../../app/backend/auth.py)、[`audit.py`](../../app/backend/audit.py)、[`api/dependencies.py`](../../app/backend/api/dependencies.py)、[`api/auth.py`](../../app/backend/api/auth.py) |
| **前端入口** | [`AuthForm.tsx`](../../app/frontend/src/pages/auth/AuthForm.tsx)、[`UsersPage.tsx`](../../app/frontend/src/pages/auth/UsersPage.tsx) |
| **核心数据表** | `users`、`roles`、`permissions`、`user_roles`、`role_permissions`、`audit_events`、`app_metadata` |
| **核心验证测试** | [`test_auth.py`](../../app/tests/test_auth.py)、[`test_api.py`](../../app/tests/test_api.py)、[`test_architecture.py`](../../app/tests/test_architecture.py) |

---

## 1. 模块定位与边界

- **主要职责**：
  - 配对桌面后端在启动时同步内置角色，为新库和已有库添加内置管理员 `spectrum`。根据 `app_metadata` 中的 `auth.builtin_administrator_id` 识别旧版内置账户 `1`，原位更新用户名和密码哈希，撤销旧桌面票据。有同名个人账户时保留原密码和角色，拒绝旧内置账户登录和恢复会话。
  - 登录页不提供密码重置。为兼容旧客户端保留的 `/api/v1/auth/reset-admin` 仍检查配对进程密钥和 Windows 本机管理员组身份，当前前端不调用它。
  - 登录后，`POST /api/v1/users/{user_id}/reset-password` 要求 `users.write` 权限及启用的系统管理员角色。按编号修改个人账户密码哈希、删除桌面自动登录授权并写入 `user.password.reset` 事件，事务提交后撤销目标会话。内置账号不可重置。响应和审计事件均不含密码或哈希。
  - 使用 Argon2id 保存密码哈希。桌面长期登录没有固定时限，普通浏览器会话有效期为 8 小时。
  - 维护四个内置角色与自定义角色的权限矩阵，在启动或升级后同步内置角色权限。
  - 提供只读审计查询接口 `/api/v1/audit` 与公共事务内审计写入辅助函数 `audit.record_event()`。
- **权限与审计动作**（见 [`AUTH_MANIFEST`](../../app/backend/modules/manifest.py#L142-L150)）：
  - 权限：`users.read`、`users.write`、`roles.write`、`audit.read`。
  - 审计动作：`bootstrap`、`login`、`user.admin.reset`、`user.create`、`user.permission.change`、`role.permission.change`、`role.permission.migrate`。
- **明确边界**：
  - 桌面进程密钥（`x-geospectrum-process-key`）是进程通信边界，不是用户会话。
  - 审计表没有编辑或删除 API；业务模块必须在自己的写事务内调用审计写入。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 核心服务 | [`app/backend/auth.py`](../../app/backend/auth.py) | `PASSWORD_HASHER`、`BUILTIN_ROLES`、`Session`、`AuthError`、`AuthService`（bootstrap/login/sync/users/roles/audit） |
| 审计辅助 | [`app/backend/audit.py`](../../app/backend/audit.py) | `existing_actor_id()`、`record_event()` 供业务模块在既有写事务中写入 `audit_events` |
| 权限依赖 | [`app/backend/api/dependencies.py`](../../app/backend/api/dependencies.py) | `get_runtime()`、`require_session()`、`require_permission()` |
| API 路由 | [`app/backend/api/auth.py`](../../app/backend/api/auth.py) | `/api/v1/auth/*`、`/api/v1/users`、`/api/v1/roles`、`/api/v1/audit`，并将 `AuthError` 转为 HTTP 状态码 |
| 请求模型 | [`app/backend/schemas/auth.py`](../../app/backend/schemas/auth.py) | `BootstrapRequest`、`LoginRequest`、`ResumeRequest`、`UserCreate`、`UserUpdate`、`RoleCreate`、`RoleUpdate` |
| 模块清单 | [`app/backend/modules/manifest.py`](../../app/backend/modules/manifest.py) | `AUTH_MANIFEST` 声明权限、审计动作与 `system.users` 导航 |
| 前端登录/初始化 | [`app/frontend/src/pages/auth/AuthForm.tsx`](../../app/frontend/src/pages/auth/AuthForm.tsx) | 处理首次管理员初始化与本机账户登录表单 |
| 前端用户与角色 | [`app/frontend/src/pages/auth/UsersPage.tsx`](../../app/frontend/src/pages/auth/UsersPage.tsx) | 账户列表、创建/启停用户、查看内置角色及账号仍在使用的历史角色。新用户须从四个内置角色中选择一个，默认选中分析员 |
| 桌面凭据 | [`desktop_login.py`](../../app/backend/desktop_login.py) 和 [`App.tsx`](../../app/frontend/src/App.tsx) | 本机登录票据的保护、恢复及清除 |
| 自动化测试 | [`app/tests/test_desktop_login.py`](../../app/tests/test_desktop_login.py) / [`app/tests/test_auth.py`](../../app/tests/test_auth.py) / [`app/tests/test_api.py`](../../app/tests/test_api.py) / [`app/tests/test_architecture.py`](../../app/tests/test_architecture.py) | 覆盖初始化、登录、会话吊销、内置角色同步、管理员保留约束与审计权限 |

## 3. 核心对象与数据表

### 密码、会话与内置角色

- **`PASSWORD_HASHER`**：Argon2id（`time_cost=3`、`memory_cost=65536`、`parallelism=2`、`hash_len=32`、`salt_len=16`）。`hash_password()` 拒绝少于 8 个字符的密码；`verify_password()` 捕获解析异常统一返回 `False`。
- **`Session`**：不可变 dataclass，包含 `user_id`、`username`、`roles`、`permissions`（`frozenset`）、`expires_at`（桌面长期登录为 `None`，普通登录为 8 小时后）。`AuthService.sessions` 只存放本进程的会话。重启后旧访问令牌失效。
- **桌面登录**　仅校验通过进程密钥的桌面服务接受长期登录。Windows DPAPI 以当前用户和安装启动目录保护随机票据，WebView 的本地存储仅持久保存加密票据。数据库的 `app_metadata` 存放校验值，绑定账号、密码哈希、更新时间及实际授权。恢复时重新读取权限并签发新访问令牌。主动退出清除票据并撤销校验值。
- **`BUILTIN_ROLES`**：
  - `system_administrator`：全部一方模块权限（含账户、角色、设置、维护、激活与远程支持）。
  - `method_administrator`：方法、谱线、旧方法迁移、色散校准及只读查看。
  - `analyst`：样品、谱图、摄谱、分析、质控、后处理与报告。
  - `read_only_auditor`：审计读取、结果/谱图/报告/维护只读及导出权限（不含 `maintenance.write`）。

### 核心数据表

- `users`：用户名、Argon2id 哈希、启用状态 `enabled`、时间戳。
- `roles`、`permissions`：角色与权限字典。
- `user_roles`、`role_permissions`：多对多关联表。
- `audit_events`：`actor_user_id`、`action`、`target_type`、`target_id`、`details_json`、`created_at`。
- `app_metadata` 保存内置角色指纹 `builtin_roles_sha256` 和各账号的桌面登录校验值 `auth.desktop_login.<用户编号>`。

## 4. 主流程与关键机制

```text
桌面启动 -> synchronize_builtin_permissions -> 如需要，在同一事务中写入内置账户、角色关联、内置标记及 user.create 事件
开发服务空库 -> GET /api/v1/auth/status (bootstrapped=false)
         -> POST /api/v1/auth/bootstrap -> 单事务创建首个用户 + 全部内置角色/权限 + user_roles + audit('bootstrap') + 指纹

密码重置 -> 系统管理员登录后，在“用户与权限”选择个人账户，提交 POST /api/v1/users/{user_id}/reset-password
         -> 只更新密码哈希和更新时间，撤销桌面票据并记录 user.password.reset。提交后撤销目标账户旧会话。

日常运行 -> POST /api/v1/auth/login -> 校验 enabled 与 Argon2id -> 生成 token_urlsafe(32) 写入内存 sessions -> audit('login')
桌面重开 -> POST /api/v1/auth/resume -> 核对恢复票据、账号、授权 -> 重新建立会话
         -> 业务请求 Header: Authorization: Bearer <token>
         -> api/dependencies.py: require_session() -> require_permission(key) -> 401 / 403 / 放行

权限变更 -> PATCH /api/v1/users/{id} 或 PATCH /api/v1/roles/{id}
         -> 事务内 _require_manager() 确保至少保留 1 个启用且同时拥有 users.write 与 roles.write 的账户
         -> 事务内删除受影响账号的桌面登录校验值，提交后 _revoke_users() 移除内存会话
         -> API 层调用 runtime.support_diagnostics.active_session() 触发远程诊断联动失效
```

### 关键机制说明

1. **内置角色同步（`synchronize_builtin_permissions()`）**：对比 `app_metadata.builtin_roles_sha256` 指纹和实际 `role_permissions` 集合；仅当存在差异时才在 `BEGIN IMMEDIATE` 事务内增删内置角色授权并记录 `role.permission.migrate` 审计，自定义角色授权不受影响。
2. **管理员保护（`_require_manager()`）**：停用用户或修改用户/角色权限时，若变更后系统中不再存在启用且同时具备 `users.write` 与 `roles.write` 的账户，直接抛出 `AuthError(409)` 并回滚事务。
3. **会话即时吊销**：`update_user()` 与 `update_role()` 在事务提交后立即调用 `_revoke_users()` 清除受影响用户的会话；`logout()`、`update_user()`、`update_role()` 在 API 层还会检查并关闭已失权的远程诊断会话。
4. **禁止修改内置角色**：`update_role()` 拒绝修改四个内置角色的描述或权限集合（返回 `422`）。

## 5. 关键约束与避坑点

- **前端布尔值不是安全边界**：`UsersPage.tsx` 中的 `canWriteUsers` 控制账号管理按钮显隐。路由使用 `require_permission()` 执行授权。角色写入接口保留兼容，桌面端不提供编辑功能。
- **HTTP 错误只在 API 层转换**：`AuthService` 抛出 `AuthError`（含 `status_code` 和 `detail`），不要在服务层直接导入或抛出 `HTTPException`。
- **禁止禁用自己**：`update_user()` 拒绝 `payload.enabled is False` 且 `user_id == actor_user_id`（返回 `422`）。
- **桌面内置管理员**　固定凭据可管理全部本机业务。登录和恢复都须校验启用状态及授权，独立服务拒绝该内置账户。Tauri 客户端不得把 Bearer 会话令牌写入磁盘。
- **业务审计事务一致性**：其他模块写审计时应复用 [`audit.py`](../../app/backend/audit.py) 的 `record_event(db, ...)`，确保审计与业务状态同提交、同回滚。

## 6. 推荐阅读顺序与修改自检

### 推荐阅读顺序

`BUILTIN_ROLES` → `Session` → `synchronize_builtin_permissions()` → `bootstrap()` → `sign_in()` / `resume()` → `_start_session()` → `get_session()` → `_require_manager()` / `_revoke_users()` → `api/dependencies.py` → `api/auth.py` → `audit.py` → `AuthForm.tsx` / `UsersPage.tsx`。

### 修改自检清单

- [ ] 密码、令牌及 `Authorization` 头是否绝不进入日志或 `audit_events`。
- [ ] 新增权限键是否同步注册到所属模块的 `ModuleManifest.permissions` 与必要的 `BUILTIN_ROLES`。
- [ ] 修改 `BUILTIN_ROLES` 后是否验证 `synchronize_builtin_permissions()` 能平滑迁移并记录审计。
- [ ] 禁用用户或修改角色后，旧会话与关联的远程诊断会话是否均立即失效。
- [ ] 主动退出后重开是否停留在登录页，旧票据是否已撤销。

最小验证命令（在 `app/` 目录下执行）：

```powershell
pytest tests/test_desktop_login.py tests/test_auth.py tests/test_api.py tests/test_architecture.py
```

---

← 上一篇：[02 关于与诊断](02_关于与诊断_about-diagnostics.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[04 方法谱线与打印](04_方法谱线与打印_methods.md) →
