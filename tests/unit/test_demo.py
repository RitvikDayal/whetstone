"""`whetstone demo` builds a project whose tests pass and whose bugs are real."""

from __future__ import annotations

import subprocess
import sys

import pytest
from typer.testing import CliRunner

from whetstone.cli import app
from whetstone.config.loader import load_config
from whetstone.demo import create
from whetstone.errors import WhetstoneError


def test_the_demo_is_a_committed_repository_with_a_valid_config(tmp_path):
    target = tmp_path / "demo"
    create(target, build_image=False)
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=target, capture_output=True, text=True, check=True
    )
    assert status.stdout == ""
    cfg = load_config(target / "whetstone.yaml")
    assert cfg.environment.commands.test == "python -m pytest -q"


def test_the_shipped_tests_pass_while_the_planted_bugs_are_real(tmp_path):
    target = tmp_path / "demo"
    create(target, build_image=False)
    passed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=target, capture_output=True, text=True,
    )
    assert passed.returncode == 0, passed.stdout + passed.stderr
    probe = (
        "from catalog import paginate, discounted, clamp\n"
        "assert len(paginate(list(range(30)), 1)) == 11\n"
        "assert discounted(100, 10) == 110\n"
        "assert clamp(50, 0, 10) == 10 and clamp(-5, 0, 10) == 10\n"
    )
    bugs = subprocess.run([sys.executable, "-c", probe], cwd=target, capture_output=True, text=True)
    assert bugs.returncode == 0, bugs.stderr


def test_a_non_empty_directory_is_refused_and_left_alone(tmp_path):
    (tmp_path / "keep.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(WhetstoneError, match="not empty"):
        create(tmp_path, build_image=False)
    assert [p.name for p in tmp_path.iterdir()] == ["keep.txt"]


def test_the_command_prints_what_to_do_next(tmp_path):
    result = CliRunner().invoke(app, ["demo", str(tmp_path / "d"), "--no-image"])
    assert result.exit_code == 0, result.output
    assert "whetstone run" in result.output and "whetstone ui" in result.output
