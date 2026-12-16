# Nominal top RC for the b907341 example

The example reads the supplied [eFPGA.spef.gz](eFPGA.spef.gz) directly. The SHA-256 digest of the original SPEF and the original extraction inputs are recorded in [top_rc_summary.json](top_rc_summary.json). This section describes the historical extraction, performed with OpenROAD `dcf36133` and Magic `8.3.677` using the nominal CMOS5L decks. Timing generation needs neither extraction tool. The generic provider does not change clock geometry or correct a supplied SPEF.

## Why the clock needs a separate calculation

OpenRCX reads the routed ODB with `-lef_res`. Its `raw.spef` contains 1,772 routed interface nets. Adjacent tile ports that abut without top-level wires require joining the two tile extracts at the contact. No extra top-level wire RC is assigned to those contacts.

The DEF routes UserCLK along a 0.6 µm Metal4 line and overlays an 8 µm rectangular conductor. The merged span in the GDS is x = 6.020 to 14.220 µm. The full-width section is 3,729.830 µm long. Its 30,584.606 µm² area plus the two end extensions matches the 30,584.966 µm² in the Magic extract. OpenRCX's resistance reflects the narrow line alone. The extra feed cuts also appear as dangling vias in its resistor tree.

| UserCLK quantity | Raw OpenRCX | Geometry-based model |
|---|---:|---:|
| Longest Metal4 interval, Ω | 39.7906 | 2.9040 |
| Wire capacitance including grounded coupling, pF | 0.176394 | 1.055806 |

## What goes into eFPGA.spef

- The original extraction reconstructed UserCLK from the DEF and matched all 18 taps to the ODB pin positions. It uses the ODB technology values of 0.103 Ω/square on Metal3 and Metal4 and 20 Ω per Via3 cut. The 16-cut feed and its Metal3 wire form a resistor ladder. Reducing the ladder to a three-terminal star preserves the resistance between the input, the local row and the strap. The effective input-to-strap resistance is 2.716 Ω.
- Magic extracts the top-level conductors with the nominal CMOS5L deck. Removing tile instances from a temporary copy of the MAG avoids counting their loads twice. The measured 0.479402 pF ground capacitance is distributed by strap length. The 836 explicit coupling terms total 0.576404 pF and are grounded at factor one, split between the adjacent taps by crossing position.
- All other nets retain their OpenRCX resistances and total capacitances. The signal side of the original explicit clock coupling is grounded to avoid counting the same pair again. The corrected SPEF uses the source MAG timestamp to keep regenerated results reproducible. It declares `PIN_CAP NONE` so cell capacitances come from Liberty.

The strap model assumes an equipotential cross-section at each tap. It neglects lateral current spreading, distributes the short Metal3 wiring capacitance along the spine and uses top-level shapes for coupling. It does not resolve switching correlation or coupling to conductors inside other macros. Treat the results as a timing estimate for this layout and corner.
