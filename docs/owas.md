# OWAS b907341 example

The [OWAS provider](../examples/owas/) is a separate application of the
characterization API. The installed package has no dependency on this
fabric or its files. The example uses the nine-column eFPGA from b907341
and its recovered tile connectivity. For other fabrics with routed tile
netlists, use [tile assembly](tiles.md) and [registered route sampling](programmable.md).

## Running the example

From the timing project directory, select the example provider explicitly.
The output directory must be new or empty. The direct CLI invocation is

~~~bash
uv run fabric-timing examples/owas/owas_project.json --adapter examples/owas -j 6 -o out/owas
(cd out/owas && sha256sum -c ../../examples/owas/expected_timing.sha256)
uv run python examples/owas/validation/verify_release.py
~~~

The checksums cover all six timing files and the common loader from R3, generated with OpenSTA 3.1.0. The independent [readback](readback.md) compares measured timing against the linked views. To generate only the typical view, add `-c typ` and skip the full-release checks.

As an alternative, embed the example provider in Python.

```bash
uv run python - <<'PY'
from examples.owas import Provider
from fabric_timing import Characterizer, Project

project = Project.load("examples/owas/owas_project.json")
Characterizer(project, Provider(), jobs=4).generate("out/owas")
PY
```

For a smaller check, run `uv run pytest -q tests/integration/test_owas_provider.py`. The tests cover the physical fixtures, omitted parasitics and per-corner overrides.

## Generate a separate clock-ladder view

The default example preserves the R3 files. To add internal insertion
tables for the existing single `UserCLK` and check the new views, run

~~~bash
uv run fabric-timing examples/owas/owas_project.json --adapter examples/owas --clock-tree -j 6 -o out/owas-tree
uv run python examples/owas/validation/verify_release.py --release out/owas-tree --work out/tree-check
~~~

