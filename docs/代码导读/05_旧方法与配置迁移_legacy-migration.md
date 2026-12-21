# 05 旧方法与配置迁移（`legacy-migration`）

> **TL;DR**：本模块负责只读探测并解析 SpecDirect 2.0.2 的 `DIRECT.MTD` / `DIRECT.CFG` / `DIRECT.OPT`，经两阶段暂存与原子提交写入新版方法、谱线、CCD 布局、色散校准及配置快照，并提供跨模块的统一旧文件打开入口（`open_legacy_file`）与旧方法编号映射边界（`ImportLedger`）。它**不回写**任何旧文件，**不解析**旧光谱（见 `07`）或二进制结果矩阵（见 `08`），也不直接启用旧串口或设备保护参数。

## 速查卡片

| 维度 | 内容 |
| --- | --- |
| 清单键 | `legacy-migration`（版本 `0.1.0`，依赖 `core`、`auth`、`methods`） |
| 对应步骤 | 权限 `migration.read` / `migration.write`；导航 `tools.legacy-migration`（`/migration`） |
| 后端入口 | [`api/legacy_migration.py`](../../app/backend/api/legacy_migration.py)（`/api/v1/legacy-migration/*`） |
| 前端入口 | [`LegacyMigrationPage.tsx`](../../app/frontend/src/pages/migration/LegacyMigrationPage.tsx)、[`OpenLegacyFile.tsx`](../../app/frontend/src/components/OpenLegacyFile.tsx)、[`LegacySourcePicker.tsx`](../../app/frontend/src/components/LegacySourcePicker.tsx) |
| 核心数据表 | `legacy_migration_runs`、`legacy_import_entities`、`legacy_configuration_profiles`；写入目标 `methods` / `method_versions` / `ccd_layouts` / `dispersion_calibrations` |
| 核心验证测试 | [`tests/test_legacy_migration.py`](../../app/tests/test_legacy_migration.py) |

## 1. 模块定位与边界

- **职责范围**：
  - 将依赖 32 位 Jet 4.0（`Microsoft.Jet.OLEDB.4.0`）的旧 `.MTD` Access 库读取隔离在独立进程中，主 FastAPI 进程保持普通架构；无可用读取器时仅禁用迁移入口，不影响常规启动。
  - 提供两阶段迁移（`stage()` 只读校验并暂存、`commit()` 单事务原子提交），并在写入前后复核源快照指纹，保证幂等与可追溯。
  - 统一托管 `OPEN_RULES` 与 `open_legacy_file()`：供各业务工作区直接打开 `.mtd` / `.cdt` / `.cmt` / `.edt` / `.wdt` / `.dat` / `.pdt`（以及批量迁移入口），并在 `.cmt` 打开场景下通过 NDJSON 流推送首波段预览/表头。
  - 提供旧版配置偏好预览与受控应用（`configuration_preferences()`），仅映射分析、打印、预备激发、强度输出和屏幕宽度等安全设置。
  - 提供 `ImportLedger` 作为 `legacy_import_entities` 的唯一访问边界，以及 `upgrade_method_semantics()` 对已导入方法按原哈希锁定的 MTD 补齐新语义字段。
- **非职责范围**：
  - 不修改、不修复、不回写旧 `.MTD` / `.CFG` / `.OPT`。
  - 不解析旧谱图数组（由 `spectrum-migration` 负责）和 `.dat` / `.pdt` 二进制矩阵（由 `result-migration` 负责）。
  - 不自动启用旧版串口、设备保护或安全时序参数。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 模块清单 | [`modules/manifest.py`](../../app/backend/modules/manifest.py) | 声明 `LEGACY_MIGRATION_MANIFEST`、权限、审计动作、能力与导航 |
