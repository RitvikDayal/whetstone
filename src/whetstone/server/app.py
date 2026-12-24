"""The control plane's HTTP surface.

READ `security.py` FIRST. There are two controls and neither substitutes for
the other; this module wires them and adds nothing to them.

WHAT THIS SERVER IS NOT. It is not multi-user, not remote, and not a service.
It is one person's local window onto one project's store, started by a command
in their own terminal and dying with it. Everything here is sized for that:
one config loaded at startup, a token minted per process, and a connection
opened per request rather than pooled.

A CONNECTION PER REQUEST, deliberately. `sqlite3` connections are not safe to
share across threads and uvicorn serves handlers on a thread pool, so a
module-level connection is a data race waiting for a second tab. Opening one
costs microseconds against a file that is already in the page cache.
"""

from __future__ import annotations

import contextlib
import json
import threading
from pathlib import Path
from typing import Any

from ..config.model import WhetstoneConfig
from ..errors import WhetstoneError
from ..queue.dispositions import Disposition
from ..queue.dispositions import apply as apply_disposition
from ..readmodel import cost_view, findings_view, run_view, trust_view
from ..runlock import RunInProgressError
from ..runner import _now as now
from ..store.db import connect
from .assets import assets_root
from .runs import events_path, start_fix, tail
from .runs import start as start_background_run
from .security import HostGuard, ResponseHeaders, TokenGuard

# MODULE LEVEL, AND IN A TRY. `from __future__ import annotations` makes every
# annotation a string, and FastAPI resolves a route's annotations with
# `get_type_hints` against this MODULE's globals -- so a `Request` imported
# inside `_require_web_dependencies` and unpacked into a local is invisible to
# it. FastAPI could not resolve the name, treated `request` as a request BODY,
# and answered every decide call with a 422 before the handler ran. Measured:
# ten tests went red at once and the route never executed.
#
# The try/except keeps the deferred-dependency behaviour that matters. This
# module is imported only by `serve()`, which the CLI imports only when
# `whetstone ui` runs, and `create_app` still raises the sentence naming the
# extra via `_require_web_dependencies`.
try:  # pragma: no cover - the except arm needs fastapi absent
    from fastapi import Request
except ImportError:  # pragma: no cover
    Request = Any  # type: ignore[assignment,misc]


def missing_ui_extra() -> WhetstoneError:
    """The error for "the web dependencies are not installed".

    ONE MESSAGE, shared by every import site. `serve.py` imports uvicorn and
    this module imports FastAPI, and the first version let uvicorn's ImportError
    escape uncaught -- so whether the user got an explanation or a traceback
    depended on which of the two happened to be missing.

    The same split `browser.py` draws: a MISSING PACKAGE is not a missing
    binary and not a missing build. `ModuleNotFoundError: fastapi` is a true
    statement that tells a user nothing about what they are supposed to type.
    """
    return WhetstoneError(
        "the control plane needs FastAPI and uvicorn, which are an optional "
        "extra rather than a base dependency -- installing Whetstone to run "
        "`hygiene` should not also install a web server. Install them with "
        "`pip install 'whetstone-cli[ui]'`."
    )


def _require_web_dependencies():
    try:
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse, StreamingResponse
        from starlette.concurrency import iterate_in_threadpool
        from starlette.staticfiles import StaticFiles
    except ImportError as exc:
        raise missing_ui_extra() from exc
    return (
        FastAPI,
        JSONResponse,
        StreamingResponse,
        iterate_in_threadpool,
        StaticFiles,
    )


