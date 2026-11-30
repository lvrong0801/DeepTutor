"""ADB 设备列表 API。

调本机 `adb devices -l` 拉取连接设备,解析序列号/状态/型号。
不依赖项目上下文(设备是宿主机资源),挂在 /android/devices 顶级路径。

返回结构对齐前端表格:
{
  "available": true/false,   # adb 命令是否可用
  "error":     null | str,   # 不可用时的原因(未安装/启动失败等)
  "devices": [
    {
      "serial": "emulator-5554",
      "state":  "device" | "unauthorized" | "offline" | "no permissions",
      "model":  "Pixel_7_Pro",          # 可空
      "product": "panther",              # 可空
      "device":  "panther",              # 可空
      "usb":    "1-4.2",                 # 可空
      "transport_id": "1",               # 可空
      "raw":    "<原始行>"
    }
  ]
}
"""

from __future__ import annotations

import asyncio
import shutil
import logging
from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel

from deeptutor.testlab_backend.schemas.common import SuccessResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/android")


class AndroidDeviceInfo(BaseModel):
    serial: str
    state: str
    model: Optional[str] = None
    product: Optional[str] = None
    device: Optional[str] = None
    usb: Optional[str] = None
    transport_id: Optional[str] = None
    raw: str


class AndroidDeviceListPayload(BaseModel):
    available: bool
    error: Optional[str] = None
    devices: list[AndroidDeviceInfo] = []


def _parse_devices(output: str) -> list[AndroidDeviceInfo]:
    """解析 `adb devices -l` 输出。样例行:

      emulator-5554          device product:sdk_gphone64_arm64 model:sdk_gphone64 device:emu64a transport_id:1
      ce0717182525f02804     device usb:1-4.2 product:panther model:Pixel_7_Pro device:panther transport_id:2
      192.168.1.5:5555       offline
      ZX1G22XX11             unauthorized
    """
    devices: list[AndroidDeviceInfo] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("*") or line.startswith("List of devices"):
            continue
        # 第一段是序列号 + 状态(两列,tabs/spaces 分隔)
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        serial, rest = parts[0], parts[1].strip()
        rest_parts = rest.split(None, 1)
        if not rest_parts:
            continue
        state = rest_parts[0]
        attrs_str = rest_parts[1] if len(rest_parts) > 1 else ""

        info = AndroidDeviceInfo(serial=serial, state=state, raw=line)
        for token in attrs_str.split():
            if ":" not in token:
                continue
            key, _, value = token.partition(":")
            if key == "model":
                info.model = value
            elif key == "product":
                info.product = value
            elif key == "device":
                info.device = value
            elif key == "usb":
                info.usb = value
            elif key == "transport_id":
                info.transport_id = value
        devices.append(info)
    return devices


async def _run_adb_devices() -> tuple[bool, Optional[str], list[AndroidDeviceInfo]]:
    """返回 (adb_command_available, error_message, devices)。"""
    adb_path = shutil.which("adb")
    if not adb_path:
        return False, "adb 命令未找到。请安装 Android SDK Platform Tools 并加入 PATH。", []

    try:
        # Windows 用 create_subprocess_exec 走 cmd 也能起来;timeout 兜底 adb server 卡起
        proc = await asyncio.create_subprocess_exec(
            adb_path,
            "devices",
            "-l",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=15.0)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return False, "adb devices 执行超时(15s)。可能 adb server 卡死,请重启 adb。", []

        if proc.returncode != 0:
            err = (stderr or b"").decode("utf-8", errors="replace").strip()
            return False, f"adb devices 失败(exit {proc.returncode}): {err or '未知错误'}", []

        text = (stdout or b"").decode("utf-8", errors="replace")
        return True, None, _parse_devices(text)
    except FileNotFoundError:
        return False, "adb 命令未找到(FileNotFoundError)。", []
    except Exception as exc:  # 兜底:不抛 500
        logger.exception("adb devices 调用失败")
        return False, f"adb devices 异常: {exc!r}", []


@router.get("/devices", response_model=SuccessResponse, summary="获取 ADB 设备列表")
async def list_android_devices() -> SuccessResponse:
    available, error, devices = await _run_adb_devices()
    payload = AndroidDeviceListPayload(available=available, error=error, devices=devices)
    return SuccessResponse(data=payload.model_dump())
