# 07 旧光谱迁移（`spectrum-migration`）

> **TL;DR**：本模块只读分块导入旧版 Access 光谱文件（`CDT` / `CMT` / `EDT` / `WDT`）中的布局、点火条件、均值与原始帧 BLOB 至 SQLite，并向查看器、定量分析、色散校准和蒸发曲线提供无 BLOB 冗余加载的查询视图（`SpectrumSources`）。它**不回写**旧文件、**不修改**原始探测器缓冲区，也不处理方法库（见 `05`）或 `.dat` / `.pdt` 结果矩阵（见 `08`）。

## 速查卡片

| 维度 | 内容 |
| --- | --- |
| 清单键 | `spectrum-migration`（版本 `0.1.0`，依赖 `core`、`auth`、`legacy-migration`） |
| 对应步骤 | 权限 `spectrum-migration.read` / `spectrum-migration.write`；内部路由 `/spectrum-migration`（由迁移页标签与工作区打开入口调用） |
| 后端入口 | [`api/spectrum_migration.py`](../../app/backend/api/spectrum_migration.py)（`/api/v1/spectrum-migration/*`） |
| 前端入口 | [`SpectrumMigrationPage.tsx`](../../app/frontend/src/pages/migration/SpectrumMigrationPage.tsx)、[`OpenLegacyFile.tsx`](../../app/frontend/src/components/OpenLegacyFile.tsx) |
| 核心数据表 | `spectrum_migration_runs`、`spectrum_migration_staging_records`、`spectrum_bands`、`spectrum_viewer_sample_numbers` |
| 核心验证测试 | [`tests/test_s08_spectrum_migration.py`](../../app/tests/test_s08_spectrum_migration.py) |

## 1. 模块定位与边界

- **职责范围**：
  - 将四类旧谱 Access 文件（`CDT` 均值、`CMT` 完整帧、`EDT` 蒸发帧、`WDT` 色散帧）在临时副本上通过 32 位 Jet 分块读取，校验布局、维度、有限数值与 SHA-256 后入库。
  - 同时支持**两阶段迁移**（`stage()` → `commit()`，暂存表保留一份 ADC 副本）与**直接打开**（`open_file(direct=True)`，校验后直接原子写入 `spectrum_bands`，避免大文件双份落盘）。
  - 为大 `.cmt` 文件（≥ 32 MiB）提供并行的首波段预览通道（`--first`）。
  - 通过 `SpectrumSources` 提供事务绑定的轻量索引查询、样号覆盖叠加（`spectrum_viewer_sample_numbers`）与按需相位加载（`mean` / `burn` / `dark`）。
  - 通过 `evaporation_curve()` 从不可变 `EDT` 原始帧计算峰值/积分时间曲线（不重采样）。
- **非职责范围**：
  - 不修改或修复源文件，不静默替换坏帧。
  - 不把编辑后的样号写回 `spectrum_bands`（仅写覆盖表 `spectrum_viewer_sample_numbers`）。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 模块清单 | [`modules/manifest.py`](../../app/backend/modules/manifest.py) | 声明 `SPECTRUM_MIGRATION_MANIFEST`、权限、审计动作与诊断表 |
