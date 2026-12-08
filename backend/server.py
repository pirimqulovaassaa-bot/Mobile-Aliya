"""FloraCare бэкенді: Flutter қолданбасының веб-нұсқасын таратады және фотоны OpenAI (GPT) арқылы талдайды.

Веб-нұсқа мобильді қолданбамен бір кодтан (_src/) жиналады: scripts/build_web.sh.

API кілті тек серверде (.env) сақталады — браузерге/қолданбаға берілмейді.
Тек стандартты Python кітапханасы қолданылады (pip қажет емес).

Іске қосу:  python3 backend/server.py   →  http://127.0.0.1:8090
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
STATIC_DIR = PROJECT / "_src" / "build" / "web"
DB_PATH = Path(os.getenv("FLORACARE_DB", str(PROJECT / "floracare.db")))
STATE_MAX_BODY = 30 * 1024 * 1024    # фотолары бар бүкіл қолданба күйі (JSON)
PHOTO_MAX_BODY = 10 * 1024 * 1024

# Әдепкіде тек осы компьютер. Телефоннан кіру үшін: python3 backend/server.py 0.0.0.0
HOST = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") \
    else os.getenv("FLORACARE_HOST", "127.0.0.1")
PORT = int(os.getenv("PORT") or os.getenv("FLORACARE_PORT", "8090"))
MAX_BODY = 12 * 1024 * 1024          # base64 фото ≈ 9 МБ дейін
ALLOWED_MIME = {"image/jpeg", "image/png", "image/webp"}
MODELS = [m.strip() for m in os.getenv(
    "OPENAI_MODELS",
    "gpt-4o-mini,gpt-4.1-mini",
).split(",") if m.strip()]
API_URL = "https://api.openai.com/v1/chat/completions"
TOTAL_BUDGET = 75          # бір талдауға жалпы уақыт шегі, секунд
RETRY_CODES = {429, 500, 502, 503, 504}   # уақытша қателер — қайталауға болады
# Flutter веб-нұсқасы басқа порттан сұрайды (мыс. :8080) — тек жергілікті origin-дерге рұқсат.
# Мобильді қолданба (Android/iOS) Origin тақырыбын жібермейді, оған CORS қажет емес.
# Жергілікті origin-дер: localhost және үй желісінің жеке IP-лері
# (телефоннан Wi-Fi арқылы ашу үшін).
CORS_RE = re.compile(
    r"^https?://("
    r"localhost|127\.0\.0\.1|\[::1\]"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r")(:\d+)?$"
)
# Өндірістегі веб-қолданба үшін нақты рұқсат етілген origin-дер (мыс. GitHub Pages),
# үтірмен бөлек FLORACARE_EXTRA_ORIGINS айнымалысы арқылы беріледі.
EXTRA_ORIGINS = {
    o.strip().rstrip("/") for o in os.getenv("FLORACARE_EXTRA_ORIGINS", "").split(",") if o.strip()
}


def origin_allowed(origin: str) -> bool:
    return bool(origin) and (bool(CORS_RE.match(origin)) or origin.rstrip("/") in EXTRA_ORIGINS)


# ---------------------------------------------------------------------------
# Аккаунт деректері Firebase ID token арқылы тексеріледі. Snapshot Supabase
# Postgres-те, түпнұсқа фотолар private Storage bucket-те сақталады.
# SUPABASE_URL/SUPABASE_KEY болмаса, тек жергілікті әзірлеуге арналған SQLite
# және файл қоймасы қолданылады; Render тегін жоспары тұрақты сақтауға кепіл емес.
# ---------------------------------------------------------------------------
SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "").strip()
SUPABASE_TABLE = os.getenv("SUPABASE_TABLE", "app_state").strip() or "app_state"
ACCOUNT_STATE_TABLE = os.getenv("ACCOUNT_STATE_TABLE", "account_sync_state").strip() or "account_sync_state"
PHOTO_BUCKET = os.getenv("ACCOUNT_PHOTO_BUCKET", "account-photos").strip() or "account-photos"
FIREBASE_WEB_API_KEY = os.getenv("FIREBASE_WEB_API_KEY", "").strip()
USE_SUPABASE = bool(SUPABASE_URL and SUPABASE_KEY)
ACCOUNT_PHOTO_DIR = PROJECT / "account-photos"

DB_LOCK = threading.Lock()


def init_db() -> None:
    if USE_SUPABASE:
        return
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            "CREATE TABLE IF NOT EXISTS state ("
            "id INTEGER PRIMARY KEY CHECK (id = 1), "
            "data TEXT NOT NULL, "
            "updated_at REAL NOT NULL)"
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS account_sync_state ("
            "uid TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sqlite_get_account_state(uid: str) -> tuple[dict | None, str | None]:
    with DB_LOCK, sqlite3.connect(DB_PATH) as con:
        row = con.execute(
            "SELECT data, updated_at FROM account_sync_state WHERE uid = ?", (uid,)
        ).fetchone()
    if not row:
        return None, None
    try:
        return json.loads(row[0]), row[1]
    except json.JSONDecodeError:
        return None, None


def _sqlite_set_account_state(uid: str, data: dict) -> str:
    updated_at = _utc_now()
    raw = json.dumps(data, ensure_ascii=False)
    with DB_LOCK, sqlite3.connect(DB_PATH) as con:
        con.execute(
            "INSERT INTO account_sync_state (uid, data, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(uid) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
            (uid, raw, updated_at),
        )
    return updated_at


def _supabase_get_account_state(uid: str) -> tuple[dict | None, str | None]:
    safe_uid = urllib.parse.quote(uid, safe="")
    rows = _supabase_request(
        "GET", f"{ACCOUNT_STATE_TABLE}?uid=eq.{safe_uid}&select=data,updated_at"
    )
    if rows and isinstance(rows, list):
        return rows[0].get("data"), rows[0].get("updated_at")
    return None, None


def _supabase_set_account_state(uid: str, data: dict) -> str:
    updated_at = _utc_now()
    _supabase_request(
        "POST", ACCOUNT_STATE_TABLE,
        body={"uid": uid, "data": data, "updated_at": updated_at},
        extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
    )
    return updated_at


def get_account_state(uid: str) -> tuple[dict | None, str | None]:
    if USE_SUPABASE:
        return _supabase_get_account_state(uid)
    return _sqlite_get_account_state(uid)


def set_account_state(uid: str, data: dict) -> str:
    if USE_SUPABASE:
        return _supabase_set_account_state(uid, data)
    return _sqlite_set_account_state(uid, data)


def _photo_object_path(uid: str, photo_id: str) -> Path:
    owner = hashlib.sha256(uid.encode()).hexdigest()
    return ACCOUNT_PHOTO_DIR / owner / photo_id


def _storage_url(uid: str, photo_id: str) -> str:
    owner = urllib.parse.quote(uid, safe="")
    name = urllib.parse.quote(photo_id, safe="")
    return f"{SUPABASE_URL}/storage/v1/object/{PHOTO_BUCKET}/{owner}/{name}"


def get_account_photo(uid: str, photo_id: str) -> tuple[bytes | None, str | None]:
    if USE_SUPABASE:
        req = urllib.request.Request(_storage_url(uid, photo_id), headers={
            "apikey": SUPABASE_KEY,
            "Authorization": f"Bearer {SUPABASE_KEY}",
        })
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                return resp.read(PHOTO_MAX_BODY + 1), resp.headers.get_content_type()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None, None
            raise
    path = _photo_object_path(uid, photo_id)
    if not path.is_file():
        return None, None
    mime_path = path.with_suffix(".mime")
    mime = mime_path.read_text("utf-8").strip() if mime_path.is_file() else "image/jpeg"
    return path.read_bytes(), mime


def put_account_photo(uid: str, photo_id: str, data: bytes, mime: str) -> None:
    if USE_SUPABASE:
        req = urllib.request.Request(
            _storage_url(uid, photo_id), data=data, method="POST",
            headers={
                "apikey": SUPABASE_KEY,
                "Authorization": f"Bearer {SUPABASE_KEY}",
                "Content-Type": mime,
                "x-upsert": "true",
            },
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            resp.read(1024)
        return
    path = _photo_object_path(uid, photo_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.with_suffix(".mime").write_text(mime, "utf-8")


def delete_account_photo(uid: str, photo_id: str) -> None:
    if USE_SUPABASE:
        req = urllib.request.Request(
            _storage_url(uid, photo_id), method="DELETE",
            headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                resp.read(1024)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        return
    path = _photo_object_path(uid, photo_id)
    for target in (path, path.with_suffix(".mime")):
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass


def _sqlite_get_state() -> dict | None:
    with DB_LOCK, sqlite3.connect(DB_PATH) as con:
        row = con.execute("SELECT data FROM state WHERE id = 1").fetchone()
    if not row:
        return None
    try:
        return json.loads(row[0])
    except json.JSONDecodeError:
        return None


def _sqlite_set_state(obj: dict) -> None:
    raw = json.dumps(obj, ensure_ascii=False)
    with DB_LOCK, sqlite3.connect(DB_PATH) as con:
        con.execute(
            "INSERT INTO state (id, data, updated_at) VALUES (1, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at",
            (raw, time.time()),
        )


def _supabase_request(method: str, path: str, body=None, extra_headers: dict | None = None):
    url = f"{SUPABASE_URL}/rest/v1/{path}"
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else None


def _supabase_get_state() -> dict | None:
    try:
        rows = _supabase_request("GET", f"{SUPABASE_TABLE}?id=eq.1&select=data")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
        log(f"supabase get_state failed: {e}")
        return None
    if rows and isinstance(rows, list) and rows[0].get("data") is not None:
        return rows[0]["data"]
    return None


def _supabase_set_state(obj: dict) -> None:
    _supabase_request(
        "POST", SUPABASE_TABLE, body={"id": 1, "data": obj},
        extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
    )


def get_state() -> dict | None:
    return _supabase_get_state() if USE_SUPABASE else _sqlite_get_state()


def set_state(obj: dict) -> None:
    if USE_SUPABASE:
        _supabase_set_state(obj)
    else:
        _sqlite_set_state(obj)


init_db()


def load_key() -> str:
    """Кілтті ортаның айнымалысынан немесе жоба түбіріндегі .env файлынан оқиды."""
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if key:
        return key
    env = PROJECT / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("OPENAI_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


API_KEY = load_key()

PROMPT = """Сен — үй және бау-бақша өсімдіктерінің денсаулығын бағалайтын тәжірибелі агроном-фитопатолог әрі ботаниксің.
Суреттегі өсімдікті (әсіресе жапырақтарды, гүлін, сабағын) мұқият қарап, толық, түсінікті есеп бер.

