import subprocess

import pytest

from deeptutor.runtime.windows_native_process import WindowsShellProcess


class FakeFunction:
    """A callable object supports ctypes attributes; bound methods do not."""

    def __init__(self, callback):
        self.callback = callback
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self.callback(*args)


def fake_function(function):
    return FakeFunction(function)


class FakeKernel:
    def __init__(self, *, pid=321, exit_code=259, wait_result=0):
        self.pid = pid
        self.exit_code = exit_code
        self.wait_result = wait_result
        self.closed = []
        self.waits = []
        self.GetProcessId = fake_function(lambda _handle: self.pid)
        self.GetExitCodeProcess = fake_function(self.get_exit_code)
        self.WaitForSingleObject = fake_function(self.wait)
        self.CloseHandle = fake_function(self.close)

    def get_exit_code(self, _handle, pointer):
        pointer._obj.value = self.exit_code
        return 1

    def wait(self, handle, timeout):
        self.waits.append((handle, timeout))
        return self.wait_result

    def close(self, handle):
        self.closed.append(handle)
        return 1


class FakeShell:
    def __init__(self, *, handle=456, success=True, shell_code=0):
        self.handle = handle
        self.success = success
        self.shell_code = shell_code
        self.infos = []
        self.ShellExecuteExW = fake_function(self.execute)

    def execute(self, info):
        self.infos.append(info._obj)
        info._obj.hProcess = self.handle
        info._obj.hInstApp = self.shell_code
        return self.success


def install_fakes(monkeypatch, tmp_path):
    from deeptutor.runtime import windows_native_process as native

    executable = tmp_path / "chrome.exe"
    executable.touch()
    kernel, shell = FakeKernel(), FakeShell()
    monkeypatch.setattr(native.os, "name", "nt")
    monkeypatch.setattr(native.ctypes, "WinDLL", lambda name, **_kwargs: kernel if name == "kernel32" else shell)
    monkeypatch.setattr(native.ctypes, "set_last_error", lambda _value: None)
    monkeypatch.setattr(native.ctypes, "get_last_error", lambda: 5)
    monkeypatch.setattr(native.ctypes, "WinError", OSError)
    return executable, kernel, shell


def test_shell_creates_one_process_without_popen_and_waits_real_handle(monkeypatch, tmp_path):
    executable, kernel, shell = install_fakes(monkeypatch, tmp_path)
    proc = WindowsShellProcess([str(executable), "--safe"], tmp_path)
    assert proc.pid == 321 and len(shell.infos) == 1
    assert proc.poll() is None
    kernel.exit_code = 0
    assert proc.poll() == 0 and proc.wait() == 0
    proc.close()
    assert kernel.closed == [456]
    for method in (proc.poll, proc.wait):
        with pytest.raises(OSError, match="handle is closed"):
            method()
    proc.close()
    assert kernel.closed == [456]


def test_shell_wait_timeout_does_not_invent_exit(monkeypatch, tmp_path):
    executable, kernel, _ = install_fakes(monkeypatch, tmp_path)
    kernel.wait_result = 0x102
    proc = WindowsShellProcess([str(executable), "--safe"], tmp_path)
    with pytest.raises(subprocess.TimeoutExpired):
        proc.wait(timeout=0.01)
    assert kernel.waits == [(456, 10)]
    assert proc.poll() is None
    proc.close()


def test_shell_does_not_publish_missing_handle(monkeypatch, tmp_path):
    executable, kernel, shell = install_fakes(monkeypatch, tmp_path)
    shell.handle = 0
    with pytest.raises(RuntimeError, match="未返回"):
        WindowsShellProcess([str(executable), "--safe"], tmp_path)
    assert kernel.closed == []


def test_shell_zero_pid_closes_handle_and_is_not_published(monkeypatch, tmp_path):
    executable, kernel, _ = install_fakes(monkeypatch, tmp_path)
    kernel.pid = 0
    with pytest.raises(RuntimeError, match="身份不可读"):
        WindowsShellProcess([str(executable), "--safe"], tmp_path)
    assert kernel.closed == [456]


def test_shell_failure_reports_shell_error_without_handle(monkeypatch, tmp_path):
    from deeptutor.runtime import windows_native_process as native

    executable, kernel, shell = install_fakes(monkeypatch, tmp_path)
    shell.success = False
    shell.shell_code = 31
    monkeypatch.setattr(native.ctypes, "get_last_error", lambda: 0)
    with pytest.raises(RuntimeError, match="Shell 错误 31"):
        WindowsShellProcess([str(executable), "--safe"], tmp_path)
    assert kernel.closed == []


def test_shell_passes_complete_quoted_arguments_and_unicode_mask(monkeypatch, tmp_path):
    executable, _, shell = install_fakes(monkeypatch, tmp_path)
    arguments = [
        str(executable), "--flags=one", "--user-data-dir=D:/folder/browser profile",
        "--remote-debugging-port=9668", "--keyword=a=b",
    ]
    proc = WindowsShellProcess(arguments, tmp_path)
    info = shell.infos[0]
    assert info.lpFile == str(executable)
    assert info.lpParameters == subprocess.list2cmdline(arguments[1:])
    assert info.lpDirectory == str(tmp_path)
    assert info.nShow == 1
    assert info.fMask & 0x4000  # SEE_MASK_UNICODE
    assert info.fMask & 0x100  # SEE_MASK_NOASYNC for a non-GUI test runner
    proc.close()
    hidden = WindowsShellProcess([str(executable), "--status"], tmp_path, show=0)
    assert shell.infos[-1].nShow == 0
    assert info.nShow == 1
    hidden.close()
