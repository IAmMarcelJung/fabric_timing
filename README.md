# fabric-timing

Build a registered macro interface from gate-level Verilog, matching Liberty libraries and optional SPEFs. The Python API and CLI run the same OpenSTA measurements. Each selected corner gets one Liberty and one companion SDC. The SDC sets the minimum propagation delay on each output edge. Read the matching pair for hold analysis.

The installed wheel contains only [fabric_timing](src/fabric_timing/). All layout, tile, register and PDK choices for the recovered OWAS layout are in [examples/owas](examples/owas/). The standard provider does not import that example.

[How the code is organized](docs/development.md) · [Configuration-dependent timing](docs/static_modes.md) · [Tile assembly](docs/tiles.md) · [OWAS inputs](docs/owas.md)

## Run

Use Python 3.11 or newer, uv and a standalone **OpenSTA 3.1** binary. The Python package needs only the standard library at runtime. The examples refer to the STA executable and PDK under this workspace. Paths in a project file resolve from its directory. Override the tool with `--sta /absolute/path/to/sta` or the `STA` environment variable. Run from `projects/project17/fabric_timing`.

~~~bash
uv sync --locked
uv run fabric-timing --help
uv run fabric-timing examples/array/array_project.json -o ../output/my-array
uv run fabric-timing examples/rows/rows_project.json -c slow -c fast -o ../output/my-rows
uv run fabric-timing examples/selectable/selectable_project.json --mode buffered_clock -o ../output/my-clock
uv run fabric-timing examples/owas/owas_project.json --adapter examples/owas -j 6 -o ../output/my-r3
~~~

Use a new or empty destination. Omitting `-c` selects every corner. The build directory is temporary and the result is published only after the generated set links and minimum assignments read back. `-j` controls concurrent point measurements inside a corner. Each point starts a fresh process to prevent stale RC loads. The full example runs hundreds of OpenSTA processes.

| Example | Input | What to inspect |
|---|---|---|
| [array](examples/array/array_project.json) | Three identical registered tiles with synthetic parent and tile RC | Automatic bus assembly and capacitive loads |
| [rows](examples/rows/rows_project.json) | Two independent clock roots, a forwarded clock, an inverted input data path and a static reset | Per-clock arcs and internal clock latency tables in three PVT views |
| [selectable](examples/selectable/selectable_project.json) | Independent clock and data muxes on one register | Setup, hold and clock insertion as the selected paths change |
| [OWAS](examples/owas/owas_project.json) | Original nominal tile SPEFs, recovered gate connectivity and selected physical routes | Revision 3, 2,979 registers, 895 programmable routes, 166 tiles |

## Select a configuration

Choose one static configuration per release. The structural provider passes the resolved levels to OpenSTA with `set_case_analysis` for both data and clock measurements. Use `--mode` to select a named preset or `--case` to supply individual static input values.

~~~bash
uv run fabric-timing examples/rows/rows_project.json --case rst_n=1 -c typ -o ../output/rows-enabled
~~~

For a worked example with independent data and clock muxes, see [measured mode differences](docs/static_modes.md). The mode is fixed in the measured tables. Use the same configuration in the parent and keep each mode's Liberty and SDC together.

## Python API

~~~python
from pathlib import Path
from fabric_timing import Characterizer, Project

project = Project.load("examples/array/array_project.json")
runner = Characterizer(project, jobs=3)
release = runner.generate(Path("../output/api-array"), corners=("typ",))
~~~

In code, `Fabric`, `Grid`, `Corner` and `Project` also accept constructor arguments. An in-memory measurement is available through `runner.measure(corner, work, reports)`. Supply separate, dedicated work and report directories. It returns a `Model` with named `Pin` objects and arcs grouped by source clock. For a routed FABulous directory, [Assembly.discover](docs/tiles.md) locates the tile files used by a given top netlist.

~~~python
from fabric_timing import Assembly, Characterizer, Corner, Fabric, Project

# Paths below are pathlib.Path objects from your flow.
assembly = Assembly.discover("my_fabric", gates, tile_directory, rc="nom", spef=parent_spef)
fabric = Fabric(
    top=assembly.top,
    clocks=("row0_clk", "row1_clk"),
    netlist=assembly.netlist,
    spef=assembly.spef,
    tiles={n: (t.netlist, t.spef) for n, t in assembly.tiles.items()},
)
project = Project(fabric, (Corner("slow", (cell_lib,)),), sta, clock_tree=True)
result = Characterizer(project).generate(output)
~~~

## Input contract

Use one of the JSON examples as a starting point. Supply physical quantities in **ns and pF**. These are also the required Liberty units. The first PDK library supplies operating voltage, temperature, process and thresholds. Supply matching libraries for all leaf cells. Do not mix PVT views within a corner.

