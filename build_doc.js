// Build the project documentation as a .docx using docx-js.
// Run with:  NODE_PATH=/usr/local/lib/node_modules_global/lib/node_modules node build_doc.js

const fs = require('fs');
const path = require('path');
const {
  Document, Packer, Paragraph, TextRun, Table, TableRow, TableCell, ImageRun,
  Header, Footer, AlignmentType, LevelFormat,
  TableOfContents, HeadingLevel, BorderStyle, WidthType, ShadingType,
  PageNumber, PageBreak,
} = require('docx');

const OUT_DIR = __dirname;
const wiringA = fs.readFileSync(path.join(OUT_DIR, 'option_a_esp32_pc_webcam', 'wiring.png'));

// ---------- helpers ----------
const cellBorder = { style: BorderStyle.SINGLE, size: 4, color: '999999' };
const allBorders = { top: cellBorder, bottom: cellBorder, left: cellBorder, right: cellBorder };

function p(text, opts = {}) {
  return new Paragraph({
    spacing: { after: 120 },
    ...opts,
    children: Array.isArray(text) ? text :
      [new TextRun({ text, ...(opts.run || {}) })],
  });
}
function h1(t) { return new Paragraph({ heading: HeadingLevel.HEADING_1,
  spacing: { before: 360, after: 180 }, children: [new TextRun(t)] }); }
function h2(t) { return new Paragraph({ heading: HeadingLevel.HEADING_2,
  spacing: { before: 240, after: 120 }, children: [new TextRun(t)] }); }
function h3(t) { return new Paragraph({ heading: HeadingLevel.HEADING_3,
  spacing: { before: 180, after: 90 }, children: [new TextRun(t)] }); }
function bullet(t) { return new Paragraph({ numbering: { reference: 'bullets', level: 0 },
  spacing: { after: 80 }, children: [new TextRun(t)] }); }
function numbered(t) { return new Paragraph({ numbering: { reference: 'numbers', level: 0 },
  spacing: { after: 80 }, children: [new TextRun(t)] }); }
function code(text) {
  const lines = text.split('\n');
  return lines.map((line, idx) =>
    new Paragraph({
      shading: { type: ShadingType.CLEAR, fill: 'F2F2F2' },
      spacing: { after: idx === lines.length - 1 ? 160 : 0 },
      children: [new TextRun({ text: line || ' ', font: 'Consolas', size: 20 })],
    })
  );
}
function makeTable(headers, rows, widths) {
  const total = widths.reduce((a, b) => a + b, 0);
  const head = new TableRow({
    tableHeader: true,
    children: headers.map((h, i) => new TableCell({
      borders: allBorders,
      width: { size: widths[i], type: WidthType.DXA },
      shading: { type: ShadingType.CLEAR, fill: '0A3D62' },
      margins: { top: 80, bottom: 80, left: 120, right: 120 },
      children: [new Paragraph({
        children: [new TextRun({ text: h, bold: true, color: 'FFFFFF' })],
      })],
    })),
  });
  const body = rows.map(r => new TableRow({
    children: r.map((c, i) => new TableCell({
      borders: allBorders,
      width: { size: widths[i], type: WidthType.DXA },
      margins: { top: 80, bottom: 80, left: 120, right: 120 },
      children: [new Paragraph({ children: [new TextRun(String(c))] })],
    })),
  }));
  return new Table({
    width: { size: total, type: WidthType.DXA },
    columnWidths: widths,
    rows: [head, ...body],
  });
}
function figure(png, caption) {
  return [
    new Paragraph({
      alignment: AlignmentType.CENTER,
      children: [new ImageRun({
        type: 'png', data: png,
        transformation: { width: 600, height: 414 },
        altText: { title: caption, description: caption, name: caption },
      })],
    }),
    new Paragraph({
      alignment: AlignmentType.CENTER,
      spacing: { after: 240 },
      children: [new TextRun({ text: caption, italics: true, size: 18, color: '666666' })],
    }),
  ];
}

