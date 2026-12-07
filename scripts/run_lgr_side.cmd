@echo off
REM 一键跑 lgr 侧 A/B/C 三任务 (在你本机 Windows cmd 跑, 沙箱不要跑)
REM 前置: langgraph :2026 已起 (scripts/testlab_stack.py status 看一下)
REM 用法: 双击本文件, 或 cmd 里执行
REM      scripts\run_lgr_side.cmd
REM      scripts\run_lgr_side.cmd A    (只跑单个任务)

setlocal EnableDelayedExpansion
cd /d D:\A-lvrong\PythonProject\DeepTutor

REM 清代理 (内网 10.99 不需要)
set "HTTP_PROXY="
set "HTTPS_PROXY="
set "ALL_PROXY="
set "http_proxy="
set "https_proxy="
set "all_proxy="

set "TASK=%~1"
if "%TASK%"=="" (
  set "TASKS=A B C"
) else (
  set "TASKS=%TASK%"
)

for %%T in (%TASKS%) do (
  echo.
  echo ================= Task %%T (lgr) =================
  .venv\Scripts\python.exe scripts\ab_run_task.py --task-id %%T --only lgr
  if errorlevel 1 (
    echo [FAIL] task %%T
  ) else (
    echo [OK]   task %%T
  )
)

echo.
echo === all done ===
endlocal
