# Assemble a tiled fabric

Use this flow when a routed parent instantiates gate-level tiles by type. Supply a structural Verilog file for the parent and one gate netlist for each tile type. The assembler reads the instance list from the parent and maps ports by name. Row counts, bus widths, instance names and the set of cell types come from the files. There is no required coordinate convention.

## Where this fits in FABulous

The local [FABulous timing characterization guide](../../../project14/FABulous-OWAS/docs/source/user_guide/building_doc/timing_characterization.md) and [timing interface](../../../project14/FABulous-OWAS/fabulous/fabric_cad/timing_model/FABulous_timing_model_interface.py) at revision `556adb3` describe physical and structural inputs and per-tile timing for nextpnr. That output describes programmable interconnect points in `pips.txt`. Here we reuse the per-type file convention and measure the boundary paths against actual launch and capture domains. A pip delay alone contains neither the downstream register check nor the complete internal clock insertion. A physically configured fabric or an explicit route provider is needed for programmable paths.

## Three-row example

[The array example](../examples/array/array_project.json) contains three instances of the same registered row. Each row has an input buffer, a clock buffer, one FF and an output buffer. All three rows share `clk`. The external buses are `d[2:0]` and `q[2:0]`. The example uses synthetic distributed RC to make the arithmetic easy to check. Each local wire has 3 fF, as does each parent wire. The assembled clock input has 12 fF of wiring, and each data input and output has 6 fF. Receiver capacitances come from the selected Liberty.

The project file gives paths relative to its own directory. Point the executable and library entries at local equivalents if using the example outside this checkout. From the package directory you can produce the flattened inputs directly.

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

## Locate FABulous views

If the layout follows the FABulous final-views convention, Python can discover the used tile types from the structural parent.

```python
design = Assembly.discover(
    "fabric",
    Path("Fabric/macro/final_views/nl/fabric.nl.v"),
    Path("Tile"),
    rc="nom",
    spef=Path("Fabric/macro/final_views/spef/nom/fabric.nom.spef"),
)
```

For each matching type `T` this reads `Tile/T/macro/final_views/nl/T.nl.v` and `spef/nom/T.nom.spef` under the same final-views directory. Compressed SPEF files with the `.spef.gz` suffix work too. Set `rc=None` to omit the tile extraction. Other flows can give the files explicitly through `fabric.tiles`, with optional `corners.<corner>.tile_spefs` overrides. Unlisted cell types stay as leaf instances and need matching Liberty cells at link time.

## Connectivity and RC

- Each tile copy gets its own leaf instances and internal electrical nodes. Parent and tile port names disappear at their shared contact. A parent `*I` on a tile pin and its tile `*P` join at a single node. External top ports remain in the merged SPEF.
- With no parent RC on a wire, connected tile ports share an ideal junction. No distance or routing delay is inferred. A tile supplied without RC attaches direct leaf pins at its parent contacts with zero added resistance. Its internal wires have no extraction. With no SPEFs, `build` returns `None` as the second item.
- The reader accepts distributed `*D_NET` SPEFs with named ports and instance pins, optional name maps, scalar values, and wire capacitance excluding cell pin capacitance. It converts capacitance to pF and resistance to ohms. For OpenRCX coupling listed in each net, each local contribution is grounded once at its own node. This excludes switching-dependent coupling analysis.
- Check every corner independently. Incorrect port widths, invalid connections, duplicate nets, disconnected networks, negative parasitics and inconsistent total capacitance cause a failure. A completely omitted electrical net can appear only in the OpenSTA annotation report.

## Supported inputs

Use a single level of named-port tile instances, with flattened gate-level tile views. Both ANSI and separate port declarations work. Connections may use static packed vectors, bit or part selects, concatenations, escaped internal names and binary tie values. Wire-to-wire assignments express passive aliases. A flat instance name begins with its tile instance name and two underscores. Characters unsuitable for ordinary internal identifiers are replaced, and name collisions get numeric suffixes.

Elaborate parameters, generate blocks, logic expressions and nested hierarchy before assembly. Keep external port identifiers simple. Use individually named leaf pins on extracted connections. The flow expects matching names in each gate netlist and SPEF. It does not infer a mapping from renamed cells, geometry or a different layout. A short between two distinct external ports needs a different interface representation.

## Checks

From this package directory run `uv run pytest -q tests/integration/test_tiles.py`. The OpenSTA checks use the workspace executable and CMOS5L standard cells when present. An additional optional test joins two copies of a routed FABulous tile, including the original coupling values and unused dummy loads.
