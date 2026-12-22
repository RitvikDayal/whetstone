"""SARIF 2.1.0 out: the queue, in the format every code-scanning surface reads.

Uploaded from CI it puts findings into GitHub's PR annotations and Security tab
with no new UI. Two filters, both about not crying wolf in someone else's
surface: a finding the falsifier killed (D) is not an alert, and neither is one
a human rejected. `partialFingerprints` carries the dedupe key so a consumer
tracks the same finding across runs the way the store does.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .. import __version__
from ..config.loader import CONFIG_NAME

_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
_LEVEL = {"critical": "error", "high": "error", "medium": "warning", "low": "note"}
# `path:12` or `path:12-20` -- the address forms hunt subjects take (#39).
_ADDRESS = re.compile(r"^(?P<path>.+?):(?P<start>\d+)(?:-(?P<end>\d+))?$")


def _repo_prefix(project_root: Path) -> str:
    """The project's path inside its repository ("" at the root). SARIF URIs
    are read against the repository, not the project."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--show-prefix"], cwd=project_root,
            capture_output=True, text=True, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    # Only the newline: whitespace at either end can belong to a directory name.
    return out.stdout.rstrip("\n") if out.returncode == 0 else ""


def _location(subject: str, project_root: Path, prefix: str = "") -> dict[str, Any] | None:
    """A physical location, or None when the subject is not a file in the
    project (a package name, a route) -- better no location than a wrong one."""
    match = _ADDRESS.match(subject)
    # The hunt accepts `src\\a.py` for `src/a.py`; so must this, on Linux too.
    path = (match["path"] if match else subject).replace("\\", "/")
    if not (project_root / path).is_file():
        return None
    uri = quote(prefix + path)
    location: dict[str, Any] = {"artifactLocation": {"uri": uri}}
    if match:
        start = int(match["start"])
        end = int(match["end"] or start)
        location["region"] = {"startLine": max(start, 1), "endLine": max(end, start, 1)}
    return {"physicalLocation": location}


def render_sarif(rows: list[dict[str, Any]], *, project_root: Path) -> str:
    """*rows* are `readmodel.finding_view` dicts, in the store's order."""
    rows = [r for r in rows if not r["killed"] and r["state"] != "rejected"]
    rules: dict[str, dict[str, Any]] = {}
    results = []
    prefix = _repo_prefix(project_root)
    # Code-scanning upload rejects a result with no location. A finding about
    # a package or a route is anchored to the project's config file, and its
    # message says where it really is.
    fallback = {"physicalLocation": {
        "artifactLocation": {"uri": quote(prefix + CONFIG_NAME)},
        "region": {"startLine": 1, "endLine": 1},
    }}
    for row in rows:
        rule_id = f"{row['lens']}/{row['rule_id']}"
        rules.setdefault(rule_id, {"id": rule_id, "name": rule_id})
        text = row["title"]
        location = _location(row["subject"], project_root, prefix)
        if location is None:
            text = f"[{row['subject']}] {text}"
        if row["grade_reason"]:
            text += f"\n\n{row['grade_reason']}"
        result: dict[str, Any] = {
            "ruleId": rule_id,
            "level": _LEVEL.get(row["severity"], "warning"),
            "message": {"text": text},
            "partialFingerprints": {"whetstoneDedupeKey/v1": row["dedupe_key"]},
            "properties": {
                "whetstoneId": row["id"],
                "grade": row["grade"],
                "state": row["state"],
                "severity": row["severity"],
            },
        }
        result["locations"] = [location or fallback]
        results.append(result)
    return json.dumps(
        {
            "$schema": _SCHEMA,
            "version": "2.1.0",
            "runs": [{
                "tool": {"driver": {
                    "name": "Whetstone",
                    "version": __version__,
                    "informationUri": "https://github.com/RitvikDayal/whetstone",
                    "rules": list(rules.values()),
                }},
                "results": results,
            }],
        },
        indent=2,
    )
