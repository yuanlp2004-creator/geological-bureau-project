# 10 设备配置与模拟器（`devices`）

> 本模块负责设备档案与通讯口管理、Windows 串口/蓝牙发现、共享设备独占权协调、ACQ 确定性模拟器、真实 CCD 串口传输（`SerialAcqAdapter`）与本机电机转角适配（`MotorTurn`），以及只读历史汞灯会话查询（`LegacyMercuryService`）。本模块**不**负责生成样品/谱图业务记录，**不**承担现场硬件验收结论，也**不**直接操作 Windows 蓝牙配对或对非 CCD 串口下发未知协议命令。

| 速查项 | 内容 |
| --- | --- |
| 清单键 | `devices`（[`modules/manifest.py`](../../app/backend/modules/manifest.py)） |
| 对应步骤 | S11（设备配置与模拟器）及后续串口/蓝牙/对中演进 |
| 后端入口 | [`api/devices.py`](../../app/backend/api/devices.py)（`/api/v1/devices`）；[`modules/devices/service.py`](../../app/backend/modules/devices/service.py) |
| 前端入口 | [`DeviceDebugPage.tsx`](../../app/frontend/src/pages/devices/DeviceDebugPage.tsx)（`view="device"` 连接与参数、`view="alignment"` 调试对中） |
| 核心数据表 | `device_profiles`、`device_runtime_state`、`device_bluetooth_hidden`、`app_metadata`（电机绑定键 `devices.motor_binding.{profile_id}`）、`mercury_sessions`、`mercury_frames`、`mercury_alignment_versions` |
| 核心验证测试 | [`tests/test_s11_devices.py`](../../app/tests/test_s11_devices.py)；历史兼容另见 [`tests/test_s15_mercury_calibration.py`](../../app/tests/test_s15_mercury_calibration.py)、[`tests/test_legacy_read_parity.py`](../../app/tests/test_legacy_read_parity.py) |

## 1. 模块定位与边界

`devices` 是整个后端与仪器硬件交互的唯一出口，依赖 `core`、`auth`、`methods`，权限集合为 `devices.read`、`devices.write`、`devices.execute`、`mercury-calibration.read`。

- **负责**：
  - 设备档案 CRUD、当前活跃档案/通讯口选择（`device_runtime_state`）、屏幕坐标换算与参数校验。
  - Windows 串口枚举与已配对蓝牙设备查询/隐藏（只读，不主动扫描或配对）。
  - 进程内硬件独占锁与交接（`DeviceOwnership` / `CaptureDevice`），覆盖调试对中（`alignment`）、样品摄谱（`sample-acquisition`）、蒸发摄谱（`evaporation-acquisition`）和色散采集（`dispersion`）。
  - 基于捆绑 `.acq` 样本的确定性模拟器（`AcqSimulatorAdapter`）及可选现场回放/信号渲染（`field_signal.py`、`replay.py`）。
  - 经旧源码确认的 SpecDirect 真实 CCD 串口传输（`SerialAcqAdapter`）及 Win32 底层接收缓冲/错误检测（`WindowsReceive`）。
  - 通过本机 RtuMotor HTTP 服务（默认 `127.0.0.1:8790/api/v1/motors`）执行已标定转角定位与停机确认（`MotorTurn`）。
  - 历史汞灯会话的只读查询（详见 [14 汞灯校准](14_汞灯校准_mercury-calibration.md)）。
- **不负责**：
  - 实时调试流（`DeviceEvent`）刻意不包含样品标识，不会写入样品或谱图业务表。
  - 模拟器通过仅证明应用状态机、帧解析与故障收尾正确，不代表真实硬件协议或现场精度获证（验收边界见 [验收索引](../acceptance-reports/README.md)）。
  - `mercury_calibration` 已无独立写接口，历史数据仅由本模块只读暴露；现行对中操作在「设备调试 → 调试对中」中切换工作转角并观察三路 CCD。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 模块清单 | [`manifest.py`](../../app/backend/modules/manifest.py) | 定义 `DEVICE_MANIFEST`：权限、审计动作、诊断表、能力与两个导航入口（设备连接 / 调试对中） |
