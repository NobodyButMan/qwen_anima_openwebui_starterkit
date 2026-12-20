#!/bin/bash
# Open WebUI 실행 (macOS, Docker 없이). 처음 실행하면 가상환경을 만들고 설치합니다 (몇 분 걸림).
cd "$(dirname "$0")" || exit 1
ENV_DIR="$HOME/open-webui-env"
if [ ! -x "$ENV_DIR/bin/open-webui" ]; then
  PY=""
  for c in python3.11 python3.12; do
    if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
  done
  if [ -z "$PY" ]; then
    echo "Python 3.11 이 필요해요. 터미널에서  brew install python@3.11  을 먼저 실행하세요."
    read -r -p "엔터를 누르면 닫혀요." _; exit 1
  fi
  echo "Open WebUI 설치 중... (처음 한 번만, 2~5분)"
  "$PY" -m venv "$ENV_DIR" && "$ENV_DIR/bin/pip" install -q --upgrade pip && "$ENV_DIR/bin/pip" install open-webui || {
    echo "설치에 실패했어요. 인터넷 연결을 확인하고 다시 실행하세요."; read -r -p "엔터를 누르면 닫혀요." _; exit 1; }
fi
echo "Open WebUI 를 시작합니다. 잠시 후 브라우저에서 http://127.0.0.1:3000 을 여세요."
( sleep 8; open "http://127.0.0.1:3000" >/dev/null 2>&1 ) &
"$ENV_DIR/bin/open-webui" serve --host 127.0.0.1 --port 3000
