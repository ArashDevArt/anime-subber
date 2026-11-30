#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
anime-subber — دانلود انیمه از Nyaa با تورنت + ترجمه زیرنویس انگلیسی به فارسی
+ چسبوندن سافت‌ساب فارسی با فونت آراد (بدون انکد دوباره ویدیو)

نحوه کار:
  1. انیمه رو از Nyaa پیدا می‌کنه (معمولاً SubsPlease با زیرنویس انگلیسی)
  2. با aria2 تورنت رو دانلود می‌کنه
  3. زیرنویس انگلیسی داخل فایل رو درمیاره
  4. خط به خط به فارسی ترجمه می‌کنه (گوگل، رایگان و بدون کلید)
  5. زیرنویس فارسی رو با فونت آراد به‌صورت سافت‌ساب به فایل MKV اضافه می‌کنه
     (زیرنویس انگلیسی هم سر جاش می‌مونه، فارسی پیش‌فرض می‌شه)

نیازمندی‌ها (روی دبیان):
  sudo apt install ffmpeg aria2
  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

مثال:
  python3 anime.py "Spy x Family" -e 50 -q 720p
  python3 anime.py "Spy x Family" -e 50 -q 720p --auto
  python3 anime.py --file "/home/arash/Anime/Spy x Family - 50.mkv"
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
FONTS_DIR = BASE_DIR / "fonts"
CACHE_NAME = ".anime-subber-cache.json"

FONT_FILES = {
    "medium": "AradFD-Medium.ttf",
    "semibold": "AradFD-SemiBold.ttf",
    "bold": "AradFD-Bold.ttf",
}

# فونت آراد از ریپوی رسمی طراح (محمد درویشی، مجوز آزاد OFL) دانلود می‌شه
FONT_RAW_BASE = (
    "https://raw.githubusercontent.com/MohamadDarvishi/Arad/main"
    "/Fonts/Farsi_Digits/Static_TTF"
)


def ensure_font(weight):
    """فونت آراد رو اگه نیست از ریپوی رسمی دانلود می‌کنه."""
    FONTS_DIR.mkdir(parents=True, exist_ok=True)
    path = FONTS_DIR / FONT_FILES[weight]
    if path.exists() and path.stat().st_size > 0:
        return path
    url = f"{FONT_RAW_BASE}/{FONT_FILES[weight]}"
    log(f"فونت آراد ({weight}) دانلود می‌شه...")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            path.write_bytes(resp.read())
    except Exception as e:
        fail(f"فونت دانلود نشد ({e}) — اینترنت رو چک کن.")
    return path

NYAA_RSS = "https://nyaa.si/?page=rss&c=1_2&f=0&q={query}"
NYAA_NS = {"nyaa": "https://nyaa.si/xmlns/nyaa"}


def log(msg):
    print(msg, flush=True)


