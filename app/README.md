# GeoSpectrum 应用开发说明

`app/` 包含新版源码、测试和构建工具。操作步骤见 [使用说明与手册](../docs/使用与说明/README.md)。

## 当前工程状态

模块及导航由 [模块清单](manifest.generated.json) 声明。首次启动时由后端按 [迁移顺序](backend/migrations/__init__.py) 初始化或升级 SQLite。

桌面配套后端为新库和已有库预置系统管理员 `spectrum`。升级时按内置标记更新旧账号，注销旧登录凭据。已有同名个人账户时保留其原密码和权限。固定账户使用普通密码哈希校验，不能改名、停用或重置。固定凭据跨安装通用，请按完整管理权限控制程序和凭据的分发。独立开发服务不会预置或登录该内置账户，空库仍手动初始化。

当前为未签名内部测试版，最新交付与未关闭项见 [当前验收状态](../docs/acceptance-reports/README.md)。

## 源码组织

| 路径 | 职责 |
|---|---|
| `backend/main.py`、`runtime.py` | FastAPI 生命周期与显式服务装配 |
| `backend/api/`、`schemas/` | 按业务划分的路由及请求/响应契约 |
| `backend/modules/` | 应用服务、算法、设备适配与领域数据处理 |
| `backend/db.py`、`migrations/` | 连接/事务、S10 基线、版本化迁移和默认数据 |
| `backend/printing/`、`resources/` | 公共打印调度与冻结程序必需资源 |
| `frontend/src/App.tsx`、`layout/` | 身份入口、导航与页面分派 |
| `frontend/src/stores/` | 运行消息、主题、设备状态、外壳布局、工作台快照和硬件操作协调 |
| `frontend/src/pages/`、`components/` | 业务工作区与共用谱图工具 |
| `frontend/src/api/`、`platform/` | HTTP/WebSocket、本机文件、剪贴板与确认交互 |
| `src-tauri/` | 单实例、随机本地端口、进程密钥、sidecar 和原生保存 |
| `tests/`、`tools/` | 自动化验证与构建工具 |
| `.local/` | 已忽略的开发数据、缓存、诊断与本机发布备份 |

主要模块包包括 `methods/`、`analysis/`、`acquisition/`、`devices/`、`dispersion/`、`spectrum_migration/` 和 `reports/`。历史转角查询与确认结果转存由 `acquisition` 提供，历史汞灯查询由 `devices` 提供。具体入口见 [代码导读](../docs/代码导读/README.md)。

方法使用草稿/发布与不可变版本；样品摄谱和蒸发摄谱有独立表单及任务列表，共用采集引擎。谱图观察与分析保留原始输入、曝光段及结果快照。`legacy_2_0_2` 和 `modern_v1` 两种计算档案同时保留。界面隐藏的兼容字段仍在载荷及必要输出中，不能按“没有编辑框”删除字段。

## 模拟信号

在「工具 → 设备连接」勾选「模拟设备（用于测试）」。调试对中使用 Hg 灯谱，色散使用 WDT，样品和蒸发使用 CMT 的分时信号。按已安装的 CCD 和镜像设置显示。模拟结果只能用于操作练习和软件验证，不能据此校准仪器或判定样品含量。

**多元素演示**。在 `app` 目录用 `python tools/prepare_simulation_demo.py "原演示库路径\geospectrum.sqlite3" ".local\runtime\multi-demo\data"` 生成独立副本。输入为脱敏演示包的「多元素演示方法」v8，仅启用模拟器。输出目录必须尚未创建。工具通过方法保存流程新增修订，在新版本上用默认停机策略采集 STD-01 至 STD-04 各两次，保留旧版本、谱图和报告。

启动独立演示窗口时将 `SPECTRUM_DATA_DIR` 指向新目录。保持该方法和 S11 模拟器，采完待测样后，在「样品分析」点「选择谱图」，勾选同一版本的「多元素模拟标准谱」8 条记录和新测记录，点「打开谱图」。校参考线、校正谱线后开始测量，在「分析计算」确认输出选项，按 Fe 直线、Mn 二次、Si 三次拟合。若弹出「数据检查」，先复核当前谱线的异常重复。最后一条谱线确认并合并出待测样结果后，直接打开「打印报告」。取消后可右键谱图，从「分析操作」重开「打印报告」或查看「合并记录」。

演示修订以 `simulation_model=method-peaks-v1` 标记，按方法的 CCD、峰位和标准含量生成带噪声的燃烧帧和暗帧。未标记的方法继续使用原有回放规则。

