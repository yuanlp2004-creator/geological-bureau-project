# 14 汞灯校准（`mercury-calibration` / 历史只读）

> 历史汞灯校准会话已并入 `devices` 模块并降级为**只读兼容查询**（`LegacyMercuryService`）。本部分负责保留并查询历史参考谱线、会话、原始帧、轨迹及版本关系，**不**提供任何新建会话、执行、应用或回滚接口，也**不**向真实串口发送任何汞灯控制命令。

| 速查项 | 内容 |
| --- | --- |
| 清单键 | 已无独立模块清单；权限 `mercury-calibration.read` 与表清单归属 `devices`（[`modules/manifest.py`](../../app/backend/modules/manifest.py)） |
| 对应步骤 | S15（历史汞灯校准；现行已转为只读兼容，现场对中见「设备调试 → 调试对中」） |
| 后端入口 | [`api/mercury_calibration.py`](../../app/backend/api/mercury_calibration.py)（`/api/v1/mercury-calibrations`）；[`modules/devices/legacy_mercury.py`](../../app/backend/modules/devices/legacy_mercury.py) |
| 前端入口 | 无独立页面；[`DeviceDebugPage.tsx`](../../app/frontend/src/pages/devices/DeviceDebugPage.tsx) 收到 `initialView="mercury"` 时自动切到「调试对中」（`alignment` / [`AcquisitionPage.tsx`](../../app/frontend/src/pages/devices/AcquisitionPage.tsx)） |
| 核心数据表 | `mercury_sessions`、`mercury_frames`、`mercury_alignment_versions`、`mercury_active_alignments`、`mercury_reference_lines`、`mercury_session_lines`、`mercury_messages`、`mercury_traces` |
| 核心验证测试 | [`tests/test_s15_mercury_calibration.py`](../../app/tests/test_s15_mercury_calibration.py)；[`tests/test_legacy_read_parity.py`](../../app/tests/test_legacy_read_parity.py) |

## 1. 模块定位与边界

在当前代码库中，`mercury-calibration` 已不再是可写的独立业务模块，其权限、诊断表与实现均归属于 `devices`：

- **负责**：
  - 保留历史汞灯校准参考谱线、会话上下文、消息/轨迹、原始测量帧及版本链路的只读 HTTP 查询。
  - 在返回原始帧点值（`include_points=true`）时校验二进制长度与 `SHA-256` 哈希一致性。
  - 供备份恢复与历史一致性演练继续校验 `mercury_frames` 与不可变版本记录。
- **不负责**：
  - **不再允许**创建会话（`POST /sessions` 返回 `405`），旧动作路径 `start` / `step` / `apply` / `rollback` / `stop` 均不存在（返回 `404`）。
  - 真实汞灯协议与抓包缺失；`options()` 明确返回 `"real_protocol_available": false`，串口入口不发送任何汞灯命令。
  - 现行现场对中操作已收拢到「设备调试 → 调试对中」（详见 [10 设备配置与模拟器](10_设备配置与模拟器_devices.md)），汞灯随仪器自动开启，现场验收范围见 [S15 验收报告](../acceptance-reports/S15/验收报告.md)。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| 模块归属 | [`manifest.py`](../../app/backend/modules/manifest.py) | `DEVICE_MANIFEST` 持有 `mercury-calibration.read` 权限与 `mercury_sessions`、`mercury_frames`、`mercury_alignment_versions` 诊断表 |
| API 路由 | [`api/mercury_calibration.py`](../../app/backend/api/mercury_calibration.py) | 仅注册 3 个 `GET` 路由：`/options`、`/sessions`、`/sessions/{session_id}`，均需 `mercury-calibration.read` |
| 查询服务 | [`legacy_mercury.py`](../../app/backend/modules/devices/legacy_mercury.py) | `LegacyMercuryService`：只读读取选项、会话列表与详情，`_unpack_points()` 校验点值长度与 SHA-256 |
| 模块导出 | [`devices/__init__.py`](../../app/backend/modules/devices/__init__.py) | 从 `backend.modules.devices` 对外导出 `LegacyMercuryService` |
| 关联档案 | [`devices/catalog.py`](../../app/backend/modules/devices/catalog.py) | `DeviceProfiles.by_id()` 读取历史会话引用的设备档案（含停用/归档档案） |
| 前端兼容 | [`DeviceDebugPage.tsx`](../../app/frontend/src/pages/devices/DeviceDebugPage.tsx) | 将旧视图参数 `initialView === 'mercury'` 重定向至 `alignment` 页签（「调试对中」） |
| 接口测试 | [`test_s15_mercury_calibration.py`](../../app/tests/test_s15_mercury_calibration.py) | 断言 OpenAPI 仅暴露 3 个 GET、写入返回 405/404、帧/版本数据库防篡改约束与版本关系 |
| 恢复演练 | [`test_legacy_read_parity.py`](../../app/tests/test_legacy_read_parity.py) | 在只读 SQLite 副本上验证 `LegacyMercuryService` 与 HTTP 返回完全一致及帧校验 |

## 3. 核心对象与数据表

- **API 兼容端点**（均需要 `mercury-calibration.read`，未认证返回 `401`）：
  - `GET /api/v1/mercury-calibrations/options`：返回启用的 `reference_lines`、启用的设备 `profiles`（含 `mercury_protocol_available` 与 `protocol_status` 标记）、CCD `layouts`、`active_alignments`、历史 `faults` 列表、`real_protocol_available: false` 及 `protocol_notice`。
  - `GET /api/v1/mercury-calibrations/sessions?limit=50`：`limit` 范围 `1–200`，按 `updated_at DESC` 返回会话摘要列表（默认不含原始点值）。
  - `GET /api/v1/mercury-calibrations/sessions/{session_id}?include_points=false`：返回会话详情，包括 `profile`、`layout`、`lines`、`messages`、`traces`、`frames`、`before_version`、`candidate_version`、`active_version` 与计算后的 `progress`。
