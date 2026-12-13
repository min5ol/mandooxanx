#!/data/data/com.termux/files/usr/bin/bash
# MDX_INSTAGRAM_ALPHA002_ROUTER
set -eu
root="$HOME/mdx_studio/mdx_installers/instagram-v100-alpha002"
prev="$HOME/bin/termux-url-opener.mdx-instagram-alpha002-prev.bak"
marker='https://min5ol.github.io/mandooxanx/android/instagram/preview/#install-instagram-v100-alpha002'
arg="${1:-}"
if [[ "$arg" == "$marker" ]]; then exec bash "$root/launch.sh" --install; fi
case "$arg" in
  --mdx-instagram-direct) exec bash "$root/launch.sh";;
  *https://instagram.com/*|*https://www.instagram.com/*|*https://m.instagram.com/*|*https://instagr.am/*|*https://www.instagr.am/*)
    if [[ -f "$root/installed" ]]; then exec bash "$root/launch.sh" --share "$@"; fi;;
esac
if [[ -f "$prev" ]]; then exec bash "$prev" "$@"; fi
printf '지원 제품을 먼저 설치해 주세요.\n'; exit 1
