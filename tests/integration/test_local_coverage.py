"""Replay a physical two-clock interface before and after placement restrictions."""

import csv
import gzip
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from examples.owas.validation.check_endpoint_policy import main as study
from fabric_timing import Characterizer, Coverage, Fabric, Project
from fabric_timing.cli import main
from tests.support.model_report import record
from tests.support.workspace import Workspace


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
def test_local_views_and_evidence(tmp_path: Path) -> None:
    """Remove remote data relationships but retain clock insertion and physical loads."""
    source = Workspace.examples / "local/local_project.json"
    local = tmp_path / "limited"
    assert main([str(source), "-o", str(local), "--sta", str(Workspace.sta)]) == 0
    p = Project.load(source, sta=Workspace.sta)
    assert p.sampling and p.sampling.coverage.tile_coordinates["far"] == (1, 4)
    unrestricted = replace(p, sampling=replace(p.sampling, coverage=Coverage()))
    full = Characterizer(unrestricted).generate(tmp_path / "full")
    old, new = record(full, "typ"), record(local, "typ")
    for clk in ("north", "south"):
        assert old["pins"][clk]["tree"]
        assert old["pins"][clk] == new["pins"][clk]
    for pin in ("d", "q"):
        assert set(old["pins"][pin]["arcs"]) == {"north", "south"}
        assert set(new["pins"][pin]["arcs"]) == {"north"}
        assert old["pins"][pin]["capacitance"] == new["pins"][pin]["capacitance"]

    reports = local / "reports/typ"
    with gzip.open(reports / "coverage.json.gz") as f:
        evidence = json.load(f)
    with gzip.open(reports / "selection.json.gz") as f:
        physical = json.load(f)
    with gzip.open(reports / "route_paths.json.gz") as f:
        paths = json.load(f)
    with gzip.open(reports / "minimum_paths.csv.gz", "rt") as f:
        minima = list(csv.DictReader(f))
    assert evidence["summary"] == new["details"]["endpoint_coverage"]
    assert evidence["summary"]["excluded_pin_clock_pairs"] == 2
    assert evidence["summary"]["mode"] == "local"
    assert evidence["register_tiles"]["far__ff"] == "far"
    assert evidence["resolved_tile_coordinates"]["far"] == [1, 4]
    names = sorted(physical["register_clocks"])
    for pin in ("d", "q"):
        item = evidence["pins"][pin]
        assert item["excluded_clocks"] == ["south"]
        assert len(physical["candidates"][pin]) == 3
        allowed = {names[i] for i in item["allowed_indices"]}
        assert allowed == {"left__ff", "right__ff"}
        assert {r["ff"] for r in paths if r["pin"] == pin} == allowed
        limiting = {m["register"] for m in minima if m["pin"] == pin}
        assert limiting and limiting <= allowed
    assert {m["clock"] for m in minima} == {"north"}
    assert "Verified 4 minimum" in (full / "reports/readback.txt").read_text()
    assert "Verified 2 minimum" in (local / "reports/readback.txt").read_text()
    for suffix in ("lib", "sdc"):
        filename = f"typ/region_interface.{suffix}"
        assert "Local placement required" in (local / filename).read_text().splitlines()[0]
        assert "Local placement required" not in (full / filename).read_text()


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
def test_local_same_clock_and_missing_anchor(tmp_path: Path) -> None:
    """Separate pin-specific windows on one clock and reject unresolved contacts."""
    base = Project.load(Workspace.examples / "local/local_project.json", sta=Workspace.sta)
    assert base.sampling
    window = replace(base.sampling.coverage, max_column_distance=0)
    project = replace(base, sampling=replace(base.sampling, coverage=window))
    folder = Characterizer(project).generate(tmp_path / "split")
    with gzip.open(folder / "reports/typ/minimum_paths.csv.gz", "rt") as f:
        minima = list(csv.DictReader(f))
    assert {(m["pin"], m["register"]) for m in minima} == {("q", "right__ff"), ("d", "left__ff")}
    with gzip.open(folder / "reports/typ/route_paths.json.gz") as f:
        routes = json.load(f)
    assert {(r["pin"], r["ff"]) for r in routes} == {("q", "right__ff"), ("d", "left__ff")}
    ambiguous = replace(window, pin_coordinates={})
    broken = replace(base, sampling=replace(base.sampling, coverage=ambiguous))
    with pytest.raises(ValueError, match="tile contacts"):
        Characterizer(broken).generate(tmp_path / "invalid")
    assert not (tmp_path / "invalid").exists()


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
def test_eighteen_row_clock_inputs(tmp_path: Path) -> None:
    """Retain every clock tree while opposite ends cover disjoint data domains."""
    base = Project.load(Workspace.examples / "local/local_project.json", sta=Workspace.sta)
    assert base.sampling
    names = tuple(f"row_clock_{i}" for i in range(18))
    selects = tuple(f"s{i}" for i in range(1, 18))
    ports = [f"input {n}" for n in (*names, *selects)]
    netlist = tmp_path / "rows.v"
    lines = ["module chain(input d, output q, " + ", ".join(ports) + ");"]
    previous = "r0"
    for i, clock in enumerate(names):
        lines.extend([f"wire r{i};", f"row c0r{i} (.D(d),.Q(r{i}),.C({clock}));"])
        if not i:
            continue
        pin = "q" if i == 17 else f"branch{i}"
        if i < 17:
            lines.append(f"wire {pin};")
        lines.append(f"sg13cmos5l_mux2_1 m{i} (.A0({previous}),.A1(r{i}),.S(s{i}),.X({pin}));")
        previous = pin
    netlist.write_text("\n".join([*lines, "endmodule", ""]))
    fabric = Fabric("chain", names, netlist, tiles=base.fabric.tiles, static=selects)
    region = Coverage(
        mode="local",
        max_row_distance=1,
        coordinate_pattern=r"c(?P<x>\d+)r(?P<y>\d+)",
        pin_coordinates={"d": (0, 0), "q": (0, 17)},
    )
    scoped = replace(base.sampling, coverage=region, paths_per_pin=1)
    project = replace(base, fabric=fabric, sampling=scoped)
    release = Characterizer(project).generate(tmp_path / "eighteen")
    view = record(release, "typ")
    assert set(view["pins"]["d"]["arcs"]) == set(names[:2])
    assert set(view["pins"]["q"]["arcs"]) == set(names[-2:])
    assert all(view["pins"][name]["tree"] for name in names)
    assert view["details"]["sampled_paths"] == 4
    with gzip.open(release / "reports/typ/coverage.json.gz") as stream:
        counts = json.load(stream)["summary"]
    assert counts["reachable_pin_clock_pairs"] == 36
    assert counts["retained_pin_clock_pairs"] == 4
    assert "Verified 4 minimum" in (release / "reports/readback.txt").read_text()


@pytest.mark.full
def test_recovered_topology(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Compare archived endpoint choices and lost witnesses without running STA."""
    details = tmp_path / "study.json"
    routes = tmp_path / "samples"
    monkeypatch.setattr(
        sys, "argv", ["study", "--report", str(details), "--routes-dir", str(routes)]
    )
    monkeypatch.delenv("STA", raising=False)
    study()
    summary = json.loads(details.read_text())["summary"]
    single = summary["UserCLK"]
    assert single["default"]["matching_endpoints"] == 398
    assert single["filtered"]["matching_endpoints"] == 648
    assert single["filtered"]["matching_chains"] == 636
    split = summary["split_18_rows"]
    assert split["unrestricted_pairs"] == 18 * 324
    assert split["minimum_only_pairs"] == 77
    assert split["excluded_minimum_pairs"] == 44
    assert split["distance_only"]["excluded_minimum_pairs"] == 0
    assert split["distance_only_excluded_nearby_routes"] == 24
    for label in ("default", "filtered"):
        with gzip.open(routes / f"{label}.json.gz") as stream:
            catalog = json.load(stream)
        assert len({(row["pin"], row["ff"]) for row in catalog}) == 648
