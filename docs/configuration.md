# Configuration

Whetstone reads one file, `whetstone.yaml`, at the root of your project.
`whetstone init` writes a starting one; `whetstone demo` writes this:

```yaml
version: 1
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
      sandbox_image: whetstone-sandbox:py3
```

Every key is checked when the file loads. A misspelt key, a wrong type or a
pattern that could never match is an error that names the key, not a setting
that silently does nothing. Two places are looser, because lenses define them:
a misspelt key inside a lens's `options` is ignored, and a misspelt lens name
loads and is reported at run time as not installed. `whetstone doctor` loads the file and then checks
what it points at: the model, the sandbox image, and each declared command.

## Where the file is found

Whetstone looks in the current directory and walks up, stopping at the git
repository root. A `whetstone.yaml` above the repository is never used, because
it would apply another project's write barrier to this one. Outside a git
repository the walk continues to the filesystem root.

## Secrets and environment variables

Any string can include `${env:NAME}`, which is replaced by that environment
variable when the file loads. A missing variable is an error.

A key whose name says it holds a secret (`token`, `api_key`, `password`,
`client_secret` and the like) must hold exactly one `${env:...}` reference and
nothing else. A literal value is refused, so a credential cannot end up in
version control. Resolved values are redacted from every error message.

## `project`

| Key | Default | Meaning |
|---|---|---|
| `name` | required | Shown in reports and the UI. |
| `forge.base_branch` | `main` | The branch `whetstone run` diffs against to find changed files. Fix branches start from your current `HEAD`, not from this. |

## `environment.commands`

Shell commands, run from the project root.

| Key | Used by |
|---|---|
| `test` | Required for the `code-defects` lens, `debug` and `fix`. Reproductions and fix verification run it inside the sandbox image, never on your machine; with no image, nothing is executed and `debug` and `fix` refuse to start. |
| `install`, `test`, `lint`, `build` | Run by `whetstone doctor` to confirm they work. `test` runs in the sandbox image when one is usable. |
| `dev` | Recorded by `doctor` but not launched, since it runs indefinitely. |

## `boundaries`

Patterns use `.gitignore` syntax and are relative to the project root.

| Key | Default | Meaning |
|---|---|---|
| `include` | `["**/*"]` | Files a run may examine. |
| `exclude` | `[]` | Files a run skips. |

`include` and `exclude` scope the model-driven lenses. `hygiene` audits the
project as a whole and ignores them, and the run says so.
| `never_touch` | `[]` | A write barrier. These files are still analysed and can still produce findings, but Whetstone never edits them, including when writing a fix. |

A pattern that would match nothing is refused when the file loads: absolute
paths, `./` prefixes, `..`, backslashes, surrounding whitespace, a leading `#`
(read as a comment), and negations in `never_touch`.

## `budget`

| Key | Default | Meaning |
|---|---|---|
| `tier` | `quick` | `quick` makes no model calls: only the `hygiene` lens runs. `standard` runs the model-driven lenses, but `code-defects` reproduces and falsifies only high and critical candidates and lists the rest as skipped. `deep` carries every severity through. `whetstone run --tier` overrides it for one run. |
| `ceiling.usd_per_run` | none | Spend limit for one run, shared by every built-in lens. It is checked before each model call, so a run can end above it by up to one stage's cost. Each `debug` and each `fix` gets its own budget with the same limit. |
| `ceiling.calls_per_day` | none | Accepted and reported as not enforced: Whetstone keeps no accounting across runs yet. |
| `on_ceiling` | `stop_and_report` | The only value. Hitting the ceiling stops the run and lists what was not examined. |

## `model`

| Key | Default | Meaning |
|---|---|---|
| `provider` | `claude-cli` | Which model backend to call. `claude-cli` drives the `claude` command-line tool, so it uses whatever account that tool is signed in to. |

`model.model` and `model.stages` are accepted so that configs written for later
versions still load, but nothing reads them yet.

## `lenses`

One entry per lens, keyed by name: `hygiene`, `code-defects`, `rendered-ui`.

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Turn the lens off without deleting its settings. |
| `severity_floor` | none | Drop findings below `low`, `medium`, `high` or `critical`. |
| `autonomy` | `0` | The ceiling on what this lens may earn, from `0` (report only) to `3`. There is no level 4, because Whetstone never merges. A lens earns its level from its track record on this project, and this value caps it; the Trust tab in `whetstone ui` shows both. Today the level is computed and shown but no lens acts on it yet, and `rendered-ui` never goes above 1. |
| `trust` | none | `assumed` skips probation for a lens you already rely on. A lens that starts getting its findings rejected is still demoted. |
| `only` | all | `hygiene` only: restrict it to named detectors, `deps` or `coverage`. An unknown name is reported. Other lenses ignore it. |
| `options` | `{}` | Lens-specific settings, below. |

### `hygiene` options

| Option | Default | Meaning |
|---|---|---|
| `coverage_floor` | `60` | Line coverage below this, read from an existing `coverage.xml` or `reports/coverage.xml`, is a finding. Greater than 0, at most 100. |

### `code-defects` options

| Option | Default | Meaning |
|---|---|---|
| `sandbox_image` | none | Docker image the reproduction and the test command run in. Without one, nothing is executed and findings cannot reach grade A. `whetstone demo` builds `whetstone-sandbox:py3`. |
| `angles` | three built-in angles | List of things the hunt looks for, one model call each: error handling, boundaries, and state and lifetime by default. |
| `max_findings_per_angle` | `2` | Upper bound on candidates per angle. |
| `effort` | `medium` | Reasoning effort passed to the model for each stage. |

### `rendered-ui` options

| Option | Default | Meaning |
|---|---|---|
| `base_url` | required | Your running app. The browser is pinned to this origin. Without it the lens is skipped, and the run says why. |
| `viewports` | `[[1280, 800]]` | Width and height pairs to render at. |
| `min_overlap_px` | `4` | Overlaps smaller than this are rounding, not defects. |
| `stability_tolerance` | `0.25` | How much the two measurements of one overlap may differ and still agree. Values above 1.0 are clamped, and the run says so. |
| `max_checks` | `6` | Upper bound on element pairs measured. |
| `effort` | `medium` | Reasoning effort for the drive stage. |

Needs the `browser` extra: `pipx install "whetstone-cli[browser]"`.

## `sinks`

Where findings are published. The default, `[{kind: dashboard}]`, is the local
store behind `whetstone ui` and `whetstone report`, and it is the only sink in
this version. Any other `kind` is accepted and reported on every run as not
published, so findings never vanish quietly.

## `state_dir`

Where Whetstone keeps its database, run logs and fix patches. By default it is
`~/.whetstone/<hash of the project path>`, outside the repository, so nothing
Whetstone writes appears in `git status`. Set it to put state somewhere else; it may use
`${env:...}`. A relative path is taken from the project root. The project
directory itself is refused, and so is a folder synced by Dropbox, OneDrive,
iCloud or a similar service, because sync corrupts a live SQLite database.

## Accepted but not read yet

`version`, `project.forge.kind`, `project.forge.repo`, `environment.app`,
`context.decisions` and `context.docs` validate, so configs written for planned
features load today, but no lens reads them yet. Settings for the browser lens
live in `lenses.rendered-ui.options`, not `environment.app`.