// ===========================================================================
//  CONTENT
// ===========================================================================
const cover = [
  new Paragraph({
    alignment: AlignmentType.CENTER,
    spacing: { before: 2000, after: 200 },
    children: [new TextRun({ text: 'Two-Factor Attendance System',
      bold: true, size: 56, color: '0A3D62' })],
  }),
  new Paragraph({
    alignment: AlignmentType.CENTER,
    spacing: { after: 600 },
    children: [new TextRun({ text: 'RFID + Facial Recognition with an ESP32',
      italics: true, size: 28, color: '333333' })],
  }),
  new Paragraph({
    alignment: AlignmentType.CENTER,
    spacing: { after: 200 },
    children: [new TextRun({ text: 'University Project Report', size: 22 })],
  }),
  new Paragraph({
    alignment: AlignmentType.CENTER,
    children: [new TextRun({ text: 'Revision 5 • ESP32 + PC webcam', size: 22 })],
  }),
  new Paragraph({ children: [new PageBreak()] }),
];

const toc = [
  new Paragraph({ heading: HeadingLevel.HEADING_1,
    children: [new TextRun('Table of Contents')] }),
  new TableOfContents('Table of Contents', { hyperlink: true, headingStyleRange: '1-3' }),
  new Paragraph({ children: [new PageBreak()] }),
];