- **历史数据表**：
  - `mercury_reference_lines`：参考谱线定义（波长、标签、相对强度、来源）。
  - `mercury_sessions` / `mercury_session_lines`：会话主记录（含 `status`、`safe_off`、`stabilized_frames`、`stabilization_frames` 及 JSON 快照字段）与关联谱线。
  - `mercury_frames`：原始测量帧，存储 `<{count}H` 小端 `points_blob` 与 `points_sha256`、`frame_sha256`；数据库层受完整性约束保护，禁止直接 `UPDATE` 篡改。
  - `mercury_messages` / `mercury_traces`：按顺序记录的历史消息与执行轨迹。
  - `mercury_alignment_versions` / `mercury_active_alignments`：不可变对中版本快照（`before_version_id`、`candidate_version_id`）及按 `(device_profile_id, ccd_layout_id)` 索引的当前活跃版本指针。

## 4. 主流程与关键机制

```text
历史调用方 / 备份校验
        │  GET /api/v1/mercury-calibrations/*
        │  (Bearer Token + mercury-calibration.read)
        ▼
api/mercury_calibration.py
        │
        ▼
LegacyMercuryService (database.read() 只读事务)
   ├─ options() ──▶ reference_lines + device_profiles + OpticalCatalog + active_alignments
   ├─ list_sessions(limit) ──▶ 取最近 N 个 session_id ──▶ 逐条调用 session()
   └─ session(session_id, include_points)
         ├─ _context(): 关联 device_profiles 与 ccd_layouts
         ├─ 读取 lines / messages / traces / frames
         ├─ include_points=true ──▶ _unpack_points(): 校验 len==count*2 与 SHA-256
         └─ 关联 before_version / candidate_version / active_version
```

1. **权限与路由收敛**：所有端点通过 `require_permission("mercury-calibration.read")` 校验，异常经 `translate_errors(DeviceError)` 转换为标准 HTTP 错误（如会话缺失返回 `404 mercury_session_not_found`，引用档案/布局缺失或帧校验失败返回 `409`）。
2. **默认轻量返回**：`include_points=false`（默认）时，`frames` 不包含 `points` 数组且省略 `points_blob`，同时会剔除 `last_event.ccds[*].points`，防止列表/详情查询产生大载荷。
3. **帧完整性校验**：`include_points=true` 时，`_unpack_points()` 严格验证 `len(blob) == count * 2` 以及 `sha256(blob) == points_sha256`，不一致立即抛出 `409 mercury_frame_invalid`，拒绝返回损坏或被篡改的帧数据。
4. **只读兼容与现行替代**：在旧版桌面跳转仍传入 `initialView="mercury"` 时，前端 `DeviceDebugPage` 直接进入 `alignment`（「调试对中」）页签；该页签通过 `/api/v1/devices/*` 完成连接、切换工作转角与观察三路 CCD 实时曲线。

## 5. 关键约束与避坑点

- **不要误建写接口**：`api/mercury_calibration.py` 与 OpenAPI 契约被 [`test_s15_mercury_calibration.py`](../../app/tests/test_s15_mercury_calibration.py) 锁定为仅含 3 个 `GET` 路径；如需新增现场调试能力，应走 `devices` 模块的现有接口。
- **历史不可变表防篡改**：`mercury_frames` 与 `mercury_alignment_versions` 在 SQLite 中受不可变约束保护，任何 `UPDATE` 会触发 `sqlite3.IntegrityError`。
- **协议可用性标记**：`options()` 中 `profile["mercury_protocol_available"]` 仅在 `transport == "simulator"` 时为 `True`，但顶层 `"real_protocol_available"` 固定为 `False`，不可据此推断真实串口支持汞灯命令。
- **性能注意**：`list_sessions(limit)` 会对每个 `session_id` 调用一次 `session()`（不含 `points_blob`），虽然轻量但若未来历史会话量大幅增长，应留意查询次数。
- **现场验收状态**：软件只读兼容与测试通过不等于真实仪器各转角汞谱已验收；现场仍需在「调试对中」逐角核对汞谱与停止动作。

## 6. 推荐阅读顺序与修改自检

- **推荐阅读顺序**：
  `api/mercury_calibration.py` → `modules/devices/legacy_mercury.py` → `DeviceDebugPage.tsx`（`initialView === 'mercury'` 分支）→ `test_s15_mercury_calibration.py` → `test_legacy_read_parity.py`。
- **修改自检清单**：
  - [ ] OpenAPI 是否仍只暴露 `/options`、`/sessions`、`/sessions/{session_id}` 三个 `GET` 端点？
  - [ ] 未认证请求是否返回 `401`，`POST /sessions` 是否返回 `405`，旧动作子路径是否返回 `404`？
  - [ ] `include_points=true` 是否仍通过长度与 `SHA-256` 校验后再解包 `<{count}H`？
  - [ ] `LegacyMercuryService` 是否能在 `?mode=ro` 只读 SQLite 数据库上正常运行？
  - [ ] `before_version`、`candidate_version`、`active_version` 的版本关系在应用/回滚历史记录中是否保持一致？
- **最小验证命令**（在 `E:\地质局\app` 下执行）：

```powershell
pytest tests/test_s15_mercury_calibration.py tests/test_legacy_read_parity.py -k mercury
```

← 上一篇：[13 硬件转角采集](13_硬件转角采集_hardware-acquisition.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[15 分析与标准曲线](15_分析与标准曲线_analysis.md) →