| 公共导出 | [`modules/legacy_migration/__init__.py`](../../app/backend/modules/legacy_migration/__init__.py) | 显式导出服务、错误、`OPEN_RULES`、`open_legacy_file`、解码与读取器常量 |
| 核心服务 | [`modules/legacy_migration/service.py`](../../app/backend/modules/legacy_migration/service.py) | `LegacyMigrationService`：`stage` / `commit` / `configuration_preferences` / `upgrade_method_semantics` / `resolve_method_id` / `method_candidates` |
| 统一打开 | [`modules/legacy_migration/opening.py`](../../app/backend/modules/legacy_migration/opening.py) | `OPEN_RULES` 权限矩阵与 `open_legacy_file()` 路由分发，组合三个迁移服务 |
| 读取器边界 | [`modules/legacy_migration/reader.py`](../../app/backend/modules/legacy_migration/reader.py) | `LegacyAccessReader`：候选探测（`configured-win-x86` → `dotnet-win-x86` → `windows-powershell-x86`）、临时副本只读读取、`streaming_command()` |
| 归一化装配 | [`modules/legacy_migration/normalization.py`](../../app/backend/modules/legacy_migration/normalization.py) | `LegacyNormalizer`：表配对、色散/BLOB 一致性校验、参考波长回退、谱线引用与曝光区间映射 |
| 记录解码 | [`modules/legacy_migration/records.py`](../../app/backend/modules/legacy_migration/records.py) | `LegacyRecordDecoder`：`_number` / `_flag` / `_blob`、`_standard_blob`（16/50 点）、`_wstc` |
| 配置解析 | [`modules/legacy_migration/configuration.py`](../../app/backend/modules/legacy_migration/configuration.py) | `_decode_ini`（UTF-8 BOM / GB18030）、`_typed_cfg` / `_typed_opt` |
| 源快照/错误 | [`sources.py`](../../app/backend/modules/legacy_migration/sources.py)、[`errors.py`](../../app/backend/modules/legacy_migration/errors.py) | `_source_snapshot`、`_sha256_bytes`、`_sha256_json`；`LegacyMigrationError` |
| 共享账本/发现 | [`modules/import_ledger.py`](../../app/backend/modules/import_ledger.py)、[`modules/legacy_sources.py`](../../app/backend/modules/legacy_sources.py) | `ImportLedger`（独占 `legacy_import_entities`）；`discover_sources()`（只读有界目录扫描） |
| 读取器资源 | [`resources/legacy_reader/read_access.ps1`](../../app/backend/resources/legacy_reader/read_access.ps1)、[`resources/legacy_reader/__init__.py`](../../app/backend/resources/legacy_reader/__init__.py) | 32 位 PowerShell 回退脚本（支持 `-Probe` 与 `-OutputDirectory`）；C# `SpectrumStream.cs` 构建入口（供 `07` 使用） |
| 方法写入边界 | [`modules/methods/importing.py`](../../app/backend/modules/methods/importing.py) | `MethodImport`：在同一写事务内创建布局、色散校准并发布方法 |
| HTTP API | [`api/legacy_migration.py`](../../app/backend/api/legacy_migration.py)、[`schemas/legacy_migration.py`](../../app/backend/schemas/legacy_migration.py)、[`schemas/legacy_open.py`](../../app/backend/schemas/legacy_open.py) | `open-options`、`open-file`（含 `.cmt` NDJSON 流）、`runs/{run_id}/preferences`、`sources`、`diagnostics`、`stage`、`runs`、`runs/{run_id}`、`commit` |
| 前端界面 | [`LegacyMigrationPage.tsx`](../../app/frontend/src/pages/migration/LegacyMigrationPage.tsx)、[`MigrationLayout.tsx`](../../app/frontend/src/pages/migration/MigrationLayout.tsx)、[`MigrationCheckList.tsx`](../../app/frontend/src/pages/migration/MigrationCheckList.tsx) | 源选择/批量迁移、一致性检查、偏好预览应用、历史记录列表 |
| 验证测试 | [`tests/test_legacy_migration.py`](../../app/tests/test_legacy_migration.py) | 覆盖两阶段迁移、读取器探测、原子回滚与幂等性 |

## 3. 核心对象与数据表

