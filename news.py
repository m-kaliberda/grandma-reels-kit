#!/usr/bin/env python3
"""Новинний рілс GrandMa: анімовані картки з текстом під озвучку або без неї → Reels 1080×1920.

  python news.py prepare <тека>                      # з озвучкою: голос → стиснута тиша, words.json (whisper.cpp)
                                                     # без озвучки: script.txt → слова в темпі читання (--wps)
  python news.py words   <тека>                      # слова з індексами — для раскадровки
  python news.py check   <тека>                      # перевірити storyboard.json без рендера
  python news.py frames  <тека> [--at 1200,3400]     # пробні кадри (PNG + аркуш); без --at — кінець кожної картки
  python news.py render  <тека> [--workers N]        # повний рендер → <тека>/out/<назва>-reels.mp4

У теці ролика: озвучка (будь-який аудіо/відеофайл, voice.* має перевагу; береться лише звук) АБО лише
script.txt (ролик без голосу), storyboard.json (раскадровка). З озвучкою script.txt необов'язковий: якщо є —
слова беруться з нього, моменти — з розпізнавання. Робочі файли — <тека>/work/.
whisper-cli і модель (лише для озвучки): --whisper / --model або змінні оточення WHISPER_CLI / WHISPER_MODEL.
Потрібні ffmpeg у PATH (ffprobe бажано), pip install -r requirements.txt і браузер: playwright install chromium
або системний Chrome (CHROME_PATH). Linux і хмара Claude: bash setup.sh.
"""
import argparse
import array
import difflib
import hashlib
import json
import math
import multiprocessing as mp
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

KIT = Path(__file__).resolve().parent
TEMPLATE = KIT / "template" / "motion.html"
FONTS = KIT / "assets" / "fonts"
SFX = KIT / "assets" / "sfx"
STICKERS = KIT / "assets" / "stickers"

FPS = 30
W, H = 1080, 1920
SR = 48000
HOLD_MS = 1300          # після останнього слова остання картка ще стоїть на екрані
LEAD_MS = 110           # картка починається за 110 мс до свого слова (поле "lead" у картці змінює)

for _s in (sys.stdout, sys.stderr):   # кирилиця в консолі Windows / у трубі Claude Code
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def die(msg: str) -> None:
    print(f"ПОМИЛКА: {msg}", file=sys.stderr)
    sys.exit(1)


def sh(cmd: list, **kw) -> subprocess.CompletedProcess:
    res = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)
    if res.returncode != 0:
        die(f"команда впала: {' '.join(str(c) for c in cmd[:4])} …\n{(res.stderr or res.stdout)[-2000:]}")
    return res


def need_ffmpeg() -> None:
    # ffprobe необов'язковий: у хмарі Claude ffmpeg може бути лише з pip (imageio-ffmpeg, без ffprobe) — див. setup.sh
    if not shutil.which("ffmpeg"):
        die("ffmpeg не знайдено в PATH. Linux/хмара: bash setup.sh; Windows: winget install Gyan.FFmpeg (потім перезапустити термінал).")


def duration(path: Path) -> float:
    if shutil.which("ffprobe"):
        return float(sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]).stdout.strip())
    err = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
    if not m:
        die(f"не вдалося визначити тривалість: {path}")
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])


def is_snap(path: str) -> bool:
    """Snap-браузер (і обгортка chromium-browser на Ubuntu) не відкриває файлів поза $HOME."""
    real = os.path.realpath(path)
    if path.startswith("/snap/") or real.startswith("/snap/") or real == "/usr/bin/snap":
        return True
    try:
        return b"/snap/" in Path(real).read_bytes()[:4096]
    except OSError:
        return False


def find_browser() -> str | None:
    """Системний Chrome/Chromium, коли браузер Playwright не завантажити (CDN закритий у хмарі Claude)."""
    exe = os.environ.get("CHROME_PATH")
    if exe and Path(exe).exists() and not is_snap(exe):
        return exe
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path and not is_snap(path):
            return path
    return None


def rj(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def wj(path: Path, data, indent=1) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=indent) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ prepare: тиша, кадри, слова

