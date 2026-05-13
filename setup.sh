#!/usr/bin/env bash
# =============================================================================
#  One-shot setup for the Two-Factor Attendance System (Option A).
#  Creates a Python virtual environment inside option_a_esp32_pc_webcam/.venv
#  and installs Flask + OpenCV + face_recognition.
#
#  Usage:
#      ./setup.sh
#
#  On Linux you also need:
#      sudo apt install cmake libopenblas-dev liblapack-dev
# =============================================================================
set -eu

ROOT="$(cd "$(dirname "$0")" && pwd)"
TARGET="$ROOT/option_a_esp32_pc_webcam"

if [ ! -d "$TARGET" ]; then
    echo "ERROR: $TARGET does not exist. Run this script from the repo root."
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: python3 is required. Install Python 3.9 or newer first."
    exit 1
fi

cd "$TARGET"

if [ ! -d ".venv" ]; then
    echo "==> Creating virtual environment in .venv ..."
    python3 -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate

echo "==> Upgrading pip ..."
pip install --quiet --upgrade pip

echo "==> Installing Python dependencies (this can take 5-10 minutes;"
echo "    dlib compiles from source the first time) ..."
pip install -r "$ROOT/requirements.txt"

echo
echo "Setup complete."
echo "Next steps:"
echo "  cd option_a_esp32_pc_webcam"
echo "  source .venv/bin/activate"
echo "  python server.py"
echo
echo "Then open http://localhost:5001/ in a browser."
echo "Default account: username=admin  password=admin"
