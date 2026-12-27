<p align="center">
  <img src="docs/images/mark.svg" width="56" alt="">
</p>

<h1 align="center">Whetstone</h1>

<p align="center">
  <strong>Finds bugs, proves each one by running it, and fixes it with a test as the receipt.</strong><br>
  Local-first. Sandboxed. Never pushes, never merges, never deploys.
</p>

<p align="center">
  <a href="https://pypi.org/project/whetstone-cli/"><img src="https://img.shields.io/pypi/v/whetstone-cli" alt="PyPI"></a>
  <a href="https://github.com/RitvikDayal/whetstone/actions/workflows/ci.yml"><img src="https://github.com/RitvikDayal/whetstone/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://scorecard.dev/viewer/?uri=github.com/RitvikDayal/whetstone"><img src="https://api.scorecard.dev/projects/github.com/RitvikDayal/whetstone/badge" alt="OpenSSF Scorecard"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-Apache--2.0-blue" alt="Apache-2.0"></a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/ui-dark.png">
  <img src="docs/images/ui-light.png" alt="The Whetstone control plane: a list of proven bugs on the left; on the right, the selected bug's expected and actual behaviour, the test that proves it, the falsifier's best argument against it, and a verified fix as a diff.">
</picture>

Most AI code tools give you an opinion: "this looks like a bug". Whetstone gives you
evidence. Every bug it reports comes with a test that **shows the bug on your code right
now**, run inside a locked-down container. A second model then tries to argue it away,
and only what survives gets an **A**. Ask it to fix one, and the fix is kept only if that
test stops showing the bug **and** a new regression test fails without the fix and passes
with it.

| | AI code reviewers | Static analysis + AI autofix | **Whetstone** |
|---|---|---|---|
| Proves a bug by running it | no | no | **yes, in a no-network container** |
| Fix verified by a test that fails without it | no | rescan only | **yes** |
| Tries to refute its own findings | no | no | **yes, a separate falsifier** |
| Runs on your machine, on your code as it is now | rarely | some | **yes, uncommitted edits included** |
| Spend ceiling per run | no | n/a | **yes, checked before every model call** |
| Touches your checkout or pushes | some do | some do | **never** |

## Try it in two minutes

