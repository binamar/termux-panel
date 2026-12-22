#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
لوحة تيرمكس (v0.7) - مدير ملفات ومحرر، تحميل، فحص مواقع، سحب + تلخيص بالذكاء الاصطناعي (Gemini)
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
DIRS = {"scripts": (SCRIPTS, (".py", ".sh")), "scraped": (SCRAPED, (".txt", ".json", ".csv", ".md"))}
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
    if kind == "scraped": d = scrape_dir()
    return sorted((f for f in os.listdir(d) if f.endswith(ext)), key=lambda f: -os.path.getmtime(os.path.join(d, f)))

def file_path(p, kind="scripts"):
    f = str(p.get("file", ""))
    if kind not in DIRS or f not in files(kind):
        raise ValueError("الملف غير موجود")
    return os.path.join(scrape_dir() if kind == "scraped" else DIRS[kind][0], f)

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
    task = p.get("ai") if p.get("ai") in AI_TASKS else "-"
    if task != "-" and not ai_key(): raise ValueError("التلخيص التلقائي يحتاج مفتاح Gemini: احفظه أولاً في قسم «🤖 الذكاء الاصطناعي» أسفل صفحة السحب")
    return [sys.executable, "-u", os.path.abspath(__file__), "--scrape", url, mode, what, str(pages), find, task]

# =================== الذكاء الاصطناعي (Gemini) ===================
# المفتاح يُحفظ على هاتفك فقط (ملف صلاحياته 600) أو يُقرأ من متغير البيئة GEMINI_API_KEY، ولا يُكتب أبداً في الكود أو في سطر الأمر.
SECRET = os.path.join(HOME, ".config", "termux-panel-secret.json")
AI_TASKS = {
 "summary":  ("ملخص", "لخّص المحتوى التالي بالعربية في فقرات قصيرة وواضحة. ابدأ بسطر واحد يقول عن ماذا تتحدث الصفحة، ثم أهم ما فيها."),
 "points":   ("أهم النقاط", "استخرج أهم النقاط والمعلومات من المحتوى التالي بالعربية كقائمة نقاط مرتبة حسب الأهمية. اذكر الأرقام والتواريخ والأسماء المهمة كما هي."),
 "data":     ("بيانات منظمة", "استخرج البيانات المنظمة من المحتوى التالي (مثل المنتجات والأسعار، الأشخاص والأدوار، الأحداث والتواريخ، وسائل التواصل). اعرضها كجدول Markdown واحد أو أكثر بعناوين أعمدة واضحة. لا تخترع قيماً غير موجودة في النص."),
 "ask":      ("سؤال", "أجب عن سؤال المستخدم بالعربية بالاعتماد على المحتوى التالي فقط. إذا لم تجد الإجابة في المحتوى فقل ذلك بوضوح."),
}
AI_MODELS = ("gemini-flash-latest", "gemini-flash-lite-latest", "gemini-pro-latest")

def scrape_dir():
    s = cfg_load().get("sdest")
    if s:
        try:
            rp = fm_path(s, "dir")
            if os.access(rp, os.W_OK): return rp
        except ValueError: pass
    return SCRAPED

def ai_key():
    k = os.environ.get("GEMINI_API_KEY", "").strip()
    if k: return k
    try:
        with open(SECRET, encoding="utf-8") as f: return str(json.load(f).get("gemini", "")).strip()
    except Exception: return ""

