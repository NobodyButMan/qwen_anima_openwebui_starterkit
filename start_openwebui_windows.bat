@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set "ENV_DIR=%USERPROFILE%\open-webui-env"
if not exist "%ENV_DIR%\Scripts\open-webui.exe" (
  where py >nul 2>nul
  if errorlevel 1 (
    echo Python 이 없어요. https://www.python.org/downloads/ 에서 Python 3.11 을 설치하세요.
    echo 설치할 때 "Add python.exe to PATH" 를 꼭 체크하세요.
    pause
    exit /b 1
  )
  echo Open WebUI 설치 중... 처음 한 번만, 2~5분 걸려요.
  py -3.11 -m venv "%ENV_DIR%" 2>nul || py -3 -m venv "%ENV_DIR%"
  "%ENV_DIR%\Scripts\python.exe" -m pip install -q --upgrade pip
  "%ENV_DIR%\Scripts\python.exe" -m pip install open-webui
  if errorlevel 1 (
    echo 설치에 실패했어요. Python 3.11 설치 여부와 인터넷 연결을 확인하세요.
    pause
    exit /b 1
  )
)
echo Open WebUI 를 시작합니다. 잠시 후 브라우저에서 http://127.0.0.1:3000 을 여세요.
start "" cmd /c "timeout /t 8 >nul & start http://127.0.0.1:3000"
"%ENV_DIR%\Scripts\open-webui.exe" serve --host 127.0.0.1 --port 3000
pause
