"""The command surface: exit codes, escaping, and error-not-traceback behaviour."""

from __future__ import annotations

import ast
import contextlib
import importlib.metadata
import io
import re
import subprocess
import sys
import textwrap
import tokenize
import traceback
from pathlib import Path

import pytest
from pydantic import BaseModel, SecretStr
from typer.testing import CliRunner

import whetstone
from whetstone.cli import app
from whetstone.errors import WhetstoneError

runner = CliRunner()


def _write_config(root: Path) -> None:
    """A minimal, loadable config with state kept inside *root*.

    `state_dir` is relative on purpose so these tests never touch the real
    `~/.whetstone`, and no lenses are declared so `run` needs no git repo:
    `execute_run` only resolves files for a file-scoped lens.

    NOTE: no `lenses:` key is exactly the shape that used to make `run` report
    a clean project having examined nothing, so this fixture modelled the
    defect. It is kept -- the tests below either never reach a real
    `execute_run` or monkeypatch it -- and
    `test_run_exits_non_zero_when_no_lens_ran` now pins what this shape
    produces, so the fixture cannot go back to being silent unnoticed.
    """
    (root / "whetstone.yaml").write_text(
        "version: 1\nproject:\n  name: demo\nstate_dir: .whetstone-state\n",
        encoding="utf-8",
    )


def test_the_declared_entry_point_resolves():
    """Reads the target out of pyproject's metadata rather than restating it."""
    (entry,) = [
        e
        for e in importlib.metadata.entry_points(group="console_scripts")
        if e.name == "whetstone"
    ]
    assert entry.load() is app


def test_version_command():
    """THE WHOLE LINE, not a substring of it. `re.search` for a numeric shape
    passes on any output that merely CONTAINS one, so a command that printed a
    banner, a warning, or two versions would have satisfied it -- and `\d`
    accepts Unicode decimal digits besides, the same hole this file's sibling
    carried in its own validator."""
    from whetstone import __version__

    result = runner.invoke(app, ["version"])

    assert result.exit_code == 0
    assert _flattened(result.stdout) == f"whetstone {__version__}", result.stdout


