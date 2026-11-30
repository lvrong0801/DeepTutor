"""Waitable Windows ShellExecuteExW child, used where the UI must keep its token.

CPython's CreateProcess may inherit the caller's restricted desktop/host token.
The Shell route is the same route used by a normal interactive browser launch.
The returned handle is real: callers wait and obtain the OS exit code, rather
than polling a PID and guessing what happened. This never authenticates a CDP
endpoint. Stack code must still match its exact process/profile/generation.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR), ("keyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD), ("iconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


class WindowsShellProcess:
    """The small Popen-compatible surface required by the launch lifecycle."""

    def __init__(self, command: list[str], cwd: Path, *, show: int = 1):
        if os.name != "nt":
            raise RuntimeError("Windows Shell 进程创建仅限 Windows")
        if not command or not Path(command[0]).is_file():
            raise ValueError("原始创建必须提供有效浏览器可执行文件")
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        shell = ctypes.WinDLL("shell32", use_last_error=True)
        kernel.GetProcessId.argtypes = [wintypes.HANDLE]
        kernel.GetProcessId.restype = wintypes.DWORD
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        shell.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
        shell.ShellExecuteExW.restype = wintypes.BOOL
        # ShellExecuteEx inherits the desktop Shell environment rather than an
        # arbitrary env mapping. Host Job membership still needs separate proof.
        info = _ShellExecuteInfo()
        info.cbSize = ctypes.sizeof(info)
        # NOCLOSEPROCESS requests (but does not guarantee) a waitable handle.
        # NOASYNC is required when the caller has no message loop or exits soon.
        info.fMask = 0x00000040 | 0x00000400 | 0x00000100 | 0x00004000
        info.lpVerb = "open"
        info.lpFile = command[0]
        info.lpParameters = " ".join(
            subprocess.list2cmdline([argument]) for argument in command[1:]
        )
        info.lpDirectory = str(cwd)
        info.nShow = show
        # Shell's process inherits its normal interactive browser creation
        # context, not a custom untrusted command string from user input.
        ctypes.set_last_error(0)
        if not shell.ShellExecuteExW(ctypes.byref(info)):
            error = ctypes.get_last_error()
            shell_code = int(info.hInstApp or 0)
            detail = f"ShellExecuteExW 启动失败（Shell 错误 {shell_code}）"
            if error:
                raise ctypes.WinError(error, detail)
            raise RuntimeError(detail)
        if not info.hProcess:
            raise RuntimeError("Windows Shell 未返回可回收的浏览器进程句柄")
        self._kernel = kernel
        self._handle = int(info.hProcess)
        self.pid = int(kernel.GetProcessId(self._handle))
        self.returncode: int | None = None
        if not self.pid:
            kernel.CloseHandle(self._handle)
            self._handle = 0
            raise RuntimeError("Shell 返回的浏览器进程句柄身份不可读")

    def _require_handle(self) -> None:
        if not self._handle:
            raise OSError("Windows Shell process handle is closed")

    def poll(self) -> int | None:
        self._require_handle()
        if self.returncode is not None:
            return self.returncode
        code = wintypes.DWORD()
        if not self._kernel.GetExitCodeProcess(self._handle, ctypes.byref(code)):
            raise OSError("无法读取本轮 Shell 进程的退出状态")
        if int(code.value) == 259:  # STILL_ACTIVE
            return None
        self.returncode = int(code.value)
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        self._require_handle()
        if self.returncode is None:
            timeout_ms = 0xFFFFFFFF if timeout is None else max(0, int(timeout * 1000))
            result = self._kernel.WaitForSingleObject(self._handle, timeout_ms)
            if result == 0x00000102:
                raise subprocess.TimeoutExpired(self.pid, timeout)
            if result != 0:
                raise OSError(f"等待本轮 Shell 进程失败，Windows 状态 {result:#x}")
            self.poll()
        return self.returncode

    def close(self) -> None:
        if self._handle:
            self._kernel.CloseHandle(self._handle)
            self._handle = 0

    def __del__(self):
        # Closing a process handle never terminates the represented browser.
        try:
            self.close()
        except Exception:
            pass