| Key | Meaning |
|---|---|
| `fabric.top`, `fabric.netlist` | Module name and path to structural gate-level Verilog |
| `fabric.tiles` | Optional map from module type to `{"netlist": "...", "spef": "..."}`. Instances and widths come from the parent. Omit for a directly linkable netlist. |
| `fabric.spef` | Optional parent or flat extraction. Without RC the corresponding wires are ideal. |
| `fabric.clocks` | Clock input names. Actual paths determine which clock relates to each data pin. |
| `fabric.forwarded` | Map of positive-unate forwarded outputs to input clock names |
| `fabric.static` | Explicit untimed pins. List bus bits separately. Loads are retained. |
| `fabric.case_analysis` | Fixed levels on declared static inputs. Supply integers 0 or 1. |
| `modes.<name>` | Named map of additional static levels. Select one name through `--mode` or `Project.load(path, mode=...)`. |
| `fabric.area`, `fabric.power` | Optional area in µm² and a two-element list of supply and ground names |
| `corners.<name>.libraries` | Ordered Liberty paths at this PVT. Optional `aliases` map names in the STA flow. |
| `corners.<name>.spef`, `tile_spefs` | Override parent RC or a map of per-type SPEF paths for a particular view |
| `corners.<name>.margin_ns` | Explicit data allowance. Defaults to zero. Added to setup, hold and late delay, subtracted from early delay. |
| `grid.clock`, `grid.data`, `grid.loads` | Independent increasing axes starting at zero, with at least two points each |
| `period_ns`, `max_transition_ns` | Reference period for timing queries and the electrical target for every pin |
| `pulse` | Defaults to true. Characterizes high and low checks per input clock. Requires local pulse constraints. |
| `clock_tree` | Defaults to false. Enables per-input minimum and maximum insertion tables for non-inverting clock trees. |

For a different physical methodology, implement `Provider.measure(context) -> Model`. The provider owns input preparation and sampling. The core validates the model, computes output load limits, writes both views and checks the linked SDC. Pass the object to `Characterizer(project, provider)`. For CLI use, explicitly select a trusted Python package directory with `--adapter`. Its `__init__.py` must export a no-argument `Provider`. `fabric.source` holds application-specific named file or directory paths. Loading JSON alone never imports an adapter.

Use absolute imports from the package root in an adapter. For example, the OWAS provider imports `examples.owas.measurement.fixed_boundary`. Put an `__init__.py` in each package directory. The CLI discovers the outermost package and makes its parent importable while loading the provider, so you can run it from another working directory. The wheel contains only `fabric_timing`.

## Interpretation and limits

- The standard flow handles rising-edge registered data and non-inverting forwarded clock outputs. It supports a flat netlist or [one structural level of routed tiles](docs/tiles.md), including repeated tile types and packed buses. Synthesize RTL before use. Constrain mux modes and static controls, or use a configured netlist. This flow does not infer a bitstream from the fabric.
- Active input arcs come from separate rising and falling start transitions to a capture domain. Output arcs use launch domain and output polarity. Unresolved data pins, active combinational input-to-output paths, falling-edge FFs and missing polarities fail generation. Inouts, transparent latch paths, generated clock relationships, async recovery/removal and unconfigured cyclic logic require a dedicated model. Keep asynchronous controls out of the data model.
- Boundaries assume independent data inputs and output loads. Each OpenSTA point pairs a data slew with an output load. Use dedicated buffers for forwarded outputs. If the external load affects internal capture clocks or other data paths, a two-dimensional boundary table can miss that dependence.
- Setup and hold tables are indexed by data slew then clock slew. Output tables are indexed by clock slew then load. Each SDC minimum is the earliest sampled value across both axes for that arc and polarity. A single scalar can be pessimistic at larger loads. Keep post-CTS clocks propagated. No global derates or clock uncertainty are added.
- Per-output capacitance is the first interpolated crossing of the requested slew target over all rows, arcs and edges, capped by the largest characterized load. A zero-load violation is an error. Recharacterize near an important crossing for finer resolution. A 1.2 ns table can interpolate 0.886 ns while the 0.8 ns design limit still flags it.
- Inspect unannotated drivers in the manifest and confirm that all retained paths have the intended RC. Review [clock measurements and OpenSTA reporting caveats](docs/pulse.md), especially for clock pins that also have forwarding arcs. Minimum pulse widths are digital timing checks. Analog duty-cycle quality and electromigration require separate analysis.

## Load generated views

~~~tcl
define_corners slow typ fast
foreach c {slow typ fast} {
    read_liberty -corner $c [file join $root $c row_array_interface.lib]
}
# Load the matching cell libraries, parent netlist and constraints, and link.
set FABRIC_INSTANCE u_array
source [file join $root apply_corners.tcl]
set_propagated_clock [all_clocks]
~~~

Use the corners actually present in your run. For custom names, set `FABRIC_CORNER_MAP` to a Tcl dictionary such as `{wc slow bc fast}`. With one unnamed default scene, source its specific SDC directly. Apply the per-instance assignments again after relinking. Keep the SDC in the same time units as the emitted Liberty. The [manifest](../output/revision3/manifest.json) records the view metadata and hashes. The raw per-pin tables are in `reports/<corner>/model.json.gz`.

## Tests

See the [development guide](docs/development.md) for the module map, style rules, test inputs and how to refresh the virtual environment after moving the checkout.

~~~bash
uv run pytest -q
uv run mypy
uv run ruff check .
uv run ruff format --check .
uv build --wheel
uv run python examples/owas/validation/compare_revisions.py
uv run python examples/owas/validation/verify_release.py --work ../.work/readback
~~~

Strict mypy covers the core, examples and tests. Ruff checks annotations, NumPy-style docstrings and absolute imports. The wheel includes a `py.typed` marker so type checkers can also use the annotations in client projects.

The suite includes unit failures, structural and extracted arrays, a real routed FABulous tile, separate clock domains, a generated 18-clock fixture, pulse and insertion readback, static mode selection, and configuration writes. The OWAS tests need the [local source inputs](docs/owas.md) and Verilator. The [full release verification](docs/readback.md) checks all data pins and forwarded clocks separately from the fast tests.
