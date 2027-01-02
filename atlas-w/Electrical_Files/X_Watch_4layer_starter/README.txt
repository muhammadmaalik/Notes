X Watch - 4-layer starter board

Open X_Watch_4layer_starter.kicad_pro in KiCad 10.
This is an unrouted example, not a board for fabrication.

F.Cu: top components and signals
In1.Cu (GND): solid ground
In2.Cu (POWER): separate example power-rail areas
B.Cu: bottom components and signals

The inner-layer labels are on GND_Labels (User.1) and Power_Labels (User.2).
Enable those user layers in KiCad's Appearance panel to see the labels.
Each copper zone is also named after its rail and voltage.

There are no tracks or vias. The inner copper is set not to connect to pads.
When you are ready to connect the through-hole pads to a plane, edit that zone
and change its pad connection. You will need to add vias for surface-mount pads.
The power areas are only an example map and should be redrawn for your final layout.

5V_SOM is nominally 5 V; the existing feedback resistors set it to about 4.95 V.
SOM_3V3 and SOM_1V8 are separate outputs from the CM3.
Do-not-populate settings and all pad net assignments were copied from X_Watch v2.
