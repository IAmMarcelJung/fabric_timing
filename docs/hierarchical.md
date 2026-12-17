# Characterizing a parent with hard macros

Use this flow when a mapped parent contains a previously characterized block.
For each corner you get a new Liberty and companion SDC for the **parent pins**.
A chip that instantiates this parent only needs the parent pair. Keep the
expanded design for checking paths between registers inside the parent.

## Try both levels

Run from the checkout with standalone OpenSTA 3.1 on `PATH` or set `STA`
to its executable. The design files and three PVT libraries are bundled.

~~~bash
uv sync --locked
uv run python -m examples.hierarchical.build_parent -o out/system -j 4
cat out/system/parent/reports/typ/hierarchy.json
cat out/system/parent/reports/typ/child_clocks_north.csv
~~~

The [example](../examples/hierarchical/build_parent.py) first characterizes
[rows](../examples/rows/rows_project.json). Its [parent](../examples/hierarchical/parent.v)
buffers two independent clock inputs, connects each to a different child
clock pin and clocks a local register through the child's forwarded clock.
Inspect `out/system/parent/{slow,typ,fast}/row_system_interface.{lib,sdc}`
and the matching `reports`. Use a fresh output directory for each run.

To rerun only the parent at typ with the default sweep grid, use the child
just generated.

~~~bash
uv run fabric-timing --netlist examples/hierarchical/parent.v --top row_system \
  --clock north --clock south -c typ \
  --lib examples/libraries/sg13cmos5l_stdcell_typ_1p20V_25C.lib \
  --macro tile out/system/child/typ/row_array_interface.lib \
               out/system/child/typ/row_array_interface.sdc \
  -o out/system-typ
~~~

Repeat `--macro INSTANCE LIBERTY SDC` for additional children. Use `-` for
the last argument only for an intentional Liberty-only view. That child will
use Liberty for early timing too. Any separate minimum assignments from its
original release will be missing.

## Configure a new parent

The parent can contain ordinary cells and multiple hard instances. Supply a
linked instance path such as `core/bank[1]`, without a top module prefix.
Use one entry for every copy of each declared child cell. Use the same
instance paths and cell types in each corner. Libraries can differ by corner.
The tool deduplicates identical library paths and rejects competing definitions
of the same child cell.

Save the following as `parent.json` at the checkout root to use the example
child. Run `uv run fabric-timing parent.json -o out/parent`. Paths are relative
to the JSON. Repeat the corner entry with matching files for other PVT views.

~~~json
{
  "fabric": {
    "top": "row_system",
    "netlist": "examples/hierarchical/parent.v",
    "clocks": ["north", "south"]
  },
  "corners": {
    "system_tt": {
      "libraries": ["examples/libraries/sg13cmos5l_stdcell_typ_1p20V_25C.lib"],
      "macros": {
        "tile": {
          "cell": "row_array",
          "view": "typ",
          "liberty": "out/system/child/typ/row_array_interface.lib",
          "sdc": "out/system/child/typ/row_array_interface.sdc"
        }
      }
    }
  }
}
~~~

`cell` can be inferred for a single-cell Liberty. `view` maps the parent
corner to the name used by the child's SDC and defaults to the parent
corner name. Omit both `view` and `sdc` for Liberty-only timing.

With the Python API, construct the same project directly or load the JSON
with `Project.load("parent.json")`.

~~~python
from pathlib import Path
from fabric_timing import Characterizer, Corner, Fabric, Macro, Project
from fabric_timing.configuration.inputs import resolve_sta

prefix = Path("out/system/child/typ/row_array_interface")
tile = Macro(prefix.with_suffix(".lib"), prefix.with_suffix(".sdc"), view="typ")
cells = Path("examples/libraries/sg13cmos5l_stdcell_typ_1p20V_25C.lib")
view = Corner("system_tt", (cells,), macros={"tile": tile})
top = Fabric("row_system", ("north", "south"), Path("examples/hierarchical/parent.v"))
project = Project(top, (view,), resolve_sta(None))
release = Characterizer(project, jobs=4).generate("out/parent-api")
~~~

