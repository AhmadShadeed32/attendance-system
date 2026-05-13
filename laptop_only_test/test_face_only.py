"""
============================================================================
 LAPTOP-ONLY FACE RECOGNITION TEST
 ---------------------------------------------------------------------------
 Validates the facial recognition pipeline using just your laptop webcam.
 No ESP32, no RFID, no HTTP server. This script is the fastest way to:

   1. Confirm OpenCV + face_recognition install correctly on your machine.
   2. Verify your webcam opens and gives a usable picture.
   3. See how well the library recognises YOUR face under YOUR lighting.
   4. Tune FACE_MATCH_TOLERANCE before you wire up the hardware.

 Usage:
   python test_face_only.py --enroll "Your Name"   # save 5 samples
   python test_face_only.py --list                  # show enrolled people
   python test_face_only.py --clear                 # wipe the test DB
   python test_face_only.py                         # live recognition

 Press 'q' to close any window.

 Dependencies (already in ../requirements.txt):
     pip install opencv-python face_recognition numpy
   On Linux you may also need:
     sudo apt install cmake libopenblas-dev liblapack-dev
   On macOS: when you first run this, the OS will ask for Camera
     permission for whichever terminal/app launched Python. Allow it.
============================================================================
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

import cv2
import face_recognition
import numpy as np

# --------- CONFIGURATION -----------------------------------------------------
DB_PATH              = Path(__file__).parent / "face_test.db"
WEBCAM_INDEX         = 0          # 0 = default webcam; try 1 if you have two
DEFAULT_SAMPLES      = 5          # how many face samples to average on enrol
SAMPLE_GAP_S         = 0.6        # min seconds between successful captures
FACE_MATCH_TOLERANCE = 0.50       # same as the production servers


SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT    UNIQUE NOT NULL,
    face_encoding BLOB    NOT NULL,
    created_at    TEXT    DEFAULT CURRENT_TIMESTAMP
);
"""


def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    return conn


def encode_largest_face(rgb: np.ndarray):
    """Return (encoding, location) for the largest face in `rgb`,
    or (None, None) if no face is found."""
    locs = face_recognition.face_locations(rgb, model="hog")
    if not locs:
        return None, None
    locs.sort(key=lambda b: (b[2] - b[0]) * (b[1] - b[3]), reverse=True)
    encs = face_recognition.face_encodings(rgb, [locs[0]])
    return (encs[0] if encs else None), locs[0]


# --------- ENROL -------------------------------------------------------------
def cmd_enroll(name: str) -> None:
    name = name.strip()
    if not name:
        sys.exit("ERROR: --enroll requires a non-empty name.")

    cap = cv2.VideoCapture(WEBCAM_INDEX)
    if not cap.isOpened():
        sys.exit(f"ERROR: cannot open webcam {WEBCAM_INDEX}.")

    print(f"\nEnrolling '{name}'. Look at the camera. "
          "Move your head a little between samples. Press 'q' to abort.\n")

    encodings: list[np.ndarray] = []
    last_ts = 0.0

    try:
        while len(encodings) < DEFAULT_SAMPLES:
            ok, frame = cap.read()
            if not ok:
                continue

            rgb   = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            small = cv2.resize(rgb, (0, 0), fx=0.5, fy=0.5)

            enc, loc = encode_largest_face(small)
            now = time.time()

            display = frame.copy()
            if loc is not None:
                top, right, bottom, left = [c * 2 for c in loc]
                cv2.rectangle(display, (left, top), (right, bottom),
                              (0, 255, 0), 2)
            cv2.putText(display,
                        f"Captured {len(encodings)}/{DEFAULT_SAMPLES}",
                        (10, 30),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.8, (0, 255, 0), 2)
            cv2.imshow("Enroll (press q to quit)", display)

            if enc is not None and (now - last_ts) >= SAMPLE_GAP_S:
                encodings.append(enc)
                last_ts = now
                print(f"  Sample {len(encodings)}/{DEFAULT_SAMPLES}")

            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
    finally:
        cap.release()
        cv2.destroyAllWindows()

    if not encodings:
        sys.exit("ERROR: no samples captured.")

    average = np.mean(np.stack(encodings), axis=0)
    blob    = average.astype(np.float64).tobytes()

    conn = db_connect()
    try:
        conn.execute(
            "INSERT INTO people (name, face_encoding) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET face_encoding = excluded.face_encoding",
            (name, blob),
        )
        conn.commit()
    finally:
        conn.close()

    print(f"\nSaved encoding for '{name}' "
          f"({len(encodings)} samples averaged).")


