"""Migration import-isolation test.

Historical Alembic migrations must remain executable at any future point, so they
must NOT import mutable application code (runtime enums, ORM models, settings,
signer modules, network clients). This test enforces that on **every** revision
under ``apps/api/alembic/versions`` via two independent checks:

* static AST scan — flags any ``import``/``from`` whose root package is
  application/runtime code;
* actual module import — imports each revision in a constrained environment
  (only Alembic / SQLAlchemy / SQLModel / stdlib available) and fails if the
  module cannot import (which is what an ``app.*`` import would cause).

The only sanctioned first-party module a migration may import is the frozen,
migration-safe helper ``migration_support`` (``apps/api/alembic/migration_support.py``).
Runs light (no application package needed): pip install alembic sqlalchemy sqlmodel pytest.
"""
from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_VERSIONS = _REPO / "apps" / "api" / "alembic" / "versions"
_SUPPORT = _REPO / "apps" / "api" / "alembic" / "migration_support.py"

# Root module names a migration may NOT import (application / runtime code).
_FORBIDDEN_ROOTS = {"app"}
# Sanctioned migration-safe helper module name.
_ALLOWED_FIRST_PARTY = {"migration_support"}

_revision_files = sorted(p for p in _VERSIONS.glob("*.py") if p.name != "__init__.py")


def _root(module: str) -> str:
    return (module or "").split(".", 1)[0]


def _forbidden_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    bad: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                r = _root(alias.name)
                if r in _FORBIDDEN_ROOTS and alias.name not in _ALLOWED_FIRST_PARTY:
                    bad.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative import inside a migration is not allowed
                bad.append("." * node.level + (node.module or ""))
                continue
            r = _root(node.module or "")
            if r in _FORBIDDEN_ROOTS and (node.module or "") not in _ALLOWED_FIRST_PARTY:
                bad.append(node.module or "")
    return bad


def test_versions_directory_is_non_empty():
    assert _revision_files, f"no revision files found under {_VERSIONS}"


@pytest.mark.parametrize("path", _revision_files, ids=lambda p: p.name)
def test_migration_has_no_application_imports(path: Path):
    bad = _forbidden_imports(path)
    assert not bad, f"{path.name} imports forbidden application/runtime module(s): {bad}"


@pytest.mark.parametrize("path", _revision_files, ids=lambda p: p.name)
def test_migration_imports_cleanly_without_app(path: Path):
    # Make the frozen migration-safe helper importable by its bare name, mirroring
    # how a migration would use it; do NOT put the application package on the path.
    support_dir = str(_SUPPORT.parent)
    added = support_dir not in sys.path
    if added:
        sys.path.insert(0, support_dir)
    try:
        spec = importlib.util.spec_from_file_location(f"_revtest_{path.stem}", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except ModuleNotFoundError as exc:  # an app.* import would land here
            pytest.fail(f"{path.name} failed to import without the application package: {exc}")
        # sanity: a real revision exposes upgrade/downgrade + a revision id
        assert hasattr(module, "upgrade") and hasattr(module, "downgrade")
        assert getattr(module, "revision", None)
    finally:
        if added and support_dir in sys.path:
            sys.path.remove(support_dir)