def create_app(
    *,
    config: WhetstoneConfig,
    project_root: Path,
    state_root: Path,
    token: str,
    port: int,
):
    """The ASGI application, already wrapped in its security envelope.

    The envelope is applied HERE rather than left to the caller. A factory that
    returns a bare app and trusts every caller to wrap it is a factory whose
    second caller ships an unguarded server -- and the test suite would be the
    first such caller.
    """
    (
        FastAPI,
        JSONResponse,
        StreamingResponse,
        iterate_in_threadpool,
        StaticFiles,
    ) = _require_web_dependencies()

    # Assets are resolved BEFORE the server binds, so a missing bundle is a
    # sentence in the terminal the user is already looking at rather than a
    # blank page they have to open devtools to explain.
    dist = assets_root()

    app = FastAPI(
        title="Whetstone control plane",
        # No interactive docs: they are a second, unaudited surface over the
        # same routes, and this API has exactly one consumer that ships with it.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @contextlib.contextmanager
    def _store():
        with contextlib.closing(connect(state_root)) as conn:
            yield conn

    @app.exception_handler(WhetstoneError)
    async def _whetstone_error(_request, exc: WhetstoneError):
        # WhetstoneError subclasses already carry a sentence written for a
        # human -- `dispositions.py` in particular names the missing argument
        # AND why it is required. Returned as-is rather than replaced with a
        # second, worse message.
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/findings")
    def findings() -> dict[str, Any]:
        """The queue, plus the run it came from.

        `state="queued"` MATCHES THE CLI'S DEFAULT, and that is a choice rather
        than an accident: `whetstone findings` defaults `--state` to `queued`
        while `findings_view` defaults to None, which means do not filter.
        Those are different queries, and a surface that called the read model
        with no arguments and described the result as "the same list the CLI
        shows" would be showing a different list.
        """
        with _store() as conn:
            return {
                "findings": findings_view(conn, state="queued"),
                "run": run_view(conn),
            }

    @app.get("/api/trust")
    def trust() -> list[dict[str, Any]]:
        with _store() as conn:
            return trust_view(conn, config)

    @app.get("/api/costs")
    def costs() -> dict[str, Any]:
        """Every recorded cost record. TAKES NO RUN ID, deliberately.

        A per-run route would join a caller-supplied id onto a filesystem path,
        and run ids reach this process from the store rather than from a
        constant. That is a path-traversal shape, and the cheapest way not to
        have one is not to build the route: the whole set is a few kilobytes
        and the screen renders all of it anyway.
        """
        return cost_view(state_root)

    @app.get("/api/config")
    def resolved_config() -> dict[str, Any]:
        """What this run would be held to, read off the loaded config.

        The ceiling is reported WITH the fact that `calls_per_day` is accepted
        and not enforced, and that nothing bounds how many runs are started. A
        number rendered without those two sentences is a bound the user
        believes they have.
        """
        ceiling = config.budget.ceiling
        return {
            "project": config.project.name,
            "tier": str(config.budget.tier),
            "usd_per_run": ceiling.usd_per_run,
            "calls_per_day": ceiling.calls_per_day,
            "lenses": sorted(config.lenses),
            "caveats": [
                caveat
                for caveat in (
                    (
                        "`calls_per_day` is accepted and NOT enforced -- "
                        "Whetstone keeps no cross-run call accounting."
                    )
                    if ceiling.calls_per_day is not None
                    else None,
                    (
                        "Nothing bounds how many runs are started. Each run is "
                        "bounded; the total is not."
                    ),
                    (
                        "A stage is charged when it finishes, so a run can end "
                        "above the ceiling by up to one stage's cost."
                    ),
                    (
                        "A third-party lens pack is bounded only if it charges "
                        "the run's budget; Whetstone cannot see its calls."
                    ),
                )
                if caveat is not None
            ],
            "project_root": str(project_root),
        }

    # -- mutations ------------------------------------------------------------

    @app.post("/api/findings/{finding_id}/decide")
    async def decide(finding_id: str, request: Request) -> dict[str, Any]:
        """Record a decision. The argument rules are NOT restated here.

        `queue/dispositions.py` already writes a sentence naming the missing
        argument and why it is required -- "reject needs a reason, because the
        decision ledger is what calibrates the lens" -- and that sentence is
        returned verbatim by the WhetstoneError handler above. A second copy of
        those rules in this module is a second copy that will drift, which is
        the lesson `autonomy.py` records about its own duplicated
        classification: a promise to keep two things in step is not a
        mechanism.

        `confirm` MIRRORS THE CLI'S PROMPT. `reject` is the one disposition a
        later run cannot undo, and the CLI asks before applying it. A browser
        has no prompt, so the caller has to have decided already; without the
        flag this refuses rather than assuming.
        """
        # READ AND VALIDATED HERE rather than typed as `dict[str, Any]` on the
        # signature. FastAPI validates a declared body model BEFORE the handler
        # runs and answers a non-object with its own 422 -- so an
        # `isinstance(body, dict)` guard inside the function was dead code, and
        # a caller sending `[]` or `"x"` got a validation blob instead of the
        # sentence this API writes for every other refusal.
        try:
            body = await request.json()
        except ValueError as exc:
            raise WhetstoneError(
                "the request body is not valid JSON. Send a JSON object naming "
                "a disposition."
            ) from exc
        if not isinstance(body, dict):
            raise WhetstoneError(
                f"the request body must be a JSON object naming a disposition, "
                f"not a {type(body).__name__}."
            )
        try:
            disposition = Disposition(str(body.get("disposition", "")))
        except ValueError as exc:
            raise WhetstoneError(
                f"{body.get('disposition')!r} is not a disposition. Valid: "
                f"{', '.join(d.value for d in Disposition)}."
            ) from exc

        if disposition is Disposition.reject and body.get("confirm") is not True:
            raise WhetstoneError(
                "rejecting is permanent -- it suppresses this finding on every "
                "future run, and no later run undoes it. Send "
                '`"confirm": true` to record it.'
            )

        with _store() as conn:
            new_state = apply_disposition(
                conn,
                finding_id,
                disposition,
                reason=body.get("reason"),
                wake=body.get("wake"),
                assignee=body.get("assignee"),
                now=now(),
            )
            return {"id": finding_id, "state": new_state}

    @app.get("/api/findings/{finding_id}/fixes")
    def fixes(finding_id: str) -> list[dict[str, Any]]:
        """Every fix attempt recorded for one finding, newest first."""
        from ..fixing import list_fixes

        return list_fixes(state_root, finding_id)

    @app.post("/api/findings/{finding_id}/fix")
    def fix(finding_id: str) -> dict[str, Any]:
        """Start a fix. 409 when a run or another fix holds the lock.

        Same checks as `whetstone fix`, because it IS `fix_finding`: a finding
        with no executed reproduction is refused there, before anything is
        spent, and that refusal arrives as the stream's `error` event.
        """
        with _store() as conn:
            known = conn.execute(
                "SELECT 1 FROM findings WHERE id = ?", (finding_id,)
            ).fetchone()
        if known is None:
            return JSONResponse(
                {"error": f"no finding has the id {finding_id!r}."}, status_code=404
            )
        try:
            ticket = start_fix(
                config=config,
                project_root=project_root,
                state_root=state_root,
                finding_id=finding_id,
            )
        except RunInProgressError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return {"ticket": ticket}

    @app.post("/api/runs")
    async def start_run(request: Request) -> dict[str, Any]:
        """Start a run. 409 when one is already in progress.

        THE CEILING IS NOT RE-CHECKED HERE. It is enforced in
        `BudgetedProvider`, where it already sits between every stage and the
        model, and a second check in this layer would be a number that agrees
        with the real one until the day it does not.
        """
        # An empty body is the ordinary case -- the button sends `{}` -- so a
        # missing or unparseable one is defaults rather than an error.
        try:
            body = await request.json()
        except ValueError:
            body = None
        options = body if isinstance(body, dict) else {}
        try:
            ticket = start_background_run(
                config=config,
                project_root=project_root,
                state_root=state_root,
                tier=str(options.get("tier") or config.budget.tier),
                changed_only=not options.get("full", False),
            )
        except RunInProgressError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return {"ticket": ticket}

    @app.get("/api/runs/{ticket}/events")
    def run_events(ticket: str):
        """Server-sent events for one run.

        CONSUMED WITH `fetch`, NOT `EventSource`. EventSource cannot set a
        request header, so it would force the session token into a query string
        -- which lands in access logs -- or into a cookie, which is ambient
        authority and undoes the entire reason the token lives in a custom
        header. The client reads this with a streaming `fetch` instead; the
        only thing lost is automatic reconnect, and reconnect here is a re-GET
        because the file is replayed from the start.
        """
        path = events_path(state_root, ticket)

        # Set when this response is torn down for ANY reason -- the client
        # closing the tab, navigating away, or the server shutting down.
        # Without it a disconnected client leaves `tail` polling the file until
        # the run reaches a terminal event, holding a threadpool worker for the
        # length of somebody else's run. Cancellation alone does not stop a
        # SYNC generator running in a thread; it only stops anyone reading it,
        # so the generator needs a flag it checks for itself.
        stop = threading.Event()

        async def stream():
            # A blank line terminates an SSE frame. `json.dumps` never emits a
            # raw newline, so one event is always exactly one `data:` line and
            # no re-escaping is needed.
            try:
                async for event in iterate_in_threadpool(tail(path, stop=stop)):
                    yield "data: " + json.dumps(event) + "\n\n"
            finally:
                stop.set()

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            # `no-store` is stamped by the middleware; `X-Accel-Buffering` is
            # for the proxy nobody should be putting in front of this, and
            # costs nothing if there is not one.
            headers={"X-Accel-Buffering": "no"},
        )

    # The shell, LAST and unauthenticated. See `security.py`: the token arrives
    # in the URL fragment, which is never sent to a server, so a token-gated
    # `index.html` 401s the request that would have loaded the JavaScript that
    # reads the token. `html=True` serves index.html for `/`.
    app.mount("/", StaticFiles(directory=dist, html=True), name="ui")

    # Outermost first: response headers must reach the Host guard's own 403 and
    # every error the routes raise, so it wraps everything.
    return ResponseHeaders(HostGuard(TokenGuard(app, token), port))
