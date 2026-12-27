# Changelog

Notable changes, newest first. Versions follow [semantic versioning](https://semver.org),
and everything below 1.0 may break without a major bump.

## Unreleased

### Added

- **Warnings for unmatched boundary patterns.** `include` and `never_touch`
  entries that match no tracked file in the current project are reported during
  file resolution, so a typo cannot silently narrow a scan or leave a write
  barrier protecting nothing.
- **Python 3.13 and 3.14** are tested in CI and listed as supported.
- **`docs/configuration.md`**: every `whetstone.yaml` key, its default, and which
  ones are accepted but not read yet.
- **OpenSSF Scorecard** runs weekly and on every push to `main`; its badge is in
  the README. CodeQL scans every pull request.

### Changed

- **Whetstone is now Apache-2.0**, relicensed from AGPL-3.0-or-later, and the CLA
  is gone. Contributors keep their copyright and sign off each commit under the
  [Developer Certificate of Origin](https://developercertificate.org) instead; a
  `dco` check on every pull request enforces it.

## 0.2.1 - 2026-12-24

### Fixed

- **`doctor` checks the test command where it runs.** With a sandbox image
  configured, the test command runs in that image, as reproductions and fix
  verification do. Run on the host, it failed on every pipx install, since
  pipx puts no pytest on the host, including `whetstone demo` followed by
  `whetstone doctor`.

### Added

- **`whetstone --version`.**

## 0.2.0 - 2026-12-24

Find, prove and fix from one screen. `whetstone demo` goes from install to a
verified fix in about two minutes; `whetstone ui` shows each finding's proof
and fixes it in place; `whetstone debug` takes a bug you already know about.

### Added

- **A redesigned control plane.** `whetstone ui` is now a list-and-detail
  workspace. Each finding shows its proof: expected against actual, the
  reproduction test that ran in the sandbox, the falsifier's strongest argument
  against it, and what proving it cost. `j`/`k` move, `/` filters, and it
  follows the system's light or dark theme.
- **Fix it, from the browser.** `POST /api/findings/<id>/fix` runs the same
  `fix_finding` as `whetstone fix`, under the same run lock, and streams its
  progress. Every recorded attempt comes back with its diff
  (`GET /api/findings/<id>/fixes`). A finding that a fix moves out of the queue
  stays on screen with its result.
- **`whetstone demo`.** Creates a small git repository whose tests pass and
  whose code has three real bugs, and builds the sandbox image for it. The
  shortest path from install to a proven, fixed bug.
- **`doctor` checks the model and the sandbox.** It now fails, before any run is
  paid for, when the `claude` CLI is missing, when Docker is not answering, or
  when the configured sandbox image does not exist.
- **`debug` and `fix` show their work.** Progress while each step runs, expected
  against actual once the bug reproduces, and the verified diff itself.

- **`whetstone debug "<what>" --where <file[:line]>`.** A bug you already know
  about goes straight to a controller-executed reproduction, skipping the hunt.
  Graded A only if the bug happened. `--fix` chains into a fix.
- **`whetstone fix <id>`.** The writer M1b-2 built is reachable at last: a fix
  is written in a throwaway worktree, verified by replaying the finding's own
  evidence, and kept as a local branch plus a patch. Nothing is pushed, and the
  checkout is never written to. Every precondition is checked before the first
  model call.
- **`whetstone report --format sarif`.** SARIF 2.1.0 for code-scanning upload.
  Killed and rejected findings are left out.

### Changed

- **The first run on a project sweeps every file.** Scoping it to the diff from
  the base branch checked almost nothing on a clean branch, and on a repository
  without that branch it refused to start, so `whetstone demo` followed by
  `whetstone run` failed. Later runs still check only what changed.
- **Notes from the model are no longer listed as unchecked work.** What a hunt
  said while doing its job used to appear under "Not everything was checked";
  it now has its own collapsed section in the UI and the HTML report, and a
  one-line count in the terminal.

- **rendered-ui starts one browser per capture run, not one per render.**
  Every render still gets its own browser context, so the second pass is
  still a fresh layout. A browser that dies is relaunched for the next
  render. 6 checks at 3 viewports went from 46 s to 22 s (#42).
- **The fix stage's prompt asks for a regression test built from the
  reproduction's input**, traced against the unfixed code before returning.
  The prompt asks; the existing check that the test fails without the fix is
  what enforces it. Every refused fix on record was a test that also passed on
  the buggy code. On one finding the old prompt verified 17 of 22 attempts and
  the new one 13 of 13: suggestive, not conclusive (one-sided Fisher p = 0.08).
- **A candidate already in the queue stops after the hunt.** Re-reproducing and
  re-falsifying known findings was measured at 72% of one run's spend (#59a).
  Queued findings graded C or not graded, and ones sent back with
  `needs_evidence` and not re-graded since, are still judged again.
- **The falsifier may no longer kill a finding for being too small.** The
  measured flap in #33 was entirely about that judgement. A real but minor
  defect is now confirmed with a lowered `severity_adjustment`.

### Fixed

- **Progress spinners are ASCII.** Rich's default spinner is braille, which a
  cp1252 console cannot encode, so the first progress line would have ended
  `debug` with a UnicodeEncodeError.
- **The test suite stopped leaking Docker images.** The sandbox image fixture
  built a new tag for every test and never removed it; it is now built once per
  session and removed at the end.

- **Reproductions no longer run on your checkout.** In both `run` and
  `debug`, the model-written test ran writable against the live files, and
  anything it changed stayed changed. It now runs on a throwaway copy of the
  files git lists, read from disk, so uncommitted and untracked files and
  submodule working trees are included and nothing in your repository, git
  metadata included, is written. The copy has no `.git`. Outside a git repository
  `debug` refuses, and `run` executes no reproduction, so its findings grade
  at most C (#71).
- **`budget.ceiling.usd_per_run` bounds the run, not each lens.** Both
  built-in model-driven lenses now spend from one budget the runner owns, so
  once recorded spend reaches the ceiling, no later stage of either starts
  (#43). A stage is charged when it finishes, so a run can end above the
  ceiling by up to one stage's cost. A third-party pack
  shares it only if it parents its `Budget` to `RunContext.run_budget`.
- **Boundary patterns that can match nothing are refused at load.** `./x`,
  absolute paths, `..`, backslash separators, stray whitespace, a leading `#`,
  and a `!` negation in `never_touch` all validated and then protected or
  scanned nothing (#10).
- **`connect()` no longer prints a state path it cannot vouch for.** It may be
  holding a configured `state_dir`, so its error elides the path (#73).
- **A finding's stored path follows the latest run.** A finding first seen on
  Windows kept `src\app.py` forever, and mixed separators sorted
  inconsistently in `findings` (#6).
- **`connect()` reports a state path that is a file as `StateDirError`.** It
  ran `mkdir` itself, so an existing file there escaped as a bare
  `FileExistsError` instead of the message `paths.state_root` already gives
  (#7).
- **An unstamped database that already has tables is refused as
  `SchemaVersionError`.** `user_version == 0` meant unstamped, not fresh, so a
  foreign `findings` table died inside `executescript` with
  `OperationalError: no such column: state` (#7).

## 0.1.1

The first version that reaches PyPI. Identical to 0.1.0 in every line of
shipped code — the difference is one pinned action in the release workflow.

`v0.1.0` was tagged, verified on four legs, built, and then failed at the
publish step:

```
InvalidDistribution: Invalid distribution metadata:
  '2.5' is not a valid metadata version
```

`pypa/gh-action-pypi-publish@v1.12.4` bundles a twine that predates metadata
version 2.5, which hatchling emits because `license = "AGPL-3.0-or-later"` is a
PEP 639 SPDX expression carried as `License-Expression`. So it failed at the
action's own LOCAL validation, before any upload — Trusted Publishing was never
exercised and nothing about the PyPI configuration was wrong. A current twine
passes both artifacts unchanged.

**`v0.1.0` is not deleted, and could not be.** The `v*` ruleset forbids deleting
or force-updating a release tag so that a published version can never later
point at different code. It applies to a tag that failed to publish too, which
is the rule costing something rather than being free — and moving it would have
been the first exception, on the first release. It stays as the record that this
happened.

## 0.1.0

Tagged, never published. See above.


### Added

- **`whetstone ui` — a local control plane.** Four tabs over the same store the
  CLI reads: findings (with deciding), run (with live progress), trust and cost.
  Binds `127.0.0.1`, requires a per-session token on every API call, and
  validates the `Host` header against an allowlist. It never edits
  `whetstone.yaml` and never runs your project's commands. Behind the `ui`
  extra; see [docs/control-plane.md](docs/control-plane.md).
- **One read model.** `whetstone/readmodel.py` decides every derived fact once —
  whether a finding was *killed*, whether it was graded at all, whether a run
  finished. The CLI, the HTML report and the API all render from it, so the
  three cannot come to disagree about a verdict.
- **Runs are single-flight per project**, enforced by an OS advisory lock rather
  than one held inside a process. A run started in a terminal blocks the browser
  button and vice versa. The kernel releases it when the holder dies, including
  if it is killed, so a crashed run cannot wedge the project.

### Fixed

- **`rendered-ui` spent money and recorded nothing.** It built a budget, wrapped
  its provider, and had four early returns after the drive stage had been
  charged for — none of which wrote a cost record.
- **Cost records were keyed by run alone** while carrying a `"lens"` field, so a
  second lens writing one silently overwrote the first. Now `<run>.<lens>.json`,
  with the lens name sanitised and case-folded — `Foo` and `foo` are one file on
  Windows and macOS.
- **An absent cost record no longer reads as zero.** A malformed `spent_usd` is
  named rather than silently summed as `0.0`.
- **`list_findings` had no unique tiebreaker.** `subject` is a file path and is
  routinely shared, so identical rows were ordered by whatever SQLite chose.
- **Opening a fresh database concurrently failed about half the time.**
  Switching to WAL takes an exclusive lock and SQLite returns BUSY for it
  immediately rather than invoking the busy handler, so the connection timeout
  did not cover it. The control plane's first page load opens three connections
  at once, so a new project met this on its first screen.
- **`severity` reached the terminal unescaped.** Both it and `grade` are plain
  TEXT with no CHECK constraint, so a value from another build could raise a
  markup error and destroy the listing as it printed.

### Changed

- `execute_run` takes an optional lens-agnostic `on_event` callback for progress.
- `run_doctor` takes `execute_commands=False` for surfaces that must not run
  the project's own commands. The CLI is unchanged and still verifies by
  executing.

### Known

- **The falsifier returns opposite verdicts on identical code across runs**
  ([#33](https://github.com/RitvikDayal/whetstone/issues/33)). Nine runs on one
  candidate split 3 confirmed / 6 refuted, which establishes *that* it flips and
  not how often. Read the issue before relying on a grade.
- **`budget.ceiling.usd_per_run` is enforced per lens, not per run**
  ([#43](https://github.com/RitvikDayal/whetstone/issues/43)). The run screen
  says so where the number is shown.
- **`budget.ceiling.calls_per_day` is accepted and not enforced.** Whetstone
  keeps no cross-run accounting; both model-driven lenses report this rather
  than dropping it silently.

### The rest of what 0.1.0 is

Everything above landed on top of the work this version is mostly made of: the
evidence pipeline — hunt, reproduce in a container, falsify in a separate
process, grade — running over three lenses (`hygiene`, `code-defects`,
`rendered-ui`), a queue with six dispositions, earned per-lens autonomy, GitHub
Issues and PR sinks, and a self-contained HTML report.

**There is no earlier release to compare against.** An earlier draft of this
file had 0.1.0 as a shipped version with the control plane listed under
"Unreleased" above it. No `v0.1.0` tag was ever pushed and nothing was ever
published, so that would have described a release that did not exist and
excluded a feature that is in this one. First tag, first publish, everything
in it.
