# 21 Tauri 与发布链

> 本文说明 GeoSpectrum Windows 桌面壳（Tauri）、冻结 Python sidecar 生命周期与故障恢复、崩溃安全的副本数据库升级、文件与更新安全边界，以及内部测试发布链与当前外部门禁。

## 速查卡片

| 维度 | 核心事实 |
|---|---|
| 桌面壳代码 | `app/src-tauri/src/`：[`main.rs`](../../app/src-tauri/src/main.rs)、[`sidecar.rs`](../../app/src-tauri/src/sidecar.rs)、[`updater.rs`](../../app/src-tauri/src/updater.rs)、[`open_location.rs`](../../app/src-tauri/src/open_location.rs) |
| Tauri 命令数 | 11 个（运行配置/重试 2 + 文件选择与导出 5 + 签名更新 4） |
| 冻结后端入口 | [`sidecar_entry.py`](../../app/backend/sidecar_entry.py)（标准输入接收 32 位十六进制进程密钥，就绪打印 `GEOSPECTRUM_SIDECAR_READY`） |
| 租约与恢复 | [`sidecar_recovery.py`](../../app/backend/sidecar_recovery.py)（`desktop-sidecar.lease` + `desktop-sidecar-state.json` + 进程出生时间校验） |
| 崩溃安全升级 | [`upgrade.py`](../../app/backend/upgrade.py)（先做旧目录复制与副本升级，全部通过后原子替换，之后才导入 `backend.main`） |
| 打包与校验工具 | [`build_sidecar.py`](../../app/tools/build_sidecar.py)、[`verify_sidecar.py`](../../app/tools/verify_sidecar.py)、[`build_release_manifest.py`](../../app/tools/build_release_manifest.py)、[`package_update.py`](../../app/tools/package_update.py) |
| 当前版本与渠道 | `0.1.1` / `internal-test`（未签名，`publishable_as_formal_release: false`，自动更新端点为空） |
| 核心验证入口 | `cargo test`、[`test_tauri_contract.py`](../../app/tests/test_tauri_contract.py)、[`test_runtime_resources.py`](../../app/tests/test_runtime_resources.py)、[`test_s21_release.py`](../../app/tests/test_s21_release.py)、[`test_sidecar_recovery.py`](../../app/tests/test_sidecar_recovery.py)、[`verify_sidecar.py`](../../app/tools/verify_sidecar.py) |

## 1. 关键文件索引

| 层级 | 文件 | 核心职责 |
|---|---|---|
| 桌面主入口 | [`src-tauri/src/main.rs`](../../app/src-tauri/src/main.rs) | 注册 11 个 Tauri 命令与插件（updater/single_instance/dialog/shell）、安全导出校验与原子写、退出前设备停止确认 |
| Sidecar 监管 | [`src-tauri/src/sidecar.rs`](../../app/src-tauri/src/sidecar.rs) | 端口预留、generation/密钥下发、租约与状态标记、就绪事件 `backend-lifecycle`、单次自动恢复重启与分层停机 |
| 签名更新 | [`src-tauri/src/updater.rs`](../../app/src-tauri/src/updater.rs) | `check_update` / `stage_update` / `finish_update` / `discard_update`；HTTPS 校验、大小上限、签名验真与停机前置确认 |
| 目录记忆 | [`src-tauri/src/open_location.rs`](../../app/src-tauri/src/open_location.rs) | 把所有“打开文件/目录”对话框的最近目录持久化到数据目录 `open-file-location.json` |
| 桌面配置 | [`src-tauri/tauri.conf.json`](../../app/src-tauri/tauri.conf.json) | `identifier: cn.geospectrum.desktop`、`externalBin`、CSP、NSIS `currentUser`、`webviewInstallMode: offlineInstaller` |
| Sidecar 入口 | [`backend/sidecar_entry.py`](../../app/backend/sidecar_entry.py) | 读取 stdin 密钥、持租约启动、旧目录与 DB 副本升级、延迟导入 `backend.main`、stdin EOF 自动退出 |
| 恢复状态机 | [`backend/sidecar_recovery.py`](../../app/backend/sidecar_recovery.py) | `desktop_lease()`、`SidecarRecovery`（`starting`/`idle`/`busy`/`closed`）、记录 `worker_pid` 与 `worker_birth` |
| 数据升级 | [`backend/upgrade.py`](../../app/backend/upgrade.py) | 旧 `%LOCALAPPDATA%\GeoSpectrum` 只读迁移、DB+WAL 哈希稳定快照、暂存副本升级校验、原子切换与回滚 |
| 资源清单 | [`backend/resources/resource-manifest.json`](../../app/backend/resources/resource-manifest.json) | 固化 3 个模拟 ACQ、`field-signals.zip`、`read_access.ps1` 的字节数与 SHA-256 |
| 构建脚本 | [`tools/build_sidecar.py`](../../app/tools/build_sidecar.py) | 构建 `stream_reader` 二进制并用 PyInstaller `--onefile` 打包 sidecar 与 `.build.json` 元数据 |
| 运行验收 | [`tools/verify_sidecar.py`](../../app/tools/verify_sidecar.py) | 独立启动冻结 sidecar，校验 `/health`、bootstrap/login、模拟器 CCD 帧、旧 Access 读取器与无残留退出 |
| 发布清单 | [`tools/build_release_manifest.py`](../../app/tools/build_release_manifest.py) | 校验 5 处版本号一致、WebView2 离线包、sidecar 元数据、验收索引、Authenticode 签名并输出 `internal-test-manifest.json` |
| 更新打包 | [`tools/package_update.py`](../../app/tools/package_update.py) | 基于已审计内部构建生成签名完整更新包元数据（不自动上传） |
| 契约生成 | [`tools/generate_manifest.py`](../../app/tools/generate_manifest.py) / [`tools/generate_api_contract.py`](../../app/tools/generate_api_contract.py) | 被 `frontend/package.json` 的 `build`（即 `tauri.conf.json` 的 `beforeBuildCommand`）以 `--check` 门禁执行 |

