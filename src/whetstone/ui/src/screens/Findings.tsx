import { useEffect, useMemo, useRef, useState } from 'react'
import { money, readProof } from '../evidence'
import { ApiError, apiGet, apiPost, streamEvents } from '../session'
import {
  DISPOSITIONS,
  type Disposition,
  type Finding,
  type FixEvent,
  type FixRecord,
  type RunView,
} from '../types'

// EVERY STRING RENDERED HERE IS UNTRUSTED. Finding titles, details, grade
// reasons, reproduction tests and patches are model output derived from the
// contents of a repository the user did not necessarily write. React escapes
// text children by default and that default is the whole defence: there is no
// raw-HTML rendering anywhere in this app, no markdown renderer, and a test
// greps for both.

function Banner({ run }: { run: RunView | null }) {
  // NO RUN AT ALL is not the same as a clean run, and rendering both as silence
  // is how a project nobody has checked reads as a project with no problems.
  if (run === null) {
    return (
      <div className="banner banner-quiet">
        No run has been recorded for this project. Nothing has been checked yet
        &mdash; start one from the <strong>run</strong> tab.
      </div>
    )
  }
  const notes = run.notes ?? []
  return (
    <>
      {!run.finished && (
        <div className="banner banner-alarm">
          <strong>This run did not finish</strong> &mdash; status{' '}
          <code>{run.status}</code>. What follows is a partial record of a
          partial run: a finding that is absent may simply never have been
          looked for.
        </div>
      )}
      {run.skips.length > 0 && (
        <details className="banner banner-warn" open={run.skips.length <= 2}>
          <summary>
            <strong>Not everything was checked.</strong>{' '}
            <span className="muted">
              {run.skips.length} gap{run.skips.length === 1 ? '' : 's'} in this run
            </span>
          </summary>
          <ul>
            {run.skips.map((skip, i) => (
              <li key={i}>{skip}</li>
            ))}
          </ul>
        </details>
      )}
      {notes.length > 0 && (
        <details className="banner banner-quiet">
          <summary>
            Notes{' '}
            <span className="muted">({notes.length})</span>
          </summary>
          <ul>
            {notes.map((note, i) => (
              <li key={i}>{note}</li>
            ))}
          </ul>
        </details>
      )}
    </>
  )
}

function Verdict({ finding }: { finding: Finding }) {
  // THE WORD, not the letter. A grade D rendered as a bare "D" is a distinction
  // a skimming reader does not make, and a killed finding looking identical to
  // a confirmed one is exactly the defect `readmodel` carries `killed` for.
  if (!finding.graded) {
    return (
      <span className="verdict verdict-none" title="This lens does not grade.">
        not graded
      </span>
    )
  }
  if (finding.killed) {
    return <span className="verdict verdict-killed">D &mdash; killed</span>
  }
  return <span className={`verdict verdict-${finding.grade}`}>{finding.grade}</span>
}

const GRADE_WORDS: Record<string, string> = {
  A: 'reproduced',
  B: 'survived, no runnable proof',
  C: 'not reproduced',
  D: 'refuted',
}

function Stamp({ finding }: { finding: Finding }) {
  if (!finding.graded) return <div className="stamp stamp-none">not graded</div>
  const grade = finding.grade ?? '?'
  return (
    <div className={`stamp stamp-${finding.killed ? 'killed' : grade}`}>
      <span className="stamp-letter">{grade}</span>
      <span className="stamp-word">{GRADE_WORDS[grade] ?? 'graded'}</span>
    </div>
  )
}

// Which dispositions need which argument. NOT a copy of the rule -- the server
// enforces it and returns `dispositions.py`'s own sentence when it is missing.
// This only decides which input to show, and a wrong guess here produces a
// clear error from the authority rather than a silent divergence.
const NEEDS: Partial<Record<Disposition, { field: string; label: string }>> = {
  reject: { field: 'reason', label: 'Why (required)' },
  defer: { field: 'wake', label: 'Wake on (a date or a condition)' },
  hand_off: { field: 'assignee', label: 'Who takes it' },
}

