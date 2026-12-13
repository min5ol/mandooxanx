#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
base="$(cd "$(dirname "$0")" && pwd)"
printf '\nInstagram 공식 웹 인증용 Firefox + TigerVNC + noVNC를 설치합니다.\n추가 APK는 설치하지 않지만 패키지 다운로드 용량이 클 수 있어요.\n'
pkg install -y x11-repo
pkg install -y tigervnc git
if ! command -v firefox >/dev/null && ! command -v firefox-esr >/dev/null; then
  pkg install -y firefox || pkg install -y firefox-esr
fi
# Prefer a native package if offered; otherwise use isolated venv and native numpy.
if ! command -v websockify >/dev/null; then
  if ! pkg install -y websockify; then
    pkg install -y python-numpy python-cryptography
    python -m pip install websockify
  fi
fi
if [[ ! -f "$base/novnc/vnc.html" ]]; then
  tmp="$base/.novnc-$$"; trap 'rm -rf "$tmp"' EXIT
  git clone --depth 1 --branch v1.5.0 https://github.com/novnc/noVNC.git "$tmp"
  [[ -f "$tmp/vnc.html" ]]
  mv "$tmp" "$base/novnc"
fi
printf '\n인증 환경 설치를 마쳤어요. Instagram 로그인 화면을 열어요.\n'