Ережелер:
- Мәтінді төмендегі МАҢЫЗДЫ нұсқаудағы тілде жаз (латынша атаулардан басқа). Өзіңді, модельді немесе компанияны атама.
- Суретте өсімдік жоқ болса немесе сурет тым бұлыңғыр/қараңғы болса, is_plant=false қой, photo_quality_note толтыр,
  күйді "warning" қой, өсімдік туралы өрістерді бос қалдыр (ойдан толтырма).
- status: "healthy" — айқын белгі жоқ; "warning" — сарғаю, солу, дақтар, зиянкес белгілері басталған;
  "critical" — кең таралған қоңыр/қара дақтар, шірік, кебу, ауыр зақым.
- green_pct, yellow_pct, brown_pct — жапырақ (гүл болса — өсімдік) ауданындағы түс үлесі (қосындысы ≈100).
- color_explanation — осы түс үлестері НЕНІ білдіретінін осы өсімдікке қатысты 2–3 сөйлеммен түсіндір
  (мыс. «сарғаю 30% — азот жетіспеушілігінің белгісі, төменгі жапырақтардан басталған»).
- health_score: 0 (өлген) … 100 (толық сау).
- summary — 2–3 сөйлемдік жалпы қорытынды.
- symptoms — суретте НАҚТЫ көрінетін белгілер (3–6); causes — ықтимал себептер, ең ықтималы бірінші (2–5);
  advice — нақты, орындалатын 4–6 қадам (не істеу, қашан, қанша).
