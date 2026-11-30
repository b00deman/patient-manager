# -*- coding: utf-8 -*-
"""
مستشفى الشيخ برير الشيخ الصديق - نظام تسجيل بيانات المرضى   |   BADAWI PROJECT
Alsheikh Berair Hospital - Patient Records System |   BADAWI PROJECT

النسخة المحمولة الكاملة: المشروع كله في ملف واحد (BADAWI PROJECT.py)
Portable all-in-one edition: the whole project lives in this single file.

Features:
  - Encrypted local storage (patients.json / users.json) -> not editable from outside
  - Automatic daily backups (keep 30) + manual backups + restore
  - Arabic / English interface
  - Dark / Light theme
  - Last used language, theme and last edit are persisted
  - Login + role based permissions (view / add / edit / delete / print)
  - Encryption key kept in secret.key (never committed); first run creates it

التشغيل / Usage:
  python "BADAWI PROJECT.py"                       # تشغيل عادي
  python "BADAWI PROJECT.py" --port 18000          # منفذ مختلف
  python "BADAWI PROJECT.py" --datadir "D:/PM"     # مجلد بيانات مخصص
  python "BADAWI PROJECT.py" --no-browser          # بدون فتح المتصفح

أول تشغيل: كلمة مرور مؤقتة للمستخدم badawi تظهر في النافذة وفي BADAWI PROJECT.log
First run: a one-time password for user badawi is shown in the console and the log.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import socket
import sys

# ------------------------------------------------------------------
#  تجهيز الـ console لعرض العربية بشكل صحيح على كل الأجهزة
#  (ويندوز يستخدم cp1252 افتراضياً ويسبّب UnicodeEncodeError)
# ------------------------------------------------------------------

def _setup_console():
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:
            pass
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


_setup_console()


import threading
import webbrowser
import re
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote

PORT_DEFAULT = 17760
APP_TAG = "badawi-hospital"


def _parse_args():
    """يقرأ خيارات التشغيل من سطر الأوامر"""
    opts = {"port": PORT_DEFAULT, "datadir": None, "no_browser": False, "windowed": False}
    argv = sys.argv[1:]
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--port", "-p") and i + 1 < len(argv):
            try:
                opts["port"] = int(argv[i + 1])
            except ValueError:
                pass
            i += 2
            continue
        if a.startswith("--port="):
            try:
                opts["port"] = int(a.split("=", 1)[1])
            except ValueError:
                pass
            i += 1
            continue
        if a in ("--datadir", "--data-dir") and i + 1 < len(argv):
            opts["datadir"] = argv[i + 1]
            i += 2
            continue
        if a.startswith("--datadir=") or a.startswith("--data-dir="):
            opts["datadir"] = a.split("=", 1)[1]
            i += 1
            continue
        if a in ("--no-browser", "--nobrowser"):
            opts["no_browser"] = True
            i += 1
            continue
        if a in ("--windowed", "--hide-console"):
            opts["windowed"] = True
            i += 1
            continue
        i += 1
    return opts


_OPTS = _parse_args()
PORT = _OPTS["port"]
ACTIVE_PORT = PORT


def _resolve_app_dir():
    """
    يختار مجلد البيانات:
      1) مجلد السكربت/الملف التنفيذي نفسه (كي تسير البيانات مع الملف)
      2) أو مجلد APPDATA لو كان المجلد غير قابل للكتابة (مثل Program Files)
    """
    if _OPTS.get("datadir"):
        d = os.path.abspath(os.path.expanduser(_OPTS["datadir"]))
        try:
            os.makedirs(d, exist_ok=True)
            return d
        except Exception:
            pass

    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(os.path.dirname(os.path.abspath(sys.executable)))
    else:
        candidates.append(os.path.dirname(os.path.abspath(__file__)))

    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    candidates.append(os.path.join(base, "BadawiPatientManager"))
    candidates.append(os.path.join(os.path.expanduser("~"), "BadawiPatientManager"))

    for c in candidates:
        try:
            os.makedirs(c, exist_ok=True)
            probe = os.path.join(c, ".write_test")
            with open(probe, "w", encoding="utf-8") as f:
                f.write("ok")
            os.remove(probe)
            return c
        except Exception:
            continue
    return os.path.expanduser("~")


APP_DIR = _resolve_app_dir()

DATA_FILE = os.path.join(APP_DIR, "patients.json")
USERS_FILE = os.path.join(APP_DIR, "users.json")
SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")
BACKUP_DIR = os.path.join(APP_DIR, "backups")

SESSIONS = {}

DEFAULT_ADMIN_USER = "badawi"

PERMS = ["view", "add", "edit", "delete", "print", "lab"]

DATA_STATUS = {"warning": ""}

# ------------------------------------------------------------------
#  بيانات Seed مدمجة داخل الملف (تعمل على جهاز جديد من أول تشغيل)
# ------------------------------------------------------------------

_SEED_FILES = {}   # no embedded data: a new install starts empty


def seed_data_files():
    """ينشئ ملفات البيانات من النسخة المدمجة إذا لم تكن موجودة"""
    created = []
    for name, blob in _SEED_FILES.items():
        if not blob:
            continue
        path = os.path.join(APP_DIR, name)
        if os.path.exists(path):
            continue
        try:
            raw = base64.b64decode(blob)
            _atomic_write(path, raw.decode("utf-8"))
            created.append(name)
        except Exception:
            pass
    return created


# ------------------------------------------------------------------
#  التشفير  /  Encryption (stdlib only, encrypt-then-MAC)
# ------------------------------------------------------------------

# ------------------------------------------------------------------
#  مفتاح التشفير  /  Encryption key
#  المفتاح الحقيقي محفوظ في ملف secret.key بجانب البيانات، ولا يُرفع إلى GitHub.
#  The real key lives in secret.key next to the data and is never committed.
#  المفتاح القديم كان مكتوباً داخل الكود ومنشوراً، لذلك يُستخدم فقط لقراءة الملفات
#  القديمة مرة واحدة، ثم يُعاد تشفيرها فوراً بالمفتاح الجديد.
# ------------------------------------------------------------------
_LEGACY_SECRET = "kha1ri-h0sp1tal-2026-store-key-9f3c1a7b5d2e8460b9c4f1a8e7d3b605"
KEY_FILE = os.path.join(APP_DIR, "secret.key")
_SECRET = None
_FORMAT = "PM1"
_KEYS_CACHE = {}


class TamperError(Exception):
    pass


def _keys(salt, secret=None):
    """مفتاح تشفير 32 بايت + مفتاح تحقق 32 بايت مشتقين من المفتاح + salt"""
    secret = secret or _SECRET
    if not secret:
        raise TamperError("encryption key not loaded")
    ck = (secret, salt)
    cached = _KEYS_CACHE.get(ck)
    if cached:
        return cached
    dk = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, 120000, 64)
    pair = (dk[:32], dk[32:])
    _KEYS_CACHE[ck] = pair
    return pair




def _xor_stream(data, key, nonce):
    """HMAC-SHA256 في وضع العدّاد = مفتاح تيار آمن"""
    n = len(data)
    out = bytearray(n)
    pos = 0
    ctr = 0
    while pos < n:
        block = hmac.new(key, nonce + ctr.to_bytes(8, "big"), hashlib.sha256).digest()
        chunk = data[pos:pos + 32]
        for i in range(len(chunk)):
            out[pos + i] = chunk[i] ^ block[i]
        pos += 32
        ctr += 1
    return bytes(out)


def encrypt_store(obj):
    """يحوّل البيانات إلى مغلّف مشفّر — لا يمكن قراءته أو تعديله من الخارج"""
    plain = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    ek, mk = _keys(salt)
    ct = _xor_stream(plain, ek, nonce)
    tag = hmac.new(mk, _FORMAT.encode() + salt + nonce + ct, hashlib.sha256).digest()
    return {
        "_format": _FORMAT,
        "_note": "بيانات مشفّرة - لا تُعدّل يدوياً / encrypted - do not edit",
        "salt": salt.hex(),
        "nonce": nonce.hex(),
        "tag": tag.hex(),
        "data": base64.b64encode(ct).decode("ascii"),
    }


def _parse_envelope(env):
    if not isinstance(env, dict) or env.get("_format") != _FORMAT:
        raise TamperError("unknown format")
    try:
        salt = bytes.fromhex(env["salt"])
        nonce = bytes.fromhex(env["nonce"])
        tag = bytes.fromhex(env["tag"])
        ct = base64.b64decode(env["data"])
    except Exception:
        raise TamperError("bad envelope")
    return salt, nonce, tag, ct


def _tag_ok(salt, nonce, tag, ct, secret):
    _, mk = _keys(salt, secret)
    expect = hmac.new(mk, _FORMAT.encode() + salt + nonce + ct, hashlib.sha256).digest()
    return hmac.compare_digest(expect, tag)


def decrypt_store(env):
    salt, nonce, tag, ct = _parse_envelope(env)
    for secret in (_SECRET, _LEGACY_SECRET):
        if secret and _tag_ok(salt, nonce, tag, ct, secret):
            ek, _ = _keys(salt, secret)
            plain = _xor_stream(ct, ek, nonce)
            try:
                return json.loads(plain.decode("utf-8"))
            except Exception:
                raise TamperError("bad payload")
    raise TamperError("integrity check failed")


def _envelope_key(path):
    """'new' | 'legacy' | 'unknown' (wrong key or tampered) | None (not an encrypted file)"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            env = json.load(f)
        salt, nonce, tag, ct = _parse_envelope(env)
    except Exception:
        return None
    if _SECRET and _tag_ok(salt, nonce, tag, ct, _SECRET):
        return "new"
    if _tag_ok(salt, nonce, tag, ct, _LEGACY_SECRET):
        return "legacy"
    return "unknown"


def init_secret_key():
    """
    يحمّل المفتاح من secret.key، أو ينشئ مفتاحاً جديداً في أول تشغيل،
    ثم يعيد تشفير أي ملف قديم مشفّر بالمفتاح المنشور.
    Returns the list of converted file names.
    """
    global _SECRET
    files = [p for p in _encrypted_files() if os.path.exists(p)]
    if os.path.exists(KEY_FILE):
        with open(KEY_FILE, "r", encoding="utf-8") as f:
            key = f.read().strip()
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise SystemExit("secret.key is damaged: " + KEY_FILE)
        _SECRET = key
        kinds = [_envelope_key(p) for p in files]
        kinds = [k for k in kinds if k is not None]
        if kinds and all(k == "unknown" for k in kinds):
            raise SystemExit(
                "\n  secret.key does not match the data files in:\n  " + APP_DIR +
                "\n  Copy the correct secret.key from the old computer.\n"
                "  ملف secret.key لا يطابق ملفات البيانات. انسخ الملف الصحيح من الجهاز القديم.\n")
    else:
        unknown = [os.path.basename(p) for p in files if _envelope_key(p) == "unknown"]
        if unknown:
            raise SystemExit(
                "\n  secret.key is missing, so these files cannot be opened:\n  " + ", ".join(unknown) +
                "\n  Copy secret.key from the old computer next to the data, then start again.\n"
                "  ملف secret.key مفقود. انسخه من الجهاز القديم بجانب ملفات البيانات ثم شغّل البرنامج.\n")
        _SECRET = secrets.token_hex(32)
        _atomic_write(KEY_FILE, _SECRET + "\n")
    converted = []
    for p in files:
        if _envelope_key(p) != "legacy":
            continue
        with open(p, "r", encoding="utf-8") as f:
            data = decrypt_store(json.load(f))
        st = os.stat(p)
        _atomic_write(p, json.dumps(encrypt_store(data), ensure_ascii=False, indent=2))
        try:
            os.utime(p, (st.st_atime, st.st_mtime))
        except OSError:
            pass
        converted.append(os.path.basename(p))
    return converted


def _new_first_password():
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(10))


def _encrypted_files():
    out = [DATA_FILE, USERS_FILE, os.path.join(APP_DIR, "receipts.json")]
    try:
        out += [os.path.join(BACKUP_DIR, f) for f in os.listdir(BACKUP_DIR) if f.endswith(".pmbak")]
    except OSError:
        pass
    return out


def _atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


# ------------------------------------------------------------------
#  كلمات المرور
# ------------------------------------------------------------------

def hash_password(password, salt=None):
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 120000)
    return salt + "$" + dk.hex()


def verify_password(password, stored):
    try:
        salt = stored.split("$", 1)[0]
        return hmac.compare_digest(hash_password(password, salt), stored)
    except Exception:
        return False


# ------------------------------------------------------------------
#  الإعدادات (اللغة / الثيم / آخر تعديل)
# ------------------------------------------------------------------

DEFAULT_SETTINGS = {"lang": "ar", "theme": "dark", "last_edit": "", "last_ticket_number": 0, "ticket_day": "", "ticket_letter": "", "ticket_last": 0}


def load_settings():
    data = _read_json(SETTINGS_FILE)
    out = dict(DEFAULT_SETTINGS)
    if isinstance(data, dict):
        for k in DEFAULT_SETTINGS:
            if k in data:
                out[k] = data[k]
    if out.get("lang") not in ("ar", "en"):
        out["lang"] = "ar"
    if out.get("theme") not in ("dark", "light"):
        out["theme"] = "dark"
    return out


def save_settings(s):
    _atomic_write(SETTINGS_FILE, json.dumps(s, ensure_ascii=False, indent=2))


