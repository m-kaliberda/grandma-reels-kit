#!/usr/bin/env bash
# Проба середовища Claude для монтажу відео (чат claude.ai / Claude Code у хмарі). Нічого не встановлює в систему,
# лише pip у теку ./.probe. Використання: bash probe.sh [шлях до відео, яке додали в чат]
set -u
cd "$(dirname "$0")"
V="${1:-}"
OUT=probe-out.mp4
line() { printf '%-28s %s\n' "$1" "$2"; }
echo "== Проба середовища ($(date -u +%FT%TZ))"
line "система" "$(uname -sm), $(nproc) ядер, $(free -m 2>/dev/null | awk '/Mem/{print $2" МБ"}')"
line "користувач" "$(id -un) (root: $([ "$(id -u)" = 0 ] && echo так || echo ні); sudo без пароля: $(sudo -n true 2>/dev/null && echo так || echo ні))"
line "python" "$(python3 --version 2>&1)"
line "теки для файлів" "$(ls -d /mnt/user-data/* 2>/dev/null | tr '\n' ' ' || echo немає)"
if [ -z "$V" ]; then   # чат: /mnt/user-data/uploads; Code: шукаємо свіжі відео будь-де поза системою
  V=$(find /mnt/user-data/uploads "$HOME" /tmp /workspace /home /root "$PWD/.." -maxdepth 6 -type f \
        \( -iname '*.mov' -o -iname '*.mp4' -o -iname '*.m4v' \) -mmin -720 -size +100k 2>/dev/null \
      | grep -v -e probe-out.mp4 -e '/\.probe/' | xargs -r ls -t 2>/dev/null | head -1)
fi
line "відео від користувачки" "${V:-не знайдено}"
[ -n "$V" ] && [ -f "$V" ] && line "розмір відео" "$(du -h "$V" | cut -f1)"

FF=$(command -v ffmpeg || true)
line "ffmpeg системний" "${FF:-немає}"
if [ -z "$FF" ]; then
  mkdir -p .probe
  python3 -m pip install -q --target .probe imageio-ffmpeg >/dev/null 2>&1 \
    && FF=$(PYTHONPATH=.probe python3 -c 'import imageio_ffmpeg as i; print(i.get_ffmpeg_exe())' 2>/dev/null)
  line "ffmpeg з pip" "${FF:-не вдалося (pip закритий?)}"
fi
if [ -n "$FF" ]; then
  E=$("$FF" -hide_banner -encoders 2>/dev/null); F=$("$FF" -hide_banner -filters 2>/dev/null)
  for x in libx264 aac; do line "  кодер $x" "$(grep -q " $x " <<<"$E" && echo є || echo НЕМАЄ)"; done
  for x in silencedetect drawtext subtitles overlay zoompan; do line "  фільтр $x" "$(grep -q " $x " <<<"$F" && echo є || echo НЕМАЄ)"; done
fi
for u in https://github.com https://codeload.github.com https://objects.githubusercontent.com https://pypi.org https://huggingface.co https://cdn.playwright.dev https://grandma.agency; do
  line "мережа ${u#https://}" "$(curl -s -o /dev/null -m 8 -w '%{http_code}' "$u" 2>/dev/null || echo закрито)"
done

if [ -n "$FF" ]; then
  echo "== Тест монтажу"
  SRC=(-f lavfi -i "testsrc2=s=1080x1920:r=30:d=20" -f lavfi -i "sine=f=440:d=20")
  [ -n "$V" ] && [ -f "$V" ] && SRC=(-t 20 -i "$V")
  T0=$(date +%s)
  if [ -n "$V" ] && [ -f "$V" ]; then
    "$FF" -hide_banner -i "$V" -af silencedetect=n=-35dB:d=0.35 -f null - 2>&1 | grep -c silence_start | xargs -I{} printf '%-28s %s\n' "пауз у відео" "{}"
    MAP=(-map 0:v:0 -map 0:a:0?)
    VF="scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920"
  else MAP=(); VF="null"; fi
  "$FF" -hide_banner -v error -y "${SRC[@]}" "${MAP[@]}" -vf "$VF" -c:v libx264 -preset medium -crf 20 -pix_fmt yuv420p -r 30 \
    -c:a aac -b:a 128k -ar 48000 -movflags +faststart "$OUT" && line "рендер 20 с 1080×1920" "$(( $(date +%s) - T0 )) с, $(du -h "$OUT" | cut -f1)" \
    || line "рендер" "ВПАВ"
fi
echo "== Тест довгої команди: 200 с"
T0=$(date +%s); for i in 1 2 3 4; do sleep 50; echo "  минуло $((i*50)) с"; done
line "довга команда" "дожила ($(( $(date +%s) - T0 )) с)"
[ -d /mnt/user-data/outputs ] && [ -f "$OUT" ] && cp "$OUT" /mnt/user-data/outputs/ && line "файл для завантаження" "/mnt/user-data/outputs/$OUT"
echo "== Кінець проби"
