# Working on fabric-timing

The package root is `src/fabric_timing`. Import `Project`, `Characterizer`, `Model` and other public types directly from `fabric_timing`. The [package exports](../src/fabric_timing/__init__.py) define the stable API for scripts. Inside the project, import from the full module path.

## Follow one timing measurement

To trace a result, start with `examples/selectable/selectable_project.json` and choose `buffered_clock`. The same sequence runs for other structural projects.

| Stage | Code | What to check |
|---|---|---|
| Parse | [CLI](../src/fabric_timing/cli.py), [settings](../src/fabric_timing/configuration/settings.py), [case selection](../src/fabric_timing/configuration/case_analysis.py) | Paths resolve from the project file. The mode and shared constraints combine into a single static pin map. |
| Prepare | [Characterizer](../src/fabric_timing/characterizer.py), [Context](../src/fabric_timing/measurement/context.py) | Each corner has its own scratch space and retained reports. Only the provider knows how to measure its design. |
| Link children | [Parent measurement](../src/fabric_timing/hierarchical/parent_provider.py), [instance constraints](../src/fabric_timing/hierarchical/child_views.py), [child clocks](../src/fabric_timing/measurement/child_clocks.py) | Link each library once, source the companion per instance, check the timing graph and add internal insertion at the receiving clock pin. |
| Resolve interconnect | [Fabric](../src/fabric_timing/configuration/fabric_spec.py), [physical inputs](../src/fabric_timing/measurement/physical_inputs.py) | Resolve explicit or discovered tile views, apply corner overrides and record omitted RC separately from file hashes. |
| Assemble | [Tile assembly](../src/fabric_timing/tiles/tile_assembly.py), [connectivity](../src/fabric_timing/tiles/tile_connectivity.py), [RC stitching](../src/fabric_timing/tiles/rc_stitching.py) | Flat netlists skip assembly. In tiled inputs an ideal net alias can still have multiple physical RC contacts. |
| Select routes | [Policies](../src/fabric_timing/configuration/selection_policy.py), [tile identities](../src/fabric_timing/tiles/tile_metadata.py), [placement scope](../src/fabric_timing/programmable/placement_scope.py), [selector](../src/fabric_timing/programmable/route_selection.py) | Derive the permitted physical register set first. Sampling preferences may change the late witnesses while every permitted clock must remain represented. |
| Measure | [Structural provider](../src/fabric_timing/measurement/structural.py), [OpenSTA](../src/fabric_timing/measurement/opensta.py), [boundary probe](../src/fabric_timing/measurement/boundary_probe.py), [grid sweep](../src/fabric_timing/measurement/grid_sweep.py) | Each fresh process queries all output endpoints together per clock, edge and mode. The bounded worker queue fills the final tables in grid order and retains one running minimum per output arc and edge. |
| Trace clocks | [Pulse measurements](../src/fabric_timing/measurement/clock_pulse.py), [clock polarity](../src/fabric_timing/measurement/clock_checks.py), [clock tree](../src/fabric_timing/measurement/clock_tree.py), [post-CTS report](../src/fabric_timing/export/clock_report.py) | The clock route determines both local edge arrivals. Each input clock has its own sink set. |
| Validate | [Interface model](../src/fabric_timing/domain/interface.py) | All required polarities and axes must exist. Derive each output's safe load from the first slew crossing. |
| Publish | [Liberty](../src/fabric_timing/export/liberty.py), [SDC](../src/fabric_timing/export/sdc.py), [readback](../src/fabric_timing/export/readback.py), [reports](../src/fabric_timing/export/artifacts.py) | Compare linked minimum assignments against measurements and reject maximum overrides. Publish only after every requested corner passes. |

For [hierarchical characterization](hierarchical.md), trace the [two-clock example](../examples/hierarchical/build_parent.py) through [boundary readback](../src/fabric_timing/hierarchical/boundary_readback.py). It invokes the structural provider directly on a single-cell wrapper so the verification has no recursive export step. [Combinational paths](../src/fabric_timing/measurement/feedthroughs.py) require a separate data-slew by load sweep.

For [programmable paths](programmable.md), the [mapped provider](../src/fabric_timing/programmable/mapped_routes.py) runs [endpoint discovery](../src/fabric_timing/programmable/endpoint_graph.py) and builds a [route circuit](../src/fabric_timing/programmable/route_circuit.py). The [fixture writer](../src/fabric_timing/programmable/fixture_writer.py) preserves the clock network and isolates the sampled data paths. [Route measurement](../src/fabric_timing/programmable/route_measurement.py) combines OpenSTA sweeps with an independent [minimum search](../src/fabric_timing/programmable/minimum_search.py).

The [OWAS example](owas.md) uses the same measurement API. Only the [physical reconstruction](../examples/owas/source/), the original route set, the design settings and the [integration checks](../examples/owas/validation/) depend on that layout.

## Source rules

[pyproject.toml](../pyproject.toml) configures the checks. The lockfile pins the tools used for development.

- Write a module summary explaining what the file owns. Document classes, functions and private helpers. Use NumPy sections such as `Parameters`, `Returns`, `Yields` and `Raises` where appropriate. Explain axis order and units when reporting timing quantities.
- Type every parameter and return value. Use `TypeAlias` for repeated types. The wheel's `py.typed` marker exposes annotations to downstream type checkers.
- Keep shared settings and related constants on the object that owns them. Prefer a named private method with explicit inputs over a nested function. Use comments for design choices, such as why passive feedthroughs retain separate RC contacts.
- Keep Python files at or below 400 lines. Give each module a unique filename across the package, tests and examples. Python package markers use `__init__.py`.

Ruff checks formatting, imports, annotations and docstrings. Strict mypy checks the core, examples and tests. The [source policy test](../tests/unit/test_source_style.py) reads `[tool.fabric-timing.style]` for private documentation, section names, module layout, line limits and function scopes. Run all three checks when changing the package.

~~~bash
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q tests/unit
uv run pytest -q tests/integration
uv build --wheel
~~~

The checkout includes [all example data](../examples/input_sources.md). Unit tests check the input manifest and load project files from another working directory. Integration tests use OpenSTA 3.1 through `STA` or `PATH`. The configuration protocol test uses Verilator. Run `uv run pytest -rs` to see which optional checks were skipped and why. Shared test paths live in [Workspace](../tests/support/workspace.py).

## If the checkout moves

Virtual environment scripts can contain absolute paths. Open a new shell in the directory containing `pyproject.toml`, then refresh both the activation scripts and installed entry points.

~~~bash
uv venv --allow-existing --prompt fabric-timing .venv
uv sync --locked --reinstall
uv run python -c "import sys, fabric_timing; print(sys.prefix, fabric_timing.__file__)"
uv run fabric-timing --help
~~~

The prefix should point to this checkout's `.venv` and the module to `src/fabric_timing/__init__.py`. The example JSON files already resolve their inputs inside the checkout. If your external executable moves, update `STA` or `PATH`.
