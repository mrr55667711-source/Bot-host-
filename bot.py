import asyncio
import hashlib
import html
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipfile
from logging.handlers import RotatingFileHandler
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer

class _Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")
    def log_message(self, *args):
        pass

threading.Thread(
    target=lambda: HTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), _Health).serve_forever(),
    daemon=True,
).start()


# ---- লাইব্রেরি না থাকলে নিজে ইনস্টল করে নেয় ----
_LIBS = Path(__file__).parent / ".libs"
sys.path.insert(0, str(_LIBS))
try:
    import telegram  # noqa: F401
except ImportError:
    print("Installing python-telegram-bot...", flush=True)
    subprocess.check_call(
        [sys.executable, "-m", "pip", "install", "python-telegram-bot>=21",
         "--target", str(_LIBS), "--quiet", "--disable-pip-version-check"]
    )
    import importlib
    importlib.invalidate_caches()
    import telegram  # noqa: F401
# -----------------------------------------------

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup as Markup,
    InputMediaPhoto,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.error import BadRequest, Conflict, TelegramError
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)


def _load_config_env():
    f = Path(__file__).parent / "config.env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_config_env()

# ================== কনফিগ ==================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
OWNER_ID = int(os.getenv("OWNER_ID", "8565713504"))
OWNER_NAME = "RB OWNER RABBI"
OWNER_USERNAME = "@RB_LEADER_RABBI"
BRAND = "RB TEAM HOST"
VERSION = "v2.0"
EXTRA_ADMINS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
ADMINS = {OWNER_ID} | EXTRA_ADMINS
MAX_ZIP_MB = 20
MAIN_CANDIDATES = ["main.py", "bot.py", "app.py", "run.py", "index.py"]
COLORS = os.getenv("BUTTON_COLORS", "1") != "0"   # রঙিন বাটন; সমস্যা হলে 0 দিন
# ===========================================

DATA = Path(os.getenv("DATA_DIR", str(Path(__file__).parent / "data")))
BASE = DATA / "hosted"
DB_FILE = DATA / "db.json"
BANNERS = Path(__file__).parent / "banners"
PEND = DATA / "pending"      # অনুমোদনের অপেক্ষায় থাকা জিপ
FILES = DATA / "files"       # অনুমোদিত বটের আসল জিপ
for _d in (BASE, PEND, FILES):
    _d.mkdir(parents=True, exist_ok=True)
PROCS: dict[str, subprocess.Popen] = {}
PREWARM_LOCK = threading.Lock()
PREWARM_FAIL: dict[str, float] = {}
_LAST_CONFLICT_MSG = [0.0]
RESTARTS: dict[str, list[float]] = {}
BANNER_IDS: dict[str, str] = {}   # একবার আপলোড হলে file_id মনে রাখে
DEPLOYING: set[str] = set()       # যেসব বটের ডিপ্লয় এখন চলছে
DEPLOY_CANCEL: set[str] = set()   # যেগুলোর ডিপ্লয় বাতিল চাওয়া হয়েছে
PIP_CMD = [sys.executable, "-m", "pip"]
WHOLE_TIMEOUT = 300     # সব লাইব্রেরি একসাথে ইনস্টলের সর্বোচ্চ সময় (সেকেন্ড)
PKG_TIMEOUT = 120       # একটা একটা করে ইনস্টলে প্রতিটির সর্বোচ্চ সময়
FALLBACK_TOTAL = 300    # ফলব্যাক ধাপের মোট সর্বোচ্চ সময়


class InstallCancelled(Exception):
    pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("hosting")


# =====================================================
#                       ডাটাবেস
# =====================================================
def load_db():
    db = {}
    for f in (DB_FILE, DB_FILE.with_suffix(".bak")):
        try:
            db = json.loads(f.read_text(encoding="utf-8"))
            break
        except FileNotFoundError:
            continue
        except Exception:
            logging.exception("database file is broken: %s", f)
    db.setdefault("bots", {})
    db.setdefault("users", {})
    db.setdefault("settings", {})
    db.setdefault("pending", {})
    db["settings"].setdefault("mode", "public")
    db["settings"].setdefault("max_bots", 2)
    return db


def save_db(db):
    tmp = DB_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(db, fh, indent=2, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    if DB_FILE.exists():
        try:
            json.loads(DB_FILE.read_text(encoding="utf-8"))
            shutil.copy2(DB_FILE, DB_FILE.with_suffix(".bak"))
        except Exception:
            pass
    os.replace(tmp, DB_FILE)


DB = load_db()


# =====================================================
#                       হেল্পার
# =====================================================
def esc(s) -> str:
    return html.escape(str(s))


def is_admin(uid: int) -> bool:
    return uid in ADMINS


def sanitize(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)[:40] or "bot"


def is_running(key: str) -> bool:
    p = PROCS.get(key)
    return p is not None and p.poll() is None


def get_user(uid) -> dict:
    return DB["users"].setdefault(
        str(uid),
        {"name": "(not started yet)", "username": "", "joined": time.strftime("%Y-%m-%d"),
         "banned": False, "allowed": False},
    )


def can_host(uid: int) -> bool:
    if is_admin(uid):
        return True
    u = get_user(uid)
    if u["banned"]:
        return False
    if DB["settings"]["mode"] == "public":
        return True
    return u["allowed"]


def limit_of(uid: int):
    """None = সীমাহীন (অ্যাডমিন)। নইলে ইউজারের নিজস্ব লিমিট, না থাকলে ডিফল্ট।"""
    if is_admin(uid):
        return None
    custom = get_user(uid).get("limit")
    return custom if custom is not None else DB["settings"]["max_bots"]


def limit_text(uid: int) -> str:
    lim = limit_of(uid)
    return "∞" if lim is None else str(lim)


def slot_count(uid: int) -> int:
    """চালু বট + অনুমোদনের অপেক্ষায় থাকা নতুন বট।"""
    keys = {k for k, v in DB["bots"].items() if v["owner"] == uid}
    keys |= {k for k, v in DB["pending"].items() if v["owner"] == uid}
    return len(keys)


def can_manage(uid: int, key: str) -> bool:
    b = DB["bots"].get(key)
    return b is not None and (b["owner"] == uid or is_admin(uid))


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024


def dir_size(p: Path) -> int:
    try:
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
    except Exception:
        return 0


def fmt_uptime(sec: float) -> str:
    sec = int(sec)
    d, r = divmod(sec, 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    parts = ([f"{d}d"] if d else []) + ([f"{h}h"] if h or d else []) + ([f"{m}m"] if m or h or d else []) + [f"{s}s"]
    return " ".join(parts)


def proc_mem(pid: int):
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except Exception:
        return None
    return None


def safe_extract(zip_path: Path, dest: Path):
    dest = dest.resolve()
    with zipfile.ZipFile(zip_path) as z:
        for m in z.infolist():
            target = (dest / m.filename).resolve()
            if not str(target).startswith(str(dest)):
                raise ValueError("Invalid file path found")
        z.extractall(dest)
    # ম্যাক/উইন্ডোজের আবর্জনা সরানো
    for junk in ("__MACOSX", ".DS_Store", "Thumbs.db"):
        j = dest / junk
        if j.is_dir():
            shutil.rmtree(j, ignore_errors=True)
        elif j.exists():
            j.unlink()
    # জিপের ভেতরে একটাই ফোল্ডার থাকলে তার সব ফাইল উপরে তুলে আনা (ফোল্ডারের ভেতর ফোল্ডার হলেও)
    for _ in range(3):
        items = list(dest.iterdir())
        if len(items) == 1 and items[0].is_dir():
            tmp = dest / ".__flat__"
            items[0].rename(tmp)
            for f in tmp.iterdir():
                shutil.move(str(f), str(dest / f.name))
            tmp.rmdir()
        else:
            break


def _pip_run(args, target, timeout, on_line, cancelled):
    """pip চালায় ও আউটপুট লাইন ধরে ধরে on_line() এ পাঠায়।
    টাইমআউট বা বাতিল হলে পুরো প্রসেস-গ্রুপ মেরে ফেলে। ফেরত: (সফল?, শেষ কয়েক লাইন)"""
    cmd = [*PIP_CMD, "install", "--disable-pip-version-check", "--no-input",
           "--progress-bar", "off", "--prefer-binary", "--retries", "2", "--timeout", "25",
           "--target", str(target), *args]
    env = {**os.environ, "PIP_NO_COLOR": "1", "PYTHONUNBUFFERED": "1"}
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         text=True, bufsize=1, env=env, start_new_session=True)
    tail: list[str] = []

    def reader():
        for line in p.stdout:
            line = line.strip()
            if line:
                tail.append(line)
                del tail[:-30]
                on_line(line)

    t = threading.Thread(target=reader, daemon=True)
    t.start()

    def kill():
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        except Exception:
            pass
        try:
            p.wait(timeout=5)
        except Exception:
            pass

    start = time.time()
    while p.poll() is None:
        if cancelled():
            kill()
            raise InstallCancelled()
        if time.time() - start > timeout:
            kill()
            t.join(timeout=2)
            return False, "Timeout: it took too long"
        time.sleep(0.3)
    t.join(timeout=3)
    return p.returncode == 0, "\n".join(tail[-8:])


def install_requirements(req: Path, target: Path, on_status, cancelled):
    """আগে সব একসাথে ইনস্টল করে; না হলে একটা একটা করে। ফেরত: (বাদ পড়া লাইব্রেরির তালিকা, শেষ এরর)।
    on_status(text) এ বর্তমান ধাপ জানায় (লাইভ প্রগ্রেসের জন্য)।"""
    def on_line(line):
        if re.match(r"(Collecting|Downloading|Installing collected|Building wheel|Successfully|Using cached)", line):
            on_status(line[:70])

    on_status("Installing all libraries together")
    ok, err = _pip_run(["-r", str(req)], target, WHOLE_TIMEOUT, on_line, cancelled)
    if ok:
        return [], ""

    specs = []
    for line in req.read_text(errors="ignore").splitlines():
        spec = line.split("#")[0].strip()
        if spec and not spec.startswith("-"):
            specs.append(spec)
    skipped, last_err = [], err
    deadline = time.time() + FALLBACK_TOTAL
    for i, spec in enumerate(specs, 1):
        name = re.split(r"[<>=!~\[;\s@]", spec)[0]
        if time.time() > deadline:
            skipped.append(name)
            continue
        on_status(f"({i}/{len(specs)}) Installing {name} separately")
        ok, e = _pip_run([spec], target, PKG_TIMEOUT, on_line, cancelled)
        if not ok:
            skipped.append(name)
            last_err = e
    return skipped, last_err


def find_main(d: Path):
    for c in MAIN_CANDIDATES:
        if (d / c).exists():
            return c
    pys = list(d.glob("*.py"))
    return pys[0].name if len(pys) == 1 else None


def uses_host_token(d: Path) -> bool:
    """হোস্টেড বটে হোস্ট বটের টোকেন থাকলে হোস্ট বট আর মেসেজ পায় না।"""
    for root, dirs, files in os.walk(d):
        dirs[:] = [x for x in dirs if x != ".libs"]
        for n in files:
            if n.endswith((".py", ".env", ".json", ".txt", ".ini")):
                try:
                    if BOT_TOKEN in Path(root, n).read_text(errors="ignore"):
                        return True
                except OSError:
                    pass
    return False


def kill_orphans():
    """আগের রান থেকে বেঁচে থাকা হোস্টেড বট বন্ধ করে, যাতে ডাবল কপি না চলে।"""
    for key, info in DB["bots"].items():
        pid = info.get("pid")
        if not pid:
            continue
        try:
            if Path(os.readlink(f"/proc/{pid}/cwd")) == (BASE / key).resolve():
                os.killpg(pid, signal.SIGKILL)
                logging.info("killed orphan %s (pid %s)", key, pid)
        except OSError:
            pass


def start_proc(key: str):
    info = DB["bots"][key]
    d = BASE / key
    if uses_host_token(d):
        info["running"] = False
        save_db(DB)
        raise RuntimeError("This bot uses the host bot's token; not started")
    logf = open(d / "bot.log", "a")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(d),
        "PYTHONPATH": str(d / ".libs"),
        "PYTHONUNBUFFERED": "1",
    }
    PROCS[key] = subprocess.Popen(
        [sys.executable, info["main"]],
        cwd=d, stdout=logf, stderr=subprocess.STDOUT,
        env=env, start_new_session=True,
    )
    info["pid"] = PROCS[key].pid
    info["running"] = True
    info["started"] = time.time()
    save_db(DB)


