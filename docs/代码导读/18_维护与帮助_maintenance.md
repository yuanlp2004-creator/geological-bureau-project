# 18 维护与帮助模块导读（`maintenance`）

> **一句话定位**：`maintenance` 负责 SQLite 在线备份、备份校验、隔离恢复演练、数据库维护（WAL checkpoint / optimize / reclaim）、过期备份与运行日志/临时文件清理，以及离线帮助目录与错误码映射查询；**不负责**业务数据修复、自动覆盖主库或任意路径的文件递归清理。

## 速查卡片

| 清单键 | 对应步骤 | 后端入口 | 前端入口 | 核心数据表 | 核心验证测试 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `maintenance` | 备份、校验、整理、清理与离线帮助 | [`modules/maintenance.py`](../../app/backend/modules/maintenance.py)<br>[`modules/offline_help.py`](../../app/backend/modules/offline_help.py)<br>[`api/maintenance.py`](../../app/backend/api/maintenance.py) | [`MaintenancePage.tsx`](../../app/frontend/src/pages/maintenance/MaintenancePage.tsx)<br>[`HelpPage.tsx`](../../app/frontend/src/pages/help/HelpPage.tsx)<br>[`HelpArticle.tsx`](../../app/frontend/src/pages/help/HelpArticle.tsx) | `maintenance_backups`<br>`maintenance_operations`<br>`help_topics` | [`test_s20_maintenance.py`](../../app/tests/test_s20_maintenance.py) |

## 1. 模块定位与边界

在 [`manifest.py`](../../app/backend/modules/manifest.py) 中，`MAINTENANCE_MANIFEST` 声明了模块键 `maintenance`（路由 `/maintenance`，依赖 `core`、`auth`），包含三项权限（`maintenance.read`、`maintenance.write`、`help.read`）及两组导航入口：

- **备份与维护**（`system.maintenance`，页 `maintenance`）：当前 [`MaintenancePage.tsx`](../../app/frontend/src/pages/maintenance/MaintenancePage.tsx) 仅暴露「备份数据库」「整理数据库（`reclaim`）」「清理记录文件（`logs/cleanup`，30 天）」三项操作以及「备份记录 + 校验」列表。旧导读提到的 `SystemDiagnostics.tsx` 在当前代码库中**不存在**，恢复演练（`restore-rehearsal`）、`retention`、`checkpoint`、`optimize`、`temp/cleanup` 仅保留后端 API 兼容，不提供前端按钮。
- **离线帮助**（`help.offline`，页 `help`）：按 `DIRECT.CHM` 顺序组织离线手册，提供关键字与错误码检索、别名兼容和内置截图渲染。

**边界原则**：

- 先验证再操作；备份校验与恢复演练一律在只读/隔离副本上进行，绝不直接覆盖当前业务库。
- `cleanup_logs()` 与 `cleanup_temp()` 严格限定在配置目录与 `tmp` 子目录内，不允许接受任意路径。
- 帮助正文渲染只允许引用 [`helpIllustrations.ts`](../../app/frontend/src/pages/help/helpIllustrations.ts) 中预注册的图片键和 [`HelpArticle.tsx`](../../app/frontend/src/pages/help/HelpArticle.tsx) 内联白名单图标，禁止加载外部 URL 或任意本地文件。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| :--- | :--- | :--- |
| 契约清单 | [`modules/manifest.py`](../../app/backend/modules/manifest.py) | `MAINTENANCE_MANIFEST` 定义权限、审计动作、能力声明、诊断表及 `system.maintenance` / `help.offline` 导航项 |
| 业务服务 | [`modules/maintenance.py`](../../app/backend/modules/maintenance.py) | `MaintenanceService` 与 `MaintenanceError`：快照校验、在线备份、恢复演练、维护操作、清理与帮助检索 |
| 帮助内容 | [`modules/offline_help.py`](../../app/backend/modules/offline_help.py) | 36 篇 `HELP_TOPICS`、`HELP_TOPIC_ALIASES`（13 个旧 slug 别名）及 `LEGACY_SOURCES` |
| API 路由 | [`api/maintenance.py`](../../app/backend/api/maintenance.py) | `/api/v1/maintenance/*`、`/api/v1/backups/*`、`/api/v1/help/*` 路由与权限/错误转换 |
| 请求/响应模型 | [`schemas/maintenance.py`](../../app/backend/schemas/maintenance.py) | `BackupCreate`、`MaintenanceActionRequest`、`HelpTopicResponse` 参数校验 |
| 数据库网关 | [`db.py`](../../app/backend/db.py) | 进程级 `_write_lock`、WAL 模式、`foreign_keys = ON` 及 `read()` / `write()` 上下文 |
| 前端维护页 | [`MaintenancePage.tsx`](../../app/frontend/src/pages/maintenance/MaintenancePage.tsx) | 展示健康状态、备份目录选择、创建备份、整理数据库、清理日志及备份记录校验 |
| 前端帮助页 | [`HelpPage.tsx`](../../app/frontend/src/pages/help/HelpPage.tsx) | 章节折叠目录、搜索/错误码直达、正文联动 |
| 帮助渲染器 | [`HelpArticle.tsx`](../../app/frontend/src/pages/help/HelpArticle.tsx) | 受控 Markdown 子集解析（标题、列表、表格、`help:` 图片放大弹窗、`icon:` 内联图标） |
| 帮助配图索引 | [`helpIllustrations.ts`](../../app/frontend/src/pages/help/helpIllustrations.ts) | 映射 34 张打包在 `assets/help/*.png` 的静态配图及宽高 |
| 核心测试 | [`test_s20_maintenance.py`](../../app/tests/test_s20_maintenance.py) | 覆盖备份/校验/恢复演练、并发 `reclaim` 锁保护、`retention` 归属判定与帮助查询 |

