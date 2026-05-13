"""
============================================================================
 OPTION A - PC server for the regular ESP32 + USB webcam build.

 Two interfaces are exposed by this single Flask process.

 1) Machine-to-machine endpoints used by the ESP32 firmware (NO auth):
       POST /scan        - JSON { uid, device }. Server records the device
                           as "online", looks up the class bound to that
                           device, captures from the webcam, face-matches,
                           returns { status, name, distance }.
       POST /heartbeat   - JSON { device, ip }. Server records the device
                           as "online" with the current timestamp.
       GET  /health      - liveness probe.

 2) Browser-facing dashboard (LOGIN required):
       GET  /login        - Login form.
       POST /login        - Verify credentials, set session.
       GET  /register     - Registration form (creates an instructor account).
       POST /register     - Create instructor + auto-login.
       POST /logout       - Clear session.
       GET  /             - Today's attendance for the active class.
       GET  /classes      - Current instructor's classes only.
       POST /classes/new  - Create a class owned by current instructor.
       POST /classes/<id>/delete   - Delete a class you own.
       POST /classes/<id>/activate - Make this class the active one.
       POST /classes/<id>/bind     - Bind a device (ESP32) to this class.
       GET  /classes/<id>/roster   - View & manage roster (must own class).
       POST /classes/<id>/roster/add    - Add student to class roster.
       POST /classes/<id>/roster/remove - Remove student from class roster.
       GET  /enroll       - Enroll a new student (UID + name + face).
                            Auto-added to active class if you own it.
       GET  /students     - All students system-wide; can delete.
       POST /students/delete/<id> - Remove student + all their attendance.
       GET  /print        - Printable attendance sheet (date + active class).
       GET  /export.csv   - Download attendance for a given date as CSV.
       POST /attendance/delete/<id> - Delete a single attendance row.
       GET  /api/devices  - JSON list of known ESP32 devices + online status.
       GET  /api/users    - JSON list of enrolled users.
       GET  /api/attendance?date=YYYY-MM-DD - JSON attendance for a date.
       POST /api/enroll/listen        - Begin listening for the next card tap.
       GET  /api/enroll/listen/poll   - Returns { active, uid, expires_in }.
       POST /api/enroll/listen/cancel - Stop listening immediately.

 Default account on first run:  username=admin  password=admin
============================================================================
"""

from __future__ import annotations

import csv
import io
import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime
from functools import wraps
from pathlib import Path

