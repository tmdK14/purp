"""Standalone tests for scripts/ci/check_no_deploy_commands.py (no app import).

Runs in the light Stack-0 guard CI job with only `pytest` installed. Proves the
guard: (1) fails on real forbidden deploy commands, (2) ignores harmless
documentation (step names / comments), (3) does not self-match its own detection
patterns, (4) excludes flag false-positives.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_GUARD_PATH = Path(__file__).resolve().parents[1] / "check_no_deploy_commands.py"
_spec = importlib.util.spec_from_file_location("check_no_deploy_commands", _GUARD_PATH)
guard = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
sys.modules[_spec.name] = guard
_spec.loader.exec_module(guard)  # type: ignore[union-attr]

import pytest  # noqa: E402


def _labels(text: str) -> list[str]:
    return [v.label for v in guard.scan_text(text, "<t>")]


def test_real_railway_up_in_run_is_flagged():
    wf = "jobs:\n  deploy:\n    steps:\n      - run: railway up --service api\n"
    assert _labels(wf) == ["railway deploy (railway up)"]


def test_terraform_apply_flagged():
    wf = "jobs:\n  j:\n    steps:\n      - run: terraform apply -auto-approve\n"
    assert _labels(wf) == ["terraform mutate"]


def test_gcloud_create_flagged():
    wf = "jobs:\n  j:\n    steps:\n      - run: gcloud compute instances create my-vm\n"
    assert _labels(wf) == ["gcloud create/delete"]


def test_gcloud_create_flag_is_not_a_false_positive():
    wf = "jobs:\n  j:\n    steps:\n      - run: gcloud run services describe svc --create-if-missing\n"
    assert _labels(wf) == []


def test_wrangler_pages_deploy_flagged():
    wf = "jobs:\n  j:\n    steps:\n      - run: wrangler pages deploy ./out\n"
    assert _labels(wf) == ["wrangler pages deploy"]


def test_block_scalar_run_flagged():
    wf = (
        "jobs:\n  j:\n    steps:\n      - name: ship\n        run: |\n"
        "          echo start\n          railway up\n          echo done\n"
    )
    assert _labels(wf) == ["railway deploy (railway up)"]


def test_step_name_mentioning_command_is_ignored():
    wf = (
        'jobs:\n  j:\n    steps:\n      - name: "policy: never run railway up here"\n'
        "        run: echo ok\n"
    )
    assert _labels(wf) == []


def test_yaml_comment_is_ignored():
    wf = "# this workflow must never railway up\njobs:\n  j:\n    steps:\n      - run: echo ok\n"
    assert _labels(wf) == []


def test_shell_comment_in_run_block_is_ignored():
    wf = (
        "jobs:\n  j:\n    steps:\n      - run: |\n"
        "          # do not railway up in verification\n          echo verifying\n"
    )
    assert _labels(wf) == []


def test_guard_source_is_not_a_workflow_and_does_not_self_match():
    src = _GUARD_PATH.read_text(encoding="utf-8")
    assert guard.scan_text(src, str(_GUARD_PATH)) == []


def test_arbitrary_text_with_pattern_words_but_no_run_is_clean():
    doc = "This document explains that `railway up` and `terraform apply` are prohibited.\n"
    assert guard.scan_text(doc, "doc.md") == []


def test_main_returns_1_on_violation(tmp_path):
    f = tmp_path / "bad.yml"
    f.write_text("jobs:\n  d:\n    steps:\n      - run: railway up\n", encoding="utf-8")
    assert guard.main(["prog", str(f)]) == 1


def test_main_returns_0_on_clean(tmp_path):
    f = tmp_path / "ok.yml"
    f.write_text("jobs:\n  v:\n    steps:\n      - run: python -m pytest -q\n", encoding="utf-8")
    assert guard.main(["prog", str(f)]) == 0


def test_main_usage_error_without_files():
    assert guard.main(["prog"]) == 2