## 3. 核心对象与数据表

### 核心类与异常

- `MaintenanceError`：携带 `code`、`message`、`status_code`（默认 `422`）和 `details`，经 `translate_errors(MaintenanceError)` 转换为统一 HTTP 错误响应。
- `MaintenanceService`：
  - `ENTITY_TABLES`：10 张关键业务表（`users`、`methods`、`method_versions`、`sample_queues`、`acquisition_tasks`、`acquisition_samples`、`analysis_runs`、`reports`、`report_exports`、`audit_events`），用于计数快照。
  - `SAMPLE_TABLES`：5 组 BLOB 采样列（`dispersion_task_frames.points_blob`、`acquisition_frames.points_blob`、`acquisition_sample_bands.mean_blob`、`hardware_frames.points_blob`、`mercury_frames.points_blob`），每表按 `rowid` 取前 5 条非空样本计算长度与 SHA-256。
  - `ERROR_TOPIC_PREFIXES`：16 组业务错误码前缀到帮助主题 `slug` 的映射规则（未命中时回落到 `errors`）。

### 核心数据表

- `maintenance_backups`：记录每次在线备份（`kind='online'`）的源/目标路径、`backup_sha256`、`byte_length`、`integrity`、`foreign_keys`、`entity_counts_json`、`blob_samples_json`、`retention_expires_at` 与 `status`。注：`source_sha256` 现为历史兼容列，写入空字符串（因为实时主库文件不包含已提交的 WAL 数据）。
- `maintenance_operations`：追加写入的维护操作日志（`operation`、`status`、`details_json`、`created_by`、`created_at`）。`status()` 返回最近 20 条记录。
- `help_topics`：启用态（`enabled=1`）离线帮助主题表；查询结果按 `offline_help.py` 中 `HELP_TOPICS` 的顺序排序。

### 关键 API 一览

- `GET /api/v1/maintenance/status`、`GET /api/v1/backups`（`maintenance.read`）
- `POST /api/v1/backups`、`POST /api/v1/backups/retention`、`POST /api/v1/backups/{backup_id}/verify`、`POST /api/v1/backups/{backup_id}/restore-rehearsal`（`maintenance.write`）
- `POST /api/v1/maintenance/{checkpoint,optimize,reclaim,logs/cleanup,temp/cleanup}`（`maintenance.write`）
- `GET /api/v1/help/topics?q=...`、`GET /api/v1/help/topics/{slug}`、`GET /api/v1/help/error-codes/{code}`（`help.read`）

## 4. 主流程与关键机制

```text
在线备份 backup()
  校验 retention_days(1..3650) & 目录可写 & 非数据库同目录
    └─> read() + BEGIN 获取源库 _snapshot()
          └─> source.backup(replica) -> wal_checkpoint(PASSIVE) -> 写入临时 .tmp
                └─> _verify_path(tmp, source_snapshot) [mode=ro&immutable=1]
                      └─> 计算 backup_sha256 -> write() + BEGIN IMMEDIATE
                            └─> rename(tmp -> target) -> 写入 maintenance_backups
                                  └─> _record_operation("backup", "completed")

恢复演练 restore_rehearsal()
  校验原备份 SHA-256 -> copy2 到系统临时文件 -> 再次校验 SHA-256
    └─> _verify_path(isolated, expected_snapshot)
          └─> 记录 completed / failed -> finally 删除隔离副本（不切换主库）

空间回收 reclaim()
  write() 持有进程级 _write_lock
    └─> _snapshot() (before) -> VACUUM -> _snapshot() (after)
          └─> 断言 before == after -> 记录 freelist_before/after
```

