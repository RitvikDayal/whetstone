import base64
import contextlib
import subprocess
import sys
import time

from whetstone import _subprocess
from whetstone.config.model import (
    CommandsConfig,
    EnvironmentConfig,
    ProjectConfig,
    WhetstoneConfig,
)
from whetstone.doctor import run_command, run_doctor


def _cfg(**commands) -> WhetstoneConfig:
    return WhetstoneConfig(
        project=ProjectConfig(name="demo"),
        environment=EnvironmentConfig(commands=CommandsConfig(**commands)),
    )


def test_successful_command_passes(tmp_path):
    result = run_command("probe", f'"{sys.executable}" -c "pass"', tmp_path, 30)
    assert result.ok is True
    assert result.skipped is False


def test_failing_command_fails_with_output(tmp_path):
    """The assertion here used to be `"boom" in detail or "3" in detail`, and
    `detail` opens with the command string itself -- which contains the literal
    `boom` and the literal `3`. Both operands were satisfied by the echo before
    the implementation contributed anything. Deleting the `tail` computation in
    `run_command` left it green. Assert against the detail with the echoed
    command removed, so only what the implementation ADDED can satisfy it."""
    command = (
        f'"{sys.executable}" -c "import sys; sys.stderr.write(\'kaboom\'); sys.exit(3)"'
    )
    result = run_command("probe", command, tmp_path, 30)
    assert result.ok is False
    reported = result.detail.replace(f"`{command}`", "")
    assert "exited 3" in reported, result.detail
    assert "kaboom" in reported, result.detail


def test_timeout_is_a_failure_not_a_hang(tmp_path):
    result = run_command(
        "probe", f'"{sys.executable}" -c "import time; time.sleep(5)"', tmp_path, 1
    )
    assert result.ok is False
    assert "timed out" in result.detail.lower()


def test_timeout_is_bounded_when_a_grandchild_holds_the_pipe(tmp_path):
    """`subprocess.run(timeout=...)` kills the direct child then, on Windows,
    calls `communicate()` a second time with no timeout at all to gather the
    rest -- and that call hangs forever if a grandchild the command spawned
    still holds the stdout/stderr pipes open. `pytest` and `npm test` both
    routinely spawn children. Measured against a naive implementation, a 1s
    timeout was still running the grandchild at 30s+."""
    script = tmp_path / "spawn_and_hang.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    started = time.monotonic()
    result = run_command("probe", f'"{sys.executable}" "{script}"', tmp_path, 1)
    elapsed = time.monotonic() - started

    assert result.ok is False
    assert "timed out" in result.detail.lower()
    assert elapsed < 20, f"timeout did not bound the run: {elapsed:.1f}s"


