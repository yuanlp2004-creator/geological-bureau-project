# 08 旧结果迁移（`result-migration`）

> **TL;DR**：本模块严格按小端序定长二进制协议解析旧版 SpecDirect 结果文件（`.dat` 与 `.pdt`，含带曝光区段的 `0x0A73` 变体），将样品、元素列与原始结果矩阵两阶段导入 SQLite，并通过 `ResultSources` 与消费辅助方法向查看器、报告和强度表提供带完整性校验的读取。它**不依赖** 32 位 Jet/Access 读取器，也**不重算**或自动修复损坏的旧文件。

## 速查卡片

| 维度 | 内容 |
| --- | --- |
| 清单键 | `result-migration`（版本 `0.1.0`，依赖 `core`、`auth`、`legacy-migration`） |
| 对应步骤 | 权限 `result-migration.read` / `result-migration.write`；内部路由 `/result-migration`（由迁移页标签与工作区打开入口调用） |
| 后端入口 | [`api/result_migration.py`](../../app/backend/api/result_migration.py)（`/api/v1/result-migration/*`） |
| 前端入口 | [`ResultMigrationPage.tsx`](../../app/frontend/src/pages/migration/ResultMigrationPage.tsx)、[`OpenLegacyFile.tsx`](../../app/frontend/src/components/OpenLegacyFile.tsx) |
| 核心数据表 | `result_migration_runs`、`result_migration_staging_records`、`result_matrices` |
| 核心验证测试 | [`tests/test_s09_result_migration.py`](../../app/tests/test_s09_result_migration.py) |

## 1. 模块定位与边界

- **职责范围**：
  - 严格解析 `.dat`（浓度/结果值矩阵）与 `.pdt`（峰值/背景成对强度矩阵）二进制文件，完成边界检查、编码识别、Delphi `TDateTime` 转换、有限浮点数检查与字节级完整消费验证。
  - 通过 `LegacyMigrationService.method_candidates()` 尝试将 `.pdt` 中的旧方法 ID 映射至已导入方法；无法唯一匹配时保留 `orphan` 或 `ambiguous` 状态与警告，不伪造关联。
  - 提供两阶段暂存/提交（`stage()` / `commit()`）及消费者读取边界：`ResultSources`、`report_sources()`、`report_inputs()`、`intensity_tables()`、`output_sources()`、`opened_records()`。
- **非职责范围**：
  - 不使用 Access 读取器（纯 Python `struct` 解析）。
  - 不容忍尾部多余字节、截断、重复次数 ≤ 0 或 `NaN` / `Infinity`，也不做推测性修复。
  - 不修改源文件，不重算旧结果值。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 模块清单 | [`modules/manifest.py`](../../app/backend/modules/manifest.py) | 声明 `RESULT_MIGRATION_MANIFEST`、权限、审计动作与诊断表 |
| 核心服务与查询 | [`modules/result_migration.py`](../../app/backend/modules/result_migration.py) | `ResultMigrationError`、`ResultSources`、`ResultMigrationService`（解析、暂存、提交、报告/强度表消费边界） |
| 源发现 | [`modules/legacy_sources.py`](../../app/backend/modules/legacy_sources.py) | `discover_sources("results", root)` 扫描 `.dat` / `.pdt` |
| HTTP API | [`api/result_migration.py`](../../app/backend/api/result_migration.py)、[`schemas/result_migration.py`](../../app/backend/schemas/result_migration.py) | `sources`、`diagnostics`、`stage`、`runs`、`runs/{run_id}`、`commit` |
| 前端界面 | [`ResultMigrationPage.tsx`](../../app/frontend/src/pages/migration/ResultMigrationPage.tsx)、[`MigrationCheckList.tsx`](../../app/frontend/src/pages/migration/MigrationCheckList.tsx) | 单文件/批量迁移、格式与方法引用诊断、矩阵抽样摘要与历史记录 |
| 下游消费者 | [`modules/spectrum_viewer.py`](../../app/backend/modules/spectrum_viewer.py) | 读取 `result_matrices` 并在统一查看器中展示旧结果矩阵 |
| 验证测试 | [`tests/test_s09_result_migration.py`](../../app/tests/test_s09_result_migration.py) | 覆盖 `.dat` / `.pdt` 形状、元数据保留、幂等与拒绝路径 |

## 3. 核心对象与数据表

- **文件格式与硬上限**（解析器版本 `s09-result-1`，小端序 `<`）：

| 格式 | 文件头（`<H`） | 矩阵单元 | 附加字段 |
| --- | ---: | --- | --- |
| `.dat` | `0x0A64` | `<f` 单值（4 字节） | 无方法 ID、无波长/背景、无重复展开（`band_count = sample_count`） |
| `.pdt` | `0x0A70` | `<ff`（peak, back，8 字节） | `method_legacy_id (<i)`、`sample_reps (<h)`、波长 `<f`、背景 `<h`、小数位 `<h` |
| `.pdt`（分时曝光变体） | `0x0A73` | `<ff`（peak, back，8 字节） | 在 `.pdt` 线元数据后增加每条谱线 `<BB`（`left`, `right`）曝光区段 |

- **短字符串与数量边界**：
  - 样品名 `NAME_WIDTH = 10`（实际占 `1 + 10 = 11` 字节，首字节为有效长度）。
  - 元素名 `ELEMENT_WIDTH = 4`（实际占 `1 + 4 = 5` 字节，首字节为有效长度）。
  - 硬上限：`MAX_SAMPLES = 1000`、`MAX_LINES = 300`、`MAX_PDT_BANDS = 320`（重复计数展开后）。
  - 矩阵布局固定为 `line-major, expanded-sample-minor`（先按谱线、再按展开后样品顺序排列）。