def _kill_proc(key: str):
    """ব্লকিং অংশ (সর্বোচ্চ ~৫ সেকেন্ড লাগতে পারে), তাই async কোড থেকে থ্রেডে চালানো হয়।"""
    p = PROCS.get(key)
    if p and p.poll() is None:
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGTERM)
            p.wait(timeout=5)
        except Exception:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            except Exception:
                pass
    PROCS.pop(key, None)


def stop_proc(key: str):
    _kill_proc(key)
    if key in DB["bots"]:
        DB["bots"][key]["running"] = False
        save_db(DB)


async def astop(key: str):
    """বট বন্ধ করে, কিন্তু ইভেন্ট লুপ আটকায় না।"""
    await asyncio.to_thread(_kill_proc, key)
    if key in DB["bots"]:
        DB["bots"][key]["running"] = False
        save_db(DB)


# =====================================================
#             লাইব্রেরি প্রি-ওয়ার্ম
# =====================================================
def prewarm_libs(trust_existing: bool = False):
    """হোস্টেড বটের লাইব্রেরি আগে থেকেই ইনস্টল করে রাখে, যাতে ফেইলওভারে বট সঙ্গে সঙ্গে চালু হয়।
    trust_existing=True হলে আগে থেকে থাকা .libs না মুছে মেনে নেয় (সক্রিয় সার্ভারের জন্য)।"""
    with PREWARM_LOCK:
        for d in (sorted(BASE.iterdir()) if BASE.exists() else []):
            req = d / "requirements.txt"
            if not d.is_dir() or not req.exists():
                continue
            sha = hashlib.sha256(req.read_bytes()).hexdigest()
            libs = d / ".libs"
            marker = libs / ".req_sha"
            try:
                if marker.read_text() == sha:
                    continue
            except OSError:
                pass
            if trust_existing and libs.is_dir() and any(libs.iterdir()):
                try:
                    marker.write_text(sha)
                except OSError:
                    pass
                continue
            if time.time() - PREWARM_FAIL.get(d.name, 0) < 600:
                continue
            log.info("prewarm libraries for %s", d.name)
            shutil.rmtree(libs, ignore_errors=True)
            try:
                skipped, _err = install_requirements(req, libs, lambda t: None, lambda: False)
            except Exception:
                log.exception("prewarm failed %s", d.name)
                PREWARM_FAIL[d.name] = time.time()
                continue
            libs.mkdir(exist_ok=True)
            if skipped:
                PREWARM_FAIL[d.name] = time.time()
                log.warning("prewarm %s: skipped %s", d.name, skipped)
            else:
                try:
                    marker.write_text(sha)
                except OSError:
                    pass


# =====================================================
#                  ডিজাইন সিস্টেম (UI)
# =====================================================
def B(text: str, data: str, style: str | None = None) -> InlineKeyboardButton:
    """রঙিন বাটন: style = primary (নীল) / success (সবুজ) / danger (লাল)"""
    if style and COLORS:
        return InlineKeyboardButton(text, callback_data=data, api_kwargs={"style": style})
    return InlineKeyboardButton(text, callback_data=data)


def bold(s: str) -> str:
    """গাঢ় লেখা; শুধু সংখ্যার আইডি ট্যাপ করে কপি করার জন্য code থাকে।"""
    s = re.sub(r"<code>(?!-?\d+</code>)(.*?)</code>", r"\1", s, flags=re.S)
    s = re.sub(r"<code>(-?\d+)</code>", r"</b><code>\1</code><b>", s)
    return f"<b>{s}</b>".replace("<b></b>", "")


def card(title: str, rows=None, note: str | None = None) -> str:
    body = f"◆ <b>{esc(title)}</b>\n━━━━━━━━━━━━━━━━━━"
    if rows:
        body += "\n" + "\n".join(bold(f"• {k}: {v}") for k, v in rows)
    out = f"<blockquote>{body}</blockquote>"
    if note:
        out += "\n" + (note if "<pre>" in note else bold(note))
    return out + f"\n\n<b>{BRAND}</b> {VERSION}"


