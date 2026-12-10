@echo off
REM 重启 DeepTutor testlab 服务以加载"智能问答共用平台大模型"修改
REM 在用户自己电脑上跑(不在 WorkBuddy 沙箱里)

cd /d D:\A-lvrong\PythonProject\DeepTutor

echo === 1. 停止当前占用 8200 / 3782 的进程 ===
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8200.*LISTENING"') do (
  echo Killing 8200 PID=%%a
  taskkill /F /PID %%a 2>NUL
)
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":3782.*LISTENING"') do (
  echo Killing 3782 PID=%%a
  taskkill /F /PID %%a 2>NUL
)
timeout /t 2 /nobreak >NUL

echo.
echo === 2. 起 :8200 后端(新窗口,持续运行) ===
start "dt-8200" /min cmd /k "cd /d D:\A-lvrong\PythonProject\DeepTutor && .venv\Scripts\python.exe -m uvicorn deeptutor.api.main:app --host 127.0.0.1 --port 8200 --log-level info"

echo.
echo === 3. build 前端(在当前窗口跑,看进度) ===
cd D:\A-lvrong\PythonProject\DeepTutor\web
call npm run build

if errorlevel 1 (
  echo.
  echo [ERROR] Build failed, 请把上面错误贴给 WorkBuddy
  pause
  exit /b 1
)

echo.
echo === 4. 起 :3782 standalone(新窗口) ===
set PORT=3782
set HOSTNAME=127.0.0.1
set BACKEND_PORT=8200
start "dt-3782" /min cmd /k "cd /d D:\A-lvrong\PythonProject\DeepTutor\web && set PORT=3782 && set HOSTNAME=127.0.0.1 && set BACKEND_PORT=8200 && node .next\standalone\server.js"

echo.
echo === 5. 等 8200 和 3782 都就绪 ===
timeout /t 5 /nobreak >NUL
curl -s -o NUL -w "8200 http code: %%{http_code}\n" http://127.0.0.1:8200/health
curl -s -o NUL -w "3782 http code: %%{http_code}\n" http://127.0.0.1:3782/testlab/projects

echo.
echo 完成. 打开 http://127.0.0.1:3782/testlab/projects/{pid}/fullstack-analysis
echo 进智能问答看是否还要手动配置 LLM
pause
