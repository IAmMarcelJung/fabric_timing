# Sampling registered paths in a programmable fabric

Use this flow when a mapped design can connect a data pin to different
registers depending on the configuration. It finds reachable registers,
traces their input clocks and measures a sample of data paths in OpenSTA.
A separate search estimates hold requirements and early output delays
over the modeled graph. You can start without a bitstream, precomputed
tile graphs, route lists or endpoint files.

**Scope matters.** A bypass from a data input to a data output has no
register on the path. Sampling excludes those paths. The generated
Liberty and SDC carry a scope warning. The default structural flow
rejects an active bypass. When the mux settings are known, start with
[a static mode](static_modes.md) or a configured netlist. An active
combinational interface needs separate timing arcs.

## Try two clocks

The [project](../examples/programmable/programmable_project.json) points
to [one mapped module](../examples/programmable/sampled.v) and the shared
typical library. No SPEF is needed. From the repository root, run

~~~bash
uv run fabric-timing examples/programmable/programmable_project.json -o out/programmable
~~~

Both `north` and `south` can capture `d` and launch `q`. Their clock
trees have different numbers of buffers. The tool writes two related
clocks on each data pin, a rise and fall insertion table for each clock
and four minimum delay assignments. The selector `bypass` also permits
`d` to reach `q` directly. The manifest lists `q` under
`views.typ.details.excluded_feedthrough_outputs`.

## Use the API for a different fabric

Load a [structural project](tiles.md) and add a `Sampling` policy.
The following example uses the included array. Replace its project
path and cell settings when adapting it to another design.

~~~python
from dataclasses import replace
from fabric_timing import Characterizer, Project, RegisterCell, Sampling

base = Project.load("examples/array/array_project.json")
register = RegisterCell("sg13cmos5l_dfrbpq_1", data="D", output="Q", clock="CLK")
policy = Sampling(register, paths_per_pin=2, ties={"RESET_B": 1})
project = replace(base, sampling=policy, clock_tree=True)
Characterizer(project, jobs=3).generate("out/sampled-array")
~~~

For a direct CLI run with the default D, Q and CLK pin names, add
`--sample-register CELL --register-tie RESET_B=1 --paths-per-pin 2` to
the [mapped netlist command](../README.md). Omit the tie for a register
without a reset. Use JSON or Python for other pin names.

1. Supply mapped structural Verilog, flat or with one level of tiles,
   and matching ns/pF Liberty views. The [tile guide](tiles.md) explains
   discovery and optional top and tile SPEFs. Missing extraction levels
   use ideal wiring with receiver loads. An invalid supplied file fails.
2. Declare the actual clock input names in `fabric.clocks`. For 18 row
   clocks, set `clocks=tuple(f"Tile_X0Y{y}_UserCLK" for y in range(18))`
   on the fabric and enable `clock_tree=True` on the project. Each
   register must trace to one non-inverting root. A data pin can have
   several related clocks. No row or tile name is inferred from geometry.
3. Identify the common rising-edge register cell and its scalar pins.
   Tie additional register controls to their functional levels on the
   sampled copies. List untimed macro pins in `fabric.static`. Static
   labels alone do not select a mux path. Sampling rejects case analysis.
   Use `register.ignored_cells` only for types known to be outside the
   functional search, such as inactive configuration storage.
4. Choose a clock slew, data slew and load grid that spans the parent
   design. Margins default to zero. Set a per-corner allowance only if
   justified by validation of that design.

## Inspect coverage before use

The tool follows combinational connectivity up to the first register
on each side. It samples distinct nearby endpoints in order of gate
count. The default target is two per pin, with at least one route for
every reachable clock even if that exceeds the target. A pin wired directly
to one register is measured with its actual interconnect on the boundary.
It needs no estimate for unseen mux choices. Multiple paths to the same
register can have different delays, so a unique endpoint alone does not
qualify a path for this treatment.

OpenSTA first propagates each clock through the retained clock network.
Each isolated data path then uses the arrival and slew measured at its
own register. The path copy retains the wire parasitics and other receiver
loads on its nets. Output loads must be independent. If a sampled path
passes through another macro output, the tool rejects it because the
other output's external load would also affect the delay.

For each clock and data edge, setup and late output timing use the
largest measured requirement or delay across the samples. For hold and
early output timing, the tool compares the sampled result with the
independent graph search. It keeps the larger hold requirement or the
earlier output arrival. The SDC uses a single minimum per output edge
and related clock across the sweep.

For each corner inspect the following files under `reports/<corner>/`.

| Report | What to check |
|---|---|
| `selection.json.gz` | First reachable registers, their clock roots and fixed pin connections |
| `route_paths.json.gz` | Sampled pins, registers and ordered gate connections, excluding fixed wires |
| `register_latencies.csv.gz` | Measured clock arrival and slew at each register |
| `minimum_paths.csv.gz` | Registers limiting hold or earliest output arrival |
| `model.json.gz` | Per-clock tables and details of exclusions and ideal wires |

The late tables apply to sampled paths. The minimum search includes
unsampled mux choices and retains the stricter result. Structural
reachability alone cannot prove a path is enabled by a legal bitstream.
After place and route, compare the actual register, clock and ordered
connections with the samples. Time uncovered or bypass paths on the
configured design. The [OWAS replay](owas.md) keeps a historical route
set for a separate reproducibility check.
