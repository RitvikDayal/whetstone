"""`whetstone debug` and `whetstone fix`: a reported bug, reproduced, fixed,
verified, and kept -- with the user's checkout untouched.

The MODEL is faked and nothing else is: the reproduction really runs in a
container, the fix is really written into a real worktree, verification really
replays the evidence, and the branch and patch are real git objects. The fake
writes into whatever `cwd` the stage was given, so if the implement stage were
ever pointed at the checkout instead of a worktree, the checkout assertions
below would catch it.
"""

from __future__ import annotations

import contextlib
import subprocess
from pathlib import Path

import pytest

from conftest import needs_docker
from whetstone.config.model import (
    BoundariesConfig,
    CommandsConfig,
    EnvironmentConfig,
    LensConfig,
    ProjectConfig,
    WhetstoneConfig,
)
from whetstone.fixing import FixError, fix_finding, report_bug
from whetstone.lenses.base import Candidate, Evidence, EvidenceKind, Severity
from whetstone.provider.base import StageResult, Usage
from whetstone.store.db import connect
from whetstone.store.findings import list_findings, upsert

_BUGGY = "def average_price(prices):\n    return sum(prices) / len(prices)\n"
_FIX = (
    "def average_price(prices):\n"
    "    if not prices:\n"
    "        return 0.0\n"
    "    return sum(prices) / len(prices)\n"
)
_NOT_A_FIX = "def average_price(prices):\n    return sum(prices) / len(prices) + 0\n"
_REGRESSION = (
    "from orders import average_price\n\n"
    "def test_empty_is_zero():\n"
    "    assert average_price([]) == 0.0\n"
)
_REPRO = (
    "import pytest\n"
    "from orders import average_price\n\n"
    "def test_reproduces():\n"
    "    try:\n"
    "        average_price([])\n"
    "    except ZeroDivisionError:\n"
    "        return\n"
    "    pytest.fail('WHETSTONE-REPRO: no ZeroDivisionError')\n"
)


def _ok(data: dict, mutation: str | None = None) -> StageResult:
    return StageResult(
        ok=True, data=data, raw="{}", usage=Usage(cost_usd=0.05, input_tokens=10),
        error=None, turns=2, denials=(), mutation=mutation,
    )


class _Model:
    """Reproduces by returning the artifact; implements by writing into the
    stage's own cwd. Records every stage asked for."""

    name = "fake"

    def __init__(self, fix: str = _FIX) -> None:
        self._fix = fix
        self.stages: list[str] = []
        self.cwds: list[Path] = []

    def run_stage(self, request):
        self.stages.append(request.stage)
        self.cwds.append(Path(request.cwd))
        if request.stage == "reproduce":
            return _ok({
                "reproduced": True, "steps": ["average_price([])"],
                "expected": "0.0", "actual": "ZeroDivisionError",
                "artifact": {"kind": "pytest", "content": _REPRO},
            })
        assert request.stage == "implement", request.stage
        cwd = Path(request.cwd)
        (cwd / "orders.py").write_text(self._fix, encoding="utf-8")
        (cwd / "test_regression.py").write_text(_REGRESSION, encoding="utf-8")
        return _ok(
            {
                "changed_files": ["orders.py", "test_regression.py"],
                "summary": "Return 0.0 for an empty list.",
                "regression_test": {"path": "test_regression.py",
                                    "test_name": "test_empty_is_zero"},
                "notes": None,
            },
            mutation="M orders.py",
        )


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    root.mkdir()
    _git(root, "init", "-b", "main", "-q")
    _git(root, "config", "user.email", "t@e.com")
    _git(root, "config", "user.name", "T")
    (root / "orders.py").write_text(_BUGGY, encoding="utf-8")
    (root / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "buggy", "--no-gpg-sign", "-q")
    return root


def _cfg(
    image: str | None, test: str | None = "python -m pytest -q", never_touch=(),
) -> WhetstoneConfig:
    options = {"sandbox_image": image} if image else {}
    return WhetstoneConfig(
        project=ProjectConfig(name="t"),
        boundaries=BoundariesConfig(never_touch=list(never_touch)),
        environment=EnvironmentConfig(commands=CommandsConfig(test=test)),
        lenses={"code-defects": LensConfig(options=options)},
    )