| 公开出口 | [`__init__.py`](../../app/backend/modules/devices/__init__.py) | 统一导出常量、校验器、适配器、`DeviceService`、`DeviceOwnership`、`MotorBinding` 与 `LegacyMercuryService` |
| API 路由 | [`api/devices.py`](../../app/backend/api/devices.py) | `/api/v1/devices/*` 端点：端口/蓝牙、档案与电机绑定、连接测试、连接/断开、调试启停/步进/转角、桌面退出与更新前检查 |
| 请求模型 | [`schemas/devices.py`](../../app/backend/schemas/devices.py) | `DeviceProfileCreate`、`DeviceProfileUpdate`、`DeviceConnectRequest`、`DeviceDebugTurnRequest`、`DevicePortSelection`、`DeviceDebugStartRequest` |
| 应用服务 | [`service.py`](../../app/backend/modules/devices/service.py) | `DeviceService` 唯一持有调试适配器与转角状态，协调连接测试、交接、停机重试、审计与诊断快照 |
| 独占协调 | [`ownership.py`](../../app/backend/modules/devices/ownership.py) | `DeviceOwnership` / `CaptureDevice`：内存级串口/设备占用、取消信号、交接与停机回执 |
| 常量与错误 | [`values.py`](../../app/backend/modules/devices/values.py) | `ACQ_FRAME_COUNT=3`、`ACQ_CCDS_PER_FRAME=2`、`ACQ_POINTS_PER_CCD=2048`、`AcquisitionState`、`DeviceEvent`、`DeviceError` |
| 档案校验 | [`profiles.py`](../../app/backend/modules/devices/profiles.py) | `validate_profile()`、`screen_conversion()`、`DEFAULT_BAUD_RATES` |
| 档案仓储 | [`catalog.py`](../../app/backend/modules/devices/catalog.py) | `DeviceProfiles` 只读查询与 `capture_ccds()` CCD 子集校验 |
| 帧协议 | [`protocol.py`](../../app/backend/modules/devices/protocol.py) | `parse_acq_frame()`、`_ccd_points()`（含镜像映射）、`DeviceAdapter` Protocol |
| 工厂 | [`factory.py`](../../app/backend/modules/devices/factory.py) | `create_device_adapter()`：按 `transport` 返回 `SerialAcqAdapter` 或 `AcqSimulatorAdapter` |
| 模拟器 | [`simulator.py`](../../app/backend/modules/devices/simulator.py) | `AcqSimulatorAdapter`、捆绑样本 `280-288.acq` / `291-299.acq` / `303-310.acq`、`confirm_simulated_turn()` |
| 模拟信号 | [`field_signal.py`](../../app/backend/modules/devices/field_signal.py) / [`replay.py`](../../app/backend/modules/devices/replay.py) | `simulate_signal()`、`MethodSignal`（`field-ccd-v2` / `method-peaks-v1`）与可选本地回放库 `simulator/field-v1.sqlite3` |
| 真实串口 | [`serial_acq.py`](../../app/backend/modules/devices/serial_acq.py) | `SerialAcqAdapter`：旧协议 `F0/pre/cycle/count/F0`、暗帧转换与 `00` 结束指令，后台线程独占采集时钟，`monitor_capture()` 独立落盘 |
| Win32 接收 | [`serial_windows.py`](../../app/backend/modules/devices/serial_windows.py) | `WindowsReceive`：直接调用 `SetupComm`、`GetCommProperties`、`PurgeComm`、`ClearCommError` 与重叠 `ReadFile` |
| 端口与蓝牙 | [`ports.py`](../../app/backend/modules/devices/ports.py) / [`bluetooth.py`](../../app/backend/modules/devices/bluetooth.py) | `available_serial_ports()`、`bluetooth_connections()`、`validate_bluetooth_binding()`；通过 `bthprops.cpl` 读取 Classic Bluetooth 状态 |
| 电机转角 | [`motor_turn.py`](../../app/backend/modules/devices/motor_turn.py) | `MotorBinding`、`MotorTurn`、`prepare_motor_turn()`、`requires_motor()`：校验 COM 口不冲突并调用本机 RtuMotor 服务 |
| 连续序列 | [`capture_sequence.py`](../../app/backend/modules/devices/capture_sequence.py) | `CaptureSequence`：按任务序列顺序执行多角采集并支持取消与退出前收尾 |
| 历史汞灯 | [`legacy_mercury.py`](../../app/backend/modules/devices/legacy_mercury.py) | `LegacyMercuryService`：只读查询历史汞灯选项、会话、帧与校准版本 |
| 前端 API | [`api/devices.ts`](../../app/frontend/src/api/devices.ts) | 类型定义与 `devicesApi` 请求封装（连接测试超时 `150_000 ms`，转角切换超时 `390_000 ms`） |
| 前端页面 | [`DeviceDebugPage.tsx`](../../app/frontend/src/pages/devices/DeviceDebugPage.tsx) | 顶部页签容器：`device`（「连接与参数」）与 `alignment`（「调试对中」；传入 `initialView="mercury"` 时亦落到 `alignment`） |
| 参数表单 | [`DeviceParameters.tsx`](../../app/frontend/src/pages/devices/DeviceParameters.tsx) / [`SoftwareParameters.tsx`](../../app/frontend/src/pages/devices/SoftwareParameters.tsx) | 通讯口/蓝牙选择、设备档案参数保存与软件级分析参数 |
| 调试对中 | [`AcquisitionPage.tsx`](../../app/frontend/src/pages/devices/AcquisitionPage.tsx) / [`AlignmentMonitor.tsx`](../../app/frontend/src/pages/devices/AlignmentMonitor.tsx) / [`alignmentView.ts`](../../app/frontend/src/pages/devices/alignmentView.ts) | 连接诊断、启停轮询（850 ms）、转角切换与三路 CCD 实时曲线交互（扣背景、十字光标、区域放大、一线一点/一线四点/十倍 CCD） |

