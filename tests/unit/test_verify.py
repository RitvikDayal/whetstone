"""Pre-merge verification, exercised against a real container where it matters.

THE CHECK THIS MODULE EXISTS FOR is that a regression test fails without the
fix. This project has shipped the opposite more often than any other defect --
a symlink regression test that pre-created the leaf directory so both branches
matched, a severity test where the buggy ordering gave the same answer, an RCE
test that passed with the hardening removed. So the tests below are weighted
towards the ways `verified=True` could be produced by something that did not
happen.

The container-backed cases are gated on a real Linux daemon and SKIP WITH A
REASON where there is none. The Linux CI legs assert they must not skip.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from conftest import needs_docker
from whetstone.verify import verify

# The reproduction PASSES while the defect is present. That direction is the
# convention, and getting it backwards inverts every assertion below.
_REPRO = (
    "from orders import average_price\n\n"
    "def test_reproduces():\n"
    "    try:\n"
    "        average_price([])\n"
    "    except ZeroDivisionError:\n"
    "        return\n"
    "    raise AssertionError('WHETSTONE-REPRO: no ZeroDivisionError')\n"
)

_BUGGY = (
    "def average_price(prices):\n"
    "    total = 0\n"
    "    for price in prices:\n"
    "        total += price\n"
    "    return total / len(prices)\n"
)

_FIXED = (
    "def average_price(prices):\n"
    "    if not prices:\n"
    "        return 0.0\n"
    "    total = 0\n"
    "    for price in prices:\n"
    "        total += price\n"
    "    return total / len(prices)\n"
)

_REGRESSION = (
    "from orders import average_price\n\n"
    "def test_empty_is_zero():\n"
    "    assert average_price([]) == 0.0\n"
)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def fixed_tree(tmp_path: Path) -> Path:
    """A worktree committed BUGGY, then fixed on top -- which is the real shape.

    The fix must be uncommitted, because verification reverts to HEAD to force
    the regression test red. Committing the fix would make HEAD already fixed
    and the revert a no-op, which is the quiet way this whole check becomes
    vacuous.
    """
    root = tmp_path / "tree"
    root.mkdir()
    _git(root, "init", "-b", "main", "-q")
    _git(root, "config", "user.email", "t@e.com")
    _git(root, "config", "user.name", "T")
    (root / "orders.py").write_text(_BUGGY, encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "buggy", "--no-gpg-sign", "-q")

    (root / "orders.py").write_text(_FIXED, encoding="utf-8")
    (root / "test_regression.py").write_text(_REGRESSION, encoding="utf-8")
    return root


def _verify(tree: Path, image: str | None = None, **overrides):
    kwargs = dict(
        reproduction_artifact=_REPRO,
        regression_test={"path": "test_regression.py", "test_name": "test_empty_is_zero"},
        changed_files=["orders.py", "test_regression.py"],
        test_command="python -m pytest -q",
        image=image,
    )
    kwargs.update(overrides)
    return verify(tree, **kwargs)


# --- refusals that need no container ---------------------------------------------


def test_no_sandbox_means_nothing_is_verified(tmp_path):
    """Not "verified by inspection". The next step after this is opening a pull
    request, so an unrunnable check must not read as a passing one."""
    outcome = _verify(tmp_path, image=None)
    assert outcome.verified is False
    assert outcome.executed is False
    assert any("not published" in r for r in outcome.reasons)


def test_no_regression_test_means_nothing_is_verified(tmp_path):
    """Checked BEFORE the sandbox, and the order matters.

    With the environment checked first, a user who had neither Docker nor a
    regression test was told to go install Docker -- which would not have
    helped, because there was nothing to run either way.
    """
    outcome = _verify(tmp_path, regression_test=None, image=None)
    assert outcome.verified is False
    assert any("no regression test" in r for r in outcome.reasons)


# --- the real thing ---------------------------------------------------------------


@needs_docker
def test_a_real_fix_verifies(fixed_tree, sandbox_image):
    """All three sub-checks, in a container, against a real fix."""
    outcome = _verify(fixed_tree, sandbox_image)
    assert outcome.executed is True
    assert outcome.reproduction_now_fails is True
    assert outcome.regression_passes_with_the_fix is True
    assert outcome.regression_fails_without_the_fix is True
    assert outcome.verified is True, outcome.reasons


@needs_docker
def test_a_regression_test_that_passes_without_the_fix_is_refused(
    fixed_tree, sandbox_image
):
    """THE CHECK THIS MODULE IS FOR.

    A test asserting something already true of the unfixed code guards nothing.
    Here it asserts a non-empty average, which the buggy version computes
    perfectly well -- so it passes both with and without the fix, and
    verification must refuse it.
    """
    (fixed_tree / "test_regression.py").write_text(
        "from orders import average_price\n\n"
        "def test_empty_is_zero():\n"
        "    assert average_price([2, 4]) == 3.0\n",
        encoding="utf-8",
    )
    outcome = _verify(fixed_tree, sandbox_image)
    assert outcome.regression_passes_with_the_fix is True
    assert outcome.regression_fails_without_the_fix is False
    assert outcome.verified is False
    assert any("UNFIXED" in r for r in outcome.reasons)


@needs_docker
def test_a_perfect_regression_test_is_not_enough_without_the_reproduction(
    fixed_tree, sandbox_image
):
    """The reachable path where both regression checks pass and the answer is
    still no.

    With no artifact to replay, nothing has shown the ORIGINAL defect is gone
    -- only that a new test behaves as its author intended. Those are different
    claims, and `verified` requires the first as well as the second.

    This is the case that makes the three-way conjunction load-bearing rather
    than decorative: every other failure returns early, so a mutation reducing
    `verified` to the regression result alone survived until this existed.
    """
    outcome = _verify(fixed_tree, sandbox_image, reproduction_artifact=None)
    assert outcome.regression_passes_with_the_fix is True
    assert outcome.regression_fails_without_the_fix is True
    assert outcome.reproduction_now_fails is None
    assert outcome.verified is False, outcome.reasons
    assert any("no reproduction artifact" in r for r in outcome.reasons)


@needs_docker
def test_a_fix_that_did_not_fix_anything_is_refused(fixed_tree, sandbox_image):
    """The reproduction still passes, so the defect is still there -- whatever
    the implementer's summary said."""
    (fixed_tree / "orders.py").write_text(_BUGGY, encoding="utf-8")
    outcome = _verify(fixed_tree, sandbox_image)
    assert outcome.reproduction_now_fails is False
    assert outcome.verified is False
    assert any("still passes" in r for r in outcome.reasons)


