#!/bin/bash
# Vast Anima Starter 실행 (macOS). 더블클릭이 안 되면 터미널에서: bash start_mac.sh
cd "$(dirname "$0")" || exit 1
PY=""
for c in python3.11 python3.12 python3.13 python3; do
  if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Python 3 이 없어요. 터미널에서  brew install python@3.11  을 먼저 실행하세요."
  read -r -p "엔터를 누르면 닫혀요." _; exit 1
fi
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
  echo "Python 3.9 이상이 필요해요 (권장 3.11).  brew install python@3.11"
  read -r -p "엔터를 누르면 닫혀요." _; exit 1
fi
[ -f .env ] || cp .env.example .env
export PYTHONUTF8=1
echo "Vast Anima Starter 를 시작합니다. 브라우저에서 http://127.0.0.1:8790 이 열려요."
echo "끝낼 때는 대시보드에서 [삭제 (Destroy)] 를 누른 뒤 이 창에서 Ctrl+C."
"$PY" app.py