## 3. 核心对象与数据表

- **持久化数据表**（与 `DEVICE_MANIFEST.diagnostic_tables` 一致）：
  - `device_profiles`：保存设备名称、传输方式（`simulator` / `serial`）、串口号（`1–256`）、波特率、镜像标志、帧布局（`frame_count` / `ccds_per_frame` / `points_per_ccd` / `ccd_indices_json`）、允许漂移（`allow_ccd_drift_um`，200–500 μm 整数）、点宽、保护时间、屏幕物理宽度/分辨率与启用状态。
  - `device_runtime_state`：单行表（`id=1`），记录当前选中的 `profile_id`。
  - `device_bluetooth_hidden`：用户从列表中隐藏的蓝牙设备 MAC 地址（12 位大写十六进制）、名称与审计信息。
  - `app_metadata`：存放电机绑定 JSON，键名为 `devices.motor_binding.{profile_id}`（由 `motor_turn.py` 读写，含 `bluetooth_address`、`motor_port`、`api_port`、`calibration_id`、`angles` 及可选 `evidence`）。
  - `mercury_sessions`、`mercury_frames`、`mercury_alignment_versions`（及关联的 `mercury_reference_lines`、`mercury_session_lines`、`mercury_messages`、`mercury_traces`、`mercury_active_alignments`）：历史只读汞灯表，详见 [14 汞灯校准](14_汞灯校准_mercury-calibration.md)。
- **核心领域对象**：
  - `AcquisitionState`：`idle` / `connecting` / `connected` / `debugging` / `stopping` / `error`。
  - `DeviceEvent`：不可变事件结构，携带 `event_type`、`state`、`occurred_at`、`correlation_id`、`frame_index`、`frame_count`、`ccds`、`message`、`details`。
  - `DeviceUse`（`ownership.py`）：记录当前持有者 `owner`、`profile_id`、`transport`、`port`、`state`（如 `reserved` / `testing` / `connecting` / `connected` / `debugging` / `turning` / `stopping` / `capturing` / `stop_unconfirmed`）、`task_id`、`sequence`、`cancel` 事件与 `error`。
  - `MotorBinding` / `MotorAngle` / `MotorPositionEvidence`（Pydantic 严格模型，`extra="forbid"`，禁止 `inf`/`nan`）。
- **默认 ACQ 帧常量**：每次传输 `ACQ_FRAME_COUNT=3` 帧、`ACQ_CCDS_PER_FRAME=2` 个 CCD、`ACQ_POINTS_PER_CCD=2048` 点，单帧 `1 + 2*2048*2 = 8193` 字节，总长 `ACQ_BYTES = 24579` 字节，正常帧头字节 `ACQ_HEADER_GOOD = 0`。

## 4. 主流程与关键机制

