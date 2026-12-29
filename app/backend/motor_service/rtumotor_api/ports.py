"""Enumerate OS ports without opening them or probing devices."""
from .protocol import MotorError


def list_ports():
    try:
        from serial.tools.list_ports import comports
        items = comports()
        result = []
        for item in sorted(items, key=lambda item: item.device):
            searchable = " ".join(str(getattr(item, name, "") or "")
                                  for name in ("description", "manufacturer", "hwid", "product", "interface")).lower()
            if any(marker in searchable for marker in ("ch9140", "wchble", "blecom", "ble com", "evspbus", "bluetooth", "蓝牙")):
                suggested_link = "bluetooth"
            elif any(marker in searchable for marker in ("usb", "cp210", "wch", "ftdi")):
                suggested_link = "usb"
            else:
                suggested_link = "serial"
            result.append({"port": item.device, "description": item.description,
                           "manufacturer": item.manufacturer, "vid": item.vid, "pid": item.pid,
                           "serial_number": item.serial_number, "location": item.location,
                           "hwid": getattr(item, "hwid", None), "suggested_link": suggested_link})
        return {"ports": result, "device_probed": False,
                "bluetooth_note": "CH9140 BLE is used through its Windows virtual COM port; no vendor DLL is required."}
    except ImportError as exc:
        raise MotorError("motor_serial_dependency_missing", "Install pyserial to enumerate ports") from exc
    except OSError as exc:
        raise MotorError("motor_port_enumeration_failed", str(exc)) from exc


def inspect_bluetooth_port(port):
    """OS metadata check, not proof of radio pairing or physical device identity."""
    item = next((item for item in list_ports()["ports"] if item["port"].upper() == port.upper()), None)
    if item is None or item["suggested_link"] != "bluetooth":
        raise MotorError("motor_bluetooth_port_required",
                         "所选串口未被系统识别为蓝牙虚拟串口，请先连接CH9140并刷新串口",
                         status_code=422, port=port, port_information=item)
    return {**item, "verified_by": "os_port_metadata", "radio_connection_verified": False}