def silences(wav: Path, thr: float, min_s: float) -> list[tuple[float, float]]:
    """Тиша — вікна 10 мс з абсолютним RMS < thr (int16)."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(wav), "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    a = array.array("h")
    a.frombytes(raw[:len(raw) // 2 * 2])
    if sys.byteorder == "big":
        a.byteswap()
    win = SR // 100
    quiet = []
    for i in range(len(a) // win):
        seg = a[i * win:(i + 1) * win]
        quiet.append(math.sqrt(sum(x * x for x in seg) / win) < thr)
    runs, s = [], None
    for i, v in enumerate(quiet + [False]):
        if v and s is None:
            s = i
        if not v and s is not None:
            if (i - s) / 100 >= min_s:
                runs.append((s / 100, i / 100))
            s = None
    return runs


def keep_segments(total: float, runs: list[tuple[float, float]], leave: float) -> list[tuple[float, float]]:
    """Що лишити: усе, крім середини кожної довгої паузи. Межі — на сітці кадрів: голос і відео ріжуться однаково."""
    q = lambda t: round(t * FPS) / FPS
    cuts = []
    for s, e in runs:
        a, b = q(s + leave / 2), q(e - leave / 2)
        if b - a >= 2 / FPS:
            cuts.append((a, b))
    keep, t = [], 0.0
    for a, b in cuts:
        if a > t:
            keep.append((t, a))
        t = b
    end = math.floor(total * FPS + 1e-6) / FPS   # не далі за кінець звуку: кадрів рівно стільки, скільки голосу
    if end > t:
        keep.append((t, end))
    return keep


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "'").replace("ʼ", "'")
    return " ".join(re.sub(r"[^\w' ]+", " ", text).split())


def _tok(w: str) -> str:
    return _normalize(w).replace(" ", "")


def heard_words(whisper_json: Path) -> list[dict]:
    """Сегменти whisper-cli (-ml 1 -sow) → слова {w, start, end} у мс."""
    data = json.loads(whisper_json.read_text(encoding="utf-8", errors="replace"))
    words: list[dict] = []
    for seg in data.get("transcription", []):
        raw = seg.get("text", "")
        t = raw.strip()
        if not t or re.fullmatch(r"[\[\(*♪].*[\]\)*♪]", t):      # [музика], (сміх)
            continue
        a, b = int(seg["offsets"]["from"]), int(seg["offsets"]["to"])
        if not re.search(r"\w", t):                                  # «–», «...» — не слово
            continue
        if words and not raw.startswith(" "):                        # продовження слова
            words[-1]["w"] += t
            words[-1]["end"] = max(words[-1]["end"], b)
            continue
        words.append({"w": t, "start": a, "end": max(a, b)})
    # «стиснуті» слова (whisper дав 0–30 мс на літеру, а сусідньому — забагато) розподілити разом
    # з наступним словом на їхній спільний відрізок, пропорційно довжині
    short = lambda w: w["end"] - w["start"] < max(60, 30 * len(re.sub(r"\W", "", w["w"])))
    i = 0
    while i < len(words):
        j = i
        while j + 1 < len(words) and short(words[j]):
            j += 1
        if j > i:
            s0, e0 = words[i]["start"], max(w["end"] for w in words[i:j + 1])
            tot = sum(len(w["w"]) + 1 for w in words[i:j + 1])
            acc = 0
            for w in words[i:j + 1]:
                w["start"] = int(s0 + (e0 - s0) * acc / tot)
                acc += len(w["w"]) + 1
                w["end"] = int(s0 + (e0 - s0) * acc / tot)
        i = j + 1
    return words


def align(script: list[str], heard: list[dict], total_ms: int) -> list[dict]:
    """Слова script.txt ↔ розпізнані (difflib); не почуті — інтерполяція між сусідами пропорційно довжині."""
    a = [_tok(w) for w in script]
    b = [_tok(h["w"]) for h in heard]
    times = [None] * len(script)
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
            for k in range(i2 - i1):
                times[i1 + k] = (heard[j1 + k]["start"], heard[j1 + k]["end"])
    known = {k for k, t in enumerate(times) if t}
    for k in range(len(script)):
        if times[k]:
            continue
        lo = max([j for j in known if j < k], default=None)
        hi = min([j for j in known if j > k], default=None)
        t0 = times[lo][1] if lo is not None else 0
        t1 = times[hi][0] if hi is not None else total_ms
        span = list(range((lo + 1) if lo is not None else 0, hi if hi is not None else len(script)))
        tot = sum(len(script[j]) + 1 for j in span) or 1
        before = sum(len(script[j]) + 1 for j in span if j < k)
        s = t0 + (t1 - t0) * before / tot
        times[k] = (int(s), int(s + (t1 - t0) * (len(script[k]) + 1) / tot))
    return [{"w": w, "start": t[0], "end": t[1], "known": k in known} for k, (w, t) in enumerate(zip(script, times))]


def finalize_words(words: list[dict]) -> list[dict]:
    """Індекси + розсунути старти хоча б на 90 мс (інакше два слова з'являються в один кадр)."""
    for k in range(1, len(words)):
        if words[k]["start"] < words[k - 1]["start"] + 90:
            words[k]["start"] = words[k - 1]["start"] + 90
            words[k]["end"] = max(words[k]["end"], words[k]["start"] + 90)
    return [{"i": k, "w": w["w"], "start": w["start"], "end": w["end"], "known": w.get("known", True)}
            for k, w in enumerate(words)]


def print_words(words: list[dict]) -> None:
    print("  №   мс      слово   (~ = момент вгаданий, не почутий)")
    for w in words:
        print(f"{w['i']:3d} {w['start']:6d}  {'' if w['known'] else '~'}{w['w']}")


def find_whisper(a) -> tuple[Path, Path]:
    exe = a.whisper or os.environ.get("WHISPER_CLI")
    model = a.model or os.environ.get("WHISPER_MODEL")
    if not exe or not model:
        die("вкажи whisper-cli і модель: --whisper <шлях до whisper-cli(.exe)> --model <ggml-…bin> "
            "або змінні оточення WHISPER_CLI і WHISPER_MODEL")
    exe, model = Path(exe).expanduser().resolve(), Path(model).expanduser().resolve()
    if not exe.exists():
        die(f"whisper-cli не знайдено: {exe}")
    if not model.exists():
        die(f"модель не знайдено: {model}")
    if not str(model).isascii():
        print(f"  увага: у шляху до моделі є не-латинські символи — whisper-cli на Windows може його не відкрити: {model}")
    return exe, model


AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".mp4", ".mov", ".m4v", ".webm", ".mkv"}