def ai_key_save(k):
    os.makedirs(os.path.dirname(SECRET), exist_ok=True)
    if not k:
        if os.path.exists(SECRET): os.remove(SECRET)
        return
    fd = os.open(SECRET, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f: json.dump({"gemini": k}, f)
    os.chmod(SECRET, 0o600)

def ai_cmd(p):
    task = p.get("task") if p.get("task") in AI_TASKS else "summary"
    q = str(p.get("q", "")).strip()[:1000]
    if task == "ask" and not q: raise ValueError("اكتب سؤالك أولاً")
    if not ai_key(): raise ValueError("احفظ مفتاح Gemini أولاً (خطوة 1 في قسم الذكاء الاصطناعي)")
    return [sys.executable, "-u", os.path.abspath(__file__), "--ai", file_path(p, "scraped"), task, q or "-"]

def ai_model():
    m = cfg_load().get("model")
    return m if m in AI_MODELS else AI_MODELS[0]

def gemini(prompt, model, key):
    """طلب واحد لـ generateContent مع إعادة المحاولة عند الضغط (429/503)."""
    import time
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError, URLError
    base = os.environ.get("GEMINI_BASE", "https://generativelanguage.googleapis.com")
    body = json.dumps({"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                       "generationConfig": {"temperature": 0.3}}).encode()
    for attempt in range(4):
        try:
            r = urlopen(Request(f"{base}/v1beta/models/{model}:generateContent", data=body, method="POST",
                                headers={"Content-Type": "application/json", "x-goog-api-key": key}), timeout=180)
            d = json.load(r)
            c = (d.get("candidates") or [{}])[0]
            txt = "".join(x.get("text", "") for x in (c.get("content") or {}).get("parts", []))
            if not txt:
                why = c.get("finishReason") or (d.get("promptFeedback") or {}).get("blockReason") or "رد فارغ"
                raise RuntimeError(f"لم يرجع النموذج نصاً ({why})")
            return txt.strip()
        except HTTPError as e:
            try: msg = json.load(e).get("error", {}).get("message", "")
            except Exception: msg = ""
            if e.code in (429, 500, 503) and attempt < 3:
                wait = 5 * (attempt + 1)
                print(f"   ⏳ الخادم مشغول ({e.code})، أعيد المحاولة بعد {wait} ثوانٍ…", flush=True); time.sleep(wait); continue
            hint = {400: "المفتاح أو الطلب غير صالح", 403: "المفتاح لا يملك صلاحية (تأكد أنه مفتاح Gemini API مفعّل)",
                    404: "اسم النموذج غير موجود، جرّب نموذجاً آخر من القائمة", 429: "تجاوزت حد الاستخدام المجاني، انتظر قليلاً أو غداً"}.get(e.code, "")
            raise RuntimeError(f"خطأ {e.code}: {hint} {('— ' + msg[:300]) if msg else ''}".strip())
        except URLError as e:
            if attempt < 2: time.sleep(3); continue
            raise RuntimeError(f"تعذر الاتصال بـ Gemini: {e.reason}")

def ai_text_from(path):
    """يحوّل ملف نتيجة السحب إلى نص نظيف مختصر للنموذج."""
    if path.endswith(".json"):
        with open(path, encoding="utf-8") as f: pages = json.load(f)
        parts = []
        for pg in pages if isinstance(pages, list) else []:
            s = f"=== صفحة: {pg.get('title') or ''}\nالرابط: {pg.get('url', '')}\n"
            if pg.get("description"): s += f"الوصف: {pg['description']}\n"
            if pg.get("headings"): s += "العناوين:\n" + "\n".join(pg["headings"][:80]) + "\n"
            for n, t in enumerate(pg.get("tables", [])[:10], 1): s += f"جدول {n}:\n" + "\n".join(" | ".join(r) for r in t[:200]) + "\n"
            if pg.get("emails"): s += "إيميلات: " + ", ".join(pg["emails"][:50]) + "\n"
            if pg.get("phones"): s += "أرقام: " + ", ".join(pg["phones"][:50]) + "\n"
            s += "النص:\n" + str(pg.get("text", ""))
            parts.append(s)
        return "\n\n".join(parts)
    with open(path, encoding="utf-8", errors="replace") as f: return f.read()

def ai_main(path, task, q):
    from datetime import datetime
    key = ai_key()
    if not key: print("✖ لا يوجد مفتاح Gemini محفوظ."); return 2
    model = ai_model()
    label, instr = AI_TASKS[task]
    text = ai_text_from(path)
    if not text.strip(): print("✖ الملف فارغ، لا يوجد ما ألخصه."); return 1
    CH = 150_000          # تقريباً ~40 ألف رمز لكل جزء
    chunks = [text[i:i + CH] for i in range(0, len(text), CH)][:12]
    if len(text) > CH * 12: print(f"⚠ النص طويل جداً ({len(text):,} حرف)؛ سأستخدم أول {CH*12:,} حرف فقط.")
    qline = f"\n\nسؤال المستخدم: {q}" if task == "ask" else ""
    print(f"🤖 {label} بواسطة {model}\n   الملف: {os.path.basename(path)} | الحجم: {len(text):,} حرف | الأجزاء: {len(chunks)}\n", flush=True)
    try:
        if len(chunks) == 1:
            result = gemini(f"{instr}{qline}\n\n----- المحتوى -----\n{chunks[0]}", model, key)
        else:
            notes = []
            for i, ch in enumerate(chunks, 1):
                if i > 1: __import__("time").sleep(2)   # تهدئة بسيطة لحدود الطلبات المجانية
                print(f"   ⏳ الجزء {i}/{len(chunks)}…", flush=True)
                notes.append(gemini(f"هذا الجزء {i} من {len(chunks)} من محتوى طويل. {instr}{qline}\nكن مختصراً واحتفظ بكل المعلومات المهمة.\n\n----- المحتوى -----\n{ch}", model, key))
            print("   🧩 أجمع الأجزاء في نتيجة واحدة…", flush=True)
            result = gemini(f"هذه نتائج جزئية من أجزاء نفس المحتوى. ادمجها في نتيجة واحدة متماسكة بدون تكرار. المهمة الأصلية: {instr}{qline}\n\n" +
                            "\n\n".join(f"--- نتيجة الجزء {i} ---\n{n}" for i, n in enumerate(notes, 1)), model, key)
    except RuntimeError as e:
        print(f"✖ {e}"); return 1
    print("=" * 40 + "\n" + result + "\n" + "=" * 40)
    base = re.sub(r"(-table\d+)?\.(json|txt|csv|md)$", "", os.path.basename(path))
    out = os.path.join(os.path.dirname(path), f"{base}-ai-{task}-{datetime.now().strftime('%H%M%S')}.md")
    with open(out, "w", encoding="utf-8") as f:
        f.write(f"# {label}\n\n- المصدر: {os.path.basename(path)}\n- النموذج: {model}\n" + (f"- السؤال: {q}\n" if task == "ask" else "") + f"\n{result}\n")
    print(f"\n💾 حُفظ في: {out}")
    return 0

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

# =================== مدير الملفات: جذران مسموحان (ذاكرة الهاتف + مجلد تيرمكس) ===================
HOME_R = os.path.realpath(HOME)
def roots():
    r = [("الذاكرة", shared_root()), ("تيرمكس", HOME_R)]
    return [(n, x) for n, x in r if x]

def in_roots(rp):
    return any(rp == x or rp.startswith(x + os.sep) for _, x in roots())

def fm_path(path, kind="any"):
    path = str(path or "").strip()
    if not path or "\x00" in path: raise ValueError("مسار فارغ")
    rp = os.path.realpath(path if os.path.isabs(path) else os.path.join(shared_root() or HOME_R, path))
    if not in_roots(rp): raise ValueError("المسار خارج الأماكن المسموحة (ذاكرة الهاتف ومجلد تيرمكس)")
    if kind == "dir" and not os.path.isdir(rp): raise ValueError("المجلد غير موجود")
    if kind == "file" and not os.path.isfile(rp): raise ValueError("الملف غير موجود")
    if kind == "exists" and not os.path.lexists(rp): raise ValueError("غير موجود: " + os.path.basename(rp))
    return rp

def fm_item(path):
    """مثل fm_path لكن لا يتبع الرابط الرمزي الأخير: حذف/نقل رابط يؤثر على الرابط نفسه لا على ما يشير إليه."""
    path = str(path or "").strip().rstrip("/")
    if not path or "\x00" in path or not os.path.isabs(path): raise ValueError("مسار غير صالح")
    parent = os.path.realpath(os.path.dirname(path)); rp = os.path.join(parent, os.path.basename(path))
    if os.path.basename(path) in ("", ".", "..") or not in_roots(parent): raise ValueError("المسار خارج الأماكن المسموحة (ذاكرة الهاتف ومجلد تيرمكس)")
    if not os.path.lexists(rp): raise ValueError("غير موجود: " + os.path.basename(rp))
    st_dir = os.path.join(HOME_R, "storage")
    if is_root(os.path.realpath(rp)) or rp == st_dir or parent == st_dir:
        raise ValueError("عنصر محمي (روابط الذاكرة التي أنشأها termux-setup-storage)")
    return rp

def fm_rel(p):
    for n, x in sorted(roots(), key=lambda t: -len(t[1])):
        if p == x: return n
        if p.startswith(x + os.sep): return n + "/" + os.path.relpath(p, x)
    return p

def fm_name(name):
    name = str(name or "").strip()
    if not RE_DIRNAME.match(name) or name in (".", ".."): raise ValueError("اسم غير صالح (بدون / ولا يزيد عن 80 حرفاً)")
    return name

def fm_free(dst):
    """اسم غير مستخدم: ملف.txt ← ملف (1).txt"""
    if not os.path.lexists(dst): return dst
    d, b = os.path.split(dst); stem, ext = os.path.splitext(b)
    if os.path.isdir(dst): stem, ext = b, ""
    i = 1
    while os.path.lexists(os.path.join(d, f"{stem} ({i}){ext}")): i += 1
    return os.path.join(d, f"{stem} ({i}){ext}")

def is_root(rp): return any(rp == x for _, x in roots())

def is_text(path, size):
    if size > EDIT_MAX: return False
    try:
        with open(path, "rb") as f: b = f.read(4096)
    except OSError: return False
    if b"\x00" in b: return False
    try: b.decode("utf-8"); return True
    except UnicodeDecodeError as e: return e.start > 4090   # حرف مقطوع في نهاية العينة
EDIT_MAX = 2_000_000
PROTECT = lambda rp: rp in (os.path.realpath(__file__), os.path.realpath(SECRET), os.path.realpath(CODE_SECRET), os.path.realpath(CFG))

def fm_list(d0, hidden=False, sort="name"):
    dirs, fl = [], []
    try:
        with os.scandir(d0) as it:
            for e in it:
                if e.name.startswith(".") and not hidden: continue
                try:
                    st = e.stat()
                    if e.is_dir(): dirs.append({"n": e.name, "m": int(st.st_mtime), "dir": True})
                    else:
                        fl.append({"n": e.name, "s": st.st_size, "m": int(st.st_mtime), "a": e.name.lower().endswith(ARCH)})
                except OSError: pass
    except OSError as e: raise ValueError(f"لا يمكن فتح المجلد: {e.strerror}")
    key = {"name": lambda x: x["n"].lower(), "date": lambda x: -x["m"], "size": lambda x: -x.get("s", 0)}.get(sort, lambda x: x["n"].lower())
    dirs.sort(key=key if sort != "size" else (lambda x: x["n"].lower())); fl.sort(key=key)
    return dirs[:2000], fl[:3000]

def fm_op(op, d):
    """ينفّذ عمليات مدير الملفات ويعيد dict."""
    if op == "list":
        d0 = fm_path(d.get("path") or (shared_root() or HOME_R), "dir")
        dirs, fl = fm_list(d0, bool(d.get("hidden")), d.get("sort", "name"))
        return {"path": d0, "rel": fm_rel(d0), "root": is_root(d0), "dirs": dirs, "files": fl, "writable": os.access(d0, os.W_OK),
                "roots": [{"n": n, "p": x} for n, x in roots()], "noperm": shared_root() is None}
    if op in ("copy", "move"):
        dest = fm_path(d.get("dest"), "dir"); done, errs = 0, []
        for it in (d.get("items") or [])[:500]:
            try:
                src = fm_item(it)
                if is_root(src) or PROTECT(os.path.realpath(src)): raise ValueError("لا يمكن نقل/نسخ هذا العنصر")
                if os.path.isdir(src) and not os.path.islink(src) and (dest == src or dest.startswith(src + os.sep)): raise ValueError("لا يمكن وضع مجلد داخل نفسه")
                tgt = os.path.join(dest, os.path.basename(src))
                if op == "move" and os.path.dirname(src) == dest: continue
                tgt = fm_free(tgt)
                if op == "copy": (shutil.copytree(src, tgt, symlinks=True) if os.path.isdir(src) and not os.path.islink(src) else shutil.copy2(src, tgt, follow_symlinks=False))
                else: shutil.move(src, tgt)
                done += 1
            except (ValueError, OSError, shutil.Error) as e: errs.append(f"{os.path.basename(str(it))}: {e}")
        return {"ok": True, "done": done, "errors": errs}
    if op == "delete":
        done, errs = 0, []
        for it in (d.get("items") or [])[:500]:
            try:
                rp = fm_item(it)
                if is_root(rp) or PROTECT(os.path.realpath(rp)) or rp in (os.path.join(HOME_R, "storage"),): raise ValueError("عنصر محمي لا يُحذف")
                if os.path.isdir(rp) and not os.path.islink(rp): shutil.rmtree(rp)
                else: os.remove(rp)
                done += 1
            except (ValueError, OSError) as e: errs.append(f"{os.path.basename(str(it))}: {e}")
        return {"ok": True, "done": done, "errors": errs}
    if op == "rename":
        src = fm_item(d.get("path"))
        if is_root(src) or PROTECT(os.path.realpath(src)): raise ValueError("عنصر محمي")
        tgt = os.path.join(os.path.dirname(src), fm_name(d.get("name")))
        if os.path.lexists(tgt): raise ValueError("يوجد عنصر بهذا الاسم")
        os.rename(src, tgt); return {"ok": True, "path": tgt}
    if op in ("mkdir", "newfile"):
        parent = fm_path(d.get("path"), "dir"); tgt = os.path.join(parent, fm_name(d.get("name")))
        if os.path.lexists(tgt): raise ValueError("يوجد عنصر بهذا الاسم")
        if op == "mkdir": os.makedirs(tgt)
        else: open(tgt, "x", encoding="utf-8").close()
        return {"ok": True, "path": tgt}
    if op == "read":
        f = fm_path(d.get("path"), "file"); s = os.path.getsize(f)
        if s > EDIT_MAX: raise ValueError(f"الملف كبير ({human(s)})، المحرر يفتح حتى {human(EDIT_MAX)}")
        if not is_text(f, s): raise ValueError("هذا ليس ملفاً نصياً (صورة أو فيديو أو ملف ثنائي)")
        with open(f, encoding="utf-8", errors="replace", newline="") as fh: return {"path": f, "rel": fm_rel(f), "text": fh.read(), "m": os.path.getmtime(f)}
    if op == "write":
        f = fm_path(d.get("path"), "file"); txt = str(d.get("text", ""))
        if PROTECT(f): raise ValueError("هذا الملف محمي من التعديل داخل اللوحة")
        if len(txt.encode("utf-8")) > EDIT_MAX: raise ValueError("النص أكبر من الحد المسموح")
        if d.get("m") and abs(os.path.getmtime(f) - float(d["m"])) > 0.001 and not d.get("force"):
            return {"conflict": True}
        tmp = f + ".panel-tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as fh: fh.write(txt)
        try: shutil.copymode(f, tmp)
        except OSError: pass
        os.replace(tmp, f); return {"ok": True, "m": os.path.getmtime(f), "size": os.path.getsize(f)}
    if op == "info":
        f = fm_path(d.get("path"), "exists"); st = os.stat(f); total, n = st.st_size, 1
        if os.path.isdir(f):
            total = n = 0
            for dp, dn, fn in os.walk(f):
                for x in fn:
                    try: total += os.lstat(os.path.join(dp, x)).st_size; n += 1
                    except OSError: pass
        import time
        return {"rel": fm_rel(f), "path": f, "size": human(total), "count": n, "dir": os.path.isdir(f), "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))}
    raise ValueError("عملية غير معروفة")

class Missing(ValueError):
    def __init__(s, tool, msg): super().__init__(msg); s.tool = tool

# =================== أداة التحميل yt-dlp ===================
QUAL = {"best": None, "1080": 1080, "720": 720, "480": 480, "360": 360}
RE_TIME = re.compile(r"^\d{1,2}(:\d{1,2}){0,2}$")

def parse_urls(raw):
    urls = []
    for u in re.split(r"\s+", str(raw or "").strip()):
        if not u: continue
        if not u.startswith(("http://", "https://")): u = "https://" + u
        if not RE_URL.match(u): raise ValueError(f"رابط غير صالح: {u[:60]}")
        urls.append(u)
    urls = list(dict.fromkeys(urls))
    if not urls: raise ValueError("ضع رابط الفيديو أولاً")
    if len(urls) > 50: raise ValueError("الحد الأقصى 50 رابطاً في الطابور")
    return urls

def ytdlp_cmd(p):
    urls = parse_urls(p.get("urls") or p.get("url"))
    mode = p.get("mode")
    ff = shutil.which("ffmpeg") is not None
    base = ["yt-dlp", "--newline", "--yes-playlist" if p.get("pl") else "--no-playlist"]
    if mode in ("info", "formats"):
        extra = ["-F"] if mode == "formats" else ["--no-warnings",
                 "--print", "العنوان: %(title)s", "--print", "القناة: %(uploader)s",
                 "--print", "المدة: %(duration_string)s", "--print", "المشاهدات: %(view_count)s",
                 "--print", "تاريخ النشر: %(upload_date)s", "--print", "الرابط: %(webpage_url)s"]
        return base + extra + ["--"] + urls
    dest = safe_dir(p.get("dest") or default_dl())
    out = ["-P", dest, "-o", "%(title).150B [%(id)s].%(ext)s"]
    embed = ["--embed-metadata", "--embed-thumbnail"] if (p.get("embed") and ff) else []
    h = QUAL.get(str(p.get("q", "best")), None)
    def vfmt():
        if ff:
            return ["-f", "bv*+ba/b" if h is None else f"bv*[height<={h}]+ba/b[height<={h}]", "--merge-output-format", "mp4"]
        return ["-f", "b" if h is None else f"b[height<={h}]/b"]
    if mode == "video":
        extra = vfmt() + (embed if ff else [])
    elif mode == "clip":
        if not ff: raise Missing("ffmpeg", "قص المقاطع يحتاج ffmpeg")
        s, e = str(p.get("start", "")).strip(), str(p.get("end", "")).strip()
        if not (RE_TIME.match(s) and RE_TIME.match(e)): raise ValueError("اكتب البداية والنهاية مثل 1:30 و 2:45")
        extra = vfmt() + ["--download-sections", f"*{s}-{e}"]
    elif mode == "mp3":
        if not ff: raise Missing("ffmpeg", "تحويل الصوت إلى MP3 يحتاج ffmpeg")
        extra = ["-x", "--audio-format", "mp3", "--audio-quality", "0"] + embed
    elif mode == "subs":
        extra = ["--skip-download", "--write-subs", "--write-auto-subs", "--sub-langs", "ar,en"] + (["--convert-subs", "srt"] if ff else [])
    elif mode == "thumb":
        extra = ["--skip-download", "--write-thumbnail"] + (["--convert-thumbnails", "jpg"] if ff else [])
    else:
        raise ValueError("نوع تحميل غير معروف")
    return base + out + extra + ["--"] + urls

def default_dl():
    root = shared_root()
    if not root: return ""
    c = cfg_load().get("dest")
    if c:
        try: return safe_dir(c)
        except ValueError: pass
    d = os.path.join(root, "Download")
    return d if os.path.isdir(d) else root

# =================== إعدادات + إشعارات + منع السكون ===================
CFG = os.path.join(HOME, ".config", "termux-panel.json")
BTNS = os.path.join(HOME, "panel-buttons.json")
SELF = [sys.executable, "-u", os.path.abspath(__file__)]
LONG = {"yt", "scrape", "ai", "fast", "hosts", "services", "update", "install", "ytinstall", "speed", "largest", "findf", "zip", "unzip"}
PKG = {"dig": "dnsutils"}

def cfg_load():
    try:
        with open(CFG, encoding="utf-8") as f: return json.load(f)
    except Exception: return {}

def cfg_save(upd):
    c = cfg_load(); c.update(upd)
    os.makedirs(os.path.dirname(CFG), exist_ok=True)
    with open(CFG, "w", encoding="utf-8") as f: json.dump(c, f, ensure_ascii=False, indent=1)

def notify(title, text):
    if shutil.which("termux-notification"):
        try: subprocess.Popen(["termux-notification", "--title", title, "--content", text, "--id", "termux-panel"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception: pass

WAKE = [0]
def wake(on):
    with LOCK:
        WAKE[0] += 1 if on else -1
        edge = (WAKE[0] == 1) if on else (WAKE[0] == 0)
    cmd = "termux-wake-lock" if on else "termux-wake-unlock"
    if edge and shutil.which(cmd):
        try: subprocess.Popen([cmd], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception: pass

def safe_file(path):
    return fm_path(path, "file")

RE_DOMAIN = re.compile(r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
def domain(p):
    v = re.sub(r"^[a-z]+://", "", str(p.get("domain", "")).strip().lower()).split("/")[0].split(":")[0]
    if not RE_DOMAIN.match(v): raise ValueError("اكتب اسم موقع صالحاً مثل example.com")
    return v

DNS_TYPES = ("A", "AAAA", "MX", "TXT", "NS", "CNAME")
def dns_cmd(p):
    t = str(p.get("type", "A")).upper()
    if t not in DNS_TYPES: raise ValueError("نوع سجل غير معروف")
    return ["dig", "+noall", "+answer", "+time=3", "+tries=2", domain(p), t]

ARCH = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2")

# =================== أزراري الخاصة ===================
EXAMPLE_BTNS = [
  {"title": "Ping جوجل", "hint": "مثال: أمر كقائمة كلمات", "cmd": ["ping", "-c", "3", "google.com"]},
  {"title": "Ping الهدف", "hint": "يستخدم خانة الهدف في قسم الشبكة", "cmd": ["ping", "-c", "3", "{target}"]},
  {"title": "مساحة الذاكرة", "hint": "مثال: أمر نصي كما تكتبه في تيرمكس", "cmd": "df -h ~/storage/shared 2>/dev/null || df -h ~"},
  {"title": "تنظيف الكاش", "hint": "مثال: زر يطلب تأكيداً", "cmd": "pkg clean && apt autoremove -y", "confirm": True}
]
def custom_buttons():
    try:
        with open(BTNS, encoding="utf-8") as f: data = json.load(f)
    except FileNotFoundError: return [], None
    except Exception as e: return [], f"خطأ في ملف الأزرار: {e}"
    out = [b for b in data if isinstance(b, dict) and b.get("title") and isinstance(b.get("cmd"), (str, list))] if isinstance(data, list) else []
    return out, (None if isinstance(data, list) else "الملف يجب أن يكون قائمة [ ... ]")

def custom_cmd(i, p):
    btns, _ = custom_buttons()
    if not (0 <= i < len(btns)): raise ValueError("الزر غير موجود، أعد تحميل اللوحة")
    cmd = btns[i]["cmd"]
    if isinstance(cmd, str):
        if "{target}" in cmd: cmd = cmd.replace("{target}", shlex.quote(target(p)))
        return sh(cmd)
    return [str(x).replace("{target}", target(p)) if "{target}" in str(x) else str(x) for x in cmd]

def file_entries(d0):
    dirs, fl = [], []
    try:
        with os.scandir(d0) as it:
            for e in it:
                if e.name.startswith("."): continue
                try:
                    if e.is_dir(): dirs.append(e.name)
                    elif e.is_file():
                        s = e.stat(); fl.append({"n": e.name, "s": s.st_size, "m": int(s.st_mtime), "a": e.name.lower().endswith(ARCH)})
                except OSError: pass
    except OSError: pass
    return sorted(dirs, key=str.lower)[:500], sorted(fl, key=lambda x: -x["m"])[:300]

def human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024: return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"

# =================== أدوات بايثون مدمجة (تعمل كعملية منفصلة لعرض التقدم) ===================
def tools_main(name, args):
    import time, socket, ssl, http.client, heapq, zipfile, tarfile
    from urllib.request import Request, urlopen
    UA = {"User-Agent": "Mozilla/5.0 termux-panel"}
    if name == "pubip":
        for u in ("https://ipinfo.io/json", "https://ipapi.co/json/"):
            try:
                d = json.load(urlopen(Request(u, headers=UA), timeout=10))
                rows = [("IP العام", d.get("ip")), ("المدينة", d.get("city")), ("المنطقة", d.get("region")),
                        ("الدولة", d.get("country") or d.get("country_name")), ("المزوّد", d.get("org")), ("المنطقة الزمنية", d.get("timezone"))]
                for k, v in rows: print(f"{k:<16} {v or '-'}")
                print(f"\n(المصدر: {u.split('/')[2]})  هذا عنوانك كما يراه الإنترنت، وليس عنوانك داخل الواي فاي.")
                return 0
            except Exception as e: print(f"✖ {u.split('/')[2]}: {e}")
        return 1
    if name == "speed":
        H = "speed.cloudflare.com"
        print("قياس السرعة عبر Cloudflare (يستهلك حوالي 35 ميجابايت)\n")
        c = http.client.HTTPSConnection(H, timeout=20)
        lat = []
        for _ in range(6):
            t = time.perf_counter(); c.request("GET", "/__down?bytes=0", headers=UA); c.getresponse().read(); lat.append((time.perf_counter() - t) * 1000)
        lat = sorted(lat[1:])
        print(f"زمن الاستجابة (Ping): {lat[len(lat)//2]:.0f} ms   (أفضل {lat[0]:.0f} ms)\n")
        c.request("GET", "/__down?bytes=25000000", headers=UA); r = c.getresponse()
        got, t0, last = 0, time.perf_counter(), time.perf_counter()
        while (b := r.read(65536)):
            got += len(b); now = time.perf_counter()
            if now - last >= 1: print(f"  تحميل… {got/1e6:5.1f} MB  {got*8/(now-t0)/1e6:6.1f} Mbps"); last = now
            if now - t0 > 15: break
        down = got * 8 / (time.perf_counter() - t0) / 1e6
        c.close(); c = http.client.HTTPSConnection(H, timeout=30)
        body = os.urandom(8_000_000)
        t0 = time.perf_counter(); c.request("POST", "/__up", body=body, headers=dict(UA, **{"Content-Type": "application/octet-stream"})); c.getresponse().read()
        up = len(body) * 8 / (time.perf_counter() - t0) / 1e6
        print(f"\n⬇ التحميل: {down:.1f} Mbps\n⬆ الرفع:   {up:.1f} Mbps")
        print("\nللمقارنة: 5 Mbps تكفي فيديو HD، و25 Mbps تكفي 4K.")
        return 0
    if name == "ssl":
        d = args[0]
        ctx = ssl.create_default_context()
        try:
            with socket.create_connection((d, 443), timeout=8) as s, ctx.wrap_socket(s, server_hostname=d) as t:
                cert, ver, ciph = t.getpeercert(), t.version(), t.cipher()[0]
        except ssl.SSLCertVerificationError as e:
            print(f"⚠ الشهادة غير موثوقة: {e.verify_message}"); return 1
        except Exception as e:
            print(f"✖ تعذّر الاتصال بـ {d}:443 → {e}"); return 1
        g = lambda k: ", ".join(v for t in cert.get(k, ()) for kk, v in t if kk in ("commonName", "organizationName"))
        left = int((ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) // 86400)
        print(f"الموقع:        {d}\nصادرة لـ:      {g('subject')}\nالجهة المُصدرة: {g('issuer')}")
        print(f"تبدأ:          {cert['notBefore']}\nتنتهي:         {cert['notAfter']}")
        print(f"متبقٍ:          {left} يوماً " + ("✔" if left > 14 else "⚠ قريبة من الانتهاء"))
        print(f"البروتوكول:    {ver} | {ciph}")
        sans = [v for k, v in cert.get("subjectAltName", ()) if k == "DNS"]
        print(f"تغطي أيضاً:    {', '.join(sans[:12])}" + (f" (+{len(sans)-12})" if len(sans) > 12 else ""))
        return 0
    if name in ("largest", "findf"):
        top, n, total, hits, q = [], 0, 0, 0, (args[1].lower() if name == "findf" else "")
        base = args[0]
        print(("أبحث عن «%s» في " % args[1] if q else "أفحص ") + base + "\n")
        for dp, dn, fn in os.walk(base):
            dn[:] = [x for x in dn if not x.startswith(".")]
            for f in fn:
                p = os.path.join(dp, f); n += 1
                if q:
                    if q in f.lower():
                        hits += 1
                        if hits <= 300: print("  " + os.path.relpath(p, base))
                    continue
                try: s = os.path.getsize(p)
                except OSError: continue
                total += s
                if len(top) < 20: heapq.heappush(top, (s, p))
                elif s > top[0][0]: heapq.heapreplace(top, (s, p))
                if n % 5000 == 0: print(f"  … {n} ملف")
        if q: print(f"\nوُجد {hits} ملفاً من أصل {n}" + (" (عُرض أول 300)" if hits > 300 else "")); return 0
        print(f"عدد الملفات: {n} | الحجم الكلي: {human(total)}\n\nأكبر 20 ملفاً:")
        for s, p in sorted(top, reverse=True): print(f"  {human(s):>10}  {os.path.relpath(p, base)}")
        return 0
    if name == "zip":
        src = args[0].rstrip("/"); out = src + ".zip"; i = 1
        while os.path.exists(out): out = f"{src}-{i}.zip"; i += 1
        n = 0
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            if os.path.isfile(src): z.write(src, os.path.basename(src)); n = 1
            for dp, dn, fn in ([] if os.path.isfile(src) else os.walk(src)):
                for f in fn:
                    p = os.path.join(dp, f); z.write(p, os.path.relpath(p, os.path.dirname(src))); n += 1
                    if n <= 50 or n % 200 == 0: print(f"  + {os.path.relpath(p, src)}")
        print(f"\n✔ ضُغط {n} ملفاً في:\n  {out}  ({human(os.path.getsize(out))})"); return 0
    if name == "unzip":
        f = args[0]; low = f.lower()
        stem = f[:-len(next(e for e in sorted(ARCH, key=len, reverse=True) if low.endswith(e)))]
        out = stem; i = 1
        while os.path.exists(out): out = f"{stem}-{i}"; i += 1
        os.makedirs(out); real = os.path.realpath(out)
        if low.endswith(".zip"):
            with zipfile.ZipFile(f) as z:
                names = z.namelist()
                for m in names:
                    if not os.path.realpath(os.path.join(out, m)).startswith(real + os.sep): print(f"تخطّيت مساراً خطيراً: {m}"); return 1
                z.extractall(out)
        else:
            with tarfile.open(f) as t:
                names = t.getnames()
                try: t.extractall(out, filter="data")
                except TypeError: print("نسخة بايثون قديمة، حدّثها"); return 1
        for m in names[:50]: print("  " + m)
        print(f"\n✔ فُك {len(names)} عنصراً إلى:\n  {out}"); return 0
    if name == "share_setup":
        b = os.path.join(HOME, "bin"); os.makedirs(b, exist_ok=True)
        fpath = os.path.join(b, "termux-url-opener")
        if os.path.exists(fpath) and "termux-panel" not in open(fpath, encoding="utf-8", errors="replace").read():
            os.replace(fpath, fpath + ".bak"); print(f"نسخة احتياطية من الملف القديم: {fpath}.bak")
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(f'#!{shutil.which("bash") or "/data/data/com.termux/files/usr/bin/bash"}\n# termux-panel\nexec "{sys.executable}" "{os.path.abspath(__file__)}" --share "$1"\n')
        os.chmod(fpath, 0o755)
        c = cfg_load()
        print(f"✔ تم تفعيل المشاركة.\n\nالآن من تطبيق يوتيوب: مشاركة ← Termux\nفيبدأ التحميل وحده ({'صوت MP3' if c.get('share_mode') == 'mp3' else 'فيديو'}) إلى:\n  {rel(default_dl()) if shared_root() else 'مجلد التنزيل'}")
        return 0
    print("أداة غير معروفة"); return 1

def share_main(url):
    c = cfg_load()
    try:
        argv = ytdlp_cmd({"urls": url, "mode": "mp3" if c.get("share_mode") == "mp3" else "video",
                          "q": c.get("q", "best"), "embed": c.get("embed", True), "dest": default_dl()})
    except Exception as e:
        print(f"✖ {e}"); rc = 1
    else:
        print(f"⬇ لوحة تيرمكس: أحمّل إلى {rel(argv[argv.index('-P') + 1])}\n", flush=True)
        rc = subprocess.call(argv)
        notify("لوحة تيرمكس", "✔ انتهى التحميل" if rc == 0 else "✖ فشل التحميل")
    try: input("\nاضغط Enter للإغلاق")
    except EOF_ERRORS: pass
    return rc
EOF_ERRORS = (EOFError, KeyboardInterrupt)

def find_q(p):
    q = str(p.get("q", "")).strip()
    if not (1 <= len(q) <= 100) or "\n" in q: raise ValueError("اكتب كلمة للبحث")
    return q
def zip_src(p):
    d = fm_path(p.get("path"), "exists")
    if is_root(d): raise ValueError("ادخل مجلداً محدداً أولاً، لا يمكن ضغط الجذر كله")
    return d
def arch_file(p):
    f = safe_file(p.get("file"))
    if not f.lower().endswith(ARCH): raise ValueError("ليس ملفاً مضغوطاً مدعوماً")
    return f

# كل زر: (القسم، العنوان، الشرح، الأداة المطلوبة، دالة بناء الأمر)
CODE_SECRET = os.path.join(HOME, ".config", "termux-panel-code-key.json")
CODE_DIR = os.path.join(HOME, "panel-code")

def code_key():
    try:
        with open(CODE_SECRET, encoding="utf-8") as f: return str(json.load(f).get("key", ""))
    except (OSError, ValueError): return ""

def code_key_save(k):
    os.makedirs(os.path.dirname(CODE_SECRET), exist_ok=True)
    if os.path.exists(CODE_SECRET): os.remove(CODE_SECRET)
    if k:
        fd = os.open(CODE_SECRET, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f: json.dump({"key": k}, f)

def code_path(lang): return os.path.join(CODE_DIR, "task.sh" if lang == "bash" else "task.py")

def notrack(prompt, key):
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError, URLError
    base = os.environ.get("NOTRACK_BASE", "https://api.notrack.ai/v1")
    body = json.dumps({"model": "notrack-uncensored", "messages": [{"role": "user", "content": prompt}]}).encode()
    try:
        r = urlopen(Request(base + "/chat/completions", data=body, headers={"Content-Type": "application/json", "Authorization": "Bearer " + key, "User-Agent": "termux-panel"}), timeout=180)
        return json.load(r)["choices"][0]["message"]["content"].strip()
    except HTTPError as e:
        raise RuntimeError(f"خطأ {e.code} من NoTrack: " + e.read().decode(errors="replace")[:300])
    except URLError as e:
        raise RuntimeError(f"تعذر الاتصال بـ NoTrack: {e.reason}")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise RuntimeError("رد غير متوقع من NoTrack")

def code_generate(d):
    if not code_key(): raise ValueError("احفظ مفتاح البرمجة أولاً")
    lang = "bash" if d.get("lang") == "bash" else "python"
    req = str(d.get("prompt", "")).strip()
    if not req: raise ValueError("اكتب طلبك أولاً")
    q = (f"أنت مساعد برمجة داخل Termux على أندرويد. اكتب سكربت {lang} كاملاً ينفذ الطلب. "
         "أرجع الكود فقط بدون شرح. لا تستخدم input() ولا أي إدخال تفاعلي.\nالطلب: " + req)
    if d.get("code"): q += "\n\nالكود الحالي:\n" + str(d["code"])[:30000]
    if d.get("output"): q += "\n\nنتيجة تشغيله (أصلح المشكلة):\n" + str(d["output"])[-6000:]
    key = code_key()
    text = notrack(q, key) if key.startswith("sk-") else gemini(q, ai_model(), key)
    fence = chr(96) * 3
    m = re.search(fence + r"[\w+-]*\n(.*?)" + fence, text, re.S)
    return (m.group(1) if m else text).strip() + "\n"

def code_run(p):
    lang = "bash" if p.get("lang") == "bash" else "python"
    text = str(p.get("code", ""))
    if not text.strip(): raise ValueError("لا يوجد كود للتشغيل")
    os.makedirs(CODE_DIR, exist_ok=True)
    path = code_path(lang)
    with open(path, "w", encoding="utf-8") as f: f.write(text)
    return ["bash", path] if lang == "bash" else [sys.executable, path]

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
 "pubip":   ("net", "IP العام والمزوّد", "عنوانك كما يراه الإنترنت", None,
             lambda p: SELF + ["--tool", "pubip"]),
 "speed":   ("net", "قياس السرعة", "تحميل ورفع و Ping (~35MB)", None,
             lambda p: SELF + ["--tool", "speed"]),
 "dns":     ("hidden", "DNS", "", None, dns_cmd),
 "ssl":     ("hidden", "SSL", "", None, lambda p: SELF + ["--tool", "ssl", domain(p)]),
 "largest": ("hidden", "أكبر الملفات", "", None, lambda p: SELF + ["--tool", "largest", fm_path(p.get("path"), "dir")]),
 "findf":   ("hidden", "بحث عن ملف", "", None, lambda p: SELF + ["--tool", "findf", fm_path(p.get("path"), "dir"), find_q(p)]),
 "zip":     ("hidden", "ضغط", "", None, lambda p: SELF + ["--tool", "zip", zip_src(p)]),
 "unzip":   ("hidden", "فك الضغط", "", None, lambda p: SELF + ["--tool", "unzip", arch_file(p)]),
 "share_setup": ("hidden", "تفعيل المشاركة", "", None, lambda p: SELF + ["--tool", "share_setup"]),
 "install": ("hidden", "تثبيت", "", None,
             lambda p: ["pkg", "install", "-y", (lambda v: v if RE_PKG.match(v) else (_ for _ in ()).throw(ValueError("اسم حزمة غير صالح")))(str(p.get("pkg", "")))]),
 "scrape":  ("hidden", "سحب", "", None, scrape_cmd),
 "code":    ("hidden", "مساعد البرمجة", "", None, code_run),
 "ai":      ("hidden", "تلخيص بالذكاء الاصطناعي", "", None, ai_cmd),
 "yt":      ("hidden", "تحميل", "", None, ytdlp_cmd),
 "ytinstall": ("hidden", "تثبيت yt-dlp", "", None, lambda p: [sys.executable, "-m", "pip", "install", "-U", "yt-dlp"]),
 "script":  ("hidden", "سكربت", "", None,
             lambda p: (lambda f: ["python", "-u", f] if f.endswith(".py") else ["bash", f])(script_path(p))),
}
if ALLOW_SHELL:
    ACTIONS["shell"] = ("hidden", "أمر حر", "", None, lambda p: sh(str(p.get("cmd", "")).strip() or "true"))

def resolve(aid):
    if aid.startswith("c:") and aid[2:].isdigit():
        i = int(aid[2:]); cb, _ = custom_buttons()
        return ("custom", cb[i]["title"] if i < len(cb) else "زر", "", None, lambda p: custom_cmd(i, p))
    return ACTIONS.get(aid)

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
            cb, cerr = custom_buttons(); cfg = cfg_load()
            root = shared_root(); dl = default_dl() or None
            return self.send(200, dict(buttons=btns, scripts=files("scripts"), scraped=files("scraped")[:30], dir=SCRIPTS, sdir=scrape_dir(), sdrel=fm_rel(scrape_dir()), shell=ALLOW_SHELL,
                                       tools={t: shutil.which(t) is not None for t in ("yt-dlp", "ffmpeg", "termux-notification")},
                                       custom=[dict(id=f"c:{i}", title=str(b["title"]), hint=str(b.get("hint", "")), confirm=bool(b.get("confirm"))) for i, b in enumerate(cb)],
                                       cerr=cerr, btns=BTNS, cfg={k: cfg.get(k) for k in ("q", "embed", "share_mode")},
                                       ai=dict(key=bool(ai_key()), env=bool(os.environ.get("GEMINI_API_KEY")), model=ai_model(), models=list(AI_MODELS)),
                                       dl=(dl if dl and os.path.isdir(dl) else root), dlrel=(rel(dl if dl and os.path.isdir(dl) else root) if root else None)))
        if r == "/api/dirs" and d.get("any"):
            try: d0 = fm_path(d.get("path") or SCRAPED, "dir")
            except ValueError: d0 = HOME_R
            subs, _ = file_entries(d0)
            return self.send(200, {"path": d0, "rel": fm_rel(d0), "root": is_root(d0), "dirs": subs, "writable": os.access(d0, os.W_OK),
                                   "roots": [{"n": n, "p": x} for n, x in roots()]})
        if r == "/api/fm":
            try: return self.send(200, fm_op(str(d.get("op", "")), d))
            except (ValueError, OSError) as e: return self.send(400, {"error": str(e)})
        if r == "/api/dirs":
            root = shared_root()
            if not root: return self.send(200, {"noperm": True})
            try: d0 = safe_dir(d.get("path"))
            except ValueError: d0 = root
            subs, fl = file_entries(d0)
            res = {"path": d0, "rel": rel(d0), "root": d0 == root, "dirs": subs, "writable": os.access(d0, os.W_OK)}
            if d.get("files"): res["files"] = fl
            return self.send(200, res)
        if r == "/api/fileop":
            try:
                f, op = safe_file(d.get("file")), d.get("op")
                if op == "delete": os.remove(f); return self.send(200, {"ok": True})
                if op in ("open", "share"):
                    if not shutil.which("termux-open"): raise ValueError("termux-open غير متاح (يعمل داخل تيرمكس فقط)")
                    subprocess.Popen(["termux-open"] + (["--send"] if op == "share" else []) + ["--", f], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return self.send(200, {"ok": True})
                raise ValueError("عملية غير معروفة")
            except (ValueError, OSError) as e: return self.send(400, {"error": str(e)})
        if r == "/api/config":
            try:
                upd = {}
                if "dest" in d: upd["dest"] = safe_dir(d["dest"])
                if "sdest" in d:
                    sd = fm_path(d["sdest"], "dir")
                    if not os.access(sd, os.W_OK): raise ValueError("لا يمكن الحفظ في هذا المجلد")
                    upd["sdest"] = sd
                if d.get("q") in QUAL: upd["q"] = d["q"]
                if "embed" in d: upd["embed"] = bool(d["embed"])
                if d.get("share_mode") in ("video", "mp3"): upd["share_mode"] = d["share_mode"]
                if d.get("model") in AI_MODELS: upd["model"] = d["model"]
                cfg_save(upd); return self.send(200, {"ok": True})
            except (ValueError, OSError) as e: return self.send(400, {"error": str(e)})
        if r == "/api/codekey":
            k = str(d.get("key", "")).strip()
            if k and not re.match(r"^[A-Za-z0-9_.\-]{20,300}$", k): return self.send(400, {"error": "شكل المفتاح غير صحيح"})
            try: code_key_save(k); return self.send(200, {"ok": True})
            except OSError as e: return self.send(400, {"error": str(e)})
        if r == "/api/code":
            try: return self.send(200, {"code": code_generate(d)})
            except (ValueError, RuntimeError, OSError) as e: return self.send(400, {"error": str(e)})
        if r == "/api/codestate": return self.send(200, {"key": bool(code_key())})
        if r == "/api/aikey":
            k = str(d.get("key", "")).strip()
            if k and not re.match(r"^[A-Za-z0-9_.\-]{20,300}$", k): return self.send(400, {"error": "شكل المفتاح غير صحيح (انسخه كاملاً بدون مسافات)"})
            try: ai_key_save(k); return self.send(200, {"ok": True, "saved": bool(k)})
            except OSError as e: return self.send(400, {"error": str(e)})
        if r == "/api/btn_example":
            if not os.path.exists(BTNS):
                with open(BTNS, "w", encoding="utf-8") as f: json.dump(EXAMPLE_BTNS, f, ensure_ascii=False, indent=2)
            return self.send(200, {"ok": True, "path": BTNS})
        if r == "/api/mkdir":
            try:
                parent = fm_path(d.get("path"), "dir") if d.get("any") else safe_dir(d.get("path")); name = str(d.get("name", "")).strip()
                if not RE_DIRNAME.match(name) or name in (".", "..") or name.startswith("."): raise ValueError("اسم مجلد غير صالح")
                os.makedirs(os.path.join(parent, name), exist_ok=True)
                return self.send(200, {"path": os.path.join(parent, name)})
            except (ValueError, OSError) as e: return self.send(400, {"error": str(e)})
        if r == "/api/preview":
            try: return self.send(200, {"cmd": shlex.join(resolve(str(d.get("action")))[4](d.get("params", {})))})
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
        aid = str(d.get("action", "")); a = resolve(aid)
        if not a: return self.send(400, {"error": "زر غير معروف"})
        try: argv = a[4](d.get("params", {}))
        except Missing as e: return self.send(400, {"error": str(e), "missing": e.tool})
        except Exception as e: return self.send(400, {"error": str(e)})
        try:
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 cwd=HOME, env=dict(os.environ, PYTHONUNBUFFERED="1", TERM="dumb"), start_new_session=True)
        except FileNotFoundError:
            return self.send(400, {"error": f"الأداة {argv[0]} غير مثبتة", "missing": PKG.get(argv[0], argv[0])})
        import time
        job, t0, long_ = secrets.token_hex(6), time.time(), (aid in LONG or aid.startswith("c:"))
        if long_: wake(True)
        with LOCK: JOBS[job] = p
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8"); self.send_header("X-Job", job); self.end_headers()
        try:
            self.wfile.write(f"$ {shlex.join(argv)}\n".encode()); self.wfile.flush()
            while (c := os.read(p.stdout.fileno(), 4096)):
                self.wfile.write(c); self.wfile.flush()
            rc = p.wait()
            self.wfile.write(f"\n__EXIT__{rc}\n".encode())
        except (BrokenPipeError, ConnectionResetError):
            try: os.killpg(p.pid, signal.SIGTERM)
            except Exception: pass
        finally:
            with LOCK: JOBS.pop(job, None)
            if long_: wake(False)
            rc = p.wait()
            if time.time() - t0 > 15:
                notify("لوحة تيرمكس", f"{a[1]}: " + ("✔ انتهى" if rc == 0 else "■ أُوقف" if rc < 0 else f"✖ فشل (رمز {rc})"))


# =================== أداة سحب البيانات (Scraper) ===================
def scraper_main(url, mode, what, pages, find, task="-"):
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
        if u.rstrip("/") in seen: continue
        seen.add(u.rstrip("/"))
        try:
            final, ctype, html = fetch(u)
        except HTTPError as e:
            print(f"✖ {u}  → خطأ {e.code}" + ("  (الموقع يرفض الطلب، قد يكون محمياً)" if e.code in (401, 403, 429, 503) else "")); continue
        except Exception as e:
            print(f"✖ {u}  → {getattr(e, 'reason', e)}"); continue
        if "html" not in ctype:
            print(f"•  {u}  (ليس صفحة HTML: {ctype})"); continue
        if final != u and final.rstrip("/") in seen and len(seen) > 1: continue
        seen.add(final.rstrip("/"))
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
                if host(l) == start_host and l.rstrip("/") not in seen and not re.search(r"\.(jpg|jpeg|png|gif|webp|svg|pdf|zip|mp4|mp3|css|js)(\?|$)", l, re.I):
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

    SCRAPED = scrape_dir()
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
    if task in AI_TASKS and task != "ask":
        print("\n" + "-" * 40, flush=True)
        return ai_main(os.path.join(SCRAPED, name + ".json"), task, "-")
    return 0

PAGE = r"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>لوحة تيرمكس</title>
<style>
:root{--bg:#0d1117;--c:#161b22;--l:#30363d;--t:#e6edf3;--m:#8b949e;--g:#2ea043;--r:#f85149;--y:#d29922}
[hidden]{display:none!important}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--t);font:15px/1.5 system-ui,sans-serif;padding:0 12px 46vh}
.top{display:flex;justify-content:space-between;align-items:center;padding:10px 0 6px}.top b{font-size:18px}
.top a{color:var(--g);font-size:13px;text-decoration:none;border:1px solid var(--g);border-radius:8px;padding:4px 10px}
#tabs{position:sticky;top:0;z-index:5;background:var(--bg);display:flex;gap:6px;overflow-x:auto;padding:6px 0 10px;scrollbar-width:none}
#tabs::-webkit-scrollbar{display:none}
#tabs button{flex:0 0 auto;background:var(--c);color:var(--m);border:1px solid var(--l);border-radius:20px;padding:7px 14px;font-size:14px}
#tabs button.on{background:var(--g);color:#fff;border-color:var(--g)}
.dots{text-align:center;color:var(--m);font-size:11px;margin:-4px 0 6px}
.pane{display:none;animation:f .18s}.pane.on{display:block}@keyframes f{from{opacity:.3}to{opacity:1}}
h4{margin:14px 0 6px;color:var(--m);font-size:13px;font-weight:500}
input,select,textarea{width:100%;background:var(--c);color:var(--t);border:1px solid var(--l);border-radius:10px;padding:10px;font:15px monospace;direction:ltr}
textarea{resize:vertical;min-height:46px}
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
.note{color:var(--m);font-size:12px;margin-top:4px}
.fl{border:1px solid var(--l);border-radius:10px;overflow:hidden;margin-top:6px}
.fl>div{display:flex;align-items:center;gap:6px;padding:9px 10px;border-bottom:1px solid var(--l)}.fl>div:last-child{border-bottom:0}
.fl .n{flex:1;min-width:0;overflow:hidden}.fl .n b{display:block;font-weight:500;font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;direction:ltr;text-align:right}
.fl .n small{color:var(--m);font-size:11px}.fl button{background:transparent;border:1px solid var(--l);color:var(--t);border-radius:8px;padding:5px 7px;font-size:13px}
.fl .d{cursor:pointer}.empty{color:var(--m);font-size:13px;padding:10px}
#hist span{display:inline-block;background:var(--c);border:1px solid var(--l);border-radius:16px;padding:3px 10px;margin:3px;font-size:12px}
#out{position:fixed;bottom:0;left:0;right:0;height:42vh;background:#010409;border-top:1px solid var(--l);display:flex;flex-direction:column;z-index:6}
.bar{display:flex;gap:6px;align-items:center;padding:6px 10px;border-bottom:1px solid var(--l)}.bar span{flex:1;font-size:13px;color:var(--m)}
.bar .btn{padding:5px 10px;font-size:13px}
#o{flex:1;margin:0;padding:10px;overflow:auto;direction:ltr;text-align:left;font:12px/1.45 monospace;white-space:pre-wrap;word-break:break-all}
.ok{color:var(--g)}.er{color:var(--r)}
#pk{position:fixed;inset:0;background:#000a;z-index:9;display:flex;align-items:flex-end}
#pk[hidden]{display:none}
.sheet{background:var(--bg);border-top:1px solid var(--l);border-radius:16px 16px 0 0;width:100%;max-height:85vh;display:flex;flex-direction:column;padding:12px}
#pkp,.path{direction:ltr;text-align:right;font:13px monospace;color:var(--g);word-break:break-all;margin:4px 0 8px}
#pkl{flex:1;overflow:auto;border:1px solid var(--l);border-radius:10px;min-height:30vh}
#pkl div{padding:12px;border-bottom:1px solid var(--l)}#pkl div:active{background:var(--c)}
details.help{background:var(--c);border:1px solid var(--l);border-radius:10px;padding:8px 12px;margin:8px 0;font-size:13.5px}
details.help summary{cursor:pointer;color:var(--g);font-weight:600}details.help ol,details.help ul{margin:6px 0;padding-inline-start:20px}
details.help li{margin:3px 0}details.help code{background:#010409;border-radius:4px;padding:1px 5px;direction:ltr;display:inline-block}
.ex span{display:inline-block;border:1px solid var(--g);color:var(--g);border-radius:14px;padding:3px 10px;margin:2px;font-size:12px;cursor:pointer;direction:ltr}
.ai{border:1px solid #8957e5;border-radius:12px;padding:10px;margin-top:12px}.ai h4{color:#d2a8ff}
.fmbar{position:sticky;top:52px;z-index:4;background:#1f2a1f;border:1px solid var(--g);border-radius:10px;padding:6px;margin-top:6px;display:flex;flex-wrap:wrap;gap:4px;align-items:center}
.fmbar.cut{background:#2a2410;border-color:var(--y)}.fmbar b{flex:1 0 100%;font-size:13px;font-weight:500}
.fmbar button{background:var(--c);color:var(--t);border:1px solid var(--l);border-radius:8px;padding:6px 9px;font-size:13px}
.fmbar button.dg{color:var(--r);border-color:var(--r)}
#fl>div{user-select:none;-webkit-user-select:none}#fl>div.sel{background:#1f3a24}
#fl .ck2{width:20px;height:20px;border:2px solid var(--l);border-radius:5px;flex:0 0 auto;display:none}
#fl.sm .ck2{display:block}#fl .sel .ck2{background:var(--g);border-color:var(--g)}
#fl .ic{font-size:20px;flex:0 0 auto}
.tb{display:flex;gap:4px;flex-wrap:wrap;margin-top:6px}.tb>*{flex:1 1 auto;width:auto}
.tb button{background:var(--c);color:var(--t);border:1px solid var(--l);border-radius:8px;padding:7px 8px;font-size:13px}
.tb button.on{background:var(--g);border-color:var(--g)}
#ed{position:fixed;inset:0;background:var(--bg);z-index:10;display:flex;flex-direction:column}
#ed .bar{border-bottom:1px solid var(--l)}#ed textarea{flex:1;border:0;border-radius:0;font:13px/1.5 monospace;resize:none;white-space:pre;overflow:auto;tab-size:4}
#ed textarea.wr{white-space:pre-wrap}#ed .ft{display:flex;gap:6px;align-items:center;padding:6px 10px;border-top:1px solid var(--l);font-size:12px;color:var(--m)}
#ed .ft input{flex:1;padding:6px;font-size:13px}#ed .ft button,#ed .bar button{padding:5px 9px;font-size:13px}
#as{position:fixed;inset:0;background:#000a;z-index:9;display:flex;align-items:flex-end}
#as .sheet button{display:block;width:100%;text-align:right;background:transparent;color:var(--t);border:0;border-bottom:1px solid var(--l);padding:13px 6px;font-size:15px}
#as .sheet button.dg{color:var(--r)}
.chips span{display:inline-block;border:1px solid var(--l);border-radius:14px;padding:3px 10px;margin:2px;font-size:12px}
</style></head><body>
<div class="top"><b>لوحة تيرمكس</b><a href="intent:#Intent;package=com.termux;end">الطرفية ↗</a></div>
<nav id="tabs">
 <button data-t="net">🌐 الشبكة</button><button data-t="device">📱 الجهاز</button><button data-t="dl">⬇ التحميل</button>
 <button data-t="files">📂 الملفات</button><button data-t="scrape">🕸 السحب</button><button data-t="code">🤖 البرمجة</button><button data-t="more">📜 سكربتاتي</button>
</nav>
<div class="dots" id="dots"></div>

<section class="pane" id="p-net">
 <details class="help"><summary>❓ ما هذا القسم؟</summary>
  <ul><li><b>الهدف:</b> عنوان جهاز أو موقع (مثل <code>192.168.1.1</code> للراوتر أو <code>google.com</code>). أزرار Ping و Nmap تستخدمه.</li>
  <li><b>أجهزة الشبكة:</b> اكتب نطاقاً مثل <code>192.168.1.0/24</code> لترى كل الأجهزة المتصلة بالواي فاي.</li>
  <li>افحص فقط شبكتك أو أجهزة تملك إذناً بفحصها.</li>
  <li><b>فحص موقع:</b> DNS يخبرك أين يستضاف الموقع، و SSL يخبرك من أصدر شهادة الأمان ومتى تنتهي.</li></ul>
 </details>
 <input id="tg" placeholder="الهدف: 192.168.1.1" oninput="localStorage.tg=this.value">
 <h4>أدوات الشبكة</h4><div class="grid" id="net"></div>
 <h4>فحص موقع</h4>
 <input id="dm" placeholder="example.com" oninput="localStorage.dm=this.value">
 <div class="row"><select id="dt"><option>A</option><option>AAAA</option><option>MX</option><option>TXT</option><option>NS</option><option>CNAME</option></select>
 <button class="btn" onclick="go('dns',{domain:dm.value,type:dt.value})">DNS</button><button class="btn" onclick="go('ssl',{domain:dm.value})">🔒 شهادة SSL</button></div>
 <div class="note">A = عنوان السيرفر، MX = خوادم البريد، TXT = نصوص التحقق، NS = من يدير النطاق.</div>
</section>

<section class="pane" id="p-device">
 <h4>الجهاز</h4><div class="grid" id="device"></div>
 <div class="note">💡 أثناء أي أمر طويل تمنع اللوحة الهاتف من السكون تلقائياً، وترسل لك إشعاراً عند الانتهاء إذا استغرق أكثر من 15 ثانية (الإشعار يحتاج تطبيق Termux:API). <span id="ntf"></span></div>
</section>

<section class="pane" id="p-dl">
 <details class="help"><summary>❓ كيف أحمّل؟</summary>
  <ol><li>ثبّت yt-dlp و ffmpeg من الأزرار تحتها (مرة واحدة).</li><li>الصق رابطاً (أو عدة روابط كل واحد في سطر).</li>
  <li>اختر مكان الحفظ والجودة، ثم اضغط فيديو أو MP3.</li><li>إذا توقف التحميل فجأة: اضغط «تحديث yt-dlp».</li></ol>
 </details>
 <h4>الأدوات</h4>
 <div class="tool"><span><b>yt-dlp</b> · يحمّل من يوتيوب وآلاف المواقع</span><b id="t-yt"></b></div>
 <div class="tool"><span><b>ffmpeg</b> · لدمج الجودة العالية وتحويل MP3 والقص</span><b id="t-ff"></b></div>
 <h4>الروابط</h4>
 <textarea id="yu" rows="2" placeholder="رابط واحد… أو عدة روابط، كل رابط في سطر (طابور)" oninput="qc()"></textarea>
 <div class="note" id="yqn"></div>
 <h4>مكان الحفظ</h4>
 <div class="dest"><span id="dd">لم يُحدَّد</span><button class="btn s" onclick="openPick()">📁 تغيير</button></div>
 <div class="row"><select id="yq" onchange="saveCfg({q:this.value})"><option value="best">أفضل جودة</option><option value="1080">1080p</option><option value="720">720p</option><option value="480">480p</option><option value="360">360p</option></select></div>
 <div class="row"><label class="ck"><input type="checkbox" id="ypl">قائمة تشغيل كاملة</label><label class="ck"><input type="checkbox" id="yem" checked onchange="saveCfg({embed:this.checked})">أضف الغلاف والمعلومات</label></div>
 <h4>تحميل</h4>
 <div class="grid">
  <button class="b" onclick="yt('video')"><b>🎬 فيديو</b><small>بالجودة المختارة (MP4)</small></button>
  <button class="b" onclick="yt('mp3')"><b>🎵 صوت MP3</b><small>أعلى جودة صوت</small></button>
  <button class="b" onclick="yt('subs')"><b>💬 الترجمة</b><small>عربي وإنجليزي (SRT)</small></button>
  <button class="b" onclick="yt('thumb')"><b>🖼 الصورة المصغرة</b><small>غلاف الفيديو (JPG)</small></button>
 </div>
 <h4>✂ قص مقطع (جزء من الفيديو فقط)</h4>
 <div class="row"><input id="cs" placeholder="من 1:30"><input id="ce" placeholder="إلى 2:45"><button class="btn" onclick="yt('clip')">✂ قص وحمّل</button></div>
 <h4>قبل التحميل</h4>
 <div class="grid">
  <button class="b" onclick="yt('info')"><b>ℹ معلومات</b><small>العنوان والمدة والقناة</small></button>
  <button class="b" onclick="yt('formats')"><b>📋 الجودات المتاحة</b><small>كل الصيغ والأحجام</small></button>
  <button class="b" onclick="go('ytinstall',{},load)"><b>🔄 تحديث yt-dlp</b><small>إذا توقف التحميل فجأة</small></button>
 </div>
 <h4>📲 المشاركة من يوتيوب</h4>
 <div class="row"><select id="sh" onchange="saveCfg({share_mode:this.value})"><option value="video">عند المشاركة: حمّل فيديو</option><option value="mp3">عند المشاركة: حمّل صوت MP3</option></select><button class="btn" onclick="go('share_setup',{})">تفعيل</button></div>
 <div class="note">بعد التفعيل: في يوتيوب اضغط مشاركة ← Termux، فيبدأ التحميل وحده إلى مكان الحفظ أعلاه.</div>
 <h4>آخر التحميلات <small>(في مجلد الحفظ)</small></h4>
 <div class="fl" id="dlf"></div>
</section>

<section class="pane" id="p-files">
 <details class="help"><summary>❓ كيف أستخدم مدير الملفات؟</summary>
  <ul><li><b>الأماكن:</b> «الذاكرة» = ملفات هاتفك (التنزيلات، الصور…)، «تيرمكس» = مجلد تيرمكس الخاص (فيه نتائج السحب وسكربتاتك).</li>
  <li><b>اضغط على مجلد</b> لتدخله، و<b>على ملف</b> لتظهر خياراته: تعديل، فتح، مشاركة، تسمية، نسخ، حذف…</li>
  <li><b>التحديد:</b> اضغط «☑ تحديد» أو اضغط مطولاً على أي عنصر، ثم اختر عدة عناصر وانسخها أو قصّها أو احذفها.</li>
  <li><b>اللصق:</b> بعد النسخ أو القص ادخل المجلد الذي تريده واضغط «📋 الصق هنا» في الشريط الذي يظهر.</li>
  <li><b>المحرر:</b> يفتح الملفات النصية (txt, json, py, sh, md, csv, html…) حتى 2MB. الحفظ: زر 💾 أو Ctrl+S.</li>
  <li><b>اختصارات لوحة المفاتيح:</b> Ctrl+A تحديد الكل، Ctrl+C نسخ، Ctrl+X قص، Ctrl+V لصق، Delete حذف، F2 تسمية، Backspace للأعلى، Esc إلغاء.</li></ul>
 </details>
 <div class="chips" id="fr"></div>
 <div class="row"><div class="path" id="fp" style="flex:1"></div><button class="btn s" id="fup" onclick="fUp()">⬆ أعلى</button></div>
 <div class="tb">
  <button id="fsel" onclick="selMode(!SM)">☑ تحديد</button><button onclick="fNew('mkdir')">＋📁 مجلد</button><button onclick="fNew('newfile')">＋📄 ملف</button><button onclick="fLoad()">🔄</button>
 </div>
 <div class="tb"><select id="fso" onchange="localStorage.fso=this.value;fLoad()"><option value="name">ترتيب: الاسم</option><option value="date">ترتيب: الأحدث</option><option value="size">ترتيب: الحجم</option></select>
  <label class="ck" style="flex:0 0 auto"><input type="checkbox" id="fhd" onchange="localStorage.fhd=this.checked?1:'';fLoad()">المخفية</label></div>
 <div id="fsb" class="fmbar" hidden></div>
 <div id="fcb" class="fmbar" hidden></div>
 <div class="fl" id="fl"></div>
 <h4>أدوات</h4>
 <div class="row"><input id="fq" placeholder="ابحث عن ملف بالاسم هنا وتحته" style="direction:rtl" onkeydown="event.key=='Enter'&&go('findf',{path:FD.path,q:fq.value})"><button class="btn" onclick="go('findf',{path:FD.path,q:fq.value})">🔍</button></div>
 <div class="grid"><button class="b" onclick="go('largest',{path:FD.path})"><b>📊 أكبر الملفات</b><small>في هذا المجلد وما تحته</small></button></div>
</section>

<section class="pane" id="p-scrape">
 <h4>سحب البيانات (Scraper)</h4>
 <details class="help"><summary>❓ كيف أستخدم أداة السحب؟ (اقرأني أول مرة)</summary>
  <ol>
   <li><b>الصق رابط الصفحة</b> في الخانة (أو اضغط أحد الأمثلة بالأسفل للتجربة).</li>
   <li><b>اختر الوضع:</b> «صفحة واحدة» تسحب الرابط فقط. «الموقع كله» تفتح الروابط الداخلية صفحة بعد صفحة حتى تصل لعدد الصفحات الذي تكتبه (الافتراضي 30).</li>
   <li><b>اختر ماذا تريد:</b> كل شيء، أو النص فقط، أو الروابط، أو الصور، أو الإيميلات والأرقام، أو الجداول.</li>
   <li><b>كلمة البحث (اختياري):</b> تعرض لك فقط السطور التي فيها هذه الكلمة، مثل «سعر» أو «price».</li>
   <li>اضغط <b>اسحب</b> وتابع النتيجة في الصندوق الأسود بالأسفل. يمكنك الإيقاف في أي وقت.</li>
  </ol>
  <b>أين تُحفظ النتائج؟</b> في مجلد <code>~/panel-scraped</code> داخل تيرمكس، كل عملية تنتج:
  <ul><li><code>.json</code> كل البيانات مرتبة (للبرامج والذكاء الاصطناعي)</li><li><code>.txt</code> نسخة للقراءة</li><li><code>.csv</code> لكل جدول (تفتحه في Excel أو Google Sheets)</li></ul>
  تقرؤها لاحقاً من «النتائج السابقة».<br><br>
  <b>لماذا تفشل بعض المواقع؟</b>
  <ul><li><b>خطأ 403 أو 429:</b> الموقع يرفض الطلبات الآلية أو طلبت منه كثيراً بسرعة. جرّب لاحقاً أو صفحات أقل.</li>
  <li><b>«نص قليل جداً»:</b> الموقع يبني محتواه بالجافاسكربت (مثل تطبيقات الويب الحديثة)، والأداة تقرأ HTML فقط.</li>
  <li>الصفحات التي تحتاج تسجيل دخول أو كابتشا لا تُسحب.</li></ul>
 </details>
 <input id="su" placeholder="https://example.com">
 <div class="ex">للتجربة: <span onclick="su.value=this.textContent">https://books.toscrape.com</span><span onclick="su.value=this.textContent">https://quotes.toscrape.com</span><span onclick="su.value=this.textContent">https://www.scrapethissite.com/pages/simple/</span></div>
 <div class="row"><select id="sm"><option value="page">صفحة واحدة</option><option value="site">الموقع كله (يتبع الروابط)</option></select>
 <select id="sw"><option value="all">كل شيء</option><option value="text">النص</option><option value="headings">العناوين</option><option value="links">الروابط</option><option value="images">الصور</option><option value="emails">الإيميلات والأرقام</option><option value="tables">الجداول</option></select></div>
 <div class="row"><input id="sp" type="number" min="1" placeholder="عدد الصفحات: 30"><input id="sf" placeholder="ابحث عن كلمة (اختياري)" style="direction:rtl"></div>
 <div class="note">مكان حفظ النتائج:</div>
 <div class="dest"><span id="sdd"></span><button class="btn s" onclick="openPick('scrape')">📁 تغيير</button></div>
 <div class="row"><select id="sa"><option value="-">بعد السحب: لا شيء</option><option value="summary">بعد السحب: 🤖 لخّص تلقائياً</option><option value="points">بعد السحب: 🤖 أهم النقاط</option><option value="data">بعد السحب: 🤖 بيانات منظمة</option></select></div>
 <div class="row"><button class="btn" onclick="go('scrape',{url:su.value.trim(),mode:sm.value,what:sw.value,pages:sp.value,find:sf.value,ai:sa.value},load)">اسحب</button></div>
 <h4>النتائج السابقة</h4>
 <div class="row"><select id="rs"></select><button class="btn s" onclick="view('scraped',rs.value)">اقرأ النتيجة</button></div>

 <div class="ai">
  <h4>🤖 الذكاء الاصطناعي (Gemini): لخّص أو اسأل عن أي نتيجة</h4>
  <details class="help"><summary>❓ كيف أفعّله؟ (مجاني، مرة واحدة)</summary>
   <ol>
    <li>افتح <a href="https://aistudio.google.com/apikey" target="_blank" style="color:var(--g)">aistudio.google.com/apikey</a> وسجّل بحساب جوجل.</li>
    <li>اضغط <b>Create API key</b> وانسخ المفتاح.</li>
    <li>الصقه في الخانة بالأسفل واضغط <b>احفظ</b>. يُحفظ على هاتفك فقط في ملف لا يقرؤه غيرك، ولا يظهر في الصفحة مرة أخرى.</li>
   </ol>
   <b>⚠ لا ترسل مفتاحك لأي أحد</b> ولا تلصقه في محادثة أو كود ترفعه على GitHub. إذا تسرب: احذفه من نفس الصفحة وأنشئ غيره.<br><br>
   <b>الاستخدام:</b> اختر نتيجة سحب، ثم اضغط «ملخص» أو «أهم النقاط» أو «بيانات منظمة» (يحوّل المنتجات والأسعار والأسماء لجداول)، أو اكتب سؤالاً عن المحتوى. النتيجة تظهر بالأسفل وتُحفظ كملف <code>.md</code> مع النتائج.<br>
   النصوص الطويلة جداً تُقسَّم لأجزاء تلقائياً ثم تُجمع. الحد المجاني من جوجل محدود يومياً؛ إذا ظهر خطأ 429 انتظر قليلاً.
  </details>
  <div class="tool"><span>المفتاح</span><b id="aik"></b></div>
  <div class="row" id="aikrow"><input id="akey" type="password" autocomplete="off" placeholder="الصق مفتاح Gemini هنا"><button class="btn" onclick="saveKey()">احفظ</button></div>
  <div class="row"><select id="amod" onchange="saveCfg({model:this.value})"></select></div>
  <div class="note">flash = سريع (مناسب لأغلب الاستخدام)، lite = أسرع وأخف، pro = أذكى لكن أبطأ وحدوده المجانية أقل.</div>
  <h4>اختر النتيجة ثم المهمة</h4>
  <div class="row"><select id="ars"></select></div>
  <div class="grid">
   <button class="b" onclick="ai('summary')"><b>📝 ملخص</b><small>فقرات قصيرة بالعربي</small></button>
   <button class="b" onclick="ai('points')"><b>📌 أهم النقاط</b><small>قائمة مرتبة بالأهمية</small></button>
   <button class="b" onclick="ai('data')"><b>📊 بيانات منظمة</b><small>جداول: أسعار، أسماء، تواريخ</small></button>
  </div>
  <div class="row"><input id="aq" placeholder="اسأل عن المحتوى: ما أرخص كتاب؟" style="direction:rtl" onkeydown="event.key=='Enter'&&ai('ask')"><button class="btn" onclick="ai('ask')">اسأل</button></div>
 </div>
</section>

<section class="pane" id="p-code">
 <h4>🤖 مساعد البرمجة</h4>
 <div class="row"><input id="ck" type="password" autocomplete="off" placeholder="مفتاح NoTrack أو Gemini"><button class="btn" onclick="ckSave()">احفظ</button></div>
 <div class="note" id="cks"></div>
 <textarea id="cq" rows="3" style="width:100%" placeholder="اكتب ما تريد برمجته"></textarea>
 <div class="row"><select id="cl" dir="ltr"><option value="python">Python</option><option value="bash">Bash</option></select><button class="btn" id="cg" onclick="cGen(false)">أرسل</button></div>
 <textarea id="cc" rows="12" dir="ltr" spellcheck="false" autocapitalize="off" style="width:100%;font-family:monospace"></textarea>
 <div class="row"><button class="btn" onclick="cRun()">▶ تشغيل</button><button class="btn s" onclick="cGen(true)">🔁 أصلح حسب النتيجة</button></div>
 <div class="note">اقرأ الكود قبل تشغيله. عند الإرسال يصل طلبك والكود والنتيجة إلى مزود المفتاح.</div>
</section>
<section class="pane" id="p-more">
 <h4>⭐ أزراري</h4>
 <div class="grid" id="custom"></div>
 <div class="row"><button class="btn s" onclick="mkBtns()">أنشئ ملف أمثلة</button><button class="btn s" onclick="load()">🔄 أعد التحميل</button></div>
 <div class="note">أضف أزرارك في الملف <code id="bp"></code> (افتحه بـ nano من تيرمكس). كل زر: title و hint و cmd، واستخدم {target} لخانة الهدف، و "confirm": true لطلب تأكيد.</div>
 <h4>سكربتاتي <small id="sd"></small></h4>
 <div class="row"><select id="sc"></select><button class="btn s" onclick="view('scripts',sc.value)">اقرأ</button><button class="btn" onclick="go('script',{file:sc.value})">شغّل</button></div>
 <div id="shbox" hidden><h4>أمر حر</h4><div class="row"><input id="cm" placeholder="ls -la" onkeydown="event.key=='Enter'&&go('shell',{cmd:cm.value})"><button class="btn" onclick="go('shell',{cmd:cm.value})">نفّذ</button></div></div>
 <h4>آخر الأوامر</h4><div id="hist"></div>
</section>

<div id="pk" hidden onclick="if(event.target==this)this.hidden=true"><div class="sheet">
 <div class="row"><b style="flex:1" id="pkh">اختر مجلد الحفظ</b><button class="btn s" onclick="pk.hidden=true">✕</button></div>
 <div id="pkp"></div>
 <div class="chips" id="pkc"></div>
 <div id="pkl"></div>
 <div class="row"><button class="btn s" id="pku" onclick="pickUp()">⬆ أعلى</button><button class="btn s" onclick="mk()">＋ مجلد جديد</button><button class="btn" onclick="choose()">✔ احفظ هنا</button></div>
</div></div>

<div id="as" hidden onclick="if(event.target==this)this.hidden=true"><div class="sheet"><div class="path" id="ast"></div><div id="asl"></div></div></div>
<div id="ed" hidden><div class="bar"><span id="edn"></span><button class="btn" onclick="edSave()">💾 حفظ</button><button class="btn s" onclick="edClose()">✕</button></div>
 <textarea id="edt" spellcheck="false" autocapitalize="off" autocomplete="off"></textarea>
 <div class="ft"><span id="edi"></span><input id="edq" placeholder="بحث في الملف" onkeydown="event.key=='Enter'&&edFind()"><button class="btn s" onclick="edFind()">التالي</button><button class="btn s" id="edw" onclick="edt.classList.toggle('wr');this.classList.toggle('on')">↩ التفاف</button></div></div>
<div id="out"><div class="bar"><span id="st">جاهز</span>
<button class="btn s" onclick="stopJob()">إيقاف</button><button class="btn s" onclick="navigator.clipboard.writeText(o.textContent)">نسخ</button><button class="btn s" onclick="o.textContent=''">مسح</button></div><pre id="o"></pre></div>
<script>
const T="__T__";let job=null,M,PK=null,FD=null;
const $=id=>document.getElementById(id),o=$('o'),st=$('st'),tg=$('tg'),sc=$('sc'),cm=$('cm'),su=$('su'),sm=$('sm'),sw=$('sw'),sp=$('sp'),sf=$('sf'),rs=$('rs'),sa=$('sa'),pk=$('pk'),dm=$('dm'),dt=$('dt'),fq=$('fq');
const api=(p,b)=>fetch(p,{method:"POST",headers:{"X-Token":T},body:JSON.stringify(b||{})});
const esc=s=>String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const say=(t,c)=>{const s=document.createElement('span');if(c)s.className=c;s.textContent=t;o.append(s);o.scrollTop=1e9};
const hs=n=>{for(const u of ['B','KB','MB','GB']){if(n<1024)return (u=='B'?n:n.toFixed(1))+' '+u;n/=1024}return n.toFixed(1)+' TB'};
const ago=t=>{const s=Date.now()/1000-t;return s<3600?Math.max(1,s/60|0)+' د':s<86400?(s/3600|0)+' س':(s/86400|0)+' يوم'};
tg.value=localStorage.tg||"";dm.value=localStorage.dm||"";
// ---------- الأقسام + السحب بالإصبع ----------
const TABS=[...document.querySelectorAll('#tabs button')].map(b=>b.dataset.t);
function tab(n){if(!TABS.includes(n))n=TABS[0];localStorage.tab=n;
 document.querySelectorAll('#tabs button').forEach(b=>{const on=b.dataset.t==n;b.classList.toggle('on',on);if(on)b.scrollIntoView({inline:'center',block:'nearest'})});
 document.querySelectorAll('.pane').forEach(p=>p.classList.toggle('on',p.id=='p-'+n));
 $('dots').textContent=TABS.map(t=>t==n?'●':'○').join(' ');
 if(n=='files'&&M)fLoad();if(n=='dl'&&M)dlList();}
document.querySelectorAll('#tabs button').forEach(b=>b.onclick=()=>tab(b.dataset.t));
let sx=null,sy=0;
document.addEventListener('touchstart',e=>{const t=e.target;if(t.closest('#out,#pk,#tabs,#ed,#as,#fl,input,select,textarea'))return sx=null;sx=e.touches[0].clientX;sy=e.touches[0].clientY},{passive:true});
document.addEventListener('touchend',e=>{if(sx==null)return;const dx=e.changedTouches[0].clientX-sx,dy=e.changedTouches[0].clientY-sy;sx=null;
 if(Math.abs(dx)<70||Math.abs(dy)>Math.abs(dx)*0.6)return;const i=TABS.indexOf(localStorage.tab);tab(TABS[Math.max(0,Math.min(TABS.length-1,i+(dx>0?1:-1)))]);},{passive:true});
// ---------- تحميل البيانات ----------
async function load(){M=await (await api("/api/meta")).json();
 for(const s of ["net","device"])$(s).innerHTML=M.buttons.filter(b=>b.sec==s).map(b=>
  `<button class="b ${b.ok?'':'off'}" onclick="${b.ok?`go('${b.id}')`:`install('${b.tool}')`}"><b>${esc(b.title)}</b><small>${esc(b.hint)}</small></button>`).join('');
 $('custom').innerHTML=(M.cerr?`<div class="note er">${esc(M.cerr)}</div>`:'')+(M.custom.map(b=>
  `<button class="b" onclick="cbtn('${b.id}',${b.confirm})"><b>${esc(b.title)}</b><small>${esc(b.hint)}</small></button>`).join('')||'<div class="note">لا توجد أزرار بعد.</div>');
 $('bp').textContent=M.btns;
 sc.innerHTML=M.scripts.map(f=>`<option>${esc(f)}</option>`).join('')||'<option value="">لا توجد سكربتات</option>';
 rs.innerHTML=M.scraped.map(f=>`<option>${esc(f)}</option>`).join('')||'<option value="">لا توجد نتائج بعد</option>';
 const src=M.scraped.filter(f=>/\.(json|txt)$/.test(f)&&!/-ai-/.test(f));
 $('ars').innerHTML=src.map(f=>`<option>${esc(f)}</option>`).join('')||'<option value="">اسحب صفحة أولاً</option>';
 $('aik').innerHTML=M.ai.key?(M.ai.env?'<span class="yes">✔ من متغير البيئة</span>':'<span class="yes">✔ محفوظ</span> <button class="btn s" onclick="delKey()">حذف</button>'):'<span class="no">غير محفوظ</span>';
 $('aikrow').hidden=M.ai.key;$('amod').innerHTML=M.ai.models.map(m=>`<option ${m==M.ai.model?'selected':''}>${m}</option>`).join('');
 $('sd').textContent=M.dir;$('sdd').textContent=M.sdrel;$('shbox').hidden=!M.shell;hist();
 toolRow('t-yt','yt-dlp',M.tools['yt-dlp']);toolRow('t-ff','ffmpeg',M.tools.ffmpeg);
 $('ntf').innerHTML=M.tools['termux-notification']?'<span class="yes">✔ الإشعارات تعمل</span>':'<span class="no">الإشعارات غير مفعلة: ثبّت تطبيق Termux:API ثم <a href="#" onclick="install(\'termux-api\');return false" style="color:var(--g)">termux-api</a></span>';
 if(M.cfg.q)$('yq').value=M.cfg.q;if(M.cfg.embed!=null)$('yem').checked=M.cfg.embed;if(M.cfg.share_mode)$('sh').value=M.cfg.share_mode;
 if(M.dl){localStorage.dest=M.dl;localStorage.destRel=M.dlrel;}
 showDest();if(localStorage.tab=='files')fLoad();if(localStorage.tab=='dl')dlList();}
function toolRow(id,t,ok){$(id).innerHTML=ok?'<span class="yes">✔ مثبتة</span>':`<button class="btn" onclick="install('${t}')">ثبّت</button>`;}
function showDest(){$('dd').textContent=localStorage.destRel||'اضغط «تغيير» لاختيار مجلد';}
function saveCfg(c){api("/api/config",c);}
function install(t){if(!confirm(`الأداة ${t} غير مثبتة. تثبيتها الآن؟`))return;t=='yt-dlp'?go('ytinstall',{},load):go('install',{pkg:t},load);}
function hist(){const h=JSON.parse(localStorage.h||"[]");
 $('hist').innerHTML=h.map(c=>`<span onclick="navigator.clipboard.writeText(this.textContent);st.textContent='نُسخ الأمر'">${esc(c)}</span>`).join('')||'<small style="color:var(--m)">لا شيء بعد. اضغط على أمر لنسخه.</small>';}
function cbtn(id,c){if(c&&!confirm('متأكد من تشغيل هذا الزر؟'))return;go(id,{target:tg.value.trim()});}
async function mkBtns(){const r=await (await api("/api/btn_example")).json();st.textContent='الملف جاهز: '+r.path;load();}
function qc(){const n=$('yu').value.split(/\s+/).filter(Boolean).length;$('yqn').textContent=n>1?`📥 طابور: ${n} روابط ستتحمّل واحداً بعد الآخر`:'';}
function yt(mode){go('yt',{urls:$('yu').value,mode,q:$('yq').value,pl:$('ypl').checked,embed:$('yem').checked,start:$('cs').value.trim(),end:$('ce').value.trim(),dest:localStorage.dest||''},()=>{load();});}
// ---------- قوائم الملفات ----------
function rows(r,nav){const d=nav?r.dirs.map(n=>`<div class="d" data-d="${esc(r.path+'/'+n)}"><div class="n"><b>📁 ${esc(n)}</b></div><span>›</span></div>`).join(''):'';
 const f=(nav?r.files:r.files.slice(0,10)).map(x=>{const p=esc(r.path+'/'+x.n);return `<div><div class="n"><b>${esc(x.n)}</b><small>${hs(x.s)} · منذ ${ago(x.m)}</small></div>
  <button data-op="open" data-f="${p}">▶</button><button data-op="share" data-f="${p}">↗</button>${x.a?`<button data-op="unzip" data-f="${p}">📦</button>`:''}<button data-op="delete" data-f="${p}">🗑</button></div>`}).join('');
 return d+f||'<div class="empty">لا توجد ملفات هنا</div>';}
function bindOps(el,refresh){el.onclick=async e=>{const d=e.target.closest('[data-d]');if(d){localStorage.fdir=d.dataset.d;return fLoad();}
 const b=e.target.closest('[data-op]');if(!b)return;const f=b.dataset.f,op=b.dataset.op,n=f.split('/').pop();
 if(op=='unzip')return go('unzip',{file:f},refresh);
 if(op=='delete'&&!confirm(`حذف «${n}» نهائياً؟`))return;
 const r=await (await api("/api/fileop",{file:f,op})).json();if(r.error)return say('\n⚠ '+r.error+'\n','er');
 st.textContent=op=='delete'?'حُذف '+n:op=='share'?'اختر التطبيق للمشاركة':'يُفتح '+n;if(op=='delete')refresh();};}
async function noPerm(el){el.innerHTML=`<div class="empty">لا يوجد وصول لذاكرة الهاتف بعد.<br><br><button class="btn" onclick="go('storage',{},load)">السماح بالوصول للذاكرة</button></div>`;}
// ---------- مدير الملفات ----------
let SM=false,SEL=new Set(),CB=JSON.parse(localStorage.cb||'null'),ED=null;
const fm=async b=>{const r=await api("/api/fm",b);const j=await r.json();if(!r.ok)throw new Error(j.error||'خطأ');return j;};
const base=p=>p.split('/').pop(),dirn=p=>p.replace(/\/[^\/]+$/,'');
const TXT=/\.(txt|md|json|csv|py|sh|js|ts|html?|css|xml|ya?ml|ini|conf|cfg|log|srt|vtt|toml|env|php|java|c|cpp|h|go|rs|rb|lua|sql|bashrc|profile)$/i;
function icon(x){if(x.dir)return '📁';const n=x.n.toLowerCase();if(x.a)return '📦';if(/\.(mp4|mkv|webm|avi|mov)$/.test(n))return '🎬';if(/\.(mp3|m4a|opus|ogg|wav|flac)$/.test(n))return '🎵';
 if(/\.(jpe?g|png|gif|webp|bmp|heic)$/.test(n))return '🖼';if(/\.pdf$/.test(n))return '📕';if(/\.apk$/.test(n))return '🤖';if(TXT.test(n))return '📝';return '📄';}
async function fLoad(){let r;try{r=await fm({op:'list',path:localStorage.fdir||'',sort:localStorage.fso||'name',hidden:!!localStorage.fhd});}
 catch(e){localStorage.fdir='';say('\n⚠ '+e.message+'\n','er');try{r=await fm({op:'list',path:'',sort:'name'});}catch(e2){return;}}
 FD=r;localStorage.fdir=r.path;$('fp').textContent=r.rel+(r.writable?'':'  (للقراءة فقط)');$('fup').disabled=r.root;
 $('fso').value=localStorage.fso||'name';$('fhd').checked=!!localStorage.fhd;
 const sc=[...r.roots.map(x=>({n:(x.n=='الذاكرة'?'📱 ':'🐚 ')+x.n,p:x.p}))];const sh=r.roots.find(x=>x.n=='الذاكرة'),hm=r.roots.find(x=>x.n=='تيرمكس');
 if(sh)sc.push({n:'⬇ Download',p:sh.p+'/Download'});if(M&&M.sdir)sc.push({n:'🕸 نتائج السحب',p:M.sdir});if(M&&M.dir)sc.push({n:'📜 سكربتاتي',p:M.dir});
 $('fr').innerHTML=sc.map(x=>`<span data-p="${esc(x.p)}" style="cursor:pointer${x.p==r.path?';border-color:var(--g);color:var(--g)':''}">${esc(x.n)}</span>`).join('')+(r.noperm?` <span style="border-color:var(--y);color:var(--y);cursor:pointer" onclick="go('storage',{},load)">⚠ اسمح بالوصول لذاكرة الهاتف</span>`:'');
 $('fr').querySelectorAll('[data-p]').forEach(el=>el.onclick=()=>{localStorage.fdir=el.dataset.p;selMode(false);fLoad();});
 const all=[...r.dirs.map(x=>({...x,dir:true})),...r.files];
 SEL=new Set([...SEL].filter(p=>all.some(x=>r.path+'/'+x.n==p)));
 $('fl').innerHTML=all.map(x=>{const pth=r.path+'/'+x.n;return `<div class="${x.dir?'d':''} ${SEL.has(pth)?'sel':''}" data-p="${esc(pth)}" data-dir="${x.dir?1:''}" data-a="${x.a?1:''}">
  <span class="ck2"></span><span class="ic">${icon(x)}</span><div class="n"><b>${esc(x.n)}</b><small>${x.dir?'مجلد':hs(x.s)} · منذ ${ago(x.m)}</small></div>${x.dir?'<span>›</span>':''}</div>`}).join('')||'<div class="empty">المجلد فارغ</div>';
 bars();}
function fUp(){if(FD&&!FD.root){localStorage.fdir=dirn(FD.path);fLoad();}}
function selMode(on){SM=on;if(!on)SEL.clear();$('fl').classList.toggle('sm',on);$('fsel').classList.toggle('on',on);
 document.querySelectorAll('#fl>div[data-p]').forEach(d=>d.classList.toggle('sel',SEL.has(d.dataset.p)));bars();}
function toggle(p){SEL.has(p)?SEL.delete(p):SEL.add(p);const d=[...document.querySelectorAll('#fl>div[data-p]')].find(x=>x.dataset.p==p);if(d)d.classList.toggle('sel',SEL.has(p));if(!SEL.size&&SM)return selMode(false);bars();}
function bars(){const sb=$('fsb'),cb=$('fcb'),n=SEL.size;
 sb.hidden=!SM;if(SM)sb.innerHTML=`<b>☑ ${n} محدد</b><button onclick="selAll()">الكل</button><button onclick="clip('copy')" ${n?'':'disabled'}>📄 نسخ</button><button onclick="clip('move')" ${n?'':'disabled'}>✂ قص</button>
  <button class="dg" onclick="fDel([...SEL])" ${n?'':'disabled'}>🗑 حذف</button>${n==1?`<button onclick="fRen([...SEL][0])">✏ تسمية</button><button onclick="fZip([...SEL][0])">🗜 ضغط</button><button onclick="fInfo([...SEL][0])">ℹ</button>`:''}<button onclick="selMode(false)">✕</button>`;
 cb.hidden=!CB;if(CB){cb.classList.toggle('cut',CB.op=='move');cb.innerHTML=`<b>📋 ${CB.items.length} عنصر جاهز ${CB.op=='move'?'للنقل (قص)':'للنسخ'}: ${esc(CB.items.slice(0,3).map(base).join('، '))}${CB.items.length>3?'…':''}</b>
  <button onclick="paste()" style="border-color:var(--g);color:var(--g)">📋 الصق هنا</button><button onclick="CB=null;localStorage.cb='null';bars()">إلغاء</button>`;}}
function selAll(){const ps=[...document.querySelectorAll('#fl>div[data-p]')].map(d=>d.dataset.p);ps.every(p=>SEL.has(p))?SEL.clear():ps.forEach(p=>SEL.add(p));selMode(true);}
function clip(op,items){CB={op,items:items||[...SEL]};localStorage.cb=JSON.stringify(CB);st.textContent=(op=='move'?'قُصّ ':'نُسخ ')+CB.items.length+' عنصر. ادخل المجلد المطلوب واضغط «الصق هنا»';selMode(false);}
async function paste(){if(!CB||!FD)return;st.textContent='يلصق…';try{const r=await fm({op:CB.op,items:CB.items,dest:FD.path});
 st.textContent=`✔ ${CB.op=='move'?'نُقل':'نُسخ'} ${r.done} عنصر`;if(r.errors.length)say('\n⚠ '+r.errors.join('\n')+'\n','er');if(CB.op=='move'){CB=null;localStorage.cb='null';}}catch(e){say('\n⚠ '+e.message+'\n','er');}fLoad();}
async function fDel(items){if(!items.length)return;if(!confirm(items.length==1?`حذف «${base(items[0])}» نهائياً؟`:`حذف ${items.length} عناصر نهائياً؟ لا يمكن التراجع.`))return;
 try{const r=await fm({op:'delete',items});st.textContent=`🗑 حُذف ${r.done}`;if(r.errors.length)say('\n⚠ '+r.errors.join('\n')+'\n','er');}catch(e){say('\n⚠ '+e.message+'\n','er');}selMode(false);fLoad();}
async function fRen(p){const n=prompt('الاسم الجديد:',base(p));if(!n||n==base(p))return;try{await fm({op:'rename',path:p,name:n});st.textContent='✔ تمت إعادة التسمية';}catch(e){alert(e.message);}selMode(false);fLoad();}
async function fNew(op){if(!FD)return;const n=prompt(op=='mkdir'?'اسم المجلد الجديد:':'اسم الملف الجديد (مثال: ملاحظات.txt):');if(!n)return;
 try{const r=await fm({op,path:FD.path,name:n});await fLoad();if(op=='newfile')edOpen(r.path);}catch(e){alert(e.message);}}
function fZip(p){selMode(false);go('zip',{path:p},fLoad);}
async function fInfo(p){try{const r=await fm({op:'info',path:p});alert(`${r.rel}\n\nالحجم: ${r.size}${r.dir?`\nعدد الملفات: ${r.count}`:''}\nآخر تعديل: ${r.mtime}`);}catch(e){alert(e.message);}}
async function fOp(p,op){const r=await (await api("/api/fileop",{file:p,op})).json();if(r.error)return say('\n⚠ '+r.error+'\n','er');st.textContent=op=='share'?'اختر التطبيق للمشاركة':'يُفتح '+base(p);}
function sheet(p,isDir,isArc){$('ast').textContent=base(p);const txt=!isDir;const A=[];
 if(isDir)A.push(['📂 افتح',()=>{localStorage.fdir=p;fLoad();}]);
 if(txt)A.push(['📝 افتح في المحرر',()=>edOpen(p)]);
 if(!isDir)A.push(['▶ افتح بتطبيق',()=>fOp(p,'open')],['↗ مشاركة',()=>fOp(p,'share')]);
 if(isArc)A.push(['📦 فك الضغط هنا',()=>go('unzip',{file:p},fLoad)]);
 A.push(['📄 نسخ',()=>clip('copy',[p])],['✂ قص (نقل)',()=>clip('move',[p])],['✏ إعادة تسمية',()=>fRen(p)],['🗜 ضغط ZIP',()=>fZip(p)],['☑ تحديد',()=>{SEL.add(p);selMode(true);}],
  ['🔗 نسخ المسار',()=>{navigator.clipboard.writeText(p);st.textContent='نُسخ المسار';}],['ℹ معلومات',()=>fInfo(p)],['🗑 حذف',()=>fDel([p]),'dg']);
 $('asl').innerHTML='';A.forEach(([t,f,c])=>{const b=document.createElement('button');b.textContent=t;if(c)b.className=c;b.onclick=()=>{$('as').hidden=true;f();};$('asl').append(b);});$('as').hidden=false;}
// نقر / ضغط مطول
let lpT=null,lpDone=false;
$('fl').addEventListener('pointerdown',e=>{const d=e.target.closest('[data-p]');if(!d)return;lpDone=false;lpT=setTimeout(()=>{lpDone=true;if(!SM)selMode(true);toggle(d.dataset.p);navigator.vibrate&&navigator.vibrate(30);},500);});
['pointerup','pointerleave','pointercancel'].forEach(ev=>$('fl').addEventListener(ev,()=>clearTimeout(lpT)));
$('fl').addEventListener('scroll',()=>clearTimeout(lpT),true);document.addEventListener('scroll',()=>clearTimeout(lpT),{passive:true});
$('fl').addEventListener('contextmenu',e=>e.preventDefault());
$('fl').addEventListener('click',e=>{const d=e.target.closest('[data-p]');if(!d||lpDone)return;const p=d.dataset.p;
 if(SM)return toggle(p);if(d.dataset.dir){localStorage.fdir=p;return fLoad();}sheet(p,false,!!d.dataset.a);});
// ---------- المحرر ----------
const edt=$('edt');
async function edOpen(p){try{const r=await fm({op:'read',path:p});ED={path:r.path,m:r.m,orig:r.text};edt.value=r.text;$('edn').textContent=base(r.path);$('ed').hidden=false;edInfo();edt.focus();edt.setSelectionRange(0,0);edt.scrollTop=0;}
 catch(e){say('\n⚠ '+e.message+'\n','er');st.textContent=e.message;}}
function edDirty(){return ED&&edt.value!==ED.orig;}
function edInfo(){if(!ED)return;$('edn').textContent=(edDirty()?'● ':'')+base(ED.path);$('edi').textContent=`${edt.value.split('\n').length} سطر · ${edt.value.length} حرف`;}
edt.addEventListener('input',edInfo);
edt.addEventListener('keydown',e=>{if(e.key=='Tab'){e.preventDefault();edt.setRangeText('    ',edt.selectionStart,edt.selectionEnd,'end');edInfo();}});
async function edSave(force){if(!ED)return;try{const r=await fm({op:'write',path:ED.path,text:edt.value,m:ED.m,force:!!force});
 if(r.conflict){if(confirm('تغيّر الملف من مكان آخر بعد فتحه. احفظ نسختك فوقه؟'))return edSave(true);return;}
 ED.m=r.m;ED.orig=edt.value;edInfo();st.textContent='💾 حُفظ '+base(ED.path)+' ('+hs(r.size)+')';}catch(e){alert(e.message);}}
function edClose(){if(edDirty()&&!confirm('توجد تغييرات غير محفوظة. إغلاق بدون حفظ؟'))return;$('ed').hidden=true;ED=null;if(localStorage.tab=='files')fLoad();}
function edFind(){const q=$('edq').value;if(!q)return;const v=edt.value.toLowerCase(),ql=q.toLowerCase();let i=v.indexOf(ql,edt.selectionEnd);if(i<0)i=v.indexOf(ql);
 if(i<0){st.textContent='لا يوجد «'+q+'»';return;}edt.focus();edt.setSelectionRange(i,i+q.length);const ln=edt.value.slice(0,i).split('\n').length;edt.scrollTop=Math.max(0,(ln-5)*19.5);}
window.addEventListener('beforeunload',e=>{if(edDirty()){e.preventDefault();e.returnValue='';}});
// ---------- اختصارات ----------
document.addEventListener('keydown',e=>{const k=e.key.toLowerCase(),c=e.ctrlKey||e.metaKey;
 if(!$('ed').hidden){if(c&&k=='s'){e.preventDefault();edSave();}else if(k=='escape')edClose();else if(c&&k=='f'){e.preventDefault();$('edq').focus();}return;}
 if(e.key=='Escape'){$('as').hidden=true;pk.hidden=true;if(SM)selMode(false);return;}
 if(localStorage.tab!='files'||e.target.closest('input,textarea,select'))return;
 if(c&&k=='a'){e.preventDefault();selAll();}else if(c&&k=='c'&&SEL.size)clip('copy');else if(c&&k=='x'&&SEL.size)clip('move');else if(c&&k=='v'&&CB)paste();
 else if(e.key=='Delete'&&SEL.size)fDel([...SEL]);else if(e.key=='F2'&&SEL.size==1)fRen([...SEL][0]);else if(e.key=='Backspace'){e.preventDefault();fUp();}});
async function dlList(){const el=$('dlf');if(!localStorage.dest)return el.innerHTML='<div class="empty">اختر مجلد الحفظ أولاً</div>';
 const r=await (await api("/api/dirs",{path:localStorage.dest,files:true})).json();if(r.noperm)return noPerm(el);el.innerHTML=rows(r,false);bindOps(el,dlList);}
// ---------- منتقي المجلدات ----------
let PKM='dl';
async function openPick(m){PKM=m||'dl';$('pkh').textContent=PKM=='scrape'?'اختر مجلد حفظ نتائج السحب':'اختر مجلد الحفظ';pk.hidden=false;await pick(PKM=='scrape'?(M&&M.sdir)||'':localStorage.dest||'');}
async function pick(path){const r=await (await api("/api/dirs",{path,any:PKM=='scrape'})).json();
 if(PKM=='scrape'){PK=r;$('pkp').textContent=r.rel+(r.writable?'':'  (للقراءة فقط)');$('pku').disabled=r.root;
  const sc=[...r.roots.map(x=>({n:x.n,p:x.p})),{n:'panel-scraped (الافتراضي)',p:r.roots.find(x=>x.n=='تيرمكس').p+'/panel-scraped'}];const sh=r.roots.find(x=>x.n=='الذاكرة');
  if(sh)sc.push({n:'Download',p:sh.p+'/Download'},{n:'Documents',p:sh.p+'/Documents'});
  $('pkc').innerHTML=sc.map(x=>`<span data-a="${esc(x.p)}">${esc(x.n)}</span>`).join('');
  $('pkl').innerHTML=r.dirs.map(d=>`<div data-d="${esc(d)}">📁 ${esc(d)}</div>`).join('')||'<div style="color:var(--m)">لا توجد مجلدات فرعية هنا</div>';
  document.querySelectorAll('#pkl [data-d]').forEach(el=>el.onclick=()=>pick(r.path+'/'+el.dataset.d));
  document.querySelectorAll('#pkc [data-a]').forEach(el=>el.onclick=()=>pick(el.dataset.a));return;}
 if(r.noperm){PK=null;$('pkp').textContent='';$('pkc').innerHTML='';
  $('pkl').innerHTML=`<div>لا يوجد وصول لذاكرة الهاتف بعد.<br><br><button class="btn" onclick="pk.hidden=true;go('storage',{},load)">السماح بالوصول للذاكرة</button><br><small style="color:var(--m)">وافق على طلب أندرويد ثم افتح المنتقي مجدداً.</small></div>`;return;}
 PK=r;$('pkp').textContent=r.rel+(r.writable?'':'  (للقراءة فقط)');$('pku').disabled=r.root;
 const q=['Download','Movies','Music','DCIM','Documents','Pictures'];
 $('pkc').innerHTML=r.root?r.dirs.filter(d=>q.includes(d)).map(d=>`<span data-d="${esc(d)}">${esc(d)}</span>`).join(''):'';
 $('pkl').innerHTML=r.dirs.map(d=>`<div data-d="${esc(d)}">📁 ${esc(d)}</div>`).join('')||'<div style="color:var(--m)">لا توجد مجلدات فرعية هنا</div>';
 document.querySelectorAll('#pkl [data-d],#pkc [data-d]').forEach(el=>el.onclick=()=>pick(r.path+'/'+el.dataset.d));}
function pickUp(){if(PK&&!PK.root)pick(PK.path.replace(/\/[^\/]+$/,''));}
async function mk(){if(!PK)return;const n=prompt('اسم المجلد الجديد:');if(!n)return;
 const r=await (await api("/api/mkdir",{path:PK.path,name:n,any:PKM=='scrape'})).json();if(r.error)return alert(r.error);pick(r.path);}
async function choose(){if(!PK)return;if(!PK.writable)return alert('لا يمكن الحفظ في هذا المجلد');
 if(PKM=='scrape'){const r=await (await api("/api/config",{sdest:PK.path})).json();if(r.error)return alert(r.error);pk.hidden=true;st.textContent='نتائج السحب ستُحفظ في: '+PK.rel;return load();}localStorage.dest=PK.path;localStorage.destRel=PK.rel;saveCfg({dest:PK.path});showDest();pk.hidden=true;st.textContent='سيُحفظ في: '+PK.rel;dlList();}
// ---------- التشغيل ----------
let cLast="";
async function ckState(){const r=await (await api("/api/codestate")).json();$('cks').textContent=r.key?'✔ المفتاح محفوظ على هاتفك':'لم يُحفظ مفتاح بعد';}
async function ckSave(){const r=await (await api("/api/codekey",{key:$('ck').value.trim()})).json();if(r.error){$('cks').textContent=r.error;return;}$('ck').value='';ckState();}
async function cGen(fix){if(fix&&!cLast){$('cks').textContent='شغّل الكود أولاً';return;}
 $('cg').disabled=true;st.textContent='الذكاء الاصطناعي يكتب…';
 try{const r=await (await api("/api/code",{prompt:$('cq').value,lang:$('cl').value,code:fix?$('cc').value:'',output:fix?cLast:''})).json();
  if(r.error){say(' ⚠ '+r.error,'er');$('cks').textContent=r.error;}else{$('cc').value=r.code;cLast='';}}
 finally{$('cg').disabled=false;st.textContent='جاهز';}}
function cRun(){if(job||!confirm('تشغيل هذا الكود داخل Termux؟'))return;const n=o.textContent.length;
 go('code',{code:$('cc').value,lang:$('cl').value},()=>{cLast=o.textContent.slice(n);});}
ckState();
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
async function saveKey(){const k=$('akey').value.trim();if(!k)return;const r=await (await api("/api/aikey",{key:k})).json();
 if(r.error)return say('\n⚠ '+r.error+'\n','er');$('akey').value='';st.textContent='✔ حُفظ المفتاح على هاتفك';load();}
async function delKey(){if(!confirm('حذف مفتاح Gemini من الهاتف؟'))return;await api("/api/aikey",{key:""});load();}
function ai(task){const f=$('ars').value;if(!f)return say('\n⚠ اسحب صفحة أولاً\n','er');go('ai',{file:f,task,q:$('aq').value.trim()},load);}
async function stopJob(){if(job)await api("/api/stop",{job});}
async function view(kind,f){if(!f)return;const r=await (await api("/api/view",{kind,file:f})).json();say(`\n----- ${f} -----\n${r.code??r.error}\n`);}
tab(localStorage.tab);load();
</script></body></html>"""

if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--tool":
        sys.exit(tools_main(sys.argv[2], sys.argv[3:]))
    if len(sys.argv) >= 3 and sys.argv[1] == "--share":
        sys.exit(share_main(sys.argv[2]))
    if len(sys.argv) >= 7 and sys.argv[1] == "--scrape":
        sys.exit(scraper_main(sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5]), sys.argv[6], sys.argv[7] if len(sys.argv) > 7 else "-"))
    if len(sys.argv) >= 5 and sys.argv[1] == "--ai":
        sys.exit(ai_main(sys.argv[2], sys.argv[3], "" if sys.argv[4] == "-" else sys.argv[4]))
    url = f"http://{HOST}:{PORT}/?t={TOKEN}"
    print(f"\n  لوحة تيرمكس تعمل ✅\n  افتح الرابط:\n\n  {url}\n")
    print("  الأمر الحر:", "مفعّل" if ALLOW_SHELL else "معطّل (--allow-shell لتفعيله)", "\n  للإيقاف: Ctrl+C\n")
    try: subprocess.Popen(["termux-open-url", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception: pass
    try: ThreadingHTTPServer((HOST, PORT), H).serve_forever()
    except KeyboardInterrupt: print("\n  تم الإيقاف.")
