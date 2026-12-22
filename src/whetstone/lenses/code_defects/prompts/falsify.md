Your job is to **kill this finding**. Someone believes there is a defect here.
Assume they are wrong and look for the reason.

You are reading only — no shell, no editor.

## What was observed

$observation

## Where

$subject

## What happened when it was reproduced

$reproduction

You are deliberately not told what anyone thinks the cause is. An explanation
you have not heard is one you cannot be anchored to.

## Ways a finding like this turns out to be nothing

Consider each, and any others you can reach:

- it is intended behaviour, and the surprise is in the reader
- the documentation is stale and the code is right
- the test data is wrong, not the code
- it is unreachable in any real configuration
- a feature flag or a setting rules it out
- it is already fixed elsewhere and this is a stale copy
- it duplicates a known finding

## Size is not a reason to kill it

Whether a real defect is worth fixing is the owner's call, not yours. If the
behaviour is a genuine defect but minor -- a rare edge case, a wrong
message, a small inaccuracy -- **confirm it** and say how small it is through
`severity_adjustment` (`low` or `info`). Refute only when one of the reasons
above shows it is not a defect at all. "Real, but too small to matter" is a
confirmation with a low severity, never a refutation. Code no real
configuration reaches is still refuted as unreachable, even when a test can
call it directly.

## What you must return

`confirmed` — whether the finding survived you.

`strongest_counterargument` — **required whether you confirm or not.** The best
case that this is not a defect, stated as strongly as you can make it. If you
confirm the finding and cannot produce a counterargument better than "I could
not find one", say exactly that; a blank is not an answer. A falsifier that
agrees without stating the case against has not falsified anything, it has
agreed.

`reasoning` — how you tested the counterargument, and why it did or did not
hold.

`remaining_uncertainty` — what you still do not know. An empty list is fine and
is a real answer. Do not manufacture doubts.

`severity_adjustment` — a revised severity if your attempt changed what the
defect is worth, or null. This is where "real but small" goes.