- **`legacy_migration_runs`**：记录一次三件套（MTD/CFG/OPT）迁移任务。核心列：`id`、`fingerprint`（三文件 SHA-256 组合哈希，唯一索引）、`status`（`staged` / `committed` / `failed`）、`source_files_json`、`reader_json`、`staging_json`、`report_json`、`error_code` / `error_message`、`committed_at`。注意暂存数据直接保存在 `staging_json`，**不存在**单独的 `legacy_import_staging` 表。
- **`legacy_import_entities`**：所有已提交旧实体与来源证据的映射表（`run_id`、`source_sha256`、`entity_type`、`legacy_key`、`target_id`、`payload_sha256`、`details_json`）。**仅**通过 `ImportLedger` 访问，涵盖 `ccd_layout`、`dispersion_calibration`、`method`、`configuration_profile`。
- **`legacy_configuration_profiles`**：保存 `DIRECT.CFG` 与 `DIRECT.OPT` 的归档快照（`run_id`、`cfg_source_sha256`、`opt_source_sha256`、`cfg_json`、`opt_json`、`active`）。提交时默认 `active=0`；用户显式应用偏好后才切换激活标记。
- **核心数值与映射规则**：
  - `REQUIRED_TABLES`：`MTD_PRIM`、`MTD_BURN`、`MTD_WSTC`、`LINES`、`WSTC`、`USER`（`USER` 表仅统计忽略数量）。
  - `LINE_TYPES`：`0→analysis`、`1→internal_standard`、`2→positioning`。
  - `PEAK_MODES`：`0→max_single_point`（强制 `peak_width_points=1`）、`1→gaussian`。
  - `FIT_MODES`：`0→linear`、`1→quadratic`、`2→cubic`、`3→spline`。
  - `Stds` BLOB：仅接受 `224` 字节（16 点）或 `700` 字节（50 点），每条 14 字节 `<fffBB`（含量、原始黑度、当前黑度、valid、active），仅保留 `valid=True` 的标准点。
  - `calculation_profile` 默认 `legacy_2_0_2`；`storage_profile` 为 `legacy_specdirect_202`。

## 4. 主流程与关键机制

```text
[三件套迁移]
DIRECT.MTD/CFG/OPT
  → stage(): 扩展名校验 + _source_snapshot() + 组合 fingerprint 查重
  → LegacyAccessReader._read_access(): 探测 32 位 Jet 读取器 → 复制 MTD 到临时目录只读读取
  → _decode_ini(): 解析 CFG / OPT（utf-8-sig → gb18030）→ 复核三源文件未变
  → LegacyNormalizer._normalize_access(): 表配对 / 色散 BLOB 哈希校验 / 谱线引用与曝光区间归一化
  → BEGIN IMMEDIATE 写入 legacy_migration_runs(status='staged') + audit_events

commit(run_id)
  → 校验三源文件快照未变（否则 legacy_source_changed_since_stage）
  → BEGIN IMMEDIATE 复查 run 状态与 ImportLedger.contains(mtd_hash)（跨任务重复报 409）
  → MethodImport 同事务创建：ccd_layout → dispersion_calibration → method（含 legacy_migration 证据）
  → 写入 legacy_configuration_profiles(active=0) + 更新 run(status='committed') + 审计
  → 任一步异常：整体回滚，仅当 status!='committed' 时标记 failed

[统一打开与流式预览]
POST /api/v1/legacy-migration/open-file (purpose + path)
  → 校验 OPEN_RULES[purpose] 扩展名与全部权限
  → purpose ∈ {methods, batch-methods}: 定位同目录 direct.cfg/direct.opt → stage → commit
  → 其余谱/结果文件: 路由至 spectrum_migration / result_migration
  → 若为 .cmt 且 Accept 为 application/x-ndjson（spectra）或 profile=header（analysis/full-time）:
    StreamingResponse 边读首波段边返回 preview/header 事件，完成后输出 opened 或 error
```