function Decide({
  finding,
  token,
  onDecided,
}: {
  finding: Finding
  token: string
  onDecided: () => void
}) {
  const [disposition, setDisposition] = useState<Disposition>('verify')
  const [argument, setArgument] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const needs = NEEDS[disposition]

  async function submit() {
    setBusy(true)
    setError(null)
    try {
      const body: Record<string, unknown> = { disposition }
      if (needs) body[needs.field] = argument
      // MIRRORS THE CLI'S PROMPT. `reject` is the one decision no later run
      // undoes, and the CLI asks before applying it. A browser has no prompt,
      // so the confirmation is an explicit act here too -- the server refuses
      // without it rather than assuming.
      if (disposition === 'reject') {
        if (
          !window.confirm(
            'Rejecting is permanent. It suppresses this finding on every ' +
              'future run, and no later run undoes it. Continue?',
          )
        ) {
          setBusy(false)
          return
        }
        body.confirm = true
      }
      await apiPost(`api/findings/${finding.id}/decide`, token, body)
      onDecided()
    } catch (exc: unknown) {
      setError(exc instanceof ApiError ? exc.message : String(exc))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="decide">
      <label>
        Decision
        <select
          value={disposition}
          onChange={(e) => {
            setDisposition(e.target.value as Disposition)
            setArgument('')
            setError(null)
          }}
        >
          {DISPOSITIONS.map((d) => (
            <option key={d} value={d}>
              {d.replace('_', ' ')}
            </option>
          ))}
        </select>
      </label>
      {needs && (
        <label>
          {needs.label}
          <input
            value={argument}
            onChange={(e) => setArgument(e.target.value)}
            placeholder={needs.label}
          />
        </label>
      )}
      <button className="ghost" disabled={busy} onClick={submit}>
        {busy ? 'Recording…' : 'Record decision'}
      </button>
      {error && <p className="error">{error}</p>}
    </div>
  )
}

function Code({ text, name }: { text: string; name: string | null }) {
  const lines = text.replace(/\r\n/g, '\n').replace(/\n$/, '').split('\n')
  return (
    <figure className="code">
      {name && <figcaption>{name}</figcaption>}
      <ol>
        {lines.map((line, i) => (
          <li key={i}>
            <code>{line || ' '}</code>
          </li>
        ))}
      </ol>
    </figure>
  )
}

function lineKind(line: string): string {
  if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('diff ') || line.startsWith('index '))
    return 'meta'
  if (line.startsWith('@@')) return 'hunk'
  if (line.startsWith('+')) return 'add'
  if (line.startsWith('-')) return 'del'
  return 'ctx'
}

function Diff({ text }: { text: string }) {
  const lines = text.replace(/\r\n/g, '\n').replace(/\n$/, '').split('\n')
  return (
    <pre className="diff">
      {lines.map((line, i) => (
        <span key={i} className={`dl dl-${lineKind(line)}`}>
          {line || ' '}
        </span>
      ))}
    </pre>
  )
}

function Attempt({ fix, open, latest }: { fix: FixRecord; open: boolean; latest: boolean }) {
  return (
    <details className={fix.verified ? 'attempt verified' : 'attempt'} open={open}>
      <summary>
        <span className={fix.verified ? 'pill pill-ok' : 'pill pill-bad'}>
          {fix.verified ? 'verified fix' : fix.implemented ? 'not verified' : 'no fix written'}
        </span>
        <span className="muted">
          {new Date(fix.recorded_at).toLocaleString()} &middot; {money(fix.cost_usd)}
        </span>
      </summary>
      {fix.summary && <p>{fix.summary}</p>}
      <ul className="reasons">
        {fix.reasons.map((r, i) => (
          <li key={i}>{r}</li>
        ))}
      </ul>
      {fix.branch && latest && (
        <p className="branch">
          Kept as branch <code>{fix.branch}</code>. Nothing was pushed; review it
          with <code>git diff HEAD...{fix.branch}</code>.
        </p>
      )}
      {fix.patch_text && <Diff text={fix.patch_text} />}
    </details>
  )
}

