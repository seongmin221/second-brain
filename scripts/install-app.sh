#!/usr/bin/env bash
# 설치본(~/.second-brain/app)을 GitHub clone으로 만들거나 갱신하고 sb install을 부른다 (D64, D77).
# 사용법: scripts/install-app.sh [--source <git URL 또는 경로>] [--ref <브랜치>] -- <sb install 인자>
#   예: scripts/install-app.sh -- --purpose personal --device macbook-air --brain-root "<경로>"
set -euo pipefail

SOURCE="https://github.com/seongmin221/second-brain.git"
REF="main"
APP="${SB_APP_DIR:-$HOME/.second-brain/app}"

while [ $# -gt 0 ]; do
  case "$1" in
    --source) SOURCE="$2"; shift 2 ;;
    --ref) REF="$2"; shift 2 ;;
    --) shift; break ;;
    *) echo "install-app: 모르는 인자: $1 (sb install 인자는 -- 뒤에)" >&2; exit 2 ;;
  esac
done

# 로컬 경로 source는 절대 경로로 바꾼다. 상대 경로를 remote set-url에 넣으면 설치본 기준으로 풀려
# (예: ".") 설치본이 자기 자신에서 fetch하고, 갱신이 안 된 채 성공처럼 끝난다.
if [ -d "$SOURCE" ]; then
  SOURCE="$(cd "$SOURCE" && pwd)"
fi

if [ ! -d "$APP/.git" ]; then
  mkdir -p "$(dirname "$APP")"
  git clone --quiet "$SOURCE" "$APP"
else
  if [ -n "$(git -C "$APP" status --porcelain)" ]; then
    echo "install-app: 설치본에 커밋 안 된 변경이 있어 멈춤: $APP" >&2
    exit 1
  fi
  git -C "$APP" remote set-url origin "$SOURCE"
  git -C "$APP" fetch --quiet origin
fi
git -C "$APP" checkout --quiet --detach "origin/$REF"
echo "설치본: $APP @ $(git -C "$APP" rev-parse --short HEAD) (origin/$REF)"

exec "$APP/bin/sb" install "$@"