You need Python 3.11+, [Claude Code](https://docs.anthropic.com/en/docs/claude-code) signed in
(Whetstone drives the `claude` CLI), and Docker running.

```bash
pipx install "whetstone-cli[ui]"      # or: uv tool install "whetstone-cli[ui]"
whetstone demo                         # a small shop project with three planted bugs
cd whetstone-demo
whetstone run                          # hunt for bugs and prove each one  (about 80 s, $0.25)
whetstone ui                           # the queue, the proof, and a Fix it button
```

`whetstone demo` creates a git repository whose tests all pass and whose code has three
real bugs, and builds the sandbox image the reproductions run in.

The hunt is a model reading code, so it can miss things: on the demo it usually proves the
`paginate` and `clamp` bugs and misses the discount one. That is what `debug` is for.
When you already know what is broken, describe it and skip the hunt:

```bash
whetstone debug "discounted(100, 10) returns 110, not 90" --where catalog.py --fix
```

<p align="center">
  <img src="docs/images/debug-fix.svg" alt="Terminal output of whetstone debug --fix: the bug is reproduced in the sandbox and graded A, then a one-line fix and a regression test are written, verified, and kept as a local branch, for under three cents.">
</p>

In the UI, **Fix it** does the same from the finding you are reading, and shows the
verified diff:

<p align="center">
  <img src="docs/images/ui-fix.png" width="720" alt="The Fix section of a finding in the Whetstone UI: a verified fix, its summary, the local branch it was kept on, and the diff that swaps clamp's max(high, min(low, value)) for max(low, min(high, value)), plus a new regression test.">
</p>

## How it works

```mermaid
flowchart LR
    H["hunt<br/>a model reads the code<br/>from several angles"] --> R["reproduce<br/>a pytest that must fail,<br/>run in a sandbox"]
    R --> F["falsify<br/>a separate model<br/>tries to refute it"]
    F --> G{"grade"}
    G -->|"A: reproduced + survived"| Q["your queue"]
    G -->|"D: refuted"| K["kept, marked killed"]
    Q --> X["fix<br/>in a throwaway worktree"]
    X --> V{"verify"}
    V -->|"repro now passes and<br/>new test fails without fix"| B["local branch<br/>+ patch"]
```

- **The grade comes from what happened, not what the model said.** The controller runs
  the reproduction itself, in a container with no network, no capabilities and only a
  copy of your project mounted. A model's confidence is recorded and never used.
- **Findings you rejected stay rejected.** Decisions survive re-runs, and a finding
  already in the queue is not paid for twice.
- **Spend has a ceiling.** `budget.ceiling.usd_per_run` is checked before every model
  call, so a run stops starting new stages once it is reached; the stage already running
  finishes, so the total can pass the ceiling by up to one stage. Every stage's cost is
  recorded and shown.
- **Your files are never written.** Reproductions run on a snapshot, fixes in a
  throwaway git worktree. A verified fix is a local branch named `whetstone/fix-<id>`;
  pushing it is yours to do.
- **SARIF out.** `whetstone report --format sarif` puts findings on your pull requests
  as code-scanning annotations.

## Install

```bash
pipx install "whetstone-cli[ui]"          # the CLI and the local web UI
pipx install "whetstone-cli[ui,browser]"  # plus the rendered-ui lens (then: playwright install chromium)
pip install whetstone-cli                 # the bare CLI, e.g. for hygiene checks in CI
```

Then, in your own project:

```bash
whetstone init      # asks a few questions and verifies every answer by running it
whetstone doctor    # re-checks the config against reality: git, Docker, the sandbox, the model
```

Reproductions need a sandbox image with your test runner in it. `whetstone demo` shows
the smallest one (`FROM python:3.12-slim` plus `pip install pytest`); for your project,
use an image that can run your test suite with no network.

From a checkout, for development:

```bash
git clone https://github.com/RitvikDayal/whetstone
cd whetstone
uv sync --all-groups --all-extras
npm --prefix src/whetstone/ui ci && npm --prefix src/whetstone/ui run build
```

Every setting in `whetstone.yaml` is described in
[docs/configuration.md](docs/configuration.md).

## Commands



```bash
whetstone demo      # create a sample project with planted bugs, to try it on
whetstone init      # interactive setup; verifies every answer by running it
whetstone doctor    # re-verifies the config against reality
whetstone run       # find issues
whetstone findings  # list what it found
whetstone decide    # accept, reject, defer, hand off - the decision survives re-runs
whetstone debug     # reproduce a bug you already know about, and optionally fix it
whetstone fix       # write a fix for a finding, verify it, keep it as a branch
whetstone report    # write a shareable HTML report, or SARIF with --format sarif
whetstone ui        # the same queue, in a browser  (needs the `ui` extra)
whetstone version   # print the installed version
```

### `whetstone ui`

A local page showing the same queue `whetstone findings` prints, in the same
order, with the same verdicts -- one projection feeds both, and a test drives a
real browser to check the terminal and the DOM agree. Select a finding to see its
proof: expected against actual, the reproduction test, the falsifier's strongest
argument against it, and what it cost. **Fix it** writes and verifies a fix
without leaving the page, and shows the diff. `j`/`k` move through the list and
`/` filters it.

It binds `127.0.0.1` and requires a per-session token on every API call.
**Localhost is not a security boundary:** any page in your browser can reach a
local server, and an attacker's domain can re-resolve to `127.0.0.1` and become
same-origin with it. The token and a `Host` check are the two things that stop
those, and neither substitutes for the other.

The token is printed only if you ask for it with `--print-url`. Read
[docs/control-plane.md](docs/control-plane.md) before exposing it to anything.

Four tabs: **findings** (with deciding), **run** (with live progress),
**trust** and **cost**. Deciding here is the same act as `whetstone decide` --
one projection feeds both surfaces and the API delegates to the same function,
so the two cannot disagree about what a decision means.

Runs are one at a time per project, enforced by an OS lock rather than in
process: a run started in a terminal blocks the button, and the button blocks
that terminal.

### Exit codes

| Command | 0 | non-zero |
|---|---|---|
| `doctor` | every check passed or was skipped | any check FAILed |
| `run` | at least one lens ran | **no lens ran at all**, or the config could not be loaded |
| `findings` | listed (possibly nothing) | bad `--state`, or the config could not be loaded |
| `report` | written | `--out` refused, or the config could not be loaded |

`run` exiting 0 does **not** mean nothing was found — a run that did its job
and found something is a success, and `doctor` is the gate for broken
infrastructure. But a run in which **no lens ran** exits 1: a config with no
`lenses:` key, or with every lens disabled or unavailable, examines nothing,
and "nothing was checked" must never be indistinguishable from "nothing is
wrong". Whatever could not run is printed under **Not everything was checked**,
and the same list is carried into the HTML report.

If the last run did not finish — you pressed Ctrl-C, or a lens failed partway —
`findings` and `report` both say so before showing anything. A partial run's
empty result is not a clean bill of health.

## The hygiene lens

Two mechanical checks, no model calls.

`deps` audits your project's declared dependencies with
[pip-audit](https://pypi.org/project/pip-audit/), which you install yourself
(`uv tool install pip-audit`). It audits the project, not whatever Python
environment Whetstone happens to be running in: a PEP 621 `[project]` table is
resolved from `pyproject.toml`, otherwise `requirements.txt` is read. A layout
it cannot audit — a `setup.cfg`-only project, a `pyproject.toml` with no
`[project]` table — is reported as unchecked rather than quietly swapped for
something it can audit.

`coverage` reads an existing `coverage.xml` and flags line coverage below a
floor. It never runs your test suite; you generate the file.

```yaml
lenses:
  hygiene:
    enabled: true
    only: [coverage]        # optional: restrict to named detectors
    severity_floor: high    # optional: findings below this are not recorded
    options:
      coverage_floor: 80    # default 60
```

Pack-specific settings go under `options`. Everything above it is a key the
core understands, and a typo there fails validation rather than being accepted
as a setting that does nothing.

`coverage_floor` must be a number greater than 0 and no greater than 100. `0`
is rejected because a floor nothing can fall below is the check turned off
while looking exactly like a clean project. Because `options` is pack-specific
the core cannot type it at load time, so an out-of-range, non-numeric, or
boolean value loads fine and is reported as a skip when the run executes —
coverage is not evaluated at all in that case.

`only` names detectors: `deps` and `coverage`. An entry matching neither is
reported as a skip rather than silently selecting nothing.

### Boundaries do not apply to this lens

`boundaries.include` and `boundaries.exclude` narrow the files a **file-scoped**
lens examines. The hygiene lens is **project-scoped**: both detectors read paths
they choose themselves — `coverage.xml`, your dependency manifest — so those
patterns do not narrow it. Writing `exclude: ["coverage.xml"]` will not stop a
coverage finding.

That is not left to be discovered. When boundaries are configured and a
project-scoped lens is enabled, the run records a skip line saying the patterns
did not apply. A lens declares which it is with a `scope` attribute; anything
that does not declare is treated as file-scoped.

Because nothing project-scoped reads the file list, a run made up entirely of
project-scoped lenses does not resolve files at all, and works in a directory
that is not a git repository.

## The code-defects lens

Model-driven, and every claim with a physical referent is recomputed rather than
believed. A hunt stage proposes candidates along several angles; the controller
executes the reproduction **itself**, inside a container, using your project's own
declared test command; a falsifier runs in a separate process, is denied the
hunter's hypothesis, and is told to kill the finding. The grade comes from what
the controller observed, never from the model's confidence in itself — which is
recorded and then deliberately never read.

It costs real money and is off at `tier: quick`. A candidate already in the
queue stops after the hunt: it is named in the run output and not reproduced or
falsified again, which is where most of a repeat run's money used to go. The
exceptions are judged again, and cost again: a queued finding graded C or not
graded, and one sent back with `needs_evidence` that has not been re-graded
since.

## Debugging and fixing

When you already know something is wrong, skip the hunt:

```bash
whetstone debug "average_price crashes on an empty list" --where orders.py:12 --fix
```

The controller asks for a pytest reproduction of what you described and runs it
in the sandbox. The finding is graded A only if the bug actually happened. A
report you filed is not sent to the falsifier: deciding whether it deserves
attention is what you did by filing it.

`--fix`, or `whetstone fix <id>` for any reproduced finding in the queue, writes
the smallest fix in a throwaway git worktree and verifies it by replaying the
evidence: the original reproduction must stop passing, and the new regression
test must fail with the fix reverted and pass with it. A verified fix is kept as
a local branch `whetstone/fix-<id>` and a patch under the state directory. Your
checkout is never written to, and nothing is pushed.

`debug` runs its reproduction on a throwaway snapshot of your checkout as it is
now, uncommitted and untracked files included, so the bug you see is the one
reproduced and your files are never written to. It needs a git repository, and
checks for a test command and a sandbox before its first model call.
`fix` also needs an executed reproduction, and replays it at HEAD before the
fix is written: if the bug does not show there, it stops without spending
anything on a fix. With `debug --fix`, the reproduction has already been paid
for by then. Both exit 0 only on success, so they script cleanly.

## SARIF

```bash
whetstone report --format sarif     # writes whetstone.sarif
```

Upload it with `github/codeql-action/upload-sarif` and findings appear as PR
annotations and in the Security tab. Findings the falsifier killed and findings
you rejected are left out; the dedupe key rides along as a fingerprint so the
same finding is tracked across runs.

## The rendered-ui lens

Defects that only exist when the app is running. A drive stage reads your markup
and proposes pairs of elements worth measuring; the controller renders the page
at each declared viewport, measures both bounding boxes, and computes the
intersection. A model saying two things overlap is a proposal. Two measured
rectangles that intersect is evidence.

Everything is measured twice, in separate browser contexts. Animations, web fonts
and async render make a single measurement a coin flip, so anything that does not
reproduce is dropped with the reason recorded.

```yaml
lenses:
  rendered-ui:
    enabled: true
    options:
      base_url: "http://127.0.0.1:3000"   # required; the browser is pinned to it
      viewports: [[1280, 800], [390, 844]]
      min_overlap_px: 4                    # below this is rounding, not a defect
```

The browser is pinned to that origin by scheme, host and port — not by prefix —
and the origin is re-checked before every measurement, so a page that redirects
cannot be reported as evidence about your app.

## Status

Pre-1.0. The evidence pipeline -- hunt, reproduce in a container, falsify in a separate
process, grade -- has been run against real defects in real repositories, and each lens
has been driven end to end. CI runs the suite on Ubuntu and Windows across Python 3.11
and 3.12; the container-backed tests run only on the Linux legs, where Docker exists.
Read [Known limitations](#known-limitations) before relying on a single grade.

## Known limitations

Stated here rather than discovered later.

- **A falsifier verdict is not reproducible.** Measured 2026-08-20: the same
  borderline candidate, on the same unchanged file, ten independent runs — the
  falsifier confirmed it 3 times and refuted it 6, with one run not reaching it.
  That is the difference between grade A and grade D on identical input. Treat a
  single grade as one opinion, not a measurement.

  Two things that measurement does **not** establish, stated because it is easy
  to read more into it than it holds. Nine of the ten runs reached the falsifier
  — the tenth failed earlier, for an unrelated reason since fixed — so the split
  is 3 confirmed against 6 refuted out of **nine**, on **one** candidate. That
  fixes no rate: the 95% interval on 3-of-9 runs from about 0.12 to 0.65 and does
  not exclude a coin. And the rate that decides what any fix costs — how often
  the falsifier wrongly refutes a **genuine** defect — has never been measured at
  all. Tracked in
  [#33](https://github.com/RitvikDayal/whetstone/issues/33), which now carries
  the root-cause analysis and the measurement that has to come before a fix.

  Every one of those nine runs cited the same facts; they disagreed only on
  whether a real but minor defect was worth anyone's attention. That judgement
  is no longer a reason the falsifier may give for killing a finding. It now
  confirms a real defect and lowers its severity instead. Whether that makes
  the verdict reproducible has not been re-measured yet.
- **Reads are not sandboxed.** The container bounds the reproduction, not the
  analysis stages, and the target repository's own `CLAUDE.md` is discovered into
  every stage. Point it at code you trust.
- **No estimator.** Cost is recorded per stage after the fact; nothing predicts a
  run's spend before you start it. Set `budget.ceiling.usd_per_run`.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) has the setup and the one rule that matters:
every test is forced red against the unfixed code before it is believed green.

- [Code of Conduct](CODE_OF_CONDUCT.md) — Contributor Covenant 2.1
- [Security policy](SECURITY.md) — read this before filing anything that looks
  alarming; several behaviours are documented and deliberate
- [Changelog](CHANGELOG.md)

## Licence

Apache-2.0. See `LICENSE`. Use it at work, fork it, ship it. Contributions are
accepted under the same licence, with a `Signed-off-by` line on each commit (see
[CONTRIBUTING.md](CONTRIBUTING.md#signing-off-your-commits)).
