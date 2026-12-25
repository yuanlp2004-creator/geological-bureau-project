# 同帧复跑夹具

本夹具在本机创建独立临时目录和 SQLite 数据库。它用 Windows 32 位 .NET Framework 编译器编译 `DllWire.cs`，加载已核验的旧 PCOMM 模拟 DLL，替换本次 FastAPI 测试进程的串口读写。它通过现有 API 运行采集、校验、解码与保存，读取每个原始文件的只读副本作哈希核对。运行结束自动清理本次临时目录。

在本目录执行，文件名从同批 `legacy/采集文件/` 读取。传绝对文件路径也可以。旧模拟目录默认取项目内 `app/.local/diagnostics/specdirect-serial-demo`，可用 `--simulator-dir` 指定同一已核验版本，`--opt` 可单独指向对应 `DIRECT.OPT`。

```powershell
python -X utf8 replay.py '20261203_0357.wdt' 'AgBSn最大值-20S_20261203_0400.edt' 'AgBSn最大值-20S_20261203_0401.cdt' '测试15-5_20261203_0425.cmt'
```

依赖当前项目的 Python 后端环境和可用的 32 位 Jet 旧文件读取器。WDT、EDT、CMT 使用文件保存的分帧激发条件，逐条、逐帧比较全部 CCD 分块。旧 CDT 仅保存均值，因此按本轮方法默认 30 燃烧、10 空白、预激 3 秒和周期 1 秒做等条件回放，再逐点比较各 CCD 的均值。需要其它 CDT 条件时使用 `--cdt-burn` 等参数，完整命令参数可运行 `python replay.py --help` 查看。`--output` 可选存一份 JSON。

这个夹具的独立 API 任务用于比较数据与计算。样品界面在原方法、原队列和默认异常策略下的安全停机由独立 GUI 试验核实，见上一层报告。正式界面保留异常保护。