关键机制：
1. **读取器探测优先级**：`GEOSPECTRUM_LEGACY_READER`（`configured-win-x86`）→ `app/tools/legacy-mdb-reader/GeoSpectrum.LegacyReader.exe`（`dotnet-win-x86`）→ 系统 `SysWOW64\WindowsPowerShell\v1.0\powershell.exe` + `read_access.ps1`（`windows-powershell-x86`）。其中 `streaming_command()` 显式返回 `windows-powershell-x86` 供旧光谱迁移回退使用。
2. **参考波长兼容回退**：`LegacyNormalizer.reference_wavelength()` 在 `RealRefWave == 0` 时按旧版 `TDbMtd.ReadMtd` 规则回退到 `RefWave`，并写入警告 `legacy_reference_wavelength_defaulted`；提交时对早先暂存的任务也会补跑该规则。
3. **分时曝光与兼容性警告**：依据 `ExpSegMode`、`ExpSegL`/`ExpSegR`、`RefSegL`/`RefSegR` 映射 `legacy_exposure_mode`、区间与 `angle_exposures.storage_mode`；已提交任务重复 `commit()` 时会尝试 `prepare_legacy_exposure_repair()` 将缺失分时曝光补入草稿。同时记录 `AllowCcdDrift` 警告（不等同于当前谱线边界禁入宽度）。
4. **流式打开的写锁保护**：`_stream_cmt()` 在返回 HTTP 流响应头后仍通过 `runtime.sidecar_recovery.begin_request()/end_request()` 保持写占用，直到提交或回滚结束，防止客户端断开导致更新中断或并发重试写入。

## 5. 关键约束与避坑点

- **旧方法 ID 不是全局唯一**：SpecDirect 的 `MtdId` 仅在单个方法库内唯一。`resolve_method_id()` 在命中多个候选方法时返回 `None`；消费者（如 `result_migration`）应调用 `method_candidates(connection, legacy_id)` 处理歧义。
- **同任务重提 vs 跨任务重复**：锁内先检查当前 `run_id` 是否已 `committed`（若是则返回 `already_committed=True`），再检查 `ImportLedger.contains(mtd_hash)`（另一任务已导入同一 MTD 则报 HTTP `409`）。
- **只读与临时副本**：禁止把源文件路径直接交给 Jet 打开，必须先 `shutil.copy2` 到 `TemporaryDirectory`；读取前后两次 `_source_snapshot()` 不一致立即中止。
- **不要绕过 `ImportLedger`**：其他模块禁止直接 SQL 查询 `legacy_import_entities`。
- **目录扫描有界且不穿符号链接**：`discover_sources()` 限制 `MAX_ENTRIES=10_000`、`MAX_CANDIDATES=500`、`MAX_DEPTH=6`，跳过 symlink / Windows junction / 云占位符。
- **偏好应用双权限**：`POST /runs/{run_id}/preferences` 同时要求 `migration.write` 与 `settings.write`，且只从归档的 `sections` 安全子集构造 `SettingsPatch`。

## 6. 推荐阅读顺序与修改自检

- **阅读顺序**：[`opening.py`](../../app/backend/modules/legacy_migration/opening.py) → [`sources.py`](../../app/backend/modules/legacy_migration/sources.py) → [`reader.py`](../../app/backend/modules/legacy_migration/reader.py) → [`configuration.py`](../../app/backend/modules/legacy_migration/configuration.py) → [`records.py`](../../app/backend/modules/legacy_migration/records.py) → [`normalization.py`](../../app/backend/modules/legacy_migration/normalization.py) → [`service.py`](../../app/backend/modules/legacy_migration/service.py) → [`import_ledger.py`](../../app/backend/modules/import_ledger.py) → [`api/legacy_migration.py`](../../app/backend/api/legacy_migration.py)。
- **修改自检**：
  - [ ] 是否仍只读取临时副本并在暂存、读取后、提交前核对三源文件指纹。
  - [ ] 新映射规则是否同步覆盖 `normalization.py`、兼容性 `issues` 及 `upgrade_method_semantics()`。
  - [ ] 幂等路径（同任务重提与跨任务 MTD 冲突）及事务回滚测试钩子 `_after_entity_insert()` 是否保持有效。
  - [ ] `OPEN_RULES` 变更是否与前端 `OpenLegacyFile.tsx`、`schemas/legacy_open.py` 一致。
  - [ ] 最小验证命令：`pytest app/tests/test_legacy_migration.py`

---
← 上一篇：[04 方法谱线与打印](04_方法谱线与打印_methods.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[06 样品队列](06_样品队列_sample-queues.md) →