def find_voice(clip: Path) -> Path | None:
    """Озвучка — перший аудіо/відеофайл у теці ролика (voice.* має перевагу). Береться лише звук."""
    files = sorted(p for p in clip.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXT)
    named = [p for p in files if p.stem.lower() == "voice"]
    return (named or files or [None])[0]


def prepare_silent(clip: Path, a) -> None:
    """Без озвучки: слова з script.txt отримують моменти в темпі читання, звук — лише музика."""
    script_f = clip / "script.txt"
    if not script_f.exists():
        die(f"немає озвучки й немає {script_f} — для ролика без голосу напиши в script.txt текст, що з'являтиметься на екрані")
    script = script_f.read_text(encoding="utf-8").split()
    if not script:
        die("script.txt порожній")
    work = clip / "work"
    work.mkdir(parents=True, exist_ok=True)
    step = 1000 / a.wps
    words, t = [], 300.0
    for w in script:
        dur = step * (1.6 if re.search(r"[.!?…]$", w) else 1.25 if re.search(r"[,:;—-]$", w) else 1.0)
        words.append({"w": w, "start": int(t), "end": int(t + dur * 0.85)})
        t += dur
    total = t / 1000 + 0.2
    sh(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=mono", "-t", f"{total:.3f}", work / "vo.wav"])
    wj(work / "cuts.json", {"keep": [[0, total]], "voice_s": total, "frames": 0, "silent": True})
    words = finalize_words(words)
    wj(clip / "words.json", words, indent=0)
    print_words(words)
    print(f"\nбез озвучки: {len(words)} слів, {total:.1f} с у темпі {a.wps} слова/с (--wps змінює). "
          f"Тепер пиши {clip / 'storyboard.json'}")


def cmd_prepare(clip: Path, a) -> None:
    need_ffmpeg()
    src = find_voice(clip)
    if src is None or a.silent:
        prepare_silent(clip, a)
        return
    exe, model = find_whisper(a)
    work = clip / "work"
    work.mkdir(parents=True, exist_ok=True)
    print(f"озвучка: {src.name}")
    voice = work / "voice.wav"
    sh(["ffmpeg", "-y", "-v", "error", "-i", src, "-vn", "-ac", "1", "-ar", SR, voice])
    total = duration(voice)
    keep = keep_segments(total, silences(voice, a.threshold, a.min_silence), a.leave) if not a.no_tighten \
        else [(0.0, round(total * FPS) / FPS)]
    expr = "+".join(f"between(t,{x - 0.0005:.4f},{y - 0.0005:.4f})" for x, y in keep)
    vo = work / "vo.wav"
    sh(["ffmpeg", "-y", "-v", "error", "-i", voice, "-af", f"aresample={SR},asetnsamples=n={SR // FPS}:p=0,aselect='{expr}',asetpts=N/SR/TB",
        "-ar", SR, "-ac", 1, vo])
    vo_s = duration(vo)
    print(f"тиша: вирізано {total - vo_s:.2f} с ({len(keep) - 1} пауз), голос {vo_s:.2f} с")
    wj(work / "cuts.json", {"keep": keep, "voice_s": vo_s, "frames": 0})
    # розпізнавання: 16 кГц моно, відносні латинські імена (whisper-cli на Windows не любить кирилицю в шляхах)
    sh(["ffmpeg", "-y", "-v", "error", "-i", vo, "-ar", 16000, "-ac", 1, "-c:a", "pcm_s16le", work / "vo16k.wav"])
    digest = hashlib.md5((work / "vo16k.wav").read_bytes()).hexdigest() + a.lang + model.name
    meta = work / "whisper.key"
    if a.force or not (work / "whisper.json").exists() or not meta.exists() or meta.read_text(encoding="utf-8") != digest:
        print(f"розпізнаю слова ({model.name}) — це може тривати кілька хвилин…")
        t0 = time.time()
        sh([exe, "-m", model, "-f", "vo16k.wav", "-l", a.lang, "-ml", 1, "-sow", "-oj", "-of", "whisper", "-np",
            "-t", a.threads], cwd=str(work))
        meta.write_text(digest, encoding="utf-8")
        print(f"  розпізнано за {time.time() - t0:.0f} с")
    else:
        print("розпізнавання — з кешу (work/whisper.json); --force, щоб повторити")
    heard = heard_words(work / "whisper.json")
    if not heard:
        die("whisper не розпізнав жодного слова — перевір мову (--lang) і звук в озвучці")
    script_f = clip / "script.txt"
    if script_f.exists():
        script = script_f.read_text(encoding="utf-8").split()
        words = align(script, heard, int(vo_s * 1000))
        print(f"слова — зі script.txt ({len(script)}), моменти — з розпізнавання ({len(heard)} почуто)")
    else:
        words = heard
    words = finalize_words(words)
    wj(clip / "words.json", words, indent=0)
    print_words(words)
    print(f"\nзаписано {clip / 'words.json'} — тепер пиши {clip / 'storyboard.json'}")


# ------------------------------------------------------------------ раскадровка: перевірка

TYPES = {"text", "chat", "track", "days", "roll", "ring", "notif", "comment", "cal", "sticker", "badge",
         "tag", "meter", "adsrow", "crowd", "timeline", "toggle"}
WORD_KEYS = {   # які поля елемента — індекси слів (решта чисел — значення, координати тощо)
    "chat": (), "track": ("at",), "days": ("from", "to"), "roll": ("at", "until"), "ring": ("at", "until", "gap_at"),
    "notif": ("at",), "comment": ("at", "in"), "cal": ("at",), "sticker": ("at",), "badge": ("at",), "tag": ("at",),
    "meter": ("at", "until", "reset_at"), "adsrow": (), "crowd": ("at",), "timeline": ("bar_at", "bar_until"),
    "toggle": ("on_at", "dates_at", "slide_at", "slide_until"), "text": (),
}
REQUIRED = {"text": ("lines",), "chat": ("msgs", "y"), "track": ("rows", "at", "y"), "days": ("from", "to", "y"),
            "roll": ("from", "to", "at", "y"), "ring": ("to", "at", "until", "y"), "notif": ("at", "text", "y"),
            "comment": ("at", "text", "y"), "cal": ("at", "month", "day", "y"), "sticker": ("img", "x", "y", "w", "at"),
            "badge": ("text", "x", "y", "at"), "tag": ("text", "x", "y", "at"), "meter": ("to", "at", "until", "y"),
            "adsrow": ("rows", "y"), "crowd": ("y", "at"), "timeline": ("marks", "from_day", "to_day", "bar_at", "bar_until", "y"),
            "toggle": ("on_at", "dates_at", "slide_at", "slide_until", "y")}
BGS = {"ink", "grid", "paper", "magenta"}
SEAMS = {"left", "zoom", "burst", "glitch", "cut"}
GMA = {"off", "bl", "tl", "tr", "mid", "low", "big"}


def card_starts(sb: dict, words: list[dict]) -> list[int]:
    wt = lambda i: words[max(0, min(len(words) - 1, i))]["start"]
    st = [c["t"] if "t" in c else max(0, wt(c.get("at", 0)) - c.get("lead", LEAD_MS)) for c in sb["cards"]]
    st[0] = 0
    return st


def validate(clip: Path) -> tuple[dict, list[dict], dict]:
    sbf, wf, cf = clip / "storyboard.json", clip / "words.json", clip / "work" / "cuts.json"
    if not wf.exists() or not cf.exists():
        die(f"спершу python news.py prepare {clip}")
    if not sbf.exists():
        die(f"немає {sbf} — напиши раскадровку (формат — CLAUDE.md, приклад — examples/storyboard-example.json)")
    try:
        sb = rj(sbf)
    except json.JSONDecodeError as e:
        die(f"storyboard.json — зламаний JSON: {e}")
    words, cuts = rj(wf), rj(cf)
    nw = len(words)
    errs, warns = [], []

    def word_ok(v, where):
        if not isinstance(v, int) or not 0 <= v < nw:
            errs.append(f"{where}: індекс слова {v!r} поза 0…{nw - 1}")

    cards = sb.get("cards")
    if not isinstance(cards, list) or not cards:
        die("storyboard.json: потрібен непорожній список \"cards\"")
    for ci, c in enumerate(cards):
        w = f"картка {ci}"
        if "t" not in c:
            word_ok(c.get("at"), f"{w} at")
        if c.get("bg", "ink") not in BGS:
            errs.append(f"{w}: bg {c.get('bg')!r}, можна {sorted(BGS)}")
        if c.get("seam", "left") not in SEAMS:
            errs.append(f"{w}: seam {c.get('seam')!r}, можна {sorted(SEAMS)}")
        c["gma"] = "off"   # людини в кадрі немає: кружечок вимкнено завжди
        g = "off"
        if isinstance(g, dict):
            if not all(isinstance(g.get(k), (int, float)) for k in ("x", "y", "d")):
                errs.append(f"{w}: gma-об'єкт має мати x, y, d")
            elif g["x"] + g["d"] / 2 > 600 and g["y"] + g["d"] / 2 > 1150:
                errs.append(f"{w}: кружечок у правому нижньому куті — там інтерфейс Instagram")
        elif g not in GMA:
            errs.append(f"{w}: gma {g!r}, можна {sorted(GMA)} або {{\"x\":..,\"y\":..,\"d\":..}}")
        for ei, e in enumerate(c.get("els", [])):
            k = e.get("k")
            we = f"{w}, елемент {ei} ({k})"
            if k not in TYPES:
                errs.append(f"{we}: невідомий тип, можна {sorted(TYPES)}")
                continue
            for f in REQUIRED.get(k, ()):
                if f not in e:
                    errs.append(f"{we}: бракує поля {f!r}")
            for f in WORD_KEYS[k]:
                if f in e:
                    word_ok(e[f], f"{we} {f}")
            if k == "text":
                for line in e.get("lines", []):
                    for m in re.finditer(r"@(\d+)(?=\s|$)", line):
                        word_ok(int(m[1]), f"{we} «{line}»")
                for wd, idx in (e.get("strike") or {}).items():
                    word_ok(idx, f"{we} strike {wd}")
            if k == "sticker" and not (STICKERS / f"{e.get('img')}.png").exists():
                have = ", ".join(sorted(p.stem for p in STICKERS.glob("*.png")))
                errs.append(f"{we}: немає наліпки {e.get('img')!r}; є: {have}")
            if k == "chat":
                for mi, m in enumerate(e.get("msgs", [])):
                    for f in ("at", "until", "typing"):
                        if f in m:
                            word_ok(m[f], f"{we} повідомлення {mi} {f}")
            if k in ("track", "adsrow"):
                for ri, r in enumerate(e.get("rows", [])):
                    word_ok(r.get("at"), f"{we} рядок {ri} at")
            if k == "timeline":
                for mi, m in enumerate(e.get("marks", [])):
                    word_ok(m.get("at"), f"{we} мітка {mi} at")
            if k == "days" and "extra" in e:
                word_ok(e["extra"].get("at"), f"{we} extra.at")
    music = sb.get("music", "motion-bed.mp3")
    if music and not (SFX / music).exists():
        errs.append(f"music {music!r}: немає такого файлу в assets/sfx")
    if errs:
        die("раскадровка має помилки:\n  " + "\n  ".join(errs))
    st = card_starts(sb, words)
    total = int(cuts["voice_s"] * 1000) + HOLD_MS
    for ci in range(len(st)):
        end = st[ci + 1] if ci + 1 < len(st) else total
        d = end - st[ci]
        if d <= 0:
            die(f"картка {ci} починається не пізніше за наступну — at має зростати")
        if d < 700:
            warns.append(f"картка {ci}: лише {d / 1000:.2f} с — текст не встигнуть прочитати")
        elif d > 3000 and ci + 1 < len(st):
            warns.append(f"картка {ci}: {d / 1000:.2f} с — задовго, розбий на дві")
    if len(st) > 1 and st[1] > 2200:
        warns.append(f"перша картка (хук) триває {st[1] / 1000:.1f} с — друга має початися до 2 с")
    for wmsg in warns:
        print(f"  увага: {wmsg}")
    print(f"раскадровка: {len(st)} карток, середня {total / len(st) / 1000:.2f} с, ролик {total / 1000:.1f} с")
    return sb, words, cuts


# ------------------------------------------------------------------ сторінка й кадри

_UNICODE = {
    "latin": "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,"
             "U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD",
    "latin-ext": "U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+1D00-1DBF,"
                 "U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF",
    "cyrillic": "U+0301,U+0400-045F,U+0490-0491,U+04B0-04B1,U+2116",
    "cyrillic-ext": "U+0460-052F,U+1C80-1C88,U+20B4,U+2DE0-2DFF,U+A640-A69F,U+FE2E-FE2F",
}
FAMILY = {"montserrat": "Montserrat", "outfit": "Outfit", "jetbrains-mono": "JetBrains Mono", "caveat": "Caveat"}


def font_css() -> str:
    face = lambda fam, f, weight, rng: (f"@font-face{{font-family:'{fam}';src:url('{f.as_uri()}') format('woff2');"
                                        f"font-weight:{weight};unicode-range:{rng};font-display:block}}")
    rules = []
    for f in sorted(FONTS.glob("*.woff2")):
        m = re.match(r"(montserrat|outfit|jetbrains-mono|caveat)-(\d{3})-(latin-ext|latin|cyrillic-ext|cyrillic)\.woff2$", f.name)
        if m:
            rules.append(face(FAMILY[m[1]], f, m[2], _UNICODE[m[3]]))
    # Montserrat 800 є лише кирилицею — латиницю 800 віддає 700
    rules.append(face("Montserrat", FONTS / "montserrat-700-latin.woff2", 800,
                      "U+0000-00FF,U+2000-206F,U+20AC,U+2122,U+2212"))
    # Bebas Neue без кирилиці: кирилиця вузьких заголовків — Oswald
    for name, rng in (("bebas-neue-400-latin.woff2", "latin"), ("bebas-neue-400-latin-ext.woff2", "latin-ext"),
                      ("oswald-cyrillic.woff2", "cyrillic")):
        rules.append(face("Bebas Neue", FONTS / name, "200 700", _UNICODE[rng]))
    return "\n".join(rules)


def page_setup(clip: Path, sb: dict, words: list[dict], cuts: dict) -> tuple[str, str, int]:
    work = clip / "work"
    html = TEMPLATE.read_text(encoding="utf-8").replace("/*FONTS*/", font_css())
    pf = work / "motion.html"
    pf.write_text(html, encoding="utf-8")
    total_ms = int(cuts["voice_s"] * 1000) + HOLD_MS
    meta = {"total_ms": total_ms, "gma_dir": (work / "gma").as_uri(), "gma_frames": cuts["frames"],
            "stickers": STICKERS.as_uri()}
    init = (f"window.SB={json.dumps(sb, ensure_ascii=False)};window.WORDS={json.dumps(words, ensure_ascii=False)};"
            f"window.META={json.dumps(meta)};")
    return pf.as_uri(), init, total_ms


def open_page(p, page_uri: str, init: str):
    try:
        b = p.chromium.launch()
    except Exception as e:
        exe = find_browser()
        if "Executable doesn't exist" in str(e) and exe:
            b = p.chromium.launch(executable_path=exe)
        elif "Executable doesn't exist" in str(e):
            die("немає браузера: python -m playwright install chromium (або bash setup.sh у хмарі)")
        else:
            raise
    pg = b.new_page(viewport={"width": W, "height": H})
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.add_init_script(init)
    pg.goto(page_uri)
    pg.evaluate("window.READY")
    pg.evaluate("document.fonts.ready")
    if errors:
        b.close()
        die("шаблон впав на раскадровці: " + "; ".join(errors[:3]))
    bad = pg.evaluate("[...document.fonts].filter(f => f.status === 'error').map(f => f.family)")
    if bad:
        b.close()
        die(f"шрифти не завантажились: {sorted(set(bad))} — перевір assets/fonts")
    pg.wait_for_timeout(150)
    return b, pg


def _worker(args):
    page_uri, init, frames, folder = args
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as p:
            b, pg = open_page(p, page_uri, init)
            for n in frames:
                pg.evaluate(f"seek({n * 1000 / FPS:.2f})")
                pg.screenshot(path=str(Path(folder) / f"{n:05d}.png"))
            b.close()
    except SystemExit as e:   # SystemExit у процесі пулу губить задачу, і рендер висне назавжди
        raise RuntimeError(f"працівник рендера зупинився (код {e.code}) — див. повідомлення вище") from None
    return len(frames)


def need_playwright():
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        die("немає playwright: pip install -r requirements.txt, потім python -m playwright install chromium")


CHECK_JS = """() => {
  const card = [...document.querySelectorAll('.card')].find(c => c.style.visibility === 'visible');
  if (!card) return [];
  const out = [], vis = el => { for (let e = el; e && e !== card; e = e.parentElement)
    if (+getComputedStyle(e).opacity < .05) return false; return true; };
  const area = (a, b) => Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) *
                         Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
  const g = document.getElementById('gma'), gr = g.style.display === 'block' ? g.getBoundingClientRect() : null;
  const lr = document.getElementById('lock').getBoundingClientRect();
  card.querySelectorAll('.ln, .msg, .badge, .stk, .trk, .notif, .cmt, .cal, .days, .ring, .roll, .el.ui').forEach(e => {
    if (!vis(e)) return;
    const r = e.getBoundingClientRect(); if (r.width < 2) return;
    const name = (e.className || '').toString().split(' ')[0] + ' «' + e.textContent.trim().replace(/\\s+/g, ' ').slice(0, 40) + '»';
    if (r.left < 4 || r.right > 1076 || r.top < 0 || r.bottom > 1916)
      out.push(`за краєм кадру: ${name} [${Math.round(r.left)},${Math.round(r.top)} – ${Math.round(r.right)},${Math.round(r.bottom)}]`);
    if (gr) {   // відстань від центру кружечка до прямокутника менша за радіус — торкається
      const cx = (gr.left + gr.right) / 2, cy = (gr.top + gr.bottom) / 2, rad = gr.width / 2;
      const dx = Math.max(r.left - cx, 0, cx - r.right), dy = Math.max(r.top - cy, 0, cy - r.bottom);
      if (Math.hypot(dx, dy) < rad - 2) out.push(`налазить на кружечок: ${name}`);
    }
    if (area(r, lr) > 0) out.push(`налазить на лого .grandma вгорі ліворуч: ${name}`);
    else if (r.top < 230 && r.bottom > 0) out.push(`у верхній зоні (лого, смуга прогресу) — нижче y 300: ${name}`);
    if (r.bottom > 1600 && r.top < 1920) out.push(`у нижній зоні (підпис Instagram) — вище y 1550: ${name}`);
  });
  return out;
}"""


def cmd_frames(clip: Path, a) -> None:
    need_ffmpeg()
    need_playwright()
    from playwright.sync_api import sync_playwright
    sb, words, cuts = validate(clip)
    page_uri, init, total_ms = page_setup(clip, sb, words, cuts)
    st = card_starts(sb, words)
    if a.at:
        ats = [int(x) for x in re.split(r"[,\s]+", a.at.strip()) if x]
    else:   # кінець кожної картки, ще до склейки: що глядач встигає побачити
        ats = [max(st[i] + 200, (st[i + 1] if i + 1 < len(st) else total_ms) - 240) for i in range(len(st))]
    dest = clip / "out" / "frames"
    dest.mkdir(parents=True, exist_ok=True)
    for f in dest.glob("*.png"):
        f.unlink()
    shots, problems = [], 0
    with sync_playwright() as p:
        b, pg = open_page(p, page_uri, init)
        for ms in ats:
            ci = max([i for i, s in enumerate(st) if s <= ms], default=0)
            pg.evaluate(f"seek({ms})")
            f = dest / f"{ms:06d}ms-card{ci:02d}.png"
            pg.screenshot(path=str(f))
            shots.append((f, ms, ci))
            for msg in pg.evaluate(CHECK_JS):
                print(f"  ⚠ {ms} мс (картка {ci}): {msg}")
                problems += 1
        # аркуш: усі кадри зменшено в одну картинку
        cols = min(len(shots), 3 if len(shots) <= 6 else 4)
        rows = math.ceil(len(shots) / cols)
        cells = "".join(f"<figure><img src='{f.as_uri()}'><figcaption>{ms} мс · картка {ci}</figcaption></figure>"
                        for f, ms, ci in shots)
        sheet_html = dest / "sheet.html"
        sheet_html.write_text(f"""<!doctype html><meta charset="utf-8"><style>
body{{margin:0;background:#222;display:grid;grid-template-columns:repeat({cols},360px);gap:8px;padding:8px;width:max-content}}
figure{{margin:0}} img{{width:360px;height:640px;display:block}}
figcaption{{font:600 20px sans-serif;color:#fff;padding:4px 0}}</style>{cells}""", encoding="utf-8")
        pg.set_viewport_size({"width": cols * 368 + 8, "height": rows * 680 + 8})
        pg.goto(sheet_html.as_uri())
        pg.wait_for_timeout(300)
        pg.screenshot(path=str(clip / "out" / "sheet.png"), full_page=True)
        b.close()
    sheet_html.unlink()
    print(f"кадрів: {len(shots)} → {dest}\nаркуш: {clip / 'out' / 'sheet.png'}")
    print("перевірка: " + (f"{problems} зауважень вище — виправ раскадровку" if problems else "текст у межах кадру"))


def mix(clip: Path, total_s: float, cues: list, music: str | None) -> Path:
    work = clip / "work"
    levels = {"impact": .55, "whoosh": .32, "swish": .38, "glitch": .32, "key": .22, "riser": .30,
              "ping": .40, "pop": .38, "marker": .42, "error": .30}
    inputs = ["-i", str(work / "vo.wav")]
    chains = ["[0:a]aformat=channel_layouts=stereo,volume=1.0,asplit=2[vox][key]"]
    mixes = ["[vox]"]
    idx = 1
    bed = SFX / music if music else None
    if bed and bed.exists():
        inputs += ["-stream_loop", "-1", "-i", str(bed)]
        chains.append(f"[{idx}:a]aformat=channel_layouts=stereo,volume=0.30,atrim=0:{total_s:.3f},afade=t=in:d=0.3,"
                      f"afade=t=out:st={max(0, total_s - 1.8):.3f}:d=1.8[bedraw];"
                      "[bedraw][key]sidechaincompress=threshold=0.02:ratio=5:attack=10:release=300[bed]")
        mixes.append("[bed]")
        idx += 1
    else:
        chains[0] = "[0:a]aformat=channel_layouts=stereo,volume=1.0[vox]"
    seen, kept = {}, []
    for name, ms, gain in sorted(cues, key=lambda c: c[1]):   # той самий звук у межах 80 мс — один
        if (SFX / f"{name}.mp3").exists() and ms - seen.get(name, -999) >= 80:
            kept.append((name, ms, gain))
            seen[name] = ms
    for name in sorted({c[0] for c in kept}):
        times = [(ms, g) for n, ms, g in kept if n == name]
        inputs += ["-i", str(SFX / f"{name}.mp3")]
        outs = "".join(f"[{name}{k}]" for k in range(len(times)))
        chains.append(f"[{idx}:a]aformat=channel_layouts=stereo,afade=t=out:st=0.9:d=0.3,asplit={len(times)}{outs}")
        for k, (ms, g) in enumerate(times):
            d = max(0, ms)
            chains.append(f"[{name}{k}]volume={levels.get(name, .35) * g:.3f},adelay={d}|{d}[{name}d{k}]")
            mixes.append(f"[{name}d{k}]")
        idx += 1
    chains.append(f"{''.join(mixes)}amix=inputs={len(mixes)}:normalize=0:duration=longest,apad,atrim=0:{total_s:.3f},"
                  "loudnorm=I=-14:TP=-1.5:LRA=11[mix]")
    dest = work / "mix.wav"
    sh(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", ";".join(chains), "-map", "[mix]", "-ar", 48000, dest])
    print(f"  звук: голос + {len(kept)} ефектів + музика {bed.name if bed and bed.exists() else '—'}")
    return dest


def cmd_render(clip: Path, a) -> None:
    need_ffmpeg()
    need_playwright()
    from playwright.sync_api import sync_playwright
    sb, words, cuts = validate(clip)
    page_uri, init, total_ms = page_setup(clip, sb, words, cuts)
    total_f = round(total_ms / 1000 * FPS)
    folder = clip / "work" / "frames"
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    with sync_playwright() as p:   # спершу одна сторінка тут: помилки браузера/шрифтів/шаблону — одразу, до пулу
        b, pg = open_page(p, page_uri, init)
        cues = pg.evaluate("window.__cues")
        b.close()
    workers = max(1, a.workers)
    t0 = time.time()
    print(f"кадри: {total_f} шт., {workers} паралельно…")
    todo = list(range(total_f))
    chunks = [todo[k::workers] for k in range(workers)]
    with mp.get_context("spawn").Pool(workers) as pool:
        try:
            done = sum(pool.map(_worker, [(page_uri, init, c, str(folder)) for c in chunks if c]))
        except RuntimeError as e:
            die(str(e))
    print(f"  кадрів: {done} з {total_f} за {time.time() - t0:.0f} с")
    total_s = total_f / FPS
    audio = mix(clip, total_s, cues, sb.get("music", "motion-bed.mp3"))
    name = re.sub(r"[^\w.-]+", "-", sb.get("name") or clip.resolve().name).strip("-") or "news"
    out = clip / "out"
    out.mkdir(exist_ok=True)
    dest = out / f"{name}-reels.mp4"
    sh(["ffmpeg", "-y", "-v", "error", "-framerate", FPS, "-i", folder / "%05d.png", "-i", audio,
        "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "medium", "-crf", 18, "-pix_fmt", "yuv420p",
        "-r", FPS, "-c:a", "aac", "-b:a", "128k", "-ar", 48000, "-t", f"{total_s:.3f}", "-movflags", "+faststart",
        "-use_editlist", 0, dest])   # вимоги Reels (Meta): moov на початку, без edit list, AAC 48 кГц 128 кбіт/с
    if not a.keep_frames:
        shutil.rmtree(folder)
    print(f"готово: {dest} ({duration(dest):.1f} с, рендер {time.time() - t0:.0f} с)")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["prepare", "words", "check", "frames", "render"])
    ap.add_argument("clip", help="тека ролика (у ній озвучка або script.txt)")
    ap.add_argument("--whisper", help="шлях до whisper-cli (або змінна WHISPER_CLI)")
    ap.add_argument("--model", help="шлях до моделі ggml-*.bin (або змінна WHISPER_MODEL)")
    ap.add_argument("--lang", default="uk", help="мова озвучки (uk, en, de…)")
    ap.add_argument("--threads", type=int, default=max(1, min(8, os.cpu_count() or 4)))
    ap.add_argument("--threshold", type=float, default=40, help="тиша: RMS нижче цього (int16); шумний запис — 150–300")
    ap.add_argument("--min-silence", type=float, default=0.12, help="яку паузу стискати, с")
    ap.add_argument("--leave", type=float, default=0.07, help="скільки паузи лишити, с")
    ap.add_argument("--no-tighten", action="store_true", help="не стискати тишу")
    ap.add_argument("--silent", action="store_true", help="prepare: ролик без озвучки (слова з script.txt, лише музика)")
    ap.add_argument("--wps", type=float, default=2.6, help="без озвучки: темп, слів за секунду")
    ap.add_argument("--force", action="store_true", help="повторити розпізнавання, навіть якщо є кеш")
    ap.add_argument("--at", help="frames: моменти в мс через кому")
    ap.add_argument("--workers", type=int, default=max(1, min(4, (os.cpu_count() or 2) // 2)))
    ap.add_argument("--keep-frames", action="store_true", help="render: не видаляти work/frames")
    a = ap.parse_args()
    clip = Path(a.clip).expanduser().resolve()
    if not clip.is_dir():
        die(f"немає теки {clip}")
    if a.command == "prepare":
        cmd_prepare(clip, a)
    elif a.command == "words":
        if not (clip / "words.json").exists():
            die(f"спершу python news.py prepare {clip}")
        print_words(rj(clip / "words.json"))
    elif a.command == "check":
        validate(clip)
    elif a.command == "frames":
        cmd_frames(clip, a)
    else:
        cmd_render(clip, a)


if __name__ == "__main__":
    main()