import cv2
import face_recognition
import numpy as np
from flask import (Flask, Response, abort, jsonify, redirect,
                   render_template_string, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

# ---------- CONFIGURATION ----------------------------------------------------
DB_PATH              = Path(__file__).parent / "attendance.db"
PC_WEBCAM_INDEX      = 0
WEBCAM_TIMEOUT_S     = 5.0
ENROLL_TIMEOUT_S     = 15.0
ENROLL_SAMPLES       = 5
SAMPLE_GAP_S         = 0.5
FACE_MATCH_TOLERANCE = 0.50
HOST                 = "0.0.0.0"
PORT                 = 5001
SCHOOL_NAME          = "Attendance System"
LISTEN_TIMEOUT_S     = 60
DEVICE_ONLINE_WINDOW_S = 15          # device is "online" if heard within N s

# pbkdf2:sha256 works on every Python build; the Werkzeug 3.x default
# (scrypt) requires hashlib.scrypt which is missing on some Python 3.9
# builds shipped with older OpenSSL.
PW_HASH_METHOD = "pbkdf2:sha256"


def hash_pw(password: str) -> str:
    return generate_password_hash(password, method=PW_HASH_METHOD)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("attendance-A")

# Webcam access must be serialised - it's a single shared device.
camera_lock = threading.Lock()


# ---------- ENROLLMENT-LISTEN STATE -----------------------------------------
listen_lock      = threading.Lock()
LISTEN_ACTIVE    = False
LISTEN_UID       = ""
LISTEN_EXPIRES   = 0.0


def listen_start() -> float:
    global LISTEN_ACTIVE, LISTEN_UID, LISTEN_EXPIRES
    with listen_lock:
        LISTEN_ACTIVE  = True
        LISTEN_UID     = ""
        LISTEN_EXPIRES = time.time() + LISTEN_TIMEOUT_S
        return LISTEN_EXPIRES


def listen_cancel() -> None:
    global LISTEN_ACTIVE, LISTEN_UID, LISTEN_EXPIRES
    with listen_lock:
        LISTEN_ACTIVE  = False
        LISTEN_UID     = ""
        LISTEN_EXPIRES = 0.0


def listen_try_capture(uid: str) -> bool:
    global LISTEN_ACTIVE, LISTEN_UID, LISTEN_EXPIRES
    with listen_lock:
        if not LISTEN_ACTIVE:
            return False
        if time.time() > LISTEN_EXPIRES:
            LISTEN_ACTIVE = False
            return False
        LISTEN_UID    = uid
        LISTEN_ACTIVE = False
        return True


def listen_status() -> dict:
    with listen_lock:
        remaining = max(0.0, LISTEN_EXPIRES - time.time()) if LISTEN_ACTIVE else 0.0
        return {"active": LISTEN_ACTIVE,
                "uid": LISTEN_UID,
                "expires_in": round(remaining, 1)}


def listen_consume_uid() -> str:
    global LISTEN_UID
    with listen_lock:
        uid = LISTEN_UID
        LISTEN_UID = ""
        return uid


# ---------- ACTIVE-CLASS (fallback) -----------------------------------------
active_class_lock = threading.Lock()
ACTIVE_CLASS_ID: int | None = None


def set_active_class(class_id: int | None) -> None:
    global ACTIVE_CLASS_ID
    with active_class_lock:
        ACTIVE_CLASS_ID = class_id


def get_active_class_id() -> int | None:
    with active_class_lock:
        return ACTIVE_CLASS_ID


# ---------- DATABASE ---------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS instructors (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT    UNIQUE NOT NULL,
    password_hash TEXT    NOT NULL,
    full_name     TEXT    NOT NULL,
    created_at    TEXT    DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    rfid_uid      TEXT    UNIQUE NOT NULL,
    full_name     TEXT    NOT NULL,
    student_id    TEXT    NOT NULL,
    face_encoding BLOB    NOT NULL,
    created_at    TEXT    DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS classes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    code            TEXT,
    instructor_name TEXT    NOT NULL,
    created_at      TEXT    DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS class_roster (
    class_id INTEGER NOT NULL REFERENCES classes(id),
    user_id  INTEGER NOT NULL REFERENCES users(id),
    PRIMARY KEY (class_id, user_id)
);

CREATE TABLE IF NOT EXISTS attendance (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    class_id    INTEGER REFERENCES classes(id),
    rfid_uid    TEXT    NOT NULL,
    device      TEXT,
    status      TEXT    NOT NULL,
    distance    REAL,
    timestamp   TEXT    DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS devices (
    name        TEXT PRIMARY KEY,
    last_seen   TEXT,
    last_ip     TEXT,
    created_at  TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


@contextmanager
def db_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """Create tables if missing; run idempotent column migrations; seed
    a default admin account on first start."""
    with db_conn() as c:
        c.executescript(SCHEMA)
        for ddl in [
            "ALTER TABLE attendance ADD COLUMN class_id INTEGER",
            "ALTER TABLE classes    ADD COLUMN instructor_id INTEGER "
            "                                  REFERENCES instructors(id)",
            "ALTER TABLE classes    ADD COLUMN device_name TEXT "
            "                                  REFERENCES devices(name)",
        ]:
            try:
                c.execute(ddl)
                log.info("Migration: %s", ddl.split("ADD COLUMN")[-1].strip())
            except sqlite3.OperationalError:
                pass

        # Seed the default admin on first start.
        n = c.execute("SELECT COUNT(*) FROM instructors").fetchone()[0]
        if n == 0:
            c.execute(
                "INSERT INTO instructors (username, password_hash, full_name) "
                "VALUES (?, ?, ?)",
                ("admin", hash_pw("admin"), "Default Admin"),
            )
            admin_id = c.execute(
                "SELECT id FROM instructors WHERE username = 'admin'"
            ).fetchone()[0]
            c.execute(
                "UPDATE classes SET instructor_id = ? "
                "WHERE instructor_id IS NULL", (admin_id,),
            )
            log.info("Seeded default account  username=admin  password=admin")
    log.info("Database ready at %s", DB_PATH)


# ---------- AUTH HELPERS -----------------------------------------------------
def find_instructor_by_username(username: str) -> sqlite3.Row | None:
    with db_conn() as c:
        return c.execute(
            "SELECT * FROM instructors WHERE username = ?", (username,),
        ).fetchone()


def find_instructor_by_id(iid: int) -> sqlite3.Row | None:
    with db_conn() as c:
        return c.execute(
            "SELECT * FROM instructors WHERE id = ?", (iid,),
        ).fetchone()


def register_instructor(username: str, password: str, full_name: str) -> int:
    with db_conn() as c:
        cur = c.execute(
            "INSERT INTO instructors (username, password_hash, full_name) "
            "VALUES (?, ?, ?)",
            (username, hash_pw(password), full_name),
        )
        return cur.lastrowid


def verify_credentials(username: str, password: str) -> sqlite3.Row | None:
    row = find_instructor_by_username(username)
    if row and check_password_hash(row["password_hash"], password):
        return row
    return None


def current_instructor_id() -> int | None:
    return session.get("instructor_id")


def current_instructor() -> sqlite3.Row | None:
    iid = current_instructor_id()
    if iid is None:
        return None
    return find_instructor_by_id(iid)


def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if current_instructor_id() is None:
            if request.path.startswith("/api/"):
                return jsonify(error="unauthorised"), 401
            return redirect(url_for("login_page", next=request.path))
        return f(*args, **kwargs)
    return wrapper


# ---------- DEVICE HELPERS --------------------------------------------------
def upsert_device(name: str, ip: str) -> None:
    """Record that we just heard from a device."""
    now = datetime.utcnow().isoformat(timespec="seconds")
    with db_conn() as c:
        c.execute(
            "INSERT INTO devices (name, last_seen, last_ip) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET "
            "  last_seen = excluded.last_seen, "
            "  last_ip   = excluded.last_ip",
            (name, now, ip),
        )


def list_devices() -> list[dict]:
    with db_conn() as c:
        rows = c.execute(
            "SELECT d.name, d.last_seen, d.last_ip, "
            "       (SELECT GROUP_CONCAT(c.name, ', ') "
            "          FROM classes c "
            "          WHERE c.device_name = d.name) AS class_names "
            "FROM devices d "
            "ORDER BY d.name COLLATE NOCASE"
        ).fetchall()
    now = datetime.utcnow()
    out = []
    for r in rows:
        seconds_ago: float | None = None
        if r["last_seen"]:
            try:
                seen = datetime.fromisoformat(r["last_seen"])
                seconds_ago = (now - seen).total_seconds()
            except ValueError:
                pass
        out.append({
            "name":        r["name"],
            "last_seen":   r["last_seen"],
            "last_ip":     r["last_ip"],
            "class_names": r["class_names"] or "",
            "seconds_ago": seconds_ago,
            "online": (seconds_ago is not None
                       and seconds_ago <= DEVICE_ONLINE_WINDOW_S),
        })
    return out


def find_class_bound_to_device(device_name: str) -> sqlite3.Row | None:
    with db_conn() as c:
        return c.execute(
            "SELECT * FROM classes WHERE device_name = ?",
            (device_name,),
        ).fetchone()


def bind_class_to_device(class_id: int, device_name: str | None) -> None:
    """Set or clear which device is bound to a class. Also clears any
    other class previously bound to the same device, since a device
    can only feed one class at a time."""
    with db_conn() as c:
        if device_name:
            c.execute(
                "UPDATE classes SET device_name = NULL "
                "WHERE device_name = ? AND id != ?",
                (device_name, class_id),
            )
            c.execute(
                "UPDATE classes SET device_name = ? WHERE id = ?",
                (device_name, class_id),
            )
        else:
            c.execute(
                "UPDATE classes SET device_name = NULL WHERE id = ?",
                (class_id,),
            )


# ---------- FACE PROCESSING (PC webcam) -------------------------------------
def _largest_face_encoding(rgb: np.ndarray) -> np.ndarray | None:
    locs = face_recognition.face_locations(rgb, model="hog")
    if not locs:
        return None
    locs.sort(key=lambda b: (b[2] - b[0]) * (b[1] - b[3]), reverse=True)
    encs = face_recognition.face_encodings(rgb, [locs[0]])
    return encs[0] if encs else None


def open_webcam(retries: int = 4, retry_delay_s: float = 0.4):
    for attempt in range(1, retries + 1):
        cap = cv2.VideoCapture(PC_WEBCAM_INDEX)
        if cap.isOpened():
            if attempt > 1:
                log.info("Webcam opened on attempt %d/%d",
                         attempt, retries)
            return cap
        try:
            cap.release()
        except Exception:
            pass
        log.warning("Webcam open attempt %d/%d failed; retrying",
                    attempt, retries)
        time.sleep(retry_delay_s)
    log.error("PC webcam %d could not be opened after %d attempts",
              PC_WEBCAM_INDEX, retries)
    return None


def grab_face_from_pc_webcam(timeout: float = WEBCAM_TIMEOUT_S
                             ) -> tuple[np.ndarray | None, str]:
    with camera_lock:
        cap = open_webcam()
        if cap is None:
            return None, "no_camera"
        for _ in range(5):
            cap.read()
        try:
            deadline = time.time() + timeout
            while time.time() < deadline:
                ok, frame = cap.read()
                if not ok:
                    continue
                rgb   = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                small = cv2.resize(rgb, (0, 0), fx=0.5, fy=0.5)
                enc   = _largest_face_encoding(small)
                if enc is not None:
                    return enc, "ok"
        finally:
            cap.release()
    return None, "no_face"


def capture_samples_from_pc_webcam(
        n: int = ENROLL_SAMPLES,
        timeout: float = ENROLL_TIMEOUT_S,
) -> tuple[np.ndarray | None, str]:
    with camera_lock:
        cap = open_webcam()
        if cap is None:
            return None, "no_camera"
        for _ in range(5):
            cap.read()
        samples: list[np.ndarray] = []
        last_capture = 0.0
        try:
            deadline = time.time() + timeout
            while time.time() < deadline and len(samples) < n:
                ok, frame = cap.read()
                if not ok:
                    continue
                rgb   = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                small = cv2.resize(rgb, (0, 0), fx=0.5, fy=0.5)
                enc   = _largest_face_encoding(small)
                now   = time.time()
                if enc is not None and (now - last_capture) >= SAMPLE_GAP_S:
                    samples.append(enc)
                    last_capture = now
        finally:
            cap.release()

    if not samples:
        return None, "no_face"
    return np.mean(np.stack(samples, axis=0), axis=0), "ok"


def blob_to_encoding(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float64)


# ---------- BUSINESS LOGIC: users & attendance ------------------------------
def lookup_user(uid: str) -> sqlite3.Row | None:
    with db_conn() as c:
        return c.execute(
            "SELECT id, rfid_uid, full_name, student_id, face_encoding "
            "FROM users WHERE rfid_uid = ?", (uid,),
        ).fetchone()


def list_users() -> list[sqlite3.Row]:
    with db_conn() as c:
        return c.execute(
            "SELECT id, rfid_uid, full_name, student_id, created_at "
            "FROM users ORDER BY full_name COLLATE NOCASE"
        ).fetchall()


def save_user(uid: str, full_name: str, student_id: str,
              encoding: np.ndarray) -> int:
    blob = encoding.astype(np.float64).tobytes()
    with db_conn() as c:
        cur = c.execute(
            "INSERT INTO users (rfid_uid, full_name, student_id, face_encoding) "
            "VALUES (?, ?, ?, ?)",
            (uid, full_name, student_id, blob),
        )
        return cur.lastrowid


def update_user_encoding(uid: str, full_name: str, student_id: str,
                         encoding: np.ndarray) -> None:
    blob = encoding.astype(np.float64).tobytes()
    with db_conn() as c:
        c.execute(
            "UPDATE users SET full_name = ?, student_id = ?, face_encoding = ? "
            "WHERE rfid_uid = ?",
            (full_name, student_id, blob, uid),
        )


def delete_user_by_id(user_id: int) -> None:
    with db_conn() as c:
        c.execute("DELETE FROM attendance   WHERE user_id = ?", (user_id,))
        c.execute("DELETE FROM class_roster WHERE user_id = ?", (user_id,))
        c.execute("DELETE FROM users        WHERE id      = ?", (user_id,))


def already_marked_today(user_id: int, class_id: int | None) -> bool:
    today = date.today().isoformat()
    with db_conn() as c:
        if class_id is None:
            row = c.execute(
                "SELECT 1 FROM attendance "
                "WHERE user_id = ? AND status = 'ok' "
                "AND class_id IS NULL AND date(timestamp) = ?",
                (user_id, today),
            ).fetchone()
        else:
            row = c.execute(
                "SELECT 1 FROM attendance "
                "WHERE user_id = ? AND status = 'ok' "
                "AND class_id = ? AND date(timestamp) = ?",
                (user_id, class_id, today),
            ).fetchone()
    return row is not None


def log_attendance(user_id: int, class_id: int | None, uid: str,
                   device: str, status: str, distance: float | None) -> None:
    with db_conn() as c:
        c.execute(
            "INSERT INTO attendance "
            "(user_id, class_id, rfid_uid, device, status, distance) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, class_id, uid, device, status, distance),
        )


def attendance_for_date(date_str: str,
                        class_id: int | None) -> list[sqlite3.Row]:
    with db_conn() as c:
        base = (
            "SELECT a.id, a.timestamp, u.full_name, u.student_id, "
            "       a.rfid_uid, a.status, a.distance, a.device, "
            "       a.class_id, cls.name AS class_name "
            "FROM attendance a "
            "JOIN users u ON u.id = a.user_id "
            "LEFT JOIN classes cls ON cls.id = a.class_id "
            "WHERE date(a.timestamp) = ?"
        )
        params: tuple = (date_str,)
        if class_id is not None:
            base += " AND a.class_id = ?"
            params = (date_str, class_id)
        base += " ORDER BY a.timestamp DESC"
        return c.execute(base, params).fetchall()


def delete_attendance_row(att_id: int) -> None:
    with db_conn() as c:
        c.execute("DELETE FROM attendance WHERE id = ?", (att_id,))


# ---------- BUSINESS LOGIC: classes & rosters -------------------------------
def list_classes_for_instructor(instructor_id: int) -> list[sqlite3.Row]:
    with db_conn() as c:
        return c.execute(
            "SELECT c.id, c.name, c.code, c.instructor_name, c.created_at, "
            "       c.instructor_id, c.device_name, "
            "       (SELECT COUNT(*) FROM class_roster r WHERE r.class_id = c.id) AS n_students "
            "FROM classes c "
            "WHERE c.instructor_id = ? "
            "ORDER BY c.name COLLATE NOCASE",
            (instructor_id,),
        ).fetchall()


def get_class(class_id: int) -> sqlite3.Row | None:
    with db_conn() as c:
        return c.execute(
            "SELECT id, name, code, instructor_name, instructor_id, "
            "       device_name, created_at "
            "FROM classes WHERE id = ?", (class_id,),
        ).fetchone()


def create_class(name: str, code: str, instructor_id: int,
                 instructor_name: str) -> int:
    with db_conn() as c:
        cur = c.execute(
            "INSERT INTO classes (name, code, instructor_id, instructor_name) "
            "VALUES (?, ?, ?, ?)",
            (name.strip(), code.strip() or None,
             instructor_id, instructor_name),
        )
        return cur.lastrowid


def delete_class_by_id(class_id: int) -> None:
    with db_conn() as c:
        c.execute("DELETE FROM attendance   WHERE class_id = ?", (class_id,))
        c.execute("DELETE FROM class_roster WHERE class_id = ?", (class_id,))
        c.execute("DELETE FROM classes      WHERE id       = ?", (class_id,))


def class_roster(class_id: int) -> list[sqlite3.Row]:
    with db_conn() as c:
        return c.execute(
            "SELECT u.id, u.rfid_uid, u.full_name, u.student_id, u.created_at "
            "FROM users u "
            "JOIN class_roster r ON r.user_id = u.id "
            "WHERE r.class_id = ? "
            "ORDER BY u.full_name COLLATE NOCASE",
            (class_id,),
        ).fetchall()


def users_not_in_class(class_id: int) -> list[sqlite3.Row]:
    with db_conn() as c:
        return c.execute(
            "SELECT id, rfid_uid, full_name, student_id "
            "FROM users WHERE id NOT IN "
            "  (SELECT user_id FROM class_roster WHERE class_id = ?) "
            "ORDER BY full_name COLLATE NOCASE",
            (class_id,),
        ).fetchall()


def add_to_class(class_id: int, user_id: int) -> None:
    with db_conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO class_roster (class_id, user_id) "
            "VALUES (?, ?)",
            (class_id, user_id),
        )


def remove_from_class(class_id: int, user_id: int) -> None:
    with db_conn() as c:
        c.execute(
            "DELETE FROM class_roster WHERE class_id = ? AND user_id = ?",
            (class_id, user_id),
        )


def is_in_class(class_id: int, user_id: int) -> bool:
    with db_conn() as c:
        row = c.execute(
            "SELECT 1 FROM class_roster WHERE class_id = ? AND user_id = ?",
            (class_id, user_id),
        ).fetchone()
    return row is not None


def class_owned_by(class_id: int, instructor_id: int) -> bool:
    cls = get_class(class_id)
    return bool(cls and cls["instructor_id"] == instructor_id)


# ---------- FLASK APP --------------------------------------------------------
app = Flask(__name__)
app.secret_key = "attendance-demo-key-change-me"


# =========================================================================
#  AUTH ROUTES (public)
# =========================================================================
@app.route("/login", methods=["GET", "POST"])
def login_page():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        row      = verify_credentials(username, password)
        if row is None:
            return render_template_string(
                AUTH_LAYOUT_TPL,
                page_title="Log in",
                school_name=SCHOOL_NAME,
                body=render_template_string(LOGIN_TPL, username=username),
                flash="Incorrect username or password.",
                flash_kind="error",
            )
        session["instructor_id"] = row["id"]
        log.info("Login: %s (%s)", row["username"], row["full_name"])
        nxt = request.args.get("next") or url_for("dashboard")
        return redirect(nxt)

    return render_template_string(
        AUTH_LAYOUT_TPL,
        page_title="Log in",
        school_name=SCHOOL_NAME,
        body=render_template_string(LOGIN_TPL, username=""),
        flash="", flash_kind="success",
    )


@app.route("/register", methods=["GET", "POST"])
def register_page():
    if request.method == "POST":
        username  = (request.form.get("username")  or "").strip()
        password  =  request.form.get("password")  or ""
        full_name = (request.form.get("full_name") or "").strip()
        if not username or not password or not full_name:
            return render_template_string(
                AUTH_LAYOUT_TPL,
                page_title="Register",
                school_name=SCHOOL_NAME,
                body=render_template_string(REGISTER_TPL,
                                            username=username,
                                            full_name=full_name),
                flash="Username, password, and full name are required.",
                flash_kind="error",
            )
        if find_instructor_by_username(username):
            return render_template_string(
                AUTH_LAYOUT_TPL,
                page_title="Register",
                school_name=SCHOOL_NAME,
                body=render_template_string(REGISTER_TPL,
                                            username=username,
                                            full_name=full_name),
                flash="That username is already taken.",
                flash_kind="error",
            )
        new_id = register_instructor(username, password, full_name)
        session["instructor_id"] = new_id
        log.info("Registered new instructor %s (%s)", username, full_name)
        return redirect(url_for("dashboard"))

    return render_template_string(
        AUTH_LAYOUT_TPL,
        page_title="Register",
        school_name=SCHOOL_NAME,
        body=render_template_string(REGISTER_TPL,
                                    username="", full_name=""),
        flash="", flash_kind="success",
    )


@app.route("/logout", methods=["POST", "GET"])
def logout():
    session.pop("instructor_id", None)
    return redirect(url_for("login_page"))


# =========================================================================
#  MACHINE-TO-MACHINE ROUTES (ESP32 firmware) - NO AUTH
# =========================================================================
@app.route("/health", methods=["GET"])
def health():
    return jsonify(status="ok",
                   time=datetime.utcnow().isoformat(),
                   build="option_a",
                   active_class_id=get_active_class_id())


@app.route("/heartbeat", methods=["POST"])
def heartbeat():
    payload = request.get_json(silent=True) or {}
    name    = (payload.get("device") or "").strip()
    ip      = (payload.get("ip")     or request.remote_addr or "").strip()
    if not name:
        return jsonify(status="error", reason="missing device"), 400
    upsert_device(name, ip)
    return jsonify(status="ok", recorded_at=datetime.utcnow().isoformat())


@app.route("/scan", methods=["POST"])
def scan():
    payload = request.get_json(silent=True) or {}
    uid     = (payload.get("uid")    or "").strip().upper()
    device  = (payload.get("device") or "").strip() or "unknown"
    ip      = request.remote_addr or ""

    if device != "unknown":
        upsert_device(device, ip)

    if not uid:
        return jsonify(status="unknown", reason="missing uid"), 400

    if listen_try_capture(uid):
        log.info("Captured UID %s for enrollment (no attendance written)", uid)
        return jsonify(status="ok",
                       name="Captured for enrollment",
                       enrolling=True), 200

    # Prefer per-device class binding. Fall back to the global active class.
    bound = find_class_bound_to_device(device)
    active_id = bound["id"] if bound else get_active_class_id()

    if active_id is None:
        log.warning("Scan %s rejected: no class bound to %s and no active class",
                    uid, device)
        return jsonify(status="denied",
                       reason="no_active_class",
                       name=""), 200
    active = get_class(active_id)
    if active is None:
        set_active_class(None)
        return jsonify(status="denied",
                       reason="no_active_class",
                       name=""), 200

    log.info("Scan: uid=%s device=%s class=%s",
             uid, device, active["name"])

    user = lookup_user(uid)
    if user is None:
        log.warning("Unknown UID %s", uid)
        return jsonify(status="unknown", name=""), 200

    if not is_in_class(active_id, user["id"]):
        log.warning("%s not in class %s", user["full_name"], active["name"])
        log_attendance(user["id"], active_id, uid, device, "denied", None)
        return jsonify(status="denied",
                       name=user["full_name"],
                       reason=f"not_in_{active['name']}"), 200

    live_enc, reason = grab_face_from_pc_webcam()
    if live_enc is None:
        log.warning("%s for %s", reason, user["full_name"])
        log_attendance(user["id"], active_id, uid, device, "denied", None)
        return jsonify(status="denied", name=user["full_name"],
                       reason=reason), 200

    stored_enc = blob_to_encoding(user["face_encoding"])
    distance   = float(np.linalg.norm(stored_enc - live_enc))
    matched    = distance <= FACE_MATCH_TOLERANCE

    if matched:
        if already_marked_today(user["id"], active_id):
            log.info("Duplicate scan ignored for %s", user["full_name"])
        else:
            log_attendance(user["id"], active_id, uid, device, "ok", distance)
        log.info("OK  %s (distance=%.3f)", user["full_name"], distance)
        return jsonify(status="ok", name=user["full_name"],
                       distance=distance), 200

    log.warning("Face mismatch for %s (distance=%.3f)",
                user["full_name"], distance)
    log_attendance(user["id"], active_id, uid, device, "denied", distance)
    return jsonify(status="denied", name=user["full_name"],
                   distance=distance), 200


# =========================================================================
#  BROWSER DASHBOARD - LOGIN REQUIRED
# =========================================================================
def render_layout(active: str, page_title: str, body: str,
                  flash: str = "", flash_kind: str = "success") -> str:
    me = current_instructor()
    classes = list_classes_for_instructor(me["id"]) if me else []
    active_id = get_active_class_id()
    active_class = get_class(active_id) if active_id else None
    devices = list_devices()
    online_count = sum(1 for d in devices if d["online"])
    return render_template_string(
        LAYOUT_TPL,
        active=active,
        page_title=page_title,
        body=body,
        flash=flash,
        flash_kind=flash_kind,
        school_name=SCHOOL_NAME,
        today=date.today().isoformat(),
        classes=classes,
        active_class=active_class,
        me=me,
        devices=devices,
        online_count=online_count,
        owns_active=(active_class is not None and me is not None
                     and active_class["instructor_id"] == me["id"]),
    )


@app.route("/", methods=["GET"])
@login_required
def dashboard():
    today     = date.today().isoformat()
    me        = current_instructor()
    active_id = get_active_class_id()
    rows      = attendance_for_date(today, active_id)
    if active_id is None:
        n_students = len(list_users())
    else:
        n_students = len(class_roster(active_id))
    my_classes = list_classes_for_instructor(me["id"])
    active_class = get_class(active_id) if active_id else None
    owns_active = (active_class is not None
                   and active_class["instructor_id"] == me["id"])
    body = render_template_string(
        DASHBOARD_TPL,
        rows=rows,
        users_count=n_students,
        ok_count=sum(1 for r in rows if r["status"] == "ok"),
        denied_count=sum(1 for r in rows if r["status"] == "denied"),
        unknown_count=sum(1 for r in rows if r["status"] == "unknown"),
        today=today,
        active_class_id=active_id,
        active_class=active_class,
        my_classes=my_classes,
        owns_active=owns_active,
    )
    return render_layout("dashboard", "Today's attendance", body)


# ---- classes ------------------------------------------------------------
@app.route("/classes", methods=["GET"])
@login_required
def classes_page():
    me = current_instructor()
    body = render_template_string(
        CLASSES_TPL,
        classes=list_classes_for_instructor(me["id"]),
        active_id=get_active_class_id(),
        devices=list_devices(),
    )
    return render_layout("classes", "My classes", body)


@app.route("/classes/new", methods=["POST"])
@login_required
def classes_new():
    me = current_instructor()
    name = (request.form.get("name") or "").strip()
    code = (request.form.get("code") or "").strip()
    if not name:
        body = render_template_string(
            CLASSES_TPL,
            classes=list_classes_for_instructor(me["id"]),
            active_id=get_active_class_id(),
            devices=list_devices())
        return render_layout("classes", "My classes", body,
                             flash="Class name is required.",
                             flash_kind="error")
    new_id = create_class(name, code, me["id"], me["full_name"])
    log.info("Created class %r (%d) for %s", name, new_id, me["full_name"])
    return redirect(url_for("classes_page"))


@app.route("/classes/<int:class_id>/delete", methods=["POST"])
@login_required
def classes_delete(class_id: int):
    me = current_instructor()
    if not class_owned_by(class_id, me["id"]):
        abort(403)
    if get_active_class_id() == class_id:
        set_active_class(None)
    delete_class_by_id(class_id)
    return redirect(url_for("classes_page"))


@app.route("/classes/<int:class_id>/activate", methods=["POST"])
@login_required
def classes_activate(class_id: int):
    me = current_instructor()
    if not class_owned_by(class_id, me["id"]):
        abort(403)
    cls = get_class(class_id)
    set_active_class(class_id)
    log.info("Active class set to %s (%d) by %s",
             cls["name"], class_id, me["full_name"])
    return redirect(request.referrer or url_for("dashboard"))


@app.route("/classes/deactivate", methods=["POST"])
@login_required
def classes_deactivate():
    set_active_class(None)
    return redirect(request.referrer or url_for("classes_page"))


@app.route("/take-attendance", methods=["POST"])
@login_required
def take_attendance():
    """Form-driven shortcut for the dashboard's Start button: takes a
    class_id from the form body and activates it (must be owned)."""
    me = current_instructor()
    try:
        class_id = int(request.form.get("class_id") or "0")
    except ValueError:
        class_id = 0
    if class_id <= 0 or not class_owned_by(class_id, me["id"]):
        return redirect(url_for("dashboard"))
    set_active_class(class_id)
    cls = get_class(class_id)
    log.info("Started taking attendance for %s (id=%d) by %s",
             cls["name"], class_id, me["full_name"])
    return redirect(url_for("dashboard"))


@app.route("/classes/<int:class_id>/bind", methods=["POST"])
@login_required
def classes_bind(class_id: int):
    me = current_instructor()
    if not class_owned_by(class_id, me["id"]):
        abort(403)
    device_name = (request.form.get("device_name") or "").strip() or None
    bind_class_to_device(class_id, device_name)
    log.info("Bound class %d to device %r", class_id, device_name)
    return redirect(request.referrer or url_for("classes_page"))


@app.route("/classes/<int:class_id>/roster", methods=["GET"])
@login_required
def classes_roster(class_id: int):
    me = current_instructor()
    if not class_owned_by(class_id, me["id"]):
        abort(403)
    cls = get_class(class_id)
    body = render_template_string(
        ROSTER_TPL,
        cls=cls,
        roster=class_roster(class_id),
        candidates=users_not_in_class(class_id),
        is_active=(get_active_class_id() == class_id),
    )
    return render_layout("classes", f"Roster - {cls['name']}", body)


@app.route("/classes/<int:class_id>/roster/add", methods=["POST"])
@login_required
def classes_roster_add(class_id: int):
    me = current_instructor()
    if not class_owned_by(class_id, me["id"]):
        abort(403)
    try:
        user_id = int(request.form.get("user_id") or "0")
    except ValueError:
        user_id = 0
    if user_id:
        add_to_class(class_id, user_id)
    return redirect(url_for("classes_roster", class_id=class_id))


@app.route("/classes/<int:class_id>/roster/remove", methods=["POST"])
@login_required
def classes_roster_remove(class_id: int):
    me = current_instructor()
    if not class_owned_by(class_id, me["id"]):
        abort(403)
    try:
        user_id = int(request.form.get("user_id") or "0")
    except ValueError:
        user_id = 0
    if user_id:
        remove_from_class(class_id, user_id)
    return redirect(url_for("classes_roster", class_id=class_id))


# ---- enroll -------------------------------------------------------------
@app.route("/enroll", methods=["GET", "POST"])
@login_required
def enroll_page():
    me = current_instructor()
    active_id = get_active_class_id()
    owns_active = (active_id is not None
                   and class_owned_by(active_id, me["id"]))

    if request.method == "POST":
        uid        = (request.form.get("uid")        or "").strip().upper()
        full_name  = (request.form.get("full_name")  or "").strip()
        student_id = (request.form.get("student_id") or "").strip()

        missing = []
        if not uid:        missing.append("RFID UID")
        if not full_name:  missing.append("full name")
        if not student_id: missing.append("student ID")
        if missing:
            body = render_template_string(ENROLL_TPL, uid=uid,
                                          full_name=full_name,
                                          student_id=student_id,
                                          active_id=active_id,
                                          owns_active=owns_active)
            return render_layout("enroll", "Enroll student", body,
                                 flash="Required: " + ", ".join(missing) + ".",
                                 flash_kind="error")

        log.info("Enroll request for %s (UID=%s) by %s",
                 full_name, uid, me["full_name"])
        average, reason = capture_samples_from_pc_webcam()
        if average is None:
            body = render_template_string(ENROLL_TPL, uid=uid,
                                          full_name=full_name,
                                          student_id=student_id,
                                          active_id=active_id,
                                          owns_active=owns_active)
            return render_layout(
                "enroll", "Enroll student", body,
                flash=f"Could not capture a face from the webcam "
                      f"(reason: {reason}). Make sure the camera is "
                      "free and try again.",
                flash_kind="error",
            )

        existing = lookup_user(uid)
        try:
            if existing is None:
                user_id = save_user(uid, full_name, student_id, average)
                action  = "Saved"
            else:
                update_user_encoding(uid, full_name, student_id, average)
                user_id = existing["id"]
                action  = "Updated"
        except sqlite3.IntegrityError as exc:
            body = render_template_string(ENROLL_TPL, uid=uid,
                                          full_name=full_name,
                                          student_id=student_id,
                                          active_id=active_id,
                                          owns_active=owns_active)
            return render_layout("enroll", "Enroll student", body,
                                 flash=f"Database error: {exc}",
                                 flash_kind="error")

        if owns_active:
            add_to_class(active_id, user_id)
            class_msg = f" Added to {get_class(active_id)['name']}."
        elif active_id is not None:
            class_msg = (" The currently active class belongs to another "
                         "instructor, so the student was not added to it. "
                         "Open one of your classes to add them.")
        else:
            class_msg = (" No active class set; the student is saved but "
                         "not in any class yet.")

        body = render_template_string(ENROLL_TPL, uid="", full_name="",
                                      student_id="", active_id=active_id,
                                      owns_active=owns_active)
        return render_layout("enroll", "Enroll student", body,
                             flash=f"{action} {full_name} (UID {uid}).{class_msg}",
                             flash_kind="success")

    body = render_template_string(ENROLL_TPL, uid="", full_name="",
                                  student_id="", active_id=active_id,
                                  owns_active=owns_active)
    return render_layout("enroll", "Enroll student", body)


# ---- system-wide students list ------------------------------------------
@app.route("/students", methods=["GET"])
@login_required
def students_page():
    users = list_users()
    body  = render_template_string(STUDENTS_TPL, users=users)
    return render_layout("students", "All students", body)


@app.route("/students/delete/<int:user_id>", methods=["POST"])
@login_required
def students_delete(user_id: int):
    delete_user_by_id(user_id)
    return redirect(url_for("students_page"))


# ---- printable / export -------------------------------------------------
@app.route("/print", methods=["GET"])
@login_required
def print_page():
    date_str = request.args.get("date") or date.today().isoformat()
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        date_str = date.today().isoformat()

    active_id = get_active_class_id()
    cls       = get_class(active_id) if active_id else None
    rows      = attendance_for_date(date_str, active_id)
    body = render_template_string(
        PRINT_TPL,
        date_str=date_str,
        rows=rows,
        cls=cls,
        ok_count=sum(1 for r in rows if r["status"] == "ok"),
        denied_count=sum(1 for r in rows if r["status"] == "denied"),
        unknown_count=sum(1 for r in rows if r["status"] == "unknown"),
    )
    title = f"Attendance sheet - {date_str}"
    if cls:
        title += f" - {cls['name']}"
    return render_layout("print", title, body)


@app.route("/export.csv", methods=["GET"])
@login_required
def export_csv():
    date_str  = request.args.get("date") or date.today().isoformat()
    active_id = get_active_class_id()
    rows      = attendance_for_date(date_str, active_id)

    buf = io.StringIO()
    w   = csv.writer(buf)
    w.writerow(["timestamp", "class", "full_name", "student_id",
                "rfid_uid", "status", "distance", "device"])
    for r in rows:
        w.writerow([r["timestamp"], r["class_name"] or "",
                    r["full_name"], r["student_id"] or "",
                    r["rfid_uid"], r["status"],
                    f"{r['distance']:.3f}" if r["distance"] is not None else "",
                    r["device"] or ""])
    cls_suffix = ""
    if active_id is not None:
        cls = get_class(active_id)
        if cls:
            cls_suffix = "_" + cls["name"].replace(" ", "_")
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition":
                 f"attachment; filename=attendance_{date_str}{cls_suffix}.csv"},
    )


