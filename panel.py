#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
لوحة تيرمكس (v0.4) - أقسام + أداة التحميل + منتقي المجلدات
تشغيل:  python panel.py                 (أزرار محددة فقط)
        python panel.py --allow-shell   (يفعّل خانة الأمر الحر)
بايثون فقط، بدون أي مكتبة إضافية.
"""
import json, os, re, secrets, shlex, shutil, signal, subprocess, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HOST, PORT = "127.0.0.1", 8765
TOKEN = secrets.token_urlsafe(18)
ALLOW_SHELL = "--allow-shell" in sys.argv
HOME = os.path.expanduser("~")
SCRIPTS = os.path.join(HOME, "panel-scripts")
SCRAPED = os.path.join(HOME, "panel-scraped")
for _d in (SCRIPTS, SCRAPED): os.makedirs(_d, exist_ok=True)
DIRS = {"scripts": (SCRIPTS, (".py", ".sh")), "scraped": (SCRAPED, (".txt", ".json", ".csv"))}
JOBS, LOCK = {}, threading.Lock()

RE_TARGET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-:/]{0,99}$")   # لا يبدأ بـ - ولا رموز shell
RE_PKG = re.compile(r"^[a-z0-9][a-z0-9+.\-]{0,60}$")

def target(p):
    v = str(p.get("target", "")).strip()
    if not RE_TARGET.match(v):
        raise ValueError("اكتب هدفاً صالحاً في الأعلى (مثل 192.168.1.1)")
    return v

def files(kind):
    d, ext = DIRS[kind]
    return sorted((f for f in os.listdir(d) if f.endswith(ext)), key=lambda f: -os.path.getmtime(os.path.join(d, f)))

def file_path(p, kind="scripts"):
    f = str(p.get("file", ""))
    if kind not in DIRS or f not in files(kind):
        raise ValueError("الملف غير موجود")
    return os.path.join(DIRS[kind][0], f)

script_path = file_path
RE_URL = re.compile(r"^https?://[^\s'\"<>]{1,1000}$")

def scrape_cmd(p):
    url = str(p.get("url", "")).strip()
    if not url.startswith(("http://", "https://")): url = "https://" + url
    if not RE_URL.match(url): raise ValueError("رابط غير صالح")
    mode = p.get("mode", "page") if p.get("mode") in ("page", "site") else "page"
    what = p.get("what", "all") if p.get("what") in ("all", "text", "links", "images", "emails", "tables", "headings") else "all"
    try: pages = max(1, int(p.get("pages") or 30))
    except ValueError: raise ValueError("عدد الصفحات يجب أن يكون رقماً")
    find = str(p.get("find", ""))[:200]
    return [sys.executable, "-u", os.path.abspath(__file__), "--scrape", url, mode, what, str(pages), find]

sh = lambda c: ["bash", "-c", c]

# =================== ذاكرة الهاتف (خارج مجلدات تيرمكس) ===================
def shared_root():
    for c in (os.path.join(HOME, "storage", "shared"), "/storage/emulated/0", "/sdcard"):
        try:
            if os.path.isdir(c) and os.access(c, os.R_OK) and os.listdir(c) is not None:
                return os.path.realpath(c)
        except OSError: pass
    return None

def safe_dir(path):
    root = shared_root()
    if not root: raise ValueError("لا يوجد وصول لذاكرة الهاتف. اضغط «السماح بالوصول للذاكرة» في قسم الجهاز.")
    path = str(path or "")
    rp = os.path.realpath(os.path.join(root, path) if not os.path.isabs(path) else path)
    if not (rp == root or rp.startswith(root + os.sep)): raise ValueError("المسار خارج ذاكرة الهاتف")
    if not os.path.isdir(rp): raise ValueError("المجلد غير موجود")
    return rp

def rel(p):
    root = shared_root() or ""
    r = os.path.relpath(p, root) if root else p
    return "الذاكرة" if r == "." else "الذاكرة/" + r

RE_DIRNAME = re.compile(r"^[^/\\\x00]{1,80}$")

class Missing(ValueError):
    def __init__(s, tool, msg): super().__init__(msg); s.tool = tool

# =================== أداة التحميل yt-dlp ===================
QUAL = {"best": None, "1080": 1080, "720": 720, "480": 480, "360": 360}
def ytdlp_cmd(p):
    url = str(p.get("url", "")).strip()
    if url and not url.startswith(("http://", "https://")): url = "https://" + url
    if not RE_URL.match(url): raise ValueError("ضع رابط الفيديو أولاً")
    mode = p.get("mode")
    ff = shutil.which("ffmpeg") is not None
    base = ["yt-dlp", "--newline", "--yes-playlist" if p.get("pl") else "--no-playlist"]
    if mode in ("info", "formats"):
        extra = ["-F"] if mode == "formats" else ["--no-warnings",
                 "--print", "العنوان: %(title)s", "--print", "القناة: %(uploader)s",
                 "--print", "المدة: %(duration_string)s", "--print", "المشاهدات: %(view_count)s",
                 "--print", "تاريخ النشر: %(upload_date)s", "--print", "الرابط: %(webpage_url)s"]
        return base + extra + ["--", url]
    dest = safe_dir(p.get("dest"))
    out = ["-P", dest, "-o", "%(title).150B [%(id)s].%(ext)s"]
    embed = ["--embed-metadata", "--embed-thumbnail"] if (p.get("embed") and ff) else []
    if mode == "video":
        h = QUAL.get(str(p.get("q", "best")), None)
        if ff:
            fmt = "bv*+ba/b" if h is None else f"bv*[height<={h}]+ba/b[height<={h}]"
            extra = ["-f", fmt, "--merge-output-format", "mp4"] + embed
        else:
            fmt = "b" if h is None else f"b[height<={h}]/b"
            extra = ["-f", fmt]
    elif mode == "mp3":
        if not ff: raise Missing("ffmpeg", "تحويل الصوت إلى MP3 يحتاج ffmpeg")
        extra = ["-x", "--audio-format", "mp3", "--audio-quality", "0"] + embed
    elif mode == "subs":
        extra = ["--skip-download", "--write-subs", "--write-auto-subs", "--sub-langs", "ar,en"] + (["--convert-subs", "srt"] if ff else [])
    elif mode == "thumb":
        extra = ["--skip-download", "--write-thumbnail"] + (["--convert-thumbnails", "jpg"] if ff else [])
    else:
        raise ValueError("نوع تحميل غير معروف")
    return base + out + extra + ["--", url]

# كل زر: (القسم، العنوان، الشرح، الأداة المطلوبة، دالة بناء الأمر)
ACTIONS = {
 "info":    ("device", "معلومات الجهاز", "النظام والمساحة والذاكرة", None,
             lambda p: sh("uname -sr; echo; df -h $HOME | tail -1; free -h 2>/dev/null | head -2")),
 "myip":    ("device", "عنواني", "عنوان IP لهاتفك في الشبكة", None,
             lambda p: sh("ifconfig 2>/dev/null | grep 'inet ' | grep -v 127.0.0.1 || ip -brief addr 2>/dev/null || echo 'ثبّت net-tools'")),
 "update":  ("device", "تحديث الحزم", "pkg update + upgrade بموافقة تلقائية", None,
             lambda p: sh("pkg update -y && yes | pkg upgrade -y")),
 "storage": ("device", "السماح بالوصول للذاكرة", "مرة واحدة: ليحفظ التحميل في مجلدات الهاتف", None,
             lambda p: ["termux-setup-storage"]),
 "ping":    ("net", "Ping", "هل الهدف متصل؟ (4 حزم)", "ping",
             lambda p: ["ping", "-c", "4", target(p)]),
 "fast":    ("net", "فحص سريع", "أشهر 100 منفذ مفتوح", "nmap",
             lambda p: ["nmap", "-sT", "-T4", "-F", target(p)]),
 "hosts":   ("net", "أجهزة الشبكة", "اكتب نطاقاً مثل 192.168.1.0/24", "nmap",
             lambda p: ["nmap", "-sn", target(p)]),
 "services":("net", "الخدمات", "ما البرنامج ونسخته على كل منفذ", "nmap",
             lambda p: ["nmap", "-sT", "-sV", "--top-ports", "50", target(p)]),
 "install": ("hidden", "تثبيت", "", None,
             lambda p: ["pkg", "install", "-y", (lambda v: v if RE_PKG.match(v) else (_ for _ in ()).throw(ValueError("اسم حزمة غير صالح")))(str(p.get("pkg", "")))]),
 "scrape":  ("hidden", "سحب", "", None, scrape_cmd),
 "yt":      ("hidden", "تحميل", "", None, ytdlp_cmd),
 "ytinstall": ("hidden", "تثبيت yt-dlp", "", None, lambda p: [sys.executable, "-m", "pip", "install", "-U", "yt-dlp"]),
 "script":  ("hidden", "سكربت", "", None,
             lambda p: (lambda f: ["python", "-u", f] if f.endswith(".py") else ["bash", f])(script_path(p))),
}
if ALLOW_SHELL:
    ACTIONS["shell"] = ("hidden", "أمر حر", "", None, lambda p: sh(str(p.get("cmd", "")).strip() or "true"))

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    def log_message(self, *a): pass
    def host_ok(self): return self.headers.get("Host", "") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")
    def api_ok(self):
        o = self.headers.get("Origin")
        if o and o not in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"): return False
        return secrets.compare_digest(self.headers.get("X-Token", ""), TOKEN)

    def send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in (("Content-Type", ctype), ("Content-Length", str(len(b))), ("X-Frame-Options", "DENY"), ("Cache-Control", "no-store")):
            self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        if self.host_ok() and u.path == "/" and parse_qs(u.query).get("t", [""])[0] == TOKEN:
            return self.send(200, PAGE.replace("__T__", TOKEN).encode(), "text/html; charset=utf-8")
        self.send(403, "افتح الرابط الذي ظهر في تيرمكس.".encode(), "text/plain; charset=utf-8")

    def do_POST(self):
        if not (self.host_ok() and self.api_ok()):
            return self.send(403, {"error": "forbidden"})
        try: d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
        except Exception: return self.send(400, {"error": "bad json"})
        r = urlparse(self.path).path
        if r == "/api/meta":
            btns = [dict(id=k, sec=v[0], title=v[1], hint=v[2], tool=v[3], ok=(v[3] is None or shutil.which(v[3]) is not None))
                    for k, v in ACTIONS.items() if v[0] != "hidden"]
            root = shared_root(); dl = os.path.join(root, "Download") if root else None
            return self.send(200, dict(buttons=btns, scripts=files("scripts"), scraped=files("scraped")[:30], dir=SCRIPTS, sdir=SCRAPED, shell=ALLOW_SHELL,
                                       tools={t: shutil.which(t) is not None for t in ("yt-dlp", "ffmpeg")},
                                       dl=(dl if dl and os.path.isdir(dl) else root), dlrel=(rel(dl if dl and os.path.isdir(dl) else root) if root else None)))
        if r == "/api/dirs":
            root = shared_root()
            if not root: return self.send(200, {"noperm": True})
            try: d0 = safe_dir(d.get("path"))
            except ValueError: d0 = root
            try: subs = sorted((n for n in os.listdir(d0) if not n.startswith(".") and os.path.isdir(os.path.join(d0, n))), key=str.lower)
            except OSError as e: subs = []
            return self.send(200, {"path": d0, "rel": rel(d0), "root": d0 == root, "dirs": subs[:500], "writable": os.access(d0, os.W_OK)})
        if r == "/api/mkdir":
            try:
                parent = safe_dir(d.get("path")); name = str(d.get("name", "")).strip()
                if not RE_DIRNAME.match(name) or name in (".", "..") or name.startswith("."): raise ValueError("اسم مجلد غير صالح")
                os.makedirs(os.path.join(parent, name), exist_ok=True)
                return self.send(200, {"path": os.path.join(parent, name)})
            except (ValueError, OSError) as e: return self.send(400, {"error": str(e)})
        if r == "/api/preview":
            try: return self.send(200, {"cmd": shlex.join(ACTIONS[d["action"]][4](d.get("params", {})))})
            except Exception as e: return self.send(200, {"error": str(e)})
        if r == "/api/view":
            try:
                with open(file_path(d, d.get("kind", "scripts")), encoding="utf-8", errors="replace") as f: return self.send(200, {"code": f.read(300_000)})
            except Exception as e: return self.send(400, {"error": str(e)})
        if r == "/api/stop":
            with LOCK: p = JOBS.get(d.get("job"))
            if p and p.poll() is None:
                try: os.killpg(p.pid, signal.SIGTERM)
                except Exception: p.terminate()
            return self.send(200, {"ok": True})
        if r == "/api/run": return self.run(d)
        self.send(404, {"error": "?"})

    def run(self, d):
        a = ACTIONS.get(d.get("action"))
        if not a: return self.send(400, {"error": "زر غير معروف"})
        try: argv = a[4](d.get("params", {}))
        except Missing as e: return self.send(400, {"error": str(e), "missing": e.tool})
        except Exception as e: return self.send(400, {"error": str(e)})
        try:
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 cwd=HOME, env=dict(os.environ, PYTHONUNBUFFERED="1", TERM="dumb"), start_new_session=True)
        except FileNotFoundError:
            return self.send(400, {"error": f"الأداة {argv[0]} غير مثبتة", "missing": argv[0]})
        job = secrets.token_hex(6)
        with LOCK: JOBS[job] = p
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8"); self.send_header("X-Job", job); self.end_headers()
        try:
            self.wfile.write(f"$ {shlex.join(argv)}\n".encode()); self.wfile.flush()
            while (c := os.read(p.stdout.fileno(), 4096)):
                self.wfile.write(c); self.wfile.flush()
            self.wfile.write(f"\n__EXIT__{p.wait()}\n".encode())
        except (BrokenPipeError, ConnectionResetError):
            try: os.killpg(p.pid, signal.SIGTERM)
            except Exception: pass
        finally:
            with LOCK: JOBS.pop(job, None)


# =================== أداة سحب البيانات (Scraper) ===================
def scraper_main(url, mode, what, pages, find):
    import gzip, zlib, time, csv, io
    from html.parser import HTMLParser
    from urllib.request import Request, urlopen
    from urllib.parse import urljoin, urldefrag
    from urllib.error import HTTPError, URLError
    from datetime import datetime

    UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Mobile Safari/537.36"
    RE_MAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
    RE_PHONE = re.compile(r"(?<![\w])\+?\d[\d\s\-()]{7,}\d")

    class P(HTMLParser):
        def __init__(s, base):
            super().__init__(convert_charrefs=True)
            s.base, s.title, s.meta = base, "", {}
            s.heads, s.links, s.imgs, s.text, s.tables = [], [], [], [], []
            s.skip = 0; s.tag = None; s.ina = False; s.buf = []; s.cell = None; s.row = None; s.table = None
        def handle_starttag(s, t, a):
            a = dict(a)
            if t in ("script", "style", "noscript", "svg"): s.skip += 1
            elif t == "a" and a.get("href"): s.links.append([urljoin(s.base, a["href"]), ""]); s.ina = True
            elif t == "img" and (a.get("src") or a.get("data-src")): s.imgs.append({"src": urljoin(s.base, a.get("src") or a.get("data-src")), "alt": a.get("alt", "")})
            elif t == "meta" and a.get("content") and (a.get("name") or a.get("property")): s.meta[a.get("name") or a.get("property")] = a["content"]
            elif t in ("h1", "h2", "h3", "title"): s.tag = t; s.buf = []
            elif t == "table": s.table = []
            elif t == "tr" and s.table is not None: s.row = []
            elif t in ("td", "th") and s.row is not None: s.cell = []
        def handle_endtag(s, t):
            if t in ("script", "style", "noscript", "svg"): s.skip = max(0, s.skip - 1)
            elif t in ("h1", "h2", "h3") and s.tag == t: s.heads.append(f"{t.upper()}: " + " ".join(s.buf).strip()); s.tag = None
            elif t == "title" and s.tag == "title": s.title = " ".join(s.buf).strip(); s.tag = None
            elif t == "a": s.ina = False
            elif t in ("td", "th") and s.cell is not None: s.row.append(" ".join(s.cell).strip()); s.cell = None
            elif t == "tr" and s.row is not None: (s.row and s.table.append(s.row)); s.row = None
            elif t == "table" and s.table is not None: (s.table and s.tables.append(s.table)); s.table = None
        def handle_data(s, d):
            if s.skip: return
            d2 = " ".join(d.split())
            if not d2: return
            if s.tag in ("h1", "h2", "h3", "title"): s.buf.append(d2)
            if s.ina and s.links: s.links[-1][1] = (s.links[-1][1] + " " + d2).strip()
            if s.cell is not None: s.cell.append(d2)
            if s.tag != "title": s.text.append(d2)

    def fetch(u):
        r = urlopen(Request(u, headers={"User-Agent": UA, "Accept": "text/html,*/*", "Accept-Encoding": "gzip, deflate", "Accept-Language": "ar,en;q=0.8"}), timeout=20)
        raw = r.read(15_000_000)
        enc = r.headers.get("Content-Encoding", "")
        if enc == "gzip": raw = gzip.decompress(raw)
        elif enc == "deflate": raw = zlib.decompress(raw, -zlib.MAX_WBITS)
        cs = r.headers.get_content_charset() or (re.search(rb'charset=["\']?([\w-]+)', raw[:3000]) or [None, b"utf-8"])[1].decode()
        return r.geturl(), r.headers.get_content_type(), raw.decode(cs, errors="replace")

    host = lambda u: u.split("/")[2].lower() if "://" in u else ""
    start_host = host(url)
    queue, seen, results = [url], set(), []
    limit = pages if mode == "site" else 1
    print(f"🕸  بدء السحب: {url}\n   الوضع: {'الموقع كله' if mode == 'site' else 'صفحة واحدة'} | الحد: {limit} صفحة\n")
    while queue and len(results) < limit:
        u = urldefrag(queue.pop(0))[0]
        if u in seen: continue
        seen.add(u)
        try:
            final, ctype, html = fetch(u)
        except HTTPError as e:
            print(f"✖ {u}  → خطأ {e.code}" + ("  (الموقع يرفض الطلب، قد يكون محمياً)" if e.code in (401, 403, 429, 503) else "")); continue
        except Exception as e:
            print(f"✖ {u}  → {getattr(e, 'reason', e)}"); continue
        if "html" not in ctype:
            print(f"•  {u}  (ليس صفحة HTML: {ctype})"); continue
        p = P(final); p.feed(html)
        text = "\n".join(p.text)
        links = list(dict.fromkeys(l for l, _ in p.links if l.startswith("http")))
        page = {"url": final, "title": p.title, "description": p.meta.get("description") or p.meta.get("og:description", ""),
                "headings": p.heads, "links": [{"url": l, "text": t} for l, t in p.links if l.startswith("http")],
                "images": p.imgs, "emails": sorted(set(RE_MAIL.findall(text + " " + " ".join(links)))),
                "phones": sorted(set(x.strip() for x in RE_PHONE.findall(text))), "tables": p.tables, "text": text}
        if find:
            page["matches"] = [line for line in p.text if find.lower() in line.lower()]
        results.append(page)
        print(f"✔ [{len(results)}] {final}\n   العنوان: {p.title or '-'} | روابط {len(links)} | صور {len(p.imgs)} | إيميلات {len(page['emails'])} | جداول {len(p.tables)}"
              + (f" | تطابق «{find}»: {len(page['matches'])}" if find else ""))
        if len(text) < 200 and "<script" in html:
            print("   ⚠ نص قليل جداً: غالباً الموقع يبني محتواه بالجافاسكربت")
        if mode == "site":
            for l in links:
                if host(l) == start_host and l not in seen and not re.search(r"\.(jpg|jpeg|png|gif|webp|svg|pdf|zip|mp4|mp3|css|js)(\?|$)", l, re.I):
                    queue.append(l)
            time.sleep(0.5)

    if not results:
        print("\nلم أستطع سحب أي صفحة."); return 1

    # عرض ملخص حسب الاختيار
    print("\n" + "=" * 40)
    out = io.StringIO()
    for pg in results:
        out.write(f"\n### {pg['title'] or pg['url']}\n{pg['url']}\n")
        if pg["description"] and what in ("all", "text"): out.write(f"الوصف: {pg['description']}\n")
        if what in ("all", "headings"): out.write("\n[العناوين]\n" + "\n".join(pg["headings"][:200]) + "\n")
        if what in ("all", "emails"): out.write("\n[إيميلات]\n" + ("\n".join(pg["emails"]) or "-") + "\n[أرقام]\n" + ("\n".join(pg["phones"][:100]) or "-") + "\n")
        if what in ("all", "links"): out.write("\n[روابط]\n" + "\n".join(f"{l['text'][:60]} → {l['url']}" for l in pg["links"]) + "\n")
        if what in ("all", "images"): out.write("\n[صور]\n" + "\n".join(i["src"] for i in pg["images"]) + "\n")
        if what in ("all", "tables"):
            for n, t in enumerate(pg["tables"], 1): out.write(f"\n[جدول {n}]\n" + "\n".join(" | ".join(r) for r in t) + "\n")
        if what == "text": out.write("\n" + pg["text"] + "\n")
        if find: out.write(f"\n[سطور فيها «{find}»]\n" + ("\n".join(pg["matches"]) or "لا يوجد") + "\n")
    summary = out.getvalue()
    print(summary[:20000] + ("\n… (البقية في الملف)" if len(summary) > 20000 else ""))

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = re.sub(r"[^\w.-]", "_", start_host)[:40] + "-" + stamp
    with open(os.path.join(SCRAPED, name + ".json"), "w", encoding="utf-8") as f: json.dump(results, f, ensure_ascii=False, indent=2)
    with open(os.path.join(SCRAPED, name + ".txt"), "w", encoding="utf-8") as f: f.write(summary + "\n\n=== النص الكامل ===\n" + "\n\n".join(f"### {p['url']}\n{p['text']}" for p in results))
    n_tables = 0
    for pg in results:
        for t in pg["tables"]:
            n_tables += 1
            with open(os.path.join(SCRAPED, f"{name}-table{n_tables}.csv"), "w", encoding="utf-8-sig", newline="") as f: csv.writer(f).writerows(t)
    print(f"\n💾 حُفظت النتائج في {SCRAPED}:\n   {name}.json (كل البيانات)\n   {name}.txt (للقراءة)" + (f"\n   {n_tables} جدول بصيغة CSV" if n_tables else ""))
    return 0

PAGE = r"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>لوحة تيرمكس</title>
<style>
:root{--bg:#0d1117;--c:#161b22;--l:#30363d;--t:#e6edf3;--m:#8b949e;--g:#2ea043;--r:#f85149;--y:#d29922}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--t);font:15px/1.5 system-ui,sans-serif;padding:0 12px 46vh}
.top{display:flex;justify-content:space-between;align-items:center;padding:10px 0 6px}.top b{font-size:18px}
.top a{color:var(--g);font-size:13px;text-decoration:none;border:1px solid var(--g);border-radius:8px;padding:4px 10px}
#tabs{position:sticky;top:0;z-index:5;background:var(--bg);display:flex;gap:6px;overflow-x:auto;padding:6px 0 10px;scrollbar-width:none}
#tabs::-webkit-scrollbar{display:none}
#tabs button{flex:0 0 auto;background:var(--c);color:var(--m);border:1px solid var(--l);border-radius:20px;padding:7px 14px;font-size:14px}
#tabs button.on{background:var(--g);color:#fff;border-color:var(--g)}
.dots{text-align:center;color:var(--m);font-size:11px;margin:-4px 0 6px}
.pane{display:none;animation:f .18s}.pane.on{display:block}@keyframes f{from{opacity:.3}to{opacity:1}}
h4{margin:14px 0 6px;color:var(--m);font-size:13px;font-weight:500}
input,select{width:100%;background:var(--c);color:var(--t);border:1px solid var(--l);border-radius:10px;padding:10px;font:15px monospace;direction:ltr}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.b{background:var(--c);border:1px solid var(--l);border-radius:12px;padding:12px;text-align:right;color:var(--t);position:relative}
.b b{display:block;font-size:15px}.b small{color:var(--m);font-size:12px}
.b.off{opacity:.55}.b.off::after{content:"غير مثبتة";position:absolute;top:8px;left:8px;font-size:10px;color:var(--y)}
.row{display:flex;gap:6px;margin-top:6px;align-items:center}.row>*{flex:1}
.btn{background:var(--g);color:#fff;border:0;border-radius:10px;padding:10px;font-weight:600;flex:0 0 auto}
.btn.s{background:transparent;border:1px solid var(--l);color:var(--t)}
.tool{display:flex;align-items:center;gap:8px;background:var(--c);border:1px solid var(--l);border-radius:10px;padding:8px 10px;margin-top:6px;font-size:14px}
.tool span{flex:1}.yes{color:var(--g)}.no{color:var(--y)}
.dest{display:flex;align-items:center;gap:8px;background:var(--c);border:1px dashed var(--g);border-radius:10px;padding:10px;margin-top:6px}
.dest span{flex:1;direction:ltr;text-align:right;font:13px monospace;word-break:break-all}
label.ck{display:flex;gap:6px;align-items:center;font-size:13px;color:var(--m)}label.ck input{width:auto}
#hist span{display:inline-block;background:var(--c);border:1px solid var(--l);border-radius:16px;padding:3px 10px;margin:3px;font-size:12px}
#out{position:fixed;bottom:0;left:0;right:0;height:42vh;background:#010409;border-top:1px solid var(--l);display:flex;flex-direction:column;z-index:6}
.bar{display:flex;gap:6px;align-items:center;padding:6px 10px;border-bottom:1px solid var(--l)}.bar span{flex:1;font-size:13px;color:var(--m)}
.bar .btn{padding:5px 10px;font-size:13px}
#o{flex:1;margin:0;padding:10px;overflow:auto;direction:ltr;text-align:left;font:12px/1.45 monospace;white-space:pre-wrap;word-break:break-all}
.ok{color:var(--g)}.er{color:var(--r)}
#pk{position:fixed;inset:0;background:#000a;z-index:9;display:flex;align-items:flex-end}
#pk[hidden]{display:none}
.sheet{background:var(--bg);border-top:1px solid var(--l);border-radius:16px 16px 0 0;width:100%;max-height:85vh;display:flex;flex-direction:column;padding:12px}
#pkp{direction:ltr;text-align:right;font:13px monospace;color:var(--g);word-break:break-all;margin:4px 0 8px}
#pkl{flex:1;overflow:auto;border:1px solid var(--l);border-radius:10px;min-height:30vh}
#pkl div{padding:12px;border-bottom:1px solid var(--l)}#pkl div:active{background:var(--c)}
.chips span{display:inline-block;border:1px solid var(--l);border-radius:14px;padding:3px 10px;margin:2px;font-size:12px}
</style></head><body>
<div class="top"><b>لوحة تيرمكس</b><a href="intent:#Intent;package=com.termux;end">الطرفية ↗</a></div>
<nav id="tabs">
 <button data-t="net">🌐 الشبكة</button><button data-t="device">📱 الجهاز</button><button data-t="dl">⬇ التحميل</button>
 <button data-t="scrape">🕸 السحب</button><button data-t="more">📜 سكربتاتي</button>
</nav>
<div class="dots" id="dots"></div>

<section class="pane" id="p-net">
 <input id="tg" placeholder="الهدف: 192.168.1.1" oninput="localStorage.tg=this.value">
 <h4>أدوات الشبكة</h4><div class="grid" id="net"></div>
</section>

<section class="pane" id="p-device">
 <h4>الجهاز</h4><div class="grid" id="device"></div>
</section>

<section class="pane" id="p-dl">
 <h4>الأدوات</h4>
 <div class="tool"><span><b>yt-dlp</b> · يحمّل من يوتيوب وآلاف المواقع</span><b id="t-yt"></b></div>
 <div class="tool"><span><b>ffmpeg</b> · لدمج الجودة العالية وتحويل MP3</span><b id="t-ff"></b></div>
 <h4>رابط الفيديو</h4>
 <input id="yu" placeholder="https://youtube.com/watch?v=...">
 <h4>مكان الحفظ</h4>
 <div class="dest"><span id="dd">لم يُحدَّد</span><button class="btn s" onclick="openPick()">📁 تغيير</button></div>
 <div class="row"><select id="yq"><option value="best">أفضل جودة</option><option value="1080">1080p</option><option value="720">720p</option><option value="480">480p</option><option value="360">360p</option></select></div>
 <div class="row"><label class="ck"><input type="checkbox" id="ypl">قائمة تشغيل كاملة</label><label class="ck"><input type="checkbox" id="yem" checked>أضف الغلاف والمعلومات</label></div>
 <h4>تحميل</h4>
 <div class="grid">
  <button class="b" onclick="yt('video')"><b>🎬 فيديو</b><small>بالجودة المختارة (MP4)</small></button>
  <button class="b" onclick="yt('mp3')"><b>🎵 صوت MP3</b><small>أعلى جودة صوت</small></button>
  <button class="b" onclick="yt('subs')"><b>💬 الترجمة</b><small>عربي وإنجليزي (SRT)</small></button>
  <button class="b" onclick="yt('thumb')"><b>🖼 الصورة المصغرة</b><small>غلاف الفيديو (JPG)</small></button>
 </div>
 <h4>قبل التحميل</h4>
 <div class="grid">
  <button class="b" onclick="yt('info')"><b>ℹ معلومات</b><small>العنوان والمدة والقناة</small></button>
  <button class="b" onclick="yt('formats')"><b>📋 الجودات المتاحة</b><small>كل الصيغ والأحجام</small></button>
  <button class="b" onclick="go('ytinstall',{},load)"><b>🔄 تحديث yt-dlp</b><small>إذا توقف التحميل فجأة</small></button>
 </div>
</section>

<section class="pane" id="p-scrape">
 <h4>سحب البيانات (Scraper)</h4>
 <input id="su" placeholder="https://example.com">
 <div class="row"><select id="sm"><option value="page">صفحة واحدة</option><option value="site">الموقع كله (يتبع الروابط)</option></select>
 <select id="sw"><option value="all">كل شيء</option><option value="text">النص</option><option value="headings">العناوين</option><option value="links">الروابط</option><option value="images">الصور</option><option value="emails">الإيميلات والأرقام</option><option value="tables">الجداول</option></select></div>
 <div class="row"><input id="sp" type="number" min="1" placeholder="عدد الصفحات: 30"><input id="sf" placeholder="ابحث عن كلمة (اختياري)" style="direction:rtl"></div>
 <div class="row"><button class="btn" onclick="go('scrape',{url:su.value.trim(),mode:sm.value,what:sw.value,pages:sp.value,find:sf.value},load)">اسحب</button></div>
 <h4>النتائج السابقة</h4>
 <div class="row"><select id="rs"></select><button class="btn s" onclick="view('scraped',rs.value)">اقرأ النتيجة</button></div>
</section>

<section class="pane" id="p-more">
 <h4>سكربتاتي <small id="sd"></small></h4>
 <div class="row"><select id="sc"></select><button class="btn s" onclick="view('scripts',sc.value)">اقرأ</button><button class="btn" onclick="go('script',{file:sc.value})">شغّل</button></div>
 <div id="shbox" hidden><h4>أمر حر</h4><div class="row"><input id="cm" placeholder="ls -la" onkeydown="event.key=='Enter'&&go('shell',{cmd:cm.value})"><button class="btn" onclick="go('shell',{cmd:cm.value})">نفّذ</button></div></div>
 <h4>آخر الأوامر</h4><div id="hist"></div>
</section>

<div id="pk" hidden onclick="if(event.target==this)this.hidden=true"><div class="sheet">
 <div class="row"><b style="flex:1">اختر مجلد الحفظ</b><button class="btn s" onclick="pk.hidden=true">✕</button></div>
 <div id="pkp"></div>
 <div class="chips" id="pkc"></div>
 <div id="pkl"></div>
 <div class="row"><button class="btn s" id="pku" onclick="pickUp()">⬆ أعلى</button><button class="btn s" onclick="mk()">＋ مجلد جديد</button><button class="btn" onclick="choose()">✔ احفظ هنا</button></div>
</div></div>

<div id="out"><div class="bar"><span id="st">جاهز</span>
<button class="btn s" onclick="stopJob()">إيقاف</button><button class="btn s" onclick="navigator.clipboard.writeText(o.textContent)">نسخ</button><button class="btn s" onclick="o.textContent=''">مسح</button></div><pre id="o"></pre></div>
<script>
const T="__T__";let job=null,M,PK=null;
const $=id=>document.getElementById(id),o=$('o'),st=$('st'),tg=$('tg'),sc=$('sc'),cm=$('cm'),su=$('su'),sm=$('sm'),sw=$('sw'),sp=$('sp'),sf=$('sf'),rs=$('rs'),pk=$('pk');
const api=(p,b)=>fetch(p,{method:"POST",headers:{"X-Token":T},body:JSON.stringify(b||{})});
const esc=s=>String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const say=(t,c)=>{const s=document.createElement('span');if(c)s.className=c;s.textContent=t;o.append(s);o.scrollTop=1e9};
tg.value=localStorage.tg||"";
// ---------- الأقسام + السحب بالإصبع ----------
const TABS=[...document.querySelectorAll('#tabs button')].map(b=>b.dataset.t);
function tab(n){if(!TABS.includes(n))n=TABS[0];localStorage.tab=n;
 document.querySelectorAll('#tabs button').forEach(b=>{const on=b.dataset.t==n;b.classList.toggle('on',on);if(on)b.scrollIntoView({inline:'center',block:'nearest'})});
 document.querySelectorAll('.pane').forEach(p=>p.classList.toggle('on',p.id=='p-'+n));
 $('dots').textContent=TABS.map(t=>t==n?'●':'○').join(' ');}
document.querySelectorAll('#tabs button').forEach(b=>b.onclick=()=>tab(b.dataset.t));
let sx=null,sy=0;
document.addEventListener('touchstart',e=>{const t=e.target;if(t.closest('#out,#pk,#tabs,input,select'))return sx=null;sx=e.touches[0].clientX;sy=e.touches[0].clientY},{passive:true});
document.addEventListener('touchend',e=>{if(sx==null)return;const dx=e.changedTouches[0].clientX-sx,dy=e.changedTouches[0].clientY-sy;sx=null;
 if(Math.abs(dx)<70||Math.abs(dy)>Math.abs(dx)*0.6)return;const i=TABS.indexOf(localStorage.tab);tab(TABS[Math.max(0,Math.min(TABS.length-1,i+(dx>0?1:-1)))]);},{passive:true});
tab(localStorage.tab);
// ---------- تحميل البيانات ----------
async function load(){M=await (await api("/api/meta")).json();
 for(const s of ["net","device"])$(s).innerHTML=M.buttons.filter(b=>b.sec==s).map(b=>
  `<button class="b ${b.ok?'':'off'}" onclick="${b.ok?`go('${b.id}')`:`install('${b.tool}')`}"><b>${esc(b.title)}</b><small>${esc(b.hint)}</small></button>`).join('');
 sc.innerHTML=M.scripts.map(f=>`<option>${esc(f)}</option>`).join('')||'<option value="">لا توجد سكربتات</option>';
 rs.innerHTML=M.scraped.map(f=>`<option>${esc(f)}</option>`).join('')||'<option value="">لا توجد نتائج بعد</option>';
 $('sd').textContent=M.dir;$('shbox').hidden=!M.shell;hist();
 toolRow('t-yt','yt-dlp',M.tools['yt-dlp']);toolRow('t-ff','ffmpeg',M.tools.ffmpeg);
 if(!localStorage.dest&&M.dl){localStorage.dest=M.dl;localStorage.destRel=M.dlrel;}showDest();}
function toolRow(id,t,ok){$(id).innerHTML=ok?'<span class="yes">✔ مثبتة</span>':`<button class="btn" onclick="install('${t}')">ثبّت</button>`;}
function showDest(){$('dd').textContent=localStorage.destRel||'اضغط «تغيير» لاختيار مجلد';}
function install(t){if(!confirm(`الأداة ${t} غير مثبتة. تثبيتها الآن؟`))return;t=='yt-dlp'?go('ytinstall',{},load):go('install',{pkg:t},load);}
function hist(){const h=JSON.parse(localStorage.h||"[]");
 $('hist').innerHTML=h.map(c=>`<span onclick="navigator.clipboard.writeText(this.textContent);st.textContent='نُسخ الأمر'">${esc(c)}</span>`).join('')||'<small style="color:var(--m)">لا شيء بعد. اضغط على أمر لنسخه.</small>';}
function yt(mode){go('yt',{url:$('yu').value.trim(),mode,q:$('yq').value,pl:$('ypl').checked,embed:$('yem').checked,dest:localStorage.dest||''},load);}
// ---------- منتقي المجلدات ----------
async function openPick(){pk.hidden=false;await pick(localStorage.dest||'');}
async function pick(path){const r=await (await api("/api/dirs",{path})).json();
 if(r.noperm){PK=null;$('pkp').textContent='';$('pkc').innerHTML='';
  $('pkl').innerHTML=`<div>لا يوجد وصول لذاكرة الهاتف بعد.<br><br><button class="btn" onclick="pk.hidden=true;go('storage',{},load)">السماح بالوصول للذاكرة</button><br><small style="color:var(--m)">وافق على طلب أندرويد ثم افتح المنتقي مجدداً.</small></div>`;return;}
 PK=r;$('pkp').textContent=r.rel+(r.writable?'':'  (للقراءة فقط)');$('pku').disabled=r.root;
 const q=['Download','Movies','Music','DCIM','Documents','Pictures'];
 $('pkc').innerHTML=r.root?r.dirs.filter(d=>q.includes(d)).map(d=>`<span data-d="${esc(d)}">${esc(d)}</span>`).join(''):'';
 $('pkl').innerHTML=r.dirs.map(d=>`<div data-d="${esc(d)}">📁 ${esc(d)}</div>`).join('')||'<div style="color:var(--m)">لا توجد مجلدات فرعية هنا</div>';
 document.querySelectorAll('#pkl [data-d],#pkc [data-d]').forEach(el=>el.onclick=()=>pick(r.path+'/'+el.dataset.d));}
function pickUp(){if(PK&&!PK.root)pick(PK.path.replace(/\/[^\/]+$/,''));}
async function mk(){if(!PK)return;const n=prompt('اسم المجلد الجديد:');if(!n)return;
 const r=await (await api("/api/mkdir",{path:PK.path,name:n})).json();if(r.error)return alert(r.error);pick(r.path);}
function choose(){if(!PK)return;if(!PK.writable)return alert('لا يمكن الحفظ في هذا المجلد');localStorage.dest=PK.path;localStorage.destRel=PK.rel;showDest();pk.hidden=true;st.textContent='سيُحفظ في: '+PK.rel;}
// ---------- التشغيل ----------
async function go(id,p,after){
 if(job){st.textContent="يوجد أمر يعمل، أوقفه أولاً";return;}
 p=p||{target:tg.value.trim()};
 const r=await api("/api/run",{action:id,params:p});
 if(!r.ok){const e=await r.json();say("\n⚠ "+e.error+"\n","er");if(e.missing)install(e.missing);return;}
 job=r.headers.get("X-Job");st.textContent="يعمل…";say("\n");
 const rd=r.body.getReader(),dec=new TextDecoder();let buf="",first=true;
 while(true){const {done,value}=await rd.read();if(done)break;
  buf=dec.decode(value,{stream:true}).replace(/\x1b\[[0-9;]*[A-Za-z]/g,'').replace(/\r(?!\n)/g,'\n');
  if(first){const cmd=buf.split("\n")[0].slice(2);const h=JSON.parse(localStorage.h||"[]").filter(x=>x!=cmd);h.unshift(cmd);localStorage.h=JSON.stringify(h.slice(0,8));hist();first=false;}
  const m=buf.match(/__EXIT__(-?\d+)/);
  if(m){say(buf.replace(/__EXIT__-?\d+\n?/,''));const c=+m[1];say(c==0?"✔ تم\n":c<0?"■ أُوقف\n":`✖ فشل (رمز ${c})\n`,c==0?"ok":"er");}
  else say(buf);}
 job=null;st.textContent="جاهز";if(after)after();}
async function stopJob(){if(job)await api("/api/stop",{job});}
async function view(kind,f){if(!f)return;const r=await (await api("/api/view",{kind,file:f})).json();say(`\n----- ${f} -----\n${r.code??r.error}\n`);}
load();
</script></body></html>"""

if __name__ == "__main__":
    if len(sys.argv) >= 7 and sys.argv[1] == "--scrape":
        sys.exit(scraper_main(sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5]), sys.argv[6]))
    url = f"http://{HOST}:{PORT}/?t={TOKEN}"
    print(f"\n  لوحة تيرمكس تعمل ✅\n  افتح الرابط:\n\n  {url}\n")
    print("  الأمر الحر:", "مفعّل" if ALLOW_SHELL else "معطّل (--allow-shell لتفعيله)", "\n  للإيقاف: Ctrl+C\n")
    try: subprocess.Popen(["termux-open-url", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception: pass
    try: ThreadingHTTPServer((HOST, PORT), H).serve_forever()
    except KeyboardInterrupt: print("\n  تم الإيقاف.")
