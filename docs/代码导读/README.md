# GeoSpectrum 代码导读索引

本目录帮助开发者从“知道文件在哪”走到“理解模块边界、主流程与关键约束”。16 个正式模块的导读以 2026-12-20 的源码核对为基础。当前 SQLite 结构为 `v39`，新增[样品列表和校正线位来源](12_样品采集_acquisition.md#采集后保存的样品信息)。

执行修改前仍须先读 [AGENTS.md](../../AGENTS.md)、[PLAN.md](../../PLAN.md) 与 [项目阅读指南](项目阅读指南.md)；工程版本与最新交付见 [当前交付与验收](../acceptance-reports/README.md) 与 [文档索引](../README.md)。

## 固定阅读链路

`main.py` 只负责应用装配。排查或修改具体功能时，建议沿下面这条固定链路追查：

```text
模块导读 (docs/代码导读/XX_*.md)
  → app/backend/modules/manifest.py（模块清单、权限、审计与导航键）
  → app/backend/api/<module>.py（api/__init__.py 显式注册路由）
  → app/backend/schemas/<module>.py（请求/响应模型）
  → app/backend/modules/<module>/ 或同名单文件（应用服务与领域算法）
  → app/backend/migrations/（baseline v10 + v11–v39 增量迁移与触发器，db.py 调度）
  → app/frontend/src/api/<business>.ts（前端类型与请求封装）
  → app/frontend/src/pages/ 对应页面与共用组件
  → app/tests/ 对应测试与 docs/acceptance-reports/ 验收报告
```

每份模块导读均按统一结构组织：TL;DR 边界摘要、速查卡片、模块定位与边界、代码入口总览、核心对象与数据表、主流程与关键机制（含 ASCII 流程图）、关键约束与避坑点、推荐阅读顺序与修改自检。

## 跨层导读（19–21）

| 序号 | 导读 | 覆盖范围 |
|---|---|---|
| 19 | [19_前端架构.md](19_前端架构.md) | React 状态管理、认证入口、导航推导、页面分派、API 适配与共用谱图组件 |
| 20 | [20_数据库与API装配.md](20_数据库与API装配.md) | FastAPI 组合根、显式路由注册、Pydantic 契约、SQLite `v11–v39` 迁移、事务与错误边界 |
| 21 | [21_Tauri与发布链.md](21_Tauri与发布链.md) | Tauri 桌面启动、进程密钥、sidecar 启停、数据库升级、原生文件保存与发布构建 |

## 16 个正式模块

清单文件 [manifest.py](../../app/backend/modules/manifest.py) 共注册 **16 个正式模块键**。编号 `01–18` 中，`13` 与 `14` 不是独立清单键，而是分别配对挂在 `acquisition` 与 `devices` 下的历史/专项子导读：

- **`devices`（序号 10）**：路由同时绑定 `devices_router` 与 `mercury_calibration_router` → 配对阅读 [10 设备配置与模拟器](10_设备配置与模拟器_devices.md) 与 [14 汞灯校准](14_汞灯校准_mercury-calibration.md)。
- **`acquisition`（序号 12）**：路由同时绑定 `acquisition_router` 与 `hardware_acquisition_router` → 配对阅读 [12 样品采集](12_样品采集_acquisition.md) 与 [13 硬件转角采集](13_硬件转角采集_hardware-acquisition.md)。

| 序号 | 清单键 | 导读 | 主要步骤 |
|---|---|---|---|
| 01 | `core` | [01_运行基础_core.md](01_运行基础_core.md) | S01 |
| 02 | `about-diagnostics` | [02_关于与诊断_about-diagnostics.md](02_关于与诊断_about-diagnostics.md) | S01、S20 |
| 03 | `auth` | [03_身份与审计_auth.md](03_身份与审计_auth.md) | S02 |
| 04 | `methods` | [04_方法谱线与打印_methods.md](04_方法谱线与打印_methods.md) | S03–S05 |
| 05 | `legacy-migration` | [05_旧方法与配置迁移_legacy-migration.md](05_旧方法与配置迁移_legacy-migration.md) | S06 |
| 06 | `sample-queues` | [06_样品队列_sample-queues.md](06_样品队列_sample-queues.md) | S07 |
| 07 | `spectrum-migration` | [07_旧光谱迁移_spectrum-migration.md](07_旧光谱迁移_spectrum-migration.md) | S08 |
| 08 | `result-migration` | [08_旧结果迁移_result-migration.md](08_旧结果迁移_result-migration.md) | S09 |
| 09 | `spectrum-viewer` | [09_光谱查看_spectrum-viewer.md](09_光谱查看_spectrum-viewer.md) | S10 |
| 10 | `devices` | [10_设备配置与模拟器_devices.md](10_设备配置与模拟器_devices.md) · 配对：[14_汞灯校准_mercury-calibration.md](14_汞灯校准_mercury-calibration.md) | S11、S15 |
| 11 | `dispersion` | [11_色散校准_dispersion.md](11_色散校准_dispersion.md) | S12 |
| 12 | `acquisition` | [12_样品采集_acquisition.md](12_样品采集_acquisition.md) · 配对：[13_硬件转角采集_hardware-acquisition.md](13_硬件转角采集_hardware-acquisition.md) | S13–S14 |
| 15 | `analysis` | [15_分析与标准曲线_analysis.md](15_分析与标准曲线_analysis.md) | S16–S17 |
| 16 | `postprocessing` | [16_后处理_postprocessing.md](16_后处理_postprocessing.md) | S18 |
| 17 | `reports` | [17_报告_reports.md](17_报告_reports.md) | S19 |
| 18 | `maintenance` | [18_维护与帮助_maintenance.md](18_维护与帮助_maintenance.md) | S20 |

## 当前实现的物理边界

业务逻辑主要位于 `app/backend/modules/`，但以下横切内容仍集中装配维护：

- **模块与导航契约**：[manifest.py](../../app/backend/modules/manifest.py) 是唯一来源，同步生成 [manifest.generated.json](../../app/manifest.generated.json)。
- **API 路由装配**：路由按业务分文件置于 `app/backend/api/`，在 [api/\_\_init\_\_.py](../../app/backend/api/__init__.py) 显式绑定到 16 个正式模块键（含上述 2 组配对子路由）。
- **请求与响应契约**：Pydantic 模型按业务位于 `app/backend/schemas/`，[schemas/\_\_init\_\_.py](../../app/backend/schemas/__init__.py) 仅做显式兼容导出。
- **数据库与迁移**：连接与写边界集中在 [db.py](../../app/backend/db.py)，表结构、默认数据、不可变触发器与 `v11–v39` 顺序增量迁移由 [migrations/\_\_init\_\_.py](../../app/backend/migrations/__init__.py) 编排。
- **前端接口与外壳**：类型与请求按业务置于 `app/frontend/src/api/`（[index.ts](../../app/frontend/src/api/index.ts) 仅组合兼容导出）；认证状态在 [App.tsx](../../app/frontend/src/App.tsx)，导航推导在 [navigation.ts](../../app/frontend/src/navigation.ts)，页面分派在 [WorkspaceApp.tsx](../../app/frontend/src/layout/WorkspaceApp.tsx)，跨页状态订阅在 `app/frontend/src/stores/`（含 `runtimeEventsStore`、`deviceStatusStore`、`shellLayoutStore`、`themeStore`、`workbenchStore`、`hardwareLockStore`）。

因此各导读会同时区分“模块拥有的业务职责”和“当前集中装配的位置”。新增代码应维持现有模块边界，不要假设工程已拆成完全独立的物理包。

## 文档维护规则

- 模块新增或变更公开流程、状态机、数据表、迁移版本、API 契约或安全门禁时，同步更新对应导读。
- 仅调整界面文案或局部 CSS 样式时，无需机械改写模块导读。
- 文档中的函数名、文件名、表名、迁移号和枚举值属于定位锚点；代码重命名或删除后必须同步修正或清理。
- 旧版事实发生变化时，先更新证据与 `PLAN.md`，再更新本目录的解释。
- 文档只能描述真实实现，不得使用“预期”“将来会有”掩盖未实现功能。

---

[项目阅读指南](项目阅读指南.md) · [文档首页](../README.md) · [文档维护规则](../归档/README.md#文档维护规则)