桌面程序优先从用户数据目录的 `simulator/field-v1.sqlite3` 只读选谱。以 D20 为例，预激发 3 秒、燃烧 20 帧、暗场 3 帧、周期均为 2 秒时可以回放实测点值。每次采集固定一条谱带，重复测量按种子轮换候选记录。调试事件中的 `field-replay-v1`、源 SHA-256 和零起始记录序号可追溯选谱。无同名样品时采用相近记录，无法预测新样品成分。无匹配标定时按物理 CCD 回放，角度不会自动换算为波长。

现场库约 1.81 GiB，独立于业务库、安装包和普通业务备份。新机器需要单独配置该文件。离线重建需 32 位 Jet、现场归档和对应的资料包。在 `app` 目录运行 `python tools/build_simulation_library.py --methods "资料包路径"`，将参数替换成 12 月 11 日的 `SpecDirect-方法强度及其他数据.zip` 路径。已有库只做校验。运行 `python tools/verify_simulation_library.py` 可用临时业务库复测。坏帧记录保留但不自动播放，空表不合成假记录。库损坏时报错。

要将 12 月 11 日包内的 PDT、DAT、SAM 加入已有模拟库，在 `app` 目录运行 `python tools/build_simulation_library.py --results "资料包路径"`。再次运行会逐条核对。全新建库时可同时传入 `--methods` 和 `--results`，两者均指向该包。原始文件和所有来源路径见 `sim_files`，矩阵及单元值见 `sim_results`、`sim_values`，队列位置见 `sim_queue_items`。这些历史数据供本地对照，程序不会自动启用旧队列或将历史结果填进新检测。对应规则详见[增量入库记录](../docs/acceptance-reports/S11/验收报告.md#2026-12-13-强度结果与样号入库)。

没有现场库的安装仍使用随包提供的 [数值模板](backend/resources/simulator/field-signals.zip)。仅离线复核需要现场归档、32 位 Jet 和 NumPy。进入 `app` 后运行 `python tools/build_field_signals.py` 可只读重算并逐字节核对模板，`python tools/verify_field_signals.py` 用另一批样品核对默认模拟谱。更新模板时使用 `--write` 并同步资源清单的大小和 SHA-256。[数据来源、模拟假设与实测对照](../docs/acceptance-reports/S11/验收报告.md#2026-12-13-现场谱图模拟信号)

## 开发环境（Windows PowerShell）

浏览器开发需要 Python 3.11+、Node.js、pnpm。前端测试使用 Node 的 `--experimental-strip-types`，需支持该选项的 Node 版本。桌面编译另需 Rust stable、MSVC Build Tools 和 WebView2。桌面包用 Windows 自带的 .NET Framework 4 编译器构建 x86 谱文件读取器，读取旧谱时需要 32 位 Jet 4.0。独立的旧方法读取工具使用 .NET 8 SDK 和 x86 .NET 8 Runtime。保留 32 位 Windows PowerShell 兼容路径，读取器不可用不影响常规服务启动。

以下初始化只需执行一次：

```powershell
cd 'C:\Users\Leo\Documents\Projects\地质局\app'
python -m venv .local\build-venv
.\.local\build-venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd ci
npx.cmd --yes pnpm@11.19.0 --dir frontend install --frozen-lockfile
```

请从 `app` 安装上面的 `requirements.txt`，其中包含 PDF 验证用的 PyMuPDF 和 Starlette 测试客户端使用的 httpx2。后端的模块诊断仍使用 httpx。桌面工具使用 `app/package-lock.json`，前端使用 `frontend/pnpm-lock.yaml`。

## 本地运行

终端 1，启动隔离开发后端：

```powershell
cd 'C:\Users\Leo\Documents\Projects\地质局\app'
$env:SPECTRUM_DATA_DIR = "$PWD\.local\runtime\dev"
.\.local\build-venv\Scripts\python.exe -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8787
```

终端 2，启动浏览器前端：

```powershell
cd 'C:\Users\Leo\Documents\Projects\地质局\app'
npm.cmd run frontend:dev
```

访问 [前端](http://127.0.0.1:5173) 与 [API 文档](http://127.0.0.1:8787/docs)。若使用 Tauri 开发模式，在终端 2 改为：

```powershell
$env:GEOSPECTRUM_DEV_API_BASE = 'http://127.0.0.1:8787'
npm.cmd exec -- tauri dev
```

正式运行数据默认在 `%LOCALAPPDATA%\cn.geospectrum.desktop`；开发/测试显式指定隔离目录，避免改动现有用户数据库。

## 桌面更新

在「帮助 → 关于软件」中开关更新推送。每个本机账号单独记住选择。接入更新源后，默认登录时和每 6 小时检查一次。发现更高版本才显示侧栏「更新」。关闭后仍可手动检查。未配置更新源的内部包不联网检查。

有维护权限的用户可以下载更新。安装版验证签名和版本后需确认「退出并安装」。先保存工作、结束摄谱并断开设备。直接运行 EXE 时只能保存已校验的安装包，安装后请从新安装的入口启动。更新不会改写便携目录。

### 准备内测更新

1. 参考 [Tauri 更新签名与静态清单](https://v2.tauri.app/plugin/updater/) 生成独立的更新密钥，单独保管私钥。在首次分发前，将公钥文件内容和清单的固定 HTTPS 地址分别写入 `src-tauri/tauri.conf.json` 的 `plugins.updater.pubkey` 和 `plugins.updater.endpoints[0]`，保留 `requireSignedVersion`。未带此配置的旧客户端需手动安装一次已配置版本。
2. 新版同步提升主包、前端、Cargo、Tauri 和后端的应用版本。构建器会检查版本一致性。将 `TAURI_SIGNING_PRIVATE_KEY_PATH` 指向受保护的密钥，按需通过构建环境提供 `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`。从 `app` 运行以下命令，替换下载地址和更新说明。

```powershell
npm.cmd run release:internal
npm.cmd run update:bundle -- --base-url 'https://下载域名/版本目录' --notes '本次更新说明'
```

3. `update:bundle` 核对发布清单中的配对程序，保留完整离线安装包，在 `.local/releases/update-版本号/` 生成省去 WebView2 的全量安装包和 `latest.json`。脚本只生成本地文件。内测分发时先放安装包，再更新清单。下载地址应直接返回文件，不经过重定向。无新版可返回 HTTP 204。

更新包签名独立于 Windows 代码签名。正式发布仍须完成 S21 的签名、安装升级、回退和真机验收。

## 软件激活与模块远程诊断

### 软件激活

既有部署默认沿用原授权策略。需要启用到期控制时，由部署方给启动 GeoSpectrum 的环境配置 `GEOSPECTRUM_ACTIVATION_PUBLIC_KEY`，值为 Ed25519 原始 32 字节公钥的 Base64。部署方在可信环境保管独立的私钥。配置后，管理员在「帮助 → 关于软件 → 软件激活」查看安装标识，并交给授权签发方。以下命令在签发环境的 `app` 目录执行，示例中的日期、标识及路径需替换为获准值。

签发前，把 `$issuerPath` 设为离线私钥的完整路径，把 `$activationPath` 设为授权文件的输出路径。

```powershell
python tools/sign_activation.py --private-key $issuerPath --installation-id '现场安装标识' --expires-at '2027-01-01T00:00:00+08:00' --output $activationPath
```

管理员在同一页面导入签名 JSON。续期使用同一安装标识及更晚的到期时间。验签、安装标识匹配和到期判断均在本机完成。受管部署到期后可查看历史资料、导入续期文件、继续或停止已开始的任务；新测量、摄谱和预热需有效授权。迁移受管部署前应妥善保管数据目录内的 `activation-installation.id` 和 `activation.json`，并保持受信任验签配置。离线到期判断依赖受管工作站的系统时钟与部署配置保护。

### 跨机器读取诊断

1. 现场管理员进入「帮助 → 关于软件 → 模块远程诊断」，选择时长并点击「开启诊断共享」。通过已批准的支持渠道向指定人员提供现场回环端口及临时访问令牌。
2. 支持人员使用已有可信网络通道和经现场 IT 授权的 SSH 转发账号。SSH 服务应与 GeoSpectrum 运行在同一现场主机上，并将该账号的转发目标限定为本次诊断端口。若现场主机只能经内网访问，应先接入已有的受管 VPN 或跳板。下面以现场端口 `52525`、支持端口 `18787` 为例。

```powershell
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18787:127.0.0.1:52525 tech@site-host
```

3. 支持人员在另一个 PowerShell 窗口输入临时令牌并读取快照。现场管理员可在同一授权期内点击「刷新共享快照」，支持人员重新执行读取即可获取新的自检结果和最多 40 条日志中的脱敏事件。快照中的 `checked_at` 标识本次采样时间。

```powershell
$supportToken = Read-Host '临时访问令牌'
Invoke-RestMethod 'http://127.0.0.1:18787/api/v1/support/snapshot' -Headers @{Authorization = "Bearer $supportToken"} | ConvertTo-Json -Depth 8
```

4. 排查结束后，现场点击「结束诊断共享」，支持端按 Ctrl+C 关闭转发。会话到期、开启者退出登录、授权被撤销或程序退出时，临时令牌失效。业务 API 继续使用原有回环端口与桌面进程密钥。诊断端口只接受固定快照的授权读取。

转发配置可参考 [OpenSSH 客户端手册](https://man.openbsd.org/ssh#L)和 [服务端 PermitOpen 说明](https://man.openbsd.org/sshd_config#PermitOpen)。

## 常用验证

在 `app` 目录执行，按改动风险选择：

```powershell
.\.local\build-venv\Scripts\python.exe -m pytest -q
npm.cmd --prefix frontend test
npm.cmd run frontend:build
.\.local\build-venv\Scripts\python.exe tools/generate_manifest.py
cargo test --manifest-path src-tauri/Cargo.toml
```

业务定向测试通常为 `tests/test_sXX_*.py`。新补齐流程见 `test_legacy_operator_workflows.py`、`test_gap_workflows.py`、`test_spec_gap_closure.py`；单位链见 `test_analysis_units.py`。前端 `npm test` 覆盖数值输入、传输、谱图、样号录入及工作台状态等逻辑。测试入口在 [前端 package.json](frontend/package.json)。

浏览器集成脚本在 `tests/*.mjs`，需要 Playwright、隔离后端/前端及相应种子数据。旧格式测试还依赖本机旧版资料或指定夹具。完整后端测试应在 `app/` 下运行；不要把历史定向测试数量写成当前全量结果。

用 `node tests/numeric_actions_browser.mjs` 和 `node tests/output_actions_browser.mjs` 在隔离 Edge 中检查输入、文件打开、导出、打印回执和账户刷新。两个脚本在浏览器内模拟请求和桌面命令，不调用真实设备或打印机。可通过 `PLAYWRIGHT_MODULE_PATH` 指定已安装的 Playwright 模块。

在 Windows 上运行 `node tests/frontend_api_browser.mjs --pages` 等集成用例时，若出现连接拒绝，先核对测试服务退出码及输出目录中的 `vite.log` 和 `backend.log`。本机 Node 24.15.0 下曾出现 Vite 进程退出码 `0xc0000409`，可用独立的 Node 22.24.0 复核，无需更改系统版本。

## 完整源码核对

在 `app` 目录运行 `python tools/source_snapshot.py`，在临时目录复制并核对当前工作树。清单按磁盘上的实际文件内容计算 SHA-256，包含未提交的正式源码、资源、测试、锁文件和构建校验依赖的 3 份模拟信号原件。工具排除本地运行目录、编译缓存、安装包及已删除文件。核对完会自动清理临时副本。

`--output 新目录` 保留副本，`--check 副本目录` 对照当前工作树，`--verify 副本目录` 可在没有 Git 的环境中按清单复查。请在安装依赖和构建前完成复查。仅为本机完整回归创建副本时，可在创建命令后加 `--with-test-samples`，额外复制测试用到的 11 份旧方法、配置、谱图和结果样本、3 份算法基准及验收索引。这些文件默认不随源码复制。

## 内部测试包构建

在当前终端激活构建环境后运行：

```powershell
cd 'C:\Users\Leo\Documents\Projects\地质局\app'
. .\.local\build-venv\Scripts\Activate.ps1
npm.cmd run release:internal
```

该命令顺序重建并验证 sidecar，再构建 Tauri/NSIS 并生成发布清单。失败时不能复用旧 sidecar 冒充本次产物。单独的构建/探针入口为 `tools/build_sidecar.py`、`tools/verify_sidecar.py`、`tools/build_release_manifest.py`。

本机根目录 `GeoSpectrum.exe` 与 `geospectrum-backend.exe` 是配套入口。配对版本及对应哈希见 [当前交付与验收](../docs/acceptance-reports/README.md)。

`tools/measure_tauri_startup.py` 只观察调试进程并主动收尾，不能证明 UI 就绪或自然退出。冻结 sidecar、浏览器、真实 QA WebView2、实体打印、硬件在环、干净系统安装和签名证据各自独立，详情按 [验收索引](../docs/acceptance-reports/README.md) 追踪。

---

[文档维护](../docs/归档/README.md#文档维护规则)