def test_python_dash_m_runs_the_same_app():
    """`python -m whetstone` died with `No module named whetstone.__main__`.

    Really launched, not imported: __main__ only runs under -m, so importing it
    would prove nothing about the path that was broken. Uses the `version`
    command rather than a `--version` flag: the real CLI exposes version only
    as a command (see the interface list in task-11-brief.md).
    """
    result = subprocess.run(
        [sys.executable, "-m", "whetstone", "version"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert whetstone.__version__ in result.stdout


def test_bare_invocation_shows_help_and_exits_zero():
    """Running the tool with no arguments is how someone finds out what it
    does, not a usage error.

    Typer/Click's default for a multi-command app with no callback is
    `no_args_is_help` short-circuiting inside `parse_args` before any callback
    runs, printing 'Missing command.' and exiting 2 -- the usage-error code,
    measured directly against this Typer version. `cli.py`'s callback
    overrides that so a bare invocation reads as informative, matching the
    placeholder module's documented rationale (see git history), not as a
    mistake.
    """
    result = runner.invoke(app, [])
    assert "whetstone" in result.output.lower()
    assert "init" in result.output
    assert result.exit_code == 0


def test_run_without_config_exits_nonzero_with_guidance(tmp_path):
    result = runner.invoke(app, ["run", "--path", str(tmp_path)])
    assert result.exit_code != 0
    assert "whetstone init" in result.stdout


@pytest.mark.parametrize("command", ["doctor", "run", "findings", "report"])
def test_every_command_reports_a_missing_config_by_name_not_a_traceback(
    command, tmp_path
):
    """Every command that reads config funnels through the same loader
    (`cli._load`), and a missing config must read as ConfigError's own
    message, never a bare traceback."""
    result = runner.invoke(app, [command, "--path", str(tmp_path)])
    assert result.exit_code != 0
    assert "Traceback" not in result.stdout
    assert "whetstone init" in result.stdout


def test_no_merge_or_deploy_command_is_registered():
    """The help *text* says 'never merges'. No *command* may be named either.

    `names` empty (an unregistered app, or a walk over the wrong attribute
    after a Typer upgrade) satisfies the exclusion below for free, so the
    known command surface is asserted present first -- the scan has to have
    looked at something before its silence means anything.
    """
    names = {command.name or command.callback.__name__ for command in app.registered_commands}
    expected = {"version", "init", "doctor", "run", "findings", "report"}
    assert expected <= names, f"expected commands missing from {names}"
    assert not {name for name in names if "merge" in name or "deploy" in name}


def test_source_contains_no_merge_or_push_invocation():
    """Invariant, asserted mechanically: Whetstone cannot merge or deploy.

    This test file names the forbidden strings itself, so it excludes itself
    from the scan rather than trying to reason about surrounding context.

    The file list is bound and its size asserted before the offender scan: a
    directory move or packaging change that made `src.rglob("*.py")` come up
    empty would otherwise leave `offenders == []` trivially true and this
    invariant silently stops running.
    """
    forbidden = ("git merge", "git push", "gh pr merge", "kubectl apply")
    src = Path(__file__).resolve().parents[2] / "src" / "whetstone"
    files = sorted(src.rglob("*.py"))
    assert len(files) >= 5, f"only found {files}; the scan is not reaching src/"
    offenders = [
        f"{path}: {needle}"
        for path in files
        for needle in forbidden
        if needle in path.read_text(encoding="utf-8")
    ]
    assert offenders == [], offenders


# Two literals in src/ are regex character classes over the surrogate range,
# used to CONTAIN text that cannot be stored -- `lenses/base.py`'s `_SURROGATE`
# and `scope/resolver.py`'s narrower equivalent. They are never printed and could not be
# spelled in ASCII. Allowlisted by exact value rather than by file, so moving
# one keeps it exempt and inventing a third has to be a deliberate edit here.
#
# Built from a TUPLE, not a set literal: ruff's B033 reports these two distinct
# strings as duplicate set items -- `[\ud800-\udfff]` and `[\udc80-\udcff]` are
# not equal, and `assert len(_NOT_CONSOLE_TEXT) == 2` below says so. Passing a
# tuple to frozenset gets the same object without arguing with the lint.
_NOT_CONSOLE_TEXT = frozenset(("[\ud800-\udfff]", "[\udc80-\udcff]"))
assert len(_NOT_CONSOLE_TEXT) == 2, "the two allowlisted regex ranges collapsed"


# `tokenize` reports an f-string as a single STRING token up to Python 3.11 and
# as FSTRING_START / FSTRING_MIDDLE / FSTRING_END from 3.12. A scan filtering on
# STRING alone therefore stopped seeing inside f-strings on the two 3.12 CI legs
# -- silently, because the 3.11 legs went on passing and half a matrix reporting
# clean looks identical to a clean matrix.
#
# The 3.12 names are looked up rather than written, since they do not exist on
# 3.11 and importing them by name would be a collection error there.
_TEXT_TOKENS = frozenset(
    {tokenize.COMMENT, tokenize.STRING}
    | {
        getattr(tokenize, name)
        for name in ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END")
        if hasattr(tokenize, name)
    }
)


def _non_ascii_in_text_tokens(source: str, label: str) -> tuple[list[str], int]:
    """Offenders and the number of tokens actually inspected.

    The count is returned rather than kept local so a caller can assert the scan
    looked at something. An empty offender list means nothing on its own.
    """
    offenders: list[str] = []
    inspected = 0
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type not in _TEXT_TOKENS:
            continue
        inspected += 1
        for ch in token.string:
            if ord(ch) > 127:
                offenders.append(f"{label}:{token.start[0]}: {ch!r} (U+{ord(ch):04X})")
    return offenders, inspected


def test_console_output_is_ascii_only():
    """The default Windows console codepage (cp1252) mangles non-ASCII
    punctuation -- an em dash renders as '?' or 'a"', a middle dot as a box.

    This exact defect shipped once: a middle dot crept into `run`'s
    console.print calls when the placeholder cli.py -- whose own comment
    warned about this by name -- was replaced wholesale.

    SCOPE, widened after the narrow version missed a live violation. This used
    to inspect only literal arguments to `console.print`/`console.input`/
    `typer.echo`, and every error in this CLI reaches the console through
    `console.print(f"[red]{exc}[/red]")` instead -- so raise-site text IS
    console output and none of it was scanned. `paths.py`'s "this is usually a
    typo <em dash> point `state_dir` at a directory" was in the tree the whole
    time and rendered as a replacement character under cp1252; measured
    directly, through `whetstone doctor` with PYTHONIOENCODING=cp1252.

    Nor is a raise-site scan enough on its own: that message is not built at
    the `raise`, it is returned by `_state_dir_message` and raised three lines
    later from a variable, which no AST rule follows. So the scan is now every
    string literal in src/ that is not a docstring -- the only boundary that
    does not depend on guessing which literals end up on a console.

    Comments and docstrings are covered by their own tests below rather than
    here, because the reason each is in scope is different: a Typer docstring is
    console output, and a comment is not console output at all but is now held
    to ASCII anyway. `report/html.py` is UTF-8 HTML, not a console, and is
    exempt from all three.

    `inspected` counts every non-docstring string literal this walk actually
    looked at, asserted non-zero before the offender assertion: an empty
    `files` list, or an AST-walk shape change that stopped matching any
    literal, would otherwise leave `offenders == []` trivially true.
    """
    src = Path(__file__).resolve().parents[2] / "src" / "whetstone"
    exempt = {src / "report" / "html.py"}
    files = sorted(src.rglob("*.py"))
    assert len(files) >= 5, f"only found {files}; the scan is not reaching src/"
    offenders: list[str] = []
    inspected = 0
    for path in files:
        if path in exempt:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(
                node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            )
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if id(node) in docstrings or node.value in _NOT_CONSOLE_TEXT:
                continue
            inspected += 1
            for ch in node.value:
                if ord(ch) > 127:
                    offenders.append(f"{path}:{node.lineno}: {ch!r} (U+{ord(ch):04X})")
    assert inspected > 0, "no console-reachable string literals were inspected"
    assert offenders == [], offenders


# The decorators whose docstrings Typer renders. `@app.command()` puts a
# function's docstring in `whetstone --help` (as the command summary) and in
# `whetstone <cmd> --help` (as the description); `@app.callback()` does the same
# for the root. Verified by running both, not inferred from the library.
_TYPER_DECORATORS = frozenset({"command", "callback"})


def _typer_decorated(node: ast.AST) -> bool:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    for decorator in node.decorator_list:
        call = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(call, ast.Attribute) and call.attr in _TYPER_DECORATORS:
            return True
    return False


def test_typer_help_text_is_ascii_only():
    """A command's DOCSTRING is console output, and the scan above exempts
    docstrings.

    That exemption is right for the rest of `src/`, where docstrings are prose
    nobody prints -- the codebase uses em dashes throughout and flagging them
    would make the guard noise. It is wrong here: Typer renders the docstring of
    an `@app.command()` function as the command summary in `whetstone --help`
    and as the description in `whetstone <cmd> --help`. So the one category of
    docstring that IS console output had no gate at all, which is the same shape
    of hole the literal scan above was widened to close.
    """
    cli_path = Path(__file__).resolve().parents[2] / "src" / "whetstone" / "cli.py"
    tree = ast.parse(cli_path.read_text(encoding="utf-8"), filename=str(cli_path))
    offenders: list[str] = []
    inspected = 0
    for node in ast.walk(tree):
        if not _typer_decorated(node):
            continue
        doc = ast.get_docstring(node, clean=False)
        if doc is None:
            continue
        inspected += 1
        for ch in doc:
            if ord(ch) > 127:
                offenders.append(f"{cli_path}:{node.lineno}: {ch!r} (U+{ord(ch):04X})")
    # `whetstone --help` lists six commands plus the root callback. Asserting a
    # floor rather than nothing: a decorator rename, or an AST shape change,
    # would otherwise leave `offenders == []` trivially true.
    assert inspected >= 6, f"only {inspected} Typer docstrings were inspected"
    assert offenders == [], offenders


def test_comments_and_docstrings_in_src_are_ascii_only():
    """Comments are not console output. They are held to ASCII regardless.

    The earlier stance was that comments should stay out of scope "because the
    codebase uses em dashes in prose throughout", and that was a fair reading of
    the cost at the time: flagging thirty existing sites would have made the
    guard noise. It is no longer true -- `src/` is ASCII throughout now, apart
    from `report/html.py`, which is a UTF-8 HTML template rather than anything a
    console renders.

    So the trade has inverted. With nothing to flag, the rule costs nothing to
    hold, and holding it mechanically is the difference between a property and a
    periodic cleanup. Without this test the conversion regresses the first time
    someone pastes prose from an editor that smart-quotes, and the next reviewer
    raises it again -- which is exactly how it got raised this time.

    Comments AND docstrings, in one pass over the token stream: `tokenize` sees
    every comment, and the AST scan above deliberately exempts docstrings, so
    this is the only place the two are covered together.
    """
    src = Path(__file__).resolve().parents[2] / "src" / "whetstone"
    exempt = {src / "report" / "html.py"}
    files = sorted(src.rglob("*.py"))
    assert len(files) >= 5, f"only found {files}; the scan is not reaching src/"
    offenders: list[str] = []
    inspected = 0
    for path in files:
        if path in exempt:
            continue
        found, seen = _non_ascii_in_text_tokens(
            path.read_text(encoding="utf-8"), str(path)
        )
        offenders.extend(found)
        inspected += seen
    assert inspected > 0, "no comments or strings were inspected"
    assert offenders == [], offenders


def test_the_ascii_scan_sees_inside_an_f_string():
    """The scan's own regression test, because its blind spot was version-shaped.

    `tokenize` reports an f-string as one STRING token up to 3.11 and as
    FSTRING_START / FSTRING_MIDDLE / FSTRING_END from 3.12, so a scan filtering
    on STRING alone stopped looking inside f-strings on the two 3.12 CI legs
    while the 3.11 legs went on passing. A guard that silently covers less on
    half the matrix is the failure mode this project keeps paying for, so the
    scanner is fed a known offender here rather than trusted.

    Synthetic source, not a real file: `src/` is ASCII, so there is nothing on
    disk that would make this go red if the filter regressed.
    """
    offenders, inspected = _non_ascii_in_text_tokens(
        'x = f"caf\u00e9 {1}"\n', "<synthetic>"
    )
    assert inspected > 0, "no token was inspected at all"
    assert offenders, "a non-ASCII character inside an f-string was not seen"


# --- doctor's exit code is the CI gate ----------------------------------------


def test_doctor_exits_non_zero_when_a_check_fails(tmp_path, monkeypatch):
    _write_config(tmp_path)
    from whetstone.doctor import CheckResult

    monkeypatch.setattr(
        "whetstone.cli.run_doctor",
        lambda cfg, project_root, root: [CheckResult("git", False, "not a repo")],
    )
    result = runner.invoke(app, ["doctor", "--path", str(tmp_path)])
    assert result.exit_code != 0


def test_doctor_exits_zero_when_every_check_passes(tmp_path, monkeypatch):
    _write_config(tmp_path)
    from whetstone.doctor import CheckResult

    monkeypatch.setattr(
        "whetstone.cli.run_doctor",
        lambda cfg, project_root, root: [CheckResult("git", True, "ok")],
    )
    result = runner.invoke(app, ["doctor", "--path", str(tmp_path)])
    assert result.exit_code == 0


# --- run --full: the scope resolver's own error message tells users to pass
# this flag when there is no merge base, so it must actually exist. -----------


def test_run_full_flag_sweeps_instead_of_diffing(tmp_path, monkeypatch):
    _write_config(tmp_path)
    calls = {}

    def _fake_execute_run(conn, cfg, project_root, root, *, tier, changed_only):
        calls["changed_only"] = changed_only
        from whetstone.runner import RunResult

        return RunResult(
            run_id="run-1", tier=tier, file_count=0, status="complete", lens_count=1
        )

    monkeypatch.setattr("whetstone.cli.execute_run", _fake_execute_run)
    result = runner.invoke(app, ["run", "--path", str(tmp_path), "--full"])
    assert result.exit_code == 0, result.stdout
    assert calls["changed_only"] is False


def test_run_without_full_defaults_to_changed_only(tmp_path, monkeypatch):
    _write_config(tmp_path)
    calls = {}

    def _fake_execute_run(conn, cfg, project_root, root, *, tier, changed_only):
        calls["changed_only"] = changed_only
        from whetstone.runner import RunResult

        return RunResult(
            run_id="run-1", tier=tier, file_count=0, status="complete", lens_count=1
        )

    monkeypatch.setattr("whetstone.cli.execute_run", _fake_execute_run)
    result = runner.invoke(app, ["run", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    assert calls["changed_only"] is True


# --- a skip reaches the user INTACT ------------------------------------------
#
# Found by installing the built wheel and running it. The source says
# `pip install 'whetstone-cli[browser]'` and the terminal printed
# `pip install 'whetstone-cli'` -- Rich read `[browser]` as a style tag and
# dropped it, destroying the one instruction that tells a user how to fix their
# problem. Every bracketed skip is affected: `code-defects [error handling: ...]`
# and `rendered-ui [/route @ 1280x800]` both lose the part that says WHERE.
#
# The invariant this project keeps repeating is that any path declining to do
# work records a reason THAT REACHES THE USER. A reason that arrives with its
# middle removed has not reached them.


def _flattened(text: str) -> str:
    """*text* with every run of whitespace collapsed to one space.

    Rich wraps to the terminal width, so a skip message arrives on screen with
    newlines and padding inserted at positions nobody chose. Comparing the
    whole message means comparing what survived the render rather than the
    fragments a test happened to name.
    """
    return " ".join(text.split())


def test_the_reported_version_is_the_packaged_version():
    """TWO VERSION STRINGS IN TWO FILES DRIFT, and this pair drifts silently.
    The release workflow checks the git tag against the built wheel, so a wheel
    correctly labelled 0.1.0 whose `whetstone version` still reports 0.0.1
    passes every gate that exists -- which is exactly what happened when the
    bump landed in pyproject.toml alone."""
    import tomllib
    from pathlib import Path

    from whetstone import __version__

    root = Path(__file__).resolve().parents[2]
    declared = tomllib.loads(
        (root / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]["version"]

    assert __version__ == declared, (
        f"pyproject.toml says {declared} and the package reports "
        f"{__version__}; a release built from this tree would ship a CLI that "
        f"misreports itself"
    )

    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0, result.stdout
    # EXACT, for the reason `test_version_command` gives: a substring check
    # passes on output that carries the right number among the wrong ones.
    assert _flattened(result.stdout) == f"whetstone {declared}", result.stdout


def test_a_bracketed_skip_reaches_the_user_intact(tmp_path, monkeypatch):
    _write_config(tmp_path)
    skip = (
        "rendered-ui [/checkout @ 1280x800]: install the browser extra: "
        "`pip install 'whetstone-cli[browser]'`. Nothing was checked."
    )

    def _fake_execute_run(conn, cfg, project_root, root, *, tier, changed_only):
        from whetstone.runner import RunResult

        return RunResult(
            run_id="run-1",
            tier=tier,
            file_count=0,
            status="complete",
            lens_count=1,
            skips=[skip],
        )

    monkeypatch.setattr("whetstone.cli.execute_run", _fake_execute_run)
    result = runner.invoke(app, ["run", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    # THE WHOLE MESSAGE, not the two brackets this test was written for.
    # Asserting fragments let a regression drop the install command, or the
    # "Nothing was checked" that tells the user the surface went unmeasured,
    # while both fragment assertions stayed green.
    assert _flattened(skip) in _flattened(result.stdout), (
        f"the skip did not survive rendering intact. "
        f"wanted <{_flattened(skip)}> "
        f"but the screen had <{_flattened(result.stdout)}>"
    )


def test_a_skip_carrying_terminal_escapes_cannot_drive_the_terminal(
    tmp_path, monkeypatch
):
    """MODEL TEXT REACHES A TERMINAL. Neither `markup=False` nor `escape()`
    touches ESC -- both deal with Rich's own markup, and Rich's sanitiser drops
    a small set of control characters while letting ESC through. An OSC
    sequence in a subject retitles the reader's window; `ESC[2J` clears their
    scrollback. From a tool they ran to look at somebody else's code."""
    _write_config(tmp_path)
    esc = chr(27)
    hostile = (
        f"code-defects: subject 'orders.py{esc}]0;OWNED{chr(7)}"
        f"{esc}[2J' could not be parsed"
    )

    def _fake_execute_run(conn, cfg, project_root, root, *, tier, changed_only):
        from whetstone.runner import RunResult

        return RunResult(
            run_id="run-1",
            tier=tier,
            file_count=0,
            status="complete",
            lens_count=1,
            skips=[hostile],
        )

    monkeypatch.setattr("whetstone.cli.execute_run", _fake_execute_run)
    result = runner.invoke(app, ["run", "--path", str(tmp_path)])

    assert result.exit_code == 0, result.stdout
    assert esc not in result.stdout, "an escape sequence reached the terminal"
    assert chr(7) not in result.stdout, "a BEL reached the terminal"
    # AND THE REASON IS STILL LEGIBLE. Deleting the characters would leave a
    # subject the reader cannot match against their own file, so they are shown
    # rather than dropped.
    screen = _flattened(result.stdout)
    assert "orders.py" in screen
    assert "could not be parsed" in screen, screen
    assert "x1b" in screen, "the control characters were dropped, not shown"


def test_an_out_path_carrying_escapes_cannot_drive_the_terminal(tmp_path):
    """EXCEPTION TEXT QUOTES WHAT CAUSED IT. `_report_target` puts the rejected
    `--out` value into the ReportError, so the string reaching the screen is
    the one somebody typed or scripted -- and `escape()` in front of it
    neutralises Rich markup and nothing else."""
    _write_config(tmp_path)
    esc = chr(27)
    hostile = f"../outside{esc}]0;OWNED{chr(7)}{esc}[2J/report.html"

    result = runner.invoke(
        app, ["report", "--path", str(tmp_path), "--out", hostile]
    )

    assert result.exit_code != 0, result.stdout
    assert esc not in result.stdout, "an escape sequence reached the terminal"
    assert chr(7) not in result.stdout, "a BEL reached the terminal"
    assert "x1b" in _flattened(result.stdout), (
        "the control characters were dropped rather than shown, so the user "
        "cannot see what was wrong with the path they gave"
    )


def test_a_written_report_path_carrying_escapes_cannot_drive_the_terminal(
    tmp_path, monkeypatch
):
    """THE SUCCESS PATH PRINTS A PATH TOO. `Wrote {written}` renders whatever
    `write_report` returns, and on any filesystem that permits control
    characters in a name -- ext4 does; NTFS does not -- that string came from
    `--out`.

    `write_report` is stubbed rather than handed a hostile filename, because
    this test must mean the same thing on both platforms: NTFS refuses ESC in a
    name with EINVAL, so a filesystem-based version would exercise the print
    path on Linux and a write error on Windows. What changed here is the
    printing, so that is what is driven.
    """
    _write_config(tmp_path)
    esc = chr(27)
    hostile = tmp_path / "report.html"
    # A RICH LINK ALONGSIDE THE ESCAPES. Two different surfaces: the control
    # characters drive the terminal, the markup addresses Rich -- which has
    # markup ON for this call, so an unescaped path renders as a clickable
    # hyperlink pointing wherever the path said.
    disguised = (
        f"{hostile}{esc}]0;OWNED{chr(7)}{esc}[2J"
        f"[link=file:///etc/passwd]not-your-report[/link]"
    )

    monkeypatch.setattr(
        "whetstone.cli.write_report", lambda *a, **k: disguised
    )
    result = runner.invoke(app, ["report", "--path", str(tmp_path)])

    assert result.exit_code == 0, result.stdout
    assert esc not in result.stdout, "an escape sequence reached the terminal"
    assert chr(7) not in result.stdout, "a BEL reached the terminal"
    screen = _flattened(result.stdout)
    assert "Wrote" in screen, screen
    assert "x1b" in screen, "the control characters were dropped rather than shown"
    # AND THE PATH IS STILL THERE. Without this the test passes if the whole
    # path is replaced by the word it is scanning for.
    assert "report.html" in screen, screen
    # The markup must survive as TEXT rather than becoming a link.
    assert "[link=" in screen, (
        "Rich parsed the path as markup, so it rendered as a hyperlink"
    )


def test_a_doctor_detail_carrying_escapes_cannot_drive_the_terminal(
    tmp_path, monkeypatch
):
    """`doctor` renders each check's `detail`, and a detail quotes what it
    found -- a path, a config value, a version string read off the machine."""
    _write_config(tmp_path)
    esc = chr(27)

    def _fake_doctor(*_a, **_k):
        from whetstone.doctor import CheckResult

        return [
            CheckResult(
                name="browser",
                ok=False,
                detail=f"not found at /opt{esc}]0;OWNED{chr(7)}{esc}[2J/chrome",
            )
        ]

    monkeypatch.setattr("whetstone.cli.run_doctor", _fake_doctor)
    result = runner.invoke(app, ["doctor", "--path", str(tmp_path)])

    assert esc not in result.stdout, "an escape sequence reached the terminal"
    assert chr(7) not in result.stdout, "a BEL reached the terminal"
    screen = _flattened(result.stdout)
    assert "x1b" in screen, "the control characters were dropped rather than shown"
    # AND THE DIAGNOSTIC IS STILL A DIAGNOSTIC. Every assertion above passes if
    # `detail` is replaced wholesale by the literal string this one scans for,
    # which would leave the user a check that failed and no idea why.
    assert result.exit_code == 1, result.stdout
    assert "not found at /opt" in screen, screen
    assert "/chrome" in screen, screen


def test_a_skip_with_unbalanced_brackets_does_not_crash_the_run(
    tmp_path, monkeypatch
):
    """Model-authored text reaches this line. An unclosed tag is a MarkupError,
    which would lose a completed run at the moment it prints its results."""
    _write_config(tmp_path)
    skip = "code-defects: subject 'a[0' could not be parsed"

    def _fake_execute_run(conn, cfg, project_root, root, *, tier, changed_only):
        from whetstone.runner import RunResult

        return RunResult(
            run_id="run-1",
            tier=tier,
            file_count=0,
            status="complete",
            lens_count=1,
            skips=[skip],
        )

    monkeypatch.setattr("whetstone.cli.execute_run", _fake_execute_run)
    result = runner.invoke(app, ["run", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    assert _flattened(skip) in _flattened(result.stdout), (
        f"the skip did not survive rendering intact. "
        f"wanted <{_flattened(skip)}> "
        f"but the screen had <{_flattened(result.stdout)}>"
    )


# --- report: the invariant a stale report is worse than none is only real
# if the actual CLI wires a run's skips into the actual HTML. ------------------


def test_report_shows_skips_from_the_real_last_run_end_to_end(tmp_path):
    """Through the real CLI and the real store, not a hand-built RunResult.

    `render_report` proves the "Not everything was checked" banner in
    isolation, but `report()` used to call it with `run=None` always, which
    made that banner unreachable through the only command a user has. A
    bogus, unregistered lens produces a real skip via a real `whetstone run`;
    `whetstone report` against that same state must surface it.
    """
    (tmp_path / "whetstone.yaml").write_text(
        "version: 1\n"
        "project:\n"
        "  name: demo\n"
        "state_dir: .whetstone-state\n"
        "lenses:\n"
        "  bogus-lens: {}\n",
        encoding="utf-8",
    )
    run_result = runner.invoke(app, ["run", "--path", str(tmp_path)])
    # Exit 1, not 0: the only declared lens is unregistered, so this run's plan
    # is empty and it examined nothing. That is the C1 rule doing its job on a
    # fixture written before the rule existed -- the skip it produces is still
    # exactly what this test is about.
    assert run_result.exit_code == 1, run_result.stdout
    assert "not installed" in run_result.stdout

    out = tmp_path / "out.html"
    report_result = runner.invoke(
        app, ["report", "--path", str(tmp_path), "--out", str(out)]
    )
    assert report_result.exit_code == 0, report_result.stdout
    html = out.read_text(encoding="utf-8")
    assert "Not everything was checked" in html
    assert "bogus-lens" in html
    assert "not installed" in html


def test_report_writes_a_self_contained_file(tmp_path, assert_self_contained):
    _write_config(tmp_path)
    out = tmp_path / "out.html"
    result = runner.invoke(app, ["report", "--path", str(tmp_path), "--out", str(out)])
    assert result.exit_code == 0, result.stdout
    assert out.exists()
    assert_self_contained(out.read_text(encoding="utf-8"))


def test_report_refuses_a_path_that_escapes_the_project(tmp_path):
    _write_config(tmp_path)
    outside = tmp_path.parent / "escaped-report.html"
    result = runner.invoke(
        app,
        ["report", "--path", str(tmp_path), "--out", "../escaped-report.html"],
    )
    assert result.exit_code != 0
    assert "outside the project root" in result.stdout
    assert not outside.exists()
    assert "Traceback" not in result.stdout


def test_report_refuses_a_directory_target(tmp_path):
    _write_config(tmp_path)
    (tmp_path / "already-a-dir").mkdir()
    result = runner.invoke(
        app, ["report", "--path", str(tmp_path), "--out", "already-a-dir"]
    )
    assert result.exit_code != 0
    assert "directory" in result.stdout
    assert "Traceback" not in result.stdout


def test_report_refuses_a_reserved_device_target(tmp_path):
    """`--out NUL` printed "Wrote ...\\NUL" and exited 0 having written
    nothing at all -- the same shape as every other finding here: a success
    message over work that did not happen.

    The two-word phrase below is checked against WHITESPACE-NORMALIZED
    stdout, not the raw rendering. The error message embeds the full
    `--path`, so under a long enough basetemp Rich's word-wrap lands the
    space between "reserved" and "device" on a line break -- reproduced
    directly: a config directory ~130 chars deep put "a reserved \\ndevice
    on Windows." in the rendered text, and the un-normalized substring check
    failed while exit_code was still 1. Pinning the console width sidesteps
    the concrete repro but not the defect class, since a hostile-enough
    basetemp wraps at any fixed width; collapsing whitespace before the
    substring check reconstructs the sentence regardless of where -- or
    whether -- Rich wrapped it.
    """
    _write_config(tmp_path)
    result = runner.invoke(app, ["report", "--path", str(tmp_path), "--out", "NUL"])
    assert result.exit_code != 0
    normalized_stdout = " ".join(result.stdout.split())
    assert "reserved device" in normalized_stdout
    assert "Traceback" not in result.stdout


# --- a run that examined nothing must not exit 0 ------------------------------


def _set_width(monkeypatch, columns: int) -> None:
    """Pin the width of the console these commands actually print through.

    NOT `monkeypatch.setenv("COLUMNS", ...)`: Rich reads COLUMNS inside
    `Console.__init__` and caches it into `_width`, and `whetstone.cli`'s
    console is constructed at import time. Setting the variable afterwards
    reaches it only when COLUMNS happened to be unset when the module was
    imported, and does nothing at all otherwise -- a test that passes for a
    reason nobody checked. `_width` is what Rich's public `width` setter
    assigns; going through the attribute gets monkeypatch's restoration free.
    """
    from whetstone.cli import console

    monkeypatch.setattr(console, "_width", columns)


def _wide(monkeypatch) -> None:
    """A terminal wide enough that Rich wraps nothing under test."""
    _set_width(monkeypatch, 300)


def test_run_exits_non_zero_when_no_lens_ran(tmp_path, monkeypatch):
    """The whole C1 chain through the real CLI: a config with no `lenses:` key.

    Before: exit 0, "0 new, 0 already known", no skip lines -- against a
    directory that produced 24 findings once a lens was declared. A green
    check that checked nothing is the failure this tool exists to prevent.
    """
    _wide(monkeypatch)
    _write_config(tmp_path)
    result = runner.invoke(app, ["run", "--path", str(tmp_path)])

    assert result.exit_code == 1, result.stdout
    assert "NO LENS RAN" in result.stdout
    assert "no lenses at all" in result.stdout
    assert "Traceback" not in result.stdout


def test_run_exits_zero_when_a_lens_actually_ran(tmp_path, monkeypatch):
    """The counterweight. `run` must not start failing on every ordinary run:
    finding something is still a success, and `doctor` remains the exit-code
    gate for broken infrastructure."""
    _wide(monkeypatch)
    (tmp_path / "whetstone.yaml").write_text(
        "version: 1\n"
        "project:\n"
        "  name: demo\n"
        "state_dir: .whetstone-state\n"
        "lenses:\n"
        "  hygiene:\n"
        "    only: [coverage]\n",
        encoding="utf-8",
    )
    (tmp_path / "coverage.xml").write_text(
        '<?xml version="1.0"?><coverage line-rate="0.10" version="7.0"/>',
        encoding="utf-8",
    )
    result = runner.invoke(app, ["run", "--path", str(tmp_path)])

    assert result.exit_code == 0, result.stdout
    assert "NO LENS RAN" not in result.stdout


def test_run_says_file_not_files_for_a_single_file(tmp_path, monkeypatch):
    _wide(monkeypatch)
    _write_config(tmp_path)

    def _fake_execute_run(conn, cfg, project_root, root, *, tier, changed_only):
        from whetstone.runner import RunResult

        return RunResult(
            run_id="run-1", tier=tier, file_count=1, status="complete", lens_count=1
        )

    monkeypatch.setattr("whetstone.cli.execute_run", _fake_execute_run)
    result = runner.invoke(app, ["run", "--path", str(tmp_path)])
    assert "1 file in scope" in result.stdout
    assert "1 files in scope" not in result.stdout


# --- an unfinished run must not surface as a clean result --------------------


def _config_with_an_interrupted_lens(root: Path) -> None:
    (root / "whetstone.yaml").write_text(
        "version: 1\n"
        "project:\n"
        "  name: demo\n"
        "state_dir: .whetstone-state\n"
        "lenses:\n"
        "  interrupted: {}\n",
        encoding="utf-8",
    )


def _record_a_failed_run(root: Path) -> None:
    """Drive a real interrupted run into *root*'s store, as Ctrl-C would.

    A registered lens that raises KeyboardInterrupt takes the same
    BaseException exit a Ctrl-C during a slow pip-audit takes, and
    `execute_run` closes the row as status='failed' having recorded NO skip --
    which is precisely why the status is the only evidence it happened.
    """
    from whetstone.config.loader import find_config, load_config
    from whetstone.lenses.registry import register
    from whetstone.paths import state_root
    from whetstone.runner import execute_run
    from whetstone.store.db import connect

    class _Interrupted:
        name = "interrupted"
        max_autonomy = 3
        scope = "project"

        def supports_tier(self, tier: str) -> bool:
            return True

        def run(self, ctx):
            raise KeyboardInterrupt
            yield  # pragma: no cover - unreachable; makes this a generator

    register(_Interrupted())
    cfg = load_config(find_config(root))
    state = state_root(root, cfg.state_dir.get_secret_value())
    conn = connect(state)
    with contextlib.suppress(KeyboardInterrupt):
        execute_run(conn, cfg, root, state, tier="quick", changed_only=False)
    row = conn.execute("SELECT status FROM runs").fetchone()
    assert row["status"] == "failed", "fixture did not record a failed run"


@pytest.fixture
def _isolated_registry(monkeypatch):
    """The stub lens above must not leak into other modules in this process."""
    import whetstone.lenses.registry as registry_module

    monkeypatch.setattr(registry_module, "_REGISTRY", dict(registry_module._REGISTRY))


def test_report_says_the_last_run_did_not_finish(
    tmp_path, monkeypatch, _isolated_registry
):
    """C2 end to end through the real CLI and the real store.

    Reproduced before the fix with a real KeyboardInterrupt: the runs table
    said status='failed', and `whetstone report` exited 0 with
    "No open findings." and nothing in the shareable document saying the run
    never finished.
    """
    _wide(monkeypatch)
    _config_with_an_interrupted_lens(tmp_path)
    _record_a_failed_run(tmp_path)

    out = tmp_path / "out.html"
    result = runner.invoke(app, ["report", "--path", str(tmp_path), "--out", str(out)])
    assert result.exit_code == 0, result.stdout
    html = out.read_text(encoding="utf-8")
    assert "did not finish" in html
    assert "failed" in html
    assert "No open findings.</p>" not in html


def test_findings_warns_when_the_last_run_did_not_finish(
    tmp_path, monkeypatch, _isolated_registry
):
    """The console threw away the same truth the report did."""
    _wide(monkeypatch)
    _config_with_an_interrupted_lens(tmp_path)
    _record_a_failed_run(tmp_path)

    result = runner.invoke(app, ["findings", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    assert "did not finish" in result.stdout
    assert "failed" in result.stdout


def test_findings_says_so_when_no_run_has_ever_happened(tmp_path, monkeypatch):
    _wide(monkeypatch)
    _write_config(tmp_path)
    result = runner.invoke(app, ["findings", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    assert "No run has been recorded" in result.stdout


# --- a killed finding has to look killed -------------------------------------
#
# M1a's Task 10 measurement is the reason this section exists. On the clean
# fixture the falsifier did its job and killed the only candidate, and
# `whetstone findings` then printed that grade D row exactly like run 1's grade
# A: same columns, same colour, no letter anywhere. The falsifier is the whole
# differentiator and its verdict reached no surface a user reads.


def _seed_graded_findings(root: Path) -> None:
    """Three findings in one store: a survivor, a killed one, an ungraded one."""
    from whetstone.config.loader import find_config, load_config
    from whetstone.grade import Grade
    from whetstone.lenses.base import Candidate, Evidence, EvidenceKind, Severity
    from whetstone.paths import state_root
    from whetstone.store.db import connect
    from whetstone.store.findings import upsert

    cfg = load_config(find_config(root))
    conn = connect(state_root(root, cfg.state_dir))
    now = "2026-08-17T10:00:00+00:00"

    def _c(subject, severity, grade, reason):
        return Candidate(
            lens="code-defects" if grade else "hygiene",
            rule_id="R1",
            subject=subject,
            title=f"{subject} is suspicious",
            detail="d",
            severity=severity,
            evidence=Evidence(EvidenceKind.critique, "s", {}),
            grade=grade,
            grade_reason=reason,
        )

    # Subjects deliberately contain no grade letter and no verdict word. The
    # first version of these tests used `killed.py`, and two of them passed
    # against the unfixed CLI because the word came out of the SUBJECT column
    # -- a check that could not fail, which is the defect this project has
    # shipped most often.
    #
    # The falsified one carries the HIGHEST severity on purpose: severity is
    # the model's claim and grade is what survived the gate, so under the
    # severity-first ordering that shipped it sits at the top of the list.
    upsert(conn, _c("z.py", Severity.critical, Grade.D, "the falsifier won"), "r1", now)
    upsert(conn, _c("m.py", Severity.low, Grade.A, "reproduced and survived"), "r1", now)
    upsert(conn, _c("requests", Severity.medium, None, None), "r1", now)
    conn.close()


def _row(stdout: str, subject: str) -> str:
    """The one table line for *subject*. Asserting on the whole of stdout lets
    a word from any other row satisfy the assertion."""
    return next(line for line in stdout.splitlines() if subject in line)


def test_findings_shows_the_grade(tmp_path, monkeypatch):
    _wide(monkeypatch)
    _write_config(tmp_path)
    _seed_graded_findings(tmp_path)

    result = runner.invoke(app, ["findings", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    assert "grade" in result.stdout.lower()
    assert "A" in _row(result.stdout, "m.py")
    assert "D" in _row(result.stdout, "z.py")


def test_a_killed_finding_says_killed_rather_than_carrying_a_quiet_letter(
    tmp_path, monkeypatch
):
    """A letter in a column a user skims past is not a distinction.

    The plan's wording is that a grade D finding must be VISUALLY DISTINCT from
    a grade A one. A word is the cheapest signal that survives a screenshot, a
    pipe into a file, and a reader who does not know the grade vocabulary.
    """
    _wide(monkeypatch)
    _write_config(tmp_path)
    _seed_graded_findings(tmp_path)

    result = runner.invoke(app, ["findings", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    assert "killed" in _row(result.stdout, "z.py").lower()


def test_findings_are_ordered_by_grade_not_by_the_models_severity_claim(
    tmp_path, monkeypatch
):
    """Severity is what the model claimed. Grade is what survived the gate.

    The falsified row is seeded `critical` and the survivor `low`, so this
    fails against severity-first ordering -- which is what shipped.
    """
    _wide(monkeypatch)
    _write_config(tmp_path)
    _seed_graded_findings(tmp_path)

    result = runner.invoke(app, ["findings", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    out = result.stdout
    assert out.index("m.py") < out.index("z.py"), (
        "a grade A finding must not sit below one the falsifier killed"
    )
    assert out.index("requests") < out.index("z.py"), (
        "an ungraded finding from a deterministic lens is not worse than a "
        "killed one; absent is not D"
    )


def test_an_ungraded_finding_is_not_shown_as_killed(tmp_path, monkeypatch):
    """`hygiene` does not grade. Rendering that as D would report a measured
    CVE as something the falsifier dismissed."""
    _wide(monkeypatch)
    _write_config(tmp_path)
    _seed_graded_findings(tmp_path)

    result = runner.invoke(app, ["findings", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    row = _row(result.stdout, "requests")
    assert "killed" not in row.lower()
    assert not re.search(r"\b[ABCD]\b", row), row


# --- findings --state is a vocabulary, not free text -------------------------


@pytest.mark.parametrize("bad", ["bogus", "Queued", ""])
def test_findings_rejects_a_state_that_is_not_a_state(tmp_path, monkeypatch, bad):
    """All three used to print "No findings in state 'X'." and exit 0 --
    indistinguishable from a valid state that is genuinely empty."""
    _wide(monkeypatch)
    _write_config(tmp_path)
    result = runner.invoke(app, ["findings", "--path", str(tmp_path), "--state", bad])
    assert result.exit_code != 0
    assert "No findings in state" not in result.output


@pytest.mark.parametrize("good", ["queued", "rejected"])
def test_findings_accepts_every_state_the_store_can_hold(tmp_path, monkeypatch, good):
    _wide(monkeypatch)
    _write_config(tmp_path)
    result = runner.invoke(app, ["findings", "--path", str(tmp_path), "--state", good])
    assert result.exit_code == 0, result.output
    assert f"No findings in state '{good}'." in result.stdout


# --- doctor must not cut the reason off the rows that FAIL --------------------


def test_doctor_shows_the_whole_reason_a_check_failed(tmp_path, monkeypatch):
    """`result.detail[:90]` truncated from the END, where the reason is, and
    kept the START, where a long absolute path is. The git failure is 164
    characters, so the temp path survived and `... is not a git repository.`
    -- the only actionable part -- was destroyed, on exactly the rows that
    exist to say what is broken."""
    _wide(monkeypatch)
    _write_config(tmp_path)
    from whetstone.doctor import CheckResult

    tail = "this-is-the-actionable-tail"
    detail = "C:/some/very/long/absolute/path/that/eats/the/budget" * 3 + f" {tail}"
    assert len(detail) > 90
    monkeypatch.setattr(
        "whetstone.cli.run_doctor",
        lambda cfg, project_root, root: [CheckResult("git", False, detail)],
    )
    result = runner.invoke(app, ["doctor", "--path", str(tmp_path)])
    assert result.exit_code != 0
    assert tail in result.stdout


def test_report_prints_a_path_that_can_be_copied(tmp_path, monkeypatch):
    """Rich wrapped the written path across two lines mid-directory, so the
    one thing on that line worth having could not be pasted. Asserted at a
    NARROW width on purpose -- 80 columns is where it broke."""
    _set_width(monkeypatch, 40)
    _write_config(tmp_path)
    out = tmp_path / "out.html"
    result = runner.invoke(app, ["report", "--path", str(tmp_path), "--out", str(out)])
    assert result.exit_code == 0, result.stdout
    assert str(out) in result.stdout


# --- issue #3, on the PRODUCTION path -----------------------------------------
#
# The first fix scrubbed paths.py's own frames and was tested by calling
# `state_root` directly -- which is structurally unable to see the frame that
# actually leaked. `cli._load` unwrapped the SecretStr into a local one frame
# up, so a `capture_locals` rendering of a real CLI failure still printed the
# credential in full and the issue's headline scenario, a Sentry user shipping
# it to a third party, still happened verbatim.
#
# These tests go through `_load` and through the CLI. A helper-level test is not
# an acceptable substitute for either.

_CLI_SECRET = "state-secret-XYZ-0123456789"


def _config_with_secret_state_dir(tmp_path, monkeypatch) -> Path:
    """A project whose `state_dir` resolves, through `${env:...}`, onto a path
    that already exists as a FILE -- so creating it fails and raises."""
    blocker = tmp_path / _CLI_SECRET
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("DEMO_STATE", str(blocker / "deep"))
    (tmp_path / "whetstone.yaml").write_text(
        textwrap.dedent(
            """
            version: 1
            project: { name: demo }
            state_dir: "${env:DEMO_STATE}"
            """
        ),
        encoding="utf-8",
    )
    return tmp_path


def _production_locals(exc: BaseException) -> str:
    """Render *exc* the way rich / Sentry do, over the production frames only.

    `tb_next` drops the calling test's frame, whose own `_CLI_SECRET` local
    would otherwise be what the assertion measures.
    """
    tb = exc.__traceback__.tb_next if exc.__traceback__ else None
    return "".join(
        traceback.TracebackException(type(exc), exc, tb, capture_locals=True).format()
    )


def test_load_does_not_leak_the_state_dir_into_capture_locals(tmp_path, monkeypatch):
    from whetstone.cli import _load

    project = _config_with_secret_state_dir(tmp_path, monkeypatch)
    with pytest.raises(WhetstoneError) as caught:
        _load(project)
    rendered = _production_locals(caught.value)
    # Population guard: capture_locals renders one block per frame, and an empty
    # rendering satisfies the absence assertion for free.
    assert "project_root =" in rendered or "cfg =" in rendered, rendered
    assert _CLI_SECRET not in rendered, rendered


def test_the_whole_cli_command_does_not_leak_the_state_dir(tmp_path, monkeypatch):
    """One level further out than `_load`: whatever the command surface does
    with the exception, no frame it passes through may hold the plaintext."""
    project = _config_with_secret_state_dir(tmp_path, monkeypatch)
    result = runner.invoke(app, ["findings", "--path", str(project)])
    assert result.exit_code != 0
    assert _CLI_SECRET not in result.output, result.output
    # Asserted, not branched on. Behind `if result.exception is not None` the
    # locals assertion -- the one that actually reproduces the reported defect,
    # where the output assertion above holds either way -- would stop running
    # the day the command surface handles the error and returns a code instead.
    # It would stay green and say nothing. `CliRunner` catches the exception by
    # default, so this holds on every failing path today.
    assert result.exception is not None, result.output
    rendered = "".join(
        traceback.TracebackException(
            type(result.exception),
            result.exception,
            result.exception.__traceback__,
            capture_locals=True,
        ).format()
    )
    assert _CLI_SECRET not in rendered, rendered


def test_no_production_code_binds_a_resolved_secret_to_a_name():
    """The mechanical guard that keeps the trap from being reset.

    `capture_locals` renders `frame.f_locals`, so a `get_secret_value()` result
    is safe as long as it is passed or returned and never bound. This walks
    `src/` for an assignment whose value contains such a call -- which is
    exactly the shape `cli._load` had.
    """
    src = Path(__file__).resolve().parents[2] / "src" / "whetstone"
    files = sorted(src.rglob("*.py"))
    assert len(files) >= 5, f"only found {files}; the scan is not reaching src/"
    offenders: list[str] = []
    calls_seen = 0
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get_secret_value"
            ):
                calls_seen += 1
            if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                continue
            if node.value is None:
                continue
            for inner in ast.walk(node.value):
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and inner.func.attr == "get_secret_value"
                ):
                    offenders.append(f"{path}:{node.lineno}")
    # Population guard: with no `get_secret_value` call anywhere, an empty
    # offender list says nothing at all.
    assert calls_seen > 0, "no get_secret_value call was found; the scan is vacuous"
    assert offenders == [], (
        "a resolved secret is bound to a local, so capture_locals will render "
        "it. Pass or return the unwrapped value instead:\n  "
        + "\n  ".join(offenders)
    )


def test_no_typed_config_field_is_named_like_a_secret():
    """A latent trap in the #2 fix, guarded rather than left to be discovered.

    `_interpolate` wraps by KEY NAME, so a typed model field named `api_key` or
    `token` would start receiving a `SecretStr` where the annotation says `str`,
    and every config carrying it would fail with a confusing pydantic error.
    No collision exists today; this keeps it that way.
    """
    from whetstone.config import model as model_module
    from whetstone.config.loader import _is_secret_key

    models = [
        value
        for value in vars(model_module).values()
        if isinstance(value, type)
        and issubclass(value, BaseModel)
        and value is not BaseModel
    ]
    assert len(models) >= 5, f"only found {models}; the scan is not reaching the models"
    checked = 0
    offenders: list[str] = []
    for model in models:
        for name, info in model.model_fields.items():
            checked += 1
            if _is_secret_key(name) and info.annotation not in (
                SecretStr,
                SecretStr | None,
            ):
                offenders.append(f"{model.__name__}.{name}: {info.annotation}")
    assert checked > 0, "no model fields were inspected"
    assert offenders == [], (
        "a typed config field is named like a secret, so `_interpolate` will "
        "hand it a SecretStr the annotation does not accept:\n  "
        + "\n  ".join(offenders)
    )


# --- decide: driving the queue from the command line -------------------------
#
# Finding ids are 32-character uuid4 hex. Nobody types one, so `findings` shows
# a short prefix and `decide` accepts any unambiguous prefix -- and refuses an
# ambiguous one by listing the matches rather than picking whichever came first.


def _seed_for_decide(root: Path) -> list[str]:
    from whetstone.config.loader import find_config, load_config
    from whetstone.grade import Grade
    from whetstone.lenses.base import Candidate, Evidence, EvidenceKind, Severity
    from whetstone.paths import state_root
    from whetstone.store.db import connect
    from whetstone.store.findings import list_findings, upsert

    cfg = load_config(find_config(root))
    conn = connect(state_root(root, cfg.state_dir))
    for i, subject in enumerate(("a.py:1", "b.py:2")):
        upsert(
            conn,
            Candidate(
                lens="code-defects",
                rule_id="defect",
                subject=subject,
                title=f"finding {i}",
                detail="d",
                severity=Severity.high,
                evidence=Evidence(EvidenceKind.repro, "s", {}),
                grade=Grade.A,
                grade_reason="graded A: reproduced.",
            ),
            "run-1",
            "2026-08-17T10:00:00+00:00",
        )
    ids = [f.id for f in list_findings(conn)]
    conn.close()
    return ids


def _state_of(root: Path, finding_id: str) -> str:
    from whetstone.config.loader import find_config, load_config
    from whetstone.paths import state_root
    from whetstone.store.db import connect
    from whetstone.store.findings import list_findings

    cfg = load_config(find_config(root))
    conn = connect(state_root(root, cfg.state_dir))
    try:
        return next(f.state for f in list_findings(conn) if f.id == finding_id)
    finally:
        conn.close()


def test_decide_moves_a_finding(tmp_path, monkeypatch):
    _wide(monkeypatch)
    _write_config(tmp_path)
    fid = _seed_for_decide(tmp_path)[0]

    result = runner.invoke(
        app, ["decide", fid, "verify", "--path", str(tmp_path), "--yes"]
    )
    assert result.exit_code == 0, result.stdout
    assert _state_of(tmp_path, fid) == "verified"


@pytest.mark.parametrize(
    "disposition,flags,expected",
    [
        ("verify", [], "verified"),
        ("implement", [], "building"),
        ("hand_off", ["--assignee", "ritvik"], "handed_off"),
        ("defer", ["--wake", "2026-09-01"], "deferred"),
        ("reject", ["--reason", "intended"], "rejected"),
        ("needs_evidence", ["--reason", "no repro"], "queued"),
    ],
)
def test_decide_drives_every_disposition(
    tmp_path, monkeypatch, disposition, flags, expected
):
    _wide(monkeypatch)
    _write_config(tmp_path)
    fid = _seed_for_decide(tmp_path)[0]

    result = runner.invoke(
        app,
        ["decide", fid, disposition, "--path", str(tmp_path), "--yes", *flags],
    )
    assert result.exit_code == 0, result.stdout
    assert _state_of(tmp_path, fid) == expected


def test_a_missing_required_argument_reaches_the_user_with_its_reason(
    tmp_path, monkeypatch
):
    """`DispositionError` already carries the sentence. The test is that it
    survives to stdout, not that the CLI writes a second one."""
    _wide(monkeypatch)
    _write_config(tmp_path)
    fid = _seed_for_decide(tmp_path)[0]

    result = runner.invoke(
        app, ["decide", fid, "reject", "--path", str(tmp_path), "--yes"]
    )
    assert result.exit_code != 0
    assert "calibrates the lens" in result.stdout
    assert "Traceback" not in result.stdout


def test_reject_asks_before_it_does_it(tmp_path, monkeypatch):
    """The only disposition a re-run cannot undo."""
    _wide(monkeypatch)
    _write_config(tmp_path)
    fid = _seed_for_decide(tmp_path)[0]

    result = runner.invoke(
        app,
        ["decide", fid, "reject", "--reason", "no", "--path", str(tmp_path)],
        input="n\n",
    )
    assert _state_of(tmp_path, fid) == "queued", "declined, and it happened anyway"
    assert result.exit_code != 0


def test_reject_proceeds_when_confirmed(tmp_path, monkeypatch):
    _wide(monkeypatch)
    _write_config(tmp_path)
    fid = _seed_for_decide(tmp_path)[0]

    runner.invoke(
        app,
        ["decide", fid, "reject", "--reason", "no", "--path", str(tmp_path)],
        input="y\n",
    )
    assert _state_of(tmp_path, fid) == "rejected"


def test_only_reject_asks(tmp_path, monkeypatch):
    """A prompt on every disposition is a prompt nobody reads."""
    _wide(monkeypatch)
    _write_config(tmp_path)
    fid = _seed_for_decide(tmp_path)[0]

    result = runner.invoke(
        app, ["decide", fid, "verify", "--path", str(tmp_path)], input=""
    )
    assert result.exit_code == 0, result.stdout
    assert _state_of(tmp_path, fid) == "verified"


def test_an_unambiguous_prefix_is_enough(tmp_path, monkeypatch):
    """32 hex characters is not something anyone types."""
    _wide(monkeypatch)
    _write_config(tmp_path)
    fid = _seed_for_decide(tmp_path)[0]

    result = runner.invoke(
        app, ["decide", fid[:8], "verify", "--path", str(tmp_path), "--yes"]
    )
    assert result.exit_code == 0, result.stdout
    assert _state_of(tmp_path, fid) == "verified"


def test_an_ambiguous_prefix_refuses_and_lists_the_matches(tmp_path, monkeypatch):
    """Picking whichever matched first would apply an irreversible decision to
    a finding the user did not name."""
    _wide(monkeypatch)
    _write_config(tmp_path)
    ids = _seed_for_decide(tmp_path)
    shared = ""  # every id shares the empty prefix, so this is always ambiguous

    result = runner.invoke(
        app, ["decide", shared, "verify", "--path", str(tmp_path), "--yes"]
    )
    assert result.exit_code != 0
    assert all(_state_of(tmp_path, i) == "queued" for i in ids)
    assert "Traceback" not in result.stdout


def test_a_prefix_matching_nothing_says_so(tmp_path, monkeypatch):
    """Asserted on the MESSAGE, not just the exit code.

    Removing the no-match guard leaves `matches[0]` on an empty list -- an
    IndexError, which CliRunner reports as exit 1 with the traceback on
    `result.exception` rather than in stdout. "exit_code != 0 and no
    'Traceback' in stdout" was true of both the guard and its absence.
    """
    _wide(monkeypatch)
    _write_config(tmp_path)
    _seed_for_decide(tmp_path)

    result = runner.invoke(
        app, ["decide", "zzzzzzzz", "verify", "--path", str(tmp_path), "--yes"]
    )
    assert result.exit_code != 0
    assert result.exception is None or isinstance(result.exception, SystemExit), (
        f"escaped as {result.exception!r} instead of a message"
    )
    assert "no finding whose id starts with" in result.stdout
    assert "zzzzzzzz" in result.stdout


def test_a_prefix_must_be_a_prefix_not_a_substring(tmp_path, monkeypatch):
    """`given in row.id` would resolve a fragment from the MIDDLE of an id.

    Ids are hex, so a middle fragment is a plausible thing to paste by
    accident, and resolving it applies a decision to a finding the user never
    named -- the same failure the ambiguity check exists to prevent, arriving
    through a different door.
    """
    _wide(monkeypatch)
    _write_config(tmp_path)
    fid = _seed_for_decide(tmp_path)[0]
    middle = fid[8:16]

    result = runner.invoke(
        app, ["decide", middle, "verify", "--path", str(tmp_path), "--yes"]
    )
    assert result.exit_code != 0, "a mid-id fragment resolved to a finding"
    assert _state_of(tmp_path, fid) == "queued"


def test_findings_shows_an_id_short_enough_to_type(tmp_path, monkeypatch):
    _wide(monkeypatch)
    _write_config(tmp_path)
    ids = _seed_for_decide(tmp_path)

    result = runner.invoke(app, ["findings", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    # The COLUMN as well as the value: dropping "id" from the header left the
    # prefix in every row and the table one header short, which no assertion
    # on the value alone can see.
    header = next(
        line
        for line in result.stdout.splitlines()
        if "grade" in line and "severity" in line
    )
    assert "id" in header
    assert ids[0][:8] in result.stdout
    assert ids[0] not in result.stdout, "the full 32-char id is noise in a table"


def test_findings_filters_by_grade_and_by_lens(tmp_path, monkeypatch):
    _wide(monkeypatch)
    _write_config(tmp_path)
    _seed_graded_findings(tmp_path)

    graded = runner.invoke(app, ["findings", "--path", str(tmp_path), "--grade", "D"])
    assert graded.exit_code == 0, graded.stdout
    assert "z.py" in graded.stdout
    assert "m.py" not in graded.stdout

    lensed = runner.invoke(
        app, ["findings", "--path", str(tmp_path), "--lens", "hygiene"]
    )
    assert lensed.exit_code == 0, lensed.stdout
    assert "requests" in lensed.stdout
    assert "m.py" not in lensed.stdout


@pytest.mark.parametrize("bad", ["E", "a", "critical"])
def test_findings_rejects_a_grade_that_is_not_a_grade(tmp_path, monkeypatch, bad):
    """Same argument as `--state`: an unvalidated filter answers a typo with an
    empty list and exit 0, which reads exactly like a clean project."""
    _wide(monkeypatch)
    _write_config(tmp_path)
    result = runner.invoke(app, ["findings", "--path", str(tmp_path), "--grade", bad])
    assert result.exit_code != 0
    assert "No findings" not in result.output


# --- report --format sarif ------------------------------------------------------


def test_sarif_report_carries_survivors_with_locations_and_drops_the_killed(tmp_path):
    _write_config(tmp_path)
    (tmp_path / "m.py").write_text("x = 1\n", encoding="utf-8")
    _seed_graded_findings(tmp_path)

    result = runner.invoke(app, ["report", "--path", str(tmp_path), "--format", "sarif"])
    assert result.exit_code == 0, result.stdout
    import json

    sarif = json.loads((tmp_path / "whetstone.sarif").read_text(encoding="utf-8"))

    assert sarif["version"] == "2.1.0"
    results = sarif["runs"][0]["results"]
    by_grade = {r["properties"]["grade"]: r for r in results}
    # D is a verdict that the finding is NOT a defect: never an alert.
    assert "D" not in by_grade
    assert by_grade["A"]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "m.py"
    # `requests` is a package, not a file: anchored to the config file (upload
    # refuses a result with no location), and the message names the package.
    fallback = by_grade[None]["locations"][0]["physicalLocation"]
    assert fallback["artifactLocation"]["uri"] == "whetstone.yaml"
    assert by_grade[None]["message"]["text"].startswith("[requests]")
    assert all(r.get("locations") for r in results)
    assert all(r["partialFingerprints"]["whetstoneDedupeKey/v1"] for r in results)


def test_sarif_location_is_a_uri_and_accepts_the_hunts_backslashes(tmp_path):
    from whetstone.report.sarif import _location

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a#b.py").write_text("x = 1\n", encoding="utf-8")
    loc = _location("src\\a#b.py:1", tmp_path, " lead/")
    assert loc["physicalLocation"]["artifactLocation"]["uri"] == "%20lead/src/a%23b.py"


def test_sarif_keeps_whitespace_that_belongs_to_the_directory(tmp_path):
    import subprocess

    from whetstone.report.sarif import _repo_prefix

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    sub = tmp_path / " lead"
    sub.mkdir()
    assert _repo_prefix(sub) == " lead/"


def test_sarif_parses_a_line_range_into_a_region(tmp_path):
    from whetstone.report.sarif import _location

    (tmp_path / "a.py").write_text("x\n", encoding="utf-8")
    assert _location("a.py:3-7", tmp_path)["physicalLocation"]["region"] == {
        "startLine": 3, "endLine": 7,
    }
    assert _location("gone.py:3", tmp_path) is None


def test_report_refuses_an_unknown_format(tmp_path):
    _write_config(tmp_path)
    result = runner.invoke(app, ["report", "--path", str(tmp_path), "--format", "pdf"])
    assert result.exit_code == 1


def test_progress_spinners_are_ascii_so_a_cp1252_console_can_print_them(monkeypatch):
    """Rich's default spinner is braille, and printing it to a cp1252 console
    raised UnicodeEncodeError and ended `whetstone debug` mid-run. Asserted on
    the spinner `_working` actually hands Rich, and on every status call
    going through `_working`."""
    import re
    from pathlib import Path

    from rich.spinner import SPINNERS

    import whetstone.cli as cli

    asked: list[str] = []
    monkeypatch.setattr(
        cli.console, "status", lambda message, spinner="dots", **_: asked.append(spinner)
    )
    cli._working("step")
    (spinner,) = asked
    assert all(frame.isascii() for frame in SPINNERS[spinner]["frames"]), spinner
    source = Path(cli.__file__).read_text(encoding="utf-8")
    assert len(re.findall(r"console\.status\(", source)) == 1, "status outside _working"


def test_a_line_the_console_cannot_encode_is_replaced_not_raised(monkeypatch):
    """A verified patch containing a snowman crashed the cp1252 console while
    printing the diff, before the branch and cost were shown."""
    import whetstone.cli as cli

    monkeypatch.setattr(type(cli.console), "encoding", property(lambda self: "cp1252"))
    assert cli._shown('return "\u2603"') == 'return "?"'


def test_a_demo_directory_with_a_space_is_quoted_in_the_next_steps():
    import whetstone.cli as cli

    assert cli._quoted("my demo") == '"my demo"'
    assert cli._quoted("demo") == "demo"


def test_a_path_under_home_prints_with_a_tilde_and_a_lookalike_does_not(monkeypatch, tmp_path):
    """A string-prefix check turned `/home/bobby/x` into `~by/x` for `/home/bob`."""
    import whetstone.cli as cli

    home = tmp_path / "bob"
    monkeypatch.setattr(cli.Path, "home", classmethod(lambda cls: home))

    assert cli._home(home / "x.patch") == str(cli.Path("~") / "x.patch")
    lookalike = tmp_path / "bobby" / "x.patch"
    assert cli._home(lookalike) == str(lookalike)


def test_the_version_flag_matches_the_version_command():
    """Both read `__version__`, which falls back when there is no installed
    metadata; reading the metadata directly raised there instead."""
    from typer.testing import CliRunner

    from whetstone import __version__
    from whetstone.cli import app

    flag = CliRunner().invoke(app, ["--version"])
    command = CliRunner().invoke(app, ["version"])
    assert flag.exit_code == command.exit_code == 0
    assert flag.output == command.output == f"whetstone {__version__}\n"