Compare the generated SDC files to R3. The Liberty files gain measured
rise and fall insertion tables, so the R3 Liberty hashes no longer apply.
See [post-CTS checks](pulse.md#check-the-parent-after-cts) for using the
extra Tcl report. This example represents the b907341 west-to-east
layout. For a reversed ladder or a new row interface use the matching
physical inputs and [the generic flow](programmable.md#use-the-api-for-a-different-fabric).

## Physical inputs

Paths in [owas_project.json](../examples/owas/owas_project.json) are relative to that
file. All the inputs ship in this checkout. See [sources and checksums](../examples/input_sources.md). There are no manual SPEF edits or intermediate files to prepare.

| Field | Role |
|---|---|
| `top_netlist` | Routed `eFPGA.nl.v.gz` with 166 tile instances and their actual bus connections. |
| `top_lef` | Macro area and independent check of 1,772 signal pin names and directions. |
| `top_spef` | Top-level `eFPGA.spef.gz` with the geometry-based UserCLK strap and all 18 taps. Use the corrected file described in [the extraction notes](../examples/owas/inputs/top_rc.md). |
| `tile_spefs` | Original 13 nominal extracts, stored as `<type>.nom.spef.gz`. The importer checks `SHA256SUMS` when present. |
| `tiles` | GDS-recovered `<type>.json.gz` files containing cell connections, ports and passive clock aliases. |
| `selection` | Optional saved reachability, omitted by default. The provider discovers clock nets, direct nets and candidate registers from the recovered wiring. |
| `routes` | `route_paths.json.gz` or its uncompressed JSON. The example reuses route identities and ordered cell arcs. It recomputes each output wire capacitance from the extraction. |

The adapter reads plain or gzipped Verilog, LEF, JSON and SPEF files.
For an explicit path include the file's actual suffix. In the two tile
directories it looks for the original name first and then appends `.gz`
if no plain file exists. [Input verification](../examples/input_sources.md)
covers the stored files and preserves the original extraction hashes.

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

## Change the interconnect assumptions

For a quick ideal-wire comparison, add `--no-spef` to the generation command, use a fresh destination and skip the R3 checksum comparison. To study a single level, omit only `fabric.source.top_spef` or `fabric.source.tile_spefs`. The example preserves receiver capacitance and represents omitted conductors with zero wire resistance and capacitance.

Set `corners.<name>.spef` for the top override and `corners.<name>.tile_spefs` for a map from tile type to replacement file. The adapter checks names against the layout. With nominal defaults present, unlisted types retain their nominal extraction. Without the default directory supply all 13 types or leave tile RC entirely ideal. A named file that is missing or fails a check aborts the build. Inspect `views.<name>.details.parasitics` in the manifest for actual filenames, hashes and coverage. The generic structural provider also supports partial extraction by tile type.

The provider discovers the first reachable registers on the recovered
gate graph and checks the result against the b907341 fingerprint. An
optional `selection` file must match this fingerprint and use indices
into sorted register instance names. Generating R3 requires neither
this cache nor a new synthesis run.

### Why the example keeps a route file

R3 remeasures a specific set of 895 chains from R2. The original search
selected two nearby FLUT registers per programmable pin by gate count,
preferring another tile on a tie and avoiding enable and synchronous reset
shortcuts on capture paths. The second set came from limiting hold and
early output paths over three cell corners and six clock slews. A local
two-pattern check held side inputs stable. The 648 nearby chains and
354 limiting chains shared 107 identical pin, register and gate sequences.

The example retains those exact identities to reproduce R3. It recomputes
loads, clock arrivals and timing. The [generic sampler](programmable.md)
selects chains from the supplied netlist and requires no saved route file.
It cannot reconstruct the historical R2 timing witnesses or prove that
a given chain is sensitizable.

## Compare endpoint selection

The [endpoint study](../examples/owas/validation/check_endpoint_policy.py)
uses the bundled recovered wiring and calls the generic `RouteSelector`.
It resolves 16 local enable and synchronous reset nets per FLUT tile from
the labels of this specific recovery. The control identities, tile names
and diagnostic pin locations live in the example. No external tile-name
file is needed. From the project root, choose a new route directory and run

~~~bash
uv run python -m examples.owas.validation.check_endpoint_policy \
    --report out/study.json --routes-dir out/samples
~~~

This graph-only comparison does not call OpenSTA. `out/study.json`
includes changed chains, guessed anchors and historical endpoint losses.
The two saved single-clock samples can be measured on the same extracted
design. To generate typical views with OpenSTA, run

~~~bash
uv run python - <<'PY'
from dataclasses import replace
from pathlib import Path
from examples.owas import Provider
from fabric_timing import Characterizer, Project

p = Project.load("examples/owas/owas_project.json")
for label in ("default", "filtered"):
    routes = Path("out/samples", label + ".json.gz").resolve()
    fabric = replace(p.fabric, source={**p.fabric.source, "routes": routes})
    model = Characterizer(replace(p, fabric=fabric), Provider(), jobs=4)
    model.generate(Path("out") / label, corners=("typ",))
PY
~~~

Both trials use 648 nearby chains. The normal OWAS release retains its
895 historical chains. On the recovered b907341 netlist the default
selector matched 398 nearby pin/register pairs and 337 gate sequences.
FLUT eligibility, tile diversity and capture exclusions matched all 648
pairs and 636 sequences. Equal-depth traversal can choose a different
sequence to the same register. The 247 minimum-only chains in the
original release can also affect late timing.

The 18-row experiment splits the common root at the 18 physical drivers
in memory. It retains the old data wiring and uses illustrative pin
locations derived partly from the old routes. It measures **connectivity
only**. It cannot characterize the physical no-halo build. An inclusive
two-row and two-column radius with FLUT-only placement excludes 46
historical minimum endpoints. The same distance rule with all tile
types retains those endpoints, but excludes 24 nearby ones. Both runs
retain all historical nearby pin/clock pairs. This shows why checking
clock coverage alone can miss a change in endpoint coverage. Neither
placement rule is a default or a validated restriction on user designs.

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
