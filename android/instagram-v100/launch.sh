#!/data/data/com.termux/files/usr/bin/bash
# MANDOO STUDIO | Instagram Android 1.0.0 alpha.003
set -euo pipefail
umask 077
root="$HOME/mdx_studio/mdx_installers/instagram-v100-alpha003"
venv="$root/venv"; py="$venv/bin/python"
cd "$root"
sha256sum -c payload.sha256
if [[ "${1:-}" == --install ]]; then
  missing=()
  for c in python ffmpeg ffprobe; do
    if ! command -v "$c" >/dev/null; then [[ "$c" == ffprobe ]] && missing+=(ffmpeg) || missing+=("$c"); fi
  done
  if ! command -v python >/dev/null || ! python -m pip --version >/dev/null 2>&1; then missing+=(python-pip); fi
  for c in termux-dialog termux-clipboard-get termux-clipboard-set termux-saf-managedir termux-saf-dirs termux-saf-create termux-saf-write termux-saf-read termux-toast; do
    if ! command -v "$c" >/dev/null; then missing+=(termux-api); break; fi
  done
  command -v flock >/dev/null || missing+=(util-linux)
  if ((${#missing[@]})); then pkg update -y; pkg install -y "${missing[@]}"; fi
  exec 9>"$HOME/mdx_studio/mdx_installers/instagram.install.lock"; flock -n 9
  [[ -x "$py" ]] || python -m venv --system-site-packages "$venv"
  "$py" -m pip install --disable-pip-version-check instaloader gallery-dl yt-dlp piexif requests
  "$py" -c 'import instaloader,gallery_dl,yt_dlp,piexif,requests,main; assert main.e.MDX_BUILD=="ig-android-100-alpha.003"'
  mkdir -p "$HOME/.shortcuts"
  shortcut="$HOME/.shortcuts/인스타 미디어 다운로드"
  if [[ -e "$shortcut" ]] && ! grep -q '^# MDX_INSTAGRAM_SHORTCUT' "$shortcut"; then
    printf '기존 인스타 바로가기를 보존했어요. 이름을 확인해 주세요.\n'; exit 1
  fi
  tmp=$(mktemp "$HOME/.shortcuts/.mdx.XXXXXX")
  printf '%s\n' '#!/data/data/com.termux/files/usr/bin/bash' '# MDX_INSTAGRAM_SHORTCUT' 'exec bash "$HOME/mdx_studio/mdx_installers/instagram-v100-alpha003/launch.sh"' > "$tmp"
  chmod 700 "$tmp"; mv -f "$tmp" "$shortcut"
  chmod 700 "$HOME/bin/termux-url-opener"
  printf 'alpha.003\n' > "$root/.installed.tmp"; mv -f "$root/.installed.tmp" "$root/installed"
  printf '\n설치 완료! 인스타 미디어 다운로드 v1.0.0 alpha.003\n'
  termux-toast '인스타 미디어 다운로드 설치 완료!' || true
  exit 0
fi
[[ -f "$root/installed" && -x "$py" ]] || { printf '설치 페이지에서 설치 실행하기를 먼저 눌러 주세요.\n'; exit 1; }
export PATH="$venv/bin:$PATH"
exec "$py" -u "$root/main.py" "$@"
