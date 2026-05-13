# Enclosure (Option A)

A two-piece 3D-printed enclosure for the ESP32 + RC522 + USB-webcam build.

## What it has

- A recessed well on the top surface where the **MFRC522 RFID reader** sits. The card stays flat against the antenna for a reliable read.
- A 30 mm circular hole on the top for a **USB webcam** body. The webcam slides up from inside and rests against a small retaining lip.
- **Cable slots** on each side wall — the left side passes the USB power cable for the ESP32, the right side passes the USB cable that runs from the webcam to the laptop.
- **Three vent slots** on the back wall so the ESP32 doesn't cook.
- **Four internal screw posts** for an M3 lid screw at each corner.
- An overall footprint of **140 × 90 × 50 mm** (default — adjust the `box_w / box_d / box_h` parameters at the top of the .scad file if you want it bigger or smaller).

## Files

- `enclosure.scad` — parametric OpenSCAD source. Open this, change any of the parameters near the top to match your exact parts, render, and export STL.

I haven't shipped an STL because you should regenerate it with your parameter values. STL is also added to `.gitignore` for the same reason.

## How to print

1. Install **OpenSCAD** — free, ~40 MB: <https://openscad.org/downloads.html>
2. Open `enclosure.scad`.
3. At the very top of the file change the line `part = "both";`:
   - Set to `"body"` and press **F6** to render. **File → Export → Export as STL → save as `body.stl`.**
   - Set to `"lid"` and repeat to get `lid.stl`.
4. Slice in your favourite slicer (Cura, PrusaSlicer, Bambu Studio…). Suggested settings:

   | Setting           | Value |
   |-------------------|-------|
   | Layer height      | 0.20 mm |
   | Walls / perimeters| 3 |
   | Infill            | 20% (gyroid or grid) |
   | Supports          | none (the design is support-free) |
   | Material          | PLA, PETG, or ABS all work |
   | Body orientation  | open side UP |
   | Lid orientation   | flat on the bed |

   Total print time on a typical desktop printer is about 3–4 hours.

## Assembly

You will need: **4 × M3 × 8 mm** machine screws.

1. Drop the **RC522 reader** into the top well. If you want it screwed down, drill two small holes in the floor of the well at the spacing of the RC522's own mounting holes; otherwise a couple of dabs of hot glue, or thin double-sided tape, hold it fine.
2. Push the **webcam** up through the bottom into the circular hole, lens first. The retaining lip stops it from going too far. Route the webcam's USB cable out through the **right** cable slot.
3. Place the **ESP32** in the bottom of the box. Route its USB-C / micro-USB cable out through the **left** cable slot.
4. Run jumper wires from the RC522 to the ESP32 inside the box (see `option_a_esp32_pc_webcam/wiring.svg`).
5. Bolt the **lid** on with 4 × M3 × 8 mm screws into the four corner posts.

## Tweaking dimensions

The `.scad` file is parametric — every key dimension lives in the **PARAMETERS** section at the top:

```scad
box_w        = 140;     // outer width
box_d        = 90;      // outer depth
box_h        = 50;      // outer height
wall         = 2.5;     // wall thickness

rc522_w      = 60;      // size of the RC522 well
rc522_d      = 40;
rc522_inset  = 3;       // how deep the well goes

cam_dia      = 30;      // diameter of the camera hole

cable_w      = 13;      // width of the cable slots
cable_h      = 9;       // height of the cable slots
```

Measure your webcam body with a caliper before printing — clip-on USB webcams range from about **26 mm to 34 mm**. Adjust `cam_dia` to your value + 0.4 mm clearance.

## Photos

Add photos of your printed enclosure here once you've built it.