## 2. 桌面启动、租约监管与退出生命周期

```text
Tauri main.rs setup()
  ├─ Debug 模式可读取 GEOSPECTRUM_DEV_API_BASE (仅限 http://127.0.0.1:<port>)
  │   └─ 命中时 Phase = External，不拉起 sidecar
  ├─ 确定数据目录 data_dir:
  │   1. 显式 SPECTRUM_DATA_DIR
  │   2. app_local_data_dir() (%LOCALAPPDATA%\cn.geospectrum.desktop)
  │      └─ 同时把 %LOCALAPPDATA%\GeoSpectrum 作为 GEOSPECTRUM_LEGACY_DATA_DIR
  ├─ 建立监管目录 <data_dir>.sidecar/
  └─ sidecar.rs: start_for_previous()
      ├─ worker_has_exited(): Windows 以 share_mode(0) 独占打开 desktop-sidecar.lease 判断上一轮 worker 是否彻底退出
      ├─ 读取 desktop-sidecar-state.json：若缺失则 reconcile=0；若存在且 state != "idle" 或解析失败则 reconcile=1
      ├─ 在 127.0.0.1 上预留随机端口，生成 generation 与 32 位十六进制 process_key
      ├─ 写入 {generation, state: "starting"} 到 desktop-sidecar-state.json
      ├─ 拉起 geospectrum-backend --host 127.0.0.1 --port <port>
      │   └─ 通过 stdin 写入 "<process_key>\n"（不进命令行参数、不落盘）
      ▼
sidecar_entry.py
  ├─ _read_process_key(): 读取 ≤129 字节、校验 ASCII 与 ^[0-9a-f]{32}$
  ├─ 持 desktop_lease() (Windows msvcrt.LK_NBLCK 非阻塞锁)
  ├─ 校验 desktop-sidecar-state.json 归属当前 generation，记录 worker_pid 与 worker_birth (GetProcessTimes)
  ├─ prepare_legacy_data_directory() → prepare_database_upgrade()  [必须在 import backend.main 之前!]
  ├─ 延迟导入 backend.main，构造 Runtime(AppConfig(data_dir), process_key, sidecar_recovery) + create_app(runtime)
  ├─ 启动守护线程 stop_when_owner_leaves()：监听 stdin 字节或 EOF，触发 server.should_exit = True
  └─ DesktopServer.startup() 完成后打印 "GEOSPECTRUM_SIDECAR_READY"
      └─ Tauri 收到后切换 Phase = Running 并向前端 emit("backend-lifecycle")
```