const chapters = [
  // 1. Abstract
  h1('1. Abstract'),
  p('Manual attendance is slow, error-prone, and easy to spoof. Single-factor systems based on RFID alone suffer from "buddy punching" - a student hands their card to a friend who scans it on their behalf. Single-factor face recognition is computationally heavy and degrades quickly under poor lighting.'),
  p('This project combines both factors. A regular ESP32 with a Wi-Fi connection reads the RFID card UID via an MFRC522 reader and POSTs it to a Python server running on a laptop. The server captures a frame from a USB webcam, computes a 128-D face encoding using the dlib-based face_recognition library, and compares it to the encoding stored for that UID. Below tolerance the attendance is recorded; otherwise it is denied. A small Flask web dashboard lets multiple instructors manage their classes, enroll students with a one-click face capture, take live attendance, and print or export the daily sheet.'),

  // 2. Objectives
  h1('2. Objectives'),
  bullet('Authenticate users with two independent factors: something they have (an RFID card) and something they are (their face).'),
  bullet('Keep the door-side hardware simple and cheap - one ESP32 plus an RC522 reader, with the heavier computer-vision compute on a nearby laptop.'),
  bullet('Provide an instructor-facing web dashboard for class management, enrollment, live attendance, and printable attendance sheets.'),
  bullet('Support multiple instructors with their own logins, classes, and rosters on the same server.'),
  bullet('Persist all attendance events in SQLite and expose them via a small HTTP API.'),
  bullet('Document the design well enough that another student can reproduce the build.'),

  // 3. Architecture
  h1('3. Architecture'),
  p('The system has three tiers:'),
  numbered('A device tier - an ESP32 DevKit with an MFRC522 RFID reader plus LEDs and a buzzer. It owns the user-facing interaction: tapping the card and showing the result.'),
  numbered('A network tier - 2.4 GHz Wi-Fi carrying short HTTP requests to the PC server (heartbeats every 5 seconds, plus one POST per card tap).'),
  numbered('A server tier - a single Flask process on the PC that runs face_recognition (dlib) on a USB webcam frame, persists results in SQLite, and serves both the machine-to-machine endpoints (used by the ESP32) and the browser-facing dashboard (used by instructors).'),

  h2('3.1 Authentication flow'),
  p('Each card tap follows the same six steps:'),
  numbered('User taps an RFID card on the device.'),
  numbered('The ESP32 reads the UID and POSTs JSON {uid, device} to the PC server.'),
  numbered('The server looks up the user record bound to that UID. If unknown, the response is { "status": "unknown" }.'),
  numbered('The server opens the PC webcam, waits up to 5 seconds for a face, and computes a 128-D encoding.'),
  numbered('The live encoding is compared to the stored one with Euclidean distance. A distance below 0.50 is treated as a match.'),
  numbered('On match, a row is inserted in the attendance table and the device shows a success indicator. On mismatch, a "denied" row is recorded - useful for auditing buddy-punching attempts.'),

  h2('3.2 Database schema'),
  ...code(
`CREATE TABLE instructors (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT    UNIQUE NOT NULL,
    password_hash TEXT    NOT NULL,
    full_name     TEXT    NOT NULL,
    created_at    TEXT    DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE users (              -- aka students
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    rfid_uid      TEXT    UNIQUE NOT NULL,
    full_name     TEXT    NOT NULL,
    student_id    TEXT    NOT NULL,
    face_encoding BLOB    NOT NULL,    -- 128 float64 values
    created_at    TEXT    DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE classes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    code            TEXT,
    instructor_id   INTEGER REFERENCES instructors(id),
    instructor_name TEXT    NOT NULL,
    device_name     TEXT    REFERENCES devices(name),
    created_at      TEXT    DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE class_roster (
    class_id INTEGER NOT NULL REFERENCES classes(id),
    user_id  INTEGER NOT NULL REFERENCES users(id),
    PRIMARY KEY (class_id, user_id)
);

CREATE TABLE attendance (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    class_id    INTEGER REFERENCES classes(id),
    rfid_uid    TEXT    NOT NULL,
    device      TEXT,
    status      TEXT    NOT NULL,           -- ok | denied | unknown
    distance    REAL,
    timestamp   TEXT    DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE devices (
    name        TEXT PRIMARY KEY,
    last_seen   TEXT,
    last_ip     TEXT,
    created_at  TEXT DEFAULT CURRENT_TIMESTAMP
);`),

  // 4. Hardware
  h1('4. Hardware'),
  h2('4.1 Bill of Materials'),
  makeTable(
    ['Component', 'Qty', 'Approx. cost (USD)', 'Notes'],
    [
      ['ESP32 DevKit (any variant: CH9102X, CP2102, CH340)', 1, '6 - 9', 'Built-in USB for flashing.'],
      ['MFRC522 RFID reader + 2 cards', 1, '2 - 4', '13.56 MHz, SPI interface.'],
      ['USB webcam (720p or higher)', 1, '15 - 30', 'Plugged into the PC.'],
      ['5 mm LEDs (green + red)', 2, '< 1', 'Use 220 ohm series resistors.'],
      ['Active buzzer', 1, '< 1', 'Drive HIGH to beep.'],
      ['220 ohm resistors', 2, '< 1', 'For LED current limiting.'],
      ['Breadboard + jumper wires', 1, '4 - 6', 'For prototyping.'],
      ['5 V USB power', 1, 'reuse', 'Phone charger works.'],
    ],
    [3000, 800, 1800, 3760],
  ),

  h2('4.2 Wiring'),
  ...figure(wiringA, 'Figure 1 - Wiring: ESP32 + RC522 + LEDs/buzzer + PC webcam'),
  h3('4.2.1 Pin map (RC522 to ESP32)'),
  makeTable(
    ['MFRC522 pin', 'ESP32 pin', 'Function'],
    [
      ['3.3V', '3V3', 'Power - NEVER connect to 5V.'],
      ['GND', 'GND', 'Common ground.'],
      ['RST', 'GPIO 22', 'Reset.'],
      ['SDA / SS', 'GPIO 5', 'SPI chip select.'],
      ['SCK', 'GPIO 18', 'SPI clock.'],
      ['MOSI', 'GPIO 23', 'SPI data master to slave.'],
      ['MISO', 'GPIO 19', 'SPI data slave to master.'],
      ['IRQ', '- (n/c)', 'Optional interrupt; unused.'],
    ],
    [2400, 2400, 4560],
  ),
  h3('4.2.2 Feedback hardware'),
  makeTable(
    ['Component', 'ESP32 pin', 'Notes'],
    [
      ['Green LED (anode via 220 ohm)', 'GPIO 2', 'Cathode to GND. "Attendance OK".'],
      ['Red LED (anode via 220 ohm)', 'GPIO 4', 'Cathode to GND. "Denied" / "unknown".'],
      ['Active buzzer (+)', 'GPIO 15', 'Buzzer (-) to GND.'],
    ],
    [4400, 1760, 3200],
  ),

  // 5. Firmware
  h1('5. Firmware'),
  p('The Arduino sketch is in option_a_esp32_pc_webcam/firmware/firmware.ino. Three constants at the top must be set before flashing:'),
  ...code(
`const char* WIFI_SSID     = "YOUR_WIFI_NAME";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
const char* SERVER_HOST   = "http://YOUR_LAPTOP_IP:5001";
const char* DEVICE_NAME   = "esp32-door-1";   // unique per board`),
  p('The main loop has two duties: a heartbeat every 5 seconds (POST /heartbeat) so the web dashboard can show the device as online, and an RFID poll that fires on every card tap (POST /scan).'),
  ...code(
`void loop() {
    unsigned long now = millis();

    // Periodic heartbeat
    if (now - lastHeartbeatMs > HEARTBEAT_INTERVAL_MS) {
        lastHeartbeatMs = now;
        sendHeartbeat();
    }

    if (!rfid.PICC_IsNewCardPresent()) return;
    if (!rfid.PICC_ReadCardSerial())   return;
    /* debounce 2 s */

    String uid      = uidToHexString(rfid.uid);
    String response = postUid(uid);     // HTTP POST { "uid": "..." }
    handleServerResponse(response);     // beep + LED based on status
}`),
  p('Required Arduino libraries (install via Library Manager): MFRC522 by GithubCommunity, ArduinoJson by Benoit Blanchon. Built-in: WiFi, HTTPClient.'),

  // 6. PC server
  h1('6. PC Server'),
  p('The Python server is a single Flask process. It serves both the device-side endpoints and the instructor-facing browser dashboard.'),

  h2('6.1 Device endpoints (no auth)'),
  bullet('POST /scan - body { uid, device }. Server records the device as online, finds the class bound to that device, captures from the webcam, face-matches, returns { status, name, distance }.'),
  bullet('POST /heartbeat - body { device, ip }. Server records the device as online with the current timestamp.'),
  bullet('GET /health - liveness probe.'),

  h2('6.2 Browser dashboard (login required)'),
  bullet('Login / Register pages for instructors (password hashed with PBKDF2-SHA256).'),
  bullet('Dashboard with a big Start / Stop attendance button, live webcam preview, attendance stats, and today\'s attendance table.'),
  bullet('My classes page - create classes, bind each class to a specific ESP32 device, manage rosters.'),
  bullet('Enroll student page - "Tap card" autofills the UID; the webcam captures five face samples and stores the averaged encoding.'),
  bullet('All students page - system-wide list of enrolled students.'),
  bullet('Attendance sheet page - pick a date, view the sheet, print or export CSV.'),

  h2('6.3 Why tolerance 0.50?'),
  p('The face_recognition library defaults to 0.60, which optimises for recall on internet photos. For attendance we care more about precision (rejecting impostors) than recall (occasional false rejects are merely annoying), so the server tightens the threshold to 0.50. This value can be tuned per deployment in server.py.'),

  // 7. Setup steps
  h1('7. Setup'),
  numbered('Wire the RC522, LEDs and buzzer to the ESP32 as in section 4.2.'),
  numbered('Plug the USB webcam into the PC and verify it works (open Photo Booth or the OS camera app once).'),
  numbered('On the PC: ./setup.sh in the project root. This creates option_a_esp32_pc_webcam/.venv and installs Python dependencies.'),
  numbered('Run the server: cd option_a_esp32_pc_webcam; source .venv/bin/activate; python server.py. The first run prints "Seeded default account username=admin password=admin".'),
  numbered('Open http://localhost:5001/ in a browser and log in as admin / admin (or click Create an account).'),
  numbered('In the Arduino IDE, install MFRC522 and ArduinoJson. Open firmware.ino, fill in Wi-Fi credentials and the PC\'s LAN IP, then upload to the ESP32 with the board set to "ESP32 Dev Module".'),
  numbered('Tap a card; the firmware prints the UID on Serial Monitor and posts it. The dashboard\'s connection-status pill turns green within 5 seconds.'),
  numbered('Create a class in My classes, bind it to esp32-door-1 in the Device dropdown.'),
  numbered('Click Enroll student, click Tap card, have the student tap their card, fill in name and student ID, click Capture and save.'),
  numbered('On the dashboard, click Start taking attendance. Students tap their cards and the table fills up live.'),

  // 8. Testing
  h1('8. Testing'),
  makeTable(
    ['Test', 'Procedure', 'Expected'],
    [
      ['Unknown card', 'Tap a card that has not been enrolled.', 'status=unknown, red flashes + long buzz on the device.'],
      ['Happy path', 'Enrolled user taps their card and looks at the camera.', 'status=ok, green flash + beep. Attendance row appears in dashboard.'],
      ['Buddy punch', 'User A taps user B\'s card; A looks at camera.', 'status=denied, red blinks. Audit row written.'],
      ['No face', 'Tap card while covering the camera.', 'status=denied with reason=no_face after timeout.'],
      ['Duplicate', 'Same user taps twice in the same day.', 'Second scan accepted by device but no duplicate row.'],
      ['Wi-Fi down', 'Disconnect from network, tap.', 'Red blinks; no DB row written.'],
      ['No active class', 'Tap card with no class bound to this device.', 'status=denied, reason=no_active_class.'],
      ['Wrong class', 'A student not on the active class roster taps.', 'status=denied, reason=not_in_<ClassName>.'],
    ],
    [1800, 3500, 4060],
  ),

  // 9. Limitations
  h1('9. Limitations'),
  bullet('The MFRC522 reads only 13.56 MHz cards. It cannot read 125 kHz EM4100 cards.'),
  bullet('HTTP traffic between device and PC is unencrypted. On a shared Wi-Fi network this is acceptable for a prototype but should be upgraded to HTTPS/TLS for a production deployment.'),
  bullet('The webcam must remain reasonably free for the server. macOS Continuity Camera can hijack the camera index; disable it before running the server.'),
  bullet('Face recognition accuracy degrades in very poor lighting; tighten or loosen FACE_MATCH_TOLERANCE in server.py to trade off precision and recall.'),

  // 10. Future work
  h1('10. Future Work'),
  bullet('Add an OLED screen on the device for richer feedback (recognised name, time of day).'),
  bullet('Add liveness detection (blink prompt, IR flash) so a printed photo cannot fool the camera.'),
  bullet('Build a small web dashboard on top of /attendance for exporting term-long history (filter by date, attendance percentage, etc.).'),
  bullet('Buffer scans on the device when the network is unavailable, sync when Wi-Fi returns.'),
  bullet('Switch to mTLS or signed HMAC tokens between device and server.'),
  bullet('GPU-accelerated face recognition (InsightFace + ONNX Runtime) for higher throughput on multi-class deployments.'),

  // 11. References
  h1('11. References'),
  bullet('Espressif Systems - ESP32 Series Datasheet, 2025.'),
  bullet('NXP Semiconductors - MFRC522 Standard 3V MIFARE reader solution, datasheet rev. 3.9.'),
  bullet('Adam Geitgey - face_recognition: The world\'s simplest facial recognition api for Python (GitHub).'),
  bullet('OpenCV documentation - VideoCapture, imdecode, color conversion APIs.'),
  bullet('King, D. - Dlib-ml: A machine learning toolkit, JMLR, 2009.'),
  bullet('Pallets Projects - Flask documentation, https://flask.palletsprojects.com'),

  // Appendix A - file layout
  new Paragraph({ children: [new PageBreak()] }),
  h1('Appendix A - Files included with this report'),
  ...code(
`outputs/
  README.md                           Top-level project README
  LICENSE                             MIT
  .gitignore
  requirements.txt                    Python dependencies
  setup.sh                            One-shot installer
  attendance_system_report.docx       This document
  option_a_esp32_pc_webcam/
      server.py                       Flask server (web UI + ESP32 endpoints)
      enroll_user.py                  CLI enrollment from PC webcam
      firmware/firmware.ino           ESP32 Arduino sketch
      wiring.svg / wiring.png         Schematic
  laptop_only_test/
      test_face_only.py               Webcam-only recognition demo
  enclosure/
      enclosure.scad                  Parametric OpenSCAD 3D model
      README.md                       Print + assembly notes`),
];

