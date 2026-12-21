# 硬件与电机文档

本目录集中存放自动转角光谱仪的电机控制原理、AgeMotion 寄存器参考、原厂控制器手册、采购技术要求摘录、现场核对清单及旧版调试对中示意图。

> **验收边界**：真实串口通信、光栅转动精度、光源与现场硬件在环测试仍以外部门禁跟踪为准，统一见 [当前交付与验收](../acceptance-reports/README.md) 与 [S14 验收报告](../acceptance-reports/S14/验收报告.md)。实物设备接入情况和未关闭项见 [S24 调试对中复验](../acceptance-reports/S24/验收报告.md#2026-11-25-调试对中切角冻结复验与配对程序交付)；原型工作副本位置见 [本机归档](../归档/README.md#本机归档)。

## 按任务速查

| 我要确认什么 | 优先查看 |
|---|---|
| GeoSpectrum 当前如何调用本机电机服务切角 | [motor_turn.py](../../app/backend/modules/devices/motor_turn.py) · [10 设备配置与模拟器](../代码导读/10_设备配置与模拟器_devices.md) |
| 现场联调前有哪些默认参数与固定约束需要核对 | [commissioning_checklist.md](commissioning_checklist.md) |
| `RtuMotor` 控制逻辑、角度换算与旧程序依据 | [motor_control_reference.md](motor_control_reference.md) |
| AgeMotion 51 个逻辑寄存器的地址、宽度与读写属性 | [register_reference.md](register_reference.md) |
| 磋商文件关于自动转角与电机控制的原文条款 | [procurement_motor_requirements.md](procurement_motor_requirements.md) |

## 资料索引

### 原理、协议与采购要求

| 文件 | 用途说明 |
|---|---|
| [motor_control_reference.md](motor_control_reference.md) | 电机控制原理、`RtuMotor` 控制逻辑与旧程序源码依据 |
| [register_reference.md](register_reference.md) | AgeMotion 51 个逻辑寄存器完整地址、类型宽度与读写映射表 |
| [procurement_motor_requirements.md](procurement_motor_requirements.md) | 磋商文件自动转角、电机控制及相关功能原文摘录 |
| [commissioning_checklist.md](commissioning_checklist.md) | 现场调试前需确认的有效配置、默认参数审计与联调核对清单 |

### 原厂手册与旧版示意图

| 文件 | 用途说明 |
|---|---|
| [CtrlAndCom_CHN.pdf](CtrlAndCom_CHN.pdf) | 驱动控制器与串口通信中文手册 |
| [自动转角光谱仪功能性能配置要求.png](自动转角光谱仪功能性能配置要求.png) | 采购功能与性能配置要求原图 |
| [旧版调试对中_窗口示意.png](旧版调试对中_窗口示意.png) · [SVG](旧版调试对中_窗口示意.svg) | Spec 2.02 旧版调试对中窗口布局示意 |
| [旧版调试对中_源码示意.png](旧版调试对中_源码示意.png) · [SVG](旧版调试对中_源码示意.svg) | Spec 2.02 旧版调试对中源码机制示意 |

### 代码实现与历史原型关联

| 入口 | 说明 |
|---|---|
| [GeoSpectrum 电机接入 (`motor_turn.py`)](../../app/backend/modules/devices/motor_turn.py) | 当前本机电机服务客户端、证据校验与工作转角调用 |
| [独立电机 API 阶段报告](../归档/硬件研究/motor_api_completion.md) | 独立服务原型完成范围、测试与历史证据（归档） |

---

[返回文档首页](../README.md) · [文档归档](../归档/README.md)