- prognosis — қалпына келу мүмкіндігі және қанша уақытта (1–2 сөйлем).
- plant_info — өсімдік туралы деректер: latin_name, family (тұқымдасы қазақша + латынша), origin (отаны),
  description (өсімдік туралы 2–3 сөйлем), toxicity (адамға/үй жануарларына уыттылығы), fun_fact (бір қызықты дерек).
- care — осы түрге арналған күтім талаптары, әрқайсысы 1 сөйлем: light, watering, temperature, humidity, soil, fertilizer.
- next_check_days — келесі фото-тексеруді неше күннен кейін жасау керек (1–30).
- Сенімсіз болсаң, confidence мәнін төмен қой және оны жасырма. Ойдан диагноз құрастырма.
{context}"""

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "is_plant": {"type": "BOOLEAN"},
        "plant_name": {"type": "STRING", "description": "Қазақша атауы (Латынша атауы)"},
        "status": {"type": "STRING", "enum": ["healthy", "warning", "critical"]},
        "health_score": {"type": "INTEGER"},
        "green_pct": {"type": "NUMBER"},
        "yellow_pct": {"type": "NUMBER"},
        "brown_pct": {"type": "NUMBER"},
        "color_explanation": {"type": "STRING"},
        "diagnosis": {"type": "STRING", "description": "Қысқа қорытынды, 2–6 сөз"},
        "summary": {"type": "STRING"},
        "symptoms": {"type": "ARRAY", "items": {"type": "STRING"}},
        "causes": {"type": "ARRAY", "items": {"type": "STRING"}},
        "advice": {"type": "ARRAY", "items": {"type": "STRING"}},
        "prognosis": {"type": "STRING"},
        "urgency": {"type": "STRING", "enum": ["low", "medium", "high"]},
        "confidence": {"type": "NUMBER", "description": "0..1"},
        "photo_quality_note": {"type": "STRING"},
        "plant_info": {
            "type": "OBJECT",
            "properties": {
                "latin_name": {"type": "STRING"},
                "family": {"type": "STRING"},
                "origin": {"type": "STRING"},
                "description": {"type": "STRING"},
                "toxicity": {"type": "STRING"},
                "fun_fact": {"type": "STRING"},
            },
            "required": ["latin_name", "family", "origin", "description", "toxicity", "fun_fact"],
        },
        "care": {
            "type": "OBJECT",
            "properties": {
                "light": {"type": "STRING"},
                "watering": {"type": "STRING"},
                "temperature": {"type": "STRING"},
                "humidity": {"type": "STRING"},
                "soil": {"type": "STRING"},
                "fertilizer": {"type": "STRING"},
            },
            "required": ["light", "watering", "temperature", "humidity", "soil", "fertilizer"],
        },
        "next_check_days": {"type": "INTEGER"},
    },
    "required": ["is_plant", "status", "health_score", "green_pct", "yellow_pct", "brown_pct",
                 "color_explanation", "diagnosis", "summary", "symptoms", "causes", "advice",
                 "prognosis", "urgency", "confidence", "plant_info", "care", "next_check_days"],
}

# OpenAI-дің strict structured output режимі: барлық өріс "required"-те болуы керек
# (бос мән қайтаруға болады) және әр объектіде additionalProperties: false болуы керек.
OPENAI_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "is_plant": {"type": "boolean"},
        "plant_name": {"type": "string", "description": "Қазақша атауы (Латынша атауы)"},
        "status": {"type": "string", "enum": ["healthy", "warning", "critical"]},
        "health_score": {"type": "integer"},
        "green_pct": {"type": "number"},
        "yellow_pct": {"type": "number"},
        "brown_pct": {"type": "number"},
        "color_explanation": {"type": "string"},
        "diagnosis": {"type": "string", "description": "Қысқа қорытынды, 2–6 сөз"},
        "summary": {"type": "string"},
        "symptoms": {"type": "array", "items": {"type": "string"}},
        "causes": {"type": "array", "items": {"type": "string"}},
        "advice": {"type": "array", "items": {"type": "string"}},
        "prognosis": {"type": "string"},
        "urgency": {"type": "string", "enum": ["low", "medium", "high"]},
        "confidence": {"type": "number", "description": "0..1"},
        "photo_quality_note": {"type": "string"},
        "plant_info": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "latin_name": {"type": "string"},
                "family": {"type": "string"},
                "origin": {"type": "string"},
                "description": {"type": "string"},
                "toxicity": {"type": "string"},
                "fun_fact": {"type": "string"},
            },
            "required": ["latin_name", "family", "origin", "description", "toxicity", "fun_fact"],
        },
        "care": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "light": {"type": "string"},
                "watering": {"type": "string"},
                "temperature": {"type": "string"},
                "humidity": {"type": "string"},
                "soil": {"type": "string"},
                "fertilizer": {"type": "string"},
            },
            "required": ["light", "watering", "temperature", "humidity", "soil", "fertilizer"],
        },
        "next_check_days": {"type": "integer"},
    },
    "required": ["is_plant", "plant_name", "status", "health_score", "green_pct", "yellow_pct", "brown_pct",
                 "color_explanation", "diagnosis", "summary", "symptoms", "causes", "advice",
                 "prognosis", "urgency", "confidence", "photo_quality_note", "plant_info", "care",
                 "next_check_days"],
}


LANG_DIRECTIVE = {
    "kk": "\nМАҢЫЗДЫ: барлық мәтін мәндерін ҚАЗАҚ тілінде жаз. IMPORTANT: write ALL text values in Kazakh.",
    "ru": "\nМАҢЫЗДЫ: барлық мәтін мәндерін ОРЫС тілінде жаз. IMPORTANT: write ALL text values in Russian.",
    "en": "\nМАҢЫЗДЫ: барлық мәтін мәндерін АҒЫЛШЫН тілінде жаз. IMPORTANT: write ALL text values in English.",
}


class AnalysisError(Exception):
    """code — клиент оны өз тілінде көрсетеді (busy, unavailable, key, bad_image, too_big, not_configured, bad_json)."""
    def __init__(self, message: str, status: int = 502, code: str = "unavailable"):
        super().__init__(message)
        self.status = status
        self.code = code


def parse_data_url(data_url: str) -> tuple[str, str]:
    """'data:image/jpeg;base64,...' → (mime, base64). Форматы мен өлшемін тексереді."""
    m = re.fullmatch(r"data:(image/[a-z+.-]+);base64,([A-Za-z0-9+/=\s]+)", data_url or "", re.S)
    if not m:
        raise AnalysisError("Фото форматы дұрыс емес.", 400, "bad_image")
    mime, b64 = m.group(1).lower(), re.sub(r"\s+", "", m.group(2))
    if mime not in ALLOWED_MIME:
        raise AnalysisError("Тек JPG, PNG немесе WEBP суреттеріне рұқсат.", 400, "bad_image")
    try:
        raw = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise AnalysisError("Фото деректері бұзылған.", 400, "bad_image")
    if not raw:
        raise AnalysisError("Фото бос.", 400, "bad_image")
    if len(raw) > 10 * 1024 * 1024:
        raise AnalysisError("Фото тым үлкен.", 413, "too_big")
    return mime, b64


def clamp(v, lo, hi, default):
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return default


def normalize(r: dict) -> dict:
    """Модель жауабын тексеріп, шекараларға келтіреді (UI сенімді түрде көрсетуі үшін)."""
    status = r.get("status") if r.get("status") in ("healthy", "warning", "critical") else "warning"
    g, y, b = (clamp(r.get(k), 0, 100, 0.0) for k in ("green_pct", "yellow_pct", "brown_pct"))
    total = g + y + b
    if total > 0:
        g, y, b = (round(v / total * 100, 1) for v in (g, y, b))
    lst = lambda k: [str(s).strip() for s in (r.get(k) or []) if str(s).strip()][:6]
    def txt(v, n):
        t = str(v or "").strip()
        return "" if t.lower() in {"n/a", "na", "-", "—", "жоқ", "белгісіз", "none", "null"} else t[:n]
    sub_obj = lambda k, keys, n: {f: txt((r.get(k) or {}).get(f) if isinstance(r.get(k), dict) else "", n) for f in keys}
    out = {
        "is_plant": bool(r.get("is_plant", True)),
        "plant_name": str(r.get("plant_name") or "").strip()[:80],
        "status": status,
        "health_score": int(clamp(r.get("health_score"), 0, 100, 50)),
        "green_pct": g, "yellow_pct": y, "brown_pct": b,
        "diagnosis": str(r.get("diagnosis") or "").strip()[:80],
        "summary": str(r.get("summary") or "").strip()[:600],
        "symptoms": lst("symptoms"), "causes": lst("causes"), "advice": lst("advice"),
        "urgency": r.get("urgency") if r.get("urgency") in ("low", "medium", "high") else "medium",
        "confidence": round(clamp(r.get("confidence"), 0, 1, 0.5), 2),
        "photo_quality_note": str(r.get("photo_quality_note") or "").strip()[:200],
        "color_explanation": txt(r.get("color_explanation"), 500),
        "prognosis": txt(r.get("prognosis"), 300),
        "plant_info": sub_obj("plant_info", ("latin_name", "family", "origin", "description", "toxicity", "fun_fact"), 400),
        "care": sub_obj("care", ("light", "watering", "temperature", "humidity", "soil", "fertilizer"), 220),
        "next_check_days": int(clamp(r.get("next_check_days"), 1, 30, 7)),
    }
    if not out["is_plant"]:
        # Өсімдік жоқ суретке «өсімдік туралы» және «күтім» деректерін көрсетпейміз
        out["plant_info"] = {k: "" for k in out["plant_info"]}
        out["care"] = {k: "" for k in out["care"]}
        out["color_explanation"] = ""
    return out


def log(msg: str):
    sys.stderr.write(time.strftime("%d/%b/%Y %H:%M:%S ") + msg + "\n")


def call_openai(mime: str, b64: str, plant: str = "", species: str = "", lang: str = "kk") -> dict:
    """Модельдерді кезекпен сынайды; уақытша қатеде (503/429/таймаут) бір рет қайталайды."""
    if not API_KEY:
        raise AnalysisError("ЖИ қызметі баптаулмаған.", 503, "not_configured")
    ctx = ""
    if plant or species:
        ctx = f"\nПайдаланушы бұл өсімдікті «{plant[:60]}» деп атаған" + (f" (түрі: {species[:60]})" if species else "") + "."
    prompt_text = PROMPT.replace("{context}", ctx) + LANG_DIRECTIVE.get(lang, LANG_DIRECTIVE["kk"])
    messages = [{"role": "user", "content": [
        {"type": "text", "text": prompt_text},
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
    ]}]

    started = time.time()
    attempts: list[str] = []
    busy = False
    for model in MODELS:
        body = json.dumps({
            "model": model,
            "messages": messages,
            "temperature": 0.2,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "plant_analysis", "strict": True, "schema": OPENAI_SCHEMA},
            },
        }).encode()

        for attempt in (1, 2):
            left = TOTAL_BUDGET - (time.time() - started)
            if left < 5:
                break
            t0 = time.time()
            req = urllib.request.Request(
                API_URL, data=body, method="POST",
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {API_KEY}"},
            )
            try:
                with urllib.request.urlopen(req, timeout=min(35, left)) as resp:
                    data = json.loads(resp.read())
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = json.loads(e.read()).get("error", {}).get("message", "")[:120]
                except Exception:
                    pass
                attempts.append(f"{model}#{attempt}: HTTP {e.code}")
                log(f"openai {model} try {attempt}: HTTP {e.code} {detail} ({time.time()-t0:.1f}s)")
                if e.code in (401, 403):
                    raise AnalysisError("ЖИ қызметінің кілті жарамсыз.", 502, "key")
                # 429 «insufficient_quota» — лимит/баланс таусылған: қайталаудың мәні жоқ,
                # бірден келесі модельге көшеміз (уақыт үнемделеді).
                quota_exhausted = e.code == 429 and "quota" in detail.lower()
                if e.code in RETRY_CODES and not quota_exhausted:
                    busy = True
                    if attempt == 1:
                        time.sleep(1.5)
                        continue          # сол модельді тағы бір рет
                break                     # 404, quota т.б. — келесі модель
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                attempts.append(f"{model}#{attempt}: {type(e).__name__}")
                log(f"openai {model} try {attempt}: {e} ({time.time()-t0:.1f}s)")
                busy = True
                break                     # таймаут — уақытты үнемдеп, келесі модельге
            try:
                text = data["choices"][0]["message"]["content"]
                result = normalize(json.loads(text))
            except (KeyError, IndexError, TypeError, json.JSONDecodeError):
                attempts.append(f"{model}#{attempt}: bad format")
                log(f"openai {model} try {attempt}: unexpected response format")
                break
            log(f"openai {model} try {attempt}: OK ({time.time()-t0:.1f}s)")
            return {"model": "", "result": result}

    detail = "; ".join(attempts) or "жауап жоқ"
    if busy:
        raise AnalysisError("Талдау сервері қазір жүктелген.", 503, "busy")
    log(f"all models failed: {detail}")
    raise AnalysisError("ЖИ талдауы қазір қолжетімсіз.", 502, "unavailable")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(STATIC_DIR), **kw)

    def log_message(self, fmt, *args):  # кілт ешқашан логқа түспейді, тек жол мен код
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def end_headers(self):
        origin = self.headers.get("Origin", "")
        if origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("X-Content-Type-Options", "nosniff")
        # API жауаптары кэштелмейді; статика әр ашқанда тексеріледі (өзгермесе — 304),
        # сондықтан жаңа деплой бірден көрінеді, ал ауыр файлдар қайта жүктелмейді.
        self.send_header("Cache-Control", "no-store" if self.path.startswith("/api/") else "no-cache")
        super().end_headers()

    def _json(self, status: int, payload: dict):
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _verified_uid(self) -> str | None:
        if not FIREBASE_WEB_API_KEY:
            self._json(503, {"ok": False, "code": "auth_not_configured",
                             "error": "Аккаунт синхрондауы бапталмаған."})
            return None
        header = self.headers.get("Authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        if not token:
            self._json(401, {"ok": False, "code": "unauthorized", "error": "Кіру қажет."})
            return None
        request = urllib.request.Request(
            f"https://identitytoolkit.googleapis.com/v1/accounts:lookup?key={urllib.parse.quote(FIREBASE_WEB_API_KEY, safe='')}",
            data=json.dumps({"idToken": token}).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                result = json.loads(response.read())
            users = result.get("users") or []
            uid = users[0].get("localId") if users else None
            if isinstance(uid, str) and uid:
                return uid
            self._json(401, {"ok": False, "code": "unauthorized", "error": "Аккаунт токені жарамсыз."})
        except urllib.error.HTTPError:
            self._json(401, {"ok": False, "code": "unauthorized", "error": "Аккаунт токені жарамсыз."})
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            self._json(503, {"ok": False, "code": "auth_unavailable", "error": "Аккаунтты тексеру қолжетімсіз."})
        return None

    def _read_limited_body(self, limit: int) -> bytes | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > limit:
            self._json(413, {"ok": False, "code": "too_big", "error": "Сұраныс тым үлкен немесе бос."})
            return None
        body = self.rfile.read(length)
        if len(body) != length:
            self._json(400, {"ok": False, "code": "bad_body", "error": "Сұраныс толық емес."})
            return None
        return body

    def _handle_account_state_get(self):
        uid = self._verified_uid()
        if uid is None:
            return
        try:
            state, updated_at = get_account_state(uid)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, sqlite3.Error) as e:
            log(f"account state read failed: {type(e).__name__}")
            return self._json(502, {"ok": False, "code": "db_unavailable", "error": "Деректерді оқу мүмкін болмады."})
        return self._json(200, {"ok": True, "state": state, "updated_at": updated_at})

    def _handle_account_state_put(self):
        uid = self._verified_uid()
        if uid is None:
            return
        raw = self._read_limited_body(STATE_MAX_BODY)
        if raw is None:
            return
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self._json(400, {"ok": False, "code": "bad_json", "error": "JSON қате."})
        state = payload.get("state") if isinstance(payload, dict) else None
        if not isinstance(state, dict):
            return self._json(400, {"ok": False, "code": "bad_state", "error": "Күй форматы дұрыс емес."})
        plants = state.get("plants", [])
        observations = state.get("observations", [])
        hashes = state.get("photo_hashes", {})
        mimes = state.get("photo_mimes", {})
        if not isinstance(plants, list) or not isinstance(observations, list) or \
                not isinstance(hashes, dict) or not isinstance(mimes, dict) or \
                len(plants) > 5000 or len(observations) > 10000:
            return self._json(400, {"ok": False, "code": "bad_state", "error": "Күй тізімдері дұрыс емес."})
        valid_ids = set()
        for row in observations:
            if not isinstance(row, dict) or not isinstance(row.get("id"), int):
                return self._json(400, {"ok": False, "code": "bad_state", "error": "Скан жазбасы дұрыс емес."})
            photo_id = str(row["id"])
            if re.fullmatch(r"[1-9]\d{0,9}", photo_id):
                valid_ids.add(photo_id)
            row.pop("photo_path", None)
            row["has_original_photo"] = photo_id in hashes
        clean_hashes = {}
        clean_mimes = {}
        for photo_id, digest in hashes.items():
            key = str(photo_id)
            if key not in valid_ids or not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
                return self._json(400, {"ok": False, "code": "bad_state", "error": "Фото тізімі дұрыс емес."})
            clean_hashes[key] = digest.lower()
            mime = mimes.get(key, "image/jpeg")
            if mime not in ALLOWED_MIME:
                return self._json(400, {"ok": False, "code": "bad_state", "error": "Фото форматы дұрыс емес."})
            clean_mimes[key] = mime
        nickname = state.get("nickname", "")
        if not isinstance(nickname, str):
            nickname = ""
        safe_state = {
            "nickname": nickname.strip()[:40],
            "plants": plants,
            "observations": observations,
            "photo_hashes": clean_hashes,
            "photo_mimes": clean_mimes,
        }
        try:
            previous, previous_version = get_account_state(uid)
            expected_version = payload.get("expected_updated_at")
            if expected_version != (previous_version or ""):
                return self._json(409, {"ok": False, "code": "sync_conflict",
                                        "error": "Дерек басқа құрылғыда өзгерді."})
            updated_at = set_account_state(uid, safe_state)
            old_hashes = (previous or {}).get("photo_hashes", {})
            for photo_id in set(old_hashes) - set(clean_hashes):
                delete_account_photo(uid, str(photo_id))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, sqlite3.Error) as e:
            log(f"account state save failed: {type(e).__name__}")
            return self._json(502, {"ok": False, "code": "db_unavailable", "error": "Деректерді сақтау мүмкін болмады."})
        return self._json(200, {"ok": True, "updated_at": updated_at})

    def _handle_account_photo(self, photo_id: str, method: str):
        uid = self._verified_uid()
        if uid is None:
            return
        if not re.fullmatch(r"[1-9]\d{0,9}", photo_id):
            return self._json(400, {"ok": False, "code": "bad_photo_id", "error": "Фото id қате."})
        try:
            if method == "GET":
                data, mime = get_account_photo(uid, photo_id)
                if data is None:
                    return self._json(404, {"ok": False, "code": "not_found", "error": "Фото табылмады."})
                if len(data) > PHOTO_MAX_BODY:
                    return self._json(413, {"ok": False, "code": "too_big", "error": "Фото тым үлкен."})
                self.send_response(200)
                self.send_header("Content-Type", mime or "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            if method == "PUT":
                # Фото PUT жаңа мазмұнды ғана жүктейді; күйдің өзі optimistic
                # version тексеруімен жаңартылады.
                raw = self._read_limited_body(PHOTO_MAX_BODY)
                if raw is None:
                    return
                mime = self.headers.get("Content-Type", "").split(";")[0].lower()
                if mime not in ALLOWED_MIME:
                    return self._json(415, {"ok": False, "code": "bad_photo", "error": "JPG, PNG немесе WEBP фото қажет."})
                put_account_photo(uid, photo_id, raw, mime)
                return self._json(200, {"ok": True})
            delete_account_photo(uid, photo_id)
            return self._json(200, {"ok": True})
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, sqlite3.Error) as e:
            log(f"account photo {method.lower()} failed: {type(e).__name__}")
            return self._json(502, {"ok": False, "code": "storage_unavailable", "error": "Фотоны сақтау мүмкін болмады."})

    def do_OPTIONS(self):  # CORS preflight
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path.startswith("/api/health"):
            return self._json(200, {"ok": True, "ai": bool(API_KEY)})
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/account/state":
            return self._handle_account_state_get()
        match = re.fullmatch(r"/api/account/photos/([^/]+)", path)
        if match:
            return self._handle_account_photo(match.group(1), "GET")
        if path.startswith("/api/state"):
            return self._json(404, {"ok": False, "error": "Бұл ескі ортақ сақтау API-ы өшірілген."})
        return super().do_GET()

    def do_POST(self):
        if not self.path.startswith("/api/analyze"):
            return self._json(404, {"ok": False, "error": "Табылмады"})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            return self._json(413, {"ok": False, "code": "too_big", "error": "Сұраныс тым үлкен немесе бос."})
        try:
            payload = json.loads(self.rfile.read(length))
            mime, b64 = parse_data_url(payload.get("image", ""))
            t0 = time.time()
            lang = str(payload.get("lang", "kk"))
            out = call_openai(mime, b64, str(payload.get("plant", "")), str(payload.get("species", "")),
                              lang if lang in LANG_DIRECTIVE else "kk")
            out.update(ok=True, ms=int((time.time() - t0) * 1000))
            return self._json(200, out)
        except json.JSONDecodeError:
            return self._json(400, {"ok": False, "code": "bad_json", "error": "JSON қате."})
        except AnalysisError as e:
            return self._json(e.status, {"ok": False, "code": e.code, "error": str(e)})

    def do_PUT(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/account/state":
            return self._handle_account_state_put()
        match = re.fullmatch(r"/api/account/photos/([^/]+)", path)
        if match:
            return self._handle_account_photo(match.group(1), "PUT")
        return self._json(404, {"ok": False, "error": "Табылмады"})

    def do_DELETE(self):
        path = urllib.parse.urlsplit(self.path).path
        match = re.fullmatch(r"/api/account/photos/([^/]+)", path)
        if match:
            return self._handle_account_photo(match.group(1), "DELETE")
        return self._json(404, {"ok": False, "error": "Табылмады"})

    def _handle_state_save(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > STATE_MAX_BODY:
            return self._json(413, {"ok": False, "code": "too_big", "error": "Күй деректері тым үлкен немесе бос."})
        try:
            obj = json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            return self._json(400, {"ok": False, "code": "bad_json", "error": "JSON қате."})
        if not isinstance(obj, dict):
            return self._json(400, {"ok": False, "code": "bad_json", "error": "Күй объект болуы керек."})
        try:
            set_state(obj)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, sqlite3.Error) as e:
            log(f"set_state failed: {e}")
            return self._json(502, {"ok": False, "code": "db_unavailable", "error": "Сақтау мүмкін болмады."})
        return self._json(200, {"ok": True})


if __name__ == "__main__":
    if not (STATIC_DIR / "index.html").is_file():
        warning = f"Веб-нұсқа жиналмаған ({STATIC_DIR}). Іске қосыңыз: bash scripts/build_web.sh"
        if os.getenv("RENDER"):     # хостингте бос сайт шықпасын: деплой тоқтайды, ескі нұсқа қалады
            sys.exit(warning)
        print(f"{warning} — тек API жұмыс істейді.")
    print(f"FloraCare: http://{HOST}:{PORT}  (ЖИ: {'қосулы' if API_KEY else 'кілт жоқ'}, модельдер: {', '.join(MODELS)})")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