// ---------- assemble ----------
const doc = new Document({
  creator: 'University Project',
  title: 'Two-Factor Attendance System',
  description: 'RFID + facial recognition attendance with ESP32 + PC webcam',
  styles: {
    default: { document: { run: { font: 'Arial', size: 22 } } },
    paragraphStyles: [
      { id: 'Heading1', name: 'Heading 1', basedOn: 'Normal', next: 'Normal', quickFormat: true,
        run: { size: 32, bold: true, font: 'Arial', color: '0A3D62' },
        paragraph: { spacing: { before: 320, after: 160 }, outlineLevel: 0 } },
      { id: 'Heading2', name: 'Heading 2', basedOn: 'Normal', next: 'Normal', quickFormat: true,
        run: { size: 26, bold: true, font: 'Arial', color: '1F2933' },
        paragraph: { spacing: { before: 220, after: 120 }, outlineLevel: 1 } },
      { id: 'Heading3', name: 'Heading 3', basedOn: 'Normal', next: 'Normal', quickFormat: true,
        run: { size: 22, bold: true, font: 'Arial', color: '333333' },
        paragraph: { spacing: { before: 160, after: 80 }, outlineLevel: 2 } },
    ],
  },
  numbering: {
    config: [
      { reference: 'bullets', levels: [{ level: 0, format: LevelFormat.BULLET, text: '•',
          alignment: AlignmentType.LEFT,
          style: { paragraph: { indent: { left: 720, hanging: 360 } } } }] },
      { reference: 'numbers', levels: [{ level: 0, format: LevelFormat.DECIMAL, text: '%1.',
          alignment: AlignmentType.LEFT,
          style: { paragraph: { indent: { left: 720, hanging: 360 } } } }] },
    ],
  },
  sections: [{
    properties: { page: {
      size: { width: 12240, height: 15840 },
      margin: { top: 1440, right: 1440, bottom: 1440, left: 1440 },
    } },
    headers: { default: new Header({ children: [new Paragraph({
      alignment: AlignmentType.RIGHT,
      children: [new TextRun({ text: 'Two-Factor Attendance System  |  ESP32 + PC webcam',
        italics: true, size: 18, color: '888888' })],
    })] }) },
    footers: { default: new Footer({ children: [new Paragraph({
      alignment: AlignmentType.CENTER,
      children: [
        new TextRun({ text: 'Page ', size: 18, color: '888888' }),
        new TextRun({ children: [PageNumber.CURRENT], size: 18, color: '888888' }),
        new TextRun({ text: ' of ', size: 18, color: '888888' }),
        new TextRun({ children: [PageNumber.TOTAL_PAGES], size: 18, color: '888888' }),
      ],
    })] }) },
    children: [...cover, ...toc, ...chapters],
  }],
});

Packer.toBuffer(doc).then(buf => {
  const outPath = path.join(OUT_DIR, 'attendance_system_report.docx');
  fs.writeFileSync(outPath, buf);
  console.log('Wrote', outPath, '(' + buf.length + ' bytes)');
});