### 异常退出与单次自动恢复

- Windows 下 Tauri 同时监听插件 `CommandEvent::Terminated` 和 PyInstaller 壳进程句柄 `wrapper.wait(u32::MAX)`，避免子进程持有管道导致父进程死亡被掩盖。
- 仅当处于 `ExitState::Idle`、进程已终止、`worker_has_exited` 为真、`marker.generation == current` 且尚未自动重启过（`!state.restarted`）时，允许自动以 `Phase::Recovering` 拉起一次（此时 `reconcile=1`，由 `Runtime.start_sidecar_recovery()` 对账中断采集）。
- 否则切到 `Phase::Blocked`，等待用户或前端调用 `retry_backend_start`。

### 普通关窗与后端清理

1. 主窗口 `CloseRequested` 或未授权的 `RunEvent::ExitRequested` 会先阻止直接退出，进入 `request_safe_exit()`。只有首次请求能把 `Idle` 切为 `Checking`，其间重复关窗不会再次发起清理。
2. 有配对服务时，后台线程向 `POST /api/v1/devices/prepare-exit` 发送带 `X-GeoSpectrum-Process-Key` 的回环请求（连接超时 2 秒，读取超时 180 秒）。`stop_response()` 校验 HTTP 200、`safe_to_exit=true` 且无错误。
3. 请求失败、超时或响应未确认停机时，`finish_desktop_exit()` 将错误写入标准错误流。无论是否确认，包括没有配对服务时，都会标记 `ExitState::Authorized` 并调用 `handle.exit(0)`，由 `RunEvent::Exit` 触发 `stop_sidecar()`。此状态只表示允许桌面进程退出，无法证明仪器已停。
4. `Sidecar::stop()` 分三层清理：
   - 向 stdin 写入 `"\n"` 触发优雅退出，最多等待 2s 让 `desktop-sidecar.lease` 释放。
   - 若 worker 仍在，核对 `marker.generation`、`worker_pid` 与 `worker_birth`（防 PID 复用误杀），调用 `TerminateProcess` 并等待 2s。
   - 最后等待或 `child.kill()` PyInstaller 壳进程。

## 3. 数据库副本升级与旧目录迁移

`sidecar_entry.py` 在 `import backend.main` 之前依次调用 `prepare_legacy_data_directory()` 与 `prepare_database_upgrade()`，确保 FastAPI `lifespan()` 只能打开已经验证通过的数据库。

### 3.1 旧数据目录迁移 (`prepare_legacy_data_directory`)

- 仅当目标 `geospectrum.sqlite3` 不存在且旧目录存在数据库时触发；若目标目录已存在但非空且无库，直接报 `UpgradeError`。
- 仅复制已知运行数据（数据库经 SQLite `backup()` API、`backups`、`logs`、`print-jobs`、`prints`、`last-upgrade.json`），写入 `legacy-data-migration.json` 后原子重命名。
- **旧目录永不删除或改写**，确保安装包回滚不会破坏历史数据。

### 3.2 数据库升级流程 (`prepare_database_upgrade`)

```text
1. _preflight(live_db): 只读检查 schema_migrations 连续性、是否大于 SCHEMA_VERSION、是否存在旧 points_json 帧
   └─ 若已是最新且无旧帧 → 直接返回 not_required
2. _source_snapshot(live_db): 最多尝试 3 次复制 DB + WAL，前后比较 SHA-256 确认只读快照稳定
3. _inspect(snapshot): PRAGMA integrity_check == "ok" 且 foreign_key_check == 0
4. 通过 SQLite backup() 生成备份到 backups/pre-upgrade-v<from>-to-v<to>-<stamp>-<id>.sqlite3，并拷贝至 tmp/upgrade-*.sqlite3
5. 若存在旧帧或早期开发单一标记 (v12–v16) → _repair_development_schema() 仅在暂存副本上修复
6. 在暂存副本执行 Database(staged_path).initialize()（跑完 v11–v39 迁移、默认数据与触发器）
7. 再次 _inspect(staged) 确认完整性与 schema_version == SCHEMA_VERSION (39)
8. 再次比对正式库 DB+WAL 哈希未变化 → os.replace(staged, live_db)，删除旧 -wal/-shm，写入 last-upgrade.json
   └─ 任一步异常且已完成切换时，尝试从备份经临时文件原子回滚
```