# ---- attendance row delete ----------------------------------------------
@app.route("/attendance/delete/<int:att_id>", methods=["POST"])
@login_required
def attendance_delete(att_id: int):
    delete_attendance_row(att_id)
    return redirect(request.referrer or url_for("dashboard"))


# ---- JSON (auth-required) ----------------------------------------------
@app.route("/attendance", methods=["GET"])
@login_required
def attendance_json():
    today = date.today().isoformat()
    rows  = attendance_for_date(today, get_active_class_id())
    return jsonify([dict(r) for r in rows])


@app.route("/api/attendance", methods=["GET"])
@login_required
def api_attendance():
    date_str = request.args.get("date") or date.today().isoformat()
    cls_id   = get_active_class_id()
    rows     = attendance_for_date(date_str, cls_id)
    return jsonify([dict(r) for r in rows])


@app.route("/api/users", methods=["GET"])
@login_required
def api_users():
    rows = list_users()
    return jsonify([dict(r) for r in rows])


@app.route("/api/devices", methods=["GET"])
@login_required
def api_devices():
    return jsonify(list_devices())


@app.route("/api/enroll/listen", methods=["POST"])
@login_required
def api_enroll_listen_start():
    listen_start()
    return jsonify(active=True, timeout_s=LISTEN_TIMEOUT_S)