- **核心数据表**：
  - `result_migration_runs`：迁移任务元信息（`id`、`fingerprint`=源文件 SHA-256、`format`、`status`、`source_json`、`parser_json`、`staging_json`、`report_json`、`committed_at`）。
  - `result_migration_staging_records`：暂存记录与二进制 `matrix_blob`、`matrix_sha256`（`record_index = 0`）。
  - `result_matrices`：正式不可变结果矩阵（`import_run_id`、`source_sha256`、`record_index`、`format`、`payload_json`、`matrix_blob`、`matrix_sha256`）。
- **`ResultSources`（事务绑定轻量查询）**：
  - `FILES_SQL` / `INDEX_SQL`：列表查询仅取元数据列，不读取 `matrix_blob`。
  - `verified_pairs()`：校验已提交 PDT 的长度、行数、线数、曝光区段数、SHA-256 与有限性后解包 `<ff`。
  - `latest()`、`pdt_page(limit, before_id)`、`pdt_header()`、`get()`。

## 4. 主流程与关键机制

```text
stage(path)
  → 校验扩展名 ∈ {dat, pdt}，_snapshot() 记录路径/大小/mtime/SHA-256
  → 若已存在 committed 同 fingerprint 记录：直接返回 already_committed=True
  → _parse(raw, fmt, source):
      1. 校验 2 字节文件头（0x0A64 / 0x0A70 / 0x0A73）
      2. 读取时间（Delphi TDateTime）与行列计数，_bounds() 拦截越界计数
      3. _decode() 按短字符串读取样品名与元素名（gb18030 → utf-8 → cp1252）
      4. .pdt 额外读取重复次数并展开 sample_rows、波长/背景/小数位、0x0A73 曝光区段
      5. 严格校验 len(raw) == expected（截断或尾部多余字节均失败）
      6. 解包矩阵并校验所有浮点值 math.isfinite()
      7. .pdt 通过 LegacyMigrationService.method_candidates() 解析方法引用状态
  → 复核 _source_snapshot(path) 未变
  → 写入 result_migration_runs(status='staged') + result_migration_staging_records + audit_events

commit(run_id)
  → 复核源文件快照未变（否则 result_source_changed_since_stage）
  → 写事务查 result_matrices 是否已存在同 source_sha256（跨任务冲突报 409）
  → 将暂存记录写入 result_matrices，更新 run(status='committed') 并写审计
  → 失败时回滚并将 run 标记 failed
```

关键机制：
1. **方法引用四态**：`not_present`（`.dat` 无方法 ID）、`matched`（唯一匹配到 1 个已导入方法）、`orphan`（未找到对应旧方法，只读保留）、`ambiguous`（多个旧方法库使用同一 `MtdId`，保留警告并提示人工核对）。
2. **Delphi 时间口径**：`_time()` 以 `1899-12-30` UTC 为起点加上天数浮点数（`timedelta(days=raw_value)`），输出毫秒级 ISO-8601 时间。
3. **消费者二次完整性校验**：`report_inputs()` 对 `.dat`、`intensity_tables()` 对 `.pdt` 都在读取时重新核对 `len(blob)`、SHA-256 与数值有限性，防止底层异常数据流入报告或导出表。

## 5. 关键约束与避坑点

- **API 前缀不要写错**：实际路由是 `/api/v1/result-migration/*`，不是旧版路径 `/api/v1/migrations/results`。
- **短字符串不是 C 字符串**：必须先读取 1 字节长度并校验 `length <= width`，消费固定 `1 + width` 字节；不能按 `\0` 扫描。
- **严格字节消费**：`len(raw) < expected` 报 `result_file_truncated`，`len(raw) > expected` 报 `result_file_layout_invalid`；不要吞掉尾部字节。
- **不要误用 Unix 时间戳**：`MeasureTime` 是 `double` 型 Delphi `TDateTime`。
- **不要强行绑定歧义方法**：命中多个候选方法时必须保持 `ambiguous` 与警告，由用户依据来源和谱线布局核对。
- **跨文件幂等键是内容 SHA-256**：即使相同文件位于不同路径，也会被识别为同一来源事实。

## 6. 推荐阅读顺序与修改自检

- **阅读顺序**：[`modules/result_migration.py`](../../app/backend/modules/result_migration.py) 中 `_snapshot()` → `_time()` → `_decode()` → `_bounds()` → `_parse()` → `stage()` → `commit()` → `ResultSources` → `report_inputs()` / `intensity_tables()` → [`api/result_migration.py`](../../app/backend/api/result_migration.py)。
- **修改自检**：
  - [ ] 文件头、短字符串长度/宽度、硬上限与字节消费位置是否严格校验。
  - [ ] `0x0A70` 与 `0x0A73` 变体是否均能正确解析并在 `intensity_tables()` 中保留曝光区段标签。
  - [ ] Delphi 时间转换与编码回退顺序（`gb18030` → `utf-8` → `cp1252`）是否保持不变。
  - [ ] 截断、尾部多余字节、非有限值是否仍被明确拒绝。
  - [ ] 方法缺失/歧义时是否保留事实而不伪造关联。
  - [ ] 最小验证命令：`pytest app/tests/test_s09_result_migration.py`

---
← 上一篇：[07 旧光谱迁移](07_旧光谱迁移_spectrum-migration.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[09 光谱查看](09_光谱查看_spectrum-viewer.md) →