- Supply parent wiring in `fabric.spef` or `corners.<name>.spef`. Omission
  gives ideal parent wires with receiver capacitance. Child timing already
  contains the child's own RC. `--no-spef` leaves that timing intact.
- Use one consistent static configuration at each level. Generate any
  sampled or adapter-specific child separately. The parent uses structural
  timing and inherits the child's coverage limits and assumptions.
- `margin_ns` defaults to zero. A parent margin is additional to any margin
  already built into the child. Keep clock uncertainty, generated clocks,
  path exceptions and system I/O budgets in the integration constraints.
- Child SDCs are **trusted Tcl**. After each link the provider sources each
  file in its own local scope with `FABRIC_INSTANCE` and `FABRIC_CORNER_MAP`.
  Use companions that assign the minimum delay of each clock-to-output and
  combinational arc. The graph audit checks these annotations, including
  absence of maximum overrides and assignments on Liberty-only instances.
  An arbitrary chip signoff script is outside this interface.

## Pin roles

| Setting under `fabric` | CLI for a direct netlist | Meaning |
|---|---|---|
| `"forwarded": {"tap": "clk"}` | `--forwarded tap clk` | Non-inverting exported clock. The parent may also use a child's forwarded clock internally. |
| `"resets": {"rst_n": "rise"}` | `--reset rst_n rise` | Measure recovery and removal on deassertion against rising clock edges. Use `fall` for active-high reset. |
| `"mixed_resets": {"rst_n": "rise"}` | `--mixed-reset rst_n rise` | Preserve both reset release and synchronous checks on the same input. |
| `"feedthroughs": true` | `--feedthroughs` | Measure active combinational data paths across the boundary, including ports shared with clocked paths. |
| `"static": ["test"]` | `--static test` | Explicitly untimed control. Use [case analysis](static_modes.md) to select its level. |

Use `resets` for a purely asynchronous control. If the same pin also feeds a
synchronous bank input or a register D path, use `mixed_resets` instead.
In Python this is `Fabric(..., mixed_resets={"rst_n": "rise"})`. The edge
specifies release at the parent port, including any inversions inside.
The flow requires both uses somewhere on a mixed pin and preserves just
the checks present on each related clock and edge. For example, a bank with
rising-only setup and hold and an active-low flip-flop reset can give four
checks on the rising transition and none on the falling transition. Missing
checks inside a child cannot be reconstructed from its other arcs.
Asynchronous assertion timing and reset-to-output bypasses are unsupported.

An active data bypass stops the default structural run. With
feedthroughs enabled, a separate sweep varies data slew and load. Positive,
negative and non-unate arcs carry their sense. For non-unate paths the late
and early extrema are taken separately for each output polarity. On shared
outputs, the clocked sweep holds unrelated data transitions at zero and the
data sweep holds unrelated clock transitions at zero. This cannot capture
every simultaneous input transition. Negative guarded output minima are
rejected.

## Where a path starts and ends

The parent exports the first capture and last launch visible at its pins.
An input passing through gates to a registered child input includes those
gates and the child's input constraint. A registered child output passing
through gates to a parent output includes the launch delay and the gates.
Ordinary parent registers compete with child paths. The limiting endpoint
can differ for early and late analysis and for each polarity. A register in
the middle separates two paths. Check the intervening register-to-register
path on the expanded netlist, including the child companions.

If data leaves a parent and returns to it, connect both ports in the enclosing
netlist. Apply the parent SDC to that instance, propagate its clocks and
include external loads, logic and RC there. STA combines the parent launch,
outside logic and parent capture in a single path. Enable `feedthroughs`
when a segment also traverses the parent combinationally. Such a segment
gets its own input-to-output arc. A purely combinational feedback loop
requires separate analysis. The boundary cannot represent an arbitrary
cycle or the effect of one port's load on another internal data path.
When a feedthrough output's driver also appears on a measured input
capture path, generation stops. Isolate that output with its own buffer.
Only the selected paths are checked. Inspect other fanout and loading
in the expanded design.

Keep the final driver of an exported clock separate from any internal
clock sink. Upstream stages may be shared. A load on the last driver can
change internal insertion, which has no output-load axis. The clock
check rejects this shared driver. When checking a supplied SPEF, the
clock sweep also traces the final branch to each forwarded output. Enable
`clock_tree` for insertion tables and inspect any missing child trees.

