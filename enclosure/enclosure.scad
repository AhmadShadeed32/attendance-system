// =============================================================================
//  Two-Factor Attendance System  -  Enclosure (Option A)
// -----------------------------------------------------------------------------
//  A two-piece, screw-together enclosure for:
//     * MFRC522 RFID reader (recessed top so cards lay flat over the antenna)
//     * USB webcam (cylindrical body fits through the top, lens looks up/out)
//     * ESP32 DevKit + jumper wires (inside the body)
//
//  Two pieces are rendered side-by-side:
//     BODY  - the main box with all the cutouts
//     LID   - flat bottom plate that screws on with 4 x M3
//
//  All dimensions in mm. Tweak the PARAMETERS block to fit your exact parts.
//
//  HOW TO PRINT
//     1. Open this file in OpenSCAD (free: https://openscad.org/)
//     2. Press F6 to render. Then File -> Export -> Export as STL.
//     3. Slice in Cura / PrusaSlicer / Bambu Studio:
//          layer height       0.20 mm
//          walls              3 perimeters
//          infill             20%   (gyroid or grid)
//          supports           NONE  (the design is support-free)
//          material           PLA, PETG, or ABS - all fine
//          orientation        body open-side up; lid flat
//     4. Print body and lid. Total print time ~3-4 hours on a typical printer.
//     5. Place RC522 in the top well (drill/file two small mounting holes if
//        you want to screw it down; otherwise hot glue or tape works).
//     6. Push the webcam body up through the bottom and into the camera hole
//        until it clicks. Route the USB cable out through the right cable slot.
//     7. Bolt the lid on with 4 x M3 x 8mm screws.
// =============================================================================

// ----- WHAT TO RENDER -----------------------------------------------------
// "both" shows body + lid laid out. Set to "body" or "lid" before exporting STL
// so each part exports cleanly on its own.
part = "both";          // "body" | "lid" | "both"

// ----- PARAMETERS (edit me to match your parts) ---------------------------
// Outer dimensions
box_w        = 140;     // width  (X)
box_d        = 90;      // depth  (Y)
box_h        = 50;      // total height (Z), lid included
wall         = 2.5;     // wall thickness
lid_h        = 3;       // thickness of the bottom plate

// MFRC522 reader well (top recess so the card sits flat)
rc522_w      = 60;      // width of the recess
rc522_d      = 40;      // depth of the recess
rc522_inset  = 3;       // depth of the recess into the top surface
rc522_x      = 18;      // distance from left wall to the recess

// USB webcam (cylindrical body)
cam_dia      = 30;      // hole diameter - measure your webcam first
cam_x_offset = 38;      // distance from right wall to camera centre
cam_lip      = 1.2;     // small lip thickness around the lens (top)

// Cable slots on the side walls (U-shaped pass-throughs)
cable_w      = 13;
cable_h      = 9;

// Screw posts for the lid (M3 x 8mm)
post_d       = 6;
screw_pilot_d = 2.8;    // self-tapping into the post
screw_clear_d = 3.4;    // through-hole in the lid
screw_head_d  = 6;
screw_head_h  = 2.5;
post_inset    = 1.5;    // gap between post and outer wall

// Wall vents (3 small horizontal slots on the back) - keeps the ESP32 cool
vent_count   = 3;
vent_w       = 30;
vent_h       = 3;
vent_gap     = 5;

// ----- DERIVED ------------------------------------------------------------
rc522_y = (box_d - rc522_d) / 2;
cam_x   = box_w - cam_x_offset;
cam_y   = box_d / 2;
inner_h = box_h - lid_h;

// Post positions (corners of the inner cavity)
post_pos = [
    [wall + post_inset + post_d/2,         wall + post_inset + post_d/2],
    [box_w - wall - post_inset - post_d/2, wall + post_inset + post_d/2],
    [wall + post_inset + post_d/2,         box_d - wall - post_inset - post_d/2],
    [box_w - wall - post_inset - post_d/2, box_d - wall - post_inset - post_d/2],
];

$fn = 64;

// ----- BODY ---------------------------------------------------------------
module body() {
    union() {
        // Main shell
        difference() {
            cube([box_w, box_d, inner_h]);

            // Hollow inside
            translate([wall, wall, 0])
                cube([box_w - 2*wall, box_d - 2*wall, inner_h - wall]);

            // RC522 recess on top surface
            translate([rc522_x, rc522_y, inner_h - rc522_inset])
                cube([rc522_w, rc522_d, rc522_inset + 0.1]);

            // RFID antenna pass-through under the recess (smaller than recess
            // so the PCB has shoulders to rest on)
            translate([rc522_x + 6, rc522_y + 6, -0.1])
                cube([rc522_w - 12, rc522_d - 12, inner_h + 0.2]);

            // Webcam lens hole (top)
            translate([cam_x, cam_y, inner_h - wall - 0.1])
                cylinder(d=cam_dia, h=wall + 0.3);

            // Webcam body clearance (full height) so the camera can sit deep
            translate([cam_x, cam_y, -0.1])
                cylinder(d=cam_dia + 6, h=inner_h - wall - cam_lip);

            // Cable slot - LEFT side (USB power for the ESP32)
            translate([-0.1, (box_d - cable_w)/2, 2])
                cube([wall + 0.2, cable_w, cable_h]);

            // Cable slot - RIGHT side (USB cable for the webcam)
            translate([box_w - wall - 0.1, (box_d - cable_w)/2, 2])
                cube([wall + 0.2, cable_w, cable_h]);

            // Vent slots on the BACK wall
            for (i = [0 : vent_count - 1]) {
                z0 = wall + 6 + i * (vent_h + vent_gap);
                translate([(box_w - vent_w)/2,
                           box_d - wall - 0.1,
                           z0])
                    cube([vent_w, wall + 0.2, vent_h]);
            }
        }

        // Internal screw posts (with pilot holes)
        for (p = post_pos) {
            translate([p[0], p[1], 0])
                difference() {
                    cylinder(d=post_d, h=inner_h - 6);
                    translate([0, 0, -0.1])
                        cylinder(d=screw_pilot_d, h=inner_h);
                }
        }

        // Small ledge to help retain the webcam barrel
        translate([cam_x, cam_y, inner_h - wall - cam_lip - 1])
            difference() {
                cylinder(d=cam_dia + 5, h=1);
                translate([0, 0, -0.1])
                    cylinder(d=cam_dia + 0.6, h=1.2);
            }
    }
}

// ----- LID ----------------------------------------------------------------
module lid() {
    difference() {
        cube([box_w, box_d, lid_h]);

        // Counterbored screw holes
        for (p = post_pos) {
            translate([p[0], p[1], -0.1]) {
                cylinder(d=screw_clear_d, h=lid_h + 0.2);
                translate([0, 0, lid_h - screw_head_h])
                    cylinder(d=screw_head_d, h=screw_head_h + 0.2);
            }
        }
    }
}

// ----- LAYOUT -------------------------------------------------------------
if (part == "body") {
    body();
} else if (part == "lid") {
    lid();
} else {
    body();
    translate([0, box_d + 15, 0]) lid();
}
