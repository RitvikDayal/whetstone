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


def test_a_skip_that_quotes_the_marker_is_still_a_skip():
    """A finding titled with the marker text moved a genuine coverage gap
    into the notes, where nobody reads it as one."""
    from whetstone.lenses.base import NOTE_MARKER, split_notes

    gap = f"code-defects: falsify skipped 'Parser{NOTE_MARKER}fails' at tier standard"
    note = f"code-defects: hunt{NOTE_MARKER}looked at catalog.py only"

    assert split_notes([gap, note]) == ([gap], [note])