function Fixes({
  finding,
  token,
  fixable,
  onChanged,
}: {
  finding: Finding
  token: string
  fixable: boolean
  onChanged: () => void
}) {
  const [fixes, setFixes] = useState<FixRecord[] | null>(null)
  const [elapsed, setElapsed] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    setFixes(null)
    setError(null)
    apiGet<FixRecord[]>(`api/findings/${finding.id}/fixes`, token)
      .then((rows) => live && setFixes(rows))
      .catch((exc: unknown) => {
        if (!live) return
        // Not an empty history: one that could not be read says so.
        setFixes([])
        setError(`could not read earlier fix attempts: ${exc instanceof ApiError ? exc.message : String(exc)}`)
      })
    return () => {
      live = false
    }
  }, [finding.id, token])

  // A fix keeps running on the server when this pane switches to another
  // finding, so the stream is not aborted: it is followed to the end, and only
  // the state updates stop. The queue still refreshes when the fix lands.
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  async function start() {
    setError(null)
    setElapsed(0)
    try {
      const { ticket } = await apiPost<{ ticket: string }>(
        `api/findings/${finding.id}/fix`,
        token,
        {},
      )
      const began = Date.now()
      const ticker = window.setInterval(() => {
        if (mounted.current) setElapsed(Math.round((Date.now() - began) / 1000))
      }, 1000)
      try {
        await streamEvents(
          `api/runs/${ticket}/events`,
          token,
          (raw) => {
            const event = raw as FixEvent
            if (event.kind === 'error' && mounted.current) setError(event.error)
          },
        )
      } finally {
        window.clearInterval(ticker)
      }
      onChanged()
      const rows = await apiGet<FixRecord[]>(`api/findings/${finding.id}/fixes`, token)
      if (mounted.current) setFixes(rows)
    } catch (exc: unknown) {
      if (mounted.current) setError(exc instanceof ApiError ? exc.message : String(exc))
    } finally {
      if (mounted.current) setElapsed(null)
    }
  }

  const running = elapsed !== null
  return (
    <section className="sheet-section">
      <h3>Fix</h3>
      {fixable ? (
        <div className="fix-bar">
          <button className="primary" disabled={running} onClick={start}>
            {running ? `Writing and verifying… ${elapsed}s` : fixes?.some((f) => f.verified) ? 'Fix again' : 'Fix it'}
          </button>
          <span className="muted">
            Written in a throwaway worktree, kept only if the reproduction stops
            showing the bug and a new regression test fails without the fix and
            passes with it. Your checkout is never touched.
          </span>
        </div>
      ) : (
        <p className="muted">
          Only a finding whose reproduction ran and showed the bug can be fixed
          &mdash; without one there is nothing to verify a fix against.
        </p>
      )}
      {error && <p className="error">{error}</p>}
      {fixes && fixes.length > 0 && (
        <div className="attempts">
          {fixes.map((fix, i) => (
            <Attempt key={fix.patch ?? i} fix={fix} open={i === 0} latest={i === 0} />
          ))}
        </div>
      )}
    </section>
  )
}