```text
前端 DeviceDebugPage / 采集模块
          │
          ▼
   api/devices.py  ──权限与参数校验──▶  DeviceService (RLock)
                                              │
                     ┌────────────────────────┼────────────────────────┐
                     ▼                        ▼                        ▼
              DeviceOwnership        create_device_adapter()     prepare_motor_turn()
          (独占/交接/取消/停机回执)   ┌────────┴────────┐      (校验独立COM + motor-api.key)
                                      ▼                 ▼                │
                             AcqSimulatorAdapter  SerialAcqAdapter       ▼
                             (捆绑.acq/信号回放)  (后台线程独占时钟)  MotorTurn HTTP
                                                        │          (127.0.0.1:8790)
                                                        ▼
                                                  WindowsReceive
                                         (SetupComm/ClearCommError/ReadFile)
```

1. **连接与连接测试**：`select_port()` 将选中的 COM 口或模拟器映射为兼容的 `device_profiles` 记录并写入 `device_runtime_state`。调用 `POST /api/v1/devices/profiles/{profile_id}/connection-test` 时，先经 `DeviceOwnership.reserve()` 占有设备（允许从 `alignment` 的 `connected` 状态安全交接），真实串口只发送 1 帧燃烧测试并在完成后断开，不产生样品记录；若 `purpose` 为 `acquisition` / `dispersion`，会验证对应执行权限并设置交接标记。
2. **模拟回放与信号渲染**：`AcqSimulatorAdapter` 读取捆绑样本并通过 `parse_acq_frame()` 校验字节长度、帧头与镜像映射；`_ccd_points()` 在非镜像模式下按旧 Delphi `Acq2Ccd` 顺序（CCD0 取末帧第 2 槽，CCD5 取首帧第 1 槽）取值，镜像模式下按顺序取样并反转数组。对中模式（`alignment=True`）下通过 `simulate_signal()` 叠加现场模型信号，`fault_frame` 用于可复现注入传输故障。
3. **真实串口采集时钟**：`SerialAcqAdapter` 由后台线程 `legacy-ccd-reader` 独占串口读写，HTTP 轮询（`step_debug`）只从队列读取最新事件，**不**控制物理采集时钟。发送 `0xF0, pre, burn, count, 0xF0` 启动后，预激结束丢弃缓存，按 `0.25 s` tick 周期读取燃烧帧；转换暗帧前发送新周期字节并消费 1 个完整转换帧；结束时发送 `0x00` 并等待完整结束响应才置 `_stop_confirmed=True`。
4. **Windows 底层接收与边界保护**：`pySerial 3.5` 会丢弃 `ClearCommError` 标志并忽略缓冲区设置返回值，因此 `WindowsReceive` 直接复用句柄调用 `SetupComm(64KB, 4KB)`、`GetCommProperties`、`PurgeComm`、`ClearCommError` 与重叠 `ReadFile`。出现缺帧尾部时仅在三个组头均正常且有明确时间槽的情况下隔离并记录 `frame_gap`，绝不在 ADC 数据中扫描 `0x00` 猜测帧头。
5. **停机未确认与恢复闭环**：一旦发生 `serial_stop_unconfirmed` 或 `motor_stop_unconfirmed`，`DeviceOwnership` 会保留 `stop_unconfirmed` 占位而不释放端口，阻止后续切换或新连接。前端通过以下显式路径恢复：
   - 连接测试停机重试：`POST /api/v1/devices/connection-test/retry-stop`（按原发起人或 `devices.execute` 校验）。
   - 人工确认停机：`POST /api/v1/devices/disconnect?confirmed_connection_test_id=...`。
   - 对中交接释放重试：`POST /api/v1/devices/disconnect?retry_alignment_release_id=...`。
