# 独立电机服务 1.6.3

来自 `GeoSpectrum-Source-20261229-r3.zip` 的 `MotorApiResearch/StandaloneMotorApi`。服务独立运行，提供电机 API 和自带的网页调试面板。启动 GeoSpectrum 不会启动此服务，启动此服务也不会打开 GeoSpectrum。当前主程序的采集流程和设备绑定保持原样。

## 本地启动

在项目根目录打开 PowerShell。使用已安装本目录依赖的 64 位 Python 3.10 或更高版本。

```powershell
cd 'E:\地质局'
python -B app\backend\motor_service\run_server.py
```

默认只监听本机 `127.0.0.1:8790`，启动时不连接硬件。[健康检查](http://127.0.0.1:8790/health) 的 `ready` 表示服务就绪。打开[电机调试页](http://127.0.0.1:8790/motor-debug/)或[接口文档](http://127.0.0.1:8790/docs)可查看操作入口。用 Ctrl+C 退出。

离线验证时改用下面的命令，启动内存模拟器。两个命令任选其一，同一 Windows 登录会话只运行一个实例。

```powershell
python -B app\backend\motor_service\run_server.py --profile app\backend\motor_service\examples\simulator.json
```

首次运行在 `app/.local/runtime/motor_service/` 生成调试凭据 `api-key.txt` 和摄谱凭据 `acquisition-key.txt`。调试页使用前者。凭据、事件日志和重启记录留在本机。串口示例中的端口和参数仅作格式参考，现场使用前需核实实际接线、限位和标定。

## 开发与交接

- 在新环境中为电机服务单独创建虚拟环境，使用该环境的 Python 安装 [requirements.txt](requirements.txt)。[运行版本清单](requirements-runtime-20261229.txt) 记录 r3 随包依赖。主后端的依赖文件保持原样。
- [接口定义](OpenAPI.json) 与 [服务入口](rtumotor_api/application.py) 配套。摄谱调用方需先通过 `/api/v1/motors/capture/acquire` 取得控制权，使用 `X-Motor-Lease` 维持心跳并在结束时释放。现有主程序没有接入本版控制权流程。
- 蓝牙直连使用原包的 `rtumotor_api/native/CH9140DLL.dll`。项目忽略 DLL，单独用 Git 迁移时需从同批源码包恢复该文件。SHA-256 为 `697193f75771143380f3c9042176c8a41eb99f2e91959699f72effaf651bc411`。
- 从 `app` 目录运行 `python -m pytest -q tests/test_standalone_motor_service.py` 可验证离线定位、控制权冲突和停机收尾。
