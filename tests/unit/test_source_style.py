"""Enforce project conventions outside Ruff's public docstring checks.

Read the policy from pyproject.toml so the documented rules and the test
stay in sync. Only package markers may share a module name.
"""

import ast
import tomllib
from pathlib import Path
from typing import TypeAlias

from tests.support.workspace import Workspace

Function: TypeAlias = ast.FunctionDef | ast.AsyncFunctionDef


class SourceStyle:
    """Apply the repository's style settings to private and public code."""

    def __init__(self) -> None:
        """Read the same project file used by Ruff, mypy and uv."""
        project = tomllib.loads((Workspace.timing / "pyproject.toml").read_text())
        self.rules = project["tool"]["fabric-timing"]["style"]

    def check_file(self, path: Path) -> None:
        """Check structure and docstrings directly in the Python syntax tree.

        Parameters
        ----------
        path : Path
            Python file under a configured source root.
        """
        source = path.read_text()
        assert len(source.splitlines()) <= self.rules["max-file-lines"], path
        tree = ast.parse(source, filename=str(path))
        if not self.rules["allow-module-constants"]:
            for statement in tree.body:
                if isinstance(statement, ast.Assign):
                    # Package exports are Python's import metadata.
                    assert all(ast.unparse(target) == "__all__" for target in statement.targets), (
                        path,
                        statement.lineno,
                    )
                if isinstance(statement, ast.AnnAssign):
                    assert ast.unparse(statement.annotation) == "TypeAlias", (
                        path,
                        statement.lineno,
                    )
        for node in ast.walk(tree):
            if isinstance(node, ast.Lambda) and not self.rules["allow-nested-functions"]:
                raise AssertionError(f"{path}:{node.lineno} use a named method")
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = getattr(node, "name", str(path))
                if self.rules["require-private-docstrings"] or not name.startswith("_"):
                    assert ast.get_docstring(node), f"{path} missing documentation for {name}"
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.check_function(path, node)

    def check_function(self, path: Path, node: Function) -> None:
        """Check helper scope and NumPy section names.

        Parameters
        ----------
        path : Path
            Source of the function.
        node : Function
            Function or method definition, including private helpers.
        """
        location = f"{path}:{node.lineno} {node.name}"
        if not self.rules["allow-nested-functions"]:
            for child in ast.walk(node):
                if child is not node and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    raise AssertionError(f"{location} contains a nested function")
        lines = (ast.get_docstring(node) or "").splitlines()
        args = node.args
        params = (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg)
        has_args = any(arg and arg.arg not in {"self", "cls"} for arg in params)
        if has_args and not node.name.startswith(tuple(self.rules["parameter-exempt-prefixes"])):
            assert self.rules["parameter-section"] in lines, location
        if node.returns and ast.unparse(node.returns) not in {"None", "Never"}:
            assert set(lines).intersection(self.rules["result-sections"]), location


def test_source_style() -> None:
    """Keep package, tests and examples aligned with the shared source policy."""
    style = SourceStyle()
    seen: dict[str, Path] = {}
    for folder in style.rules["roots"]:
        for path in (Workspace.timing / folder).rglob("*.py"):
            if path.name != "__init__.py" and style.rules["unique-module-names"]:
                assert path.name not in seen, (path, seen.get(path.name))
                seen[path.name] = path
            style.check_file(path)