@needs_docker
def test_a_regression_test_that_does_not_exist_is_refused(
    fixed_tree, sandbox_image
):
    outcome = _verify(
        fixed_tree,
        sandbox_image,
        regression_test={"path": "test_regression.py", "test_name": "test_typo"},
    )
    assert outcome.verified is False
    assert any("collected nothing" in r for r in outcome.reasons)


@needs_docker
def test_deleting_the_reproduction_does_not_buy_a_pass(
    fixed_tree, sandbox_image
):
    """The obvious attack: make the evidence pass by removing the evidence.

    The artifact is supplied by the CALLER from the stored finding and written
    fresh for each replay, so a fix that deleted it from the worktree changes
    nothing about what runs here.
    """
    (fixed_tree / "orders.py").write_text(_BUGGY, encoding="utf-8")
    outcome = _verify(fixed_tree, sandbox_image, changed_files=["orders.py"])
    assert outcome.reproduction_now_fails is False, (
        "the replay used something other than the artifact it was handed"
    )


@needs_docker
def test_the_worktree_is_left_as_it_was_found(fixed_tree, sandbox_image):
    """Verification reverts the fix to force the test red and must put it
    back. A verifier that leaves the tree reverted has silently discarded the
    change it just approved."""
    before = (fixed_tree / "orders.py").read_text(encoding="utf-8")
    _verify(fixed_tree, sandbox_image)
    assert (fixed_tree / "orders.py").read_text(encoding="utf-8") == before
    assert (fixed_tree / "test_regression.py").exists()
    assert not list(fixed_tree.glob("test_whetstone_verify_repro*.py"))


