@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY where python >nul 2>nul && set PY=python
if not defined PY (
  echo Python 이 없어요. https://www.python.org/downloads/ 에서 Python 3.11 을 설치하세요.
  echo 설치할 때 "Add python.exe to PATH" 를 꼭 체크하세요.
  pause
  exit /b 1
)
if not exist .env copy .env.example .env >nul
echo Vast Anima Starter 를 시작합니다. 브라우저에서 http://127.0.0.1:8790 이 열려요.
echo 끝낼 때는 대시보드에서 [삭제 (Destroy)] 를 누른 뒤 이 창을 닫으세요.
%PY% app.py
pause
