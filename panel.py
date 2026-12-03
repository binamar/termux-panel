#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
لوحة تيرمكس - النسخة المبسّطة (v0.2)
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
os.makedirs(SCRIPTS, exist_ok=True)
JOBS, LOCK = {}, threading.Lock()

RE_TARGET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-:/]{0,99}$")   # لا يبدأ بـ - ولا رموز shell
RE_PKG = re.compile(r"^[a-z0-9][a-z0-9+.\-]{0,60}$")

def target(p):
    v = str(p.get("target", "")).strip()
    if not RE_TARGET.match(v):
        raise ValueError("اكتب هدفاً صالحاً في الأعلى (مثل 192.168.1.1)")
    return v

def scripts():
    return sorted(f for f in os.listdir(SCRIPTS) if f.endswith((".py", ".sh")))

def script_path(p):
    f = str(p.get("file", ""))
    if f not in scripts():
        raise ValueError("السكربت غير موجود")
    return os.path.join(SCRIPTS, f)

sh = lambda c: ["bash", "-c", c]

# كل زر: (القسم، العنوان، الشرح، الأداة المطلوبة، دالة بناء الأمر)
ACTIONS = {
 "info":    ("device", "معلومات الجهاز", "النظام والمساحة والذاكرة", None,
             lambda p: sh("uname -sr; echo; df -h $HOME | tail -1; free -h 2>/dev/null | head -2")),
 "myip":    ("device", "عنواني", "عنوان IP لهاتفك في الشبكة", None,
             lambda p: sh("ifconfig 2>/dev/null | grep 'inet ' | grep -v 127.0.0.1 || ip -brief addr 2>/dev/null || echo 'ثبّت net-tools'")),
 "update":  ("device", "تحديث الحزم", "pkg update + upgrade بموافقة تلقائية", None,
             lambda p: sh("pkg update -y && yes | pkg upgrade -y")),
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
            return self.send(200, dict(buttons=btns, scripts=scripts(), dir=SCRIPTS, shell=ALLOW_SHELL))
        if r == "/api/preview":
            try: return self.send(200, {"cmd": shlex.join(ACTIONS[d["action"]][4](d.get("params", {})))})
            except Exception as e: return self.send(200, {"error": str(e)})
        if r == "/api/view":
            try:
                with open(script_path(d), encoding="utf-8", errors="replace") as f: return self.send(200, {"code": f.read(100_000)})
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

PAGE = r"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>لوحة تيرمكس</title>
<style>
:root{--bg:#0d1117;--c:#161b22;--l:#30363d;--t:#e6edf3;--m:#8b949e;--g:#2ea043;--r:#f85149;--y:#d29922}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--t);font:15px/1.5 system-ui,sans-serif;padding:12px 12px 46vh}
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px}.top b{font-size:18px}
.top a{color:var(--g);font-size:13px;text-decoration:none;border:1px solid var(--g);border-radius:8px;padding:4px 10px}
h4{margin:16px 0 6px;color:var(--m);font-size:13px;font-weight:500}
input,select{width:100%;background:var(--c);color:var(--t);border:1px solid var(--l);border-radius:10px;padding:10px;font:15px monospace;direction:ltr}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.b{background:var(--c);border:1px solid var(--l);border-radius:12px;padding:12px;text-align:right;color:var(--t);position:relative}
.b b{display:block;font-size:15px}.b small{color:var(--m);font-size:12px}
.b.off{opacity:.55}.b.off::after{content:"غير مثبتة";position:absolute;top:8px;left:8px;font-size:10px;color:var(--y)}
.row{display:flex;gap:6px;margin-top:6px}.row>*{flex:1}
.btn{background:var(--g);color:#fff;border:0;border-radius:10px;padding:10px;font-weight:600;flex:0 0 auto}
.btn.s{background:transparent;border:1px solid var(--l);color:var(--t)}
#hist span{display:inline-block;background:var(--c);border:1px solid var(--l);border-radius:16px;padding:3px 10px;margin:3px;font-size:12px}
#out{position:fixed;bottom:0;left:0;right:0;height:42vh;background:#010409;border-top:1px solid var(--l);display:flex;flex-direction:column}
.bar{display:flex;gap:6px;align-items:center;padding:6px 10px;border-bottom:1px solid var(--l)}.bar span{flex:1;font-size:13px;color:var(--m)}
.bar .btn{padding:5px 10px;font-size:13px}
#o{flex:1;margin:0;padding:10px;overflow:auto;direction:ltr;text-align:left;font:12px/1.45 monospace;white-space:pre-wrap;word-break:break-all}
.ok{color:var(--g)}.er{color:var(--r)}
</style></head><body>
<div class="top"><b>لوحة تيرمكس</b><a href="intent:#Intent;package=com.termux;end">الطرفية ↗</a></div>
<input id="tg" placeholder="الهدف: 192.168.1.1" oninput="localStorage.tg=this.value">
<h4>الشبكة</h4><div class="grid" id="net"></div>
<h4>الجهاز</h4><div class="grid" id="device"></div>
<h4>سكربتاتي <small id="sd"></small></h4>
<div class="row"><select id="sc"></select><button class="btn s" onclick="view()">اقرأ</button><button class="btn" onclick="go('script',{file:sc.value})">شغّل</button></div>
<div id="shbox" hidden><h4>أمر حر</h4><div class="row"><input id="cm" placeholder="ls -la" onkeydown="event.key=='Enter'&&go('shell',{cmd:cm.value})"><button class="btn" onclick="go('shell',{cmd:cm.value})">نفّذ</button></div></div>
<h4>آخر الأوامر</h4><div id="hist"></div>
<div id="out"><div class="bar"><span id="st">جاهز</span>
<button class="btn s" onclick="stopJob()">إيقاف</button><button class="btn s" onclick="navigator.clipboard.writeText(o.textContent)">نسخ</button><button class="btn s" onclick="o.textContent=''">مسح</button></div><pre id="o"></pre></div>
<script>
const T="__T__";let job=null,M;
const $=id=>document.getElementById(id),o=$('o'),st=$('st'),tg=$('tg'),sc=$('sc'),cm=$('cm');
const api=(p,b)=>fetch(p,{method:"POST",headers:{"X-Token":T},body:JSON.stringify(b||{})});
const esc=s=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const say=(t,c)=>{const s=document.createElement('span');if(c)s.className=c;s.textContent=t;o.append(s);o.scrollTop=1e9};
tg.value=localStorage.tg||"";
async function load(){M=await (await api("/api/meta")).json();
 for(const s of ["net","device"])$(s).innerHTML=M.buttons.filter(b=>b.sec==s).map(b=>
  `<button class="b ${b.ok?'':'off'}" onclick="${b.ok?`go('${b.id}')`:`install('${b.tool}')`}"><b>${esc(b.title)}</b><small>${esc(b.hint)}</small></button>`).join('');
 sc.innerHTML=M.scripts.map(f=>`<option>${esc(f)}</option>`).join('')||'<option value="">لا توجد سكربتات</option>';
 $('sd').textContent=M.dir;$('shbox').hidden=!M.shell;hist();}
function install(t){if(confirm(`الأداة ${t} غير مثبتة. تثبيتها الآن؟`))go('install',{pkg:t},load);}
function hist(){const h=JSON.parse(localStorage.h||"[]");
 $('hist').innerHTML=h.map(c=>`<span onclick="navigator.clipboard.writeText(this.textContent);st.textContent='نُسخ الأمر'">${esc(c)}</span>`).join('')||'<small style="color:var(--m)">لا شيء بعد. اضغط على أمر لنسخه.</small>';}
async function go(id,p,after){
 if(job){st.textContent="يوجد أمر يعمل، أوقفه أولاً";return;}
 p=p||{target:tg.value.trim()};
 const r=await api("/api/run",{action:id,params:p});
 if(!r.ok){const e=await r.json();say("\n⚠ "+e.error+"\n","er");if(e.missing)install(e.missing=="nmap"?"nmap":e.missing);return;}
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
async function view(){if(!sc.value)return;const r=await (await api("/api/view",{file:sc.value})).json();say(`\n----- ${sc.value} -----\n${r.code??r.error}\n`);}
load();
</script></body></html>"""

if __name__ == "__main__":
    url = f"http://{HOST}:{PORT}/?t={TOKEN}"
    print(f"\n  لوحة تيرمكس تعمل ✅\n  افتح الرابط:\n\n  {url}\n")
    print("  الأمر الحر:", "مفعّل" if ALLOW_SHELL else "معطّل (--allow-shell لتفعيله)", "\n  للإيقاف: Ctrl+C\n")
    try: subprocess.Popen(["termux-open-url", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception: pass
    try: ThreadingHTTPServer((HOST, PORT), H).serve_forever()
    except KeyboardInterrupt: print("\n  تم الإيقاف.")
