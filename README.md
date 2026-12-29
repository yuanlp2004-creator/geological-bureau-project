# GeoSpectrum

GeoSpectrum 是兼容 SpecDirect 2.0.2 业务流程和旧数据格式的 Windows 光谱分析软件，覆盖方法配置、样品队列、色散／蒸发／样品摄谱、定量分析、重复性质控与报告输出。

> **当前状态**：未签名内部测试版（桌面与发布清单版本 `0.1.1`，SQLite schema `v38`，16 个正式业务模块）。真实设备到位精度、光源与现场硬件验收仍以外部门禁跟踪为准，见 [当前交付与验收](docs/acceptance-reports/README.md)。

## 快速启动

双击项目根目录的 `GeoSpectrum.exe`。同目录的 `geospectrum-backend.exe` 会由主程序自动拉起和关闭，请勿单独移动或只复制其中之一。

- 桌面版使用本机账户登录。内置管理员用户名为 `spectrum`，全小写。已有同名个人账户沿用原密码和角色。请妥善保管交付凭据，日常操作使用个人账户。
- 默认运行数据目录为 `%LOCALAPPDATA%\cn.geospectrum.desktop`（开发与测试请显式指定隔离 `SPECTRUM_DATA_DIR`）。
- 仅用于操作练习时，可在「工具 → 设备连接」勾选「模拟设备（用于测试）」，详见 [应用开发说明](app/README.md#模拟信号)。
- 通过 Git 获取源码后，按 [应用开发说明](app/README.md) 准备 Python / Node / Rust 环境并构建程序；配对 EXE 与本机旧版资料独立于 Git 源码分发。

## 架构快照

| 层次 | 技术栈 / 关键实现 | 权威锚点 |
|---|---|---|
| 桌面外壳 | Tauri 2（单实例、随机回环端口、进程密钥、sidecar 生命周期、原生保存与更新校验） | [Tauri 与发布链](docs/代码导读/21_Tauri与发布链.md) |
| 前端界面 | React 19 + TypeScript + Vite（清单驱动导航、主题与外壳状态、Canvas 谱图绘制） | [前端架构](docs/代码导读/19_前端架构.md) |
| 后端服务 | FastAPI + Pydantic（16 个正式模块、显式路由注册与契约导出、运行期权限与审计） | [模块清单](app/backend/modules/manifest.py) · [路由注册](app/backend/api/__init__.py) |
| 数据存储 | SQLite（WAL，S10 基线 + `v11–v38` 顺序增量迁移，不可变触发器） | [迁移顺序](app/backend/migrations/__init__.py) · [数据库网关](app/backend/db.py) |

## 我要做什么 → 去哪里看

| 我要做什么 | 推荐入口 |
|---|---|
| 上手操作、迁移旧数据、排查常见问题 | [使用说明与离线手册](docs/使用与说明/README.md) |
| 核对本机交付、软件复核结果与待现场验收项 | [当前交付与验收](docs/acceptance-reports/README.md) |
| 配置开发环境、运行测试、准备演示库或构建内测包 | [应用开发说明](app/README.md) |
| 从菜单/接口/数据表快速理解源码结构 | [代码导读索引](docs/代码导读/README.md) · [项目阅读指南](docs/代码导读/项目阅读指南.md) |
| 核对电机控制、寄存器、串口协议与现场联调清单 | [硬件与电机文档](docs/硬件与电机/README.md) |
| 查阅发布清单（`0.1.0` / `0.1.1` 内测包） | [0.1.1 发布清单](docs/releases/0.1.1/internal-test-manifest.json) · [0.1.0 发布清单](docs/releases/0.1.0/internal-test-manifest.json) |
| 查全部文档入口或历史阶段记录 | [文档索引](docs/README.md) · [文档归档](docs/归档/README.md) |

## 仓库目录地图

```text
.
├── app/                   # 新版正式源码（backend / frontend / src-tauri / tests / tools）
├── docs/                  # 文档门户：使用说明、代码导读、硬件资料、验收报告、发布清单与归档
│   ├── 使用与说明/        # 操作说明、独立离线 HTML 手册与内置帮助维护指南
│   ├── 代码导读/          # 3 篇跨层导读 + 16 个正式模块（01–18，含 13/14 配对子导读）
│   ├── 硬件与电机/        # 电机原理、AgeMotion 寄存器、采购摘录、联调清单与旧版示意图
│   ├── acceptance-reports/# 当前交付与 S00–S24 原始验收报告及证据（含 S00 黄金样本基线）
│   ├── releases/          # 内部测试包发布清单（0.1.0 / 0.1.1）
│   └── 归档/              # 历史规划、历次交付报告、硬件原型记录与文档维护规则
├── SpecFile/              # 旧版协议、格式、样例与现场谱图分类副本（见 SpecFile/README.md）
├── Spec2.02功能研究/      # 旧版功能树与源码整理研究（快速定位，不替代原始证据）
├── Spec Source/           # 旧版 Delphi/VCL 源码、DFM 与协议原件（只读参考）
├── PLAN.md                # 项目目标、架构约束、S00–S24 实施计划与确认门禁
└── AGENTS.md              # AI 执行规则、事实来源优先级与目录整洁约束
```

> 正式实现仅位于 [app/](app/)。开始实现、修复或验收前，请先阅读 [PLAN.md](PLAN.md) 与 [AGENTS.md](AGENTS.md)；旧版资料目录始终保持只读。
> 旧版运行研究目录 `Spec2.02/` 当前不在仓库根目录内，历史对比依据见 [S00 黄金样本基线](docs/acceptance-reports/S00/baseline/README.md) 与 [SpecFile 资料索引](SpecFile/README.md)。
