"""Debug and fix: the two commands that turn the writer into something a person
can reach.

M1b-2 built every part of fixing a finding -- the worktree, the implement
stage, verification by replaying the finding's own evidence -- and nothing
outside the test suite called them. `fix_finding` is that caller. `report_bug`
is the other door into the pipeline: a person already knows something is
wrong, so the hunt is skipped and the controller goes straight to executing a
reproduction of what they described.

A HUMAN REPORT IS NOT FALSIFIED. The falsifier's job is deciding whether a
finding deserves a person's attention, and a person filing it has answered
that. What still has to be earned is that the behaviour HAPPENS, which is the
controller's exit code, exactly as for a hunted finding.

NOTHING HERE PUBLISHES. A verified fix becomes a local branch and a patch
file; sending it anywhere is a person's act, and the guard test in
`test_invariants.py` covers this module like every other.

SPEND IS REFUSED BEFORE IT HAPPENS. Every precondition a fix could fail on --
no sandbox, no test command, no reproduction to replay -- is checked before the
first model call, because a fix that can never be verified is money spent on a
diff nobody may trust.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .budget import Budget, BudgetedProvider, write_cost_record
from .config.model import WhetstoneConfig
from .errors import WhetstoneError
from .grade import Grade
from .lenses.base import Candidate, Evidence, EvidenceKind, RunContext, dedupe_key
from .lenses.code_defects.implement import implement
from .lenses.code_defects.reproduce import reproduce
from .provider.base import Provider
from .queue.dispositions import Disposition, DispositionError
from .queue.dispositions import apply as apply_disposition
from .sandbox import availability
from .scope.resolver import is_write_forbidden
from .severity import Severity
from .store.findings import Finding, list_findings, upsert
from .verify import replay, verify
from .worktree import _git, snapshot, worktree

LENS = "code-defects"
# Distinct from the hunt's "defect" so a person's report and a hunted finding at
# the same address are two rows: one was judged by a falsifier, one was not.
# Suffixed with a hash of the report so two different bugs filed against one
# file are two findings, while the same report filed twice is one.
REPORTED_RULE = "reported"


def _reported_rule(what: str) -> str:
    text = " ".join(what.split()).lower()
    return f"{REPORTED_RULE}-{hashlib.sha256(text.encode('utf-8')).hexdigest()[:8]}"


class FixError(WhetstoneError):
    """A fix or a report refused before anything was spent."""


@dataclass
class FixOutcome:
    finding_id: str
    implemented: bool = False
    verified: bool = False
    reasons: list[str] = field(default_factory=list)
    summary: str | None = None
    changed_files: list[str] = field(default_factory=list)
    branch: str | None = None
    commit: str | None = None
    patch: str | None = None
    cost_usd: float = 0.0


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _runtime(cfg: WhetstoneConfig) -> tuple[dict[str, Any], str, str]:
    """(lens options, test command, sandbox image), or why a fix cannot run."""
    lens_cfg = cfg.lenses.get(LENS)
    options = lens_cfg.model_dump(exclude_none=True) if lens_cfg else {}
    test_command = cfg.environment.commands.test
    if not test_command:
        raise FixError(
            "`environment.commands.test` is not declared, so nothing could "
            "execute a reproduction or verify a fix. Nothing was spent."
        )
    image = (options.get("options") or {}).get("sandbox_image")
    blocked = availability(image if isinstance(image, str) else None)
    if blocked is not None:
        raise FixError(
            f"{blocked.reason} Set `lenses.{LENS}.options.sandbox_image`. "
            "Nothing was spent."
        )
    return options, test_command, image


def _provider(cfg: WhetstoneConfig, provider: Provider | None) -> Provider:
    if provider is not None:
        return provider
    from .provider.registry import get_provider

    return get_provider(cfg.model.provider or "claude-cli")


def _context(project_root: Path, root: Path, options: dict, run_id: str) -> RunContext:
    return RunContext(
        project_root=project_root,
        state_root=root,
        files=(),
        tier="deep",
        lens_options=options,
        run_id=run_id,
    )


def _spend(budget: Budget) -> float:
    return round(sum(c.cost_usd or 0.0 for c in budget.ledger), 6)


# -- debug: a person's report, reproduced by the controller ----------------------


def report_bug(
    conn: sqlite3.Connection,
    cfg: WhetstoneConfig,
    project_root: Path,
    root: Path,
    *,
    what: str,
    where: str,
    scenario: str | None = None,
    provider: Provider | None = None,
) -> tuple[Finding, list[str]]:
    """Reproduce a reported bug and queue it. Returns the finding and skips.

    Graded A only when the controller executed a reproduction and the defect
    happened. Anything less is C, with the reason -- a report nobody could
    reproduce is still worth keeping, and must never look like one that was.
    """
    if not what.strip() or not where.strip():
        raise FixError("a report needs both what is wrong and where.")
    rule = _reported_rule(what)
    key = dedupe_key(LENS, rule, where.strip())
    if conn.execute(
        "SELECT 1 FROM findings WHERE dedupe_key = ? AND state = 'rejected'", (key,)
    ).fetchone():
        raise FixError(
            "this exact report was rejected earlier, and a rejection is "
            "permanent. Nothing was spent."
        )
    options, test_command, image = _runtime(cfg)
    _toplevel(project_root)
    run_id = f"debug-{uuid.uuid4().hex[:12]}"
    budget = Budget(ceiling_usd=cfg.budget.ceiling.usd_per_run)
    candidate = {
        "subject": where.strip(),
        "observation": what.strip(),
        "failure_scenario": (scenario or what).strip(),
    }
    ctx = _context(project_root, root, options, run_id)
    try:
        # The reproduction runs, writable, on a snapshot of the checkout as it
        # is now, so a bug in uncommitted code still shows and the checkout
        # itself is never written to (#71).
        with snapshot(project_root, run_id=run_id) as work:
            ctx = _context(work, root, options, run_id)
            reproduction, skips = reproduce(
                candidate,
                ctx,
                BudgetedProvider(_provider(cfg, provider), budget, subject=where),
                test_command,
                image,
            )
    finally:
        write_cost_record(
            state_root=root, run_id=run_id, lens=LENS, tier="deep",
            budget=budget, on_skip=ctx.skip,
        )

    executed = bool(reproduction["executed"])
    if reproduction["reproduced"] and reproduction["has_runnable_artifact"]:
        grade, why = "A", (
            "graded A: reported by a person and reproduced by the controller's "
            "own execution. Not falsified -- the person who filed it has "
            "already judged it worth attention."
        )
    elif executed:
        grade, why = "C", (
            f"graded C: the controller ran a reproduction and it came back "
            f"{reproduction['verdict']}, so the reported behaviour was not shown "
            f"to happen."
        )
    else:
        grade, why = "C", (
            f"graded C: no reproduction was executed ({reproduction['verdict']})."
        )
    title = what.strip().splitlines()[0][:120]
    data = {
        "grade": grade,
        "grade_reason": why,
        "source": "reported",
        "observation": candidate["observation"],
        "root_cause_hypothesis": None,
        "failure_scenario": candidate["failure_scenario"],
        "reproduction": {
            "verdict": reproduction["verdict"],
            "executed": executed,
            "reproduced": reproduction["reproduced"],
            "has_runnable_artifact": reproduction["has_runnable_artifact"],
            "provenance": reproduction.get("provenance"),
            "payload": reproduction.get("payload"),
        },
        "falsify": None,
    }
    found = Candidate(
        lens=LENS,
        rule_id=rule,
        subject=candidate["subject"],
        title=title,
        detail="\n\n".join([why, candidate["observation"]]),
        severity=Severity.medium,
        evidence=Evidence(
            kind=EvidenceKind.repro if executed else EvidenceKind.critique,
            summary=f"{grade}: {title}",
            data=data,
        ),
        grade=Grade(grade),
        grade_reason=why,
    )
    upsert(conn, found, run_id, _now())
    (row,) = [f for f in list_findings(conn, state=None) if f.dedupe_key == found.dedupe_key]
    return row, [*skips, *ctx.skips]


# -- fix: implement, verify, keep -----------------------------------------------


def _inputs(finding: Finding) -> tuple[dict, dict, dict, str | None]:
    """(candidate, reproduction, verdict, artifact) rebuilt from the stored
    evidence, in the shapes the stages were written against."""
    data = (finding.evidence or {}).get("data") or {}
    stored = data.get("reproduction") or {}
    payload = stored.get("payload") or {}
    artifact = payload.get("artifact") or {}
    candidate = {
        "subject": finding.subject,
        "observation": data.get("observation") or finding.title,
        "root_cause_hypothesis": data.get("root_cause_hypothesis"),
        "failure_scenario": data.get("failure_scenario"),
    }
    # `artifact` at the top level: implement.py reads it there, while the
    # stored record keeps it inside the reproducer's payload.
    reproduction = {**stored, "artifact": artifact or None}
    verdict = data.get("falsify") or {}
    content = artifact.get("content") if stored.get("reproduced") else None
    return candidate, reproduction, verdict, content


def _toplevel(project_root: Path) -> Path:
    top = _git(project_root, ["rev-parse", "--show-toplevel"], check=False)
    if not top:
        raise FixError(f"{project_root} is not inside a git repository, so there "
                       "is nowhere isolated to run in. Nothing was spent.")
    return Path(top)


def fix_finding(
    conn: sqlite3.Connection,
    cfg: WhetstoneConfig,
    project_root: Path,
    root: Path,
    finding: Finding,
    *,
    provider: Provider | None = None,
) -> FixOutcome:
    """Write a fix in an isolated worktree, verify it, and keep it if verified.

    Kept means a local branch `whetstone/fix-<id>` plus a patch under the state
    directory. The user's checkout is never written to.
    """
    if finding.lens != LENS:
        raise FixError(f"only {LENS} findings can be fixed; this one is {finding.lens}.")
    if finding.state == "rejected":
        raise FixError("this finding was rejected, which is permanent. Nothing was spent.")
    candidate, reproduction, verdict, artifact = _inputs(finding)
    if not artifact:
        raise FixError(
            "this finding has no executed reproduction, so a fix could never be "
            "verified against it. Re-file it with `whetstone debug` to get one. "
            "Nothing was spent."
        )
    options, test_command, image = _runtime(cfg)
    repo = _toplevel(project_root)
    relative = project_root.resolve().relative_to(repo.resolve())
    base = _git(repo, ["rev-parse", "HEAD"])

    short = finding.id[:8]
    run_id = f"fix-{short}-{uuid.uuid4().hex[:6]}"
    outcome = FixOutcome(finding_id=finding.id)
    budget = Budget(ceiling_usd=cfg.budget.ceiling.usd_per_run)
    ctx = _context(project_root, root, options, run_id)
    try:
        with worktree(repo, base, run_id=run_id) as tree:
            work = tree / relative
            if not work.resolve().is_relative_to(tree.resolve()):
                raise FixError(
                    f"{relative} resolves outside the repository at HEAD {base[:8]}, "
                    "so there is nothing isolated to fix in. Nothing was spent."
                )
            # THE BASE MUST STILL SHOW THE BUG. Verification reads "the
            # reproduction now fails" as fixed; if it already fails here (the
            # bug lives in uncommitted changes, or a later commit removed it),
            # that check would pass whatever the fix did. Checked before the
            # implement call, so a refusal costs nothing.
            code, _, _ = replay(work, artifact, test_command, image)
            _owned(work, tree, outcome)
            if code != 0:
                outcome.reasons.append(
                    f"the reproduction does not show the bug at HEAD {base[:8]} "
                    f"(pytest exit {code}), so no fix could be verified against "
                    f"it. If the bug is in uncommitted changes, commit them and "
                    f"re-run. Nothing was spent on a fix."
                )
                return outcome
            result, skips = implement(
                candidate, reproduction, verdict, work, ctx,
                BudgetedProvider(_provider(cfg, provider), budget, subject=finding.subject),
            )
            outcome.reasons += skips
            outcome.summary = result.get("summary")
            # Repo-relative, from git. verify() works from the project root.
            outcome.changed_files = list(result.get("changed_files") or [])
            # From where the project RESOLVES in the repair tree, which is where
            # git names the files: a link inside the repo makes `relative` wrong.
            inner = work.resolve().relative_to(tree.resolve()).as_posix()
            prefix = "" if inner == "." else inner + "/"
            if not result["implemented"]:
                return outcome
            _owned(work, tree, outcome)
            outcome.implemented = True
            # never_touch and .git/ bind the fix too. The edit landed in a
            # throwaway worktree; refusing here means it never leaves it.
            protected = [
                p for p in outcome.changed_files
                if is_write_forbidden(tree / p, cfg.boundaries, project_root=work)
            ]
            if protected:
                outcome.reasons.append(
                    f"the fix changed {', '.join(protected)}, which this project "
                    f"protects from writes (never_touch, .git/, or outside the "
                    f"project), so it was discarded unverified and nothing was kept."
                )
                return outcome
            # The tree verify is about to test, so _keep can prove it kept that
            # one. Everything, not a list: a rename's origin is no longer in the
            # index, and a test may touch files the fix did not.
            _git(tree, ["add", "-A"])
            tested = _git(tree, ["write-tree"])
            check = verify(
                work,
                reproduction_artifact=artifact,
                regression_test=result.get("regression_test"),
                changed_files=[p.removeprefix(prefix) for p in outcome.changed_files],
                test_command=test_command,
                image=image,
            )
            outcome.reasons += check.reasons
            _owned(work, tree, outcome)
            outcome.verified = check.verified
            _keep(repo, tree, finding, outcome, base, root, short, run_id, tested)
            if (
                outcome.verified
                and finding.state != "building"
                and not finding.rule_id.startswith(REPORTED_RULE)
            ):
                # A verified fix of a HUNTED finding is the implement decision
                # the lens's track record counts. A person's own report is not
                # evidence the hunt was right, so it never enters that ledger.
                try:
                    apply_disposition(conn, finding.id, Disposition.implement, now=_now(),
                                      unchanged_since=finding.updated_at)
                except DispositionError as exc:
                    outcome.reasons.append(f"no implement decision was recorded: {exc}")
    finally:
        outcome.cost_usd = _spend(budget)
        write_cost_record(
            state_root=root, run_id=run_id, lens=LENS, tier="deep",
            budget=budget, on_skip=outcome.reasons.append,
        )
        _record(root, run_id, outcome)
    return outcome


def _owned(work: Path, tree: Path, outcome: FixOutcome) -> None:
    """Refuse if git, asked from *work*, no longer finds the repair tree. A
    nested project has no .git of its own to mount read-only, so a sandboxed
    run could create one, and every later git command here would describe
    that repository instead."""
    top = _git(work, ["rev-parse", "--show-toplevel"], check=False)
    if not top or Path(top).resolve() != tree.resolve():
        why = (
            f"git in {work} now finds {top or 'no repository'} rather than the "
            "repair tree: something run in the sandbox made it its own "
            "repository. Nothing was kept."
        )
        outcome.reasons.append(why)  # the saved record says so, not only the CLI
        raise FixError(why)


def _keep(
    repo: Path, tree: Path, finding: Finding,
    outcome: FixOutcome, base: str, root: Path, short: str, run_id: str, tested: str | None,
) -> None:
    """Commit the change in the worktree; always keep the patch, and keep a
    branch only for a verified fix -- an unverified one is for reading."""
    _git(tree, ["add", "-A"])
    if outcome.verified and _git(tree, ["write-tree"]) != tested:
        # The suite runs with the worktree mounted writable.
        outcome.verified = False
        outcome.reasons.append(
            "the files changed while they were being verified, so what would be "
            "kept is not what passed. Kept as an unverified patch only."
        )
    if tested:
        # Commit exactly the tree that passed the boundary check and was tested;
        # whatever the tests wrote afterwards stays in the throwaway worktree.
        _git(tree, ["read-tree", tested])
    message = (
        f"fix: {finding.title[:64]}\n\n{outcome.summary or ''}\n\n"
        f"Whetstone finding {finding.id}. "
        f"{'Verified' if outcome.verified else 'NOT verified'}: "
        f"{' '.join(outcome.reasons)}"
    )
    _git(tree, ["-c", "user.name=Whetstone", "-c", "user.email=whetstone@localhost",
                "-c", "commit.gpgsign=false", "commit", "-q", "-m", message])
    head = _git(tree, ["rev-parse", "HEAD"])
    outcome.commit = head
    diff = _git(tree, ["diff", "--no-ext-diff", "--no-textconv", "--binary", base, head]) or ""
    outcome.patch = str(_write_state(root, f"{run_id}.patch", diff + "\n"))
    if outcome.verified:
        # The whole id: an eight-character prefix two findings can share, and
        # this ref is force-moved.
        branch = f"whetstone/fix-{finding.id}"
        _git(repo, ["branch", "-f", branch, head])
        # Recorded only once git has it; `commit` says which attempt it holds.
        outcome.branch = branch


def _record(root: Path, run_id: str, outcome: FixOutcome) -> None:
    _write_state(root, f"{run_id}.json", json.dumps(asdict(outcome), indent=2))


def _write_state(root: Path, name: str, text: str) -> Path:
    """The one write here outside a worktree: under state_root/fixes, named
    from the run id (store id + uuid), so no model or user text reaches it."""
    target = root / "fixes" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


# A patch bigger than this is shown truncated; the file on disk is whole.
_PATCH_PREVIEW_BYTES = 200_000


def list_fixes(root: Path, finding_id: str) -> list[dict[str, Any]]:
    """Every recorded fix attempt for *finding_id*, newest first, with its patch.

    Read from `state_root/fixes`, which only `_write_state` writes. A record
    that does not parse is skipped rather than failing the list: one bad file
    must not hide every other attempt.
    """
    directory = root / "fixes"
    if not directory.is_dir():
        return []
    records = []
    for path in directory.glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("finding_id") != finding_id:
            continue
        record["recorded_at"] = datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()
        record["patch_text"] = _patch_text(directory, record.get("patch"))
        records.append(record)
    records.sort(key=lambda r: r["recorded_at"], reverse=True)
    return records


def _patch_text(directory: Path, patch: object) -> str | None:
    # Only a file inside the fixes directory: the record names its patch, and
    # a path read out of a file is not trusted to stay where it was written.
    if not isinstance(patch, str):
        return None
    path = Path(patch).resolve()
    if path.parent != directory.resolve() or not path.is_file():
        return None
    with path.open("rb") as handle:
        data = handle.read(_PATCH_PREVIEW_BYTES + 1)
    text = data[:_PATCH_PREVIEW_BYTES].decode("utf-8", errors="replace")
    return text + ("\n... (truncated)" if len(data) > _PATCH_PREVIEW_BYTES else "")


__all__ = ["FixError", "FixOutcome", "fix_finding", "list_fixes", "report_bug"]