1. **只读不可变校验**：`_verify_path()` 使用 SQLite URI `?mode=ro&immutable=1` 打开备份文件，确保校验的是与文件 SHA-256 完全相同的字节，避免受同目录 WAL sidecar 干扰；同时执行 `PRAGMA integrity_check` 与 `PRAGMA foreign_key_check` 并核对快照。
2. **常规状态读取不做全库校验**：`status()` 返回的 `integrity` 固定为 `"unchecked"`、`foreign_key_errors` 为 `None`，避免日常打开维护页时触发耗时全表扫描。
3. **备份发布与保留清理串行化**：`backup()` 在完成耗时复制与校验后才用 `BEGIN IMMEDIATE` 原子重命名并登记；`retention()` 仅允许该路径最后一条登记的在线备份拥有该文件，并在删除前再次核对 `st_size`、`st_mtime_ns`、`samestat` 与非符号链接。
4. **帮助搜索与错误码直达**：`help_topics(q)` 先识别符合 `[A-Z][A-Z0-9_]{2,119}` 且命中 `ERROR_TOPIC_PREFIXES` 的精确业务错误码，直接返回其归属主题；否则在 JSON 序列化字段上做大小写不敏感子串匹配；`help_topic(slug)` 先经 `HELP_TOPIC_ALIASES` 映射旧链接，返回时仍保留请求时的 `slug`。

## 5. 关键约束与避坑点

- **不要假设前端有系统诊断面板**：旧文档提到 `SystemDiagnostics.tsx`，但当前 `app/frontend/src/pages/maintenance/` 下只有 `MaintenancePage.tsx`。
- **备份目录禁止与数据库目录相同**：`backup()` 会直接拒绝 `destination.resolve() == self.database.path.resolve().parent`（错误码 `MAINTENANCE_BACKUP_PATH`），且 `filename` 不能包含路径分隔符或 `.`/`..`。
- **`source_sha256` 为空是预期行为**：WAL 模式下主库文件哈希不包含未落盘的已提交事务，因此统一以 `backup_sha256` 作为校验依据。
- **`reclaim()` 必须持有 `_write_lock`**：在 `VACUUM` 前后对比快照期间若释放锁，并发写入会导致误报快照不一致。
- **清理范围不可外扩**：`cleanup_logs()` 只匹配 `runtime_log_path.parent.glob(f"{runtime_log_path.name}.*")`（不删除当前正在写入的日志）；`cleanup_temp()` 只清理 `database.path.parent / "tmp"` 顶层文件。
- **错误码改动需联动帮助映射**：新增或重命名稳定业务错误码前缀时，应同步检查 `MaintenanceService.ERROR_TOPIC_PREFIXES` 与 `offline_help.py` 的 `errors` 主题示例。

## 6. 推荐阅读顺序与修改自检

**推荐阅读顺序**：
`MAINTENANCE_MANIFEST` → `MaintenanceService._snapshot()` → `_verify_path()` → `status()` → `backup()` → `verify_backup()` → `restore_rehearsal()` → `checkpoint()` / `optimize()` / `reclaim()` → `retention()` / `cleanup_logs()` / `cleanup_temp()` → `help_topics()` / `help_topic()` / `help_topic_for_error()` → `offline_help.py` → `MaintenancePage.tsx` / `HelpPage.tsx` / `HelpArticle.tsx`。

**修改自检清单**：

- [ ] 在线备份是否仍通过 `source.backup()` 写入临时文件、只读不可变校验后再原子重命名？
- [ ] `verify_backup()` 与 `restore_rehearsal()` 是否同时校验文件 SHA-256、实体计数和 BLOB 抽样哈希？
- [ ] `reclaim()` 是否持有 `_write_lock` 并在 `VACUUM` 前后校验快照一致？
- [ ] `retention()` 是否防止误删被替换或被新备份复用的同名文件？
- [ ] `cleanup_logs()` / `cleanup_temp()` 是否仍严格限制在允许目录和保留天数内？
- [ ] 新增错误码前缀或旧帮助 slug 是否已在 `ERROR_TOPIC_PREFIXES` / `HELP_TOPIC_ALIASES` 中维护？
- [ ] 新增帮助配图是否已注册到 `helpIllustrations.ts`，未引入外部链接？

**最小验证命令**（在 `app/` 目录下执行）：

```powershell
pytest tests/test_s20_maintenance.py
```

---

← 上一篇：[17 报告](17_报告_reports.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[19 前端架构](19_前端架构.md) →