6. **调试对中与转角切换**：`DeviceService.switch_debug_angle()` 在切换期间持有 `_turn_cancel` 事件并清空 `_angle`/`_settled_at`；`step_debug()` 会丢弃转角到位前开始曝光的旧帧，防止画面把旧角光谱误标成新角。真实设备通过 `MotorTurn` 读取 `database.path.parent / "motor-api.key"` 凭据，禁止 HTTP 重定向与代理，先 `preflight()` 再 `/move`、轮询 `/operations/{id}`，到位后 `/refresh` 二次校验位置与速度。
7. **桌面退出与安装更新**使用两个仅允许配对桌面进程调用的内部端点。
   - 普通关窗调用 `POST /api/v1/devices/prepare-exit`，后端执行 `runtime.shutdown()` 并返回结果。请求失败或停机未确认时，桌面程序把错误写入标准错误流，仍继续退出。窗口关闭不能证明仪器已停。
   - 应用内安装调用 `POST /api/v1/devices/prepare-update`，还需要版本一致、`maintenance.write` 权限和更新预留成功。设备仍连接、正在转角、停机待处理或收尾失败时，后端撤销预留，桌面程序中止安装。详见[桌面退出流程](21_Tauri与发布链.md#普通关窗与后端清理)。

## 5. 关键约束与避坑点

- **真实串口硬限制**：`SerialAcqAdapter.connect()` 仅放行波特率 `{460800, 921600}` 与固定布局 `(3, 2, 2048)`；时间参数 `legacy_ticks()` 必须为 `0.25 s` 的整数倍（预激 `0–10 s`，燃烧/暗帧周期 `1–2 s`），燃烧帧+暗帧+转换帧总数不超过 `255`。
- **局部更新不能绕过全量校验**：`update_profile()` 将局部字段与现有记录合并后再次执行完整 `validate_profile()`；且设备被当前档案占用时，仅允许修改 `screen_width_mm`、`screen_resolution_px` 显示参数，修改连接参数会返回 `409 device_busy`。
- **CCD 与电机 COM 口必须隔离**：`_validate_ports()` 强制要求 CCD 与蓝牙电机使用两个不同的真实 COM 口，并校验 Windows BTHENUM 分配的远端蓝牙地址与该 COM 口一致（`000000000000` 本地传入端口会被忽略）。
- **连接测试超时与前端对齐**：真实串口连接测试可能涉及两个保护时间窗口，因此前端 [`api/devices.ts`](../../app/frontend/src/api/devices.ts) 将 `connectionTestTimeoutMs` 设为 `150_000 ms`，转角切换设为 `390_000 ms`，修改后端超时时需同步核对。
- **不以未确认停机冒充成功**：`SerialAcqAdapter.disconnect()` 与 `stop_debug()` 均显式标记 `"physical_safe_state": "unverified"`，不要在文档或 UI 中把串口关闭或模拟器停止等同于仪器物理安全态已核验。
- **第一视图区固定**：`AlignmentMonitor` 中第 0 视图区的 CCD 选择被禁用，且下拉列表会排除其他视图区已显示的 CCD，这是对旧版 `FmDebug` 行为的兼容保留。

## 6. 推荐阅读顺序与修改自检

- **推荐阅读顺序**：
  `values.py` → `profiles.py` → `protocol.py` → `ownership.py` → `factory.py` → `simulator.py` → `serial_windows.py` / `serial_acq.py` → `motor_turn.py` → `service.py` → `api/devices.py` → `DeviceDebugPage.tsx` / `AcquisitionPage.tsx` → `test_s11_devices.py`。
- **修改自检清单**：
  - [ ] 创建/更新设备档案是否都经过完整 `validate_profile()`，占用中修改连接参数是否仍被拒绝？
  - [ ] 修改 ACQ 帧常量或镜像逻辑时，是否同步检查 `_ccd_points()`、`parse_acq_frame()`、`field_signal.py` 及 `SerialAcqAdapter._transfer_seconds`？
  - [ ] 相同 `seed` 的模拟器输出与 `fault_frame` 故障注入是否仍可复现，且长跑内存有界？
  - [ ] 真实串口异常、超时、缺帧或 `stop_unconfirmed` 时，是否保留 `DeviceOwnership` 占用并留下审计与恢复入口？
  - [ ] 修改电机绑定或转角切换时，是否仍校验独立 COM 口、蓝牙绑定、标定范围及到后 `/refresh` 复核？
  - [ ] 未将模拟器或软件连接测试结果描述为真实硬件现场验收通过。
- **最小验证命令**（在 `E:\地质局\app` 下执行）：

```powershell
pytest tests/test_s11_devices.py tests/test_s15_mercury_calibration.py
```

← 上一篇：[09 光谱查看](09_光谱查看_spectrum-viewer.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[11 色散校准](11_色散校准_dispersion.md) →
