# Measuring a configured fabric

Use case analysis when the gate-level netlist contains a mux whose select input stays constant while the circuit operates. OpenSTA propagates the chosen level and removes disabled branches from its path searches. A single model then describes the selected configuration across its requested PVT corners.

A **mode** chooses the active hardware paths. A **corner** chooses the cell libraries, RC inputs and margin. Keep the two independent. For instance, the buffered clock can operate at slow, typical and fast PVT.

## Run the selectable example

The [structural netlist](../examples/selectable/mux_paths.v) has a single rising-edge register. One bit chooses between two input and output routes. A second bit changes only the register clock route. Reset stays inactive throughout.

| Mode | `cfg[0]` | `cfg[1]` | Active branches |
|---|---:|---:|---|
| `direct` | 0 | 0 | All three muxes select their shorter path |
| `buffered_data` | 1 | 0 | Two buffers before the input mux and two before the output mux |
| `buffered_clock` | 0 | 1 | Two buffers before the register clock mux |

Run these commands from the directory containing `pyproject.toml`. Each mode needs its own new or empty destination.

~~~bash
for mode in direct buffered_data buffered_clock
do
    uv run fabric-timing examples/selectable/selectable_project.json \
        --mode "$mode" -o "out/my-modes/$mode"
done
~~~

Each destination contains the same cell name and pin inventory. Use only one mode's library for that cell in a given analysis. Load its matching SDC after linking. The mode cannot be switched by applying a different minimum-delay SDC to a previously linked Liberty.

## What changes in the timing

These are measured CMOS5L typical values from the [three selectable modes](../examples/selectable/selectable_project.json). The example uses ideal wires, no added margin, 0.25 ns clock slew, 0.10 ns input slew and 0.020 pF output load. Times are in ns. Input and output values refer to rising data transitions.

| Mode | Setup | Hold | Late clock-to-output | Max rising clock insertion | Minimum output delay in SDC |
|---|---:|---:|---:|---:|---:|
| Direct | 0.070858 | −0.012242 | 0.481800 | 0.160209 | 0.325400 |
| Buffered data | 0.179939 | −0.116637 | 0.594209 | 0.160209 | 0.429836 |
| Buffered clock | −0.031105 | 0.094401 | 0.588443 | 0.266852 | 0.430385 |

The data buffers increase the time needed before the sampling edge. Their delay also prevents new data from reaching the register too early, so the input hold requirement decreases. Clock insertion stays unchanged in that case.

The extra clock buffers delay the sampling edge by about 107 ps. The data can arrive later relative to the macro clock, explaining the negative setup value. The later clock also tightens hold and delays launch at the output. The SDC column is the earliest rising output arrival across the entire sampled grid, so it has no single load or clock slew.

## Configure another design

Start with the [complete JSON](../examples/selectable/selectable_project.json). List each control bit in `fabric.static`. This keeps its capacitance in the interface while excluding it from synchronous data checks. Then choose the fixed and selectable assignments.

~~~json
{
  "fabric": {
    "static": ["reset_n", "cfg[0]", "cfg[1]"],
    "case_analysis": {"reset_n": 1}
  },
  "modes": {
    "direct": {"cfg[0]": 0, "cfg[1]": 0},
    "buffered_data": {"cfg[0]": 1, "cfg[1]": 0},
    "buffered_clock": {"cfg[0]": 0, "cfg[1]": 1}
  }
}
~~~

This fragment shows only the controls. Keep the netlist, top, clocks and corner libraries in the full file. Values must be JSON integers 0 or 1. A pin declared static without an assignment remains unconstrained. Specify every select bit needed to isolate the desired paths.

If the JSON declares modes, select exactly one with `--mode`. Use repeated `--case PIN=VALUE` options to add levels. Quote indexed names in the shell, for example `--case 'cfg[0]=1'`. A conflicting value, duplicate CLI pin, undeclared control or output pin fails generation. The [rows example](../examples/rows/rows_project.json) has a single static reset and needs no mode name.

~~~bash
uv run fabric-timing examples/rows/rows_project.json --case rst_n=1 -c typ -o out/rows-enabled
~~~

The same options are available through the public Python API.

~~~python
from fabric_timing import Characterizer, Project

project = Project.load("examples/selectable/selectable_project.json", mode="buffered_clock")
Characterizer(project).generate("out/clock-mode", corners=("typ",))

enabled = Project.load("examples/rows/rows_project.json", cases={"rst_n": 1})
~~~

## Verify the assumptions

1. Inspect `manifest.json` for the mode and effective `case_analysis` map. The SDC header also records those levels.
2. Check `reports/<corner>/model.json.gz` for the actual timing tables. Clock insertion is under `pins.clk.tree` in this example. Pulse width and insertion measurements receive the same input levels as the data sweep.
3. Check `reports/readback.txt` to confirm that OpenSTA saw the expected minimum delays. The SDC leaves the parent's controls alone. Ensure the actual hardware configuration matches the chosen model.
4. Run `uv run pytest -q tests/integration/test_static_paths.py` to check both polarities at all three PVT corners, including the independent clock and data branches.

A selected mode must expose a valid timing boundary. If the selection enables an input-to-output combinational bypass, generation stops by default. Enable [feedthroughs](hierarchical.md#pin-roles) to measure that path in structural mode. Investigate any data pin that loses every timing path during case analysis.

This mechanism applies to static **input ports** in the structural provider. The OWAS example has its own reconstructed routing model. Its internal configuration latches, configuration-write timing and bitstream decoding are outside the scope of input case analysis. See the [OWAS protocol experiment](../examples/owas/configuration/protocol_notes.md) for the separate RTL check.
