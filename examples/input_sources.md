# Inputs shipped with the examples

Run `(cd examples && sha256sum -c inputs.sha256)` from the repository root to verify the saved design inputs and libraries. The [manifest](inputs.sha256) excludes editable project settings. The wheel contains the generic package only.

| Location | Source and purpose |
|---|---|
| [array](array/), [rows](rows/), [selectable](selectable/) | Small structural examples. The array includes synthetic parent and row parasitics. |
| [hierarchical](hierarchical/) | A small mapped parent with two clock buffers, one output buffer and an observer register. The script builds its hard child from the bundled rows netlist and three PVT libraries. |
| [local](local/) | Small two-clock placement example reusing the [array register tile](array/row.v) and typical library. Both interconnect levels are ideal. |
| [programmable](programmable/) | Two clock trees, two registers and a bypass in one mapped netlist. The example uses the common typical library. |
| [libraries](libraries/) | Three CMOS5L standard-cell Liberty views from `ihp-sg13cmos5l/libs.ref/sg13cmos5l_stdcell/lib`, IHP Open PDK checkout `91e2a084bbc18960451532194727aef4ce533cdc`. See the [IHP license](libraries/IHP-LICENSE). |
| [routed](routed/) | Original routed Verilog and nominal SPEF for `SOC_DEBUG_IO` and `N_term_IO_W`, from FABulous-OWAS checkout `556adb3ac92442d4243bc29f7d4d4fc71096e013`. The integration tests use these separately from b907341. See the [FABulous license](routed/FABulous-LICENSE). |
| [owas/inputs](owas/inputs/) | The [OWAS example](../docs/owas.md) uses the single-clock layout, its recovered tile connectivity, physical routes and nominal SPEFs. Register endpoints are discovered from the graph. The [clock note](owas/inputs/top_rc.md) identifies the geometry used for this specific extraction. |
| [owas/inputs/libraries](owas/inputs/libraries/) | Three matching `kip_smallcells` Liberty views from `Tile/include/cmos5l/konrads_cells/lib` in the pinned OWAS fabric. |
| [owas/configuration](owas/configuration/rtl_sources.md) | Separate RTL inputs for the optional configuration protocol simulation. |

The OWAS subsystem revision is `67c129d416354013ec9044c104809a8f19db6805` and its fabric revision is `b9073412b5c5bb8b23ca9901cac02bfd2e6250c1`. The optional configuration test uses its own small RTL archive with original source paths and bytes. The local OWAS snapshots did not include a separate license for all these inputs. Check the original terms and redistribution permissions before publishing the example data. The package license does not grant additional rights to third-party files.

## Stored files and original inputs

The input manifest covers the exact files in this checkout, including gzip
containers. The OWAS adapter reads compressed files directly. The routed
top and the recovered tile graphs supply the instance connections, so
timing generation needs no tile RTL archive.

The timing report's `details.inputs_sha256` preserves the original Verilog,
LEF, JSON and SPEF names and hashes after decompression. The route catalogue
was already distributed as `route_paths.json.gz`, so its entry identifies
the original compressed file. The [nominal tile checksums](owas/inputs/tile_spefs/SHA256SUMS)
and [top-level extraction record](owas/inputs/top_rc_summary.json) identify
the original SPEF bytes, including line endings. Run
`uv run pytest -q tests/unit/test_example_inputs.py` to verify both the
packaged inputs and the original extractions.