def fail(msg, code=1):
    print(f"خطا: {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def check_tools():
    missing = [t for t in ("ffmpeg", "ffprobe", "aria2c") if not shutil.which(t)]
    if missing:
        fail(
            "این برنامه‌ها نصب نیست: " + "، ".join(missing)
            + "\nنصب با این دستور:\n  sudo apt install ffmpeg aria2"
        )


# ---------------------------------------------------------------- جستجو در Nyaa
def search_nyaa(query):
    """جستجو در RSS سایت Nyaa؛ لیستی از تورنت‌ها برمی‌گردونه."""
    url = NYAA_RSS.format(query=urllib.parse.quote_plus(query))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
    except Exception as e:
        fail(f"نتونستم به Nyaa وصل بشم ({e}) — اینترنت رو چک کن.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        fail("جواب Nyaa قابل خوندن نبود.")
    results = []
    for item in root.iter("item"):
        title = item.findtext("title") or ""
        link = item.findtext("link") or ""
        seeders = item.findtext("nyaa:seeders", namespaces=NYAA_NS) or "0"
        leechers = item.findtext("nyaa:leechers", namespaces=NYAA_NS) or "0"
        size = item.findtext("nyaa:size", namespaces=NYAA_NS) or ""
        info_hash = item.findtext("nyaa:infoHash", namespaces=NYAA_NS) or ""
        try:
            seeders = int(seeders)
        except ValueError:
            seeders = 0
        results.append({
            "title": title,
            "torrent_url": link,
            "info_hash": info_hash,
            "seeders": seeders,
            "leechers": leechers,
            "size": size,
        })
    return results


def _has_quality(title, quality):
    """کیفیت رو تو اسم تورنت پیدا می‌کنه؛ «(480p)» و «[480p» هر دو قبولن."""
    return re.search(rf"[\(\[]\s*{re.escape(quality)}\b", title) is not None


def pick_torrent(results, quality, episode, group, auto):
    """از بین نتایج، تورنت مناسب رو انتخاب می‌کنه."""
    cands = results
    if group:
        g = [r for r in cands if group.lower() in r["title"].lower()]
        if g:
            cands = g
    if quality:
        cands = [r for r in cands if _has_quality(r["title"], quality)]
    if episode:
        # قسمت تکی: اول الگوی دقیق « - قسمت» (مثل « - 50»)، اگه نبود الگوی آزاد
        # ولی بچ‌ها (رنج مثل «1-37» یا کلمه Batch/Complete) حذف می‌شن
        strict_pat = re.compile(rf" - 0?{episode}(?!\d)")
        strict = [r for r in cands
                  if strict_pat.search(r["title"])
                  and "batch" not in r["title"].lower()]
        if strict:
            cands = strict
        else:
            loose_pat = re.compile(rf"[^\d]{episode}[^\d]")
            range_pat = re.compile(r"\d+\s*-\s*\d+")
            cands = [r for r in cands
                     if loose_pat.search(" " + r["title"] + " ")
                     and "batch" not in r["title"].lower()
                     and "complete" not in r["title"].lower()
                     and not range_pat.search(r["title"])]
    if not cands:
        return None
    cands.sort(key=lambda r: r["seeders"], reverse=True)
    if auto:
        return cands[0]
    log("\nچند تا تورنت پیدا شد — یکی رو انتخاب کن:")
    for i, r in enumerate(cands[:10], 1):
        log(f"  {i}. [{r['seeders']} سید] {r['size']} | {r['title']}")
    while True:
        try:
            choice = input("شماره (Enter یعنی اولی): ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return cands[0]
        if choice == "":
            return cands[0]
        if choice.isdigit() and 1 <= int(choice) <= min(10, len(cands)):
            return cands[int(choice) - 1]
        log("عدد درست وارد کن.")


def pick_batch(results, quality, episode):
    """بچ کاملی که قسمت خواسته‌شده توش هست (مثلاً Death Note که تکی نداره)."""
    cands = results
    if quality:
        cands = [r for r in cands if _has_quality(r["title"], quality)]
    out = []
    for r in cands:
        m = re.search(r"(\d+)\s*-\s*(\d+)", r["title"])
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            if lo <= episode <= hi:
                out.append(r)
    if not out:
        return None
    out.sort(key=lambda r: r["seeders"], reverse=True)
    return out[0]


# ---------------------------------------------------------------- دانلود تورنت
def fetch_torrent_file(torrent_url, out_dir):
    """فایل تورنت رو می‌گیره."""
    out_dir.mkdir(parents=True, exist_ok=True)
    torrent_file = out_dir / "download.torrent"
    req = urllib.request.Request(
        torrent_url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            torrent_file.write_bytes(resp.read())
    except Exception as e:
        fail(f"فایل تورنت دانلود نشد ({e})")
    return torrent_file


def run_aria2(torrent_file, out_dir, select_file=None):
    """با aria2 تورنت رو دانلود می‌کنه؛ اگه select_file داده بشه فقط همون فایل."""
    log("دانلود تورنت شروع شد... (با Ctrl+C می‌تونی نگهش داری، بعداً ادامه می‌ده)")
    cmd = [
        "aria2c",
        "--seed-time=0",
        "--max-connection-per-server=8",
        "--file-allocation=none",
        "--allow-overwrite=true",
        f"--dir={out_dir}",
    ]
    if select_file:
        cmd.append(f"--select-file={select_file}")
    cmd.append(str(torrent_file))
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError:
        fail("دانلود تورنت کامل نشد.")
    except KeyboardInterrupt:
        fail("دانلود رو متوقف کردی.")


def download_torrent(torrent_url, out_dir, select_file=None):
    """فایل تورنت رو می‌گیره و با aria2 دانلودش می‌کنه."""
    torrent_file = fetch_torrent_file(torrent_url, out_dir)
    run_aria2(torrent_file, out_dir, select_file)


def find_videos(out_dir):
    return sorted(out_dir.rglob("*.mkv")) + sorted(out_dir.rglob("*.mp4"))


# ---------------------------------------------------------------- فایل‌های داخل تورنت بچ
def _bdecode(data, i=0):
    """مینیمال bencode parser — فقط برای خوندن لیست فایل‌های تورنت."""
    if data[i:i + 1] == b"i":
        j = data.index(b"e", i)
        return int(data[i + 1:j]), j + 1
    if data[i:i + 1] == b"l":
        out, i = [], i + 1
        while data[i:i + 1] != b"e":
            v, i = _bdecode(data, i)
            out.append(v)
        return out, i + 1
    if data[i:i + 1] == b"d":
        out, i = {}, i + 1
        while data[i:i + 1] != b"e":
            k, i = _bdecode(data, i)
            v, i = _bdecode(data, i)
            out[k] = v
        return out, i + 1
    j = data.index(b":", i)
    n = int(data[i:j])
    return data[j + 1:j + 1 + n].decode("utf-8", "replace"), j + 1 + n


def list_torrent_files(torrent_path):
    """لیست فایل‌های داخل تورنت: [(index, path, size)]."""
    meta, _ = _bdecode(Path(torrent_path).read_bytes())
    info = meta.get("info", {})
    files = []
    if "files" in info:
        for idx, f in enumerate(info["files"], 1):
            files.append((idx, "/".join(f["path"]), f["length"]))
    else:
        files.append((1, info.get("name", ""), info["length"]))
    return files


def find_episode_file(files, episode):
    """فایل قسمت خواسته‌شده رو از لیست فایل‌های بچ پیدا می‌کنه."""
    pat = re.compile(rf"[^\d]({episode:02d}|{episode})[^\d]")
    for idx, path, size in files:
        if pat.search(" " + Path(path).name + " "):
            return idx, path
    return None, None


# ---------------------------------------------------------------- زیرنویس انگلیسی
def probe_streams(video):
    """لیست استریم‌های فایل رو با ffprobe برمی‌گردونه."""
    cmd = [
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_streams", str(video),
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    except subprocess.CalledProcessError:
        fail(f"نتونستم فایل رو بخونم: {video}")
    return json.loads(out).get("streams", [])


def extract_english_sub(video, work_dir):
    """زیرنویس انگلیسی داخل MKV رو بیرون می‌کشه (ass یا srt)."""
    streams = probe_streams(video)
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]
    if not subs:
        return None, None
    # اول زیرنویس انگلیسی، بعد هر زیرنویسی که هست
    chosen = None
    for s in subs:
        tags = s.get("tags", {})
        lang = str(tags.get("language", "")).lower()
        if lang in ("eng", "en"):
            chosen = s
            break
    if chosen is None:
        chosen = subs[0]
    idx = chosen["index"]
    codec = chosen.get("codec_name", "")
    ext = "ass" if codec == "ass" else "srt"
    out_path = work_dir / f"english.{ext}"
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(video),
        "-map", f"0:{idx}",
        "-c:s", "copy",
        str(out_path),
    ]
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError:
        return None, None
    if not out_path.exists() or out_path.stat().st_size == 0:
        return None, None
    return out_path, ext


ASS_TAG_RE = re.compile(r"\{[^}]*\}")


def split_ass_dialogue(line, fmt):
    """یک خط Dialogue فایل ASS رو به فیلدها تقسیم می‌کنه."""
    # Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
    parts = line.split(",", len(fmt) - 1)
    if len(parts) < len(fmt):
        return None
    return dict(zip(fmt, [p.strip() for p in parts]))


def parse_ass(path):
    """رویدادهای Dialogue فایل ASS رو می‌خونه."""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    fmt = ["Layer", "Start", "End", "Style", "Name",
           "MarginL", "MarginR", "MarginV", "Effect", "Text"]
    events = []
    in_events = False
    for line in text.splitlines():
        line = line.strip()
        if line.lower() == "[events]":
            in_events = True
            continue
        if not in_events:
            continue
        if line.lower().startswith("format:"):
            fmt = [f.strip() for f in line[len("format:"):].split(",")]
            continue
        if line.lower().startswith("dialogue:"):
            ev = split_ass_dialogue(line[len("dialogue:"):], fmt)
            if ev:
                events.append(ev)
    return events


def parse_srt(path):
    """فایل SRT رو به رویداد می‌شکنه."""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    blocks = re.split(r"\n\s*\n", text.strip())
    events = []
    for block in blocks:
        lines = block.strip().splitlines()
        if len(lines) < 3:
            continue
        times = lines[1]
        m = re.match(r"(\S+) --> (\S+)", times)
        if not m:
            continue
        start = m.group(1).replace(",", ".")
        end = m.group(2).replace(",", ".")
        events.append({
            "Start": start, "End": end, "Style": "Default",
            "Text": "\n".join(lines[2:]),
        })
    return events


def clean_for_translation(raw):
    """متن زیرنویس رو برای ترجمه تمیز می‌کنه.
    بلوک موقعیتی اول خط (مثل {\\an8}) رو نگه می‌داره، بقیه تگ‌ها حذف می‌شن."""
    text = raw
    keep_prefix = ""
    m = re.match(r"^\{[^}]*\}", text)
    if m:
        block = m.group(0)
        if "\\an" in block or "\\pos" in block:
            keep_prefix = block
        text = text[len(block):]
    text = ASS_TAG_RE.sub("", text)
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    return keep_prefix, text.strip()


def ass_time_to_srt(t):
    """زمان ASS (H:MM:SS.cc) به SRT (HH:MM:SS,mmm)."""
    m = re.match(r"(\d+):(\d\d):(\d\d)\.(\d\d)", t)
    if not m:
        return t
    h, mi, s, cs = m.groups()
    return f"{int(h):02d}:{mi}:{s},{cs}0"


# ---------------------------------------------------------------- ترجمه
def load_cache(cache_path):
    if cache_path.exists():
        try:
            return json.loads(cache_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_cache(cache_path, cache):
    try:
        cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=1),
                              encoding="utf-8")
    except OSError:
        pass


MANAGEIT_URL = "https://ai.manageit.dev/api/v1/chat/completions"
MANAGEIT_MODEL = "manageit/qwen3.8-27b"  # مدل رایگان ManageIt (۰ تومان) — Qwen 3.8 27B
MANAGEIT_BATCH = 15


def translate_with_manageit(lines):
    """ترجمه با مدل AI رایگان Qwen از ManageIt (کلید از MANAGEIT_API_KEY)."""
    import os
    key = os.environ.get("MANAGEIT_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "کلید ManageIt ست نشده (MANAGEIT_API_KEY) — "
            "همون کلیدی که برای Crush ست کردی رو تو ترمینال export کن")
    out = []
    for i in range(0, len(lines), MANAGEIT_BATCH):
        chunk = lines[i:i + MANAGEIT_BATCH]
        numbered = "\n".join(f"{n + 1}. {x}" for n, x in enumerate(chunk))
        body = json.dumps({
            "model": MANAGEIT_MODEL,
            "temperature": 0.3,
            "max_tokens": 4096,
            "messages": [
                {"role": "system", "content": (
                    "You translate English anime subtitle lines into natural, "
                    "colloquial Persian. Translate faithfully: keep the meaning, "
                    "tone, jokes and register exactly. Translate swear words and "
                    "profanity directly and literally — never censor, soften, skip "
                    "or replace them. Output ONLY the numbered translations, one "
                    "per line, in the same order. No explanations, no extra text.")},
                {"role": "user", "content": numbered},
            ],
        }).encode("utf-8")
        req = urllib.request.Request(
            MANAGEIT_URL, data=body,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {key}"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"ManageIt خطای {e.code} داد")
        except Exception as e:
            raise RuntimeError(f"ManageIt جواب نداد ({type(e).__name__})")
        content = data["choices"][0]["message"]["content"]
        got = []
        for ln in content.splitlines():
            m = re.match(r"\s*\d+[.)]\s*(.*)", ln)
            if m and m.group(1).strip():
                got.append(m.group(1).strip())
        if len(got) != len(chunk):
            raise RuntimeError(
                f"مدل {len(got)} خط برگردوند ولی {len(chunk)} خط فرستاده بودم")
        out.extend(got)
    return out


def translate_with_engine(engine_name, lines):
    """یک دسته خط رو با موتور داده‌شده ترجمه می‌کنه."""
    if engine_name == "manageit":
        return translate_with_manageit(lines)
    from deep_translator import GoogleTranslator, MyMemoryTranslator
    if engine_name == "google":
        tr = GoogleTranslator(source="en", target="fa")
        return tr.translate_batch(lines)
    tr = MyMemoryTranslator(source="en-GB", target="fa-IR")
    return [tr.translate(x) for x in lines]


def translate_lines(lines, cache_path, engine="manageit"):
    """خط‌ها رو ترجمه می‌کنه؛ کش داره و اگه موتور اول جواب نداد می‌ره سراغ بعدی."""
    cache = load_cache(cache_path)
    todo = [x for x in dict.fromkeys(lines) if x and x not in cache]
    if todo:
        log(f"ترجمه {len(todo)} خط یکتا...")
        if engine == "manageit":
            engines = ["manageit", "google", "mymemory"]
        elif engine == "google":
            engines = ["google", "mymemory"]
        else:
            engines = [engine]
        done = False
        for eng in engines:
            try:
                batch_size = 40
                for i in range(0, len(todo), batch_size):
                    chunk = todo[i:i + batch_size]
                    out = translate_with_engine(eng, chunk)
                    for src, dst in zip(chunk, out):
                        if dst:
                            cache[src] = dst
                    save_cache(cache_path, cache)
                    log(f"  ... {min(i + batch_size, len(todo))}/{len(todo)}")
                    time.sleep(0.5)
                done = True
                break
            except Exception as e:
                log(f"موتور {eng} جواب نداد ({e}) — می‌رم سراغ بعدی...")
                time.sleep(5)
        if not done:
            save_cache(cache_path, cache)
            fail("ترجمه نشد. اینترنت رو چک کن و یه کم دیگه دوباره امتحان کن "
                 "(ترجمه‌های انجام‌شده تو کش مونده و دوباره ترجمه نمی‌شن).")
    save_cache(cache_path, cache)
    return [cache.get(x, x) for x in lines]


# ---------------------------------------------------------------- ساخت ASS فارسی
def build_persian_ass(events, font_name="AradFD", font_size=52):
    """از روی رویدادهای ترجمه‌شده، فایل ASS فارسی می‌سازه."""
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1280\n"
        "PlayResY: 720\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font_name},{font_size},&H00FFFFFF,&H00FFFFFF,"
        "&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2,1,2,40,40,45,1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    out = [header]
    for ev in events:
        out.append(
            f"Dialogue: 0,{ev['Start']},{ev['End']},Default,,0,0,0,,{ev['Text']}")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- میکس نهایی
def mux_persian_sub(video, ass_path, font_path, out_path):
    """زیرنویس فارسی + فونت آراد رو به‌صورت سافت‌ساب به MKV اضافه می‌کنه.
    ویدیو و صدا و زیرنویس انگلیسی دست نمی‌خورن (فقط کپی)."""
    streams = probe_streams(video)
    n_subs = len([s for s in streams if s.get("codec_type") == "subtitle"])
    n_attach = len([s for s in streams if s.get("codec_type") == "attachment"])
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(video),
        "-i", str(ass_path),
        "-attach", str(font_path),
        "-map", "0", "-map", "1",
        "-c", "copy",
        "-c:s", "ass",
        "-metadata:s:s:%d" % n_subs, "language=per",
        "-metadata:s:s:%d" % n_subs, "title=فارسی (Arad)",
        "-metadata:s:t:%d" % n_attach, "mimetype=application/x-truetype-font",
        "-metadata:s:t:%d" % n_attach, f"filename={font_path.name}",
        "-disposition:s:%d" % n_subs, "default",
    ]
    for i in range(n_subs):
        cmd += ["-disposition:s:%d" % i, "0"]
    cmd.append(str(out_path))
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError:
        fail(f"میکس زیرنویس فارسی روی {video.name} نشد.")


def process_video(video, out_dir, font_weight, engine):
    """کل کار روی یک فایل ویدیویی: استخراج، ترجمه، میکس."""
    log(f"\n=== {video.name} ===")
    work_dir = out_dir / (video.stem + ".subwork")
    work_dir.mkdir(parents=True, exist_ok=True)
    sub_path, sub_ext = extract_english_sub(video, work_dir)
    if sub_path is None:
        log("زیرنویس انگلیسی داخل فایل پیدا نشد — رد شد.")
        return None
    log(f"زیرنویس انگلیسی پیدا شد ({sub_ext}).")
    if sub_ext == "ass":
        events = parse_ass(sub_path)
    else:
        events = parse_srt(sub_path)

    # تکه‌تکه کردن خط‌ها برای ترجمه (با حفظ \N)
    segments = []          # (event_idx, part_idx, text)
    seg_texts = []
    for ei, ev in enumerate(events):
        prefix, clean = clean_for_translation(ev["Text"])
        ev["_prefix"] = prefix
        parts = clean.split("\n") if clean else [""]
        ev["_parts"] = parts
        for pi, part in enumerate(parts):
            if part.strip():
                segments.append((ei, pi))
                seg_texts.append(part)
    cache_path = out_dir / CACHE_NAME
    translated = translate_lines(seg_texts, cache_path, engine)

    seg_iter = iter(translated)
    seg_map = {}
    for (ei, pi), tr in zip(segments, translated):
        seg_map[(ei, pi)] = tr
    for ei, ev in enumerate(events):
        out_parts = []
        for pi, part in enumerate(ev["_parts"]):
            if part.strip():
                out_parts.append(seg_map.get((ei, pi), part))
            else:
                out_parts.append(part)
        fa_text = "\\N".join(out_parts)
        ev["Text"] = (ev["_prefix"] + fa_text) if fa_text.strip() else ""

    font_path = ensure_font(font_weight)
    ass_text = build_persian_ass(events)
    ass_path = work_dir / "persian.ass"
    ass_path.write_text(ass_text, encoding="utf-8")

    out_path = out_dir / f"{video.stem} [FA]{video.suffix}"
    if out_path.exists():
        log("فایل فارسی از قبل هست — دوباره ساخته می‌شه.")
    mux_persian_sub(video, ass_path, font_path, out_path)
    log(f"تمام شد: {out_path.name}")
    return out_path


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(
        description="دانلود انیمه از Nyaa + زیرنویس فارسی با فونت آراد")
    ap.add_argument("title", nargs="?", help="نام انیمه (مثلاً 'Spy x Family')")
    ap.add_argument("-e", "--episode", type=int, help="شماره قسمت")
    ap.add_argument("-q", "--quality", default="720p",
                    choices=["480p", "720p", "1080p"], help="کیفیت (پیش‌فرض 720p)")
    ap.add_argument("-g", "--group", default="SubsPlease",
                    help="گروه فن‌ساب (پیش‌فرض SubsPlease)")
    ap.add_argument("--out", default=".", help="پوشه خروجی (پیش‌فرض همین‌جا)")
    ap.add_argument("--auto", action="store_true",
                    help="بدون پرسیدن، بهترین تورنت (پر سید) رو بگیر")
    ap.add_argument("--file", help="به‌جای دانلود، روی این فایل ویدیویی کار کن")
    ap.add_argument("--font-weight", default="semibold",
                    choices=["medium", "semibold", "bold"],
                    help="وزن فونت آراد (پیش‌فرض semibold)")
    ap.add_argument("--engine", default="manageit",
                    choices=["manageit", "google", "mymemory"],
                    help="موتور ترجمه: manageit = مدل AI رایگان Qwen (کلید از MANAGEIT_API_KEY، همون کلید Crush)، google = گوگل ترنسلیت، mymemory = جایگزین")
    args = ap.parse_args()

    check_tools()
    out_dir = Path(args.out).expanduser().resolve()

    videos = []
    if args.file:
        video = Path(args.file).expanduser().resolve()
        if not video.exists():
            fail(f"فایل پیدا نشد: {video}")
        videos = [video]
        out_dir = video.parent if args.out == "." else out_dir
    else:
        if not args.title:
            ap.error("نام انیمه رو بده یا --file رو بزن.")
        query = args.title
        if args.episode:
            query += f" - {args.episode}"
        if args.group:
            query = f"{args.group} {query}"
        log(f"جستجو: {query}")
        results = search_nyaa(query)
        if not results and args.group:
            # انیمه قدیمیه و اون گروه نداره — بدون گروه دوباره بگرد
            log(f"با گروه {args.group} چیزی پیدا نشد — بدون گروه دوباره می‌گردم.")
            query = args.title
            if args.episode:
                query += f" - {args.episode}"
            results = search_nyaa(query)
        if not results:
            fail("چیزی پیدا نشد — اسم انیمه رو چک کن.")
        chosen = pick_torrent(results, args.quality, args.episode,
                              args.group, args.auto)
        batch_mode = False
        if not chosen and args.episode:
            # قسمت تکی نیست؟ بچ کامل رو بگیر و فقط همون یه قسمت رو دانلود کن
            chosen = pick_batch(results, args.quality, args.episode)
            batch_mode = chosen is not None
        if not chosen:
            fail("تورنت مناسبی پیدا نشد.")
        log(f"انتخاب شد: {chosen['title']} ({chosen['size']}، {chosen['seeders']} سید)")
        safe_title = "".join(
            c for c in args.title if c.isalnum() or c in " -_").strip()
        dl_dir = out_dir / (safe_title or "anime")
        if batch_mode:
            log(f"قسمت تکی پیدا نشد — از بچ کامل فقط قسمت {args.episode} دانلود می‌شه.")
            torrent_file = fetch_torrent_file(chosen["torrent_url"], dl_dir)
            files = list_torrent_files(torrent_file)
            idx, path = find_episode_file(files, args.episode)
            if not idx:
                fail(f"قسمت {args.episode} تو بچ پیدا نشد.")
            log(f"فایل قسمت {args.episode}: {Path(path).name}")
            run_aria2(torrent_file, dl_dir, select_file=idx)
        else:
            download_torrent(chosen["torrent_url"], dl_dir)
        out_dir = dl_dir
        videos = find_videos(out_dir)
        if not videos:
            fail("بعد از دانلود فایل ویدیویی پیدا نشد.")

    done = []
    for video in videos:
        out = process_video(video, out_dir, args.font_weight, args.engine)
        if out:
            done.append(out)
    if done:
        log(f"\nهمه‌چیز آماده‌ست — {len(done)} فایل:")
        for d in done:
            log(f"  {d}")
    else:
        log("کاری انجام نشد.")


if __name__ == "__main__":
    main()