## How to check the result

1. Inspect `manifest.json` for child hashes, missing parasitics and the
   selected corner. Check the coverage of the original child as well.
2. In `reports/<corner>/child_clocks_<clock>.csv`, the total sink arrival
   is the parent network delay plus child internal insertion evaluated at
   the local slew for that edge and timing mode. The upstream clock path
   to a local FF through a child forwarding arc already includes the
   forwarding delay. No internal insertion is added to that path.
3. Inspect `tree_<clock>.csv` for the limiting sink and `pulse_<clock>.csv`
   for high and low checks. Clock-tree reporting defaults to enabled for
   projects with macros. Set `clock_tree` to false to omit the tables.
   Child bounds must be paired, unconditional, positive-unate rise/fall
   tables in ns, either scalar or indexed by input transition. Check
   `extrapolated`. A missing tree is labeled `boundary_only` and provides
   no information about the sinks inside that child. Missing required
   pulse checks stop the run. Use `pulse: false` only if omitting them is
   acceptable.
4. `hierarchy.json` compares the measured parent against a freshly linked,
   directly connected instance of the generated pair at the same grid.
   The check compares pin roles, sources, sense, input loads, timing
   coverage and every exported table value. Timing differences over
   0.00001 ns abort publication. The input load tolerance is 0.0000001 pF
   absolute or one part per million relative. `reports/readback.txt`
   independently checks the linked minimum assignments across all corners.

Each output SDC value is the earliest sampled delay for its source, pin and
output edge over the whole grid, including any parent margin. Readback tests
this scalar against the original minimum. A loaded path can be later in the
expanded design. The check cannot establish timing outside the swept range
or prove internal setup and hold closure. Run STA on the expanded parent
before handing off the pair.

**Check the external driver as well as the pin waveform.** The grid
prescribes arrival and slew at the input pin. The Liberty input capacitance
places the whole load at one point. If resistance shields a large branch
of the input wire, that approximation can delay the external driver and
hide a hold violation. Compare input arrival, slew and slack with the actual
launch FF and driver in both views. Replaying the expanded arrival and slew
at the collapsed pin helps isolate this effect. For a sensitive pin, keep
the expanded path for signoff. Moving the distributed input net outside
the model requires recharacterization at the new receiver boundary so the
wire and pin loads are counted once.

Run the independent boundary checks from the repository root with OpenSTA
on the path or selected by `STA`. The tests compare expanded and reloaded
timing under external constraints. The feedback test also checks the gate
netlist with wire RC and a control run that omits the companion.

~~~bash
uv run pytest -q tests/integration/test_{macro_integration,mixed_parent_paths,macro_feedback,reset_constraints,nested_clocks,parent_clock_paths}.py
~~~

## Use the parent in LibreLane

Select the measured Liberty for the corresponding macro and STA corner.
Keep the actual macro LEF and GDS. With `STA_MACRO_PRIORITIZE_NL: false`,
check the timing log to confirm that the intended macro library was linked.
In each linked STA session apply the matching companion to each instance.
For example, for the typ release from `out/system` and a single analysis corner,
set `root` to the absolute path of `out/system/parent` and use the following.

~~~tcl
set FABRIC_INSTANCE u_system
set FABRIC_CORNER_MAP [dict create nom_typ_1p20V_25C typ]
source [file join $root typ row_system_interface.sdc]
~~~

For [several corners](../README.md#load-generated-views), map every active
name and source `apply_corners.tcl`. For post-CTS comparison first apply
the system clock definitions and propagate the clocks. In OpenSTA 3.1.0,
a first latency query can stop at a child input even when its forwarding
arc drives more sinks. Force a full timing update before comparing the
expanded and reloaded views. The parent provider and the generated
`report_clock_arrivals.tcl` already request that update.

~~~tcl
set_propagated_clock [all_clocks]
::sta::find_timing_cmd 0
report_clock_latency -include_internal_latency -digits 9
~~~

The data arcs already include their path-specific clock delay. Adding that
same insertion as clock latency would count it twice. Reload the companion
after relinking. A standalone `write_sdc` dump can omit assigned delays.
