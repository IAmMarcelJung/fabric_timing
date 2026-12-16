# OWAS release readback

From the repository root, build all three views into a new directory and
check them with an independent OpenSTA run. If a complete release already
exists, run only the second command.

```sh
uv run fabric-timing examples/owas/owas_project.json --adapter examples/owas -j 6 -o out/owas
python3 examples/owas/validation/verify_release.py
```

The check uses Python 3.11 or newer, the standard library and OpenSTA 3.1.
Supply `--sta /path/to/sta`, set the `STA` environment variable or put
`sta` on `PATH`, in that order of precedence. Paths passed on the command
line are relative to the current directory. The physical eFPGA port list
and matching CMOS5L standard cells come from the paths in the bundled
[OWAS project](../examples/owas/owas_project.json).

The checker reads `--release` (default `out/owas`). It needs each corner's
`eFPGA_interface.lib`, `eFPGA_interface.sdc`, the shared `apply_corners.tcl`
and the measurement records under `reports/<corner>/model.json.gz`.
The compact Liberty and SDC pairs alone lack those reference measurements.
The generated wrappers, Tcl scripts, logs and `comparison.csv` stay in
`--work` (default `out/readback`), outside the release. A successful run
ends with `PASS`. Each CSV row includes the case, pin, edge, quantity and
expected, observed and absolute error values in ns.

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

## Optional historical comparisons

These two checks use external archives. Neither is required to generate
or validate the current model. Set `R2` to an extracted baseline containing
the `slow`, `typ` and `fast` Liberty and SDC pairs for revision 2.

```sh
python3 examples/owas/validation/compare_revisions.py --r2 "$R2"
python3 examples/owas/validation/check_parent.py --r2 "$R2" --archive "$ARCHIVE"
```

Both commands accept `--release` (default `out/owas`). The first compares
the timing values on the shared grid and reports output load changes to
`--csv` (default `out/comparison.csv`). It runs without a simulator.

The second check also requires the archived parent implementation. Point
`ARCHIVE` at a directory containing these two snapshots.

- `subsystem/MACROS/efpga_subsystem_top/views` contains the parent netlist in
  `nl/` and the nominal compressed SPEF in `spef/nom/`.
- `review_dev` contains the archived constraints under
  `librelane/efpga_subsystem_top/` and three nominal Liberty views for each
  of `MACROS/act_bank_container` and `MACROS/psum_requant_container`.

The parent replay uses the same OpenSTA selection as the release check.
It writes six logs and their path reports under `runs/` in `--work`
(default `out/parent`), alongside `timing.csv`, `violations.csv`,
`sha256.json` and a summary. It checks the archived exceptions and all
630 minimum-delay pairs in each view. This historical netlist leaves
840 drivers unannotated, including eight forwarded clocks. Its slack
comparison cannot establish signoff on a current layout.