| 公共导出 | [`modules/spectrum_migration/__init__.py`](../../app/backend/modules/spectrum_migration/__init__.py) | 导出 `SUPPORTED_FORMATS`、`FLOAT_BLOB_FIELDS`、`WORD_BLOB_FIELDS`、`SpectrumSources`、`SpectrumMigrationService` |
| 核心服务 | [`modules/spectrum_migration/service.py`](../../app/backend/modules/spectrum_migration/service.py) | `SpectrumMigrationService`：`stage` / `open_file` / `commit` / `diagnostics` / `source_record` / `source_records` / `opened_records` / `evaporation_curve` |
| 分块读取器 | [`modules/spectrum_migration/reader.py`](../../app/backend/modules/spectrum_migration/reader.py) | `SpectrumAccessReader`：管理临时 bundle、优先调用 `SpectrumStream`（v3），否则回退 PowerShell（v2），校验 `rows.jsonl` 与 `blobs.bin` |
| 32 位 C# 助手 | [`resources/legacy_reader/SpectrumStream.cs`](../../app/backend/resources/legacy_reader/SpectrumStream.cs)、[`__init__.py`](../../app/backend/resources/legacy_reader/__init__.py) | 独立 x86 进程以 `Mode=Read` + `SequentialAccess` 将全部 BLOB 顺序追加写入单一 `blobs.bin`，支持 `--first` 预览 |
| 回退脚本 | [`resources/legacy_reader/read_access.ps1`](../../app/backend/resources/legacy_reader/read_access.ps1) | 通过 `LegacyAccessReader.streaming_command()` 调用，逐 BLOB 输出独立 `blob_file`（format v2） |
| 无库解析器 | [`modules/spectrum_migration/parsing.py`](../../app/backend/modules/spectrum_migration/parsing.py) | `SpectrumParser`：表名大写化、`LAYOUT` / 点火条件 / 坏帧解析、`blob` / `blob_file` / `blob_slice` 统一读取与校验 |
| 暂存与提交 | [`modules/spectrum_migration/staging.py`](../../app/backend/modules/spectrum_migration/staging.py) | `SpectrumStaging._stage_streaming()`、`copy_staged_bands()`、`finish_commit()` |
| 查询视图 | [`modules/spectrum_migration/queries.py`](../../app/backend/modules/spectrum_migration/queries.py) | `SpectrumSources`：样号覆盖叠加、`index_sql()`、`analysis_headers()`、`trace()`、`full_time()`、`evaporation_files()` |
| 记录/常量/曲线 | [`records.py`](../../app/backend/modules/spectrum_migration/records.py)、[`values.py`](../../app/backend/modules/spectrum_migration/values.py)、[`timecurve.py`](../../app/backend/modules/spectrum_migration/timecurve.py) | `_run_dict()`；格式与 BLOB 字段集合；`evaporation_curve()` |
| HTTP API | [`api/spectrum_migration.py`](../../app/backend/api/spectrum_migration.py)、[`schemas/spectrum_migration.py`](../../app/backend/schemas/spectrum_migration.py) | `evaporation-records`、`evaporation-records/{id}/curve`、`sources`、`diagnostics`、`stage`、`runs`、`runs/{run_id}`、`commit` |
| 前端界面 | [`SpectrumMigrationPage.tsx`](../../app/frontend/src/pages/migration/SpectrumMigrationPage.tsx)、[`MigrationCheckList.tsx`](../../app/frontend/src/pages/migration/MigrationCheckList.tsx) | 单文件/批量迁移、报告展示、一致性检查与历史记录 |
| 下游消费者 | [`modules/spectrum_viewer.py`](../../app/backend/modules/spectrum_viewer.py)、[`modules/postprocessing/service.py`](../../app/backend/modules/postprocessing/service.py) | 光谱查看与后处理按需读取 `spectrum_bands` |
| 验证测试 | [`tests/test_s08_spectrum_migration.py`](../../app/tests/test_s08_spectrum_migration.py) | 覆盖四格式解析、形状/非有限值校验、幂等与事务提交 |

## 3. 核心对象与数据表

- **`spectrum_migration_runs`**：保存迁移任务元信息（`id`、`fingerprint`=源文件 SHA-256、`format`、`status`、`source_json`、`reader_json`、`staging_json`、`report_json`、`committed_at`）。解析器版本 `s08-spectrum-2`。
- **`spectrum_migration_staging_records`**：显式 `stage()` 时保存待提交谱带记录与 BLOB，结构与 `spectrum_bands` 对齐（`BAND_COLUMNS`）。直接打开（`open_file()`）且无既有暂存任务时**跳过**该表，避免大 ADC 文件写入双份。
- **`spectrum_bands`**：正式谱带记录，含布局与点火 JSON、坏帧标记（`bad_frame_indices_json`）、`mean_blob`（`<f` float32）、`burn_adcs_blob` / `dark_adcs_blob`（`<H` uint16）及各自 SHA-256 与抽样值。
- **`spectrum_viewer_sample_numbers`**：只读谱图的样号覆盖层（键为 `raw:<id>`），由 `SpectrumSources.numbered_sources()` 与 `index_sql()` 透明叠加，不触碰源记录和探测器 BLOB。
- **BLOB 字段语义**：
  - 浮点数组（`FLOAT_BLOB_FIELDS`）：`CcdGapPoints`、`WsCof`（固定 24 字节 = 6 个 float32）、`CcdAvgs`（`ccd_count × points_per_ccd × 4`）。
  - 16 位无符号整数帧（`WORD_BLOB_FIELDS`）：`BurnAdcs`（`burn_count × expected_mean × 2`）、`DarkAdcs`（`dark_count × expected_mean × 2`）。
  - 坏帧编码：`ErrIndex` / `BadFrameIndex(s)` 正值为燃烧帧（1-based → 0-based `index`），负值为暗场帧。

## 4. 主流程与关键机制

