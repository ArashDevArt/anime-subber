#!/usr/bin/env python3
"""رابط وب ساده برای anime-subber — فقط لوکال (127.0.0.1:8000).

اجرا:
    .venv/bin/python web.py
بعد مرورگر رو باز کن: http://127.0.0.1:8000

فقط کتابخانه استاندارد پایتون — هیچ نصب اضافه‌ای نمی‌خواد.
وب فقط یه پوسته‌ست؛ کار اصلی رو همون anime.py انجام می‌ده.
"""
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "downloads"
PORT = 8000

state = {"running": False, "log": [], "done": False, "error": None}
state_lock = threading.Lock()
current_proc = {"proc": None}

HTML = """<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>anime-subber — دانلود انیمه + زیرنویس فارسی</title>
<style>
body{font-family:Tahoma,sans-serif;background:#16181d;color:#eee;max-width:720px;margin:40px auto;padding:0 16px}
h1{font-size:22px} h2{font-size:17px;margin-top:28px}
input,select,button{font-family:inherit;font-size:16px;padding:10px;border-radius:8px;border:1px solid #444;background:#222;color:#eee}
input{width:100%;box-sizing:border-box;margin-bottom:10px}
.row{display:flex;gap:10px}
.row input,.row select{flex:1}
button{background:#7c3aed;border:none;cursor:pointer;padding:10px 22px}
button:disabled{opacity:.45;cursor:default}
#stop{background:#555}
pre{background:#000;color:#7CFC98;padding:12px;border-radius:8px;white-space:pre-wrap;word-break:break-word;max-height:320px;overflow:auto;direction:ltr;text-align:left;unicode-bidi:plaintext}
ul{padding-right:20px}
a{color:#a78bfa}
small{color:#999}
</style></head>
<body>
<h1>دانلود انیمه + زیرنویس فارسی</h1>
<p><small>نام انیمه رو بنویس، قسمت و کیفیت رو انتخاب کن، دکمه رو بزن. فایل نهایی با زیرنویس فارسی و فونت آراد ساخته می‌شه.</small></p>
<form id="f">
<input id="title" placeholder="نام انیمه — مثلاً Death Note" required>
<div class="row">
<input id="episode" type="number" min="1" placeholder="قسمت — مثلاً 1" required>
<select id="quality"><option>480p</option><option selected>720p</option><option>1080p</option></select>
</div>
<button id="start">شروع دانلود</button>
<button id="stop" type="button" disabled>توقف</button>
</form>
<h2>وضعیت</h2>
<pre id="log">هنوز کاری شروع نشده.</pre>
<h2>فایل‌های آماده</h2>
<ul id="files"><li>هنوز فایلی نیست.</li></ul>
<script>
async function refresh(){
  const r=await fetch('/api/status'); const s=await r.json();
  document.getElementById('log').textContent=s.log.join('\\n')||'هنوز کاری شروع نشده.';
  document.getElementById('log').scrollTop=1e9;
  document.getElementById('files').innerHTML=s.files.length
    ? s.files.map(f=>'<li><a href="/download?f='+encodeURIComponent(f.rel)+'">'+f.name+'</a> ('+f.size_mb+' مگ)</li>').join('')
    : '<li>هنوز فایلی نیست.</li>';
  document.getElementById('start').disabled=s.running;
  document.getElementById('stop').disabled=!s.running;
}
document.getElementById('f').addEventListener('submit',async e=>{
  e.preventDefault();
  const body={title:document.getElementById('title').value.trim(),
    episode:parseInt(document.getElementById('episode').value),
    quality:document.getElementById('quality').value};
  const r=await fetch('/api/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if(!r.ok){alert((await r.json()).error||'خطا');return;}
  refresh();
});
document.getElementById('stop').addEventListener('click',async()=>{
  await fetch('/api/stop',{method:'POST'}); refresh();
});
setInterval(refresh,2000); refresh();
</script>
</body></html>
"""


def list_outputs():
    if not OUT_DIR.exists():
        return []
    out = []
    for p in sorted(OUT_DIR.rglob("*")):
        if p.is_file() and (p.name.endswith(" [FA].mkv")
                            or p.name.endswith(" [FA].mp4")):
            out.append({"name": p.name,
                        "rel": str(p.relative_to(OUT_DIR)),
                        "size_mb": round(p.stat().st_size / 1_000_000, 1)})
    return out


def run_job(title, episode, quality):
    with state_lock:
        state.update(running=True, log=[], done=False, error=None)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(ROOT / "anime.py"), title,
           "--auto", "--out", str(OUT_DIR)]
    if episode:
        cmd += ["-e", str(episode)]
    if quality:
        cmd += ["-q", quality]
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", cwd=str(ROOT))
    current_proc["proc"] = proc
    for line in proc.stdout:
        with state_lock:
            state["log"].append(line.rstrip("\n"))
    proc.wait()
    current_proc["proc"] = None
    with state_lock:
        state["running"] = False
        state["done"] = True
        if proc.returncode != 0:
            state["error"] = ("برنامه با خطا تموم شد — آخر لاگ رو بخون.")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            self._send(200, HTML, "text/html")
        elif u.path == "/api/status":
            with state_lock:
                snap = {"running": state["running"], "done": state["done"],
                        "error": state["error"], "log": list(state["log"])}
            snap["files"] = list_outputs()
            self._send(200, json.dumps(snap, ensure_ascii=False))
        elif u.path == "/download":
            rel = unquote(parse_qs(u.query).get("f", [""])[0])
            target = (OUT_DIR / rel).resolve()
            if not rel or OUT_DIR.resolve() not in target.parents:
                self._send(403, json.dumps({"error": "مسیر درست نیست."}))
                return
            if not target.is_file():
                self._send(404, json.dumps({"error": "فایل پیدا نشد."}))
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(target.stat().st_size))
            self.send_header("Content-Disposition",
                             f'attachment; filename="{target.name}"')
            self.end_headers()
            with target.open("rb") as fh:
                while True:
                    chunk = fh.read(1024 * 256)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        else:
            self._send(404, json.dumps({"error": "پیدا نشد."}))

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/api/stop":
            proc = current_proc["proc"]
            if proc and proc.poll() is None:
                proc.terminate()
            self._send(200, json.dumps({"ok": True}))
            return
        if u.path != "/api/start":
            self._send(404, json.dumps({"error": "پیدا نشد."}))
            return
        with state_lock:
            if state["running"]:
                self._send(409, json.dumps(
                    {"error": "یه کار در حال انجامه — اول صبر کن تموم بشه."}))
                return
        try:
            body = json.loads(self.rfile.read(
                int(self.headers.get("Content-Length", 0)) or 0))
        except Exception:
            self._send(400, json.dumps({"error": "درخواست درست نیست."}))
            return
        title = str(body.get("title", "")).strip()
        episode = body.get("episode")
        quality = body.get("quality") or "720p"
        if not title:
            self._send(400, json.dumps({"error": "نام انیمه رو بنویس."}))
            return
        try:
            episode = int(episode) if episode else None
        except (TypeError, ValueError):
            episode = None
        if quality not in ("480p", "720p", "1080p"):
            quality = "720p"
        threading.Thread(target=run_job, args=(title, episode, quality),
                         daemon=True).start()
        self._send(200, json.dumps({"ok": True}))


def main():
    print(f"anime-subber web: http://127.0.0.1:{PORT}")
    print("برای توقف: Ctrl+C")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