# --------- LIST / CLEAR ------------------------------------------------------
def cmd_list() -> None:
    conn = db_connect()
    rows = conn.execute(
        "SELECT name, created_at FROM people ORDER BY name"
    ).fetchall()
    conn.close()

    if not rows:
        print("No one enrolled yet. Run with --enroll \"Your Name\" first.")
        return

    print(f"{len(rows)} enrolled:")
    for name, ts in rows:
        print(f"  {name:<30}  (added {ts})")


def cmd_clear() -> None:
    if DB_PATH.exists():
        DB_PATH.unlink()
        print(f"Deleted {DB_PATH.name}.")
    else:
        print("Nothing to clear.")


# --------- LIVE RECOGNITION --------------------------------------------------
def load_known() -> tuple[list[str], np.ndarray]:
    conn = db_connect()
    rows = conn.execute(
        "SELECT name, face_encoding FROM people"
    ).fetchall()
    conn.close()

    names = [r[0] for r in rows]
    encs  = (np.array([np.frombuffer(r[1], dtype=np.float64) for r in rows])
             if rows else np.empty((0, 128)))
    return names, encs


def cmd_recognize() -> None:
    names, known = load_known()
    if len(names) == 0:
        sys.exit("Nobody is enrolled. "
                 "Run with --enroll \"Your Name\" first.")

    print(f"Loaded {len(names)} known face(s): {', '.join(names)}")
    print("Live view. Press 'q' to quit.\n")

    cap = cv2.VideoCapture(WEBCAM_INDEX)
    if not cap.isOpened():
        sys.exit(f"ERROR: cannot open webcam {WEBCAM_INDEX}.")

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                continue

            rgb   = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            small = cv2.resize(rgb, (0, 0), fx=0.5, fy=0.5)

            locs = face_recognition.face_locations(small, model="hog")
            encs = face_recognition.face_encodings(small, locs)

            for (top, right, bottom, left), enc in zip(locs, encs):
                # Scale coords back up to the original frame size.
                top, right, bottom, left = [c * 2 for c in
                                            (top, right, bottom, left)]

                distances = np.linalg.norm(known - enc, axis=1)
                idx       = int(np.argmin(distances))
                distance  = float(distances[idx])
                matched   = distance <= FACE_MATCH_TOLERANCE

                colour = (0, 255, 0) if matched else (0, 0, 255)
                label  = (f"{names[idx]}  d={distance:.2f}"
                          if matched
                          else f"Unknown  d={distance:.2f}")

                cv2.rectangle(frame, (left, top), (right, bottom), colour, 2)
                cv2.rectangle(frame,
                              (left, bottom - 24),
                              (right, bottom),
                              colour, cv2.FILLED)
                cv2.putText(frame, label,
                            (left + 6, bottom - 6),
                            cv2.FONT_HERSHEY_SIMPLEX,
                            0.55, (255, 255, 255), 1)

            hud = (f"tolerance={FACE_MATCH_TOLERANCE:.2f}   "
                   f"known={len(names)}   press q to quit")
            cv2.putText(frame, hud, (10, 25),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.6, (255, 255, 0), 1)
            cv2.imshow("Face recognition test - q to quit", frame)

            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
    finally:
        cap.release()
        cv2.destroyAllWindows()


# --------- ENTRYPOINT --------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Test face recognition on the laptop webcam alone "
                    "(no ESP32, no RFID, no HTTP server).")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--enroll", metavar="NAME",
                       help="Capture samples and save under this name.")
    group.add_argument("--list", action="store_true",
                       help="List enrolled people.")
    group.add_argument("--clear", action="store_true",
                       help="Delete the test database (face_test.db).")
    args = parser.parse_args()

    if args.enroll:
        cmd_enroll(args.enroll)
    elif args.list:
        cmd_list()
    elif args.clear:
        cmd_clear()
    else:
        cmd_recognize()


if __name__ == "__main__":
    main()