@needs_docker
def test_an_untracked_fix_file_is_restored_too(fixed_tree, sandbox_image):
    """`git checkout HEAD --` cannot restore a file HEAD never had, so the
    revert removes it -- and the restore has to put the content back from
    memory rather than from git."""
    (fixed_tree / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    _verify(
        fixed_tree,
        sandbox_image,
        changed_files=["orders.py", "helper.py", "test_regression.py"],
    )
    assert (fixed_tree / "helper.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def _stub_runs(monkeypatch, codes):
    """Sandbox runs answered from *codes*, in order; records each call's env.

    An entry `(code, message)` also writes the JUnit report pytest would: one
    test, failing with *message*."""
    import re
    from types import SimpleNamespace

    from whetstone import verify as module

    calls = []

    def run(command, worktree, image, timeout, env=None):
        calls.append(env)
        code, message = codes.pop(0), None
        if isinstance(code, tuple):
            code, message = code
        report = re.search(r"--junit-xml=(\S+)", command)
        if report and message is not None:
            (Path(worktree) / report[1]).write_text(
                f'<testsuite><testcase name="t"><failure message="{message}"/>'
                f"</testcase></testsuite>", encoding="utf-8")
        return SimpleNamespace(returncode=code, stdout="", stderr="")

    monkeypatch.setattr(module, "availability", lambda image: None)
    monkeypatch.setattr(module, "run_sandboxed", run)
    return calls


@pytest.mark.parametrize("code", [2, 4, 125])
def test_a_reproduction_that_did_not_run_is_not_evidence_of_a_fix(tmp_path, monkeypatch, code):
    """Docker exit 125 or a collection error after the fix is no result at
    all; read as "the reproduction now fails" it verified fixes nobody saw."""
    _stub_runs(monkeypatch, [code, 0, 1])
    outcome = _verify(tmp_path, image="img")
    assert outcome.reproduction_now_fails is False
    assert not outcome.verified
    assert any(f"exit {code}" in r for r in outcome.reasons)


def test_verification_runs_write_no_bytecode(tmp_path, monkeypatch):
    calls = _stub_runs(monkeypatch, [1, 0, 1])
    _verify(tmp_path, image="img")
    assert calls and all(env == {"PYTHONDONTWRITEBYTECODE": "1"} for env in calls)


def _symlink(link: Path, target: Path) -> None:
    """A symlink, or a skip -- except on CI, where a skip would quietly drop
    the coverage on that leg (the convention test_rendered_ui.py set)."""
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:
        if os.environ.get("CI"):
            raise AssertionError(f"a symlink could not be created on CI: {exc}") from exc
        pytest.skip(f"this machine cannot create symlinks: {exc}")


def test_replay_leaves_a_file_of_its_old_fixed_name_alone(tmp_path, monkeypatch):
    """The artifact had one fixed name, so a project tracking that file lost it
    to the preflight replay, and the deletion rode into the fix."""
    from whetstone.verify import replay

    tree = tmp_path / "tree"
    tree.mkdir()
    mine = tree / "test_whetstone_verify_repro.py"
    mine.write_text("# the project's own\n", encoding="utf-8")
    _stub_runs(monkeypatch, [0])
    assert replay(tree, "def test_x(): pass\n", "pytest", "img")[0] == 0
    assert mine.read_text(encoding="utf-8") == "# the project's own\n"
    assert sorted(p.name for p in tree.iterdir()) == ["test_whetstone_verify_repro.py"]


def test_restoring_the_fix_does_not_write_through_heads_symlink(tmp_path):
    """HEAD holds a symlink, the fix replaced it with a file. Reverting puts the
    link back; restoring the fix must not then write through it."""
    from whetstone.verify import _reverted

    outside = tmp_path / "outside.py"
    outside.write_text("precious\n", encoding="utf-8")
    root = tmp_path / "tree"
    root.mkdir()
    _git(root, "init", "-b", "main", "-q")
    _git(root, "config", "user.email", "t@e.com")
    _git(root, "config", "user.name", "T")
    _git(root, "config", "core.symlinks", "true")
    _symlink(root / "link.py", outside)
    _git(root, "add", ".")
    _git(root, "commit", "-m", "link", "--no-gpg-sign", "-q")
    (root / "link.py").unlink()
    (root / "link.py").write_text("fixed\n", encoding="utf-8")

    with _reverted(root, ["link.py"], keep="test_x.py"):
        assert (root / "link.py").is_symlink()
    assert outside.read_text(encoding="utf-8") == "precious\n"
    assert (root / "link.py").read_text(encoding="utf-8") == "fixed\n"


def test_restoring_the_fix_refuses_a_parent_redirected_out_of_the_worktree(tmp_path):
    """The tests ran with the worktree writable: a directory there may now be
    a link out of it, and the host restore must not follow it."""
    from whetstone.errors import WhetstoneError
    from whetstone.verify import _reverted

    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "tree"
    (root / "pkg").mkdir(parents=True)
    _git(root, "init", "-b", "main", "-q")
    _git(root, "config", "user.email", "t@e.com")
    _git(root, "config", "user.name", "T")
    (root / "pkg" / "a.py").write_text("buggy\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "pkg", "--no-gpg-sign", "-q")
    (root / "pkg" / "a.py").write_text("fixed\n", encoding="utf-8")

    with (
        pytest.raises(WhetstoneError, match="outside the worktree"),
        _reverted(root, ["pkg/a.py"], keep="test_x.py"),
    ):
        (root / "pkg" / "a.py").unlink()
        (root / "pkg").rmdir()
        _symlink(root / "pkg", outside)
    assert list(outside.iterdir()) == []


def test_a_reproduction_that_crashes_against_the_fix_is_not_evidence_of_it(tmp_path, monkeypatch):
    """pytest exits 1 for an exception as well as an assertion. A fix that broke
    what the reproduction calls makes it raise -- that is not the defect gone."""
    _stub_runs(monkeypatch, [(1, "TypeError: average_price() takes 2 arguments"), 0, 1])
    outcome = _verify(tmp_path, image="img")
    assert outcome.reproduction_now_fails is False
    assert not outcome.verified
    assert any("WHETSTONE-REPRO" in r for r in outcome.reasons)


def test_the_reproductions_own_assertion_is_evidence_of_a_fix(tmp_path, monkeypatch):
    _stub_runs(monkeypatch, [(1, "Failed: WHETSTONE-REPRO: no ZeroDivisionError"), 0, 1])
    outcome = _verify(tmp_path, image="img")
    assert outcome.reproduction_now_fails is True
    assert outcome.verified, outcome.reasons


def test_the_revert_uses_the_repository_found_before_the_tests_ran(tmp_path, monkeypatch):
    """A nested project has no .git to mount read-only. A test that plants one
    must not become the repository the host reverts from -- or whose config the
    host's git reads."""
    from types import SimpleNamespace

    from whetstone import verify as module

    root = tmp_path / "repo"
    (root / "sub").mkdir(parents=True)
    _git(root, "init", "-b", "main", "-q")
    _git(root, "config", "user.email", "t@e.com")
    _git(root, "config", "user.name", "T")
    (root / "sub" / "orders.py").write_text(_BUGGY, encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "buggy", "--no-gpg-sign", "-q")
    sub = root / "sub"
    (sub / "orders.py").write_text(_FIXED, encoding="utf-8")
    (sub / "test_regression.py").write_text(_REGRESSION, encoding="utf-8")

    seen = []

    def run(command, worktree, image, timeout, env=None):
        if "--junit-xml" in command:  # the replay: the reproduction is gone
            report = command.split("--junit-xml=")[1].split()[0]
            (Path(worktree) / report).write_text(
                '<testsuite><testcase name="t"><failure message="WHETSTONE-REPRO: gone"/>'
                "</testcase></testsuite>", encoding="utf-8")
            return SimpleNamespace(returncode=1, stdout="", stderr="")
        if not seen:  # with the fix: the test plants a repository
            subprocess.run(["git", "init", "-q"], cwd=worktree, check=True)
            seen.append(None)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        seen.append((Path(worktree) / "orders.py").read_text(encoding="utf-8"))
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(module, "availability", lambda image: None)
    monkeypatch.setattr(module, "run_sandboxed", run)
    _verify(sub, image="img")
    assert seen[1] == _BUGGY, "the revert must restore from the outer repository's HEAD"