function Detail({
  finding,
  token,
  departed,
  onChanged,
}: {
  finding: Finding
  token: string
  /** No longer in the open queue: a fix moved it on, or a decision did. */
  departed: boolean
  onChanged: () => void
}) {
  const proof = useMemo(() => readProof(finding.evidence), [finding.evidence])
  const fixable =
    finding.lens === 'code-defects' && proof.executed && proof.reproduced && proof.test !== null && !finding.killed

  return (
    <article className="sheet" aria-label="Finding detail">
      <header className="sheet-head">
        <Stamp finding={finding} />
        <div>
          <p className="where">
            <code>{finding.subject}</code>
            <span className={`sev sev-${finding.severity}`}>{finding.severity}</span>
            <span className="muted">{finding.lens}</span>
          </p>
          <h2>{finding.title}</h2>
        </div>
      </header>

      {departed && (
        <div className="banner banner-quiet departed">
          This finding has left the open queue &mdash; a fix or a decision moved it on.
          It stays here until you pick another.
        </div>
      )}

      {(proof.expected || proof.actual) && (
        <section className="sheet-section contrast">
          <div>
            <h3>Expected</h3>
            <p>{proof.expected ?? '—'}</p>
          </div>
          <div>
            <h3>Actually</h3>
            <p>{proof.actual ?? '—'}</p>
          </div>
        </section>
      )}

      <section className="sheet-section">
        <h3>What is wrong</h3>
        {/* The observation alone when there is one: the full detail repeats
            the grade line and the falsifier's argument, both shown below. */}
        <p className="prose">{proof.observation ?? finding.detail}</p>
        {finding.grade_reason && <p className="why">{finding.grade_reason}</p>}
      </section>

      {proof.test && (
        <section className="sheet-section">
          <h3>
            Proof{' '}
            <span className={proof.executed && proof.reproduced ? 'pill pill-ok' : 'pill'}>
              {proof.executed
                ? proof.reproduced
                  ? 'ran in a sandbox and showed the bug'
                  : 'ran, did not reproduce'
                : 'written, not run'}
            </span>
          </h3>
          <Code text={proof.test} name={proof.testName} />
        </section>
      )}

      {(proof.counterargument || proof.reasoning) && (
        <section className="sheet-section">
          <h3>
            The case against it{' '}
            {proof.survived !== null && (
              <span className={proof.survived ? 'pill pill-ok' : 'pill pill-bad'}>
                {proof.survived ? 'survived' : 'refuted'}
              </span>
            )}
          </h3>
          {proof.counterargument && <blockquote>{proof.counterargument}</blockquote>}
          {proof.reasoning && (
            <details>
              <summary>The falsifier&rsquo;s full reasoning</summary>
              <p className="prose">{proof.reasoning}</p>
            </details>
          )}
          {proof.uncertainty.length > 0 && (
            <ul className="uncertain">
              {proof.uncertainty.map((u, i) => (
                <li key={i}>{u}</li>
              ))}
            </ul>
          )}
        </section>
      )}

      {!proof.test && proof.summary && (
        <section className="sheet-section">
          <h3>Evidence</h3>
          <p className="prose">{proof.summary}</p>
        </section>
      )}

      <Fixes finding={finding} token={token} fixable={fixable} onChanged={onChanged} />

      <section className="sheet-section">
        <h3>Decide</h3>
        <Decide finding={finding} token={token} onDecided={onChanged} />
      </section>

      <dl className="meta">
        <dt>id</dt>
        <dd>
          <code>{finding.short_id}</code>
        </dd>
        <dt>rule</dt>
        <dd>{finding.rule_id}</dd>
        <dt>state</dt>
        <dd>{finding.state}</dd>
        {proof.costUsd !== null && (
          <>
            <dt>cost to prove</dt>
            <dd>{money(proof.costUsd)}</dd>
          </>
        )}
        {proof.confidence !== null && (
          <>
            <dt>model confidence</dt>
            <dd>{Math.round(proof.confidence * 100)}%</dd>
          </>
        )}
      </dl>
    </article>
  )
}

