"""Tests for the structured no-deploy guard.

Prove BOTH true positives (real mutating deploy commands in ``run:`` fail) and
false-positive resistance (tokens in comments, step names, echo strings, or
allowed verbs do not fail). Network-free.
"""
from __future__ import annotations

import sys
import textwrap
from pathlib import Path

# Make the script importable regardless of the pytest working directory.
_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import guard_no_deploy_commands as guard  # noqa: E402


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "wf.yml"
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return path


def _findings(tmp_path: Path, body: str):
    return guard.scan_workflow(_write(tmp_path, body))


# --------------------------------------------------------------------------- #
# True positives — each must be flagged.
# --------------------------------------------------------------------------- #
def test_railway_up_is_flagged(tmp_path):
    hits = _findings(tmp_path, """
        jobs:
          deploy:
            steps:
              - run: railway up --service purp-api --detach
    """)
    assert len(hits) == 1
    assert "railway up" in hits[0][3]


def test_terraform_apply_in_multiline_run_is_flagged(tmp_path):
    hits = _findings(tmp_path, """
        jobs:
          infra:
            steps:
              - run: |
                  terraform init -backend=false
                  terraform apply -auto-approve
    """)
    assert any("terraform apply" in seg for *_rest, seg in hits)


def test_deploy_after_and_operator_is_flagged(tmp_path):
    hits = _findings(tmp_path, """
        jobs:
          j:
            steps:
              - run: echo start && railway up
    """)
    assert any("railway up" in seg for *_rest, seg in hits)


def test_wrangler_pages_deploy_is_flagged(tmp_path):
    hits = _findings(tmp_path, """
        jobs:
          j:
            steps:
              - run: wrangler pages deploy ./out
    """)
    assert len(hits) == 1


def test_env_prefixed_deploy_is_flagged(tmp_path):
    hits = _findings(tmp_path, """
        jobs:
          j:
            steps:
              - run: RAILWAY_TOKEN=secret railway up
    """)
    assert len(hits) == 1
    assert "railway up" in hits[0][3]


# --------------------------------------------------------------------------- #
# False-positive resistance — each must NOT be flagged.
# --------------------------------------------------------------------------- #
def test_token_only_in_step_name_is_not_flagged(tmp_path):
    hits = _findings(tmp_path, """
        jobs:
          j:
            steps:
              - name: "Fail if railway up appears"
                run: echo ok
    """)
    assert hits == []


def test_token_only_in_shell_comment_is_not_flagged(tmp_path):
    hits = _findings(tmp_path, """
        jobs:
          j:
            steps:
              - run: |
                  # never railway up here
                  echo ok
    """)
    assert hits == []


def test_token_inside_echo_string_is_not_flagged(tmp_path):
    hits = _findings(tmp_path, """
        jobs:
          j:
            steps:
              - run: echo "do not railway up in this workflow"
    """)
    assert hits == []


def test_allowed_terraform_verbs_are_not_flagged(tmp_path):
    hits = _findings(tmp_path, """
        jobs:
          j:
            steps:
              - run: terraform validate
              - run: terraform fmt -recursive -check
              - run: terraform plan
    """)
    assert hits == []


def test_top_level_comment_with_pattern_list_is_not_flagged(tmp_path):
    # yaml.safe_load drops comments, so the guard never sees this prose.
    hits = _findings(tmp_path, """
        # Prohibited: railway up | terraform apply | wrangler pages deploy
        jobs:
          j:
            steps:
              - run: echo ok
    """)
    assert hits == []


# --------------------------------------------------------------------------- #
# The real default workflows are clean.
# --------------------------------------------------------------------------- #
def test_default_targets_are_clean():
    assert guard.main([]) == 0