def touch_last_edit():
    s = load_settings()
    s["last_edit"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    save_settings(s)


# ------------------------------------------------------------------
#  النسخ الاحتياطي
# ------------------------------------------------------------------

def ensure_backup_dir():
    os.makedirs(BACKUP_DIR, exist_ok=True)


def _prune(prefix, keep):
    try:
        files = sorted([f for f in os.listdir(BACKUP_DIR)
                        if f.startswith(prefix) and f.endswith(".pmbak")], reverse=True)
        for f in files[keep:]:
            try:
                os.remove(os.path.join(BACKUP_DIR, f))
            except OSError:
                pass
    except OSError:
        pass


def write_backup(path, patients):
    ensure_backup_dir()
    env = encrypt_store(patients)
    _atomic_write(path, json.dumps(env, ensure_ascii=False, indent=2))


def daily_backup(patients):
    """نسخة واحدة لكل يوم — تُحدَّث مع كل حفظ، ويُحتفظ بآخر 30 يوم"""
    day = datetime.now().strftime("%Y-%m-%d")
    write_backup(os.path.join(BACKUP_DIR, "daily_%s.pmbak" % day), patients)
    _prune("daily_", 30)


def manual_backup(patients, tag="manual"):
    ensure_backup_dir()
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    name = "%s_%s.pmbak" % (tag, stamp)
    write_backup(os.path.join(BACKUP_DIR, name), patients)
    _prune(tag + "_", 20)
    return name


def list_backups():
    ensure_backup_dir()
    items = []
    for fn in os.listdir(BACKUP_DIR):
        if not fn.endswith(".pmbak"):
            continue
        p = os.path.join(BACKUP_DIR, fn)
        try:
            items.append({
                "name": fn,
                "size": os.path.getsize(p),
                "time": datetime.fromtimestamp(os.path.getmtime(p)).strftime("%Y-%m-%d %H:%M"),
            })
        except OSError:
            pass
    items.sort(key=lambda x: x["time"], reverse=True)
    return items


def newest_backup_data():
    ensure_backup_dir()
    try:
        files = sorted([f for f in os.listdir(BACKUP_DIR) if f.endswith(".pmbak")], reverse=True)
    except OSError:
        return None
    for f in files:
        env = _read_json(os.path.join(BACKUP_DIR, f))
        if env is None:
            continue
        try:
            data = decrypt_store(env)
        except Exception:
            continue
        if isinstance(data, list):
            return data
    return None


# ------------------------------------------------------------------
#  المرضى
# ------------------------------------------------------------------

def load_patients():
    if not os.path.exists(DATA_FILE):
        # الملف اتمسح؟ نرجّعه من آخر نسخة احتياطية إن وجدت
        restored = newest_backup_data()
        if restored:
            save_patients(restored)
            DATA_STATUS["warning"] = "restored"
            return restored
        return []
    raw = _read_json(DATA_FILE)

    if isinstance(raw, list):
        # ملف قديم غير مشفّر — نشفّره فوراً
        save_patients(raw)
        return raw

    try:
        data = decrypt_store(raw)
        if not isinstance(data, list):
            raise TamperError("bad payload")
        return data
    except Exception:
        restored = newest_backup_data()
        if restored is not None:
            save_patients(restored)
            DATA_STATUS["warning"] = "restored"
            return restored
        DATA_STATUS["warning"] = "tampered"
        return []


def save_patients(patients):
    env = encrypt_store(patients)
    _atomic_write(DATA_FILE, json.dumps(env, ensure_ascii=False, indent=2))
    DATA_STATUS["warning"] = ""
    try:
        daily_backup(patients)
    except Exception:
        pass


def next_id(patients):
    if not patients:
        return 1
    return max(p["id"] for p in patients) + 1


# يوم العمل ينتهي الساعة 10 مساءً: بعدها يبدأ يوم جديد وعدّاد التذاكر يرجع لـ 1
DAY_CUTOFF_HOUR = 22


def business_day(dt=None):
    dt = dt or datetime.now()
    if dt.hour >= DAY_CUTOFF_HOUR:
        dt = dt + timedelta(days=1)
    return dt.strftime("%Y-%m-%d")


def patient_day(p):
    d = p.get("day")
    if d:
        return str(d)
    raw = str(p.get("date", ""))
    try:
        return business_day(datetime.strptime(raw[:16], "%Y-%m-%d %H:%M"))
    except Exception:
        return raw[:10]


def next_letter(c):
    return chr((ord(c) - 65 + 1) % 26 + 65)


def _ticket_state():
    """Returns (business_day, letter, last_number_today). The letter advances once per new day."""
    s = load_settings()
    today = business_day()
    letter = str(s.get("ticket_letter") or "").upper()[:1]
    last = 0
    if not ("A" <= letter <= "Z"):
        letter = "A"            # first time the lettering is used: start at A
    else:
        day = s.get("ticket_day", "")
        if day == today:
            try:
                last = int(s.get("ticket_last", 0) or 0)
            except Exception:
                last = 0
        else:
            letter = next_letter(letter)   # a new day -> next letter
    return today, letter, last


def peek_next_ticket(patients):
    today, letter, last = _ticket_state()
    existing = []
    for p in patients:
        if patient_day(p) == today and p.get("ticket_letter") == letter:
            try:
                existing.append(int(p.get("ticket_no", 0) or 0))
            except Exception:
                pass
    return max([last] + existing) + 1, letter


def peek_next_ticket_number(patients):
    n, letter = peek_next_ticket(patients)
    return "%d%s" % (n, letter)


def allocate_ticket(patients):
    n, letter = peek_next_ticket(patients)
    settings = load_settings()
    settings["ticket_day"] = business_day()
    settings["ticket_letter"] = letter
    settings["ticket_last"] = n
    save_settings(settings)
    return n, letter


# ------------------------------------------------------------------
#  المستخدمون
# ------------------------------------------------------------------

def load_users():
    if not os.path.exists(USERS_FILE):
        return []
    raw = _read_json(USERS_FILE)
    if isinstance(raw, list):
        save_users(raw)
        return raw
    try:
        data = decrypt_store(raw)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_users(users):
    _atomic_write(USERS_FILE, json.dumps(encrypt_store(users), ensure_ascii=False, indent=2))


def find_user(username):
    for u in load_users():
        if u["username"].lower() == str(username).lower():
            return u
    return None


def ensure_admin():
    """أول تشغيل فقط: ينشئ المدير بكلمة مرور مؤقتة عشوائية ويرجعها"""
    if os.path.exists(USERS_FILE):
        return None
    first_pass = _new_first_password()
    users = [{
        "username": DEFAULT_ADMIN_USER,
        "name": "بدوي",
        "password": hash_password(first_pass),
        "role": "admin",
        "perms": {p: True for p in PERMS},
        "active": True,
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }]
    save_users(users)
    return first_pass


def public_user(u):
    return {
        "username": u["username"],
        "name": u.get("name", u["username"]),
        "role": u.get("role", "user"),
        "perms": ({p: True for p in PERMS} if u.get("role") == "admin" else u.get("perms", {p: False for p in PERMS})),
        "active": u.get("active", True),
        "created": u.get("created", ""),
    }


HTML_CONTENT = r"""<!DOCTYPE html>
<html lang="ar" dir="rtl" data-theme="light">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>مستشفى الشيخ برير الشيخ الصديق</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=Lalezar&family=IBM+Plex+Sans+Arabic:wght@400;500;600;700&display=swap" rel="stylesheet">
<script>
try{
  var _p=JSON.parse(localStorage.getItem('pm_prefs')||'{}');
  if(_p.theme==='light'||_p.theme==='dark') document.documentElement.setAttribute('data-theme',_p.theme);
  if(_p.lang==='en'||_p.lang==='ar'){document.documentElement.lang=_p.lang;document.documentElement.dir=(_p.lang==='ar'?'rtl':'ltr');}
}catch(e){}
</script>
<style>
/* ============================================================
   مستشفى الشيخ برير الشيخ الصديق — refreshed UI (colors / typography / spacing)
   Consolidated single theme system — dark + light
   ============================================================ */

/* ---------- Design tokens ---------- */
:root{
  color-scheme:dark;
  /* الوضع الداكن — الألوان الفاتحة: #F6FBFF / #D6ECFF */
  --bg:#0d1319;--surface:#161e26;--surface2:#111921;--border:#263440;--border2:#384a59;
  --text:#F6FBFF;--dim:#D6ECFF;--mute:#9FB8CC;
  --accent:#F6FBFF;--accent2:#D6ECFF;--ink:#171F27;--accent-soft:rgba(214,236,255,.14);
  --hover:#1c2833;--chip:#1e2b37;--chip2:#2d3f4e;
  --shadow:0 1px 2px rgba(0,0,0,.22),0 20px 48px -20px rgba(0,0,0,.55);
  --shadow-sm:0 1px 2px rgba(0,0,0,.18),0 8px 20px -12px rgba(0,0,0,.40);
  --danger:#f2685f;--danger2:#df4d44;--warn:#f5a524;--warn2:#df8d0f;--ok:#4fc26b;--ok2:#3ba757;
  --logout-bg:#3a2320;--logout-fg:#ff9d94;--logout-bg2:#4a2e2a;--logout-fg2:#ffb5ab;
  --radius:18px;--radius-sm:11px;--radius-input:12px;
}
html[data-theme="light"]{
  color-scheme:light;
  /* الوضع النهاري — الألوان الغامقة: #383838 / #707070 / #A8A8A8 / #8B8C84 */
  --bg:#F3F4F4;--surface:#FFFFFF;--surface2:#F7F8F8;--border:#D6D8D7;--border2:#A8A8A8;
  --text:#383838;--dim:#707070;--mute:#8B8C84;
  --accent:#383838;--accent2:#707070;--ink:#F6FBFF;--accent-soft:rgba(56,56,56,.10);
  --hover:#E9EAEA;--chip:#E7E8E8;--chip2:#C9CBC9;
  --shadow:0 1px 2px rgba(30,35,38,.07),0 20px 46px -20px rgba(30,35,38,.28);
  --shadow-sm:0 1px 2px rgba(30,35,38,.05),0 8px 20px -12px rgba(30,35,38,.16);
  --danger:#d94f45;--danger2:#b93a31;--warn:#e07f10;--warn2:#c66a08;--ok:#2f8f46;--ok2:#227136;
  --logout-bg:#fdecea;--logout-fg:#c0392b;--logout-bg2:#f9dcd8;--logout-fg2:#a93226;
}

/* ---------- Base ---------- */
*{margin:0;padding:0;box-sizing:border-box;scrollbar-width:thin;scrollbar-color:var(--chip2) transparent}
::-webkit-scrollbar{width:10px;height:10px}
::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{background:var(--chip2);border-radius:10px;border:2px solid transparent;background-clip:padding-box}
::-webkit-scrollbar-thumb:hover{background:var(--mute);background-clip:padding-box}
::selection{background:var(--accent);color:var(--ink)}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
svg{flex:none}
@media (prefers-reduced-motion:reduce){*{animation-duration:.01ms!important;transition-duration:.01ms!important}}

body{
  font-family:"IBM Plex Sans Arabic","Noto Sans Arabic",Tahoma,"Segoe UI",Arial,sans-serif;
  background:var(--bg);color:var(--text);min-height:100vh;
  padding:190px 24px 40px;letter-spacing:.01em;
  transition:background .25s,color .25s;overflow-x:hidden;
}
body:before{
  content:"";position:fixed;inset:0 0 auto;height:260px;pointer-events:none;
  background:linear-gradient(180deg,var(--accent-soft),transparent);z-index:-1;
}
.container{max-width:1120px;margin:0 auto}

html[lang="en"] body{font-family:"Inter","Segoe UI",system-ui,-apple-system,Roboto,"Helvetica Neue",Arial,sans-serif;letter-spacing:0}
html[lang="en"] header h1,html[lang="en"] .brand-mini,html[lang="en"] .login-logo{font-family:"Inter","Segoe UI",system-ui,-apple-system,"Helvetica Neue",Arial,sans-serif;font-weight:800;letter-spacing:-.02em}
html[lang="en"] input,html[lang="en"] select,html[lang="en"] textarea,html[lang="en"] button{font-family:inherit}

input:-webkit-autofill{-webkit-box-shadow:0 0 0 1000px var(--surface2) inset;-webkit-text-fill-color:var(--text);caret-color:var(--text)}

/* ---------- Fixed top controls ---------- */
.topcontrols{
  position:fixed;top:0;left:0;right:0;height:170px;display:flex;align-items:flex-start;
  justify-content:flex-end;align-items:flex-end!important;gap:12px;padding:0;overflow:hidden;
  background:linear-gradient(to bottom,rgba(13,19,25,.86) 55%,rgba(13,19,25,0) 100%);
  z-index:1500;direction:rtl;
}
html[data-theme="light"] .topcontrols{background:linear-gradient(to bottom,rgba(255,255,255,.86) 55%,rgba(255,255,255,0) 100%)}
.brand-mini{font-family:"Lalezar","Cairo","Noto Kufi Arabic","Reem Kufi","IBM Plex Sans Arabic",Tahoma,sans-serif;font-size:18px;font-weight:400;letter-spacing:0;color:var(--accent)}
.brand-mini{position:absolute;inset:0;z-index:0;display:flex;align-items:center;justify-content:space-between;background:#ebe8e2;overflow:hidden;line-height:0;-webkit-mask-image:linear-gradient(to bottom,#000 55%,transparent 100%);mask-image:linear-gradient(to bottom,#000 55%,transparent 100%)}
.bm-l{height:100%;width:300px;object-fit:cover;object-position:center 25%;flex:0 0 auto;display:block}
.bm-r{height:100%;width:240px;object-fit:cover;object-position:center 15%;flex:0 0 auto;display:block;margin-inline-end:200px}
.bm-n{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);height:auto;width:min(44vw,640px);display:block;z-index:1;pointer-events:none}
.ctl-group{display:flex;align-items:center;gap:8px;position:relative;z-index:2;margin:0 24px 12px}
.seg{display:flex;gap:2px;background:var(--chip);border:1px solid var(--border2);border-radius:11px;padding:3px}
.seg-btn{background:transparent;border:none;color:var(--dim);min-width:74px;text-align:center;padding:7px 14px;font-size:13px;font-family:inherit;cursor:pointer;font-weight:700;border-radius:8px;transition:background .18s,color .18s}
.seg-btn:hover{color:var(--text)}
.seg-btn.active{background:var(--accent);color:var(--ink);box-shadow:0 2px 8px -3px rgba(0,0,0,.45)}
.ctl-btn{background:var(--chip);border:1px solid var(--border2);color:var(--text);width:38px;height:38px;border-radius:10px;cursor:pointer;font-size:16px;line-height:1;display:flex;align-items:center;justify-content:center;transition:background .18s,transform .18s}
.ctl-btn:hover{background:var(--chip2);transform:translateY(-1px)}

/* ---------- Login bar ---------- */
#loginView{display:none;min-height:72vh;align-items:center;justify-content:center}
#loginView.show{display:flex}
.login-card{
  background:var(--surface);border:1px solid var(--border);border-radius:24px;
  padding:42px 36px;width:100%;max-width:760px;box-shadow:var(--shadow);
  position:relative;overflow:hidden;
}
.login-card:before{content:"";position:absolute;top:0;left:0;right:0;height:4px;background:linear-gradient(90deg,var(--accent),var(--accent2) 55%,transparent)}
.login-logo{font-family:"Lalezar","Cairo","Noto Kufi Arabic","Reem Kufi","IBM Plex Sans Arabic",Tahoma,sans-serif;text-align:center;font-size:32px;font-weight:400;letter-spacing:0;color:var(--accent);margin-bottom:6px}
.login-sub{text-align:center;color:var(--mute);font-size:14px;margin-bottom:26px}
.login-bar{display:flex;flex-direction:column;align-items:stretch;gap:12px;background:var(--surface2);border:1px solid var(--border2);border-radius:16px;padding:16px}
.login-field{margin-bottom:0;width:100%;min-width:0}
.login-field label{display:block;font-size:14px;font-weight:600;color:var(--dim);margin-bottom:7px}
.login-field input{width:100%;background:var(--surface);border:1px solid var(--border2);border-radius:var(--radius-input);padding:12px 15px;color:var(--text);font-size:16px;font-family:inherit;outline:none;min-height:48px;transition:border-color .18s,box-shadow .18s,background .18s}
.login-field input:focus{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft);background:var(--surface)}
.pw-wrap{position:relative}
.pw-wrap input{padding-inline-end:46px}
.pw-eye{position:absolute;inset-inline-end:7px;top:50%;transform:translateY(-50%);width:36px;height:36px;border:none;background:transparent;color:var(--mute);border-radius:9px;display:flex;align-items:center;justify-content:center;cursor:pointer;transition:background .18s,color .18s}
.pw-eye:hover{background:var(--chip);color:var(--text)}
.login-btn{width:100%;background:var(--accent);color:var(--ink);border:none;border-radius:var(--radius-sm);padding:13px 26px;min-height:48px;font-size:17px;font-weight:700;font-family:inherit;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:8px;box-shadow:0 8px 20px -10px rgba(0,0,0,.5);transition:background .18s,transform .18s,box-shadow .18s}
.login-btn:hover{background:var(--accent2);transform:translateY(-1px)}
.login-btn:disabled{opacity:.6;cursor:wait;transform:none}
.login-error{color:var(--danger);font-size:14px;font-weight:600;text-align:center;min-height:18px;margin-top:12px}

/* ---------- User bar ---------- */
.topbar{display:flex;justify-content:space-between;align-items:center;gap:12px;background:var(--surface);border:1px solid var(--border);border-radius:16px;padding:12px 16px;margin-bottom:22px;flex-wrap:wrap;box-shadow:var(--shadow-sm)}
.topbar-user{display:flex;align-items:center;gap:8px;font-size:14px;color:var(--dim);flex-wrap:wrap}
.role-badge{font-size:12px;padding:4px 10px;border-radius:20px;font-weight:700}
.role-admin{background:var(--accent);color:var(--ink)}
.role-user{background:var(--chip2);color:var(--text)}
.topbar-actions{display:flex;gap:8px;flex-wrap:wrap}
.btn-mini{display:inline-flex;align-items:center;gap:7px;background:var(--chip);color:var(--dim);border:1px solid var(--chip2);border-radius:10px;padding:8px 15px;font-size:14px;font-family:inherit;cursor:pointer;font-weight:600;min-height:36px;transition:background .18s,color .18s,transform .18s}
.btn-mini:hover{background:var(--chip2);color:var(--text);transform:translateY(-1px)}
.btn-logout{background:var(--logout-bg);color:var(--logout-fg);border-color:var(--logout-bg)}
.btn-logout:hover{background:var(--logout-bg2);color:var(--logout-fg2)}
.last-edit{font-size:13px;color:var(--mute)}
#appView{display:none}
#appView.show{display:block}

/* ---------- Header ---------- */
header{
  position:relative;overflow:hidden;text-align:start;padding:28px 30px 26px;margin-bottom:24px;
  border:1px solid var(--border);border-radius:20px;background:var(--surface);box-shadow:var(--shadow-sm);
}
header:after{content:"";position:absolute;inset-inline-start:0;top:0;bottom:0;width:4px;background:linear-gradient(180deg,var(--accent),transparent)}
header h1{font-family:"Lalezar","Cairo","Noto Kufi Arabic","Reem Kufi","IBM Plex Sans Arabic",Tahoma,sans-serif;font-size:36px;letter-spacing:0;color:var(--accent);line-height:1.45;font-weight:400}
header p{font-size:15px;color:var(--mute);max-width:650px;line-height:1.9;margin-top:8px}

/* ---------- Cards ---------- */
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:28px;margin-bottom:22px;box-shadow:var(--shadow-sm)}
.card h2{font-size:20px;font-weight:700;letter-spacing:-.01em;color:var(--text);display:flex;align-items:center;gap:10px;margin-bottom:18px}
.card h2:before{content:"";display:inline-block;flex:none;width:5px;height:22px;border-radius:5px;background:var(--accent)}
.section-title{font-size:15px;color:var(--accent);font-weight:700;margin:22px 0 12px;padding-top:18px;border-top:1px solid var(--border)}
.hint{font-size:14px;color:var(--mute);line-height:1.8;margin-bottom:14px}

/* ---------- Forms ---------- */
.form-grid{display:grid;grid-template-columns:1fr;gap:11px}
#addCard{padding:24px}
#addCard .form-grid,#addCard .btn-row{max-width:min(560px,100%);margin-inline:auto}
#addCard .form-group label{margin-bottom:5px}
#addCard .form-group input,#addCard .form-group select{min-height:42px;padding:9px 13px;font-size:15px}
#addCard .form-group textarea{min-height:68px;padding:9px 13px;font-size:15px}
.form-group{display:flex;flex-direction:column}
.form-group.full{grid-column:1/-1}
.form-group label{font-size:13px;font-weight:700;letter-spacing:.02em;color:var(--dim);margin-bottom:7px}
.form-group input,.form-group select,.form-group textarea,
.search-bar input{
  background:var(--surface2);border:1px solid var(--border2);border-radius:var(--radius-input);
  padding:12px 15px;color:var(--text);font-size:16px;font-family:inherit;outline:none;min-height:48px;width:100%;
  transition:border-color .18s,box-shadow .18s,background .18s;
}
.form-group input:focus,.form-group select:focus,.form-group textarea:focus,
.search-bar input:focus{
  border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft);background:var(--surface);
}
.form-group textarea{min-height:92px;line-height:1.8;resize:vertical}
.form-group select{cursor:pointer}

/* ---------- Buttons ---------- */
.btn-row{display:flex;gap:12px;margin-top:18px;flex-wrap:wrap}
.btn{
  display:inline-flex;align-items:center;justify-content:center;gap:8px;
  padding:11px 22px;min-height:46px;border:none;border-radius:var(--radius-sm);
  font-size:16px;font-family:inherit;font-weight:700;letter-spacing:.01em;cursor:pointer;
  transition:background .18s,transform .15s,box-shadow .18s,filter .18s;
}
.btn:active{transform:translateY(1px) scale(.99)}
.btn-primary{background:var(--accent);color:var(--ink);box-shadow:0 6px 16px -8px rgba(0,0,0,.45)}
.btn-primary:hover{background:var(--accent2);transform:translateY(-1px)}
.btn-ok{background:var(--ok);color:#000}
.btn-ok:hover{background:var(--ok2);transform:translateY(-1px)}
.btn-del{background:var(--danger);color:#fff}
.btn-del:hover{background:var(--danger2);transform:translateY(-1px)}
.btn-warn{background:var(--warn);color:#000}
.btn-warn:hover{background:var(--warn2);transform:translateY(-1px)}
.btn-secondary{background:var(--chip);color:var(--dim);border:1px solid var(--chip2)}
.btn-secondary:hover{background:var(--chip2);color:var(--text)}
.btn-sm{padding:6px 13px;min-height:34px;font-size:14px;border-radius:9px}

/* ---------- Search + stats ---------- */
.search-bar{display:flex;gap:12px;margin-bottom:14px}
.search-bar input{flex:1}
.stats{display:flex;align-items:center;gap:8px;font-size:14px;color:var(--mute);margin-bottom:12px}
.stats:before{content:"";flex:none;width:7px;height:7px;border-radius:50%;background:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.empty-msg{text-align:center;padding:34px 20px;color:var(--mute);font-size:16px;border:1px dashed var(--border2);border-radius:14px;background:var(--surface2)}

/* ---------- Table ---------- */
#appView>.container>.card{overflow-x:auto}
table{width:100%;border-collapse:separate;border-spacing:0 7px;margin-top:-7px}
th{padding:13px 12px;text-align:start;color:var(--dim);font-size:13px;font-weight:700;letter-spacing:.02em;border-bottom:1px solid var(--border);white-space:nowrap}
td{padding:14px 12px;text-align:start;border-bottom:1px solid var(--border);font-size:15px;line-height:1.6;color:var(--text)}
tbody tr{background:var(--surface2);transition:background .15s}
tbody tr td:first-child{border-radius:0 12px 12px 0}
tbody tr td:last-child{border-radius:12px 0 0 12px}
tbody tr:hover{background:var(--hover)}

/* ---------- Toast ---------- */
#mbOverlay{position:fixed;inset:0;background:rgba(0,0,0,.45);display:none;align-items:center;justify-content:center;z-index:9999;padding:16px}
#mbOverlay .mb-box{background:var(--card,#fff);color:var(--text,#222);border-radius:14px;padding:22px 22px 18px;max-width:380px;width:100%;text-align:center;box-shadow:0 20px 50px -20px rgba(0,0,0,.6);border:1px solid var(--line,#e2e6ee)}
#mbOverlay .mb-icon{font-size:30px;line-height:1;margin-bottom:8px}
#mbOverlay .mb-title{font-weight:800;font-size:17px;margin-bottom:8px;color:#b42318}
#mbOverlay .mb-text{font-size:15px;margin-bottom:16px;line-height:1.7;white-space:pre-line}
#mbOverlay .mb-ok{padding:9px 30px;border:0;border-radius:10px;background:var(--accent,#1f7a5c);color:#fff;font-size:15px;cursor:pointer;font-family:inherit}
.toast{
  position:fixed;top:84px;left:50%;transform:translateX(-50%);
  background:var(--ok);color:#000;padding:13px 22px;border-radius:12px;
  font-size:16px;font-weight:600;z-index:3000;display:none;text-align:center;
  box-shadow:0 12px 30px -10px rgba(0,0,0,.5);max-width:90vw;
}
.toast.error{background:var(--danger)}
.toast.show{display:block;animation:fadeIn .28s}
@keyframes fadeIn{from{opacity:0;transform:translate(-50%,-10px)}to{opacity:1;transform:translate(-50%,0)}}

/* ---------- Modals ---------- */
.modal-overlay{
  display:none;position:fixed;inset:0;background:rgba(8,12,16,.62);
  backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px);
  z-index:2000;justify-content:center;align-items:center;padding:20px;overflow:auto;
}
.modal-overlay.show{display:flex}
.modal{background:var(--surface);border:1px solid var(--border2);border-radius:20px;padding:30px;width:100%;max-width:580px;max-height:90vh;overflow:auto;box-shadow:var(--shadow)}
.modal h2{display:flex;align-items:center;gap:10px;color:var(--text);font-size:20px;font-weight:700;margin-bottom:20px}
.modal h2:before{content:"";flex:none;width:5px;height:20px;border-radius:5px;background:var(--accent)}
.modal .form-grid{grid-template-columns:1fr 1fr}
.modal .btn-row{justify-content:flex-end}

/* ---------- Users / backups ---------- */
.user-row{border:1px solid var(--border);border-radius:14px;padding:16px;margin-bottom:12px;background:var(--surface2);transition:border-color .18s}
.user-row:hover{border-color:var(--border2)}
.user-row-head{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px}
.user-name{font-weight:700;color:var(--text);font-size:16px}
.user-meta{font-size:13px;color:var(--mute);margin-top:3px}
.perm-list{display:flex;flex-wrap:wrap;gap:14px}
.perm-item{display:flex;align-items:center;gap:6px;font-size:14px;color:var(--dim);cursor:pointer;user-select:none}
.perm-item input{width:16px;height:16px;accent-color:var(--accent);cursor:pointer}
.perm-item input:disabled{opacity:.45;cursor:not-allowed}
.bk-row{display:flex;justify-content:space-between;align-items:center;gap:10px;border:1px solid var(--border);background:var(--surface2);border-radius:12px;padding:11px 14px;margin-bottom:8px;flex-wrap:wrap}
.bk-name{font-size:14px;color:var(--text);font-weight:600}
.bk-meta{font-size:12px;color:var(--mute);margin-top:2px}

/* ---------- Print preview (single-page patient receipt) ---------- */
#printArea{background:#fff;color:#000;padding:24px;border-radius:8px;margin-bottom:16px;direction:rtl}
#printArea .ph-title{font-size:26px;font-weight:bold;text-align:center;margin-bottom:8px;color:#000}
#printArea .ph-datetime{text-align:center;font-size:11px;line-height:1.8;margin:8px 0 14px;padding-bottom:12px;border-bottom:2px solid #000;color:#000}
#printArea .ph-patient table{width:100%;border-collapse:collapse;page-break-inside:avoid;break-inside:avoid}
#printArea .ph-patient th,#printArea .ph-patient td{padding:9px 12px;text-align:start;border:1px solid #222;font-size:15px;color:#000;line-height:1.45}
#printArea .ph-patient th{background:#f3f3f3;font-weight:700;width:30%}
#printArea .ph-footer{text-align:center;font-size:12px;font-weight:700;margin-top:18px;color:#000}
.btn-off{opacity:.45;filter:grayscale(.7)}
#printArea .ph-ticket{text-align:center;margin:4px 0 16px}
#printArea .ph-ticket-lbl{font-size:18px;font-weight:700;color:#000}
#printArea .ph-ticket-num{font-size:50px;font-weight:900;line-height:1.1;color:#000}
#printArea .ph-copy:not(:first-child){display:none}
@page{size:80mm auto;margin:0}
@media print{
  html,body{background:#fff!important;padding:0!important;margin:0!important;width:100%!important;height:auto!important;overflow:visible!important}
  body:before{display:none!important}
  body> :not(#printModal){display:none!important}
  body *{visibility:hidden!important}
  #printModal{display:block!important;position:static!important;inset:auto!important;visibility:visible!important;background:transparent!important;padding:0!important;margin:0!important;width:100%!important;height:auto!important;overflow:visible!important;backdrop-filter:none!important;-webkit-backdrop-filter:none!important}
  #printModal .modal{display:block!important;position:static!important;visibility:visible!important;border:none!important;border-radius:0!important;box-shadow:none!important;width:100%!important;max-width:none!important;max-height:none!important;overflow:visible!important;padding:0!important;margin:0!important;background:#fff!important}
  #printModal .modal>*{visibility:hidden!important}
  #printArea,#printArea *{visibility:visible!important}
  #printArea{position:static!important;width:100%!important;max-width:100%!important;padding:0!important;margin:0!important;border-radius:0!important;box-shadow:none!important;background:#fff!important}
  #printArea .ph-copy{display:block!important;padding:3mm 3mm 8mm!important;margin:0!important;box-sizing:border-box;page-break-after:always;break-after:page;page-break-inside:avoid;break-inside:avoid}
  #printArea .ph-copy:last-child{page-break-after:auto;break-after:auto}
  #printArea .ph-title{font-size:17px}
  #printArea .ph-patient th,#printArea .ph-patient td{padding:4px 5px;font-size:11px}
}

/* ---------- Responsive ---------- */
@media(max-width:700px){
  body{padding:130px 14px 24px}
  .topcontrols{height:110px}
  .ctl-group{margin:0 14px 8px}
  .bm-l{width:90px}.bm-r{width:80px;margin-inline-end:150px}.bm-n{width:52vw}
  header{padding:23px 20px}
  header h1{font-size:28px}
  .card{padding:20px;border-radius:16px}
  .topbar{align-items:flex-start}
  .topbar-actions{width:100%}
  .topbar-actions .btn-mini{flex:1}
  .form-grid,.modal .form-grid{grid-template-columns:1fr}
  .form-group.full{grid-column:auto}
  .modal{padding:22px}
  .seg-btn{padding:7px 10px}
  .search-bar{flex-wrap:wrap}
  .login-bar{flex-direction:column;align-items:stretch}
  .login-btn{width:100%}
  .login-card{padding:30px 22px}
}
</style>
</head>
<body>

<!-- ============ شريط اللغة والثيم ============ -->
<div class="topcontrols">
  <div class="brand-mini" id="brandMini"><img class="bm-l" src="/brand-left.jpg" alt=""><img class="bm-n" src="/brand-name.png" alt="مستشفى الشيخ برير الشيخ الصديق" title="مستشفى الشيخ برير الشيخ الصديق"><img class="bm-r" src="/brand-right.jpg" alt=""></div>
  <div class="ctl-group">
    <div class="seg">
      <button class="seg-btn active" id="langAr" onclick="setLang('ar')">عربي</button>
      <button class="seg-btn" id="langEn" onclick="setLang('en')">EN</button>
    </div>
    <button class="ctl-btn" id="themeBtn" onclick="toggleTheme()" data-i18n-title="theme_tip"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg></button>
  </div>
</div>

<!-- ================= شاشة تسجيل الدخول ================= -->
<div id="loginView">
  <div class="login-card">
    <div class="login-logo" data-i18n="brand">مستشفى الشيخ برير الشيخ الصديق</div>
    <p class="login-sub" data-i18n="brand_sub">نظام تسجيل بيانات المرضى</p>
    <div class="login-bar">
      <div class="login-field">
        <label data-i18n="username">اسم المستخدم</label>
        <input type="text" id="loginUser" autocomplete="username" data-i18n-ph="ph_username">
      </div>
      <div class="login-field">
        <label data-i18n="password">كلمة المرور</label>
        <div class="pw-wrap">
          <input type="password" id="loginPass" autocomplete="current-password" data-i18n-ph="ph_password">
          <button type="button" class="pw-eye" id="pwEye" onclick="togglePw()" data-i18n-title="pw_show"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg></button>
        </div>
      </div>
      <button class="login-btn" id="loginBtn" onclick="doLogin()"><svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4"/><path d="M10 17l5-5-5-5"/><path d="M15 12H3"/></svg><span data-i18n="login">دخول</span></button>
    </div>
    <div class="login-error" id="loginError"></div>
  </div>
</div>

<!-- ================= التطبيق ================= -->
<div id="appView">
<div class="container">

  <div class="topbar">
    <div class="topbar-user">
      <span><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg></span>
      <span id="topUserName">-</span>
      <span id="topUserRole" class="role-badge role-user">-</span>
      <span class="last-edit" id="lastEdit"></span>
    </div>
    <div class="topbar-actions">
      <button class="btn-mini" id="btnUsers" onclick="openUsers()" style="display:none"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg><span data-i18n="btn_users">إدارة المستخدمين</span></button>
      <button class="btn-mini" id="btnBackup" onclick="openBackup()" style="display:none"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/><path d="M3 12c0 1.66 4 3 9 3s9-1.34 9-3"/></svg><span data-i18n="btn_backup">النسخ الاحتياطي</span></button>
      <button class="btn-mini" id="btnPass" onclick="openPass()" style="display:none"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg><span data-i18n="btn_pass">كلمة المرور</span></button>
      <a class="btn-mini" href="/lab" id="btnCbcLab" style="display:none;text-decoration:none"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 3h6"/><path d="M10 3v6L4.5 19a1.5 1.5 0 0 0 1.3 2.2h12.4a1.5 1.5 0 0 0 1.3-2.2L14 9V3"/></svg><span data-i18n="btn_lab">المعمل</span></a>
      <a class="btn-mini" href="/reports" id="btnReports" style="text-decoration:none"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 20V10"/><path d="M12 20V4"/><path d="M6 20v-6"/></svg><span data-i18n="btn_reports">التقارير</span></a>
      <button class="btn-mini btn-logout" onclick="doLogout()"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="M16 17l5-5-5-5"/><path d="M21 12H9"/></svg><span data-i18n="btn_logout">تسجيل الخروج</span></button>
    </div>
  </div>

  <header><h1 data-i18n="brand">مستشفى الشيخ برير الشيخ الصديق</h1><p data-i18n="header_sub">أدخل بيانات المريض وسيتم حفظها تلقائياً — يمكنك البحث والرجوع لها في أي وقت</p></header>

  <div class="card" id="addCard"><h2 data-i18n="card_add">تسجيل مريض جديد</h2>
    <div class="form-grid">
      <div class="form-group"><label data-i18n="ticket_number">رقم التذكرة</label><input type="text" id="ticketNumber" readonly></div>
      <div class="form-group"><label data-i18n="lbl_name">الاسم *</label><input type="text" id="name" data-i18n-ph="ph_name"></div>
      <div class="form-group"><label data-i18n="lbl_age">العمر</label><input type="number" id="age" min="0" max="150" data-i18n-ph="ph_age"></div>
      <div class="form-group"><label data-i18n="lbl_gender">الجنس</label>
        <select id="gender">
          <option value="" data-i18n="choose"></option>
          <option value="ذكر" data-i18n="male"></option>
          <option value="أنثى" data-i18n="female"></option>
        </select>
      </div>
      <div class="form-group"><label data-i18n="lbl_complaint">الشكوى</label><textarea id="complaint" data-i18n-ph="ph_complaint"></textarea></div>
      <div class="form-group"><label data-i18n="lbl_payment_method">طريقة الدفع</label><select id="paymentMethod"><option value="" data-i18n="choose"></option><option value="cash" data-i18n="payment_cash">كاش</option><option value="transfer" data-i18n="payment_transfer">تحويل</option></select></div>
      <div class="form-group"><label data-i18n="lbl_amount">المبلغ</label><input type="number" id="amount" min="0" step="0.01" inputmode="decimal" data-i18n-ph="ph_amount"></div>
    </div>
    <div class="btn-row">
      <button class="btn btn-primary" onclick="registerAndPrint()"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9V2h12v7"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></svg><span data-i18n="btn_register_print">تسجيل وطباعة</span></button>
      <button class="btn btn-secondary" onclick="clearForm()"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="M6 6l12 12"/></svg><span data-i18n="btn_clear">مسح الحقول</span></button>
    </div>
  </div>

  <div class="card"><h2 data-i18n="card_list">المرضى المسجلين</h2>
    <div class="search-bar">
      <input type="text" id="searchInput" data-i18n-ph="ph_search" oninput="searchPatients()">
      <button class="btn btn-secondary" id="btnExport" onclick="exportCsv()" style="display:none"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="M7 10l5 5 5-5"/><path d="M12 15V3"/></svg><span data-i18n="btn_export">تصدير CSV</span></button>
    </div>
    <div id="listBody" style="display:none">
    <div class="stats" id="stats"></div>
    <table><thead><tr>
      <th>#</th><th data-i18n="th_name">الاسم</th><th data-i18n="th_age">العمر</th>
      <th data-i18n="th_gender">الجنس</th><th data-i18n="th_complaint">الشكوى</th>
      <th data-i18n="lbl_payment_method">طريقة الدفع</th><th data-i18n="lbl_amount">المبلغ</th>
      <th data-i18n="th_date">التاريخ</th><th data-i18n="th_actions">إجراءات</th>
    </tr></thead><tbody id="patientTable"></tbody></table>
    <div class="empty-msg" id="emptyMsg" style="display:none" data-i18n="empty_none"></div>
    </div>
  </div>

</div>
</div>

<!-- نافذة تعديل المريض -->
<div class="modal-overlay" id="editModal"><div class="modal"><h2 data-i18n="edit_title">تعديل بيانات المريض</h2>
  <div class="form-grid">
    <div class="form-group"><label data-i18n="lbl_name">الاسم</label><input type="text" id="editName"></div>
    <div class="form-group"><label data-i18n="lbl_age">العمر</label><input type="number" id="editAge" min="0" max="150"></div>
    <div class="form-group full"><label data-i18n="lbl_gender">الجنس</label>
      <select id="editGender">
        <option value="" data-i18n="choose"></option>
        <option value="ذكر" data-i18n="male"></option>
        <option value="أنثى" data-i18n="female"></option>
      </select>
    </div>
    <div class="form-group full"><label data-i18n="lbl_complaint">الشكوى</label><textarea id="editComplaint"></textarea></div>
    <div class="form-group"><label data-i18n="lbl_payment_method">طريقة الدفع</label><select id="editPaymentMethod"><option value="" data-i18n="choose"></option><option value="cash" data-i18n="payment_cash">كاش</option><option value="transfer" data-i18n="payment_transfer">تحويل</option></select></div>
    <div class="form-group"><label data-i18n="lbl_amount">المبلغ</label><input type="number" id="editAmount" min="0" step="0.01" inputmode="decimal"></div>
  </div>
  <div class="btn-row"><button class="btn btn-primary" onclick="saveEdit()"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg><span data-i18n="save_edit">حفظ التعديل</span></button><button class="btn btn-secondary" onclick="closeModal()"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="M6 6l12 12"/></svg><span data-i18n="cancel">إلغاء</span></button></div>
</div></div>

<!-- معاينة الطباعة -->
<div class="modal-overlay" id="printModal"><div class="modal" style="max-width:620px">
  <h2 data-i18n="print_preview">معاينة الطباعة</h2>
  <div id="printArea"></div>
  <div class="btn-row" style="justify-content:center">
    <button class="btn btn-primary" onclick="doPrint()"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9V2h12v7"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></svg><span data-i18n="print_now">طباعة الآن</span></button>
    <button class="btn btn-secondary" onclick="closePrint()"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="M6 6l12 12"/></svg><span data-i18n="close">إغلاق</span></button>
  </div>
</div></div>

<!-- إدارة المستخدمين -->
<div class="modal-overlay" id="usersModal"><div class="modal" style="max-width:660px"><h2 data-i18n="users_title">إدارة المستخدمين</h2>
  <div id="usersList"></div>

  <div class="section-title" data-i18n="add_user_title">إضافة مستخدم جديد</div>
  <div class="form-grid">
    <div class="form-group"><label data-i18n="username">اسم المستخدم</label><input type="text" id="newUsername" autocomplete="off" data-i18n-ph="ph_username_new"></div>
    <div class="form-group"><label data-i18n="lbl_display">الاسم الظاهر</label><input type="text" id="newDisplayName" autocomplete="off" data-i18n-ph="ph_display"></div>
    <div class="form-group full"><label data-i18n="password">كلمة المرور</label><input type="password" id="newPassword" autocomplete="new-password" data-i18n-ph="ph_password_new"></div>
  </div>
  <div style="margin-top:14px">
    <label style="font-size:14px;color:var(--dim);display:block;margin-bottom:8px" data-i18n="perms">الصلاحيات</label>
    <div class="perm-list" id="newPerms">
      <label class="perm-item"><input type="checkbox" data-perm="view" checked> <span data-i18n="p_view">عرض</span></label>
      <label class="perm-item"><input type="checkbox" data-perm="add"> <span data-i18n="p_add">تسجيل</span></label>
      <label class="perm-item"><input type="checkbox" data-perm="edit"> <span data-i18n="p_edit">تعديل</span></label>
      <label class="perm-item"><input type="checkbox" data-perm="delete"> <span data-i18n="p_delete">حذف</span></label>
      <label class="perm-item"><input type="checkbox" data-perm="print"> <span data-i18n="p_print">طباعة</span></label>
      <label class="perm-item"><input type="checkbox" data-perm="lab"> <span data-i18n="p_lab">مجال المختبر</span></label>
    </div>
  </div>
  <div class="btn-row">
    <button class="btn btn-primary" onclick="addUser()"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/><path d="M19 8v6"/><path d="M22 11h-6"/></svg><span data-i18n="btn_add_user">إضافة المستخدم</span></button>
    <button class="btn btn-secondary" onclick="closeUsers()"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="M6 6l12 12"/></svg><span data-i18n="close">إغلاق</span></button>
  </div>
</div></div>

<!-- النسخ الاحتياطي -->
<div class="modal-overlay" id="backupModal"><div class="modal" style="max-width:620px">
  <h2 data-i18n="backup_title">النسخ الاحتياطي</h2>
  <p class="hint" data-i18n="backup_hint"></p>
  <div class="btn-row" style="justify-content:flex-start;margin-top:0">
    <button class="btn btn-primary btn-sm" onclick="createBackup()"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg><span data-i18n="backup_create">إنشاء نسخة الآن</span></button>
  </div>
  <div id="backupList" style="margin-top:16px"></div>
  <div class="btn-row"><button class="btn btn-secondary" onclick="closeBackup()"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="M6 6l12 12"/></svg><span data-i18n="close">إغلاق</span></button></div>
</div></div>

<!-- تغيير كلمة المرور -->
<div class="modal-overlay" id="passModal"><div class="modal" style="max-width:430px">
  <h2 data-i18n="pass_title">تغيير كلمة المرور</h2>
  <div class="form-group" style="margin-bottom:12px"><label data-i18n="pass_current">كلمة المرور الحالية</label><input type="password" id="passCur" autocomplete="current-password"></div>
  <div class="form-group" style="margin-bottom:12px"><label data-i18n="pass_new">كلمة المرور الجديدة</label><input type="password" id="passNew" autocomplete="new-password"></div>
  <div class="form-group"><label data-i18n="pass_confirm">تأكيد كلمة المرور</label><input type="password" id="passConf" autocomplete="new-password"></div>
  <div class="btn-row">
    <button class="btn btn-primary" onclick="savePassword()"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg><span data-i18n="save">حفظ</span></button>
    <button class="btn btn-secondary" onclick="closePass()"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="M6 6l12 12"/></svg><span data-i18n="cancel">إلغاء</span></button>
  </div>
</div></div>

<div class="toast" id="toast"></div>

<script>
/* ==================== الأيقونات (SVG) ==================== */
const ICON={
 moon:'<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>',
 sun:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>',
 login:'<path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4"/><path d="M10 17l5-5-5-5"/><path d="M15 12H3"/>',
 eye:'<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
 eyeOff:'<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-6.5 0-10-7-10-7a18.4 18.4 0 0 1 5.06-5.94"/><path d="M9.9 4.24A9.1 9.1 0 0 1 12 4c6.5 0 10 7 10 7a18.5 18.5 0 0 1-2.16 3.19"/><path d="M14.12 14.12A3 3 0 1 1 9.88 9.88"/><path d="M1 1l22 22"/>',
 pencil:'<path d="M17 3a2.85 2.85 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5z"/>',
 trash:'<path d="M3 6h18"/><path d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M10 11v6"/><path d="M14 11v6"/>',
 printer:'<path d="M6 9V2h12v7"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/>',
 restore:'<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>'
};
function sv(n,s){s=s||16;return '<svg viewBox="0 0 24 24" width="'+s+'" height="'+s+'" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+(ICON[n]||'')+'</svg>';}
function togglePw(){
  const i=document.getElementById('loginPass');
  const b=document.getElementById('pwEye');
  const show=i.type==='password';
  i.type=show?'text':'password';
  b.innerHTML=sv(show?'eyeOff':'eye',16);
  b.title=t(show?'pw_hide':'pw_show');
  b.setAttribute('aria-pressed',show?'true':'false');
}
/* ==================== الترجمة / i18n ==================== */
const I18N={
ar:{
 brand:"مستشفى الشيخ برير الشيخ الصديق",brand_sub:"نظام تسجيل بيانات المرضى",
 username:"اسم المستخدم",password:"كلمة المرور",
 ph_username:"اسم المستخدم",ph_password:"كلمة المرور",
 login:"دخول",logging_in:"جارٍ الدخول...",pw_show:"إظهار كلمة المرور",pw_hide:"إخفاء كلمة المرور",
 role_admin:"مدير",role_user:"مستخدم",
 btn_users:"إدارة المستخدمين",btn_backup:"النسخ الاحتياطي",btn_pass:"كلمة المرور",btn_logout:"تسجيل الخروج",
 btn_export:"تصدير CSV",header_sub:"أدخل بيانات المريض وسيتم حفظها تلقائياً — يمكنك البحث والرجوع لها في أي وقت",
 card_add:"تسجيل مريض جديد",lbl_name:"الاسم *",ph_name:"اسم المريض",lbl_age:"العمر",ph_age:"العمر بالسنوات",
 lbl_gender:"الجنس",choose:"-- اختر --",male:"ذكر",female:"أنثى",
 lbl_complaint:"الشكوى",ph_complaint:"اكتب الشكوى / الأعراض",ticket_number:"رقم التذكرة",time_label:"الوقت",print_footer:"وَإِذَا مَرِضْتُ فَهُوَ يَشْفِينِ",lbl_payment_method:"طريقة الدفع",payment_cash:"كاش",payment_transfer:"تحويل",lbl_amount:"المبلغ",ph_amount:"أدخل المبلغ بالأرقام",
 btn_reports:"التقارير",btn_lab:"المعمل",btn_cbc:"طباعة CBC",cbc_none:"لم يتم إدخال نتيجة للمريض",p_lab:"المعمل",btn_register:"تسجيل",btn_print:"طباعة",btn_register_print:"تسجيل وطباعة",btn_clear:"مسح الحقول",
 card_list:"المرضى المسجلين",ph_search:"ابحث بالاسم أو العمر أو الجنس أو الشكوى...",
 stats:"عدد المرضى: {n}",th_name:"الاسم",th_age:"العمر",th_gender:"الجنس",th_complaint:"الشكوى",th_date:"التاريخ",th_actions:"إجراءات",
 empty_none:"لا توجد بيانات مسجلة بعد",view_only:"عرض فقط",edit:"تعديل",del:"حذف",print:"طباعة",
 edit_title:"تعديل بيانات المريض",save_edit:"حفظ التعديل",cancel:"إلغاء",save:"حفظ",close:"إغلاق",
 print_preview:"معاينة الطباعة",print_now:"طباعة الآن",paper_sub:"بيانات المريض",
 users_title:"إدارة المستخدمين",add_user_title:"إضافة مستخدم جديد",lbl_display:"الاسم الظاهر",
 ph_username_new:"مثال: ahmed",ph_display:"مثال: أحمد",ph_password_new:"6 أحرف على الأقل",
 perms:"الصلاحيات",p_view:"عرض",p_add:"تسجيل",p_edit:"تعديل",p_delete:"حذف",p_print:"طباعة",
 btn_add_user:"إضافة المستخدم",you:"(أنت)",created:"أُنشئ",no_users:"لا يوجد مستخدمون",
 backup_title:"النسخ الاحتياطي",
 backup_hint:"يتم إنشاء نسخة احتياطية تلقائياً كل يوم مع كل حفظ، ويُحتفظ بآخر 30 نسخة. النسخ مشفّرة في مجلد backups.",
 backup_create:"إنشاء نسخة الآن",backup_none:"لا توجد نسخ احتياطية بعد",restore:"استعادة",size:"الحجم",
    
    
    
    
    
 pass_title:"تغيير كلمة المرور",pass_current:"كلمة المرور الحالية",pass_new:"كلمة المرور الجديدة",pass_confirm:"تأكيد كلمة المرور",
 last_edit:"آخر تعديل: ",theme_tip:"تبديل الوضع الليلي/النهاري",
 toast_saved:"تم حفظ بيانات المريض",toast_deleted:"تم حذف بيانات المريض",toast_updated:"تم تحديث البيانات",
 toast_perm:"تم تحديث صلاحيات {u}",toast_user_added:"تمت إضافة المستخدم {u}",toast_user_deleted:"تم حذف المستخدم",
 toast_backup:"تم إنشاء نسخة احتياطية",toast_restored:"تمت استعادة النسخة الاحتياطية",
 toast_pass:"تم تغيير كلمة المرور",toast_lang:"تم حفظ اللغة",toast_theme:"تم حفظ المظهر",
 confirm_del_patient:"هل أنت متأكد من حذف بيانات هذا المريض؟",
 confirm_del_user:"حذف المستخدم \"{u}\" نهائياً؟",
 confirm_restore:"استعادة هذه النسخة؟ سيتم استبدال البيانات الحالية.",
 warn_restored:"ملف البيانات كان معدّلاً من الخارج — تم استرجاع آخر نسخة احتياطية.",
 warn_tampered:"ملف البيانات تالف أو معدّل من الخارج. استخدم النسخ الاحتياطي للاستعادة.",
 e_generic:"حدث خطأ",e_login_required:"يجب تسجيل الدخول",e_admin_only:"هذه العملية للمدير فقط",
 e_perm_denied:"لا تملك صلاحية لهذه العملية",e_name_required:"الاسم مطلوب",
 e_not_found:"غير موجود",e_bad_credentials:"اسم المستخدم أو كلمة المرور غير صحيحة",
 e_inactive:"هذا الحساب موقوف — راجع المدير",e_user_exists:"اسم المستخدم موجود بالفعل",
 e_password_short:"كلمة المرور 6 أحرف على الأقل",e_username_required:"اسم المستخدم مطلوب",
 e_admin_locked:"لا يمكن تعديل أو حذف حساب المدير",e_need_name:"اكتب الاسم أولاً للطباعة",
 
 e_bad_pass:"كلمة المرور الحالية غير صحيحة",e_pass_mismatch:"كلمتا المرور غير متطابقتين",
 e_conn:"تعذّر الاتصال بالبرنامج"
},
en:{
 brand:"Alsheikh Berair Hospital",brand_sub:"Patient Records System",
 username:"Username",password:"Password",
 ph_username:"Username",ph_password:"Password",
 login:"Sign in",logging_in:"Signing in...",pw_show:"Show password",pw_hide:"Hide password",
 role_admin:"Admin",role_user:"User",
 btn_users:"Users",btn_backup:"Backups",btn_pass:"Password",btn_logout:"Sign out",
 btn_export:"Export CSV",header_sub:"Enter patient details — they are saved automatically and can be searched any time",
 card_add:"New patient",lbl_name:"Name *",ph_name:"Patient name",lbl_age:"Age",ph_age:"Age in years",
 lbl_gender:"Gender",choose:"-- Select --",male:"Male",female:"Female",
 lbl_complaint:"Complaint",ph_complaint:"Write the complaint / symptoms",ticket_number:"Ticket number",time_label:"Time",print_footer:"And when I am ill, it is He who cures me",lbl_payment_method:"Payment method",payment_cash:"Cash",payment_transfer:"Transfer",lbl_amount:"Amount",ph_amount:"Enter amount",
 btn_reports:"Reports",btn_lab:"Lab",btn_cbc:"Print CBC",cbc_none:"No lab result has been entered for this patient",p_lab:"Lab",btn_register:"Save",btn_print:"Print",btn_register_print:"Save & print",btn_clear:"Clear fields",
 card_list:"Registered patients",ph_search:"Search by name, age, gender or complaint...",
 stats:"Patients: {n}",th_name:"Name",th_age:"Age",th_gender:"Gender",th_complaint:"Complaint",th_date:"Date",th_actions:"Actions",
 empty_none:"No records yet",view_only:"View only",edit:"Edit",del:"Delete",print:"Print",
 edit_title:"Edit patient",save_edit:"Save changes",cancel:"Cancel",save:"Save",close:"Close",
 print_preview:"Print preview",print_now:"Print now",paper_sub:"Patient details",
 users_title:"User management",add_user_title:"Add new user",lbl_display:"Display name",
 ph_username_new:"e.g. ahmed",ph_display:"e.g. Ahmed",ph_password_new:"At least 6 characters",
 perms:"Permissions",p_view:"View",p_add:"Add",p_edit:"Edit",p_delete:"Delete",p_print:"Print",
 btn_add_user:"Add user",you:"(you)",created:"created",no_users:"No users",
 backup_title:"Backups",
 backup_hint:"A backup is created automatically every day on each save, and the last 30 are kept. Backups are encrypted in the backups folder.",
 backup_create:"Create backup now",backup_none:"No backups yet",restore:"Restore",size:"Size",
 pass_title:"Change password",pass_current:"Current password",pass_new:"New password",pass_confirm:"Confirm password",
 last_edit:"Last edit: ",theme_tip:"Toggle dark / light mode",
 toast_saved:"Patient saved",toast_deleted:"Patient deleted",toast_updated:"Record updated",
 toast_perm:"Permissions updated for {u}",toast_user_added:"User {u} added",toast_user_deleted:"User deleted",
 toast_backup:"Backup created",toast_restored:"Backup restored",
 toast_pass:"Password changed",toast_lang:"Language saved",toast_theme:"Theme saved",
 confirm_del_patient:"Delete this patient record?",
 confirm_del_user:"Delete user \"{u}\" permanently?",
 confirm_restore:"Restore this backup? Current data will be replaced.",
 warn_restored:"The data file was modified outside the app — the latest backup was restored.",
 warn_tampered:"The data file is corrupted or was modified outside the app. Use a backup to restore.",
 e_generic:"Something went wrong",e_login_required:"Please sign in",e_admin_only:"Admins only",
 e_perm_denied:"You do not have permission for this action",e_name_required:"Name is required",
 e_not_found:"Not found",e_bad_credentials:"Wrong username or password",
 e_inactive:"This account is disabled — contact the admin",e_user_exists:"Username already exists",
 e_password_short:"Password must be at least 6 characters",e_username_required:"Username is required",
 e_admin_locked:"The admin account cannot be edited or deleted",e_need_name:"Enter a name first to print",
 e_bad_pass:"Current password is incorrect",e_pass_mismatch:"Passwords do not match",
 e_conn:"Cannot reach the application"
}};

let LANG='ar',THEME='dark';
let ME=null,allPatients=[],viewPatients=[],editingId=null,USERS=[],BACKUPS=[];
const PERMS=["view","add","edit","delete","print","lab"];
const PERM_KEY={view:"p_view",add:"p_add",edit:"p_edit",delete:"p_delete",print:"p_print",lab:"p_lab"};

function t(k){const d=I18N[LANG]||I18N.ar;if(d[k]!==undefined)return d[k];return I18N.ar[k]!==undefined?I18N.ar[k]:k;}
function tf(k,rep){let s=t(k);Object.keys(rep||{}).forEach(function(x){s=s.split('{'+x+'}').join(rep[x]);});return s;}
function errMsg(j){if(j&&j.code&&I18N[LANG]&&I18N[LANG]['e_'+j.code]!==undefined)return t('e_'+j.code);return (j&&j.message)||t('e_generic');}
function genderLabel(v){
  if(!v)return '';
  const s=String(v).toLowerCase();
  if(v==='ذكر'||s==='male')return t('male');
  if(v==='أنثى'||s==='female')return t('female');
  return v;
}
function paymentLabel(v){return v==='cash'?t('payment_cash'):(v==='transfer'?t('payment_transfer'):(v||''));}

/* ==================== المظهر واللغة ==================== */
function applyTheme(){
  document.documentElement.setAttribute('data-theme',THEME);
  const b=document.getElementById('themeBtn');
  if(b) b.innerHTML=sv(THEME==='dark'?'sun':'moon',18);
}
function applyI18n(){
  document.documentElement.lang=LANG;
  document.documentElement.dir=(LANG==='ar')?'rtl':'ltr';
  document.title=t('brand');
  document.querySelectorAll('[data-i18n]').forEach(function(el){el.textContent=t(el.getAttribute('data-i18n'));});
  document.querySelectorAll('[data-i18n-ph]').forEach(function(el){el.setAttribute('placeholder',t(el.getAttribute('data-i18n-ph')));});
  document.querySelectorAll('[data-i18n-title]').forEach(function(el){el.setAttribute('title',t(el.getAttribute('data-i18n-title')));});
  document.getElementById('langAr').classList.toggle('active',LANG==='ar');
  document.getElementById('langEn').classList.toggle('active',LANG==='en');
  if(ME) applyPermissions();
  renderTable(viewPatients);
  if(USERS.length) renderUsers();
  if(BACKUPS.length) renderBackups();
  if(LAST_EDIT) renderLastEdit();
}
function savePrefs(){
  try{localStorage.setItem('pm_prefs',JSON.stringify({lang:LANG,theme:THEME}));}catch(e){}
  fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({lang:LANG,theme:THEME})}).catch(function(){});
}
function setLang(l){
  if(l===LANG)return;
  LANG=l;applyI18n();savePrefs();
}
function toggleTheme(){
  THEME=(THEME==='dark')?'light':'dark';applyTheme();savePrefs();
}

/* ==================== أدوات ==================== */
function esc(s){if(s===null||s===undefined)return'';return String(s).replace(/[&<>"']/g,function(m){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m];});}
function msgBox(text,title){
  var o=document.getElementById('mbOverlay');
  if(!o){
    o=document.createElement('div');o.id='mbOverlay';
    o.innerHTML='<div class="mb-box"><div class="mb-icon">&#9888;</div><div class="mb-title"></div><div class="mb-text"></div><button class="mb-ok" type="button">حسناً</button></div>';
    document.body.appendChild(o);
    var close=function(){o.style.display='none';};
    o.querySelector('.mb-ok').onclick=close;
    o.addEventListener('click',function(e){if(e.target===o)close();});
    document.addEventListener('keydown',function(e){if(o.style.display==='flex'&&(e.key==='Escape'||e.key==='Enter')){e.preventDefault();close();}});
  }
  o.querySelector('.mb-title').textContent=title||'تنبيه';
  o.querySelector('.mb-text').textContent=String(text||'');
  o.style.display='flex';
  setTimeout(function(){var b=o.querySelector('.mb-ok');if(b)b.focus();},50);
}
function showToast(m,e){if(e){msgBox(m);return;}const t2=document.getElementById('toast');t2.textContent=m;t2.className='toast show'+(e?' error':'');setTimeout(function(){t2.className='toast';},3400);}
async function api(url,opts){
  opts=opts||{};
  const r=await fetch(url,opts);
  if(r.status===401){showLogin();throw new Error('unauth');}
  let j={};
  try{j=await r.json();}catch(e){j={status:'error',code:'generic'};}
  j._code=r.status;
  return j;
}

/* ==================== الدخول ==================== */
function showLogin(){
  ME=null;
  document.getElementById('appView').classList.remove('show');
  document.getElementById('loginView').classList.add('show');
  const pi=document.getElementById('loginPass');
  pi.value='';pi.type='password';
  const pe=document.getElementById('pwEye');
  if(pe){pe.innerHTML=sv('eye',16);pe.setAttribute('aria-pressed','false');}
}
function showApp(){
  document.getElementById('loginView').classList.remove('show');
  document.getElementById('appView').classList.add('show');
}
async function doLogin(){
  const u=document.getElementById('loginUser').value.trim();
  const p=document.getElementById('loginPass').value;
  const err=document.getElementById('loginError');
  const btn=document.getElementById('loginBtn');
  err.textContent='';
  if(!u||!p){err.textContent=t('e_login_required');return;}
  btn.disabled=true;btn.innerHTML=sv('login',16)+'<span data-i18n="logging_in">'+t('logging_in')+'</span>';
  try{
    const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:u,password:p})});
    const j=await r.json();
    if(j.status==='ok'){
      ME=j.user;
      applyPermissions();
      showApp();
      await loadPatients();
    }else{
      err.textContent=errMsg(j);
    }
  }catch(e){
    err.textContent=t('e_conn');
  }finally{
    btn.disabled=false;btn.innerHTML=sv('login',16)+'<span data-i18n="login">'+t('login')+'</span>';
  }
}
async function doLogout(){
  try{await fetch('/api/logout',{method:'POST'});}catch(e){}
  allPatients=[];viewPatients=[];
  showLogin();
}

/* ==================== الصلاحيات ==================== */
function can(p){return !!(ME&&ME.perms&&ME.perms[p]);}
function isAdmin(){return !!(ME&&ME.role==='admin');}
/* تعيين عرض عنصر بأمان - ما ينهار لو العنصر غير موجود */
function setDisp(id,val){const e=document.getElementById(id);if(e)e.style.display=val;}

function applyPermissions(){
  if(!ME)return;
  const u=document.getElementById('topUserName');
  if(u)u.textContent=ME.name||ME.username;
  const badge=document.getElementById('topUserRole');
  if(badge){
    if(isAdmin()){badge.textContent=t('role_admin');badge.className='role-badge role-admin';}
    else{badge.textContent=t('role_user');badge.className='role-badge role-user';}
  }
  setDisp('btnUsers',isAdmin()?'inline-flex':'none');
  setDisp('btnBackup',isAdmin()?'inline-flex':'none');
  setDisp('btnPass','inline-flex');
  setDisp('btnExport',isAdmin()?'inline-flex':'none');
  setDisp('btnCbcLab',can('lab')?'inline-flex':'none');
  setDisp('addCard',can('add')?'block':'none');
}

/* ==================== آخر تعديل ==================== */
let LAST_EDIT='';
function renderLastEdit(){
  const el=document.getElementById('lastEdit');
  el.innerHTML=LAST_EDIT?(esc(t('last_edit'))+'<span dir="ltr" style="display:inline-block">'+esc(LAST_EDIT)+'</span>'):'';
}
async function loadSettings(){
  try{
    const r=await fetch('/api/settings');
    const j=await r.json();
    if(j&&j.settings){
      if(j.settings.lang==='ar'||j.settings.lang==='en')LANG=j.settings.lang;
      if(j.settings.theme==='dark'||j.settings.theme==='light')THEME=j.settings.theme;
      LAST_EDIT=j.settings.last_edit||'';
    }
  }catch(e){}
  applyTheme();applyI18n();
}

/* ==================== المرضى ==================== */
async function loadPatients(){
  try{
    const j=await api('/api/patients');
    allPatients=j.data||[];
    document.getElementById('ticketNumber').value=j.next_ticket_number||'';
    viewPatients=allPatients;
    renderTable(viewPatients);
    if(j.last_edit){LAST_EDIT=j.last_edit;renderLastEdit();}
    if(j.warning==='restored')showToast(t('warn_restored'),true);
    else if(j.warning==='tampered')showToast(t('warn_tampered'),true);
  }catch(e){}
}
async function registerAndPrint(){
  const n=document.getElementById('name').value.trim();
  const a=document.getElementById('age').value.trim();
  const g=document.getElementById('gender').value;
  const c=document.getElementById('complaint').value.trim();
  const pm=document.getElementById('paymentMethod').value;
  const amount=document.getElementById('amount').value.trim();
  if(!n){showToast(t('e_name_required'),true);return;}
  try{
    const j=await api('/api/add',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:n,age:a,gender:g,complaint:c,payment_method:pm,amount:amount})});
    if(j.status==='ok'){
      showToast(t('toast_saved'));
      if(j.last_edit){LAST_EDIT=j.last_edit;renderLastEdit();}
      loadPatients();
      buildPrintCard(j.data||{name:n,age:a,gender:g,complaint:c,payment_method:pm,amount:amount,date:''});
      document.getElementById('printModal').classList.add('show');
      setTimeout(function(){window.print();},150);
      clearForm();
    }else showToast(errMsg(j),true);
  }catch(e){}
}
function setListVisible(v){const b=document.getElementById('listBody');if(b)b.style.display=v?'block':'none';}
async function searchPatients(){
  const q=document.getElementById('searchInput').value.trim();
  setListVisible(!!q);
  if(!q){viewPatients=allPatients;renderTable(viewPatients);return;}
  try{
    const j=await api('/api/search?q='+encodeURIComponent(q));
    viewPatients=j.data||[];
    renderTable(viewPatients);
  }catch(e){}
}
function renderTable(p){
  const tb=document.getElementById('patientTable');
  const st=document.getElementById('stats');
  const em=document.getElementById('emptyMsg');
  if(!p||!p.length){
    tb.innerHTML='';st.textContent=tf('stats',{n:0});em.style.display='block';return;
  }
  em.style.display='none';
  st.textContent=tf('stats',{n:p.length});
  tb.innerHTML=p.map(function(x){
    let acts='';
    if(can('edit'))acts+='<button class="btn btn-sm btn-warn" onclick="openEdit('+x.id+')">'+sv('pencil',14)+esc(t('edit'))+'</button> ';
    if(can('delete'))acts+='<button class="btn btn-sm btn-del" onclick="del('+x.id+')">'+sv('trash',14)+esc(t('del'))+'</button> ';
    if(can('print'))acts+='<button class="btn btn-sm btn-ok" onclick="printPatient('+x.id+')">'+sv('printer',14)+esc(t('print'))+'</button>';
    if(can('print'))acts+=' <button class="btn btn-sm '+(x.cbc?'btn-ok':'btn-off')+'" onclick="printCbc('+x.id+')">'+sv('printer',14)+esc(t('btn_cbc'))+'</button>';
    if(!acts)acts='<span style="color:var(--mute);font-size:13px">'+esc(t('view_only'))+'</span>';
    return '<tr><td>'+esc(x.ticket_label||x.ticket_no||x.id)+'</td><td>'+esc(x.name)+'</td><td>'+esc(x.age)+'</td><td>'+esc(genderLabel(x.gender))+'</td><td>'+esc(x.complaint||'')+'</td><td>'+esc(paymentLabel(x.payment_method))+'</td><td>'+esc(x.amount||'')+'</td><td style="font-size:13px;color:var(--mute)" dir="ltr">'+esc(x.date)+'</td><td>'+acts+'</td></tr>';
  }).join('');
}
async function del(id){
  if(!confirm(t('confirm_del_patient')))return;
  try{
    const j=await api('/api/delete/'+id,{method:'POST'});
    if(j.status==='ok'){showToast(t('toast_deleted'));if(j.last_edit){LAST_EDIT=j.last_edit;renderLastEdit();}loadPatients();}
    else showToast(errMsg(j),true);
  }catch(e){}
}
function openEdit(id){
  const p=allPatients.find(function(x){return x.id===id;});
  if(!p)return;
  editingId=id;
  document.getElementById('editName').value=p.name;
  document.getElementById('editAge').value=p.age;
  document.getElementById('editGender').value=p.gender;
  document.getElementById('editComplaint').value=p.complaint||'';
  document.getElementById('editPaymentMethod').value=p.payment_method||'';
  document.getElementById('editAmount').value=p.amount||'';
  document.getElementById('editModal').classList.add('show');
}
async function saveEdit(){
  if(editingId===null)return;
  const n=document.getElementById('editName').value.trim();
  if(!n){showToast(t('e_name_required'),true);return;}
  try{
    const j=await api('/api/update/'+editingId,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
      name:n,
      age:document.getElementById('editAge').value.trim(),
      gender:document.getElementById('editGender').value,
      complaint:document.getElementById('editComplaint').value.trim(),
      payment_method:document.getElementById('editPaymentMethod').value,
      amount:document.getElementById('editAmount').value.trim()
    })});
    if(j.status==='ok'){showToast(t('toast_updated'));closeModal();if(j.last_edit){LAST_EDIT=j.last_edit;renderLastEdit();}loadPatients();}
    else showToast(errMsg(j),true);
  }catch(e){}
}
function closeModal(){document.getElementById('editModal').classList.remove('show');editingId=null;}
function clearForm(){
  document.getElementById('name').value='';
  document.getElementById('age').value='';
  document.getElementById('gender').value='';
  document.getElementById('complaint').value='';
  document.getElementById('paymentMethod').value='';
  document.getElementById('amount').value='';
}

/* ==================== الطباعة ==================== */
var PRINT_COPIES=1;
function buildPrintCard(p){
  const pa=document.getElementById('printArea');
  pa.setAttribute('dir',LANG==='ar'?'rtl':'ltr');
  const now=new Date();
  const dateText=now.toLocaleDateString(LANG==='ar'?'ar':'en-GB');
  const timeText=now.toLocaleTimeString(LANG==='ar'?'ar':'en-GB',{hour:'2-digit',minute:'2-digit'});
  const one='<div class="ph-copy">'+
    '<div class="ph-title">'+esc(t('brand'))+'</div>'+
    '<div class="ph-datetime"><div>'+esc(t('th_date'))+': '+esc(dateText)+'</div><div>'+esc(t('time_label'))+': '+esc(timeText)+'</div></div>'+
    '<div class="ph-ticket"><div class="ph-ticket-lbl">'+esc(t('ticket_number'))+'</div><div class="ph-ticket-num">'+esc(p.ticket_label||p.ticket_no||p.id||'')+'</div></div>'+
    '<div class="ph-patient"><table>'+
    '<tr><th>'+esc(t('lbl_name').replace(' *',''))+'</th><td>'+esc(p.name)+'</td></tr>'+
    '<tr><th>'+esc(t('lbl_age'))+'</th><td>'+esc(p.age)+'</td></tr>'+
    '<tr><th>'+esc(t('lbl_gender'))+'</th><td>'+esc(genderLabel(p.gender))+'</td></tr>'+
    '<tr><th>'+esc(t('lbl_complaint'))+'</th><td>'+esc(p.complaint||'')+'</td></tr>'+
    '<tr><th>'+esc(t('lbl_payment_method'))+'</th><td>'+esc(paymentLabel(p.payment_method))+'</td></tr>'+
    '<tr><th>'+esc(t('lbl_amount'))+'</th><td>'+esc(p.amount||'')+'</td></tr>'+
    '</table></div>'+
    '<div class="ph-footer">{ '+esc(t('print_footer'))+' }</div>'+
    '</div>';
  pa.innerHTML=new Array(PRINT_COPIES+1).join(one);
}
function printPatient(id){
  const p=allPatients.find(function(x){return x.id===id;});
  if(!p)return;
  buildPrintCard(p);
  document.getElementById('printModal').classList.add('show');
}
function printForm(){
  const n=document.getElementById('name').value.trim();
  if(!n){showToast(t('e_need_name'),true);return;}
  const now=new Date();
  const d=now.getFullYear()+'-'+String(now.getMonth()+1).padStart(2,'0')+'-'+String(now.getDate()).padStart(2,'0')+' '+String(now.getHours()).padStart(2,'0')+':'+String(now.getMinutes()).padStart(2,'0');
  buildPrintCard({
    name:n,
    age:document.getElementById('age').value.trim(),
    gender:document.getElementById('gender').value,
    complaint:document.getElementById('complaint').value.trim(),
    payment_method:document.getElementById('paymentMethod').value,
    amount:document.getElementById('amount').value.trim(),
    date:d
  });
  document.getElementById('printModal').classList.add('show');
}
function printCbc(id){
  const p=allPatients.find(function(x){return x.id===id;});
  if(!p)return;
  if(!p.cbc){showToast(t('cbc_none'),true);return;}
  window.open('/cbc-print?id='+id,'_blank');
}
async function refreshCbcState(){
  try{
    if(!ME||!can('view')||document.hidden)return;
    if(document.getElementById('searchInput').value.trim())return;
    const j=await api('/api/patients');
    if(!j||j.status!=='ok')return;
    const sig=function(a){return a.map(function(x){return x.id+':'+(x.cbc?x.cbc.saved_at:'');}).join('|');};
    if(sig(j.data||[])!==sig(allPatients)){allPatients=j.data||[];viewPatients=allPatients;renderTable(viewPatients);}
  }catch(e){}
}
setInterval(refreshCbcState,15000);
function doPrint(){window.print();}
function closePrint(){document.getElementById('printModal').classList.remove('show');}

/* ==================== إدارة المستخدمين ==================== */
function openUsers(){
  if(!isAdmin())return;
  document.getElementById('usersModal').classList.add('show');
  loadUsers();
}
function closeUsers(){document.getElementById('usersModal').classList.remove('show');}
async function loadUsers(){
  try{
    const j=await api('/api/users');
    USERS=j.data||[];
    renderUsers();
  }catch(e){}
}
function renderUsers(){
  const box=document.getElementById('usersList');
  if(!USERS.length){box.innerHTML='<div class="empty-msg">'+esc(t('no_users'))+'</div>';return;}
  box.innerHTML=USERS.map(function(u){
    const perms=PERMS.map(function(p){
      const checked=(u.perms&&u.perms[p])?'checked':'';
      const dis=(u.role==='admin')?'disabled':'';
      return '<label class="perm-item"><input type="checkbox" data-u="'+esc(u.username)+'" data-p="'+p+'" '+checked+' '+dis+' onchange="togglePerm(this)"> '+esc(t(PERM_KEY[p]))+'</label>';
    }).join('');
    const isSelf=(u.username===ME.username);
    const badge=(u.role==='admin')?'<span class="role-badge role-admin" style="margin-inline-start:6px">'+esc(t('role_admin'))+'</span>':'';
    const delBtn=isSelf?'<span class="user-meta">'+esc(t('you'))+'</span>':'<button class="btn btn-sm btn-del" onclick="deleteUser(&quot;'+esc(u.username)+'&quot;)">'+sv('trash',14)+esc(t('del'))+'</button>';
    return '<div class="user-row">'+
      '<div class="user-row-head">'+
        '<div><div class="user-name">'+esc(u.name)+badge+'</div>'+
        '<div class="user-meta">@'+esc(u.username)+' · '+esc(t('created'))+' '+esc(u.created||'-')+'</div></div>'+
        '<div>'+delBtn+'</div>'+
      '</div>'+
      '<div class="perm-list">'+perms+'</div>'+
      '</div>';
  }).join('');
}
async function togglePerm(cb){
  const username=cb.getAttribute('data-u');
  const perms={};
  document.querySelectorAll('#usersList input[data-u="'+username+'"]').forEach(function(x){perms[x.getAttribute('data-p')]=x.checked;});
  try{
    const j=await api('/api/users/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:username,perms:perms})});
    if(j.status==='ok'){showToast(tf('toast_perm',{u:username}));await loadUsers();}
    else showToast(errMsg(j),true);
  }catch(e){}
}
async function addUser(){
  const username=document.getElementById('newUsername').value.trim();
  const name=document.getElementById('newDisplayName').value.trim();
  const password=document.getElementById('newPassword').value;
  if(!username){showToast(t('e_username_required'),true);return;}
  if(password.length<6){showToast(t('e_password_short'),true);return;}
  const perms={};
  document.querySelectorAll('#newPerms input[data-perm]').forEach(function(x){perms[x.getAttribute('data-perm')]=x.checked;});
  try{
    const j=await api('/api/users',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:username,name:name||username,password:password,perms:perms})});
    if(j.status==='ok'){
      showToast(tf('toast_user_added',{u:username}));
      document.getElementById('newUsername').value='';
      document.getElementById('newDisplayName').value='';
      document.getElementById('newPassword').value='';
      document.querySelectorAll('#newPerms input[data-perm]').forEach(function(x){x.checked=(x.getAttribute('data-perm')==='view');});
      await loadUsers();
    }else showToast(errMsg(j),true);
  }catch(e){}
}
async function deleteUser(username){
  if(!confirm(tf('confirm_del_user',{u:username})))return;
  try{
    const j=await api('/api/users/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:username})});
    if(j.status==='ok'){showToast(t('toast_user_deleted'));await loadUsers();}
    else showToast(errMsg(j),true);
  }catch(e){}
}

/* ==================== النسخ الاحتياطي ==================== */
function openBackup(){
  if(!isAdmin())return;
  document.getElementById('backupModal').classList.add('show');
  loadBackups();
}
function closeBackup(){document.getElementById('backupModal').classList.remove('show');}
async function loadBackups(){
  try{
    const j=await api('/api/backups');
    BACKUPS=j.data||[];
    renderBackups();
  }catch(e){}
}
function renderBackups(){
  const box=document.getElementById('backupList');
  if(!BACKUPS.length){box.innerHTML='<div class="empty-msg">'+esc(t('backup_none'))+'</div>';return;}
  box.innerHTML=BACKUPS.map(function(b){
    const kb=Math.max(1,Math.round(b.size/1024));
    return '<div class="bk-row"><div><div class="bk-name">'+esc(b.name)+'</div>'+
      '<div class="bk-meta">'+esc(b.time)+' · '+esc(t('size'))+' '+kb+' KB</div></div>'+
      '<button class="btn btn-sm btn-warn" onclick="restoreBackup(&quot;'+esc(b.name)+'&quot;)">'+sv('restore',14)+esc(t('restore'))+'</button></div>';
  }).join('');
}
async function createBackup(){
  try{
    const j=await api('/api/backups/create',{method:'POST'});
    if(j.status==='ok'){showToast(t('toast_backup'));await loadBackups();}
    else showToast(errMsg(j),true);
  }catch(e){}
}
async function restoreBackup(name){
  if(!confirm(t('confirm_restore')))return;
  try{
    const j=await api('/api/backups/restore',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:name})});
    if(j.status==='ok'){showToast(t('toast_restored'));closeBackup();loadPatients();}
    else showToast(errMsg(j),true);
  }catch(e){}
}
async function exportCsv(){
  window.location.href='/api/export.csv?lang='+LANG;
}

/* ==================== كلمة المرور ==================== */
function openPass(){
  document.getElementById('passCur').value='';
  document.getElementById('passNew').value='';
  document.getElementById('passConf').value='';
  document.getElementById('passModal').classList.add('show');
}
function closePass(){document.getElementById('passModal').classList.remove('show');}
async function savePassword(){
  const cur=document.getElementById('passCur').value;
  const nw=document.getElementById('passNew').value;
  const cf=document.getElementById('passConf').value;
  if(nw.length<6){showToast(t('e_password_short'),true);return;}
  if(nw!==cf){showToast(t('e_pass_mismatch'),true);return;}
  try{
    const j=await api('/api/password',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({current:cur,new:nw})});
    if(j.status==='ok'){showToast(t('toast_pass'));closePass();}
    else showToast(errMsg(j),true);
  }catch(e){}
}

/* ==================== بدء التشغيل ==================== */
async function boot(){
  await loadSettings();
  try{
    const r=await fetch('/api/me');
    if(r.status===200){
      const j=await r.json();
      ME=j.user;
      applyPermissions();
      showApp();
      await loadPatients();
      return;
    }
  }catch(e){}
  showLogin();
}
document.addEventListener('DOMContentLoaded',function(){
  document.getElementById('loginPass').addEventListener('keydown',function(e){if(e.key==='Enter')doLogin();});
  document.getElementById('loginUser').addEventListener('keydown',function(e){if(e.key==='Enter')document.getElementById('loginPass').focus();});
  boot();
});
</script>
</body>
</html>"""


# ---------- CBC (المعمل) ----------
def _cbc(key, label, unit, group, lo, hi, m=None, f=None):
    d = {"key": key, "label": label, "unit": unit, "group": group, "lo": lo, "hi": hi, "kind": "num"}
    if m:
        d["lo_m"], d["hi_m"] = m
    if f:
        d["lo_f"], d["hi_f"] = f
    return d


# General adult reference ranges. Confirm with the lab / the analyzer's own ranges.
CBC_FIELDS = [
    _cbc("WBC", "WBC", "10³/µL", "wbc", 4.0, 10.0),
    _cbc("LYM_N", "Lymph#", "10³/µL", "wbc", 0.8, 4.0),
    _cbc("MID_N", "Mid#", "10³/µL", "wbc", 0.1, 1.5),
    _cbc("GRA_N", "Gran#", "10³/µL", "wbc", 2.0, 7.0),
    _cbc("LYM_P", "Lymph%", "%", "wbc", 20.0, 40.0),
    _cbc("MID_P", "Mid%", "%", "wbc", 3.0, 15.0),
    _cbc("GRA_P", "Gran%", "%", "wbc", 50.0, 70.0),
    _cbc("RBC", "RBC", "10⁶/µL", "rbc", 4.0, 5.5, m=(4.5, 5.5), f=(4.0, 5.0)),
    _cbc("HGB", "HGB", "g/dL", "rbc", 12.0, 17.0, m=(13.0, 17.0), f=(12.0, 16.0)),
    _cbc("HCT", "HCT", "%", "rbc", 36.0, 54.0, m=(40.0, 54.0), f=(36.0, 48.0)),
    _cbc("MCV", "MCV", "fL", "rbc", 80.0, 100.0),
    _cbc("MCH", "MCH", "pg", "rbc", 27.0, 33.0),
    _cbc("MCHC", "MCHC", "g/dL", "rbc", 32.0, 36.0),
    _cbc("RDW_CV", "RDW-CV", "%", "rbc", 11.0, 16.0),
    _cbc("RDW_SD", "RDW-SD", "fL", "rbc", 37.0, 54.0),
    _cbc("PLT", "PLT", "10³/µL", "plt", 150.0, 450.0),
    _cbc("MPV", "MPV", "fL", "plt", 6.5, 12.0),
    _cbc("PDW", "PDW", "fL", "plt", 9.0, 17.0),
    _cbc("PCT", "PCT", "%", "plt", 0.108, 0.282),
    _cbc("PLCR", "P-LCR", "%", "plt", 11.0, 45.0),
    {"key": "MAL_RESULT", "label": "نتيجة الملاريا", "unit": "", "group": "mal", "lo": None, "hi": None, "kind": "text"},
    {"key": "MAL_SPECIES", "label": "نوع الطفيل", "unit": "", "group": "mal", "lo": None, "hi": None, "kind": "text"},
    {"key": "MAL_DENSITY", "label": "الكثافة", "unit": "", "group": "mal", "lo": None, "hi": None, "kind": "text"},
]
CBC_KIND = {f["key"]: f.get("kind", "num") for f in CBC_FIELDS}

_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def _digits_ascii(v):
    return str(v if v is not None else "").translate(_AR_DIGITS)


def normalize_ticket(raw):
    return _digits_ascii(raw).strip().upper().replace(" ", "")


def find_patient_by_ticket(patients, raw):
    s = normalize_ticket(raw)
    if not s:
        return None
    cands = [s]
    if s.isdigit():
        _, letter, _ = _ticket_state()
        cands = [s + letter, s]
    for c in cands:
        matches = [p for p in patients
                   if (p.get("ticket_label") or str(p.get("ticket_no", ""))).upper() == c]
        if matches:
            matches.sort(key=lambda p: (patient_day(p), p.get("id", 0)))
            return matches[-1]
    return None


def cbc_patient_view(p):
    return {
        "id": p.get("id"),
        "ticket": p.get("ticket_label") or str(p.get("ticket_no", "")),
        "name": p.get("name", ""),
        "age": p.get("age", ""),
        "gender": p.get("gender", ""),
        "date": p.get("date", ""),
        "day": patient_day(p),
        "cbc": p.get("cbc"),
    }


LAB_HTML = r"""<!DOCTYPE html>
<html lang="ar" dir="rtl" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>المعمل - نتائج CBC</title>
<style>
:root{--bg:#f4f6f9;--card:#fff;--text:#1d2433;--mute:#6b7488;--line:#e2e6ee;--accent:#1f7a5c;--head:#f0f3f8;--bad:#b42318;--badbg:#fdecea;--ok:#1f7a5c}
[data-theme=dark]{--bg:#0f141c;--card:#171e29;--text:#e8ecf3;--mute:#93a0b4;--line:#2a3445;--accent:#3fbf94;--head:#1f2836;--bad:#ff8a80;--badbg:#3a1f1f;--ok:#3fbf94}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:"Segoe UI",Tahoma,Arial,sans-serif;padding:20px}
.wrap{max-width:900px;margin:0 auto}
.top{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:16px}
.top h1{margin:0;font-size:24px}
.sub{color:var(--mute);font-size:13px;margin-top:2px}
.btn{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);background:var(--card);color:var(--text);border-radius:10px;padding:10px 18px;font-size:15px;font-family:inherit;cursor:pointer;text-decoration:none}
.btn:hover{border-color:var(--accent)}
.btn-primary{background:var(--accent);border-color:var(--accent);color:#fff}
.btn[disabled]{opacity:.45;cursor:not-allowed}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:16px}
.find{display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end}
.find label{display:block;font-size:13px;color:var(--mute);margin-bottom:4px}
.find input{background:var(--bg);color:var(--text);border:2px solid var(--line);border-radius:10px;padding:10px 14px;font-size:26px;font-weight:800;width:170px;text-transform:uppercase;text-align:center;font-family:inherit}
.find input:focus{outline:none;border-color:var(--accent)}
.pt{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.pt div small{display:block;color:var(--mute);font-size:12px}
.pt div b{font-size:17px}
.pt .tk b{font-size:30px;color:var(--accent)}
.note{margin-top:10px;padding:8px 12px;border-radius:10px;font-size:13px;background:var(--head)}
.note.warn{background:var(--badbg);color:var(--bad)}
table{width:100%;border-collapse:collapse}
th,td{padding:6px 8px;text-align:start;border-bottom:1px solid var(--line);font-size:14px}
th{background:var(--head)}
tr.grp td{background:var(--head);font-weight:800;color:var(--accent)}
td.u,td.r{color:var(--mute);font-size:13px;white-space:nowrap}
td.f{width:34px;text-align:center;font-weight:900;font-size:16px}
td.f.H,td.f.L{color:var(--bad)}
input.v{width:110px;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:7px 10px;font-size:16px;font-weight:700;text-align:center;font-family:inherit;direction:ltr}
input.v:focus{outline:none;border-color:var(--accent)}
input.v.out{border-color:var(--bad);background:var(--badbg)}
.actions{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}
#mbOverlay{position:fixed;inset:0;background:rgba(0,0,0,.45);display:none;align-items:center;justify-content:center;z-index:9999;padding:16px}
#mbOverlay .mb-box{background:var(--card,#fff);color:var(--text,#222);border-radius:14px;padding:22px 22px 18px;max-width:380px;width:100%;text-align:center;box-shadow:0 20px 50px -20px rgba(0,0,0,.6);border:1px solid var(--line,#e2e6ee)}
#mbOverlay .mb-icon{font-size:30px;line-height:1;margin-bottom:8px}
#mbOverlay .mb-title{font-weight:800;font-size:17px;margin-bottom:8px;color:#b42318}
#mbOverlay .mb-text{font-size:15px;margin-bottom:16px;line-height:1.7;white-space:pre-line}
#mbOverlay .mb-ok{padding:9px 30px;border:0;border-radius:10px;background:var(--accent,#1f7a5c);color:#fff;font-size:15px;cursor:pointer;font-family:inherit}
#toast{position:fixed;bottom:24px;left:50%;transform:translateX(-50%);background:#222;color:#fff;padding:10px 20px;border-radius:10px;font-size:14px;display:none;z-index:9}
#toast.err{background:#b42318}
.hide{display:none}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div>
      <h1>المعمل - نتائج CBC</h1>
      <div class="sub">مستشفى الشيخ برير الشيخ الصديق</div>
    </div>
    <a class="btn" href="/">← الرئيسية</a>
  </div>

  <div id="denied" class="card hide" style="text-align:center;color:var(--bad)">لا تملك صلاحية دخول صفحة المعمل. اطلب من المدير تفعيل صلاحية «المعمل» لحسابك.</div>

  <div id="main" class="hide">
    <div class="card">
      <div class="find">
        <div>
          <label for="tk">رقم التذكرة (مثال: 5B)</label>
          <input id="tk" type="text" autocomplete="off" autofocus maxlength="8">
        </div>
        <button class="btn btn-primary" id="btnFind">بحث</button>
      </div>
      <div id="ptBox" class="hide" style="margin-top:14px">
        <div class="pt">
          <div class="tk"><small>رقم التذكرة</small><b id="pTk"></b></div>
          <div><small>الاسم</small><b id="pName"></b></div>
          <div><small>العمر</small><b id="pAge"></b></div>
          <div><small>الجنس</small><b id="pGender"></b></div>
          <div><small>تاريخ التسجيل</small><b id="pDate" dir="ltr"></b></div>
        </div>
        <div id="pNote" class="note hide"></div>
      </div>
    </div>

    <div class="card hide" id="formCard">
      <table>
        <thead><tr><th>الفحص</th><th>النتيجة</th><th></th><th>الوحدة</th><th>المدى المرجعي</th></tr></thead>
        <tbody id="fieldsBody"></tbody>
      </table>
      <div class="actions">
        <button class="btn btn-primary" id="btnSave">💾 حفظ</button>
        <button class="btn" id="btnPrint">🖨 طباعة (الطابعة الحرارية)</button>
        <button class="btn" id="btnNew">مريض جديد</button>
      </div>
    </div>
  </div>
</div>
<div id="toast"></div>

<script>
var CUTOFF=22, FIELDS=[], PT=null, DIRTY=false;
var GROUPS={wbc:'كريات الدم البيضاء (WBC)',rbc:'كريات الدم الحمراء (RBC)',plt:'الصفائح الدموية (PLT)',mal:'الملاريا (Malaria) - يدوي'};
function $(id){return document.getElementById(id);}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function pad(n){return String(n).padStart(2,'0');}
function fmt(d){return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());}
function todayKey(){var n=new Date();var x=new Date(n.getFullYear(),n.getMonth(),n.getDate());if(n.getHours()>=CUTOFF)x.setDate(x.getDate()+1);return fmt(x);}
function msgBox(text,title){
  var o=document.getElementById('mbOverlay');
  if(!o){
    o=document.createElement('div');o.id='mbOverlay';
    o.innerHTML='<div class="mb-box"><div class="mb-icon">&#9888;</div><div class="mb-title"></div><div class="mb-text"></div><button class="mb-ok" type="button">حسناً</button></div>';
    document.body.appendChild(o);
    var close=function(){o.style.display='none';};
    o.querySelector('.mb-ok').onclick=close;
    o.addEventListener('click',function(e){if(e.target===o)close();});
    document.addEventListener('keydown',function(e){if(o.style.display==='flex'&&(e.key==='Escape'||e.key==='Enter')){e.preventDefault();close();}});
  }
  o.querySelector('.mb-title').textContent=title||'تنبيه';
  o.querySelector('.mb-text').textContent=String(text||'');
  o.style.display='flex';
  setTimeout(function(){var b=o.querySelector('.mb-ok');if(b)b.focus();},50);
}
function toast(m,err){if(err){msgBox(m);return;}var t=$('toast');t.textContent=m;t.className=err?'err':'';t.style.display='block';clearTimeout(toast.h);toast.h=setTimeout(function(){t.style.display='none';},3200);}
function digits(s){return String(s==null?'':s).replace(/[\u0660-\u0669]/g,function(c){return c.charCodeAt(0)-1632;});}
function numv(s){var x=parseFloat(digits(s).replace(',','.'));return isNaN(x)?null:x;}
function genderKind(g){g=String(g||'');if(/female|\u0623\u0646\u062b|\u0627\u0646\u062b/i.test(g))return 'f';if(/male|\u0630\u0643\u0631/i.test(g))return 'm';return '';}
function adult(){var a=numv(PT&&PT.age);return !(a!==null&&a<13);}
function rangeFor(f){var k=genderKind(PT&&PT.gender),lo=f.lo,hi=f.hi;
  if(k==='m'&&f.lo_m!=null){lo=f.lo_m;hi=f.hi_m;}
  if(k==='f'&&f.lo_f!=null){lo=f.lo_f;hi=f.hi_f;}
  return [lo,hi];}
function rangeText(f){if(!adult()||f.lo==null)return '-';var r=rangeFor(f);return r[0]+' - '+r[1];}
function flagFor(f,val){if(!PT||!adult()||f.lo==null)return '';var v=numv(val);if(v===null)return '';var r=rangeFor(f);return v<r[0]?'L':(v>r[1]?'H':'');}

function buildForm(){
  var html='',last='';
  FIELDS.forEach(function(f){
    if(f.group!==last){html+='<tr class="grp"><td colspan="5">'+esc(GROUPS[f.group]||f.group)+'</td></tr>';last=f.group;}
    html+='<tr data-k="'+esc(f.key)+'"><td><b>'+esc(f.label)+'</b></td>'+
      '<td><input class="v" type="text" '+(f.kind==='text'?'autocomplete="off" maxlength="40"':'inputmode="decimal" autocomplete="off" maxlength="12"')+' data-kind="'+esc(f.kind||'num')+'" data-key="'+esc(f.key)+'"'+(f.key==='MAL_RESULT'?' list="malList"':'')+'></td>'+
      '<td class="f"></td><td class="u">'+esc(f.unit)+'</td><td class="r"></td></tr>';
  });
  $('fieldsBody').innerHTML=html;
  if(!$('malList')){var dl=document.createElement('datalist');dl.id='malList';dl.innerHTML='<option value="سلبي"><option value="إيجابي"><option value="غير محدد">';document.body.appendChild(dl);}
  Array.prototype.forEach.call(document.querySelectorAll('input.v'),function(inp){
    inp.addEventListener('input',function(){
      var c=inp.getAttribute('data-kind')==='text'?inp.value:inp.value.replace(/[^0-9\u0660-\u0669.,<>+\-]/g,'');
      if(c!==inp.value)inp.value=c;
      DIRTY=true;refreshFlag(inp);
    });
    inp.addEventListener('keydown',function(e){
      if(e.key==='Enter'){e.preventDefault();var all=Array.prototype.slice.call(document.querySelectorAll('input.v'));var i=all.indexOf(inp);if(i<all.length-1)all[i+1].focus();else $('btnSave').focus();}
    });
  });
}
function refreshFlag(inp){
  var f=FIELDS.filter(function(x){return x.key===inp.getAttribute('data-key');})[0];
  var tr=inp.closest('tr'),cell=tr.querySelector('td.f'),fl=flagFor(f,inp.value);
  cell.textContent=fl;cell.className='f '+fl;inp.classList.toggle('out',!!fl);
}
function refreshAll(){
  Array.prototype.forEach.call(document.querySelectorAll('input.v'),function(inp){
    var f=FIELDS.filter(function(x){return x.key===inp.getAttribute('data-key');})[0];
    inp.closest('tr').querySelector('td.r').textContent=rangeText(f);
    refreshFlag(inp);
  });
}
function fillValues(c){
  var v=(c&&c.values)||{};
  Array.prototype.forEach.call(document.querySelectorAll('input.v'),function(inp){inp.value=v[inp.getAttribute('data-key')]||'';});
  DIRTY=false;refreshAll();
}
function showNote(){
  var n=$('pNote'),msgs=[],warn=false;
  if(PT.day&&PT.day!==todayKey()){msgs.push('تنبيه: هذا المريض مسجّل بتاريخ '+PT.day+' وليس اليوم.');warn=true;}
  if(PT.cbc){msgs.push('توجد نتيجة محفوظة ('+(PT.cbc.saved_at||'')+(PT.cbc.saved_by?' - '+PT.cbc.saved_by:'')+'). يمكنك تعديلها ثم الحفظ.');}
  if(!adult())msgs.push('عمر المريض أقل من 13 سنة: لا تُعرض حدود مرجعية ولا علامات H/L.');
  n.className='note'+(warn?' warn':'')+(msgs.length?'':' hide');n.innerHTML=msgs.map(esc).join('<br>');
}
function setPatient(p){
  PT=p;
  $('pTk').textContent=p.ticket;$('pName').textContent=p.name;$('pAge').textContent=p.age||'-';
  $('pGender').textContent=p.gender||'-';$('pDate').textContent=p.date||'';
  $('ptBox').classList.remove('hide');$('formCard').classList.remove('hide');
  showNote();fillValues(p.cbc);
  var first=document.querySelector('input.v');if(first)first.focus();
}
async function loadFields(){
  try{
    const j=await (await fetch('/api/lab/lookup?ticket=')).json();
    if(j.status==='ok'&&j.fields){FIELDS=j.fields;buildForm();refreshAll();}
    $('formCard').classList.remove('hide');
  }catch(e){}
}
async function find(){
  var q=$('tk').value.trim();
  if(!q){msgBox('اكتب رقم التذكرة أولاً ثم اضغط بحث.');return;}
  if(DIRTY&&!confirm('توجد تعديلات غير محفوظة. متابعة بدون حفظ؟'))return;
  try{
    var r=await fetch('/api/lab/lookup?ticket='+encodeURIComponent(q));
    if(r.status===401){location.href='/';return;}
    var j=await r.json();
    if(j.status!=='ok'){toast(j.message||'تعذّر البحث',true);return;}
    if(!FIELDS.length){FIELDS=j.fields||[];buildForm();}
    if(!j.patient){toast('لا يوجد مريض بهذا الرقم',true);return;}
    setPatient(j.patient);
  }catch(e){toast('تعذّر الاتصال بالسيرفر',true);}
}
function collect(){var v={};Array.prototype.forEach.call(document.querySelectorAll('input.v'),function(inp){var s=inp.value.trim();if(s)v[inp.getAttribute('data-key')]=digits(s);});return v;}
async function save(){
  if(!PT){msgBox('لم يتم اختيار مريض بعد.\nابحث عن المريض برقم التذكرة أولاً، ثم اكتب النتيجة واحفظ.');return false;}
  var v=collect();
  if(!Object.keys(v).length){toast('أدخل قيمة واحدة على الأقل',true);return false;}
  try{
    var r=await fetch('/api/lab/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:PT.id,values:v})});
    var j=await r.json();
    if(j.status!=='ok'){toast(j.message||'تعذّر الحفظ',true);return false;}
    PT.cbc=j.patient.cbc;DIRTY=false;showNote();fillValues(PT.cbc);
    toast('تم حفظ النتيجة');return true;
  }catch(e){toast('تعذّر الاتصال بالسيرفر',true);return false;}
}
async function printIt(){
  if(!PT){msgBox('لم يتم اختيار مريض بعد.\nابحث عن المريض برقم التذكرة أولاً ثم اضغط طباعة.');return;}
  if(DIRTY||!PT.cbc){var ok=await save();if(!ok)return;}
  window.open('/cbc-print?id='+PT.id,'_blank');
}
function reset(){
  if(DIRTY&&!confirm('توجد تعديلات غير محفوظة. متابعة بدون حفظ؟'))return;
  PT=null;DIRTY=false;$('tk').value='';$('ptBox').classList.add('hide');$('formCard').classList.add('hide');$('tk').focus();
}
$('btnFind').onclick=find;
$('tk').addEventListener('keydown',function(e){if(e.key==='Enter'){e.preventDefault();find();}});
$('btnSave').onclick=save;$('btnPrint').onclick=printIt;$('btnNew').onclick=reset;
window.addEventListener('beforeunload',function(e){if(DIRTY){e.preventDefault();e.returnValue='';}});

(async function init(){
  try{var s=await (await fetch('/api/settings')).json();if(s&&s.settings&&s.settings.theme)document.documentElement.setAttribute('data-theme',s.settings.theme);}catch(e){}
  try{
    var r=await fetch('/api/me');
    if(r.status===401){location.href='/';return;}
    var j=await r.json(),u=j.user||{};
    if(u.role==='admin'||(u.perms&&u.perms.lab)){$('main').classList.remove('hide');loadFields();$('tk').focus();}
    else $('denied').classList.remove('hide');
  }catch(e){$('denied').classList.remove('hide');}
})();
</script>
</body>
</html>
"""

CBC_PRINT_HTML = r"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>نتيجة CBC</title>
<style>
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{font-family:"Segoe UI",Tahoma,Arial,sans-serif;color:#000;background:#e9ecef}
.bar{display:flex;gap:8px;justify-content:center;padding:10px}
.bar button{padding:8px 18px;font-size:14px;border:1px solid #888;border-radius:8px;background:#fff;cursor:pointer;font-family:inherit}
#rcpt{width:76mm;margin:8px auto;background:#fff;padding:4mm 3mm;font-size:11px;line-height:1.35}
.c{text-align:center}
.h1{font-size:14px;font-weight:800}
.h2{font-size:12px;font-weight:700;margin-top:2px}
.tk{text-align:center;margin:4px 0 2px}
.tk small{display:block;font-size:11px;font-weight:700}
.tk b{font-size:40px;font-weight:900;line-height:1.05}
hr{border:0;border-top:1px dashed #000;margin:5px 0}
.pi div{display:flex;justify-content:space-between;gap:6px}
.pi b{font-weight:700}
table{width:100%;border-collapse:collapse}
th{font-size:10px;border-bottom:1px solid #000;padding:2px 1px;text-align:start}
td{padding:1.5px 1px;font-size:11px;vertical-align:baseline}
td.v{font-weight:800;font-size:12px;white-space:nowrap}
td.r{font-size:10px;white-space:nowrap}
td small{font-size:8.5px;color:#222}
tr.g td{font-weight:800;font-size:10px;border-top:1px solid #000;padding-top:4px}
.fl{font-weight:900}
.foot{font-size:10px;text-align:center;margin-top:4px}
.msg{text-align:center;padding:30px;font-size:16px}
@page{size:80mm auto;margin:0}
@media print{
  body{background:#fff}
  .bar{display:none!important}
  #rcpt{margin:0 auto;width:76mm;padding:3mm 2mm}
}
</style>
</head>
<body>
<div class="bar"><button onclick="window.print()">🖨 طباعة</button><button onclick="window.close()">إغلاق</button></div>
<div id="rcpt"><div class="msg">جارٍ التحميل...</div></div>
<script>
var GROUPS={wbc:'كريات الدم البيضاء WBC',rbc:'كريات الدم الحمراء RBC',plt:'الصفائح PLT',mal:'الملاريا Malaria'};
function $(id){return document.getElementById(id);}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function digits(s){return String(s==null?'':s).replace(/[\u0660-\u0669]/g,function(c){return c.charCodeAt(0)-1632;});}
function numv(s){var x=parseFloat(digits(s).replace(',','.'));return isNaN(x)?null:x;}
function genderKind(g){g=String(g||'');if(/female|\u0623\u0646\u062b|\u0627\u0646\u062b/i.test(g))return 'f';if(/male|\u0630\u0643\u0631/i.test(g))return 'm';return '';}
function genderText(g){var k=genderKind(g);return k==='m'?'ذكر':(k==='f'?'أنثى':(g||'-'));}
(async function(){
  var id=new URLSearchParams(location.search).get('id');
  var box=$('rcpt');
  try{
    var r=await fetch('/api/cbc/get?id='+encodeURIComponent(id||''));
    if(r.status===401){box.innerHTML='<div class="msg">يجب تسجيل الدخول أولاً</div>';return;}
    var j=await r.json();
    if(j.status!=='ok'){box.innerHTML='<div class="msg">'+esc(j.message||'تعذّر التحميل')+'</div>';return;}
    var p=j.patient,c=p.cbc;
    if(!c||!c.values){box.innerHTML='<div class="msg">لم يتم إدخال نتيجة للمريض</div>';return;}
    var age=numv(p.age),isAdult=!(age!==null&&age<13),k=genderKind(p.gender);
    var rows='',last='';
    j.fields.forEach(function(f){
      var val=c.values[f.key];
      if(val==null||val==='')return;
      if(f.group!==last){rows+='<tr class="g"><td colspan="3">'+esc(GROUPS[f.group]||f.group)+'</td></tr>';last=f.group;}
      var lo=f.lo,hi=f.hi;
      if(k==='m'&&f.lo_m!=null){lo=f.lo_m;hi=f.hi_m;}
      if(k==='f'&&f.lo_f!=null){lo=f.lo_f;hi=f.hi_f;}
      var v=numv(val),fl='';
      if(isAdult&&v!==null)fl=v<lo?'L':(v>hi?'H':'');
      rows+='<tr><td>'+esc(f.label)+' <small>'+esc(f.unit)+'</small></td><td class="v" dir="ltr">'+esc(val)+(fl?' <span class="fl">'+fl+'</span>':'')+'</td><td class="r" dir="ltr">'+(isAdult&&lo!=null?esc(lo+' - '+hi):'-')+'</td></tr>';
    });
    box.innerHTML=
      '<div class="c h1">مستشفى الشيخ برير الشيخ الصديق</div>'+
      '<div class="c h2">نتيجة فحص CBC</div><hr>'+
      '<div class="tk"><small>رقم التذكرة</small><b>'+esc(p.ticket)+'</b></div>'+
      '<div class="pi"><div><span>الاسم</span><b>'+esc(p.name)+'</b></div>'+
      '<div><span>العمر</span><b>'+esc(p.age||'-')+'</b></div>'+
      '<div><span>الجنس</span><b>'+esc(genderText(p.gender))+'</b></div>'+
      '<div><span>التاريخ</span><b dir="ltr">'+esc(c.saved_at||'')+'</b></div></div><hr>'+
      '<table><thead><tr><th>الفحص</th><th>النتيجة</th><th>المدى</th></tr></thead><tbody>'+rows+'</tbody></table><hr>'+
      '<div class="foot">'+(isAdult?'H = أعلى من المدى &nbsp; L = أقل من المدى':'لا توجد حدود مرجعية لمن هم دون 13 سنة')+'</div>'+
      (c.saved_by?'<div class="foot">الفني: '+esc(c.saved_by)+'</div>':'');
    setTimeout(function(){window.print();},350);
  }catch(e){box.innerHTML='<div class="msg">تعذّر الاتصال بالسيرفر</div>';}
})();
</script>
</body>
</html>
"""


REPORTS_HTML = r"""<!DOCTYPE html>
<html lang="ar" dir="rtl" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>التقارير - مستشفى الشيخ برير الشيخ الصديق</title>
<style>
:root{--bg:#f4f6f9;--card:#fff;--text:#1d2433;--mute:#6b7488;--line:#e2e6ee;--accent:#1f7a5c;--accent2:#e8f5ef;--warn:#b45309;--head:#f0f3f8}
[data-theme=dark]{--bg:#0f141c;--card:#171e29;--text:#e8ecf3;--mute:#93a0b4;--line:#2a3445;--accent:#3fbf94;--accent2:#14302a;--warn:#f0a94a;--head:#1f2836}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:"Segoe UI",Tahoma,Arial,sans-serif;padding:20px}
.wrap{max-width:1100px;margin:0 auto}
.top{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:16px}
.top h1{margin:0;font-size:24px}
.top .sub{color:var(--mute);font-size:13px;margin-top:2px}
.btn{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);background:var(--card);color:var(--text);border-radius:10px;padding:9px 16px;font-size:14px;font-family:inherit;cursor:pointer;text-decoration:none}
.btn:hover{border-color:var(--accent)}
.btn-primary{background:var(--accent);border-color:var(--accent);color:#fff}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:16px}
.filters{display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end}
.filters label{display:block;font-size:12px;color:var(--mute);margin-bottom:4px}
.filters input[type=date]{background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:14px;font-family:inherit}
.quick{display:flex;gap:6px;flex-wrap:wrap;margin-inline-start:auto}
.quick .btn{padding:7px 12px;font-size:13px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:16px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px}
.kpi .l{font-size:13px;color:var(--mute)}
.kpi .v{font-size:30px;font-weight:800;margin-top:4px;color:var(--accent)}
.kpi .s{font-size:12px;color:var(--mute);margin-top:2px}
h2{font-size:17px;margin:0 0 12px}
table{width:100%;border-collapse:collapse}
th,td{padding:8px 10px;text-align:start;border-bottom:1px solid var(--line);font-size:14px}
th{background:var(--head);font-weight:700}
tfoot td{font-weight:800;background:var(--head)}
.tw{overflow-x:auto}
.bars{display:flex;align-items:flex-end;gap:6px;height:140px;padding-top:8px}
.bar{flex:1;min-width:14px;display:flex;flex-direction:column;align-items:center;justify-content:flex-end;height:100%}
.bar i{display:block;width:100%;background:var(--accent);border-radius:5px 5px 0 0;min-height:2px}
.bar b{font-size:11px;margin-bottom:2px}
.bar span{font-size:10px;color:var(--mute);margin-top:4px;direction:ltr}
.empty{text-align:center;color:var(--mute);padding:24px}
.only-print{display:none}
@page{size:A4;margin:0}
@media print{
  body{background:#fff;color:#000;padding:12mm}
  .no-print{display:none!important}
  .only-print{display:block}
  .card,.kpi{border:1px solid #999;background:#fff;break-inside:avoid}
  .kpi .v{color:#000}
  th{background:#eee!important;-webkit-print-color-adjust:exact;print-color-adjust:exact}
  tfoot td{background:#eee!important;-webkit-print-color-adjust:exact;print-color-adjust:exact}
  .bar i{background:#555!important;-webkit-print-color-adjust:exact;print-color-adjust:exact}
  .kpis{grid-template-columns:repeat(4,1fr)}
  .tw{overflow:visible}
  tr{break-inside:avoid}
}
</style>
</head>
<body>
<div class="wrap">
  <div class="top no-print">
    <div>
      <h1>التقارير اليومية</h1>
      <div class="sub">مستشفى الشيخ برير الشيخ الصديق</div>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <button class="btn btn-primary" onclick="window.print()">🖨 طباعة التقرير</button>
      <a class="btn" href="/bankk">🧾 إيصالات بنكك وفوري</a>
      <a class="btn" href="/">← الرئيسية</a>
    </div>
  </div>

  <div class="card filters no-print">
    <div><label for="fFrom">من تاريخ</label><input type="date" id="fFrom"></div>
    <div><label for="fTo">إلى تاريخ</label><input type="date" id="fTo"></div>
    <button class="btn btn-primary" onclick="applyRange()">عرض</button>
    <div class="quick">
      <button class="btn" onclick="quick('today')">اليوم</button>
      <button class="btn" onclick="quick('yesterday')">أمس</button>
      <button class="btn" onclick="quick('week')">آخر 7 أيام</button>
      <button class="btn" onclick="quick('month')">هذا الشهر</button>
    </div>
  </div>

  <div class="only-print" style="text-align:center;margin-bottom:12px">
    <div style="font-size:22px;font-weight:800">مستشفى الشيخ برير الشيخ الصديق</div>
    <div id="pTitle" style="font-size:16px;margin-top:4px"></div>
    <div id="pStamp" style="font-size:12px;color:#444;margin-top:2px"></div>
  </div>

  <div id="rptTitle" class="no-print" style="font-weight:700;margin-bottom:10px"></div>

  <div class="kpis" id="kpis"></div>

  <div class="card" id="daysCard" style="display:none">
    <h2>ملخص الأيام</h2>
    <div class="bars" id="bars"></div>
    <div class="tw" style="margin-top:12px"><table>
      <thead><tr><th>اليوم</th><th>عدد المرضى</th><th>نقدي</th><th>تحويل</th><th>الإجمالي</th></tr></thead>
      <tbody id="daysBody"></tbody>
      <tfoot id="daysFoot"></tfoot>
    </table></div>
  </div>

  <div class="card">
    <h2>تفاصيل المرضى</h2>
    <div class="tw"><table>
      <thead><tr><th>رقم التذكرة</th><th>اليوم</th><th>الوقت</th><th>الاسم</th><th>العمر</th><th>الجنس</th><th>الشكوى</th><th>الدفع</th><th>المبلغ</th></tr></thead>
      <tbody id="rows"></tbody>
    </table></div>
    <div class="empty" id="emptyMsg" style="display:none">لا توجد بيانات في هذه الفترة</div>
  </div>
</div>

<script>
var CUTOFF=22; /* اليوم الجديد يبدأ الساعة 10 مساء */
var ALL=[];
function pad(n){return String(n).padStart(2,'0');}
function fmt(d){return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function todayKey(){var n=new Date();var x=new Date(n.getFullYear(),n.getMonth(),n.getDate());if(n.getHours()>=CUTOFF)x.setDate(x.getDate()+1);return fmt(x);}
function addDays(key,n){var p=key.split('-');var d=new Date(+p[0],+p[1]-1,+p[2]);d.setDate(d.getDate()+n);return fmt(d);}
function patientDay(p){
  if(p.day)return p.day;
  var m=/^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}))?/.exec(p.date||'');
  if(!m)return '';
  var x=new Date(+m[1],+m[2]-1,+m[3]);
  if(m[4]&&+m[4]>=CUTOFF)x.setDate(x.getDate()+1);
  return fmt(x);
}
function num(v){
  var s=String(v==null?'':v).replace(/[\u0660-\u0669]/g,function(c){return c.charCodeAt(0)-1632;}).replace(/[^\d.]/g,'');
  var n=parseFloat(s);return isNaN(n)?0:n;
}
function tk(p){return p.ticket_label||p.ticket_no||p.id;}
function money(n){return (Math.round(n*100)/100).toLocaleString('en-US');}
function payKind(p){return p.payment_method==='cash'?'cash':(p.payment_method==='transfer'?'transfer':'other');}
function payLabel(p){return p.payment_method==='cash'?'نقدي':(p.payment_method==='transfer'?'تحويل':(p.payment_method||''));}
function genderKind(g){g=String(g||'');if(/female|\u0623\u0646\u062b|\u0627\u0646\u062b/i.test(g))return 'f';if(/male|\u0630\u0643\u0631/i.test(g))return 'm';return '';}

function setRange(from,to){document.getElementById('fFrom').value=from;document.getElementById('fTo').value=to;applyRange();}
function quick(k){
  var t=todayKey();
  if(k==='today')setRange(t,t);
  else if(k==='yesterday'){var y=addDays(t,-1);setRange(y,y);}
  else if(k==='week')setRange(addDays(t,-6),t);
  else if(k==='month')setRange(t.slice(0,8)+'01',t);
}
function applyRange(){
  var from=document.getElementById('fFrom').value,to=document.getElementById('fTo').value;
  if(!from&&!to){var t=todayKey();from=to=t;}
  if(!from)from=to;if(!to)to=from;
  if(from>to){var x=from;from=to;to=x;}
  document.getElementById('fFrom').value=from;document.getElementById('fTo').value=to;
  render(from,to);
}
function kpi(l,v,s){return '<div class="kpi"><div class="l">'+l+'</div><div class="v">'+v+'</div>'+(s?'<div class="s">'+s+'</div>':'')+'</div>';}

function render(from,to){
  var list=ALL.filter(function(p){var d=patientDay(p);return d>=from&&d<=to;});
  list.sort(function(a,b){var da=patientDay(a),db=patientDay(b);if(da!==db)return da<db?-1:1;return (+a.ticket_no||+a.id||0)-(+b.ticket_no||+b.id||0);});
  var single=(from===to);
  var title=single?('تقرير يوم '+from):('تقرير من '+from+' إلى '+to);
  document.getElementById('rptTitle').textContent=title;
  document.getElementById('pTitle').textContent=title;
  document.getElementById('pStamp').textContent='تاريخ الطباعة: '+new Date().toLocaleString('en-GB');

  var tot={n:0,sum:0,cash:{n:0,s:0},tr:{n:0,s:0},oth:{n:0,s:0},m:0,f:0},days={};
  list.forEach(function(p){
    var a=num(p.amount),k=payKind(p),d=patientDay(p);
    tot.n++;tot.sum+=a;
    var slot=k==='cash'?tot.cash:(k==='transfer'?tot.tr:tot.oth);slot.n++;slot.s+=a;
    var g=genderKind(p.gender);if(g==='m')tot.m++;else if(g==='f')tot.f++;
    var o=days[d]||(days[d]={n:0,cash:0,tr:0,sum:0});
    o.n++;o.sum+=a;if(k==='cash')o.cash+=a;else if(k==='transfer')o.tr+=a;
  });

  var firstT=list.length?tk(list[0]):'-',lastT=list.length?tk(list[list.length-1]):'-';
  var k=kpi('عدد المرضى',tot.n,single?('من تذكرة '+esc(firstT)+' إلى '+esc(lastT)):'')
    +kpi('إجمالي المبالغ',money(tot.sum))
    +kpi('نقدي',money(tot.cash.s),tot.cash.n+' مريض')
    +kpi('تحويل',money(tot.tr.s),tot.tr.n+' مريض')
    +kpi('ذكور',tot.m)+kpi('إناث',tot.f);
  if(tot.oth.n)k+=kpi('طريقة أخرى / غير محددة',money(tot.oth.s),tot.oth.n+' مريض');
  document.getElementById('kpis').innerHTML=k;

  var keys=Object.keys(days).sort();
  var dc=document.getElementById('daysCard');
  if(!single&&keys.length){
    dc.style.display='block';
    var max=Math.max.apply(null,keys.map(function(d){return days[d].n;}))||1;
    document.getElementById('bars').innerHTML=keys.map(function(d){
      return '<div class="bar" title="'+esc(d)+'"><b>'+days[d].n+'</b><i style="height:'+Math.max(2,Math.round(days[d].n/max*100))+'px"></i><span>'+esc(d.slice(5))+'</span></div>';
    }).join('');
    document.getElementById('daysBody').innerHTML=keys.map(function(d){
      var o=days[d];return '<tr><td dir="ltr" style="text-align:right">'+esc(d)+'</td><td>'+o.n+'</td><td>'+money(o.cash)+'</td><td>'+money(o.tr)+'</td><td><b>'+money(o.sum)+'</b></td></tr>';
    }).join('');
    document.getElementById('daysFoot').innerHTML='<tr><td>الإجمالي</td><td>'+tot.n+'</td><td>'+money(tot.cash.s)+'</td><td>'+money(tot.tr.s)+'</td><td>'+money(tot.sum)+'</td></tr>';
  }else dc.style.display='none';

  document.getElementById('emptyMsg').style.display=list.length?'none':'block';
  document.getElementById('rows').innerHTML=list.map(function(p){
    return '<tr><td><b>'+esc(tk(p))+'</b></td><td dir="ltr" style="text-align:right">'+esc(patientDay(p))+'</td><td dir="ltr" style="text-align:right">'+esc(String(p.date||'').slice(11,16))+'</td><td>'+esc(p.name)+'</td><td>'+esc(p.age)+'</td><td>'+esc(p.gender)+'</td><td>'+esc(p.complaint||'')+'</td><td>'+esc(payLabel(p))+'</td><td>'+esc(p.amount||'')+'</td></tr>';
  }).join('');
}

async function init(){
  try{var s=await (await fetch('/api/settings')).json();if(s&&s.settings&&s.settings.theme)document.documentElement.setAttribute('data-theme',s.settings.theme);}catch(e){}
  try{
    var r=await fetch('/api/patients');
    if(r.status===401){location.href='/';return;}
    var j=await r.json();
    if(j.status!=='ok'){document.getElementById('rptTitle').textContent='لا تملك صلاحية عرض التقارير';return;}
    ALL=j.data||[];
  }catch(e){document.getElementById('rptTitle').textContent='تعذّر تحميل البيانات';return;}
  quick('today');
}
init();
</script>
</body>
</html>
"""


# ------------------------------------------------------------------
#  إيصالات بنكك / فوري — قراءة وحفظ وكشف الإيصالات المزورة
#  Bankk / Fawry receipts — read, save and detect fake receipts
# ------------------------------------------------------------------

RECEIPTS_FILE = os.path.join(APP_DIR, "receipts.json")
RECEIPTS_IMG_DIR = os.path.join(APP_DIR, "receipts")
RECEIPTS_LOCK = threading.Lock()
RECEIPT_BANKS = ("bankk", "fawry")
RECEIPT_STATUSES = ("pending", "verified", "rejected")
DEFAULT_RECEIPT_CONFIG = {"bankk_accounts": [], "fawry_accounts": [], "names": [], "max_age_days": 3}
RC_FIELDS = ["bank", "trx", "date_text", "from_account", "to_account", "to_name", "mobile",
             "comment", "amount", "expected_amount", "ticket", "note", "image_hash"]

# رقم العملية في بنكك يزيد مع الوقت. هذه نقاط حقيقية معروفة (تاريخ، رقم عملية)
# ويُضاف لها تلقائياً كل إيصال بنكك يتم تأكيده "وصل المبلغ لحسابي".
BANKK_TRX_ANCHORS = [
    ("2024-09-19 14:23:15", 20061371602),
    ("2026-11-10 21:18:34", 20376198515),
]
BANKK_TRX_RATE = 402000.0  # عدد العمليات في اليوم تقريباً — يُعاد حسابه من النقاط
FAKE_WORDS_LATIN = re.compile(r"\b(fake|test|testing|dummy|fraud)\b", re.I)
FAKE_WORDS_AR = ["وهمي", "مزور", "مزيف", "تجربة", "تجريبي", "غير حقيقي", "اختبار"]

_RC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_RC_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_RC_TASHKEEL = re.compile(r"[ً-ْٰـ]")


def load_receipts_store():
    store = {"config": dict(DEFAULT_RECEIPT_CONFIG), "receipts": []}
    if not os.path.exists(RECEIPTS_FILE):
        return store
    raw = _read_json(RECEIPTS_FILE)
    if raw is None:
        raise TamperError("unreadable")
    data = decrypt_store(raw)
    if isinstance(data, dict):
        cfg = data.get("config") or {}
        for k in DEFAULT_RECEIPT_CONFIG:
            if k in cfg:
                store["config"][k] = cfg[k]
        if isinstance(data.get("receipts"), list):
            store["receipts"] = data["receipts"]
    return store


def save_receipts_store(store):
    _atomic_write(RECEIPTS_FILE, json.dumps(encrypt_store(store), ensure_ascii=False))


def _rc_digits(v):
    return re.sub(r"\D", "", str(v or "").translate(_RC_DIGITS))


def _rc_amount(v):
    s = str(v or "").translate(_RC_DIGITS).replace("٫", ".")
    s = re.sub(r"[^\d.]", "", s)
    if s.count(".") > 1:
        s = s.replace(".", "", s.count(".") - 1)
    try:
        return float(s) if s else None
    except ValueError:
        return None


def _rc_parse_dt(text):
    s = str(text or "").translate(_RC_DIGITS)

    def mk(y, mo, d, h=0, mi=0, se=0):
        try:
            return datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(se or 0))
        except (ValueError, TypeError):
            return None

    t = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", s)
    hh = t.groups() if t else (0, 0, 0)
    m = re.search(r"(\d{1,2})\s*[-/ .]\s*([A-Za-z]{3})[A-Za-z]*\s*[-/ .]\s*(\d{4})", s)
    if m and m.group(2).lower()[:3] in _RC_MONTHS:
        return mk(m.group(3), _RC_MONTHS[m.group(2).lower()[:3]], m.group(1), *hh)
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return mk(m.group(1), m.group(2), m.group(3), *hh)
    m = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", s)
    if m:
        return mk(m.group(3), m.group(2), m.group(1), *hh)
    return None


def _rc_name_tokens(s):
    s = _RC_TASHKEEL.sub("", str(s or "").lower())
    s = re.sub("[أإآٱ]", "ا", s).replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي")
    s = re.sub(r"[\d_]", " ", s)
    s = re.sub(r"[^\w\s]", " ", s)
    return [w for w in s.split() if len(w) > 1]


def _rc_close(a, b):
    """نفس الكلمة أو فرق حرف واحد (أخطاء القراءة / الإملاء)"""
    if a == b:
        return True
    if min(len(a), len(b)) < 4 or abs(len(a) - len(b)) > 1:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1] <= 1


def _rc_name_score(receipt_name, my_name):
    mine = _rc_name_tokens(my_name)
    got = _rc_name_tokens(receipt_name)
    if not mine or not got:
        return 0.0
    hit = sum(1 for w in mine if any(_rc_close(w, g) for g in got))
    score = hit / float(len(mine))
    # الاسم الأول لازم يتطابق — الأسماء المشتركة (محمد، علي...) في باقي الاسم لا تكفي
    if not _rc_close(mine[0], got[0]):
        score = min(score, 0.3)
    return score


def _rc_acc_match(a, mine):
    a, m = _rc_digits(a), _rc_digits(mine)
    if not a or not m:
        return False
    if a == m:
        return True
    short, long_ = sorted((a, m), key=len)
    return len(short) >= 12 and long_.endswith(short)


def _rc_bankk_anchors(receipts, skip_id=None):
    pts = [(datetime.strptime(s, "%Y-%m-%d %H:%M:%S"), float(n)) for s, n in BANKK_TRX_ANCHORS]
    for r in receipts:
        if r.get("id") == skip_id or r.get("bank") != "bankk" or r.get("status") != "verified":
            continue
        dt, n = _rc_parse_dt(r.get("date_text")), _rc_digits(r.get("trx"))
        if dt and n and 10 <= len(n) <= 12:
            pts.append((dt, float(n)))
    pts.sort()
    return pts


def _rc_trx_deviation(dt, trx, pts):
    """كم يوماً يبعد رقم العملية عن الرقم المتوقع لهذا التاريخ. يرجع (الفرق بالأيام، المسموح)"""
    if not dt or not trx or not pts:
        return None
    rate = BANKK_TRX_RATE
    span = (pts[-1][0] - pts[0][0]).total_seconds() / 86400.0
    if len(pts) >= 2 and span >= 20 and pts[-1][1] > pts[0][1]:
        rate = (pts[-1][1] - pts[0][1]) / span
    before = [p for p in pts if p[0] <= dt]
    after = [p for p in pts if p[0] > dt]
    near = min(pts, key=lambda p: abs((p[0] - dt).total_seconds()))
    dist = abs((near[0] - dt).total_seconds()) / 86400.0
    if before and after:
        a, b = before[-1], after[0]
        seg = (b[0] - a[0]).total_seconds() / 86400.0
        if seg > 0 and b[1] > a[1]:
            rate = (b[1] - a[1]) / seg
            expected = a[1] + rate * (dt - a[0]).total_seconds() / 86400.0
            return (float(trx) - expected) / rate, 1.5 + 0.05 * dist
    expected = near[1] + rate * (dt - near[0]).total_seconds() / 86400.0
    return (float(trx) - expected) / rate, 1.5 + 0.05 * dist


def _rc_clean(body):
    rec = {k: str(body.get(k, "") or "").strip()[:300] for k in RC_FIELDS}
    if rec["bank"] not in RECEIPT_BANKS:
        rec["bank"] = "bankk"
    return rec


def _rc_decode_image(data_url):
    m = re.match(r"data:image/(jpeg|png|webp);base64,(.+)$", str(data_url or ""), re.S)
    if not m:
        return None, None
    try:
        raw = base64.b64decode(m.group(2))
    except Exception:
        return None, None
    if len(raw) > 8 * 1024 * 1024:
        return None, None
    return raw, ("jpg" if m.group(1) == "jpeg" else m.group(1))


def analyze_receipt(rec, store, skip_id=None):
    cfg = store["config"]
    others = [r for r in store["receipts"] if r.get("id") != skip_id]
    checks = []

    def add(level, key, ar, en):
        checks.append({"level": level, "key": key, "ar": ar, "en": en})

    bank = rec.get("bank")
    bank_ar = "بنكك" if bank == "bankk" else "فوري"
    trx = _rc_digits(rec.get("trx"))
    to_acc = _rc_digits(rec.get("to_account"))
    from_acc = _rc_digits(rec.get("from_account"))
    amount = _rc_amount(rec.get("amount"))
    expected = _rc_amount(rec.get("expected_amount"))
    dt = _rc_parse_dt(rec.get("date_text"))
    to_name = str(rec.get("to_name") or "").strip()

    # 1) هل المبلغ محوَّل لحسابي؟
    mine = [m for m in (cfg.get("bankk_accounts" if bank == "bankk" else "fawry_accounts") or []) if _rc_digits(m)]
    if not to_acc:
        add("fail", "to_missing", "رقم حساب المستلم غير موجود في الإيصال", "Receiver account is missing")
    elif not mine:
        add("warn", "no_config", "لم تُدخل رقم حسابك في %s بالإعدادات — لا يمكن التأكد أن المبلغ وصل لك" % bank_ar,
            "Your %s account is not set in settings — cannot confirm the money reached you" % bank)
    elif any(_rc_acc_match(to_acc, m) for m in mine):
        add("ok", "to_ok", "المبلغ محوَّل إلى حسابك", "Sent to your account")
    else:
        add("fail", "to_other", "المبلغ محوَّل إلى حساب شخص آخر (%s) وليس حسابك" % to_acc,
            "Money was sent to another account (%s), not yours" % to_acc)

    # 2) اسم المستلم
    names = [n for n in (cfg.get("names") or []) if str(n).strip()]
    if names:
        if not to_name:
            add("warn", "name_missing", "اسم المستلم غير مكتوب — لا يمكن مطابقته مع اسمك", "Receiver name is empty")
        else:
            best = max(_rc_name_score(to_name, n) for n in names)
            if best >= 0.6:
                add("ok", "name_ok", "اسم المستلم مطابق لاسمك", "Receiver name matches yours")
            elif best >= 0.4:
                add("warn", "name_partial", "اسم المستلم (%s) يشبه اسمك جزئياً فقط" % to_name,
                    "Receiver name (%s) only partly matches yours" % to_name)
            else:
                add("fail", "name_other", "اسم المستلم في الإيصال (%s) ليس اسمك" % to_name,
                    "Receiver name on the receipt (%s) is not yours" % to_name)

    if from_acc and to_acc and from_acc == to_acc:
        add("fail", "same_acc", "حساب المرسل هو نفس حساب المستلم", "Sender and receiver accounts are the same")

    # 3) إيصال مستخدم من قبل
    if not trx:
        add("fail", "trx_missing", "رقم العملية غير موجود في الإيصال", "Transaction ID is missing")
    else:
        dup = [r for r in others if r.get("bank") == bank and _rc_digits(r.get("trx")) == trx]
        if dup and dup[0].get("_batch"):
            add("fail", "trx_dup", "رقم العملية مكرر داخل نفس المجموعة (نفس الإيصال رقم %d)" % dup[0]["_batch"],
                "Same transaction ID as receipt #%d in this batch" % dup[0]["_batch"])
        elif dup:
            d = dup[0]
            tk = (" — تذكرة %s" % d["ticket"]) if d.get("ticket") else ""
            add("fail", "trx_dup", "رقم العملية مستخدم من قبل: هذا الإيصال تم تقديمه بتاريخ %s%s" % (d.get("saved_at", ""), tk),
                "This transaction ID was already submitted on %s" % d.get("saved_at", ""))
        else:
            add("ok", "trx_new", "رقم العملية جديد (لم يُستخدم من قبل)", "Transaction ID is new")
    h = rec.get("image_hash")
    same_img = [r for r in others if h and r.get("image_hash") == h]
    if same_img:
        if same_img[0].get("_batch"):
            add("fail", "img_dup", "نفس الصورة مكررة داخل المجموعة (الإيصال رقم %d)" % same_img[0]["_batch"],
                "Same image as receipt #%d in this batch" % same_img[0]["_batch"])
        else:
            add("fail", "img_dup", "نفس صورة الإيصال محفوظة من قبل", "The same receipt image was already saved")
    if from_acc and amount and dt:
        for r in others:
            rdt = _rc_parse_dt(r.get("date_text"))
            if (_rc_digits(r.get("from_account")) == from_acc and _rc_amount(r.get("amount")) == amount and rdt
                    and abs((rdt - dt).total_seconds()) <= 120 and _rc_digits(r.get("trx")) != trx):
                add("warn", "near_dup", "يوجد إيصال بنفس المرسل والمبلغ والوقت لكن رقم عملية مختلف — قد يكون معدّلاً",
                    "Same sender, amount and time as another receipt but a different ID — may be edited")
                break

    # 4) مرسل له سوابق
    if from_acc and any(r.get("status") == "rejected" and _rc_digits(r.get("from_account")) == from_acc for r in others):
        add("warn", "bad_sender", "هذا المرسل أرسل إيصالاً مرفوضاً من قبل", "This sender sent a rejected receipt before")

    # 5) التعليق
    comment = str(rec.get("comment") or "")
    if FAKE_WORDS_LATIN.search(comment) or any(w in comment for w in FAKE_WORDS_AR):
        add("fail", "comment_fake", "التعليق في الإيصال يدل على أنه وهمي/تجريبي: «%s»" % comment,
            "The comment says it is fake/test: \"%s\"" % comment)

    # 6) التاريخ
    if not dt:
        add("warn", "date_missing", "لم يتم قراءة تاريخ الإيصال", "Receipt date could not be read")
    else:
        now = datetime.now()
        if dt > now + timedelta(minutes=15):
            add("fail", "date_future", "تاريخ الإيصال في المستقبل — مستحيل", "Receipt date is in the future")
        else:
            age = (now - dt).total_seconds() / 86400.0
            try:
                max_age = float(cfg.get("max_age_days") or 3)
            except (TypeError, ValueError):
                max_age = 3.0
            if age > max_age:
                add("warn", "date_old", "الإيصال قديم (%d يوم) — تأكد أنه ليس إيصالاً قديماً مُعاد استخدامه" % int(age),
                    "Receipt is %d days old — make sure it is not reused" % int(age))
            else:
                add("ok", "date_ok", "تاريخ الإيصال حديث", "Receipt date is recent")

    # 7) المبلغ
    if amount is None or amount <= 0:
        add("fail", "amount_bad", "المبلغ غير موجود أو غير صحيح", "Amount is missing or invalid")
    elif expected:
        if amount + 0.001 < expected:
            add("fail", "amount_low", "المبلغ في الإيصال (%s) أقل من المطلوب (%s)" % ("{:,.2f}".format(amount), "{:,.2f}".format(expected)),
                "Receipt amount is less than the expected amount")
        else:
            add("ok", "amount_ok", "المبلغ يغطي المطلوب", "Amount covers the expected amount")

    # 8) شكل الأرقام
    if bank == "bankk":
        if trx and not (10 <= len(trx) <= 12):
            add("warn", "trx_len", "رقم عملية بنكك عادةً 11 رقماً — هذا %d" % len(trx), "Bankk IDs are usually 11 digits")
        for label, acc in (("المرسل", from_acc), ("المستلم", to_acc)):
            if acc and len(acc) != 16:
                add("warn", "acc_len", "رقم حساب %s ليس 16 رقماً (%s)" % (label, acc), "Account is not 16 digits")
        if dt and trx and 10 <= len(trx) <= 12:
            res = _rc_trx_deviation(dt, int(trx), _rc_bankk_anchors(store["receipts"], skip_id))
            if res:
                dev, tol = res
                if abs(dev) > 2 * tol:
                    add("fail", "trx_time", "رقم العملية لا يتوافق مع تاريخ الإيصال (فرق حوالي %d يوم) — علامة قوية على إيصال معدّل" % round(abs(dev)),
                        "Transaction ID does not fit the receipt date (~%d days off) — strong sign of an edited receipt" % round(abs(dev)))
                elif abs(dev) > tol:
                    add("warn", "trx_time", "رقم العملية لا يتوافق تماماً مع التاريخ (فرق حوالي %.1f يوم)" % abs(dev),
                        "Transaction ID is slightly off for this date (~%.1f days)" % abs(dev))
                else:
                    add("ok", "trx_time", "رقم العملية متوافق مع التاريخ", "Transaction ID fits the date")
    elif trx and not (8 <= len(trx) <= 16):
        add("warn", "trx_len", "الرقم المرجعي في فوري بطول غير معتاد (%d رقم)" % len(trx), "Unusual Fawry reference length")

    levels = [c["level"] for c in checks]
    verdict = "fail" if "fail" in levels else ("warn" if "warn" in levels else "ok")
    return {"verdict": verdict, "checks": checks}


BANKK_HTML = r"""<!DOCTYPE html>
<html lang="ar" dir="rtl" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>إيصالات بنكك وفوري</title>
<style>
:root{--bg:#f4f6f9;--card:#fff;--text:#1d2433;--mute:#6b7488;--line:#e2e6ee;--accent:#1f7a5c;--accent2:#e8f5ef;--head:#f0f3f8;
--ok:#15803d;--okb:#dcfce7;--warn:#b45309;--warnb:#fef3c7;--bad:#b91c1c;--badb:#fee2e2;--fawry:#6b21a8}
[data-theme=dark]{--bg:#0f141c;--card:#171e29;--text:#e8ecf3;--mute:#93a0b4;--line:#2a3445;--accent:#3fbf94;--accent2:#14302a;--head:#1f2836;
--ok:#4ade80;--okb:#12301f;--warn:#fbbf24;--warnb:#3a2a0b;--bad:#f87171;--badb:#3b1414;--fawry:#c084fc}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:"Segoe UI",Tahoma,Arial,sans-serif;padding:20px}
.wrap{max-width:1200px;margin:0 auto}
.top{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:16px}
.top h1{margin:0;font-size:24px}
.sub{color:var(--mute);font-size:13px;margin-top:2px}
.btn{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);background:var(--card);color:var(--text);border-radius:10px;padding:9px 16px;font-size:14px;font-family:inherit;cursor:pointer;text-decoration:none}
.btn:hover{border-color:var(--accent)}
.btn:disabled{opacity:.5;cursor:not-allowed}
.btn-primary{background:var(--accent);border-color:var(--accent);color:#fff}
.btn-ok{background:var(--ok);border-color:var(--ok);color:#fff}
.btn-bad{background:var(--bad);border-color:var(--bad);color:#fff}
.btn-sm{padding:5px 10px;font-size:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:16px}
h2{font-size:17px;margin:0 0 12px}
h2 small{font-weight:400;color:var(--mute);font-size:12px;margin-inline-start:6px}
.grid2{display:grid;grid-template-columns:minmax(260px,380px) 1fr;gap:16px}
@media (max-width:820px){.grid2{grid-template-columns:1fr}body{padding:12px}}
.drop{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;border:2px dashed var(--line);border-radius:12px;min-height:220px;padding:12px;cursor:pointer;text-align:center;color:var(--mute);font-size:14px}
.drop.over{border-color:var(--accent);background:var(--accent2)}
.drop img{max-width:100%;max-height:520px;border-radius:8px}
.pbar{height:8px;background:var(--line);border-radius:5px;overflow:hidden;margin-top:10px}
.pbar i{display:block;height:100%;width:0;background:var(--accent);transition:width .2s}
.ocrmsg{font-size:12px;color:var(--mute);margin-top:4px}
details.raw{margin-top:10px;font-size:12px;color:var(--mute)}
details.raw pre{white-space:pre-wrap;direction:ltr;text-align:left;background:var(--bg);border-radius:8px;padding:8px;max-height:220px;overflow:auto}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:10px;overflow:hidden;margin-bottom:12px}
.seg label{padding:8px 18px;cursor:pointer;font-size:14px}
.seg input{display:none}
.seg input:checked+span{font-weight:800}
.seg label:has(input[value=bankk]:checked){background:var(--accent);color:#fff}
.seg label:has(input[value=fawry]:checked){background:var(--fawry);color:#fff}
.form{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px 14px}
.form label{display:block;font-size:12px;color:var(--mute);margin-bottom:3px}
.form .wide{grid-column:1/-1}
input[type=text],input[type=number],input[type=date],select,textarea{width:100%;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:14px;font-family:inherit}
input:focus,select:focus,textarea:focus{outline:2px solid var(--accent);outline-offset:-1px}
.ltr{direction:ltr;text-align:right}
.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px}
.vhead{font-size:20px;font-weight:800;padding:12px 14px;border-radius:10px;margin-bottom:10px}
.v-ok{background:var(--okb);color:var(--ok)}.v-warn{background:var(--warnb);color:var(--warn)}.v-fail{background:var(--badb);color:var(--bad)}
ul.checks{list-style:none;margin:0;padding:0}
ul.checks li{display:flex;gap:8px;align-items:flex-start;padding:7px 4px;border-bottom:1px solid var(--line);font-size:14px}
ul.checks li b{flex:0 0 22px;text-align:center}
.c-ok b{color:var(--ok)}.c-warn b{color:var(--warn)}.c-fail b{color:var(--bad)}.c-fail{font-weight:700}
.vnote{font-size:13px;color:var(--mute);margin-top:10px}
.alert{border-radius:10px;padding:10px 14px;margin-bottom:16px;font-size:14px;background:var(--warnb);color:var(--warn)}
details.cfg summary{cursor:pointer;font-weight:700;font-size:16px}
.cfgGrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px;margin-top:12px}
.cfgGrid label{display:block;font-size:12px;color:var(--mute);margin-bottom:3px}
textarea{min-height:84px;direction:ltr;text-align:right}
.filters{display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;margin-bottom:12px}
.filters>div{min-width:140px}
.filters label{display:block;font-size:12px;color:var(--mute);margin-bottom:3px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:12px}
.kpi{border:1px solid var(--line);border-radius:12px;padding:10px 14px}
.kpi .l{font-size:12px;color:var(--mute)}.kpi .v{font-size:24px;font-weight:800;margin-top:2px}
.tw{overflow-x:auto}
table{width:100%;border-collapse:collapse}
th,td{padding:7px 8px;text-align:start;border-bottom:1px solid var(--line);font-size:13px;vertical-align:middle}
th{background:var(--head);font-weight:700;white-space:nowrap}
td.num{direction:ltr;text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
td img{width:42px;height:62px;object-fit:cover;border-radius:5px;cursor:zoom-in;border:1px solid var(--line)}
.badge{display:inline-block;border-radius:20px;padding:3px 10px;font-size:12px;font-weight:700;cursor:pointer;white-space:nowrap}
.b-ok{background:var(--okb);color:var(--ok)}.b-warn{background:var(--warnb);color:var(--warn)}.b-fail{background:var(--badb);color:var(--bad)}
.bk{font-weight:700;color:var(--accent)}.bk.fawry{color:var(--fawry)}
td select{width:auto;padding:4px 6px;font-size:12px}
.empty{text-align:center;color:var(--mute);padding:24px}
.modal{position:fixed;inset:0;background:rgba(0,0,0,.65);display:none;align-items:center;justify-content:center;z-index:50;padding:16px}
.modal.on{display:flex}
.modal .box{background:var(--card);color:var(--text);border-radius:14px;padding:16px;max-width:640px;width:100%;max-height:90vh;overflow:auto}
.modal img{max-width:100%;max-height:90vh;border-radius:10px}
#toast{position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:#1d2433;color:#fff;padding:10px 18px;border-radius:10px;font-size:14px;display:none;z-index:60}
#drop{min-height:120px}
table.batch td{padding:5px 6px}
table.batch input,table.batch select{padding:5px 7px;font-size:13px;border-radius:6px}
table.batch input.w-date{width:160px}table.batch input.w-trx{width:115px}table.batch input.w-amt{width:95px}
table.batch input.w-name{width:190px}table.batch input.w-acc{width:150px}
table.batch td img{width:32px;height:46px}
table.batch td.res{min-width:150px}
tr.r-fail td{background:var(--badb)}tr.r-warn td{background:var(--warnb)}
.why{font-size:12px;margin-top:3px;max-width:240px}
.reading{color:var(--mute);font-size:12px;white-space:nowrap}
.probs{border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin-bottom:12px;font-size:14px}
.probs h3{margin:0 0 6px;font-size:15px}
.probs li{margin:3px 0}
.probs .pf{color:var(--bad)}.probs .pw{color:var(--warn)}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div>
      <h1>إيصالات بنكك وفوري</h1>
      <div class="sub">اقرأ الإيصال، افحصه، واحفظه — يكشف الإيصال المزوّر أو المحوَّل لشخص آخر</div>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <a class="btn" href="/reports">← التقارير</a>
      <a class="btn" href="/">الرئيسية</a>
    </div>
  </div>

  <div class="alert" id="cfgWarn" style="display:none">لم تُدخل رقم حسابك بعد. افتح <b>⚙ إعدادات حسابي</b> بالأسفل واكتب رقم حسابك واسمك، وإلا لن يستطيع البرنامج معرفة هل المبلغ وصل لك أم لشخص آخر.</div>

  <div class="card">
    <h2>1) صور الإيصالات <small>اختر مجموعة صور مرة واحدة</small></h2>
    <label class="drop" id="drop">
      <input type="file" accept="image/*" id="file" multiple hidden>
      <span>اضغط لاختيار صور الإيصالات — تقدر تختار أكثر من صورة مع بعض<br>أو اسحبها هنا، أو الصقها بـ Ctrl+V</span>
    </label>
    <div id="ocrBox" style="display:none"><div class="pbar"><i id="pbar"></i></div><div class="ocrmsg" id="ocrMsg"></div></div>
  </div>

  <div class="card" id="batchCard" style="display:none">
    <h2>2) الإيصالات المقروءة <small>راجع الحقول وصحّح أي خطأ — الفحص يتحدّث تلقائياً</small></h2>
    <div class="kpis" id="bKpis"></div>
    <div id="bProblems"></div>
    <div class="tw"><table class="batch">
      <thead><tr><th>#</th><th>النتيجة</th><th>صورة</th><th>البنك</th><th>التاريخ</th><th>رقم العملية</th><th>المبلغ</th><th>اسم المستلم</th><th>حساب المستلم</th><th></th></tr></thead>
      <tbody id="bRows"></tbody>
    </table></div>
    <div class="vnote">⚠ الفحص يكشف التزوير والأخطاء الواضحة فقط. التأكيد النهائي دائماً من تطبيق البنك: تأكد أن المبالغ دخلت حسابك فعلاً.</div>
    <div class="actions">
      <button class="btn btn-primary" id="btnSaveAll" onclick="saveAll()">💾 حفظ الكل</button>
      <button class="btn" onclick="clearBatch()">مسح المجموعة</button>
    </div>
  </div>

  <details class="card cfg" id="cfgCard">
    <summary>⚙ إعدادات حسابي</summary>
    <div class="cfgGrid">
      <div><label for="c_bankk">أرقام حساباتي في بنكك (حساب في كل سطر)</label><textarea id="c_bankk" placeholder="0000 0000 0000 0000"></textarea></div>
      <div><label for="c_fawry">أرقام حساباتي في فوري (حساب في كل سطر)</label><textarea id="c_fawry"></textarea></div>
      <div><label for="c_names">اسمي كما يظهر في الإيصال — عربي وإنجليزي (اسم في كل سطر)</label><textarea id="c_names" style="direction:rtl"></textarea></div>
      <div><label for="c_age">أقصى عمر مقبول للإيصال (بالأيام)</label><input type="number" id="c_age" min="1" max="60" value="3"></div>
    </div>
    <div class="actions"><button class="btn btn-primary" id="btnCfg" onclick="saveCfg()">حفظ الإعدادات</button><span class="sub" id="cfgNote"></span></div>
  </details>

  <div class="card">
    <h2>الإيصالات المحفوظة</h2>
    <div class="filters">
      <div style="flex:1;min-width:200px"><label for="q">بحث (رقم عملية، حساب، اسم، تذكرة)</label><input type="text" id="q" oninput="renderList()"></div>
      <div><label for="fs">الحالة</label><select id="fs" onchange="renderList()"><option value="">الكل</option><option value="pending">بانتظار التأكيد</option><option value="verified">وصل المبلغ</option><option value="rejected">مرفوض</option></select></div>
      <div><label for="fb">البنك</label><select id="fb" onchange="renderList()"><option value="">الكل</option><option value="bankk">بنكك</option><option value="fawry">فوري</option></select></div>
      <div><label for="fd1">من تاريخ الحفظ</label><input type="date" id="fd1" onchange="renderList()"></div>
      <div><label for="fd2">إلى</label><input type="date" id="fd2" onchange="renderList()"></div>
    </div>
    <div class="kpis" id="kpis"></div>
    <div class="tw"><table>
      <thead><tr><th>صورة</th><th>البنك</th><th>التاريخ</th><th>رقم العملية</th><th>المبلغ</th><th>اسم المستلم</th><th>حساب المستلم</th><th>الفحص</th><th>الحالة</th><th>حُفظ</th><th></th></tr></thead>
      <tbody id="rows"></tbody>
    </table></div>
    <div class="empty" id="emptyMsg" style="display:none">لا توجد إيصالات</div>
  </div>
</div>

<div class="modal" id="modal" onclick="if(event.target===this)closeModal()"><div id="modalBody"></div></div>
<div id="toast"></div>

<script>
var ME=null,CFG={},LIST=[],WORKER=null,BATCH=[],BSEQ=0,BUSY=false,CHECK_T=null,CHECK_SEQ=0;
/* الحقول التي تُقرأ. المعروضة فقط: التاريخ، رقم العملية، المبلغ، اسم المستلم، حساب المستلم */
var F=['trx','date_text','to_account','to_name','amount','from_account','comment','mobile'];
var SHOW=[['date_text','w-date'],['trx','w-trx'],['amount','w-amt'],['to_name','w-name'],['to_account','w-acc']];
var VERD={ok:['سليم','b-ok'],warn:['مشكوك','b-warn'],fail:['مرفوض','b-fail']};
var ICON={ok:'✔',warn:'!',fail:'✖'};
var STAT={pending:'بانتظار التأكيد',verified:'وصل المبلغ',rejected:'مرفوض'};
function $(id){return document.getElementById(id);}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function money(n){n=parseFloat(String(n||'').replace(/,/g,''));return isNaN(n)?'':n.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});}
function toast(m){var t=$('toast');t.textContent=m;t.style.display='block';clearTimeout(toast._t);toast._t=setTimeout(function(){t.style.display='none';},3500);}
function can(p){return ME&&(ME.role==='admin'||(ME.perms&&ME.perms[p]));}
async function api(url,body){
  var r=await fetch(url,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
  if(r.status===401){location.href='/';throw new Error('login');}
  var j=await r.json();if(j.status!=='ok')throw new Error(j.message||'خطأ');return j;
}
/* ---------- إضافة الصور ---------- */
var drop=$('drop');
$('file').addEventListener('change',function(){addFiles(this.files);this.value='';});
drop.addEventListener('dragover',function(e){e.preventDefault();drop.classList.add('over');});
drop.addEventListener('dragleave',function(){drop.classList.remove('over');});
drop.addEventListener('drop',function(e){e.preventDefault();drop.classList.remove('over');addFiles(e.dataTransfer.files);});
document.addEventListener('paste',function(e){
  var items=(e.clipboardData&&e.clipboardData.items)||[],fs=[];
  for(var i=0;i<items.length;i++)if(items[i].type.indexOf('image/')===0)fs.push(items[i].getAsFile());
  if(fs.length){e.preventDefault();addFiles(fs);}
});
function loadImg(src){return new Promise(function(res,rej){var i=new Image();i.onload=function(){res(i);};i.onerror=rej;i.src=src;});}
function hex(buf){return Array.prototype.map.call(new Uint8Array(buf),function(b){return ('0'+b.toString(16)).slice(-2);}).join('');}
function detectBank(img){
  var c=document.createElement('canvas');c.width=30;c.height=60;var x=c.getContext('2d');x.drawImage(img,0,0,30,60);
  var d=x.getImageData(0,0,30,60).data,r=0,g=0,b=0,n=0;
  for(var i=0;i<d.length;i+=4){var mx=Math.max(d[i],d[i+1],d[i+2]),mn=Math.min(d[i],d[i+1],d[i+2]);if(mx-mn<40)continue;r+=d[i];g+=d[i+1];b+=d[i+2];n++;}
  if(!n)return 'bankk';
  return (b/n>g/n&&r/n>g/n)?'fawry':'bankk';
}
function addFiles(list){
  var n=0;
  Array.prototype.forEach.call(list||[],function(f){
    if(!f||!/^image\//.test(f.type))return;
    BATCH.push({key:++BSEQ,file:f,state:'queued',bank:'bankk',f:{},img:'',hash:'',result:null});n++;
  });
  if(!n){toast('اختر صور الإيصالات');return;}
  renderBatch();processQueue();
}
async function processQueue(){
  if(BUSY)return;BUSY=true;
  try{
    var it;
    while((it=BATCH.filter(function(x){return x.state==='queued';})[0])){
      it.state='reading';updateRow(it);
      var pos=BATCH.indexOf(it)+1,label='جاري قراءة الإيصال '+pos+' من '+BATCH.length;
      try{
        try{it.hash=hex(await crypto.subtle.digest('SHA-256',await it.file.arrayBuffer()));}catch(e){}
        var img=await loadImg(URL.createObjectURL(it.file));
        var s=Math.min(1,1600/Math.max(img.naturalWidth,img.naturalHeight)),c=document.createElement('canvas');
        c.width=Math.round(img.naturalWidth*s);c.height=Math.round(img.naturalHeight*s);
        c.getContext('2d').drawImage(img,0,0,c.width,c.height);
        it.img=c.toDataURL('image/jpeg',0.85);
        var r=await readReceipt(img,detectBank(img),label);
        if(BATCH.indexOf(it)<0)continue; /* حُذف أثناء القراءة */
        it.bank=r.bank;it.f=r.f;it.state='done';
      }catch(e){
        it.state='done';it.failed=true;
      }
      renderBatch();scheduleCheck(0);
    }
    if(BATCH.some(function(x){return x.failed;}))prog(0,'تعذّرت قراءة بعض الإيصالات تلقائياً (القراءة تحتاج إنترنت أول مرة). اكتب بياناتها يدوياً في الجدول.');
    else prog(1,'تمت قراءة '+BATCH.length+' إيصال — راجع الجدول ثم اضغط «حفظ الكل».');
  }finally{BUSY=false;}
}

/* ---------- جدول المجموعة ---------- */
function rowHtml(it,i){
  var cells;
  if(it.state==='queued'||it.state==='reading'){
    cells='<td colspan="5" class="reading">'+(it.state==='reading'?'⏳ جاري القراءة...':'في الانتظار...')+'</td>';
  }else{
    cells=SHOW.map(function(s){var k=s[0];return '<td><input type="text" class="'+s[1]+(k==='to_name'?'':' ltr')+'"'+(k==='to_name'?' dir="auto"':'')+' value="'+esc(it.f[k]||'')+'" oninput="editCell('+it.key+',\''+k+'\',this.value)"></td>';}).join('');
  }
  return '<tr id="br-'+it.key+'"><td>'+(i+1)+'</td><td class="res"></td>'
    +'<td>'+(it.img?'<img src="'+it.img+'" onclick="showBatchImg('+it.key+')" alt="">':'')+'</td>'
    +'<td><select onchange="editBank('+it.key+',this.value)"><option value="bankk"'+(it.bank==='bankk'?' selected':'')+'>بنكك</option><option value="fawry"'+(it.bank==='fawry'?' selected':'')+'>فوري</option></select></td>'
    +cells
    +'<td><button class="btn btn-sm" onclick="removeItem('+it.key+')" title="إزالة">✖</button></td></tr>';
}
function renderBatch(){
  $('batchCard').style.display=BATCH.length?'block':'none';
  $('bRows').innerHTML=BATCH.map(rowHtml).join('');
  BATCH.forEach(updateResult);updateSummary();
}
function updateRow(it){var tr=$('br-'+it.key);if(!tr)return renderBatch();var t=document.createElement('tbody');t.innerHTML=rowHtml(it,BATCH.indexOf(it));tr.replaceWith(t.firstChild);updateResult(it);}
function mainReason(r){
  var c=(r.checks||[]).filter(function(x){return x.level==='fail';})[0]||(r.checks||[]).filter(function(x){return x.level==='warn';})[0];
  return c?c.ar:'';
}
function updateResult(it){
  var tr=$('br-'+it.key);if(!tr)return;
  var td=tr.querySelector('td.res'),r=it.result;
  tr.className=r&&it.state==='done'?'r-'+r.verdict:'';
  if(!r||it.state!=='done'){td.innerHTML='';return;}
  var v=VERD[r.verdict];
  td.innerHTML='<span class="badge '+v[1]+'" onclick="showBatchChecks('+it.key+')">'+v[0]+'</span>'+(r.verdict!=='ok'?'<div class="why">'+esc(mainReason(r))+'</div>':'');
}
function updateSummary(){
  var done=BATCH.filter(function(x){return x.state==='done';}),c={ok:0,warn:0,fail:0},sum=0,pf=[],pw=[];
  done.forEach(function(it){
    sum+=parseFloat(String(it.f.amount||'').replace(/,/g,''))||0;
    if(!it.result)return;c[it.result.verdict]++;
    var v=it.result.verdict;if(v==='ok')return;
    (v==='fail'?pf:pw).push('<li class="'+(v==='fail'?'pf':'pw')+'"><b>إيصال '+(BATCH.indexOf(it)+1)+':</b> '+esc(mainReason(it.result))+'</li>');
  });
  var probs=pf.concat(pw);
  $('bKpis').innerHTML='<div class="kpi"><div class="l">عدد الإيصالات</div><div class="v">'+BATCH.length+'</div></div>'
    +'<div class="kpi"><div class="l">مجموع المبالغ</div><div class="v">'+money(sum)+'</div></div>'
    +'<div class="kpi"><div class="l">سليمة</div><div class="v" style="color:var(--ok)">'+c.ok+'</div></div>'
    +'<div class="kpi"><div class="l">مشكوك فيها</div><div class="v" style="color:var(--warn)">'+c.warn+'</div></div>'
    +'<div class="kpi"><div class="l">مرفوضة (غلط أو لشخص آخر)</div><div class="v" style="color:var(--bad)">'+c.fail+'</div></div>';
  $('bProblems').innerHTML=probs.length?'<div class="probs"><h3>الملاحظات</h3><ul style="margin:0;padding-inline-start:18px">'+probs.join('')+'</ul></div>':'';
  $('btnSaveAll').disabled=!done.length||done.length!==BATCH.length||!can('add');
}
function byKey(k){return BATCH.filter(function(x){return x.key===k;})[0];}
function editCell(k,f,v){var it=byKey(k);if(!it)return;it.f[f]=v.trim();scheduleCheck(600);}
function editBank(k,v){var it=byKey(k);if(!it)return;it.bank=v;scheduleCheck(0);}
function removeItem(k){BATCH=BATCH.filter(function(x){return x.key!==k;});renderBatch();scheduleCheck(0);}
function clearBatch(){if(BATCH.length&&!confirm('مسح كل الإيصالات غير المحفوظة؟'))return;BATCH=[];renderBatch();$('ocrBox').style.display='none';}
function showBatchImg(k){var it=byKey(k);if(it)openModal('<img src="'+it.img+'" alt="">');}
function showBatchChecks(k){var it=byKey(k);if(it&&it.result)openModal('<div class="box"><ul class="checks">'+checksHtml(it.result.checks)+'</ul><div class="actions"><button class="btn" onclick="closeModal()">إغلاق</button></div></div>');}
function itemData(it){var o={bank:it.bank,image_hash:it.hash};F.forEach(function(k){o[k]=it.f[k]||'';});return o;}
function scheduleCheck(ms){clearTimeout(CHECK_T);CHECK_T=setTimeout(checkBatch,ms);}
async function checkBatch(){
  var done=BATCH.filter(function(x){return x.state==='done';});
  if(!done.length){updateSummary();return;}
  var seq=++CHECK_SEQ;
  try{
    var j=await api('/api/bankk/check_batch',{items:done.map(itemData)});
    if(seq!==CHECK_SEQ)return;
    done.forEach(function(it,i){it.result=j.results[i];updateResult(it);});
    updateSummary();
  }catch(e){toast(e.message);}
}

/* ---------- قراءة النص (OCR) ---------- */
function loadScript(src){return new Promise(function(res,rej){var s=document.createElement('script');s.src=src;s.onload=res;s.onerror=rej;document.head.appendChild(s);});}
function prog(p,msg){$('ocrBox').style.display='block';if(p!=null)$('pbar').style.width=Math.round(p*100)+'%';if(msg)$('ocrMsg').textContent=msg;}
async function getWorker(){
  if(WORKER)return WORKER;
  if(!window.Tesseract)await loadScript('https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/dist/tesseract.min.js');
  WORKER=await Tesseract.createWorker(['eng','ara'],1,{logger:function(m){
    if(m.status!=='recognizing text'&&!OCR_STAGE)prog(null,'جاري تجهيز أداة القراءة (أول مرة تحتاج إنترنت)...');
  }});
  return WORKER;
}
var OCR_STAGE='';
/* يحذف إطارات الصناديق (الخطوط الطويلة) ويرجع مواقع صناديق الأسطر */
function prepCanvas(img){
  var c=ocrCanvas(img),x=c.getContext('2d'),W=c.width,H=c.height,id=x.getImageData(0,0,W,H),d=id.data;
  var dark=new Uint8Array(W*H),i,p,y,xx,s,k;
  for(i=0,p=0;i<d.length;i+=4,p++)dark[p]=d[i]<140?1:0;
  var kill=new Uint8Array(W*H),minH=Math.round(W*0.25),minV=Math.round(Math.max(H*0.025,W*0.12)),rows=[];
  for(y=0;y<H;y++){var hit=false;s=-1;for(xx=0;xx<=W;xx++){var on=xx<W&&dark[y*W+xx];if(on&&s<0)s=xx;if(!on&&s>=0){if(xx-s>=minH){hit=true;for(k=s;k<xx;k++)kill[y*W+k]=1;}s=-1;}}if(hit)rows.push(y);}
  for(xx=0;xx<W;xx++){s=-1;for(y=0;y<=H;y++){var on2=y<H&&dark[y*W+xx];if(on2&&s<0)s=y;if(!on2&&s>=0){if(y-s>=minV)for(k=s;k<y;k++)kill[k*W+xx]=1;s=-1;}}}
  for(p=0;p<W*H;p++)if(kill[p]){var q=p*4;d[q]=d[q+1]=d[q+2]=255;}
  x.putImageData(id,0,0);
  var hl=[];rows.forEach(function(yy){var g=hl[hl.length-1];if(g&&yy-g[1]<=3)g[1]=yy;else hl.push([yy,yy]);});
  var segs=[];for(i=0;i<hl.length-1;i++){var a=hl[i][1],b=hl[i+1][0];if(b-a>H*0.022&&b-a<H*0.1)segs.push([a,b]);}
  return {canvas:c,segs:segs};
}
function cropRow(c,a,b){var pad=4,h=b-a-pad*2,o=document.createElement('canvas');o.width=c.width+40;o.height=h+40;var x=o.getContext('2d');x.fillStyle='#fff';x.fillRect(0,0,o.width,o.height);x.drawImage(c,0,a+pad,c.width,h,20,20,c.width,h);return o;}
/* يقسم السطر إلى (العنوان) و(القيمة) عند أوسع فراغ في المنتصف */
function splitRow(r){
  var W=r.width,H=r.height,d=r.getContext('2d').getImageData(0,0,W,H).data,col=new Uint8Array(W),xx,y;
  for(xx=0;xx<W;xx++)for(y=0;y<H;y++)if(d[(y*W+xx)*4]<140){col[xx]=1;break;}
  var lo=Math.round(W*0.2),hi=Math.round(W*0.8),bs=0,be=0,s=-1;
  for(xx=lo;xx<=hi;xx++){var blank=xx<hi&&!col[xx];if(blank){if(s<0)s=xx;}else if(s>=0){if(xx-s>be-bs){bs=s;be=xx;}s=-1;}}
  var cut=be>bs?Math.round((bs+be)/2):Math.round(W/2);
  function part(x0,x1){var o=document.createElement('canvas');o.width=x1-x0+40;o.height=H;var g=o.getContext('2d');g.fillStyle='#fff';g.fillRect(0,0,o.width,H);g.drawImage(r,x0,0,x1-x0,H,20,0,x1-x0,H);return o;}
  return [part(0,cut),part(cut,W)];
}
/* تقييم صحة كل حقل: 0 غير صالح، 1 مقبول، 2 ممتاز */
function fieldScore(k,v,bk){
  v=String(v||'').trim();if(!v)return 0;
  if(k==='trx')return (bk==='bankk'?/^20\d{9}$/.test(v):/^\d{8,16}$/.test(v))?2:(/^\d{8,}$/.test(v)?1:0);
  if(k==='from_account'||k==='to_account'){var n=v.length;return (bk==='bankk'?n===16:(n>=16&&n<=20))?2:(n>=12?1:0);}
  if(k==='date_text'){
    if(!/\d{1,2}-[A-Z][a-z]{2}-\d{4}|\d{1,2}\/\d{1,2}\/\d{4}/.test(v))return 0;
    var t=v.match(/(\d{1,2}):(\d{2})(?::(\d{2}))?/);
    if(!t)return 1;return (+t[1]<24&&+t[2]<60&&(!t[3]||+t[3]<60))?2:0;
  }
  if(k==='amount')return parseFloat(v)>0?2:0;
  if(k==='to_name'){
    if(/transfer|share|print|download|again|beneficiary|account|title/i.test(v))return 0;
    var w=v.split(/\s+/).filter(function(x){return /^\p{L}{2,}$/u.test(x);});return w.length>=2?2:(w.length?1:0);
  }
  if(k==='comment')return (v.match(/\p{L}/gu)||[]).length>=3?2:0;
  if(k==='mobile')return v.length>=9?2:0;
  return 1;
}
function mergeParsed(a,b,bk){
  var o={};
  F.forEach(function(k){
    var va=a[k]||'',vb=b[k]||'',sa=fieldScore(k,va,bk),sb=fieldScore(k,vb,bk);
    if(!sa&&!sb)return;
    /* رقم حساب فوري ينقسم أحياناً على سطرين: نأخذ النسخة الأطول إن كانت امتداداً للأخرى */
    if(sa&&sb&&/account/.test(k)&&va!==vb){if(vb.indexOf(va)===0){o[k]=vb;return;}if(va.indexOf(vb)===0){o[k]=va;return;}}
    o[k]=sb>sa?vb:va;
  });
  /* حسابات بنكك تنتهي بـ 0001 — لو ظهرت 0001 في البداية فالقارئ قلب ترتيب المجموعات */
  if(bk==='bankk')['from_account','to_account'].forEach(function(k){var v=o[k];if(v&&v.length===16&&/^0001/.test(v)&&!/0001$/.test(v))o[k]=v.match(/\d{4}/g).reverse().join('');});
  return o;
}
function ocrCanvas(img){
  var s=Math.max(1,Math.min(3,1800/img.naturalWidth)),c=document.createElement('canvas');
  c.width=Math.round(img.naturalWidth*s);c.height=Math.round(img.naturalHeight*s);
  var x=c.getContext('2d');x.imageSmoothingQuality='high';x.drawImage(img,0,0,c.width,c.height);
  var id=x.getImageData(0,0,c.width,c.height),d=id.data;
  for(var i=0;i<d.length;i+=4){
    /* النص الأبيض على الخلفية الخضراء/البنفسجية: أصغر قناة لونية تفصل النص عن الخلفية، ثم نعكسها ليصبح النص داكناً */
    d[i]=d[i+1]=d[i+2]=255-Math.min(d[i],d[i+1],d[i+2]);
  }
  x.putImageData(id,0,0);return c;
}
/* يقرأ إيصالاً واحداً ويرجع {bank, f} */
async function readReceipt(img,bk,label){
  var done=BATCH.filter(function(x){return x.state==='done';}).length,total=BATCH.length||1;
  prog(done/total,label+' — تجهيز أداة القراءة...');
  var w=await getWorker();
  try{
    /* القراءة الأولى: الصفحة كاملة */
    OCR_STAGE='full';prog(done/total,label+' — قراءة الصفحة...');
    await w.setParameters({tessedit_pageseg_mode:'3'});
    var full=(await w.recognize(ocrCanvas(img))).data.text||'';
    /* القراءة الثانية: كل صندوق لوحده (العنوان والقيمة كلٌ على حدة) — لأن القارئ أحياناً يتجاهل الصناديق */
    OCR_STAGE='rows';
    var p=prepCanvas(img),rows=[];
    await w.setParameters({tessedit_pageseg_mode:'6'});
    if(p.segs.length>=3&&p.segs.length<=16){
      for(var i=0;i<p.segs.length;i++){
        prog((done+0.3+0.7*i/p.segs.length)/total,label+' — السطر '+(i+1)+' من '+p.segs.length);
        var parts=splitRow(cropRow(p.canvas,p.segs[i][0],p.segs[i][1])),t=[];
        for(var j=0;j<2;j++)t.push(((await w.recognize(parts[j])).data.text||'').replace(/\s+/g,' ').trim());
        rows.push(t.join(' | '));
      }
    }else{
      prog((done+0.6)/total,label+' — قراءة ثانية...');
      rows=[(await w.recognize(p.canvas)).data.text||''];
    }
    var rowText=rows.join('\n'),all=full+'\n'+rowText;
    if(/فوري|fawry/i.test(all))bk='fawry';else if(/khartoum|بنكك|funds\s*transfer|تحويلات|trx/i.test(all))bk='bankk';
    return {bank:bk,f:mergeParsed(parseReceipt(full,bk),parseReceipt(rowText,bk,true),bk)};
  }finally{
    OCR_STAGE='';
    await w.setParameters({tessedit_pageseg_mode:'3'});
  }
}
function nd(s){return String(s||'').replace(/[٠-٩]/g,function(d){return d.charCodeAt(0)-1632;}).replace(/[۰-۹]/g,function(d){return d.charCodeAt(0)-1776;});}
function parseReceipt(text,bk,noReverse){
  var T=nd(text).replace(/[‎‏‪-‮]/g,''),o={};
  var lines=T.split(/\n+/).map(function(s){return s.trim();}).filter(Boolean);
  var AR=/[؀-ۿ]/;
  function find(re){for(var i=0;i<lines.length;i++)if(re.test(lines[i]))return i;return -1;}
  /* في السطور العربية يقلب القارئ ترتيب مجموعات الأرقام (0001 9166 1354 0170) فنرجعها لترتيبها */
  function runs(s){return (s.match(/\d[\d ]*\d/g)||[]).map(function(x){
    var g=x.trim().split(/\s+/);
    if(!noReverse&&AR.test(s)&&g.length>1&&g.every(function(p){return p.length===4;}))g.reverse();
    return g.join('');
  });}
  var MON=['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'];
  var dm=T.match(/(\d{1,2})\s*-\s*([A-Za-z0-9]{3})[A-Za-z]*\s*-\s*(\d{4})/),tm=null;
  if(dm){
    var mon=dm[2].toLowerCase().replace(/5/g,'s').replace(/0/g,'o').replace(/1/g,'l').replace(/8/g,'b');
    var mi=MON.indexOf(mon);
    if(mi>=0){
      var dl=lines.filter(function(l){return l.indexOf(dm[0])>=0;})[0]||'';
      tm=dl.match(/\d{1,2}:\d{2}(:\d{2})?/);
      o.date_text=dm[1]+'-'+MON[mi].charAt(0).toUpperCase()+MON[mi].slice(1)+'-'+dm[3]+(tm?' '+tm[0]:'');
    }
  }
  if(!o.date_text){
    var dd=T.match(/(\d{1,2}\/\d{1,2}\/\d{4})/);
    if(dd){var l2=lines.filter(function(l){return l.indexOf(dd[1])>=0;})[0]||'';tm=l2.match(/\d{1,2}:\d{2}(:\d{2})?/);o.date_text=dd[1]+(tm?' '+tm[0]:'');}
  }
  function acc(re){
    for(var i=0;i<lines.length;i++){
      if(!re.test(lines[i]))continue;
      var d=runs(lines[i]).filter(function(x){return x.length>=12;})[0];
      if(d){var nx=(lines[i+1]||'').replace(/\s/g,'');if(/^\d{1,4}$/.test(nx))d+=nx;return d;}
    }
    return '';
  }
  o.from_account=acc(/from\s*acc|من\s*(ال)?حساب/i);
  o.to_account=acc(/to\s*acc|[اإ]ل[يى]\s*(ال)?حساب/i);
  var longs=[];lines.forEach(function(l){runs(l).forEach(function(x){if(x.length>=14)longs.push(x);});});
  if(!o.from_account&&longs[0])o.from_account=longs[0];
  if(!o.to_account&&longs[1]&&longs[1]!==o.from_account)o.to_account=longs[1];
  var i=find(/trx|رقم\s*العمل|المرجعي|reference/i);
  if(i>=0){var t=runs(lines[i]).filter(function(x){return x.length>=8&&x.length<=14;})[0];if(t)o.trx=t;}
  if(!o.trx){var all=T.match(/\b\d{9,13}\b/g)||[];o.trx=all.filter(function(x){return bk==='bankk'?/^20\d{9}$/.test(x):true;})[0]||'';}
  i=find(/amount|المبلغ/i);
  var am=i>=0&&lines[i].match(/\d[\d,.]*\d/);
  if(!am)am=T.match(/\d{1,3}([,.]\d{3})+[.,]\d{2}\b|\d+\.\d{2}\b/);
  if(am){
    var raw=am[0],dec=raw.match(/[.,](\d{1,2})$/);
    var whole=(dec?raw.slice(0,-dec[0].length):raw).replace(/[.,]/g,'');
    o.amount=whole+(dec?'.'+(dec[1].length===1?dec[1]+'0':dec[1]):'');
  }
  var OTHER=/mobile|موبايل|comment|تعليق|amount|المبلغ|trx|date|التاريخ|from|من\s*حساب/i;
  function cleanName(s){return s.replace(/\b\S{0,2}\s*account|title|beneficiary|إسم|اسم|المرسل\s*(ال[يى]ه)?|المستفيد/gi,' ').replace(/\d/g,' ').replace(/[^\p{L}\s]/gu,' ').replace(/\s+/g,' ').trim().replace(/^[A-Za-z]{1,2}\s+(?=\S{3})/,'');}
  i=find(/title|المرسل\s*ال|المستفيد|beneficiary/i);
  if(i>=0){
    [i,i-1,i+1].some(function(k){var l=lines[k];if(!l||(k!==i&&OTHER.test(l)))return false;var n=cleanName(l);
      if(AR.test(n))n=n.split(' ').filter(function(w){return !/^[A-Za-z]+$/.test(w);}).join(' ');
      if(n.length>=3){o.to_name=n;return true;}return false;});
  }
  i=find(/mobile|موبايل|هاتف/i);
  if(i>=0){var mb=runs(lines[i]).filter(function(x){return x.length>=9;})[0];if(mb)o.mobile=mb;}
  i=find(/comment|تعليق/i);
  if(i>=0){var c=lines[i].replace(/comment|التعليق|تعليق|[:|\[\](){}«»]/gi,'').replace(/\s+/g,' ').trim();if(c&&!/^[\[(]?\s*n\s*\/?\s*a\s*[\])]?$/i.test(c))o.comment=c;}
  return o;
}

/* ---------- الفحص والحفظ ---------- */
function checksHtml(list){return list.map(function(c){return '<li class="c-'+c.level+'"><b>'+ICON[c.level]+'</b><span>'+esc(c.ar)+'</span></li>';}).join('');}
async function saveAll(){
  var done=BATCH.filter(function(x){return x.state==='done';});
  if(!done.length||done.length!==BATCH.length){toast('انتظر حتى تنتهي القراءة');return;}
  $('btnSaveAll').disabled=true;
  try{
    var j=await api('/api/bankk/save_batch',{items:done.map(function(it){return Object.assign(itemData(it),{image:it.img});})});
    var rej=j.saved.filter(function(r){return r.status==='rejected';}).length;
    toast('تم حفظ '+j.saved.length+' إيصال'+(rej?' — منها '+rej+' مرفوض':''));
    BATCH=[];renderBatch();$('ocrBox').style.display='none';await loadList();
  }catch(e){toast(e.message);updateSummary();}
}

/* ---------- الإعدادات ---------- */
function lines2list(v){return v.split(/\n+/).map(function(s){return s.trim();}).filter(Boolean);}
function fillCfg(){
  $('c_bankk').value=(CFG.bankk_accounts||[]).join('\n');$('c_fawry').value=(CFG.fawry_accounts||[]).join('\n');
  $('c_names').value=(CFG.names||[]).join('\n');$('c_age').value=CFG.max_age_days||3;
  var admin=ME&&ME.role==='admin';
  ['c_bankk','c_fawry','c_names','c_age'].forEach(function(id){$(id).disabled=!admin;});
  $('btnCfg').style.display=admin?'':'none';
  $('cfgNote').textContent=admin?'':'المدير فقط يستطيع تعديل الإعدادات';
  var empty=!(CFG.bankk_accounts||[]).length&&!(CFG.fawry_accounts||[]).length;
  $('cfgWarn').style.display=empty?'block':'none';
  if(empty&&admin)$('cfgCard').open=true;
}
async function saveCfg(){
  try{
    var j=await api('/api/bankk/config',{bankk_accounts:lines2list($('c_bankk').value),fawry_accounts:lines2list($('c_fawry').value),names:lines2list($('c_names').value),max_age_days:$('c_age').value});
    CFG=j.config;fillCfg();toast('تم حفظ الإعدادات');scheduleCheck(0);
  }catch(e){toast(e.message);}
}

/* ---------- القائمة ---------- */
async function loadList(){
  var j=await api('/api/bankk');LIST=j.receipts||[];CFG=j.config||{};fillCfg();renderList();
}
function renderList(){
  var q=$('q').value.trim().toLowerCase(),fs=$('fs').value,fb=$('fb').value,d1=$('fd1').value,d2=$('fd2').value;
  var qd=nd(q).replace(/\s/g,'');
  var list=LIST.filter(function(r){
    if(fs&&r.status!==fs)return false;if(fb&&r.bank!==fb)return false;
    var sd=String(r.saved_at||'').slice(0,10);if(d1&&sd<d1)return false;if(d2&&sd>d2)return false;
    if(!q)return true;
    var hay=[r.trx,r.from_account,r.to_account,r.to_name,r.ticket,r.note,r.comment,r.amount].join(' ').toLowerCase();
    return hay.indexOf(q)>=0||(qd&&hay.replace(/\s/g,'').indexOf(qd)>=0);
  }).slice().reverse();
  var tot={n:list.length,ver:0,verN:0,pen:0,rej:0};
  list.forEach(function(r){var a=parseFloat(String(r.amount||'').replace(/,/g,''))||0;if(r.status==='verified'){tot.ver+=a;tot.verN++;}else if(r.status==='rejected')tot.rej++;else tot.pen++;});
  $('kpis').innerHTML='<div class="kpi"><div class="l">عدد الإيصالات</div><div class="v">'+tot.n+'</div></div>'
    +'<div class="kpi"><div class="l">مبالغ وصلت فعلاً ('+tot.verN+')</div><div class="v" style="color:var(--ok)">'+money(tot.ver)+'</div></div>'
    +'<div class="kpi"><div class="l">بانتظار التأكيد</div><div class="v" style="color:var(--warn)">'+tot.pen+'</div></div>'
    +'<div class="kpi"><div class="l">مرفوضة / مزوّرة</div><div class="v" style="color:var(--bad)">'+tot.rej+'</div></div>';
  $('emptyMsg').style.display=list.length?'none':'block';
  var canEdit=can('edit'),admin=ME&&ME.role==='admin';
  $('rows').innerHTML=list.map(function(r){
    var v=VERD[r.verdict]||VERD.warn;
    var st=canEdit?('<select onchange="setStatus('+r.id+',this.value)">'+Object.keys(STAT).map(function(k){return '<option value="'+k+'"'+(r.status===k?' selected':'')+'>'+STAT[k]+'</option>';}).join('')+'</select>'):esc(STAT[r.status]||r.status);
    return '<tr>'
      +'<td>'+(r.image?'<img loading="lazy" src="/api/bankk/image?id='+r.id+'" onclick="showImg('+r.id+')" alt="">':'')+'</td>'
      +'<td><span class="bk '+(r.bank==='fawry'?'fawry':'')+'">'+(r.bank==='fawry'?'فوري':'بنكك')+'</span></td>'
      +'<td class="num">'+esc(r.date_text)+'</td><td class="num">'+esc(r.trx)+'</td>'
      +'<td class="num"><b>'+money(r.amount)+'</b></td><td>'+esc(r.to_name)+'</td><td class="num">'+esc(r.to_account)+'</td>'
      +'<td><span class="badge '+v[1]+'" onclick="showChecks('+r.id+')">'+v[0]+'</span></td>'
      +'<td>'+st+'</td><td class="num" title="'+esc(r.saved_by||'')+'">'+esc(String(r.saved_at||'').slice(0,16))+'</td>'
      +'<td>'+(admin?'<button class="btn btn-sm" onclick="delRec('+r.id+')" title="حذف">🗑</button>':'')+'</td></tr>';
  }).join('');
}
function byId(id){return LIST.filter(function(r){return r.id===id;})[0];}
function openModal(html){$('modalBody').innerHTML=html;$('modal').classList.add('on');}
function closeModal(){$('modal').classList.remove('on');}
document.addEventListener('keydown',function(e){if(e.key==='Escape')closeModal();});
function showImg(id){openModal('<img src="/api/bankk/image?id='+id+'" alt="">');}
function showChecks(id){
  var r=byId(id);if(!r)return;
  openModal('<div class="box"><ul class="checks">'+checksHtml(r.checks||[])+'</ul>'
    +(r.note?'<div class="vnote">ملاحظة: '+esc(r.note)+'</div>':'')
    +'<div class="vnote">حُفظ بواسطة '+esc(r.saved_by||'')+' — '+esc(r.saved_at||'')+'</div>'
    +'<div class="actions"><button class="btn" onclick="closeModal()">إغلاق</button></div></div>');
}
async function setStatus(id,st){try{await api('/api/bankk/status',{id:id,status:st});var r=byId(id);if(r)r.status=st;renderList();toast('تم تحديث الحالة');}catch(e){toast(e.message);loadList();}}
async function delRec(id){
  var r=byId(id);if(!r||!confirm('حذف الإيصال '+(r.trx||'')+' نهائياً؟ لا يمكن التراجع.'))return;
  try{await api('/api/bankk/delete',{id:id});await loadList();toast('تم الحذف');}catch(e){toast(e.message);}
}

async function init(){
  try{var s=await (await fetch('/api/settings')).json();if(s&&s.settings&&s.settings.theme)document.documentElement.setAttribute('data-theme',s.settings.theme);}catch(e){}
  try{ME=(await api('/api/me')).user;}catch(e){return;}
  try{await loadList();}catch(e){toast(e.message);}
}
init();
</script>
</body>
</html>
"""


BANNER_FILES = {
    "/brand-left.jpg": ("left_man.jpg", "image/jpeg"),
    "/brand-right.jpg": ("right_man.jpg", "image/jpeg"),
    "/brand-name.png": ("name.png", "image/png"),
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    # ---------- helpers ----------
    def _json(self, data, code=200, extra_headers=None):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _err(self, code, msg, status=400):
        self._json({"status": "error", "code": code, "message": msg}, status)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return {}

    def _session_token(self):
        cookie = self.headers.get("Cookie", "") or ""
        for part in cookie.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "session" and v:
                return v
        return None

    def current_user(self):
        token = self._session_token()
        if not token:
            return None
        username = SESSIONS.get(token)
        if not username:
            return None
        user = find_user(username)
        if not user or not user.get("active", True):
            return None
        return user

    def guard(self, perm=None, admin=False):
        user = self.current_user()
        if not user:
            self._err("login_required", "يجب تسجيل الدخول", 401)
            return None
        if admin and user.get("role") != "admin":
            self._err("admin_only", "هذه العملية للمدير فقط", 403)
            return None
        if perm and user.get("role") != "admin" and not user.get("perms", {}).get(perm):
            self._err("perm_denied", "لا تملك صلاحية لهذه العملية", 403)
            return None
        return user

    def _page(self, html):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def guard_lab(self):
        user = self.current_user()
        if not user:
            self._err("login_required", "يجب تسجيل الدخول", 401)
            return None
        if user.get("role") != "admin" and not user.get("perms", {}).get("lab"):
            self._err("perm_denied", "لا تملك صلاحية المعمل", 403)
            return None
        return user

    # ---------- GET ----------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            body = HTML_CONTENT.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if path in BANNER_FILES:
            fname, ctype = BANNER_FILES[path]
            fpath = os.path.join(APP_DIR, fname)
            if not os.path.exists(fpath):
                self.send_response(404)
                self.end_headers()
                return
            with open(fpath, "rb") as fh:
                body = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/lab":
            self._page(LAB_HTML)
            return

        if path == "/cbc-print":
            self._page(CBC_PRINT_HTML)
            return

        if path == "/api/lab/lookup":
            if not self.guard_lab():
                return
            raw = unquote(parse_qs(parsed.query).get("ticket", [""])[0])
            p = find_patient_by_ticket(load_patients(), raw)
            self._json({"status": "ok", "patient": cbc_patient_view(p) if p else None,
                        "fields": CBC_FIELDS})
            return

        if path == "/api/cbc/get":
            user = self.current_user()
            if not user:
                self._err("login_required", "يجب تسجيل الدخول", 401)
                return
            perms = user.get("perms", {})
            if user.get("role") != "admin" and not (perms.get("view") or perms.get("print") or perms.get("lab")):
                self._err("perm_denied", "لا تملك صلاحية لهذه العملية", 403)
                return
            try:
                pid = int(parse_qs(parsed.query).get("id", [""])[0])
            except ValueError:
                self._err("not_found", "غير موجود", 400)
                return
            p = next((x for x in load_patients() if x.get("id") == pid), None)
            if not p:
                self._err("not_found", "غير موجود", 404)
                return
            self._json({"status": "ok", "patient": cbc_patient_view(p), "fields": CBC_FIELDS})
            return

        if path == "/reports":
            body = REPORTS_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/bankk":
            self._page(BANKK_HTML)
            return

        if path == "/api/bankk":
            if not self.guard(perm="view"):
                return
            try:
                store = load_receipts_store()
            except TamperError:
                self._err("tamper", "ملف الإيصالات receipts.json تالف أو تم تعديله من الخارج", 500)
                return
            self._json({"status": "ok", "receipts": store["receipts"], "config": store["config"]})
            return

        if path == "/api/bankk/image":
            if not self.guard(perm="view"):
                return
            try:
                rid = int(parse_qs(parsed.query).get("id", [""])[0])
                store = load_receipts_store()
            except (ValueError, TamperError):
                self.send_error(404)
                return
            rec = next((r for r in store["receipts"] if r.get("id") == rid), None)
            fname = os.path.basename(str((rec or {}).get("image") or ""))
            fpath = os.path.join(RECEIPTS_IMG_DIR, fname)
            if not fname or not os.path.isfile(fpath):
                self.send_error(404)
                return
            with open(fpath, "rb") as fh:
                body = fh.read()
            ext = fname.rsplit(".", 1)[-1].lower()
            self.send_response(200)
            self.send_header("Content-Type", {"png": "image/png", "webp": "image/webp"}.get(ext, "image/jpeg"))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, max-age=3600")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/ping":
            # فحص صحة بسيط - يُستخدم لمنع تشغيل نسختين في نفس الوقت
            self._json({"status": "ok", "app": APP_TAG, "pid": os.getpid()})
            return

        if path == "/api/settings":
            self._json({"status": "ok", "settings": load_settings()})
            return

        if path == "/api/me":
            user = self.current_user()
            if not user:
                self._err("login_required", "غير مسجل", 401)
                return
            self._json({"status": "ok", "user": public_user(user)})
            return

        if path == "/api/patients":
            if not self.guard(perm="view"):
                return
            patients = load_patients()
            self._json({"status": "ok", "data": patients, "count": len(patients),
                        "next_ticket_number": peek_next_ticket_number(patients),
                        "warning": DATA_STATUS["warning"],
                        "last_edit": load_settings().get("last_edit", "")})
            return

        if path == "/api/search":
            if not self.guard(perm="view"):
                return
            q = unquote(parse_qs(parsed.query).get("q", [""])[0]).lower().strip()
            patients = load_patients()
            if not q:
                self._json({"status": "ok", "data": patients, "count": len(patients)})
                return
            results = [p for p in patients if q in " ".join([
                str(p.get("name", "")), str(p.get("age", "")),
                str(p.get("gender", "")), str(p.get("complaint", "")),
                str(p.get("date", "")), str(p.get("ticket_label", "")),
            ]).lower()]
            self._json({"status": "ok", "data": results, "count": len(results)})
            return

        if path == "/api/users":
            if not self.guard(admin=True):
                return
            for u in load_users():
                u["perms"]["lab"] = bool(u.get("perms", {}).get("lab"))
            self._json({"status": "ok", "data": [public_user(u) for u in load_users()]})
            return

        if path == "/api/backups":
            if not self.guard(admin=True):
                return
            self._json({"status": "ok", "data": list_backups()})
            return

        if path == "/api/export.csv":
            if not self.guard(admin=True):
                return
            lang = parse_qs(parsed.query).get("lang", ["ar"])[0]
            headers = (["Ticket number", "Name", "Age", "Gender", "Complaint", "Payment method", "Amount", "Date"] if lang == "en"
                       else ["رقم التذكرة", "الاسم", "العمر", "الجنس", "الشكوى", "طريقة الدفع", "المبلغ", "التاريخ"])
            lines = [",".join('"%s"' % h for h in headers)]
            for p in load_patients():
                g = p.get("gender", "")
                if lang == "en":
                    g = "Male" if g == "ذكر" else ("Female" if g == "أنثى" else g)
                payment = p.get("payment_method", "")
                if lang == "en":
                    payment = "Cash" if payment == "cash" else ("Transfer" if payment == "transfer" else payment)
                row = [str(p.get("ticket_label") or p.get("ticket_no", p.get("id", ""))), p.get("name", ""), p.get("age", ""),
                       g, p.get("complaint", ""), payment, p.get("amount", ""), p.get("date", "")]
                lines.append(",".join('"%s"' % str(c).replace('"', '""') for c in row))
            body = ("\ufeff" + "\r\n".join(lines)).encode("utf-8")
            fname = "patients_%s.csv" % datetime.now().strftime("%Y%m%d_%H%M")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % fname)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/users":
            if not self.guard(admin=True):
                return
            for u in load_users():
                u["perms"]["lab"] = bool(u.get("perms", {}).get("lab"))
            self._json({"status": "ok", "data": [public_user(u) for u in load_users()]})
            return

        if path == "/api/export.csv":
            if not self.guard(admin=True):
                return
            lang = parse_qs(parsed.query).get("lang", ["ar"])[0]
            headers = (["Ticket number", "Name", "Age", "Gender", "Complaint", "Payment method", "Amount", "Date"] if lang == "en"
                       else ["رقم التذكرة", "الاسم", "العمر", "الجنس", "الشكوى", "طريقة الدفع", "المبلغ", "التاريخ"])
            lines = [",".join('"%s"' % h for h in headers)]
            for p in load_patients():
                g = p.get("gender", "")
                if lang == "en":
                    g = "Male" if g == "ذكر" else ("Female" if g == "أنثى" else g)
                payment = p.get("payment_method", "")
                if lang == "en":
                    payment = "Cash" if payment == "cash" else ("Transfer" if payment == "transfer" else payment)
                row = [str(p.get("ticket_label") or p.get("ticket_no", p.get("id", ""))), p.get("name", ""), p.get("age", ""),
                       g, p.get("complaint", ""), payment, p.get("amount", ""), p.get("date", "")]
                lines.append(",".join('"%s"' % str(c).replace('"', '""') for c in row))
            body = ("\ufeff" + "\r\n".join(lines)).encode("utf-8")
            fname = "patients_%s.csv" % datetime.now().strftime("%Y%m%d_%H%M")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % fname)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_error(404)

    # ---------- POST ----------
    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/login":
            self.handle_login()
            return

        if path == "/api/reset-sessions":
            # local-only: called when the exe is launched again while already running
            if self.headers.get("X-Local-Reset") == "1" and self.client_address[0] in ("127.0.0.1", "::1"):
                SESSIONS.clear()
                self._json({"status": "ok"}, 200, [("Set-Cookie", "session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")])
            else:
                self._err("forbidden", "forbidden", 403)
            return

        if path == "/api/logout":
            token = self._session_token()
            if token:
                SESSIONS.pop(token, None)
            self._json({"status": "ok"}, 200, [("Set-Cookie", "session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")])
            return

        if path == "/api/settings":
            body = self._read_body()
            s = load_settings()
            lang = str(body.get("lang", "")).strip()
            theme = str(body.get("theme", "")).strip()
            if lang in ("ar", "en"):
                s["lang"] = lang
            if theme in ("dark", "light"):
                s["theme"] = theme
            save_settings(s)
            self._json({"status": "ok", "settings": s})
            return

        if path == "/api/password":
            user = self.guard()
            if not user:
                return
            body = self._read_body()
            cur = str(body.get("current", ""))
            new = str(body.get("new", ""))
            if not verify_password(cur, user.get("password", "")):
                self._err("bad_pass", "كلمة المرور الحالية غير صحيحة", 400)
                return
            if len(new) < 6:
                self._err("password_short", "كلمة المرور 6 أحرف على الأقل", 400)
                return
            users = load_users()
            for u in users:
                if u["username"].lower() == user["username"].lower():
                    u["password"] = hash_password(new)
                    break
            save_users(users)
            self._json({"status": "ok", "message": "تم تغيير كلمة المرور"})
            return

        if path == "/api/add":
            if not self.guard(perm="add"):
                return
            body = self._read_body()
            name = str(body.get("name", "")).strip()
            if not name:
                self._err("name_required", "الاسم مطلوب", 400)
                return
            patients = load_patients()
            t_no, t_letter = allocate_ticket(patients)
            patient = {
                "id": next_id(patients),
                "ticket_no": t_no,
                "ticket_letter": t_letter,
                "ticket_label": "%d%s" % (t_no, t_letter),
                "name": name,
                "age": str(body.get("age", "")).strip(),
                "gender": str(body.get("gender", "")).strip(),
                "complaint": str(body.get("complaint", "")).strip(),
                "payment_method": str(body.get("payment_method", "")).strip(),
                "amount": str(body.get("amount", "")).strip(),
                "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "day": business_day(),
            }
            patients.append(patient)
            save_patients(patients)
            touch_last_edit()
            self._json({"status": "ok", "message": "تم حفظ بيانات المريض", "data": patient,
                        "last_edit": load_settings().get("last_edit", "")})
            return

        if path == "/api/lab/save":
            user = self.guard_lab()
            if not user:
                return
            body = self._read_body() or {}
            try:
                pid = int(body.get("id"))
            except (TypeError, ValueError):
                self._err("not_found", "غير موجود", 400)
                return
            vals_in = body.get("values")
            if not isinstance(vals_in, dict):
                self._err("no_values", "لم يتم إدخال أي قيمة", 400)
                return
            allowed = {f["key"] for f in CBC_FIELDS}
            vals = {}
            for k, v in vals_in.items():
                if k not in allowed:
                    continue
                kind = CBC_KIND.get(k, "num")
                s = _digits_ascii(v).strip()[:(40 if kind == "text" else 12)]
                if not s:
                    continue
                if kind != "text" and not re.match(r"^[0-9.,<>+-]+$", s):
                    self._err("bad_value", "قيمة غير صالحة في الحقل " + str(k), 400)
                    return
                vals[k] = s
            if not vals:
                self._err("no_values", "لم يتم إدخال أي قيمة", 400)
                return
            patients = load_patients()
            target = None
            for p in patients:
                if p.get("id") == pid:
                    target = p
                    break
            if target is None:
                self._err("not_found", "غير موجود", 404)
                return
            now = datetime.now().strftime("%Y-%m-%d %H:%M")
            old = target.get("cbc") or {}
            target["cbc"] = {
                "values": vals,
                "saved_at": now,
                "first_saved_at": old.get("first_saved_at") or now,
                "saved_by": user.get("name") or user.get("username", ""),
            }
            save_patients(patients)
            touch_last_edit()
            self._json({"status": "ok", "message": "تم حفظ النتيجة", "patient": cbc_patient_view(target)})
            return

        if path.startswith("/api/delete/"):
            if not self.guard(perm="delete"):
                return
            try:
                pid = int(path.split("/api/delete/")[1])
            except ValueError:
                self._err("not_found", "غير موجود", 400)
                return
            patients = load_patients()
            new_list = [p for p in patients if p["id"] != pid]
            if len(new_list) == len(patients):
                self._err("not_found", "غير موجود", 404)
                return
            save_patients(new_list)
            touch_last_edit()
            self._json({"status": "ok", "message": "تم حذف بيانات المريض",
                        "last_edit": load_settings().get("last_edit", "")})
            return

        if path.startswith("/api/update/"):
            if not self.guard(perm="edit"):
                return
            try:
                pid = int(path.split("/api/update/")[1])
            except ValueError:
                self._err("not_found", "غير موجود", 400)
                return
            body = self._read_body()
            patients = load_patients()
            found = False
            for p in patients:
                if p["id"] == pid:
                    p["name"] = str(body.get("name", p["name"])).strip()
                    p["age"] = str(body.get("age", p["age"])).strip()
                    p["gender"] = str(body.get("gender", p["gender"])).strip()
                    p["complaint"] = str(body.get("complaint", p.get("complaint", ""))).strip()
                    p["payment_method"] = str(body.get("payment_method", p.get("payment_method", ""))).strip()
                    p["amount"] = str(body.get("amount", p.get("amount", ""))).strip()
                    found = True
                    break
            if not found:
                self._err("not_found", "غير موجود", 404)
                return
            save_patients(patients)
            touch_last_edit()
            self._json({"status": "ok", "message": "تم تحديث البيانات",
                        "last_edit": load_settings().get("last_edit", "")})
            return

        if path in ("/api/bankk/check", "/api/bankk/save", "/api/bankk/status",
                    "/api/bankk/delete", "/api/bankk/config",
                    "/api/bankk/check_batch", "/api/bankk/save_batch"):
            self.handle_bankk(path)
            return

        if path == "/api/backups/create":
            if not self.guard(admin=True):
                return
            name = manual_backup(load_patients())
            self._json({"status": "ok", "message": "تم إنشاء نسخة احتياطية", "name": name})
            return

        if path == "/api/backups/restore":
            if not self.guard(admin=True):
                return
            body = self._read_body()
            name = str(body.get("name", "")).strip()
            if not name or "/" in name or "\\" in name or not name.endswith(".pmbak"):
                self._err("not_found", "اسم غير صالح", 400)
                return
            fpath = os.path.join(BACKUP_DIR, name)
            if not os.path.exists(fpath):
                self._err("not_found", "النسخة غير موجودة", 404)
                return
            env = _read_json(fpath)
            try:
                data = decrypt_store(env) if env else None
            except Exception:
                data = None
            if not isinstance(data, list):
                self._err("not_found", "النسخة تالفة", 400)
                return
            try:
                manual_backup(load_patients(), "manual")
            except Exception:
                pass
            save_patients(data)
            touch_last_edit()
            self._json({"status": "ok", "message": "تمت الاستعادة", "count": len(data)})
            return

        if path == "/api/users":
            if not self.guard(admin=True):
                return
            body = self._read_body()
            username = str(body.get("username", "")).strip()
            password = str(body.get("password", ""))
            name = str(body.get("name", "")).strip() or username
            perms_in = body.get("perms", {}) or {}

            if not username:
                self._err("username_required", "اسم المستخدم مطلوب", 400)
                return
            if len(password) < 6:
                self._err("password_short", "كلمة المرور 6 أحرف على الأقل", 400)
                return
            if find_user(username):
                self._err("user_exists", "اسم المستخدم موجود بالفعل", 400)
                return

            users = load_users()
            users.append({
                "username": username,
                "name": name,
                "password": hash_password(password),
                "role": "user",
                "perms": {p: bool(perms_in.get(p)) for p in PERMS},
                "active": True,
                "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
            })
            save_users(users)
            self._json({"status": "ok", "message": "تمت إضافة المستخدم"})
            return

        if path == "/api/users/update":
            if not self.guard(admin=True):
                return
            body = self._read_body()
            username = str(body.get("username", "")).strip()
            users = load_users()
            target = None
            for u in users:
                if u["username"].lower() == username.lower():
                    target = u
                    break
            if not target:
                self._err("not_found", "المستخدم غير موجود", 404)
                return
            if target.get("role") == "admin":
                self._err("admin_locked", "لا يمكن تعديل صلاحيات المدير", 403)
                return

            if "perms" in body and isinstance(body["perms"], dict):
                target["perms"] = {p: bool(body["perms"].get(p)) for p in PERMS}
            if "password" in body and str(body["password"]):
                pw = str(body["password"])
                if len(pw) < 6:
                    self._err("password_short", "كلمة المرور 6 أحرف على الأقل", 400)
                    return
                target["password"] = hash_password(pw)
            if "active" in body:
                target["active"] = bool(body["active"])
            if "name" in body and str(body["name"]).strip():
                target["name"] = str(body["name"]).strip()

            save_users(users)
            self._json({"status": "ok", "message": "تم التحديث"})
            return

        if path == "/api/users/delete":
            if not self.guard(admin=True):
                return
            body = self._read_body()
            username = str(body.get("username", "")).strip()
            users = load_users()
            target = None
            for u in users:
                if u["username"].lower() == username.lower():
                    target = u
                    break
            if not target:
                self._err("not_found", "المستخدم غير موجود", 404)
                return
            if target.get("role") == "admin":
                self._err("admin_locked", "لا يمكن حذف حساب المدير", 403)
                return
            users = [u for u in users if u["username"].lower() != username.lower()]
            save_users(users)
            for token, uname in list(SESSIONS.items()):
                if uname.lower() == username.lower():
                    SESSIONS.pop(token, None)
            self._json({"status": "ok", "message": "تم حذف المستخدم"})
            return

        self.send_error(404)

    def handle_bankk(self, path):
        need = {"/api/bankk/check": "add", "/api/bankk/save": "add", "/api/bankk/status": "edit",
                "/api/bankk/check_batch": "add", "/api/bankk/save_batch": "add"}
        is_admin = path in ("/api/bankk/delete", "/api/bankk/config")
        user = self.guard(perm=need.get(path), admin=is_admin)
        if not user:
            return
        body = self._read_body() or {}
        with RECEIPTS_LOCK:
            try:
                store = load_receipts_store()
            except TamperError:
                self._err("tamper", "ملف الإيصالات receipts.json تالف أو تم تعديله من الخارج", 500)
                return

            if path == "/api/bankk/check":
                rec = _rc_clean(body)
                if not rec["image_hash"]:
                    raw, _ = _rc_decode_image(body.get("image"))
                    if raw:
                        rec["image_hash"] = hashlib.sha256(raw).hexdigest()
                self._json({"status": "ok", "result": analyze_receipt(rec, store)})
                return

            def save_one(item):
                rec = _rc_clean(item)
                raw, ext = _rc_decode_image(item.get("image"))
                if raw and not rec["image_hash"]:
                    rec["image_hash"] = hashlib.sha256(raw).hexdigest()
                result = analyze_receipt(rec, store)
                rid = max([r.get("id", 0) for r in store["receipts"]] + [0]) + 1
                status = str(item.get("status", ""))
                if status not in RECEIPT_STATUSES:
                    status = "rejected" if result["verdict"] == "fail" else "pending"
                rec.update({
                    "id": rid, "verdict": result["verdict"], "checks": result["checks"], "status": status,
                    "image": "", "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "saved_by": user.get("username", ""),
                })
                if raw:
                    os.makedirs(RECEIPTS_IMG_DIR, exist_ok=True)
                    fname = "receipt_%d_%s.%s" % (rid, datetime.now().strftime("%Y%m%d%H%M%S"), ext)
                    with open(os.path.join(RECEIPTS_IMG_DIR, fname), "wb") as fh:
                        fh.write(raw)
                    rec["image"] = fname
                store["receipts"].append(rec)
                return rec

            def batch_items():
                items = body.get("items")
                return [it for it in (items if isinstance(items, list) else []) if isinstance(it, dict)][:200]

            if path == "/api/bankk/save":
                rec = save_one(body)
                save_receipts_store(store)
                self._json({"status": "ok", "receipt": rec})
                return

            if path == "/api/bankk/save_batch":
                saved = [save_one(it) for it in batch_items()]
                if saved:
                    save_receipts_store(store)
                self._json({"status": "ok", "saved": [{k: r[k] for k in ("id", "trx", "status", "verdict")} for r in saved]})
                return

            if path == "/api/bankk/check_batch":
                # كل إيصال يُفحص مقابل المحفوظ + الإيصالات التي قبله في نفس المجموعة
                recs = [_rc_clean(it) for it in batch_items()]
                results = []
                for i, rec in enumerate(recs):
                    earlier = []
                    for j in range(i):
                        e = dict(recs[j])
                        e["id"] = "batch-%d" % j
                        e["_batch"] = j + 1
                        earlier.append(e)
                    tmp = {"config": store["config"], "receipts": store["receipts"] + earlier}
                    results.append(analyze_receipt(rec, tmp))
                self._json({"status": "ok", "results": results})
                return

            try:
                rid = int(body.get("id"))
            except (TypeError, ValueError):
                rid = None

            if path == "/api/bankk/status":
                status = str(body.get("status", ""))
                rec = next((r for r in store["receipts"] if r.get("id") == rid), None)
                if not rec or status not in RECEIPT_STATUSES:
                    self._err("not_found", "الإيصال غير موجود", 404)
                    return
                rec["status"] = status
                rec["status_by"] = user.get("username", "")
                rec["status_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                save_receipts_store(store)
                self._json({"status": "ok"})
                return

            if path == "/api/bankk/delete":
                rec = next((r for r in store["receipts"] if r.get("id") == rid), None)
                if not rec:
                    self._err("not_found", "الإيصال غير موجود", 404)
                    return
                store["receipts"] = [r for r in store["receipts"] if r.get("id") != rid]
                save_receipts_store(store)
                fname = os.path.basename(str(rec.get("image") or ""))
                if fname:
                    try:
                        os.remove(os.path.join(RECEIPTS_IMG_DIR, fname))
                    except OSError:
                        pass
                self._json({"status": "ok"})
                return

            if path == "/api/bankk/config":
                def clean_list(v, digits=False):
                    out = []
                    for x in (v if isinstance(v, list) else []):
                        x = str(x).strip()[:120]
                        if x and (not digits or _rc_digits(x)):
                            out.append(x)
                    return out[:20]
                try:
                    age = max(1, min(60, int(float(body.get("max_age_days") or 3))))
                except (TypeError, ValueError):
                    age = 3
                store["config"] = {
                    "bankk_accounts": clean_list(body.get("bankk_accounts"), True),
                    "fawry_accounts": clean_list(body.get("fawry_accounts"), True),
                    "names": clean_list(body.get("names")),
                    "max_age_days": age,
                }
                save_receipts_store(store)
                self._json({"status": "ok", "config": store["config"]})
                return

    def handle_login(self):
        body = self._read_body()
        username = str(body.get("username", "")).strip()
        password = str(body.get("password", ""))

        if not username or not password:
            self._err("login_required", "أدخل اسم المستخدم وكلمة المرور", 400)
            return

        user = find_user(username)
        if not user or not verify_password(password, user.get("password", "")):
            self._err("bad_credentials", "اسم المستخدم أو كلمة المرور غير صحيحة", 401)
            return
        if not user.get("active", True):
            self._err("inactive", "هذا الحساب موقوف — راجع المدير", 403)
            return

        token = secrets.token_urlsafe(32)
        SESSIONS[token] = user["username"]
        self._json(
            {"status": "ok", "user": public_user(user)},
            200,
            [("Set-Cookie", f"session={token}; Path=/; HttpOnly; SameSite=Lax")],
        )


def open_browser():
    webbrowser.open(f"http://localhost:{ACTIVE_PORT}")


def _port_is_free(port):
    """
    فحص المنفذ بدون SO_REUSEADDR.
    لازم يكون بدون SO_REUSEADDR لأن ويندوز يسمح بـ hijack لمنفذ مشغول
    إذا الكوكي مفعّل (وهو افتراضي في ThreadingHTTPServer).
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        try:
            s.close()
        except OSError:
            pass


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    """
    نفس ThreadingHTTPServer لكنه لا يطبع Traceback عندما يقطع المتصفح الاتصال
    (WinError 10053 / 10054) - وهو أمر طبيعي وليس خطأ.
    """

    daemon_threads = True
    allow_reuse_address = False

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (
            ConnectionAbortedError,
            ConnectionResetError,
            BrokenPipeError,
            TimeoutError,
        )):
            return
        # أخطاء الشبكة المعتادة على ويندوز
        if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (
            10053, 10054, 10038, 10058,
        ):
            return
        super().handle_error(request, client_address)


def _probe_app(port, timeout=0.6):
    """
    يتحقق إن كان المنفذ يخدم نسخة شغّالة من نفس البرنامج.
    يرجع True لو النسخة موجودة وتعمل.
    """
    import urllib.request
    try:
        with urllib.request.urlopen(
            "http://127.0.0.1:%d/api/ping" % port, timeout=timeout
        ) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        return isinstance(data, dict) and data.get("app") == APP_TAG
    except Exception:
        return False


def _pick_server(preferred):
    """يختار منفذاً متاحاً - مهم عند نقل البرنامج لجهاز فيه برنامج على نفس المنفذ"""
    last_err = None
    for p in range(preferred, preferred + 25):
        srv = None
        try:
            if not _port_is_free(p):
                last_err = OSError("port %d is already in use" % p)
                continue
            srv = QuietThreadingHTTPServer(("127.0.0.1", p), Handler)
            return srv, p
        except OSError as e:
            last_err = e
            if srv is not None:
                try:
                    srv.server_close()
                except Exception:
                    pass
    raise last_err if last_err else OSError("no free port found")


_STAR_FONT = {
    "B": ["**** ", "*   *", "**** ", "*   *", "**** "],
    "A": [" *** ", "*   *", "*****", "*   *", "*   *"],
    "D": ["**** ", "*   *", "*   *", "*   *", "**** "],
    "W": ["*   *", "*   *", "* * *", "** **", "*   *"],
    "I": ["*****", "  *  ", "  *  ", "  *  ", "*****"],
}


def star_banner(word="BADAWI"):
    """اسم BADAWI مرسوم بالنجوم داخل إطار من الأشكال"""
    rows = ["   ".join(_STAR_FONT[ch][r] for ch in word) for r in range(5)]
    width = len(rows[0])
    edge = "  " + "<>*" * 18 + "<>"
    out = [edge, "  *" + " " * (len(edge) - 4) + "*"]
    pad = (len(edge) - 4 - width) // 2
    for r in rows:
        line = " " * pad + r
        out.append("  *" + line.ljust(len(edge) - 4) + "*")
    out.append("  *" + " " * (len(edge) - 4) + "*")
    out.append("  *" + "~ ~ BADAWI PROJECT ~ ~".center(len(edge) - 4) + "*")
    out.append(edge)
    return out


def main():
    global ACTIVE_PORT

    # منع تشغيل نسختين في نفس الوقت:
    # لو في نسخة شغّالة أصلاً على نفس المنفذ، نفتح المتصفح عليها ونخرج بهدوء.
    if _probe_app(PORT):
        msg = star_banner() + [
            "    Already running - opening the browser",
            "    URL    : http://localhost:%d" % PORT,
            "  " + "<>*" * 18 + "<>",
        ]
        if sys.stdout is not None:
            try:
                for _line in msg:
                    print(_line)
                sys.stdout.flush()
            except Exception:
                pass
        # force the login page: clear any session left from the previous run
        try:
            import urllib.request
            _rq = urllib.request.Request("http://127.0.0.1:%d/api/reset-sessions" % PORT, data=b"{}", method="POST", headers={"X-Local-Reset": "1", "Content-Type": "application/json"})
            urllib.request.urlopen(_rq, timeout=2).read()
        except Exception:
            pass
        if not _OPTS.get("no_browser"):
            webbrowser.open(f"http://localhost:{PORT}")
        return 0

    converted = init_secret_key()
    seeded = seed_data_files()
    first_pass = ensure_admin()

    # نسخة احتياطية عند بدء التشغيل (مرة واحدة في اليوم)
    try:
        existing = load_patients()
        day = datetime.now().strftime("%Y-%m-%d")
        if not os.path.exists(os.path.join(BACKUP_DIR, "daily_%s.pmbak" % day)):
            daily_backup(existing)
    except Exception:
        pass

    server, ACTIVE_PORT = _pick_server(PORT)
    server.daemon_threads = True

    banner = star_banner() + [
        "    URL    : http://localhost:%d" % ACTIVE_PORT,
        "    Data   : %s" % APP_DIR,
    ]
    if seeded:
        banner.append("    Seeded : %s" % ", ".join(seeded))
    if converted:
        banner.append("    Key    : data re-encrypted with the new secret.key (%d files)" % len(converted))
    if first_pass:
        banner.append("    FIRST LOGIN  user: badawi   password: %s" % first_pass)
        banner.append("    Change this password after you log in.")
    banner.append("  " + "<>*" * 18 + "<>")

    if sys.stdout is not None:
        try:
            for _line in banner:
                print(_line)
            sys.stdout.flush()
        except Exception:
            pass

    try:
        with open(os.path.join(APP_DIR, "BADAWI PROJECT.log"), "w", encoding="utf-8") as f:
            for _line in banner:
                f.write(_line + "\n")
    except Exception:
        pass

    if not _OPTS.get("no_browser"):
        threading.Timer(1.0, open_browser).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