export default function Findings({
  findings,
  run,
  token,
  onDecided,
}: {
  findings: Finding[]
  run: RunView | null
  token: string
  onDecided: () => void
}) {
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState<string | null>(null)
  const list = useRef<HTMLUListElement | null>(null)
  // Every finding this page has shown, by id. A verified fix moves a finding
  // out of the queue, and the result of the fix must not vanish with it.
  const seen = useRef(new Map<string, Finding>())
  for (const f of findings) seen.current.set(f.id, f)

  const q = query.trim().toLowerCase()
  // NOT re-sorted. `store/findings.py` orders by grade first and puts an
  // ABSENT grade between B and C, so a measured CVE is neither buried under
  // something the falsifier refuted nor ranked above a proven crash. Filtering
  // keeps that order; sorting by severity here would silently invert it.
  const shown = q
    ? findings.filter((f) => `${f.title} ${f.subject} ${f.lens} ${f.severity}`.toLowerCase().includes(q))
    : findings
  const listed = shown.find((f) => f.id === selected)
  // Held only when it LEFT the queue. A finding the filter hides is still open.
  const departed = selected !== null && !findings.some((f) => f.id === selected)
  const held = departed ? (seen.current.get(selected) ?? null) : null
  const current = listed ?? held ?? shown[0] ?? null

  // Pin the default selection, so a refresh that reorders or shrinks the list
  // does not silently swap the finding being read for another one.
  useEffect(() => {
    if (selected === null && shown[0]) setSelected(shown[0].id)
  }, [selected, shown])

  // j/k and the arrow keys move through the list, as in any mail client.
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null
      if (target && /^(INPUT|SELECT|TEXTAREA)$/.test(target.tagName)) return
      if (event.key === '/') {
        event.preventDefault()
        document.getElementById('finding-search')?.focus()
        return
      }
      const step = event.key === 'j' || event.key === 'ArrowDown' ? 1 : event.key === 'k' || event.key === 'ArrowUp' ? -1 : 0
      if (!step || shown.length === 0) return
      event.preventDefault()
      const index = shown.findIndex((f) => f.id === current?.id)
      const next =
        index < 0
          ? shown[step > 0 ? 0 : shown.length - 1]
          : shown[Math.min(shown.length - 1, Math.max(0, index + step))]
      setSelected(next.id)
      list.current?.querySelector<HTMLElement>(`[data-id="${next.id}"]`)?.scrollIntoView({ block: 'nearest' })
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [shown, current])

  const proven = findings.filter((f) => f.grade === 'A').length

  return (
    <div className="split">
      <section className="pane-list" aria-label="Findings">
        <div className="list-head">
          <p className="sub">
            <strong>{findings.length}</strong> open &middot; <strong>{proven}</strong> proven
            {run && (
              <>
                {' '}
                &middot; tier {run.tier} &middot; {run.file_count} file
                {run.file_count === 1 ? '' : 's'}
              </>
            )}
          </p>
          <input
            id="finding-search"
            className="search"
            type="search"
            placeholder="Filter  ( / )"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>

        <Banner run={run} />

        {findings.length === 0 ? (
          <div className="empty">
            {run && (run.skips.length > 0 || run.notes.length > 0) ? (
              <p>
                No open findings &mdash; but read the {run.skips.length > 0 ? 'list' : 'notes'} above
                first: {run.skips.length > 0 ? 'this run did not check everything' : 'they can say what was not looked at'}.
              </p>
            ) : run ? (
              <p>No open findings. Every candidate was proven false, or nothing looked wrong.</p>
            ) : (
              <p>
                Start a run from the <strong>run</strong> tab, or describe a bug you already
                know about with <code>whetstone debug "&hellip;"</code>.
              </p>
            )}
          </div>
        ) : (
          <ul className="findings" ref={list}>
            {shown.map((f) => (
              <li
                key={f.id}
                data-id={f.id}
                className={[
                  'finding',
                  f.killed ? 'killed' : '',
                  current?.id === f.id ? 'selected' : '',
                ].join(' ')}
              >
                <button className="finding-head" aria-pressed={current?.id === f.id} onClick={() => setSelected(f.id)}>
                  <Verdict finding={f} />
                  <span className={`sev sev-${f.severity}`}>{f.severity}</span>
                  <span className="title">{f.title}</span>
                  <span className="subject">{f.subject}</span>
                </button>
              </li>
            ))}
          </ul>
        )}

        {findings.some((f) => f.killed) && (
          <p className="footnote">
            Rows marked <em>killed</em> were refuted by the falsifier. They are shown, and sorted
            last, because a tool that quietly drops what it refuted cannot be checked.
          </p>
        )}
        <p className="keys muted">
          <kbd>j</kbd> <kbd>k</kbd> move &middot; <kbd>/</kbd> filter
        </p>
      </section>

      <section className="pane-detail">
        {current ? (
          <Detail
            key={current.id}
            finding={current}
            token={token}
            departed={held !== null}
            onChanged={onDecided}
          />
        ) : (
          findings.length > 0 && <p className="muted pad">Nothing matches the filter.</p>
        )}
      </section>
    </div>
  )
}
