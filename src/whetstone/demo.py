"""`whetstone demo`: a small project with real bugs, ready to try Whetstone on.

Three bugs are planted in `catalog.py`, and the tests that ship with it pass
anyway -- which is the situation Whetstone exists for. The project is a git
repository from the start, because `debug` and `fix` work on snapshots and
worktrees of one.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from ._subprocess import run_argv
from .errors import WhetstoneError

SANDBOX_TAG = "whetstone-sandbox:py3"

_FILES: dict[str, str] = {
    "catalog.py": '''"""Product catalogue helpers for a small shop."""


def paginate(items, page, per_page=10):
    """Return the items on 1-based page `page`."""
    if page < 1:
        raise ValueError("page starts at 1")
    start = (page - 1) * per_page
    end = start + per_page + 1
    return items[start:end]


def discounted(price, percent):
    """`price` with `percent` off, never below zero."""
    return max(0, price * (100 + percent) // 100)


def clamp(value, low, high):
    """`value` limited to the range [low, high]."""
    return max(high, min(low, value))
''',
    "tests/test_catalog.py": '''from catalog import clamp, discounted, paginate


def test_first_page_starts_at_the_first_item():
    assert paginate(list(range(30)), 1)[0] == 0


def test_no_discount_is_the_full_price():
    assert discounted(100, 0) == 100


def test_a_value_inside_the_range_is_unchanged():
    assert clamp(5, 5, 5) == 5
''',
    "conftest.py": "# Puts the project root on sys.path for the tests.\n",
    ".gitignore": "__pycache__/\n.pytest_cache/\n",
    "whetstone.yaml": f"""version: 1
project:
  name: whetstone-demo
environment:
  commands:
    test: python -m pytest -q
budget:
  tier: deep
  ceiling:
    usd_per_run: 1.0
lenses:
  code-defects:
    enabled: true
    options:
      sandbox_image: {SANDBOX_TAG}
""",
    "sandbox/Dockerfile": (
        "# The image reproductions run in: no network, no capabilities, and only\n"
        "# this project mounted. Rebuild it with:\n"
        f"#   docker build -t {SANDBOX_TAG} sandbox\n"
        "FROM python:3.12-slim\n"
        "RUN pip install --no-cache-dir pytest\n"
    ),
    "README.md": """# Whetstone demo

`catalog.py` has three bugs, and `tests/` passes anyway. Try:

    whetstone run                                    # find them, and prove each one
    whetstone debug "discounted(100, 10) returns 110, not 90" --where catalog.py --fix
    whetstone ui                                     # the queue, the proof, the fixes

Nothing is pushed and your files are never edited: fixes are kept as local
branches named `whetstone/fix-<id>`.
""",
}


def create(target: Path, *, build_image: bool = True) -> list[str]:
    """Write the demo project into *target* and return what happened, line by line.

    Refuses a directory that already has anything in it: this writes files,
    and the only place it is sure to own is one it created.
    """
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise WhetstoneError(
            f"{target} already exists and is not empty. Pick a new directory, "
            "for example `whetstone demo whetstone-demo-2`."
        )
    if shutil.which("git") is None:
        raise WhetstoneError("the demo is a git repository, and git is not on PATH.")

    for name, text in _FILES.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    _git(target, ["init", "-q"])
    # Forced and listed: a global excludesFile with `*.py` would otherwise drop
    # the very files the demo is about, and the commit would still succeed.
    _git(target, ["add", "-f", "--", *_FILES])
    _git(
        target,
        # An identity of its own, and no signing: a sample commit must not
        # depend on, or prompt for, the user's git setup.
        [
            "-c", "user.name=Whetstone demo", "-c", "user.email=demo@invalid",
            "-c", "commit.gpgsign=false",
            "commit", "-q", "--no-verify",
            "-m", "A shop catalogue with three bugs the tests miss",
        ],
    )
    lines = [f"Created {target} with three planted bugs, as a git repository."]

    if not build_image:
        lines.append(
            f"Skipped the sandbox image. Build it with: docker build -t {SANDBOX_TAG} sandbox"
        )
    elif shutil.which("docker") is None:
        lines.append(
            "Docker is not installed, so reproductions cannot run and findings stop "
            f"at grade B. Install Docker, then: docker build -t {SANDBOX_TAG} sandbox"
        )
    else:
        built = run_argv(
            ["docker", "build", "-q", "-t", SANDBOX_TAG, "sandbox"], cwd=target, timeout=900
        )
        if built.returncode == 0:
            lines.append(f"Built the sandbox image {SANDBOX_TAG}.")
        else:
            tail = (built.stderr or built.stdout or "").strip().splitlines()[-1:] or ["no output"]
            lines.append(
                f"Could not build the sandbox image ({tail[0]}). Start Docker and run: "
                f"docker build -t {SANDBOX_TAG} sandbox"
            )
    return lines


def _git(cwd: Path, args: list[str]) -> None:
    # Without GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE and the rest: inherited,
    # they point these commands at some other repository whatever `cwd` says.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    result = run_argv(["git", *args], cwd=cwd, timeout=60, env=env)
    if result.returncode != 0:
        raise WhetstoneError(f"git {args[0]} failed in {cwd}: {(result.stderr or '').strip()}")
