#!/usr/bin/env python3
"""Aplikasi web pencatatan kas & jimpitan Turunan Kring berbasis Python stdlib + SQLite."""

import argparse
import base64
import csv
import datetime
import hashlib
import hmac
import io
import json
import mimetypes
import re
import secrets
import sqlite3
import ssl
import threading
import time
import traceback
import uuid
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "kas.db"
UPLOAD_DIR = BASE_DIR / "uploads"
STATIC_DIR = BASE_DIR / "static"

ALLOWED_UPLOAD_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".pdf"}
MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB
DEFAULT_ADMIN_PASSWORD = "admin123"
SESSION_COOKIE = "tk_session"
SESSION_DAYS = 7


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def hash_password(password: str, salt: bytes = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"{salt.hex()}:{dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, dk_hex = stored.split(":", 1)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), 120_000)
        return hmac.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False


def init_db() -> None:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                full_name TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin', 'user')),
                password_hash TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS residents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT UNIQUE NOT NULL,
                house_no TEXT NOT NULL,
                head_name TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            );
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tx_date TEXT NOT NULL,
                type TEXT NOT NULL CHECK(type IN ('in', 'out')),
                source TEXT NOT NULL DEFAULT 'manual' CHECK(source IN ('manual', 'jimpitan')),
                category TEXT NOT NULL,
                amount INTEGER NOT NULL CHECK(amount > 0),
                note TEXT NOT NULL DEFAULT '',
                proof_file TEXT NOT NULL DEFAULT '',
                resident_id INTEGER REFERENCES residents(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            );
            CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(tx_date);
            CREATE INDEX IF NOT EXISTS idx_tx_source_resident ON transactions(source, resident_id, tx_date);
            """
        )
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES ('jimpitan_nominal', '1000')")
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES ('org_name', 'Turunan 08 Klunting')")
        if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            conn.execute(
                "INSERT INTO users(username, full_name, role, password_hash, active) VALUES (?, ?, 'admin', ?, 1)",
                ("admin", "Administrator", hash_password(DEFAULT_ADMIN_PASSWORD)),
            )


def get_settings(conn: sqlite3.Connection) -> dict:
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    data = {r["key"]: r["value"] for r in rows}
    return {
        "jimpitan_nominal": int(data.get("jimpitan_nominal", "1000")),
        "org_name": data.get("org_name", "Turunan 08 Klunting"),
    }


def save_proof_file(proof_name: str, proof_data: str) -> str:
    """Simpan file bukti base64/data-URL ke uploads/ dan kembalikan nama filenya."""
    if not proof_data:
        return ""
    header, b64 = (proof_data.split(",", 1) if "," in proof_data else ("", proof_data))
    ext = Path(proof_name or "").suffix.lower()
    if not ext and "image/png" in header:
        ext = ".png"
    elif not ext and ("image/jpeg" in header or "image/jpg" in header):
        ext = ".jpg"
    elif not ext and "image/webp" in header:
        ext = ".webp"
    elif not ext and "application/pdf" in header:
        ext = ".pdf"
    if ext not in ALLOWED_UPLOAD_EXT:
        raise ValueError("Format bukti harus JPG, PNG, WEBP, GIF, atau PDF.")
    raw = base64.b64decode(b64, validate=True)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("Ukuran file bukti maksimal 5 MB.")
    filename = f"{datetime.date.today().strftime('%Y%m%d')}_{uuid.uuid4().hex[:10]}{ext}"
    (UPLOAD_DIR / filename).write_bytes(raw)
    return filename


def delete_proof_file(filename: str) -> None:
    if filename:
        target = UPLOAD_DIR / Path(filename).name
        if target.exists() and target.is_file():
            target.unlink()


MAX_AMOUNT = 1_000_000_000_000  # Rp 1 triliun, batas wajar per transaksi
LOGIN_MAX_FAILS = 5
LOGIN_LOCK_SECONDS = 300
_login_fails = {}  # key -> list of timestamps kegagalan
_login_lock = threading.Lock()


class BadRequest(Exception):
    """Input tidak valid; dikembalikan ke klien sebagai HTTP 400."""


def as_str(body: dict, key: str) -> str:
    """Ambil field teks dari body JSON; tolak tipe non-teks."""
    val = body.get(key)
    if val is None:
        return ""
    if isinstance(val, (dict, list, bool)):
        raise BadRequest(f"Field '{key}' harus berupa teks.")
    return str(val).strip()


def as_password(body: dict, key: str = "password") -> str:
    """Seperti as_str tetapi tanpa strip, agar spasi di password tetap dihormati."""
    val = body.get(key)
    if val is None:
        return ""
    if not isinstance(val, str):
        raise BadRequest("Password harus berupa teks.")
    return val


def parse_amount(val) -> int:
    """Nominal harus bilangan bulat positif dan masuk akal; tidak dibulatkan diam-diam."""
    if isinstance(val, bool):
        return 0
    if isinstance(val, float):
        if not val.is_integer():
            raise BadRequest("Nominal harus bilangan bulat (tanpa desimal).")
        val = int(val)
    if isinstance(val, str):
        val = val.strip()
        if not re.fullmatch(r"\d+", val):
            return 0
        val = int(val)
    if not isinstance(val, int):
        return 0
    if val > MAX_AMOUNT:
        raise BadRequest("Nominal terlalu besar.")
    return val


def parse_date(val: str, allow_future: bool = True) -> str:
    """Validasi tanggal format YYYY-MM-DD."""
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", val or ""):
            raise ValueError
        d = datetime.date.fromisoformat(val)
    except ValueError:
        raise BadRequest("Format tanggal tidak valid (gunakan YYYY-MM-DD).")
    if not allow_future and d > datetime.date.today():
        raise BadRequest("Tanggal tidak boleh di masa depan.")
    return d.isoformat()


def login_blocked(key: str) -> bool:
    now = time.time()
    with _login_lock:
        fails = [t for t in _login_fails.get(key, []) if now - t < LOGIN_LOCK_SECONDS]
        _login_fails[key] = fails
        return len(fails) >= LOGIN_MAX_FAILS


def login_record_fail(key: str) -> None:
    with _login_lock:
        _login_fails.setdefault(key, []).append(time.time())


def login_reset(key: str) -> None:
    with _login_lock:
        _login_fails.pop(key, None)


def build_tx_filter(params: dict):
    clauses = []
    args = []
    if params.get("from"):
        clauses.append("t.tx_date >= ?")
        args.append(params["from"])
    if params.get("to"):
        clauses.append("t.tx_date <= ?")
        args.append(params["to"])
    if params.get("type") in ("in", "out"):
        clauses.append("t.type = ?")
        args.append(params["type"])
    if params.get("source") in ("manual", "jimpitan"):
        clauses.append("t.source = ?")
        args.append(params["source"])
    if params.get("q"):
        q = f"%{params['q'].strip()}%"
        clauses.append("(t.category LIKE ? OR t.note LIKE ? OR COALESCE(r.house_no, '') LIKE ? OR COALESCE(r.head_name, '') LIKE ?)")
        args.extend([q, q, q, q])
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, args


def generate_resident_code(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) + 1 AS next_id FROM residents").fetchone()
    idx = row["next_id"]
    while True:
        code = f"KT-{idx:03d}"
        exists = conn.execute("SELECT 1 FROM residents WHERE code = ?", (code,)).fetchone()
        if not exists:
            return code
        idx += 1


class AppHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload: dict, status: int = HTTPStatus.OK, headers: dict = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        if length > MAX_UPLOAD_BYTES * 2:
            raise BadRequest("Ukuran request terlalu besar.")
        data = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Body harus objek JSON.")
        return data

    def _safe(self, handler) -> None:
        """Jalankan handler; input buruk -> 400, error tak terduga -> 500 (bukan koneksi terputus)."""
        try:
            handler()
        except BadRequest as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception:
            traceback.print_exc()
            try:
                self._send_json({"error": "Terjadi kesalahan pada server."}, HTTPStatus.INTERNAL_SERVER_ERROR)
            except Exception:
                pass

    def do_GET(self) -> None:
        self._safe(self._get)

    def do_POST(self) -> None:
        self._safe(self._post)

    def do_PUT(self) -> None:
        self._safe(self._put)

    def do_DELETE(self) -> None:
        self._safe(self._delete)

    def _client_ip(self) -> str:
        """IP asli klien. Header X-Real-IP hanya dipercaya bila request datang dari reverse proxy lokal (Nginx)."""
        peer = self.client_address[0]
        if peer in ("127.0.0.1", "::1"):
            real = (self.headers.get("X-Real-IP") or "").strip()
            if real:
                return real
        return peer

    def _cookie_attrs(self) -> str:
        """Tambahkan Secure bila diakses lewat HTTPS (langsung atau via Nginx)."""
        https = isinstance(self.connection, ssl.SSLSocket) or (
            self.client_address[0] in ("127.0.0.1", "::1")
            and (self.headers.get("X-Forwarded-Proto") or "").lower() == "https"
        )
        return "Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if https else "")

    def _get_session_token(self) -> str:
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        cookie = SimpleCookie()
        cookie.load(raw)
        return cookie[SESSION_COOKIE].value if SESSION_COOKIE in cookie else ""

    def _current_user(self):
        token = self._get_session_token()
        if not token:
            return None
        now_iso = datetime.datetime.now().isoformat(timespec="seconds")
        with get_db() as conn:
            row = conn.execute(
                """
                SELECT u.id, u.username, u.full_name, u.role
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token = ? AND s.expires_at > ? AND u.active = 1
                """,
                (token, now_iso),
            ).fetchone()
        return dict(row) if row else None

    def _require_auth(self, allowed_roles=None):
        user = self._current_user()
        if not user:
            self._send_json({"error": "Silakan login terlebih dahulu."}, HTTPStatus.UNAUTHORIZED)
            return None
        if allowed_roles and user["role"] not in allowed_roles:
            self._send_json({"error": "Akses ditolak. Fitur ini khusus Admin."}, HTTPStatus.FORBIDDEN)
            return None
        return user

    def _send_file(self, path: Path) -> None:
        if not path.exists() or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File tidak ditemukan")
            return
        mime, _ = mimetypes.guess_type(str(path))
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}

        if path == "/api/auth/me":
            with get_db() as conn:
                settings = get_settings(conn)
            user = self._current_user()
            self._send_json({"user": user, "org_name": settings["org_name"]})
            return

        if path.startswith("/uploads/"):
            if not self._require_auth({"admin"}):
                return
            self._send_file(UPLOAD_DIR / Path(path).name)
            return

        if path == "/api/summary":
            if not self._require_auth({"admin"}):
                return
            where, args = build_tx_filter(qs)
            with get_db() as conn:
                rows = conn.execute(
                    f"""
                    SELECT t.*, r.house_no, r.head_name, r.code AS resident_code
                    FROM transactions t
                    LEFT JOIN residents r ON r.id = t.resident_id
                    {where}
                    ORDER BY t.tx_date DESC, t.id DESC
                    """,
                    args,
                ).fetchall()
                totals_filtered = conn.execute(
                    f"""
                    SELECT
                        COALESCE(SUM(CASE WHEN t.type='in' THEN t.amount ELSE 0 END), 0) AS total_in,
                        COALESCE(SUM(CASE WHEN t.type='out' THEN t.amount ELSE 0 END), 0) AS total_out,
                        COALESCE(SUM(CASE WHEN t.source='jimpitan' THEN t.amount ELSE 0 END), 0) AS jimpitan_total
                    FROM transactions t
                    LEFT JOIN residents r ON r.id = t.resident_id
                    {where}
                    """,
                    args,
                ).fetchone()
                overall = conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(CASE WHEN type='in' THEN amount ELSE 0 END), 0) AS total_in,
                        COALESCE(SUM(CASE WHEN type='out' THEN amount ELSE 0 END), 0) AS total_out,
                        COALESCE(SUM(CASE WHEN source='jimpitan' THEN amount ELSE 0 END), 0) AS jimpitan_total
                    FROM transactions
                    """
                ).fetchone()
                settings = get_settings(conn)
            self._send_json(
                {
                    "settings": settings,
                    "overall": {
                        "total_in": overall["total_in"],
                        "total_out": overall["total_out"],
                        "balance": overall["total_in"] - overall["total_out"],
                        "jimpitan_total": overall["jimpitan_total"],
                    },
                    "filtered": {
                        "total_in": totals_filtered["total_in"],
                        "total_out": totals_filtered["total_out"],
                        "balance": totals_filtered["total_in"] - totals_filtered["total_out"],
                        "jimpitan_total": totals_filtered["jimpitan_total"],
                    },
                    "transactions": [dict(r) for r in rows],
                }
            )
            return

        if path == "/api/jimpitan":
            user = self._require_auth({"admin", "user"})
            if not user:
                return
            target_date = qs.get("date") or datetime.date.today().isoformat()
            month = qs.get("month") or target_date[:7]
            with get_db() as conn:
                settings = get_settings(conn)
                residents = conn.execute(
                    """
                    SELECT r.id, r.code, r.house_no, r.head_name,
                           MAX(t.id) AS tx_id,
                           COALESCE(SUM(t.amount), 0) AS paid_amount,
                           MAX(t.created_at) AS paid_at
                    FROM residents r
                    LEFT JOIN transactions t
                        ON t.resident_id = r.id AND t.source = 'jimpitan' AND t.tx_date = ?
                    WHERE r.active = 1
                    GROUP BY r.id, r.code, r.house_no, r.head_name
                    ORDER BY r.house_no ASC, r.head_name ASC
                    """,
                    (target_date,),
                ).fetchall()
                history = conn.execute(
                    """
                    SELECT t.id, t.tx_date, t.amount, t.note, t.created_at,
                           r.house_no, r.head_name, r.code AS resident_code
                    FROM transactions t
                    LEFT JOIN residents r ON r.id = t.resident_id
                    WHERE t.source = 'jimpitan' AND substr(t.tx_date, 1, 7) = ?
                    ORDER BY t.tx_date DESC, t.id DESC
                    """,
                    (month,),
                ).fetchall()
                stats = conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(CASE WHEN tx_date = ? THEN amount ELSE 0 END), 0) AS date_total,
                        COALESCE(SUM(CASE WHEN substr(tx_date, 1, 7) = ? THEN amount ELSE 0 END), 0) AS month_total,
                        COALESCE(SUM(amount), 0) AS all_total
                    FROM transactions
                    WHERE source = 'jimpitan'
                    """,
                    (target_date, month),
                ).fetchone()
            self._send_json(
                {
                    "date": target_date,
                    "month": month,
                    "nominal": settings["jimpitan_nominal"],
                    "org_name": settings["org_name"],
                    "stats": dict(stats),
                    "residents": [dict(r) for r in residents],
                    "history": [dict(h) for h in history] if user["role"] == "admin" else [],
                }
            )
            return

        if path == "/api/residents":
            if not self._require_auth({"admin"}):
                return
            with get_db() as conn:
                rows = conn.execute(
                    "SELECT * FROM residents ORDER BY active DESC, house_no ASC, head_name ASC"
                ).fetchall()
            self._send_json({"residents": [dict(r) for r in rows]})
            return

        if path == "/api/users":
            if not self._require_auth({"admin"}):
                return
            with get_db() as conn:
                rows = conn.execute(
                    "SELECT id, username, full_name, role, active, created_at FROM users ORDER BY role ASC, username ASC"
                ).fetchall()
            self._send_json({"users": [dict(r) for r in rows]})
            return

        if path == "/api/export/csv":
            if not self._require_auth({"admin"}):
                return
            where, args = build_tx_filter(qs)
            with get_db() as conn:
                rows = conn.execute(
                    f"""
                    SELECT t.id, t.tx_date, t.type, t.source, t.category, t.amount, t.note,
                           COALESCE(r.house_no, '') AS house_no,
                           COALESCE(r.head_name, '') AS head_name,
                           t.proof_file, t.created_at
                    FROM transactions t
                    LEFT JOIN residents r ON r.id = t.resident_id
                    {where}
                    ORDER BY t.tx_date DESC, t.id DESC
                    """,
                    args,
                ).fetchall()
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["ID", "Tanggal", "Jenis", "Sumber", "Kategori", "Nominal", "No Rumah", "Kepala Keluarga", "Keterangan", "Bukti", "Dicatat"])
            for r in rows:
                writer.writerow([
                    r["id"],
                    r["tx_date"],
                    "Pemasukan" if r["type"] == "in" else "Pengeluaran",
                    "Jimpitan" if r["source"] == "jimpitan" else "Manual",
                    r["category"],
                    r["amount"],
                    r["house_no"],
                    r["head_name"],
                    r["note"],
                    r["proof_file"],
                    r["created_at"],
                ])
            csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="laporan-turunan-kring.csv"')
            self.send_header("Content-Length", str(len(csv_bytes)))
            self.end_headers()
            self.wfile.write(csv_bytes)
            return

        if path == "/" or path == "":
            self.path = "/index.html"
        super().do_GET()

    def _post(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._read_json()
        except Exception:
            self._send_json({"error": "Body JSON tidak valid."}, HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/auth/login":
            username = as_str(body, "username").lower()
            password = as_password(body)
            limit_key = f"{self._client_ip()}|{username}"
            if login_blocked(limit_key):
                self._send_json(
                    {"error": f"Terlalu banyak percobaan gagal. Coba lagi dalam {LOGIN_LOCK_SECONDS // 60} menit."},
                    HTTPStatus.TOO_MANY_REQUESTS,
                )
                return
            with get_db() as conn:
                user = conn.execute(
                    "SELECT * FROM users WHERE lower(username) = ? AND active = 1",
                    (username,),
                ).fetchone()
                if not user or not verify_password(password, user["password_hash"]):
                    login_record_fail(limit_key)
                    self._send_json({"error": "Username atau password salah."}, HTTPStatus.UNAUTHORIZED)
                    return
                login_reset(limit_key)
                conn.execute(
                    "DELETE FROM sessions WHERE expires_at <= ?",
                    (datetime.datetime.now().isoformat(timespec="seconds"),),
                )
                token = secrets.token_urlsafe(32)
                exp = (datetime.datetime.now() + datetime.timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")
                conn.execute("INSERT INTO sessions(token, user_id, expires_at) VALUES (?, ?, ?)", (token, user["id"], exp))
            cookie_val = f"{SESSION_COOKIE}={token}; {self._cookie_attrs()}; Max-Age={SESSION_DAYS * 86400}"
            self._send_json(
                {
                    "user": {
                        "id": user["id"],
                        "username": user["username"],
                        "full_name": user["full_name"],
                        "role": user["role"],
                    },
                    "default_password": password == DEFAULT_ADMIN_PASSWORD,
                },
                headers={"Set-Cookie": cookie_val},
            )
            return

        if path == "/api/auth/logout":
            token = self._get_session_token()
            if token:
                with get_db() as conn:
                    conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            self._send_json(
                {"ok": True},
                headers={"Set-Cookie": f"{SESSION_COOKIE}=; {self._cookie_attrs()}; Max-Age=0"},
            )
            return

        if path == "/api/transactions":
            if not self._require_auth({"admin"}):
                return
            tx_type = body.get("type")
            category = as_str(body, "category")
            tx_date = parse_date(as_str(body, "tx_date") or datetime.date.today().isoformat())
            note = as_str(body, "note")
            amount = parse_amount(body.get("amount", 0))
            if tx_type not in ("in", "out") or not category or amount <= 0:
                self._send_json({"error": "Jenis, kategori, dan nominal > 0 wajib diisi."}, HTTPStatus.BAD_REQUEST)
                return
            try:
                proof_file = save_proof_file(body.get("proof_name", ""), body.get("proof_data", ""))
            except Exception as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            with get_db() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO transactions(tx_date, type, source, category, amount, note, proof_file)
                    VALUES (?, ?, 'manual', ?, ?, ?, ?)
                    """,
                    (tx_date, tx_type, category, amount, note, proof_file),
                )
                row = conn.execute("SELECT * FROM transactions WHERE id = ?", (cur.lastrowid,)).fetchone()
            self._send_json({"transaction": dict(row)}, HTTPStatus.CREATED)
            return

        if path == "/api/jimpitan/scan":
            if not self._require_auth({"admin", "user"}):
                return
            code = as_str(body, "code")
            tx_date = parse_date(as_str(body, "tx_date") or datetime.date.today().isoformat(), allow_future=False)
            force = body.get("force") is True
            if not code:
                self._send_json({"error": "Kode QR kosong."}, HTTPStatus.BAD_REQUEST)
                return
            with get_db() as conn:
                resident = conn.execute("SELECT * FROM residents WHERE code = ? AND active = 1", (code,)).fetchone()
                if not resident:
                    self._send_json({"error": f"Penduduk dengan kode '{code}' tidak ditemukan / nonaktif."}, HTTPStatus.NOT_FOUND)
                    return
                existing = conn.execute(
                    """
                    SELECT id, amount, created_at FROM transactions
                    WHERE source = 'jimpitan' AND resident_id = ? AND tx_date = ?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (resident["id"], tx_date),
                ).fetchone()
                if existing and not force:
                    self._send_json(
                        {
                            "duplicate": True,
                            "resident": dict(resident),
                            "existing": dict(existing),
                            "message": f"No. Rumah {resident['house_no']} ({resident['head_name']}) sudah tercatat jimpitan pada {tx_date}.",
                        },
                        HTTPStatus.CONFLICT,
                    )
                    return
                nominal = get_settings(conn)["jimpitan_nominal"]
                note = f"Jimpitan No. {resident['house_no']} - {resident['head_name']}"
                cur = conn.execute(
                    """
                    INSERT INTO transactions(tx_date, type, source, category, amount, note, resident_id)
                    VALUES (?, 'in', 'jimpitan', 'Jimpitan', ?, ?, ?)
                    """,
                    (tx_date, nominal, note, resident["id"]),
                )
                tx = conn.execute("SELECT * FROM transactions WHERE id = ?", (cur.lastrowid,)).fetchone()
            self._send_json({"transaction": dict(tx), "resident": dict(resident)}, HTTPStatus.CREATED)
            return

        if path == "/api/residents":
            if not self._require_auth({"admin"}):
                return
            house_no = as_str(body, "house_no")
            head_name = as_str(body, "head_name")
            raw_code = as_str(body, "code")
            if not house_no or not head_name:
                self._send_json({"error": "Nomor rumah dan nama kepala keluarga wajib diisi."}, HTTPStatus.BAD_REQUEST)
                return
            with get_db() as conn:
                code = raw_code or generate_resident_code(conn)
                if not re.match(r"^[A-Za-z0-9_-]{2,32}$", code):
                    self._send_json({"error": "Kode QR hanya boleh berisi huruf, angka, '-' atau '_' (2-32 karakter)."}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    cur = conn.execute(
                        "INSERT INTO residents(code, house_no, head_name, active) VALUES (?, ?, ?, 1)",
                        (code, house_no, head_name),
                    )
                except sqlite3.IntegrityError:
                    self._send_json({"error": f"Kode '{code}' sudah digunakan penduduk lain."}, HTTPStatus.CONFLICT)
                    return
                row = conn.execute("SELECT * FROM residents WHERE id = ?", (cur.lastrowid,)).fetchone()
            self._send_json({"resident": dict(row)}, HTTPStatus.CREATED)
            return

        if path == "/api/users":
            if not self._require_auth({"admin"}):
                return
            username = as_str(body, "username").lower()
            full_name = as_str(body, "full_name")
            role = body.get("role")
            password = as_password(body)
            if not re.match(r"^[a-z0-9_.-]{3,30}$", username) or not full_name or role not in ("admin", "user") or len(password) < 4:
                self._send_json(
                    {"error": "Username (3-30 huruf/angka), nama lengkap, role (admin/user), dan password min 4 karakter wajib valid."},
                    HTTPStatus.BAD_REQUEST,
                )
                return
            with get_db() as conn:
                try:
                    cur = conn.execute(
                        "INSERT INTO users(username, full_name, role, password_hash, active) VALUES (?, ?, ?, ?, 1)",
                        (username, full_name, role, hash_password(password)),
                    )
                except sqlite3.IntegrityError:
                    self._send_json({"error": f"Username '{username}' sudah terdaftar."}, HTTPStatus.CONFLICT)
                    return
                row = conn.execute(
                    "SELECT id, username, full_name, role, active, created_at FROM users WHERE id = ?",
                    (cur.lastrowid,),
                ).fetchone()
            self._send_json({"user": dict(row)}, HTTPStatus.CREATED)
            return

        self._send_json({"error": "Endpoint tidak ditemukan."}, HTTPStatus.NOT_FOUND)

    def _put(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._read_json()
        except Exception:
            self._send_json({"error": "Body JSON tidak valid."}, HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/settings":
            if not self._require_auth({"admin"}):
                return
            with get_db() as conn:
                if "jimpitan_nominal" in body:
                    nominal = parse_amount(body["jimpitan_nominal"])
                    if nominal <= 0:
                        self._send_json({"error": "Nominal jimpitan harus lebih dari 0."}, HTTPStatus.BAD_REQUEST)
                        return
                    conn.execute(
                        "INSERT INTO settings(key, value) VALUES('jimpitan_nominal', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (str(nominal),),
                    )
                if "org_name" in body and str(body["org_name"]).strip():
                    conn.execute(
                        "INSERT INTO settings(key, value) VALUES('org_name', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (str(body["org_name"]).strip(),),
                    )
                settings = get_settings(conn)
            self._send_json({"settings": settings})
            return

        m_tx = re.fullmatch(r"/api/transactions/(\d+)", path)
        if m_tx:
            if not self._require_auth({"admin"}):
                return
            tx_id = int(m_tx.group(1))
            tx_type = body.get("type")
            category = as_str(body, "category")
            tx_date = parse_date(as_str(body, "tx_date"))
            note = as_str(body, "note")
            amount = parse_amount(body.get("amount", 0))
            if tx_type not in ("in", "out") or not category or amount <= 0:
                self._send_json({"error": "Data transaksi tidak lengkap atau nominal <= 0."}, HTTPStatus.BAD_REQUEST)
                return
            with get_db() as conn:
                old = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
                if not old:
                    self._send_json({"error": "Transaksi tidak ditemukan."}, HTTPStatus.NOT_FOUND)
                    return
                if old["source"] == "jimpitan":
                    # Jimpitan selalu pemasukan berkategori 'Jimpitan' agar total & status KK tetap konsisten.
                    if tx_type != "in":
                        self._send_json({"error": "Transaksi jimpitan harus tetap berjenis Pemasukan."}, HTTPStatus.BAD_REQUEST)
                        return
                    category = "Jimpitan"
                    if tx_date > datetime.date.today().isoformat():
                        raise BadRequest("Tanggal jimpitan tidak boleh di masa depan.")
                proof_file = old["proof_file"]
                if body.get("remove_proof"):
                    delete_proof_file(proof_file)
                    proof_file = ""
                if body.get("proof_data"):
                    try:
                        new_proof = save_proof_file(body.get("proof_name", ""), body["proof_data"])
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    delete_proof_file(proof_file)
                    proof_file = new_proof
                conn.execute(
                    """
                    UPDATE transactions
                    SET tx_date=?, type=?, category=?, amount=?, note=?, proof_file=?
                    WHERE id=?
                    """,
                    (tx_date, tx_type, category, amount, note, proof_file, tx_id),
                )
                row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            self._send_json({"transaction": dict(row)})
            return

        m_res = re.fullmatch(r"/api/residents/(\d+)", path)
        if m_res:
            if not self._require_auth({"admin"}):
                return
            res_id = int(m_res.group(1))
            house_no = as_str(body, "house_no")
            head_name = as_str(body, "head_name")
            code = as_str(body, "code")
            if not house_no or not head_name or not re.match(r"^[A-Za-z0-9_-]{2,32}$", code):
                self._send_json({"error": "Data penduduk atau kode QR tidak valid."}, HTTPStatus.BAD_REQUEST)
                return
            with get_db() as conn:
                old = conn.execute("SELECT active FROM residents WHERE id = ?", (res_id,)).fetchone()
                if not old:
                    self._send_json({"error": "Penduduk tidak ditemukan."}, HTTPStatus.NOT_FOUND)
                    return
                # Status hanya berubah bila field 'active' dikirim; jika tidak, pertahankan status lama.
                active = (1 if body["active"] else 0) if "active" in body else old["active"]
                try:
                    cur = conn.execute(
                        "UPDATE residents SET house_no=?, head_name=?, code=?, active=? WHERE id=?",
                        (house_no, head_name, code, active, res_id),
                    )
                except sqlite3.IntegrityError:
                    self._send_json({"error": f"Kode '{code}' sudah digunakan penduduk lain."}, HTTPStatus.CONFLICT)
                    return
                if cur.rowcount == 0:
                    self._send_json({"error": "Penduduk tidak ditemukan."}, HTTPStatus.NOT_FOUND)
                    return
                row = conn.execute("SELECT * FROM residents WHERE id = ?", (res_id,)).fetchone()
            self._send_json({"resident": dict(row)})
            return

        m_usr = re.fullmatch(r"/api/users/(\d+)", path)
        if m_usr:
            actor = self._require_auth({"admin"})
            if not actor:
                return
            uid = int(m_usr.group(1))
            full_name = as_str(body, "full_name")
            role = body.get("role")
            active = 1 if body.get("active", True) else 0
            new_pw = as_password(body)
            if not full_name or role not in ("admin", "user") or (new_pw and len(new_pw) < 4):
                self._send_json({"error": "Data user tidak valid (password baru min 4 karakter)."}, HTTPStatus.BAD_REQUEST)
                return
            if uid == actor["id"] and (role != "admin" or active == 0):
                self._send_json({"error": "Tidak bisa menonaktifkan atau menurunkan role akun sendiri."}, HTTPStatus.BAD_REQUEST)
                return
            with get_db() as conn:
                old = conn.execute("SELECT id FROM users WHERE id = ?", (uid,)).fetchone()
                if not old:
                    self._send_json({"error": "User tidak ditemukan."}, HTTPStatus.NOT_FOUND)
                    return
                if new_pw:
                    conn.execute(
                        "UPDATE users SET full_name=?, role=?, active=?, password_hash=? WHERE id=?",
                        (full_name, role, active, hash_password(new_pw), uid),
                    )
                else:
                    conn.execute(
                        "UPDATE users SET full_name=?, role=?, active=? WHERE id=?",
                        (full_name, role, active, uid),
                    )
                if active == 0:
                    conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
                row = conn.execute(
                    "SELECT id, username, full_name, role, active, created_at FROM users WHERE id = ?", (uid,)
                ).fetchone()
            self._send_json({"user": dict(row)})
            return

        self._send_json({"error": "Endpoint tidak ditemukan."}, HTTPStatus.NOT_FOUND)

    def _delete(self) -> None:
        path = urlparse(self.path).path
        m_tx = re.fullmatch(r"/api/transactions/(\d+)", path)
        if m_tx:
            if not self._require_auth({"admin"}):
                return
            tx_id = int(m_tx.group(1))
            with get_db() as conn:
                old = conn.execute("SELECT proof_file FROM transactions WHERE id = ?", (tx_id,)).fetchone()
                if not old:
                    self._send_json({"error": "Transaksi tidak ditemukan."}, HTTPStatus.NOT_FOUND)
                    return
                conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
                delete_proof_file(old["proof_file"])
            self._send_json({"ok": True})
            return

        m_res = re.fullmatch(r"/api/residents/(\d+)", path)
        if m_res:
            if not self._require_auth({"admin"}):
                return
            res_id = int(m_res.group(1))
            with get_db() as conn:
                cur = conn.execute("DELETE FROM residents WHERE id = ?", (res_id,))
                if cur.rowcount == 0:
                    self._send_json({"error": "Penduduk tidak ditemukan."}, HTTPStatus.NOT_FOUND)
                    return
            self._send_json({"ok": True})
            return

        m_usr = re.fullmatch(r"/api/users/(\d+)", path)
        if m_usr:
            actor = self._require_auth({"admin"})
            if not actor:
                return
            uid = int(m_usr.group(1))
            if uid == actor["id"]:
                self._send_json({"error": "Tidak dapat menghapus akun yang sedang digunakan."}, HTTPStatus.BAD_REQUEST)
                return
            with get_db() as conn:
                cur = conn.execute("DELETE FROM users WHERE id = ?", (uid,))
                if cur.rowcount == 0:
                    self._send_json({"error": "User tidak ditemukan."}, HTTPStatus.NOT_FOUND)
                    return
            self._send_json({"ok": True})
            return

        self._send_json({"error": "Endpoint tidak ditemukan."}, HTTPStatus.NOT_FOUND)


def create_server(host: str = "127.0.0.1", port: int = 8000, cert: str = "", key: str = "") -> ThreadingHTTPServer:
    init_db()
    server = ThreadingHTTPServer((host, port), AppHandler)
    if cert and key:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=cert, keyfile=key)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Server Kas & Jimpitan Turunan Kring")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--cert", default="", help="Path SSL cert PEM (opsional untuk kamera HP via LAN)")
    parser.add_argument("--key", default="", help="Path SSL private key PEM")
    args = parser.parse_args()

    srv = create_server(args.host, args.port, args.cert, args.key)
    with get_db() as _conn:
        for _u in _conn.execute("SELECT username, password_hash FROM users WHERE active = 1").fetchall():
            if verify_password(DEFAULT_ADMIN_PASSWORD, _u["password_hash"]):
                print(f"PERINGATAN: akun '{_u['username']}' masih memakai password default. Segera ganti di menu User & Role.")
    proto = "https" if (args.cert and args.key) else "http"
    print(f"Turunan Kring berjalan di {proto}://{args.host}:{args.port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nServer dihentikan.")
