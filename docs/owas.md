# OWAS b907341 example

The [OWAS provider](../examples/owas/) is a separate application of the
characterization API. The installed package has no dependency on this
fabric or its files. The example uses the nine-column eFPGA from b907341
and its recovered tile connectivity. For other fabrics with routed tile
netlists, see [tile assembly](tiles.md).

## Running the example

From the timing project directory, select the example provider explicitly.
The output directory must be new or empty. The direct CLI invocation is

~~~bash
uv run fabric-timing examples/owas/owas_project.json --adapter examples/owas -j 6 -o ../output/owas-rebuilt
~~~

For embedding in Python, pass the example provider explicitly.

```bash
uv run python - <<'PY'
from examples.owas import Provider
from fabric_timing import Characterizer, Project

project = Project.load("examples/owas/owas_project.json")
Characterizer(project, Provider(), jobs=4).generate("out/owas")
PY
```

For a smaller check, run `uv run pytest -q tests/integration/test_owas_provider.py`. The last
test builds the physical fixtures at the slow corner and links both in
OpenSTA when available. It skips if the layout or library inputs are absent.

## Physical inputs

Paths in [owas_project.json](../examples/owas/owas_project.json) are relative to that
file. The following `fabric.source` fields point to data in the workspace.
The example neither runs the older project nor imports its Python modules.

| Field | Role |
|---|---|
| `top_netlist` | Routed `eFPGA.nl.v` with 166 tile instances and their actual bus connections. |
| `top_lef` | Macro area and independent check of 1,772 signal pin names and directions. |
| `top_spef` | Top-level `eFPGA.spef` with the geometry-based UserCLK strap and all 18 taps. Use the corrected file described in [the extraction notes](../../../project16/top_rc.md). |
| `tile_spefs` | Original 13 `<type>.nom.spef` files. The importer checks `SHA256SUMS` when present. |
| `tiles` | GDS-recovered `<type>.json` files containing cell connections, ports and passive clock aliases. |
| `selection` | `selection.json` giving clock nets, direct nets and candidate register indices. These indices refer to sorted register instance names. |
| `routes` | `route_paths.json.gz` or its uncompressed JSON. The example reuses route identities and ordered cell arcs. It recomputes each output wire capacitance from the extraction. |

Each corner supplies the CMOS5L standard-cell library first and the matching
custom latch library second. Voltage and temperature must agree. The example
uses **nominal interconnect for all three cell corners**. This captures PVT
changes in the cells and input loads. The supplied SPEFs do not cover
interconnect process variation.

The importer checks the b907341 topology against fingerprints of parsed
top-level wiring, recovered tile graphs and endpoint selection. The data
files are tied to this layout. A change to the tile wiring or numbering
requires a new recovery and route selection. Changing only a library
corner does not require either step.

## Inspecting the extracted designs

To retain the physical fixtures for inspection, call the example input
builder directly. This step does not run the timing sweeps.

```python
from pathlib import Path
from examples.owas.source import OwasSource
from fabric_timing import Project

project = Project.load("examples/owas/owas_project.json")
source = OwasSource.from_dict(project.fabric.source, Path.cwd())
slow = next(c for c in project.corners if c.name == "slow")
build = source.build(slow.libraries, Path("out/owas-physical"))
print(len(build.registers), len(build.direct), len(build.routes))
```

- `boundary.v` and `boundary.spef` retain the clock paths to 2,979 registers,
  eight forwarded clocks, and 643 direct functional pins. The other
  register outputs are disconnected when outside this subgraph.
  `rc.json` lists wire and receiver capacitances, terminals and resistor
  counts for each of the 1,075 retained nets.
- `isolated/chains.v`, `isolated/chains.spef` and `isolated/paths.json` hold
  895 sampled chains across 324 programmable pins. Each copy keeps the
  original gate pin, distributed RC and other receivers at their electrical
  taps. Side-load outputs stay disconnected. The measurement provider
  applies each register's clock latency and slew from the boundary run.
- `input_caps.json` contains the top and tile wire capacitances plus the
  corner-specific Liberty receiver loads in pF. It covers every signal
  port, including the 796 FrameData and FrameStrobe bits. Only inputs use
  these values as macro input loads.

## Checks and limitations

The importer pairs the original SPEF identifiers with placed cells by tile
port, cell type and named pin connections. It verifies the resulting map
edge by edge. The original extracts omit unused inverter output stubs.
The input loads of those inverters remain connected.

The SPEFs use ns, pF and ohms, with pin loads excluded. Explicit coupling
contributes once to the local node of each listed net at factor one.
Passive feedthroughs share the same logical clock net while retaining
distinct physical taps. Two abutting tile ports share one contact. Every
emitted RC network must form a connected tree.

The selected chains are checked for matching endpoints, direction, pin
connectivity and loops. Their coverage describes sampled routes across
all programmable pins. It does not establish a legal simultaneous
bitstream or a worst case over every possible configuration. FrameData
and FrameStrobe are static in functional operation. Configuration write
timing needs its own analysis.
