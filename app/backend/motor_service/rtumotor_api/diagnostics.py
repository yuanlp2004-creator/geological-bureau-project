"""Read-only explanations based on the supplied AgeMotion manual."""
DRIVER_ERRORS = {
    0: "无故障", 0x0101: "驱动器固件程序异常", 0x0102: "驱动器内部看门狗溢出",
    0x0103: "驱动器内部校准错误", 0x0104: "驱动器内部驱动电压欠压",
    0x0105: "驱动器内部驱动电压过压", 0x0106: "驱动器处理器自检错误",
    0x0107: "驱动器主板自检错误", 0x0108: "驱动器型号自检错误",
    0x0109: "驱动器硬件自检错误", 0x010A: "驱动器固件自检错误",
    0x010B: "驱动器执行超时", 0x010C: "驱动器运算超时",
    0x0116: "驱动器记忆数据丢失", 0x0201: "供电电压欠压", 0x0202: "供电电压过压",
    0x0203: "驱动器低温报警", 0x0204: "驱动器高温故障", 0x0209: "电机错相",
    0x020F: "电机开路", 0x0211: "电机A相开路", 0x0212: "电机B相开路",
    0x0216: "电机制动超时", 0x0217: "位置误差超限", 0x0218: "位置误差超时",
    0x0301: "电机短路", 0x0302: "电机启动时短路", 0x0303: "检查错相时短路",
    0x030F: "电机过流", 0x0410: "电机授权号错误", 0x0411: "电机编码器错误",
}
EXTRA_READ_REGISTERS = {"driver_name", "driver_date", "driver_number", "cpu_temperature",
                        "sink_temperature", "port", "port_config", "input_type", "bus_watchdog_ms",
                        "resolution", "velocity_factor", "current_min", "current_max"}


def explain_error(code, control=0):
    if code == 0 and control & 0x40:
        return {"code": code, "hex": "0x0000", "severity": "fault",
                "message": "驱动器参数记忆丢失标志置位（DataLost），错误码为0仍须核实驱动参数"}
    return {"code": code, "hex": f"0x{code:04X}",
            "message": DRIVER_ERRORS.get(code, "未收录的驱动器故障，请按型号与固件核对手册"),
            "severity": "none" if code == 0 else "warning" if code == 0x0203 else "fault"}


def explain_register(name, value):
    if name == "error_code":
        return explain_error(value)
    if name in {"driver_name", "driver_date", "driver_number"}:
        # Manual's String examples transmit the in-memory ASCII sequence reversed.
        raw = value.to_bytes(8, "big")
        return {"raw_hex": raw.hex(" "), "text": raw[::-1].decode("ascii", errors="replace").strip("\x00 "),
                "decoding": "manual_little_endian_ascii_verify_against_nameplate"}
    if name == "port":
        return {"raw_bits": {label: (value >> bit) & 1 for label, bit in
                              {"步进": 0, "方向": 1, "脱机": 2, "零点": 3, "就绪": 8,
                               "到位": 9, "制动": 10, "下限": 12, "上限": 13}.items()},
                "note": "原始电平，不代表挡板已触发；需结合接线及端口配置判定"}
    return {"raw_value": str(value), "source": "driver_register"}
