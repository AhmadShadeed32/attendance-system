# Two-Factor Attendance System

RFID + facial recognition attendance for classrooms, built around an ESP32, a USB webcam, and a Flask web dashboard. A student taps an RFID card on the ESP32 reader at the door; the PC server captures one frame from the webcam, compares the face to the encoding stored for that card, and only marks attendance when both factors match. The web dashboard lets multiple instructors log in, manage their own classes, enroll students with a face capture, take live attendance, and print or export the daily sheet.

This repository contains the ESP32 + PC-webcam build, a laptop-only test harness, the project report, and a 3D-printable enclosure design.

## Features

- **Two-factor authentication.** RFID card UID plus a face encoding (128-D, dlib) must both match. Tolerance configurable.
- **Multi-instructor dashboard.** Each instructor logs in with their own account, sees only their classes, has their own roster per class.
- **Per-device class binding.** Each ESP32 device can be bound to a specific class so multiple classrooms can run attendance at once on the same server.
- **Live ESP32 connection status.** The dashboard header shows which devices are online (auto-refreshes every 4 seconds).
- **Auto-detect RFID UID during enrollment.** Click "Tap card" and the next card tap on any ESP32 fills the form automatically.
- **Live webcam preview** with a face-positioning oval guide on both the dashboard and the enroll page.
- **One-click attendance.** Big green "Start taking attendance" button on the dashboard, red Stop button while live.
- **Printable attendance sheets** with signature column and CSV export.

## Hardware

- **ESP32 DevKit V1** (or any compatible board: CH9102X, CP2102, CH340)
- **MFRC522 RC522 RFID reader** (13.56 MHz) plus cards or keyfobs
- **USB webcam** (720p or better) plugged into the laptop
- **2 LEDs + 220 Ω resistors + active buzzer** for local feedback (optional but recommended)
- Jumper wires, breadboard, USB cable, 5 V power

Pin map and wiring diagram: `option_a_esp32_pc_webcam/wiring.svg`.

## Repository structure

```
.
|-- README.md                        <-- you are here
|-- LICENSE                          <-- MIT
|-- .gitignore
|-- requirements.txt                 <-- Python dependencies
|-- setup.sh                         <-- one-shot venv + pip install
|-- attendance_system_report.docx    <-- full project report
|
|-- option_a_esp32_pc_webcam/
|     |-- server.py                  Flask server + web dashboard
|     |-- enroll_user.py             CLI enrollment from PC webcam
|     |-- firmware/firmware.ino      ESP32 Arduino sketch
|     |-- wiring.svg, wiring.png     Schematic
|
|-- laptop_only_test/
|     |-- test_face_only.py          Webcam-only face recognition demo
|
|-- enclosure/
      |-- enclosure.scad             Parametric OpenSCAD 3D model
      |-- README.md                  Print + assembly notes
```

## Quick start

These steps assume macOS. They translate to Linux directly; on Windows replace `python3` with `py` and use `\` paths.

### 1. Clone and install

```
git clone https://github.com/<your-username>/attendance-system.git
cd attendance-system
./setup.sh
```

`setup.sh` creates a Python virtual environment in `option_a_esp32_pc_webcam/.venv` and installs Flask, OpenCV, dlib, and face_recognition. The first `pip install` compiles dlib from source — expect 5–10 minutes. On Linux you also need `sudo apt install cmake libopenblas-dev liblapack-dev` first.

### 2. Start the server

```
cd option_a_esp32_pc_webcam
source .venv/bin/activate
python server.py
```

The first run seeds a default instructor account (`admin` / `admin`) and prints the LAN address to point the ESP32 at.

### 3. Open the dashboard

In a browser: `http://localhost:5001/`

Log in as `admin` / `admin`, or click **Create an account** to register your own instructor profile.

### 4. Flash the ESP32

Open `option_a_esp32_pc_webcam/firmware/firmware.ino` in the Arduino IDE. Edit the three constants at the top of the file:

```cpp
const char* WIFI_SSID     = "your-wifi-name";
const char* WIFI_PASSWORD = "your-wifi-password";
const char* SERVER_HOST   = "http://<your-laptop-IP>:5001";
const char* DEVICE_NAME   = "esp32-door-1";        // unique per board
```

Install the **MFRC522** and **ArduinoJson** libraries via the IDE's Library Manager. Select board: **ESP32 Dev Module**. Upload. Open Serial Monitor at 115200 baud — you'll see Wi-Fi connect and the device begin heartbeating to the server every 5 seconds.

### 5. First class + first student

In the dashboard:

1. **My classes** → fill in name + code → Create.
2. Bind the new class to your ESP32 in the Device dropdown that just appeared.
3. **Enroll student** → click **Tap card** → have the student tap their RFID. The UID fills in automatically.
4. Enter the student's name and ID, ask them to look at the webcam preview, click **Capture and save**.
5. Back on the **Dashboard**, click **Start taking attendance**. The live preview opens. Tap the card again and the row shows up in the table below.

## Default credentials

| Field    | Value |
|----------|-------|
| Username | `admin` |
| Password | `admin` |

Created automatically on first server start. Register a real instructor account from the login page once you're up and running; the admin can stay or be removed once others exist.

## Project report

`attendance_system_report.docx` is the full university-style report covering objectives, BOMs for both options, wiring tables, software architecture, the database schema, and testing. Open with Word, Pages, or LibreOffice.

## 3D-printable enclosure

`enclosure/enclosure.scad` is a parametric OpenSCAD model of an enclosure for the RFID reader + USB webcam. The top has a recessed well for the RC522 (card lies flat), a circular hole for the webcam body, and cable slots on each side wall for the USB cable (camera) and the ESP32 power cable. See `enclosure/README.md` for printing notes.

## License

MIT — see `LICENSE`. Use it for personal, educational, or commercial projects; please don't claim you wrote it.
