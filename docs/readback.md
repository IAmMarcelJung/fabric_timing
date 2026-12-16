# OWAS release readback

Run the integration check from the `fabric_timing` project directory after building all three
revision 3 views.

```sh
python3 examples/owas/validation/verify_release.py --release ../output/revision3 --work ../.work/readback
```

The example uses Python 3.11 or newer, the standard library and OpenSTA 3.1.
It reads the executable, physical eFPGA port list and matching CMOS5L standard
cell paths from `examples/owas/owas_project.json`. It reads each corner's
`eFPGA_interface.lib`, `eFPGA_interface.sdc`, the shared `apply_corners.tcl`
and the measurement records under `reports/<corner>/model.json.gz`.
The generated wrappers, Tcl scripts, logs and `comparison.csv` stay in
`--work`. A successful run ends with `PASS`. Each CSV row includes the case,
pin, edge, quantity and expected, observed and absolute error values in ns.

## What the two single-corner cases exercise

| Case suffix | UserCLK slew | Input data slew | Total output load |
|---|---:|---:|---:|
| 0 | 0.250 ns | 0.250 ns | 20 fF |
| 1 | 0.886 ns | 0.360 ns | 35 fF |

**Case 1 deliberately exceeds the 0.8 ns UserCLK transition limit.** Its
clock slew lies inside the measured table, between the 0.8 and 1.0 ns rows.
Passing this test verifies interpolation. The parent still needs to meet
the 0.8 ns electrical target.

For each point and corner a new OpenSTA process links the release in a
wrapper with eight CMOS5L receiving flops. The check applies the matching
SDC using `FABRIC_INSTANCE` and propagates a 20 ns clock. It recovers setup
and hold from input slack on 345 pins and both output delays from slack on
622 pins. Both data polarities are required. The fixture checks the late
transition of every data output and the early and late clock arrivals and
late transitions at all eight receiving clock pins. Clock load includes
the receiver's pin capacitance. All 796 configuration inputs receive
stimulus and must remain untimed. In case 0, each of the 630 outputs also
gets loads 1 fF below and above its own maximum capacitance. Every pin must
pass the lower load and flag the higher one. The test queries each net individually.
An aggregate OpenSTA report can omit two fast-view cases when a nominal
1 fF excess rounds below the tool's capacitance tolerance. Individual
reports preserve the measured load and limit for each pin.

The script computes separate high and low clock limits by interpolating the
recorded pulse tables. It compares them with the evaluated Liberty width
arcs on the linked macro's UserCLK pin. In OpenSTA 3.1, a pin that forwards
the clock through combinational arcs can be omitted from
`report_check_types -min_pulse_width`. Check the parent waveform against the
two UserCLK limits explicitly. The absence of that pin in the native pulse
report gives no assurance about its width. See [pulse characterization](pulse.md).

## Simultaneous corners and missing-SDC control

Three additional processes link the macro with all three corners and a
20 fF load. One uses the configured nominal aliases. One maps custom scene
names through `FABRIC_CORNER_MAP`. Each sources `apply_corners.tcl` once.
The third omits all interface SDCs. Each process inspects the actual early
and late delays and annotation flags on both edges of all 630 outputs.
With the SDC, all 3,780 minima must be annotated and all maxima must remain
unmodified. Without the SDC, every minimum must revert to its distinct
Liberty delay. This detects a missing or ineffective minimum-delay override.

The full run compares 53,652 values against independent interpolation of the
saved measurement tables with a 0.00003 ns numerical tolerance. This tests
file generation, corner selection and OpenSTA propagation. Physical extraction,
analog waveform accuracy and timing for a particular programmed design need
separate validation.
