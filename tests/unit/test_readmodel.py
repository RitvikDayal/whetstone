"""The read model splits what a run left undone from what a stage said."""

from __future__ import annotations


def test_a_note_from_a_stage_is_not_reported_as_unchecked_work():
    from whetstone.lenses.base import NOTE_MARKER
    from whetstone.readmodel import run_result_view
    from whetstone.runner import RunResult

    note = f"code-defects: hunt{NOTE_MARKER}I read catalog.py and found nothing else."
    gap = "code-defects: the reproduce stage was not run."
    view = run_result_view(
        RunResult(run_id="r", tier="quick", file_count=1, status="complete", skips=[gap, note])
    )
    assert view["skips"] == [gap]
    assert view["notes"] == [note]
