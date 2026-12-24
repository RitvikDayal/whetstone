"""Preflight. Every declared command is executed, not merely read.

A config that says `test: pytest` proves nothing. `doctor` is the difference
between 'configured correctly' and 'ran correctly', and the predecessor lost
days to that distinction.

On shell=True: these commands come from the user's own config, authored by a
human, and need `&&`, pipes, and PATH resolution to be usable. Model-authored
commands are a different category entirely and get exact-match allowlisting in
M1's policy gate. Do not conflate the two.

Scope of `tests/unit/test_invariants.py`'s merge/push/deploy guard: that test
is a static scan of source TEXT, proving Whetstone's own code contains no
literal invocation of the handful of merge, push, and deploy commands it
names (see that file for the exact list). It cannot see through `shell=True`
into a string that only exists at runtime, so a whetstone.yaml `test:` (or
`build:`, `lint:`, ...) entry built from one of those same words still runs
here, and the guard stays green -- that is the intended boundary, not a gap
the guard failed to catch.

What that boundary actually is, stated carefully because it used to be stated
wrongly here. Authorship is the boundary for the COMMAND STRING: a human's own
config is theirs to write and run, and a model-authored command is a different
category that gets exact-match allowlisting in M1's policy gate instead of
running free-form. Authorship is NOT the boundary for what gets EXECUTED,
because a command string does not name a program -- it names a lookup, and the
lookup is decided by the working directory.

`shell=True` with `cwd=project_root` means cmd.exe resolves the current
directory before PATH. Measured: `git --version` and `npm --version`, run
through this function with a `git.bat` and an `npm.bat` sitting in the project
root, printed `HIJACKED-GIT-VIA-BAT` and `HIJACKED-NPM-VIA-BAT` -- the repo's
files beat `git.EXE` on PATH. Windows ships a mitigation,
`NoDefaultCurrentDirectoryInExePath`, and it was unset at both Machine and User
scope on the machine this was measured on, which is the default. So a human
writing `test: pytest` means their pytest; in a cloned repo that also contains
`pytest.bat` they get the repo's code, and no amount of authorship on the
config side changes that. The real boundary is WHO CONTROLS THE WORKING
DIRECTORY. For `whetstone init` that is whoever wrote the repository, which is
not necessarily the person running it -- see `initialize/wizard.py`, which says
so out loud before it runs anything.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from ._subprocess import run_argv, run_shell
from .config.model import WhetstoneConfig
from .errors import UnsafeStatePathError
from .paths import assert_not_cloud_synced
from .sandbox import availability, run_sandboxed

# `dev` is deliberately absent: it starts a long-running server and doctor must
# not launch one. M2's browser lens verifies it by booting it with a readiness
# probe and a timeout.
_VERIFIABLE_COMMANDS = ("install", "test", "lint", "build")

_TIMEOUTS = {"install": 600, "test": 900, "lint": 300, "build": 900}


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str
    skipped: bool = False


def run_command(
    label: str, command: str, cwd: Path, timeout: int, image: str | None = None
) -> CheckResult:
    """Run *command* through the shell and report what its exit code says.

    What a pass here proves, exactly: a process was started from *command* in
    *cwd* and the thing this call spawned exited 0. That is strictly more than
    reading the config, which is the whole reason doctor exists -- and it is
    less than "the command did its job", in two ways worth naming because both
    have been measured rather than imagined.

    A WRAPPER CAN LIE ABOUT ITS CHILD. Only `returncode` is inspected, so any
    shim on PATH that fails to propagate its child's exit code turns a failure
    into a verified pass. pyenv-win's `pip.bat` ends in `call pyenv rehash`,
    which overwrites ERRORLEVEL with rehash's: measured in a directory that is
    not a Python project, the shim exited 0 (`ERROR: ... neither 'setup.py' nor
    'pyproject.toml' found.` on its output) while `pyenv exec pip install -e .`
    underneath it exited 1, and this function returned
    `ok=True, "\\`pip install -e .\\` exited 0."`. `initialize/detect.py` no
    longer generates a bare `pip` for that reason, but a user may write one, and
    nothing here can tell a lying wrapper from an honest success.

    A TOOL CAN EXIT 0 HAVING CHECKED NOTHING. `ruff check .` exits 0 on a
    directory with no Python files in it. Recognising a vacuous pass needs
    per-tool knowledge M0 does not have; see `initialize/detect.py`.

    Uses Popen with a bounded reap (`._subprocess.kill_and_reap`/`new_group`)
    rather than `subprocess.run(timeout=...)`. That helper's own timeout
    handling kills only the direct child and then, on Windows, calls
    `communicate()` a SECOND time with no timeout at all to collect the rest
    of the output -- and that call hangs forever if a grandchild the command
    spawned still holds the stdout/stderr pipes open. `pytest` and `npm test`
    both routinely spawn children, so this is the ordinary case, not an
    exotic one. `lenses/hygiene/detectors/deps.py` hit and fixed the identical
    defect running pip-audit under a timeout; `_subprocess.py` is that fix,
    shared by both call sites.

    Not a `with subprocess.Popen(...)`: its `__exit__` ends in an unbounded
    `wait()` that undid the bound above. `_subprocess.py`'s docstring carries
    the measurement; `close_pipes` in the `finally` keeps the guarantee the
    context manager was there for.
    """
    # With an image, where reproductions and fix verification run it: the
    # host may not have the test runner at all (a pipx install has no pytest),
    # and passing or failing there says nothing about the sandbox.
    if image:
        result = run_sandboxed(command, cwd, image, timeout)
    else:
        result = run_shell(command, cwd, timeout)
    where = f" in the sandbox image {image!r}" if image else ""
    if result.timed_out:
        return CheckResult(
            name=f"command: {label}",
            ok=False,
            detail=f"`{command}` timed out after {timeout}s{where}.",
        )
    if result.returncode == 0:
        return CheckResult(f"command: {label}", True, f"`{command}` exited 0{where}.")

    tail = (result.stderr or result.stdout or "").strip().splitlines()[-5:]
    return CheckResult(
        name=f"command: {label}",
        ok=False,
        detail=f"`{command}` exited {result.returncode}{where}. " + " ".join(tail),
    )


def run_doctor(
    cfg: WhetstoneConfig,
    project_root: Path,
    state_root: Path,
    *,
    execute_commands: bool = True,
) -> list[CheckResult]:
    """Every check. With `execute_commands=False`, every check that is safe.

    WHO ASKS FOR FALSE, AND WHY. The control plane. Everything this module
    executes runs through `run_shell` with `shell=True` and `cwd=project_root`,
    and the module docstring above records the measured consequence: a `git.bat`
    in the repository beats `git.EXE` on PATH. `install` and `build` also WRITE
    into the project -- node_modules, lockfiles, virtualenvs, build output.
    Reaching that down an HTTP route makes a single credential the only thing
    between any page in the user's browser and code execution in their
    repository, and the control plane's own invariant says it does not write
    into the project.

    THE SKIPPED CHECKS SAY SO LOUDLY, which is the difference between this and
    the defect this project keeps paying for. A check that quietly does not run
    is a green tick over nothing; these report `skipped` and name `whetstone
    doctor` as the thing that would actually verify them. The CLI still passes
    True and still executes everything -- the command surface is unchanged.
    """
    results: list[CheckResult] = [
        _check_git(project_root),
        _check_state_path(state_root),
        _check_model(cfg),
        _check_sandbox(cfg, project_root),
    ]

    for label in _VERIFIABLE_COMMANDS:
        command = getattr(cfg.environment.commands, label)
        if not command:
            results.append(
                CheckResult(
                    f"command: {label}", True, "not declared; nothing to verify.", True
                )
            )
            continue
        if not execute_commands:
            results.append(
                CheckResult(
                    f"command: {label}",
                    True,
                    (
                        f"declared as `{command}`; NOT RUN here. Verifying it "
                        "means executing it in the project, which this surface "
                        "does not do. Run `whetstone doctor` to verify it."
                    ),
                    True,
                )
            )
            continue
        results.append(
            run_command(
                label,
                command,
                project_root,
                _TIMEOUTS[label],
                _sandbox_image(cfg) if label == "test" else None,
            )
        )

    dev = cfg.environment.commands.dev
    results.append(
        CheckResult(
            "command: dev",
            True,
            (
                f"declared as `{dev}`; not launched by doctor (long-running)."
                if dev
                else "not declared; nothing to verify."
            ),
            True,
        )
    )
    return results


def _check_git(project_root: Path) -> CheckResult:
    if shutil.which("git") is None:
        return CheckResult("git", False, "git is not on PATH.")
    if not (project_root / ".git").exists():
        return CheckResult("git", False, f"{project_root} is not a git repository.")
    return CheckResult("git", True, "repository detected.")


# Lenses that call a model. Named here rather than asked of the pack, because
# doctor must answer before any pack is loaded.
_MODEL_LENSES = ("code-defects", "rendered-ui")


def _enabled(cfg: WhetstoneConfig, name: str) -> bool:
    lens = cfg.lenses.get(name)
    return lens is not None and lens.enabled


def _check_model(cfg: WhetstoneConfig) -> CheckResult:
    using = [name for name in _MODEL_LENSES if _enabled(cfg, name)]
    if not using:
        return CheckResult("model", True, "no model-driven lens is enabled.", True)
    name = cfg.model.provider or "claude-cli"
    if name != "claude-cli":
        from .provider.registry import ProviderError, get_provider

        try:
            get_provider(name)
        except ProviderError as exc:
            return CheckResult("model", False, str(exc))
        return CheckResult("model", True, f"provider {name!r} is installed.")
    found = shutil.which("claude")
    if found is None:
        return CheckResult(
            "model",
            False,
            f"{', '.join(using)} drive the `claude` CLI, which is not on PATH. "
            "Install Claude Code and sign in: "
            "https://docs.anthropic.com/en/docs/claude-code",
        )
    return CheckResult("model", True, f"`claude` found at {found}.")


def _sandbox_image(cfg: WhetstoneConfig) -> str | None:
    """The image the test command really runs in, when one is usable."""
    if not _enabled(cfg, "code-defects"):
        return None
    image = cfg.lenses["code-defects"].options.get("sandbox_image")
    if not isinstance(image, str) or availability(image) is not None:
        return None
    probe = run_argv(["docker", "image", "inspect", image], cwd=Path.cwd(), timeout=60)
    return image if probe.returncode == 0 else None


def _check_sandbox(cfg: WhetstoneConfig, project_root: Path) -> CheckResult:
    """Whether reproductions can run: Docker answers AND the image exists.

    `sandbox.availability` checks the daemon, not the image -- a missing image
    surfaced only as a container that would not start, mid-run, after the hunt
    had been paid for.
    """
    if not _enabled(cfg, "code-defects"):
        return CheckResult("sandbox", True, "code-defects is not enabled.", True)
    image = cfg.lenses["code-defects"].options.get("sandbox_image")
    blocked = availability(image if isinstance(image, str) else None)
    if blocked is not None:
        return CheckResult("sandbox", False, blocked.reason)
    probe = run_argv(["docker", "image", "inspect", str(image)], cwd=project_root, timeout=60)
    if probe.timed_out:
        return CheckResult("sandbox", False, f"`docker image inspect {image}` timed out.")
    if probe.returncode != 0 and "no such image" not in (probe.stderr or "").lower():
        detail = (probe.stderr or probe.stdout or "").strip()[-300:]
        return CheckResult("sandbox", False, f"could not inspect {image!r}: {detail}")
    if probe.returncode != 0:
        return CheckResult(
            "sandbox",
            False,
            f"Docker is running, but the image {image!r} does not exist. Build an "
            "image that can run your test command with no network, and tag it "
            f"{image!r}.",
        )
    return CheckResult("sandbox", True, f"Docker is running and {image!r} exists.")


def _check_state_path(state_root: Path) -> CheckResult:
    try:
        assert_not_cloud_synced(state_root)
    except UnsafeStatePathError as exc:
        return CheckResult("state path", False, str(exc))
    return CheckResult("state path", True, f"{state_root} is local.")
