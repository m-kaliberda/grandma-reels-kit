#!/usr/bin/env bash
# Разове налаштування набору в Linux (хмара Claude: чат claude.ai або Code; також будь-який Ubuntu/Debian).
# Безпечно запускати повторно. Наприкінці — самоперевірка: пробні кадри тестового ролика.
# Після запуску в кожній новій команді: source ./env.sh
set -u
cd "$(dirname "$0")"
KIT=$(pwd)
mkdir -p bin
say() { printf '\n== %s\n' "$*"; }
ok=1

say "Python"
PY=$(command -v python3 || command -v python) || { echo "немає Python 3"; exit 1; }
"$PY" --version

pipi() { "$PY" -m pip install -q "$@" 2>/dev/null || "$PY" -m pip install -q --user "$@" 2>/dev/null || "$PY" -m pip install -q --break-system-packages "$@"; }

say "Бібліотеки Python (playwright)"
pipi -r requirements.txt && "$PY" -c "import playwright" && echo "ok" || { echo "НЕ ВДАЛОСЯ встановити playwright"; ok=0; }

as_root() { if [ "$(id -u)" = 0 ]; then "$@"; elif command -v sudo >/dev/null && sudo -n true 2>/dev/null; then sudo "$@"; else return 1; fi; }

say "ffmpeg"
if ! command -v ffmpeg >/dev/null; then
  (as_root apt-get update -qq && as_root apt-get install -y -qq ffmpeg) >/dev/null 2>&1 || true
fi
if ! command -v ffmpeg >/dev/null; then
  pipi imageio-ffmpeg && ln -sf "$("$PY" -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')" bin/ffmpeg
fi
export PATH="$KIT/bin:$PATH"
command -v ffmpeg >/dev/null && ffmpeg -hide_banner -version | head -1 || { echo "НЕМАЄ ffmpeg"; ok=0; }
command -v ffprobe >/dev/null || echo "ffprobe немає — не страшно, набір обійдеться ffmpeg"

say "Браузер для кадрів"
# snap-браузер (і обгортка /usr/bin/chromium-browser на Ubuntu) не відкриває файлів поза $HOME — не годиться
is_snap() { case "$1 $(readlink -f "$1")" in /snap/*|*" /snap/"*|*/usr/bin/snap) return 0;; esac; head -c 4096 "$1" 2>/dev/null | grep -aq "/snap/"; }
CH=""
for c in "${CHROME_PATH:-}" "$(command -v google-chrome || true)" "$(command -v google-chrome-stable || true)" "$(command -v chromium || true)" "$(command -v chromium-browser || true)"; do
  is_snap "$c" && continue   # snap-браузер не бачить файлів у /tmp і поза $HOME
  if [ -n "$c" ] && [ -x "$c" ] && "$c" --headless=new --no-sandbox --dump-dom about:blank >/dev/null 2>&1; then CH=$c; break; fi
done
if [ -z "$CH" ]; then
  if as_root true; then
    # з root: браузер Playwright разом із системними бібліотеками (з архіву Ubuntu)
    as_root env PATH="$PATH" "$PY" -m playwright install-deps chromium >/dev/null 2>&1 || echo "увага: не всі системні бібліотеки браузера встановились"
  fi
  "$PY" -m playwright install chromium >/dev/null 2>&1 && echo "браузер Playwright завантажено" \
    || { (as_root apt-get install -y -qq chromium) >/dev/null 2>&1; c=$(command -v chromium || true); [ -n "$c" ] && ! is_snap "$c" && CH=$c; }
fi
[ -n "$CH" ] && echo "системний браузер: $CH"

cat > env.sh <<ENV
export PATH="$KIT/bin:\$PATH"
${CH:+export CHROME_PATH="$CH"}
ENV
# shellcheck disable=SC1091
. ./env.sh

say "Самоперевірка: тестовий ролик → пробні кадри"
rm -rf clips/_selftest && mkdir -p clips && cp -r examples/selftest clips/_selftest
if "$PY" news.py prepare clips/_selftest --silent >/dev/null && "$PY" news.py frames clips/_selftest > clips/_selftest.log 2>&1 \
   && [ -s clips/_selftest/out/sheet.png ]; then
  tail -1 clips/_selftest.log; echo "кадри: clips/_selftest/out/sheet.png"
else
  tail -5 clips/_selftest.log
  grep -q "error while loading shared libraries" clips/_selftest.log && echo "Браузеру бракує системних бібліотек (без root їх не поставити). Потрібне середовище з root (Claude Code у хмарі) або встановлений Chrome."
  echo "САМОПЕРЕВІРКА ВПАЛА — дивись помилку вище"; ok=0
fi

say "Підсумок"
if [ $ok = 1 ]; then echo "ГОТОВО. У кожній новій команді спершу: source $KIT/env.sh"; else echo "Є проблеми — див. вище"; exit 1; fi
