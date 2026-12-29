"""Reusable local diagnostic page. All motor actions use the existing API owner."""
import os
from pathlib import Path
import subprocess
import sys

from fastapi import APIRouter
from fastapi.responses import FileResponse

from .protocol import MotorError

ASSETS = Path(__file__).parent / "web"


def create_debug_router(prefix="/motor-debug"):
    router = APIRouter(include_in_schema=False)
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
               "Referrer-Policy": "no-referrer",
               "Content-Security-Policy": "default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'self'"}

    @router.get(prefix + "/")
    def panel():
        return FileResponse(ASSETS / "index.html", headers=headers)

    @router.get(prefix + "/panel.js")
    def javascript():
        return FileResponse(ASSETS / "panel.js", media_type="text/javascript", headers=headers)

    @router.get(prefix + "/panel.css")
    def stylesheet():
        return FileResponse(ASSETS / "panel.css", media_type="text/css", headers=headers)

    return router


def launch_bluetooth_manager():
    """Only launch the installed WCH manager; never execute a caller-supplied path."""
    if sys.platform != "win32":
        raise MotorError("motor_ble_manager_unavailable", "CH9140管理器启动仅适用于Windows", status_code=422)
    import winreg
    candidates = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for branch in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                       r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
            try:
                with winreg.OpenKey(hive, branch) as root:
                    for i in range(winreg.QueryInfoKey(root)[0]):
                        try:
                            with winreg.OpenKey(root, winreg.EnumKey(root, i)) as key:
                                # WCH 1.2 registers "BleComManager " with a trailing space.
                                display = winreg.QueryValueEx(key, "DisplayName")[0]
                                if not isinstance(display, str) or display.strip() != "BleComManager":
                                    continue
                                try:
                                    folder = winreg.QueryValueEx(key, "InstallLocation")[0]
                                except OSError:
                                    folder = None
                                if not isinstance(folder, str) or not folder.strip():
                                    uninstall = winreg.QueryValueEx(key, "UninstallString")[0]
                                    if not isinstance(uninstall, str):
                                        continue
                                    path = Path(uninstall.strip().strip('"'))
                                    if path.name.lower() != "uninst.exe":
                                        continue
                                    folder = str(path.parent)
                                directory = Path(folder.strip().strip('"'))
                                if directory.is_absolute():
                                    candidates.append(directory / "BleComManager.exe")
                        except OSError:
                            continue
            except OSError:
                continue
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(variable):
            candidates.append(Path(os.environ[variable]) / "WCH" / "BleCOM" / "BleComManager.exe")
    for exe in candidates:
        if exe.is_file():
            try:
                subprocess.Popen([str(exe)], cwd=str(exe.parent))
            except OSError as exc:
                raise MotorError("motor_ble_manager_launch_failed", str(exc)) from exc
            return {"launched": True, "connected": False,
                    "message": "已启动CH9140管理器。请搜索并连接设备，再返回此页刷新串口。"}
    raise MotorError("motor_ble_manager_not_installed", "未找到已安装的BleComManager，请先安装CH9140蓝牙虚拟串口程序。")