```text
stage(path) [direct=False] / open_file(path) [direct=True]
  → _source_snapshot(path) 计算 file_digest("sha256")
  → 若已存在 committed 同指纹记录：直接返回 already_committed=True
  → SpectrumAccessReader.read(path, before, preview=...)
      ├─ 优先：SpectrumStream.exe (format_version=3)
      │    → 单一追加 blobs.bin + rows.jsonl (kind="blob_slice")
      │    → 若为 .cmt 且 ≥ 32 MiB 且传入 preview：并行启动 --first 读取首波段
      └─ 回退：read_access.ps1 (format_version=2)
           → 逐字段 blob_file + rows.jsonl
      → _read_tables() 校验行序、偏移连续无重叠、总字节数与表记录数一致
  → SpectrumStaging._stage_streaming()
      → BEGIN IMMEDIATE 锁内复查是否已被并发提交
      → durable = (not direct) or (existing is not None)
      → 逐条 _iter_records() 校验 BLOB 长度/哈希/有限性，写入 staging 表或直写 spectrum_bands
      → verify_source() 再次确认源文件未变 + 写入 staging_json 与 audit_events
      → 若 direct=True：同事务 finish_commit() 置为 committed
  → finally 清理临时 bundle（仅允许删除 tempdir 下 geospectrum-s08-* 前缀目录）

commit(run_id)  [仅用于显式 stage() 的任务]
  → 核对源文件快照未变 → BEGIN IMMEDIATE 复查 status 与 updated_at 未被并发修改
  → 查 spectrum_bands 是否已有同 fingerprint（跨任务重复报 409）
  → copy_staged_bands() + finish_commit()
```

关键机制：
1. **双传输格式统一解码**：`SpectrumParser._blob()` 统一支持 `blob`（内存 base64）、`blob_file`（v2 独立文件）和 `blob_slice`（v3 单包顺序切片），对 `blobs.bin` 复用同一已打开文件流顺序读取并复核字节数与 SHA-256。
2. **大文件性能与安全**：`open_file()` 对 ≥ 32 MiB 的直开请求启用 `background_checkpoint=True`，避免 WAL 检查点阻塞前端；`SpectrumSources.index_sql()` 使用 `length(blob) IS NOT NULL` 探测是否存在缓冲区，避免 SQLite 读取溢出的 BLOB 页；`analysis_headers()` 按每批 500 个 ID 分块查询，兼容 SQLite 999 参数上限。
3. **只读预览不阻塞主校验**：`_first_band()` 仅作为可选预览（失败只记 info 日志），真正落库与错误判定以主进程完整读取和校验为准。

## 5. 关键约束与避坑点

- **API 前缀不要写错**：实际路由是 `/api/v1/spectrum-migration/*`，不是旧版路径 `/api/v1/migrations/spectra`。
- **v3 `SpectrumStream` 严格契约**：`_manifest()` 强制要求 `process_bits == 32`、`mode == "Read"`、`provider == "Microsoft.Jet.OLEDB.4.0"`；`_read_tables()` 强制要求 `blob_slice` 偏移严格连续、无空洞、无重叠。
- **区分空表与缺表**：`_read_tables()` 必须先用 `manifest["table_counts"]` 初始化所有表键，避免空表被误判为缺表。
- **坏帧保留语义**：`ErrIndex` 仅记录位置和相位，不修改或删除 `BurnAdcs` / `DarkAdcs` 中对应帧数据。
- **不要无条件 `SELECT * FROM spectrum_bands`**：列表接口必须走 `SpectrumSources.index_sql()` 或 `analysis_headers()`，波形接口必须走 `trace(burn=..., dark=...)`，避免一次加载数百 MB 原始帧。
- **临时目录清理边界**：`service.py` 仅在 `bundle.name.startswith("geospectrum-s08-")` 且父目录在系统临时目录内时执行 `shutil.rmtree`。

## 6. 推荐阅读顺序与修改自检

- **阅读顺序**：[`service.py`](../../app/backend/modules/spectrum_migration/service.py) → [`SpectrumStream.cs`](../../app/backend/resources/legacy_reader/SpectrumStream.cs) → [`reader.py`](../../app/backend/modules/spectrum_migration/reader.py) → [`parsing.py`](../../app/backend/modules/spectrum_migration/parsing.py) → [`staging.py`](../../app/backend/modules/spectrum_migration/staging.py) → [`queries.py`](../../app/backend/modules/spectrum_migration/queries.py) → [`timecurve.py`](../../app/backend/modules/spectrum_migration/timecurve.py) → [`api/spectrum_migration.py`](../../app/backend/api/spectrum_migration.py)。
- **修改自检**：
  - [ ] 是否仍只读临时副本，并在入库提交前二次核对源文件指纹。
  - [ ] BLOB 字节序（小端序）、宽度、有限性检查和 SHA-256 在 v2 / v3 / 内存三种输入下是否一致。
  - [ ] `direct=True` 与 `direct=False` 是否保持各自的存储契约与并发幂等语义。
  - [ ] 新查询方法是否避免在列表阶段读取 `burn_adcs_blob` / `dark_adcs_blob`。
  - [ ] 最小验证命令：`pytest app/tests/test_s08_spectrum_migration.py`

---
← 上一篇：[06 样品队列](06_样品队列_sample-queues.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[08 旧结果迁移](08_旧结果迁移_result-migration.md) →
