# Assemble a tiled fabric

Use this flow when a routed parent instantiates gate-level tiles by type. Supply a structural Verilog file for the parent and one gate netlist for each tile type. The assembler reads the instance list from the parent and maps ports by name. Row counts, bus widths, instance names and the set of cell types come from the files. There is no required coordinate convention.

## Where this fits in FABulous

The FABulous final-view layout is one supported directory convention. A nextpnr pip delay describes a programmable interconnect point. Boundary measurements also need the register check and complete clock insertion. Use a configured netlist or an explicit route provider for programmable paths.

## Three-row example

[The array example](../examples/array/array_project.json) contains three instances of the same registered row. Each row has an input buffer, a clock buffer, one FF and an output buffer. All three rows share `clk`. The external buses are `d[2:0]` and `q[2:0]`. The example uses synthetic distributed RC to make the arithmetic easy to check. Each local wire has 3 fF, as does each parent wire. The assembled clock input has 12 fF of wiring, and each data input and output has 6 fF. Receiver capacitances come from the selected Liberty.

For a concrete check, the typical array gives the following values in OpenSTA 3.1. The setup and hold values are for rising `d[0]`. The maximum clock-to-output value is for rising `q[0]`. Both input slews are 0.25 ns and the external load is 20 fF. Each run uses the same netlists and libraries.

| SPEFs used | Clock load (fF) | Data load (fF) | Setup (ns) | Hold (ns) | Clock-to-output (ns) |
|---|---:|---:|---:|---:|---:|
| Neither | 7.351 | 2.450 | 0.109987 | −0.053600 | 0.399082 |
| Parent only | 10.351 | 5.450 | 0.109972 | −0.053573 | 0.408011 |
| Tiles only | 16.351 | 5.450 | 0.111794 | −0.055293 | 0.435003 |
| Both | 19.351 | 8.450 | 0.111749 | −0.055237 | 0.443675 |

The shared clock sees three receiver loads even with ideal wires. Adding the parent contributes 3 fF, while the three tile wires together contribute 9 fF. The [CLI tests](../tests/integration/test_direct_cli.py) check these capacitances in all four cases.

The project file gives paths relative to its own directory. From the package directory you can produce the flattened inputs directly.

```python
from pathlib import Path
from fabric_timing import Project
from fabric_timing.tiles import Assembly, Tile

project = Project.load("examples/array/array_project.json")
f = project.fabric
for corner in project.corners:
    tiles = {
        kind: Tile(gates, corner.tile_spefs.get(kind, default_rc))
        for kind, (gates, default_rc) in f.tiles.items()
    }
    design = Assembly(f.top, f.netlist, corner.spef or f.spef, tiles)
    netlist, spef = design.build(Path("work") / corner.name)
    print(corner.name, netlist, spef)
```

The result is `flat.v` and, when extraction is available, `flat.spef`. Read the corner libraries and flattened netlist into OpenSTA, link the original top, then read the merged SPEF. Run `report_parasitic_annotation -report_unannotated` to see which drivers are missing extraction. Use a separate work directory per corner.

## Discover tile views

Run this from the checkout to find the mapped modules instantiated in the parent. There is no separate tile list to maintain.

~~~bash
uv run fabric-timing --netlist examples/array/fabric.v --top fabric --clock clk \
    --lib examples/libraries/sg13cmos5l_stdcell_typ_1p20V_25C.lib \
    --tile-dir examples/array --spef examples/array/fabric.spef \
    --require-tile-spef -o out/discovered
~~~

In JSON, replace the explicit `fabric.tiles` object with `"tile_dir": "."` for the same array. The folder resolves from the JSON file. Specify either discovery or explicit tiles.

| Convention | Gate-level module for type T | Optional extraction |
|---|---|---|
| Compact | `T.v` or `T.nl.v` in the root or its `T/` subdirectory | Adjacent `T.<rc>.spef` or, for nominal only, `T.spef` |
| FABulous | `T/macro/final_views/nl/T.nl.v` | `T/macro/final_views/spef/<rc>/T.<rc>.spef` |

If the final-views directory exists it takes precedence over adjacent RTL. Both layouts accept a gzip suffix. Ambiguous choices and broken symlinks fail. Unmatched leaf instances require cells in the supplied Liberty files. Use explicitly listed paths for other naming conventions.

The default RC name is `nom`. Choose a different name using `--tile-rc`, `fabric.tile_rc` or the Python `rc` argument. A missing discovered extraction leaves that type ideal unless `--require-tile-spef`, `fabric.require_tile_spef` or `require_spef=True` is set. This strict option applies during discovery. Explicitly named files must exist.

~~~python
from pathlib import Path
from fabric_timing import Assembly

root = Path("examples/array")
assembly = Assembly.discover("fabric", root / "fabric.v", root, spef=root / "fabric.spef")
netlist, spef = assembly.build(Path("out/assembled"))
~~~

A corner can replace the default parent extraction via `corners.<name>.spef`, or any subset of tiles via `corners.<name>.tile_spefs`. Other types keep their defaults. Inspect the selected file hashes under `views.<name>.details.inputs_sha256`. Setting `use_spef` to false or passing `--no-spef` skips all parasitic inputs, including overrides.

## Connectivity and RC

- Each tile copy gets its own leaf instances and internal electrical nodes. Parent and tile port names disappear at their shared contact. A parent `*I` on a tile pin and its tile `*P` join at a single node. External top ports remain in the merged SPEF.
- With no parent RC on a wire, connected tile ports share an ideal junction. No distance or routing delay is inferred. A tile supplied without RC attaches direct leaf pins at its parent contacts with zero added resistance. Its internal wires have no extraction. With no SPEFs, `build` returns `None` as the second item.
- The reader accepts distributed `*D_NET` SPEFs with named ports and instance pins, optional name maps, scalar values, and wire capacitance excluding cell pin capacitance. It converts capacitance to pF and resistance to ohms. For OpenRCX coupling listed in each net, each local contribution is grounded once at its own node. This excludes switching-dependent coupling analysis.
- Check every corner independently. Incorrect port widths, invalid connections, duplicate nets, disconnected networks, negative parasitics and inconsistent total capacitance cause a failure. Inspect `unannotated_drivers` in the manifest for completely omitted nets. Its subset `intentional_ideal_drivers` identifies drivers confined to deliberately unextracted levels in a mixed run. Missing clock drivers on supplied views still fail the [clock check](pulse.md).

## Supported inputs

Use a single level of named-port tile instances, with flattened gate-level tile views. Both ANSI and separate port declarations work. Connections may use static packed vectors, bit or part selects, concatenations, escaped internal names and binary tie values. Wire-to-wire assignments express passive aliases. A flat instance name begins with its tile instance name and two underscores. Characters unsuitable for ordinary internal identifiers are replaced, and name collisions get numeric suffixes.

Elaborate parameters, generate blocks, logic expressions and nested hierarchy before assembly. Keep external port identifiers simple. Use individually named leaf pins on extracted connections. The flow expects matching names in each gate netlist and SPEF. It does not infer a mapping from renamed cells, geometry or a different layout. A short between two distinct external ports needs a different interface representation.

## Checks

From this package directory run `uv run pytest -q tests/integration/test_tiles.py`. Run `uv run pytest -q tests/integration/test_routed.py tests/integration/test_direct_cli.py` with OpenSTA on PATH or set `STA`. These checks use the bundled cell libraries and routed views, including coupling values and unused dummy loads.
