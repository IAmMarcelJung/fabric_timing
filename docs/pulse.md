# Clock pulse width at a fabric input

`PulseAnalyzer.measure(slews)` returns two lists, high then low, in ns and in the
requested slew order. Use a separate work directory for each PVT and clock.
Each point starts a fresh OpenSTA process, links the structural design, reads
the requested SPEF and propagates one input clock. The 20 ns period and 50%
duty cycle give known 10 ns reference pulses. The only excitation is an ideal
transition at the selected input with equal rise and fall slew. The design
receives no input latency, clock uncertainty, data timing allowances or derates.

## What sets each limit

At each driven edge-triggered register, subtract the **source edge arrival**
from the corresponding clock pin arrival. This removes the reference waveform,
including the half period on a falling source edge. Call the resulting rise and
fall insertions `R` and `F`. Use the evaluated Liberty pulse checks at that
pin, including the propagated local slew. OpenSTA's graph exposes a width
self-edge whose opening transition selects the constraint. In the CMOS5L
`constrained_pin_transition` table the closing edge supplies the slew. A high
check opens on a rise and uses the falling slew. A low check opens on a fall
and uses the rising slew.

For a non-inverting path the source requirements for that register are

```text
high = local_high + max(R_early − F_early, R_late − F_late)
low  = local_low  + max(F_early − R_early, F_late − R_late)
```

For an inverting path, exchange high and low at the source. Take the largest
requirement per source polarity across all the clock's registers, with zero as
the physical floor. Each register contributes its own pulse constraint and
its own signed distortion. A uniform change in insertion cancels.

This matches OpenSTA 3.1's default pulse check. It evaluates the local limit
at the max analysis point and removes common path pessimism for opposite
edges. For high, subtracting `min(R_late − R_early, F_late − F_early)` from
`R_late − F_early` gives exactly the paired expression above. The calculation
swaps edges for low. This avoids counting the min-to-max spread a second time.
The code checks every pin and polarity against the local width, actual width
and slack in `report_check_types -min_pulse_width`. A 0.00001 ns numeric
tolerance covers report precision. It adds no allowance to the result.

## Single-UserCLK CMOS5L example

The b907341 boundary with nominal wire RC contains 2,979 driven FF clock pins.
The eight input slews were 0, 0.02, 0.1, 0.25, 0.5, 0.8, 1 and 1.2 ns. All
142,992 native checks agreed across three PVT views. The table gives clock
input requirements in ns. The last two columns take the largest value over
the sampled slew axis separately for high and low.

| Cell corner | High at 0.25 ns | Low at 0.25 ns | Largest high | Largest low |
|---|---:|---:|---:|---:|
| Slow | 0.437822 | 0.304763 | 0.443498 | 0.304834 |
| Typical | 0.294409 | 0.189651 | 0.296296 | 0.191385 |
| Fast | 0.193184 | 0.129777 | 0.205824 | 0.131990 |

At typical and 0.25 ns slew, `Tile_X9Y10_FLUT51PSDM__c2640/CLK` limits
high. Its 0.205940 ns local requirement plus 0.088469 ns of pulse shortening
gives 0.294409 ns. A different pin, `Tile_X1Y1_FLUT51PSDM__c2640/CLK`,
limits low. Its 0.270566 ns local limit benefits from 0.080914 ns of pulse
lengthening, giving 0.189651 ns before rounding the components.

## Evidence and scope

- `witnesses.csv` records the limiting pin for each source polarity at each
  slew. `native_ns` is the nominal half period minus the independent STA slack.
  `pulse_<index>.log` retains all per-pin fields, clock nodes and STA reports.
- `pytest tests/integration/test_clock_pulse.py` checks paired arithmetic and missing reports.
  With OpenSTA and the bundled CMOS5L library it also checks a direct
  clock at two exact Liberty knots, inversion, clock wire RC and missing SPEF.
- A run requires a unique source polarity at each sink and unconditional high
  and low checks. When mixing parent and tile extractions, the assembler
  identifies wires confined to deliberately omitted views by their flattened
  connectivity. The clock check accepts these ideal wires and continues to
  reject a missing clock driver on a supplied view. The manifest lists the
  intentional exceptions under `intentional_ideal_drivers`. Each clock has
  a separate measurement sweep.
- These are sequential clock checks for a specified slew. They do not model
  nonlinear rejection of narrow pulses, prove a full-swing waveform, or set
  a maximum frequency. A source must also meet transition and waveform
  limits. Downstream receivers on forwarded clocks require their own checks.
  A clock with very different rising and falling slews requires additional
  characterization.

## Optional internal clock latency

Set `clock_tree=True` in a Python `Project`, or `"clock_tree": true` in its
JSON file, to emit `min_clock_tree_path` and `max_clock_tree_path` groups.
The option defaults to off. It works independently of the `pulse` switch.
When both are on, they share the same OpenSTA sweep. Each named clock gets
its own runs and its own `reports/<corner>/tree_<clock>.csv`.

At each slew, take the earliest early insertion and the latest late insertion
over all FF clock pins driven by that source. Compute those extremes
independently for rising and falling transitions. The CSV names each limiting
sink. The Liberty groups use `cell_rise` and `cell_fall` tables indexed by input
transition. Only non-inverting clock paths are supported here because
OpenSTA's internal latency report looks up equal source and sink polarities.
The pulse calculation alone also supports inverting paths.

With the wrapper linked and the clocks defined and propagated, run
`report_clock_latency -include_internal_latency -digits 9` to see these
contributions. The setup, hold and clock-to-output measurements already
include their individual physical clock paths. Leave that insertion out of
any extra parent clock latency. The writer leaves `is_macro_cell` unset.
OpenSTA 3.1 applies separate timing adjustments to cells marked as macros
under ideal clocks. The propagated-clock test in `tests/integration/test_clock_tree.py` checks
interpolation on the two clocks in `examples/rows` and verifies that the
same 16 data slacks result with and without the internal latency groups.