## 4. Tauri 命令与安全边界

### 4.1 暴露给前端的 11 个命令

| 分组 | 命令 | 所属文件 | 说明 |
|---|---|---|---|
| 运行时 | `runtime_config`、`retry_backend_start` | [`sidecar.rs`](../../app/src-tauri/src/sidecar.rs) | 返回 `{api_base, process_key, generation, status, recovered}` 或在 `Blocked` 时重试启动 |
| 文件导出 | `save_export_file` | [`main.rs`](../../app/src-tauri/src/main.rs) | 校验通过后弹原生保存对话框，同卷临时文件 `.geospectrum-<uuid>.tmp` + `sync_all()` + `rename()` 原子写入 |
| 文件/目录选择 | `select_backup_directory`、`select_legacy_directory`、`select_legacy_files`、`select_sample_file` | [`main.rs`](../../app/src-tauri/src/main.rs) | 选择备份/旧目录（联动 `OpenLocation` 记忆）；旧文件扩展名白名单 `mtd/cdt/cmt/edt/wdt/pdt/dat/sam/txt`；样品文件白名单 `sam/txt/xlsx`（`xlsx` 上限 5,000,000 字节，其余 64 MiB） |
| 签名更新 | `check_update`、`stage_update`、`finish_update`、`discard_update` | [`updater.rs`](../../app/src-tauri/src/updater.rs) | 清单上限 64 KiB、安装包上限 512 MiB；非本地审查模式强制 HTTPS、禁重定向、校验签名与 `MZ` 头 |

### 4.2 `validate_export()` 实际校验规则

- 必须是**叶子文件名**：禁止空串、`.`、`..`、目录分隔符、控制字符及 `<>:"/\|?*`。
- 扩展名白名单（大小写不敏感）：`pdf`、`csv`、`json`、`xls`、`xlsx`、`txt`、`log`、`sam`。
- 文件内容非空且不超过 `64 MiB`（`MAX_EXPORT_BYTES`）。
- 若扩展名为 `pdf`，必须以 `%PDF-` 开头；**非 PDF 文件当前不检查 `_content_type`，也不拦截字节中的 NUL**。
- 用户取消保存对话框返回 `Ok(None)`，前端不得提示保存成功。

### 4.3 更新安装的安全边界 (`updater.rs`)

- 前端不能传入更新 URL、公钥、可执行文件路径。端点与公钥仅来自 `tauri.conf.json` 的 `plugins.updater`。
- 只有当程序目录存在 `uninstall.exe`（安装版而非便携版）才允许直接安装；否则仅支持 `save_installer()` 保存到下载目录。
- `finish_update(..., install=true)` 和关窗共用 `ExitState`。安装前调用 `POST /api/v1/devices/prepare-update?version=<app_version>`（带进程密钥与用户 Bearer token）。服务不可用、请求失败或停机未确认时，`install_after_confirmation()` 恢复 `Idle` 并返回错误，保留后端运行。只有确认成功才会先执行 `stop_sidecar()` 再调用安装器，因为 Windows 更新器会直接退出进程并绕过 `RunEvent::Exit`。

## 5. 打包与内部发布链

