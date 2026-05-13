"""
============================================================================
 OPTION A - Enrollment helper for the regular ESP32 + USB webcam build.

 This script does ONE job: it adds a new student/staff member to
 attendance.db by capturing several samples from the PC webcam and
 storing the average 128-D face encoding alongside the RFID UID.

 Typical session:

     $ python enroll_user.py
     RFID UID (hex, e.g. A1B2C3D4): A1B2C3D4
     Full name                   : Alice Khan
     Student/staff ID (optional) : 2025-CS-001
     Number of samples [5]       : 5

     [Webcam window opens. Look at the camera, slowly turn your head a
      little between samples. Press 'q' to quit early.]

     Captured 1/5
     Captured 2/5
     ...
     Saved encoding for Alice Khan (UID=A1B2C3D4).

 Run this on the SAME PC that runs server.py - both use the same
 attendance.db file in this folder.
============================================================================
"""
from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path

import cv2
import face_recognition
import numpy as np

DB_PATH         = Path(__file__).parent / "attendance.db"
PC_WEBCAM_INDEX = 0
DEFAULT_SAMPLES = 5
SAMPLE_GAP_S    = 0.6           # delay between successful captures


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    rfid_uid      TEXT    UNIQUE NOT NULL,
    full_name     TEXT    NOT NULL,
    student_id    TEXT,
    face_encoding BLOB    NOT NULL,
    created_at    TEXT    DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS attendance (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    rfid_uid    TEXT    NOT NULL,
    device      TEXT,
    status      TEXT    NOT NULL,
    distance    REAL,
    timestamp   TEXT    DEFAULT CURRENT_TIMESTAMP
);
"""


def ensure_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def prompt(label: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    raw = input(f"{label}{suffix}: ").strip()
    return raw or (default or "")


def capture_samples_pc(n: int) -> list[np.ndarray]:
    """Open the local PC webcam and collect `n` face encodings."""
    cap = cv2.VideoCapture(PC_WEBCAM_INDEX)
    if not cap.isOpened():
        sys.exit(f"ERROR: cannot open PC webcam index {PC_WEBCAM_INDEX}")

    print("\nWebcam preview opened. Look at the camera. Press 'q' to quit.\n")

    encodings: list[np.ndarray] = []
    last_capture = 0.0

    try:
        while len(encodings) < n:
            ok, frame = cap.read()
            if not ok:
                continue

            rgb   = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            small = cv2.resize(rgb, (0, 0), fx=0.5, fy=0.5)

            locs = face_recognition.face_locations(small, model="hog")
            now  = time.time()

            display = frame.copy()
            for (top, right, bottom, left) in locs:
                cv2.rectangle(display,
                              (left * 2, top * 2),
                              (right * 2, bottom * 2),
                              (0, 255, 0), 2)
            cv2.putText(display,
                        f"Captured {len(encodings)}/{n}",
                        (10, 30),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.8, (0, 255, 0), 2)
            cv2.imshow("Enroll - press q to quit", display)

            # Take a sample if exactly one face is visible and enough
            # time has passed since the last successful capture.
            if len(locs) == 1 and (now - last_capture) >= SAMPLE_GAP_S:
                encs = face_recognition.face_encodings(small, locs)
                if encs:
                    encodings.append(encs[0])
                    last_capture = now
                    print(f"Captured {len(encodings)}/{n}")

            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
    finally:
        cap.release()
        cv2.destroyAllWindows()

    return encodings


def save_user(uid: str, full_name: str, student_id: str,
              encoding: np.ndarray) -> None:
    blob = encoding.astype(np.float64).tobytes()
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute(
            "INSERT INTO users (rfid_uid, full_name, student_id, face_encoding) "
            "VALUES (?, ?, ?, ?)",
            (uid, full_name, student_id or None, blob),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        sys.exit(f"ERROR: UID {uid} already exists in the database.")
    finally:
        conn.close()


def main() -> None:
    ensure_db()

    print("=== Option A enrollment (ESP32 + PC webcam) ===")
    uid        = prompt("RFID UID (hex, e.g. A1B2C3D4)").upper()
    full_name  = prompt("Full name")
    student_id = prompt("Student/staff ID (optional)")

    if not uid or not full_name:
        sys.exit("ERROR: UID and full name are required.")

    try:
        n = int(prompt("Number of samples", str(DEFAULT_SAMPLES)))
    except ValueError:
        n = DEFAULT_SAMPLES
    n = max(1, min(n, 20))

    encs = capture_samples_pc(n)
    if not encs:
        sys.exit("ERROR: no face samples captured.")

    average = np.mean(np.stack(encs, axis=0), axis=0)
    save_user(uid, full_name, student_id, average)

    print(f"\nSaved encoding for {full_name} (UID={uid}) "
          f"using {len(encs)} sample(s).")


if __name__ == "__main__":
    main()
