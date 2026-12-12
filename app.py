import os
import base64
import struct
import imaplib
import email
import re
import time
import json
import threading
import hmac
import hashlib
import math
import socket
import unicodedata
import select
import queue
import uuid
import secrets
import gzip
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime, parseaddr
from email.header import decode_header, make_header
import html as html_lib
from urllib.parse import urlparse, parse_qs, unquote
from zoneinfo import ZoneInfo
from flask import Flask, render_template, jsonify, request, session, Response, send_from_directory
from flask import g as _g
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError
from flask_cors import CORS
from werkzeug.middleware.proxy_fix import ProxyFix
from webauthn import (
    generate_registration_options, verify_registration_response,
    generate_authentication_options, verify_authentication_response,
    options_to_json,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    PublicKeyCredentialDescriptor, AuthenticatorSelectionCriteria,
    AuthenticatorAttachment, ResidentKeyRequirement, UserVerificationRequirement,
)

app = Flask(__name__)
import functools as _ft  # _print_flush_v1
print = _ft.partial(print, flush=True)  # gitbash-test

# ---------- App version (home page-er title-er pashe + "New version available" banner-e dekhay) ----------
# Niyom (MAJOR.MINOR.PATCH) -- auto: main-e merge holei GitHub Action VERSION file bere dey, hate bodlano lage na.
#   1.0.0 -> prothom release        1.0.1 -> chhoto bug fix
#   1.1.0 -> notun feature          2.0.0 -> boro poriborton
try:                                    # VERSION file-ta Action nije bodlay (scripts/bump_version.py)
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'VERSION')) as _vf:
        APP_VERSION = _vf.read().strip() or "0.0.0"
except OSError:
    APP_VERSION = "0.0.0"
app.jinja_env.globals['app_version'] = APP_VERSION
# Shudhu nijer site (ORIGIN) cookie-shoho API dakte parbe. Age shob site-ke allow kora chilo.
# ORIGIN niche (Passkey config) thake -- ekhane age-i pore nei.
CORS(app, supports_credentials=True, origins=[os.environ.get("ORIGIN", "https://gmail-otp-dashboard.onrender.com")])
# Render proxy-r pichone thake, tai asol client IP pete lage (lockout-er jonno)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)

# Session Secure Key & Passwords -- shob Render-er Environment theke ashbe, code-e kono default nai
SECRET_KEY = os.environ.get("SECRET_KEY", "")
if not SECRET_KEY:
    print("WARNING: SECRET_KEY set kora nai! Ekta temporary key use hocche (restart dile sobai logout hobe).")
    SECRET_KEY = os.urandom(32).hex()
app.secret_key = SECRET_KEY

MASTER_PASSWORD = os.environ.get("MASTER_PASSWORD", "")
SETTINGS_PASSWORD = os.environ.get("SETTINGS_PASSWORD", "")
if not MASTER_PASSWORD:
    print("WARNING: MASTER_PASSWORD set kora nai! Login bondho thakbe.")
if not SETTINGS_PASSWORD:
    print("WARNING: SETTINGS_PASSWORD set kora nai! Settings unlock / delete bondho thakbe.")
MONGO_URI = os.environ.get("MONGO_URI", "")

# Passkey (fingerprint / face) config
RP_ID = os.environ.get("RP_ID", "gmail-otp-dashboard.onrender.com")
RP_NAME = "Gmail OTP Dashboard"
ORIGIN = os.environ.get("ORIGIN", "https://gmail-otp-dashboard.onrender.com")
OWNER_ID = b"owner"

# Web Push (notification -- tab / app bondho thakleo). Shob Render-er Environment theke:
#   VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY  (generate_vapid_keys.py chalaye pabe), VAPID_SUBJECT (mailto:tomar@email)
VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "").strip() or ORIGIN
try:
    from pywebpush import webpush, WebPushException
except Exception:                       # pywebpush install na thakle push bondho, baki app thik cholbe
    webpush = None
    WebPushException = Exception

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_SAMESITE="None",
)

# MongoDB Connection
db = None
accounts_collection = None
passkeys_collection = None
security_collection = None
prefs_collection = None
push_collection = None
totp_collection = None
svc_collection = None
sms_collection = None
sessions_collection = None

if MONGO_URI:
    try:
        client = MongoClient(MONGO_URI)
        db = client['gmail_otp_db']
        accounts_collection = db['accounts']
        passkeys_collection = db['passkeys']
        security_collection = db['security']   # login lock-er state (shob worker-e eki)
        prefs_collection = db['prefs']         # pin-er moto preference (shob device-e eki)
        push_collection = db['push_subs']      # notification subscription (device-wise)
        totp_collection = db['totp']           # Gmail-wise 2FA (Authenticator) secret -- ENCRYPTED
        svc_collection = db['totp_services']   # onno shob service-er (social media / website / app) 2FA secret -- ENCRYPTED
        sms_collection = db['sms_codes']
        sessions_collection = db['login_sessions']
        print("MongoDB Connected Successfully!")
    except Exception as e:
        print(f"MongoDB Connection Error: {e}")

def _json_body():
    """Request body JSON object (dict). Body na thakle / list / vul type hole {} -- tokhon 500 na diye normal 400 error jay."""
    d = request.get_json(silent=True)
    return d if isinstance(d, dict) else {}

def load_accounts():
    if accounts_collection is not None:
        try:
            accounts = list(accounts_collection.find({}, {'_id': 0}))
            for a in accounts:
                a['password'] = pw_decrypt(a.get('email'), a.get('password'))
            return accounts
        except Exception as e:
            print(f"Error loading accounts from Mongo: {e}")
            return []
    return []

# ======================= Password check + lockout =======================
# 3 bar vul password dile 10 minute lock.
# Lock "global" -- IP/worker jai hok, lock thakle sothik password-o kaj korbe na.
# State MongoDB-te thake (jate gunicorn-er ek-er besi worker/restart-e-o lock thake).
# Fingerprint/Face login lock-er bhitore pore na.
MAX_FAILS = 3
# Login lock ekhon IP onujayi: onno keu vul password dile tumi lock hobe na. Shudhu ekoi IP theke 3 bar vul hole oi IP 10 min lock.
# Backstop: onek IP ghure ghure guess korle thamate, shob IP mila LOGIN_GLOBAL_MAX bar vul hole shobar login 10 min lock (passkey cholbe).
LOGIN_GLOBAL_MAX = 30
LOCK_SECONDS = 10 * 60
_fail_state = {}                 # Mongo na thakle / error hole fallback (shudhu ei process-e)
_fail_lock = threading.Lock()

def pw_equal(given, expected):
    if not expected:             # env set kora nai -> kono password-i match korbe na
        return False
    try:
        return hmac.compare_digest(str(given).encode("utf-8"), expected.encode("utf-8"))
    except Exception:
        return False

def _mem_get(bucket):
    return _fail_state.setdefault(bucket, {"fails": 0, "last": 0, "locked_until": 0})

def lock_remaining(bucket):
    """Lock thakle koto sekend baki, nahole 0."""
    now = time.time()
    if security_collection is not None:
        try:
            doc = security_collection.find_one({"_id": bucket})
            if not doc:
                return 0
            if doc.get("locked_until", 0) > now:
                return int(doc["locked_until"] - now) + 1
            if doc.get("locked_until") or now - doc.get("last", 0) > LOCK_SECONDS:
                security_collection.delete_one({"_id": bucket})   # lock sesh -> notun kore shuru
            return 0
        except Exception as e:
            print(f"Lock read error (memory fallback): {e}")
    with _fail_lock:
        st = _mem_get(bucket)
        if st["locked_until"] > now:
            return int(st["locked_until"] - now) + 1
        if st["locked_until"] or now - st["last"] > LOCK_SECONDS:
            st.update({"fails": 0, "last": 0, "locked_until": 0})
        return 0

def register_fail(bucket, max_fails=MAX_FAILS):
    """Vul password gona hoy. (lock-er sekend, baki chance) ferot dey."""
    now = time.time()
    if security_collection is not None:
        try:
            security_collection.update_one(
                {"_id": bucket},
                {"$inc": {"fails": 1}, "$set": {"last": now}, "$setOnInsert": {"locked_until": 0}},
                upsert=True,
            )
            doc = security_collection.find_one({"_id": bucket}) or {}
            fails = doc.get("fails", 1)
            if fails >= max_fails:
                security_collection.update_one(
                    {"_id": bucket},
                    {"$set": {"locked_until": now + LOCK_SECONDS, "fails": 0}},
                )
                return LOCK_SECONDS, 0
            return 0, max_fails - fails
        except Exception as e:
            print(f"Lock write error (memory fallback): {e}")
    with _fail_lock:
        st = _mem_get(bucket)
        st["fails"] += 1
        st["last"] = now
        if st["fails"] >= max_fails:
            st["locked_until"] = now + LOCK_SECONDS
            st["fails"] = 0
            return LOCK_SECONDS, 0
        return 0, max_fails - st["fails"]

def clear_fails(bucket):
    if security_collection is not None:
        try:
            security_collection.delete_one({"_id": bucket})
        except Exception as e:
            print(f"Lock clear error: {e}")
    with _fail_lock:
        _fail_state.pop(bucket, None)

def _client_ip_for_lock():
    """lock_ip_v1: lock-er jonno asol IP. Cloudflare-er dewa header age; na thakle X-Forwarded-For-er DAN dik theke
    prothom public IP (bam dik nokol kora jay, tai nei). Kichui na pele remote_addr."""
    import ipaddress
    h = request.headers
    for name in ("CF-Connecting-IP", "True-Client-IP"):
        v = (h.get(name) or "").strip()
        if v:
            try:
                ipaddress.ip_address(v)
                return v
            except ValueError:
                pass
    parts = [p.strip() for p in (h.get("X-Forwarded-For") or "").split(",") if p.strip()]
    for p in reversed(parts):
        try:
            a = ipaddress.ip_address(p)
        except ValueError:
            continue
        if not (a.is_private or a.is_loopback or a.is_link_local):
            return p
    return str(request.remote_addr or "unknown")

def _login_bucket():
    """Ei client-er IP-r login lock bucket (asol IP onujayi, Render-er bhetorer IP na)."""
    return "login:" + _client_ip_for_lock()[:60]

def locked_response(secs):
    mins = max(1, math.ceil(secs / 60))
    return jsonify({
        "error": f"Too many wrong attempts. Try again in {mins} minute(s).",
        "locked": True,
        "retry_after": secs,
    }), 429

def wrong_password_response(bucket, msg):
    locked, left = register_fail(bucket)
    if locked:
        return locked_response(locked)
    return jsonify({"error": f"{msg} ({left} attempt(s) left)"}), 401


# ======================= OTP / Code extractor (v2) =======================
# Ekta email-er text theke shob dhoroner code (OTP, PIN, verification code,
# security code, login code, passcode ...) khuje ber kore.
# Prottek candidate-ke "score" deya hoy: kache keyword ache kina, nijer line-e
# ache kina, address/order/price er moto jinisher kache ache kina.

_ZW = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff\u00ad"), None)
# Bangla, Hindi, Arabic, Thai, Tamil ... shob lipir digit -> 0-9
_DIGIT_BASES = (0x0660, 0x06F0, 0x07C0, 0x0966, 0x09E6, 0x0A66, 0x0AE6, 0x0B66, 0x0BE6, 0x0C66,
                0x0CE6, 0x0D66, 0x0DE6, 0x0E50, 0x0ED0, 0x0F20, 0x1040, 0x1090, 0x17E0, 0x1810, 0xFF10)
_BN = {base + i: str(i) for base in _DIGIT_BASES for i in range(10)}

_CJK_PUNCT = {ord(c): c + " " for c in "，。、；：！？｡､"}

def _normalize(text):
    """Invisible char bad, fullwidth (１２３ / ：) -> normal, onno lipir digit -> 0-9,
    ar non-English lekha (验证码123456) r sathe digit lege thakle majhe space dey."""
    t = text.translate(_ZW).translate(_CJK_PUNCT)          # ， 。 ： -> ", " ". " ": " (porer digit alada thakbe)
    t = unicodedata.normalize("NFKC", t).translate(_BN)
    return re.sub(r"(?<=[^\x00-\x7f])(?=[0-9])|(?<=[0-9])(?=[^\x00-\x7f])", " ", t)

# Ek-ek character-er line (HTML-er prottek digit alada box/cell) -> ek line-e jora lage
_GLUED_WORD = re.compile(r"(?<![A-Za-z0-9])(\d{4,10})(?=[A-Z][a-z]+(?![A-Za-z0-9]))")
_SINGLE_CHAR_LINES = re.compile(r"(?m)^[A-Za-z0-9](?:\n[A-Za-z0-9]){3,9}$")

_STRONG_KW = re.compile(r"""(?ix)
    \botp\b | \bpass\s?code\b | (?-i:\bPIN\b) | \bpin\s*(?:code|number)\b | ওটিপি | পিন |
    one[-\s]?time(?:\s+(?:password|passcode|pin|code))? |
    (?:verification|verify|confirmation|security|authentication|authorization|authenticator|
       access|login|log[-\s]?in|sign[-\s]?in|activation|registration|reset|recovery|
       temporary|temp|2fa|two[-\s]?factor|mfa)\s*(?:code|pin|passcode|password|key|token) |
    (?:ভেরিফিকেশন|ভেরিফাই|যাচাই|নিরাপত্তা|সিকিউরিটি|লগইন)\s*কোড | ভেরিফিকেশন |
    (?:validation|single[-\s]?use|launch|magic|secret|unlock|guard|device|app|sms|text|mobile|email|e-mail|
       account|sign[-\s]?up|signup|one[-\s]?time|use[-\s]?once|temporary)[-\s]?(?:code|pin|passcode|password) |
    (?:ওটিপি|ওয়ান[-\s]?টাইম\s*পাসওয়ার্ড) |
    c[oó]digo\s+de\s+\w+ | clave\s+(?:de\s+)?(?:un\s+solo\s+uso|verificaci[oó]n|acceso|seguridad) |
    code\s+de\s+(?:v[ée]rification|s[ée]curit[ée]|confirmation|connexion|validation) |
    mot\s+de\s+passe\s+(?:unique|[àa]\s+usage\s+unique) | einmalpasswort |
    (?:best[äa]tigungs|sicherheits|verifizierungs|einmal|anmelde|login|sms|tan)[-\s]?code |
    codice\s+(?:di\s+)?(?:verifica|sicurezza|conferma|accesso|monouso) |
    (?:doğrulama|güvenlik|onay|giriş|tek\s+kullanımlık)\s+(?:kodu|şifresi|şifre) |
    kode\s+(?:verifikasi|otp|keamanan|konfirmasi|masuk|sekali\s+pakai|pin) |
    mã\s+(?:xác\s+(?:minh|thực)|otp|bảo\s+mật|pin) |
    код\s+(?:подтверждения|безопасности|верификации|входа|авторизации|активации|проверки) |
    одноразовый\s+(?:код|пароль) |
    (?:验证|驗證|校验|校驗|动态|動態|认证|認證|确认|確認|安全|登录|登錄)[码碼] |
    (?:確認|認証|認證|ワンタイム|セキュリティ|ログイン)\s*(?:コード|番号|パスワード) |
    인증\s*(?:번호|코드) | (?:확인|보안|일회용)\s*(?:코드|번호|비밀번호) |
    ओटीपी | (?:सत्यापन|वेरिफिकेशन|वेरिफाई|सुरक्षा)\s*कोड | वन[-\s]?टाइम\s*पासवर्ड |
    رمز\s*(?:التحقق|التأكيد|الأمان|الدخول|المرور|التفعيل) |
    كلمة\s*(?:المرور|السر)\s*لمرة\s*واحدة
""")
_WEAK_KW = re.compile(r"(?i)\bcode\b|\btoken\b|কোড|\bcódigo\b|\bcodice\b|\bkod\b|\bcodigo\b|\bкод\b|\bkode\b|\bkodu\b|\bmã\b|验证|驗證|コード|코드|कोड|رمز")

_NEG = re.compile(
    r"(?i)\b(?:order|invoice|tracking|receipt|transaction|txn|amount|price|total|balance|zip|postal|"
    r"a/c|street|st\.|avenue|ave|parkway|road|rd\.|suite|floor|apt|copyright|"
    r"usd|bdt|inr|eur|tk|ref|reference|payment|paid|due|bill|flight|booking|ticket|version|build)\b|[$€£৳%©]")
# phone / call / tel / mobile: shudhu code-er thik pashe thakle (phone: 01712.., Call 555-0100) shastir karon.
# Dur-e thakle ("verify your phone number", "Call us if ...") code-er score kombe na.
_NEG_PHONE = re.compile(r"(?i)\b(?:phone|tel|call|mobile)\b")
_PROMO_BEFORE = re.compile(
    r"(?i)(?:promo(?:tion(?:al)?)?|coupon|discount|referral|invite|gift|voucher|zip|postal|post|area|"
    r"country|dial|error|status|tracking|response|order|invoice|reference|ref|case|ticket|booking|"
    r"flight|customer|member)\s*(?:code|number|no\.?|id|#)?\s*[:#-]?\s*$")
_MARKETING = re.compile(
    r"(?i)discount|coupon|promo|checkout|\bsale\b|\bdeal\b|% off|\boff\b|free shipping|\bsave\b|"
    r"shop now|buy now|cashback|voucher")
_INTENT = re.compile(
    r"(?i)sign[-\s]?in|log[-\s]?in|\bverify\b|verification|\bconfirm|authenticate|do not share|"
    r"get back into|back into your account|regain access|don't share|never share|expires? in|valid for|will expire|within \d+ minutes?|শেয়ার করবেন না")
_AFTER = re.compile(r"(?i)^\s*(?:is|as|are|was)\b[^\n]{0,70}?\b(?:code|otp|pin|passcode|password|কোড)\b")
_LABEL = re.compile(r"(?i)(?:\bis|\bare|:|=|#|[-–—])\s*$")
_IMPER = re.compile(r"(?i)\b(?:enter|type|input|use|submit|provide)\b[^\n]{0,40}$")

_LB = r"(?<![\w#$@.,/+=&?-])"
_CAND = [
    ("spaced_alnum", re.compile(_LB + r"([A-Za-z0-9](?:[ \t][A-Za-z0-9]){3,9})(?![\w@.]|[ \t][A-Za-z0-9])")),
    ("spaced",  re.compile(_LB + r"(\d(?:[ \t]\d){3,7})(?![\w@.]|[ \t]\d)")),
    ("grouped", re.compile(_LB + r"(\d{2,4}(?:[ -]\d{2,4}){1,3})(?![\w@]|[.,:/-]\d|[ -]\d)")),
    ("grouped_alnum", re.compile(_LB + r"((?=[A-Za-z0-9-]*[A-Za-z])(?=[A-Za-z0-9-]*\d|[A-Z]{4,5}-[A-Z]{4,5})[A-Za-z0-9]{3,6}(?:-[A-Za-z0-9]{3,6}){1,3})(?![\w@]|-)")),
    ("dashed",  re.compile(_LB + r"([A-Za-z]{1,3}-(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{4,10})(?![\w@]|-)")),
    ("digits",  re.compile(_LB + r"(\d{4,10})(?![\w@]|[.,:/-]\d)")),
    ("alnum",   re.compile(_LB + r"((?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{4,12})(?![\w@]|[.,:/-]\w)")),
]
# CSS / unit jinish (48px, 12pt, 300ms ...) kokhono code na
_UNIT = re.compile(
    r"(?i)^\d+(?:px|pt|em|rem|ex|ch|vh|vw|vmin|vmax|cm|mm|pc|ms|dpi|dppx|khz|hz|kb|mb|gb|tb|st|nd|rd|th|am|pm)$")
_CSS_CTX = re.compile(
    r"(?i)(?:font(?:-size|-family|-weight)?|padding|margin|width|height|line-height|border|background|color|letter-spacing)\s*:")

_LETTERS = re.compile(
    r"(?i:\b(?:otp|pass\s?code|pin|code|verification\s+code|security\s+code)\b)\s*(?:is\b)?\s*[:=\-–]?\s*\b([A-Za-z]{4,10})\b")
_COMMON_WORDS = set("""valid invalid expired incorrect required sent ready available below above attached active correct wrong
used needed missing pending confirmed verified approved denied rejected blocked locked disabled enabled changed updated shown
displayed provided generated included please enter following another different unique secure private personal temporary usable
unused about after again also been before being could each every first from have here into just like made make many more most
must never only other over same should some still such than that their them then there these they this those through under
until very what when where which while will with would your email phone number account password login verify verification
security confirm confirmation google apple microsoft facebook instagram telegram tiktok whatsapp twitter github amazon paypal
linkedin sorry thanks thank hello regards cheers welcome access request requested code codes token unavailable allowed
complete completed failed success successful check click paste copy type typed write written""".split())

_LETTER_STOP = {"CODE", "EMAIL", "YOUR", "THIS", "THAT", "WITH", "FROM", "HERE", "LOGIN", "VERIFY",
                "VALID", "EXPIRES", "GOOGLE", "GITHUB", "ACCOUNT", "PLEASE", "ENTER", "COPY", "PASTE",
                "SIGN", "NOTE", "HELLO", "DEAR", "THANK", "THANKS", "TEAM", "EXPIRE", "MINUTES", "NUMBER", "BELOW", "ABOVE", "SENT", "ONLY", "USING", "AGAIN", "NEVER",
                "SHARE", "VALID", "WITHIN", "ABOUT", "WHICH", "THEN", "WILL", "HAVE", "BEEN", "THEY"}


_LABEL_PREFIXES = {"G", "FB", "F", "IG", "TG", "WA", "TT", "X", "M", "MS", "GH", "AP", "LI"}

def _clean_output(kind, raw):
    """Candidate -> dashboard-e dekhanor code."""
    if kind in ("spaced", "spaced_alnum"):
        return re.sub(r"\s+", "", raw)
    if kind == "grouped":                                  # 482-913 / 482 913 -> 482913
        return re.sub(r"\D", "", raw)
    if kind == "dashed":                                   # G-482913 / FB-84921 -> 482913
        pre, _, rest = raw.partition("-")
        if pre.upper() in _LABEL_PREFIXES and rest.isdigit():
            return rest
    return raw


def _cand_ok(kind, raw):
    if kind == "grouped":
        n = len(re.sub(r"\D", "", raw))
        if n < 4 or n > 10:
            return False
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):          # tarikh (2026-10-09)
            return False
    return True


def _find_keywords(t):
    kws, strong_spans = [], []
    for m in _STRONG_KW.finditer(t):
        kws.append((m.start(), m.end(), True))
        strong_spans.append((m.start(), m.end()))
    for m in _WEAK_KW.finditer(t):
        if any(a <= m.start() and m.end() <= b for a, b in strong_spans):
            continue
        kws.append((m.start(), m.end(), False))
    return kws


# Thikana-r sonkha (1600 Amphitheatre Parkway / CA 94043) kokhono code na
_STREET_AFTER = re.compile(
    r"^\s+(?:[A-Z][\w.'-]*\s+){1,3}(?:Street|St|Avenue|Ave|Road|Rd|Parkway|Pkwy|Way|Blvd|Boulevard|Lane|Ln|Drive|Dr|"
    r"Court|Ct|Plaza|Square|Sq|Highway|Hwy|Suite|Floor)\b")
_US_STATES = ("AL AK AZ AR CA CO CT DE FL GA IL IA KS KY LA MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH PA RI SC "
              "SD TN TX UT VT VA WA WV WI WY DC").split()
_ZIP_BEFORE = re.compile(r"\b(?:" + "|".join(_US_STATES) + r")\s+$")


def _score_candidate(t, kws, s, e, kind, text, has_intent):
    if kind in ("alnum", "dashed") and _UNIT.match(text):
        return -99
    if _CSS_CTX.search(t[max(0, s - 60):min(len(t), e + 30)]):
        return -99                                   # CSS-er bhitore, email-er code na

    line_start = t.rfind("\n", 0, s) + 1
    nl = t.find("\n", e)
    line_end = len(t) if nl == -1 else nl
    before_line = t[line_start:s]
    after_line = t[e:line_end]
    own_line = re.fullmatch(r"[\W_]*" + re.escape(text) + r"[\W_]*", t[line_start:line_end]) is not None

    if kind == "digits":
        if _STREET_AFTER.match(after_line):
            return -99
        if len(text) == 5 and _ZIP_BEFORE.search(before_line):
            return -99

    # ager text ta jodi promo/order/zip er moto hoy, ta code na
    if _PROMO_BEFORE.search(before_line[-40:]):
        return -99

    # ---- keyword kotota kache ----
    kw_val, strong_hit = 0, False
    for ks, ke, strong in kws:
        if ke > s:
            continue
        d = s - ke
        between_nl = t.count("\n", ke, s)
        if ks >= line_start:                         # ek-i line-e
            v = (7 if strong else 4) if d <= 30 else ((5 if strong else 2) if d <= 80 else 0)
        elif between_nl <= 1 and d <= 40:            # ager line-er shesh-e
            v = 6 if strong else 3
        elif own_line and d <= 250:                  # code nijer line-e, keyword upore
            v = 5 if strong else 3
        else:
            v = 0
        if v > kw_val:
            kw_val, strong_hit = v, strong

    if _AFTER.match(after_line):                     # "123456 is your ... code"
        if 7 > kw_val:
            kw_val, strong_hit = 7, True

    had_kw = kw_val > 0                              # asol keyword (code/otp...) paoa gelo, intent-er fallback na
    if kw_val == 0 and has_intent:                   # keyword nai, kintu sign-in/verify jatiyo kotha ache
        stripped = before_line.rstrip().lower()
        if own_line or stripped.endswith(("use", "enter", "type", "is", ":")) or (kind == "digits" and len(text) == 6):
            kw_val = 4

    if kw_val == 0:
        return -99

    score = kw_val
    if _LABEL.search(before_line):
        score += 2
    if re.search(r"(?i)\bcode\s*(?:is|:)\s*$", before_line):
        score += 1                   # "code is 7788" / "code: 7788" -- কোডের ঠিক আগেই লেবেল
    if _IMPER.search(before_line):
        score += 2
    if own_line:
        score += 2
    if kind in ("spaced", "spaced_alnum", "grouped", "grouped_alnum"):
        score += 2
    if not before_line.strip() and t[:line_start].rstrip().endswith(":"):
        score += 2                       # "Code:" ager line-e, code porer line-e
    if has_intent:
        score += 1
    if kind == "digits" and len(text) == 6:
        score += 1

    # ---- shastir hisab ----
    window = t[max(0, s - 45):min(len(t), e + 45)]
    n_neg = len(_NEG.findall(window))
    n_neg += len(_NEG_PHONE.findall(t[max(0, s - 14):s] + " " + t[e:e + 4]))
    if strong_hit:
        score -= min(n_neg, 2)
    elif had_kw and _LABEL.search(before_line):
        score -= min(n_neg, 1)
    else:
        score -= min(3 * n_neg, 9)

    if not strong_hit and _MARKETING.search(t[max(0, s - 80):min(len(t), e + 80)]):
        score -= 5

    if kind == "digits":
        if len(text) == 4 and 1990 <= int(text) <= 2035 and kw_val < 7:
            score -= 4
        if re.fullmatch(r"(\d)\1+", text):
            score -= 2 if strong_hit else 8
    return score


def extract_otp_scored(text):
    """(code, score) ferot dey. Code na pele ("Code not found", 0). Score jototuku boro, toto nishchit."""
    if not text:
        return "Code not found", 0

    t = _normalize(text)
    t = re.sub(r"https?://\S+|www\.\S+", " ", t)      # link-er bhitorer token bad
    t = re.sub(r"\S+@\S+\.\S+", " ", t)               # email address bad
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    t = re.sub(r"\n{2,}", "\n", t)
    t = _SINGLE_CHAR_LINES.sub(lambda m: m.group(0).replace("\n", " "), t)
    t = _GLUED_WORD.sub(r"\1 ", t)

    kws = _find_keywords(t)
    if not kws and not _INTENT.search(t):
        return "Code not found", 0
    has_intent = bool(_INTENT.search(t))

    cands = []
    for kind, rx in _CAND:
        for m in rx.finditer(t):
            cands.append((m.start(1), m.end(1), kind, m.group(1)))
    cands = [c for c in cands if _cand_ok(c[2], c[3])]
    wide = [(s, e) for s, e, k, _ in cands if k in ("spaced", "spaced_alnum", "grouped", "grouped_alnum", "dashed")]
    cands = [c for c in cands
             if c[2] in ("spaced", "spaced_alnum", "grouped", "grouped_alnum", "dashed")
             or not any(ws <= c[0] and c[1] <= we for ws, we in wide)]

    best = None   # (score, -start, output)
    accepted = []  # (score, output) -- rival code ache kina dekhar jonno
    for s, e, kind, raw in cands:
        sc = _score_candidate(t, kws, s, e, kind, raw, has_intent)
        out = _clean_output(kind, raw)
        if sc >= 6:
            accepted.append((sc, out))
        if sc >= 6 and (best is None or (sc, -s) > (best[0], best[1])):
            best = (sc, -s, out)

    # keyword-er thik pashe shudhu bornomala-r code (jemon  "code: ABCDEF")
    for m in _LETTERS.finditer(t):
        word = m.group(1)
        s = m.start(1)
        low = word.islower() or word.istitle()
        if word.upper() in _LETTER_STOP:
            continue
        if low:
            gap = m.group(0)[:m.start(1) - m.start()]
            if (len(word) < 5 or word.lower() in _COMMON_WORDS or gap.count("\n") > 1
                    or not re.search(r"(?i)\bis\b|[:=]", gap)):
                continue
        if _PROMO_BEFORE.search(t[max(0, m.start() - 40):s]):
            continue
        if _MARKETING.search(t[max(0, s - 80):s + 80]):
            continue
        lsc = 6 if low else 8                       # lowercase-only: kom nishchit -> card-e Verify sotorko-chinho
        if best is None or (lsc, -s) > (best[0], best[1]):
            best = (lsc, -s, word)

    if not best:
        return "Code not found", 0
    score = best[0]
    # ekoi email-e ar ekta alada code kache-kachi score pele (jemon "code" ar "backup code") nishchit kom
    if any(o != best[2] and sc >= score - 2 for sc, o in accepted):
        score -= 5
    return best[2], score


# ======================= Code-er asol meyad (email theke pora) =======================
# Email-e \"valid for 10 minutes\" / \"expires in 5 minutes\" / \"১০ মিনিটের মধ্যে\" lekha thakle
# server seta pore prottek code-er nijer meyad boshay. Na thakle default (OTP_TTL_SECONDS).
TTL_MIN_SECONDS = 30            # eta-r kom hole dhore nebo email-e vul/onno kichu lekha
TTL_MAX_SECONDS = 24 * 3600     # eta-r besi hole dhore nebo OTP-er meyad na

_TTL_NUM = r"(\d{1,4}(?:\.\d+)?)"
_TTL_UNIT = r"(seconds?|secs?|minutes?|mins?|hours?|hrs?|সেকেন্ড|মিনিট|ঘণ্টা|ঘন্টা)"
_TTL_PATTERNS = [
    # valid for 10 minutes / good for 10 minutes / active for the next 10 min
    re.compile(r"(?i)\b(?:valid|good|active|usable|available|effective)\s+(?:for|within|during)\s+(?:the\s+)?(?:next\s+|only\s+|about\s+|approximately\s+)*"
               + _TTL_NUM + r"[\s-]*" + _TTL_UNIT),
    # expires in 5 minutes / will expire after 5 min / expiring within 5 minutes
    re.compile(r"(?i)\bexpir(?:es?|ed|ing|ation|y)\b[^\n.]{0,25}?\b(?:in|after|within)\s+(?:the\s+)?(?:next\s+|about\s+|approximately\s+)*"
               + _TTL_NUM + r"[\s-]*" + _TTL_UNIT),
    # expiration time: 10 minutes
    re.compile(r"(?i)\bexpir(?:ation|y)(?:\s+time)?\s*[:=-]\s*" + _TTL_NUM + r"[\s-]*" + _TTL_UNIT),
    # use it within 10 minutes / enter within the next 10 minutes
    re.compile(r"(?i)\bwithin\s+(?:the\s+)?(?:next\s+)?" + _TTL_NUM + r"[\s-]*" + _TTL_UNIT),
    # validity: 10 minutes / 10 minutes validity
    re.compile(r"(?i)\bvalidity(?:\s+period)?\s*[:=-]?\s*" + _TTL_NUM + r"[\s-]*" + _TTL_UNIT),
    # (Bangla) মেয়াদ ১০ মিনিট / বৈধ থাকবে ১০ মিনিট / কার্যকর থাকবে ...
    re.compile(r"(?:মেয়াদ|বৈধ|কার্যকর|ভ্যালিড)[^\n]{0,30}?" + _TTL_NUM + r"\s*" + _TTL_UNIT),
    # (Bangla) ১০ মিনিটের মধ্যে / ১০ মিনিট পর্যন্ত
    re.compile(_TTL_NUM + r"\s*" + _TTL_UNIT + r"(?:ের)?\s*(?:মধ্যে|পর্যন্ত|পরে)"),
]

def _unit_seconds(unit):
    u = unit.lower()
    if u.startswith(("sec", "সেকেন্ড")):
        return 1
    if u.startswith(("min", "মিনিট")):
        return 60
    return 3600          # hour / hr / ঘণ্টা / ঘন্টা

_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
              "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
              "sixty": 60, "ninety": 90}

def _words_to_digits(t):
    t = re.sub(r"(?i)\bhalf an hour\b", "30 minutes", t)
    t = re.sub(r"(?i)\b(?:an|a)\s+(hour|minute)\b", r"1 \1", t)
    return re.sub(r"(?i)\b(" + "|".join(_NUM_WORDS) + r")\b(?=[\s-]*(?:seconds?|secs?|minutes?|mins?|hours?|hrs?)\b)",
                  lambda m: str(_NUM_WORDS[m.group(1).lower()]), t)


def extract_ttl(text):
    """Email-er text theke code-er meyad (sekende) ber kore. Na pele None.
    Ekadhik meyad paile shobcheye chhotota (nirapod dik)."""
    if not text:
        return None
    t = _normalize(text)
    t = re.sub(r"https?://\S+|www\.\S+", " ", t)
    t = re.sub(r"\s+", " ", t)
    t = _words_to_digits(t)
    found = []
    for rx in _TTL_PATTERNS:
        for m in rx.finditer(t):
            try:
                secs = int(round(float(m.group(1)) * _unit_seconds(m.group(2))))
            except (ValueError, IndexError):
                continue
            if TTL_MIN_SECONDS <= secs <= TTL_MAX_SECONDS:
                found.append(secs)
    return min(found) if found else None


def html_to_text(html_body):
    t = re.sub(r"(?s)<!--.*?-->", " ", html_body)          # HTML comment (mso CSS ityadi) bad
    t = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", t)
    t = re.sub(r"(?i)<br\s*/?>|</(?:p|div|tr|li|h[1-6]|table|td|th)>", "\n", t)
    t = re.sub(r"<[^>]+>", " ", t)
    t = html_lib.unescape(t).replace("\xa0", " ")
    return t


def _decode_part(part):
    payload = part.get_payload(decode=True)
    if not payload:
        return ""
    for cs in (part.get_content_charset(), "utf-8", "latin-1"):
        try:
            return payload.decode(cs or "utf-8", errors="ignore")
        except (LookupError, TypeError):
            continue
    return ""


def get_email_texts(msg):
    """Email theke text/plain ar html-text, dutoi ber kore (jeta-te code pawa jay)."""
    plain, html_body = "", ""
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        try:
            decoded = _decode_part(part)
        except Exception:
            continue
        if not decoded:
            continue
        if ctype == "text/plain" and not plain:
            plain = decoded
        elif ctype == "text/html" and not html_body:
            html_body = decoded
    texts = []
    if plain.strip():
        texts.append(plain)
    if html_body.strip():
        texts.append(html_to_text(html_body))
    return texts


def decode_hdr(value, default=""):
    if not value:
        return default
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return str(value)


# Ager email-er result jomiye rakha hoy, jate bar bar same email download na hoy.
# Shudhu notun email ashle seta-i download hobe.
EMAIL_CACHE = {}

# Koyta shesh email dekhe code khujbe (kom dile download kom hobe)
INBOX_SCAN_LIMIT = 5
SPAM_SCAN_LIMIT = 3
EMAIL_CACHE_MAX = 3000

# Home-e code koto sekende porjonto dekhabe (client eta use kore). Total Gmail list-e shesh code always thake.
CONF_HIGH_SCORE = 7       # er niche score hole (ba rival code thakle) card-e Verify sotorko-chinho dekhay
OTP_TTL_SECONDS = 120   # 2 minutes -- shudhu tokhon, jokhon email-e meyad lekha nai

# ======================= Service-er nam (GitHub, Google ...) =======================
_GENERIC_NAME = re.compile(
    r"(?i)\b(?:no[-\s]?reply|noreply|do[-\s]?not[-\s]?reply|notifications?|security|support|team|accounts?|"
    r"alerts?|verification|verify|mailer|info|hello|service|services|login|auth|otp|codes?)\b")
_SLD = {"co", "com", "org", "net", "gov", "edu", "ac", "or", "ne"}
_BRAND = {"github": "GitHub", "linkedin": "LinkedIn", "paypal": "PayPal", "openai": "OpenAI", "youtube": "YouTube",
          "whatsapp": "WhatsApp", "tiktok": "TikTok", "facebookmail": "Facebook", "accountprotection": "Microsoft",
          "microsoftonline": "Microsoft", "amazonses": "Amazon", "bkash": "bKash", "nagad": "Nagad"}

def _domain_label(addr):
    host = (addr or "").split("@")[-1].lower().strip("<> ")
    parts = [x for x in host.split(".") if x]
    if len(parts) < 2:
        return ""
    i = -3 if (len(parts) >= 3 and parts[-2] in _SLD and len(parts[-1]) == 2) else -2
    return parts[i]

def service_name(display_name, addr):
    """Sender theke chhoto, poriskar service-er nam (noreply@... na)."""
    name = re.split(r"(?i)\s+via\s+", str(display_name or ""))[0]
    name = re.sub(r"[\"'<>@]", " ", name)
    name = _GENERIC_NAME.sub(" ", name)
    name = re.sub(r"[\s|:;,\-–—]+", " ", name).strip()
    if name and "." not in name and 2 <= len(name) <= 30:
        return name
    label = _domain_label(addr)
    if label and label not in ("gmail", "googlemail", "outlook", "hotmail", "yahoo"):
        return _BRAND.get(label, label.capitalize())
    return str(display_name or addr or "").strip()[:30]

# ======================= Sender-er site domain (favicon-er jonno) =======================
# Free mail (gmail.com ...) ba bulk-mail service (amazonses.com ...) hole khali -- tader icon sender-er icon na.
_FREE_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "ymail.com",
              "icloud.com", "me.com", "proton.me", "protonmail.com", "aol.com", "mail.com", "zoho.com"}
_BULK_MAIL = {"amazonses.com", "sendgrid.net", "mailgun.org", "mandrillapp.com", "mcsv.net", "rsgsv.net",
              "sparkpostmail.com", "postmarkapp.com", "mailjet.com", "sendinblue.com", "brevo.com", "cmail19.com"}
_DOMAIN_ALIAS = {"facebookmail.com": "facebook.com", "accountprotection.microsoft.com": "microsoft.com",
                 "microsoftonline.com": "microsoft.com", "googlemail.com": "google.com"}

def site_domain(addr):
    """noreply@mail.github.com -> github.com. Icon dekhano jabe na hole \"\"."""
    host = (addr or "").split("@")[-1].lower().strip("<> ")
    parts = [x for x in host.split(".") if x]
    if len(parts) < 2:
        return ""
    n = 3 if (len(parts) >= 3 and parts[-2] in _SLD and len(parts[-1]) == 2) else 2
    dom = ".".join(parts[-n:])
    dom = _DOMAIN_ALIAS.get(dom, dom)
    if dom in _FREE_MAIL or dom in _BULK_MAIL:
        return ""
    return dom if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", dom) else ""

# ======================= Magic link (code-er bodole "Verify" button) =======================
LINK_TTL_SECONDS = 600       # link-er meyad email-e na thakle 10 minute dhori
_A_TAG = re.compile(r"""(?is)<a\b[^>]*?href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""")
_BARE_URL = re.compile(r"""https?://[^\s<>"')\]]+""")
_LINK_TEXT_OK = re.compile(
    r"(?i)verify|confirm|sign[-\s]?in|log[-\s]?in|activate|approve|magic|it'?s me|complete (?:sign|log|reg)|"
    r"authenticate|ভেরিফাই|যাচাই|কনফার্ম|লগইন")
_LINK_URL_OK = re.compile(r"(?i)verif|confirm|magic|activate|sign-?in|log-?in|passwordless|[?&/]token=|[?&]otp=")
_LINK_GENERIC_TEXT = re.compile(r"(?i)^\s*(?:click here|here|continue|get started|open|go|proceed)\W*$")
_LINK_BAD_TEXT = re.compile(
    r"(?i)unsubscribe|privacy|terms|policy|help|support|preferences|manage|browser|forgot|not me|wasn'?t me|"
    r"report|didn'?t request|did not request|opt[-\s]?out|secure your account|change password")
_LINK_BAD_URL = re.compile(r"(?i)unsubscribe|opt-?out|preferences|privacy|terms|policy|/help|/support")

def _clean_anchor(inner):
    t = re.sub(r"(?s)<[^>]+>", " ", inner)
    return re.sub(r"\s+", " ", html_lib.unescape(t)).strip()

def get_email_links(msg):
    """HTML/plain email theke [(url, anchor-text)] -- shudhu https."""
    out = []
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        try:
            body = _decode_part(part)
        except Exception:
            continue
        if not body:
            continue
        if ctype == "text/html":
            for m in _A_TAG.finditer(body):
                out.append((html_lib.unescape(m.group(1)).strip(), _clean_anchor(m.group(2))))
        else:
            for m in _BARE_URL.finditer(body):
                out.append((m.group(0).rstrip(".,;"), ""))
    return [(u, t) for u, t in out if u.lower().startswith("https://") and len(u) <= 2000]

def pick_magic_link(links, subject, text):
    """Verify/sign-in jatiyo email-er shobcheye bhalo link. Nai hole None."""
    if _MARKETING.search(subject or ""):
        return None
    body = text
    for _, anchor in links:                       # button-er lekha nijei "Verify" -- take intent hishebe gona hobe na
        if anchor:
            body = body.replace(anchor, " ")
    blob = subject + "\n" + body
    if not (_INTENT.search(blob) or _STRONG_KW.search(blob)):
        return None
    best, best_score = None, 0
    for url, anchor in links:
        if _LINK_BAD_TEXT.search(anchor) or _LINK_BAD_URL.search(url):
            continue
        sc = 0
        if _LINK_TEXT_OK.search(anchor):
            sc += 3
        if _LINK_URL_OK.search(url):
            sc += 2
        if _LINK_GENERIC_TEXT.match(anchor):
            sc += 1
        if sc >= 3 and sc > best_score:
            best, best_score = url, sc
    return best


# ======================= Phishing check (SPF / DKIM / DMARC) =======================
# Gmail nijer receive-kora prottek email-e "Authentication-Results" header boshay. Shetar upor vorsha kora jay,
# kintu SHUDHU Gmail-er nijer header-ta (shobcheye upore, authserv-id = *.google.com).
# Sender nijer toiri kora nokol "Authentication-Results: ... spf=pass" header niche thakte pare -- seta ignore kori.
_AUTH_RES = re.compile(r"(?i)(?<![\w.])(spf|dkim|dmarc)\s*=\s*([a-z]+)")
_SPF_BAD = {"fail", "softfail", "permerror"}
_DKIM_BAD = {"fail", "permerror"}
_DMARC_BAD = {"fail"}

def check_email_auth(msg):
    """{'status': 'fail' | 'ok' | 'unknown', 'reasons': [...], 'spf', 'dkim', 'dmarc'}
    fail    = SPF / DKIM / DMARC-er kono ekta fail (lal sotorkota dekhabo)
    unknown = Gmail-er header paoa gelo na (kichu dekhabo na)"""
    try:
        headers = msg.get_all("Authentication-Results") or []
        if not headers:
            return {"status": "unknown", "reasons": []}
        top = re.sub(r"\s+", " ", str(headers[0]))                 # shobcheye upore-rta = Gmail-er nijer
        authserv = top.split(";", 1)[0].strip().lower()
        if not (authserv == "google.com" or authserv.endswith(".google.com")):
            return {"status": "unknown", "reasons": []}

        spf = dmarc = None
        dkim_all = []
        for m in _AUTH_RES.finditer(top):
            k, v = m.group(1).lower(), m.group(2).lower()
            if k == "spf" and spf is None:
                spf = v
            elif k == "dkim":
                dkim_all.append(v)
            elif k == "dmarc" and dmarc is None:
                dmarc = v
        # Ekadhik DKIM signature thakle: ekta-o pass hole thik (mailing list / forward-er extra signature fail korte pare)
        if "pass" in dkim_all:
            dkim = "pass"
        else:
            dkim = next((v for v in dkim_all if v in _DKIM_BAD), dkim_all[0] if dkim_all else None)

        reasons = []
        if spf in _SPF_BAD:
            reasons.append("SPF " + spf)
        if dkim in _DKIM_BAD:
            reasons.append("DKIM " + dkim)
        if dmarc in _DMARC_BAD:
            reasons.append("DMARC " + dmarc)
        return {"status": "fail" if reasons else "ok", "reasons": reasons, "spf": spf, "dkim": dkim, "dmarc": dmarc}
    except Exception as e:
        print(f"[AUTH] parse error: {type(e).__name__}")
        return {"status": "unknown", "reasons": []}


def fetch_email_info(mail, uid):
    """Ekta email download kore OTP, sender, subject, time ber kore."""
    _, msg_data = mail.uid('fetch', uid, '(INTERNALDATE BODY.PEEK[])')
    for part in msg_data or []:
        if isinstance(part, tuple):
            msg = email.message_from_bytes(part[1])
            internal = None              # Gmail-e pouchanor asol somoy -- sender nokol korte pare na (Date header pare)
            try:
                m_id = re.search(rb'INTERNALDATE "([^"]+)"', part[0])
                if m_id:
                    internal = datetime.strptime(m_id.group(1).decode("ascii").strip(), "%d-%b-%Y %H:%M:%S %z").timestamp()
            except Exception:
                internal = None
            subject = decode_hdr(msg.get("Subject"), "No Subject")
            raw_from = decode_hdr(msg.get("From"), "Unknown Sender")
            name, addr = parseaddr(raw_from)
            sender = name or addr or raw_from
            date_hdr = msg.get("Date")

            epoch = time.time()          # asol (timezone-thik) unix time, expiry hisabe lage
            if internal:
                epoch = internal
            elif date_hdr:               # INTERNALDATE na pele Date header, kintu bhobishyoter tarikh hole ekhon-ke dhori
                try:
                    parsed_dt = parsedate_to_datetime(date_hdr)
                    if parsed_dt.tzinfo is None:
                        parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                    epoch = min(parsed_dt.timestamp(), time.time())
                except Exception:
                    pass
            msg_dt = datetime.fromtimestamp(epoch, ZoneInfo("Asia/Dhaka")).replace(tzinfo=None)

            otp, score = "Code not found", 0
            ttl = None
            bodies = get_email_texts(msg) or [""]
            for body in bodies:
                full = subject + "\n" + body
                otp, score = extract_otp_scored(full)
                if otp != "Code not found":
                    ttl = extract_ttl(full)          # jei text-e code pelam, shekhane meyad khuji
                    break
            link = None
            if otp == "Code not found":              # code nai -> "Verify" button-er magic link ache kina
                try:
                    link = pick_magic_link(get_email_links(msg), subject, "\n".join(bodies))
                except Exception:
                    link = None
            if (otp != "Code not found" or link) and ttl is None:
                for body in bodies:                  # oi text-e na thakle onno text-e (plain/html) dekhi
                    ttl = extract_ttl(subject + "\n" + body)
                    if ttl:
                        break
            auth = check_email_auth(msg)
            return {
                "sender": sender,
                "service": service_name(name, addr),
                "domain": site_domain(addr),
                "subject": subject,
                "code": None if otp == "Code not found" else otp,
                "confidence": "high" if score >= CONF_HIGH_SCORE else "low",
                "link": link,
                "time": msg_dt.strftime("%I:%M %p"),
                "timestamp": epoch,
                "ttl_seconds": ttl,                  # None hole default meyad
                "auth_fail": auth["status"] == "fail",              # SPF/DKIM/DMARC fail -> card-e lal sotorkota
                "auth_detail": ", ".join(auth.get("reasons", [])),  # jemon "SPF fail, DKIM fail"
            }
    return None

def scan_folder(mail, acct_email, folder, limit):
    """Folder-er shesh `limit`-ta email dekhe, shobcheye notun code/link-wala email-ta dey."""
    status, _ = mail.select(folder, readonly=True)   # readonly: email 'read' hoye jabe na
    if status != 'OK':
        return None
    status, data = mail.uid('search', None, 'ALL')
    if status != 'OK' or not data or not data[0]:
        return None

    uids = data[0].split()[-limit:]
    for uid in reversed(uids):
        key = (acct_email, folder, uid)
        info = EMAIL_CACHE.get(key)
        if info is None:
            info = fetch_email_info(mail, uid)
            if info is None:
                continue
            if len(EMAIL_CACHE) > EMAIL_CACHE_MAX:
                EMAIL_CACHE.clear()
            EMAIL_CACHE[key] = info
        if info["code"] or info.get("link"):
            return info
    return None

def make_entry(info):
    """Email info -> client-er jonno ekta code/link entry."""
    is_link = bool(info.get("link")) and not info.get("code")
    ttl = info.get("ttl_seconds") or (LINK_TTL_SECONDS if is_link else OTP_TTL_SECONDS)
    return {
        "code": ("link-" + hashlib.sha1(info["link"].encode()).hexdigest()[:8]) if is_link else info["code"],
        "kind": "link" if is_link else "code",
        "url": info["link"] if is_link else None,
        "sender": info["sender"],
        "service": info.get("service") or info["sender"],
        "domain": info.get("domain", ""),
        "subject": info["subject"],
        "confidence": "high" if is_link else info.get("confidence", "high"),   # link-er nijosso note ache
        "time": info["time"],
        "timestamp": info["timestamp"],
        "age_seconds": max(0, int(time.time() - info["timestamp"])),
        "ttl_seconds": ttl,
        "auth_fail": bool(info.get("auth_fail")),
        "auth_detail": info.get("auth_detail", ""),
    }

def _imap_login(account):
    """Connect + login. Network-er temporary shomossa hole ekbar retry kore.
    Password vul hole retry kore lav nai, tai sathe sathe error dey."""
    last = None
    for _ in range(2):
        try:
            mail = imaplib.IMAP4_SSL("imap.gmail.com", timeout=10)
            mail.login(account['email'], account['password'])
            return mail
        except (OSError, imaplib.IMAP4.abort) as e:      # timeout / connection drop
            last = e
            time.sleep(0.5)
        # imaplib.IMAP4.error (login reject) ekhane catch hoy na -> shoja bahire jabe
    raise last

def _error_reason(e):
    """Card-e dekhanor jonno chhoto karon."""
    msg = str(e).upper()
    if isinstance(e, (socket.timeout, TimeoutError)) or "TIMED OUT" in msg:
        return "Timeout - Refresh again"
    if any(k in msg for k in ("AUTHENTICATIONFAILED", "INVALID CREDENTIALS", "APPLICATION-SPECIFIC",
                              "WEBLOGIN", "ALERT", "LOGIN FAILED")):
        return "Login failed - check App Password"
    return "Connection Error"

_acct_alerted = {}
ACCT_ALERT_EVERY = 6 * 3600      # একই Gmail-এর জন্য ৬ ঘণ্টায় ১ বারের বেশি জানাবে না

def _account_problem_alert(email_addr, e):
    """App Password কাজ না করলে Telegram-এ জানায় (পাসওয়ার্ড কখনো পাঠায় না)।"""
    try:
        if not _error_reason(e).startswith("Login failed"):
            return
        if not telegram_ready():
            return
        key = str(email_addr or "").lower()
        now = time.time()
        with _fail_lock:
            if now - _acct_alerted.get(key, 0) < ACCT_ALERT_EVERY:
                return
            _acct_alerted[key] = now
        when = datetime.now(ZoneInfo("Asia/Dhaka")).strftime("%d %b %Y, %I:%M %p")
        text = "\u26a0 <b>Gmail App Password problem</b>\n%s\nLogin failed - check the App Password.\nTime: %s" % (
            html_lib.escape(str(email_addr)), when)

        def _send():
            try:
                import urllib.request
                url = "https://api.telegram.org/bot" + TELEGRAM_BOT_TOKEN + "/sendMessage"
                body = json.dumps({"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": True}).encode("utf-8")
                req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=10).close()
            except Exception as ex:
                print("[ACCT-ALERT] failed: " + type(ex).__name__)
        threading.Thread(target=_send, daemon=True).start()
    except Exception as ex:
        print("[ACCT-ALERT] error: " + type(ex).__name__)

def check_gmail(account, mail_data):
    try:
        mail = _imap_login(account)

        inbox_res, spam_res = None, None

        # 1. Inbox
        try:
            inbox_res = scan_folder(mail, account['email'], "inbox", INBOX_SCAN_LIMIT)
        except Exception as e:
            print(f"[INBOX ERROR] {account['email']}: {e}")

        # 2. Spam (inbox-e code thakleo dekhbo, jate spam-e notun code ashle miss na hoy)
        for folder in ["[Gmail]/Spam", "Spam"]:
            try:
                spam_res = scan_folder(mail, account['email'], folder, SPAM_SCAN_LIMIT)
            except Exception:
                spam_res = None
            if spam_res:
                break

        # 3. Duto-r moddhe jeta shobcheye notun (timestamp boro) seta
        result, label = None, "INBOX"
        if inbox_res and spam_res:
            if spam_res["timestamp"] > inbox_res["timestamp"]:
                result, label = spam_res, "SPAM"
            else:
                result = inbox_res
        elif spam_res:
            result, label = spam_res, "SPAM"
        else:
            result = inbox_res

        if result:
            print(f"[{label}] Found OTP for {account['email']}")      # code log-e rakhi na
            mail_data.append({"email": account['email'], "folder": label, **make_entry(result)})
        else:
            mail_data.append({
                "email": account['email'],
                "sender": "N/A",
                "subject": "No recent OTP emails found",
                "code": "No emails found",
                "time": "N/A",
                "timestamp": 0
            })

        try:
            mail.logout()
        except Exception:
            pass
    except Exception as e:
        print(f"Error reading {account['email']}: {e}")
        _account_problem_alert(account['email'], e)
        mail_data.append({
            "email": account['email'],
            "sender": _error_reason(e),
            "subject": "Failed to login/fetch",
            "code": "Error",
            "time": "N/A",
            "timestamp": 0
        })

# ======================= Live push (IMAP IDLE + SSE) =======================
# ENABLE_PUSH=1 dile chalu hoy. Gmail-er INBOX "IDLE" mode-e dhore rakhe; notun mail ashle
# server sathe sathe browser-e (SSE) jani dey, refresh chapte hoy na.
# ZARURI: Render Start Command-e gthread worker lagbe, ar worker 1 ta:
#   gunicorn app:app --worker-class gthread --workers 1 --threads 16 --timeout 120
# (--preload dewa jabe na). Sync worker-e ENABLE_PUSH=1 dile app atke jete pare.
ENABLE_PUSH = os.environ.get("ENABLE_PUSH", "0").strip().lower() in ("1", "true", "yes", "on")
IDLE_MAX_WAIT = 300          # 5 minute por por IDLE notun kore shuru (Gmail connection bachay)
MAX_SUBSCRIBERS = 8          # ekshathe koyta browser stream dhorbe
STREAM_MAX_SECONDS = 600     # 10 min por stream bondho; browser nije abar connect kore (login abar check hoy)

_subs = set()
_subs_lock = threading.Lock()

def broadcast_item(item):
    _remember_item(item)  # recent_v1
    msg = json.dumps(item, ensure_ascii=False)
    with _subs_lock:
        for q in list(_subs):
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass

def publish_scan(acc):
    """Account-ta abar scan kore notun result shobaike pathay."""
    out = []
    check_gmail(acc, out)
    if out and out[0].get("code") != "Error":      # temporary error diye thik code muche felbo na
        broadcast_item(out[0])
        try:
            notify_push(out[0])                       # tab bondho thakleo phone-e notification
        except Exception as e:
            print(f"[WEBPUSH] notify error: {e}")

def _sock_read(sock, timeout):
    """Data thakle bytes, timeout hole None. Connection bondho hole error."""
    pending = getattr(sock, "pending", None)
    if not (pending and pending() > 0):
        ready, _, _ = select.select([sock], [], [], timeout)
        if not ready:
            return None
    data = sock.recv(4096)
    if not data:
        raise ConnectionError("IMAP connection closed")
    return data

class _Lines:
    """Socket theke line-by-line pori (imaplib-er file buffer bypass kore)."""
    def __init__(self, sock):
        self.sock = sock
        self.buf = b""

    def readline(self, timeout):
        end = time.time() + timeout
        while b"\r\n" not in self.buf:
            left = end - time.time()
            if left <= 0:
                return None
            chunk = _sock_read(self.sock, left)
            if chunk is None:
                return None
            self.buf += chunk
        line, self.buf = self.buf.split(b"\r\n", 1)
        return line

def _idle_cycle(lines, sock, tag, max_wait):
    """Ekbar IDLE: notun mail (EXISTS) ashle True, max_wait pore False."""
    sock.sendall(tag + b" IDLE\r\n")
    while True:                                     # server-er "+ idling" opekkha
        line = lines.readline(15)
        if line is None:
            raise TimeoutError("IDLE not accepted")
        if line.startswith(b"+"):
            break
        if line.startswith(tag):
            raise RuntimeError("IDLE refused")
    new_mail = False
    end = time.time() + max_wait
    while True:
        left = end - time.time()
        if left <= 0:
            break
        line = lines.readline(left)
        if line is None:
            break
        if line.endswith(b"EXISTS"):
            new_mail = True
            break
    sock.sendall(b"DONE\r\n")
    while True:                                     # server-er "OK IDLE terminated"
        line = lines.readline(15)
        if line is None:
            raise TimeoutError("IDLE did not terminate")
        if line.startswith(tag):
            break
        if line.endswith(b"EXISTS"):
            new_mail = True
    return new_mail

def watch_spam(acc, stop_event):
    """spam_idle_v2: Spam folder-e IDLE (inbox-er moto), notun mail ashle sathe sathe scan + push."""
    backoff = 5
    n = 0
    while not stop_event.is_set():
        mail = None
        try:
            mail = _imap_login(acc)
            if not _spam_folder(mail):
                raise RuntimeError("cannot select spam")
            sock = mail.sock
            lines = _Lines(sock)
            backoff = 5
            print(f"[PUSH] watching spam of {acc['email']}")
            while not stop_event.is_set():
                n += 1
                if _idle_cycle(lines, sock, ("S%d" % n).encode(), IDLE_MAX_WAIT) and not stop_event.is_set():
                    time.sleep(1)
                    publish_scan(acc)
        except Exception as e:
            if stop_event.is_set():
                break
            reason = _error_reason(e)
            print(f"[PUSH-SPAM] {acc['email']}: {reason} ({type(e).__name__})")
            backoff = 1800 if reason.startswith("Login failed") else min(backoff * 2, 300)
        finally:
            try:
                if mail is not None:
                    mail.shutdown()
            except Exception:
                pass
        stop_event.wait(backoff)

def watch_account(acc, stop_event, holder):
    threading.Thread(target=watch_spam, args=(acc, stop_event), daemon=True).start()
    backoff = 5
    n = 0
    while not stop_event.is_set():
        mail = None
        try:
            mail = _imap_login(acc)
            holder["mail"] = mail
            typ, _ = mail.select("inbox", readonly=True)
            if typ != "OK":
                raise RuntimeError("cannot select inbox")
            sock = mail.sock
            lines = _Lines(sock)
            backoff = 5
            print(f"[PUSH] watching {acc['email']}")
            while not stop_event.is_set():
                n += 1
                if _idle_cycle(lines, sock, ("I%d" % n).encode(), IDLE_MAX_WAIT) and not stop_event.is_set():
                    time.sleep(1)                   # mail puropuri index hoye jak
                    publish_scan(acc)
        except Exception as e:
            if stop_event.is_set():
                break
            reason = _error_reason(e)
            print(f"[PUSH] {acc['email']}: {reason} ({type(e).__name__})")
            _account_problem_alert(acc['email'], e)
            # Password vul hole 30 min pore abar; nahole dhire dhire barano
            backoff = 1800 if reason.startswith("Login failed") else min(backoff * 2, 300)
        finally:
            try:
                if mail is not None:
                    mail.shutdown()
            except Exception:
                pass
        stop_event.wait(backoff)

_watchers = {}      # email -> {"thread", "stop", "password", "holder"}

def _stop_watcher(w):
    w["stop"].set()
    try:
        m = w["holder"].get("mail")
        if m is not None:
            m.shutdown()                            # IDLE-e atke thakle connection kete dey
    except Exception:
        pass

def _push_supervisor():
    """Prottek 30 sekende account list milay: notun hole watcher shuru, delete/password-badol hole bondho."""
    while True:
        try:
            # shudhu pin kora account gulo watch hobe -- shob Gmail-e ekshathe connection khola hobe na
            # shob Gmail-e nojor rakha hobe (shudhu pin kora na)
            _want = {str(x).lower() for v in SERVICE_GMAILS.values() for x in v}
            accs = {x["email"]: x for x in load_accounts() if str(x["email"]).lower() in _want}
            if not _watchers:
                print("[PUSH] accounts found: %d" % len(accs))
            for email, w in list(_watchers.items()):
                if email not in accs or accs[email]["password"] != w["password"] or not w["thread"].is_alive():
                    _stop_watcher(w)
                    _watchers.pop(email, None)
            for email, acc in accs.items():
                if email not in _watchers:
                    ev, holder = threading.Event(), {}
                    t = threading.Thread(target=watch_account, args=(acc, ev, holder), daemon=True)
                    _watchers[email] = {"thread": t, "stop": ev, "password": acc["password"], "holder": holder}
                    t.start()
        except Exception as e:
            print(f"[PUSH] supervisor error: {e}")
        time.sleep(30)

def start_push():
    threading.Thread(target=_push_supervisor, daemon=True).start()
    print("[PUSH] live push chalu. Start Command: gunicorn app:app --worker-class gthread --workers 1 --threads 16 --timeout 120")

# ======================= Card-er ⏳: shudhu ekta account-e on-demand live watch =======================
# ⏳ chaple server shudhu oi ekta Gmail-e ekta IMAP IDLE connection khole (max WAIT_WATCH_SECONDS).
# Notun mail ashle oi account-ta ekbar scan kore SSE diye browser-e pathay. Shesh hole / cancel hole connection bondho.
# Pin kora account-er permanent watcher (ENABLE_PUSH=1) already chalu thakle notun connection khola hoy na.
WAIT_WATCH_MAX = 3          # ekshathe max koyta account-e on-demand watch
WAIT_WATCH_SECONDS = 130    # browser-er 120s wait-er cheye ektu beshi; tarpor nije bondho hoy
_waiters = {}               # email(lower) -> {"stop": Event, "holder": {"mail": ...}}
_waiters_lock = threading.Lock()

def _wait_watch_run(acc, mail, stop_event, deadline):
    key = _norm_email(acc["email"])
    try:
        # Poll both folders with normal imaplib commands. IDLE watches only the
        # selected folder and raw-socket reads can miss buffered IMAP responses.
        folder_groups = (("INBOX",), ("[Gmail]/Spam", "Spam"))
        last_seen = {}

        def scan_group(group):
            for folder in group:
                try:
                    info = scan_folder(mail, acc["email"], folder,
                                       INBOX_SCAN_LIMIT if folder == "INBOX" else SPAM_SCAN_LIMIT)
                    if info:
                        return folder, info
                except Exception as e:
                    print(f"[WAIT SCAN] {acc['email']} {folder}: {e}")
            return None, None

        # Establish a baseline so old codes are not repeatedly sent as new.
        for group in folder_groups:
            folder, info = scan_group(group)
            for candidate in group:
                last_seen.setdefault(candidate, 0)
            if folder and info:
                last_seen[folder] = info.get("timestamp", 0)

        while not stop_event.is_set() and time.time() < deadline:
            for group in folder_groups:
                if stop_event.is_set() or time.time() >= deadline:
                    break
                folder, info = scan_group(group)
                if not folder or not info:
                    continue
                ts = info.get("timestamp", 0)
                if ts <= last_seen.get(folder, 0):
                    continue
                last_seen[folder] = ts
                item = {"email": acc["email"], "folder": "SPAM" if "spam" in folder.lower() else "INBOX", **make_entry(info)}
                broadcast_item(item)
                try:
                    notify_push(item)
                except Exception as e:
                    print(f"[WEBPUSH] notify error: {e}")

            # Five-second polling makes Inbox and Spam equally responsive.
            stop_event.wait(min(5, max(0, deadline - time.time())))
    except Exception as e:
        if not stop_event.is_set():
            print(f"[WAIT] {acc['email']}: {_error_reason(e)} ({type(e).__name__})")
    finally:
        try:
            mail.shutdown()
        except Exception:
            pass
        with _waiters_lock:
            w = _waiters.get(key)
            if w and w["stop"] is stop_event:
                _waiters.pop(key, None)

@app.route('/api/watch-start', methods=['POST'])
def watch_start():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    body = _json_body()
    key = _norm_email(body.get('email'))
    acc = next((x for x in load_accounts() if _norm_email(x.get('email')) == key), None)
    if not acc:
        return jsonify({"error": "Account not found"}), 404
    w = _watchers.get(acc["email"])
    if w and w["thread"].is_alive():                # pin-er permanent watcher already ache
        return jsonify({"ok": True, "via": "pinned"})
    try:
        seconds = int(body.get('seconds') or WAIT_WATCH_SECONDS)
    except (TypeError, ValueError):
        seconds = WAIT_WATCH_SECONDS
    seconds = max(10, min(seconds, WAIT_WATCH_SECONDS))
    with _waiters_lock:
        old = _waiters.pop(key, None)
        if old:
            _stop_watcher(old)
        if len(_waiters) >= WAIT_WATCH_MAX:
            return jsonify({"error": "Too many accounts are being watched. Cancel one first."}), 429
    mail = None
    try:
        mail = _imap_login(acc)
        typ, _ = mail.select("inbox", readonly=True)
        if typ != "OK":
            raise RuntimeError("cannot select inbox")
    except Exception as e:
        try:
            if mail is not None:
                mail.shutdown()
        except Exception:
            pass
        return jsonify({"error": _error_reason(e)}), 502
    ev = threading.Event()
    with _waiters_lock:
        _waiters[key] = {"stop": ev, "holder": {"mail": mail}}
    deadline = time.time() + seconds
    threading.Thread(target=_wait_watch_run, args=(acc, mail, ev, deadline), daemon=True).start()
    return jsonify({"ok": True, "via": "wait"})

@app.route('/api/watch-stop', methods=['POST'])
def watch_stop():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    key = _norm_email(_json_body().get('email'))
    with _waiters_lock:
        w = _waiters.pop(key, None)
    if w:
        _stop_watcher(w)
    return jsonify({"ok": True})

# ======================= PWA files (service worker + manifest) =======================
# sw.js root-e thakte hoy (/sw.js), nahole shob page-er scope pay na.
@app.route('/sw.js')
def service_worker():
    resp = send_from_directory(os.path.join(app.root_path, 'static'), 'sw.js', mimetype='application/javascript')
    resp.headers['Cache-Control'] = 'no-cache'
    resp.headers['Service-Worker-Allowed'] = '/'
    return resp

@app.route('/manifest.webmanifest')
def web_manifest():
    resp = send_from_directory(os.path.join(app.root_path, 'static'), 'manifest.webmanifest', mimetype='application/manifest+json')
    resp.headers['Cache-Control'] = 'no-cache'
    return resp

# ======================= Web Push (notun code ashle phone/computer-e notification) =======================
# Server-er IMAP IDLE watcher (ENABLE_PUSH=1) notun code dhorle ekhane ashe, ar subscribe kora shob device-e pathay.
# Payload end-to-end encrypted -- Google/Apple/Mozilla push service poreo na.
# Default-e notification-e code DEKHANO HOY NA ("New code for a@gmail.com"); device-wise "show code" chalu korle dekhay.
PUSH_MAX_SUBS = 10          # koyta device subscribe korte pare
PUSH_TTL = 300              # sekend: device offline thakle push service eto khon dhore rakhe
PUSH_MAX_AGE = 180          # sekend: er cheye purono code-er notification pathabo na
_PUSH_HOSTS = ("fcm.googleapis.com", "push.services.mozilla.com", "push.apple.com", "notify.windows.com")
_notified = {}              # "email|timestamp" -> kokhon pathano hoyeche (ekoi code-er duibar notification na)
_notified_lock = threading.Lock()

def push_ready():
    return bool(webpush is not None and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY and push_collection is not None)

def _push_id(endpoint):
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()

def _valid_subscription(sub):
    """Browser-er subscription object thik ache kina (ar shudhu cheno push service-er URL)."""
    if not isinstance(sub, dict):
        return None
    ep = sub.get("endpoint")
    keys = sub.get("keys") or {}
    if not isinstance(ep, str) or not ep.startswith("https://") or len(ep) > 2000:
        return None
    host = (urlparse(ep).hostname or "").lower()
    if not any(host == h or host.endswith("." + h) for h in _PUSH_HOSTS):
        return None
    p256, auth = keys.get("p256dh"), keys.get("auth")
    if not (isinstance(p256, str) and isinstance(auth, str) and 0 < len(p256) < 200 and 0 < len(auth) < 100):
        return None
    return {"endpoint": ep, "keys": {"p256dh": p256, "auth": auth}}

def _send_one(doc, payload):
    """'ok' | 'gone' (subscription mora, delete hoyeche) | 'error'."""
    try:
        webpush(
            subscription_info=doc["subscription"],
            data=json.dumps(payload, ensure_ascii=False),
            vapid_private_key=VAPID_PRIVATE_KEY,
            vapid_claims={"sub": VAPID_SUBJECT},       # prottekbar notun dict (library eta-te kichu jog kore)
            ttl=PUSH_TTL,
            headers={"Urgency": "high"},
            timeout=10,
        )
        return "ok"
    except WebPushException as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status in (404, 410):                       # device unsubscribe / app muche felse
            try:
                push_collection.delete_one({"_id": doc["_id"]})
            except Exception:
                pass
            return "gone"
        print(f"[WEBPUSH] send failed (HTTP {status}): {type(e).__name__}")
    except Exception as e:
        print(f"[WEBPUSH] error: {type(e).__name__}: {e}")
    return "error"

def _push_worker(item):
    try:
        docs = list(push_collection.find({}))
    except Exception as e:
        print(f"[WEBPUSH] read error: {e}")
        return
    email_addr = str(item.get("email", ""))
    service = item.get("service") or item.get("sender") or "New code"
    is_link = item.get("kind") == "link"
    for doc in docs:
        if item.get("auth_fail"):
            body = f"\u26a0 Suspicious email for {email_addr} - don't use this code"   # code kokhono dekhai na
        elif is_link:
            body = f"Verify link for {email_addr}"
        elif doc.get("show_code"):
            body = f"Code {item.get('code')} · {email_addr}"
        else:
            body = f"New code for {email_addr}"
        _send_one(doc, {
            "title": service, "body": body, "tag": "otp-" + email_addr.lower(),
            "url": "/?action=find", "ts": int(time.time() * 1000),
        })

# ---------- Telegram bot notification (Render Environment: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID) ----------
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
_tg = {}

def telegram_ready():
    return bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)

TELEGRAM_DELETE_AFTER = 30   # সেকেন্ড: পাঠানোর ২ মিনিট পর মেসেজ মুছে যাবে

# tg_timer_v1: মেসেজের নিচে "কত সময় পরে মুছে যাবে" লাইভ কাউন্টডাউন (~১০ সেকেন্ড পর পর এডিট)
def _tg_countdown_run(message_id, text, markup, caption, delete_fn):
    end = time.time() + TELEGRAM_DELETE_AFTER
    errs = 0
    while errs < 3:
        left = end - time.time()
        if left <= 0:
            break
        secs = int(math.ceil(left))  # tg_timer_v2: 2FA-র মতো বার + সেকেন্ড
        n = max(0, min(10, int(round(10.0 * left / TELEGRAM_DELETE_AFTER))))
        body = "%s\n\n%s %ds" % (text, "\u25b0" * n + "\u25b1" * (10 - n), secs)
        payload = {"chat_id": TELEGRAM_CHAT_ID, "message_id": message_id}
        if caption:
            method = "editMessageCaption"
            payload["caption"] = body
        else:
            method = "editMessageText"
            payload.update({"text": body, "parse_mode": "HTML", "disable_web_page_preview": True})
        if markup:
            payload["reply_markup"] = markup
        try:
            _tg_call(method, payload)
            errs = 0
        except Exception:
            errs += 1
        # tg_dot3_v1: প্রতি ৩ সেকেন্ডে ১টা ডট কাটে
        left2 = end - time.time()
        wait = left2 - 3.0 * (math.ceil(left2 / 3.0) - 1)
        if wait < 0.3:
            wait += 3.0
        time.sleep(min(wait, max(0.3, left2)))
    rest = end - time.time()
    if rest > 0:
        time.sleep(rest)
    delete_fn()

def _telegram_schedule_delete(message_id, text=None, markup=None, caption=False):
    def _run():
        try:
            import urllib.request
            url = "https://api.telegram.org/bot" + TELEGRAM_BOT_TOKEN + "/deleteMessage"
            body = json.dumps({"chat_id": TELEGRAM_CHAT_ID, "message_id": message_id}).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).close()
            print("[TELEGRAM] message deleted")
        except Exception as e:
            print("[TELEGRAM] delete failed: " + type(e).__name__)
    if text is None:
        t = threading.Timer(TELEGRAM_DELETE_AFTER, _run)
    else:
        t = threading.Thread(target=_tg_countdown_run, args=(message_id, text, markup, caption, _run))
    t.daemon = True
    t.start()

def _telegram_worker(item):
    try:
        import urllib.request
        email_addr = html_lib.escape(str(item.get("email", "")))
        service = html_lib.escape(str(item.get("service") or item.get("sender") or "New code"))
        if item.get("auth_fail"):
            text = "\u26a0 <b>%s</b>\nSuspicious email for %s - don't use this code" % (service, email_addr)
        elif item.get("kind") == "link":
            text = "\U0001f517 <b>%s</b>\nVerify link for %s (open the dashboard)" % (service, email_addr)
        else:
            tag = "\u26a0 Spam" if item.get("folder") == "SPAM" else "Inbox"
            text = "\U0001f510 <b>%s</b> \u00b7 %s\n<code>%s</code>\n%s" % (service, tag, html_lib.escape(str(item.get("code"))), email_addr)
        body = json.dumps({"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML",
                           "disable_web_page_preview": True}).encode("utf-8")
        t0 = time.time()
        url = "https://api.telegram.org/bot" + TELEGRAM_BOT_TOKEN + "/sendMessage"
        mid = None
        try:
            import requests
            if "s" not in _tg:
                _tg["s"] = requests.Session()
            r = _tg["s"].post(url, data=body, headers={"Content-Type": "application/json"}, timeout=10)
            try:
                mid = (r.json().get("result") or {}).get("message_id")
            except Exception:
                mid = None
            r.close()
        except ImportError:
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            resp = urllib.request.urlopen(req, timeout=10)
            try:
                mid = (json.loads(resp.read().decode("utf-8")).get("result") or {}).get("message_id")
            except Exception:
                mid = None
            resp.close()
        print("[TELEGRAM] sent in %d ms" % int((time.time() - t0) * 1000))
        if mid:
            _telegram_schedule_delete(mid, text)
    except Exception as e:
        print("[TELEGRAM] send failed: " + type(e).__name__)

# flood_v1: ekoi Gmail-e 5 minute-e 3 tar beshi notun code ashle Telegram-e sotorkota
FLOOD_WINDOW = 300
FLOOD_MAX = 3
FLOOD_COOLDOWN = 1800
_flood_hits = {}
_flood_alerted = {}

def _flood_check(item):
    if not telegram_ready():
        return
    em = str(item.get("email", "")).lower()
    if not em:
        return
    now = time.time()
    with _notified_lock:
        hits = [t for t in _flood_hits.get(em, []) if now - t < FLOOD_WINDOW]
        hits.append(now)
        _flood_hits[em] = hits
        if len(_flood_hits) > 500:
            for k in [k for k, v in _flood_hits.items() if not v or now - v[-1] > FLOOD_WINDOW]:
                _flood_hits.pop(k, None)
        n = len(hits)
        if n <= FLOOD_MAX or now - _flood_alerted.get(em, 0) < FLOOD_COOLDOWN:
            return
        _flood_alerted[em] = now
    text = "\U0001f6a8 <b>Too many codes</b>\n%s got %d codes in 5 minutes.\nSomeone may be trying to sign in to this account. If it is not you, check the account now." % (
        html_lib.escape(em), n)

    def _send():
        try:
            import urllib.request
            url = "https://api.telegram.org/bot" + TELEGRAM_BOT_TOKEN + "/sendMessage"
            body = json.dumps({"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML",
                               "disable_web_page_preview": True}).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).close()
        except Exception as ex:
            print("[FLOOD] alert failed: " + type(ex).__name__)
    threading.Thread(target=_send, daemon=True).start()

def notify_push(item):
    """Notun, fresh code/link hole shob subscribed device-e notification pathay (background thread-e)."""
    print("[TELEGRAM] notify_push called: push=%s tg=%s" % (push_ready(), telegram_ready()))
    if not (push_ready() or telegram_ready()):
        return
    code = item.get("code")
    if not code or code in ("No emails found", "Error", "Code not found"):
        return
    age = item.get("age_seconds", 10 ** 9)
    ttl = item.get("ttl_seconds") or OTP_TTL_SECONDS
    if age > PUSH_MAX_AGE or age >= ttl:
        print("[TELEGRAM] skipped: code too old (age=%s s)" % age)
        return
    key = f"{item.get('email')}|{item.get('timestamp')}"
    now = time.time()
    with _notified_lock:
        for k, t in list(_notified.items()):
            if now - t > 3600:
                _notified.pop(k, None)
        if key in _notified:
            print("[TELEGRAM] skipped: already notified")
            return
        _notified[key] = now
    _stat_add("code", item.get("service") or item.get("sender") or "?")   # tg_stats_v1
    try:
        _flood_check(item)   # flood_v1
    except Exception as e:
        print("[FLOOD] error: " + type(e).__name__)
    if push_ready():
        threading.Thread(target=_push_worker, args=(dict(item),), daemon=True).start()
    if telegram_ready():
        threading.Thread(target=_telegram_worker, args=(dict(item),), daemon=True).start()

# tg_cmd_v1: Telegram bot-e "/code email" likhle sorboshesh code pathay. Shudhu TELEGRAM_CHAT_ID-er chat-er kotha shone.
def _tg_call(method, payload):
    import urllib.request
    url = "https://api.telegram.org/bot" + TELEGRAM_BOT_TOKEN + "/" + method
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))

def _tg_secret():
    return hashlib.sha256(("tg-hook|" + SECRET_KEY).encode("utf-8")).hexdigest()[:48]

def _tg_reply(text, markup=None):
    try:
        res = _tg_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML", **({"reply_markup": markup} if markup else {}),
                                       "disable_web_page_preview": True})
        mid = (res.get("result") or {}).get("message_id")
        fn = globals().get("_telegram_schedule_delete")
        if mid and fn:
            fn(mid, text, markup)
    except Exception as e:
        print("[TG-CMD] reply failed: " + type(e).__name__)

# tg_ago_v1: Telegram-e code koto age eshechhe -- notun hole sekend, purono hole minute/ghonta/din
def _tg_ago(age):
    age = max(0, int(age))
    if age < 60:
        return "%ds ago" % age
    if age < 3600:
        return "%dm %ds ago" % (age // 60, age % 60)
    if age < 86400:
        return "%dh %dm ago" % (age // 3600, (age % 3600) // 60)
    return "%dd %dh ago" % (age // 86400, (age % 86400) // 3600)

def _tg_handle_code(arg):
    try:
        accs = load_accounts()
        arg = str(arg or "").strip().lower()
        acc = None
        if arg:
            exact = [a for a in accs if str(a.get("email", "")).lower() == arg]
            part = [a for a in accs if arg in str(a.get("email", "")).lower()]
            if exact:
                acc = exact[0]
            elif len(part) == 1:
                acc = part[0]
        elif len(accs) == 1:
            acc = accs[0]
        if acc is None:
            pool = part if (arg and part) else accs
            rows, row = [], []
            for a in pool[:60]:
                em_ = str(a.get("email", ""))
                label = em_[:-10] if em_.lower().endswith("@gmail.com") else em_
                row.append({"text": label[:30], "callback_data": "c:" + em_[:62]})
                if len(row) == 2:
                    rows.append(row)
                    row = []
            if row:
                rows.append(row)
            if rows:
                _tg_reply("কোন Gmail-এর কোড চান?", {"inline_keyboard": rows})
            else:
                _tg_reply("No Gmail added yet.")
            return
        out = []
        check_gmail(acc, out)
        it = out[0] if out else None
        em = html_lib.escape(str(acc.get("email", "")))
        if not it:
            _tg_reply("Could not check " + em)
            return
        code = it.get("code")
        if code == "Error":
            _tg_reply("Could not check %s: %s" % (em, html_lib.escape(str(it.get("sender", "")))))
            return
        if not code or code in ("No emails found", "Code not found"):
            _tg_reply("No recent code found for " + em)
            return
        service = html_lib.escape(str(it.get("service") or it.get("sender") or "Code"))
        if it.get("auth_fail"):
            _tg_reply("\u26a0 <b>%s</b>\nSuspicious email for %s - don't use this code" % (service, em))
            return
        if it.get("kind") == "link":
            _tg_reply("\U0001f517 <b>%s</b>\nVerify link for %s (open the dashboard)" % (service, em))
            return
        age = int(it.get("age_seconds") or 0)
        ttl = int(it.get("ttl_seconds") or OTP_TTL_SECONDS)
        ago = _tg_ago(age)
        note = " (expired)" if age >= ttl else ""
        tag = "\u26a0 Spam" if it.get("folder") == "SPAM" else "Inbox"
        _tg_reply("\U0001f510 <b>%s</b> \u00b7 %s\n<code>%s</code>\n%s\n%s%s" % (service, tag, html_lib.escape(str(code)), em, ago, note))
    except Exception as e:
        print("[TG-CMD] error: " + type(e).__name__)

# tg_2fa_v1: Telegram-e "/2fa" likhle 2FA code pathay (2FA Services + Gmail 2FA). Code 2 minute pore muche jay.
def _tg_2fa_items():
    items = []
    if _svc_ready():
        docs = list(svc_collection.find({}, {"_id": 0}))
        docs.sort(key=lambda d: (not d.get("pinned"), str(d.get("name", "")).lower()))
        for d in docs:
            items.append({"id": str(d.get("sid", "")), "name": str(d.get("name", "")),
                          "label": str(d.get("label", "")), "doc": d, "gm": False})
    if _totp_ready():
        for d in totp_collection.find({}, {"_id": 0}):
            em = str(d.get("email", "")).lower()
            if em:
                items.append({"id": "gm:" + em, "name": "Google", "label": em, "doc": d, "gm": True})
    return items

def _tg_2fa_code(it, now):
    d = it["doc"]
    if it["gm"]:
        plain = json.loads(_totp_fernet.decrypt(d["secret_enc"].encode()).decode())
        if plain.get("e") != it["label"]:
            return None
        return totp_window(plain["s"], d["digits"], d["period"], d["algo"], now)
    p = _svc_public(d, now)
    return p if p.get("code") else None

# tg_2fa_live_v1: Telegram-e 2FA code-er countdown live kome (message edit kore, ~3 sekend por por)
def _tg_2fa_live(title, label, w, period, sid=None):
    code = html_lib.escape(str(w["code"]))
    suffix = (" \u00b7 " + label) if label else ""
    total = float(period or 30)
    end = time.time() + float(w.get("remaining_ms") or (int(w["remaining"]) * 1000)) / 1000.0

    def txt(left):
        n = max(0, min(10, int(round(10.0 * left / total))))
        bar = "\u25b0" * n + "\u25b1" * (10 - n)
        return "\U0001f511 <b>%s</b>%s\n<code>%s</code>\n%s %ds" % (title, suffix, code, bar, max(0, int(math.ceil(left))))

    res = _tg_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": txt(end - time.time()),
                                   "parse_mode": "HTML", "disable_web_page_preview": True})
    mid = (res.get("result") or {}).get("message_id")
    if not mid:
        return
    _telegram_schedule_delete(mid)
    errs = 0
    while errs < 3:
        left = end - time.time()
        if left <= 0:
            break
        time.sleep(min(3.0, max(0.3, left)))
        left = end - time.time()
        if left <= 0:
            break
        try:
            _tg_call("editMessageText", {"chat_id": TELEGRAM_CHAT_ID, "message_id": mid, "text": txt(left),
                                         "parse_mode": "HTML", "disable_web_page_preview": True})
            errs = 0
        except Exception:
            errs += 1
    try:
        _tg_call("editMessageText", {"chat_id": TELEGRAM_CHAT_ID, "message_id": mid,
                                     "text": "\u231b <b>%s</b>%s\nExpired - tap below for a new code" % (title, suffix), **({"reply_markup": {"inline_keyboard": [[{"text": "\U0001f504 New code", "callback_data": ("t:" + str(sid))[:62]}]]}} if sid else {}),
                                     "parse_mode": "HTML", "disable_web_page_preview": True})
    except Exception:
        pass

def _tg_handle_2fa(arg, group=None):
    try:
        if not (_svc_ready() or _totp_ready()):
            _tg_reply("2FA is not set up on the server.")
            return
        arg = str(arg or "").strip().lower()
        items = _tg_2fa_items()
        if not items:
            _tg_reply("No 2FA added yet.")
            return
        # tg_2fa_menu_v1: /2fa -> age duto button (Gmail 2FA / Service 2FA), tarpor shudhu oi group-er list
        if group == "gm":
            items = [i for i in items if i["gm"]]
        elif group == "sv":
            items = [i for i in items if not i["gm"]]
        if not items:
            _tg_reply("No 2FA added in this group yet.")
            return
        if not arg and group is None and any(i["gm"] for i in items) and any(not i["gm"] for i in items):
            _tg_reply("কোন ধরনের 2FA কোড চান?", {"inline_keyboard": [[
                {"text": "\U0001f4e7 Gmail 2FA", "callback_data": "tm:gm"},
                {"text": "\U0001f510 Service 2FA", "callback_data": "tm:sv"}]]})
            return
        pick, pool = None, items
        if arg:
            exact = [i for i in items if i["id"].lower() == arg]
            part = [i for i in items if arg in i["name"].lower() or arg in i["label"].lower()]
            hit = exact or part
            if len(hit) == 1:
                pick = hit[0]
            elif hit:
                pool = hit
        elif len(items) == 1:
            pick = items[0]
        if pick is None:
            rows = []
            for i in pool[:60]:
                text = i["label"] if i["gm"] else i["name"] + ((" \u00b7 " + i["label"]) if i["label"] else "")
                rows.append([{"text": text[:40], "callback_data": ("t:" + i["id"])[:62]}])
            _tg_reply("কোনটার 2FA কোড চান?", {"inline_keyboard": rows})
            return
        w = _tg_2fa_code(pick, time.time())
        if not w:
            _tg_reply("Could not read the saved 2FA key.")
            return
        title = html_lib.escape(pick["name"])
        label = html_lib.escape(pick["label"])
        _tg_2fa_live(title, label, w, pick["doc"].get("period", 30), pick["id"])
    except Exception as e:
        print("[TG-2FA] error: " + type(e).__name__)

# tg_devices_v1: Telegram-e "/devices" -- login thaka device-er list, button-e sign-out
def _tg_handle_devices(note=""):
    try:
        if sessions_collection is None:
            _tg_reply("Database not connected.")
            return
        now = time.time()
        docs = list(sessions_collection.find({"last": {"$gte": now - IDLE_TIMEOUT - 30}}).sort("last", -1).limit(20))
        if not docs:
            _tg_reply(note + "No device is logged in right now.")
            return
        lines, rows = [], []
        for n, d in enumerate(docs, 1):
            dev = str(d.get("device") or "Unknown device")
            ip = str(d.get("ip") or "?")
            lines.append("%d. <b>%s</b>\nIP: %s \u00b7 %s" % (n, html_lib.escape(dev), html_lib.escape(ip), _tg_ago(now - d.get("last", now))))
            rows.append([{"text": ("\U0001f6aa %d \u00b7 %s" % (n, dev))[:40], "callback_data": "d:" + str(d["_id"])}])
        _tg_reply(note + "\U0001f5a5 <b>Logged-in devices</b>\n\n" + "\n\n".join(lines), {"inline_keyboard": rows})
    except Exception as e:
        print("[TG-DEVICES] error: " + type(e).__name__)

def _tg_handle_device_out(sid):
    try:
        if sessions_collection is None or not re.fullmatch(r"[0-9a-f]{32}", str(sid or "")):
            return
        r = sessions_collection.delete_one({"_id": sid})
        note = "\u2705 Signed out.\n\n" if r.deleted_count else "Already signed out.\n\n"
        _tg_handle_devices(note)
    except Exception as e:
        print("[TG-DEVICES] signout error: " + type(e).__name__)

# tg_lock_v1: Telegram-e "/lock" -- joruri obosthay shob device ekbare sign-out
def _tg_handle_lock():
    try:
        if sessions_collection is None:
            _tg_reply("Database not connected.")
            return
        r = sessions_collection.delete_many({})
        _tg_reply("\U0001f512 <b>Locked.</b> %d device(s) signed out.\nLogin again with your password." % r.deleted_count)
    except Exception as e:
        print("[TG-LOCK] error: " + type(e).__name__)

# tg_miniapp_v1: Telegram Mini App -- Telegram-er bhitorei dashboard khole
def _tg_handle_app():
    try:
        _tg_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID,
                                 "text": "\U0001f4f1 Open the dashboard inside Telegram",
                                 "reply_markup": {"inline_keyboard": [[{"text": "Open Dashboard",
                                                                        "web_app": {"url": ORIGIN.rstrip("/") + "/"}}]]}})
    except Exception as e:
        print("[TG-APP] failed: " + type(e).__name__)

# tg_ext_menu_v1: /extension -> 3 ta button; button chaple oi extension-er latest (main branch) ZIP pathay
_TG_EXT_REPOS = {
    "bvt": ("tonirshaik", "Bangla-Voice-Typing", "Bangla Voice Typing", "bangla-voice-typing.zip"),
    "fbt": ("tonirshaik", "FB-Toolkit-", "FB Toolkit", "fb-toolkit.zip"),
}
_TG_EXT_MAX = 45 * 1024 * 1024

def _tg_handle_ext_menu():
    _tg_reply("কোন এক্সটেনশনের ZIP চান?", {"inline_keyboard": [
        [{"text": "\U0001f9e9 Gmail OTP Dashboard", "callback_data": "x:app"}],
        [{"text": "\U0001f9e9 Bangla Voice Typing", "callback_data": "x:bvt"}],
        [{"text": "\U0001f9e9 FB Toolkit", "callback_data": "x:fbt"}]]})

def _tg_handle_ext_pick(key):
    if key == "app":
        _tg_handle_ext()
        return
    info = _TG_EXT_REPOS.get(key)
    if not info:
        return
    owner, repo, title, fname = info
    try:
        import urllib.request
        url = "https://codeload.github.com/%s/%s/zip/refs/heads/main" % (owner, repo)
        req = urllib.request.Request(url, headers={"User-Agent": "otp-dashboard"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read(_TG_EXT_MAX + 1)
        if len(data) > _TG_EXT_MAX:
            _tg_reply("ZIP is too big for Telegram (over 45 MB).")
            return
        ok = _tg_send_file(fname, data, "%s - latest (main). Unzip, open the inner folder, then Chrome > Extensions > Load unpacked" % title, auto_delete=True)
        if not ok:
            _tg_reply("Could not send the file. Try again.")
    except Exception as e:
        print("[TG-EXT] pick error: " + type(e).__name__)
        _tg_reply("Could not download %s from GitHub. Try again." % html_lib.escape(title))

# tg_apk_v1: /apk -> Voice-Sender repo-r shesh release-er APK Telegram-e pathay
APK_REPO = ("tonirshaik", "Voice-Sender")
APK_MAX = 45 * 1024 * 1024

def _tg_handle_apk():
    try:
        import urllib.request
        import urllib.error
        try:
            durl = "https://github.com/%s/%s/releases/latest/download/VoiceSender.apk" % APK_REPO
            with urllib.request.urlopen(urllib.request.Request(durl, headers={"User-Agent": "otp-dashboard"}), timeout=60) as r0:
                data0 = r0.read(APK_MAX + 1)
            if 0 < len(data0) <= APK_MAX and data0[:2] == b"PK":
                t0 = ""
                try:
                    with urllib.request.urlopen(urllib.request.Request("https://api.github.com/repos/%s/%s/releases/latest" % APK_REPO, headers={"User-Agent": "otp-dashboard", "Accept": "application/vnd.github+json"}), timeout=5) as r1:
                        j1 = json.loads(r1.read().decode("utf-8"))
                    t0 = str(j1.get("name") or j1.get("tag_name") or "")
                except Exception:
                    t0 = ""
                if not t0:
                    try:
                        with urllib.request.urlopen(urllib.request.Request("https://github.com/%s/%s/releases.atom" % APK_REPO, headers={"User-Agent": "otp-dashboard"}), timeout=8) as r2:
                            x2 = r2.read(200000).decode("utf-8", "ignore")
                        m2 = re.search(r"<entry>.*?<title>(.*?)</title>", x2, re.S)
                        t0 = html_lib.unescape(m2.group(1)).strip()[:40] if m2 else ""
                    except Exception as e2:
                        print("[TG-APK] atom failed: " + type(e2).__name__)
                        t0 = ""
                cap0 = ("Voice Sender - latest APK (%s)" % t0) if t0 else "Voice Sender - latest APK"
                if _tg_send_file("VoiceSender.apk", data0, cap0, auto_delete=True):
                    return
        except Exception as e0:
            print("[TG-APK] direct failed: " + type(e0).__name__)
        api = "https://api.github.com/repos/%s/%s/releases/latest" % APK_REPO
        hdr = {"User-Agent": "otp-dashboard", "Accept": "application/vnd.github+json"}
        try:
            with urllib.request.urlopen(urllib.request.Request(api, headers=hdr), timeout=15) as r:
                rel = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as he:
            if he.code == 404:
                _tg_reply("GitHub-এ এখনো কোনো Release নেই। Voice-Sender-এর Actions-এ বিল্ড সবুজ হয়েছে কিনা দেখুন।")
                return
            raise
        assets = [a for a in rel.get("assets", []) if str(a.get("name", "")).lower().endswith(".apk")]
        if not assets:
            _tg_reply("সর্বশেষ Release-এ কোনো .apk ফাইল নেই।")
            return
        a = assets[0]
        if int(a.get("size") or 0) > APK_MAX:
            _tg_reply("APK টেলিগ্রামের জন্য অনেক বড় (৪৫ MB-র বেশি)।")
            return
        req = urllib.request.Request(a["browser_download_url"], headers={"User-Agent": "otp-dashboard"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read(APK_MAX + 1)
        if len(data) > APK_MAX:
            _tg_reply("APK টেলিগ্রামের জন্য অনেক বড় (৪৫ MB-র বেশি)।")
            return
        fname = re.sub(r"[^A-Za-z0-9._-]", "_", str(a.get("name") or "voice-sender.apk"))[:80]
        title = str(rel.get("name") or rel.get("tag_name") or "")
        if not _tg_send_file(fname, data, ("Voice Sender - latest APK (%s)" % title).strip(), auto_delete=True):
            _tg_reply("ফাইল পাঠানো গেল না। আবার চেষ্টা করুন।")
    except Exception as e:
        print("[TG-APK] error: " + type(e).__name__)
        _tg_reply("GitHub থেকে APK আনা গেল না (%s)। আবার চেষ্টা করুন।" % html_lib.escape(type(e).__name__ + ((" " + str(getattr(e, "code", ""))) if getattr(e, "code", None) else "")))

# tg_card_v1: /card -> কার্ডের বাটন, চাপলে কার্ড দেখায় (২ মিনিট পর মুছে যায়)। তথ্য এনক্রিপ্টেড ডাটাবেসে।
def _tg_card_fmt(num):
    return " ".join(num[i:i + 4] for i in range(0, len(num), 4))

def _tg_handle_card_add(arg, mid):
    try:
        if mid:
            try:
                _tg_call("deleteMessage", {"chat_id": TELEGRAM_CHAT_ID, "message_id": mid})
            except Exception:
                pass
        if _totp_fernet is None or prefs_collection is None:
            _tg_reply("Card feature is not set up on the server.")
            return
        parts = [p.strip() for p in str(arg or "").split("|")]
        if len(parts) < 4:
            _tg_reply("Format:\n<code>/addcard Name|Number|MM/YY|CVV|Holder</code>")
            return
        name = parts[0][:30]
        num = re.sub(r"\D", "", parts[1])
        exp = parts[2][:10]
        cvv = re.sub(r"\D", "", parts[3])
        holder = parts[4][:40] if len(parts) > 4 else ""
        if not name or not (13 <= len(num) <= 19) or not (3 <= len(cvv) <= 4) or not re.fullmatch(r"\d{2}/(\d{2}|\d{4})", exp):
            _tg_reply("Wrong values. Format:\n<code>/addcard Name|Number|MM/YY|CVV|Holder</code>")
            return
        cid = uuid.uuid4().hex
        blob = _totp_fernet.encrypt(json.dumps({"i": cid, "n": num, "x": exp, "c": cvv, "h": holder}).encode()).decode()
        prefs_collection.update_one({"_id": "card:" + cid}, {"$set": {"name": name, "enc": blob, "at": time.time()}}, upsert=True)
        _tg_reply("\u2705 Card saved: <b>%s</b>\n(your message was deleted)" % html_lib.escape(name))
    except Exception as e:
        print("[TG-CARD] add error: " + type(e).__name__)

def _tg_handle_card_menu():
    try:
        if prefs_collection is None:
            _tg_reply("Database not connected.")
            return
        docs = list(prefs_collection.find({"_id": {"$regex": "^card:"}}, {"name": 1}))
        docs.sort(key=lambda d: str(d.get("name", "")).lower())
        if not docs:
            _tg_reply("No card added yet. Use:\n<code>/addcard Name|Number|MM/YY|CVV|Holder</code>")
            return
        rows = [[{"text": ("\U0001f4b3 " + str(d.get("name", "Card")))[:40], "callback_data": "k:" + str(d["_id"])[5:]}] for d in docs[:30]]
        _tg_reply("কোন কার্ড দেখবেন?", {"inline_keyboard": rows})
    except Exception as e:
        print("[TG-CARD] menu error: " + type(e).__name__)

_CARD_ACCOUNTS = {"1207": "1891050542435", "6810": "7017338736516"}

def _tg_handle_card_show(cid):
    try:
        if _totp_fernet is None or prefs_collection is None or not re.fullmatch(r"[0-9a-f]{32}", str(cid or "")):
            return
        d = prefs_collection.find_one({"_id": "card:" + cid})
        if not d:
            _tg_reply("Card not found.")
            return
        p = json.loads(_totp_fernet.decrypt(d["enc"].encode()).decode())
        if p.get("i") != cid:
            _tg_reply("Could not read the card.")
            return
        brand = "VISA" if str(p["n"]).startswith("4") else "CARD"
        text = "\U0001f4b3 <b>%s</b> \u00b7 %s\nCard: <code>%s</code>\nHolder: %s\nValid: <code>%s</code>   CVV: <code>%s</code>" % (
            html_lib.escape(str(d.get("name", "Card"))), brand, _tg_card_fmt(str(p["n"])),
            html_lib.escape(str(p.get("h", ""))), html_lib.escape(str(p["x"])), html_lib.escape(str(p["c"])))
        _acct = _CARD_ACCOUNTS.get(str(p["n"])[-4:])
        if _acct:
            text += "\nAccount: <code>%s</code>" % html_lib.escape(_acct)
        _tg_reply(text)
    except Exception as e:
        print("[TG-CARD] show error: " + type(e).__name__)

# tg_doc_v1: /doc -> ডকুমেন্টের বাটন, চাপলে ফাইল আসে (৩০ সেকেন্ড পর মুছে যায়)। পাসওয়ার্ড Render Environment-এ।
DOCS_API = "https://tonir-vault-api.tonirshaik.workers.dev"
DOCS_MAX = 45 * 1024 * 1024
_DOC_CATS = [("cv", "CV"), ("diploma", "Diploma"), ("school", "School"),
             ("citizen", "Citizen"), ("passport", "Passport"), ("nid", "ID Card")]

def _tg_docs_pw(cat):
    try:
        raw = os.environ.get("DOCS_PASSWORDS", "").strip()
        if raw:
            d = json.loads(raw)
            if isinstance(d, dict) and d.get(cat):
                return str(d[cat])
    except Exception:
        pass
    return os.environ.get("DOCS_PASSWORD", "").strip()

def _tg_doc_http(url, payload=None):
    import urllib.request
    headers = {"User-Agent": "Mozilla/5.0 (otp-dashboard)"}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read(DOCS_MAX + 1)

def _tg_handle_doc_menu():
    try:
        rows = [[{"text": ("\U0001f4c4 " + label)[:40], "callback_data": "o:" + cat}] for cat, label in _DOC_CATS]
        _tg_reply("কোন ডকুমেন্ট চান?", {"inline_keyboard": rows})
    except Exception as e:
        print("[TG-DOC] menu error: " + type(e).__name__)

def _tg_doc_ext(data):
    if data[:4] == b"%PDF":
        return "pdf"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"\x89PNG":
        return "png"
    if data[:4] == b"PK\x03\x04":
        return "zip"
    return ""

def _tg_doc_send_all(label, cat, link):
    """Drive ফোল্ডার/ফাইল লিংক থেকে ফাইল নামিয়ে টেলিগ্রামে পাঠায়। অন্তত ১টা গেলে True।"""
    files = []
    m = re.search(r"/folders/([\w-]{10,})", link)
    if m:
        page = _tg_doc_http("https://drive.google.com/embeddedfolderview?id=" + m.group(1)).decode("utf-8", "ignore")
        ids = re.findall(r'id="entry-([\w-]{10,})"', page)
        titles = re.findall(r'flip-entry-title">([^<]*)<', page)
        for i, fid in enumerate(ids[:8]):
            files.append((fid, html_lib.unescape(titles[i]) if i < len(titles) else ""))
    else:
        m2 = re.search(r"/file/d/([\w-]{10,})", link) or re.search(r"[?&]id=([\w-]{10,})", link)
        if m2:
            files.append((m2.group(1), ""))
    sent = 0
    for fid, title in files:
        try:
            data = _tg_doc_http("https://drive.usercontent.google.com/download?id=%s&export=download&confirm=t" % fid)
        except Exception as e:
            print("[TG-DOC] file download failed: " + type(e).__name__)
            continue
        if not data or len(data) > DOCS_MAX or data[:1] == b"<":
            continue
        ext = _tg_doc_ext(data)
        name = re.sub(r"[^A-Za-z0-9.\- ]", "_", title).strip()[:60] or cat
        if ext and not name.lower().endswith("." + ext):
            name += "." + ext
        try:
            if _tg_send_file(name, data, "\U0001f4c4 " + label, auto_delete=True):
                sent += 1
        except Exception as e:
            print("[TG-DOC] send failed: " + type(e).__name__)
    return sent > 0

def _tg_handle_doc_show(cat):
    try:
        label = dict(_DOC_CATS).get(cat)
        if not label:
            return
        pw = _tg_docs_pw(cat)
        if not pw:
            _tg_reply("Document password is not set on the server (DOCS_PASSWORDS).")
            return
        from urllib.parse import quote
        tok = json.loads(_tg_doc_http(DOCS_API + "/login", {"category": cat, "password": pw}).decode("utf-8")).get("token")
        if not tok:
            _tg_reply("Could not open %s." % html_lib.escape(label))
            return
        link = json.loads(_tg_doc_http(DOCS_API + "/document?category=" + quote(cat) + "&token=" + quote(str(tok))).decode("utf-8")).get("link")
        if not isinstance(link, str) or not link.startswith("https://"):
            _tg_reply("%s: link not found." % html_lib.escape(label))
            return
        try:
            sent = _tg_doc_send_all(label, cat, link)
        except Exception as e2:
            sent = False
            print("[TG-DOC] download failed: " + type(e2).__name__)
        if not sent:
            _tg_reply("\U0001f4c4 <b>%s</b>\n%s" % (html_lib.escape(label), html_lib.escape(link)))
    except Exception as e:
        code = getattr(e, "code", None)
        print("[TG-DOC] show error: " + type(e).__name__ + (" " + str(code) if code else ""))
        if code == 401:
            _tg_reply("Wrong document password in the server setting.")
        elif code == 429:
            _tg_reply("Too many tries. Wait a moment.")
        else:
            _tg_reply("Could not get the document. Try again.")

# tg_repo_v1: /repo -> ৫টা রিপোর বাটন, চাপলে সর্বশেষ কোডের ZIP পাঠায় (৩০ সেকেন্ড পর মুছে যায়)।
_TG_REPOS = {
    "app": ("tonirshaik", "gmail-otp-dashboard", "Gmail OTP Dashboard", "gmail-otp-dashboard.zip"),
    "gal": ("tonirshaik", "tonirshaik", "Tonir Shaik Gallery", "tonirshaik.zip"),
    "web": ("tonirshaik", "tonirshaik_web", "Tonir Shaik Web", "tonirshaik_web.zip"),
    "fbt": ("tonirshaik", "FB-Toolkit-", "FB Toolkit", "fb-toolkit.zip"),
    "bvt": ("tonirshaik", "Bangla-Voice-Typing", "Bangla Voice Typing", "bangla-voice-typing.zip"),
}
_TG_REPO_MAX = 45 * 1024 * 1024

def _tg_handle_repo_menu():
    try:
        rows = [[{"text": ("\U0001f4e6 " + v[2])[:40], "callback_data": "r:" + k}] for k, v in _TG_REPOS.items()]
        _tg_reply("কোন রিপো চান?", {"inline_keyboard": rows})
    except Exception as e:
        print("[TG-REPO] menu error: " + type(e).__name__)

def _tg_handle_repo_pick(key):
    info = _TG_REPOS.get(key)
    if not info:
        return
    owner, repo, title, fname = info
    try:
        import urllib.request
        url = "https://codeload.github.com/%s/%s/zip/HEAD" % (owner, repo)
        headers = {"User-Agent": "otp-dashboard"}
        tok = os.environ.get("GITHUB_TOKEN", "").strip()
        if tok:
            headers["Authorization"] = "Bearer " + tok
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
            data = r.read(_TG_REPO_MAX + 1)
        if len(data) > _TG_REPO_MAX:
            _tg_reply("ZIP is too big for Telegram (over 45 MB).")
            return
        if not _tg_send_file(fname, data, "%s - latest code" % title, auto_delete=True):
            _tg_reply("Could not send the file. Try again.")
    except Exception as e:
        code = getattr(e, "code", None)
        print("[TG-REPO] error: " + type(e).__name__ + (" " + str(code) if code else ""))
        if code == 404:
            _tg_reply("%s: repo not found (maybe private - set GITHUB_TOKEN)." % html_lib.escape(title))
        else:
            _tg_reply("Could not download %s. Try again." % html_lib.escape(title))

# tg_gallery_v1: বটে ছবি পাঠালে গ্যালারিতে (Google Drive) আপলোড হয়। ক্যাপশনে নাম দিলে ট্যাগ হয়। পাসওয়ার্ড Render Environment-এ (GALLERY_PASSWORD)।
GALLERY_API = "https://tonir-image-proxy.tonirshaik.workers.dev/gallery-data"
TG_PHOTO_MAX = 20 * 1024 * 1024

def _tg_gallery_names(caption):
    names = []
    for part in re.split(r"[,\n]+", str(caption or "")):
        p = re.sub(r"\s+", " ", part).strip()[:40]
        if p and p.lower() not in [x.lower() for x in names]:
            names.append(p)
    return names[:20]

def _tg_handle_photo(msg):
    try:
        import urllib.request
        pw = os.environ.get("GALLERY_PASSWORD", "").strip()
        if not pw:
            _tg_reply("Gallery password is not set on the server (GALLERY_PASSWORD).")
            return
        if msg.get("photo"):
            ph = msg["photo"][-1]
            fid = ph.get("file_id")
            size = int(ph.get("file_size") or 0)
            mime = "image/jpeg"
            name = "tg-%d.jpg" % int(time.time() * 1000)
        else:
            doc = msg.get("document") or {}
            fid = doc.get("file_id")
            size = int(doc.get("file_size") or 0)
            mime = str(doc.get("mime_type") or "image/jpeg")
            name = re.sub(r"[^A-Za-z0-9._-]", "_", str(doc.get("file_name") or ""))[:80] or ("tg-%d.jpg" % int(time.time() * 1000))
        if not fid:
            return
        if size > TG_PHOTO_MAX:
            _tg_reply("Photo is too big (max 20 MB).")
            return
        info = _tg_call("getFile", {"file_id": fid})
        fpath = (info.get("result") or {}).get("file_path")
        if not fpath:
            _tg_reply("Could not read the photo. Try again.")
            return
        furl = "https://api.telegram.org/file/bot" + TELEGRAM_BOT_TOKEN + "/" + fpath
        with urllib.request.urlopen(urllib.request.Request(furl, headers={"User-Agent": "otp-dashboard"}), timeout=60) as r:
            data = r.read(TG_PHOTO_MAX + 1)
        if not data or len(data) > TG_PHOTO_MAX:
            _tg_reply("Photo is too big (max 20 MB).")
            return
        names = _tg_gallery_names(msg.get("caption"))
        cat = "group" if len(names) >= 3 else ("dual" if len(names) == 2 else "single")
        payload = {"password": pw, "image": "data:%s;base64,%s" % (mime, base64.b64encode(data).decode("ascii")),
                   "mimeType": mime, "filename": name, "caption": ", ".join(names), "cat": cat}
        req = urllib.request.Request(GALLERY_API, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (otp-dashboard)"})
        with urllib.request.urlopen(req, timeout=120) as r:
            res = json.loads(r.read().decode("utf-8"))
        if isinstance(res, dict) and res.get("success"):
            _tg_reply("\u2705 Gallery-te upload hoyeche (%s%s)" % (cat.capitalize(), (": " + html_lib.escape(", ".join(names))) if names else ""))
        else:
            err = str((res or {}).get("error") or "unknown error") if isinstance(res, dict) else "unknown error"
            _tg_reply("\u274c Upload failed: " + html_lib.escape(err[:150]))
    except Exception as e:
        print("[TG-PHOTO] error: " + type(e).__name__)
        _tg_reply("\u274c Could not upload the photo. Try again.")

# tg_upload_v1: /upload -> ছবি জমা -> Done -> নাম -> আপলোড (গ্যালারি)। অবস্থা ডাটাবেসে থাকে, ১০ মিনিটে শেষ।
UPL_ID = "upl_session"
UPL_TTL = 600
UPL_MAX = 20

def _upl_get():
    if prefs_collection is None:
        return None
    d = prefs_collection.find_one({"_id": UPL_ID})
    if d and time.time() - float(d.get("at") or 0) < UPL_TTL:
        return d
    return None

def _upl_view(step, n):
    if step == "photos":
        text = ("\U0001f4e4 ছবি পাঠান (একসাথে অনেকগুলো পাঠানো যায়; File হিসেবে পাঠালে মান ভালো থাকে)।\n\n"
                "জমেছে: %d টা ছবি\nপাঠানো শেষ হলে \u2705 Done চাপুন।" % n)
        kb = [[{"text": "\u2705 Done", "callback_data": "u:done"}, {"text": "\u274c Cancel", "callback_data": "u:cancel"}]]
    else:
        text = ("জমেছে: %d টা ছবি।\n\nএখন নাম লিখে পাঠান, কমা দিয়ে আলাদা করে (যেমন: Tonir, Rahim)। সব ছবিতে এই নাম বসবে।\n"
                "নাম ছাড়া চাইলে Skip চাপুন।" % n)
        kb = [[{"text": "\u23ed Skip", "callback_data": "u:skip"}, {"text": "\u274c Cancel", "callback_data": "u:cancel"}]]
    return text, {"inline_keyboard": kb}

def _upl_edit(mid, text, markup):
    try:
        _tg_call("editMessageText", {"chat_id": TELEGRAM_CHAT_ID, "message_id": mid, "text": text, "reply_markup": markup})
    except Exception:
        pass

def _tg_upload_start():
    try:
        if prefs_collection is None:
            _tg_reply("Database not connected.")
            return
        if not os.environ.get("GALLERY_PASSWORD", "").strip():
            _tg_reply("Gallery password is not set on the server (GALLERY_PASSWORD).")
            return
        text, markup = _upl_view("photos", 0)
        res = _tg_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": text, "reply_markup": markup})
        mid = (res.get("result") or {}).get("message_id")
        prefs_collection.update_one({"_id": UPL_ID}, {"$set": {"step": "photos", "files": [], "mid": mid, "at": time.time()}}, upsert=True)
    except Exception as e:
        print("[TG-UPLOAD] start error: " + type(e).__name__)

def _tg_photo_router(msg):
    try:
        d = _upl_get()
        if not d or d.get("step") != "photos":
            _tg_reply("ছবি আপলোড করতে আগে /upload দিন।")
            return
        if msg.get("photo"):
            ph = msg["photo"][-1]
            entry = {"fid": ph.get("file_id"), "size": int(ph.get("file_size") or 0), "mime": "image/jpeg",
                     "name": "tg-%d.jpg" % int(time.time() * 1000)}
        else:
            doc = msg.get("document") or {}
            entry = {"fid": doc.get("file_id"), "size": int(doc.get("file_size") or 0),
                     "mime": str(doc.get("mime_type") or "image/jpeg"),
                     "name": re.sub(r"[^A-Za-z0-9._-]", "_", str(doc.get("file_name") or ""))[:80] or ("tg-%d.jpg" % int(time.time() * 1000))}
        if not entry["fid"]:
            return
        if entry["size"] > TG_PHOTO_MAX:
            _tg_reply("Photo is too big (max 20 MB).")
            return
        r = prefs_collection.update_one(
            {"_id": UPL_ID, "step": "photos", "files.%d" % (UPL_MAX - 1): {"$exists": False}},
            {"$push": {"files": entry}, "$set": {"at": time.time()}})
        if r.matched_count == 0:
            _tg_reply("সর্বোচ্চ %d টা ছবি একসাথে। Done চাপুন।" % UPL_MAX)
            return
        d2 = _upl_get()
        if d2 and d2.get("mid"):
            text, markup = _upl_view("photos", len(d2.get("files") or []))
            _upl_edit(d2["mid"], text, markup)
    except Exception as e:
        print("[TG-UPLOAD] photo error: " + type(e).__name__)

IMGBB_PROXY = "https://tonir-image-proxy.tonirshaik.workers.dev/imgbb-upload"

def _tg_imgbb_upload(data):
    import urllib.request
    import urllib.error
    key = os.environ.get("IMGBB_API_KEY", "").strip()
    pw = os.environ.get("GALLERY_PASSWORD", "").strip()
    if not key:
        return None, None, "IMGBB_API_KEY not set"
    if not pw:
        return None, None, "GALLERY_PASSWORD not set"
    body = json.dumps({"password": pw, "key": key, "image": base64.b64encode(data).decode("ascii")}).encode("utf-8")
    req = urllib.request.Request(IMGBB_PROXY, data=body,
                                 headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (otp-dashboard)"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            res = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as he:
        try:
            res = json.loads(he.read().decode("utf-8"))
        except Exception:
            return None, None, "ImgBB HTTP %s" % he.code
    d = (res or {}).get("data") or {}
    if res.get("success") and d.get("url"):
        thumb = (d.get("thumb") or {}).get("url") or (d.get("medium") or {}).get("url") or d["url"]
        return d["url"], thumb, ""
    msg = (res or {}).get("error")
    if isinstance(msg, dict):
        msg = msg.get("message")
    return None, None, "ImgBB: " + str(msg or "upload failed")[:130]

def _tg_gallery_send(f, names, dest="drive"):
    import urllib.request
    pw = os.environ.get("GALLERY_PASSWORD", "").strip()
    if not pw:
        return False, "password not set"
    info = _tg_call("getFile", {"file_id": f.get("fid")})
    fpath = (info.get("result") or {}).get("file_path")
    if not fpath:
        return False, "file not readable"
    furl = "https://api.telegram.org/file/bot" + TELEGRAM_BOT_TOKEN + "/" + fpath
    with urllib.request.urlopen(urllib.request.Request(furl, headers={"User-Agent": "otp-dashboard"}), timeout=60) as r:
        data = r.read(TG_PHOTO_MAX + 1)
    if not data or len(data) > TG_PHOTO_MAX:
        return False, "file too big"
    cat = "group" if len(names) >= 3 else ("dual" if len(names) == 2 else "single")
    if dest == "imgbb":
        url, thumb, err = _tg_imgbb_upload(data)
        if not url:
            return False, err
        payload = {"password": pw, "action": "addTextLink", "url": url, "thumbUrl": thumb or "",
                   "names": ", ".join(names), "cat": cat}
    else:
        mime = f.get("mime") or "image/jpeg"
        payload = {"password": pw, "image": "data:%s;base64,%s" % (mime, base64.b64encode(data).decode("ascii")),
                   "mimeType": mime, "filename": f.get("name") or "tg.jpg", "caption": ", ".join(names), "cat": cat}
    req = urllib.request.Request(GALLERY_API, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (otp-dashboard)"})
    with urllib.request.urlopen(req, timeout=120) as r:
        res = json.loads(r.read().decode("utf-8"))
    if isinstance(res, dict) and res.get("success"):
        return True, ""
    return False, (str(res.get("error") or "unknown error") if isinstance(res, dict) else "unknown error")[:150]

def _tg_del_msg(mid):
    if not mid:
        return
    try:
        _tg_call("deleteMessage", {"chat_id": TELEGRAM_CHAT_ID, "message_id": mid})
    except Exception:
        pass

def _upl_ask(i):
    d = _upl_get()
    if not d:
        return
    files = d.get("files") or []
    if i >= len(files):
        return
    cap = "\U0001f5bc ছবি %d/%d \u2014 এই ছবির নাম লিখে পাঠান (কমা দিয়ে, যেমন: Tonir, Rahim)।\nনাম ছাড়া চাইলে Skip চাপুন।" % (i + 1, len(files))
    kb = {"inline_keyboard": [[{"text": "\u23ed Skip", "callback_data": "u:skip"}, {"text": "\u274c Cancel", "callback_data": "u:cancel"}]]}
    fid = files[i].get("fid")
    try:
        res = _tg_call("sendPhoto", {"chat_id": TELEGRAM_CHAT_ID, "photo": fid, "caption": cap, "reply_markup": kb})
    except Exception:
        res = _tg_call("sendDocument", {"chat_id": TELEGRAM_CHAT_ID, "document": fid, "caption": cap, "reply_markup": kb})
    mid = (res.get("result") or {}).get("message_id")
    prefs_collection.update_one({"_id": UPL_ID}, {"$set": {"mid": mid, "i": i, "at": time.time()}})

def _tg_upload_finish():
    try:
        d = prefs_collection.find_one_and_delete({"_id": UPL_ID, "step": "names"})
        if not d:
            return
        files = d.get("files") or []
        _tg_del_msg(d.get("mid"))
        st = None
        try:
            r0 = _tg_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": "\u23f3 আপলোড হচ্ছে... (%d টা ছবি)" % len(files)})
            st = (r0.get("result") or {}).get("message_id")
        except Exception:
            st = None
        ok, bad, last_err = 0, 0, ""
        for f in files:
            try:
                good, err = _tg_gallery_send(f, f.get("names") or [], d.get("dest") or "drive")
            except Exception as e:
                good, err = False, type(e).__name__
            if good:
                ok += 1
            else:
                bad += 1
                last_err = err
        _tg_del_msg(st)
        if bad == 0:
            _tg_reply("\u2705 %d টা ছবি Gallery-te upload hoyeche" % ok)
        else:
            _tg_reply("%d টা upload hoyeche, \u274c %d টা hoyni: %s" % (ok, bad, html_lib.escape(last_err)))
    except Exception as e:
        print("[TG-UPLOAD] finish error: " + type(e).__name__)
        _tg_reply("\u274c Upload shesh kora gelo na. Abar /upload din.")

def _tg_upload_name(names):
    try:
        d = _upl_get()
        if not d or d.get("step") != "names":
            return
        files = d.get("files") or []
        i = int(d.get("i") or 0)
        if i >= len(files):
            return
        r = prefs_collection.update_one({"_id": UPL_ID, "step": "names", "i": i},
                                        {"$set": {"files.%d.names" % i: names, "i": i + 1, "at": time.time()}})
        if r.matched_count == 0:
            return
        _tg_del_msg(d.get("mid"))
        if i + 1 < len(files):
            _upl_ask(i + 1)
        else:
            _tg_upload_finish()
    except Exception as e:
        print("[TG-UPLOAD] name error: " + type(e).__name__)

def _tg_upload_text(text):
    try:
        d = _upl_get()
        if d and d.get("step") == "names":
            names = _tg_gallery_names(text)
            threading.Thread(target=_tg_upload_name, args=(names,), daemon=True).start()
            return True
    except Exception as e:
        print("[TG-UPLOAD] text error: " + type(e).__name__)
    return False

def _tg_upload_cb(action):
    try:
        if prefs_collection is None:
            return
        d = _upl_get()
        if action == "cancel":
            prefs_collection.delete_one({"_id": UPL_ID})
            if d:
                _tg_del_msg(d.get("mid"))
            _tg_reply("\u274c Upload cancelled.")
            return
        if not d:
            _tg_reply("Session shesh. Abar /upload din.")
            return
        step = d.get("step")
        files = d.get("files") or []
        if action == "done" and step == "photos":
            if not files:
                _tg_reply("আগে ছবি পাঠান।")
                return
            if not os.environ.get("IMGBB_API_KEY", "").strip():
                nxt = {"step": "names", "i": 0, "dest": "drive", "at": time.time()}
            else:
                nxt = {"step": "dest", "at": time.time()}
            r = prefs_collection.update_one({"_id": UPL_ID, "step": "photos"}, {"$set": nxt})
            if r.matched_count == 0:
                return
            _tg_del_msg(d.get("mid"))
            if nxt["step"] == "names":
                _upl_ask(0)
            else:
                kb = {"inline_keyboard": [[{"text": "\u2601\ufe0f Google Drive", "callback_data": "u:dd"},
                                           {"text": "\U0001f5bc ImgBB", "callback_data": "u:di"}],
                                          [{"text": "\u274c Cancel", "callback_data": "u:cancel"}]]}
                res = _tg_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": "ছবিগুলো কোথায় আপলোড হবে?", "reply_markup": kb})
                prefs_collection.update_one({"_id": UPL_ID}, {"$set": {"mid": (res.get("result") or {}).get("message_id")}})
        elif action in ("dd", "di") and step == "dest":
            dest = "imgbb" if action == "di" else "drive"
            r = prefs_collection.update_one({"_id": UPL_ID, "step": "dest"},
                                            {"$set": {"step": "names", "i": 0, "dest": dest, "at": time.time()}})
            if r.matched_count == 0:
                return
            _tg_del_msg(d.get("mid"))
            _upl_ask(0)
        elif action == "skip" and step == "names":
            _tg_upload_name([])
    except Exception as e:
        print("[TG-UPLOAD] cb error: " + type(e).__name__)

# tg_web_v1: /web -> ৩টা সাইটের বাটন, চাপলে টেলিগ্রামের ভেতরেই (Mini App) খোলে।
def _tg_handle_web_menu():
    try:
        sites = [
            ("\U0001f4e7 Gmail OTP Dashboard", ORIGIN.rstrip("/") + "/"),
            ("\U0001f5bc Gallery (tonirshaik.online)", "https://tonirshaik.online/"),
            ("\U0001f310 Tonir Shaik Web", "https://tonirshaik.github.io/tonirshaik_web/"),
        ]
        rows = [[{"text": t[:40], "web_app": {"url": u}}] for t, u in sites]
        _tg_reply("কোন সাইট খুলবেন?", {"inline_keyboard": rows})
    except Exception as e:
        print("[TG-WEB] error: " + type(e).__name__)

# tg_userdel_v1: আপনার পাঠানো মেসেজ (ছবি/লেখা/কমান্ড) কিছুক্ষণ পর বট নিজে মুছে দেয়।
TG_USER_MSG_DELETE = False  # True করলে আপনার মেসেজ ৩০ সেকেন্ড পর মুছবে

def _tg_user_del(mid):
    try:
        _tg_call("deleteMessage", {"chat_id": TELEGRAM_CHAT_ID, "message_id": mid})
    except Exception as e:
        print("[TG-USERDEL] failed: " + type(e).__name__)

# tg_help_v1: /start ও /help -> বটের কাজের বর্ণনা।
def _tg_handle_help():
    try:
        text = ("\U0001f916 <b>OTP Inbox Bot</b>\n"
                "My personal assistant. What it can do:\n\n"
                "\U0001f4e7 /code \u2014 Gmail OTP codes\n"
                "\U0001f510 /2fa \u2014 2FA (Authenticator) codes\n"
                "\U0001f4b3 /card \u2014 Card details\n"
                "\U0001f4c4 /doc \u2014 Documents (CV, Passport, etc.)\n"
                "\U0001f4e4 /upload \u2014 Upload photos to the gallery\n"
                "\U0001f4e6 /repo \u2014 GitHub repo ZIP\n"
                "\U0001f9e9 /extension \u2014 Extension ZIP\n"
                "\U0001f4f1 /apk \u2014 Voice Sender APK\n"
                "\U0001f4dd /note \u2014 Save and find notes\n"
                "\u23f0 /remind \u2014 Set reminders\n"
                "\u2705 /todo \u2014 To-do list\n"
                "\U0001f4d2 /hisab \u2014 Baki khata (pabo / debo)\n"
                "\U0001f326 /weather \u2014 Weather (Faridpur)\n"
                "\U0001f4ca /stats \u2014 Codes and logins count\n"
                "\U0001f3b5 /song \u2014 Find songs on YouTube\n"
                "\U0001f48a /medicine \u2014 Medicine info and price\n"
                "\U0001f9fe /bill \u2014 Medicine bill total (text or photo)\n"
                "\U0001f4ac /ask \u2014 Ask anything (Bangla answer)\n"
                "\U0001f5e8 /chat \u2014 Chat mode on/off\n"
                "\U0001f4f7 /scan \u2014 Ask about a photo\n"
                "\U0001f310 /web \u2014 Open my websites inside Telegram\n"
                "\U0001f5a5 /devices \u2014 Logged-in devices, sign out\n"
                "\U0001f512 /lock \u2014 Emergency sign-out of all devices\n"
                "\U0001f4f2 /app \u2014 Dashboard inside Telegram\n\n"
                "\U0001f4ac You can also type normally, e.g. <i>facebook code</i> or <i>github 2fa</i>.\n\n"
                "\U0001f6e1 Cards, codes, documents and files sent by the bot auto-delete after 30 seconds. "
                "Your own messages stay, except private ones (/addcard, /note, /hisab, /todo), which are deleted right away.\n"
                "This bot works only for Tonir Shaik.")
        _tg_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML",
                                 "disable_web_page_preview": True})
    except Exception as e:
        print("[TG-HELP] error: " + type(e).__name__)

# tg_note_v1: /note -> নোট সেভ / তালিকা / খোঁজা / মোছা। নোট এনক্রিপ্টেড ডাটাবেসে।
NOTE_MAX = 200
NOTE_CHARS = 2000

def _note_dec(d):
    try:
        p = json.loads(_totp_fernet.decrypt(d["enc"].encode()).decode())
        if p.get("i") != str(d["_id"])[5:]:
            return None
        return str(p.get("t", ""))
    except Exception:
        return None

def _tg_note_list(query):
    docs = list(prefs_collection.find({"_id": {"$regex": "^note:"}}).sort("at", -1).limit(NOTE_MAX))
    items = []
    for d in docs:
        t = _note_dec(d)
        if t is None:
            continue
        if query and query.lower() not in t.lower():
            continue
        items.append((str(d["_id"])[5:], t))
    if not items:
        if query:
            _tg_reply("No note found for: " + html_lib.escape(query))
        else:
            _tg_reply("No notes yet. Save one with:\n<code>/note your text here</code>")
        return
    rows = []
    for nid, t in items[:30]:
        first = (t.strip().splitlines() or [""])[0]
        rows.append([{"text": ("\U0001f4dd " + first)[:40], "callback_data": "n:" + nid},  # note_del_btn_v1
                     {"text": "\U0001f5d1", "callback_data": "nd:" + nid}])
    head = "Your notes (%d)" % len(items) if not query else "Found %d note(s)" % len(items)
    _tg_reply(head, {"inline_keyboard": rows})

def _tg_handle_note(arg, mid):
    try:
        if _totp_fernet is None or prefs_collection is None:
            _tg_reply("Notes are not set up on the server.")
            return
        arg = str(arg or "").strip()
        if not arg:
            _tg_note_list("")
            return
        if arg.lower().startswith("find "):
            _tg_note_list(arg[5:].strip())
            return
        if mid:
            try:
                _tg_call("deleteMessage", {"chat_id": TELEGRAM_CHAT_ID, "message_id": mid})
            except Exception:
                pass
        if len(arg) > NOTE_CHARS:
            _tg_reply("Note is too long (max %d characters)." % NOTE_CHARS)
            return
        if prefs_collection.count_documents({"_id": {"$regex": "^note:"}}) >= NOTE_MAX:
            _tg_reply("Too many notes (max %d). Delete some first." % NOTE_MAX)
            return
        nid = uuid.uuid4().hex
        blob = _totp_fernet.encrypt(json.dumps({"i": nid, "t": arg}).encode()).decode()
        prefs_collection.update_one({"_id": "note:" + nid}, {"$set": {"enc": blob, "at": time.time()}}, upsert=True)
        _tg_reply("\u2705 Note saved.\n(your message was deleted)")
    except Exception as e:
        print("[TG-NOTE] error: " + type(e).__name__)

def _note_total(t):
    """note_total_v1: নোটে টাকার অংক (বাংলা/ইংরেজি) থাকলে যোগফল। ২টার কম অংক হলে None।"""
    s = str(t).translate(_BN)
    s = re.sub(r"\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}", " ", s)
    nums = []
    for m in re.finditer(r"(?<![A-Za-z\d.,])(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?(?!\d)", s):
        whole = m.group(1).replace(",", "")
        if len(whole) > 8 or (len(whole) > 1 and whole.startswith("0")):
            continue
        nums.append(float(whole + (m.group(2) or "")))
    if len(nums) < 2:
        return None
    total = sum(nums)
    shown = "{:,}".format(int(total)) if total == int(total) else "{:,.2f}".format(total)
    return shown, len(nums)

def _tg_note_show(nid):
    try:
        if _totp_fernet is None or prefs_collection is None or not re.fullmatch(r"[0-9a-f]{32}", str(nid or "")):
            return
        d = prefs_collection.find_one({"_id": "note:" + nid})
        t = _note_dec(d) if d else None
        if t is None:
            _tg_reply("Note not found.")
            return
        _sum = _note_total(t)
        _extra = ("\n\n\U0001f4b0 <b>মোট: %s টাকা</b> (%d টি অংক)" % _sum) if _sum else ""
        _tg_reply("\U0001f4dd <b>Note</b>\n" + html_lib.escape(t) + _extra,
                  {"inline_keyboard": [[{"text": "\U0001f5d1 Delete", "callback_data": "nd:" + nid}]]})
    except Exception as e:
        print("[TG-NOTE] show error: " + type(e).__name__)

def _tg_note_del_ask(nid):
    if not re.fullmatch(r"[0-9a-f]{32}", str(nid or "")):
        return
    _tg_reply("Delete this note?", {"inline_keyboard": [[
        {"text": "\u2705 Yes, delete", "callback_data": "ny:" + nid},
        {"text": "\u274c No", "callback_data": "nn:0"}]]})

def _tg_note_del(nid):
    try:
        if prefs_collection is None or not re.fullmatch(r"[0-9a-f]{32}", str(nid or "")):
            return
        r = prefs_collection.delete_one({"_id": "note:" + nid})
        _tg_reply("\U0001f5d1 Note deleted." if r.deleted_count else "Note already deleted.")
    except Exception as e:
        print("[TG-NOTE] delete error: " + type(e).__name__)

# tg_remind_v1: /remind -> সময় বলে দিলে বট ঠিক সময়ে মনে করিয়ে দেয়। লেখা এনক্রিপ্টেড, সময় ঢাকার (Asia/Dhaka)।
REM_MAX = 100
_REM_TZ = ZoneInfo("Asia/Dhaka")
_REM_DAYWORDS = {"tomorrow": 1, "tmrw": 1, "tmr": 1, "today": 0, "কালকে": 1, "কাল": 1, "আগামীকাল": 1, "আগামিকাল": 1,
                 "পরশুদিন": 2, "পরশু": 2, "আজকে": 0, "আজ": 0}
_REM_PERIOD = {"সকাল": "am", "ভোর": "am", "morning": "am", "দুপুর": "noon", "noon": "noon",
               "বিকাল": "pm", "বিকেল": "pm", "afternoon": "pm", "সন্ধ্যা": "pm", "সন্ধা": "pm", "evening": "pm",
               "রাত": "night", "night": "night"}
_REM_REL = re.compile(r"(?i)(?:^|\s)(?:in\s+)?(\d+(?:\.\d+)?)\s*(minutes|minute|mins|min|m|hours|hour|hrs|hr|h|days|day|d|মিনিট|ঘণ্টা|ঘন্টা|দিন)(?:\s*(?:পরে|পর|later))?(?=\s|$)")
_REM_DAY = re.compile(r"(?i)(?:^|\s)(tomorrow|tmrw|tmr|today|কালকে|কাল|আগামীকাল|আগামিকাল|পরশুদিন|পরশু|আজকে|আজ)(?=\s|$)")
_REM_DATE = re.compile(r"(?:^|\s)(\d{1,2})[/-](\d{1,2})(?=\s|$)")
_REM_PER = re.compile(r"(?i)(?:^|\s)(সকাল|ভোর|দুপুর|বিকাল|বিকেল|সন্ধ্যা|সন্ধা|রাত|morning|noon|afternoon|evening|night)\S{0,3}(?=\s|$)")
_REM_TIME = re.compile(r"(?i)(?:^|\s)(\d{1,2})(?::(\d{2}))?\s*(am|pm)?(?:\s*(টা\S{0,2}|ঘটিকা\S{0,2}))?(?=\s|$)")

def _rem_cut(s, m):
    return s[:m.start()] + " " + s[m.end():]

def _rem_hour(h, period, ap):
    if ap == "pm":
        return h + 12 if h < 12 else h
    if ap == "am":
        return 0 if h == 12 else h
    if period == "am":
        return 0 if h == 12 else h
    if period == "noon":
        return h + 12 if 1 <= h <= 5 else h
    if period == "pm":
        return h + 12 if h < 12 else h
    if period == "night":
        if h == 12:
            return 0
        return h + 12 if 5 <= h < 12 else h
    return h

def _rem_clean(s):
    return re.sub(r"\s+", " ", s).strip(" ,.-:;")[:500]

def _rem_parse(raw):
    """(status, due_epoch, text, default_time). status: ok | past | far | none"""
    from datetime import timedelta, time as dtime
    t = re.sub(r"\s+", " ", str(raw or "").translate(_BN)).strip()
    now = datetime.now(_REM_TZ)
    limit = now.timestamp() + 366 * 86400
    m = _REM_REL.search(t)
    if m:
        n = float(m.group(1))
        u = m.group(2).lower()
        if u.startswith("d") or u == "দিন":
            mult = 86400
        elif u.startswith("h") or u in ("ঘণ্টা", "ঘন্টা"):
            mult = 3600
        else:
            mult = 60
        secs = int(n * mult)
        if secs < 60:
            return "none", 0, "", False
        due = now.timestamp() + secs
        if due > limit:
            return "far", 0, "", False
        return "ok", due, _rem_clean(_rem_cut(t, m)), False
    rest = t
    day_off, dm = None, None
    m = _REM_DAY.search(rest)
    if m:
        day_off = _REM_DAYWORDS.get(m.group(1).lower(), 0)
        rest = _rem_cut(rest, m)
    else:
        m = _REM_DATE.search(rest)
        if m and 1 <= int(m.group(1)) <= 31 and 1 <= int(m.group(2)) <= 12:
            dm = (int(m.group(1)), int(m.group(2)))
            rest = _rem_cut(rest, m)
    period = None
    m = _REM_PER.search(rest)
    if m:
        period = _REM_PERIOD.get(m.group(1).lower())
        rest = _rem_cut(rest, m)
    hh = mm = None
    for m in _REM_TIME.finditer(rest):
        marker = m.group(2) or m.group(3) or m.group(4) or period
        if not marker:
            continue
        h = int(m.group(1))
        mi = int(m.group(2) or 0)
        ap = (m.group(3) or "").lower() or None
        if mi > 59 or h > 23 or (ap and not 1 <= h <= 12):
            continue
        hh, mm = _rem_hour(h, period, ap), mi
        rest = _rem_cut(rest, m)
        break
    if hh is None and day_off is None and dm is None:
        return "none", 0, "", False
    default_time = hh is None
    if default_time:
        hh, mm = 9, 0
    try:
        if dm:
            cand = datetime(now.year, dm[1], dm[0], hh, mm, tzinfo=_REM_TZ)
            if cand <= now:
                cand = datetime(now.year + 1, dm[1], dm[0], hh, mm, tzinfo=_REM_TZ)
        else:
            cand = datetime.combine(now.date() + timedelta(days=day_off or 0), dtime(hh, mm), tzinfo=_REM_TZ)
            if cand <= now and day_off is None:
                cand = cand + timedelta(days=1)
    except ValueError:
        return "none", 0, "", False
    if cand <= now:
        return "past", 0, "", False
    if cand.timestamp() > limit:
        return "far", 0, "", False
    return "ok", cand.timestamp(), _rem_clean(rest), default_time

def _rem_fmt(ts):
    return datetime.fromtimestamp(ts, _REM_TZ).strftime("%a %d %b, %I:%M %p")

def _rem_dec(d):
    try:
        p = json.loads(_totp_fernet.decrypt(d["enc"].encode()).decode())
        if p.get("i") != str(d["_id"])[4:]:
            return None
        return str(p.get("t", ""))
    except Exception:
        return None

_REM_HELP = ("Tell me when and what. Examples:\n"
             "<code>/remind 30m call mom</code>\n"
             "<code>/remind 2h send the report</code>\n"
             "<code>/remind 9pm take medicine</code>\n"
             "<code>/remind tomorrow 9am pay the bill</code>\n"
             "<code>/remind কাল সকাল ৯টায় বিল দিতে হবে</code>\n"
             "<code>/remind 25/12 10am birthday</code>\n\n"
             "<code>/remind</code> alone shows your reminders.")

def _tg_remind_list():
    docs = list(prefs_collection.find({"_id": {"$regex": "^rem:"}}).sort("due", 1).limit(REM_MAX))
    rows = []
    for d in docs:
        t = _rem_dec(d)
        if t is None:
            continue
        rows.append([{"text": ("\U0001f5d1 " + _rem_fmt(d["due"]) + " \u00b7 " + t)[:60], "callback_data": "rd:" + str(d["_id"])[4:]}])
    if not rows:
        _tg_reply("No reminders yet.\n\n" + _REM_HELP)
        return
    _tg_reply("Your reminders (%d). Tap one to delete it." % len(rows), {"inline_keyboard": rows[:30]})

def _tg_handle_remind(arg, mid):
    try:
        if _totp_fernet is None or prefs_collection is None:
            _tg_reply("Reminders are not set up on the server.")
            return
        arg = str(arg or "").strip()
        if not arg:
            _tg_remind_list()
            return
        status, due, text, default_time = _rem_parse(arg)
        if status == "none":
            _tg_reply("I couldn't find a time in that.\n\n" + _REM_HELP)
            return
        if status == "past":
            _tg_reply("That time has already passed. Pick a later time.")
            return
        if status == "far":
            _tg_reply("Too far away (max 1 year).")
            return
        if prefs_collection.count_documents({"_id": {"$regex": "^rem:"}}) >= REM_MAX:
            _tg_reply("Too many reminders (max %d). Delete some first." % REM_MAX)
            return
        text = text or "Reminder"
        rid = uuid.uuid4().hex
        blob = _totp_fernet.encrypt(json.dumps({"i": rid, "t": text}).encode()).decode()
        prefs_collection.update_one({"_id": "rem:" + rid}, {"$set": {"due": due, "enc": blob, "tries": 0, "at": time.time()}}, upsert=True)
        extra = "\n(no time given, so 9:00 AM)" if default_time else ""
        _tg_reply("\u23f0 Reminder set\n<b>%s</b>\n%s%s" % (html_lib.escape(_rem_fmt(due)), html_lib.escape(text), extra))
    except Exception as e:
        print("[TG-REMIND] error: " + type(e).__name__)
        _tg_reply("Could not set the reminder. Try again.")

def _rem_delete(rid):
    try:
        if prefs_collection is None or not re.fullmatch(r"[0-9a-f]{32}", str(rid or "")):
            return
        r = prefs_collection.delete_one({"_id": "rem:" + rid})
        _tg_reply("\U0001f5d1 Reminder deleted." if r.deleted_count else "Reminder already deleted.")
    except Exception as e:
        print("[TG-REMIND] delete error: " + type(e).__name__)

def _rem_fire(d, now):
    text = _rem_dec(d) or "(could not read this reminder)"
    late = int(now - float(d.get("due") or now))
    msg = "\u23f0 <b>Reminder</b>\n" + html_lib.escape(text)
    if late > 120:
        msg += "\n(sent %d min late)" % (late // 60)
    try:
        _tg_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": msg, "parse_mode": "HTML", "disable_web_page_preview": True})
    except Exception as e:
        print("[REMIND] send failed: " + type(e).__name__)
        tries = int(d.get("tries") or 0)
        if tries < 5:
            prefs_collection.update_one({"_id": d["_id"]}, {"$set": {"due": time.time() + 60, "enc": d["enc"], "tries": tries + 1}}, upsert=True)

def _rem_loop():
    time.sleep(30)
    while True:
        try:
            now = time.time()
            while True:
                d = prefs_collection.find_one_and_delete({"_id": {"$regex": "^rem:"}, "due": {"$lte": now}}, sort=[("due", 1)])
                if not d:
                    break
                _rem_fire(d, now)
        except Exception as e:
            print("[REMIND] loop error: " + type(e).__name__)
        time.sleep(20)

def _start_reminders():
    if prefs_collection is None or _totp_fernet is None or not telegram_ready():
        print("[REMIND] বন্ধ (database / TOTP_ENC_KEY / Telegram ঠিক নেই)")
        return
    threading.Thread(target=_rem_loop, daemon=True).start()
    print("[REMIND] চালু")

# tg_hisab_v1: /hisab -> বাকির খাতা। পাবো / দেবো / পেলাম / দিলাম। তথ্য এনক্রিপ্টেড ডাটাবেসে।
HS_MAX = 500
_HS_DIRS = (("পেলাম", -1), ("দিলাম", 1), ("পাবো", 1), ("পাব", 1), ("পাওনা", 1),
            ("দিতে হবে", -1), ("দেবো", -1), ("দিবো", -1), ("দিব", -1), ("দেব", -1), ("দেনা", -1),
            ("pelam", -1), ("dilam", 1), ("pabo", 1), ("debo", -1))
_HS_HELP = ("উদাহরণ:\n"
            "<code>/hisab রহিম 2000 পাবো</code> (আমি পাবো)\n"
            "<code>/hisab করিম 500 দেবো</code> (আমি দেবো)\n"
            "<code>/hisab রহিম 1000 পেলাম</code> (সে দিয়েছে)\n"
            "<code>/hisab করিম 500 দিলাম</code> (আমি দিয়েছি)\n\n"
            "<code>/hisab</code> একা লিখলে পুরো খাতা দেখাবে।")

def _hs_parse(arg):
    s = str(arg or "").translate(_BN)
    low = s.lower()
    sign = None
    for w, sg in _HS_DIRS:
        i = low.find(w)
        if i >= 0:
            sign = sg
            s = s[:i] + " " + s[i + len(w):]
            break
    if sign is None:
        return None
    m = re.search(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?(?!\d)", s)
    if not m:
        return None
    amount = float(m.group(1).replace(",", "") + (m.group(2) or ""))
    if amount <= 0 or amount > 1e9:
        return None
    name = s[:m.start()] + " " + s[m.end():]
    name = re.sub(r"(?i)টাকা|taka|\btk\b", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" ,.-:;")[:40]
    if not name:
        return None
    return name, amount * sign

def _hs_fmt(x):
    x = abs(x)
    return "{:,}".format(int(x)) if x == int(x) else "{:,.2f}".format(x)

def _hs_key(name):
    return hashlib.sha1(name.lower().encode("utf-8")).hexdigest()[:10]

def _hs_all():
    docs = list(prefs_collection.find({"_id": {"$regex": "^hs:"}}).sort("at", 1).limit(HS_MAX))
    out = []
    for d in docs:
        try:
            p = json.loads(_totp_fernet.decrypt(d["enc"].encode()).decode())
            if p.get("i") != str(d["_id"])[3:]:
                continue
            out.append((d["_id"], str(p["n"]), float(p["a"])))
        except Exception:
            continue
    return out

def _hs_summary(note=""):
    people = {}
    for _i, n, a in _hs_all():
        e = people.setdefault(n.lower(), [n, 0.0])
        e[1] = round(e[1] + a, 2)
    items = [v for v in people.values() if v[1] != 0]
    items.sort(key=lambda v: -abs(v[1]))
    if not items:
        _tg_reply(note + "\U0001f4d2 খাতা খালি।\n\n" + _HS_HELP)
        return
    pab = sum(v[1] for v in items if v[1] > 0)
    deb = -sum(v[1] for v in items if v[1] < 0)
    net = round(pab - deb, 2)
    lines, rows = [], []
    for n, v in items[:30]:
        lines.append("\U0001f464 <b>%s</b> \u2014 %s %s" % (html_lib.escape(n), "পাবো" if v > 0 else "দেবো", _hs_fmt(v)))
        rows.append([{"text": ("\u2705 " + n + " \u2014 মিটে গেছে")[:40], "callback_data": "hd:" + _hs_key(n)}])
    tail = ("\n\n\U0001f4b0 মোট পাবো: <b>%s</b>\n\U0001f4b8 মোট দেবো: <b>%s</b>\n\U0001f4ca নিট %s: <b>%s</b>"
            % (_hs_fmt(pab), _hs_fmt(deb), "পাবো" if net >= 0 else "দেবো", _hs_fmt(net)))
    _tg_reply(note + "\U0001f4d2 <b>বাকির খাতা</b>\n\n" + "\n".join(lines) + tail, {"inline_keyboard": rows})

def _tg_handle_hisab(arg, mid):
    try:
        if _totp_fernet is None or prefs_collection is None:
            _tg_reply("Hisab is not set up on the server.")
            return
        arg = str(arg or "").strip()
        if not arg:
            _hs_summary()
            return
        if mid:
            try:
                _tg_call("deleteMessage", {"chat_id": TELEGRAM_CHAT_ID, "message_id": mid})
            except Exception:
                pass
        r = _hs_parse(arg)
        if not r:
            _tg_reply("বুঝতে পারিনি। নাম, অংক আর পাবো/দেবো লিখুন।\n\n" + _HS_HELP)
            return
        if prefs_collection.count_documents({"_id": {"$regex": "^hs:"}}) >= HS_MAX:
            _tg_reply("খাতা ভরে গেছে (max %d)। কিছু মিটিয়ে ফেলুন।" % HS_MAX)
            return
        name, amt = r
        hid = uuid.uuid4().hex
        blob = _totp_fernet.encrypt(json.dumps({"i": hid, "n": name, "a": amt}).encode()).decode()
        prefs_collection.update_one({"_id": "hs:" + hid}, {"$set": {"enc": blob, "at": time.time()}}, upsert=True)
        _hs_summary("\u2705 সেভ: <b>%s</b> \u2014 %s %s\n(আপনার মেসেজ মুছে গেছে)\n\n" % (
            html_lib.escape(name), "পাবো" if amt > 0 else "দেবো", _hs_fmt(amt)))
    except Exception as e:
        print("[TG-HISAB] error: " + type(e).__name__)
        _tg_reply("Could not save. Try again.")

def _hs_ids_for(k):
    ids, name = [], ""
    for _id, n, _a in _hs_all():
        if _hs_key(n) == k:
            ids.append(_id)
            name = n
    return ids, name

def _hs_del_ask(k):
    if not re.fullmatch(r"[0-9a-f]{10}", str(k or "")):
        return
    ids, name = _hs_ids_for(k)
    if not ids:
        _tg_reply("খাতায় পাওয়া যায়নি।")
        return
    _tg_reply("<b>%s</b>-এর সব হিসাব (%d টি) মুছে ফেলবেন?" % (html_lib.escape(name), len(ids)),
              {"inline_keyboard": [[{"text": "\u2705 হ্যাঁ, মুছুন", "callback_data": "hy:" + k},
                                    {"text": "\u274c না", "callback_data": "nn:0"}]]})

def _hs_del_do(k):
    try:
        if prefs_collection is None or not re.fullmatch(r"[0-9a-f]{10}", str(k or "")):
            return
        ids, name = _hs_ids_for(k)
        if not ids:
            _tg_reply("আগেই মোছা হয়েছে।")
            return
        prefs_collection.delete_many({"_id": {"$in": ids}})
        _hs_summary("\U0001f5d1 <b>%s</b> মিটে গেছে।\n\n" % html_lib.escape(name))
    except Exception as e:
        print("[TG-HISAB] delete error: " + type(e).__name__)

# tg_todo_v1: /todo -> কাজের তালিকা। বোতাম চাপলে শেষ/বাকি বদলায়। লেখা এনক্রিপ্টেড ডাটাবেসে।
TODO_MAX = 100
TODO_CHARS = 200

def _td_all():
    docs = list(prefs_collection.find({"_id": {"$regex": "^todo:"}}).sort("at", 1).limit(TODO_MAX))
    out = []
    for d in docs:
        try:
            p = json.loads(_totp_fernet.decrypt(d["enc"].encode()).decode())
            if p.get("i") != str(d["_id"])[5:]:
                continue
            out.append((str(d["_id"])[5:], str(p["t"]), bool(p.get("d"))))
        except Exception:
            continue
    return out

def _td_show(note=""):
    items = _td_all()
    if not items:
        _tg_reply(note + "\u2705 কাজের তালিকা খালি।\n\nনতুন কাজ: <code>/todo কাজের নাম</code>")
        return
    rows = []
    for tid, t, dn in items[:40]:
        rows.append([{"text": (("\u2705 " if dn else "\u2b1c ") + t)[:40], "callback_data": "zt:" + tid}])
    done = sum(1 for _i, _t, d in items if d)
    left = len(items) - done
    if done:
        rows.append([{"text": "\U0001f9f9 শেষ হওয়াগুলো মুছুন (%d)" % done, "callback_data": "zc:0"}])
    _tg_reply(note + "\u2705 <b>কাজের তালিকা</b>\nবাকি: %d \u00b7 শেষ: %d\nবোতাম চাপলে শেষ/বাকি বদলাবে।" % (left, done),
              {"inline_keyboard": rows})

def _tg_handle_todo(arg, mid):
    try:
        if _totp_fernet is None or prefs_collection is None:
            _tg_reply("Todo is not set up on the server.")
            return
        arg = re.sub(r"\s+", " ", str(arg or "")).strip()
        if not arg:
            _td_show()
            return
        if mid:
            try:
                _tg_call("deleteMessage", {"chat_id": TELEGRAM_CHAT_ID, "message_id": mid})
            except Exception:
                pass
        if len(arg) > TODO_CHARS:
            _tg_reply("কাজের লেখা বড় (max %d অক্ষর)।" % TODO_CHARS)
            return
        if prefs_collection.count_documents({"_id": {"$regex": "^todo:"}}) >= TODO_MAX:
            _tg_reply("তালিকা ভরে গেছে (max %d)। শেষ হওয়াগুলো মুছুন।" % TODO_MAX)
            return
        tid = uuid.uuid4().hex
        blob = _totp_fernet.encrypt(json.dumps({"i": tid, "t": arg, "d": False}).encode()).decode()
        prefs_collection.update_one({"_id": "todo:" + tid}, {"$set": {"enc": blob, "at": time.time()}}, upsert=True)
        _td_show("\u2795 যোগ হয়েছে\n(আপনার মেসেজ মুছে গেছে)\n\n")
    except Exception as e:
        print("[TG-TODO] error: " + type(e).__name__)
        _tg_reply("Could not save. Try again.")

def _td_toggle(tid):
    try:
        if _totp_fernet is None or prefs_collection is None or not re.fullmatch(r"[0-9a-f]{32}", str(tid or "")):
            return
        d = prefs_collection.find_one({"_id": "todo:" + tid})
        if not d:
            _tg_reply("কাজটা পাওয়া যায়নি।")
            return
        p = json.loads(_totp_fernet.decrypt(d["enc"].encode()).decode())
        if p.get("i") != tid:
            return
        p["d"] = not bool(p.get("d"))
        blob = _totp_fernet.encrypt(json.dumps(p).encode()).decode()
        prefs_collection.update_one({"_id": "todo:" + tid}, {"$set": {"enc": blob}})
        _td_show()
    except Exception as e:
        print("[TG-TODO] toggle error: " + type(e).__name__)

def _td_clear():
    try:
        if _totp_fernet is None or prefs_collection is None:
            return
        ids = ["todo:" + i for i, _t, dn in _td_all() if dn]
        if ids:
            prefs_collection.delete_many({"_id": {"$in": ids}})
        _td_show("\U0001f9f9 %d টি শেষ হওয়া কাজ মোছা হয়েছে।\n\n" % len(ids))
    except Exception as e:
        print("[TG-TODO] clear error: " + type(e).__name__)

# tg_weather_v1: /weather -> ফরিদপুর, মাচ্চর ইউনিয়ন, পারানপুরের আবহাওয়া (Open-Meteo, ফ্রি, কোনো চাবি লাগে না)।
# Render Environment-এ WEATHER_LAT ও WEATHER_LON দিলে সেটাই চলবে, না দিলে নিচের বাড়ির পিন।
WEATHER_PLACE = "পরানপুর, মাচ্চর ইউনিয়ন, ফরিদপুর"

def _wx_coord(name, default):
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return float(default)

def _wx_desc(c):
    c = int(c or 0)
    if c == 0:
        return "\u2600\ufe0f আকাশ পরিষ্কার"
    if c in (1, 2):
        return "\u26c5 আংশিক মেঘলা"
    if c == 3:
        return "\u2601\ufe0f মেঘলা"
    if c in (45, 48):
        return "\U0001f32b কুয়াশা"
    if 51 <= c <= 57:
        return "\U0001f326 গুঁড়ি গুঁড়ি বৃষ্টি"
    if 61 <= c <= 67 or 80 <= c <= 82:
        return "\U0001f327 বৃষ্টি"
    if c >= 95:
        return "\u26c8 বজ্রসহ বৃষ্টি"
    return "\U0001f324 স্বাভাবিক"

def _tg_handle_weather():
    try:
        import urllib.request
        lat = _wx_coord("WEATHER_LAT", "23.613102")
        lon = _wx_coord("WEATHER_LON", "89.747303")
        url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
               "&current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m"
               "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code"
               "&timezone=Asia%%2FDhaka&forecast_days=3" % (lat, lon))
        req = urllib.request.Request(url, headers={"User-Agent": "otp-dashboard"})
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.loads(r.read().decode("utf-8"))
        cur = d["current"]
        dl = d["daily"]
        lines = ["\U0001f326 <b>আবহাওয়া</b>", html_lib.escape(WEATHER_PLACE), "",
                 "এখন: <b>%s</b>" % _wx_desc(cur.get("weather_code")),
                 "\U0001f321 %s\u00b0C (অনুভূত %s\u00b0C)" % (round(cur["temperature_2m"]), round(cur["apparent_temperature"])),
                 "\U0001f4a7 আর্দ্রতা %s%% \u00b7 \U0001f4a8 বাতাস %s কিমি/ঘণ্টা" % (cur["relative_humidity_2m"], round(cur["wind_speed_10m"])),
                 ""]
        names = ["আজ", "আগামীকাল", "পরশু"]
        for i in range(min(3, len(dl["time"]))):
            lines.append("%s: %s\u00b0 / %s\u00b0C \u00b7 বৃষ্টির সম্ভাবনা %s%% \u00b7 %s" % (
                names[i], round(dl["temperature_2m_min"][i]), round(dl["temperature_2m_max"][i]),
                dl["precipitation_probability_max"][i] or 0, _wx_desc(dl["weather_code"][i])))
        _tg_reply("\n".join(lines))
    except Exception as e:
        print("[TG-WEATHER] error: " + type(e).__name__)
        _tg_reply("আবহাওয়া আনা গেল না। একটু পরে আবার চেষ্টা করুন।")

# tg_stats_v1: /stats -> আজ ও ৭ দিনে কয়টা কোড এলো, কোন সার্ভিস বেশি, কয়বার লগইন। শুধু সংখ্যা ও সার্ভিসের নাম রাখে, কোড রাখে না।
STAT_KEEP_DAYS = 8

def _stat_add(kind, svc=""):
    try:
        if prefs_collection is None:
            return
        prefs_collection.insert_one({"_id": "st:" + uuid.uuid4().hex, "k": str(kind)[:12],
                                     "s": str(svc or "")[:40], "at": time.time()})
    except Exception as e:
        print("[STATS] save failed: " + type(e).__name__)

def _tg_handle_stats():
    try:
        if prefs_collection is None:
            _tg_reply("Database not connected.")
            return
        now = time.time()
        try:
            prefs_collection.delete_many({"_id": {"$regex": "^st:"}, "at": {"$lt": now - STAT_KEEP_DAYS * 86400}})
        except Exception:
            pass
        today0 = datetime.now(ZoneInfo("Asia/Dhaka")).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        week0 = now - 7 * 86400
        docs = list(prefs_collection.find({"_id": {"$regex": "^st:"}, "at": {"$gte": week0}}, {"k": 1, "s": 1, "at": 1}))
        def cnt(kinds, since):
            return sum(1 for d in docs if d.get("k") in kinds and d.get("at", 0) >= since)
        svc_today, svc_week = {}, {}
        for d in docs:
            if d.get("k") != "code":
                continue
            n = str(d.get("s") or "?")
            svc_week[n] = svc_week.get(n, 0) + 1
            if d.get("at", 0) >= today0:
                svc_today[n] = svc_today.get(n, 0) + 1
        def top(dct):
            items = sorted(dct.items(), key=lambda x: -x[1])[:5]
            return ", ".join("%s %d" % (html_lib.escape(n), c) for n, c in items) or "\u2014"
        lines = ["\U0001f4ca <b>বটের হিসাব</b>", "",
                 "\U0001f4e7 কোড এসেছে: <b>%d</b> (৭ দিনে %d)" % (cnt(("code",), today0), cnt(("code",), week0)),
                 "\U0001f3c6 আজ বেশি: " + top(svc_today),
                 "\U0001f3c6 ৭ দিনে বেশি: " + top(svc_week), "",
                 "\u2705 লগইন সফল: <b>%d</b> (৭ দিনে %d)" % (cnt(("ok", "ok_pk"), today0), cnt(("ok", "ok_pk"), week0)),
                 "\u26a0 ভুল পাসওয়ার্ড: <b>%d</b> (৭ দিনে %d)" % (cnt(("fail",), today0), cnt(("fail",), week0)),
                 "\U0001f6a8 লগইন লক: <b>%d</b> (৭ দিনে %d)" % (cnt(("lock",), today0), cnt(("lock",), week0))]
        _tg_reply("\n".join(lines))
    except Exception as e:
        print("[TG-STATS] error: " + type(e).__name__)
        _tg_reply("হিসাব আনা গেল না। আবার চেষ্টা করুন।")

# tg_song_v1: /song -> YouTube-এ গান খুঁজে সেরা ৫টা বোতাম। বোতাম চাপলে লিংক আসে। চাবি: Render Environment-এ YOUTUBE_API_KEY।
YT_KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()

def _tg_handle_song(arg):
    try:
        import urllib.request
        import urllib.parse
        import urllib.error
        q = re.sub(r"\s+", " ", str(arg or "")).strip()[:100]
        if not YT_KEY:
            _tg_reply("YouTube চাবি বসানো হয়নি। Render Environment-এ YOUTUBE_API_KEY দিন।")
            return
        if not q:
            _tg_reply("গানের নাম লিখুন, যেমন:\n<code>/song ভালো লাগে না হৃদয় খান</code>")
            return
        url = "https://www.googleapis.com/youtube/v3/search?" + urllib.parse.urlencode(
            {"part": "snippet", "type": "video", "maxResults": 5, "q": q, "key": YT_KEY})
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "otp-dashboard"}), timeout=10) as r:
                d = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as he:
            print("[TG-SONG] http " + str(he.code))
            if he.code in (400, 403):
                _tg_reply("YouTube চাবি ঠিক নেই, বা আজকের সীমা শেষ। কাল আবার চেষ্টা করুন।")
            else:
                _tg_reply("YouTube থেকে আনা গেল না। আবার চেষ্টা করুন।")
            return
        rows, lines = [], []
        for n, it in enumerate(d.get("items", [])[:5], 1):
            vid = str((it.get("id") or {}).get("videoId") or "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                continue
            sn = it.get("snippet") or {}
            title = html_lib.unescape(str(sn.get("title") or ""))
            chan = html_lib.unescape(str(sn.get("channelTitle") or ""))
            lines.append("%d. <b>%s</b>\n    %s" % (n, html_lib.escape(title[:80]), html_lib.escape(chan[:40])))
            rows.append([{"text": "\u25b6 %d YouTube" % n, "url": "https://www.youtube.com/watch?v=" + vid}, {"text": "\U0001f4f2 %d Telegram-e" % n, "web_app": {"url": "https://www.youtube.com/embed/" + vid + "?playsinline=1"}}])
        if not rows:
            _tg_reply("কিছু পাওয়া গেল না: " + html_lib.escape(q))
            return
        _tg_reply("\U0001f3b5 <b>%s</b>\n\n%s" % (html_lib.escape(q), "\n".join(lines)), {"inline_keyboard": rows})
    except Exception as e:
        print("[TG-SONG] error: " + type(e).__name__)
        _tg_reply("গান খোঁজা গেল না। আবার চেষ্টা করুন।")

def _tg_song_send(vid):
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", str(vid or "")):
            return
        _tg_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": "\U0001f3b5 https://www.youtube.com/watch?v=" + vid})
    except Exception as e:
        print("[TG-SONG] send error: " + type(e).__name__)

# tg_medicine_v1: /medicine নাম -> MedEx (medex.com.bd) থেকে দাম, কাজ, খাওয়ার নিয়ম, পার্শ্বপ্রতিক্রিয়া
_MED_URLS = {}
_MED_HEADS = [("ind", r"Indications"), ("pharm", r"Pharmacology"), ("dose", r"Dosage & Administration"),
              ("inter", r"Interaction"), ("contra", r"Contraindications"), ("side", r"Side Effects"),
              ("preg", r"Pregnancy & Lactation"), ("prec", r"Precautions & Warnings"),
              ("spec", r"Use in Special Populations"), ("over", r"Overdose Effects"),
              ("cls", r"Therapeutic Class"), ("store", r"Storage Conditions"),
              ("chem", r"Chemical Structure"), ("faq", r"Common Questions.*"),
              ("inter", r"(?:\S{0,2}ষধের|ওষুধের)\s*মিথ\S*"),
              ("ind", r"নির্দেশনা"), ("pharm", r"ফার্মাকোলজি"), ("dose", r"মাত্রা ও সেবনবিধি"),
              ("inter", r"ঔষধের মিথষ্ক্রিয়া"), ("contra", r"প্রতিনির্দেশনা"), ("side", r"পার্শ্ব[ \-]?প্রতিক্রিয়া"),
              ("preg", r"গর্ভাবস্থায় ও স্তন্যদানকালে"), ("prec", r"সতর্কতা"), ("over", r"মাত্রাধিক্যতা"),
              ("cls", r"থেরাপিউটিক ক্লাস"), ("store", r"সংরক্ষণ"), ("chem", r"রাসায়নিক গঠন")]

def _med_send(text, markup=None):
    chunks, cur = [], ""
    for part in str(text).split("\n\n"):
        if cur and len(cur) + len(part) + 2 > 3900:
            chunks.append(cur)
            cur = part
        else:
            cur = (cur + "\n\n" + part) if cur else part
    chunks.append(cur)
    for i, ch in enumerate(chunks):
        p = {"chat_id": TELEGRAM_CHAT_ID, "text": ch, "parse_mode": "HTML", "disable_web_page_preview": True}
        if markup and i == len(chunks) - 1:
            p["reply_markup"] = markup
        _tg_call("sendMessage", p)

def _med_http(url):
    import urllib.request
    if (urlparse(url).hostname or "") != "medex.com.bd":
        raise ValueError("host")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (otp-dashboard)", "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.geturl(), r.read(1500000).decode("utf-8", "ignore")

def _med_bn(url):
    u = re.sub(r"[?#].*$", "", str(url or ""))
    m = re.match(r"(https://medex\.com\.bd/brands/\d+/[a-z0-9-]+)(?:/(?:en|bn))?$", u)
    return (m.group(1) + "/bn") if m else url

def _med_marks(text):
    marks = []
    for key, pat in _MED_HEADS:
        last = None
        for m in re.finditer(r"(?m)^[ \t]*(?:" + pat + r")[ \t]*$", text):
            last = m
        if last:
            marks.append((last.start(), last.end(), key))
    marks.sort()
    return marks

def _med_cut(s, limit):
    lines = [l.strip() for l in str(s or "").split("\n")]
    lines = [l for l in lines if l and "রেজিস্টার্ড" not in l and not l.startswith("**")]
    t = "\n".join(lines)
    return t if len(t) <= limit else t[:limit].rstrip() + "…"

def _med_format(url, html):
    text = _tidy_text(html_to_text(re.sub(r"(?i)<li\b[^>]*>", "\n\u2022 ", html)))
    marks = _med_marks(text)
    secs = {}
    for i, (s, e, key) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        secs[key] = text[e:end].strip()
    p0 = text.find("Unit Price")
    if p0 < 0:
        p0 = text.find("৳")
    p0 = max(p0, 0)
    nxt = [s for s, _e, _k in marks if s > p0]
    head = re.sub(r"\s+", " ", text[p0:(nxt[0] if nxt else p0 + 3000)])
    m = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", html)
    title = _clean_anchor(m.group(1)) if m else ""
    if not title:
        m = re.search(r"(?is)<title>(.*?)</title>", html)
        title = _clean_anchor(m.group(1)).split(" | ")[0] if m else "Medicine"
    m = re.search(r'(?is)<a\b[^>]*href="[^"]*/generics/\d+/[^"]*"[^>]*>(.*?)</a>', html)
    generic = _clean_anchor(m.group(1)) if m else ""
    m = re.search(r'(?is)<a\b[^>]*href="[^"]*/companies/\d+/[^"]*"[^>]*>(.*?)</a>', html)
    company = _clean_anchor(m.group(1)) if m else ""
    prices = re.findall(r"(Unit Price|Strip Price|\d+\s?(?:ml|gm|g|mg|L)\s(?:bottle|vial|tube|ampoule|drop|pack|sachet)[^:]{0,25}?)\s*:\s*৳\s*([\d,]+(?:\.\d+)?)(\s*\([^)]{0,40}\))?", head)
    if prices:
        price_txt = "\n".join("%s: ৳ %s%s" % (a.strip().replace("Unit Price", "প্রতি পিস দাম").replace("Strip Price", "স্ট্রিপের দাম"), b, c) for a, b, c in prices[:4])
    else:
        mm = re.search(r"৳\s*[\d,]+(?:\.\d+)?", head)
        price_txt = mm.group(0) if mm else "পাওয়া যায়নি"
    esc = html_lib.escape
    parts = ["\U0001f48a <b>%s</b>" % esc(title)]
    if generic or company:
        parts[0] += "\n" + esc(" · ".join(x for x in (generic, company) if x))
    parts.append("\U0001f4b0 <b>দাম</b>\n" + esc(price_txt))
    if secs.get("ind"):
        parts.append("\U0001f4cb <b>কী কাজ করে</b>\n" + esc(_med_cut(secs["ind"], 450)))
    if secs.get("dose"):
        parts.append("\U0001f552 <b>খাওয়ার নিয়ম</b>\n" + esc(_med_cut(secs["dose"], 1300)))
    if False:  # summary below replaces this
        parts.append("\u26a0 <b>পার্শ্বপ্রতিক্রিয়া</b>\n" + esc(_med_cut(secs["side"], 600)))
    _sm = []
    for _k, _lab, _lim in (("contra", "প্রতিনির্দেশনা", 200), ("side", "পার্শ্ব প্রতিক্রিয়া", 300),
                           ("preg", "গর্ভাবস্থায় ও স্তন্যদানকালে", 250), ("prec", "সতর্কতা", 300),
                           ("over", "মাত্রাধিক্য", 250)):
        if secs.get(_k):
            _sm.append("\u25aa <b>%s:</b> %s" % (_lab, esc(_med_cut(secs[_k], _lim).replace("\n", " "))))
    if _sm:
        parts.append("\u26a0 <b>পার্শ্ব প্রতিক্রিয়া ও সতর্কতা (সারাংশ)</b>\n" + "\n".join(_sm))
    parts.append(esc(url))
    parts.append("\u2757 ডাক্তারের পরামর্শ ছাড়া ওষুধ খাবেন না। তথ্য: MedEx, দাম বদলাতে পারে।")
    return "\n\n".join(parts)

def _med_search_links(html):
    order, data = [], {}
    for m in re.finditer(r'(?is)<a\b[^>]*?href\s*=\s*["\']([^"\']*?/brands/(\d+)/([a-z0-9-]+))[^"\']*["\'][^>]*>(.*?)</a>', html):
        bid, slug = m.group(2), m.group(3)
        label = _clean_anchor(m.group(4))[:60]
        if bid not in data:
            order.append(bid)
            data[bid] = ["https://medex.com.bd/brands/%s/%s" % (bid, slug), label]
        elif label and not data[bid][1]:
            data[bid][1] = label
    return [(b, data[b][0], data[b][1] or data[b][0].rsplit("/", 1)[-1]) for b in order]

def _tg_handle_medicine(arg):
    try:
        from urllib.parse import quote
        q = re.sub(r"[\x00-\x1f\x7f]", " ", str(arg or ""))
        q = re.sub(r"\s+", " ", q).strip()[:40]
        if not q:
            _tg_reply("ওষুধের নাম লিখুন, যেমন:\n<code>/medicine napa</code>")
            return
        final, html = _med_http("https://medex.com.bd/search?search=" + quote(q))
        if re.search(r"/brands/\d+/", final):
            f3, h3 = _med_http(_med_bn(final))
            _med_send(_med_format(f3, h3))
            return
        found = _med_search_links(html)
        if not found:
            _tg_reply("কিছু পাওয়া গেল না: " + html_lib.escape(q) + "\n(নামটা ইংরেজি অক্ষরে লিখে দেখুন)")
            return
        if len(_MED_URLS) > 300:
            _MED_URLS.clear()
        if len(found) == 1:
            f2, h2 = _med_http(_med_bn(found[0][1]))
            _med_send(_med_format(f2, h2))
            return
        rows = []
        for bid, url, label in found[:8]:
            _MED_URLS[bid] = url
            rows.append([{"text": ("\U0001f48a " + label)[:40], "callback_data": "md:" + bid}])
        _med_send("কোনটার তথ্য চান? (%s)" % html_lib.escape(q), {"inline_keyboard": rows})
    except Exception as e:
        print("[TG-MED] error: " + type(e).__name__)
        _tg_reply("ওষুধের তথ্য আনা গেল না। একটু পরে আবার চেষ্টা করুন।")

# tg_bill_v1: /bill napa, sinamin x2 ... -> প্রতিটির এক পাতার দাম MedEx থেকে নিয়ে মোট হিসাব
def _med_price_of(html):
    text = _tidy_text(html_to_text(html))
    p0 = text.find("Unit Price")
    if p0 < 0:
        p0 = text.find("৳")
    if p0 < 0:
        return None
    head = re.sub(r"\s+", " ", text[p0:p0 + 600])
    rows = re.findall(r"(Unit Price|Strip Price|\d+\s?(?:ml|gm|g|mg|L)\s(?:bottle|vial|tube|ampoule|drop|pack|sachet)[^:]{0,25}?)\s*:\s*৳\s*([\d,]+(?:\.\d+)?)", head)
    if not rows:
        return None
    chosen = None
    for lab, amt in rows:
        if lab == "Strip Price":
            chosen = ("পাতা", amt)
            break
    if chosen is None:
        lab, amt = rows[0]
        chosen = ("প্রতি পিস" if lab == "Unit Price" else lab.strip(), amt)
    try:
        return float(chosen[1].replace(",", "")), chosen[0]
    except ValueError:
        return None

def _med_pick(found, q):
    words = re.findall(r"[a-z0-9]+", q.lower())
    cand = [f for f in found if all(w in f[2].lower() for w in words)] or found
    tab = [f for f in cand if re.search(r"tablet|capsule", f[2], re.I)]
    return min(tab or cand, key=lambda f: len(f[2]))

def _med_bill_one(name):
    from urllib.parse import quote
    final, html = _med_http("https://medex.com.bd/search?search=" + quote(name))
    if re.search(r"/brands/\d+/", final):
        m = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", html)
        label = _clean_anchor(m.group(1)) if m else name
    else:
        found = _med_search_links(html)
        if not found:
            return None
        pick = _med_pick(found, name)
        label = pick[2]
        final, html = _med_http(pick[1])
    pr = _med_price_of(html)
    if not pr:
        return {"label": label, "price": None, "unit": ""}
    return {"label": label, "price": pr[0], "unit": pr[1]}

def _med_bill_safe(name):
    try:
        return _med_bill_one(name)
    except Exception as e:
        print("[TG-BILL] item error: " + type(e).__name__)
        return "err"

def _run_limited(fn, secs, *a):
    # bill_limit_v1: কোনো কল আটকে গেলে secs সেকেন্ড পর হাল ছেড়ে (None, কারণ) দেয়
    import concurrent.futures as _cf2
    ex = _cf2.ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(fn, *a)
    try:
        return fut.result(timeout=secs)
    except _cf2.TimeoutError:
        return None, "timeout %ds" % secs
    except Exception as e:
        return None, type(e).__name__
    finally:
        ex.shutdown(wait=False)

_BQ_WORDS = {"এক": 1, "দুই": 2, "তিন": 3, "চার": 4, "পাঁচ": 5, "ছয়": 6, "সাত": 7, "আট": 8, "নয়": 9, "দশ": 10,
             "এগারো": 11, "বারো": 12, "পনেরো": 15, "বিশ": 20}
_BQ_RE = re.compile(r"(?<![\u0980-\u09ff])(\d+|" + "|".join(sorted(_BQ_WORDS, key=len, reverse=True)) + r")\s*(?:পাতা|পিস|টা|টি)(?![\u0980-\u09ff])")
_BP_RE = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*(?:টাকা|৳|tk)")
_BN_ANY = re.compile(r"[\u0980-\u09ff]")
_MED_NAMES = {"t": 0.0, "d": {}}

def _bn_key(s):
    # bill_names_v1: বানানের ছোটখাটো ভুল (ি/ী, ু/ূ, ন/ণ, স/শ/ষ, স্পেস) এক ধরা হয়
    t = unicodedata.normalize("NFC", str(s or "")).replace("\u200c", "").replace("\u200d", "").lower()
    t = t.translate({0x09C0: "\u09bf", 0x09C2: "\u09c1", 0x09A3: "\u09a8", 0x09B7: "\u09b8", 0x09B6: "\u09b8"})
    return re.sub(r"[\s\-_.]+", "", t)

def _med_names_file():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "medicine_names.json")
    try:
        mt = os.path.getmtime(path)
        if _MED_NAMES["t"] != mt:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            _MED_NAMES["d"] = {_bn_key(k): v.strip()[:40] for k, v in data.items()
                               if isinstance(k, str) and isinstance(v, str) and not k.startswith("_") and k.strip() and v.strip()}
            _MED_NAMES["t"] = mt
    except Exception as e:
        print("[BILL-NAMES] file: " + type(e).__name__)
    return _MED_NAMES["d"]

def _med_names_db():
    if prefs_collection is None:
        return {}
    try:
        return {d["k"]: d["en"] for d in prefs_collection.find({"_id": {"$regex": "^bnmed:"}}, {"k": 1, "en": 1}).limit(3000)
                if d.get("k") and d.get("en")}
    except Exception as e:
        print("[BILL-NAMES] db: " + type(e).__name__)
        return {}

def _bn_lookup(name, fd, dd):
    m = re.fullmatch(r"(.*?)\s*(\d+)\s*", name)
    for pass_ in (0, 1):
        if pass_ == 0:
            n_, s_ = name, ""
        elif m:
            n_, s_ = m.group(1), m.group(2)
        else:
            continue
        k = _bn_key(n_)
        if not k:
            continue
        for tag, d in (("file", fd), ("db", dd)):
            en = d.get(k)
            if en:
                if s_ and not re.search(r"\d", en):
                    en = "%s %s mg" % (en, s_)
                return en[:40], tag
    return None, ""

def _gemini_json(prompt):
    import urllib.request
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "").strip() or "gemini-flash-latest"
    if not key or not re.fullmatch(r"[A-Za-z0-9._-]{3,60}", model):
        return None, "key"
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}).encode("utf-8")
    res, last = None, "err"
    for _t in range(2):
        try:
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % model, data=body,
                headers={"Content-Type": "application/json", "x-goog-api-key": key})
            with urllib.request.urlopen(req, timeout=12) as r:
                res = json.loads(r.read().decode("utf-8"))
            break
        except Exception as ex:
            code = getattr(ex, "code", None)
            last = "limit" if code == 429 else (("http %s" % code) if code else type(ex).__name__)
            print("[GEMINI-JSON] failed: " + type(ex).__name__ + ((" " + str(code)) if code else ""))
            if code in (400, 401, 403, 404):
                break
            time.sleep(1.5)
    if res is None:
        return None, last
    try:
        txt = "".join(p.get("text", "") for c in (res.get("candidates") or [])[:1]
                      for p in ((c.get("content") or {}).get("parts") or []) if not p.get("thought")).strip()
        m = re.search(r"\{.*\}", txt, re.S)
        if not m:
            return None, "unreadable answer"
        return json.loads(m.group(0)), ""
    except Exception:
        return None, "unreadable answer"

def _bill_bn_resolve(raw):
    # bill_names_v1: আগে ফাইল, তারপর ডাটাবেসে শেখা নাম, না পেলে তবেই Gemini
    fd, dd = _med_names_file(), _med_names_db()
    pieces, need = [], []
    for part in re.split(r"[\n,;\u060c\u0964]+", str(raw or "")):
        p = re.sub(r"\s+", " ", part).strip()
        if not p:
            continue
        if not _BN_ANY.search(p):
            pieces.append({"txt": p})
            continue
        qty, price = 1, None
        m = _BP_RE.search(p)
        if m:
            price = float(m.group(1))
            p = p[:m.start()] + " " + p[m.end():]
        m = _BQ_RE.search(p)
        if m:
            tok = m.group(1)
            qty = int(tok) if tok.isdigit() else _BQ_WORDS.get(tok, 1)
            p = p[:m.start()] + " " + p[m.end():]
        name = re.sub(r"\s+", " ", p).strip(" .-:")
        if not name:
            continue
        en, how = _bn_lookup(name, fd, dd)
        pc = {"bn": name, "qty": max(1, min(qty, 99)), "price": price, "en": en, "how": how}
        pieces.append(pc)
        if not en:
            need.append(pc)
    if need:
        prompt = ("These are medicine names typed in Bangla in Bangladesh, one per line. For each line give the English "
                  "BRAND name as printed on the pack, for example 'নাপা এক্সট্রা' is Napa Extra and 'সিনামিন' is Sinamin. "
                  "If a strength is in the line, keep it as a number followed by mg. Do not add packs or prices. "
                  "Reply ONLY with JSON: {\"names\":[\"\"]} with exactly %d entries in the same order.\n\n" % len(need)
                  + "\n".join(pc["bn"] for pc in need))
        d, err = _gemini_json(prompt)
        names = d.get("names") if isinstance(d, dict) else None
        if not isinstance(names, list) or len(names) != len(need):
            return None, (err or "unexpected answer"), "", {}
        for pc, nm in zip(need, names):
            nm = re.sub(r"[,;\n\u060c]+", " ", str(nm or ""))
            nm = re.sub(r"\s+", " ", nm).strip()[:40]
            if len(nm) < 3:
                return None, "no medicine found", "", {}
            pc["en"], pc["how"] = nm, "gemini"
    out, learn = [], {}
    for pc in pieces:
        if "txt" in pc:
            out.append(pc["txt"])
            continue
        s = "%s x%d" % (pc["en"], pc["qty"])
        if pc["price"]:
            s += " " + (("%d" % pc["price"]) if pc["price"] == int(pc["price"]) else ("%.2f" % pc["price"]))
        out.append(s)
        if pc["how"] == "gemini":
            learn[pc["en"].lower()] = _bn_key(pc["bn"])
    if not out:
        return None, "empty", "", {}
    hows = {pc["how"] for pc in pieces if "txt" not in pc}
    if "gemini" in hows and (hows - {"gemini"}):
        label = "\U0001f4da তালিকা + \u2728 Gemini"
    elif "gemini" in hows:
        label = "\u2728 Gemini"
    else:
        label = "\U0001f4da নিজের তালিকা"
    return ", ".join(out), "", label, learn

def _bn_learn_save(learn, items, results):
    # শুধু MedEx-এ যে ওষুধ সত্যিই পাওয়া গেছে সেই নামই মনে রাখে
    if prefs_collection is None:
        return
    try:
        if prefs_collection.count_documents({"_id": {"$regex": "^bnmed:"}}) >= 3000:
            return
        for (name, _q, _s), r in zip(items, results):
            k = learn.get(str(name).lower())
            if not k or r is None or r == "err":
                continue
            prefs_collection.update_one({"_id": "bnmed:" + hashlib.sha1(k.encode("utf-8")).hexdigest()[:16]},
                                        {"$set": {"k": k, "en": str(name)[:40], "at": time.time()}}, upsert=True)
    except Exception as e:
        print("[BILL-LEARN] failed: " + type(e).__name__)

def _gemini_bill_text(raw):
    # bill_bn_v2: বাংলায় লেখা ওষুধের তালিকা -> "Napa Extra x3, Sinamin x10" (Gemini ফ্রি, ২ বার চেষ্টা)
    import urllib.request
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "").strip() or "gemini-flash-latest"
    if not key or not re.fullmatch(r"[A-Za-z0-9._-]{3,60}", model):
        return None, "key"
    prompt = ("A person in Bangladesh typed a medicine list in Bangla (maybe mixed with English) to make a bill. "
              "Convert each medicine to its English BRAND name as printed on the pack, for example "
              "'নাপা এক্সট্রা' is Napa Extra and 'সিনামিন' is Sinamin. If unsure, give your best guess of the brand spelling. "
              "If a strength is said, write it after the name followed by mg. "
              "packs = how many strips (পাতা) of that medicine, default 1. "
              "shop_price = the price per strip the shopkeeper charged, only if the person wrote one, else null. "
              "Reply ONLY with JSON: {\"items\":[{\"name\":\"\",\"packs\":1,\"shop_price\":null}]}\n\nText: " + raw[:600])
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}).encode("utf-8")
    res, last = None, "err"
    for _try in range(2):
        try:
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % model, data=body,
                headers={"Content-Type": "application/json", "x-goog-api-key": key})
            with urllib.request.urlopen(req, timeout=40) as r:
                res = json.loads(r.read().decode("utf-8"))
            break
        except Exception as ex:
            code = getattr(ex, "code", None)
            last = "limit" if code == 429 else (("http %s" % code) if code else type(ex).__name__)
            print("[GEMINI-BILL] failed: " + type(ex).__name__ + ((" " + str(code)) if code else ""))
            if code in (400, 401, 403, 404):
                break
            time.sleep(1.5)
    if res is None:
        return None, last
    try:
        txt = "".join(p.get("text", "") for c in (res.get("candidates") or [])[:1]
                      for p in ((c.get("content") or {}).get("parts") or []) if not p.get("thought")).strip()
    except Exception:
        txt = ""
    if not txt:
        return None, "empty answer"
    try:
        m = re.search(r"\{.*\}", txt, re.S)
        d = json.loads(m.group(0)) if m else {}
    except Exception:
        return None, "unreadable answer"
    parts = []
    for it in (d.get("items") or [])[:8]:
        if not isinstance(it, dict):
            continue
        name = re.sub(r"[,;\n\u060c]+", " ", str(it.get("name") or ""))
        name = re.sub(r"\s+", " ", name).strip()[:40]
        if len(name) < 3:
            continue
        if re.search(r"\d$", name):
            name += " mg"
        try:
            q = max(1, min(int(it.get("packs") or 1), 99))
        except (TypeError, ValueError):
            q = 1
        piece = "%s x%d" % (name, q)
        try:
            sp = it.get("shop_price")
            if sp is not None and float(sp) > 0:
                spf = float(sp)
                piece += " " + (("%d" % spf) if spf == int(spf) else ("%.2f" % spf))
        except (TypeError, ValueError):
            pass
        parts.append(piece)
    if not parts:
        return None, "no medicine found"
    return ", ".join(parts), ""

def _tg_handle_bill(arg):
    try:
        import concurrent.futures as _cf
        raw = str(arg or "").translate(_BN)
        _tr_used = False
        _tr_err = ""
        _learn = {}
        _wait = None
        if re.search(r"[\u0980-\u09ff]", raw):
            try:  # bill_wait_v1: অপেক্ষার মেসেজ
                _r0 = _tg_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "parse_mode": "HTML",
                                               "text": "\u23f3 বুঝছি... একটু অপেক্ষা করুন"})
                _wait = (_r0.get("result") or {}).get("message_id")
            except Exception:
                _wait = None
            _res = _run_limited(_bill_bn_resolve, 35, raw)
            if len(_res) == 4:
                conv, cerr, _src, _learn = _res
            else:
                conv, cerr, _src = _res[0], _res[1], ""
            _tg_del_msg(_wait)
            if not conv:
                if cerr == "key":
                    _tg_reply("GEMINI_API_KEY বসানো নেই, তাই বাংলা লেখা বুঝতে পারছি না। ইংরেজি নামে লিখুন।")
                elif cerr == "limit":
                    _tg_reply("আজকের ফ্রি সীমা শেষ বা অনেক দ্রুত পাঠানো হয়েছে। একটু পরে আবার চেষ্টা করুন, বা ইংরেজি নামে লিখুন।")
                else:
                    _tg_reply("বাংলা লেখা বুঝতে পারিনি (কারণ: %s)। ইংরেজি নামে লিখুন, যেমন: <code>/bill napa extra x3, sinamin x10</code>" % html_lib.escape(str(cerr)))
                return
            _med_send("\U0001f50d বুঝেছি: " + html_lib.escape(conv) + "\n<i>" + _src + "</i>")
            raw = conv
        items = []
        for part in re.split(r"[\n,;،]+", raw):
            p = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", part)).strip()
            if not p:
                continue
            qty, shop = None, None
            for _ in range(2):
                m = re.match(r"^(.*?)(?:\s+[xX×]\s*|\s*\*\s*)(\d{1,2})$", p)
                if m and m.group(1).strip() and qty is None:
                    p, qty = m.group(1).strip(), max(1, int(m.group(2)))
                m = re.match(r"^(.*\S)\s+(\d+(?:\.\d+)?)$", p)
                if m and shop is None:
                    p, shop = m.group(1).strip(), float(m.group(2))
            items.append((p[:40], qty or 1, shop))
        if not items:
            _tg_reply("ওষুধগুলো কমা বা নতুন লাইন দিয়ে লিখুন। দোকানি যে দাম নিচ্ছে সেটা নামের পরে লিখুন:\n<code>/bill napa 15, sinamin 5, ace x2 20</code>\n(x২ মানে ২ পাতা; দাম এক পাতার; দাম না লিখলে MedEx-এর দাম ধরবে)")
            return
        if len(items) > 8:
            _tg_reply("একবারে সর্বোচ্চ ৮টা ওষুধ দিন।")
            return
        with _cf.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda it: _med_bill_safe(it[0]), items))
        if _learn:
            _bn_learn_save(_learn, items, results)
        fm = lambda x: "{:,.2f}".format(x)
        lines, tot_m, tot_s, miss, any_shop = [], 0.0, 0.0, 0, False
        for n, ((name, qty, shop), r) in enumerate(zip(items, results), 1):
            if r is None or r == "err":
                lines.append("%d. \u274c %s \u2014 %s" % (n, html_lib.escape(name), "পাওয়া যায়নি" if r is None else "আনা গেল না"))
                miss += 1
                continue
            if r["price"] is None:
                lines.append("%d. <b>%s</b>\n    \u26a0 MedEx-এ দাম পাওয়া যায়নি" % (n, html_lib.escape(r["label"])))
                miss += 1
                continue
            mp = r["price"]
            sp = shop if shop is not None else mp
            tot_m += mp * qty
            tot_s += sp * qty
            head = "%d. <b>%s</b> (%s)" % (n, html_lib.escape(r["label"]), html_lib.escape(r["unit"]))
            if shop is None:
                lines.append("%s\n    ৳ %s \u00d7 %d = ৳ %s" % (head, fm(mp), qty, fm(mp * qty)))
            else:
                any_shop = True
                diff = sp - mp
                if abs(diff) < 0.005:
                    note = "\u2705 ঠিক দামই নিয়েছে"
                elif diff > 0:
                    note = "\u26a0 ৳ %s বেশি (%d%%)" % (fm(diff), round(diff / mp * 100))
                else:
                    note = "\u2705 ৳ %s কম" % fm(-diff)
                lines.append("%s\n    MedEx ৳ %s \u00b7 দোকান ৳ %s \u00d7 %d = ৳ %s\n    %s" % (head, fm(mp), fm(sp), qty, fm(sp * qty), note))
        text = "\U0001f9fe <b>হিসাব</b>\n\n" + "\n".join(lines)
        if any_shop:
            gap = tot_s - tot_m
            text += "\n\n\U0001f4b0 MedEx-এর দামে মোট: ৳ %s\n\U0001f3ea দোকানের দামে মোট: ৳ %s" % (fm(tot_m), fm(tot_s))
            if gap > 0.005:
                text += "\n\u26a0 <b>মোট বেশি নিয়েছে: ৳ %s</b>" % fm(gap)
            elif gap < -0.005:
                text += "\n\u2705 <b>মোট কম নিয়েছে: ৳ %s</b>" % fm(-gap)
            else:
                text += "\n\u2705 <b>দাম একদম মিলেছে</b>"
        else:
            text += "\n\n\U0001f4b0 <b>মোট: ৳ %s</b>" % fm(tot_m)
        if miss:
            text += "\n(যেগুলোর দাম পাওয়া যায়নি সেগুলো বাদে)"
        text += "\n\n\u2139 ভুল ওষুধ এলে পুরো নাম লিখুন, যেমন: napa 500 mg tablet 12। দামের আগে mg/ml লিখলে সেটা ওষুধের নামের অংশ ধরবে।"
        _med_send(text)
    except Exception as e:
        print("[TG-BILL] error: " + type(e).__name__)
        _tg_reply("হিসাব করা গেল না। একটু পরে আবার চেষ্টা করুন।")

def _tg_handle_bill_old(arg):
    try:
        import concurrent.futures as _cf
        raw = str(arg or "").translate(_BN)
        items = []
        for part in re.split(r"[\n,;،]+", raw):
            p = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", part)).strip()
            if not p:
                continue
            qty = 1
            m = re.match(r"^(.*?)(?:\s+[xX×]\s*|\s*\*\s*)(\d{1,2})$", p)
            if m and m.group(1).strip():
                p, qty = m.group(1).strip(), max(1, int(m.group(2)))
            items.append((p[:40], qty))
        if not items:
            _tg_reply("ওষুধগুলো কমা বা নতুন লাইন দিয়ে লিখুন, যেমন:\n<code>/bill napa, sinamin, ace x2</code>\n(x২ মানে ২ পাতা)")
            return
        if len(items) > 8:
            _tg_reply("একবারে সর্বোচ্চ ৮টা ওষুধ দিন।")
            return
        with _cf.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda it: _med_bill_safe(it[0]), items))
        lines, total, miss = [], 0.0, 0
        for n, ((name, qty), r) in enumerate(zip(items, results), 1):
            if r is None or r == "err":
                lines.append("%d. \u274c %s \u2014 %s" % (n, html_lib.escape(name), "পাওয়া যায়নি" if r is None else "আনা গেল না"))
                miss += 1
            elif r["price"] is None:
                lines.append("%d. <b>%s</b>\n    \u26a0 দাম পাওয়া যায়নি" % (n, html_lib.escape(r["label"])))
                miss += 1
            else:
                sub = r["price"] * qty
                total += sub
                lines.append("%d. <b>%s</b>\n    ৳ %s \u00d7 %d (%s) = ৳ %s" % (
                    n, html_lib.escape(r["label"]), "{:,.2f}".format(r["price"]), qty, html_lib.escape(r["unit"]), "{:,.2f}".format(sub)))
        text = "\U0001f9fe <b>হিসাব</b>\n\n" + "\n".join(lines) + "\n\n\U0001f4b0 <b>মোট: ৳ %s</b>" % "{:,.2f}".format(total)
        if miss:
            text += "\n(যেগুলোর দাম পাওয়া যায়নি সেগুলো বাদে)"
        text += "\n\n\u2139 ভুল ওষুধ এলে পুরো নাম লিখুন, যেমন: napa 500 mg tablet। দোকানে দাম একটু আলাদা হতে পারে।"
        _med_send(text)
    except Exception as e:
        print("[TG-BILL] error: " + type(e).__name__)
        _tg_reply("হিসাব করা গেল না। একটু পরে আবার চেষ্টা করুন।")

# tg_billphoto_v1: ছবি পাঠিয়ে ক্যাপশনে /bill লিখলে ছবি থেকে ওষুধের নাম পড়ে (OCR.space ফ্রি) মোট দাম বলে
_BILL_STOP = set("tablet tablets capsule capsules syrup suspension injection drops drop cream ointment gel film coated modified release extended inn bp usp batch exp mfg date price retail pharma pharmaceuticals pharmaceutical limited ltd plc each contains contain store keep dry place below made bangladesh manufactured for registered mrp the and with from only not use see leaflet extra plus forte one rapid extend duo power max".split())
_BILL_SUFFIX = {"extra", "plus", "forte", "one", "rapid", "extend", "duo", "power", "max"}

def _ocr_space(data):
    import urllib.request
    import urllib.parse
    key = os.environ.get("OCR_SPACE_KEY", "").strip()
    if not key:
        return None, "key"
    body = urllib.parse.urlencode({
        "apikey": key,
        "base64Image": "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii"),
        "language": "eng", "OCREngine": "2", "scale": "true", "isOverlayRequired": "false",
    }).encode("utf-8")
    req = urllib.request.Request("https://api.ocr.space/parse/image", data=body,
                                 headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "otp-dashboard"})
    with urllib.request.urlopen(req, timeout=60) as r:
        res = json.loads(r.read().decode("utf-8"))
    if res.get("IsErroredOnProcessing"):
        em = res.get("ErrorMessage")
        em = em[0] if isinstance(em, list) and em else str(em or "")
        return None, em[:100]
    txt = "\n".join(str(p.get("ParsedText") or "") for p in (res.get("ParsedResults") or []))
    return txt, ""

_BILL_STOP.update("paracetamol caffeine chlorpheniramine chlorphenamine maleate mizolastine hydrochloride acetaminophen sodium potassium calcium".split())
_BILL_CNT = {}

def _bill_candidates(text):
    toks = []
    for ln in str(text or "").splitlines():
        toks.extend(t.lower() for t in re.findall(r"[A-Za-z]{3,}", ln))
    cnt = {}
    for t in toks:
        cnt[t] = cnt.get(t, 0) + 1
    _BILL_CNT.clear()
    _BILL_CNT.update(cnt)
    names, bi = [], []
    for i, t in enumerate(toks):
        if t in _BILL_STOP or len(t) < 4:
            continue
        if t not in names:
            names.append(t)
        for j in (i - 1, i + 1):
            if 0 <= j < len(toks) and toks[j] in _BILL_SUFFIX:
                b = t + " " + toks[j]
                if b not in bi:
                    bi.append(b)
    return (bi[:6] + names)[:14]

def _bill_candidates_old(text):
    uni, bi = [], []
    for ln in str(text or "").splitlines():
        low = [t.lower() for t in re.findall(r"[A-Za-z]{3,}", ln)]
        for i, t in enumerate(low):
            if t in _BILL_STOP:
                continue
            if len(t) >= 4 and t not in uni:
                uni.append(t)
            if i + 1 < len(low) and low[i + 1] in _BILL_SUFFIX:
                b = t + " " + low[i + 1]
                if b not in bi:
                    bi.append(b)
    return (bi + uni)[:20]

def _bill_probe(tok):
    from urllib.parse import quote
    final, html = _med_http("https://medex.com.bd/search?search=" + quote(tok))
    if re.search(r"/brands/\d+/", final):
        m = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", html)
        found = [("0", final, _clean_anchor(m.group(1)) if m else tok)]
    else:
        found = _med_search_links(html)
    good = [f for f in found if f[2].lower().startswith(tok)]
    if not good:
        return None
    pick = _med_pick(good, tok)
    h2 = html if pick[1] == final else _med_http(pick[1])[1]
    pr = _med_price_of(h2)
    return {"tok": tok, "label": pick[2], "url": pick[1], "price": pr[0] if pr else None, "unit": pr[1] if pr else ""}

def _bill_probe_safe(tok):
    try:
        return _bill_probe(tok)
    except Exception as e:
        print("[TG-BILLPHOTO] probe error: " + type(e).__name__)
        return None

def _tg_handle_bill_photo(msg):
    st = None
    try:
        import urllib.request
        import concurrent.futures as _cf
        photos = sorted(msg.get("photo") or [], key=lambda p: int(p.get("file_size") or 0))
        if not photos:
            return
        small = [p for p in photos if int(p.get("file_size") or 0) <= 1000000]
        ph = small[-1] if small else photos[0]
        try:
            r0 = _tg_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": "\u23f3 ছবি পড়ছি..."})
            st = (r0.get("result") or {}).get("message_id")
        except Exception:
            st = None
        info = _tg_call("getFile", {"file_id": ph.get("file_id")})
        fpath = (info.get("result") or {}).get("file_path")
        if not fpath:
            _tg_del_msg(st)
            _tg_reply("ছবি পড়া গেল না। আবার পাঠান।")
            return
        furl = "https://api.telegram.org/file/bot" + TELEGRAM_BOT_TOKEN + "/" + fpath
        with urllib.request.urlopen(urllib.request.Request(furl, headers={"User-Agent": "otp-dashboard"}), timeout=60) as r:
            data = r.read(2000001)
        if not data or len(data) > 1000000:
            _tg_del_msg(st)
            _tg_reply("ছবি অনেক বড় (১ MB-র বেশি)। ছোট করে বা আবার তুলে পাঠান।")
            return
        gem = _gemini_read(data) if os.environ.get("GEMINI_API_KEY", "").strip() else None
        if gem:
            _tg_del_msg(st)
            _med_send("\U0001f50d ছবিতে পেয়েছি: " + html_lib.escape(", ".join("%s ×%d" % (n, q) for n, q in gem)))
            _tg_handle_bill(", ".join("%s x%d" % (n, q) for n, q in gem))
            return
        text, err = _ocr_space(data)
        if text is None:
            _tg_del_msg(st)
            if err == "key":
                _tg_reply("OCR_SPACE_KEY বসানো হয়নি। Render Environment-এ ফ্রি চাবি দিন।")
            else:
                _tg_reply("ছবি পড়া গেল না: " + html_lib.escape(err))
            return
        probes = _bill_candidates(text)
        if not probes:
            _tg_del_msg(st)
            _tg_reply("ছবি থেকে কোনো ওষুধের নাম পাওয়া গেল না। কাছ থেকে, ভালো আলোয় তুলে আবার পাঠান।")
            return
        with _cf.ThreadPoolExecutor(max_workers=5) as pool:
            res = [x for x in pool.map(_bill_probe_safe, probes) if x]
        covered = set()
        for x in res:
            if " " in x["tok"]:
                covered.update(x["tok"].split())
        out, seen = [], set()
        for x in res:
            if " " not in x["tok"] and x["tok"] in covered:
                continue
            if x["url"] in seen:
                continue
            seen.add(x["url"])
            out.append(x)
        _tg_del_msg(st)
        if not out:
            _tg_reply("ছবি পড়া গেছে কিন্তু MedEx-এ মিল পাওয়া গেল না। নাম হাতে লিখে /bill দিন।")
            return
        fm = lambda v: "{:,.2f}".format(v)
        lines, total, miss = [], 0.0, 0
        for n, x in enumerate(out, 1):
            if x["price"] is None:
                lines.append("%d. <b>%s</b>\n    \u26a0 দাম পাওয়া যায়নি" % (n, html_lib.escape(x["label"])))
                miss += 1
            else:
                unsure = _BILL_CNT.get(x["tok"].split()[0], 2) < 2
                if not unsure:
                    total += x["price"]
                lines.append("%d. <b>%s</b>\n    ৳ %s (%s)\n    \U0001f50d ছবিতে পড়েছে: %s%s" % (
                    n, html_lib.escape(x["label"]), fm(x["price"]), html_lib.escape(x["unit"]), html_lib.escape(x["tok"]),
                    "\n    \u2753 নিশ্চিত না, মোটে ধরা হয়নি" if unsure else ""))
        msg_txt = "\U0001f9fe <b>ছবি থেকে হিসাব</b>\n\n" + "\n".join(lines) + "\n\n\U0001f4b0 <b>মোট: ৳ %s</b>" % fm(total)
        if miss:
            msg_txt += "\n(যেগুলোর দাম পাওয়া যায়নি সেগুলো বাদে)"
        msg_txt += "\n\n\u2139 প্রতিটি ১ পাতা ধরা হয়েছে। কোনো ওষুধ বাদ গেলে বা ভুল এলে নামগুলো হাতে লিখে /bill দিন।"
        _med_send(msg_txt)
    except Exception as e:
        print("[TG-BILLPHOTO] error: " + type(e).__name__)
        _tg_del_msg(st)
        _tg_reply("ছবি থেকে হিসাব করা গেল না। একটু পরে আবার চেষ্টা করুন।")

# gemini_v1: ছবি থেকে ওষুধের ব্র্যান্ড নাম ও পাতার সংখ্যা পড়ে (Google Gemini ফ্রি)। চাবি: Render Environment-এ GEMINI_API_KEY।
def _gemini_read(data):
    import urllib.request
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "").strip() or "gemini-flash-latest"
    if not key or not re.fullmatch(r"[A-Za-z0-9._-]{3,60}", model):
        return None
    prompt = ('This photo shows medicine strips or packs bought in Bangladesh. List every DIFFERENT medicine brand visible. '
              'Rules: use the BRAND name printed on the pack in English letters (for example Napa Extra, Histacin, Mastel), '
              'NOT the generic ingredient (never Paracetamol, Caffeine, Chlorpheniramine). '
              'Do not include strength numbers. If the brand has a variant word like Extra, Plus, Rapid, Extend, keep it. '
              'packs = how many separate strips or packs of that brand are visible. '
              'Ignore anything you cannot read clearly. '
              'Reply ONLY with JSON: {"items":[{"name":"","packs":1}]}')
    body = json.dumps({
        "contents": [{"parts": [
            {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(data).decode("ascii")}},
            {"text": prompt}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % model, data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            res = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        print("[GEMINI] failed: " + type(e).__name__ + (" " + str(getattr(e, "code", "")) if getattr(e, "code", None) else ""))
        return None
    try:
        txt = "".join(p.get("text", "") for c in (res.get("candidates") or [])[:1]
                      for p in ((c.get("content") or {}).get("parts") or []) if not p.get("thought"))
        m = re.search(r"\{.*\}", txt, re.S)
        d = json.loads(m.group(0)) if m else {}
    except Exception as e:
        print("[GEMINI] parse failed: " + type(e).__name__)
        return None
    out, seen = [], set()
    for it in (d.get("items") or [])[:12]:
        if not isinstance(it, dict):
            continue
        raw = re.sub(r"[,;\n]+", " ", str(it.get("name") or "")).strip()
        name = re.sub(r"\s*\d[\d.,]*\s*(?:mg|mcg|ml|gm|g|%)?\b.*$", "", raw, flags=re.I).strip() or raw
        name = re.sub(r"\s+", " ", name)[:40]
        if len(name) < 3 or name.lower() in seen:
            continue
        seen.add(name.lower())
        try:
            q = int(it.get("packs") or 1)
        except (TypeError, ValueError):
            q = 1
        out.append((name, max(1, min(q, 20))))
    return out[:8] or None

# tg_ask_v1: /ask প্রশ্ন -> Gemini (ফ্রি) বাংলায় উত্তর দেয়
def _gemini_text(prompt):
    import urllib.request
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "").strip() or "gemini-flash-latest"
    if not key or not re.fullmatch(r"[A-Za-z0-9._-]{3,60}", model):
        return None, "key"
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": {"temperature": 0.4}}).encode("utf-8")
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % model, data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        code = getattr(e, "code", None)
        print("[GEMINI-ASK] failed: " + type(e).__name__ + (" " + str(code) if code else ""))
        return None, ("limit" if code == 429 else "err")
    try:
        txt = "".join(p.get("text", "") for c in (res.get("candidates") or [])[:1]
                      for p in ((c.get("content") or {}).get("parts") or []) if not p.get("thought")).strip()
    except Exception:
        txt = ""
    return (txt or None), ("" if txt else "empty")

def _ask_html(t):
    t = html_lib.escape(t)
    t = re.sub(r"(?m)^\s*[*-]\s+", "\u2022 ", t)
    t = re.sub(r"(?m)^#{1,6}\s*(.+)$", r"<b>\1</b>", t)
    t = re.sub(r"\*\*([^*\n]+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", t)
    return t

def _tg_handle_ask(arg):
    try:
        q = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", str(arg or "")).strip()[:1500]
        if not q:
            _tg_reply("প্রশ্ন লিখুন, যেমন:\n<code>/ask ডেঙ্গু জ্বরে কী খাওয়া উচিত</code>")
            return
        if not os.environ.get("GEMINI_API_KEY", "").strip():
            _tg_reply("GEMINI_API_KEY বসানো হয়নি। Render Environment-এ চাবি দিন।")
            return
        try:
            _tg_call("sendChatAction", {"chat_id": TELEGRAM_CHAT_ID, "action": "typing"})
        except Exception:
            pass
        prompt = ("তুমি একজন সহায়ক। নিচের প্রশ্নের উত্তর সহজ বাংলায়, ছোট করে (১২০০ অক্ষরের মধ্যে) দাও। "
                  "ব্যবহারকারী অন্য ভাষা চাইলে সেই ভাষায় দাও। দরকারে ছোট পয়েন্ট ব্যবহার করো, টেবিল নয়। "
                  "স্বাস্থ্য বা ওষুধের প্রশ্নে শেষে এক লাইনে ডাক্তারের পরামর্শ নিতে বলো। "
                  "নিশ্চিত না হলে সেটা স্পষ্ট বলো, আন্দাজে তথ্য বানিও না।\n\nপ্রশ্ন: " + q)
        txt, err = _gemini_text(prompt)
        if not txt:
            if err == "limit":
                _tg_reply("আজকের ফ্রি সীমা শেষ বা অনেক দ্রুত পাঠানো হয়েছে। একটু পরে আবার চেষ্টা করুন।")
            else:
                _tg_reply("উত্তর আনা গেল না। একটু পরে আবার চেষ্টা করুন।")
            return
        _med_send(_ask_html(txt[:3500]))
    except Exception as e:
        print("[TG-ASK] error: " + type(e).__name__)
        _tg_reply("উত্তর আনা গেল না। আবার চেষ্টা করুন।")

# tg_chat_v1: /chat -> চ্যাট মোড। মোড চালু থাকলে সরাসরি লিখলেই Gemini (ফ্রি) বাংলায় উত্তর দেয়, আগের কথা মনে রাখে।
_CHAT = {"on": False, "last": 0.0, "hist": []}
_CHAT_LOCK = threading.Lock()
CHAT_IDLE = 600
CHAT_KEEP = 12
_CHAT_SYS = ("তুমি একজন সহায়ক। সহজ বাংলায়, ছোট করে (১২০০ অক্ষরের মধ্যে) উত্তর দাও। "
             "ব্যবহারকারী অন্য ভাষায় লিখলে বা চাইলে সেই ভাষায় দাও। দরকারে ছোট পয়েন্ট ব্যবহার করো, টেবিল নয়। "
             "স্বাস্থ্য বা ওষুধের প্রশ্নে শেষে এক লাইনে ডাক্তারের পরামর্শ নিতে বলো। "
             "নিশ্চিত না হলে সেটা স্পষ্ট বলো, আন্দাজে তথ্য বানিও না।")

def _chat_active():
    if not _CHAT["on"]:
        return False
    if time.time() - _CHAT["last"] > CHAT_IDLE:
        _CHAT["on"] = False
        _CHAT["hist"] = []
        return False
    return True

def _gemini_chat(contents):
    import urllib.request
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "").strip() or "gemini-flash-latest"
    if not key or not re.fullmatch(r"[A-Za-z0-9._-]{3,60}", model):
        return None, "key"
    body = json.dumps({"systemInstruction": {"parts": [{"text": _CHAT_SYS}]},
                       "contents": contents,
                       "generationConfig": {"temperature": 0.5}}).encode("utf-8")
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % model, data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        code = getattr(e, "code", None)
        print("[GEMINI-CHAT] failed: " + type(e).__name__ + (" " + str(code) if code else ""))
        return None, ("limit" if code == 429 else "err")
    try:
        txt = "".join(p.get("text", "") for c in (res.get("candidates") or [])[:1]
                      for p in ((c.get("content") or {}).get("parts") or []) if not p.get("thought")).strip()
    except Exception:
        txt = ""
    return (txt or None), ("" if txt else "empty")

def _tg_handle_chat_toggle():
    try:
        if _chat_active():
            _CHAT["on"] = False
            _CHAT["hist"] = []
            _tg_reply("\U0001f4ac চ্যাট মোড বন্ধ। আগের কথা মুছে ফেলা হয়েছে।")
            return
        if not os.environ.get("GEMINI_API_KEY", "").strip():
            _tg_reply("GEMINI_API_KEY বসানো হয়নি। Render Environment-এ চাবি দিন।")
            return
        _CHAT["hist"] = []
        _CHAT["last"] = time.time()
        _CHAT["on"] = True
        _tg_reply("\U0001f4ac <b>চ্যাট মোড চালু।</b> এখন সরাসরি লিখুন।\nবন্ধ করতে আবার /chat দিন। ১০ মিনিট কিছু না লিখলে নিজে বন্ধ হবে।\n(এই মোডে facebook code dao ধরনের লেখাও প্রশ্ন ধরা হবে; /code, /2fa আগের মতোই চলবে।)")
    except Exception as e:
        print("[TG-CHAT] toggle error: " + type(e).__name__)

def _tg_handle_chat(text):
    try:
        q = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", str(text or "")).strip()[:1500]
        if not q:
            return
        with _CHAT_LOCK:
            if not _chat_active():
                return
            try:
                _tg_call("sendChatAction", {"chat_id": TELEGRAM_CHAT_ID, "action": "typing"})
            except Exception:
                pass
            hist = list(_CHAT["hist"])
            umsg = {"role": "user", "parts": [{"text": q}]}
            txt, err = _gemini_chat(hist + [umsg])
            if not txt:
                if err == "limit":
                    _tg_reply("আজকের ফ্রি সীমা শেষ বা অনেক দ্রুত পাঠানো হয়েছে। একটু পরে আবার লিখুন।")
                else:
                    _tg_reply("উত্তর আনা গেল না। আবার লিখুন।")
                return
            _CHAT["hist"] = (hist + [umsg, {"role": "model", "parts": [{"text": txt[:1500]}]}])[-CHAT_KEEP:]
            _CHAT["last"] = time.time()
        _med_send(_ask_html(txt[:3500]))
    except Exception as e:
        print("[TG-CHAT] error: " + type(e).__name__)
        _tg_reply("উত্তর আনা গেল না। আবার লিখুন।")

# tg_scan_v1: ছবি পাঠিয়ে ক্যাপশনে /scan প্রশ্ন লিখলে Gemini (ফ্রি) ছবি দেখে বাংলায় উত্তর দেয়।
def _gemini_image_text(data, prompt):
    import urllib.request
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "").strip() or "gemini-flash-latest"
    if not key or not re.fullmatch(r"[A-Za-z0-9._-]{3,60}", model):
        return None, "key"
    body = json.dumps({
        "contents": [{"parts": [
            {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(data).decode("ascii")}},
            {"text": prompt}]}],
        "generationConfig": {"temperature": 0.3},
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % model, data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        code = getattr(e, "code", None)
        print("[GEMINI-SCAN] failed: " + type(e).__name__ + (" " + str(code) if code else ""))
        return None, ("limit" if code == 429 else "err")
    try:
        txt = "".join(p.get("text", "") for c in (res.get("candidates") or [])[:1]
                      for p in ((c.get("content") or {}).get("parts") or []) if not p.get("thought")).strip()
    except Exception:
        txt = ""
    return (txt or None), ("" if txt else "empty")

def _tg_handle_scan(msg):
    st = None
    try:
        import urllib.request
        q = re.sub(r"^/scan(?:@\w+)?\s*", "", str(msg.get("caption") or "")).strip()
        q = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", q)[:500]
        if not os.environ.get("GEMINI_API_KEY", "").strip():
            _tg_reply("GEMINI_API_KEY বসানো হয়নি। Render Environment-এ চাবি দিন।")
            return
        photos = sorted(msg.get("photo") or [], key=lambda p: int(p.get("file_size") or 0))
        if not photos:
            return
        ph = photos[-1]
        try:
            r0 = _tg_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": "\u23f3 ছবি দেখছি..."})
            st = (r0.get("result") or {}).get("message_id")
        except Exception:
            st = None
        info = _tg_call("getFile", {"file_id": ph.get("file_id")})
        fpath = (info.get("result") or {}).get("file_path")
        if not fpath:
            _tg_del_msg(st)
            _tg_reply("ছবি পড়া গেল না। আবার পাঠান।")
            return
        furl = "https://api.telegram.org/file/bot" + TELEGRAM_BOT_TOKEN + "/" + fpath
        with urllib.request.urlopen(urllib.request.Request(furl, headers={"User-Agent": "otp-dashboard"}), timeout=60) as r:
            data = r.read(5000001)
        if not data or len(data) > 5000000:
            _tg_del_msg(st)
            _tg_reply("ছবি অনেক বড়। ছোট করে বা আবার তুলে পাঠান।")
            return
        task = q or "ছবিতে কী আছে সংক্ষেপে বলো। কোনো লেখা থাকলে সেটা তুলে দাও।"
        prompt = ("তুমি একজন সহায়ক। ছবিটি ভালো করে দেখে নিচের প্রশ্ন বা নির্দেশের উত্তর সহজ বাংলায়, ছোট করে (১২০০ অক্ষরের মধ্যে) দাও। "
                  "ছবিতে লেখা অন্য ভাষায় থাকলে দরকার মতো বাংলায় বুঝিয়ে দাও। দরকারে ছোট পয়েন্ট ব্যবহার করো, টেবিল নয়। "
                  "স্বাস্থ্য, ওষুধ বা রোগের ব্যাপারে শেষে এক লাইনে বিশেষজ্ঞের পরামর্শ নিতে বলো। "
                  "ছবি অস্পষ্ট বা নিশ্চিত না হলে সেটা স্পষ্ট বলো, আন্দাজে তথ্য বানিও না।\n\nপ্রশ্ন/নির্দেশ: " + task)
        txt, err = _gemini_image_text(data, prompt)
        _tg_del_msg(st)
        if not txt:
            if err == "limit":
                _tg_reply("আজকের ফ্রি সীমা শেষ বা অনেক দ্রুত পাঠানো হয়েছে। একটু পরে আবার চেষ্টা করুন।")
            else:
                _tg_reply("ছবি থেকে উত্তর আনা গেল না। একটু পরে আবার চেষ্টা করুন।")
            return
        _med_send(_ask_html(txt[:3500]))
    except Exception as e:
        print("[TG-SCAN] error: " + type(e).__name__)
        _tg_del_msg(st)
        _tg_reply("ছবি থেকে উত্তর আনা গেল না। আবার চেষ্টা করুন।")

def _tg_medicine_show(bid):
    try:
        if not re.fullmatch(r"\d{1,8}", str(bid or "")):
            return
        url = _MED_URLS.get(bid) or ("https://medex.com.bd/brands/" + bid)
        final, html = _med_http(_med_bn(url))
        if not re.search(r"/bn$", urlparse(final).path):
            mb = re.search(r'href="(https://medex\.com\.bd/brands/\d+/[a-z0-9-]+/bn)', html)
            if mb:
                final, html = _med_http(mb.group(1))
        _med_send(_med_format(final, html))
    except Exception as e:
        print("[TG-MED] show error: " + type(e).__name__)
        _tg_reply("ওষুধের তথ্য আনা গেল না। আবার চেষ্টা করুন।")

def _tg_handle_callback(cb_id, data):
    try:
        if cb_id:
            _tg_call("answerCallbackQuery", {"callback_query_id": cb_id})
    except Exception:
        pass
    if data.startswith("c:"):
        _tg_handle_code(data[2:])
    elif data.startswith("sg:"):
        _tg_song_send(data[3:])
    elif data.startswith("t:"):
        _tg_handle_2fa(data[2:])
    elif data.startswith("tm:"):
        _tg_handle_2fa("", data[3:])
    elif data.startswith("d:"):
        _tg_handle_device_out(data[2:])
    elif data.startswith("x:"):
        _tg_handle_ext_pick(data[2:])
    elif data.startswith("k:"):
        _tg_handle_card_show(data[2:])
    elif data.startswith("o:"):
        _tg_handle_doc_show(data[2:])
    elif data.startswith("r:"):
        _tg_handle_repo_pick(data[2:])
    elif data.startswith("u:"):
        _tg_upload_cb(data[2:])
    elif data.startswith("n:"):
        _tg_note_show(data[2:])
    elif data.startswith("nd:"):
        _tg_note_del_ask(data[3:])
    elif data.startswith("ny:"):
        _tg_note_del(data[3:])
    elif data.startswith("rd:"):
        _rem_delete(data[3:])
    elif data.startswith("zt:"):
        _td_toggle(data[3:])
    elif data.startswith("zc:"):
        _td_clear()
    elif data.startswith("hd:"):
        _hs_del_ask(data[3:])
    elif data.startswith("hy:"):
        _hs_del_do(data[3:])
    elif data.startswith("md:"):
        _tg_medicine_show(data[3:])

@app.route('/api/telegram/webhook', methods=['POST'])
def telegram_webhook():
    if not telegram_ready():
        return jsonify({"ok": True})
    given = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(given.encode("utf-8"), _tg_secret().encode("utf-8")):
        return jsonify({"error": "Unauthorized"}), 401
    upd = _json_body()
    cb = upd.get("callback_query")
    if isinstance(cb, dict):
        cchat = (cb.get("message") or {}).get("chat") or {}
        if str(cchat.get("id")) == TELEGRAM_CHAT_ID and _rate_ok("tg-cmd", 20, 60) and (not str(cb.get("data") or "").startswith("x:") or _rate_ok("tg-ext", 6, 600)):
            threading.Thread(target=_tg_handle_callback, args=(cb.get("id"), str(cb.get("data") or "")), daemon=True).start()
        return jsonify({"ok": True})
    msg = upd.get("message") or {}
    chat = msg.get("chat") or {}
    if str(chat.get("id")) != TELEGRAM_CHAT_ID:
        return jsonify({"ok": True})
    if not _rate_ok("tg-cmd", 20, 60):
        return jsonify({"ok": True})
    text = str(msg.get("text") or "").strip()
    try:
        _umid = msg.get("message_id")
        if _umid and TG_USER_MSG_DELETE:
            _ut = threading.Timer(TELEGRAM_DELETE_AFTER, _tg_user_del, args=(_umid,))
            _ut.daemon = True
            _ut.start()
    except Exception:
        pass
    if msg.get("photo") and re.match(r"^/bill(?:@\w+)?(?:\s|$)", str(msg.get("caption") or "")) and _rate_ok("tg-billphoto", 6, 60):
        threading.Thread(target=_tg_handle_bill_photo, args=(msg,), daemon=True).start()
        return jsonify({"ok": True})
    if msg.get("photo") and re.match(r"^/scan(?:@\w+)?(?:\s|$)", str(msg.get("caption") or "")):
        if _rate_ok("tg-scan", 8, 60):
            threading.Thread(target=_tg_handle_scan, args=(msg,), daemon=True).start()
        return jsonify({"ok": True})
    _doc_ = msg.get("document")
    if (msg.get("photo") or (isinstance(_doc_, dict) and str(_doc_.get("mime_type") or "").startswith("image/"))) and _rate_ok("tg-photo", 30, 60):
        threading.Thread(target=_tg_photo_router, args=(msg,), daemon=True).start()
        return jsonify({"ok": True})
    if text and not text.startswith("/") and _tg_upload_text(text):
        return jsonify({"ok": True})
    if text and not text.startswith("/") and _chat_active():
        if _rate_ok("tg-chat", 20, 60):
            _CHAT["last"] = time.time()
            threading.Thread(target=_tg_handle_chat, args=(text,), daemon=True).start()
        return jsonify({"ok": True})
    m = re.match(r"^/(code|2fa|devices|lock|app|extension|apk|card|addcard|doc|repo|upload|web|note|remind|hisab|todo|weather|stats|song|medicine|med|bill|ask|chat|scan|backup|start|help)(?:@\w+)?(?:\s+(.*))?$", text, re.S)
    if m:
        if m.group(1) == "2fa":
            threading.Thread(target=_tg_handle_2fa, args=(m.group(2) or "",), daemon=True).start()
        elif m.group(1) == "devices":
            threading.Thread(target=_tg_handle_devices, daemon=True).start()
        elif m.group(1) == "lock":
            threading.Thread(target=_tg_handle_lock, daemon=True).start()
        elif m.group(1) == "app":
            threading.Thread(target=_tg_handle_app, daemon=True).start()
        elif m.group(1) == "card":
            threading.Thread(target=_tg_handle_card_menu, daemon=True).start()
        elif m.group(1) == "doc":
            if _rate_ok("tg-doc", 10, 600):
                threading.Thread(target=_tg_handle_doc_menu, daemon=True).start()
        elif m.group(1) == "repo":
            if _rate_ok("tg-repo", 10, 600):
                threading.Thread(target=_tg_handle_repo_menu, daemon=True).start()
        elif m.group(1) == "upload":
            if _rate_ok("tg-upload", 10, 600):
                threading.Thread(target=_tg_upload_start, daemon=True).start()
        elif m.group(1) == "web":
            threading.Thread(target=_tg_handle_web_menu, daemon=True).start()
        elif m.group(1) == "note":
            threading.Thread(target=_tg_handle_note, args=((m.group(2) or ""), msg.get("message_id")), daemon=True).start()
        elif m.group(1) == "remind":
            threading.Thread(target=_tg_handle_remind, args=((m.group(2) or ""), msg.get("message_id")), daemon=True).start()
        elif m.group(1) == "todo":
            threading.Thread(target=_tg_handle_todo, args=((m.group(2) or ""), msg.get("message_id")), daemon=True).start()
        elif m.group(1) == "stats":
            threading.Thread(target=_tg_handle_stats, daemon=True).start()
        elif m.group(1) == "weather":
            if _rate_ok("tg-weather", 10, 60):
                threading.Thread(target=_tg_handle_weather, daemon=True).start()
        elif m.group(1) == "hisab":
            threading.Thread(target=_tg_handle_hisab, args=((m.group(2) or ""), msg.get("message_id")), daemon=True).start()
        elif m.group(1) == "addcard":
            threading.Thread(target=_tg_handle_card_add, args=((m.group(2) or ""), msg.get("message_id")), daemon=True).start()
        elif m.group(1) == "apk":
            if _rate_ok("tg-apk", 6, 600):
                threading.Thread(target=_tg_handle_apk, daemon=True).start()
        elif m.group(1) == "extension":
            if _rate_ok("tg-ext", 6, 600):
                threading.Thread(target=_tg_handle_ext_menu, daemon=True).start()
        elif m.group(1) == "scan":
            threading.Thread(target=_tg_reply, args=("\U0001f4f7 একটা ছবি পাঠান, আর ক্যাপশনে লিখুন:\n<code>/scan এই গাছের পাতায় কী রোগ</code>\n(প্রশ্ন না লিখে শুধু /scan লিখলে ছবিতে কী আছে বলবে)",), daemon=True).start()
        elif m.group(1) == "chat":
            threading.Thread(target=_tg_handle_chat_toggle, daemon=True).start()
        elif m.group(1) == "ask":
            if _rate_ok("tg-ask", 8, 60):
                threading.Thread(target=_tg_handle_ask, args=((m.group(2) or ""),), daemon=True).start()
        elif m.group(1) == "bill":
            if _rate_ok("tg-bill", 6, 60):
                threading.Thread(target=_tg_handle_bill, args=(re.sub(r"(?i)^(?:\s*/bill(?:@\w+)?(?=\s|$))+", "", m.group(2) or "").strip(),), daemon=True).start()  # bill_dup_v1
        elif m.group(1) in ("medicine", "med"):
            if _rate_ok("tg-med", 10, 60):
                threading.Thread(target=_tg_handle_medicine, args=((m.group(2) or ""),), daemon=True).start()
        elif m.group(1) == "song":
            if _rate_ok("tg-song", 10, 60):
                threading.Thread(target=_tg_handle_song, args=((m.group(2) or ""),), daemon=True).start()
        elif m.group(1) == "backup":
            if _rate_ok("tg-backup", 3, 600):
                threading.Thread(target=_tg_handle_backup, daemon=True).start()
        elif m.group(1) == "start":
            pass
        elif m.group(1) == "help":
            threading.Thread(target=_tg_handle_help, daemon=True).start()
        else:
            threading.Thread(target=_tg_handle_code, args=((m.group(2) or "") if m.group(1) == "code" else "",), daemon=True).start()
    elif text and not text.startswith("/") and _ai_ready() and _rate_ok("tg-ai", 10, 60):   # ai_tg_v1
        threading.Thread(target=_tg_handle_ai, args=(text,), daemon=True).start()
    return jsonify({"ok": True})

# ai_tg_v1: Telegram-e shadharon bhashay likhle (jemon "facebook-er code dao") Claude bujhe code pathay.
# Claude-ke shudhu tomar lekha message-ta pathano hoy -- kono code, password ba email-er list na.
AI_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
AI_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5").strip() or "claude-haiku-5-5"

def _ai_ready():
    return telegram_ready()   # kw_tg_v1: key lage na

def _ai_parse(text):
    import urllib.request
    system = ("You turn a short chat message (Bengali, English or mixed) into a JSON command for an OTP dashboard. "
              "Reply with ONLY one JSON object and no other text: "
              '{"action":"code"|"2fa"|"none","service":"","email":""}. '
              '"code" means the user wants the latest email OTP code. '
              '"2fa" means the user wants an authenticator (2FA) code. '
              '"service" is the site or app name such as Facebook or GitHub written in English letters, or "". '
              '"email" is a Gmail address or part of one only if the user wrote it, else "". '
              'If the message is not asking for a code, use "none".')
    body = json.dumps({"model": AI_MODEL, "max_tokens": 100, "system": system,
                       "messages": [{"role": "user", "content": text[:300]}]}).encode("utf-8")
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body,
                                 headers={"content-type": "application/json", "x-api-key": AI_KEY,
                                          "anthropic-version": "2023-06-01"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
    out = "".join(x.get("text", "") for x in data.get("content", []) if x.get("type") == "text")
    m = re.search(r"\{.*\}", out, re.S)
    d = json.loads(m.group(0)) if m else {}
    action = d.get("action") if d.get("action") in ("code", "2fa") else "none"
    def clean(v):
        return re.sub(r"[^\w@.+\- ]", "", str(v or ""), flags=re.U).strip()[:60]
    return action, clean(d.get("service")), clean(d.get("email"))

# kw_tg_v1: free version -- Claude/API chhara, shudhu shobder khuje bujhe
_KW_STOP = set("""code codes otp pin dao den dau de dibe diba chai chay lagbe lage send give me my the a an of for
er ar ke ta ti theke ekta amar amake kono please plz pls 2fa authenticator gmail mail email latest new last""".split())
_KW_BN = {"ফেসবুক": "facebook", "গুগল": "google", "গিটহাব": "github", "টেলিগ্রাম": "telegram",
          "ইনস্টাগ্রাম": "instagram", "হোয়াটসঅ্যাপ": "whatsapp", "মাইক্রোসফট": "microsoft",
          "অ্যামাজন": "amazon", "টিকটক": "tiktok", "ইউটিউব": "youtube", "পেপাল": "paypal"}

def _kw_parse(text):
    t = str(text or "").lower()
    m = re.search(r"[\w.+-]+@[\w.-]+", t)
    em = m.group(0) if m else ""
    if em:
        t = t.replace(em, " ")
    for bn, en in _KW_BN.items():
        t = t.replace(bn, " " + en + " ")
    is_2fa = bool(re.search(r"2fa|authenticator|টুএফএ", t))
    is_code = is_2fa or bool(re.search(r"code|otp|\bkod\b|কোড|ওটিপি", t))
    if not is_code:
        return "none", "", em
    service = ""
    for w in re.findall(r"[a-z0-9]+", t):
        if w in _KW_STOP or len(w) < 3:
            continue
        service = w
        break
    return ("2fa" if is_2fa else "code"), service, em

# service_gmail_v1: কোন সার্ভিসের কোড কোন Gmail-এ আসে (তালিকায় থাকলে শুধু ওই Gmail স্ক্যান হবে)
# SERVICE_GMAILS_V2: প্রতিটা সার্ভিসের কোড কোন কোন Gmail-এ আসে (তালিকার বাইরে হলে কোনো Gmail স্ক্যান হবে না)
_FB3 = ["tonirshaik@gmail.com", "tonirhub@gmail.com", "tonirshaik6@gmail.com"]
_ONE = ["tonirshaik@gmail.com"]
SERVICE_GMAILS = {
    "facebook": _FB3,
    "meta": _FB3,
    "instagram": _FB3,
    "google": _ONE,
    "github": _ONE,
    "telegram": _ONE,
    "whatsapp": _ONE,
    "microsoft": _ONE,
    "amazon": _ONE,
    "tiktok": _ONE,
    "youtube": _ONE,
    "paypal": _ONE,
    "linkedin": _ONE,
    "openai": _ONE,
    "bkash": _ONE,
    "nagad": _ONE,
    "binance": _ONE,
    "cloudflare": _ONE,
    "mega": _ONE,
    "mongodb": _ONE,
    "redotpay": _ONE,
    "render": _ONE,
    "rizon": _ONE,
    "twitter": _ONE,
}

def _service_gmails(slug):
    if len(slug) < 3:
        return None
    out = []
    try:
        if _svc_ready() and accounts_collection is not None:
            known = {str(a.get("email", "")).lower() for a in accounts_collection.find({}, {"_id": 0, "email": 1})}
            for d in svc_collection.find({}, {"_id": 0, "name": 1, "label": 1}):
                n = re.sub(r"[^a-z0-9]", "", str(d.get("name", "")).lower())
                lab = str(d.get("label", "")).strip().lower()
                if len(n) >= 3 and (slug == n or slug in n or n in slug) and lab in known and lab not in out:
                    out.append(lab)
    except Exception as e:
        print("[SVC-GMAIL] " + type(e).__name__)
    for k, v in SERVICE_GMAILS.items():
        if slug == k or slug in k or k in slug:
            for a in v:
                if a.lower() not in out:
                    out.append(a.lower())
    return out or None

def _tg_handle_service_code(service):
    try:
        slug = re.sub(r"[^a-z0-9]", "", service.lower())
        now = time.time()
        best = None
        slugs = {"facebook", "meta"} if slug in ("facebook", "meta") else ({"twitter", "x"} if slug in ("twitter", "x") else {slug})  # SVC_ALIAS_V1
        addrs = _service_gmails(slug)
        if not addrs:
            _tg_reply("এই সার্ভিসের জন্য Gmail ঠিক করা নেই: " + html_lib.escape(service))
            return
        pool = []
        for a in addrs:
            pool.extend(_ext_items_for(a, True))
        for it in pool:
            if it.get("kind") != "code" or not it.get("code") or it.get("auth_fail"):
                continue
            s = re.sub(r"[^a-z0-9]", "", str(it.get("service") or it.get("sender") or "").lower())
            if not slug or not s or not any((s == x) or (len(s) >= 3 and (x in s or s in x)) for x in slugs):
                continue
            if best is None or it["timestamp"] > best["timestamp"]:
                best = it
        if best is None:
            _tg_reply("No recent code found for " + html_lib.escape(service))
            return
        age = max(0, int(now - best["timestamp"]))
        ttl = int(best.get("ttl_seconds") or OTP_TTL_SECONDS)
        tag = "\u26a0 Spam" if best.get("folder") == "SPAM" else "Inbox"
        note = " (expired)" if age >= ttl else ""
        _tg_reply("\U0001f510 <b>%s</b> \u00b7 %s\n<code>%s</code>\n%s\n%s%s" % (
            html_lib.escape(str(best.get("service") or best.get("sender") or service)), tag,
            html_lib.escape(str(best["code"])), html_lib.escape(str(best.get("email", ""))), _tg_ago(age), note))
    except Exception as e:
        print("[TG-AI] service code error: " + type(e).__name__)

def _tg_handle_ai(text):
    try:
        action, service, em = _kw_parse(text)
    except Exception as e:
        print("[TG-AI] failed: " + type(e).__name__)
        _tg_reply("এখন বুঝতে পারছি না। /code বা /2fa ব্যবহার করুন।")
        return
    if action == "2fa":
        _tg_handle_2fa(service or em)
    elif action == "code":
        if em:
            _tg_handle_code(em)
        elif service:
            _tg_handle_service_code(service)
        else:
            _tg_handle_code("")
    else:
        _tg_reply("কোড চাইলে লিখুন, যেমন: \"facebook-er code dao\" বা \"github 2fa\"। অথবা /code, /2fa ব্যবহার করুন।")

def _tg_register_webhook():
    if not telegram_ready() or not ORIGIN.startswith("https://"):
        return
    def _run():
        try:
            res = _tg_call("setWebhook", {"url": ORIGIN.rstrip("/") + "/api/telegram/webhook",
                                          "secret_token": _tg_secret(), "allowed_updates": ["message", "callback_query"]})
            print("[TG-CMD] webhook set: %s" % res.get("ok"))
            # tg_menu_v1: Telegram-er nichher menu (☰) button-e command-er talika
            try:
                cid = int(TELEGRAM_CHAT_ID)
                cmds = [
                    {"command": "code", "description": "\U0001f4e7 Gmail-er OTP code"},
                    {"command": "2fa", "description": "\U0001f510 2FA code (Gmail / Service)"},
                    {"command": "devices", "description": "\U0001f5a5 Logged-in devices / sign out"},
                    {"command": "lock", "description": "\U0001f512 Sign out all devices now"},
                    {"command": "app", "description": "\U0001f4f1 Open dashboard in Telegram"},
                    {"command": "apk", "description": "Voice Sender APK (latest)"},
                    {"command": "card", "description": "\U0001f4b3 My cards"},
                    {"command": "doc", "description": "\U0001f4c4 My documents"},
                    {"command": "repo", "description": "\U0001f4e6 GitHub repo ZIP"},
                    {"command": "upload", "description": "\U0001f4e4 Upload photos to gallery"},
                    {"command": "web", "description": "\U0001f310 Open my websites"},
                    {"command": "note", "description": "\U0001f4dd Save and find notes"},
                    {"command": "remind", "description": "\u23f0 Set a reminder"},
                    {"command": "todo", "description": "\u2705 Kajer talika (to-do)"},
                    {"command": "weather", "description": "\U0001f326 Abohawa (Faridpur)"},
                    {"command": "stats", "description": "\U0001f4ca Bot-er hisab (code / login)"},
                    {"command": "hisab", "description": "\U0001f4d2 Baki-r khata (pabo / debo)"},
                    {"command": "song", "description": "\U0001f3b5 Gaan khujun (YouTube)"},
                    {"command": "extension", "description": "\U0001f9e9 Extension ZIP file"},
                    {"command": "medicine", "description": "\U0001f48a Medicine info (price, dose)"},
                    {"command": "bill", "description": "\U0001f9fe Medicine bill (total price)"},
                    {"command": "ask", "description": "\U0001f4ac Ask anything (Bangla answer)"},
                    {"command": "chat", "description": "\U0001f4ac Chat mode on/off"},
                    {"command": "scan", "description": "\U0001f4f7 Ask about a photo"},
                    {"command": "backup", "description": "\U0001f4be Backup now (encrypted file)"},
                ]
                _tg_call("setMyCommands", {"commands": cmds, "scope": {"type": "chat", "chat_id": cid}})
                _tg_call("setChatMenuButton", {"chat_id": cid, "menu_button": {"type": "web_app", "text": "Dashboard", "web_app": {"url": ORIGIN.rstrip("/") + "/"}}})
                print("[TG-CMD] menu set")
                try:
                    _tg_call("setMyDescription", {"description":
                        "\U0001f916 My personal assistant bot. What it can do:\n\n"
                        "\U0001f4e7 /code \u2014 Gmail OTP codes\n"
                        "\U0001f510 /2fa \u2014 2FA codes\n"
                        "\U0001f4b3 /card \u2014 Card details\n"
                        "\U0001f4c4 /doc \u2014 Documents\n"
                        "\U0001f4e4 /upload \u2014 Upload photos to the gallery\n"
                        "\U0001f4e6 /repo \u2014 GitHub repo ZIP\n"
                        "\U0001f4dd /note \u2014 Save and find notes\n"
                        "\u23f0 /remind \u2014 Set reminders\n"
                        "\U0001f310 /web \u2014 Open my websites\n"
                        "\U0001f5a5 /devices \u2014 Logged-in devices\n"
                        "\U0001f512 /lock \u2014 Sign out all devices\n\n"
                        "\U0001f6e1 Messages auto-delete after 30 seconds.\n"
                        "This bot works only for Tonir Shaik."})
                    _tg_call("setMyShortDescription", {"short_description": "Gmail OTP, 2FA, cards, documents and gallery \u2014 a personal bot for Tonir Shaik."})
                    print("[TG-CMD] description set")
                except Exception as e3:
                    print("[TG-CMD] description failed: " + type(e3).__name__)
            except Exception as e2:
                print("[TG-CMD] menu failed: " + type(e2).__name__)
        except Exception as e:
            print("[TG-CMD] webhook failed: " + type(e).__name__)
    threading.Thread(target=_run, daemon=True).start()

@app.route('/api/push/config')
def push_config():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    ready = push_ready()
    return jsonify({"enabled": ready, "live": ENABLE_PUSH, "public_key": VAPID_PUBLIC_KEY if ready else ""})

@app.route('/api/push/subscribe', methods=['POST'])
def push_subscribe():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not push_ready():
        return jsonify({"error": "Notifications are not set up on the server"}), 503
    data = _json_body()
    sub = _valid_subscription(data.get('subscription'))
    if not sub:
        return jsonify({"error": "Invalid subscription"}), 400
    sid = _push_id(sub["endpoint"])
    try:
        exists = push_collection.find_one({"_id": sid}, {"_id": 1})
        if not exists and push_collection.count_documents({}) >= PUSH_MAX_SUBS:
            return jsonify({"error": "Too many devices have alerts on. Turn one off first."}), 400
        push_collection.update_one(
            {"_id": sid},
            {"$set": {"subscription": sub, "show_code": bool(data.get("show_code"))},
             "$setOnInsert": {"created_at": datetime.now()}},
            upsert=True,
        )
        return jsonify({"success": True})
    except Exception as e:
        print(f"Push subscribe error: {e}")
        return jsonify({"error": "Could not save alerts setting"}), 500

@app.route('/api/push/prefs', methods=['POST'])
def push_prefs():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if push_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    data = _json_body()
    ep = data.get('endpoint')
    if not isinstance(ep, str) or not ep:
        return jsonify({"error": "Endpoint required"}), 400
    try:
        res = push_collection.update_one({"_id": _push_id(ep)}, {"$set": {"show_code": bool(data.get("show_code"))}})
        if res.matched_count == 0:
            return jsonify({"error": "This device is not subscribed"}), 404
        return jsonify({"success": True})
    except Exception as e:
        print(f"Push prefs error: {e}")
        return jsonify({"error": "Could not save"}), 500

@app.route('/api/push/unsubscribe', methods=['POST'])
def push_unsubscribe():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if push_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    ep = _json_body().get('endpoint')
    if not isinstance(ep, str) or not ep:
        return jsonify({"error": "Endpoint required"}), 400
    try:
        push_collection.delete_one({"_id": _push_id(ep)})
        return jsonify({"success": True})
    except Exception as e:
        print(f"Push unsubscribe error: {e}")
        return jsonify({"error": "Could not save"}), 500

@app.route('/api/push/test', methods=['POST'])
def push_test():
    """Ei device-e ekta test notification (setup thik ache kina dekhar jonno)."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not push_ready():
        return jsonify({"error": "Notifications are not set up on the server"}), 503
    ep = _json_body().get('endpoint')
    if not isinstance(ep, str) or not ep:
        return jsonify({"error": "Endpoint required"}), 400
    doc = push_collection.find_one({"_id": _push_id(ep)})
    if not doc:
        return jsonify({"error": "This device is not subscribed"}), 404
    result = _send_one(doc, {"title": "Test notification", "body": "Alerts are working on this device.",
                             "tag": "otp-test", "url": "/", "ts": int(time.time() * 1000)})
    if result == "ok":
        return jsonify({"success": True})
    if result == "gone":
        return jsonify({"error": "This device's subscription expired. Turn alerts off and on again."}), 410
    return jsonify({"error": "Could not reach the push service"}), 502


# ======================= SMS OTP (Android SMS forward app -> webhook) =======================
# Phone-er SMS forward app ei server-e POST kore (/api/sms/hook). Secret token database-e shudhu hash hishebe thake.
# Shudhu code, sender, shomoy rakhi (puro SMS na). 24 ghonta pore auto muche jay.
SMS_KEEP_SECONDS = 24 * 3600
SMS_MAX_KEEP = 200
SMS_HOOK_ID = "sms_hook"

def ensure_sms_index():
    if sms_collection is None:
        return
    try:
        sms_collection.create_index("created_at", expireAfterSeconds=SMS_KEEP_SECONDS, name="sms_ttl")
    except Exception as e:
        print(f"[SMS] index error: {type(e).__name__}")

ensure_sms_index()

def _sms_token_hash(tok):
    return hashlib.sha256(("sms-hook|" + tok).encode("utf-8")).hexdigest()

def _sms_pick(d, keys, limit):
    for k in keys:
        v = d.get(k)
        if isinstance(v, (str, int, float)) and str(v).strip():
            return str(v).strip()[:limit]
    return ""

@app.route('/api/sms/token', methods=['POST'])
def sms_token():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not session.get('settings_unlocked'):
        return jsonify({"error": "Settings locked. Unlock first."}), 403
    if prefs_collection is None or sms_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    data = _json_body()
    bad = _settings_pw_check(data)
    if bad is not None:
        return bad
    if not _rate_ok("sms-token", 10, 600):
        return jsonify({"error": "Too many tries. Wait a few minutes."}), 429
    tok = "sms_" + secrets.token_urlsafe(24)
    try:
        prefs_collection.update_one(
            {"_id": SMS_HOOK_ID},
            {"$set": {"hash": _sms_token_hash(tok), "created_at": datetime.now()}},
            upsert=True)
    except Exception as e:
        print(f"[SMS] token save: {type(e).__name__}")
        return jsonify({"error": "Could not create the link. Try again."}), 500
    return _no_store(jsonify({"token": tok}))

@app.route('/api/sms/hook', methods=['POST'])
def sms_hook():
    if prefs_collection is None or sms_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    bucket = "smshook:" + str(request.remote_addr or "unknown")[:60]
    secs = lock_remaining(bucket)
    if secs:
        return locked_response(secs)
    if (request.content_length or 0) > 20000:
        return jsonify({"error": "Too big"}), 413
    data = {}
    data.update(request.args.to_dict())
    data.update(request.form.to_dict())
    js = request.get_json(silent=True)
    if isinstance(js, dict):
        data.update(js)
    given = ""
    auth_h = request.headers.get("Authorization", "")
    if auth_h.startswith("Bearer "):
        given = auth_h[7:].strip()
    given = given or request.headers.get("X-Token", "").strip() or str(data.get("token") or "").strip()
    try:
        doc = prefs_collection.find_one({"_id": SMS_HOOK_ID}) or {}
    except Exception as e:
        print(f"[SMS] read: {type(e).__name__}")
        return jsonify({"error": "Server error"}), 500
    stored = str(doc.get("hash") or "")
    if not (given and stored and hmac.compare_digest(_sms_token_hash(given), stored)):
        locked, _left = register_fail(bucket, 10)
        if locked:
            return locked_response(locked)
        return jsonify({"error": "Unauthorized"}), 401
    clear_fails(bucket)
    if not _rate_ok("sms-hook", 60, 60):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    sender = _sms_pick(data, ("from", "sender", "number", "phone", "address", "title"), 60)
    text = _sms_pick(data, ("message", "text", "body", "content", "msg", "sms"), 2000)
    if not text:
        return jsonify({"error": "message is empty"}), 400
    code, score = extract_otp_scored(text)
    if code == "Code not found":
        return _no_store(jsonify({"ok": True, "found": False}))
    now = time.time()
    msg_hash = hashlib.sha1((sender + "\n" + text).encode("utf-8")).hexdigest()
    try:
        if sms_collection.find_one({"h": msg_hash, "ts": {"$gt": now - 120}}, {"_id": 1}):
            return _no_store(jsonify({"ok": True, "found": True, "duplicate": True}))
        sms_collection.insert_one({
            "_id": uuid.uuid4().hex,
            "h": msg_hash,
            "sender": sender,
            "service": service_name(sender, "") or sender or "SMS",
            "code": code,
            "confidence": "high" if score >= CONF_HIGH_SCORE else "low",
            "ttl": extract_ttl(text) or OTP_TTL_SECONDS,
            "ts": now,
            "created_at": datetime.now(timezone.utc),
        })
        cnt = sms_collection.count_documents({})
        if cnt > SMS_MAX_KEEP:
            old = [d["_id"] for d in sms_collection.find({}, {"_id": 1}).sort("ts", 1).limit(cnt - SMS_MAX_KEEP)]
            sms_collection.delete_many({"_id": {"$in": old}})
    except Exception as e:
        print(f"[SMS] save: {type(e).__name__}")
        return jsonify({"error": "Could not save"}), 500
    return _no_store(jsonify({"ok": True, "found": True}))

@app.route('/api/sms/list')
def sms_list():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if sms_collection is None:
        return _no_store(jsonify({"items": []}))
    if not _rate_ok("sms-list", 120, 60):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    now = time.time()
    try:
        docs = list(sms_collection.find({"ts": {"$gt": now - SMS_KEEP_SECONDS}}).sort("ts", -1).limit(50))
    except Exception as e:
        print(f"[SMS] list: {type(e).__name__}")
        return jsonify({"error": "Could not load SMS codes"}), 500
    items = [{
        "id": d["_id"],
        "sender": d.get("sender", ""),
        "service": d.get("service", ""),
        "code": d.get("code", ""),
        "confidence": d.get("confidence", "high"),
        "ttl_seconds": int(d.get("ttl") or OTP_TTL_SECONDS),
        "timestamp": d.get("ts", 0),
        "age_seconds": max(0, int(now - d.get("ts", now))),
    } for d in docs]
    return _no_store(jsonify({"items": items}))

@app.route('/api/sms/delete', methods=['POST'])
def sms_delete():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if sms_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    sid = str(_json_body().get('id', '')).strip()
    if not re.fullmatch(r"[0-9a-f]{32}", sid):
        return jsonify({"error": "Bad request"}), 400
    try:
        sms_collection.delete_one({"_id": sid})
    except Exception as e:
        print(f"[SMS] delete: {type(e).__name__}")
        return jsonify({"error": "Could not delete"}), 500
    return jsonify({"ok": True})

# ======================= Idle timeout (server-side) =======================
# Kono kaj na korle IDLE_TIMEOUT sekend por session shesh. Browser-er auto-lock (5 min) er sathe mil rekhe.
# "Kaj kora" mane: login howa ba kono authenticated request (browser kaj korle prottek ~1 min-e /api/ping pathay).
# Background stream (/api/stream) kaj hishebe gona hoy na, nahole ekta khola tab kokhono shesh hobe na.
IDLE_TIMEOUT = int(os.environ.get("IDLE_TIMEOUT_SECONDS", "300"))
_last_user_activity = time.time()                 # SSE stream idle hole bondho korar jonno (ekjon-er app)
_IDLE_SKIP = ('/api/push-status',)                # login lage na, check-er dorkar nai
_IDLE_PUBLIC = ('/api/login', '/api/logout',      # session shesh hole-o ei gulo cholte hobe, nahole abar login kora jabe na
                '/api/passkey/auth/options', '/api/passkey/auth/verify')
_IDLE_BACKGROUND = ('/api/stream', '/api/ext/code', '/api/sms/list', '/api/recent')               # background connection, "kaj kora" na

def _mark_active():
    global _last_user_activity
    now = time.time()
    session['last_active'] = now
    if sessions_collection is not None and session.get('sid') and now - session.get('sid_ping', 0) > 20:
        session['sid_ping'] = now
        try:
            sessions_collection.update_one({"_id": session['sid']}, {"$set": {"last": now}})
        except Exception:
            pass
    _last_user_activity = now

@app.before_request
def enforce_idle_timeout():
    path = request.path
    if not path.startswith('/api/') or path in _IDLE_SKIP:
        return None
    if not session.get('logged_in'):
        return None
    if sessions_collection is not None:  # active_devices_v1 check
        try:
            sid = session.get('sid')
            if sid is None:
                _register_session()
            elif sessions_collection.find_one({"_id": sid}, {"_id": 1}) is None:
                session.clear()
                if path in _IDLE_PUBLIC:
                    return None
                return jsonify({"error": "This device was signed out. Please login again.", "expired": True}), 401
        except Exception as e:
            print(f"[SESSIONS] check: {type(e).__name__}")
    last = session.get('last_active')
    if last is not None and time.time() - last > IDLE_TIMEOUT:
        session.clear()                           # login + settings unlock dutoi gelo
        if path in _IDLE_PUBLIC:
            return None
        return jsonify({"error": "Session expired (inactive). Please login again.", "expired": True}), 401
    if path not in _IDLE_BACKGROUND:
        _mark_active()                            # purono session-e last_active na thakleo ekhane boshe jabe
    return None

# ---------------- Response compression (gzip) -- page ~450 KB theke ~100 KB hoye nambe ----------------
_GZIP_TYPES = ('text/html', 'text/css', 'text/plain', 'text/javascript', 'application/javascript', 'application/json',
               'application/manifest+json', 'image/svg+xml')
_GZIP_CACHE = {}      # sha1(body) -> gzip bytes  (boro page ekbar-i compress hoy, protibar na)

@app.after_request
def gzip_response(resp):
    try:
        if resp.status_code != 200:
            return resp
        if resp.direct_passthrough:
            if request.path.startswith('/static/') and request.path.endswith(('.js', '.css', '.svg')):
                resp.direct_passthrough = False                                         # chhoto static file -- compress kora jay
                resp.make_sequence()
            else:
                return resp
        if resp.is_streamed:                                                            # SSE / stream-e hat dei na
            return resp
        if 'gzip' not in request.headers.get('Accept-Encoding', '').lower():
            return resp
        if resp.headers.get('Content-Encoding'):                                        # proxy age-i compress korle skip
            return resp
        ctype = (resp.headers.get('Content-Type') or '').split(';')[0].strip().lower()
        if ctype not in _GZIP_TYPES:
            return resp
        data = resp.get_data()
        if len(data) < 700:
            return resp
        key = hashlib.sha1(data).hexdigest() if len(data) > 50000 else None
        packed = _GZIP_CACHE.get(key) if key else None
        if packed is None:
            packed = gzip.compress(data, compresslevel=6, mtime=0)
            if key:
                if len(_GZIP_CACHE) > 8:
                    _GZIP_CACHE.clear()
                _GZIP_CACHE[key] = packed
        resp.set_data(packed)
        resp.headers['Content-Encoding'] = 'gzip'
        resp.headers['Content-Length'] = str(len(packed))
        resp.headers.add('Vary', 'Accept-Encoding')
    except Exception as e:
        print(f"[GZIP] skipped: {type(e).__name__}")
    return resp

# ---------------- Static file cache: URL-e file-er hash (?v=...) -> 1 bochor cache, file bodlale URL bodlay ----------------
_ASSET_V = {}         # filename -> (mtime, hash)

def asset_v(name):
    """static/<name>-er content hash (10 char). File bodlale hash bodlay, tai purono cache aponei bad."""
    path = os.path.join(app.root_path, 'static', name)
    try:
        mt = os.path.getmtime(path)
        hit = _ASSET_V.get(name)
        if hit and hit[0] == mt:
            return hit[1]
        with open(path, 'rb') as f:
            h = hashlib.sha1(f.read()).hexdigest()[:10]
        _ASSET_V[name] = (mt, h)
        return h
    except OSError:
        return '0'

app.jinja_env.globals['asset_v'] = asset_v

@app.after_request
def static_cache_headers(resp):
    # Shudhu ?v=<hash> shoho URL immutable. Bina ?v= static file age-r moto (ETag diye check) thake.
    if request.path.startswith('/static/') and request.args.get('v') and resp.status_code == 200:
        resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    return resp

# csp_v1: CSP (ekhon shudhu Report-Only -- kichu bhangbe na). Nonce per request, report Render log-e [CSP] hishebe jabe.
_CSP_ONLOAD = "'sha256-" + base64.b64encode(hashlib.sha256(b"this.media='all'").digest()).decode() + "'"

@app.before_request
def csp_make_nonce():
    _g.csp_nonce = secrets.token_urlsafe(16)

@app.context_processor
def csp_inject_nonce():
    return {"csp_nonce": getattr(_g, "csp_nonce", "")}

@app.route('/api/csp-report', methods=['POST'])
def csp_report():
    if not _rate_ok("csp-report", 60, 60):
        return ("", 204)
    try:
        d = json.loads((request.get_data(cache=False)[:4000] or b"{}").decode("utf-8", "ignore"))
        r = d.get("csp-report", d) if isinstance(d, dict) else {}
        blocked = str(r.get("blocked-uri") or r.get("blockedURL") or "")
        if "://" in blocked:
            u = urlparse(blocked)
            blocked = u.scheme + "://" + (u.hostname or "")
        directive = str(r.get("violated-directive") or r.get("effectiveDirective") or "")
        print("[CSP] %s blocked=%s" % (directive[:60], blocked[:80]))
    except Exception:
        pass
    return ("", 204)

# sec_headers_v1: security header -- HSTS, nosniff, referrer, frame-ancestors (nijer site + Telegram)
FRAME_ALLOWED = "'self' https://tonirshaik.github.io https://web.telegram.org https://*.telegram.org"

@app.after_request
def security_headers(resp):
    resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("Content-Security-Policy", "frame-ancestors " + FRAME_ALLOWED)
    if (resp.headers.get("Content-Type") or "").startswith("text/html"):
        nonce = getattr(_g, "csp_nonce", "")
        resp.headers.__setitem__("Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' 'nonce-" + nonce + "'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdnjs.cloudflare.com; "
            "font-src 'self' data: https://fonts.gstatic.com https://cdnjs.cloudflare.com; "
            "img-src 'self' data: blob: https:; media-src 'self' blob:; connect-src 'self'; "
            "worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
            "frame-ancestors " + FRAME_ALLOWED + "; report-uri /api/csp-report")
    return resp

@app.route('/')
def home():
    return render_template('index.html')

# active_devices_v1: login device list (server-side session records)
def _register_session():
    if sessions_collection is None:
        return
    try:
        now = time.time()
        sid = session.get('sid')
        if sid and sessions_collection.find_one({"_id": sid}, {"_id": 1}):
            sessions_collection.update_one({"_id": sid}, {"$set": {"last": now}})
            return
        sid = secrets.token_hex(16)
        sessions_collection.delete_many({"last": {"$lt": now - 86400}})
        sessions_collection.insert_one({
            "_id": sid,
            "ip": _client_ip_for_alert()[:60],
            "device": _device_for_alert()[:120],
            "created": now,
            "last": now,
        })
        session['sid'] = sid
    except Exception as e:
        print(f"[SESSIONS] register: {type(e).__name__}")

def _sessions_guard():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not session.get('settings_unlocked'):
        return jsonify({"error": "Settings locked. Unlock first."}), 403
    if sessions_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    return None

@app.route('/api/sessions')
def sessions_list():
    bad = _sessions_guard()
    if bad is not None:
        return bad
    if not _rate_ok("sessions-list", 60, 60):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    if not session.get('sid'):
        _register_session()
    now = time.time()
    try:
        sessions_collection.delete_many({"last": {"$lt": now - IDLE_TIMEOUT - 30}})
        docs = list(sessions_collection.find({}).sort("last", -1).limit(50))
    except Exception as e:
        print(f"[SESSIONS] list: {type(e).__name__}")
        return jsonify({"error": "Could not load devices"}), 500
    me = session.get('sid')
    items = [{
        "id": d["_id"],
        "ip": d.get("ip", ""),
        "device": d.get("device", ""),
        "created": d.get("created", 0),
        "last": d.get("last", 0),
        "age_seconds": max(0, int(now - d.get("last", now))),
        "current": d["_id"] == me,
    } for d in docs]
    return _no_store(jsonify({"items": items}))

@app.route('/api/sessions/revoke', methods=['POST'])
def sessions_revoke():
    bad = _sessions_guard()
    if bad is not None:
        return bad
    if not _rate_ok("sessions-revoke", 30, 60):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    sid = str(_json_body().get('id', '')).strip()
    if not re.fullmatch(r"[0-9a-f]{32}", sid):
        return jsonify({"error": "Bad request"}), 400
    if sid == session.get('sid'):
        return jsonify({"error": "Use Logout to sign out this device"}), 400
    try:
        r = sessions_collection.delete_one({"_id": sid})
    except Exception as e:
        print(f"[SESSIONS] revoke: {type(e).__name__}")
        return jsonify({"error": "Could not sign out. Try again."}), 500
    if r.deleted_count == 0:
        return jsonify({"error": "Device not found"}), 404
    return jsonify({"ok": True})

@app.route('/api/sessions/revoke-others', methods=['POST'])
def sessions_revoke_others():
    bad = _sessions_guard()
    if bad is not None:
        return bad
    if not _rate_ok("sessions-revoke-all", 10, 60):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    if not session.get('sid'):
        _register_session()
    me = session.get('sid')
    if not me:
        return jsonify({"error": "Could not identify this device"}), 500
    try:
        r = sessions_collection.delete_many({"_id": {"$ne": me}})
    except Exception as e:
        print(f"[SESSIONS] revoke-others: {type(e).__name__}")
        return jsonify({"error": "Could not sign out. Try again."}), 500
    return jsonify({"ok": True, "count": r.deleted_count})

# recent_v1: নতুন কোড ডাটাবেসে মনে রাখে, যাতে লাইভ ইভেন্ট মিস হলেও হোমে কার্ড আসে
def _remember_item(item):
    if prefs_collection is None:
        return
    code = item.get("code")
    if not code or code in ("No emails found", "Error", "Code not found"):
        return
    try:
        prefs_collection.update_one(
            {"_id": "rc:" + str(item.get("email", "")).lower()},
            {"$set": {"item": dict(item), "at": time.time()}}, upsert=True)
    except Exception as e:
        print("[RECENT] save failed: " + type(e).__name__)

@app.route('/api/recent')
def recent_codes():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if prefs_collection is None:
        return _no_store(jsonify({"items": []}))
    if not _rate_ok("recent", 120, 60):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    now = time.time()
    items = []
    try:
        for d in prefs_collection.find({"_id": {"$regex": "^rc:"}, "at": {"$gt": now - 3600}}):
            it = d.get("item") or {}
            age = int(it.get("age_seconds", 0)) + int(now - d.get("at", now))
            ttl = int(it.get("ttl_seconds") or OTP_TTL_SECONDS)
            if age >= ttl:
                continue
            it = dict(it)
            it["age_seconds"] = age
            items.append(it)
    except Exception as e:
        print("[RECENT] read failed: " + type(e).__name__)
        return jsonify({"error": "Could not load"}), 500
    return _no_store(jsonify({"items": items}))

@app.route('/api/ping', methods=['POST'])
def ping():
    """Browser-e kaj hole session jiye rakhe (idle timeout reset)."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    return jsonify({"ok": True})

# device_hint_v1: login alert-e asol IP + phone-er model dekhanor jonno (shudhu alert-er text, login lock-e hat dei na)
@app.after_request
def client_hints_header(resp):
    resp.headers["Accept-CH"] = "Sec-CH-UA-Model, Sec-CH-UA-Platform, Sec-CH-UA-Platform-Version"
    return resp

def _client_ip_for_alert():
    import ipaddress
    h = request.headers
    for name in ("CF-Connecting-IP", "True-Client-IP"):
        v = (h.get(name) or "").strip()
        if v:
            try:
                ipaddress.ip_address(v)
                return v
            except ValueError:
                pass
    for part in (h.get("X-Forwarded-For") or "").split(","):
        p = part.strip()
        try:
            a = ipaddress.ip_address(p)
        except ValueError:
            continue
        if not (a.is_private or a.is_loopback or a.is_link_local):
            return p
    return str(request.remote_addr or "unknown")

def _device_for_alert():
    h = request.headers
    ua = str(h.get("User-Agent", "unknown"))
    model = (h.get("Sec-CH-UA-Model") or "").strip().strip('"')
    plat = (h.get("Sec-CH-UA-Platform") or "").strip().strip('"')
    pver = (h.get("Sec-CH-UA-Platform-Version") or "").strip().strip('"')
    browser = ""
    for key, name in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Safari/", "Safari")):
        if key in ua:
            browser = name
            break
    if model:
        parts = [model]
        if plat:
            parts.append((plat + " " + pver).strip())
        if browser:
            parts.append(browser)
        return " \u00b7 ".join(parts)
    # desk_dev_v1: desktop-e model thake na -> OS + browser-er chhoto nam
    if plat:
        osn = plat
        if plat == "Windows":
            try:
                osn = "Windows 11" if int(pver.split(".")[0]) >= 13 else "Windows 10"
            except (ValueError, IndexError):
                osn = "Windows 10/11"
        elif pver:
            osn = (plat + " " + pver).strip()
    else:
        osn = ""
        for key, name in (("Windows NT", "Windows 10/11"), ("Android", "Android"), ("iPhone", "iPhone"),
                          ("iPad", "iPad"), ("Mac OS X", "Mac"), ("CrOS", "ChromeOS"), ("Linux", "Linux")):
            if key in ua:
                osn = name
                break
    if osn:
        return " \u00b7 ".join([osn, browser] if browser else [osn])
    return ua[:90] + " (model hidden)"

def _is_new_device(dev):
    """newdev_v1: ei device age kokhono login kore nai kina. Prothom-ber (list khali) hole chupchap mone rakhe, alarm dey na."""
    if prefs_collection is None:
        return False
    try:
        key = hashlib.sha1(str(dev).strip().lower().encode("utf-8")).hexdigest()[:16]
        doc = prefs_collection.find_one({"_id": "known_devices"}) or {}
        keys = [k for k in doc.get("keys", []) if isinstance(k, str)]
        if key in keys:
            return False
        prefs_collection.update_one({"_id": "known_devices"},
                                    {"$push": {"keys": {"$each": [key], "$slice": -50}}}, upsert=True)
        return bool(keys)
    except Exception as e:
        print("[NEWDEV] error: " + type(e).__name__)
        return False

_geo_cache = {}

def _geo_country(ip):
    """geoip_v1: IP-r desh (2 okkhor). Cloudflare header age; na thakle ipwho.is. Na pele "" (vul alarm dei na)."""
    import ipaddress
    try:
        h = (request.headers.get("CF-IPCountry") or "").strip().upper()
        if re.fullmatch(r"[A-Z]{2}", h) and h not in ("XX", "T1"):
            return h
        a = ipaddress.ip_address(ip)
        if a.is_private or a.is_loopback or a.is_link_local:
            return ""
        hit = _geo_cache.get(ip)
        if hit and time.time() - hit[0] < 86400:
            return hit[1]
        import urllib.request
        with urllib.request.urlopen("https://ipwho.is/" + ip + "?fields=success,country_code", timeout=2) as r:
            d = json.loads(r.read().decode("utf-8"))
        cc = str(d.get("country_code") or "").upper() if d.get("success") else ""
        if not re.fullmatch(r"[A-Z]{2}", cc):
            return ""
        if len(_geo_cache) > 500:
            _geo_cache.clear()
        _geo_cache[ip] = (time.time(), cc)
        return cc
    except Exception as e:
        print("[GEO] lookup failed: " + type(e).__name__)
        return ""

def _login_alert(kind):
    """login_alert_v1: login / vul password / lock hole Telegram-e sathe sathe jani dey."""
    _stat_add(kind)   # tg_stats_v1
    if not telegram_ready():
        return
    try:
        ip = html_lib.escape(_client_ip_for_alert()[:60])
        dev_raw = _device_for_alert()[:120]
        ua = html_lib.escape(dev_raw)
        when = datetime.now(ZoneInfo("Asia/Dhaka")).strftime("%d %b %Y, %I:%M %p")
    except Exception:
        return
    if kind in ("ok", "ok_pk") and _is_new_device(dev_raw):   # newdev_v1
        kind = kind + "_new"
    heads = {
        "ok_new": "\U0001f6a8 <b>NEW DEVICE login - not you? Send /lock</b>",
        "ok_pk_new": "\U0001f6a8 <b>NEW DEVICE login (Fingerprint / Face) - not you? Send /lock</b>",
        "ok": "\u2705 <b>Login successful</b>",
        "ok_pk": "\u2705 <b>Login successful (Fingerprint / Face)</b>",
        "fail": "\u26a0 <b>Wrong password</b>",
        "lock": "\U0001f6a8 <b>Login locked (too many wrong attempts)</b>",
    }
    text = "%s\nTime: %s\nIP: %s\nDevice: %s" % (heads.get(kind, "Login"), when, ip, ua)
    home_cc = os.environ.get("HOME_COUNTRY", "BD").strip().upper() or "BD"
    cc = _geo_country(ip)
    if cc and cc != home_cc:
        text = "\U0001f30d <b>OUTSIDE %s - login from country: %s</b>\n" % (html_lib.escape(home_cc), html_lib.escape(cc)) + text

    def _send():
        try:
            import urllib.request
            url = "https://api.telegram.org/bot" + TELEGRAM_BOT_TOKEN + "/sendMessage"
            body = json.dumps({"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML",
                               "disable_web_page_preview": True}).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).close()
        except Exception as e:
            print("[LOGIN-ALERT] failed: " + type(e).__name__)
    threading.Thread(target=_send, daemon=True).start()

@app.route('/api/login', methods=['POST'])
def login():
    if not MASTER_PASSWORD:
        return jsonify({"error": "Server not configured (MASTER_PASSWORD missing)"}), 503
    bucket = _login_bucket()
    secs = max(lock_remaining(bucket), lock_remaining('login-all'))
    if secs:
        return locked_response(secs)
    data = _json_body()
    password = data.get('password')
    if password and pw_equal(password, MASTER_PASSWORD):
        clear_fails(bucket)                           # shudhu nijer IP-r hishab muchhi, global hishab na
        session['logged_in'] = True
        _mark_active()
        _register_session()  # active_devices_v1 login
        _login_alert("ok")
        return jsonify({"success": True})
    all_locked, _ = register_fail('login-all', LOGIN_GLOBAL_MAX)
    locked, left = register_fail(bucket)
    if locked or all_locked:
        _login_alert("lock")
        return locked_response(locked or all_locked)
    _login_alert("fail")
    return jsonify({"error": f"Wrong password! ({left} attempt(s) left)"}), 401

@app.route('/api/logout', methods=['POST'])
def logout():
    sid_out = session.pop('sid', None)  # active_devices_v1 logout
    if sid_out and sessions_collection is not None:
        try:
            sessions_collection.delete_one({"_id": sid_out})
        except Exception:
            pass
    session.pop('logged_in', None)
    session.pop('settings_unlocked', None)
    return jsonify({"success": True})

@app.route('/api/refresh-one', methods=['POST'])
def refresh_one():
    """Shudhu ekta Gmail account abar check kore."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    email_in = str(_json_body().get('email', '')).strip().lower()
    acc = next((x for x in load_accounts() if str(x.get('email', '')).lower() == email_in), None)
    if not acc:
        return jsonify({"error": "Account not found"}), 404
    out = []
    check_gmail(acc, out)
    if not out:
        return jsonify({"error": "No result"}), 500
    return jsonify(out[0])

# ======================= Card-er "Latest email" button: sesh email-ta pora =======================
# Inbox ar Spam-er shesh email-er moddhe je-ta notun seta dekhay. Email "read" hoye jay na (readonly + BODY.PEEK).
# Shudhu text dekhano hoy (HTML render na) -- jate tracking pixel / script / nokol link kaj na kore.
MAIL_VIEW_MAX_CHARS = 30000
MAIL_FETCH_BYTES = 500000        # boro attachment-wala email-e shob download na kore, shuru-r ongsho-i jothesto

def _last_in_folder(mail, folder):
    """(uid, Gmail-e pouchanor samoy/epoch) -- folder-er shobcheye notun email. Nai hole None."""
    status, _ = mail.select(folder, readonly=True)
    if status != 'OK':
        return None
    status, data = mail.uid('search', None, 'ALL')
    if status != 'OK' or not data or not data[0]:
        return None
    uid = data[0].split()[-1]
    ts = 0
    try:
        _, md = mail.uid('fetch', uid, '(INTERNALDATE)')
        raw = b" ".join((p[0] if isinstance(p, tuple) else p) for p in (md or []) if isinstance(p, (bytes, tuple))).decode("ascii", "ignore")
        m = re.search(r'INTERNALDATE "([^"]+)"', raw)
        if m:
            ts = datetime.strptime(m.group(1).strip(), "%d-%b-%Y %H:%M:%S %z").timestamp()
    except Exception:
        ts = 0
    return uid, ts

def _spam_folder(mail):
    """Spam folder select kore tar nam dey (Gmail-er bhasha-bhede nam alada hote pare). Na pele None."""
    for fname in ("[Gmail]/Spam", "Spam"):
        try:
            if mail.select(fname, readonly=True)[0] == 'OK':
                return fname
        except Exception:
            pass
    return None

def _select_view_folder(mail, folder_req):
    """'inbox' / 'spam' -> select kore folder-er nam dey. Na pele None."""
    if folder_req == 'inbox':
        return 'inbox' if mail.select('inbox', readonly=True)[0] == 'OK' else None
    return _spam_folder(mail)

def _fetch_msg(mail, uid, nbytes):
    """(email message, Gmail-e pouchanor epoch) -- BODY.PEEK, tai email \"read\" hoy na."""
    _, md = mail.uid('fetch', uid, '(INTERNALDATE BODY.PEEK[]<0.%d>)' % nbytes)
    msg, ts = None, 0
    for part in md or []:
        if isinstance(part, tuple) and msg is None:
            msg = email.message_from_bytes(part[1])
    try:
        raw = b" ".join((p[0] if isinstance(p, tuple) else p) for p in (md or []) if isinstance(p, (bytes, tuple))).decode("ascii", "ignore")
        m = re.search(r'INTERNALDATE "([^"]+)"', raw)
        if m:
            ts = datetime.strptime(m.group(1).strip(), "%d-%b-%Y %H:%M:%S %z").timestamp()
    except Exception:
        ts = 0
    return msg, ts

def _tidy_text(t):
    t = t.translate(_ZW).replace("\r\n", "\n").replace("\r", "\n")
    t = re.sub(r"[ \t\u00a0]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()

def _mail_display_text(msg):
    """Pora-r jonno email-er text. HTML-only email-e link-er thikana hariye jay, tai \"text <url>\" hishebe rakhi."""
    plain, html_body = "", ""
    for part in (msg.walk() if msg.is_multipart() else [msg]):
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html") or part.get_filename():
            continue
        try:
            d = _decode_part(part)
        except Exception:
            continue
        if not d:
            continue
        if ctype == "text/plain" and not plain:
            plain = d
        elif ctype == "text/html" and not html_body:
            html_body = d
    if len(plain.strip()) >= 40 or not html_body.strip():
        return plain
    def repl(m):
        url = html_lib.unescape(m.group(1)).strip()
        text = _clean_anchor(m.group(2))
        if not url.lower().startswith(("https://", "http://")) or len(url) > 2000:
            return text
        return (text + " " if text else "") + "\u27e8" + url + "\u27e9"   # < > dile html_to_text muche felto
    t = html_to_text(_A_TAG.sub(repl, html_body))
    return t.replace("\u27e8", "<").replace("\u27e9", ">")

@app.route('/api/latest-mail', methods=['POST'])
def latest_mail():
    """Ekta Gmail-er shesh email (sender, subject, shomoy, SPF/DKIM, text) -- card-er envelope button-er jonno."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    email_in = str(_json_body().get('email', '')).strip().lower()
    acc = next((x for x in load_accounts() if str(x.get('email', '')).lower() == email_in), None)
    if not acc:
        return jsonify({"error": "Account not found"}), 404
    mail = None
    try:
        mail = _imap_login(acc)
        body_in = _json_body()
        folder_req = str(body_in.get('folder', '')).strip().lower()
        uid_req = str(body_in.get('uid', '')).strip()
        if folder_req or uid_req:
            # List theke nirdishto ekta email (Inbox / Spam)
            if folder_req not in ('inbox', 'spam') or not re.fullmatch(r'\d{1,12}', uid_req):
                return jsonify({"error": "Bad request"}), 400
            fname = _select_view_folder(mail, folder_req)
            if not fname:
                return jsonify({"error": "Could not read the email"}), 404
            label, uid, ts = folder_req.upper(), uid_req.encode(), 0
        else:
            cands = []                                      # (samoy, label, folder, uid)
            r = _last_in_folder(mail, "inbox")
            if r:
                cands.append((r[1], "INBOX", "inbox", r[0]))
            for fname in ("[Gmail]/Spam", "Spam"):
                try:
                    r = _last_in_folder(mail, fname)
                except Exception:
                    r = None
                if r:
                    cands.append((r[1], "SPAM", fname, r[0]))
                    break
            if not cands:
                return jsonify({"found": False})
            ts, label, fname, uid = max(cands, key=lambda c: c[0])
            mail.select(fname, readonly=True)

        msg, ts_fetched = _fetch_msg(mail, uid, MAIL_FETCH_BYTES)
        if not ts:
            ts = ts_fetched
        if msg is None:
            return jsonify({"error": "Could not read the email"}), 502

        subject = decode_hdr(msg.get("Subject"), "(No subject)")
        name, addr = parseaddr(decode_hdr(msg.get("From"), ""))
        received = ts
        if not received:                                    # INTERNALDATE na pele Date header
            try:
                received = parsedate_to_datetime(msg.get("Date")).timestamp()
            except Exception:
                received = time.time()
        shown = datetime.fromtimestamp(received, ZoneInfo("Asia/Dhaka")).strftime("%d %b %Y, %I:%M %p")

        body = _tidy_text(_mail_display_text(msg))
        code, code_score = None, 0                           # email-e code thakle alada kore dekhanor jonno
        for t in (get_email_texts(msg) or [""]):
            c, sc = extract_otp_scored(subject + "\n" + t)
            if c != "Code not found":
                code, code_score = c, sc
                break
        truncated = len(body) > MAIL_VIEW_MAX_CHARS
        if truncated:
            body = body[:MAIL_VIEW_MAX_CHARS]

        attachments = []
        for p in msg.walk():
            fn = p.get_filename()
            if fn:
                attachments.append(decode_hdr(fn)[:80])

        auth = check_email_auth(msg)
        return jsonify({
            "found": True,
            "folder": label,
            "subject": subject,
            "from_name": name,
            "from_addr": addr,
            "sender_domain": site_domain(addr),             # link-er domain-er sathe milanor jonno ("" hole milabo na)
            "code": code,
            "code_confidence": "high" if code_score >= CONF_HIGH_SCORE else "low",
            "time": shown,
            "timestamp": received,
            "body": body,
            "truncated": truncated,
            "attachments": attachments[:5],
            "auth": {"status": auth["status"], "spf": auth.get("spf"), "dkim": auth.get("dkim"), "dmarc": auth.get("dmarc")},
            "auth_fail": auth["status"] == "fail",
            "auth_detail": ", ".join(auth.get("reasons", [])),
        })
    except Exception as e:
        print(f"[LATEST-MAIL] {acc['email']}: {type(e).__name__}")
        return jsonify({"error": _error_reason(e)}), 502
    finally:
        try:
            if mail is not None:
                mail.logout()
        except Exception:
            pass

# ======================= Latest email popup: Inbox / Spam-er shesh 3 ta email =======================
MAIL_LIST_COUNT = 3
MAIL_LIST_FETCH_BYTES = 60000    # list-e shudhu sender/subject/code lage, tai shuru-r ongsho-i jothesto

@app.route('/api/mail-list', methods=['POST'])
def mail_list():
    """Inbox ba Spam-er shesh 3 ta email-er shongkhipto talika (notun age)."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    data_in = _json_body()
    email_in = str(data_in.get('email', '')).strip().lower()
    folder_req = str(data_in.get('folder', '')).strip().lower()
    if folder_req not in ('inbox', 'spam'):
        return jsonify({"error": "Bad request"}), 400
    acc = next((x for x in load_accounts() if str(x.get('email', '')).lower() == email_in), None)
    if not acc:
        return jsonify({"error": "Account not found"}), 404
    mail = None
    try:
        mail = _imap_login(acc)
        items = []
        fname = _select_view_folder(mail, folder_req)
        if fname:
            status, data = mail.uid('search', None, 'ALL')
            uids = data[0].split()[-MAIL_LIST_COUNT:] if status == 'OK' and data and data[0] else []
            for uid in reversed(uids):                      # notun age
                try:
                    msg, ts = _fetch_msg(mail, uid, MAIL_LIST_FETCH_BYTES)
                except Exception:
                    continue
                if msg is None:
                    continue
                subject = decode_hdr(msg.get("Subject"), "(No subject)")
                name, addr = parseaddr(decode_hdr(msg.get("From"), ""))
                if not ts:
                    try:
                        ts = parsedate_to_datetime(msg.get("Date")).timestamp()
                    except Exception:
                        ts = time.time()
                code = None
                try:
                    for t in (get_email_texts(msg) or [""]):
                        c, _sc = extract_otp_scored(subject + "\n" + t)
                        if c != "Code not found":
                            code = c
                            break
                    auth = check_email_auth(msg)
                except Exception:
                    auth = {"status": "unknown"}
                bad = auth.get("status") == "fail"
                items.append({
                    "uid": uid.decode(),
                    "from_name": name,
                    "from_addr": addr,
                    "subject": subject,
                    "timestamp": ts,
                    "time": datetime.fromtimestamp(ts, ZoneInfo("Asia/Dhaka")).strftime("%d %b, %I:%M %p"),
                    "code": None if bad else code,           # sondehojonok email-er code dekhai na
                    "auth_fail": bad,
                })
        return jsonify({"folder": folder_req.upper(), "items": items})
    except Exception as e:
        print(f"[MAIL-LIST] {acc['email']}: {type(e).__name__}")
        return jsonify({"error": _error_reason(e)}), 502
    finally:
        try:
            if mail is not None:
                mail.logout()
        except Exception:
            pass

# ======================= Email search: header-only, readonly =======================
@app.route('/api/mail-search', methods=['POST'])
def mail_search():
    """Inbox / Spam-e sender ba subject diye purono email khuje (shudhu header fetch)."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not _rate_ok("mail-search", 20, 60):
        return jsonify({"error": "Too many searches. Please wait a minute and try again."}), 429

    data_in = _json_body()
    email_in = str(data_in.get('email', '')).strip().lower()
    query = re.sub(r"[\x00-\x1f\x7f]", "", str(data_in.get('query', ''))).strip()
    folder_req = str(data_in.get('folder', '')).strip().lower()
    if folder_req not in ('inbox', 'spam') or not query or len(query) > 60:
        return jsonify({"error": "Enter a search term (up to 60 characters)."}), 400

    acc = next((x for x in load_accounts() if str(x.get('email', '')).lower() == email_in), None)
    if not acc:
        return jsonify({"error": "Account not found"}), 404

    mail = None
    try:
        mail = _imap_login(acc)
        fname = _select_view_folder(mail, folder_req)
        items = []
        if fname:
            if any(ord(ch) > 127 for ch in query):
                # imaplib defaults to ASCII. Gmail supports UTF8=ACCEPT for X-GM-RAW.
                try:
                    mail.enable('UTF8=ACCEPT')
                except Exception:
                    pass
                mail._encoding = 'utf-8'
                # Replace IMAP/Gmail query delimiters from user input before building raw query.
                safe_query = query.replace('\\', ' ').replace('"', ' ')
                raw_query = '{from:(' + safe_query + ') subject:(' + safe_query + ')}'
                status, data = mail.uid('search', None, 'X-GM-RAW', '"' + raw_query + '"')
            else:
                quoted = '"' + query + '"'
                status, data = mail.uid('search', None, 'OR', 'FROM', quoted, 'SUBJECT', quoted)

            uids = data[0].split()[-15:] if status == 'OK' and data and data[0] else []
            for uid in reversed(uids):
                try:
                    fetch_status, md = mail.uid(
                        'fetch', uid,
                        '(INTERNALDATE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])'
                    )
                    if fetch_status != 'OK':
                        continue
                    msg = None
                    ts = 0
                    raw_meta = b' '.join(
                        (part[0] if isinstance(part, tuple) else part)
                        for part in (md or []) if isinstance(part, (bytes, tuple))
                    ).decode('ascii', 'ignore')
                    m = re.search(r'INTERNALDATE "([^"]+)"', raw_meta)
                    if m:
                        try:
                            ts = datetime.strptime(m.group(1).strip(), "%d-%b-%Y %H:%M:%S %z").timestamp()
                        except Exception:
                            ts = 0
                    for part in md or []:
                        if isinstance(part, tuple) and len(part) > 1:
                            msg = email.message_from_bytes(part[1])
                            break
                    if msg is None:
                        continue
                    subject = decode_hdr(msg.get("Subject"), "(No subject)")
                    from_name, from_addr = parseaddr(decode_hdr(msg.get("From"), ""))
                    if not ts:
                        try:
                            ts = parsedate_to_datetime(msg.get("Date")).timestamp()
                        except Exception:
                            ts = time.time()
                    items.append({
                        "uid": uid.decode() if isinstance(uid, bytes) else str(uid),
                        "from_name": from_name,
                        "from_addr": from_addr,
                        "subject": subject,
                        "timestamp": ts,
                        "time": datetime.fromtimestamp(ts, ZoneInfo("Asia/Dhaka")).strftime("%d %b, %I:%M %p"),
                    })
                except Exception:
                    continue
        return _no_store(jsonify({"folder": folder_req.upper(), "items": items}))
    except Exception as e:
        print(f"[MAIL-SEARCH] {acc['email']}: {type(e).__name__}")
        return jsonify({"error": _error_reason(e)}), 502
    finally:
        try:
            if mail is not None:
                mail.logout()
        except Exception:
            pass

# ======================= 2FA (Authenticator / TOTP) =======================
# Gmail-er "Authenticator app" 2FA secret. Secret MongoDB-te shudhu ENCRYPTED obosthay thake (Fernet/AES).
# Chabi (TOTP_ENC_KEY) shudhu Render-er Environment-e thake -- code ba database-e na.
# Browser-e secret kokhono ferot jay na; browser shudhu 6 ongker code pay.
# Chabi baniye nite:  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
try:
    from cryptography.fernet import Fernet, InvalidToken
except Exception:                      # install na thakle shudhu 2FA bondho, baki app thik cholbe
    Fernet = None
    InvalidToken = Exception

TOTP_ENC_KEY = os.environ.get("TOTP_ENC_KEY", "").strip()
_totp_fernet = None
if not TOTP_ENC_KEY:
    print("WARNING: TOTP_ENC_KEY set kora nai! 2FA (Authenticator) feature bondho thakbe.")
elif Fernet is None:
    print("WARNING: 'cryptography' install nai! 2FA feature bondho thakbe.")
else:
    try:
        _totp_fernet = Fernet(TOTP_ENC_KEY.encode())
    except Exception:
        print("WARNING: TOTP_ENC_KEY thik nai (Fernet key hote hobe). 2FA feature bondho thakbe.")

# ======================= Gmail App Password encryption (database-e) =======================
# App Password database-e plaintext na, "enc1:..." hishebe thake (TOTP_ENC_KEY diye Fernet/AES).
# Email-o bhitore bandha thake, tai ek account-er password onno account-e ulte-palte boshale kaj korbe na.
# TOTP_ENC_KEY na thakle age-r moto plaintext-e thake (app bondho hoy na). Chabi hariye felle login hobe na -- chabi safe rakho.
_PW_PREFIX = "enc1:"

def pw_encrypt(email_addr, plain):
    if _totp_fernet is None or not plain:
        return plain
    blob = json.dumps({"e": str(email_addr or "").lower(), "p": plain}).encode()
    return _PW_PREFIX + _totp_fernet.encrypt(blob).decode()

def pw_decrypt(email_addr, stored):
    """Encrypted hole plaintext ferot dey. Plaintext (purono) hole jemon ache temon. Pore na gele "" (login fail hobe)."""
    if not isinstance(stored, str) or not stored.startswith(_PW_PREFIX):
        return stored
    if _totp_fernet is None:
        print("[SEC] App Password encrypted kintu TOTP_ENC_KEY nai -- decrypt kora gelo na")
        return ""
    try:
        d = json.loads(_totp_fernet.decrypt(stored[len(_PW_PREFIX):].encode()).decode())
        if d.get("e") != str(email_addr or "").lower():
            raise ValueError("mismatch")
        return d["p"]
    except Exception as e:
        print(f"[SEC] App Password decrypt hoyni ({type(e).__name__}) -- TOTP_ENC_KEY age-r motoi ache to?")
        return ""

def ensure_accounts_unique_index():
    """accounts.email unique -- duto request ekshathe ashleo ekoi Gmail duibar dhukbe na.
    Database-e age-i duplicate thakle index banano jay na: tokhon shudhu warning dei, app cholte thake."""
    if accounts_collection is None:
        return
    try:
        dups = [d["_id"] for d in accounts_collection.aggregate([
            {"$group": {"_id": "$email", "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}}])]
        if dups:
            print(f"[DB] accounts-e duplicate email ache ({len(dups)} ta), unique index banano holo na. Age duplicate muchhe felo.")
            return
        accounts_collection.create_index("email", unique=True, name="email_unique")
    except Exception as e:
        print(f"[DB] unique index error: {type(e).__name__}")

def migrate_account_passwords():
    """Purono plaintext App Password gulo ekbar encrypt kore felbe (kichu bodlay na, shudhu database-er value)."""
    if accounts_collection is None or _totp_fernet is None:
        return
    try:
        n = 0
        for d in accounts_collection.find({}, {"email": 1, "password": 1}):
            pw, em = d.get("password"), d.get("email")
            if em and isinstance(pw, str) and pw and not pw.startswith(_PW_PREFIX):
                r = accounts_collection.update_one({"_id": d["_id"], "password": pw},
                                                   {"$set": {"password": pw_encrypt(em, pw)}})
                n += r.modified_count
        if n:
            print(f"[SEC] {n} ta App Password encrypt kora holo")
    except Exception as e:
        print(f"[SEC] password migrate error: {type(e).__name__}")

_TOTP_ALGOS = {"SHA1": hashlib.sha1, "SHA256": hashlib.sha256, "SHA512": hashlib.sha512}

def parse_totp_input(raw):
    """Base32 secret ba otpauth://totp/... link theke {secret, digits, period, algo, issuer}. Vul hole ValueError."""
    raw = str(raw or "").strip()
    if not raw or len(raw) > 2000:
        raise ValueError("Paste the secret key or the otpauth:// link")
    digits, period, algo, issuer, secret = 6, 30, "SHA1", "", raw
    if raw.lower().startswith("otpauth://"):
        u = urlparse(raw)
        if u.netloc.lower() != "totp":
            raise ValueError("Only time-based (TOTP) links are supported")
        q = {k.lower(): v[0] for k, v in parse_qs(u.query).items() if v}
        secret = q.get("secret", "")
        algo = q.get("algorithm", "SHA1").upper()
        try:
            digits = int(q.get("digits", 6))
            period = int(q.get("period", 30))
        except ValueError:
            raise ValueError("The link has wrong digits/period values")
        issuer = (q.get("issuer") or unquote(u.path.lstrip("/")).split(":")[0])[:60]
    secret = re.sub(r"[\s\-]", "", secret).rstrip("=").upper()
    if algo not in _TOTP_ALGOS:
        raise ValueError("Unsupported algorithm")
    if digits not in (6, 7, 8) or not (15 <= period <= 120):
        raise ValueError("Unsupported digits/period")
    if not re.fullmatch(r"[A-Z2-7]{16,128}", secret):
        raise ValueError("The secret key looks wrong (use letters A-Z and digits 2-7, at least 16 characters)")
    return {"secret": secret, "digits": digits, "period": period, "algo": algo, "issuer": issuer}

def totp_at(secret_b32, digits, period, algo, t):
    """RFC 6238. (code, bakI sekend) dey."""
    key = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    mac = hmac.new(key, struct.pack(">Q", int(t // period)), _TOTP_ALGOS[algo]).digest()
    off = mac[-1] & 0x0F
    num = struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(num % (10 ** digits)).zfill(digits), period - int(t % period)

def totp_window(secret_b32, digits, period, algo, t):
    """Ekhonkar code + porer code + thik (millisecond) baki somoy. Browser porer code age-i pay,
    tai somoy sesh hoyei network-er opekkha chhara notun code dekhate pare."""
    code, left = totp_at(secret_b32, digits, period, algo, t)
    nxt, _ = totp_at(secret_b32, digits, period, algo, (int(t // period) + 1) * period)
    ms = max(1, int(round((period - (t % period)) * 1000)))
    return {"code": code, "next_code": nxt, "remaining": left, "remaining_ms": ms}

_rl_hits = {}
_rl_lock = threading.Lock()
def _rate_ok(name, limit, window):
    """Chhoto in-memory rate limit (IP + name). limit-er beshi hole False."""
    now = time.time()
    key = f"{request.remote_addr}:{name}"
    with _rl_lock:
        hits = [x for x in _rl_hits.get(key, []) if now - x < window]
        ok = len(hits) < limit
        if ok:
            hits.append(now)
        _rl_hits[key] = hits
        if len(_rl_hits) > 2000:
            for k in [k for k, v in _rl_hits.items() if not v or now - v[-1] > window]:
                _rl_hits.pop(k, None)
    return ok

def _totp_ready():
    return _totp_fernet is not None and totp_collection is not None

def _totp_off():
    return jsonify({"error": "2FA is not set up on the server (TOTP_ENC_KEY missing)"}), 503

def _no_store(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp

def _settings_pw_check(data):
    """Prottek bar settings password jachai kore (session unlock-er upor nirvor kore na).
    Thik hole None, nahole (response, status) ferot dey. Vul-er hishab 'settings' bucket-e jay."""
    secs = lock_remaining('settings')
    if secs:
        return locked_response(secs)
    pw = str((data or {}).get('password', '')).strip()
    if pw and pw_equal(pw, SETTINGS_PASSWORD):
        clear_fails('settings')
        return None
    if not pw:
        return jsonify({"error": "Settings password required", "need_password": True}), 403
    return wrong_password_response('settings', "Incorrect password")

@app.route('/api/totp/status')
def totp_status():
    """Kon kon Gmail-er 2FA secret jora ache (shudhu email-er talika, secret na)."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not _totp_ready():
        return _no_store(jsonify({"enabled": False, "emails": []}))
    try:
        docs = list(totp_collection.find({}, {"_id": 0, "email": 1, "bk_n": 1, "bk_left": 1}))
        emails = [d["email"] for d in docs]
        bk = {d["email"]: [int(d.get("bk_n") or 0), int(d.get("bk_left") or 0)] for d in docs if d.get("bk_n")}
    except Exception as e:
        print(f"[TOTP] status: {type(e).__name__}")
        return jsonify({"error": "Could not load 2FA list"}), 500
    return _no_store(jsonify({"enabled": True, "emails": emails, "bk": bk}))

@app.route('/api/totp/add', methods=['POST'])
def totp_add():
    """Ekta Gmail-er 2FA secret (key / otpauth link) encrypt kore rakhe. Settings unlock lagbe."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not session.get('settings_unlocked'):
        return jsonify({"error": "Settings locked. Unlock first."}), 403
    if not _totp_ready():
        return _totp_off()
    if not _rate_ok("totp-add", 10, 60):
        return jsonify({"error": "Too many tries. Wait a minute."}), 429
    data = _json_body()
    email_in = str(data.get('email', '')).strip().lower()
    try:
        already = totp_collection.find_one({"email": email_in}, {"_id": 1}) is not None
    except Exception as e:
        print(f"[TOTP] add-check: {type(e).__name__}")
        return jsonify({"error": "Could not save. Try again."}), 500
    if already:                                   # purono key bodlano -> ei request-ei password lagbe
        bad = _settings_pw_check(data)
        if bad is not None:
            return bad
    if not any(str(x.get('email', '')).lower() == email_in for x in load_accounts()):
        return jsonify({"error": "Account not found"}), 404
    try:
        p = parse_totp_input(data.get('secret'))
        win = totp_window(p["secret"], p["digits"], p["period"], p["algo"], time.time())
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception:
        return jsonify({"error": "The secret key looks wrong"}), 400
    blob = _totp_fernet.encrypt(json.dumps({"e": email_in, "s": p["secret"]}).encode()).decode()
    try:
        totp_collection.update_one(
            {"email": email_in},
            {"$set": {"email": email_in, "secret_enc": blob, "digits": p["digits"], "period": p["period"],
                      "algo": p["algo"], "issuer": p["issuer"], "updated_at": datetime.now()},
             "$setOnInsert": {"created_at": datetime.now()}},
            upsert=True)
    except Exception as e:
        print(f"[TOTP] add: {type(e).__name__}")
        return jsonify({"error": "Could not save. Try again."}), 500
    # Prothom code sathe-i dei, jate Google-er "Verify" ghor-e sathe sathe bosano jay
    return _no_store(jsonify(dict(win, message="2FA added",
                                  period=p["period"], digits=p["digits"])))

@app.route('/api/totp/code', methods=['POST'])
def totp_code():
    """Ekta Gmail-er ekhonkar 2FA code. Secret kokhono ferot dey na."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not _totp_ready():
        return _totp_off()
    if not _rate_ok("totp-code", 60, 60):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    email_in = str(_json_body().get('email', '')).strip().lower()
    try:
        doc = totp_collection.find_one({"email": email_in}, {"_id": 0})
    except Exception as e:
        print(f"[TOTP] code: {type(e).__name__}")
        return jsonify({"error": "Could not load 2FA. Try again."}), 500
    if not doc:
        return jsonify({"error": "No 2FA set for this Gmail", "not_set": True}), 404
    try:
        plain = json.loads(_totp_fernet.decrypt(doc["secret_enc"].encode()).decode())
        if plain.get("e") != email_in:                    # onno account-er secret ulte-palte rakha hole code dei na
            raise ValueError("mismatch")
        now = time.time()
        win = totp_window(plain["s"], doc["digits"], doc["period"], doc["algo"], now)
    except Exception:
        return jsonify({"error": "Could not read the saved 2FA key (is TOTP_ENC_KEY the same as before?)"}), 500
    return _no_store(jsonify(dict(win, period=doc["period"],
                                  digits=doc["digits"], issuer=doc.get("issuer", ""),
                                  server_time=int(now))))

@app.route('/api/totp/delete', methods=['POST'])
def totp_delete():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not session.get('settings_unlocked'):
        return jsonify({"error": "Settings locked. Unlock first."}), 403
    if totp_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    bad = _settings_pw_check(_json_body())   # session unlock thakleo password lagbe
    if bad is not None:
        return bad
    email_in = str(_json_body().get('email', '')).strip().lower()
    try:
        r = totp_collection.delete_one({"email": email_in})
    except Exception as e:
        print(f"[TOTP] delete: {type(e).__name__}")
        return jsonify({"error": "Could not remove. Try again."}), 500
    if r.deleted_count == 0:
        return jsonify({"error": "No 2FA set for this Gmail"}), 404
    return jsonify({"message": "2FA removed"})

# ---------------- 2FA Services (social media / website / app -- Gmail chhara) ----------------
def _svc_ready():
    return _totp_fernet is not None and svc_collection is not None

def _svc_clean(data):
    name = re.sub(r"\s+", " ", str(data.get('name', ''))).strip()
    label = re.sub(r"\s+", " ", str(data.get('label', ''))).strip()
    if not name:
        raise ValueError("Enter the service name")
    if len(name) > 40:
        raise ValueError("Service name is too long (max 40)")
    if len(label) > 60:
        raise ValueError("Account name is too long (max 60)")
    return name, label

def _svc_public(doc, now):
    """Ekta service-er ekhonkar code. Secret kokhono ferot dey na."""
    out = {"id": doc["sid"], "name": doc.get("name", ""), "label": doc.get("label", ""),
           "period": doc.get("period", 30), "digits": doc.get("digits", 6),
           "pinned": bool(doc.get("pinned")), "bk_n": int(doc.get("bk_n") or 0), "bk_left": int(doc.get("bk_left") or 0)}
    try:
        plain = json.loads(_totp_fernet.decrypt(doc["secret_enc"].encode()).decode())
        if plain.get("i") != doc["sid"]:                  # onno service-er secret ulte-palte rakha hole code dei na
            raise ValueError("mismatch")
        out.update(totp_window(plain["s"], doc["digits"], doc["period"], doc["algo"], now))
    except Exception:
        out.update({"code": "", "remaining": out["period"], "unreadable": True})
    return out

@app.route('/api/svc/list')
def svc_list():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not _svc_ready():
        return _totp_off()
    if not _rate_ok("svc-list", 120, 60):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    try:
        docs = list(svc_collection.find({}, {"_id": 0}))
    except Exception as e:
        print(f"[SVC] list: {type(e).__name__}")
        return jsonify({"error": "Could not load services. Try again."}), 500
    docs.sort(key=lambda d: (not d.get("pinned"), str(d.get("name", "")).lower(), d.get("created_at") or datetime.min))
    now = time.time()
    return _no_store(jsonify({"services": [_svc_public(d, now) for d in docs], "server_time": int(now)}))

@app.route('/api/svc/add', methods=['POST'])
def svc_add():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not _svc_ready():
        return _totp_off()
    if not _rate_ok("svc-add", 15, 60):
        return jsonify({"error": "Too many tries. Wait a minute."}), 429
    data = _json_body()
    bad = _settings_pw_check(data)                          # prottek bar settings password lagbe
    if bad is not None:
        return bad
    try:
        name, label = _svc_clean(data)
        p = parse_totp_input(data.get('secret'))
        totp_at(p["secret"], p["digits"], p["period"], p["algo"], time.time())
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception:
        return jsonify({"error": "The secret key looks wrong"}), 400
    try:
        if svc_collection.count_documents({}) >= 500:
            return jsonify({"error": "Too many services saved (max 500)"}), 400
        sid = uuid.uuid4().hex
        blob = _totp_fernet.encrypt(json.dumps({"i": sid, "s": p["secret"]}).encode()).decode()
        now_dt = datetime.now()
        svc_collection.insert_one({"sid": sid, "name": name, "label": label, "secret_enc": blob,
                                   "digits": p["digits"], "period": p["period"], "algo": p["algo"],
                                   "issuer": p["issuer"], "created_at": now_dt, "updated_at": now_dt})
    except Exception as e:
        print(f"[SVC] add: {type(e).__name__}")
        return jsonify({"error": "Could not save. Try again."}), 500
    return _no_store(jsonify({"message": "Service added", "id": sid}))

@app.route('/api/svc/update', methods=['POST'])
def svc_update():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not _svc_ready():
        return _totp_off()
    if not _rate_ok("svc-update", 20, 60):
        return jsonify({"error": "Too many tries. Wait a minute."}), 429
    data = _json_body()
    bad = _settings_pw_check(data)
    if bad is not None:
        return bad
    sid = str(data.get('id', '')).strip()
    try:
        doc = svc_collection.find_one({"sid": sid}, {"_id": 0, "sid": 1})
    except Exception as e:
        print(f"[SVC] update-find: {type(e).__name__}")
        return jsonify({"error": "Could not save. Try again."}), 500
    if not doc:
        return jsonify({"error": "Service not found"}), 404
    new_secret = str(data.get('secret', '')).strip()
    fields = {"updated_at": datetime.now()}
    try:
        fields["name"], fields["label"] = _svc_clean(data)
        if new_secret:                                      # khali thakle purono key-i thake
            p = parse_totp_input(new_secret)
            totp_at(p["secret"], p["digits"], p["period"], p["algo"], time.time())
            fields.update({"secret_enc": _totp_fernet.encrypt(json.dumps({"i": sid, "s": p["secret"]}).encode()).decode(),
                           "digits": p["digits"], "period": p["period"], "algo": p["algo"], "issuer": p["issuer"]})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception:
        return jsonify({"error": "The secret key looks wrong"}), 400
    try:
        svc_collection.update_one({"sid": sid}, {"$set": fields})
    except Exception as e:
        print(f"[SVC] update: {type(e).__name__}")
        return jsonify({"error": "Could not save. Try again."}), 500
    return _no_store(jsonify({"message": "Service updated"}))

@app.route('/api/svc/pin', methods=['POST'])
def svc_pin():
    """Service-ke list-er upore pin / unpin. Secret na, tai password lage na (Gmail pin-er moto)."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if svc_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    if not _rate_ok("svc-pin", 60, 60):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    data = _json_body()
    sid = str(data.get('id', '')).strip()
    pinned = bool(data.get('pinned'))
    try:
        r = svc_collection.update_one({"sid": sid}, {"$set": {"pinned": pinned}})
    except Exception as e:
        print(f"[SVC] pin: {type(e).__name__}")
        return jsonify({"error": "Could not save pin. Try again."}), 500
    if r.matched_count == 0:
        return jsonify({"error": "Service not found"}), 404
    return _no_store(jsonify({"pinned": pinned}))

@app.route('/api/svc/delete', methods=['POST'])
def svc_delete():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if svc_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    data = _json_body()
    bad = _settings_pw_check(data)
    if bad is not None:
        return bad
    sid = str(data.get('id', '')).strip()
    try:
        r = svc_collection.delete_one({"sid": sid})
    except Exception as e:
        print(f"[SVC] delete: {type(e).__name__}")
        return jsonify({"error": "Could not remove. Try again."}), 500
    if r.deleted_count == 0:
        return jsonify({"error": "Service not found"}), 404
    return jsonify({"message": "Service removed"})

# ======================= 2FA backup (recovery) codes: 2FA Services + Gmail 2FA =======================
# Recovery code gulo encrypted obosthay thake (TOTP_ENC_KEY diye). Dekhte hole settings password lage.
# id "gm:email" = Gmail-er 2FA, nahole 2FA Service-er id.
BK_MAX_CODES = 20
BK_OPEN_SECONDS = 150

def _bk_target(raw):
    """(collection, query, bound-key-name, bound-value, normal-id) ferot dey. Na pele None."""
    sid = str(raw or "").strip()
    if _totp_fernet is None:
        return None
    if sid.startswith("gm:"):
        em = sid[3:].strip().lower()
        if em and totp_collection is not None:
            return totp_collection, {"email": em}, "e", em, "gm:" + em
        return None
    if sid and svc_collection is not None:
        return svc_collection, {"sid": sid}, "i", sid, sid
    return None

def _bk_parse(text):
    codes = []
    for part in re.split(r"[\n,;]+", str(text or "")):
        c = re.sub(r"[\x00-\x1f\x7f]", "", part)
        c = re.sub(r"\s+", " ", c).strip()
        if not c:
            continue
        if len(c) > 40:
            raise ValueError("A code is too long (max 40 characters)")
        if c not in codes:
            codes.append(c)
    if len(codes) > BK_MAX_CODES:
        raise ValueError("Too many codes (max 20)")
    return codes

def _bk_read(doc, kn, kv):
    blob = doc.get("bk_enc")
    if not blob:
        return []
    plain = json.loads(_totp_fernet.decrypt(blob.encode()).decode())
    if plain.get(kn) != kv:
        raise ValueError("mismatch")
    return [{"v": str(c.get("v", "")), "u": bool(c.get("u"))} for c in plain.get("c", []) if isinstance(c, dict)]

def _bk_blob(kn, kv, items):
    return _totp_fernet.encrypt(json.dumps({kn: kv, "c": items}).encode()).decode()

@app.route('/api/svc/bk/get', methods=['POST'])
def svc_bk_get():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if _totp_fernet is None:
        return _totp_off()
    if not _rate_ok("svc-bk-get", 30, 60):
        return jsonify({"error": "Too many tries. Wait a minute."}), 429
    data = _json_body()
    bad = _settings_pw_check(data)
    if bad is not None:
        return bad
    t = _bk_target(data.get('id'))
    if t is None:
        return jsonify({"error": "Not found"}), 404
    coll, query, kn, kv, nid = t
    try:
        doc = coll.find_one(query, {"_id": 0})
    except Exception as e:
        print(f"[BK] get: {type(e).__name__}")
        return jsonify({"error": "Could not load. Try again."}), 500
    if not doc:
        return jsonify({"error": "Not found"}), 404
    try:
        items = _bk_read(doc, kn, kv)
    except Exception:
        return jsonify({"error": "Could not read the saved codes (is TOTP_ENC_KEY the same as before?)"}), 500
    session['bk_ok_at'] = time.time()
    session['bk_ok_sid'] = nid
    return _no_store(jsonify({"codes": items}))

@app.route('/api/svc/bk/use', methods=['POST'])
def svc_bk_use():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if _totp_fernet is None:
        return _totp_off()
    data = _json_body()
    t = _bk_target(data.get('id'))
    if t is None:
        return jsonify({"error": "Not found"}), 404
    coll, query, kn, kv, nid = t
    if session.get('bk_ok_sid') != nid or time.time() - float(session.get('bk_ok_at') or 0) > BK_OPEN_SECONDS:
        return jsonify({"error": "Locked. Open the codes again with the password.", "need_password": True}), 403
    try:
        idx = int(data.get('index'))
    except (TypeError, ValueError):
        return jsonify({"error": "Bad request"}), 400
    try:
        doc = coll.find_one(query, {"_id": 0})
        if not doc:
            return jsonify({"error": "Not found"}), 404
        items = _bk_read(doc, kn, kv)
        if not (0 <= idx < len(items)):
            return jsonify({"error": "Bad request"}), 400
        items[idx]["u"] = bool(data.get('used'))
        left = sum(1 for c in items if not c["u"])
        coll.update_one(query, {"$set": {"bk_enc": _bk_blob(kn, kv, items), "bk_left": left,
                                         "updated_at": datetime.now()}})
    except Exception as e:
        print(f"[BK] use: {type(e).__name__}")
        return jsonify({"error": "Could not save. Try again."}), 500
    return _no_store(jsonify({"left": left}))

@app.route('/api/svc/bk/set', methods=['POST'])
def svc_bk_set():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if _totp_fernet is None:
        return _totp_off()
    if not _rate_ok("svc-bk-set", 15, 60):
        return jsonify({"error": "Too many tries. Wait a minute."}), 429
    data = _json_body()
    bad = _settings_pw_check(data)
    if bad is not None:
        return bad
    t = _bk_target(data.get('id'))
    if t is None:
        return jsonify({"error": "Not found"}), 404
    coll, query, kn, kv, nid = t
    try:
        doc = coll.find_one(query, {"_id": 0})
    except Exception as e:
        print(f"[BK] set-find: {type(e).__name__}")
        return jsonify({"error": "Could not save. Try again."}), 500
    if not doc:
        return jsonify({"error": "Not found"}), 404
    try:
        codes = _bk_parse(data.get('codes'))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    try:
        if not codes:
            coll.update_one(query, {"$unset": {"bk_enc": ""},
                                    "$set": {"bk_n": 0, "bk_left": 0, "updated_at": datetime.now()}})
            return _no_store(jsonify({"n": 0, "left": 0}))
        try:
            used = {c["v"] for c in _bk_read(doc, kn, kv) if c["u"]}
        except Exception:
            used = set()
        items = [{"v": c, "u": c in used} for c in codes]
        left = sum(1 for c in items if not c["u"])
        coll.update_one(query, {"$set": {"bk_enc": _bk_blob(kn, kv, items), "bk_n": len(items),
                                         "bk_left": left, "updated_at": datetime.now()}})
    except Exception as e:
        print(f"[BK] set: {type(e).__name__}")
        return jsonify({"error": "Could not save. Try again."}), 500
    return _no_store(jsonify({"n": len(items), "left": left}))

# ======================= Browser extension API =======================
_ext_cache = {"t": 0.0, "items": []}
_ext_lock = threading.Lock()
EXT_CACHE_SECONDS = 8

def _ext_items(force=False):
    import concurrent.futures as cf
    with _ext_lock:
        if time.time() - _ext_cache["t"] < (3 if force else EXT_CACHE_SECONDS):
            return _ext_cache["items"]
        def one(a):
            r = []
            check_gmail(a, r)
            return r
        out = []
        accs = load_accounts()
        if accs:
            with cf.ThreadPoolExecutor(max_workers=5) as pool:
                for r in pool.map(one, accs):
                    out.extend(r)
        _ext_cache["items"] = out
        _ext_cache["t"] = time.time()
        return out

_ext_one_cache = {}

def _ext_items_for(addr, force=False):
    """শুধু ১টা Gmail স্ক্যান করে (সব অ্যাকাউন্ট নয়), তাই দ্রুত।"""
    hit = _ext_one_cache.get(addr)
    if hit and time.time() - hit[0] < (3 if force else EXT_CACHE_SECONDS):
        return hit[1]
    acc = next((a for a in load_accounts() if str(a.get("email", "")).lower() == addr), None)
    out = []
    if acc:
        check_gmail(acc, out)
    if len(_ext_one_cache) > 50:
        _ext_one_cache.clear()
    _ext_one_cache[addr] = (time.time(), out)
    return out

def _ext_match(host, domain, name):
    rd_ = site_domain(host)
    if not rd_:
        return False
    if domain and rd_ == domain:
        return True
    label = rd_.split(".")[0]
    slug = re.sub(r"[^a-z0-9]", "", str(name or "").lower())
    _EXT_ALIAS_V1 = {"meta": "facebook", "metaaccountsecurity": "facebook", "facebookmail": "facebook"}
    slug = _EXT_ALIAS_V1.get(slug, slug)
    if bool(slug) and slug == label:
        return True
    toks = [_EXT_ALIAS_V1.get(t, t) for t in re.findall(r"[a-z0-9]+", str(name or "").lower())]
    return label in toks  # EXT_TOK_V1

EXT_TOKEN_TTL = 24 * 3600     # extension-er chabi 24 ghonta

def _ext_sign(payload):
    key = hashlib.sha256(b"ext-token|" + SECRET_KEY.encode("utf-8")).digest()
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()

_ext_nonces = {}
_ext_nonce_lock = threading.Lock()

def _b64u_dec(v):
    v = str(v or "")
    return base64.urlsafe_b64decode(v + "=" * (-len(v) % 4))

def _b64u_enc(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")

def _ext_pub_ok(pub_b64):
    """P-256 public key (65 byte) thik ache kina."""
    try:
        from cryptography.hazmat.primitives.asymmetric import ec
        raw = _b64u_dec(pub_b64)
        if len(raw) != 65 or raw[0] != 4:
            return False
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
        return True
    except Exception:
        return False

def _ext_token_ok():
    """Token + ei laptop-er chabir soi (device binding). Dutoi thik hole True."""
    h = request.headers.get("Authorization", "")
    if not h.startswith("Bearer "):
        return False
    parts = h[7:].strip().split(".")
    if len(parts) != 4 or parts[0] != "ext":
        return False
    try:
        exp = int(parts[1])
    except ValueError:
        return False
    if exp < time.time():
        return False
    if not hmac.compare_digest(_ext_sign("ext.%d.%s" % (exp, parts[2])), parts[3]):
        return False
    try:
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        from cryptography.hazmat.primitives import hashes
        ts = int(request.headers.get("X-Ext-Ts", ""))
        nonce = request.headers.get("X-Ext-Nonce", "")
        sig = _b64u_dec(request.headers.get("X-Ext-Sig", ""))
        if abs(time.time() - ts) > 60 or not re.fullmatch(r"[0-9a-f]{16,64}", nonce) or len(sig) != 64:
            return False
        key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), _b64u_dec(parts[2]))
        data = ("%d.%s." % (ts, nonce)).encode("utf-8") + request.get_data()
        key.verify(encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")),
                   data, ec.ECDSA(hashes.SHA256()))
    except Exception:
        return False
    now = time.time()
    with _ext_nonce_lock:
        for k in [k for k, t in _ext_nonces.items() if now - t > 180]:
            _ext_nonces.pop(k, None)
        if nonce in _ext_nonces:
            return False
        _ext_nonces[nonce] = now
    return True

@app.route('/api/ext/login', methods=['POST'])
def ext_login():
    """Extension popup-er jonno 24 ghontar chabi. Master password lage; lockout dashboard login-er motoi."""
    if not MASTER_PASSWORD:
        return jsonify({"error": "Server not configured (MASTER_PASSWORD missing)"}), 503
    bucket = _login_bucket()
    secs = max(lock_remaining(bucket), lock_remaining('login-all'))
    if secs:
        return locked_response(secs)
    password = _json_body().get('password')
    if password and pw_equal(password, MASTER_PASSWORD):
        clear_fails(bucket)
        pub = str(_json_body().get('pub') or '')
        if not _ext_pub_ok(pub):
            return jsonify({"error": "Device key missing. Reinstall the latest extension."}), 400
        pub = _b64u_enc(_b64u_dec(pub))
        exp = int(time.time()) + EXT_TOKEN_TTL
        token = "ext.%d.%s.%s" % (exp, pub, _ext_sign("ext.%d.%s" % (exp, pub)))
        return _no_store(jsonify({"token": token, "expires_at": exp}))
    all_locked, _ = register_fail('login-all', LOGIN_GLOBAL_MAX)
    locked, left = register_fail(bucket)
    if locked or all_locked:
        return locked_response(locked or all_locked)
    return jsonify({"error": f"Wrong password! ({left} attempt(s) left)"}), 401

@app.route('/api/ext/code', methods=['POST'])
def ext_code():
    if not _ext_token_ok():
        return jsonify({"error": "Unauthorized Access"}), 401
    if not _rate_ok("ext-code", 40, 60):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    _b = _json_body()
    host = str(_b.get("host", "")).strip().lower()[:253]
    _mode = str(_b.get("mode", "full"))
    hint = str(_b.get("hint", "")).strip().lower()[:254]
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", hint):
        hint = ""
    _no_tfa = _mode in ("email", "refresh_email")
    if _mode in ("refresh", "refresh_email") and not _rate_ok("ext-refresh", 10, 60):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host):
        return jsonify({"error": "Bad host"}), 400
    try:
        items = [] if _mode == "tfa" else (_ext_items_for(hint, _mode in ("refresh", "refresh_email")) if hint else _ext_items(_mode in ("refresh", "refresh_email")))
    except Exception as e:
        print(f"[EXT] scan: {type(e).__name__}")
        return jsonify({"error": "Could not read the codes"}), 500
    now = time.time()
    best = None
    for it in items:
        if it.get("kind") != "code" or it.get("auth_fail") or (hint and str(it.get("email", "")).lower() != hint):
            continue
        if not _ext_match(host, it.get("domain", ""), it.get("service")):
            continue
        if best is None or it["timestamp"] > best["timestamp"]:
            best = it
    email_out = None
    if best:
        age = max(0, int(now - best["timestamp"]))
        ttl = int(best.get("ttl_seconds") or OTP_TTL_SECONDS)
        email_out = {"email": best["email"], "service": best.get("service") or best.get("sender"),
                     "code": best["code"], "age": age, "ttl": ttl, "expired": age >= ttl,
                     "confidence": best.get("confidence", "high")}
    tfa = []
    if _svc_ready() and not _no_tfa:
        try:
            for d in svc_collection.find({}, {"_id": 0}):
                if _ext_match(host, "", d.get("name")):
                    p = _svc_public(d, now)
                    if p.get("code"):
                        tfa.append({"id": p["id"], "name": p["name"], "label": p.get("label", ""),
                                    "code": p["code"], "remaining": p.get("remaining", 30),
                                    "remaining_ms": p.get("remaining_ms"), "next_code": p.get("next_code", ""),
                                    "period": p.get("period", 30)})
        except Exception as e:
            print(f"[EXT] svc: {type(e).__name__}")
    if _totp_ready() and not _no_tfa and _ext_match(host, "google.com", "Google"):
        try:
            for d in totp_collection.find({}, {"_id": 0}):
                em = str(d.get("email", "")).lower()
                if hint and em != hint:
                    continue
                try:
                    plain = json.loads(_totp_fernet.decrypt(d["secret_enc"].encode()).decode())
                    if plain.get("e") != em:
                        continue
                    w = totp_window(plain["s"], d["digits"], d["period"], d["algo"], now)
                except Exception:
                    continue
                tfa.append({"id": "gm:" + em, "name": "Google", "label": em, "code": w["code"],
                            "remaining": w["remaining"], "remaining_ms": w["remaining_ms"],
                            "next_code": w["next_code"], "period": d["period"]})
        except Exception as e:
            print(f"[EXT] gmail-2fa: {type(e).__name__}")
    return _no_store(jsonify({"email": email_out, "tfa": tfa, "ext_build": _ext_build_id()}))

def _ext_ver():
    """ext_ver_v1: chrome://extensions-e dekhano version = app-er VERSION (auto bare)."""
    v = str(APP_VERSION or "").strip()
    return v if re.fullmatch(r"\d+(\.\d+){0,3}", v) else "1.0.0"

def _ext_build_id():
    """upd_v1: extension file-er hash (10 char). File bodlale bodlay."""
    root = os.path.join(app.root_path, 'extension')
    h = hashlib.sha1()
    try:
        for name in sorted(os.listdir(root)):
            p = os.path.join(root, name)
            if os.path.isfile(p):
                h.update(name.encode("utf-8"))
                with open(p, "rb") as f:
                    h.update(f.read().replace(b"\r\n", b"\n"))
    except OSError:
        return ""
    return h.hexdigest()[:10]

def _build_ext_zip():
    """tg_ext_v1: extension-er ZIP (bytes). Folder na thakle None."""
    import io, zipfile
    root = os.path.join(app.root_path, 'extension')
    if not os.path.isdir(root):
        return None
    origin = ORIGIN.rstrip('/')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for name in sorted(os.listdir(root)):
            p = os.path.join(root, name)
            if not os.path.isfile(p):
                continue
            with open(p, 'r', encoding='utf-8') as f:
                txt = f.read().replace('@@ORIGIN@@', origin).replace('@@BUILD@@', _ext_build_id()).replace('@@VERSION@@', _ext_ver())
            z.writestr('otp-extension/' + name, txt)
        for icon in ('icon-192.png', 'icon-512.png'):
            ip = os.path.join(app.root_path, 'static', 'icons', icon)
            if os.path.isfile(ip):
                z.write(ip, 'otp-extension/icons/' + icon)
    return buf.getvalue()

def _tg_handle_ext():
    try:
        data = _build_ext_zip()
        if not data:
            _tg_reply("Extension files not found on the server.")
            return
        ok = _tg_send_file("otp-extension.zip", data,
                           "Extension v%s - unzip it, then Chrome > Extensions > Load unpacked" % APP_VERSION, auto_delete=True)
        if not ok:
            _tg_reply("Could not send the file. Try again.")
    except Exception as e:
        print("[TG-EXT] error: " + type(e).__name__)
        _tg_reply("Could not send the file. Try again.")

@app.route('/api/ext/files', methods=['POST'])
def ext_files():
    """ext_update_v1: extension nijer notun file ante pare (token + device-key lage)."""
    if not _ext_token_ok():
        return jsonify({"error": "Unauthorized Access"}), 401
    if not _rate_ok("ext-files", 10, 600):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    root = os.path.join(app.root_path, 'extension')
    if not os.path.isdir(root):
        return jsonify({"error": "Extension files not found"}), 404
    origin = ORIGIN.rstrip('/')
    build = _ext_build_id()
    files = {}
    try:
        for name in sorted(os.listdir(root)):
            p = os.path.join(root, name)
            if not os.path.isfile(p) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                continue
            with open(p, 'r', encoding='utf-8') as f:
                files[name] = f.read().replace('@@ORIGIN@@', origin).replace('@@BUILD@@', build).replace('@@VERSION@@', _ext_ver())
    except (OSError, UnicodeDecodeError):
        return jsonify({"error": "Could not read the extension files"}), 500
    return _no_store(jsonify({"files": files, "build": build}))

@app.route('/api/ext/download')
def ext_download():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not session.get('settings_unlocked'):
        return jsonify({"error": "Settings locked. Unlock first."}), 403
    import io, zipfile
    root = os.path.join(app.root_path, 'extension')
    if not os.path.isdir(root):
        return jsonify({"error": "Extension files not found"}), 404
    origin = ORIGIN.rstrip('/')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for name in sorted(os.listdir(root)):
            p = os.path.join(root, name)
            if not os.path.isfile(p):
                continue
            with open(p, 'r', encoding='utf-8') as f:
                txt = f.read().replace('@@ORIGIN@@', origin).replace('@@BUILD@@', _ext_build_id()).replace('@@VERSION@@', _ext_ver())
            z.writestr('otp-extension/' + name, txt)
        for icon in ('icon-192.png', 'icon-512.png'):
            ip = os.path.join(app.root_path, 'static', 'icons', icon)
            if os.path.isfile(ip):
                z.write(ip, 'otp-extension/icons/' + icon)
    resp = Response(buf.getvalue(), mimetype='application/zip')
    resp.headers['Content-Disposition'] = 'attachment; filename="otp-extension.zip"'
    return _no_store(resp)

@app.route('/api/push-status')
def push_status():
    return jsonify({"enabled": ENABLE_PUSH})

@app.route('/api/stream')
def stream():
    """Server-Sent Events: notun code ashle sathe sathe browser-e pathay."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not ENABLE_PUSH and not _waiters:             # ENABLE_PUSH=0 hole shudhu ⏳ watch cholar somoy
        return jsonify({"error": "Push disabled"}), 503
    q = queue.Queue(maxsize=100)
    my_sid = session.get('sid')   # tg_lock_live_v1
    with _subs_lock:
        if len(_subs) >= MAX_SUBSCRIBERS:
            return jsonify({"error": "Too many live connections"}), 503
        _subs.add(q)

    def gen():
        started = time.time()
        try:
            yield "retry: 3000\n\n"
            yield "event: hello\ndata: {}\n\n"
            while time.time() - started < STREAM_MAX_SECONDS:
                if my_sid and sessions_collection is not None:   # tg_lock_live_v1: /lock বা sign-out হলে সঙ্গে সঙ্গে জানাবে
                    try:
                        if sessions_collection.find_one({"_id": my_sid}, {"_id": 1}) is None:
                            yield "event: expired\ndata: {}\n\n"
                            break
                    except Exception:
                        pass
                if time.time() - _last_user_activity > IDLE_TIMEOUT:
                    yield "event: expired\ndata: {}\n\n"      # kew kaj kortese na -> stream bondho
                    break
                if not ENABLE_PUSH and not _waiters:         # ⏳ watch shesh -> stream-o bondho
                    break
                try:
                    msg = q.get(timeout=5)
                    yield f"event: otp\ndata: {msg}\n\n"
                except queue.Empty:
                    yield ": ping\n\n"             # connection jiye rakhe
        finally:
            with _subs_lock:
                _subs.discard(q)

    return Response(gen(), mimetype='text/event-stream',
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

# ======================= Pin (shob device-e eki) =======================
# Pin-er list MongoDB-te thake ({_id: "pins", emails: [...]}), tai phone ar computer-e eki dekhay.
# Poro-poro toggle hoy ($addToSet / $pull), puro list overwrite hoy na -- dui device ekshathe
# alada pin dilew keu karo pin muche felbe na.
PINS_ID = "pins"

def _norm_email(v):
    return str(v or "").strip().lower()

def _read_pins():
    doc = prefs_collection.find_one({"_id": PINS_ID}) or {}
    return [e for e in doc.get("emails", []) if isinstance(e, str)]

@app.route('/api/pins', methods=['GET'])
def get_pins():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if prefs_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    try:
        return jsonify({"pins": _read_pins()})
    except Exception as e:
        print(f"Pins read error: {e}")
        return jsonify({"error": "Could not load pins"}), 500

@app.route('/api/pins/toggle', methods=['POST'])
def toggle_pin_api():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if prefs_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    data = _json_body()
    em = _norm_email(data.get('email'))
    if not em or len(em) > 320:
        return jsonify({"error": "Email required"}), 400
    pinned = bool(data.get('pinned'))
    try:
        if pinned:
            prefs_collection.update_one({"_id": PINS_ID}, {"$addToSet": {"emails": em}}, upsert=True)
        else:
            prefs_collection.update_one({"_id": PINS_ID}, {"$pull": {"emails": em}})
        return jsonify({"pins": _read_pins()})
    except Exception as e:
        print(f"Pins write error: {e}")
        return jsonify({"error": "Could not save pin"}), 500

@app.route('/api/pins/merge', methods=['POST'])
def merge_pins_api():
    """Ek-bar: purono browser-er local pin gulo server-e tule dey (kichu muche na)."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if prefs_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    raw = _json_body().get('emails')
    known = {_norm_email(a.get('email')) for a in load_accounts()}
    emails = []
    if isinstance(raw, list):
        for x in raw[:200]:
            em = _norm_email(x)
            if em and em in known and em not in emails:     # shudhu ashol account-er pin
                emails.append(em)
    try:
        if emails:
            prefs_collection.update_one({"_id": PINS_ID}, {"$addToSet": {"emails": {"$each": emails}}}, upsert=True)
        return jsonify({"pins": _read_pins()})
    except Exception as e:
        print(f"Pins merge error: {e}")
        return jsonify({"error": "Could not save pins"}), 500

# ======================= Account groups (Facebook / Client ...) =======================
GROUP_PREFIX = "grp:"
GROUP_MAX_NAMES = 30

@app.route('/api/groups', methods=['GET'])
def get_groups():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if prefs_collection is None:
        return _no_store(jsonify({"groups": {}}))
    try:
        res = {}
        for d in prefs_collection.find({"_id": {"$regex": "^grp:"}}, {"group": 1}):
            g = d.get("group")
            if isinstance(g, str) and g:
                res[str(d["_id"])[len(GROUP_PREFIX):]] = g
        return _no_store(jsonify({"groups": res}))
    except Exception as e:
        print(f"Groups read error: {type(e).__name__}")
        return jsonify({"error": "Could not load groups"}), 500

@app.route('/api/groups/set', methods=['POST'])
def set_group_api():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if prefs_collection is None or accounts_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    if not _rate_ok("grp-set", 60, 60):
        return jsonify({"error": "Too many requests. Wait a moment."}), 429
    data = _json_body()
    em = _norm_email(data.get('email'))
    g = re.sub(r"[\x00-\x1f\x7f]", "", str(data.get('group') or ""))
    g = re.sub(r"\s+", " ", g).strip()
    if not em or len(em) > 320:
        return jsonify({"error": "Email required"}), 400
    if len(g) > 20:
        return jsonify({"error": "Group name is too long (max 20)"}), 400
    try:
        if not g:
            prefs_collection.delete_one({"_id": GROUP_PREFIX + em})
            return jsonify({"ok": True})
        if accounts_collection.find_one({"email": em}, {"_id": 1}) is None:
            return jsonify({"error": "Account not found"}), 404
        names = {d.get("group") for d in prefs_collection.find({"_id": {"$regex": "^grp:"}}, {"group": 1})}
        if g not in names and len(names) >= GROUP_MAX_NAMES:
            return jsonify({"error": "Too many groups (max 30)"}), 400
        prefs_collection.update_one({"_id": GROUP_PREFIX + em}, {"$set": {"group": g}}, upsert=True)
        return jsonify({"ok": True})
    except Exception as e:
        print(f"Groups write error: {type(e).__name__}")
        return jsonify({"error": "Could not save group"}), 500

@app.route('/api/accounts-list')
def accounts_list():
    """Shudhu Gmail address-er list (Gmail check chhara). Check na kora account popup-e dekhate."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if accounts_collection is None:
        return jsonify({"emails": []})
    try:
        docs = accounts_collection.find({}, {'_id': 0, 'email': 1})
        return jsonify({"emails": [d['email'] for d in docs if d.get('email')]})
    except Exception as e:
        print(f"Accounts list error: {e}")
        return jsonify({"emails": []})

@app.route('/api/accounts-count')
def accounts_count():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if accounts_collection is None:
        return jsonify({"count": 0})
    try:
        return jsonify({"count": accounts_collection.count_documents({})})
    except Exception as e:
        print(f"Count error: {e}")
        return jsonify({"count": 0})

@app.route('/api/delete-account', methods=['POST'])
def delete_account():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if accounts_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500

    data = _json_body()
    email_input = str(data.get('email', '')).strip()
    if not email_input:
        return jsonify({"error": "Email required"}), 400

    # Protibar settings password ba fingerprint/face lagbe
    if data.get('use_passkey'):
        verified_at = session.pop('delete_auth_at', 0)
        if not verified_at or (time.time() - verified_at) > 60:
            return jsonify({"error": "Fingerprint verification expired. Try again."}), 401
    else:
        secs = lock_remaining('settings')
        if secs:
            return locked_response(secs)
        pw = str(data.get('password', '')).strip()
        if not pw_equal(pw, SETTINGS_PASSWORD):
            return wrong_password_response('settings', "Incorrect password")
        clear_fails('settings')

    result = accounts_collection.delete_one({"email": email_input})
    if result.deleted_count == 0:
        return jsonify({"error": "Account not found"}), 404
    if totp_collection is not None:
        try:
            totp_collection.delete_one({"email": email_input.lower()})
        except Exception as e:
            print(f"2FA cleanup error: {type(e).__name__}")
    if prefs_collection is not None:
        try:
            prefs_collection.update_one({"_id": PINS_ID}, {"$pull": {"emails": _norm_email(email_input)}})
            prefs_collection.delete_one({"_id": GROUP_PREFIX + _norm_email(email_input)})
        except Exception as e:
            print(f"Pin cleanup error: {e}")
    return jsonify({"message": "Account removed"})

@app.route('/api/add-account', methods=['POST'])
def add_account():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not session.get('settings_unlocked'):
        return jsonify({"error": "Settings locked. Unlock first."}), 403

    data = _json_body()
    email_input = str(data.get('email') or '').strip().lower()
    password_input = re.sub(r"\s+", "", str(data.get('password') or ''))   # App Password-er majher space bad

    if not email_input or not password_input:
        return jsonify({"error": "Email and App Password required"}), 400
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email_input):
        return jsonify({"error": "Enter a valid email address"}), 400

    if accounts_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500

    if accounts_collection.find_one({"email": email_input}):
        return jsonify({"error": "Account already exists!"}), 400

    # Save korar age Gmail-e login kore dekhi, jate vul password save na hoy
    try:
        test_mail = _imap_login({"email": email_input, "password": password_input})
        try:
            test_mail.logout()
        except Exception:
            pass
    except Exception as e:
        reason = _error_reason(e)
        if reason.startswith("Login failed"):
            return jsonify({"error": "Login failed. Check the email and App Password (2-Step Verification must be on)."}), 400
        return jsonify({"error": f"Could not verify with Gmail ({reason}). Please try again."}), 400

    try:
        accounts_collection.insert_one({
            "email": email_input,
            "password": pw_encrypt(email_input, password_input),
            "created_at": datetime.now()
        })
    except DuplicateKeyError:                       # check-er pore, insert-er age onno request dhukiye felechhe
        return jsonify({"error": "Account already exists!"}), 400

    return jsonify({"message": "Account verified and added!"})

# ======================= Backup / Import / Bulk add =======================
# Backup file: shob Gmail + App Password ekta password diye ENCRYPT kora (PBKDF2-SHA256 + Fernet/AES).
# File-er password server-e save hoy na -- bhule gele file khola jabe na.
import concurrent.futures

BACKUP_KDF_ITER = 600000
BACKUP_MAX_ACCOUNTS = 500        # ekta backup file-e max
BULK_VERIFY_MAX = 30             # paste kora list-e Gmail-e login kore dekhbe, tai ekbare max 30
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_BULK_LINE_RE = re.compile(r"^\s*([^\s,;:|]+@[^\s,;:|]+)[\s,;:|]+(.+?)\s*$")

def _backup_key(password, salt, iters):
    raw = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, iters, dklen=32)
    return base64.urlsafe_b64encode(raw)

def _verify_gmail_login(email_addr, pw):
    """Thik hole None, nahole chhoto karon (string)."""
    try:
        m = _imap_login({"email": email_addr, "password": pw})
        try:
            m.logout()
        except Exception:
            pass
        return None
    except Exception as e:
        reason = _error_reason(e)
        if reason.startswith("Login failed"):
            return "Login failed - check App Password"
        return "Could not verify with Gmail - try again"

def _save_accounts(items, verify):
    """items = [(email, app_password)]. Already thaka account skip kore. Password kokhono response-e jay na."""
    seen, clean = set(), []
    invalid = 0
    for em, pw in items:
        em = str(em or '').strip().lower()
        pw = re.sub(r"\s+", "", str(pw or ''))
        if not _EMAIL_RE.fullmatch(em) or not pw:
            invalid += 1
            continue
        if em in seen:
            continue
        seen.add(em)
        clean.append((em, pw))

    existing = {d.get('email') for d in accounts_collection.find({}, {'_id': 0, 'email': 1})}
    todo = [(em, pw) for em, pw in clean if em not in existing]
    skipped = [em for em, _ in clean if em in existing]

    failed, ok = [], []
    if verify and todo:
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            futs = {pool.submit(_verify_gmail_login, em, pw): (em, pw) for em, pw in todo}
            for f in concurrent.futures.as_completed(futs):
                em, pw = futs[f]
                try:
                    err = f.result()
                except Exception:
                    err = "Could not verify with Gmail - try again"
                if err:
                    failed.append({"email": em, "reason": err})
                else:
                    ok.append((em, pw))
    else:
        ok = todo

    added = 0
    for em, pw in ok:
        try:
            accounts_collection.insert_one({"email": em, "password": pw_encrypt(em, pw), "created_at": datetime.now()})
            added += 1
        except DuplicateKeyError:
            skipped.append(em)
        except Exception as e:
            print(f"Bulk insert error: {type(e).__name__}")
            failed.append({"email": em, "reason": "Could not save"})
    return {"added": added, "skipped": skipped, "failed": failed, "invalid": invalid}

# ---------- Backup-e 2FA (Gmail TOTP + 2FA Services) ----------
def _export_2fa():
    """DB-r encrypted secret server-e decrypt kore plain list dey (backup-password diye abar encrypt hobe)."""
    totp_out, svc_out, bad = [], [], 0
    if _totp_fernet is None:
        return totp_out, svc_out, 0
    if totp_collection is not None:
        for d in totp_collection.find({}, {'_id': 0}):
            try:
                plain = json.loads(_totp_fernet.decrypt(d["secret_enc"].encode()).decode())
                if plain.get("e") != d.get("email"):
                    raise ValueError("mismatch")
                totp_out.append({"email": d["email"], "secret": plain["s"], "digits": d["digits"],
                                 "period": d["period"], "algo": d["algo"], "issuer": d.get("issuer", "")})
            except Exception:
                bad += 1
    if svc_collection is not None:
        for d in svc_collection.find({}, {'_id': 0}):
            try:
                plain = json.loads(_totp_fernet.decrypt(d["secret_enc"].encode()).decode())
                if plain.get("i") != d.get("sid"):
                    raise ValueError("mismatch")
                svc_out.append({"name": d.get("name", ""), "label": d.get("label", ""), "secret": plain["s"],
                                "digits": d["digits"], "period": d["period"], "algo": d["algo"],
                                "issuer": d.get("issuer", "")})
            except Exception:
                bad += 1
    return totp_out, svc_out, bad


def _clean_totp_entry(e):
    """Backup-er ekta 2FA entry thik ache kina dekhe; thik hole dict, nahole None."""
    try:
        if not isinstance(e, dict):
            return None
        secret = re.sub(r"[\s\-]", "", str(e.get("secret", ""))).rstrip("=").upper()
        digits, period, algo = int(e.get("digits", 6)), int(e.get("period", 30)), str(e.get("algo", "SHA1")).upper()
        if algo not in _TOTP_ALGOS or digits not in (6, 7, 8) or not (15 <= period <= 120):
            return None
        if not re.fullmatch(r"[A-Z2-7]{16,128}", secret):
            return None
        totp_at(secret, digits, period, algo, time.time())          # decode hocche kina
        return {"secret": secret, "digits": digits, "period": period, "algo": algo,
                "issuer": str(e.get("issuer", ""))[:60]}
    except Exception:
        return None


def _import_2fa(payload, selected_set):
    """selected_set = None hole shob. Gmail-er 2FA shudhu sei account-er jonno, je account ekhon DB-te ache.
    Age theke thaka 2FA key KOKHONO overwrite hoy na. Notun TOTP_ENC_KEY diye encrypt hoy."""
    res = {"totp_added": 0, "totp_skipped": 0, "svc_added": 0, "svc_skipped": 0, "twofa_failed": 0}
    if _totp_fernet is None or totp_collection is None:
        res["twofa_failed"] = len(payload.get("totp", []) or []) + len(payload.get("services", []) or [])
        return res
    accounts = {str(d.get("email", "")).lower() for d in accounts_collection.find({}, {'_id': 0, 'email': 1})}

    for t in (payload.get("totp") or [])[:BACKUP_MAX_ACCOUNTS]:
        em = str((t or {}).get("email", "")).strip().lower() if isinstance(t, dict) else ""
        if not em or em not in accounts or (selected_set is not None and em not in selected_set):
            continue
        c = _clean_totp_entry(t)
        if not c:
            res["twofa_failed"] += 1
            continue
        blob = _totp_fernet.encrypt(json.dumps({"e": em, "s": c["secret"]}).encode()).decode()
        now = datetime.now()
        try:
            r = totp_collection.update_one(                         # upsert + $setOnInsert = already thakle chhuye na
                {"email": em},
                {"$setOnInsert": {"email": em, "secret_enc": blob, "digits": c["digits"], "period": c["period"],
                                  "algo": c["algo"], "issuer": c["issuer"], "created_at": now, "updated_at": now}},
                upsert=True)
            if r.upserted_id is not None:
                res["totp_added"] += 1
            else:
                res["totp_skipped"] += 1
        except Exception as ex:
            print(f"[BACKUP] totp import: {type(ex).__name__}")
            res["twofa_failed"] += 1

    if svc_collection is not None:
        seen = set()
        try:
            count = svc_collection.count_documents({})
            for d in svc_collection.find({}, {'_id': 0}):
                try:
                    plain = json.loads(_totp_fernet.decrypt(d["secret_enc"].encode()).decode())
                    seen.add((str(d.get("name", "")).lower(), str(d.get("label", "")).lower(), plain["s"]))
                except Exception:
                    pass
        except Exception:
            count = 0
        for s in (payload.get("services") or [])[:500]:
            c = _clean_totp_entry(s)
            name = re.sub(r"\s+", " ", str((s or {}).get("name", ""))).strip()[:40] if isinstance(s, dict) else ""
            label = re.sub(r"\s+", " ", str((s or {}).get("label", ""))).strip()[:60] if isinstance(s, dict) else ""
            if not c or not name:
                res["twofa_failed"] += 1
                continue
            key = (name.lower(), label.lower(), c["secret"])
            if key in seen:
                res["svc_skipped"] += 1
                continue
            if count >= 500:
                res["twofa_failed"] += 1
                continue
            try:
                sid = uuid.uuid4().hex
                blob = _totp_fernet.encrypt(json.dumps({"i": sid, "s": c["secret"]}).encode()).decode()
                now = datetime.now()
                svc_collection.insert_one({"sid": sid, "name": name, "label": label, "secret_enc": blob,
                                           "digits": c["digits"], "period": c["period"], "algo": c["algo"],
                                           "issuer": c["issuer"], "created_at": now, "updated_at": now})
                seen.add(key)
                count += 1
                res["svc_added"] += 1
            except Exception as ex:
                print(f"[BACKUP] svc import: {type(ex).__name__}")
                res["twofa_failed"] += 1
    return res


def _bulk_guard():
    """logged_in + settings unlock + DB. Thik hole None, nahole (response, status)."""
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    if not session.get('settings_unlocked'):
        return jsonify({"error": "Settings locked. Unlock first."}), 403
    if accounts_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    return None

@app.route('/api/bulk-add', methods=['POST'])
def bulk_add():
    bad = _bulk_guard()
    if bad:
        return bad
    if not _rate_ok('bulk-add', 6, 600):
        return jsonify({"error": "Too many tries. Wait a few minutes."}), 429
    text = str(_json_body().get('text') or '')
    if len(text) > 20000:
        return jsonify({"error": "List is too long"}), 400
    items, bad_lines = [], []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        m = _BULK_LINE_RE.match(line)
        if m:
            items.append((m.group(1), m.group(2)))
        else:
            bad_lines.append(n)
    if not items and not bad_lines:
        return jsonify({"error": "Paste at least one line: email and App Password"}), 400
    if len(items) > BULK_VERIFY_MAX:
        return jsonify({"error": f"Add up to {BULK_VERIFY_MAX} accounts at once (each one is checked with Gmail). Use a backup file for more."}), 400
    res = _save_accounts(items, verify=True)
    res["bad_lines"] = bad_lines
    return _no_store(jsonify(res))

@app.route('/api/backup/export', methods=['POST'])
def backup_export():
    bad = _bulk_guard()
    if bad:
        return bad
    if Fernet is None:
        return jsonify({"error": "Backup is not available (cryptography is not installed on the server)"}), 503
    data = _json_body()
    pwbad = _settings_pw_check(data)          # prottek bar settings password
    if pwbad:
        return pwbad
    if not _rate_ok('backup-export', 5, 600):
        return jsonify({"error": "Too many tries. Wait a few minutes."}), 429
    bpw = str(data.get('backup_password') or '')
    if len(bpw) < 8:
        return jsonify({"error": "Backup password must be at least 8 characters"}), 400
    if len(bpw) > 200:
        return jsonify({"error": "Backup password is too long"}), 400
    try:
        docs = list(accounts_collection.find({}, {'_id': 0, 'email': 1, 'password': 1}))
        accounts = []
        for d in docs:
            plain = pw_decrypt(d.get('email'), d.get('password'))   # backup-e plaintext jay (backup password diye encrypt hoy)
            if d.get('email') and plain:
                accounts.append({"email": d['email'], "password": plain})
        totp_out, svc_out, bad2fa = _export_2fa()
        payload = json.dumps({"app": "gmail-otp-dashboard", "exported_at": datetime.now(timezone.utc).isoformat(),
                              "accounts": accounts, "totp": totp_out, "services": svc_out}).encode('utf-8')
        salt = os.urandom(16)
        token = Fernet(_backup_key(bpw, salt, BACKUP_KDF_ITER)).encrypt(payload).decode()
        blob = {"v": 1, "kdf": "pbkdf2-sha256", "iter": BACKUP_KDF_ITER,
                "salt": base64.b64encode(salt).decode(), "data": token}
    except Exception as e:
        print(f"Backup export error: {type(e).__name__}")
        return jsonify({"error": "Could not create the backup"}), 500
    resp = Response(json.dumps(blob).encode('utf-8'), mimetype='application/octet-stream')
    resp.headers['Content-Disposition'] = 'attachment; filename="otp-backup-%s.otpbak"' % datetime.now().strftime('%Y%m%d-%H%M')
    resp.headers['X-Backup-Count'] = str(len(accounts))
    resp.headers['X-Backup-2FA'] = str(len(totp_out) + len(svc_out))
    resp.headers['X-Backup-2FA-Failed'] = str(bad2fa)
    return _no_store(resp)

@app.route('/api/backup/preview', methods=['POST'])
def backup_preview():
    # Backup file decrypt kore shudhu email list pathay
    # App Password / password response-e kono obosthay jay na
    bad = _bulk_guard()
    if bad:
        return bad
    if Fernet is None:
        return jsonify({"error": "Backup is not available (cryptography is not installed on the server)"}), 503
    if (request.content_length or 0) > 2 * 1024 * 1024:
        return jsonify({"error": "File is too big"}), 413
    if not _rate_ok("backup-preview", 12, 600):
        return jsonify({"error": "Too many tries. Wait a few minutes."}), 429
    data = _json_body()
    bpw = str(data.get("backup_password") or "")
    try:
        blob = json.loads(str(data.get("file") or ""))
        if blob.get("v") != 1:
            raise ValueError("version")
        iters = int(blob["iter"])
        if not (100000 <= iters <= 2000000):
            raise ValueError("iter")
        salt = base64.b64decode(blob["salt"])
        token = str(blob["data"]).encode()
    except Exception:
        return jsonify({"error": "This is not a valid backup file"}), 400
    if not bpw:
        return jsonify({"error": "Enter the backup password"}), 400
    try:
        payload = json.loads(Fernet(_backup_key(bpw, salt, iters)).decrypt(token).decode("utf-8"))
        emails_in_file = [
            str(a.get("email", "")).strip().lower()
            for a in payload.get("accounts", [])
            if isinstance(a, dict) and a.get("email")
        ]
    except InvalidToken:
        return jsonify({"error": "Wrong backup password, or the file is damaged"}), 400
    except Exception:
        return jsonify({"error": "Could not read the backup file"}), 400
    if len(emails_in_file) > BACKUP_MAX_ACCOUNTS:
        return jsonify({"error": "Too many accounts in this file"}), 400
    existing = {d.get("email") for d in accounts_collection.find({}, {"_id": 0, "email": 1})}
    items = [{"email": em, "exists": em in existing} for em in emails_in_file]
    exported_at = payload.get("exported_at", "")
    return _no_store(jsonify({
        "items": items, "exported_at": exported_at,
        "totp_count": len(payload.get("totp") or []),
        "svc_count": len(payload.get("services") or []),
    }))


@app.route('/api/backup/import', methods=['POST'])
def backup_import():
    bad = _bulk_guard()
    if bad:
        return bad
    if Fernet is None:
        return jsonify({"error": "Backup is not available (cryptography is not installed on the server)"}), 503
    if (request.content_length or 0) > 2 * 1024 * 1024:
        return jsonify({"error": "File is too big"}), 413
    if not _rate_ok('backup-import', 8, 600):
        return jsonify({"error": "Too many tries. Wait a few minutes."}), 429
    data = _json_body()
    bpw = str(data.get('backup_password') or '')
    try:
        blob = json.loads(str(data.get('file') or ''))
        if blob.get('v') != 1:
            raise ValueError("version")
        iters = int(blob['iter'])
        if not (100000 <= iters <= 2000000):
            raise ValueError("iter")
        salt = base64.b64decode(blob['salt'])
        token = str(blob['data']).encode()
    except Exception:
        return jsonify({"error": "This is not a valid backup file"}), 400
    if not bpw:
        return jsonify({"error": "Enter the backup password"}), 400
    try:
        payload = json.loads(Fernet(_backup_key(bpw, salt, iters)).decrypt(token).decode('utf-8'))
        all_items = [(a.get('email'), a.get('password')) for a in payload.get('accounts', []) if isinstance(a, dict)]
    except InvalidToken:
        return jsonify({"error": "Wrong backup password, or the file is damaged"}), 400
    except Exception:
        return jsonify({"error": "Could not read the backup file"}), 400
    if len(all_items) > BACKUP_MAX_ACCOUNTS:
        return jsonify({"error": "Too many accounts in this file"}), 400
    sel_set = None
    selected = data.get("selected_emails")   # None mane shob, list mane shudhu oi gulo
    if isinstance(selected, list) and selected:
        sel_set = {str(e).strip().lower() for e in selected}
        items = [(em, pw) for em, pw in all_items if str(em or '').strip().lower() in sel_set]
    else:
        items = all_items
    res = _save_accounts(items, verify=False)      # backup-er account age-i verify kora, tai ekhane abar login check na
    res["total"] = len(all_items)
    if data.get("restore_2fa"):
        try:
            res.update(_import_2fa(payload, sel_set))
        except Exception as e:
            print(f"[BACKUP] 2fa import: {type(e).__name__}")
            res["twofa_failed"] = res.get("twofa_failed", 0) + 1
    return _no_store(jsonify(res))

# ---------------- Settings unlock (server-side) ----------------
@app.route('/api/settings-unlock', methods=['POST'])
def settings_unlock():
    if not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401
    secs = lock_remaining('settings')
    if secs:
        return locked_response(secs)
    data = _json_body()
    pw = str(data.get('password', '')).strip()
    if pw_equal(pw, SETTINGS_PASSWORD):
        clear_fails('settings')
        session['settings_unlocked'] = True
        return jsonify({"success": True})
    return wrong_password_response('settings', "Incorrect password")


# ---------------- Passkey: fingerprint / face ----------------
def _json_response(text):
    return Response(text, mimetype='application/json')

@app.route('/api/passkey/register/options', methods=['POST'])
def passkey_register_options():
    if not (session.get('logged_in') and session.get('settings_unlocked')):
        return jsonify({"error": "Unlock settings first"}), 401
    if passkeys_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500

    existing = list(passkeys_collection.find({}, {'_id': 0, 'credential_id': 1}))
    options = generate_registration_options(
        rp_id=RP_ID,
        rp_name=RP_NAME,
        user_id=OWNER_ID,
        user_name="owner",
        exclude_credentials=[
            PublicKeyCredentialDescriptor(id=base64url_to_bytes(p['credential_id']))
            for p in existing
        ],
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.PLATFORM,
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
    )
    session['reg_challenge'] = bytes_to_base64url(options.challenge)
    return _json_response(options_to_json(options))

@app.route('/api/passkey/register/verify', methods=['POST'])
def passkey_register_verify():
    if not (session.get('logged_in') and session.get('settings_unlocked')):
        return jsonify({"error": "Unlock settings first"}), 401
    challenge = session.pop('reg_challenge', None)
    if not challenge or passkeys_collection is None:
        return jsonify({"error": "Registration expired. Try again."}), 400
    try:
        v = verify_registration_response(
            credential=_json_body(),
            expected_challenge=base64url_to_bytes(challenge),
            expected_rp_id=RP_ID,
            expected_origin=ORIGIN,
            require_user_verification=True,
        )
    except Exception as e:
        print(f"Passkey register error: {e}")
        return jsonify({"error": "Verification failed"}), 400

    passkeys_collection.insert_one({
        "credential_id": bytes_to_base64url(v.credential_id),
        "public_key": bytes_to_base64url(v.credential_public_key),
        "sign_count": v.sign_count,
        "created_at": datetime.now(),
    })
    return jsonify({"success": True})

@app.route('/api/passkey/auth/options', methods=['POST'])
def passkey_auth_options():
    if passkeys_collection is None:
        return jsonify({"error": "Database Not Connected!"}), 500
    creds = list(passkeys_collection.find({}, {'_id': 0, 'credential_id': 1}))
    if not creds:
        return jsonify({"error": "No fingerprint registered yet"}), 404
    options = generate_authentication_options(
        rp_id=RP_ID,
        allow_credentials=[
            PublicKeyCredentialDescriptor(id=base64url_to_bytes(c['credential_id']))
            for c in creds
        ],
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    session['auth_challenge'] = bytes_to_base64url(options.challenge)
    return _json_response(options_to_json(options))

@app.route('/api/passkey/auth/verify', methods=['POST'])
def passkey_auth_verify():
    body = _json_body()
    purpose = body.get('purpose', 'login')
    credential = body.get('credential')
    if not isinstance(credential, dict):
        credential = {}
    challenge = session.pop('auth_challenge', None)
    if not challenge or passkeys_collection is None:
        return jsonify({"error": "Expired. Try again."}), 400
    if purpose in ('settings', 'delete') and not session.get('logged_in'):
        return jsonify({"error": "Unauthorized Access"}), 401

    stored = passkeys_collection.find_one({"credential_id": credential.get('id')})
    if not stored:
        return jsonify({"error": "Unknown passkey"}), 401
    try:
        v = verify_authentication_response(
            credential=credential,
            expected_challenge=base64url_to_bytes(challenge),
            expected_rp_id=RP_ID,
            expected_origin=ORIGIN,
            credential_public_key=base64url_to_bytes(stored['public_key']),
            credential_current_sign_count=stored.get('sign_count', 0),
            require_user_verification=True,
        )
    except Exception as e:
        print(f"Passkey auth error: {e}")
        return jsonify({"error": "Verification failed"}), 401

    passkeys_collection.update_one(
        {"credential_id": stored['credential_id']},
        {"$set": {"sign_count": v.new_sign_count}},
    )
    session['logged_in'] = True
    _mark_active()
    _register_session()  # active_devices_v1 passkey
    if purpose == 'login':
        _login_alert("ok_pk")
    if purpose == 'settings':
        session['settings_unlocked'] = True
    elif purpose == 'delete':
        session['delete_auth_at'] = time.time()
    return jsonify({"success": True})


# ======================= Auto backup (প্রতি সপ্তাহে এনক্রিপ্টেড ব্যাকআপ -> Telegram) =======================
# Render Environment-এ AUTO_BACKUP_PASSWORD (কমপক্ষে ৮ অক্ষর) দিলে চালু হয়। পাসওয়ার্ড কোডে/ডাটাবেসে থাকে না।
# ব্যাকআপ ফাইলটা আগের Backup/Import-এর ফাইলের মতোই -- Settings থেকে Import করা যায় (ওই পাসওয়ার্ড দিয়ে)।
AUTO_BACKUP_PASSWORD = os.environ.get("AUTO_BACKUP_PASSWORD", "")
AUTO_BACKUP_DAYS = 7
AUTO_BACKUP_ID = "auto_backup"

def _auto_backup_ready():
    return bool(len(AUTO_BACKUP_PASSWORD) >= 8 and Fernet is not None and accounts_collection is not None
                and prefs_collection is not None and telegram_ready())

def _tg_send_file(filename, data, caption, auto_delete=False):
    import urllib.request
    boundary = "----bk" + secrets.token_hex(12)
    parts = []
    for n, v in (("chat_id", TELEGRAM_CHAT_ID), ("caption", caption)):
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, n, v)).encode("utf-8"))
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"document\"; filename=\"%s\"\r\nContent-Type: application/octet-stream\r\n\r\n" % (boundary, filename)).encode("utf-8"))
    parts.append(data)
    parts.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    url = "https://api.telegram.org/bot" + TELEGRAM_BOT_TOKEN + "/sendDocument"
    req = urllib.request.Request(url, data=b"".join(parts),
                                 headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    with urllib.request.urlopen(req, timeout=60) as r:
        res = json.loads(r.read().decode("utf-8"))
    if auto_delete and res.get("ok") is True:
        mid = (res.get("result") or {}).get("message_id")
        if mid:
            _telegram_schedule_delete(mid, caption, None, True)
    return res.get("ok") is True

def _auto_backup_run(manual=False):
    docs = list(accounts_collection.find({}, {'_id': 0, 'email': 1, 'password': 1}))
    accounts = []
    for d in docs:
        plain = pw_decrypt(d.get('email'), d.get('password'))
        if d.get('email') and plain:
            accounts.append({"email": d['email'], "password": plain})
    if not accounts:
        return True                                   # পাঠানোর মতো কিছু নেই
    totp_out, svc_out, _bad = _export_2fa()
    payload = json.dumps({"app": "gmail-otp-dashboard", "exported_at": datetime.now(timezone.utc).isoformat(),
                          "accounts": accounts, "totp": totp_out, "services": svc_out}).encode("utf-8")
    salt = os.urandom(16)
    token = Fernet(_backup_key(AUTO_BACKUP_PASSWORD, salt, BACKUP_KDF_ITER)).encrypt(payload).decode()
    blob = {"v": 1, "kdf": "pbkdf2-sha256", "iter": BACKUP_KDF_ITER,
            "salt": base64.b64encode(salt).decode(), "data": token}
    name = "otp-backup-%s.otpbak" % datetime.now(ZoneInfo("Asia/Dhaka")).strftime("%Y%m%d-%H%M")
    caption = ("Manual" if manual else "Weekly") + " encrypted backup - %d Gmail, %d 2FA" % (len(accounts), len(totp_out) + len(svc_out))
    return _tg_send_file(name, json.dumps(blob).encode("utf-8"), caption)

# tg_backup_v1: /backup -> ekhoni encrypted backup file Telegram-e pathay (AUTO_BACKUP_PASSWORD diye, Import-e ei password lagbe)
def _tg_handle_backup():
    try:
        if not _auto_backup_ready():
            _tg_reply("Backup is not set up (AUTO_BACKUP_PASSWORD missing or too short).")
            return
        if accounts_collection.count_documents({}) == 0:
            _tg_reply("No Gmail added yet, nothing to back up.")
            return
        if not _auto_backup_run(True):
            _tg_reply("Could not send the backup. Try again.")
    except Exception as e:
        print("[TG-BACKUP] error: " + type(e).__name__)
        _tg_reply("Could not make the backup. Try again.")

def _auto_backup_loop():
    time.sleep(90)
    try:
        prefs_collection.update_one({"_id": AUTO_BACKUP_ID}, {"$setOnInsert": {"last": 0}}, upsert=True)
    except Exception:
        pass
    while True:
        old = None
        try:
            now = time.time()
            old = prefs_collection.find_one_and_update(      # একসাথে কয়েকটা worker থাকলেও শুধু একজন ধরবে
                {"_id": AUTO_BACKUP_ID, "last": {"$lte": now - AUTO_BACKUP_DAYS * 86400}},
                {"$set": {"last": now}})
            if old is not None:
                ok = _auto_backup_run()
                print("[AUTO-BACKUP] sent" if ok else "[AUTO-BACKUP] send failed")
                if not ok:
                    prefs_collection.update_one({"_id": AUTO_BACKUP_ID}, {"$set": {"last": old.get("last", 0)}})
        except Exception as e:
            print("[AUTO-BACKUP] error: " + type(e).__name__)
            if old is not None:                               # ব্যর্থ হলে পরের ঘণ্টায় আবার চেষ্টা
                try:
                    prefs_collection.update_one({"_id": AUTO_BACKUP_ID}, {"$set": {"last": old.get("last", 0)}})
                except Exception:
                    pass
        time.sleep(3600)

def _start_auto_backup():
    if not _auto_backup_ready():
        print("[AUTO-BACKUP] বন্ধ (AUTO_BACKUP_PASSWORD / Telegram / database ঠিক নেই)")
        return
    threading.Thread(target=_auto_backup_loop, daemon=True).start()
    print("[AUTO-BACKUP] চালু (প্রতি %d দিনে)" % AUTO_BACKUP_DAYS)

ensure_accounts_unique_index()
migrate_account_passwords()
_tg_register_webhook()
_start_auto_backup()
_start_reminders()

if ENABLE_PUSH:
    start_push()


if __name__ == '__main__':
    port = int(os.environ.get("PORT", 8000))
    app.run(host='0.0.0.0', port=port, debug=False)
