"""The worktree is the blast radius, and these tests are about where writes
did NOT go.

Invariant 2 of M1b-2: every write lands inside the worktree, and the worktree
is not the user's checkout. Asserted by measuring the checkout, not by
trusting a flag -- the same stance `sentinel.py` already takes for read-only
stages, and for the same reason: the flags were wrong once and were believed
because a test asserted they appeared in the argv.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import whetstone.worktree as worktree_module
from whetstone.errors import GitError
from whetstone.worktree import snapshot, worktree


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    root.mkdir()
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "init", "--no-gpg-sign")
    return root


def _tracked_state(root: Path) -> tuple[str, str]:
    """HEAD plus porcelain status: what the user would notice."""
    return _git(root, "rev-parse", "HEAD"), _git(root, "status", "--porcelain")


# --- the checkout is never written to -------------------------------------------


def test_a_write_in_the_worktree_does_not_reach_the_checkout(repo):
    before = _tracked_state(repo)
    original = (repo / "app.py").read_text(encoding="utf-8")

    with worktree(repo, "main", run_id="r1") as tree:
        assert tree != repo
        (tree / "app.py").write_text("BROKEN\n", encoding="utf-8")
        (tree / "new_file.py").write_text("x = 1\n", encoding="utf-8")
        assert (tree / "app.py").read_text(encoding="utf-8") == "BROKEN\n"

    assert (repo / "app.py").read_text(encoding="utf-8") == original
    assert not (repo / "new_file.py").exists()
    assert _tracked_state(repo) == before


def test_the_worktree_starts_from_the_named_ref(repo):
    with worktree(repo, "main", run_id="r1") as tree:
        assert (tree / "app.py").read_text(encoding="utf-8").startswith("def add")


# --- removal is guaranteed --------------------------------------------------------


def test_the_worktree_is_removed_on_the_happy_path(repo):
    with worktree(repo, "main", run_id="r1") as tree:
        path = tree
    assert not path.exists()
    assert str(path) not in _git(repo, "worktree", "list")


def test_the_worktree_is_removed_when_the_body_raises(repo):
    """A leaked worktree is a directory the next run trips over, and a branch
    name that never becomes free again."""
    with pytest.raises(RuntimeError), worktree(repo, "main", run_id="r1") as tree:
        path = tree
        raise RuntimeError("the implementer blew up")
    assert not path.exists()
    assert "r1" not in _git(repo, "worktree", "list")


def test_a_dirty_worktree_is_still_removed(repo):
    """`git worktree remove` refuses a dirty tree without --force, and the
    whole point of this thing is that something dirtied it.

    Asserted on GIT's bookkeeping as well as the filesystem. The temp parent is
    removed with `shutil.rmtree` whatever git did, so `not path.exists()` holds
    even when `remove` refused -- and the stale registration then sits in the
    user's `git worktree list` until something else prunes it. Dropping
    `--force` survived a battery that checked only that the directory was gone.
    """
    with worktree(repo, "main", run_id="r1") as tree:
        path = tree
        (tree / "app.py").write_text("modified\n", encoding="utf-8")
        (tree / "untracked.txt").write_text("stray\n", encoding="utf-8")
    assert not path.exists()
    assert str(path) not in _git(repo, "worktree", "list"), (
        "git still lists the worktree, so the user's repository is left "
        "carrying a stale registration"
    )


def test_the_branch_is_removed_too(repo):
    """A left-behind branch makes the same run id unusable, and run ids repeat
    across projects far more readily than uuids do."""
    with worktree(repo, "main", run_id="r1"):
        pass
    # The EXACT branch name. `"r1" not in branches` passed only because the
    # template happens to be `whetstone/{run_id}`; rename the template and the
    # substring vanishes while a leaked branch stays.
    branches = _git(repo, "branch", "--list")
    assert "whetstone/r1" not in branches


# --- refusals ----------------------------------------------------------------------


def test_a_repository_with_no_commits_is_refused_with_a_reason(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    _git(root, "init", "-b", "main")
    with pytest.raises(GitError, match="no commit"), worktree(root, "main", run_id="r1"):
        pass


def test_a_directory_that_is_not_a_repository_is_refused(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(GitError), worktree(plain, "main", run_id="r1"):
        pass


def test_an_unknown_ref_is_refused_with_something_actionable(repo):
    """Asserting only that the message contains the ref name proves nothing:
    git's own "invalid reference: nonesuch" contains it too, so the test
    passed with the pre-check deleted. What the pre-check buys is naming the
    CONFIG KEY the ref came from, which git cannot know."""
    with pytest.raises(GitError, match="base_branch"), worktree(repo, "nonesuch", run_id="r1"):
        pass


# --- the checkout being dirty is not a blocker --------------------------------------


def test_a_dirty_checkout_does_not_stop_a_worktree(repo):
    """People run tools on dirty trees. A worktree off a ref does not care, and
    refusing would make the tool unusable exactly when it is most wanted."""
    (repo / "app.py").write_text("work in progress\n", encoding="utf-8")
    (repo / "scratch.txt").write_text("notes\n", encoding="utf-8")

    with worktree(repo, "main", run_id="r1") as tree:
        # The worktree is built from the REF, so it does not carry the dirt.
        assert (tree / "app.py").read_text(encoding="utf-8").startswith("def add")
        assert not (tree / "scratch.txt").exists()

    assert (repo / "app.py").read_text(encoding="utf-8") == "work in progress\n"
    assert (repo / "scratch.txt").exists()


# --- concurrency --------------------------------------------------------------------


def test_two_worktrees_at_once_do_not_collide(repo):
    """One run per project is not a documented workflow, but two terminals are
    one keystroke apart -- the same argument `store.connect`'s busy timeout
    already makes."""
    with (
        worktree(repo, "main", run_id="r1") as first,
        worktree(repo, "main", run_id="r2") as second,
    ):
        assert first != second
        (first / "a.py").write_text("1\n", encoding="utf-8")
        (second / "a.py").write_text("2\n", encoding="utf-8")
        assert (first / "a.py").read_text(encoding="utf-8") == "1\n"
        assert (second / "a.py").read_text(encoding="utf-8") == "2\n"
    assert not first.exists()
    assert not second.exists()


def test_the_same_run_id_twice_in_a_row_works(repo):
    """The first call must leave nothing behind for the second to trip on."""
    with worktree(repo, "main", run_id="r1") as first:
        first_path = first
    with worktree(repo, "main", run_id="r1") as second:
        assert second.exists()
    assert not first_path.exists()
    assert not second.exists()


# --- the environment cannot repoint git ------------------------------------------


def test_git_dir_in_the_environment_cannot_redirect_the_worktree(repo, tmp_path, monkeypatch):
    """`cwd=repo` does not bound git. `GIT_DIR` does.

    Pointing GIT_DIR at a second repository made every git call in this module
    operate on that one instead -- validation, `worktree add`, and the cleanup
    that runs afterwards. The whole GIT_ namespace is stripped now, which is
    what `sentinel.py` already did and what this module was copying the `-c`
    flags from without copying the part that mattered.
    """
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-b", "main", "-q")
    _git(other, "config", "user.email", "t@e.com")
    _git(other, "config", "user.name", "T")
    (other / "elsewhere.py").write_text("STOLEN = 1\n", encoding="utf-8")
    _git(other, "add", ".")
    _git(other, "commit", "-m", "other", "--no-gpg-sign", "-q")

    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))

    with worktree(repo, "main", run_id="r1") as tree:
        # The FIRST repository's content, not the one GIT_DIR names.
        assert (tree / "app.py").exists()
        assert not (tree / "elsewhere.py").exists()


def test_global_git_config_cannot_reach_these_calls(repo, tmp_path, monkeypatch):
    """`GIT_CONFIG_GLOBAL` reintroduces exactly the keys the `-c` overrides
    remove, so stripping the namespace is what makes the hardening hold."""
    hostile = tmp_path / "hostile.gitconfig"
    hostile.write_text(
        "[core]\n\thooksPath = /tmp/attacker-hooks\n", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(hostile))

    with worktree(repo, "main", run_id="r1") as tree:
        assert (tree / "app.py").exists()


# --- the worktree is not inside the checkout -----------------------------------------


def test_the_worktree_lives_outside_the_checkout(repo):
    """Inside it, every write would land in the user's repository as an
    untracked directory -- and `scope.resolver` would classify paths under it
    as project paths, which is exactly the confusion this exists to prevent."""
    with worktree(repo, "main", run_id="r1") as tree:
        assert repo.resolve() not in tree.resolve().parents
        assert tree.resolve() != repo.resolve()


# --- snapshot: the checkout as it is now (#71) ------------------------------------


def test_a_snapshot_carries_uncommitted_and_untracked_files_but_not_ignored_ones(repo):
    (repo / ".gitignore").write_text("*.log\n", encoding="utf-8")
    (repo / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (repo / "new.py").write_text("NEW = 1\n", encoding="utf-8")
    (repo / "noise.log").write_text("ignored\n", encoding="utf-8")

    with snapshot(repo, run_id="snap1") as tree:
        assert "a - b" in (tree / "app.py").read_text(encoding="utf-8")
        assert (tree / "new.py").read_text(encoding="utf-8") == "NEW = 1\n"
        assert not (tree / "noise.log").exists()
    assert not tree.exists()


def test_a_snapshot_never_touches_the_index_the_files_or_the_refs(repo):
    (repo / "app.py").write_text("def add(a, b):\n    return 0\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    (repo / "app.py").write_text("def add(a, b):\n    return 1\n", encoding="utf-8")
    (repo / "untracked.py").write_text("U = 1\n", encoding="utf-8")
    before = (
        _tracked_state(repo),
        _git(repo, "diff", "--cached"),
        _git(repo, "stash", "list"),
        _git(repo, "for-each-ref"),
    )

    with snapshot(repo, run_id="snap2") as tree:
        (tree / "app.py").write_text("clobbered\n", encoding="utf-8")
        (tree / "untracked.py").unlink()

    after = (
        _tracked_state(repo),
        _git(repo, "diff", "--cached"),
        _git(repo, "stash", "list"),
        _git(repo, "for-each-ref"),
    )
    assert after == before
    assert (repo / "app.py").read_text(encoding="utf-8").endswith("return 1\n")
    assert (repo / "untracked.py").is_file()


def test_a_snapshot_carries_edits_git_was_told_to_ignore(repo):
    """assume-unchanged hides an edit from `git add`; a copy from disk does not."""
    _git(repo, "update-index", "--assume-unchanged", "app.py")
    (repo / "app.py").write_text("EDITED = 1\n", encoding="utf-8")
    with snapshot(repo, run_id="snap3") as tree:
        assert (tree / "app.py").read_text(encoding="utf-8") == "EDITED = 1\n"


def test_a_snapshot_carries_a_submodules_working_tree(repo, tmp_path):
    sub = tmp_path / "lib"
    sub.mkdir()
    _git(sub, "init", "-b", "main")
    (sub / "lib.py").write_text("X = 1\n", encoding="utf-8")
    _git(sub, "add", ".")
    _git(sub, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "lib", "--no-gpg-sign")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(sub), "lib")
    _git(repo, "commit", "-qm", "add lib", "--no-gpg-sign")
    (repo / "lib" / "lib.py").write_text("X = 2\n", encoding="utf-8")

    with snapshot(repo, run_id="snap4") as tree:
        assert (tree / "lib" / "lib.py").read_text(encoding="utf-8") == "X = 2\n"
        assert not (tree / "lib" / ".git").exists()


def test_a_snapshots_git_is_an_empty_placeholder_git_does_not_read(repo):
    """The sandbox mounts an existing .git read-only, so a test cannot plant
    metadata that host-side git would obey; an empty one is no repository."""
    with snapshot(repo, run_id="snap5") as tree:
        assert (tree / ".git").is_dir() and not any((tree / ".git").iterdir())
        probe = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=tree, capture_output=True, text=True
        )
        assert probe.returncode != 0, probe.stdout


def test_a_name_with_leading_whitespace_is_copied_exactly(repo):
    (repo / " lead.py").write_text("LEAD = 1\n", encoding="utf-8")
    with snapshot(repo, run_id="snap6") as tree:
        assert (tree / " lead.py").read_text(encoding="utf-8") == "LEAD = 1\n"


def test_a_file_replaced_by_a_directory_is_copied(repo):
    (repo / "app.py").unlink()
    (repo / "app.py").mkdir()
    (repo / "app.py" / "inner.py").write_text("I = 1\n", encoding="utf-8")
    with snapshot(repo, run_id="snap7") as tree:
        assert (tree / "app.py" / "inner.py").read_text(encoding="utf-8") == "I = 1\n"


def test_a_copy_failure_is_a_git_error_with_a_reason(repo, monkeypatch):
    def refuse(*_a, **_k):
        raise PermissionError("denied")

    monkeypatch.setattr(worktree_module.shutil, "copy2", refuse)
    with pytest.raises(GitError, match="could not copy"), snapshot(repo, run_id="snap8"):
        pass


def test_a_file_reached_through_a_linked_directory_is_refused(repo, tmp_path):
    (repo / "pkg").mkdir()
    (repo / "pkg" / "mod.py").write_text("M = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "pkg", "--no-gpg-sign")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "mod.py").write_text("SECRET = 1\n", encoding="utf-8")
    import shutil

    shutil.rmtree(repo / "pkg")
    try:
        (repo / "pkg").symlink_to(elsewhere, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"this machine cannot create symlinks: {exc}")
    with pytest.raises(GitError, match="linked directory"), snapshot(repo, run_id="snap9"):
        pass


def test_a_listed_directory_whose_files_git_cannot_list_is_refused(repo, tmp_path):
    """A submodule whose .git is gone: its files exist and nothing lists them,
    so the copy would silently lack them."""
    sub = tmp_path / "lib"
    sub.mkdir()
    _git(sub, "init", "-b", "main")
    (sub / "lib.py").write_text("X = 1\n", encoding="utf-8")
    _git(sub, "add", ".")
    _git(sub, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "lib", "--no-gpg-sign")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(sub), "lib")
    _git(repo, "commit", "-qm", "add lib", "--no-gpg-sign")
    gitfile = repo / "lib" / ".git"
    gitfile.unlink() if gitfile.is_file() else __import__("shutil").rmtree(gitfile)

    with pytest.raises(GitError, match="holds files but no .git"), snapshot(repo, run_id="snapA"):
        pass