def progress(title: str, pct: int, label: str) -> str:
    filled = max(0, min(10, pct // 10))
    bar = "▰" * filled + "▱" * (10 - filled)
    return (f"<blockquote>◆ <b>{esc(title)}</b>\n━━━━━━━━━━━━━━━━━━\n"
            f"{bar}  <b>{pct}%</b>\n{label}</blockquote>")


async def safe_edit(msg, text, kb=None):
    if msg is None:
        return
    try:
        await msg.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except TelegramError as e:
        if "not modified" not in str(e).lower():
            log.warning("edit failed: %s", e)


def _banner_ok(name) -> bool:
    return bool(name) and (name in BANNER_IDS or (BANNERS / f"{name}.jpg").exists())


def _media(name):
    return BANNER_IDS.get(name) or (BANNERS / f"{name}.jpg").read_bytes()


def _remember(name, m):
    try:
        if m is not None and getattr(m, "photo", None):
            BANNER_IDS[name] = m.photo[-1].file_id
    except Exception:
        pass


async def _deliver(update, ctx, banner, text, kb, new):
    q = update.callback_query
    old = q.message if (q and not new) else None
    has = _banner_ok(banner) and len(re.sub(r"<[^>]+>", "", text)) <= 1000

    if old is not None:
        if old.document:          # ফাইল মেসেজ মুছবো না, নতুন মেসেজ পাঠাবো
            old = None
    if old is not None:
        if old.photo:
            if has:
                m = await q.edit_message_media(
                    InputMediaPhoto(_media(banner), caption=text, parse_mode="HTML"), reply_markup=kb)
                _remember(banner, m)
                return
            if len(re.sub(r"<[^>]+>", "", text)) <= 1000:
                await q.edit_message_caption(caption=text, parse_mode="HTML", reply_markup=kb)
                return
        elif not has:
            await q.edit_message_text(text, parse_mode="HTML", reply_markup=kb)
            return

    chat_id = update.effective_chat.id
    if has:
        m = await ctx.bot.send_photo(chat_id, _media(banner), caption=text,
                                     parse_mode="HTML", reply_markup=kb)
        _remember(banner, m)
    else:
        await ctx.bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=kb)
    if old is not None:
        try:
            await old.delete()
        except TelegramError:
            pass


async def render(update, ctx, make, new=False):
    """make() -> (banner, html_text, markup). রঙিন বাটনে সমস্যা হলে নিজে থেকে সাধারণ বাটনে ফিরে যায়।"""
    global COLORS
    for attempt in (1, 2):
        banner, text, kb = make()
        try:
            await _deliver(update, ctx, banner, text, kb, new)
            return
        except BadRequest as e:
            msg = str(e).lower()
            if "not modified" in msg:
                return
            if attempt == 1 and COLORS and ("style" in msg or "button" in msg):
                log.warning("রঙিন বাটন কাজ করছে না, বন্ধ করা হলো: %s", e)
                COLORS = False
                continue
            raise


# ---------------- রিপ্লাই কিবোর্ড (নিচের মেনু) ----------------
KB_BOTS, KB_UP, KB_PROF = "🤖 My Bots", "📤 Upload Bot", "👤 Profile"
KB_HELP, KB_OWNER, KB_ADMIN = "❓ Help", "👑 Owner", "🔧 Admin Panel"
MENU_LABELS = {KB_BOTS, KB_UP, KB_PROF, KB_HELP, KB_OWNER, KB_ADMIN}


def reply_kb(uid: int):
    rows = [[KB_BOTS, KB_UP], [KB_PROF, KB_HELP], [KB_OWNER]]
    if is_admin(uid):
        rows.append([KB_ADMIN])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


# ---------------- স্ক্রিন: ইউজার ----------------
def user_bots(uid):
    return {k: v for k, v in DB["bots"].items() if v["owner"] == uid}


def scr_home(uid):
    n = len(user_bots(uid))
    lim = limit_text(uid)
    mode = "🌍 Public" if DB["settings"]["mode"] == "public" else "🔒 Private"
    text = card("WELCOME", [
        ("Hosting", "<code>24/7 Online</code>"),
        ("Your Slots", f"<code>{n} / {lim}</code>"),
        ("Access", f"<code>{mode}</code>"),
    ], note="📦 Send your Python bot as a <b>.zip</b> to get it online.\n"
            f"👑 Owner: <b>{esc(OWNER_NAME)}</b> ({esc(OWNER_USERNAME)})")
    rows = [
        [B("🤖 My Bots", "ui:bots", "primary"), B("📤 Upload Bot", "ui:upload", "success")],
        [B("👤 Profile", "ui:profile"), B("❓ Help", "ui:help")],
        [B("👑 Owner", "ui:owner")],
    ]
    if is_admin(uid):
        rows.append([B("🔧 Admin Panel", "adm:home", "danger")])
    return "home", text, Markup(rows)


def scr_bots(uid, all_=False):
    items = [(k, v) for k, v in DB["bots"].items() if all_ or v["owner"] == uid]
    if all_:
        run = sum(1 for k, _ in items if is_running(k))
        rows_t = [("Total", f"<code>{len(items)}</code>"), ("Running", f"<code>{run}</code>")]
        title = "ALL BOTS"
    else:
        lim = limit_text(uid)
        rows_t = [("Slots", f"<code>{len(items)} / {lim}</code>")]
        title = "YOUR BOTS"
    note = None if items else "📭 No bots yet. Tap <b>Upload</b> and send a .zip."
    kb = []
    for k, v in items[:20]:
        r = is_running(k)
        kb.append([B(f"{'🟢' if r else '🔴'} {v['name'].upper()}", f"b:open:{k}", "success" if r else None)])
    if all_:
        kb.append([B("🔙 ADMIN PANEL", "adm:home", "primary")])
    else:
        kb.append([B("➕ UPLOAD", "ui:upload", "success"), B("🔙 MAIN MENU", "ui:home", "primary")])
    return "bots", card(title, rows_t, note), Markup(kb)


def who(uid) -> str:
    u = get_user(uid)
    un = f" @{esc(u['username'])}" if u["username"] else ""
    return f'<a href="tg://user?id={uid}">{esc(u["name"])[:30]}</a>{un}'


def state_of(key) -> str:
    info = DB["bots"][key]
    if is_running(key):
        return "🟢"
    if info.get("locked"):
        return "🔒"
    return "💥" if info.get("running") else "🔴"


def nav_row(prefix, page, pages):
    return [B("◀️", f"{prefix}:{page - 1}") if page > 0 else B("·", "adm:noop"),
            B(f"{page + 1}/{pages}", "adm:noop"),
            B("▶️", f"{prefix}:{page + 1}") if page < pages - 1 else B("·", "adm:noop")]


def paginate(items, page, per):
    pages = max(1, (len(items) + per - 1) // per)
    page = max(0, min(page, pages - 1))
    return items[page * per:(page + 1) * per], page, pages


def scr_files(page=0):
    """ইউজার অনুযায়ী সাজানো ফাইল লিস্ট।"""
    owners: dict[int, list[str]] = {}
    for k, v in DB["bots"].items():
        owners.setdefault(v["owner"], []).append(k)
    ordered = sorted(owners.items(), key=lambda x: -len(x[1]))
    part, page, pages = paginate(ordered, page, 6)
    blocks, kb = [], []
    for i, (uid, keys) in enumerate(part, page * 6 + 1):
        run = sum(1 for k in keys if is_running(k))
        blocks.append(f"<b>{i}.</b> {who(uid)}\n    🆔 <code>{uid}</code>\n"
                      f"    📦 Files: <b>{len(keys)}</b>  ·  🟢 Running: <b>{run}</b>  ·  "
                      f"📤 Total uploads: <b>{get_user(uid).get('uploads', len(keys))}</b>")
        kb.append([B(f"📂 {get_user(uid)['name'][:22]} ({len(keys)})", f"adm:uf:{uid}:0", "primary")])
    note = "\n\n".join(blocks) if blocks else "📭 No files hosted yet."
    kb.append(nav_row("adm:files", page, pages))
    kb.append([B("🔙 ADMIN PANEL", "adm:home")])
    rows = [("Users", f"<code>{len(owners)}</code>"), ("Total Files", f"<code>{len(DB['bots'])}</code>"),
            ("Running", f"<code>{sum(1 for k in DB['bots'] if is_running(k))}</code>")]
    return "files", card("HOSTED FILE LIST", rows, note), Markup(kb)


def scr_user_files(uid, page=0):
    keys = [k for k, v in DB["bots"].items() if v["owner"] == uid]
    part, page, pages = paginate(keys, page, 6)
    blocks, kb = [], []
    for i, k in enumerate(part, page * 6 + 1):
        v = DB["bots"][k]
        blocks.append(f"<b>{i}.</b> {state_of(k)} <code>{esc(v['name'])}</code>\n"
                      f"    📄 {esc(v['main'])} · 💾 {human_size(dir_size(BASE / k))}\n"
                      f"    🕒 {esc(v.get('created', '—'))}")
        kb.append([B(f"{state_of(k)} {v['name'][:20]}", f"b:open:{k}"),
                   B("⏹ Off", f"adm:off:{k}", "danger") if is_running(k) else B("▶️ On", f"adm:on:{k}", "success"),
                   B("📥", f"adm:get:{k}", "primary")])
    kb.append(nav_row(f"adm:uf:{uid}", page, pages))
    if keys:
        kb.append([B("📥 All Files", f"adm:getall:{uid}", "primary"), B("⏹ All Off", f"adm:offall:{uid}", "danger")])
    kb.append([B("🔙 File List", "adm:files:0")])
    note = f"👤 {who(uid)}\n🆔 <code>{uid}</code>\n\n" + ("\n\n".join(blocks) or "📭 No files.")
    return "files", card("USER FILES", note=note), Markup(kb)


def scr_pending(page=0):
    items = sorted(DB["pending"].items(), key=lambda x: x[1]["time"])
    part, page, pages = paginate(items, page, 4)
    blocks, kb = [], []
    for i, (k, p) in enumerate(part, page * 4 + 1):
        blocks.append(f"<b>{i}.</b> <code>{esc(p['name'])}</code>\n    {who(p['owner'])} · <code>{p['owner']}</code>")
        kb.append([B(f"✅ {i}", f"ap:ok:{p['rid']}", "success"), B(f"📥 {i}", f"ap:get:{p['rid']}", "primary"),
                   B(f"❌ {i}", f"ap:no:{p['rid']}", "danger")])
    kb.append(nav_row("adm:pend", page, pages))
    kb.append([B("🔙 ADMIN PANEL", "adm:home")])
    note = "\n\n".join(blocks) or "✨ Nothing is waiting for approval."
    return "pending", card(f"PENDING ({len(items)})", note=note), Markup(kb)


def file_names(key) -> list[str]:
    d = BASE / key
    return sorted(str(f.relative_to(d)) for f in d.rglob("*")
                  if f.is_file() and ".libs" not in f.parts and "__pycache__" not in f.parts and f.name != "bot.log")


def file_summary(key) -> str:
    """লম্বা লিস্টের বদলে ফোল্ডার অনুযায়ী ছোট সারাংশ।"""
    folders: dict[str, int] = {}
    root = []
    for n in file_names(key):
        parts = Path(n).parts
        if len(parts) > 1:
            folders[parts[0]] = folders.get(parts[0], 0) + 1
        else:
            root.append(n)
    total = sum(folders.values()) + len(root)
    lines = [f"📁 <b>Project Files: {total}</b>"]
    top = sorted(folders.items(), key=lambda x: -x[1])
    lines += [f"   📂 {esc(f[:24])}  —  {c}" for f, c in top[:4]]
    if len(top) > 4:
        lines.append(f"   📂 Other folders  —  {sum(c for _, c in top[4:])}")
    if root:
        lines.append(f"   📄 Main folder files  —  {len(root)}")
    return "\n".join(lines)


def scr_control(key, viewer):
    info = DB["bots"].get(key)
    if not info:
        return scr_bots(viewer)
    running = is_running(key)
    if info.get("locked"):
        status = "🔒 Stopped by Admin"
    elif running:
        status = "🟢 Running"
    elif info.get("running"):
        status = "💥 Crashed"
    else:
        status = "🔴 Stopped"
    rows = [("📶 Status", f"<b>{status}</b>")]
    if running:
        mem = proc_mem(PROCS[key].pid)
        rows.append(("⏱ Uptime", f"<code>{fmt_uptime(time.time() - info.get('started', time.time()))}</code>"))
        rows.append(("🧠 Memory", f"<code>{human_size(mem) if mem else '—'}</code>"))
    rows.append(("🚀 Main File", f"<code>{esc(info['main'])}</code>"))
    rows.append(("💾 Size", f"<code>{human_size(dir_size(BASE / key))}</code>"))
    rows.append(("📅 Added", f"<code>{esc(info.get('created', '—'))}</code>"))
    note = None
    if is_admin(viewer):
        note = f"👤 <b>Owner:</b> {who(info['owner'])}\n🆔 <code>{info['owner']}</code>\n\n{file_summary(key)}"
    text = card(info["name"][:40], rows, note)
    first = ([B("⏹ Stop", f"b:stop:{key}", "danger"), B("🔄 Restart", f"b:restart:{key}", "success")]
             if running else [B("▶️ Start", f"b:start:{key}", "success"), B("🔄 Restart", f"b:restart:{key}", "primary")])
    back = B("🔙 My Bots", "ui:bots", "primary") if info["owner"] == viewer else B("🔙 All Bots", "adm:bots", "primary")
    extra = [[B("📥 Download", f"adm:get:{key}", "primary"),
              B("📂 All Files", f"adm:uf:{info['owner']}:0")]] if is_admin(viewer) else []
    kb = Markup([first,
                 [B("⚡ Live Logs", f"b:logs:{key}", "primary"), B("🔃 Refresh", f"b:open:{key}")],
                 *extra,
                 [B("🗑 Delete", f"b:del:{key}", "danger")],
                 [back]])
    return "control", text, kb


def scr_confirm(key):
    info = DB["bots"].get(key, {"name": "?"})
    text = card("CONFIRM DELETE", note=f"⚠️ Delete <b>{esc(info['name'])}</b>?\n"
                                       "This bot and all its files will be permanently deleted.")
    return "confirm", text, Markup([[B("✅ Delete", f"b:delok:{key}", "danger"), B("✖ Cancel", f"b:open:{key}", "primary")]])


def scr_upload():
    text = card("UPLOAD BOT", [
        ("Format", "<code>.zip</code>"),
        ("Main file", "<code>main.py / bot.py / app.py</code>"),
        ("Libraries", "<code>requirements.txt</code>"),
        ("Max size", f"<code>{MAX_ZIP_MB} MB</code>"),
    ], note="📎 Now send your zip file in this chat.")
    return "upload", text, Markup([[B("🔙 MAIN MENU", "ui:home", "primary")]])


def scr_profile(uid):
    u = get_user(uid)
    role = "👑 Admin" if is_admin(uid) else ("✅ Allowed" if u["allowed"] else "👤 User")
    lim = limit_text(uid)
    text = card("PROFILE", [
        ("Name", f"<code>{esc(u['name'])}</code>"),
        ("ID", f"<code>{uid}</code>"),
        ("Role", f"<code>{role}</code>"),
        ("Bots", f"<code>{len(user_bots(uid))} / {lim}</code>"),
        ("Joined", f"<code>{esc(u['joined'])}</code>"),
    ])
    return "profile", text, Markup([[B("🔙 MAIN MENU", "ui:home", "primary")]])


def scr_help():
    text = card("HOW IT WORKS", note=(
        "1️⃣ Tap <b>Upload Bot</b> and send your bot as a <b>.zip</b>\n"
        "2️⃣ Include <code>main.py</code> and, if needed, <code>requirements.txt</code>\n"
        "3️⃣ Your bot token must be inside your code\n"
        "🛡 Your bot starts only after an admin reviews and approves it\n"
        "4️⃣ Control it from <b>My Bots</b>: Start / Stop / Logs\n\n"
        "ℹ️ Only polling bots will work (<code>run_polling</code>)"))
    return "help", text, Markup([[B("🔙 MAIN MENU", "ui:home", "primary")]])


def scr_owner():
    text = card("OWNER", [
        ("Name", f"<code>{esc(OWNER_NAME)}</code>"),
        ("Username", f"<code>{esc(OWNER_USERNAME)}</code>"),
        ("ID", f"<code>{OWNER_ID}</code>"),
    ])
    kb = Markup([[InlineKeyboardButton("💬 Contact Owner", url=f"https://t.me/{OWNER_USERNAME.lstrip('@')}")],
                 [B("🔙 MAIN MENU", "ui:home", "primary")]])
    return "owner", text, kb


# ---------------- স্ক্রিন: অ্যাডমিন ----------------
def scr_admin_home():
    mode = "🌍 Public" if DB["settings"]["mode"] == "public" else "🔒 Private"
    text = card("ADMIN PANEL", [
        ("Access Mode", f"<code>{mode}</code>"),
        ("Default Limit", f"<code>{DB['settings']['max_bots']} bots/member</code>"),
        ("Owner", f"<code>{esc(OWNER_NAME)}</code>"),
    ])
    rows = [
        [B("📊 Stats", "adm:stats", "primary"), B("👥 Users", "adm:users:0", "primary")],
        [B("➕ Add User", "adm:add", "success"), B("➖ Remove User", "adm:remove", "danger")],
        [B("🚫 Ban", "adm:ban", "danger"), B("✅ Unban", "adm:unban", "success")],
        [B("📢 Broadcast", "adm:bc", "primary"), B("🔐 Access Mode", "adm:mode", "primary")],
        [B("📁 File List", "adm:files:0", "success"), B(f"⏳ Pending ({len(DB['pending'])})", "adm:pend:0", "danger")],
        [B("🤖 All Bots", "adm:bots", "success"), B("🎯 User Limit", "adm:ulim", "primary")],
        [B("⚙️ Default Limit", "adm:max")],
    ]
    rows.append([B("🔙 MAIN MENU", "ui:home")])
    return "admin", text, Markup(rows)


def scr_stats():
    users = list(DB["users"].values())
    bots = len(DB["bots"])
    run = sum(1 for k in DB["bots"] if is_running(k))
    mode = "Public" if DB["settings"]["mode"] == "public" else "Private"
    text = card("STATS", [
        ("Total Users", f"<code>{len(users)}</code>"),
        ("Allowed", f"<code>{sum(1 for u in users if u['allowed'])}</code>"),
        ("Banned", f"<code>{sum(1 for u in users if u['banned'])}</code>"),
        ("Total Bots", f"<code>{bots}</code>"),
        ("Running", f"<code>{run}</code>"),
        ("Stopped", f"<code>{bots - run}</code>"),
        ("Mode", f"<code>{mode}</code>"),
    ])
    return "stats", text, Markup([[B("🔃 Refresh", "adm:stats", "primary"), B("🔙 Back", "adm:home")]])


PER_PAGE = 6


def scr_users(page=0):
    items = list(DB["users"].items())
    pages = max(1, (len(items) + PER_PAGE - 1) // PER_PAGE)
    page = max(0, min(page, pages - 1))
    lines = []
    for uid, u in items[page * PER_PAGE:(page + 1) * PER_PAGE]:
        icon = "👑" if is_admin(int(uid)) else ("🚫" if u["banned"] else ("✅" if u["allowed"] else "👤"))
        un = f" @{esc(u['username'])}" if u["username"] else ""
        n = sum(1 for b in DB["bots"].values() if str(b["owner"]) == uid)
        lines.append(f"{icon} <b>{esc(u['name'])[:24]}</b>{un}\n    <code>{uid}</code> · 🤖 {n}/{limit_text(int(uid))}")
    note = "\n".join(lines) if lines else "No users"
    text = card(f"USERS ({len(items)})", note=f"👑 admin  ✅ allowed  🚫 banned  👤 normal\n\n{note}")
    nav = [B("◀️", f"adm:users:{page - 1}") if page > 0 else B("·", "adm:noop"),
           B(f"{page + 1}/{pages}", "adm:noop"),
           B("▶️", f"adm:users:{page + 1}") if page < pages - 1 else B("·", "adm:noop")]
    return "users", text, Markup([nav, [B("🔙 Back", "adm:home")]])


def scr_mode():
    cur = DB["settings"]["mode"]
    text = card("ACCESS MODE", note=(
        "🌍 <b>Public</b>: everyone except banned users can host\n"
        "🔒 <b>Private</b>: only added users and admins can host\n\n"
        f"Current: <b>{'🌍 Public' if cur == 'public' else '🔒 Private'}</b>"))
    kb = Markup([[B(("✔ " if cur == "public" else "") + "🌍 Public", "adm:mode:public", "success" if cur == "public" else None),
                  B(("✔ " if cur == "private" else "") + "🔒 Private", "adm:mode:private", "danger" if cur == "private" else None)],
                 [B("🔙 Back", "adm:home")]])
    return "mode", text, kb


PROMPTS = {
    "add": ("ADD USER", "Send the <b>user ID</b> you want to allow.\n(In Private mode only these users can host)"),
    "remove": ("REMOVE USER", "Send the <b>user ID</b> whose access you want to remove."),
    "ban": ("BAN USER", "Send the <b>user ID</b> you want to ban.\n(All their bots will stop)"),
    "unban": ("UNBAN USER", "Send the <b>user ID</b> you want to unban."),
    "bc": ("BROADCAST", "Type the message you want to send to all users."),
    "max": ("DEFAULT LIMIT", "Send the default bot limit for members (1-50).\n(Custom limits will not change)"),
    "ulim": ("USER LIMIT", "Send the <b>user ID</b> and <b>new limit</b> together:\n<code>123456789 5</code>\n\nTo reset to default:\n<code>123456789 default</code>"),
}


def scr_prompt(act):
    title, body = PROMPTS[act]
    text = card(title, note=f"✍️ {body}\n\n❌ Send /cancel to cancel")
    return ("broadcast" if act == "bc" else "admin"), text, Markup([[B("🔙 Back", "adm:home")]])


def scr_result(title, msg):
    return "admin", card(title, note=msg), Markup([[B("🔧 Admin Panel", "adm:home", "primary")]])


# =====================================================
#               গেট: ইউজার ট্র্যাক + ব্যান চেক
# =====================================================
async def gate(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u:
        return
    rec = get_user(u.id)
    changed = rec["name"] != u.full_name or rec["username"] != (u.username or "")
    rec["name"], rec["username"] = u.full_name, u.username or ""
    if changed:
        save_db(DB)
    if rec["banned"] and not is_admin(u.id):
        if update.callback_query:
            await update.callback_query.answer("🚫 You are banned", show_alert=True)
        elif update.effective_message:
            await update.effective_message.reply_text("🚫 You are banned.")
        raise ApplicationHandlerStop


# =====================================================
#                       কমান্ড
# =====================================================
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    m = await update.message.reply_text("⏳", reply_markup=reply_kb(uid))
    for pct, label in [(20, "⚙️ LOADING MODULES..."), (55, "🌐 CONNECTING SERVER..."),
                       (85, "🎨 PREPARING MENU..."), (100, "✅ READY")]:
        await safe_edit(m, progress(BRAND, pct, label))
        await asyncio.sleep(0.35)
    try:
        await m.delete()
    except TelegramError:
        pass
    await render(update, ctx, lambda: scr_home(uid), new=True)


async def cmd_mybots(update, ctx):
    uid = update.effective_user.id
    await render(update, ctx, lambda: scr_bots(uid), new=True)


async def cmd_help(update, ctx):
    await render(update, ctx, scr_help, new=True)


async def cmd_owner(update, ctx):
    await render(update, ctx, scr_owner, new=True)


async def cmd_admin(update, ctx):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admins only.")
        return
    ctx.user_data.pop("await", None)
    await render(update, ctx, scr_admin_home, new=True)


async def cmd_cancel(update, ctx):
    ctx.user_data.pop("await", None)
    await update.message.reply_text("❌ Cancelled.")


# =====================================================
#                   জিপ আপলোড + অ্যানিমেশন
# =====================================================
async def on_document(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    doc = msg.document
    uid = update.effective_user.id

    if not can_host(uid):
        await msg.reply_text(card("ACCESS DENIED", note=(
            f"🔒 Hosting is in private mode.\nMessage {esc(OWNER_USERNAME)} for access.")),
            parse_mode="HTML")
        return
    if not doc.file_name.lower().endswith(".zip"):
        await msg.reply_text(card("INVALID FILE", note="❌ Send a <b>.zip</b> file only."), parse_mode="HTML")
        return
    if doc.file_size > MAX_ZIP_MB * 1024 * 1024:
        await msg.reply_text(card("FILE TOO BIG", note=f"❌ The file cannot be larger than {MAX_ZIP_MB}MB."), parse_mode="HTML")
        return

    name = sanitize(Path(doc.file_name).stem)
    key = f"{uid}_{name[:28]}"
    limit = limit_of(uid)
    count = slot_count(uid)
    if limit is not None and key not in DB["bots"] and key not in DB["pending"] and count >= limit:
        await msg.reply_text(card("LIMIT REACHED", note=(
            f"❌ You can keep at most <b>{limit}</b> bots.\n"
            f"Contact {esc(OWNER_USERNAME)} if you need more.")), parse_mode="HTML")
        return
    if key in DEPLOYING:
        await msg.reply_text(card("PLEASE WAIT", note="⏳ This bot is still being processed. Please wait."), parse_mode="HTML")
        return

    if is_admin(uid):   # অ্যাডমিনের নিজের ফাইল সরাসরি চালু হবে
        zpath = PEND / f"{key}.admin.zip"
        f = await doc.get_file()
        await f.download_to_drive(zpath)
        await deploy(ctx, uid, key, name, zpath)
    else:
        await submit(update, ctx, key, name)


async def submit(update, ctx, key, name):
    """ইউজারের ফাইল জমা রেখে অ্যাডমিনের কাছে পাঠায়। অনুমোদনের আগে কিছুই চলে না।"""
    DEPLOYING.add(key)
    try:
        await _submit(update, ctx, key, name)
    finally:
        DEPLOYING.discard(key)


async def _submit(update, ctx, key, name):
    msg, doc, uid = update.message, update.message.document, update.effective_user.id
    st = await msg.reply_text(progress("UPLOADING", 30, "⬇️ Saving file..."), parse_mode="HTML")
    zpath = PEND / f"{key}.zip"
    tmp = PEND / f".{key}.check"
    try:
        f = await doc.get_file()
        await f.download_to_drive(zpath)
        await asyncio.to_thread(shutil.rmtree, tmp, True)
        tmp.mkdir(parents=True)
        await asyncio.to_thread(safe_extract, zpath, tmp)
        main = find_main(tmp)
        if not main:
            raise ValueError("main.py / bot.py / app.py not found.")
        count = sum(1 for x in tmp.rglob("*") if x.is_file())
    except Exception as e:
        log.warning("submit failed: %s", e)
        zpath.unlink(missing_ok=True)
        DB["pending"].pop(key, None)
        save_db(DB)
        await safe_edit(st, card("UPLOAD FAILED", note=f"❌ <pre>{esc(e)}</pre>"))
        return
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp, True)

    rid = f"{time.time_ns():x}"
    DB["pending"][key] = {"owner": uid, "name": name, "main": main, "rid": rid,
                          "time": time.time(), "file_id": doc.file_id}
    rec = get_user(uid)
    rec["uploads"] = rec.get("uploads", 0) + 1
    save_db(DB)

    info = card("NEW HOST REQUEST", [
        ("👤 User", who(uid)),
        ("🆔 ID", f"<code>{uid}</code>"),
        ("🤖 Bot", f"<code>{esc(name)}</code>"),
        ("🚀 Main File", f"<code>{esc(main)}</code>"),
        ("📁 Files", f"<b>{count}</b> · {human_size(doc.file_size)}"),
    ], note="⚠️ Check the code before you decide.")
    kb = Markup([[B("✅ Approve", f"ap:ok:{rid}", "success"), B("❌ Reject", f"ap:no:{rid}", "danger")]])
    delivered = 0
    for admin in ADMINS:
        try:
            await ctx.bot.send_document(admin, doc.file_id, caption=info, parse_mode="HTML", reply_markup=kb)
            delivered += 1
        except TelegramError as e:
            log.warning("admin %s কে পাঠানো যায়নি: %s", admin, e)
    note = ("🕒 Once an admin approves, your bot will start and you will get a message." if delivered else
            f"⚠️ Could not reach the admin. Please message {esc(OWNER_USERNAME)}.")
    await safe_edit(st, card("PENDING APPROVAL", [("Bot Name", f"<code>{esc(name)}</code>"),
                                                  ("Files", f"<code>{count}</code>")], note))


async def deploy(ctx, uid, key, name, src: Path):
    """অনুমোদিত জিপ থেকে ইনস্টল করে বট চালু করে; সব আপডেট বটের মালিকের কাছে যায়।"""
    async def show_control():
        banner, text, kb = scr_control(key, uid)
        if _banner_ok(banner) and len(re.sub(r"<[^>]+>", "", text)) <= 1000:
            m = await ctx.bot.send_photo(uid, _media(banner), caption=text, parse_mode="HTML", reply_markup=kb)
            _remember(banner, m)
        else:
            await ctx.bot.send_message(uid, text, parse_mode="HTML", reply_markup=kb)

    DEPLOYING.add(key)
    DEPLOY_CANCEL.discard(key)
    st = None
    d = BASE / key
    cancelled = lambda: key in DEPLOY_CANCEL  # noqa: E731
    try:
        try:
            st = await ctx.bot.send_message(uid, progress("DEPLOYING", 5, "📦 PREPARING FILES..."), parse_mode="HTML")
        except TelegramError as e:
            log.warning("user %s কে মেসেজ যায়নি: %s", uid, e)
        await astop(key)
        if d.exists():
            await asyncio.to_thread(shutil.rmtree, d, True)
        d.mkdir(parents=True)
        zpath = FILES / f"{key}.zip"
        src.replace(zpath)

        await safe_edit(st, progress("DEPLOYING", 25, "📂 EXTRACTING FILES..."))
        await asyncio.to_thread(safe_extract, zpath, d)

        await safe_edit(st, progress("DEPLOYING", 40, "🔍 SCANNING PROJECT..."))
        main = find_main(d)
        if not main:
            names = ", ".join(sorted(p.name for p in d.iterdir())[:10])
            raise ValueError(f"main.py / bot.py / app.py not found.\nFiles in the zip: {names}")
        await asyncio.sleep(0.3)

        # ---- লাইব্রেরি ইনস্টল: আলাদা থ্রেডে, বট আটকায় না; প্রতি ৩ সেকেন্ডে লাইভ আপডেট + Cancel বাটন ----
        req = d / "requirements.txt"
        skipped = []
        if req.exists():
            line = {"t": "Starting..."}
            task = asyncio.create_task(asyncio.to_thread(
                install_requirements, req, d / ".libs", lambda t: line.update(t=t), cancelled))
            t0 = time.time()
            cancel_kb = Markup([[B("✖ Cancel", f"dp:cancel:{key}", "danger")]])
            while True:
                done, _ = await asyncio.wait({task}, timeout=3)
                if done:
                    break
                el = int(time.time() - t0)
                await safe_edit(st, progress(
                    "DEPLOYING", min(80, 55 + el // 6),
                    f"📥 INSTALLING LIBRARIES... <b>{el}s</b>\n<code>{esc(line['t'])}</code>"), cancel_kb)
            skipped, _err = task.result()   # বাতিল হলে InstallCancelled ওঠে
            if not skipped and (d / ".libs").is_dir():
                try:
                    (d / ".libs" / ".req_sha").write_text(hashlib.sha256(req.read_bytes()).hexdigest())
                except OSError:
                    pass
        if cancelled():
            raise InstallCancelled()

        await safe_edit(st, progress("DEPLOYING", 85, "🚀 STARTING BOT..."))
        DB["bots"][key] = {"owner": uid, "name": name, "main": main, "running": False,
                           "created": time.strftime("%Y-%m-%d %H:%M"), "started": time.time()}
        save_db(DB)
        start_proc(key)
        await asyncio.sleep(3)  # ক্র্যাশ করেছে কিনা চেক

        if is_running(key):
            warn = f"\n⚠️ Not installed: {esc(', '.join(skipped))}" if skipped else ""
            await safe_edit(st, progress("DEPLOYING", 100, "✅ BOT ONLINE" + warn))
            await show_control()
        else:
            logs = (d / "bot.log").read_text(errors="ignore")[-700:]
            warn = f"\n📥 Not installed: {esc(', '.join(skipped))}" if skipped else ""
            await safe_edit(st, card("BOT CRASHED", note=f"⚠️ The bot stopped right after starting.{warn}\n\n<pre>{esc(logs)}</pre>"))
            await show_control()
    except InstallCancelled:
        await asyncio.to_thread(shutil.rmtree, d, True)
        DB["bots"].pop(key, None)
        save_db(DB)
        (FILES / f"{key}.zip").unlink(missing_ok=True)
        await safe_edit(st, card("DEPLOY CANCELLED", note="❌ Deployment cancelled."))
    except Exception as e:
        log.exception("deploy failed")
        await asyncio.to_thread(shutil.rmtree, d, True)
        DB["bots"].pop(key, None)
        save_db(DB)
        (FILES / f"{key}.zip").unlink(missing_ok=True)
        await safe_edit(st, card("DEPLOY FAILED", note=f"❌ <pre>{esc(e)}</pre>"))
    finally:
        src.unlink(missing_ok=True)
        DEPLOYING.discard(key)
        DEPLOY_CANCEL.discard(key)


# =====================================================
#                  সব বাটনের রাউটার
# =====================================================
def logs_screen(key):
    info = DB["bots"].get(key, {"name": "?"})
    lf = BASE / key / "bot.log"
    t = lf.read_text(errors="ignore")[-2500:] if lf.exists() else ""
    text = (f"<blockquote>⚡ <b>LIVE LOGS</b> — {esc(info['name'])}\n━━━━━━━━━━━━━━━━━━</blockquote>\n"
            f"<pre>{esc(t) if t.strip() else 'No logs yet'}</pre>")
    kb = Markup([[B("🔃 Refresh", f"b:logsr:{key}", "primary"), B("✖ Close", "b:close:x", "danger")]])
    return text, kb


def make_zip(key) -> Path:
    """আসল জিপ থাকলে সেটাই; পুরোনো বটের ক্ষেত্রে ফোল্ডার থেকে বানায়।"""
    orig = FILES / f"{key}.zip"
    if orig.exists():
        return orig
    out = DATA / f".export_{key}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n in file_names(key):
            z.write(BASE / key / n, n)
    return out


async def send_bot_file(ctx, chat_id, key):
    info = DB["bots"].get(key)
    if not info:
        return
    try:
        path = await asyncio.to_thread(make_zip, key)
        with open(path, "rb") as fh:
            await ctx.bot.send_document(
                chat_id, fh, filename=f"{info['name']}.zip", parse_mode="HTML",
                caption=f"📦 <b>{esc(info['name'])}</b>\n👤 {who(info['owner'])}\n🆔 <code>{info['owner']}</code>")
        if path.name.startswith(".export_"):
            path.unlink(missing_ok=True)
    except Exception as e:
        log.warning("file send failed: %s", e)
        await ctx.bot.send_message(chat_id, f"❌ Could not send {info['name']}.")


async def notify(ctx, uid, title, note):
    try:
        await ctx.bot.send_message(uid, card(title, note=note), parse_mode="HTML")
    except TelegramError as e:
        log.warning("notify %s failed: %s", uid, e)


async def admin_off(ctx, key):
    info = DB["bots"][key]
    info["locked"] = True
    await astop(key)
    await notify(ctx, info["owner"], "BOT OFF BY ADMIN",
                 f"🔒 The admin stopped your bot <b>{esc(info['name'])}</b>.\nContact: {esc(OWNER_USERNAME)}")


async def admin_on(ctx, key):
    info = DB["bots"][key]
    info.pop("locked", None)
    RESTARTS.pop(key, None)
    if not is_running(key):
        start_proc(key)
    save_db(DB)
    await notify(ctx, info["owner"], "BOT ON", f"✅ The admin started your bot <b>{esc(info['name'])}</b>.")


async def on_approval(update, ctx):
    q = update.callback_query
    if not is_admin(q.from_user.id):
        await q.answer("⛔ No permission", show_alert=True)
        return
    _, act, rid = q.data.split(":")
    key, p = next(((k, v) for k, v in DB["pending"].items() if v["rid"] == rid), (None, None))
    if p is None:
        await q.answer("This request is gone (already handled or a newer file arrived)", show_alert=True)
        return
    if act == "get":
        await q.answer()
        await ctx.bot.send_document(q.from_user.id, p["file_id"], caption=f"📦 {p['name']} · {p['owner']}")
        return
    uid, name = p["owner"], p["name"]
    if act == "ok":
        if get_user(uid)["banned"]:
            await q.answer("This user is banned", show_alert=True)
            return
        if key in DEPLOYING:
            await q.answer("⏳ A deployment is running, try again shortly", show_alert=True)
            return
    DB["pending"].pop(key)   # await এর আগেই সরানো, যাতে দুইবার না চলে
    save_db(DB)
    src = PEND / f"{key}.zip"
    done = "✅ Approved" if act == "ok" else "❌ Rejected"
    if act == "ok":
        # নতুন আপলোড এলে যেন এই ফাইল বদলে না যায়
        DEPLOYING.add(key)
        approved = PEND / f"{key}.{rid}.zip"
        src.replace(approved)
    await q.answer(done)
    try:
        if q.message.document:
            await q.edit_message_caption(
                caption=f"{done}\n👤 {who(uid)}\n🆔 <code>{uid}</code>\n🤖 <code>{esc(name)}</code>", parse_mode="HTML")
        else:
            await render(update, ctx, scr_pending)
    except TelegramError:
        pass
    if act == "ok":
        await notify(ctx, uid, "APPROVED", f"🎉 Your bot <b>{esc(name)}</b> is approved. Starting now...")
        await deploy(ctx, uid, key, name, approved)
        ok = is_running(key)
        await ctx.bot.send_message(q.from_user.id, f"{'🟢 Started' if ok else '⚠️ Failed to start'}: {name} ({uid})")
    else:
        src.unlink(missing_ok=True)
        await notify(ctx, uid, "REQUEST REJECTED",
                     f"❌ Your bot <b>{esc(name)}</b> was not approved.\nContact: {esc(OWNER_USERNAME)}")


async def on_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = q.from_user.id
    parts = q.data.split(":")
    ns = parts[0]

    if ns == "ap":
        await on_approval(update, ctx)
        return

    # ---------- সাধারণ মেনু ----------
    if ns == "ui":
        await q.answer()
        act = parts[1]
        maker = {"home": lambda: scr_home(uid), "bots": lambda: scr_bots(uid), "upload": scr_upload,
                 "profile": lambda: scr_profile(uid), "help": scr_help, "owner": scr_owner}.get(act)
        if maker:
            await render(update, ctx, maker)
        return

    # ---------- ডিপ্লয় বাতিল ----------
    if ns == "dp":
        key = ":".join(parts[2:])
        if key in DEPLOYING and (key.startswith(f"{uid}_") or is_admin(uid)):
            DEPLOY_CANCEL.add(key)
            await q.answer("✖ Cancelling...")
        else:
            await q.answer("No deployment is running", show_alert=True)
        return

    # ---------- বট কন্ট্রোল ----------
    if ns == "b":
        act = parts[1]
        key = ":".join(parts[2:])
        if act == "close":
            await q.answer()
            try:
                await q.message.delete()
            except TelegramError:
                pass
            return
        if not can_manage(uid, key):
            await q.answer("Bot not found or no permission", show_alert=True)
            return

        info = DB["bots"][key]
        if act in ("start", "restart", "stop") and info.get("locked") and not is_admin(uid):
            await q.answer("🔒 The admin has stopped this bot", show_alert=True)
            return
        if act in ("start", "restart") and is_admin(uid):
            info.pop("locked", None)
            save_db(DB)
        if act == "stop" and is_admin(uid) and info["owner"] != uid:
            await admin_off(ctx, key)
            await q.answer("⏹ Stopped")
            await render(update, ctx, lambda: scr_control(key, uid))
            return

        if act == "open":
            await q.answer()
        elif act == "start":
            if not is_running(key):
                start_proc(key)
            await q.answer("▶️ Started")
            await asyncio.sleep(1)
        elif act == "stop":
            await astop(key)
            await q.answer("⏹ Stopped")
        elif act == "restart":
            await astop(key)
            start_proc(key)
            await q.answer("🔄 Restarted")
            await asyncio.sleep(1)
        elif act == "logs":
            await q.answer()
            text, kb = logs_screen(key)
            await ctx.bot.send_message(q.message.chat_id, text, parse_mode="HTML", reply_markup=kb)
            return
        elif act == "logsr":
            await q.answer("🔃")
            text, kb = logs_screen(key)
            await safe_edit(q.message, text, kb)
            return
        elif act == "del":
            await q.answer()
            await render(update, ctx, lambda: scr_confirm(key))
            return
        elif act == "delok":
            await astop(key)
            await asyncio.to_thread(shutil.rmtree, BASE / key, True)
            DB["bots"].pop(key, None)
            pend = DB["pending"].pop(key, None)
            save_db(DB)
            (FILES / f"{key}.zip").unlink(missing_ok=True)
            if pend:
                (PEND / f"{key}.zip").unlink(missing_ok=True)
            if info["owner"] != uid:
                await notify(ctx, info["owner"], "BOT DELETED", f"🗑 The admin deleted your bot <b>{esc(info['name'])}</b>.")
            await q.answer("🗑 Deleted")
            await render(update, ctx, lambda: scr_bots(uid))
            return
        await render(update, ctx, lambda: scr_control(key, uid))
        return

    # ---------- অ্যাডমিন ----------
    if ns == "adm":
        if not is_admin(uid):
            await q.answer("⛔ No permission", show_alert=True)
            return
        act = parts[1]
        if act in ("on", "off", "get"):
            key = ":".join(parts[2:])
            if key not in DB["bots"] or key in DEPLOYING:
                await q.answer("Bot not found or deploying", show_alert=True)
                return
            await q.answer()
            if act == "get":
                await send_bot_file(ctx, q.message.chat_id, key)
                return
            await (admin_on if act == "on" else admin_off)(ctx, key)
            await render(update, ctx, lambda: scr_user_files(DB["bots"][key]["owner"]))
            return
        await q.answer()
        if act in ("files", "pend"):
            page = int(parts[2])
            await render(update, ctx, lambda: (scr_files if act == "files" else scr_pending)(page))
            return
        if act == "uf":
            await render(update, ctx, lambda: scr_user_files(int(parts[2]), int(parts[3])))
            return
        if act in ("getall", "offall"):
            owner = int(parts[2])
            for k in [k for k, v in DB["bots"].items() if v["owner"] == owner]:
                if act == "getall":
                    await send_bot_file(ctx, q.message.chat_id, k)
                elif is_running(k) or DB["bots"][k].get("running"):
                    await admin_off(ctx, k)
            if act == "offall":
                await render(update, ctx, lambda: scr_user_files(owner))
            return
        if act == "noop":
            return
        if act == "home":
            ctx.user_data.pop("await", None)
            await render(update, ctx, scr_admin_home)
        elif act == "stats":
            await render(update, ctx, scr_stats)
        elif act == "users":
            page = int(parts[2]) if len(parts) > 2 and parts[2].lstrip("-").isdigit() else 0
            await render(update, ctx, lambda: scr_users(page))
        elif act == "mode":
            if len(parts) == 3 and parts[2] in ("public", "private"):
                DB["settings"]["mode"] = parts[2]
                save_db(DB)
            await render(update, ctx, scr_mode)
        elif act == "bots":
            await render(update, ctx, lambda: scr_bots(uid, all_=True))
        elif act in PROMPTS:
            ctx.user_data["await"] = act
            await render(update, ctx, lambda: scr_prompt(act))
        return


# =====================================================
#          টেক্সট: নিচের মেনু + অ্যাডমিন ইনপুট
# =====================================================
async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    txt = update.message.text.strip()

    if txt in MENU_LABELS:
        ctx.user_data.pop("await", None)
        if txt == KB_ADMIN and not is_admin(uid):
            return
        maker = {KB_BOTS: lambda: scr_bots(uid), KB_UP: scr_upload, KB_PROF: lambda: scr_profile(uid),
                 KB_HELP: scr_help, KB_OWNER: scr_owner, KB_ADMIN: scr_admin_home}[txt]
        await render(update, ctx, maker, new=True)
        return

    act = ctx.user_data.get("await")
    if not is_admin(uid) or not act:
        return

    if act == "bc":
        ctx.user_data.pop("await")
        targets = [int(k) for k, v in DB["users"].items() if not v["banned"]]
        st = await update.message.reply_text(progress("BROADCAST", 0, f"📢 Sending to {len(targets)} users..."), parse_mode="HTML")
        sent = failed = 0
        for i, t in enumerate(targets, 1):
            try:
                await ctx.bot.send_message(t, card("ANNOUNCEMENT", note=esc(txt)), parse_mode="HTML")
                sent += 1
            except Exception:
                failed += 1
            if i % 10 == 0 or i == len(targets):
                await safe_edit(st, progress("BROADCAST", int(i * 100 / len(targets)), f"📤 {i}/{len(targets)}"))
            await asyncio.sleep(0.05)
        await render(update, ctx, lambda: scr_result("BROADCAST DONE", f"✅ Sent: <b>{sent}</b>\n❌ Failed: <b>{failed}</b>"), new=True)
        return

    if act == "max":
        if not txt.isdigit() or not (1 <= int(txt) <= 50):
            await update.message.reply_text("❌ Send a number from 1 to 50.")
            return
        ctx.user_data.pop("await")
        DB["settings"]["max_bots"] = int(txt)
        save_db(DB)
        await render(update, ctx, lambda: scr_result("DEFAULT LIMIT", f"✅ Members can now keep up to <b>{txt}</b> bots by default."), new=True)
        return

    if act == "ulim":
        p = txt.split()
        valid = (len(p) == 2 and p[0].isdigit()
                 and (p[1].lower() == "default" or (p[1].isdigit() and 0 <= int(p[1]) <= 50)))
        if not valid:
            await update.message.reply_text(
                "❌ Wrong format.\nExample: <code>123456789 5</code>\nReset: <code>123456789 default</code>\n(Cancel: /cancel)",
                parse_mode="HTML")
            return
        ctx.user_data.pop("await")
        t = int(p[0])
        if is_admin(t):
            await render(update, ctx, lambda: scr_result("USER LIMIT", f"👑 <code>{t}</code> is an admin and has no limit (∞)."), new=True)
            return
        rec = get_user(t)
        if p[1].lower() == "default":
            rec.pop("limit", None)
        else:
            rec["limit"] = int(p[1])
        save_db(DB)
        new_lim = limit_of(t)
        used = len(user_bots(t))
        extra = (f"\n⚠️ They have {used} bots now. Running bots stay on, but they cannot add more until below the limit."
                 if used > new_lim else "")
        try:
            await ctx.bot.send_message(t, card("BOT LIMIT UPDATED", note=f"🎯 Your bot limit is now <b>{new_lim}</b>."), parse_mode="HTML")
        except Exception:
            pass
        await render(update, ctx, lambda: scr_result("USER LIMIT", f"✅ <code>{t}</code> can now keep <b>{new_lim}</b> bots.{extra}"), new=True)
        return

    if not txt.lstrip("-").isdigit():
        await update.message.reply_text("❌ Send a numeric user ID only. (Cancel: /cancel)")
        return
    ctx.user_data.pop("await")
    t = int(txt)
    rec = get_user(t)
    if act == "add":
        rec["allowed"] = True
        title, msg = "USER ADDED", f"✅ <code>{t}</code> can now host bots."
    elif act == "remove":
        rec["allowed"] = False
        title, msg = "USER REMOVED", f"➖ Access removed for <code>{t}</code>."
    elif act == "ban":
        if is_admin(t):
            await update.message.reply_text("❌ An admin cannot be banned.")
            return
        rec["banned"] = True
        for k, b in list(DB["bots"].items()):
            if b["owner"] == t:
                await astop(k)
        title, msg = "USER BANNED", f"🚫 <code>{t}</code> is banned and all their bots are stopped."
    else:
        rec["banned"] = False
        title, msg = "USER UNBANNED", f"✅ <code>{t}</code> is unbanned."
    save_db(DB)
    await render(update, ctx, lambda: scr_result(title, msg), new=True)


# =====================================================
#              ওয়াচডগ + স্টার্টআপ
# =====================================================
async def watchdog(app: Application):
    while True:
        await asyncio.sleep(20)
        for key, info in list(DB["bots"].items()):
            if not info.get("running") or is_running(key):
                continue
            now = time.time()
            hist = [t for t in RESTARTS.get(key, []) if now - t < 600]
            if len(hist) >= 5:
                info["running"] = False
                save_db(DB)
                try:
                    await app.bot.send_message(
                        info["owner"],
                        card("BOT STOPPED", note=f"⚠️ <b>{esc(info['name'])}</b> keeps crashing, so it was stopped.\nCheck Logs in /mybots."),
                        parse_mode="HTML")
                except Exception:
                    pass
                continue
            hist.append(now)
            RESTARTS[key] = hist
            try:
                start_proc(key)
                log.info("watchdog restarted %s", key)
            except Exception:
                log.exception("watchdog failed %s", key)


async def post_init(app: Application):
    kill_orphans()
    asyncio.create_task(watchdog(app))
    for key, info in DB["bots"].items():
        if info.get("running") and (BASE / key).exists():
            try:
                start_proc(key)
                log.info("restored %s", key)
            except Exception:
                log.exception("restore failed %s", key)
    try:
        text = "✅ Host bot online"
        await app.bot.send_message(OWNER_ID, text)
    except Exception:
        log.exception("startup message failed")


async def on_error(update, ctx):
    if isinstance(ctx.error, Conflict):
        log.error("CONFLICT: the host bot token is running somewhere else too")
        if time.time() - _LAST_CONFLICT_MSG[0] > 1800:      # মালিককে সর্বোচ্চ ৩০ মিনিটে একবার জানায়
            _LAST_CONFLICT_MSG[0] = time.time()
            try:
                await ctx.bot.send_message(
                    OWNER_ID, "⚠️ Conflict: this bot token is running somewhere else too, "
                              "so this copy cannot receive messages. Stop the other copy or use a different token.")
            except Exception:
                pass
        return
    log.error("Update error", exc_info=ctx.error)


def acquire_lock():
    """একই সাথে হোস্ট বটের দুই কপি চলতে দেয় না।"""
    f = open(DATA / "host.lock", "w")
    try:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except ImportError:
        pass
    except OSError:
        sys.exit("Host bot is already running")
    return f


def main():
    if not BOT_TOKEN:
        sys.exit("Set BOT_TOKEN (in config.env)")
    lock = acquire_lock()  # noqa: F841  (প্রসেস চলা পর্যন্ত ধরে রাখতে হবে)
    handler = RotatingFileHandler(DATA / "host.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(handler)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # লগে টোকেন যেন না যায়
    log.info("host bot starting (pid %s)", os.getpid())

    app = Application.builder().token(BOT_TOKEN).concurrent_updates(True).post_init(post_init).build()

    app.add_handler(TypeHandler(Update, gate), group=-1)
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("mybots", cmd_mybots))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("owner", cmd_owner))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(MessageHandler(filters.Document.ALL, on_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_error_handler(on_error)
    # বুটের সময় নেটওয়ার্ক দেরিতে এলেও বন্ধ না হয়ে চেষ্টা চালিয়ে যাবে
    app.run_polling(bootstrap_retries=-1)


if __name__ == "__main__":
    main()
