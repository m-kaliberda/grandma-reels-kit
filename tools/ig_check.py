#!/usr/bin/env python3
"""Перевірка готового MP4 на вимоги Instagram Reels (Meta Reel Specifications, перевірено 23.11.2026).

  python tools/ig_check.py <файл.mp4>   → «ОК» або перелік порушень; код виходу 1, якщо є порушення.
"""
import re, subprocess, sys
from pathlib import Path

f = Path(sys.argv[1])
head = f.read_bytes()[:4_000_000]
info = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(f)], capture_output=True, text=True).stderr
bad = []
v = re.search(r"Video: (\w+).*?, (yuv\w+)[^,]*,.*? (\d+)x(\d+).*?, ([\d.]+) fps", info)
a = re.search(r"Audio: (\w+).*?, (\d+) Hz", info)
d = re.search(r"Duration: (\d+):(\d+):([\d.]+)", info)
if not v: bad.append("немає відеодоріжки")
else:
    codec, pix, w, h, fps = v[1], v[2], int(v[3]), int(v[4]), float(v[5])
    if codec not in ("h264", "hevc"): bad.append(f"кодек {codec}, треба H.264 або HEVC")
    if not pix.startswith("yuv420p"): bad.append(f"колір {pix}, треба 4:2:0 (yuv420p)")
    if w > 1920 or abs(w / h - 9 / 16) > 0.01: bad.append(f"розмір {w}×{h}, треба 9:16, ширина ≤1920")
    if not 23 <= fps <= 60: bad.append(f"{fps} к/с, треба 23–60")
if not a: bad.append("немає звуку (Reels без звуку гірше показуються)")
elif a[1] != "aac" or a[2] != "48000": bad.append(f"звук {a[1]} {a[2]} Гц, треба AAC 48 кГц")
moov, mdat = head.find(b"moov"), head.find(b"mdat")
if moov < 0 or (mdat >= 0 and moov > mdat): bad.append("moov не на початку файлу (потрібен -movflags +faststart)")
if b"elst" in head[:max(moov, 0) + 200_000]: bad.append("є edit list (треба -use_editlist 0)")
size = f.stat().st_size / 1e6
if size > 300: bad.append(f"{size:.0f} МБ, ліміт 300 МБ")
sec = int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3]) if d else 0
print(f"{f.name}: {sec:.1f} с, {size:.1f} МБ")
if size > 30: print("увага: файл понад 30 МБ — у чаті claude.ai його не завантажити; зроби коротший ролик")
print("ОК — відповідає вимогам Reels" if not bad else "ПОРУШЕННЯ:\n- " + "\n- ".join(bad))
sys.exit(1 if bad else 0)