@app.route("/api/enroll/listen/cancel", methods=["POST"])
@login_required
def api_enroll_listen_cancel():
    listen_cancel()
    return jsonify(active=False)


@app.route("/api/enroll/listen/poll", methods=["GET"])
@login_required
def api_enroll_listen_poll():
    state = listen_status()
    if state["uid"]:
        state["uid"] = listen_consume_uid()
    return jsonify(state)


# =========================================================================
#  HTML TEMPLATES
# =========================================================================
SHARED_CSS = r"""
  *, *::before, *::after { box-sizing: border-box; }
  body { margin: 0;
         font: 16px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI",
                        Roboto, Helvetica, Arial, sans-serif;
         color: #1f2933; background: #f4f6f8; }
  a { color: #0A3D62; }
  .card { background: white; padding: 1.6rem 1.85rem; border-radius: 10px;
          box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04),
                      0 4px 16px rgba(15, 23, 42, 0.05);
          margin-bottom: 1.5rem; }
  h2 { color: #0A3D62; margin: 0 0 1rem; font-size: 1.35rem;
       letter-spacing: -0.01em; }
  h3 { color: #0A3D62; margin: 1.4rem 0 0.5rem; font-size: 1.05rem; }
  p  { margin: 0.4rem 0; }
  hr { border: 0; border-top: 1px solid #e5e8eb; margin: 1.4rem 0; }
  table { width: 100%; border-collapse: collapse; }
  th { background: #0A3D62; color: white; padding: 0.6rem 0.8rem;
       text-align: left; font-weight: 600; font-size: 0.88rem;
       letter-spacing: 0.02em; }
  th:first-child { border-top-left-radius: 6px; }
  th:last-child  { border-top-right-radius: 6px; }
  td { padding: 0.55rem 0.8rem; border-bottom: 1px solid #eef1f4;
       font-size: 0.95rem; vertical-align: middle; }
  tbody tr:nth-child(even) td { background: #fafbfc; }
  tbody tr:hover td { background: #f1f5f9; }
  .badge { display: inline-block; padding: 2px 10px; border-radius: 999px;
           font-size: 0.78rem; font-weight: 600; text-transform: uppercase;
           letter-spacing: 0.04em; }
  .badge-ok      { background: #d6f3df; color: #14532d; }
  .badge-denied  { background: #fde2e2; color: #8b1a1a; }
  .badge-unknown { background: #fdf0d2; color: #8a5b00; }
  .badge-info    { background: #dbe9f5; color: #0a3d62; }
  .stats { display: grid; grid-template-columns:
              repeat(auto-fit, minmax(170px, 1fr));
           gap: 1rem; margin-bottom: 1.5rem; }
  .stat { background: white; padding: 1.05rem 1.3rem; border-radius: 10px;
          box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04),
                      0 4px 16px rgba(15, 23, 42, 0.05); }
  .stat .num { font-size: 2.1rem; font-weight: 700; color: #0A3D62;
               line-height: 1; letter-spacing: -0.02em; }
  .stat .lbl { font-size: 0.82rem; color: #6c7a89;
               text-transform: uppercase; letter-spacing: 0.06em;
               margin-top: 0.35rem; }
  form.stack { display: grid; gap: 0.9rem; max-width: 540px; }
  form.inline { display: inline-block; margin: 0; }
  label { font-weight: 600; font-size: 0.9rem; display: block;
          margin-bottom: 0.3rem; color: #334e68; }
  input[type=text], input[type=date], input[type=email],
  input[type=number], input[type=password], select, textarea {
    width: 100%; padding: 0.58rem 0.75rem; border: 1px solid #cbd2d9;
    border-radius: 6px; font-size: 0.98rem; font-family: inherit;
    background: white; transition: border-color 0.12s, box-shadow 0.12s; }
  input:focus, select:focus, textarea:focus {
    outline: none; border-color: #0A3D62;
    box-shadow: 0 0 0 3px rgba(10, 61, 98, 0.15); }
  .hint { color: #6c7a89; font-size: 0.85rem; margin-top: 0.25rem; }
  button, .btn {
    background: #0A3D62; color: white; border: none;
    padding: 0.55rem 1.1rem; font-size: 0.93rem; font-family: inherit;
    border-radius: 6px; cursor: pointer; text-decoration: none;
    display: inline-block; transition: background 0.12s; font-weight: 500; }
  button:hover, .btn:hover { background: #073452; }
  .btn-sm { padding: 0.3rem 0.7rem; font-size: 0.82rem; }
  .btn-danger { background: #c0392b; }
  .btn-danger:hover { background: #99291e; }
  .btn-secondary { background: #6c7a89; }
  .btn-secondary:hover { background: #52606d; }
  .btn-ghost { background: transparent; color: #0A3D62;
               border: 1px solid #cbd2d9; }
  .btn-ghost:hover { background: #f4f6f8; }
  .btn-row { display: flex; gap: 0.6rem; flex-wrap: wrap;
             align-items: center; margin-top: 0.4rem; }
  .flash { padding: 0.85rem 1.15rem; border-radius: 8px;
           margin-bottom: 1.3rem; font-weight: 500; }
  .flash-success { background: #d6f3df; color: #14532d;
                    border: 1px solid #b2e2c0; }
  .flash-error   { background: #fde2e2; color: #8b1a1a;
                    border: 1px solid #f2bcbc; }
  .empty { color: #97a4af; font-style: italic; padding: 1.4rem;
           text-align: center; }
  .row-actions { display: flex; gap: 0.4rem; flex-wrap: wrap; }
  .dot { display: inline-block; width: 8px; height: 8px;
         border-radius: 50%; margin-right: 0.4rem; vertical-align: middle; }
  .dot-on  { background: #2ecc71; box-shadow: 0 0 0 2px rgba(46,204,113,0.25); }
  .dot-off { background: #c0392b; }
  code { background: #eef1f4; padding: 1px 6px; border-radius: 4px;
         font-size: 0.86rem; }
  /* Webcam preview with face-positioning guide. Used by the dashboard
     "live" card and the /enroll page. */
  .preview-wrap {
    position: relative; flex: 0 0 auto;
    width: 320px; height: 240px;
    border-radius: 10px; overflow: hidden;
    background: #0A3D62;
    box-shadow: 0 6px 20px rgba(15,23,42,0.18);
  }
  .preview-wrap video {
    width: 100%; height: 100%; object-fit: cover;
    transform: scaleX(-1);    /* mirror so it feels like a mirror */
    display: block; background: #0A3D62;
  }
  .preview-guide {
    position: absolute; inset: 28px 56px;
    border: 2px dashed rgba(246, 196, 83, 0.85);
    border-radius: 50%; pointer-events: none;
  }
  .preview-label {
    position: absolute; bottom: 10px; left: 50%;
    transform: translateX(-50%);
    background: rgba(0,0,0,0.55); color: white;
    padding: 4px 12px; border-radius: 999px; font-size: 0.8rem;
    font-weight: 500; letter-spacing: 0.02em;
  }
  .preview-error {
    position: absolute; inset: 0; display: flex; align-items: center;
    justify-content: center; padding: 1rem; color: #fde2e2;
    text-align: center; font-size: 0.86rem; background: rgba(192,57,43,0.85);
  }
"""