```text
npm.cmd run release:internal   (app/package.json)
  │
  ├─ 1. python tools/build_sidecar.py
  │      ├─ 校验 resource-manifest.json (3 个 ACQ + field-signals.zip + read_access.ps1)
  │      ├─ 编译 legacy_reader stream_reader 二进制 (--add-binary)
  │      ├─ PyInstaller --onefile --collect-all uvicorn --hidden-import serial.serialwin32
  │      └─ 输出 src-tauri/binaries/geospectrum-backend-x86_64-pc-windows-msvc.exe 与 .build.json
  │
  ├─ 2. python tools/verify_sidecar.py
  │      ├─ 隔离临时目录 + 随机端口 + stdin 下发密钥启动冻结 exe
  │      ├─ 校验 /health (status=ok, schema_version=39)、bootstrap/login、模拟器连接与 CCD 帧变化、
  │      │  280-288.acq SHA-256、legacy-migration 诊断包含 windows-powershell-x86
  │      └─ 用 taskkill /T /F 清理进程树并确认无残留 PID
  │
  ├─ 3. tauri build --ci
  │      ├─ beforeBuildCommand: npm --prefix frontend run build
  │      │    └─ generate_manifest.py --check && generate_api_contract.py --check && tsc && vite build
  │      └─ 打出 NSIS 安装包（currentUser，内嵌 WebView2 offlineInstaller）
  │
  └─ 4. python tools/build_release_manifest.py
         ├─ 核对 5 处版本号一致 (package.json / tauri.conf.json / frontend/package.json / Cargo.toml / backend/__init__.py)
         ├─ 核对 WebView2 离线包配置、sidecar .build.json（含 schema_version 与 resource SHA-256）、无 s21- 测试扩展泄露
         ├─ 核对 docs/acceptance-reports/README.md 软件门禁全闭环（仅允许 S01/S14/S15 为 deferred_external）
         ├─ 检查无禁止目录混入 (.local/tests/__pycache__/.pytest_cache/node_modules/target/data)
         ├─ 对 NSIS 安装包采集 Authenticode 签名状态
         └─ 输出 docs/releases/<version>/internal-test-manifest.json
```

> 补充说明：[`tools/verify_sidecar.py`](../../app/tools/verify_sidecar.py) 在脚本清理阶段使用 `taskkill /PID ... /T /F`；而桌面运行时的 `Sidecar::stop()` 使用 stdin 优雅退出 + 租约等待 + `worker_birth` 核验后的 `TerminateProcess` + wrapper `kill()`。

## 6. 外部门禁与常见避坑点

当前构建**仅作为未签名内部测试包**，`tauri.conf.json` 中 `plugins.updater.endpoints` 与 `pubkey` 保持为空。以下外部门禁尚未关闭：

- 代码签名证书缺失（`code_signing_certificate: missing_external`）。
- 干净 Windows 10 / 11 虚拟机安装、升级与卸载复验（`clean_windows_10_vm`、`clean_windows_11_vm: pending_external`）。
- S14 自动转角真实协议与硬件证据（`real_turntable_hardware: deferred_external`）。
- S15 汞灯真实协议与硬件证据（`real_mercury_lamp_hardware: deferred_external`）。

常见避坑点：

- **禁止提前导入 `backend.main`**：修改 `sidecar_entry.py` 时，所有数据目录迁移和 `prepare_database_upgrade()` 必须保持在 `from backend import main` 之前。
- **版本号必须 5 处同步**：发布前必须同步 `app/package.json`、`app/frontend/package.json`、`app/src-tauri/tauri.conf.json`、`app/src-tauri/Cargo.toml`、`app/backend/__init__.py`，否则 `build_release_manifest.py` 直接拒绝出包。
- **资源清单同步**：更新 `simulator/*.acq`、`field-signals.zip` 或 `read_access.ps1` 后必须同步 `resource-manifest.json` 并重新运行 `build_sidecar.py`（`.build.json` 会绑定哈希）。

## 7. 修改自检清单与验证命令

### 修改自检

- [ ] 新增/修改 Tauri 命令后：确认 `main.rs` 的 `generate_handler![]` 已注册、入参经过严格边界校验且不泄露任意路径写入能力。
- [ ] 修改 `sidecar.rs` 或 `sidecar_recovery.py` 后：验证进程租约、`worker_birth` 防误杀、`reconcile` 对账与单次恢复逻辑。
- [ ] 修改数据库升级或 `SCHEMA_VERSION` 后：验证全新库、历史库升级与失败回滚，并重新构建 sidecar 使 `.build.json` 对齐。
- [ ] 准备内部发布包前：确认 `manifest.generated.json`、`coreResponses.*` 与 5 处版本号均已更新且无未提交漂移。

### 验证命令

```powershell
cd app
cargo test --manifest-path src-tauri/Cargo.toml
python -m pytest -p no:cacheprovider tests/test_tauri_contract.py tests/test_runtime_resources.py tests/test_s21_release.py tests/test_sidecar_recovery.py
python tools/verify_sidecar.py
```

---
← 上一篇：[20 数据库与 API 装配](20_数据库与API装配.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md)