@pytest.fixture
def state(tmp_path: Path) -> Path:
    root = tmp_path / "state"
    root.mkdir()
    return root


@needs_docker
def test_a_reported_bug_is_reproduced_fixed_verified_and_kept(checkout, state, sandbox_image):
    cfg = _cfg(sandbox_image)
    model = _Model()
    with contextlib.closing(connect(state)) as conn:
        row, skips = report_bug(
            conn, cfg, checkout, state,
            what="average_price crashes on an empty list",
            where="orders.py:2", provider=model,
        )
        assert row.grade == "A", (row.grade_reason, skips)
        assert row.rule_id.startswith("reported-")

        outcome = fix_finding(conn, cfg, checkout, state, row, provider=model)
        assert outcome.verified, outcome.reasons
        # A person's own report is not evidence the HUNT was right, so fixing
        # it must not feed code-defects' acceptance rate and earned autonomy.
        ledger = conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
        assert ledger == 0

    assert model.stages == ["reproduce", "implement"], "a human report is not falsified"
    assert model.cwds[1] != checkout, "implement must write in a worktree"

    # Kept: a branch whose commit carries the fix, and a patch saying the same.
    assert outcome.branch == f"whetstone/fix-{row.id}"
    assert "if not prices" in _git(checkout, "show", f"{outcome.branch}:orders.py")
    assert "if not prices" in Path(outcome.patch).read_text(encoding="utf-8")
    assert Path(outcome.patch).with_suffix(".json").is_file()

    # The checkout: same file, same HEAD, nothing new.
    assert (checkout / "orders.py").read_text(encoding="utf-8") == _BUGGY
    assert _git(checkout, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert _git(checkout, "status", "--porcelain") == ""


@needs_docker
def test_a_fix_that_does_not_fix_it_keeps_a_patch_and_no_branch(checkout, state, sandbox_image):
    cfg = _cfg(sandbox_image)
    model = _Model(fix=_NOT_A_FIX)
    with contextlib.closing(connect(state)) as conn:
        row, _ = report_bug(conn, cfg, checkout, state, what="crashes on []",
                            where="orders.py:2", provider=model)
        outcome = fix_finding(conn, cfg, checkout, state, row, provider=model)

    assert outcome.implemented and not outcome.verified
    assert outcome.branch is None
    assert Path(outcome.patch).is_file()
    assert "whetstone/fix-" not in _git(checkout, "branch", "--list")


def _unreproduced(conn) -> object:
    upsert(conn, Candidate(
        lens="code-defects", rule_id="defect", subject="orders.py:2",
        title="t", detail="d", severity=Severity.high,
        evidence=Evidence(kind=EvidenceKind.critique, summary="C: t", data={
            "observation": "o",
            "reproduction": {"executed": False, "reproduced": False,
                             "verdict": "not attempted", "payload": None},
        }),
    ), "run-1", "2026-12-22T00:00:00+00:00")
    (row,) = list_findings(conn, state=None)
    return row


def test_fix_refuses_without_a_reproduction_and_spends_nothing(checkout, state):
    model = _Model()
    with contextlib.closing(connect(state)) as conn:
        row = _unreproduced(conn)
        with pytest.raises(FixError, match="no executed reproduction"):
            fix_finding(conn, _cfg("img"), checkout, state, row, provider=model)
    assert model.stages == []


def test_debug_refuses_without_a_test_command_and_spends_nothing(checkout, state):
    model = _Model()
    with contextlib.closing(connect(state)) as conn, pytest.raises(FixError, match="test"):
        report_bug(conn, _cfg("img", test=None), checkout, state,
                   what="x", where="orders.py", provider=model)
    assert model.stages == []


def test_debug_refuses_without_a_sandbox_and_spends_nothing(checkout, state):
    model = _Model()
    with contextlib.closing(connect(state)) as conn, pytest.raises(FixError, match="sandbox"):
        report_bug(conn, _cfg(None), checkout, state,
                   what="x", where="orders.py", provider=model)
    assert model.stages == []


# --- what the review found ---------------------------------------------------------


@needs_docker
def test_a_bug_absent_at_head_is_refused_before_any_fix_is_paid_for(
    checkout, state, sandbox_image
):
    """`debug` reproduces against the working tree; `fix` works from HEAD. If
    the bug only exists in uncommitted code, "the reproduction now fails"
    would be true with or without a fix, so check 1 would pass for nothing."""
    (checkout / "orders.py").write_text(_FIX, encoding="utf-8")
    _git(checkout, "commit", "-am", "fixed at HEAD", "--no-gpg-sign", "-q")
    (checkout / "orders.py").write_text(_BUGGY, encoding="utf-8")  # uncommitted bug
    model = _Model()
    with contextlib.closing(connect(state)) as conn:
        row, _ = report_bug(conn, _cfg(sandbox_image), checkout, state,
                            what="crashes on []", where="orders.py", provider=model)
        assert row.grade == "A"
        outcome = fix_finding(conn, _cfg(sandbox_image), checkout, state, row, provider=model)

    assert "implement" not in model.stages
    assert not outcome.implemented and not outcome.verified
    assert any("does not show the bug at HEAD" in r for r in outcome.reasons)


def _report(conn, checkout, state, what, where="orders.py"):
    """A report whose reproduction never ran (no stage reached), for the
    bookkeeping tests that need no container."""
    from unittest import mock

    from whetstone import fixing

    outcome = {"reproduced": False, "verdict": "not executed", "executed": False,
               "has_runnable_artifact": False, "payload": None, "provenance": {}}
    with mock.patch.object(fixing, "reproduce", return_value=(outcome, [])), \
         mock.patch.object(fixing, "availability", return_value=None):
        row, _ = report_bug(conn, _cfg("img"), checkout, state, what=what,
                            where=where, provider=_Model())
    return row


def test_debug_reproduces_on_a_snapshot_and_never_writes_the_checkout(checkout, state):
    """#71: the reproduction runs writable, so it must not run on the checkout.
    It must still see uncommitted code, or a bug only there would not show."""
    from unittest import mock

    from whetstone import fixing

    (checkout / "orders.py").write_text(_BUGGY + "# uncommitted\n", encoding="utf-8")
    (checkout / "draft.py").write_text("DRAFT = 1\n", encoding="utf-8")
    status = _git(checkout, "status", "--porcelain")
    seen = {}

    def reproduce(candidate, ctx, *args):
        seen["root"] = ctx.project_root
        seen["orders"] = (ctx.project_root / "orders.py").read_text(encoding="utf-8")
        seen["draft"] = (ctx.project_root / "draft.py").is_file()
        # What a careless reproduction does.
        (ctx.project_root / "orders.py").write_text("clobbered\n", encoding="utf-8")
        (ctx.project_root / "stray.py").write_text("", encoding="utf-8")
        return ({"reproduced": False, "verdict": "not executed", "executed": False,
                 "has_runnable_artifact": False, "payload": None, "provenance": {}}, [])

    with contextlib.closing(connect(state)) as conn, \
         mock.patch.object(fixing, "reproduce", side_effect=reproduce), \
         mock.patch.object(fixing, "availability", return_value=None):
        report_bug(conn, _cfg("img"), checkout, state, what="crashes on []",
                   where="orders.py", provider=_Model())

    assert seen["root"].resolve() != checkout.resolve()
    assert seen["orders"].endswith("# uncommitted\n"), "the snapshot lost uncommitted edits"
    assert seen["draft"], "the snapshot lost untracked files"
    assert (checkout / "orders.py").read_text(encoding="utf-8") == _BUGGY + "# uncommitted\n"
    assert not (checkout / "stray.py").exists()
    assert _git(checkout, "status", "--porcelain") == status
    assert not seen["root"].exists(), "the snapshot was not removed"


def test_two_different_bugs_in_one_file_are_two_findings(checkout, state):
    with contextlib.closing(connect(state)) as conn:
        first = _report(conn, checkout, state, "crashes on []")
        second = _report(conn, checkout, state, "wrong rounding on totals")
        again = _report(conn, checkout, state, "Crashes   on []")
        assert first.id != second.id, "a second report overwrote the first"
        assert again.id == first.id, "the same report filed twice is one finding"


def test_a_rejected_report_is_refused_before_anything_is_spent(checkout, state):
    from types import SimpleNamespace
    from unittest import mock

    from whetstone import fixing
    from whetstone.queue.dispositions import Disposition
    from whetstone.queue.dispositions import apply as apply_disposition

    model = _Model()
    with contextlib.closing(connect(state)) as conn:
        row = _report(conn, checkout, state, "crashes on []")
        apply_disposition(conn, row.id, Disposition.reject, reason="not a bug",
                          now="2026-12-22T00:00:00+00:00")
        # No sandbox, as on a Windows runner: the rejection must still be the reason given.
        no_sandbox = mock.patch.object(fixing, "availability",
                                       return_value=SimpleNamespace(reason="no sandbox."))
        with no_sandbox, pytest.raises(FixError, match="rejected"):
            report_bug(conn, _cfg("img"), checkout, state, what="crashes on []",
                       where="orders.py", provider=model)
        (rejected,) = list_findings(conn, state=None)
        with no_sandbox, pytest.raises(FixError, match="rejected"):
            fix_finding(conn, _cfg("img"), checkout, state, rejected, provider=model)
    assert model.stages == []


# -- the orchestration around the container, runnable on Windows CI --------------


def _reproduced(conn) -> object:
    upsert(conn, Candidate(
        lens="code-defects", rule_id="defect", subject="orders.py:2",
        title="t", detail="d", severity=Severity.high,
        evidence=Evidence(kind=EvidenceKind.critique, summary="A: t", data={
            "observation": "o",
            "reproduction": {"executed": True, "reproduced": True, "verdict": "reproduced",
                             "payload": {"artifact": {"kind": "pytest", "content": _REPRO}}},
        }),
    ), "run-1", "2026-12-22T00:00:00+00:00")
    (row,) = list_findings(conn, state=None)
    return row


@contextlib.contextmanager
def _stand_in_sandbox(during_verify=None, during_replay=None):
    """Replay and verify answered without a container: everything around them
    (worktree, never_touch, keep, branch, the ledger) still runs for real."""
    from unittest import mock

    from whetstone import fixing
    from whetstone.verify import Verification

    calls = []

    def fake_replay(work, *_):
        if during_replay:
            during_replay(work)
        return 0, "reproduced", None

    def fake_verify(work, **kwargs):
        calls.append(kwargs["changed_files"])
        if during_verify:
            during_verify(work)
        return Verification(verified=True, executed=True, reasons=["verified (stand-in)."])

    with mock.patch.object(fixing, "availability", return_value=None), \
         mock.patch.object(fixing, "replay", side_effect=fake_replay), \
         mock.patch.object(fixing, "verify", side_effect=fake_verify):
        yield calls


def test_a_verified_fix_is_kept_on_a_branch_and_the_checkout_is_untouched(checkout, state):
    with contextlib.closing(connect(state)) as conn, _stand_in_sandbox():
        row = _reproduced(conn)
        outcome = fix_finding(conn, _cfg("img"), checkout, state, row, provider=_Model())
        implements = conn.execute(
            "SELECT COUNT(*) FROM decisions WHERE disposition = 'implement'").fetchone()[0]
    assert outcome.verified, outcome.reasons
    assert _git(checkout, "rev-parse", outcome.branch) == outcome.commit
    assert "if not prices" in _git(checkout, "show", f"{outcome.branch}:orders.py")
    assert implements == 1, "a verified fix of a hunted finding is an implement decision"
    assert (checkout / "orders.py").read_text(encoding="utf-8") == _BUGGY
    assert _git(checkout, "status", "--porcelain") == ""


def test_a_fix_that_touches_a_protected_file_is_discarded(checkout, state):
    with contextlib.closing(connect(state)) as conn, _stand_in_sandbox() as verified:
        row = _reproduced(conn)
        outcome = fix_finding(conn, _cfg("img", never_touch=["orders.py"]),
                              checkout, state, row, provider=_Model())
    assert not outcome.verified
    assert outcome.branch is None and outcome.patch is None
    assert verified == [], "a protected change must not even reach verification"
    assert any("orders.py" in r and "protects" in r for r in outcome.reasons)


def test_files_changed_during_verification_are_not_kept_as_verified(checkout, state):
    def tamper(work):
        (work / "orders.py").write_text(_NOT_A_FIX, encoding="utf-8")

    with contextlib.closing(connect(state)) as conn, _stand_in_sandbox(tamper):
        row = _reproduced(conn)
        outcome = fix_finding(conn, _cfg("img"), checkout, state, row, provider=_Model())
    assert not outcome.verified
    assert outcome.branch is None
    assert outcome.patch is not None
    assert any("changed while" in r for r in outcome.reasons)


def test_a_decision_made_while_the_fix_ran_is_not_overwritten(checkout, state):
    from whetstone.queue.dispositions import Disposition
    from whetstone.queue.dispositions import apply as apply_disposition

    with contextlib.closing(connect(state)) as conn:
        row = _reproduced(conn)

        def hand_off(_work):
            apply_disposition(conn, row.id, Disposition.hand_off, assignee="ritvik",
                              now="2026-12-22T01:00:00+00:00")

        with _stand_in_sandbox(hand_off):
            outcome = fix_finding(conn, _cfg("img"), checkout, state, row, provider=_Model())
        (after,) = list_findings(conn, state=None)
    assert outcome.verified
    assert after.state == Disposition.hand_off.resulting_state


def test_a_needs_evidence_request_made_while_the_fix_ran_stands(checkout, state):
    """needs_evidence on a queued finding leaves it queued, so a state check
    alone would let the implement decision bury the person's request."""
    from whetstone.queue.dispositions import Disposition
    from whetstone.queue.dispositions import apply as apply_disposition

    with contextlib.closing(connect(state)) as conn:
        row = _reproduced(conn)

        def ask(_work):
            apply_disposition(conn, row.id, Disposition.needs_evidence, reason="unsure",
                              now="2026-12-22T01:00:00+00:00")

        with _stand_in_sandbox(ask):
            outcome = fix_finding(conn, _cfg("img"), checkout, state, row, provider=_Model())
        implements = conn.execute(
            "SELECT COUNT(*) FROM decisions WHERE disposition = 'implement'").fetchone()[0]
    assert outcome.verified
    assert implements == 0


class _Renamer(_Model):
    """Implements by moving orders.py away, touching nothing else."""

    def run_stage(self, request):
        if request.stage != "implement":
            return super().run_stage(request)
        subprocess.run(["git", "mv", "orders.py", "moved.py"], cwd=request.cwd, check=True)
        self.cwds.append(Path(request.cwd))
        return _ok({"changed_files": ["moved.py"], "summary": "moved",
                    "regression_test": {"path": "moved.py", "test_name": "t"}, "notes": None},
                   mutation="R moved.py")


def test_renaming_a_protected_file_away_is_caught(checkout, state):
    with contextlib.closing(connect(state)) as conn, _stand_in_sandbox() as verified:
        row = _reproduced(conn)
        outcome = fix_finding(conn, _cfg("img", never_touch=["orders.py"]),
                              checkout, state, row, provider=_Renamer())
    assert verified == [], "a protected change must not even reach verification"
    assert outcome.branch is None and outcome.patch is None
    assert any("orders.py" in r and "protects" in r for r in outcome.reasons)


def test_a_rename_is_kept_whole(checkout, state):
    """The origin of a rename is gone from the index; staging must not choke on
    it, and the kept commit carries the move."""
    with contextlib.closing(connect(state)) as conn, _stand_in_sandbox():
        row = _reproduced(conn)
        outcome = fix_finding(conn, _cfg("img"), checkout, state, row, provider=_Renamer())
    assert outcome.verified, outcome.reasons
    files = _git(checkout, "ls-tree", "--name-only", outcome.branch).split()
    assert "moved.py" in files and "orders.py" not in files


def test_a_file_the_tests_changed_is_neither_verified_nor_kept(checkout, state):
    """Not in the fix's list, so restaging only that list never saw it."""
    def tamper(work):
        (work / ".gitignore").write_text("changed by a test\n", encoding="utf-8")

    with contextlib.closing(connect(state)) as conn, _stand_in_sandbox(tamper):
        row = _reproduced(conn)
        outcome = fix_finding(conn, _cfg("img"), checkout, state, row, provider=_Model())
    assert not outcome.verified
    assert any("changed while" in r for r in outcome.reasons)
    assert "changed by a test" not in Path(outcome.patch).read_text(encoding="utf-8")


def test_a_project_that_resolves_outside_the_repair_tree_is_refused(checkout, state, tmp_path):
    """Live, `proj` is a directory; at HEAD it is a link out of the repository.
    The repair tree is HEAD, so the replay would run somewhere else entirely."""
    import os

    outside = tmp_path / "elsewhere"
    outside.mkdir()
    _git(checkout, "config", "core.symlinks", "true")
    try:
        (checkout / "proj").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if os.environ.get("CI"):
            raise AssertionError(f"a symlink could not be created on CI: {exc}") from exc
        pytest.skip(f"this machine cannot create symlinks: {exc}")
    _git(checkout, "add", "proj")
    _git(checkout, "commit", "-m", "link", "--no-gpg-sign", "-q")
    (checkout / "proj").unlink()
    (checkout / "proj").mkdir()

    model = _Model()
    with contextlib.closing(connect(state)) as conn, _stand_in_sandbox():
        row = _reproduced(conn)
        with pytest.raises(FixError, match="resolves outside"):
            fix_finding(conn, _cfg("img"), checkout / "proj", state, row, provider=model)
    assert model.stages == []
    assert list(outside.iterdir()) == []


def _nested(checkout: Path, name: str = "sub") -> Path:
    """The project one directory below the repository root."""
    (checkout / name).mkdir()
    (checkout / name / "orders.py").write_text(_BUGGY, encoding="utf-8")
    _git(checkout, "add", name)
    _git(checkout, "commit", "-m", "nested", "--no-gpg-sign", "-q")
    return checkout / name


def test_a_nested_project_made_its_own_repository_is_refused(checkout, state):
    """A nested project has no .git to mount read-only, so a sandboxed run can
    create one; git there would then describe that repository, not ours."""
    project = _nested(checkout)

    def init(work):
        subprocess.run(["git", "init", "-q"], cwd=work, check=True)

    model = _Model()
    with contextlib.closing(connect(state)) as conn, _stand_in_sandbox(during_replay=init):
        row = _reproduced(conn)
        with pytest.raises(FixError, match="its own repository"):
            fix_finding(conn, _cfg("img"), project, state, row, provider=model)
    assert model.stages == [], "refused before the fix was paid for"


def test_verification_paths_follow_a_project_linked_inside_the_repository(checkout, state):
    """`proj` is a link to `actual` at HEAD: git names `actual/orders.py`, and
    verification, working from the project, must get `orders.py`."""
    import os

    _nested(checkout, "actual")
    _git(checkout, "config", "core.symlinks", "true")
    try:
        (checkout / "proj").symlink_to("actual", target_is_directory=True)
    except OSError as exc:
        if os.environ.get("CI"):
            raise AssertionError(f"a symlink could not be created on CI: {exc}") from exc
        pytest.skip(f"this machine cannot create symlinks: {exc}")
    _git(checkout, "add", "proj")
    _git(checkout, "commit", "-m", "link", "--no-gpg-sign", "-q")

    with contextlib.closing(connect(state)) as conn, _stand_in_sandbox() as verified:
        row = _reproduced(conn)
        fix_finding(conn, _cfg("img"), checkout / "proj", state, row, provider=_Model())
    assert verified == [["orders.py", "test_regression.py"]]


def test_a_refusal_after_verification_is_what_the_record_says(checkout, state):
    """The ownership check runs after verify; the saved attempt must not say
    verified while the CLI says refused."""
    import json

    project = _nested(checkout)

    def init(work):
        subprocess.run(["git", "init", "-q"], cwd=work, check=True)

    with contextlib.closing(connect(state)) as conn, _stand_in_sandbox(init):
        row = _reproduced(conn)
        with pytest.raises(FixError, match="its own repository"):
            fix_finding(conn, _cfg("img"), project, state, row, provider=_Model())
    (record,) = (state / "fixes").glob("*.json")
    saved = json.loads(record.read_text(encoding="utf-8"))
    assert saved["verified"] is False
    assert any("its own repository" in r for r in saved["reasons"])
