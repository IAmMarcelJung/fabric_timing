"""Run characterization from JSON and an optional trusted Python adapter.

Configuration paths are relative to the project file. The adapter is a
separate CLI argument so loading a configuration never imports Python code.
"""

import argparse
import importlib
import sys
from collections.abc import Sequence
from pathlib import Path

from fabric_timing.characterizer import Characterizer
from fabric_timing.configuration.case_analysis import CaseAnalysis
from fabric_timing.configuration.settings import Project
from fabric_timing.measurement.context import Provider


def _provider(folder: Path) -> Provider:
    """Load a trusted adapter using its absolute Python package name.

    Parameters
    ----------
    folder : Path
        Directory exporting a zero-argument Provider factory.

    Returns
    -------
    Provider
        Measurement provider created by the selected package.

    Raises
    ------
    ImportError
        If another package with the same name shadows the requested path.
    TypeError
        If the package does not provide the measurement interface.
    """
    init = (folder / "__init__.py").resolve(strict=True)
    # Walk regular packages so sibling imports work from any working directory.
    root = init.parent.parent
    while (root / "__init__.py").is_file() and root != root.parent:
        root = root.parent
    package = ".".join(init.parent.relative_to(root).parts)
    sys.path.insert(0, str(root))
    try:
        module = importlib.import_module(package)
        if not module.__file__ or Path(module.__file__).resolve() != init:
            raise ImportError(f"Package {package!r} shadows the adapter at {init}")
        factory = getattr(module, "Provider", None)
        if not callable(factory):
            raise TypeError(f"Expected a Provider factory in {init}")
        provider = factory()
        if not isinstance(provider, Provider):
            raise TypeError(f"Expected a provider with a measure method in {init}")
        return provider
    finally:
        sys.path.remove(str(root))


def main(argv: Sequence[str] | None = None) -> int:
    """Generate timing files and print the published release directory.

    Parameters
    ----------
    argv : sequence of str or None, optional
        CLI arguments without the executable name. Defaults to sys.argv[1:].

    Returns
    -------
    int
        Zero on success. Argument and generation errors exit through argparse.
    """
    parser = argparse.ArgumentParser(
        description="Generate measured Liberty and minimum-delay SDC views."
    )
    parser.add_argument(
        "project", type=Path, help="JSON configuration, paths relative to this file"
    )
    parser.add_argument("-o", "--output", type=Path, required=True, help="New or empty destination")
    parser.add_argument(
        "-c", "--corner", action="append", dest="corners", help="Select a view, repeat for more"
    )
    parser.add_argument("-j", "--jobs", type=int, default=4, help="Parallel sweep workers")
    parser.add_argument(
        "--mode", action="append", help="Select one named static configuration from the project"
    )
    parser.add_argument(
        "--case",
        action="append",
        default=[],
        metavar="PIN=VALUE",
        help="Hold a declared static input at 0 or 1, repeat for more inputs",
    )
    parser.add_argument("--sta", type=Path, help="Override the OpenSTA executable")
    parser.add_argument(
        "--adapter", type=Path, help="Run a trusted Python provider package in this directory"
    )
    args = parser.parse_args(argv)
    if args.mode and len(args.mode) > 1:
        parser.error("Choose one --mode per release")
    try:
        project = Project.load(
            args.project,
            sta=args.sta,
            mode=args.mode[0] if args.mode else None,
            cases=CaseAnalysis.parse(args.case),
        )
        provider = _provider(args.adapter) if args.adapter else None
        api = Characterizer(project, provider, jobs=args.jobs)
        result = api.generate(args.output, corners=tuple(args.corners) if args.corners else None)
    except (ImportError, ValueError, KeyError, TypeError, RuntimeError, OSError) as exc:
        parser.error(str(exc))
    print(result)
    return 0
