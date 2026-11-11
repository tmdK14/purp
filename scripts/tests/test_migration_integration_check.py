"""Standalone unit tests for scripts/migration_integration_check.py (no database,
no app import). Runs in the light Stack-0 CI job with only `pytest` installed.

Covers input validation and graph analysis: missing main/plan6a/app paths,
duplicate revision identifiers, and unexpected graph heads. The database-backed
Path A/B are exercised by the CI PostgreSQL 16 job and the SQLite self-test.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_H_PATH = Path(__file__).resolve().parents[1] / "migration_integration_check.py"
_spec = importlib.util.spec_from_file_location("migration_integration_check", _H_PATH)
mic = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
sys.modules[_spec.name] = mic
_spec.loader.exec_module(mic)  # type: ignore[union-attr]


def _write(d: Path, name: str, rev: str, down):
    down_repr = "None" if down is None else (repr(down) if isinstance(down, str) else str(tuple(down)))
    (d / name).write_text(f'revision = "{rev}"\ndown_revision = {down_repr}\n', encoding="utf-8")


def test_validate_dir_missing_raises(tmp_path):
    with pytest.raises(mic.HarnessError):
        mic.validate_dir(tmp_path / "nope", "x")


def test_validate_file_missing_raises(tmp_path):
    with pytest.raises(mic.HarnessError):
        mic.validate_file(tmp_path / "nope.ini", "ini")


def test_git_head_on_non_repo_returns_none(tmp_path):
    assert mic.git_head(tmp_path) is None


def test_collect_versions_dedups_shared_revision(tmp_path):
    a = tmp_path / "a"; b = tmp_path / "b"; a.mkdir(); b.mkdir()
    _write(a, "shared.py", "shared01", None)
    _write(b, "shared_copy.py", "shared01", None)
    _write(b, "extra.py", "extra01", "shared01")
    merged = mic.collect_versions([a, b])
    assert set(merged) == {"shared01", "extra01"}
    assert merged["shared01"][0].name == "shared.py"


def test_graph_heads_linear_single_head(tmp_path):
    _write(tmp_path, "r1.py", "r1", None); _write(tmp_path, "r2.py", "r2", "r1")
    assert mic.graph_heads(mic.collect_versions([tmp_path])) == ["r2"]


def test_graph_heads_two_heads(tmp_path):
    _write(tmp_path, "base.py", "base", None)
    _write(tmp_path, "h1.py", "h1", "base")
    _write(tmp_path, "h2.py", "h2", "base")
    assert mic.graph_heads(mic.collect_versions([tmp_path])) == ["h1", "h2"]


def test_graph_heads_three_heads(tmp_path):
    _write(tmp_path, "base.py", "base", None)
    for h in ("h1", "h2", "h3"):
        _write(tmp_path, f"{h}.py", h, "base")
    assert mic.graph_heads(mic.collect_versions([tmp_path])) == ["h1", "h2", "h3"]


def test_find_duplicate_revisions_detected(tmp_path):
    _write(tmp_path, "one.py", "dupe", None)
    _write(tmp_path, "two.py", "dupe", None)
    assert mic.find_duplicate_revisions(tmp_path) == {"dupe": ["one.py", "two.py"]}


def test_find_duplicate_revisions_none(tmp_path):
    _write(tmp_path, "one.py", "a", None)
    _write(tmp_path, "two.py", "b", "a")
    assert mic.find_duplicate_revisions(tmp_path) == {}


def _args(**kw):
    ns = mic.build_arg_parser().parse_args([])
    for k, v in kw.items():
        setattr(ns, k, v)
    return ns


def test_resolve_inputs_missing_main_worktree_raises(tmp_path):
    with pytest.raises(mic.HarnessError):
        mic.resolve_inputs(_args(main_worktree=str(tmp_path / "nope"), plan6a_worktree=str(tmp_path)))


def test_resolve_inputs_missing_plan6a_raises(tmp_path):
    (tmp_path / "apps" / "api" / "alembic").mkdir(parents=True)
    (tmp_path / "apps" / "api" / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")
    with pytest.raises(mic.HarnessError):
        mic.resolve_inputs(_args(main_worktree=str(tmp_path), plan6a_worktree=str(tmp_path / "nope")))


def test_resolve_inputs_requires_plan6a_or_explicit(tmp_path):
    (tmp_path / "apps" / "api" / "alembic").mkdir(parents=True)
    (tmp_path / "apps" / "api" / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")
    with pytest.raises(mic.HarnessError):
        mic.resolve_inputs(_args(main_worktree=str(tmp_path)))


def test_resolve_inputs_missing_app_path_raises(tmp_path):
    (tmp_path / "apps" / "api" / "alembic").mkdir(parents=True)
    (tmp_path / "apps" / "api" / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")
    versions = tmp_path / "v"; versions.mkdir()
    with pytest.raises(mic.HarnessError):
        mic.resolve_inputs(_args(main_worktree=str(tmp_path), extra_versions=str(versions), app_path=str(tmp_path / "nope")))


def test_resolve_inputs_explicit_ok(tmp_path):
    (tmp_path / "apps" / "api" / "alembic").mkdir(parents=True)
    (tmp_path / "apps" / "api" / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")
    versions = tmp_path / "v"; versions.mkdir()
    app = tmp_path / "app"; app.mkdir()
    inp = mic.resolve_inputs(_args(main_worktree=str(tmp_path), extra_versions=str(versions), app_path=str(app)))
    assert inp.extra_versions[0] == versions.resolve() and inp.app_path == app.resolve()


def test_main_requires_db_choice():
    assert mic.main(["prog", "--main-worktree", ".", "--plan6a-worktree", "."]) == 2
