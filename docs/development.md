# Working on fabric-timing

The package root is `src/fabric_timing`. Import `Project`, `Characterizer`, `Model` and other public types directly from `fabric_timing`. The [package exports](../src/fabric_timing/__init__.py) define the stable API for scripts. Inside the project, import from the full module path.

## Follow one timing measurement

To trace a result, start with `examples/selectable/selectable_project.json` and choose `buffered_clock`. The same sequence runs for other structural projects.

| Stage | Code | What to check |
|---|---|---|
| Parse | [CLI](../src/fabric_timing/cli.py), [settings](../src/fabric_timing/configuration/settings.py), [case selection](../src/fabric_timing/configuration/case_analysis.py) | Paths resolve from the project file. The mode and shared constraints combine into a single static pin map. |
| Prepare | [Characterizer](../src/fabric_timing/characterizer.py), [Context](../src/fabric_timing/measurement/context.py) | Each corner has its own scratch space and retained reports. Only the provider knows how to measure its design. |
| Assemble | [Tile assembly](../src/fabric_timing/tiles/tile_assembly.py), [connectivity](../src/fabric_timing/tiles/tile_connectivity.py), [RC stitching](../src/fabric_timing/tiles/rc_stitching.py) | Flat netlists skip assembly. In tiled inputs an ideal net alias can still have multiple physical RC contacts. |
| Measure | [Structural provider](../src/fabric_timing/measurement/structural.py), [OpenSTA](../src/fabric_timing/measurement/opensta.py), [boundary probe](../src/fabric_timing/measurement/boundary_probe.py) | Check declared ports, case levels, path polarity and related clock. Each sweep point uses a fresh process. |
| Trace clocks | [Pulse measurements](../src/fabric_timing/measurement/clock_pulse.py), [clock tree](../src/fabric_timing/measurement/clock_tree.py) | The clock route determines both local edge arrivals. Each input clock has its own sink set. |
| Validate | [Interface model](../src/fabric_timing/domain/interface.py) | All required polarities and axes must exist. Derive each output's safe load from the first slew crossing. |
| Publish | [Liberty](../src/fabric_timing/export/liberty.py), [SDC](../src/fabric_timing/export/sdc.py), [readback](../src/fabric_timing/export/readback.py), [reports](../src/fabric_timing/export/artifacts.py) | Compare linked minimum assignments against measurements and reject maximum overrides. Publish only after every requested corner passes. |

The OWAS application plugs in at the provider step. Its [source reconstruction](../examples/owas/source/), [measurements](../examples/owas/measurement/) and [integration checks](../examples/owas/validation/) stay outside the wheel. Use [the physical input guide](owas.md) before attempting a full OWAS run.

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

Unit tests use isolated inputs. Integration tests use the real tools and files available in the workspace. Run `uv run pytest -rs` to see which optional checks were skipped and why. Shared test paths live in [Workspace](../tests/support/workspace.py).

## If the checkout moves

Virtual environment scripts can contain absolute paths. Open a new shell in the directory containing `pyproject.toml`, then refresh both the activation scripts and installed entry points.

~~~bash
uv venv --allow-existing --prompt fabric-timing .venv
uv sync --locked --reinstall
uv run python -c "import sys, fabric_timing; print(sys.prefix, fabric_timing.__file__)"
uv run fabric-timing --help
~~~

The prefix should point to this checkout's `.venv` and the module to `src/fabric_timing/__init__.py`. If the checkout moves outside the STA workspace, update the example JSON paths for the actual PDK, executable and extraction inputs.