LAYOUT_TPL = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ page_title }} - {{ school_name }}</title>
<style>
""" + SHARED_CSS + r"""
  header { background: linear-gradient(180deg, #0A3D62 0%, #084569 100%);
           color: white; padding: 1rem 1.5rem;
           box-shadow: 0 2px 6px rgba(15,23,42,0.08); }
  header .row { max-width: 1100px; margin: 0 auto; display: flex;
                align-items: center; justify-content: space-between;
                flex-wrap: wrap; gap: 0.9rem; }
  header h1 { margin: 0; font-size: 1.35rem; font-weight: 700;
              letter-spacing: -0.01em; }
  header .meta { font-size: 0.85rem; opacity: 0.88; }
  .pill { display: inline-flex; align-items: center; gap: 0.4rem;
          background: rgba(255,255,255,0.12); padding: 0.4rem 0.85rem;
          border-radius: 999px; font-size: 0.86rem; line-height: 1; }
  .pill.empty   { background: #c0392b; }
  .pill.foreign { background: #b58300; }
  .pill.warn    { background: #b58300; }
  .pill form    { display: inline; margin: 0; }
  .pill button  {
    background: transparent; border: 1px solid rgba(255,255,255,0.45);
    padding: 1px 8px; color: white; font-size: 0.78rem;
    border-radius: 999px; cursor: pointer; margin-left: 0.4rem; }
  .pill button:hover { background: rgba(255,255,255,0.18); }
  #devicesPill { cursor: pointer; }
  #devicesPanel { position: absolute; right: 1.5rem; top: 64px;
                  background: white; color: #1f2933;
                  border-radius: 8px;
                  box-shadow: 0 6px 20px rgba(15,23,42,0.18);
                  padding: 0.6rem 0.7rem; min-width: 280px; display: none;
                  z-index: 50; font-size: 0.92rem; }
  #devicesPanel.open { display: block; }
  #devicesPanel .device-row { display: flex; justify-content: space-between;
    align-items: center; padding: 0.4rem 0.5rem; border-radius: 6px; }
  #devicesPanel .device-row + .device-row { border-top: 1px solid #eef1f4; }
  #devicesPanel .device-row small { color: #6c7a89; }
  .logout {
    color: white; text-decoration: none; font-size: 0.85rem;
    border: 1px solid rgba(255,255,255,0.4); padding: 0.3rem 0.8rem;
    border-radius: 999px; }
  .logout:hover { background: rgba(255,255,255,0.15); }
  nav.tabs { background: #073452; padding: 0 1.5rem; }
  nav.tabs .row { max-width: 1100px; margin: 0 auto; display: flex;
                  flex-wrap: wrap; }
  nav.tabs a { color: #cdd9e3; text-decoration: none; padding: 0.7rem 1.1rem;
               font-size: 0.94rem; border-bottom: 3px solid transparent;
               transition: color 0.12s, background 0.12s; }
  nav.tabs a.active { color: white; border-bottom-color: #f6c453;
                      background: rgba(255,255,255,0.05); }
  nav.tabs a:hover { color: white; }
  main { max-width: 1100px; margin: 2rem auto 4rem; padding: 0 1.5rem; }
  @media print {
    header, nav.tabs, .no-print { display: none !important; }
    body { background: white; }
    main { max-width: none; margin: 0; padding: 0; }
    .card { box-shadow: none; padding: 0; margin: 0 0 0.5rem; }
    th { background: #ddd !important; color: black !important;
         -webkit-print-color-adjust: exact; print-color-adjust: exact; }
    tr:nth-child(even) td { background: white; }
  }
</style>
</head>
<body>
<header class="no-print">
  <div class="row">
    <h1>{{ school_name }}</h1>

    {% if active_class %}
      <span class="pill{% if not owns_active %} foreign{% endif %}">
        Active class:
        <strong>&nbsp;{{ active_class.name }}</strong>
        &middot; {{ active_class.instructor_name }}
        <form method="post" action="{{ url_for('classes_deactivate') }}">
          <button type="submit" title="Stop using this class">Deactivate</button>
        </form>
      </span>
    {% else %}
      <span class="pill empty">No active class</span>
    {% endif %}

    <span class="pill" id="devicesPill" onclick="toggleDevicesPanel()">
      <span class="dot {% if online_count %}dot-on{% else %}dot-off{% endif %}"></span>
      <span id="devicesPillText">
        {% if online_count %}
          {{ online_count }} ESP32 online
        {% else %}
          No ESP32 connected
        {% endif %}
      </span>
    </span>

    <div class="meta">
      {{ today }}
      &middot; <strong>{{ me.full_name }}</strong>
      &middot; <a class="logout" href="{{ url_for('logout') }}">Log out</a>
    </div>
  </div>

  <div id="devicesPanel" class="no-print">
    <div style="font-weight:600; padding: 0.3rem 0.5rem; color:#334e68;">
      ESP32 devices
    </div>
    <div id="devicesPanelBody">
      <div class="empty" style="padding:0.5rem;">Loading...</div>
    </div>
  </div>
</header>
<nav class="tabs no-print">
  <div class="row">
    <a href="{{ url_for('dashboard') }}"
       class="{{ 'active' if active == 'dashboard' }}">Dashboard</a>
    <a href="{{ url_for('classes_page') }}"
       class="{{ 'active' if active == 'classes' }}">My classes</a>
    <a href="{{ url_for('enroll_page') }}"
       class="{{ 'active' if active == 'enroll' }}">Enroll student</a>
    <a href="{{ url_for('students_page') }}"
       class="{{ 'active' if active == 'students' }}">All students</a>
    <a href="{{ url_for('print_page') }}"
       class="{{ 'active' if active == 'print' }}">Attendance sheet</a>
  </div>
</nav>
<main>
  {% if flash %}
    <div class="flash flash-{{ flash_kind }}">{{ flash }}</div>
  {% endif %}
  {{ body|safe }}
</main>

<script>
(function() {
  var pill  = document.getElementById('devicesPill');
  var pillT = document.getElementById('devicesPillText');
  var panel = document.getElementById('devicesPanel');
  var body  = document.getElementById('devicesPanelBody');

  function fmtAgo(seconds) {
    if (seconds === null || seconds === undefined) return 'never';
    if (seconds < 5)    return 'just now';
    if (seconds < 60)   return Math.round(seconds) + 's ago';
    if (seconds < 3600) return Math.round(seconds/60)  + 'm ago';
    return Math.round(seconds/3600) + 'h ago';
  }

  function refresh() {
    fetch('/api/devices').then(function(r){return r.json();}).then(function(devs) {
      var on = 0;
      devs.forEach(function(d){ if (d.online) on++; });
      // Pill summary
      pillT.textContent = devs.length === 0
        ? 'No ESP32 connected'
        : (on + ' / ' + devs.length + ' ESP32 online');
      var dot = pill.querySelector('.dot');
      dot.className = 'dot ' + (on ? 'dot-on' : 'dot-off');

      // Detail panel
      if (devs.length === 0) {
        body.innerHTML =
          '<div class="empty" style="padding:0.6rem;">' +
          'No ESP32 has contacted the server yet.' +
          '</div>';
        return;
      }
      var html = '';
      devs.forEach(function(d) {
        html +=
          '<div class="device-row">' +
            '<div>' +
              '<span class="dot ' + (d.online?'dot-on':'dot-off') + '"></span>' +
              '<strong>' + d.name + '</strong>' +
              (d.class_names
                ? '<br><small>' + d.class_names + '</small>'
                : '<br><small style="color:#97a4af;">not bound</small>') +
            '</div>' +
            '<div style="text-align:right;">' +
              '<div>' + fmtAgo(d.seconds_ago) + '</div>' +
              (d.last_ip ? '<small>' + d.last_ip + '</small>' : '') +
            '</div>' +
          '</div>';
      });
      body.innerHTML = html;
    }).catch(function(){ /* ignore transient errors */ });
  }

  window.toggleDevicesPanel = function() {
    panel.classList.toggle('open');
  };
  document.addEventListener('click', function(ev) {
    if (!panel.contains(ev.target) && ev.target !== pill
        && !pill.contains(ev.target)) {
      panel.classList.remove('open');
    }
  });

  refresh();
  setInterval(refresh, 4000);
})();
</script>
</body>
</html>
"""


AUTH_LAYOUT_TPL = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ page_title }} - {{ school_name }}</title>
<style>
""" + SHARED_CSS + r"""
  body { background:
    linear-gradient(135deg, #0A3D62 0%, #073452 100%);
    min-height: 100vh; display: flex; align-items: center;
    justify-content: center; padding: 2rem 1rem; }
  .auth-wrap { width: 100%; max-width: 410px; }
  .auth-wrap h1 { color: white; text-align: center; margin-bottom: 1.5rem;
                  font-size: 1.7rem; font-weight: 700;
                  letter-spacing: -0.01em; }
  .auth-wrap .card { padding: 1.85rem 1.9rem; }
  .auth-wrap .alt { color: #cdd9e3; text-align: center; margin-top: 1rem;
                    font-size: 0.92rem; }
  .auth-wrap .alt a { color: white; }
</style>
</head>
<body>
<div class="auth-wrap">
  <h1>{{ school_name }}</h1>
  {% if flash %}
    <div class="flash flash-{{ flash_kind }}">{{ flash }}</div>
  {% endif %}
  {{ body|safe }}
</div>
</body>
</html>
"""


LOGIN_TPL = r"""
<div class="card">
  <h2 style="margin-bottom:0.4rem;">Log in</h2>
  <p style="color:#52606d; margin-bottom:1.2rem;">Welcome back, instructor.</p>
  <form class="stack" method="post" action="{{ url_for('login_page') }}">
    <div>
      <label for="username">Username</label>
      <input type="text" id="username" name="username" required
             autocomplete="username" value="{{ username }}" autofocus>
    </div>
    <div>
      <label for="password">Password</label>
      <input type="password" id="password" name="password" required
             autocomplete="current-password">
    </div>
    <div class="btn-row">
      <button type="submit">Log in</button>
    </div>
  </form>
</div>
<p class="alt">
  New instructor?
  <a href="{{ url_for('register_page') }}">Create an account</a>.
</p>
"""


REGISTER_TPL = r"""
<div class="card">
  <h2 style="margin-bottom:0.4rem;">Register</h2>
  <p style="color:#52606d; margin-bottom:1.2rem;">
    Create an instructor account. You'll see only your own classes after
    logging in.
  </p>
  <form class="stack" method="post" action="{{ url_for('register_page') }}">
    <div>
      <label for="full_name">Your full name</label>
      <input type="text" id="full_name" name="full_name" required
             maxlength="80" value="{{ full_name }}"
             placeholder="e.g. Dr. Sara Hassan" autofocus>
    </div>
    <div>
      <label for="username">Username</label>
      <input type="text" id="username" name="username" required
             maxlength="40" value="{{ username }}"
             placeholder="e.g. sara" autocomplete="username">
      <div class="hint">Used to log in. Letters and numbers only.</div>
    </div>
    <div>
      <label for="password">Password</label>
      <input type="password" id="password" name="password" required
             minlength="4" autocomplete="new-password"
             placeholder="At least 4 characters">
    </div>
    <div class="btn-row">
      <button type="submit">Create account</button>
    </div>
  </form>
</div>
<p class="alt">
  Already have an account?
  <a href="{{ url_for('login_page') }}">Log in</a>.
</p>
"""


DASHBOARD_TPL = r"""
{% if active_class and owns_active %}
  <div class="card take-attendance live">
    <div style="flex: 1; min-width: 280px;">
      <div class="live-eyebrow">Taking attendance &middot; live</div>
      <div class="live-title">{{ active_class.name }}</div>
      <div class="live-sub">{{ ok_count }} student(s) recorded so far today.
        Card taps on the ESP32 are being saved to this class.
        Ask each student to look at the preview below and tap their card.</div>
      <form method="post" action="{{ url_for('classes_deactivate') }}"
            style="margin:0; margin-top:0.9rem;">
        <button type="submit" class="btn btn-stop">Stop taking attendance</button>
      </form>
    </div>
    <div class="preview-wrap" id="previewWrap">
      <video id="livePreview" autoplay playsinline muted></video>
      <div class="preview-guide"></div>
      <div class="preview-label" id="previewLabel">Look here</div>
    </div>
  </div>
{% elif active_class and not owns_active %}
  <div class="card take-attendance foreign">
    <div>
      <div class="live-eyebrow">Another instructor is taking attendance</div>
      <div class="live-title">{{ active_class.name }}
        <span style="font-weight:400; color:#52606d; font-size:0.9rem;">
          ({{ active_class.instructor_name }})</span></div>
      <div class="live-sub">Stop their session to start your own, or
        bind one of your classes to its own ESP32 device on the
        <a href="{{ url_for('classes_page') }}">My classes</a> page.</div>
    </div>
    <form method="post" action="{{ url_for('classes_deactivate') }}"
          style="margin:0;">
      <button type="submit" class="btn btn-secondary">Stop their session</button>
    </form>
  </div>
{% else %}
  <div class="card take-attendance start">
    <div>
      <div class="live-eyebrow">Ready to take attendance?</div>
      <div class="live-title">Start attendance for a class</div>
      <div class="live-sub">Once started, every card tap on the bound
        ESP32 will record attendance for the chosen class.</div>
    </div>
    {% if my_classes %}
      <form method="post" action="{{ url_for('take_attendance') }}"
            style="display:flex; gap:0.6rem; flex-wrap:wrap; align-items:center; margin:0;">
        <select name="class_id" required
                style="min-width:220px; padding:0.55rem 0.7rem;">
          {% for c in my_classes %}
            <option value="{{ c['id'] }}">
              {{ c['name'] }}{% if c['code'] %} ({{ c['code'] }}){% endif %}
            </option>
          {% endfor %}
        </select>
        <button type="submit" class="btn btn-start">Start taking attendance</button>
      </form>
    {% else %}
      <a class="btn" href="{{ url_for('classes_page') }}">
        Create your first class
      </a>
    {% endif %}
  </div>
{% endif %}

<style>
  .take-attendance {
    display: flex; flex-wrap: wrap; gap: 1rem;
    align-items: center; justify-content: space-between;
  }
  .take-attendance.start   { border-left: 4px solid #0A3D62; }
  .take-attendance.live    { border-left: 4px solid #2ecc71;
                              background: linear-gradient(180deg,
                                #f3fbf5 0%, white 80%); }
  .take-attendance.foreign { border-left: 4px solid #b58300; }
  .live-eyebrow { font-size: 0.8rem; color: #6c7a89;
                  text-transform: uppercase; letter-spacing: 0.06em;
                  font-weight: 600; }
  .live-title { font-size: 1.45rem; font-weight: 700; color: #0A3D62;
                line-height: 1.2; margin-top: 0.25rem;
                letter-spacing: -0.01em; }
  .live-sub { color: #52606d; font-size: 0.92rem; margin-top: 0.35rem;
              max-width: 520px; }
  .btn-start { background: #2ecc71; }
  .btn-start:hover { background: #1f9b56; }
  .btn-stop  { background: #c0392b; }
  .btn-stop:hover  { background: #99291e; }
</style>

<script>
  (function() {
    var video = document.getElementById('livePreview');
    if (!video) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showPreviewError('Your browser does not support live webcam preview.');
      return;
    }
    navigator.mediaDevices.getUserMedia({
        video: { width: { ideal: 480 }, height: { ideal: 360 } },
        audio: false
      })
      .then(function(stream) {
        video.srcObject = stream;
      })
      .catch(function(err) {
        showPreviewError('Webcam blocked. Allow camera access for this site.');
      });

    function showPreviewError(msg) {
      var wrap = document.getElementById('previewWrap');
      if (!wrap) return;
      var div = document.createElement('div');
      div.className = 'preview-error';
      div.textContent = msg;
      wrap.appendChild(div);
    }

    // Stop the stream when the user navigates away, so the OS releases
    // the webcam quickly (the server might want to grab a frame).
    window.addEventListener('pagehide', function() {
      if (video.srcObject) {
        video.srcObject.getTracks().forEach(function(t){ t.stop(); });
      }
    });
  })();
</script>

<div class="stats">
  <div class="stat"><div class="num">{{ users_count }}</div>
    <div class="lbl">
      {% if active_class_id %}Students in this class{% else %}Total students{% endif %}
    </div></div>
  <div class="stat"><div class="num">{{ ok_count }}</div>
    <div class="lbl">OK today</div></div>
  <div class="stat"><div class="num">{{ denied_count }}</div>
    <div class="lbl">Denied today</div></div>
  <div class="stat"><div class="num">{{ unknown_count }}</div>
    <div class="lbl">Unknown today</div></div>
</div>

<div class="card">
  <h2>Today's attendance &mdash; {{ today }}</h2>
  {% if rows %}
  <table>
    <thead><tr>
      <th>Time</th><th>Name</th><th>Student ID</th>
      <th>RFID UID</th>{% if not active_class_id %}<th>Class</th>{% endif %}
      <th>Status</th><th>Distance</th>
      <th class="no-print"></th>
    </tr></thead>
    <tbody>
    {% for r in rows %}
      <tr>
        <td>{{ r['timestamp'][11:19] }}</td>
        <td>{{ r['full_name'] }}</td>
        <td>{{ r['student_id'] or '' }}</td>
        <td><code>{{ r['rfid_uid'] }}</code></td>
        {% if not active_class_id %}
          <td>{{ r['class_name'] or '—' }}</td>
        {% endif %}
        <td><span class="badge badge-{{ r['status'] }}">{{ r['status'] }}</span></td>
        <td>{{ '%.3f' % r['distance'] if r['distance'] is not none else '' }}</td>
        <td class="no-print">
          <form class="inline" method="post"
                action="{{ url_for('attendance_delete', att_id=r['id']) }}"
                onsubmit="return confirm('Delete this attendance row?');">
            <button type="submit" class="btn btn-sm btn-danger">Delete</button>
          </form>
        </td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
  {% else %}
    <div class="empty">No attendance yet today. Tap a card to record one.</div>
  {% endif %}
  <hr>
  <div class="btn-row">
    <a class="btn" href="{{ url_for('print_page') }}">Open printable sheet</a>
    <a class="btn btn-secondary" href="{{ url_for('export_csv') }}">Download today as CSV</a>
  </div>
</div>
"""


CLASSES_TPL = r"""
<div class="card">
  <h2>My classes</h2>
  <p class="hint">You see only the classes you own. Bind each class to one
    of your ESP32 readers so card taps on that reader go straight to that
    class &mdash; multiple instructors can run attendance at the same time
    on different devices.</p>
  {% if classes %}
  <table>
    <thead><tr>
      <th>Class</th><th>Code</th><th>Device</th>
      <th>Students</th><th>Created</th><th></th>
    </tr></thead>
    <tbody>
    {% for c in classes %}
      <tr>
        <td>
          {{ c['name'] }}
          {% if c['id'] == active_id %}
            <span class="badge badge-info">active</span>
          {% endif %}
        </td>
        <td>{{ c['code'] or '' }}</td>
        <td>
          <form method="post"
                action="{{ url_for('classes_bind', class_id=c['id']) }}"
                style="margin:0; display:flex; gap:0.3rem;">
            <select name="device_name"
                    onchange="this.form.submit()"
                    style="min-width:180px; padding:0.35rem 0.5rem;">
              <option value="" {% if not c['device_name'] %}selected{% endif %}>
                &mdash; not bound &mdash;
              </option>
              {% for d in devices %}
                <option value="{{ d['name'] }}"
                        {% if d['name'] == c['device_name'] %}selected{% endif %}>
                  {{ d['name'] }}{% if d['online'] %} (online){% endif %}
                </option>
              {% endfor %}
              {# If a class is bound to a device we've never heard from,
                 keep that option visible. #}
              {% if c['device_name'] and not (devices|selectattr('name','equalto', c['device_name'])|list) %}
                <option value="{{ c['device_name'] }}" selected>
                  {{ c['device_name'] }} (offline)
                </option>
              {% endif %}
            </select>
          </form>
        </td>
        <td>{{ c['n_students'] }}</td>
        <td>{{ c['created_at'][:10] }}</td>
        <td class="row-actions">
          <a class="btn btn-sm" href="{{ url_for('classes_roster', class_id=c['id']) }}">Roster</a>
          {% if c['id'] != active_id %}
            <form class="inline" method="post"
                  action="{{ url_for('classes_activate', class_id=c['id']) }}">
              <button type="submit" class="btn btn-sm">Set active</button>
            </form>
          {% else %}
            <form class="inline" method="post"
                  action="{{ url_for('classes_deactivate') }}">
              <button type="submit" class="btn btn-sm btn-secondary">Deactivate</button>
            </form>
          {% endif %}
          <form class="inline" method="post"
                action="{{ url_for('classes_delete', class_id=c['id']) }}"
                onsubmit="return confirm('Delete class \'{{ c['name'] }}\' and all its attendance + roster rows? Students themselves are kept.');">
            <button type="submit" class="btn btn-sm btn-danger">Delete</button>
          </form>
        </td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
  {% else %}
    <div class="empty">You don't have any classes yet. Create one below.</div>
  {% endif %}
</div>

<div class="card">
  <h2>Add a new class</h2>
  <form class="stack" method="post" action="{{ url_for('classes_new') }}">
    <div>
      <label for="name">Class name</label>
      <input type="text" id="name" name="name" required maxlength="100"
             placeholder="e.g. Math 101">
    </div>
    <div>
      <label for="code">Code (optional)</label>
      <input type="text" id="code" name="code" maxlength="30"
             placeholder="e.g. MATH101-A">
    </div>
    <div class="btn-row">
      <button type="submit">Create class</button>
    </div>
  </form>
</div>

<div class="card">
  <h3>About device binding</h3>
  <ul>
    <li>Each ESP32 announces itself by a unique <code>device</code> name
        (defined in <code>firmware.ino</code>, default
        <code>esp32-door-1</code>).</li>
    <li>If a class is bound to a device, every tap on that device records
        attendance for that class &mdash; no need to set an "active class"
        first.</li>
    <li>A device can only be bound to one class at a time. Binding it to a
        new class automatically removes it from the old one.</li>
    <li>If no class is bound to the tapping device, the server falls back
        to the global <em>active class</em> (the highlighted one in the
        header).</li>
  </ul>
</div>
"""


ROSTER_TPL = r"""
<div class="card">
  <h2>{{ cls['name'] }}
    {% if is_active %}<span class="badge badge-info">active</span>{% endif %}
  </h2>
  <p style="color:#52606d;">
    Instructor: <strong>{{ cls['instructor_name'] }}</strong>
    {% if cls['code'] %} &middot; Code: {{ cls['code'] }}{% endif %}
    {% if cls['device_name'] %}
      &middot; Bound device: <code>{{ cls['device_name'] }}</code>
    {% endif %}
  </p>
  <div class="btn-row">
    {% if not is_active %}
      <form class="inline" method="post"
            action="{{ url_for('classes_activate', class_id=cls['id']) }}">
        <button type="submit">Set as active class</button>
      </form>
    {% else %}
      <form class="inline" method="post"
            action="{{ url_for('classes_deactivate') }}">
        <button type="submit" class="btn-secondary">Deactivate</button>
      </form>
    {% endif %}
    <a class="btn btn-ghost" href="{{ url_for('classes_page') }}">Back to classes</a>
  </div>
</div>

<div class="card">
  <h3>Roster ({{ roster|length }} student(s))</h3>
  {% if roster %}
  <table>
    <thead><tr>
      <th>Name</th><th>Student ID</th><th>RFID UID</th><th></th>
    </tr></thead>
    <tbody>
    {% for u in roster %}
      <tr>
        <td>{{ u['full_name'] }}</td>
        <td>{{ u['student_id'] or '' }}</td>
        <td><code>{{ u['rfid_uid'] }}</code></td>
        <td>
          <form class="inline" method="post"
                action="{{ url_for('classes_roster_remove', class_id=cls['id']) }}"
                onsubmit="return confirm('Remove {{ u['full_name'] }} from this class?');">
            <input type="hidden" name="user_id" value="{{ u['id'] }}">
            <button type="submit" class="btn btn-sm btn-danger">Remove</button>
          </form>
        </td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
  {% else %}
    <div class="empty">No one in this class yet.</div>
  {% endif %}
</div>

<div class="card">
  <h3>Add an enrolled student to this class</h3>
  {% if candidates %}
    <form class="stack" method="post"
          action="{{ url_for('classes_roster_add', class_id=cls['id']) }}">
      <div>
        <label for="user_id">Student</label>
        <select id="user_id" name="user_id" required>
          <option value="">-- choose --</option>
          {% for u in candidates %}
            <option value="{{ u['id'] }}">
              {{ u['full_name'] }}
              {% if u['student_id'] %}({{ u['student_id'] }}){% endif %}
              &middot; UID {{ u['rfid_uid'] }}
            </option>
          {% endfor %}
        </select>
      </div>
      <div class="btn-row">
        <button type="submit">Add to class</button>
      </div>
    </form>
  {% else %}
    <p class="hint">
      Every enrolled student is already in this class. To add someone new,
      go to <a href="{{ url_for('enroll_page') }}">Enroll student</a>.
    </p>
  {% endif %}
</div>
"""


ENROLL_TPL = r"""
<div class="card">
  <h2>Enroll a new student</h2>
  {% if not active_id %}
    <div class="flash flash-error" style="margin-top:0;">
      No active class is set. The student will be saved but not assigned
      to any class. Activate one of <a href="{{ url_for('classes_page') }}">
      your classes</a> first to auto-add new enrollments to it.
    </div>
  {% elif not owns_active %}
    <div class="flash flash-error" style="margin-top:0;">
      The active class belongs to another instructor. The student will be
      saved but not added to that class. Activate one of
      <a href="{{ url_for('classes_page') }}">your classes</a> instead.
    </div>
  {% endif %}
  <p>Click <strong>Tap card</strong> and have the student tap their RFID
  card on the ESP32 &mdash; the UID will fill in automatically. Then enter
  the name and student ID, ask them to look at the webcam preview on the
  right, and click <strong>Capture and save</strong>. The webcam takes
  five samples automatically; this takes a few seconds.</p>

  <div class="enroll-row">
  <form class="stack" method="post" action="{{ url_for('enroll_page') }}"
        onsubmit="stopEnrollPreview();
                 document.getElementById('busy').style.display='block';
                 document.getElementById('go').disabled=true;">
    <div>
      <label for="uid">RFID UID (hex)</label>
      <div style="display:flex; gap:0.5rem; align-items:stretch;">
        <input type="text" id="uid" name="uid" required maxlength="20"
               pattern="[0-9A-Fa-f]+" value="{{ uid }}"
               placeholder="Tap the card or type the UID" style="flex:1;">
        <button type="button" id="tap-btn" class="btn btn-secondary"
                onclick="startTapMode();">Tap card</button>
      </div>
      <div class="hint" id="tap-hint">
        Click <strong>Tap card</strong>, then have the student tap their
        card on the ESP32. The UID appears automatically. You can also
        type a UID by hand.
      </div>
    </div>
    <div>
      <label for="full_name">Full name</label>
      <input type="text" id="full_name" name="full_name" required
             maxlength="80" value="{{ full_name }}"
             placeholder="e.g. Ahmad Shadeed">
    </div>
    <div>
      <label for="student_id">Student / staff ID</label>
      <input type="text" id="student_id" name="student_id" required
             maxlength="40" value="{{ student_id }}"
             placeholder="e.g. 2024001">
      <div class="hint">Required &mdash; appears on the printed attendance
        sheet and the CSV export.</div>
    </div>
    <div class="btn-row">
      <button id="go" type="submit">Capture and save</button>
      <a class="btn btn-secondary" href="{{ url_for('students_page') }}">
        Cancel</a>
    </div>
    <div id="busy" style="display:none; color:#6c7a89; font-style:italic;">
      Capturing samples from the webcam &mdash; please look at the camera
      and hold still.
    </div>
  </form>
  <div class="preview-wrap" id="enrollPreviewWrap">
    <video id="enrollPreview" autoplay playsinline muted></video>
    <div class="preview-guide"></div>
    <div class="preview-label">Look here</div>
  </div>
  </div>
</div>

<style>
  .enroll-row { display: flex; gap: 1.5rem; flex-wrap: wrap;
                align-items: flex-start; }
  .enroll-row form { flex: 1 1 360px; max-width: 540px; }
  .enroll-row .preview-wrap { flex: 0 0 auto; }
</style>

<div class="card">
  <h3>Tips for a good enrollment</h3>
  <ul>
    <li>Good even lighting on the face. Avoid backlight (a bright window
        behind the student).</li>
    <li>One face in the frame, looking roughly at the camera.</li>
    <li>If a student is already enrolled, submitting again will
        <em>update</em> their photo encoding.</li>
    <li>While the page is waiting for a card tap, that tap will <em>not</em>
        be counted as attendance &mdash; it's only used to read the UID.</li>
  </ul>
</div>

<script>
  (function() {
    var pollTimer = null;
    var btn       = document.getElementById('tap-btn');
    var hint      = document.getElementById('tap-hint');
    var uidField  = document.getElementById('uid');

    function setWaitingUi(active) {
      if (active) {
        btn.disabled = true;
        btn.textContent = 'Waiting...';
        hint.innerHTML = '<strong>Waiting for card tap...</strong> ' +
          'Have the student tap the RC522 now. ' +
          '<a href="#" id="cancel-tap">Cancel</a>';
        var cancelLink = document.getElementById('cancel-tap');
        if (cancelLink) {
          cancelLink.addEventListener('click', function(ev) {
            ev.preventDefault();
            cancelTapMode();
          });
        }
      } else {
        btn.disabled = false;
        btn.textContent = 'Tap card';
      }
    }

    window.startTapMode = function() {
      fetch('/api/enroll/listen', { method: 'POST' })
        .then(function(r) { return r.json(); })
        .then(function() {
          setWaitingUi(true);
          if (pollTimer) clearInterval(pollTimer);
          pollTimer = setInterval(pollTap, 600);
        })
        .catch(function() {
          hint.textContent = 'Could not contact the server. Is it running?';
        });
    };

    function cancelTapMode() {
      fetch('/api/enroll/listen/cancel', { method: 'POST' })
        .finally(stopPolling);
      hint.textContent = 'Cancelled. Click Tap card to try again.';
    }

    function pollTap() {
      fetch('/api/enroll/listen/poll')
        .then(function(r) { return r.json(); })
        .then(function(state) {
          if (state.uid) {
            uidField.value = state.uid.toUpperCase();
            hint.innerHTML = 'Captured UID <code>' + state.uid +
              '</code>. Enter the name and student ID, then click ' +
              '<em>Capture and save</em>.';
            stopPolling();
            document.getElementById('full_name').focus();
          } else if (!state.active) {
            hint.textContent =
              'No card tapped in time. Click Tap card to try again.';
            stopPolling();
          }
        })
        .catch(function() {/* keep polling */});
    }

    function stopPolling() {
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
      setWaitingUi(false);
    }
  })();

  // ----- Live webcam preview ------------------------------------------
  // Shows the student where to look; the dashed yellow oval is the
  // "frame your face here" guide.
  (function() {
    var video = document.getElementById('enrollPreview');
    if (!video) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showEnrollPreviewError(
        'Your browser does not support live webcam preview.');
      return;
    }
    navigator.mediaDevices.getUserMedia({
        video: { width: { ideal: 480 }, height: { ideal: 360 } },
        audio: false,
      })
      .then(function(stream) { video.srcObject = stream; })
      .catch(function() {
        showEnrollPreviewError(
          'Webcam blocked. Allow camera access for this site.');
      });

    function showEnrollPreviewError(msg) {
      var wrap = document.getElementById('enrollPreviewWrap');
      if (!wrap) return;
      var d = document.createElement('div');
      d.className = 'preview-error';
      d.textContent = msg;
      wrap.appendChild(d);
    }

    // Called from the form's onsubmit so the browser releases the camera
    // before the Python server tries to grab it.
    window.stopEnrollPreview = function() {
      if (video.srcObject) {
        video.srcObject.getTracks().forEach(function(t){ t.stop(); });
        video.srcObject = null;
      }
    };
    window.addEventListener('pagehide', function() {
      if (video.srcObject) {
        video.srcObject.getTracks().forEach(function(t){ t.stop(); });
      }
    });
  })();
</script>
"""


STUDENTS_TPL = r"""
<div class="card">
  <h2>All enrolled students ({{ users|length }})</h2>
  <p class="hint">This is the system-wide pool of every student that has
  a face encoding stored. All instructors can see the pool. Use the
  <a href="{{ url_for('classes_page') }}">My classes</a> page to put them
  in your classes.</p>
  {% if users %}
  <table>
    <thead><tr>
      <th>Name</th><th>Student ID</th><th>RFID UID</th>
      <th>Added</th><th class="no-print"></th>
    </tr></thead>
    <tbody>
    {% for u in users %}
      <tr>
        <td>{{ u['full_name'] }}</td>
        <td>{{ u['student_id'] or '' }}</td>
        <td><code>{{ u['rfid_uid'] }}</code></td>
        <td>{{ u['created_at'][:10] }}</td>
        <td class="no-print">
          <form class="inline" method="post"
                action="{{ url_for('students_delete', user_id=u['id']) }}"
                onsubmit="return confirm('Remove {{ u['full_name'] }} from EVERY class and delete all of their attendance? This cannot be undone.');">
            <button type="submit" class="btn btn-sm btn-danger">Remove</button>
          </form>
        </td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
  {% else %}
    <div class="empty">No one enrolled yet.
      <a href="{{ url_for('enroll_page') }}">Enroll a student</a> to begin.</div>
  {% endif %}
</div>
"""


PRINT_TPL = r"""
<div class="card no-print">
  <h2>Attendance sheet</h2>
  {% if not cls %}
    <p class="hint">No class is active &mdash; the sheet below shows
    attendance from <em>all</em> classes. To filter, set one of your
    classes active on the <a href="{{ url_for('classes_page') }}">My classes</a>
    page.</p>
  {% endif %}
  <form method="get" action="{{ url_for('print_page') }}"
        style="display:flex; gap:0.7rem; align-items:end; flex-wrap:wrap;">
    <div>
      <label for="date">Date</label>
      <input type="date" id="date" name="date" value="{{ date_str }}">
    </div>
    <button type="submit">View</button>
    <a class="btn btn-secondary"
       href="{{ url_for('export_csv', date=date_str) }}">Download CSV</a>
    <button type="button" class="btn"
            onclick="window.print()">Print this sheet</button>
  </form>
</div>

<div class="card">
  {% if cls %}
    <h2 style="margin-bottom:0.25rem;">{{ cls['name'] }} &mdash; {{ date_str }}</h2>
    <p style="color:#52606d; margin-top:0;">
      Instructor: <strong>{{ cls['instructor_name'] }}</strong>
      {% if cls['code'] %} &middot; Code: {{ cls['code'] }}{% endif %}
      &middot; {{ rows|length }} scan(s) &middot; {{ ok_count }} OK &middot;
      {{ denied_count }} denied &middot; {{ unknown_count }} unknown
    </p>
  {% else %}
    <h2 style="margin-bottom:0.25rem;">All classes &mdash; {{ date_str }}</h2>
    <p style="color:#52606d; margin-top:0;">
      {{ rows|length }} scan(s) &middot; {{ ok_count }} OK &middot;
      {{ denied_count }} denied &middot; {{ unknown_count }} unknown
    </p>
  {% endif %}

  {% if rows %}
  <table>
    <thead><tr>
      <th>#</th><th>Time</th>{% if not cls %}<th>Class</th>{% endif %}
      <th>Name</th><th>Student ID</th><th>RFID UID</th>
      <th>Status</th><th>Signature</th>
      <th class="no-print"></th>
    </tr></thead>
    <tbody>
    {% for r in rows %}
      <tr>
        <td>{{ loop.index }}</td>
        <td>{{ r['timestamp'][11:19] }}</td>
        {% if not cls %}<td>{{ r['class_name'] or '—' }}</td>{% endif %}
        <td>{{ r['full_name'] }}</td>
        <td>{{ r['student_id'] or '' }}</td>
        <td><code>{{ r['rfid_uid'] }}</code></td>
        <td><span class="badge badge-{{ r['status'] }}">{{ r['status'] }}</span></td>
        <td style="min-width: 140px;">&nbsp;</td>
        <td class="no-print">
          <form class="inline" method="post"
                action="{{ url_for('attendance_delete', att_id=r['id']) }}"
                onsubmit="return confirm('Delete this attendance row?');">
            <button type="submit" class="btn btn-sm btn-danger">×</button>
          </form>
        </td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
  {% else %}
    <div class="empty">No attendance recorded on {{ date_str }}{% if cls %}
      for {{ cls['name'] }}{% endif %}.</div>
  {% endif %}
  <hr>
  <p style="color:#6c7a89; font-size:0.85rem;">
    Instructor signature: ____________________________
    &nbsp;&nbsp;&nbsp; Date: ___________________
  </p>
</div>
"""


# =========================================================================
#  ENTRYPOINT
# =========================================================================
if __name__ == "__main__":
    init_db()
    log.info("Option A server (ESP32 + PC webcam) "
             "listening on %s:%d  (open http://localhost:%d/ in a browser)",
             HOST, PORT, PORT)
    app.run(host=HOST, port=PORT, threaded=True)