def test_the_bound_still_holds_when_the_kill_does_not_take(tmp_path, monkeypatch):
    """The one case `REAP_SECONDS` exists for, measured end to end.

    `kill_and_reap` is bounded, and that was never the question. The question is
    whether `run_command` is, and it was not: the timeout branch RETURNS from
    inside `with subprocess.Popen(...)`, so `exc_type is None` and
    `Popen.__exit__` takes its ordinary path, which ends in a bare unbounded
    `self.wait()`. CPython 3.11 special-cases only KeyboardInterrupt there.

    Measured against the `with` form, kill neutered, timeout=2s,
    REAP_SECONDS=15, child sleeping 90s:

        t+ 0.0s  run_command ENTER
        t+ 2.0s  kill_and_reap ENTER
        t+17.0s  kill_and_reap EXIT     <- bounded exactly as designed
        t+90.1s  run_command RETURNED   <- Popen.__exit__'s bare self.wait()

    Neutering the kill is the point: a kill that takes hides the defect
    completely, because the child is already dead by the time __exit__ waits
    for it. That is why every existing timeout test passed over this.
    """
    spawned: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    class _RecordingPopen(real_popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            spawned.append(self)

    monkeypatch.setattr(subprocess, "Popen", _RecordingPopen)

    def _reap_without_killing(proc):
        # kill_tree replaced by a no-op. Everything else kill_and_reap does is
        # kept, including its bound, so what this measures is the caller.
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.communicate(timeout=2)

    monkeypatch.setattr(_subprocess, "kill_and_reap", _reap_without_killing)

    started = time.monotonic()
    try:
        result = run_command(
            "probe", f'"{sys.executable}" -c "import time; time.sleep(60)"', tmp_path, 1
        )
        elapsed = time.monotonic() - started
    finally:
        # A failure here must not leave a 60s sleeper behind.
        for proc in spawned:
            with contextlib.suppress(OSError, ValueError):
                proc.kill()

    assert result.ok is False
    assert "timed out" in result.detail.lower()
    assert elapsed < 20, (
        "run_command outlived its own bound; the unbounded wait is back: "
        f"{elapsed:.1f}s"
    )


def test_a_successful_command_leaves_no_open_pipes(tmp_path, monkeypatch):
    """Dropping the context manager must not drop the guarantee it was adopted
    for. `communicate()` closes the pipes on the ordinary path; this pins that
    the ordinary path still ends with them closed."""
    spawned: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    class _RecordingPopen(real_popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            spawned.append(self)

    monkeypatch.setattr(subprocess, "Popen", _RecordingPopen)

    result = run_command("probe", f'"{sys.executable}" -c "pass"', tmp_path, 30)

    assert result.ok is True
    assert spawned, "run_command did not spawn a process"
    proc = spawned[0]
    assert proc.stdout.closed and proc.stderr.closed
    assert proc.poll() is not None, "the child was left unreaped"


def _recording_reap(monkeypatch) -> list[bool]:
    """Wrap the real `kill_and_reap` so a test can see its drain-completed flag.

    The pipes are closed if and only if that drain completed -- see
    `_subprocess.kill_and_reap`. `run_command` discards the flag, so a test
    asserting closure unconditionally is really asserting that the kill won a
    race, and passes or fails on machine speed. Pinning the flag makes the
    branch explicit and makes a drain failure report itself. Wrapping rather
    than faking: the real kill, drain and `close_pipes` all still run.
    """
    drained: list[bool] = []
    # Bound BEFORE the patch, or the wrapper calls itself.
    real_kill_and_reap = _subprocess.kill_and_reap

    def _wrapper(proc):
        result = real_kill_and_reap(proc)
        drained.append(result)
        return result

    # Patched on `_subprocess`, not on `doctor`. The execution moved into
    # `_subprocess.run_shell` so the reproduce stage could read the exit code
    # and the output that `CheckResult` cannot carry; `doctor.run_command` is
    # now a view over it. Patching the old name silently stopped wrapping
    # anything, which is why these three tests failed loudly rather than
    # passing over a `kill_and_reap` nobody was watching.
    monkeypatch.setattr(_subprocess, "kill_and_reap", _wrapper)
    return drained


def test_a_timed_out_command_leaves_no_open_pipes(tmp_path, monkeypatch):
    """Same guarantee on the path that does not go through communicate()'s own
    cleanup -- and it is a CONDITIONAL guarantee: closed if and only if the
    bounded drain completed. The command spawns no grandchild, so nothing but
    the direct child holds the write end and the drain is deterministic; the
    flag is asserted anyway so the day that stops being true this fails on the
    premise rather than flaking on the conclusion."""
    spawned: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    class _RecordingPopen(real_popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            spawned.append(self)

    monkeypatch.setattr(subprocess, "Popen", _RecordingPopen)
    drained = _recording_reap(monkeypatch)

    result = run_command(
        "probe", f'"{sys.executable}" -c "import time; time.sleep(30)"', tmp_path, 1
    )

    assert result.ok is False
    assert drained == [True], f"the drain did not complete ({drained})"
    proc = spawned[0]
    assert proc.stdout.closed and proc.stderr.closed


def test_an_interrupt_kills_the_command_and_closes_the_pipes(tmp_path, monkeypatch):
    """Ctrl-C mid-command must not leave it, or anything it spawned, running.

    Closure is conditional on the bounded drain completing, same as the timeout
    test above; no grandchild here, so the drain is deterministic, and the flag
    is asserted so it cannot quietly stop being.
    """
    spawned: list[subprocess.Popen] = []
    interrupted: list[bool] = []
    real_popen = subprocess.Popen

    class _InterruptingPopen(real_popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            spawned.append(self)

        def communicate(self, *args, **kwargs):
            # First read only: kill_tree runs taskkill through this same
            # patched name on Windows.
            if not interrupted:
                interrupted.append(True)
                raise KeyboardInterrupt
            return super().communicate(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", _InterruptingPopen)
    drained = _recording_reap(monkeypatch)

    try:
        try:
            run_command(
                "probe",
                f'"{sys.executable}" -c "import time; time.sleep(60)"',
                tmp_path,
                30,
            )
        except KeyboardInterrupt:
            pass
        else:
            raise AssertionError("the interrupt did not reach the caller")

        proc = spawned[0]
        assert proc.poll() is not None, "the command survived the interrupt"
        assert drained == [True], f"the drain did not complete ({drained})"
        assert proc.stdout.closed and proc.stderr.closed
    finally:
        for proc in spawned:
            with contextlib.suppress(OSError, ValueError):
                proc.kill()


def test_undeclared_commands_are_skipped_not_failed(tmp_path):
    results = run_doctor(_cfg(), tmp_path, tmp_path)
    by_name = {r.name: r for r in results}
    assert by_name["command: test"].skipped is True
    assert by_name["command: test"].ok is True


def test_declared_commands_are_actually_executed(tmp_path):
    cfg = _cfg(test=f'"{sys.executable}" -c "pass"')
    results = run_doctor(cfg, tmp_path, tmp_path)
    by_name = {r.name: r for r in results}
    assert by_name["command: test"].ok is True
    assert by_name["command: test"].skipped is False


def test_dev_command_is_not_executed(tmp_path, monkeypatch):
    """`dev` starts a long-running server; doctor must not launch it.

    `skipped is True` alone does not say that. A `run_doctor` that launched the
    command and then still reported `skipped=True` passed it; the only thing
    catching a real launch was the 600-second sleep turning the suite into a
    hang, which is a timing accident and not an assertion. Record the spawns.
    `run_doctor` reaches no other subprocess on this config -- the git check
    uses `shutil.which` and a `.exists()` -- so any spawn at all is `dev`.
    """
    spawned: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    class _RecordingPopen(real_popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            spawned.append(self)

    monkeypatch.setattr(subprocess, "Popen", _RecordingPopen)

    cfg = _cfg(dev=f'"{sys.executable}" -c "import time; time.sleep(600)"')
    results = run_doctor(cfg, tmp_path, tmp_path)
    by_name = {r.name: r for r in results}
    assert by_name["command: dev"].skipped is True
    assert not spawned, "doctor launched a process for a config declaring only `dev`"


def test_state_path_check_is_present(tmp_path):
    results = run_doctor(_cfg(), tmp_path, tmp_path)
    assert any(r.name == "state path" for r in results)


# --- execute_commands=False: the surface that must not run the project ------


def _marker(tmp_path):
    """A command whose only job is to prove whether it ran.

    The path is BASE64-ENCODED into the program rather than interpolated as a
    string literal. `run_shell` uses `shell=True`, so this string is parsed
    twice -- once by the shell, once by Python -- and a Windows `tmp_path` is
    full of backslashes. A raw literal survives those but not a quote or a
    trailing separator in somebody's TMPDIR, and a fixture that breaks on the
    environment rather than on the code is a failure nobody can read. Base64 is
    plain ASCII with no metacharacter for either parser.
    """
    proof = tmp_path / "it-ran.txt"
    encoded = base64.b64encode(str(proof).encode("utf-8")).decode("ascii")
    program = (
        "import base64;"
        f"open(base64.b64decode('{encoded}').decode(),'w').write('x')"
    )
    return proof, f'"{sys.executable}" -c "{program}"'


def test_execute_commands_false_does_not_execute_the_command(tmp_path):
    """MEASURED BY A SIDE EFFECT, not by reading the returned text.

    A test that only checks the wording passes against an implementation that
    runs the command and then reports "not run", which is the worst of both.
    The command writes a file; the file must not exist.
    """
    proof, command = _marker(tmp_path)

    results = run_doctor(
        _cfg(test=command), tmp_path, tmp_path, execute_commands=False
    )

    assert not proof.exists(), "the command was executed by a surface that must not"
    (row,) = [r for r in results if r.name == "command: test"]
    assert row.skipped is True


def test_the_default_still_executes(tmp_path):
    """The CLI is unchanged. Without this the guard above could be vacuous --
    an implementation that never runs anything passes it trivially."""
    proof, command = _marker(tmp_path)

    run_doctor(_cfg(test=command), tmp_path, tmp_path)

    assert proof.exists(), "the default must still verify by execution"


def test_a_check_that_was_not_run_says_so_and_says_where_to_run_it(tmp_path):
    """A skip that does not name its remedy is the check quietly not running."""
    results = run_doctor(
        _cfg(test="pytest -q"), tmp_path, tmp_path, execute_commands=False
    )

    (row,) = [r for r in results if r.name == "command: test"]
    assert "NOT RUN" in row.detail
    assert "pytest -q" in row.detail
    assert "whetstone doctor" in row.detail


def test_the_checks_that_execute_nothing_still_run(tmp_path):
    """git and the state path are reads. Dropping them would leave the setup
    surface with nothing at all to say."""
    names = {
        r.name
        for r in run_doctor(_cfg(), tmp_path, tmp_path, execute_commands=False)
    }
    assert {"git", "state path"} <= names


def _model_cfg(**options) -> WhetstoneConfig:
    from whetstone.config.model import LensConfig

    return WhetstoneConfig(
        project=ProjectConfig(name="demo"),
        lenses={"code-defects": LensConfig(options=options)},
    )


def _by_name(results, name):
    (match,) = [r for r in results if r.name == name]
    return match


def test_no_model_lens_means_the_model_and_sandbox_checks_are_skipped(tmp_path):
    results = run_doctor(_cfg(), tmp_path, tmp_path)
    assert _by_name(results, "model").skipped
    assert _by_name(results, "sandbox").skipped


def test_a_missing_claude_cli_fails_and_says_what_to_install(tmp_path, monkeypatch):
    import whetstone.doctor as doctor

    monkeypatch.setattr(doctor.shutil, "which", lambda name: None if name == "claude" else "x")
    result = _by_name(run_doctor(_model_cfg(), tmp_path, tmp_path), "model")
    assert not result.ok and "Claude Code" in result.detail


def test_no_sandbox_image_fails_before_any_run_is_paid_for(tmp_path):
    result = _by_name(run_doctor(_model_cfg(), tmp_path, tmp_path), "sandbox")
    assert not result.ok and "sandbox image" in result.detail


def test_a_sandbox_image_that_does_not_exist_fails(tmp_path, monkeypatch):
    import whetstone.doctor as doctor
    from whetstone._subprocess import ShellResult

    monkeypatch.setattr(doctor, "availability", lambda image: None)
    monkeypatch.setattr(
        doctor, "run_argv", lambda *a, **k: ShellResult(1, "", "No such image", False)
    )
    result = _by_name(run_doctor(_model_cfg(sandbox_image="nope:1"), tmp_path, tmp_path), "sandbox")
    assert not result.ok and "does not exist" in result.detail


def test_a_non_claude_provider_does_not_need_the_claude_cli(tmp_path, monkeypatch):
    """The check ignored `model.provider`, so a plugin user without `claude`
    on PATH was told doctor failed for a CLI their lenses never call."""
    import whetstone.doctor as doctor
    from whetstone.provider import registry

    cfg = _model_cfg(sandbox_image="img")
    cfg = cfg.model_copy(update={"model": cfg.model.model_copy(update={"provider": "other"})})
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    monkeypatch.setattr(registry, "get_provider", lambda name: object())

    assert doctor._check_model(cfg).ok

    def missing(name):
        raise registry.ProviderError(f"no provider named {name!r}.")

    monkeypatch.setattr(registry, "get_provider", missing)
    result = doctor._check_model(cfg)
    assert not result.ok and "other" in result.detail


def test_the_test_command_is_checked_where_it_runs_in_the_sandbox(tmp_path, monkeypatch):
    """`whetstone demo` installed with pipx: the host had no pytest, so doctor
    failed the test command, which only ever runs in the sandbox image."""
    import whetstone.doctor as doctor
    from whetstone._subprocess import ShellResult

    ran: list[tuple[str, str]] = []

    def sandboxed(command, cwd, image, timeout):
        ran.append((command, image))
        return ShellResult(returncode=0, stdout="", stderr="", timed_out=False)

    def host(*_a, **_k):
        raise AssertionError("ran on the host")

    monkeypatch.setattr(doctor, "_sandbox_image", lambda cfg: "img:1")
    monkeypatch.setattr(doctor, "run_sandboxed", sandboxed)
    monkeypatch.setattr(doctor, "run_shell", host)

    cfg = _cfg(test="python -m pytest -q")
    results = run_doctor(cfg, tmp_path, tmp_path)

    assert ran == [("python -m pytest -q", "img:1")]
    check = _by_name(results, "command: test")
    assert check.ok and "sandbox image 'img:1'" in check.detail
