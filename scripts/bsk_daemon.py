"""Control only the BrowserSkill daemon; ordinary browser IPC is not relayed.

On Windows an existing daemon must be reused. A restricted Python/Shell token
cannot open its private named pipe; changing that is outside this controller.

CLI: python scripts/bsk_daemon.py start|stop|status|restart|logs
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

BSK_EXE = Path(os.environ.get("BSK_EXE", Path.home() / ".local" / "bin" / "bsk.exe")).resolve()
BSK_HOME = Path(os.environ.get("BSK_HOME", Path.home() / ".bsk")).resolve()
CONTROL_DIR = Path(__file__).resolve().parent.parent / "data" / "browser-skill-control"
LOG_FILE = CONTROL_DIR / "daemon.detached.log"
PID_FILE = CONTROL_DIR / "daemon.detached.pid"
CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
CREATE_NO_WINDOW = 0x08000000
DETACHED_FLAGS = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS | CREATE_BREAKAWAY_FROM_JOB | CREATE_NO_WINDOW
_QUERY_LOCK = threading.Lock()
QUERY_DIR = CONTROL_DIR / "queries"


def _ensure_control_dir() -> None:
    CONTROL_DIR.mkdir(parents=True, exist_ok=True)


def _read_pid() -> int | None:
    try:
        return int(PID_FILE.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        return None


def _capture_destination(value: str | None) -> Path:
    """Only allow a new direct child of the fixed private query directory."""
    if not value:
        raise ValueError("捕获模式需要 --result-file")
    destination = Path(value)
    if not destination.is_absolute() or destination.exists() or destination.is_symlink():
        raise ValueError("结果文件必须是尚不存在的非链接绝对路径")
    expected_root = QUERY_DIR.resolve()
    if destination.parent.resolve() != expected_root or not expected_root.is_dir():
        raise ValueError("结果文件只能位于平台本次查询目录")
    return destination


def _write_capture(destination: Path, returncode: int, stdout: str, stderr: str) -> None:
    with destination.open("x", encoding="utf-8") as capture:
        json.dump({"returncode": returncode, "stdout": stdout, "stderr": stderr}, capture, ensure_ascii=False)
        capture.flush()
        os.fsync(capture.fileno())


def _report_shell_failure(destination: Path, message: str) -> None:
    try:
        with destination.open("x", encoding="utf-8") as result:
            json.dump({"returncode": 1, "stdout": "", "stderr": message}, result, ensure_ascii=False)
            result.flush()
            os.fsync(result.fileno())
    except OSError:
        pass
    raise RuntimeError(message)


# ShellExecuteExW does not grant access to the daemon's private named pipe.
# No ordinary browser command or daemon-status IPC relay lives in this controller.

def _write_pid(pid: int) -> None:
    _ensure_control_dir()
    PID_FILE.write_text(str(pid), encoding="utf-8")


def _clear_pid() -> None:
    try:
        PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _startup_log_permission_denied() -> bool:
    try:
        text = LOG_FILE.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(fragment in text for fragment in ("PermissionDenied", "Permission denied", "拒绝访问"))


def _pid_alive(pid: int) -> bool:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return str(pid) in out.stdout


def _bsk_status(timeout: int = 5) -> dict:
    if not BSK_EXE.exists():
        return {}
    env = os.environ.copy()
    env["BSK_AUTO_START"] = "0"
    try:
        out = subprocess.run(
            [str(BSK_EXE), "status", "--json"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, env=env, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if not out.stdout:
        return {"status_error": {"returncode": out.returncode, "message": out.stderr.strip() or "bsk status returned no output"}}
    try:
        payload = json.loads(out.stdout)
    except json.JSONDecodeError:
        return {"status_error": {"returncode": out.returncode, "message": "bsk status returned invalid JSON"}}
    if out.returncode != 0:
        return {"status_error": {"returncode": out.returncode, "message": payload.get("message") or "daemon status failed"}}
    return payload


def _daemon_reachable() -> bool:
    return bool(_bsk_status().get("pid"))


def _find_orphan_daemon() -> int | None:
    pid = _bsk_status().get("pid")
    return pid if isinstance(pid, int) and pid > 0 else None


def _listener_pid() -> int | None:
    """52800 ownership is readable without the daemon's private named pipe.

    A restricted token can never open that pipe, so status IPC alone would make
    this controller spawn a duplicate daemon that cannot outlive the host. The
    listener is the same evidence the backend already accepts for "UP".
    """
    if os.name != "nt":
        return None
    command = (
        "(Get-NetTCPConnection -LocalPort 52800 -State Listen -ErrorAction SilentlyContinue | "
        "Select-Object -First 1).OwningProcess"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in (out.stdout or "").splitlines():
        try:
            pid = int(line.strip())
        except ValueError:
            continue
        if pid > 0:
            return pid
    return None


def _pid_image_name(pid: int) -> str:
    """Empty string means "not visible", which a restricted token cannot fix.

    tasklist/CIM/Get-Process all hide the user's daemon from the platform token,
    so visibility here is an optional strengthener, never a precondition.
    """
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    text = (out.stdout or "").strip()
    if not text.startswith('"'):
        return ""
    return text.split('"')[1].strip()


def _listening_daemon_pid() -> int | None:
    """The daemon holding the dedicated 52800 WS port.

    Process identity may be invisible under a restricted token; the port is
    BrowserSkill-only, so a readable listener is sufficient evidence for reuse
    (never for kill, which stays limited to IPC-confirmed pids).
    """
    pid = _listener_pid()
    if pid is None:
        return None
    image = _pid_image_name(pid)
    if image and "bsk" not in image.lower():
        return None
    return pid




def cmd_start(_args: argparse.Namespace) -> int:
    if not BSK_EXE.exists():
        print(f"❌ bsk.exe 不存在: {BSK_EXE}", flush=True)
        return 2
    if _daemon_reachable():
        pid = _find_orphan_daemon()
        print(f"✅ daemon 已在运行 (pid={pid}, ws=ws://127.0.0.1:52800)", flush=True)
        _write_pid(pid) if pid else None
        return 0
    # Never spawn a duplicate just because status IPC is unreadable. A confirmed
    # 52800 listener owned by bsk.exe already IS the daemon to reuse; a second
    # detached child only dies under the host and reports a bogus log error.
    listener = _listening_daemon_pid()
    if listener is not None:
        try:
            _write_pid(listener)
        except OSError:
            pass
        print(f"✅ daemon 已在运行 (pid={listener}, ws=ws://127.0.0.1:52800)", flush=True)
        print("   当前令牌无权读 daemon 私有 IPC；按 52800 监听 + bsk.exe 身份复用，未重复拉起", flush=True)
        return 0
    _ensure_control_dir()
    log_fh = LOG_FILE.open("ab", buffering=0)
    env = os.environ.copy()
    env["BSK_AUTO_START"] = "0"
    try:
        proc = subprocess.Popen(
            [str(BSK_EXE), "daemon", "start", "--foreground"],
            stdin=subprocess.DEVNULL, stdout=log_fh, stderr=subprocess.STDOUT,
            env=env, creationflags=DETACHED_FLAGS & ~CREATE_NO_WINDOW, close_fds=True,
        )
    except OSError as exc:
        log_fh.close()
        print(f"❌ detached 启动失败: {exc}", flush=True)
        print("   请在 WorkBuddy 之外的独立 PowerShell 启动本脚本。", flush=True)
        return 3
    _write_pid(proc.pid)
    print(f"🚀 spawned detached bsk daemon pid={proc.pid}", flush=True)
    print(f"   log → {LOG_FILE}", flush=True)
    for _ in range(50):
        time.sleep(0.6)
        if _daemon_reachable():
            print(f"✅ daemon ready pid={_find_orphan_daemon()} ws=ws://127.0.0.1:52800", flush=True)
            return 0
        if proc.poll() is not None:
            status = _bsk_status()
            if status.get("pid"):
                print(f"✅ daemon 已在运行 pid={status['pid']} (本次 spawn 因锁撞终)", flush=True)
                return 0
            if _startup_log_permission_denied():
                print("❌ daemon 日志目录写入权限不足，请在独立 PowerShell 启动。", flush=True)
                _clear_pid()
                return 3
            print(f"❌ daemon 进程退出太早 exit={proc.returncode}", flush=True)
            _clear_pid()
            return 4
    print("⏳ 等了 30 秒 daemon 还没 ready", flush=True)
    return 5


def cmd_stop(_args: argparse.Namespace) -> int:
    pid = _find_orphan_daemon()
    if not pid:
        # Killing a PID we cannot attribute would risk an unrelated process.
        listener = _listening_daemon_pid()
        _clear_pid()
        if listener is not None:
            print(
                f"⚠️ 52800 由 pid={listener} 持有，但当前令牌无法确认其身份，拒绝 kill。"
                " 请在独立 PowerShell 执行: python scripts/bsk_daemon.py stop",
                flush=True,
            )
            return 8
        print("ℹ️ 无活动 daemon", flush=True)
        return 0
    if not _pid_alive(pid):
        _clear_pid()
        return 0
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"❌ taskkill 失败: {exc}", flush=True)
        return 6
    time.sleep(0.5)
    if _daemon_reachable():
        print(f"❌ pid={pid} kill 后 daemon 仍在响应，可能错 PID", flush=True)
        return 7
    _clear_pid()
    print(f"✅ daemon pid={pid} 已停止", flush=True)
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    status = _bsk_status()
    if not status:
        print("daemon: DOWN", flush=True)
        return 1
    error = status.get("status_error") or {}
    if error:
        listener = _listening_daemon_pid()
        if listener is not None:
            print(f"daemon: UP pid={listener} (52800 listen; 当前令牌无权读 IPC，扩展状态未确认)", flush=True)
        print(f"daemon: STATUS ERROR - {error.get('message') or 'unknown error'}", flush=True)
        if getattr(_args, "json", False) or not sys.stdout.isatty():
            print(json.dumps(status, ensure_ascii=False), flush=True)
        return int(error.get("returncode") or 1)
    if getattr(_args, "json", False):
        print(json.dumps(status, ensure_ascii=False), flush=True)
        return 0
    browsers = status.get("browsers") or []
    print(f"daemon: UP pid={status.get('pid')} protocol={status.get('protocol_version')}", flush=True)
    print(f"  browsers       = {len(browsers)}", flush=True)
    print(f"  sessions       = {len(status.get('sessions') or [])}", flush=True)
    if not browsers:
        print("  ⚠️ 无可控浏览器——装 BrowserSkill 扩展并连接 daemon 后这里才会有条目", flush=True)
    if not sys.stdout.isatty():
        print(json.dumps(status, ensure_ascii=False), flush=True)
    return 0


def cmd_restart(args: argparse.Namespace) -> int:
    result = cmd_stop(args)
    if result:
        return result
    time.sleep(0.8)
    return cmd_start(args)


def cmd_logs(args: argparse.Namespace) -> int:
    if not LOG_FILE.exists():
        print(f"ℹ️ 日志不存在: {LOG_FILE}", flush=True)
        return 1
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"Get-Content -Tail {args.tail} -Path '{LOG_FILE}'"],
        check=False,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BrowserSkill daemon 控制器（独立于 WorkBuddy 沙箱）")
    parser.add_argument("--result-file", help=argparse.SUPPRESS)
    parser.add_argument("--project-root", help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, function in (("start", cmd_start), ("stop", cmd_stop), ("restart", cmd_restart)):
        sub.add_parser(name).set_defaults(func=function)
    status = sub.add_parser("status")
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_status)
    logs = sub.add_parser("logs")
    logs.add_argument("--tail", type=int, default=50)
    logs.set_defaults(func=cmd_logs)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    if not args.result_file:
        return args.func(args)
    destination = _capture_destination(args.result_file)
    if args.cmd != "status":
        _report_shell_failure(destination, "捕获模式只允许只读 status")
    root = Path(args.project_root or "").resolve()
    if root != Path(__file__).resolve().parent.parent:
        _report_shell_failure(destination, "项目根不匹配")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import site
    site.addsitedir(str(root / ".venv" / "Lib" / "site-packages"))
    os.environ["DEEPTUTOR_TESTLAB_RUNTIME_READY"] = "1"
    os.environ["PYTHONUTF8"] = "1"
    project_temp = root / "data" / "tmp"
    project_temp.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = str(project_temp)
    stdout_path = _capture_destination(str(destination.with_name(f".{destination.name}.stdout")))
    stderr_path = _capture_destination(str(destination.with_name(f".{destination.name}.stderr")))
    try:
        with stdout_path.open("x+", encoding="utf-8") as stdout, stderr_path.open("x+", encoding="utf-8") as stderr:
            saved_stdout, saved_stderr = sys.stdout, sys.stderr
            try:
                sys.stdout, sys.stderr = stdout, stderr
                returncode = args.func(args)
            except BaseException as exc:
                stderr.write(f"{type(exc).__name__}: {exc}")
                returncode = 1
            finally:
                sys.stdout, sys.stderr = saved_stdout, saved_stderr
            stdout.flush()
            stderr.flush()
            stdout.seek(0)
            stderr.seek(0)
            _write_capture(destination, returncode, stdout.read(), stderr.read())
    except BaseException as exc:
        _report_shell_failure(destination, f"{type(exc).__name__}: {exc}")
    return returncode


if __name__ == "__main__":
    sys.exit(main())
