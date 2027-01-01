"""The Computer handle — a cloud desktop and everything you can do to it."""

from __future__ import annotations

import builtins
import math
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from typing import IO, Any, Literal, overload

import httpx

from . import _api
from ._agent import (
    AgentDone,
    AgentEvent,
    AgentFailed,
    AgentMessage,
    AgentProvider,
    AgentResult,
    AgentStepEvent,
    to_agent_event,
)
from ._agent_records import AgentRun
from ._artifacts import Artifact, decode_artifact, verify_download, verify_nomination
from ._browser_connection import (
    CLEANUP_REVOKE_TIMEOUT,
    BrowserConnection,
    BrowserSessionLease,
    BrowserSessionPolicy,
    connection_id,
)
from ._client import (
    DEADLINE_SLACK,
    FILE_PART_SIZE,
    FILE_SIZE_LIMIT,
    FILE_TIMEOUT,
    MODEL_KEY_HEADER,
    NO_DEADLINE,
    SNAPSHOT_POLL,
    SNAPSHOT_WAIT_TIMEOUT,
    STOP_TIMEOUT,
    SUSPEND_TIMEOUT,
    Transport,
    _retained_exec_object,
    error_for_status,
    retained_output,
    retained_output_reason,
)
from ._events import (
    DEFAULT_MAX_QUEUE,
    ComputerEvent,
    EventStream,
    Hello,
    _settle,
    answers_wait,
    unarmed_trees,
    unreachable_types,
)
from ._exceptions import (
    APIError,
    ComputerNotRunningError,
    ConflictError,
    ConnectionError,
    CreateOnlyConflictError,
    FileExistsError,
    GatewayTimeoutError,
    InputBatchError,
    InsufficientCreditsError,
    MandalaError,
    ModelProviderError,
    RangeNotSatisfiableError,
    RateLimitError,
    TimeoutError,
    _is_transient_for_poll,
    _mark_busy_resendable,
    _UploadTooLargeError,
    top_up_link,
)
from ._executions import ExecutionMetadata, ExecutionOutput, decode_metadata, decode_output
from ._models import (
    Activity,
    ActivityPage,
    ActivityResults,
    BrowserProxy,
    BrowserProxyArgs,
    ComputerDeletion,
    CredentialGatewayBinding,
    EgressProxy,
    EgressProxyArgs,
    EgressProxyLastError,
    ExecResult,
    ExecStatus,
    FilePart,
    GuestDirectory,
    GuestTokenSetting,
    GuestTokenSettingChange,
    HostPaused,
    InputBatchResult,
    InputBatchScreenshot,
    InputContext,
    Listing,
    Move,
    OpenAIActionObject,
    OpenAIComputerAction,
    OutOfMemory,
    PageContext,
    PublicUrl,
    PublicUrls,
    Schedule,
    ScreenshotInfo,
    SecretBinding,
    SecretBindingArgs,
    SecretBindings,
    SecretsReceipt,
    SignalPage,
    Snapshot,
    SnapshotHoldings,
    SshAccess,
    TypeResult,
    VncConnect,
    Window,
    WindowResult,
    _num,
    _optional_result_id,
    _Wire,
    _wire,
    answered_operation_id,
    credential_gateway_bindings_from_api,
    is_unreachable_stub,
    move_rows,
    operation_id_of,
    window_contradiction,
)
from ._results import (
    ArtifactListing,
    ResultOutput,
    ResultStream,
    RetainedResult,
    RetainedResultListing,
    RetainOutputOptions,
    decode_artifact_listing,
    decode_result,
    decode_result_listing,
    decode_result_output,
)
from ._socket_auth import SocketTarget
from ._uploads import (
    FileUpload,
    UploadInterruptedError,
    attach_upload_id,
    chunk_busy_wait,
    missing_first_receipt,
    read_chunk,
    reconcile_after_wait,
    resumed_offset,
    status_busy_wait,
)

__all__ = ["BackgroundCommand", "Computer"]

# What a computer renders at when its create did not ask for anything else.
#
# These were the guest's screen, full stop, until resolution became a create-time
# choice. They are the default now — still what every existing computer is, and
# still the right thing to assume about a server too old to report one — which is
# why they are kept rather than deleted: code that read them wants a number, and
# this is the number that was true and remains the fallback. For a computer in
# hand, read :attr:`Computer.resolution` instead; it is what coordinates are in.
SCREEN_WIDTH = 1280
SCREEN_HEIGHT = 800
DEFAULT_RESOLUTION = f"{SCREEN_WIDTH}x{SCREEN_HEIGHT}x24"


_BLANK_MODEL_KEY = (
    "model_key is blank: pass your own Anthropic or OpenAI API key, or leave model_key "
    "out to run on the account's Mandala AI credits."
)


_INHERITED_MODEL_KEY = (
    "this client's http_client sends X-Model-Key on every request, so leaving model_key "
    "out would not start the funded run it asks for. Pass model_key= to run on that key, "
    "or use an http_client without the header to run on the account's AI credits."
)


def _model_key_headers(
    model_key: str | None, inherited: Mapping[str, str] | None = None
) -> dict[str, str]:
    """The ``X-Model-Key`` header an agent run carries, or none at all.

    ``None`` is a FUNDED run: no header, and the platform runs the loop on the
    account's Mandala AI credits where the account is eligible, or refuses with
    a 400 that says to send a key where it is not. Anything else is the
    caller's own provider key, sent on this one request and never stored.

    A key that is present but blank is refused here rather than sent. The
    platform refuses a blank header too, and quietly dropping it instead would
    turn a ``.env`` entry with nothing after the ``=`` into a run on credits
    the caller never chose to spend.

    ``inherited`` is the caller's own ``http_client``'s default headers. A
    funded run is refused when they carry ``X-Model-Key``: httpx would merge it
    into the request, and the platform would run on that key — ignoring
    ``max_cost_usd`` and billing the provider account — while the caller asked
    for a run on credits. Neither reading is safe to pick for them.

    Returns the canonical text, TRIMMED, and that is what is sent rather than
    what was handed in. Two reasons, and both are about the value that is sent
    differing from the value that was checked:

    * httpx serialises a header value by calling the value's own ``encode``, so
      a ``str`` subclass checked here and then sent unchanged puts a different
      key on the wire than the one that passed.
    * a key out of a ``.env`` file arrives with the newline still on it. The
      emptiness check has always read ``strip()``; sending the unstripped text
      meant a present, correct key was answered with a 401 — the one status
      whose ordinary reading, on this route, is the thing it does not mean.
      TypeScript's ``requireModelKey`` returns ``trim()`` for the same reason.
    """
    if model_key is None:
        if inherited is not None and MODEL_KEY_HEADER in inherited:
            raise MandalaError(_INHERITED_MODEL_KEY)
        return {}
    # A non-string is a different mistake and gets ``canonical``'s ValueError,
    # like every other caller-controlled string in this SDK.
    text = _api.canonical(model_key, "model_key").strip()
    if not text:
        raise MandalaError(_BLANK_MODEL_KEY)
    return {MODEL_KEY_HEADER: text}


#: The status of a computer whose deletion stopped partway (platform API
#: ``Computer.status``): never startable again, cleared only by deleting it.
HALF_REMOVED = "half-removed"
_HALF_REMOVED_MESSAGE = (
    "{id} is half-removed: its files were partly removed; it cannot be started; delete it"
)


def _agent_outcome(
    result: AgentResult | None,
    failure: AgentFailed | None,
    *,
    steps_seen: int = 0,
    funded: bool = False,
    base_url: str | None = None,
) -> AgentResult:
    """What a finished stream comes to, once its events are in.

    The failure is checked first. A run can report one after a result — a
    connection lost while the tail of the stream was in flight — and the last
    word about a run that went wrong should not be a result that arrived before
    it did.

    The failure itself rides on the exception as
    :attr:`~mandala_computer.MandalaError.agent`. Raising is what a caller who
    is not reading the stream asked for, but the steps it had already taken are
    still on the desktop and their cost is already on the caller's model key, so
    the raise says how far it got rather than only that it stopped.

    ``steps_seen`` is how many step events the stream delivered before the
    failure, handed to :func:`_agent_route_error` as evidence that the run acted
    even where the failure frame itself lists no steps. ``funded`` and
    ``base_url`` are handed to it as they are.
    """
    if failure is not None:
        n = len(failure.steps)
        taken = f" after {n} step{'' if n == 1 else 's'}" if n else ""
        message = f"the agent run failed{taken}: {failure.error}"
        error = (
            _agent_route_error(
                error_for_status(failure.status, message, dict(failure.raw)),
                steps_seen=steps_seen,
                funded=funded,
                base_url=base_url,
            )
            if failure.status
            else MandalaError(message)
        )
        error.agent = failure
        raise error
    if result is None:
        raise MandalaError("the agent stream ended without a result")
    return result


def _agent_once_outcome(
    data: Mapping[str, Any], *, funded: bool = False, base_url: str | None = None
) -> AgentResult:
    """Map a non-streaming body through the streaming failure contract.

    What decides is the value under ``error``, not the presence of the key. In
    a stream the failure is a frame of its own, so arriving at all is the whole
    signal; here it is one field in the same object that carries the result,
    and a body is free to serialise it as ``null`` or ``""`` on a run that went
    well. Reading the key would answer such a run with a fabricated
    :class:`~mandala_computer.AgentFailed` — whose message would be the
    converter's own last-resort "the run failed", since there is no error text
    to report — and would discard the :class:`AgentResult` that was in the same
    body. A run that names no error did not fail. (OPL-4480)
    """
    if not data.get("error"):
        return AgentResult.from_api(data)
    failure = to_agent_event("error", data, 0, base_url=base_url)
    if not isinstance(failure, AgentFailed):  # defensive: the converter owns this shape
        raise MandalaError("the agent run failed")
    return _agent_outcome(None, failure, funded=funded, base_url=base_url)


#: The prefix the platform puts on a failure it relays from the model API on
#: the agent routes. Its own refusals there (no such computer, not running,
#: already driven, revoked, a request body too large, its own rate limit) carry
#: none, so this is what tells a status the model API answered from the same
#: status answered by the platform.
_MODEL_API_PREFIX = "model API: "
#: What the platform says IN PLACE of the model API's message when the run was
#: FUNDED (no ``model_key``): the provider's status is kept, and its words —
#: which on a funded run are about the platform's own provider account — are
#: replaced by this one fixed sentence. The same sentence also refuses a funded
#: run with 503 before it starts, a status nothing here re-classifies.
_FUNDED_PROVIDER_FAILURE = "Mandala AI is unavailable"


def _relayed_from_model(exc: APIError) -> bool:
    """Whether an agent route's failure is the model API's own, relayed.

    Read off the body: a non-streaming answer's JSON body, or the ``error``
    frame a stream reported, which :func:`_agent_outcome` hands over as the
    body. Either way it is the platform's ``error`` text, and the platform
    prefixes only what the model API said — or, on a funded run, replaces it
    with :data:`_FUNDED_PROVIDER_FAILURE`.
    """
    body = exc.body
    if not isinstance(body, Mapping):
        return False
    message = body.get("error")
    return isinstance(message, str) and (
        message.startswith(_MODEL_API_PREFIX) or message == _FUNDED_PROVIDER_FAILURE
    )


def _funded_provider_failure(exc: APIError) -> bool:
    """Whether a failure is a funded run's model provider failing, in the
    platform's own words (:data:`_FUNDED_PROVIDER_FAILURE`)."""
    body = exc.body
    return isinstance(body, Mapping) and body.get("error") == _FUNDED_PROVIDER_FAILURE


def _reports_steps(body: object) -> bool:
    """Whether a failed run's body lists steps it had already completed.

    Either name, on the rule the converter reads them by: a stream's error frame
    calls them ``steps``, a non-streaming refusal ``steps_taken``, and only a
    non-empty list counts — a count under ``steps`` is not a record of actions.
    """
    if not isinstance(body, Mapping):
        return False
    return any(isinstance(body.get(n), list) and body.get(n) for n in ("steps", "steps_taken"))


def _offers_top_up(exc: APIError) -> bool:
    """Whether a 402 is the account's AI credits rather than the model provider.

    The platform puts ``top_up_url`` on the refusal of a FUNDED run that the
    account's credits cannot cover, and on no other 402 these routes answer.
    """
    body = exc.body
    if not isinstance(body, Mapping):
        return False
    url = body.get("top_up_url")
    return isinstance(url, str) and bool(url.strip())


def _agent_route_error(
    exc: APIError,
    *,
    steps_seen: int = 0,
    once: bool = False,
    funded: bool = False,
    base_url: str | None = None,
) -> APIError:
    """The class an agent route's status deserves, where it is not the table's.

    The transport's table files every 402 as
    :class:`~mandala_computer.PlanLimitError`, whose advice (change the plan)
    is wrong for two of the 402s these routes answer. One carries
    ``top_up_url``: a funded run (no ``model_key``) the account's AI credits
    could not cover, rebuilt as
    :class:`~mandala_computer.InsufficientCreditsError`, whose ``top_up_url``
    is resolved against ``base_url``. The other is the model provider's billing
    refusal, about the account behind the caller's ``model_key``, whose message
    starts with ``model API: ``, rebuilt as
    :class:`~mandala_computer.ModelProviderError`. Either carries everything the
    first one did. A 402 without that prefix on a run with the caller's key is
    the Mandala plan or balance refusing to resume a computer suspended during
    an OpenAI run, and keeps its class.

    A ``funded`` run has no key of the caller's for a model provider to refuse.
    Its provider's failures arrive with the provider's status and the
    platform's own fixed sentence in place of the provider's words, and a 401,
    403, 404 or 413 said that way — or any 402 without ``top_up_url`` — is
    rebuilt as a plain :class:`~mandala_computer.APIError`: the table's class
    would blame the caller's API key, their role, the computer or the request,
    and :class:`~mandala_computer.ModelProviderError` the caller's model
    account, and none of them is the cause. The TypeScript SDK draws the same
    line.

    On a run with the caller's key, a 404 or a 413 the model API answered is a
    :class:`~mandala_computer.ModelProviderError` too, told apart from the
    platform's own by the ``model API: `` prefix the platform puts on everything
    it relays (see :func:`_relayed_from_model`). The table would call them
    :class:`~mandala_computer.NotFoundError` (no such computer) and
    :class:`~mandala_computer.FileTooLargeError` (page the transfer), and
    neither is what happened: the model provider did not know the model named,
    or found the request too large. The platform's own 404 and 413 on these
    routes carry no prefix and keep their classes.

    A 429 the model API answered stays a
    :class:`~mandala_computer.RateLimitError`, but without
    :attr:`~mandala_computer.RateLimitError.limit`,
    :attr:`~mandala_computer.RateLimitError.remaining` and
    :attr:`~mandala_computer.RateLimitError.reset`. Those come from the
    platform's ``RateLimit-*`` headers and describe the caller's Mandala budget,
    which is not what refused the call; the model provider's limit is. Its
    :attr:`~mandala_computer.APIError.retry_after` is kept: the platform
    forwards the model API's own wait, when it named one, as ``Retry-After``.
    The platform's own 429 on these routes carries no prefix and keeps its
    budget fields.

    ANY failure that ends a run after it has taken a step — listed in the body,
    or ``steps_seen`` step events delivered by the stream before it — is also
    marked so that :func:`~mandala_computer.is_transient` answers ``False``,
    whatever its status or ``reason``. The steps are on the desktop, and sending
    the same prompt again would repeat them. The same failure before any step is
    not marked: nothing ran. ``once`` says the call answers only when its run
    ends, so a body cut short may have listed steps, and that is marked too.
    This is the one place the mark is set, and
    :func:`~mandala_computer.is_transient` the one place it is read (OPL-5446).

    A 504 is the other status that needs a second look. The platform relays the
    model API's own ``timeout_error`` on a failed ``agent_once`` run as an HTTP
    504 whose JSON body carries the run's ``usage`` and ``steps_taken``. That is
    the platform reporting a downstream timeout, not a hop that stopped waiting,
    so it is rebuilt as a plain :class:`~mandala_computer.APIError` — the class
    :func:`error_for_status` already gives the same 504 reported mid-stream.
    A body-less 504 (or one without either field) is left a
    :class:`~mandala_computer.GatewayTimeoutError`: that is an edge cut, and the
    run went with the connection. Every other status is returned as it is.
    """
    if isinstance(exc, (ModelProviderError, InsufficientCreditsError)):
        return exc
    after_steps = steps_seen > 0 or _reports_steps(exc.body) or (once and exc._body_lost)
    if exc.status == 402 and _offers_top_up(exc):
        cls: type[APIError] = InsufficientCreditsError
    elif funded and (
        exc.status == 402 or (exc.status in (401, 403, 404, 413) and _funded_provider_failure(exc))
    ):
        cls = APIError
    elif exc.status in (402, 404, 413) and _relayed_from_model(exc):
        cls = ModelProviderError
    elif exc.status == 429 and _relayed_from_model(exc):
        # The constructor's defaults leave limit, remaining and reset None.
        cls = RateLimitError
    elif (
        exc.status == 504
        and isinstance(exc, GatewayTimeoutError)
        and isinstance(exc.body, Mapping)
        and ("steps_taken" in exc.body or "usage" in exc.body)
    ):
        cls = APIError
    else:
        if after_steps:
            exc._after_agent_steps = True
        return exc
    details: dict[str, Any] = {
        "status": exc.status,
        "body": exc.body,
        "retry_after": exc.retry_after,
        "request_id": exc.request_id,
        "allow": exc.allow,
        "www_authenticate": exc.www_authenticate,
        "method": exc.method,
    }
    if cls is InsufficientCreditsError:
        sent = exc.body.get("top_up_url") if isinstance(exc.body, Mapping) else None
        link = top_up_link(sent, base_url)
        message = f"{exc} (add credits at {link})" if link else str(exc)
        error: APIError = InsufficientCreditsError(message, **details, base_url=base_url)
    else:
        error = cls(str(exc), **details)
    error.reason = exc.reason
    error.agent = exc.agent
    error.idempotency_key = exc.idempotency_key
    error._redirected = exc._redirected
    if after_steps:
        error._after_agent_steps = True
    return error


#: The header the platform puts on a suspended computer's saved frame.
FRAME_HEADER = "X-GC-Frame"
#: The headers naming the capture a live screenshot was cut from, and its size.
CAPTURE_HEADER = "X-GC-Capture"
CAPTURE_SIZE_HEADER = "X-GC-Capture-Size"


def _screenshot_info(data: bytes, headers: httpx.Headers) -> ScreenshotInfo:
    """A screenshot's bytes, with its type, the platform's suspended marker, and
    the capture it was cut from. A name or a size that does not read as one is
    dropped, and the size goes with the name: a size is only of use for a crop
    of a capture that can be named."""
    frame = headers.get(FRAME_HEADER, "")
    capture = _api.capture_name(headers.get(CAPTURE_HEADER))
    size = _api.capture_size(headers.get(CAPTURE_SIZE_HEADER)) if capture else None
    return ScreenshotInfo(
        data=data,
        content_type=headers.get("content-type", ""),
        suspended=frame.strip().lower() == "suspended",
        capture=capture,
        capture_size=size,
    )


def _open_outcome(result: ExecResult) -> ExecResult:
    """``open()``'s result, or the error for a launch that never happened.

    The command it sends looks for a browser in the foreground and exits 127
    naming the three it tried when the image has none, so a non-zero exit means
    no browser was started and nothing will appear on the screen. A wait that
    timed out never learned whether one was, which is no better an answer to
    return as a result. That used to come back as a result nobody checks, which
    is how a missing browser read as success (OPL-3705).
    """
    if result.ok:
        return result
    if result.timed_out:
        raise MandalaError("open() could not confirm a browser started: the launch timed out")
    said = result.stderr_text.strip()
    detail = said or f"exit code {result.exit_code}"
    raise MandalaError(f"open() did not start a browser: {detail}")


def _attach_agent_partial(exc: APIError, *, base_url: str | None = None) -> None:
    """Carry a refused non-streaming run's own account onto the error it raises.

    A non-streaming agent run can be refused **after** it has already driven the
    desktop. The platform rechecks the credential, the role and the account's
    standing before each further model call and before each tool, and a failure
    there is a 401 or a 403 with reason ``revoked``. The model API can end the
    run too, with its own status for the account behind the caller's model key,
    relayed as it came: 402 ``billing_error``, 403 ``permission_error``, 429,
    504 ``timeout_error``, 529 ``overloaded_error``. Either way the loop stops
    with an HTTP status rather than with a body this SDK reads as a result. The
    steps already taken stand on the desktop and their tokens are already spent
    on the caller's model key, and that refusal body is the only place either is
    ever reported.

    So the account is moved onto the exception as
    :attr:`~mandala_computer.MandalaError.agent`, which is where the streaming
    half already puts it. The exception itself is left alone otherwise — same
    class, same message, same status — because that message is the platform's own
    reason for refusing, and a caller already catching
    :class:`~mandala_computer.AuthenticationError` around this call keeps catching
    exactly what it did before.

    Attached only when the body actually carries an account — a ``usage`` object
    or a list of completed steps. A 401 from a bad API key on the very first
    attempt carries neither, and answering it with an empty
    :class:`~mandala_computer.AgentFailed` would make ``if e.agent:`` mean "this
    came from the agent route" where it currently means "there is a record of
    what the run did". (OPL-4804)
    """
    if exc.agent is not None or not isinstance(exc.body, Mapping):
        return
    usage = exc.body.get("usage")
    # Either name for the completed steps, on the one rule the converter reads
    # them by — which is what keeps the gate and the record from disagreeing.
    steps = any(isinstance(exc.body.get(name), list) for name in ("steps", "steps_taken"))
    if not isinstance(usage, Mapping) and not steps:
        return
    # ``status`` off the body would be the platform repeating itself at best; the
    # status that refused this request is the one on the response.
    failure = to_agent_event("error", {**exc.body, "status": exc.status}, 0, base_url=base_url)
    if isinstance(failure, AgentFailed):  # defensive: the converter owns this shape
        exc.agent = failure


def _create_only_refusal(err: ConflictError) -> ConflictError:
    """A create-only upload's 409, never left looking like a passing conflict.

    The platform answers a create-only upload's taken path with 409 ``exists``,
    and the transport maps that body to :class:`FileExistsError`. But a 409 can
    arrive without a word this SDK can read: the body interrupted in flight,
    empty, a proxy's page instead of the platform's JSON, or JSON with no
    ``reason``, a ``reason`` that is not a string, or a blank one. A bare
    :class:`ConflictError` was what :func:`is_transient` called worth sending
    again before OPL-5974, and its ``code`` could still make it so — a retry of
    a refusal that was not said to clear, and one that could create the file
    later if the path were cleared in between. So the request's
    own context, create-only, decides here what the status alone cannot: the
    refusal is a :class:`CreateOnlyConflictError`, final, with a message that
    says only that it was a conflict whose reason is unknown. A 409 that DID
    carry a string reason is returned as it is, whatever the word.

    The caller raises the result ``from None`` when it is new: the original
    error's message is the body's own text, which could say "already exists"
    without the platform's ``exists`` reason, and a chained traceback would
    print it. The body stays on the new error.
    """
    if isinstance(err, (FileExistsError, CreateOnlyConflictError)) or (
        isinstance(err.reason, str) and err.reason.strip()
    ):
        return err
    refusal = CreateOnlyConflictError(
        # Neutral on purpose, and not the body's own text: a reasonless body whose
        # ``error`` says "already exists" would carry the very claim this avoids.
        "a create-only upload was refused as a conflict, reason unknown: the 409 "
        "carried no reason that could be read, so whether the path is taken was not said; "
        "treat it as final rather than sending the same write again",
        status=err.status,
        body=err.body,
        retry_after=err.retry_after,
        request_id=err.request_id,
        allow=err.allow,
        www_authenticate=err.www_authenticate,
        method=err.method,
    )
    # The constructor reads the body again, and would keep a blank word. Unknown
    # is ``None``, as documented on CreateOnlyConflictError.
    refusal.reason = None
    return refusal


def _no_wake_refusal(err: ConflictError) -> ConflictError:
    """A no-wake transfer's 409, as what it says: the computer is not running.

    The reference documents that refusal as carrying no ``reason`` (and a
    platform change gives it ``unavailable``); either way nothing but a start
    changes it, and a bare :class:`ConflictError` would be called worth sending
    again. A 409 carrying any other word, or already classified, is returned as
    it is.
    """
    if isinstance(err, (FileExistsError, CreateOnlyConflictError, ComputerNotRunningError)):
        return err
    reason = err.reason.strip() if isinstance(err.reason, str) else ""
    if reason and reason != "unavailable":
        return err
    refusal = ComputerNotRunningError(
        str(err),
        status=err.status,
        body=err.body,
        retry_after=err.retry_after,
        request_id=err.request_id,
        allow=err.allow,
        www_authenticate=err.www_authenticate,
        method=err.method,
    )
    refusal.reason = reason or None
    return refusal


def _chunk_refusal(err: ConflictError, *, no_wake: bool) -> ConflictError:
    """A resumable-upload chunk's 409, as what it says.

    ``unavailable`` under ``no_wake`` is the computer not running. ``exists``
    arrives already as :class:`FileExistsError`. Any other word passes through.
    A 409 with no reason is an offset or metadata conflict with what is staged
    (typically a chunk resent after a lost answer, or one sent to an upload
    already finished), whatever ``overwrite`` was sent, so it is not the
    create-only refusal of a single-request write: the platform's own message
    is kept and the remedy is to read :meth:`Computer.file_upload` and resend
    from its offset. Only when the body gave no message at all is a neutral one
    put in its place.
    """
    if no_wake and err.reason == "unavailable":
        return _no_wake_refusal(err)
    if err.reason is not None or isinstance(err, (FileExistsError, CreateOnlyConflictError)):
        return err
    message = err.body.get("error") if isinstance(err.body, Mapping) else None
    if isinstance(message, str) and message.strip():
        return err
    return ConflictError(
        "the upload chunk was refused as a conflict: its offset or metadata may disagree "
        "with what is staged; read file_upload() and resend from its offset, or cancel and "
        "use a new upload_id",
        status=err.status,
        body=err.body,
        retry_after=err.retry_after,
        request_id=err.request_id,
        allow=err.allow,
        www_authenticate=err.www_authenticate,
        method=err.method,
    )


def _upload_refusal(err: ConflictError, *, overwrite: bool, no_wake: bool) -> ConflictError:
    """An upload's 409, classified by what the request asked for.

    ``unavailable`` under ``no_wake`` is the computer not running whichever
    else was asked. A 409 with no word at all is ambiguous when the upload was
    both create-only and no-wake, and there it is the create-only refusal,
    which claims nothing about the path or the computer.
    """
    if no_wake and err.reason == "unavailable":
        return _no_wake_refusal(err)
    if not overwrite:
        return _create_only_refusal(err)
    if no_wake:
        return _no_wake_refusal(err)
    return err


def _bytes_written(resp: httpx.Response) -> int | None:
    """The byte count an upload's answer reports, or ``None`` where it says none.

    Lenient where the rest of this file is strict, and deliberately: the write
    has already happened, so an answer this client cannot read is "the platform
    did not say" rather than a failure to raise over a file that landed.
    """
    try:
        data = resp.json()
    except ValueError:
        return None
    written = data.get("bytes") if isinstance(data, Mapping) else None
    if isinstance(written, bool) or not isinstance(written, (int, float)):
        return None
    if isinstance(written, float) and not written.is_integer():
        return None
    return int(written) if written >= 0 else None


def _snapshot_sweep(purge_snapshots: object, delete_snapshots: object) -> bool:
    """``delete``'s snapshot sweep, from whichever spelling of it was used.

    Each is checked as a real ``bool`` before they are compared, so ``"false"``
    is refused under its own name rather than compared as a truthy string.
    """
    purge = None if purge_snapshots is None else _api.flag(purge_snapshots, "purge_snapshots")
    sweep = None if delete_snapshots is None else _api.flag(delete_snapshots, "delete_snapshots")
    if purge is not None and sweep is not None and purge != sweep:
        raise TypeError(
            "delete() got purge_snapshots and delete_snapshots with different values; "
            "pass delete_snapshots only"
        )
    return bool(sweep if sweep is not None else purge)


def _file_body(data: bytes | str) -> bytes:
    if isinstance(data, str):
        # Unpaired surrogates are not UTF-8; ``encode`` raises
        # ``UnicodeEncodeError``, which a caller wrapping ``write_file`` in
        # ``except ValueError`` would miss. Clipboard, env and document already
        # convert it.
        try:
            body = data.encode()
        except UnicodeEncodeError as exc:
            raise ValueError("file data must be valid UTF-8") from exc
    else:
        body = data
    if len(body) > FILE_SIZE_LIMIT:
        # FileTooLargeError, as the platform's own 413 is, and still a ValueError.
        raise _UploadTooLargeError(
            f"file data may not exceed {FILE_SIZE_LIMIT // (1024 * 1024)} MiB"
        )
    return body


@contextmanager
def _download_sink(dest: str | os.PathLike[str] | IO[bytes]) -> Iterator[IO[bytes]]:
    """Where a download's bytes go, whether it was named a path or handed a file.

    A file this opened is one nothing else can close, so it is closed here. One
    the caller opened is left alone — closing it would end a transfer they may
    have meant to go on writing to, and a download is not the owner of somebody
    else's handle.
    """
    if isinstance(dest, (str, os.PathLike)):
        with open(dest, "wb") as f:
            yield f
        return
    yield dest


def _write_all(sink: IO[bytes], data: bytes) -> None:
    """Write one downloaded part completely before fetching the next one.

    Binary streams may accept fewer bytes than they were handed. Advancing the
    remote range after such a write would silently leave a hole in the local
    file, while counting the whole part as written. A write that accepts
    nothing cannot be retried safely here — a nonblocking sink needs its caller
    to arrange readiness — so it is reported rather than spun on forever.
    """
    view = memoryview(data)
    while view:
        written = sink.write(view)
        if written is None or written <= 0:
            raise OSError("download destination write made no progress")
        if written > len(view):
            raise OSError(
                f"download destination reported writing {written} bytes from "
                f"a {len(view)}-byte buffer"
            )
        view = view[written:]


def _empty_guest_file(exc: RangeNotSatisfiableError) -> bool:
    """Whether a refused range is really a file with nothing in it.

    An empty file has no byte at any position, so it refuses *every* window —
    including the first one a download asks for. That is the platform being
    consistent rather than a failure, and the zero length it puts on the refusal
    is what says so.

    Only ever asked of the FIRST window, which is why the offset is not a
    parameter. A range refused later in a download is a file that shrank while
    it was being read, and reading that as an ending would hand back a truncated
    file with nothing raised — the silent truncation every ``Content-Range`` on
    this path exists to prevent.
    """
    return exc.size == 0


def _continues(path: str, asked_from: int, part: FilePart, total_was: int | None) -> None:
    """Refuse a window that does not continue the download it arrived for.

    The loop's own invariant, and it has to be the loop's: neither of these is
    visible inside one response. A window is only wrong relative to the one that
    should have come, and a length is only wrong relative to the one before it.

    **It has to start where it was asked to.** A range anchored at the start
    keeps its start — only its far end is ever trimmed — so a window beginning
    anywhere else is not the one that was asked for. Appending it would put
    foreign bytes at a position nothing downstream would ever check, and where
    the same window comes back every time (a cache in front of the platform, a
    hop that drops the header) the loop would never end either. Asked of the
    first window too, where the offset is zero: an opening window that starts
    elsewhere writes the middle of the file over its beginning, and is no more
    obviously wrong for having gone first.

    **The file must not have got shorter.** Growing is followed and shrinking is
    not, and the asymmetry is the point rather than an inconsistency. Bytes
    appended to a file leave the ones already read exactly where they were, so a
    download that follows the new end is still one file. A file that got shorter
    was rewritten or truncated, which means the earlier windows came from
    something that no longer exists — and finishing would hand back two files
    spliced at whatever offset the change happened to land on, with a byte count
    that looks entirely reasonable.
    """
    if part.offset != asked_from:
        raise MandalaError(
            f"{path}: asked for the window at offset {asked_from} and got the one at "
            f"{part.offset}. Appending that would put the wrong bytes at the wrong "
            "place, and asking again would ask the same question."
        )
    if total_was is not None and part.total is not None and part.total < total_was:
        raise MandalaError(
            f"{path}: was {total_was} bytes and is {part.total} part-way through being "
            "read. What has already been written came from a file that no longer "
            "exists, so going on would splice two of them together."
        )


def _started_key(stamp: str) -> tuple[int, float]:
    """``Move.started_at`` as something two of them can be ordered by.

    The raw string is not that, and the failure is narrow but real: RFC 3339
    with a fractional part sorts BEFORE the same instant without one, because
    ``'.'`` (46) precedes ``'Z'`` (90) —

        '2026-08-23T02:00:12.999Z' < '2026-08-23T02:00:12Z'   ->  True

    — so the later of two moves inside one second reads as the older. Go's
    ``RFC3339`` and ``RFC3339Nano`` produce exactly that mix, and
    :meth:`ComputerFields._my_move` uses this to pick the newest finished move
    when there is no live one. Picking the stale row there is the same misread
    OPL-4222 fixed for live-versus-finished: ``moved`` means the machine HAS
    changed hosts, so acting on an older row sends a resize at a computer that
    is somewhere else (adversarial review, OPL-4232).

    Text cannot carry that comparison, and every repair of the text is a repair
    of one spelling. Normalising the fraction is enough only once the zone
    suffix agrees, because RFC 3339 writes UTC as both ``Z`` and ``+00:00`` and
    ``'+'`` (43) precedes ``'Z'`` (90). Agreeing the suffix is in turn enough
    only while every stamp is UTC: at two real offsets the text orders by the
    offset rather than by the instant, so ``09:00+02:00`` sorted after
    ``08:00-05:00`` when those are 07:00Z and 13:00Z, and ``max`` handed back
    the older row.

    So the key is the INSTANT. The POSIX timestamp of the parsed stamp orders
    correctly across every offset and fraction at once, with no spelling left
    to repair. A stamp carrying no offset is read as UTC, which is what the
    platform writes and what every other reader of these stamps assumes; the
    alternative — treating a well-formed local stamp as undateable — would sort
    a row oldest for a property that says nothing about its age.

    The fraction is padded to microseconds BEFORE parsing, because on 3.10
    ``fromisoformat`` reads only what ``isoformat`` writes: exactly three or
    six fractional digits. Go's ``RFC3339Nano`` trims trailing zeros, so
    ``.5`` and ``.123456789`` both reach this and both raise there — and a
    stamp that lands in the fallback sorts OLDEST, which on the newest row is
    worse than the text key this replaces. 3.11 relaxed the parser; the padding
    is what keeps 3.10 reading the same stamps (second review pass, OPL-4480).

    The key is a pair and stops at the instant: :meth:`ComputerFields._my_move`
    breaks ties on POSITION, which is the platform's own order, and any third
    element here would decide before it ever got the chance — putting the raw
    text there let ``02:00:12Z`` beat ``02:00:12+00:00`` on ``'Z' > '+'`` and
    hand back the older row, which is this key's whole reason for existing.

    A stamp this cannot read sorts oldest rather than raising: this runs on a
    listing, and one unreadable row must not cost the caller the other one
    (adversarial review, OPL-4480).
    """
    # Tier 0 is everything that is not a stamp at all — empty, or text that does
    # not begin the way one does. It sorts OLDEST, so a row nobody can date never
    # displaces a row that can be: `max` here is choosing what to hand the
    # caller, and an unreadable stamp is not evidence of being recent.
    if not stamp[:1].isdigit():
        return (0, 0.0)
    # `fromisoformat` learned `Z` in 3.11; the rewrite keeps 3.10 reading it.
    text = stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp
    head, dot, rest = text.partition(".")
    digits = rest[: len(rest) - len(rest.lstrip("0123456789"))] if dot else ""
    if dot and not digits:
        # A separator with nothing after it is not a fraction, and this refuses
        # it here rather than leaving it to the parser. `fromisoformat` reads
        # `…12.+00:00` on 3.10 through 3.12 and rejects it from 3.13, so
        # delegating would make the same malformed stamp readable on some of
        # this package's supported versions and unreadable on the rest — which
        # CI caught across the matrix and no single interpreter could
        # (third review pass, OPL-4480).
        return (0, 0.0)
    if digits:
        # Padding is gated on the DIGITS: `.000000` for an absent fraction
        # would promote a malformed stamp to a dated one that can win `max`.
        text = f"{head}.{(digits + '000000')[:6]}{rest[len(digits) :]}"
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return (0, 0.0)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (1, when.timestamp())


#: How many releases of refused browser grants may be in flight at once, across
#: every computer: each runs on a thread of its own (see
#: ``Computer._release_refused_grant``).
_RELEASE_SLOTS = threading.BoundedSemaphore(4)


#: How long a Unicode ``type`` may take: the platform gives the guest 75
#: seconds for the whole request and its proxy 95, and this adds the slack every
#: guest deadline gets.
UNICODE_TYPE_TIMEOUT = 95.0 + DEADLINE_SLACK
#: How long an OpenAI input batch may take: the platform's proxy allows 93
#: seconds for the batch, its context read and transport together, and this
#: adds the same slack.
INPUT_BATCH_TIMEOUT = 93.0 + DEADLINE_SLACK
#: What a batch screenshot adds to that: the longest settle (5 s) and a
#: screenshot's own 15 s (OPL-7059).
INPUT_BATCH_SCREENSHOT_EXTRA = 20.0


def _batch_answer(body: object) -> bool:
    """Whether a refusal's body is a batch's own result rather than an ordinary
    error: the platform tells the two apart by ``completed``, which an ordinary
    error never carries."""
    return isinstance(body, Mapping) and "completed" in body


def _input_batch_outcome(
    data: Mapping[str, Any], sent: int, where: str, asked: bool
) -> InputBatchResult:
    """A 200's batch answer, raised as :class:`InputBatchError` if it stopped.

    A success status with a stopped batch contradicts the platform's own
    contract; it is reported the way a stopped batch is, so a returned result
    always ran in full. So is any other sign of a failure beside ``ok: true``:
    fewer actions than were sent, an action whose own ``ok`` is false, a
    ``failed_index`` or an ``error``. Each is evidence that something did not
    run, and a caller handed back a success would carry on as if it had."""
    result = InputBatchResult.from_api(data, where)
    if (
        not result.ok
        or result.completed != sent
        or not all(action.ok for action in result.results)
        or result.failed_index is not None
        or result.error is not None
    ):
        raise InputBatchError(
            result.error or f"the batch stopped after {result.completed} of {sent} actions",
            status=200,
            result=replace(result, ok=False),
            body=data,
            method="POST",
        )
    return replace(result, context=_input_context(data)) if asked else result


#: The statuses a batch that stopped part-way is answered with: the platform's
#: reference lists a batch result beside the ordinary error on exactly these.
_BATCH_FAILURE_STATUSES = frozenset({400, 409, 502, 503})


#: Fields only a batch's own result carries. Any of them in a refusal's body is
#: evidence the batch began, whether or not the rest of the result is there.
_BATCH_RESULT_FIELDS = ("completed", "results", "failed_index")


def _ordinary_refusal(body: object) -> bool:
    """Whether a refusal's body reads as the platform's ordinary error: an
    object with an ``error`` sentence and nothing of a batch result in it."""
    if not isinstance(body, Mapping) or any(f in body for f in _BATCH_RESULT_FIELDS):
        return False
    error = body.get("error")
    return isinstance(error, str) and bool(error.strip())


def _input_batch_refusal(exc: APIError, where: str) -> APIError:
    """A refusal answered with the batch as far as it went, as
    :class:`InputBatchError`; any other refusal as it was.

    The platform tells a refusal before any action ran (its ordinary error) from
    a batch that stopped part-way (the batch's own result) by ``completed``. A
    body that is neither — interrupted in flight, empty, a proxy's page —
    cannot say which one this was, at a status that can carry either. Such an
    error keeps its class, and is marked so that
    :func:`~mandala_computer.is_transient` answers ``False`` whatever its
    class would otherwise say: actions may already have run.
    """
    if not _batch_answer(exc.body):
        if exc.status in _BATCH_FAILURE_STATUSES and not _ordinary_refusal(exc.body):
            exc._batch_outcome_unknown = True
        return exc
    error = InputBatchError(
        str(exc),
        status=exc.status,
        result=InputBatchResult.from_api(exc.body, where),
        body=exc.body,
        retry_after=exc.retry_after,
        request_id=exc.request_id,
        allow=exc.allow,
        www_authenticate=exc.www_authenticate,
        method=exc.method,
    )
    error.reason = exc.reason
    return error


def _mechanism(res: Mapping[str, Any]) -> str | None:
    """``mechanism`` off a ``type`` answer: a word, or ``None`` when absent.

    An open set by position: the platform documents four words, and any other
    is shown as sent rather than refused.
    """
    value = res.get("mechanism")
    return value if isinstance(value, str) and value else None


def _cursor(res: Mapping[str, Any]) -> tuple[int, int] | None:
    """The pointer position out of an input response, if it is known.

    ``known`` is false on a computer whose pointer nothing has placed yet. It is
    checked rather than assumed because the coordinates are still present and
    still zero in that case, which is indistinguishable from the corner of the
    screen — the exact wrong answer to give a caller about to move relative to it.

    Read TRUE-only, through the classifier every other claim about the world
    goes through (``valid``, ``allowed``, ``gone``, ``orphaned``). Raw truthiness
    read a ``known`` of ``"false"`` — what a backend encoding its booleans as
    strings sends — as a non-empty string and therefore as the pointer being
    somewhere, and a flag nobody can read is not somebody saying where it is.
    """
    if _wire(res, "known") is not _Wire.TRUE:
        return None
    x, y = res.get("x"), res.get("y")
    # known=true with a missing or unusable coordinate is the same as unknown:
    # coercing null to zero would report the corner of the screen.
    if x is None or y is None:
        return None
    try:
        return int(x), int(y)
    # `OverflowError` with the two obvious ones, and it is the one that was
    # missing here: `json.loads("1e309")` is `inf`, and `int(inf)` raises a
    # class that is neither a `TypeError` nor a `ValueError` — so an infinite
    # coordinate left `cursor_position()` as a bare builtin rather than as the
    # `None` this function exists to answer with. `_num`, `_opt_num` and
    # `_exit_code` in `_models` all catch it for the same reason
    # (adversarial review, OPL-4232).
    except (OverflowError, TypeError, ValueError):
        return None


def _windows_from_response(data: Mapping[str, Any]) -> list[Window]:
    """Validate the embedded windows collection before building its rows.

    Every row has to NAME a window. ``id`` is the whole of what a listing is for
    — every one of the eight window actions takes it — and ``_text`` answers
    ``""`` for one that is absent, null or unreadable. That row is a window a
    caller can see and cannot touch: it matches nothing on the desktop, and
    nothing downstream refuses it either, since ``_api.window`` quotes the id
    rather than rejecting it.

    Refused WHOLE rather than dropped, because dropping is the failure
    ``TemplateBuild.from_api`` raises over one surface along (OPL-3835: schema
    drift as a shorter inventory that looked complete), and because it is the
    platform's own posture on its side of this route — a window it could not
    describe is left out and the answer then carries "a window on this desktop
    could not be described, so this list is missing one that exists", on the
    reasoning that a prefix of a window list is a complete-looking answer that
    is wrong.

    The refusal stops here rather than moving into :meth:`Window.from_api`,
    which also runs on the event stream and has to stay total. See its docstring
    (OPL-4200).
    """
    rows = data.get("windows")
    if rows is None:
        return []
    if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
        raise MandalaError(
            "GET windows answered with a windows field that is not an array of objects"
        )
    windows = [Window.from_api(row) for row in rows]
    for position, window in enumerate(windows):
        if not window.id:
            raise MandalaError(
                f"GET windows answered a window with no id (row {position} of "
                f"{len(windows)}, title {window.title!r}); every window action takes an id, "
                "so a listing carrying one that names nothing is drift rather than a desktop"
            )
    return windows


def _input_context(data: Mapping[str, Any]) -> InputContext:
    """The context an input answer carries, for a request that asked for one.

    An answer with neither a context nor the reason it has none is what a macOS
    computer sends: the action was carried out and the windows were not read.
    That is ``windows=None`` with an ``error``, never an empty desktop, and not
    an exception, which would read as the action having failed.
    """
    context = data.get("context")
    if isinstance(context, Mapping):
        if not isinstance(context.get("windows"), list):
            raise MandalaError("POST input answered a context whose windows is not an array")
        focused = context.get("focused")
        if focused is not None and not isinstance(focused, Mapping):
            raise MandalaError("POST input answered a context whose focused is not a window")
        # Beside a context, context_error says why it has no page (OPL-5544).
        beside = data.get("context_error")
        if beside is not None and not isinstance(beside, str):
            raise MandalaError("POST input answered a context_error that is not a string")
        dom = context.get("dom")
        return InputContext(
            windows=_windows_from_response(context),
            focused=None if focused is None else Window.from_api(focused),
            error=beside or None,
            # Absent from a platform that predates page context, and whenever
            # the focused window is not Chromium.
            dom=None if dom is None else PageContext.from_api(dom),
        )
    error = data.get("context_error")
    if isinstance(error, str) and error:
        return InputContext(windows=None, focused=None, error=error)
    return InputContext(
        windows=None, focused=None, error="the platform sent no context for this computer"
    )


def _clipboard_text(data: Mapping[str, Any]) -> str:
    """The selection out of a clipboard read, checked rather than coerced.

    ``str(None)`` is "None" — a four-letter clipboard nobody copied,
    indistinguishable from a real one, and pasted somewhere by whoever asked for
    it.

    Shared with the async client rather than written twice, for the reason
    :func:`_windows_from_response` is shared: two copies of a validation are two
    places to change it, and the one that gets missed fails open.
    """
    text = data.get("text")
    if not isinstance(text, str):
        raise MandalaError("the clipboard read did not come back with any text in it")
    return text


def _non_negative(number: int, message: str) -> int:
    """``number``, or ``MandalaError`` if it is below zero."""
    if number < 0:
        raise MandalaError(message)
    return number


def _require_whole(value: object, message: str) -> int:
    """A whole number off the wire, or MandalaError.

    ``int()`` truncates towards zero, and for two of the fields that call this
    ``0`` is a real answer — never suspend, nothing deleted — so a fraction
    becoming ``0`` is the misread those call sites exist to refuse. The third,
    a background command's pid, has no use for ``0`` either way and is guarded
    before it ever gets here.

    A negative is refused for the same reason and by the same argument. Every
    caller asks a quantity that has no negative reading — how many snapshots
    were destroyed, how many minutes a machine may idle — so ``-1`` is not a
    small answer, it is an unusable one, and reporting it as a count or a
    duration is the misread this function exists to stop one line short of
    (adversarial review, OPL-4480).
    """
    if isinstance(value, bool):
        raise MandalaError(message)
    if isinstance(value, int):
        return _non_negative(value, message)
    if isinstance(value, float):
        if not math.isfinite(value) or value != int(value):
            raise MandalaError(message)
        return _non_negative(int(value), message)
    if isinstance(value, str):
        try:
            return _non_negative(int(value), message)
        # `OverflowError` for the reason `_cursor` gives: a builtin escaping
        # here reports a successful call as a failure, and the obvious
        # response to that is to try again (OPL-4232).
        except (OverflowError, ValueError) as exc:
            raise MandalaError(message) from exc
    raise MandalaError(message)


def _snapshots_deleted(data: Mapping[str, Any]) -> int | None:
    """The delete count, with malformed success payloads kept inside the SDK error family."""
    deleted = data.get("snapshots_deleted")
    if deleted is None:
        return None
    return _require_whole(
        deleted, "DELETE computer answered with an invalid snapshots_deleted count"
    )


#: The one snapshot state that is not a snapshot.
#:
#: A capture registers its row before any bytes move and the row becomes
#: ``pending`` in place, under the id it was allocated (platform OPL-4562). So
#: "still going" is a state to read and not an id to recognise — it used to be
#: both, when the placeholder was called ``cap-`` plus the computer's own id.
CAPTURING = "capturing"


def capture_failed(computer_id: str, snapshot_id: str) -> str:
    """What a capture's row disappearing means, which is the only thing it can mean.

    A failure after the 202 has no response left to fail in: the platform logs
    it on the host, drops the ``capturing`` row and puts nothing in its place,
    and that absence is the whole signal (platform OPL-4562). Said as a failed
    capture rather than as a missing snapshot, because a caller who reads the
    latter goes looking for a row that was never stored.
    """
    return (
        f"the capture of {computer_id} failed: {snapshot_id} stopped being listed "
        "before it landed, and a capture that fails leaves no snapshot and no row"
    )


def capture_accepted_without_id() -> str:
    """A 202 with no id in it, which there is no waiting on.

    The id is the whole content of an accepted capture: it is what a poll
    matches, and there is no route that answers "the capture you just started".
    Reported as the malformed success payload it is, rather than being polled
    for and reported as a capture that failed — which is what an empty id would
    otherwise become on the first pass through :meth:`ComputerFields._captured`.

    Raised under ``wait=False`` too, and that is the case it matters most in.
    A caller who waits at least gets an exception; one who asked to hold the id
    was handed a placeholder that looks like a handle, cannot be polled, and
    leaves a running capture with nobody holding its id — a snapshot consuming storage
    and reachable only by guessing, which is the OPL-4561 failure this ticket
    exists to remove (Codex review).
    """
    return "the capture was accepted but the response carried no snapshot id"


def capture_timed_out(snapshot_id: str, timeout: float, *, short: bool = False) -> str:
    """A wait that ran out, which is not a capture that did.

    Names the id, because that is what the caller needs to pick the wait back
    up — the same id the 202 handed over, and the id the snapshot will keep.

    ``short`` is the case that sentence would be WRONG in, and it exists because
    refusing to read an absence off an incomplete listing created it: a capture
    that really did fail is then waited out to the deadline, and the ordinary
    message would tell the caller the capture is still going and the id is in
    ``snapshots()`` when neither is true (/code-review, OPL-4576). Passed only
    when no poll ever managed to answer about this id — one that did is the
    better evidence, and the ordinary sentence is right again.
    """
    if short:
        return (
            f"{snapshot_id} could not be read within {timeout:g}s: the snapshot listing "
            "came back marked incomplete — a hypervisor could not be reached — and a "
            "short listing cannot tell a capture still running from one that failed and "
            "left no row. Retry once the fleet answers whole"
        )
    return (
        f"{snapshot_id} was still capturing after {timeout:g}s (the capture has not "
        "stopped, only this wait has; it is in snapshots() under that id)"
    )


# What wait_for_guest() runs to decide the guest is answering. A builtin of both
# bash and cmd.exe, so it works on either OS without asking which one this is —
# and keeps working on an image with nothing installed. ``true`` used to be the
# probe and silently made the wait Linux-only: cmd.exe has no such command, so
# on Windows it could only spin until it timed out.
GUEST_PROBE = "exit 0"

# What wait_for_desktop() runs in the desktop session to decide it exists.
# Linux only — that wait never asks a Windows guest — so the shell builtin needs
# no cmd.exe spelling.
DESKTOP_PROBE = "true"


def _require_background_pid(data: Mapping[str, Any]) -> None:
    """Reject a successful start response that cannot identify its command."""
    raw = data.get("pid")
    try:
        # A fraction is refused rather than truncated. `int(3.9)` is 3, and a
        # handle built on it addresses a DIFFERENT guest process — so `kill()`
        # is a side effect on the wrong target, which is worse than the
        # misreported number `_require_whole` refuses for the sibling field
        # (adversarial review, OPL-4480).
        if isinstance(raw, float) and (not math.isfinite(raw) or raw != int(raw)):
            raise ValueError(raw)
        pid = 0 if raw is None else int(raw)
    # `OverflowError` for the reason `_cursor` gives. Like the delete count, the
    # side effect has already happened: the command is running in the guest, so
    # a builtin here loses the handle to it AND leaves the caller unable to tell
    # that from a start that never took (OPL-4232).
    except (OverflowError, TypeError, ValueError):
        pid = 0
    if isinstance(raw, bool) or pid <= 0:
        raise MandalaError("exec start answered without a positive pid")


#: The shortest a poll may wait after a 429, when the platform named no interval.
#:
#: Arbitrary, and any positive number would do; what matters is that a rate
#: limit never retries instantly.
RATE_LIMITED_FLOOR = 1.0


#: The default budget, in seconds, of the readiness waits on a macOS computer,
#: which can take about five minutes to boot.
MACOS_READY_TIMEOUT = 300.0


def ready_timeout(timeout: float | None, os: str, default: float) -> float:
    """The caller's ``timeout``, or the default for this operating system."""
    if timeout is not None:
        return timeout
    return MACOS_READY_TIMEOUT if os == "macos" else default


def check_wait_args(timeout: float, poll: float) -> None:
    """The two numbers every wait in this SDK is steered by, checked once.

    Shared so the halves cannot diverge, and they had (adversarial review,
    OPL-3835): ``poll=-1`` reached ``time.sleep(-1)`` and raised a bare
    ``ValueError`` out of the sync half, while ``asyncio.sleep(-1)`` returned at
    once and turned the async half into a tight loop against a metered endpoint.
    ``timeout=float("nan")`` was worse in both — every ``remaining <= 0``
    comparison is false against a NaN, so the deadline this method's docstring
    promises never arrived and the wait ran for ever.

    This lived in _resources.py, reached only by the build wait, while the
    other waits had nothing of the kind. One copy now, for the reason there is
    one predicate: the same question deserves the same answer wherever it is
    asked.

    NEGATIVE and non-finite only. Zero was refused too for one commit, and that
    was a compatibility break wider than the bug it was fixing (second
    adversarial review, OPL-3835): every sibling wait in this SDK —
    ``wait_until_built``, ``wait_until_running``, ``wait_for_guest`` — takes
    ``poll=0``, and this repository's own tests pass it at twenty-odd call
    sites. ``timeout=0`` is an already-expired deadline, and the sibling waits
    answer it with the ``TimeoutError`` their callers are catching; raising a
    ``ValueError`` instead would go past that handler.

    ``poll=0`` DOES mean no delay between polls, and against a live endpoint
    that is a hammering loop — ``time.sleep(0)`` and ``await asyncio.sleep(0)``
    both return at once (third adversarial review, OPL-3835). It is allowed
    anyway because it is not this method's property to fix: all eight sibling
    wait loops do the same thing with the same argument and there is no poll
    floor anywhere in the SDK, so refusing it HERE would make the helper
    stricter than the loops it serves. A floor is worth having; it is worth
    having everywhere at once, not smuggled in through the one wait a review
    happened to look at.
    """
    for value, what in ((timeout, "timeout"), (poll, "poll")):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError(f"{what} must be a finite, non-negative number of seconds")


def check_wait_for_timeout(timeout: object, computer_id: str, names: str) -> None:
    """``wait_for``'s deadline, as the exception class a sibling wait would raise.

    ``EventStream`` requires a positive finite timeout and complains with a
    bare ``MandalaError``. A computed remaining budget of ``-0.001`` is an
    already-expired deadline, and ``except TimeoutError`` around one of the
    other waits is what callers already write. ``timeout=0`` was special-cased
    for that reason (OPL-4222); any non-positive finite value is the same
    situation, and NaN/infinity are ``ValueError`` the way
    :func:`check_wait_args` answers them.
    """
    if timeout is None:
        return
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
    ):
        raise ValueError(f"timeout must be a finite number or None, not {timeout!r}")
    if timeout <= 0:
        raise TimeoutError(f"{computer_id} did not emit {names} within {timeout:g}s")


def _poll_delay(err: MandalaError, poll: float) -> float:
    """How long to leave before the next poll, when the last one failed.

    The ordinary interval, unless the platform asked for longer. A 429 is the
    one failure that says how long to wait, and ``_is_transient_for_poll`` polls
    through it — so a loop that ignored ``retry_after`` and asked again on its
    own faster cadence would be spending a rate limit to discover it was still
    rate limited. That is precisely why :class:`RateLimitError` used to be in
    ``_FATAL_WHILE_WAITING``, and honouring the header is the fix that set was
    standing in for (OPL-3724).

    THE FLOOR IS THE POINT, and ``poll`` cannot supply it. A ``RateLimitError``
    carries ``retry_after`` only when the platform sent a ``Retry-After``
    header, and it often does not; with ``poll=0`` — which this SDK accepts,
    because all eight waits do — the delay was then zero, so a wait hit a rate
    limiter and retried it back to back for the full half-hour default
    (/code-review, OPL-3835). That is the loop this floor exists to break.

    This was ``retry_delay`` in _resources.py, reached only by the build wait,
    while the other waits had nothing of the kind. One copy now, for the reason
    there is one predicate: the same question deserves the same answer wherever
    it is asked.
    """
    if isinstance(err, RateLimitError):
        after = err.retry_after
        usable = after if isinstance(after, (int, float)) and math.isfinite(after) else None
        return max(poll, usable or RATE_LIMITED_FLOOR)
    return poll


FIRST_POLL = 0.25
"""The first sleep of a ramped wait, in seconds; see :func:`_ramp_delay`."""


def _ramp_delay(turn: int, poll: float) -> float:
    """The sleep after a wait's ``turn``-th ordinary "not yet" (counting from 0).

    0.25s, doubling, and never more than ``poll``, so the caller's ``poll`` is
    the ceiling (one below 0.25s is used as is). For the readiness waits whose
    answer usually arrives within a second or two of the first read: a flat
    interval rounded every one of those up to a whole ``poll``, so a secret that
    landed just after a read made ``launch`` sleep out the rest of three
    seconds before noticing. The desktop probe's expected reasonless 409 is
    also an ordinary "not yet". Other failures use :func:`_poll_delay`, which
    still honours ``Retry-After``.
    """
    return min(FIRST_POLL * 2.0 ** min(turn, 30), poll)


DESKTOP_FAST_POLL = 0.1
"""The sleep between :meth:`Computer.wait_for_desktop`'s first probes, in seconds."""

DESKTOP_FAST_PROBES = 10
"""How many "not yet" answers :meth:`Computer.wait_for_desktop` sleeps
:data:`DESKTOP_FAST_POLL` after before it falls back to :func:`_ramp_delay`."""


def _desktop_delay(turn: int, poll: float) -> float:
    """The sleep after the desktop probe's ``turn``-th "not yet" (counting from 0).

    :data:`DESKTOP_FAST_POLL` for the first :data:`DESKTOP_FAST_PROBES`, then
    the ordinary ramp from 0.25s, never more than ``poll``. The desktop of a
    computer created with secrets logs in well under a second after its guest
    answers, and the ramp's 0.25s-then-0.5s sleeps found it up to half a second
    late every time. A probe is one short request, and a session that is that
    close is worth asking about more often; the ten fast probes cover about two
    seconds, and a desktop that takes longer than that (a cold boot) is waited
    on as before.
    """
    if turn < DESKTOP_FAST_PROBES:
        return min(DESKTOP_FAST_POLL, poll)
    return _ramp_delay(turn - DESKTOP_FAST_PROBES, poll)


def _guest_not_running(err: BaseException) -> bool:
    """Whether this is the guest routes' 400 for a machine that is not up yet.

    The one place a status means opposite things on two routes. ``POST
    computers/:id/exec`` answers 400 when the computer is not running — a
    moment, and one :meth:`Computer.wait_for_guest` exists to wait out. The
    control plane answers 400 for a malformed request, which is a defect, and
    ``_is_transient_for_poll`` is right to give up on it.

    Nothing in the error separates them, so the CALLER does: only the guest
    probe asks this, and only about its own failure. Kept out of the shared
    predicate for exactly that reason — a wait on a build or a move has no
    business waiting out a 400.
    """
    return isinstance(err, APIError) and err.status == 400


def _guest_probe_unavailable(err: BaseException) -> bool:
    """Whether the guest probe was refused as "not running" (409 ``unavailable``).

    Final to every other wait, and not to this one by itself: during an admitted
    start the computer reads stopped while its RAM is held, a cached
    ``running`` can be stale, and a boot can finish between the probe and the
    re-read. So :meth:`Computer.wait_for_guest` re-reads the computer after it
    and ends only when that read says stopped with nothing held ("call start()
    first"); otherwise it probes again (OPL-6080, as the TypeScript client does).
    """
    return isinstance(err, APIError) and err.status == 409 and err.reason == "unavailable"


def _desktop_wait_skipped(data: Mapping[str, Any]) -> bool:
    """Whether :meth:`Computer.wait_for_desktop` has nothing to ask this computer.

    Linux only: a Windows guest's desktop session is not reachable through this
    API, and a computer whose ``os`` was not reported is not assumed to have
    one. An explicit empty ``desktop`` is skipped too. An ABSENT ``desktop`` is
    not: the platform leaves the field out for an X11 desktop, which is what
    most Linux templates run — the case the wait matters most for. Read off the
    raw payload because :attr:`ComputerFields.desktop` answers ``""`` for both.
    """
    return data.get("os") != "linux" or data.get("desktop") == ""


def _desktop_wait_fatal(err: MandalaError) -> bool:
    """Whether a failed desktop probe ends :meth:`Computer.wait_for_desktop`.

    The no-desktop refusal is a 409 with no ``reason`` — deliberately, since the
    same sentence describes a guest where nobody will ever log in — and it is
    what the wait exists to outlast; a 5xx, a 429 or a ``contention`` 409 is the
    moment too, as :func:`_is_transient_for_poll` says. A computer that is not
    running (``reason: "unavailable"``) will not grow a desktop by being asked
    again, and a refusal of the request itself must not become a timeout.
    """
    return not _is_transient_for_poll(err, settling_409=True)


def _desktop_not_yet(err: MandalaError) -> bool:
    """The desktop probe's expected no-session response, rather than contention.

    Only this probe treats a reasonless 409 as an ordinary readiness observation.
    Classified conflicts keep their conservative polling delay.
    """
    return isinstance(err, APIError) and err.status == 409 and err.reason is None


def _desktop_timeout(computer_id: str, timeout: float) -> str:
    """What a ``wait_for_desktop`` that ran out of time says, on both handles."""
    return (
        f"{computer_id}'s desktop session was not active within {timeout:g}s (it may "
        "still be logging in, or nobody is logged in)"
    )


def _secrets_timeout(
    computer_id: str, timeout: float, observed: bool, fresh: bool, state: object = "delivering"
) -> str:
    """What a ``wait_for_secrets`` that ran out of time says, on both handles."""
    if not observed:
        return (
            f"{computer_id} could not be observed within {timeout:g}s, so whether its "
            "secrets arrived is unknown"
        )
    unreported = state == "unreported"
    if fresh:
        if unreported:
            return (
                f"{computer_id} was read for {timeout:g}s without reporting its bindings, so "
                "whether its secrets arrived is unknown"
            )
        return f"{computer_id}'s secrets were still being delivered after {timeout:g}s"
    last = (
        "it did not report its bindings" if unreported else "its secrets were still being delivered"
    )
    return (
        f"{computer_id} could not be reached for the last part of {timeout:g}s; when it last "
        f"answered {last}"
    )


def _browser_proxy_timeout(
    computer_id: str, timeout: float, observed: bool, fresh: bool, state: object = "applying"
) -> str:
    """What a ``wait_for_browser_proxy`` that ran out of time says, on both handles."""
    if not observed:
        return (
            f"{computer_id} could not be observed within {timeout:g}s, so whether its browsers "
            "have its proxy is unknown"
        )
    unreported = state == "unreported"
    if fresh:
        if unreported:
            return (
                f"{computer_id} was read for {timeout:g}s without reporting its browser proxy, "
                "so whether its browsers have it is unknown"
            )
        return f"{computer_id}'s browser proxy was still being applied after {timeout:g}s"
    last = (
        "it did not report its browser proxy"
        if unreported
        else "its browser proxy was still being applied"
    )
    return (
        f"{computer_id} could not be reached for the last part of {timeout:g}s; when it last "
        f"answered {last}"
    )


def _schedule_window(
    current: object, hour: int | None, minute: int | None, tz: str | None
) -> tuple[int, int, str]:
    """The window ``set_schedule`` sends: each part given, else the current
    schedule's, else the 04:00 UTC default for a computer that has none.

    ``current`` is the computer record's ``snapshot_schedule``, not the answer
    of ``GET .../schedule``: that route answers a computer with no schedule as
    ``{enabled: false, hour: 0, minute: 0, tz: "UTC"}``, which cannot be told
    apart from a disabled midnight-UTC schedule. The record omits the field
    when there is none, so a missing, empty or non-mapping value is "no
    schedule" and takes the default, as :attr:`ComputerFields.snapshot_schedule`
    reads it.

    The caller reads that record into a local and does NOT refresh the handle:
    a refresh replaces the whole payload and so drops a create envelope's
    ``start_error``, which ``wait_until_running`` and ``wait_for_guest`` fail
    fast on (OPL-4222).

    The platform stores the PUT's body whole, so a part not sent is a part
    reset: this is what keeps ``set_schedule(enabled=False)`` from moving the
    window. A stored value is passed on as it is, for the body's own checks.
    """
    if not isinstance(current, Mapping) or not current:
        return (
            4 if hour is None else hour,
            0 if minute is None else minute,
            "UTC" if tz is None else tz,
        )
    stored_hour, stored_minute, stored_tz = (
        current.get("hour"),
        current.get("minute"),
        current.get("tz"),
    )
    return (
        hour if hour is not None else 0 if stored_hour is None else stored_hour,
        minute if minute is not None else 0 if stored_minute is None else stored_minute,
        tz if tz is not None else "UTC" if stored_tz is None else stored_tz,
    )


def _egress_proxy_timeout(
    computer_id: str, timeout: float, observed: bool, fresh: bool, state: object = "applying"
) -> str:
    """What a ``wait_for_egress_proxy`` that ran out of time says, on both handles."""
    if not observed:
        return (
            f"{computer_id} could not be observed within {timeout:g}s, so whether its host "
            "holds its egress proxy's credentials is unknown"
        )
    if fresh:
        return (
            f"{computer_id}'s host still did not hold its egress proxy's credentials after "
            f"{timeout:g}s, so its connections are still being closed"
        )
    return (
        f"{computer_id} could not be reached for the last part of {timeout:g}s; when it last "
        "answered its host did not hold its egress proxy's credentials yet"
    )


def _ride_out(err: MandalaError, deadline: float, poll: float) -> float:
    """How long to sleep past a failed poll — or a re-raise, if it is not one.

    What every ``wait_*`` helper does with an exception, in one place, so that
    eight loops (four here, four on :class:`AsyncComputer`) cannot drift into
    eight answers the way three clients did.

    Returns a delay rather than sleeping, because the async twin has to await
    its sleep and the policy must not be written twice to say so. Never longer
    than what is left, so a caller polls once more and then meets its own
    deadline check — which is what ends the wait, so a failure on the last poll
    becomes the wait's ordinary timeout rather than a platform error nobody
    asked about.
    """
    if not _is_transient_for_poll(err):
        raise err
    remaining = deadline - time.monotonic()
    return min(_poll_delay(err, poll), remaining) if remaining > 0 else 0.0


class ComputerFields:
    """Read-only accessors over a computer payload.

    Shared by the sync and async handles — the field names are the API contract
    and there is no reason for two copies of them.
    """

    _data: dict[str, Any]
    # What the snapshot clone that made this handle said about the session
    # (platform OPL-4964). Kept APART from ``_data``, because a refresh
    # replaces ``_data`` with the computer's own record, which never repeats
    # the clone's answer — and the refresh a caller is most sure to make is
    # the ``wait_until_built()`` that follows every clone. Class defaults, so a
    # handle made any other way reads "nothing dropped".
    _memory_dropped: bool = False
    _memory_dropped_reason: str | None = None
    # The operation the last lifecycle call through this handle started
    # (platform OPL-5055). Apart from ``_data`` for the same reason: a
    # lifecycle answer is the only place it appears, and a start or stop that
    # answers an acknowledgement is followed by a refresh that replaces
    # ``_data``.
    _operation_id: str | None = None
    # Whether any read through this handle named a bound secret. A later one can
    # leave the bindings out, and ``launch()`` has to wait for them all the same.
    _bindings_read: bool = False
    # Telling a start that failed on its secrets from one that failed before it.
    # The platform keeps ``secrets_error`` until the next delivering start, and
    # the sentence is a fixed one. So these hold what the reads so far said of
    # the error and the generation, and the error that was there as this handle
    # last sent a start: that one is old until a read shows something newer.
    _error_read: str | None = None
    _generation_read: int | None = None
    _old_error: str | None = None
    #: How the last PATCH went — when, by which clocks, and whether its answer
    #: was the stored one of an earlier call — for judging a time it answered.
    _patch_exchange: _api.Exchange | None = None

    def _note_clone_answer(self, data: Mapping[str, Any]) -> None:
        self._memory_dropped = data.get("memory_dropped") is True
        reason = data.get("memory_dropped_reason")
        self._memory_dropped_reason = (
            reason if self._memory_dropped and isinstance(reason, str) else None
        )

    @property
    def operation_id(self) -> str | None:
        """The lifecycle operation the last lifecycle call made through this
        handle started (platform OPL-5055): the create or clone that returned
        it, or the latest ``start``, ``stop``, ``suspend``, ``restart``,
        ``rename``, ``move_to_workspace``, ``resize``, ``set_idle_suspend``, ``set_end_time``,
        ``set_browser_proxy`` or
        ``set_egress_proxy`` since. ``client.operations.wait(id)`` polls it to
        its end.

        Each of those calls replaces it with what its answer carried, so one
        that starts no operation — a ``rename`` or a setting change — leaves it
        ``None``. A refresh leaves it alone: reads never carry one. ``None`` on a handle from
        ``computers.get()`` or a listing, and wherever the platform could not
        record the operation, with the call done either way.

        Most are ``succeeded`` before the call returns. A clone's is ``running``
        until its disk is copied, which is what ``wait_until_built`` also waits
        for.
        """
        return self._operation_id

    @property
    def id(self) -> str:
        return str(self._data.get("id") or "")

    @property
    def name(self) -> str:
        return str(self._data.get("name") or "")

    @property
    def status(self) -> str:
        """State as of the last refresh.

        ``"running"`` or ``"stopped"`` for an ordinary computer, and
        ``"suspended"`` for one whose session has been written to disk — see
        :attr:`is_suspended`. A computer made by cloning — from a snapshot or
        from another computer — starts as ``"building"`` while its disk is
        copied, and becomes ``"build-failed"`` if that copy never finished. A
        macOS computer also reads ``"building"`` while it boots, which can take
        about five minutes; ``"stopped"`` or ``"suspended"`` after it means the
        boot failed. See :attr:`is_building`.

        ``"half-removed"`` is a computer whose deletion stopped partway and took
        its disk with it: its files were partly removed, every call that needs
        a disk is refused on it, it will never start again, and deleting it
        again is what clears it — see :attr:`half_removed`.
        :meth:`~Computer.wait_until_running`,
        :meth:`~Computer.wait_for_guest`, :meth:`~Computer.wait_for_secrets`,
        :meth:`~Computer.wait_for_browser_proxy`,
        :meth:`~Computer.wait_for_egress_proxy` and ``launch()`` raise on it at
        once rather than waiting out their timeout.

        The platform documents these six as a closed set: treat anything
        outside it as not startable rather than as ``"stopped"``.
        """
        return str(self._data.get("status") or "")

    @property
    def memory_dropped(self) -> bool:
        """On a computer returned by a snapshot clone: whether the memory
        snapshot's session was asked for and the computer was built from the
        disk instead (platform OPL-4964).

        It survives :meth:`refresh` and ``wait_until_built`` on this handle; a
        handle obtained any other way — ``computers.get()``, a listing — does
        not know, and reads ``False``.
        """
        return self._memory_dropped

    @property
    def memory_dropped_reason(self) -> str | None:
        """Why :attr:`memory_dropped`: ``"secrets"`` for a snapshot of a
        computer that held secrets, cloned without ``inherit_secrets``;
        ``"bindings unrecorded"`` for one taken before its bindings were
        recorded, which cannot be resumed with them; ``"capture unrecorded"``
        for one taken before the platform recorded which capture each snapshot
        is. An open set: show a word this version does not know as it is.
        ``None`` when nothing was dropped.
        """
        return self._memory_dropped_reason

    @property
    def desktop(self) -> str:
        """The display protocol this computer's desktop speaks: ``"wayland"``,
        or ``""`` for X11.

        Screenshots, input and ``exec`` behave the same either way. On Wayland
        a window id is the compositor's address rather than an X window id,
        and moving or resizing a window the compositor is tiling is refused.
        """
        value = self._data.get("desktop")
        return value if isinstance(value, str) else ""

    @property
    def running_ram_mb(self) -> int | None:
        """The memory this computer holds against the plan's running pool.

        :attr:`ram_mb` while it runs, or while a start or resume has been
        admitted and has not launched yet — so it can be non-zero BEFORE
        :attr:`status` reads ``"running"`` — and ``0`` otherwise. ``None``
        wherever the platform could not say: an unreachable host, a response
        written before the computer was read back (a create that failed to
        start, a rename, a clone), or an older host. ``None`` means unknown,
        never zero.
        """
        value = self._data.get("running_ram_mb")
        if value is None or isinstance(value, bool):
            return None
        return _num(value) if isinstance(value, (int, float)) else None

    @property
    def secret_bindings(self) -> builtins.list[SecretBinding]:
        """The secrets bound to this computer, as carried on the computer itself.

        The same rows :meth:`Computer.secrets` reads, without its ``version``:
        which secret, which revision was last delivered (until one is, the one
        recorded when it was bound), and the variable or file each lands under.
        Never a value. Empty on a computer that holds none. Raises
        :class:`~mandala_computer.MandalaError` for a row it cannot read rather
        than hand back a list that looks complete.
        """
        rows = self._data.get("secrets")
        if rows is None:
            return []
        if not isinstance(rows, builtins.list):
            raise MandalaError(f"{self.id}: secrets is not a list of bindings")
        bound = []
        for row in rows:
            if not isinstance(row, Mapping):
                raise MandalaError(f"{self.id}: a secret binding is not an object")
            bound.append(SecretBinding.from_api(row, f"computer {self.id}"))
        return bound

    @property
    def secrets_generation(self) -> int | None:
        """How many delivering starts this computer has had, or ``None``.

        Each cold start of a computer that holds secrets is one generation.
        :attr:`secrets_applied` names the generation it confirms.
        """
        value = self._data.get("secrets_generation")
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return _num(value)

    @property
    def secrets_applied(self) -> SecretsReceipt | None:
        """The receipt that the bound values reached the desktop session, or
        ``None`` before the first delivery.

        A start that was taken but whose delivery did not land has no receipt
        for its generation; :attr:`secrets_error` says why.
        """
        return SecretsReceipt.from_api(self._data.get("secrets_applied"))

    @property
    def secrets_error(self) -> str | None:
        """Why the last delivering start was stopped, or ``None``.

        One fixed sentence naming the class of failure, never a value. A start
        whose delivery fails is stopped by its host and stays stopped until it
        is started again. Cleared when the next delivering start begins, or when
        a restored memory snapshot resumes its session. That restore delivers
        nothing new, so ``None`` after one does not mean the latest values
        arrived: :attr:`secrets_applied` and :attr:`secrets_pending` say what
        the session holds.
        """
        value = self._data.get("secrets_error")
        return value if isinstance(value, str) and value else None

    @property
    def secrets_pending(self) -> bool | None:
        """Whether this computer is missing a change to its secrets that a
        restart (on macOS, a stop and a start) would deliver.

        Three answers, and the third matters:

        * ``True`` — a binding, a name or a newer value has not reached it, or
          every secret was removed and its running or saved session still holds
          the old values. Only ever true of a running or suspended computer.
        * ``False`` — nothing is pending. Also what a computer with no secrets
          bound reads, since the platform sends the field there only while it
          is true.
        * ``None`` — the platform could not check: the current values could not
          be read, or the last delivery predates its record of the names. A
          restart (on macOS, a stop and a start) makes it known. Never folded
          into ``False``. Also what a computer with bindings reads when the
          field is missing, which the platform documents it never is.

        A value replaced for a secret bound as a file reaches a running Linux
        computer live and is pending only if that did not land; one bound as a
        variable is live for new shells and every ``exec`` on images that
        support it, and waits for a restart otherwise. Nothing replaced reaches
        a running macOS computer.
        """
        said = _wire(self._data, "secrets_pending")
        if said is _Wire.TRUE:
            return True
        if said is _Wire.FALSE:
            return False
        # Absent is "not pending" only where the platform says it leaves the
        # field out: a computer with no secrets bound. Beside bindings it is
        # always sent, so its absence there is not an answer.
        if said is _Wire.ABSENT and not self._data.get("secrets"):
            return False
        return None

    @property
    def secrets_delivering(self) -> bool | None:
        """Whether values are on their way into this computer's desktop now.

        A computer comes back ``running`` a few seconds before its secrets land,
        and a command run in between sees them unset. True from a delivering
        start until the values are applied; also while a reboot inside it, or a
        replaced file, has them delivered again. :meth:`Computer.wait_for_secrets`
        waits on it.

        ``False`` on a computer that is not running and after a delivery that
        failed (:attr:`secrets_error` says why). ``None`` when not reported: a
        computer with no secrets bound, or a platform that predates the field.
        """
        value = self._data.get("secrets_delivering")
        return value if isinstance(value, bool) else None

    def _secrets_undelivered(self) -> MandalaError:
        """The error for a start that was stopped because its secrets failed."""
        return MandalaError(
            f"{self.id}'s secrets were not delivered: {self.secrets_error}. The platform "
            "stopped it; call start() to try again"
        )

    def _note_secrets(self) -> None:
        """Take what the record just read says of a delivery."""
        why, generation = self.secrets_error, self.secrets_generation
        # A record served without its host's answer leaves the whole group out,
        # so an error missing from one that names no bindings says nothing.
        told = why is not None or self._data.get("secrets") is not None
        booted = self.status == "running" or self._macos_booting()
        later = (
            generation is not None
            and self._generation_read is not None
            and generation > self._generation_read
        )
        if later or booted or (told and why is None):
            self._old_error = None
        if told or booted:
            self._error_read = why
        if generation is not None:
            self._generation_read = generation

    def _start_sent(self, resp: httpx.Response) -> None:
        """A start or restart was accepted, and its computer not read since: an
        error known by now is an earlier start's. Not so for the answer of a
        call resent under its key, which starts nothing."""
        if not _api.is_replay(resp.headers):
            self._old_error = self._error_read

    def _delivery_failure(self) -> MandalaError | None:
        """The error for a stopped computer whose last start failed on its
        secrets, unless that may be a start before the one just sent."""
        why = self.secrets_error
        if why is None or why == self._old_error or self.status != "stopped":
            return None
        if self.secrets_delivering is True or self._start_admitted():
            return None
        return self._secrets_undelivered()

    def _secrets_state(
        self, expect_secrets: bool = False, start_failed: str = ""
    ) -> str | MandalaError:
        """Where this computer's secrets are, as ``wait_for_secrets`` reads it:
        ``"delivered"``, ``"delivering"``, ``"unreported"`` (a read that left
        the bindings out when the caller knows some are bound: no answer either
        way, so it is waited past), or the error a wait should raise because no
        delivery is coming. ``start_failed`` is why a create's first start
        failed, if it did."""
        if self.secrets_delivering is True:
            return "delivering"
        if self.secrets_error:
            return self._secrets_undelivered()
        bound = self._data.get("secrets")
        # The platform leaves the whole group out on a computer that holds none
        # — and also on a record served without its host's answer. A caller
        # that knows secrets are bound reads that second case as silence.
        unreported = bound is None and expect_secrets
        if not unreported and (not isinstance(bound, builtins.list) or not bound):
            return "delivered"
        if self.is_building:
            return "unreported" if unreported else "delivering"
        if self.status != "running":
            # A deletion that stopped partway took the disk with it: nothing
            # will start this computer, so no delivery is coming.
            half = self._half_removed()
            if half is not None:
                return half
            # Both refusals come before the silence about bindings is waited
            # past: whatever is bound, a machine nobody is starting delivers
            # nothing, and a read that says so outright is an answer.
            #
            # A known failed boot first, on wait_until_running's weaker
            # evidence: the response that carries `start_error` does not report
            # the pool, so requiring an explicit zero would poll out the budget
            # and lose the one sentence that says why. Only a reservation
            # overturns it.
            if start_failed and self.status == "stopped" and not self._start_admitted():
                return MandalaError(
                    f"{self.id} is stopped after it failed to start, so its secrets were not "
                    f"delivered: {start_failed}. Call start() to try again"
                )
            # A start admitted but not yet booted reads stopped or suspended;
            # its delivery is ahead of it. Only the platform saying it has
            # admitted nothing is nothing coming: a host that did not say is
            # waited on, as every other wait here reads that silence (see
            # _nothing_admitted).
            if self._nothing_admitted():
                if self.status == "suspended":
                    return MandalaError(
                        f"{self.id} is suspended, and nothing is delivering its secrets: "
                        "start() resumes it with the values it already held. To deliver the "
                        "latest, call stop() then start(), which discards the saved session"
                    )
                return MandalaError(
                    f"{self.id} is {self.status!r}, and secrets are delivered only as it "
                    "starts: call start()"
                )
            return "unreported" if unreported else "delivering"
        if unreported:
            return "unreported"
        if self.secrets_delivering is None:
            # A platform that predates the field: the receipt names the
            # delivering start it is for, so one behind the latest is a delivery
            # still on its way.
            generation = self.secrets_generation
            receipt = self.secrets_applied
            applied = receipt.generation if receipt is not None else -1
            if generation is not None and generation > 0 and applied < generation:
                return "delivering"
        return "delivered"

    # --- browser proxy ----------------------------------------------------

    @property
    def browser_proxy(self) -> BrowserProxy | None:
        """The proxy this computer's browsers are sent through, or ``None``.

        Chromium, Chrome and Firefox, as a locked policy each reads when it
        starts. Nothing else on the computer uses it: ``exec``, a terminal and
        every other program reach the network directly.

        Raises :class:`~mandala_computer.MandalaError` for a value it cannot
        read rather than dropping it: :meth:`Computer.set_browser_proxy`
        replaces the setting whole, and this is what a caller would edit and
        send back.
        """
        return BrowserProxy.from_api(self._data.get("browser_proxy"), f"computer {self.id}")

    @property
    def disk_encrypted(self) -> bool | None:
        """Whether this computer's disk is stored on encrypted storage.

        * ``True`` — the host holding the disk has verified that everything it
          stores computer disks on is encrypted at rest.
        * ``False`` — it is not, or the host does not report it.
        * ``None`` — the platform could not ask the host (it was unreachable),
          the response was written before the computer was read back, or the
          platform predates the field. Never folded into ``False``.

        Read-only: where a computer is stored is not something you set.
        Encryption at rest protects a disk on powered-off or removed drives,
        not from the running host.
        """
        said = _wire(self._data, "disk_encrypted")
        if said is _Wire.TRUE:
            return True
        if said is _Wire.FALSE:
            return False
        return None

    @property
    def browser_proxy_pending(self) -> bool:
        """Whether this running computer's browsers are still waiting for its
        :attr:`browser_proxy` — just after a create, a start or a change — or
        its guest still holds the files of one just removed.
        :meth:`Computer.wait_for_browser_proxy` waits on it.

        ``False`` on a computer that is not running, where the setting is
        applied as it starts, and on a platform that predates the field. A
        browser already running when the setting changes applies it at its
        next start.
        """
        value = self._data.get("browser_proxy_pending")
        if value is None:
            return False
        # Strict, since a wait decides on it: a value that is not a boolean is
        # not a "no" this client can honestly read into it.
        if not isinstance(value, bool):
            raise MandalaError(f"computer {self.id}: browser_proxy_pending is not a boolean")
        return value

    # --- egress proxy -----------------------------------------------------

    @property
    def egress_proxy(self) -> EgressProxy | None:
        """The proxy ALL of this computer's outbound TCP is sent through, or ``None``.

        ``exec``, terminals, package managers and browsers alike, taken on the
        computer's host, so nothing inside the computer can opt out. It fails
        closed: when the proxy is down or refuses, the connection fails and
        nothing is sent directly. UDP to the internet and ICMP are dropped, and
        DNS lookups still go to the platform's resolver.

        Raises :class:`~mandala_computer.MandalaError` for a value it cannot
        read rather than dropping it: :meth:`Computer.set_egress_proxy`
        replaces the setting whole, and this is what a caller would edit and
        send back.
        """
        return EgressProxy.from_api(self._data.get("egress_proxy"), f"computer {self.id}")

    @property
    def egress_proxy_pending(self) -> bool:
        """Whether this running computer's :attr:`egress_proxy` names
        credentials its host does not hold yet — just after a create or a
        change, after the host restarts, or once the secret is deleted. Every
        connection the computer opens meanwhile is closed, never sent directly;
        it usually clears within seconds.

        ``False`` on a computer that is not running, and on a platform that
        predates the field.
        """
        value = self._data.get("egress_proxy_pending")
        if value is None:
            return False
        if not isinstance(value, bool):
            raise MandalaError(f"computer {self.id}: egress_proxy_pending is not a boolean")
        return value

    @property
    def egress_proxy_last_error(self) -> EgressProxyLastError | None:
        """Why this running computer's proxied connections are failing: the
        reason the last one was closed without a tunnel, when, and how many
        have failed since one last opened. Inside the computer such a
        connection reads as the destination closing it at once, so this is
        where to look.

        ``None`` while connections open, once :attr:`egress_proxy` changes or
        the computer stops, and on a platform that predates the field. It
        names only the reason: never the proxy's answer, the destination or
        anything of the credentials. Refreshed by :meth:`refresh`.
        """
        value = self._data.get("egress_proxy_last_error")
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise MandalaError(f"computer {self.id}: egress_proxy_last_error is not an object")
        return EgressProxyLastError.from_api(value)

    @property
    def host_paused(self) -> HostPaused | None:
        """Set only while this ``running`` computer is held paused by its host
        to recover disk space: why, and since when. Its :attr:`status` stays
        ``"running"``, but screenshots, input and commands stall or fail
        meanwhile. It resumes by itself once the host has space again, and
        this goes back to ``None``; nothing needs doing. Its run time is not
        counted while it is held. A stop meanwhile discards the paused
        session, and starting it again is refused with a ``503`` while the
        host is still low on disk space.

        ``None`` otherwise, and on a platform that predates the field.
        Refreshed by :meth:`refresh`.
        """
        value = self._data.get("host_paused")
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise MandalaError(f"computer {self.id}: host_paused is not an object")
        return HostPaused.from_api(value)

    @property
    def out_of_memory(self) -> OutOfMemory | None:
        """Set only on a ``stopped`` computer whose last run its host ended
        because it ran out of memory: why, and when. Its disk is intact;
        whatever was only in its memory, such as unsaved work, is lost. It can
        be started again at once, and this goes back to ``None`` when it is.
        Not every host reports this.

        ``None`` otherwise, and on a platform that predates the field.
        Refreshed by :meth:`refresh`.
        """
        value = self._data.get("out_of_memory")
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise MandalaError(f"computer {self.id}: out_of_memory is not an object")
        return OutOfMemory.from_api(value)

    def _browser_proxy_state(
        self, expect_proxy: bool = False, start_failed: str = ""
    ) -> str | MandalaError:
        """Where this computer's browser proxy is, as ``wait_for_browser_proxy``
        reads it: ``"applied"``, ``"applying"``, ``"unreported"`` (a read that
        left the setting out when the caller knows one is set: no answer either
        way, so it is waited past), or the error a wait should raise because
        nothing will apply it. ``start_failed`` is why a create's first start
        failed, if it did."""
        if self.browser_proxy_pending:
            return "applying"
        is_set = self.browser_proxy is not None
        if not is_set and not expect_proxy:
            # Nothing set and nothing pending. On a running computer that is
            # the answer — a removal that has landed reads exactly like this —
            # and a computer nobody is starting runs no browser to read
            # anything.
            #
            # A start admitted but not yet booted is the exception. The
            # platform reports a removal pending only once the machine is
            # running, so a clear sent while it was stopped leaves the old
            # policy on its disk with nothing here saying so, and a browser
            # opened at login could still read it. That start is waited
            # through, and the running read decides.
            if self.status != "running" and self._start_admitted():
                return "applying"
            return "applied"
        # From here the caller has a proxy to wait for, whether the read
        # carried it or left it out ("unreported").
        waiting = "applying" if is_set else "unreported"
        if self.build_failed:
            return MandalaError(
                f"{self.id} could not be built: {self.build_error or 'the disk copy failed'}"
            )
        # The platform never reports the setting pending on a computer that is
        # not running, so a False here means only "not running yet" until it is.
        if self.is_building:
            return waiting
        if self.status != "running":
            half = self._half_removed()
            if half is not None:
                return half
            # The refusals _secrets_state makes, for its reasons: a known failed
            # boot on the weaker evidence, and a machine the platform says
            # nobody is starting. A start admitted but not yet booted reads
            # stopped or suspended, and its proxy is ahead of it.
            if start_failed and self.status == "stopped" and not self._start_admitted():
                return MandalaError(
                    f"{self.id} is stopped after it failed to start, so its browser proxy was "
                    f"not applied: {start_failed}. Call start() to try again"
                )
            if self._nothing_admitted():
                return MandalaError(
                    f"{self.id} is {self.status!r}, and its browser proxy is applied only as it "
                    "starts: call start()"
                )
            return waiting
        return "applied" if is_set else "unreported"

    def _egress_proxy_state(
        self, expect_credentials: bool = False, start_failed: str = ""
    ) -> str | MandalaError:
        """Where this computer's egress proxy is, as ``wait_for_egress_proxy``
        reads it: ``"applied"`` (its host holds what it needs), ``"applying"``,
        or the error a wait should raise because nothing will apply it.

        Only a proxy naming ``credentials_secret_id`` is ever pending: without
        credentials the host needs nothing it does not already have.
        ``expect_credentials`` is for a caller that knows the proxy names them,
        so a read that leaves the setting out is not taken for "none". The
        platform reports it pending only on a running computer, so one that is
        not running yet is waited through, with :meth:`_browser_proxy_state`'s
        refusals for one nobody is starting.
        """
        if self.egress_proxy_pending:
            return "applying"
        proxy = self.egress_proxy
        names_credentials = expect_credentials or (
            proxy is not None and proxy.credentials_secret_id is not None
        )
        if not names_credentials or self.status == "running":
            return "applied"
        half = self._half_removed()
        if half is not None:
            return half
        if self.build_failed:
            return MandalaError(
                f"{self.id} could not be built: {self.build_error or 'the disk copy failed'}"
            )
        if self.is_building:
            return "applying"
        if start_failed and self.status == "stopped" and not self._start_admitted():
            return MandalaError(
                f"{self.id} is stopped after it failed to start, so its egress proxy's "
                f"credentials were not delivered to its host: {start_failed}. Call start() to "
                "try again"
            )
        if self._nothing_admitted():
            return MandalaError(
                f"{self.id} is {self.status!r}, and its egress proxy's credentials are delivered "
                "to its host only as it starts: call start()"
            )
        return "applying"

    @property
    def is_suspended(self) -> bool:
        """True while this computer's RAM is on disk rather than in the host.

        A suspend is a pause, not a stop: the session is written down, the host
        gets its memory back, and the next :meth:`Computer.start` resumes the
        same processes and the same open windows in about a second rather than
        booting. :attr:`suspended_at` says when it was saved.

        A computer can arrive here without anyone asking. Its host may suspend
        one nobody has used for the host's idle window — 30 minutes by default,
        set per host, and it can be off — and input, exec and file transfers
        resume it automatically.
        Screenshots deliberately do not count as use and do not resume it, so a
        loop that only polls the screen can be suspended out from under itself.
        """
        return self.status == "suspended"

    @property
    def suspended_at(self) -> str:
        """When this computer's session was saved, or ``""`` if it is not saved.

        How old the desktop behind the suspend is, which is the one part of the
        platform's suspend record that is a caller's business — the rest of it
        describes the host's QEMU rather than this machine.
        """
        suspended = self._data.get("suspended")
        if isinstance(suspended, Mapping):
            return str(suspended.get("at") or "")
        return ""

    @property
    def start_error(self) -> str:
        """Why this computer was made but would not boot, or ``""``.

        Only ever set on the response to a create that asked for a running
        machine and got as far as building one. The computer exists and
        consumes resources, which is why the platform answers with it rather than with an
        error alone; it is simply stopped, and :meth:`Computer.start` may well
        work on a second attempt.

        Cleared by :meth:`Computer.refresh`, because it describes one start
        attempt rather than the machine.

        A macOS create without secrets never sets it, even when the start was
        refused, and a Mac boot that fails after the create answered is never
        reported here: read :attr:`status`.
        """
        return str(self._data.get("start_error") or "")

    @property
    def is_building(self) -> bool:
        """True while this computer's disk is still being copied, or while a
        macOS computer is booting.

        A clone returns before its disk exists, because copying one can run for
        minutes. Until it lands there is nothing to boot, and starting,
        stopping, snapshotting or cloning it raises
        :class:`~mandala_computer.ConflictError`. Wait with
        :meth:`Computer.wait_until_built`.

        A macOS boot can take about five minutes; ``stopped`` or ``suspended``
        after it means the boot failed. Wait with
        ``wait_until_running(timeout=300)``.
        """
        return self.status == "building"

    @property
    def build_failed(self) -> bool:
        """True if this computer's disk copy never finished.

        The computer exists and is listed, and is holding whatever the copy got
        through, but it has no usable disk. Nothing will fix it on its own:
        delete it and clone again. :attr:`build_error` says what went wrong.
        """
        return self.status == "build-failed"

    @property
    def half_removed(self) -> bool:
        """True if this computer's deletion stopped partway.

        Its files were partly removed: every call that needs a disk is refused
        on it, it will never start again, and deleting it again is the only
        thing that clears it.
        """
        return self.status == HALF_REMOVED

    def _nothing_admitted(self) -> bool:
        """Whether the platform has SAID it is holding nothing for this computer.

        ``status`` cannot answer this, which is the whole of OPL-4630. It is
        read from the guest process, and a start that has been ADMITTED has no
        process yet: the memory is taken, the plan is checked, and the load is
        running. For the whole of that window ``status`` reports what the
        computer was — ``stopped`` for a cold boot, and ``suspended`` for a
        resume, whose session record is spent only on the way out of a start
        that worked.

        ``running_ram_mb`` is what the account's running pool is charged, and it
        is non-zero from admission rather than from boot. So a zero here is the
        platform saying nothing has been admitted — as against an ordinary
        ``stopped``, which says only that no process is up yet.

        Three states, not two. Absent is a host that did not say: one too old to
        report the field, one that could not be reached, or a response written
        before the computer was read back. Absence is not a zero, and reading it
        as one would refuse a wait on a sentence nobody uttered — so "cannot
        tell" waits, which costs a timeout rather than a machine.
        """
        held = self._data.get("running_ram_mb")
        return isinstance(held, (int, float)) and not isinstance(held, bool) and held == 0

    def _start_admitted(self) -> bool:
        """The other end of :meth:`_nothing_admitted`: the platform is holding
        memory for this computer, so something IS on its way up.

        Not ``not _nothing_admitted()``, and the difference is the absent case:
        a host that did not answer has neither admitted a start nor said it
        will not, so both questions answer it no.
        """
        held = self._data.get("running_ram_mb")
        return isinstance(held, (int, float)) and not isinstance(held, bool) and held > 0

    def _not_starting(self) -> MandalaError | None:
        """The states that will not become "running" without another call.

        The states :meth:`Computer.wait_until_running` documents, in one place
        so the sync and async loops cannot word them differently — and so they
        can be asked of a CACHED payload as readily as of a fresh one, which is
        what lets that wait answer an already-expired budget with something
        better than a bare timeout (OPL-4232).

        Every state here except a FAILED build is qualified by
        :meth:`_nothing_admitted`, because "will not become running without
        another call" is a claim about an admission that has not happened rather
        than about a process that is not up.

        Including ``building``, which is not the special case it looks like. A
        memory-snapshot fork reserves its RAM at the START of its disk copy and
        resumes itself at the end of it, reporting ``building`` throughout — so
        a fork mid-copy is this state with a live reservation, and telling that
        caller to call ``start()`` names a call the platform is already making
        for them. A plain clone reserves nothing and still gets the answer it
        always did.

        A failed build is one absolute: its disk copy is over and nothing will
        start it, so no reservation could change the answer. ``half-removed`` is
        the other: a deletion that stopped partway took the disk with it.

        An ordinary ``stopped`` used to be absent from this list for a
        version of that reason — the wait is FOR a computer somebody is starting
        — but absent it also spent the full budget on a computer nobody was, and
        reported "still stopped" as though it had learned something. It is here
        now, and it is the platform's word that lets it be (OPL-4629).
        """
        if self.build_failed:
            return MandalaError(
                f"{self.id} could not be built: {self.build_error or 'the disk copy failed'}"
            )
        # As absolute as a failed build: a deletion that stopped partway took the
        # disk with it, and nothing but deleting it again changes this state.
        half = self._half_removed()
        if half is not None:
            return half
        # A suspended computer will not start on its own either. Left to spin it
        # reports a machine that is one call from running as a timeout — the
        # least informative answer available about the one case the caller can
        # fix in a line.
        #
        # Unless its resume is already loading, which reads as `suspended` for
        # the whole of that load: telling that caller to call start() names a
        # call they have already made.
        if self.is_suspended and self._nothing_admitted():
            return MandalaError(
                f"{self.id} is suspended and will not start on its own: call start() to resume it"
            )
        # And a stopped one, on the same terms. Nothing is said about
        # `start_error` here: wait_until_running raises on that BEFORE its first
        # refresh, because a refresh clears it, so a handle that still carries
        # one never reaches this — see the note over that check.
        if self.status == "stopped" and self._nothing_admitted():
            return MandalaError(
                f"{self.id} is stopped and will not start on its own: call start() to start it"
            )
        if self.is_building and self._nothing_admitted():
            return MandalaError(
                f"{self.id} is still building: call wait_until_built(), then start()"
            )
        return None

    def _macos_booting(self) -> bool:
        """Whether the last read says a macOS computer is on its way up."""
        return self.os == "macos" and self.is_building

    def _macos_boot_failure(self, booting: bool) -> MandalaError | None:
        """The error for a macOS boot that ended without the computer running.

        ``booting`` is :meth:`_macos_booting` as of the caller's previous read.
        A macOS computer reports no ``running_ram_mb``, so
        :meth:`_nothing_admitted` never speaks for one; ``building`` followed by
        ``stopped`` (or ``suspended``, for a resume) is what says the boot is
        over. Another caller stopping it reads the same, so the message allows
        for both.
        """
        if not booting or self.status not in ("stopped", "suspended"):
            return None
        return MandalaError(
            f"{self.id} is {self.status}: its macOS boot failed, or it was stopped before it "
            "finished booting, and it will not start on its own: call start() to try again"
        )

    def _half_removed(self) -> MandalaError | None:
        """The error for a ``half-removed`` computer, or ``None`` for any other.

        A deletion that stopped partway took the disk with it, so nothing but
        deleting it again changes this state and no wait can outlast it.
        """
        if self.status == HALF_REMOVED:
            return MandalaError(_HALF_REMOVED_MESSAGE.format(id=self.id))
        return None

    def _guest_wait_failure(self) -> MandalaError | None:
        """A cached lifecycle state from which a guest probe cannot recover."""
        if self.build_failed:
            return MandalaError(
                f"{self.id} could not be built: {self.build_error or 'the disk copy failed'}"
            )
        half = self._half_removed()
        if half is not None:
            return half
        if self.start_error:
            return MandalaError(f"{self.id} did not start: {self.start_error}")
        # Qualified since OPL-4630: a start that has been admitted reads as
        # stopped for its whole load, and its guest WILL answer shortly. Only a
        # computer the platform says it is holding nothing for is refused.
        if self.status == "stopped" and self._nothing_admitted():
            return MandalaError(
                f"{self.id} is stopped and its guest cannot answer: call start() first"
            )
        # A suspended computer is deliberately allowed through. Exec is use,
        # and use resumes a suspended session, so the probe wakes it itself.
        return None

    @property
    def build_error(self) -> str:
        """Why the disk copy failed, or ``""`` if it did not.

        Empty is also what an older server returns, which reported that a build
        had failed without saying why.
        """
        build = self._data.get("build")
        if isinstance(build, Mapping):
            return str(build.get("failed") or "")
        return ""

    @property
    def os(self) -> str:
        """The guest operating system: ``"linux"``, ``"windows"`` or ``"macos"``.

        ``""`` where the platform did not say. An open set; compare rather
        than assume these are the only values.
        """
        return str(self._data.get("os") or "")

    @property
    def template(self) -> str:
        return str(self._data.get("template") or "")

    @property
    def cpu(self) -> int:
        return _num(self._data.get("cpu"))

    @property
    def ram_mb(self) -> int:
        return _num(self._data.get("ram_mb"))

    @property
    def disk_gb(self) -> int:
        return _num(self._data.get("disk_gb"))

    @property
    def resolution(self) -> str:
        """The screen this computer renders at, as ``"WIDTHxHEIGHTxDEPTH"``.

        This is the coordinate space every pointer method and every screenshot
        is in. Read it rather than assuming 1280x800: since resolution became a
        create-time choice, assuming makes every click land proportionally short
        on any computer that asked for something else. On a macOS computer it is
        ``"WIDTHxHEIGHT"``, and a placeholder until the computer is running.

        Falls back to the default for a server old enough not to report one,
        which is what such a server's computers actually render at.

        ``""`` on a row no host answered for — one served from the platform's
        own record, so ``unreachable``, ``deleted`` or ``lost``. The legacy
        default is a statement about what a MACHINE renders at, and there is no
        machine's answer here to be old: the platform sends the identity it has
        on record and nothing only a host would know (``status`` and this).
        Answering 1280x800x24 for one invented a desktop nobody reported, on
        exactly the rows whose documentation tells callers those fields are
        empty (/grok-review, OPL-4555).
        """
        value = self._data.get("resolution")
        if value:
            return str(value)
        # `status` is the evidence, because it is the other field the record
        # cannot fill in: a host's answer always carries one, and a row served
        # from the record never does. Reading `state` instead would be wrong the
        # other way — a `live` row from a daemon too old to report a resolution
        # has a state and still renders at the default.
        return DEFAULT_RESOLUTION if "status" in self._data else ""

    @property
    def screen(self) -> tuple[int, int]:
        """:attr:`resolution` as ``(width, height)``, for arithmetic.

        Handy for the computer-use tool definition, which wants the two numbers
        separately — ``display_width_px``/``display_height_px`` have to equal
        what screenshots actually are or the model's coordinates are wrong.

        Raises :class:`ValueError` if a server reports a malformed resolution;
        only an absent resolution on a HOST's answer means the legacy default.
        Raises for a row served from the platform's record, which has no screen
        to report — a guess there is a coordinate space for a desktop nobody
        read, and every click computed from it lands somewhere arbitrary.
        """
        resolution = self.resolution
        if not resolution:
            raise ValueError(
                f"{self.id} was served from the platform's record rather than by its "
                "host, so it reports no resolution: check unreachable/state before "
                "reading a screen off it"
            )
        parts = resolution.lower().split("x")
        try:
            if len(parts) not in (2, 3) or any(not part for part in parts):
                raise ValueError
            values = [int(part) for part in parts]
            if any(value <= 0 for value in values):
                raise ValueError
        except ValueError:
            raise ValueError(f"invalid computer resolution {resolution!r}") from None
        return values[0], values[1]

    @property
    def created_at(self) -> str:
        return str(self._data.get("created_at") or "")

    @property
    def idle_suspend_min(self) -> int | None:
        """Minutes this computer may sit untouched before its host suspends it.

        ``None`` on a computer with no override of its own, which follows its
        host's own window: 30 minutes by default, and it can be off, so such a
        computer may never be suspended. The host's number is deliberately not
        reported in its place: it is a property of the host and changes when an
        operator changes it, so answering with it would be this SDK asserting
        something about a machine it does not own. Set it with
        :meth:`Computer.set_idle_suspend`.
        """
        value = self._data.get("idle_suspend_min")
        if value is None:
            return None
        # 0 is a real setting ("never suspend"); unusable wire must not become 0.
        return _require_whole(value, "computer answered with an invalid idle_suspend_min")

    @property
    def ends_at(self) -> str | None:
        """When this computer's host will stop it (RFC 3339, UTC), or ``None``
        when it has no end time.

        Set at create (``ends_at`` / ``ends_in_hours``) or with
        :meth:`Computer.set_end_time`. It happens once: the stop is the same as
        :meth:`Computer.stop` (the disk is kept), and the end time is cleared
        afterwards.
        """
        value = self._data.get("ends_at")
        if value is None:
            return None
        if not isinstance(value, str) or not value:
            raise MandalaError("computer answered with an invalid ends_at")
        return str.__str__(value)

    @property
    def workspace_id(self) -> str:
        """The workspace this computer is in, or ``""`` when it is in none.

        An account-wide key can choose a workspace when creating a computer,
        or change it with :meth:`Computer.move_to_workspace`. A key confined
        to a workspace creates in that workspace.
        """
        return str(self._data.get("workspace_id") or "")

    @property
    def snapshot_schedule(self) -> Mapping[str, Any] | None:
        """This computer's automatic snapshot window, if it has one.

        The computer record's own field, ``None`` when the computer has no
        schedule — carried on the computer itself, so a caller that already
        holds one does not spend a second metered call to find out whether it
        snapshots itself. :meth:`Computer.refresh`,
        :meth:`Computer.set_schedule` and :meth:`Computer.clear_schedule`
        update it; :meth:`Computer.schedule` does not, since it answers a
        computer with no schedule as a disabled 00:00 UTC window.
        """
        value = self._data.get("snapshot_schedule")
        if not isinstance(value, Mapping) or not value:
            return None
        return dict(value)

    @property
    def state(self) -> str:
        """Whether this computer exists, as the platform's own record has it.

        A different question from :attr:`status`, which is what its HOST says it
        is doing. One of:

        * ``"live"`` — a host lists it.
        * ``"unreachable"`` — no host answered for it. Per-request rather than a
          property of the machine: it says THIS listing could not reach the host,
          and the computer is most likely fine and has had nothing done to it.
        * ``"deleting"`` — a delete was sent and has not been answered.
        * ``"deleted"`` — a delete that was answered. Terminal.
        * ``"lost"`` — an operator wrote off the host while this computer was
          unreachable. Terminal.

        ``""`` on a single computer — a fetch, a create, a
        :meth:`Computer.refresh` — and that is the platform's answer rather than
        an omission: those are served by the machine's own host, so a response at
        all means live. This is a listing row's field. It is also ``""`` from a
        server that predates the record (platform OPL-4554).

        The two terminal states are only ever listed when asked for by name —
        see ``state`` on :meth:`Computers.list`.
        """
        # A real string or nothing. Stricter than the fields either side of it
        # because this one DECIDES something: `unreachable` reads it to tell a
        # placeholder from a row the record has finished with, so a number or a
        # `None` off a malformed wire must fall through to the older test rather
        # than coerce into a state nobody named.
        value = self._data.get("state")
        return value.strip() if isinstance(value, str) else ""

    @property
    def deleted_at(self) -> str:
        """When the delete of this computer was answered, or ``""``.

        Set once :attr:`state` has been ``"deleted"``, and only ever seen on a
        row from ``Computers.list(state="deleted")``.
        """
        return str(self._data.get("deleted_at") or "")

    @property
    def lost_at(self) -> str:
        """When this computer was written off with its host, or ``""``.

        Set once :attr:`state` has been ``"lost"``, and only ever seen on a row
        from ``Computers.list(state="lost")``. A write-off is an operator's
        judgement that a silent host is not coming back; it is not a delete, and
        nothing was necessarily destroyed on the caller's behalf.
        """
        return str(self._data.get("lost_at") or "")

    @property
    def unreachable(self) -> bool:
        """True when the host holding this computer did not answer THIS request.

        Not "served from the record", which a ``deleted`` or ``lost`` row also
        is and neither of those is this: it is the narrower claim that a
        computer which should have been listed by a host was not, so what came
        back is what the platform has on record. That is the computer's
        identity — :attr:`name`, :attr:`os`, :attr:`template`, its size,
        :attr:`workspace_id`, :attr:`created_at`, :attr:`state` — and nothing
        only its host knows, so :attr:`status` and :attr:`resolution` read
        ``""`` rather than anything true. Check this before believing either of
        those.

        Says nothing about the computer's health. The machine is most likely
        running exactly as it was; it is the host's answer that went missing,
        for as long as this one request took.

        Only ever seen in a listing taken with ``allow_partial=True``, and that
        holds even for ``list(state="unreachable", allow_partial=True)``, which
        asks for nothing else: the platform marks any listing containing one of
        these rows short, and the programmatic surface fails closed on that mark
        whatever was asked for. So the flag is not about the rows you wanted —
        it is the acknowledgement that a host went quiet, and asking only for
        the casualties does not make the outage not have happened.
        """
        # Row shape decides an unreadable flag, the same way it does for a
        # snapshot stub (adversarial review, OPL-3835). A stub has an id and this
        # and nothing else, so an empty `status` is what tells them apart: on a
        # FULL payload an unreadable flag must not make a healthy computer report
        # itself a placeholder and have callers stop believing valid data, and on
        # a sparse one it must not report a reachable computer we never heard
        # from.
        said = _wire(self._data, "unreachable")
        if said in (_Wire.TRUE, _Wire.FALSE):
            return said is _Wire.TRUE
        # `state` outranks the shape test, and has to (OPL-4555). A `deleted` or
        # `lost` row is served from the record with no `status` and NO
        # `unreachable` key — the platform omits the flag on a row it has
        # finished with — so the shape test alone reported every terminal row as
        # a placeholder whose identity should not be believed, which is the
        # opposite of true: the record is the only thing that ever knew those
        # rows, and what it says about them is all there is. A row is a
        # placeholder because it says `unreachable`, not because it is short.
        state = self.state
        if state:
            return state == "unreachable"
        # No state at all: a server predating the record, where the shape is
        # still the only evidence. Key PRESENCE, not truthiness — a full payload
        # carrying `"status": null` made every healthy computer report itself a
        # placeholder, and callers told to check this before believing anything
        # else here then stopped believing valid data (adversarial review).
        return "status" not in self._data

    @property
    def vnc(self) -> VncConnect | None:
        """Credentials and URLs for this computer's live desktop, or ``None``.

        What makes it possible to show somebody their own screen — in your page,
        not the platform's dashboard — without a second call. See
        :class:`~mandala_computer.VncConnect` for why there are two credentials.

        ``None`` on a computer that came from :meth:`Computers.list`, and that is
        the platform's decision rather than an omission: a desktop credential in
        every list response is a credential in every log line that ever captured
        one, whereas a caller holding a single machine is the caller about to
        connect to it. Every fresh response that *is* one computer — a create, a
        clone, a :meth:`Computer.refresh`, a rename — carries it, so
        ``c.refresh().vnc`` is how a listed computer gets one.

        Not a REPLAYED one. A create, clone or rename sent again under an
        ``idempotency_key`` the platform has already answered comes back as the
        stored answer (``Idempotent-Replayed: true``), and the platform strips
        the desktop credentials out of what it stores — so that handle's
        ``vnc`` is ``None`` too, and ``c.refresh()`` fetches it.
        :meth:`Computers.launch` is unaffected: its waits refresh the handle.

        Also ``None`` when the platform could not reach the host holding this
        computer, since a URL built over a missing credential answers 401 forever
        rather than failing where it was built.

        A viewer-role key gets the watch-only half only: ``view_url``,
        ``view_token`` and ``embed_url`` are set, ``token``, ``url``,
        ``terminal_url`` and ``events_url`` are empty, and ``clipboard`` is
        ``False``.
        """
        return VncConnect.from_api(self._data.get("vnc"))

    @property
    def raw(self) -> Mapping[str, Any]:
        """The API response verbatim, including any fields this SDK predates."""
        return dict(self._data)

    @staticmethod
    def _move_anchor(move: Move | None) -> str | None:
        """The ``started_at`` a move wait matches rows against, or ``None``.

        Checked before anything is sent, because a bad anchor is the caller's
        mistake (or, for a :class:`~mandala_computer.Move` with no start, the
        platform's) and no request can repair it. An empty ``started_at`` is
        refused rather than matched: it would match only a row whose start the
        platform never sent, and is no way to tell this move from a newer one.
        """
        if move is None:
            return None
        if not isinstance(move, Move):
            raise TypeError(
                "move must be the Move that relocate() returned, got "
                f"{type(move).__name__}; timeout and poll are its own arguments"
            )
        if not move.started_at:
            raise MandalaError(
                f"this Move of {move.computer_id or 'a computer'} has no started_at to wait "
                "from, which is what wait_for_move matches the listing on"
            )
        return move.started_at

    def _my_move(self, listing: Mapping[str, Any], anchor: str | None = None) -> Move | None:
        """This computer's move out of the account's listing, if it has one.

        On ``ComputerFields`` because both halves need exactly this and the only
        thing that differs between them is how the listing was fetched. The
        filter is the point: ``GET /moves`` is account-wide, one move runs at a
        time, and a FINISHED row for another computer stays for a day — so "the
        first row" is the wrong answer often enough to matter.

        ONE ROW PER COMPUTER, at most. The platform keys its moves table by
        computer id and writes a move with ``INSERT OR REPLACE``, so a second
        move of this computer does not sit beside the first: it REPLACES the
        first's row. That is what ``anchor`` is for. With it — the
        ``started_at`` of the move :meth:`Computer.relocate` returned — the
        answer is the row that carries exactly that string, and a row of this
        computer's carrying any other raises
        :class:`~mandala_computer.MandalaError`: another move took the computer
        over, and the outcome of the one being waited on is no longer recorded
        anywhere. Reading the replacement's ``state`` as this move's is the
        misread the anchor exists to prevent; ``moved`` in particular reads as
        "the move landed and the resize did not".

        Without an anchor the answer is whatever row this computer has. The
        selection below still prefers a live row, then the latest
        ``started_at`` (read off the rows rather than off their order, ties to
        position, which is the platform's newest-first), so a listing that ever
        did carry two rows for one computer would not hand back a stale one —
        but on this platform it never does, and the row it does return may
        belong to a LATER move of this computer than the one the caller started.
        """
        mine = [
            Move.from_api(row) for row in move_rows(listing) if row.get("computer_id") == self.id
        ]
        if not mine:
            return None
        if anchor is not None:
            match = next((m for m in mine if m.started_at == anchor), None)
            if match is not None:
                return match
            other = ", ".join(m.started_at or "(none)" for m in mine)
            raise MandalaError(
                f"{self.id}'s move started at {anchor}, but the row for it on GET /moves now "
                f"starts at {other}: a newer move replaced it, and this move's outcome is no "
                "longer recorded. Read the move that replaced it with moves.list."
            )
        newest = max(range(len(mine)), key=lambda i: (_started_key(mine[i].started_at), -i))
        return next((m for m in mine if m.live), mine[newest])

    def _captured(
        self, rows: Sequence[Mapping[str, Any]], snapshot_id: str, *, complete: bool = True
    ) -> Snapshot | None:
        """The capture's row out of a snapshot listing, once it is a snapshot.

        ``None`` while it reads ``capturing`` or is an unreachable placeholder,
        the row itself once it is informative and no longer capturing,
        and a :class:`~mandala_computer.MandalaError` if it is not there at
        all — the three outcomes a poll on a capture has. On ``ComputerFields``
        for the reason :meth:`_my_move` is: both halves need exactly this and
        only the fetch differs.

        MATCHED ON THE ID, never on "the newest snapshot of this computer". The
        202 hands over the id the snapshot will keep, so there is something
        exact to match — and the guess it replaces is wrong precisely where it
        matters, since a scheduled capture landing during a long manual one puts
        a stranger at the front of the listing (platform OPL-4562).

        Not filtered to this computer first. The id is unique across the
        account, so the filter could only ever remove the row that was asked
        for — and a partial listing carries stubs with no ``computer_id`` at
        all, which is exactly the shape that would then read as a failed
        capture.
        """
        for row in rows:
            if row.get("id") != snapshot_id:
                continue
            if is_unreachable_stub(row):
                return None
            snap = Snapshot.from_api(row)
            return None if snap.state == CAPTURING else snap
        # ABSENT means failed, and it is the only thing absent can mean in a
        # WHOLE listing: the row is registered before the copy starts, so there
        # is no window where a running capture is unlisted.
        #
        # `complete` is what makes that reading safe, and asking without
        # `allow_partial` is only half of it. That buys the 503 the public API
        # answers a short listing with — a promise one deployment makes — while
        # the transport reads `X-GC-Incomplete` off any 200 it is handed and the
        # platform's own rule is that a reader tests for the header's presence.
        # A capture reported as FAILED off a listing nobody could complete is a
        # caller told to start again while the first capture is still running
        # (Codex adversarial review, OPL-4576; the same defect the deletion wait
        # was found to have, in the code it was modelled on).
        if not complete:
            return None
        raise MandalaError(capture_failed(self.id, snapshot_id))

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.id} {self.name!r} {self.status}>"


class Computer(ComputerFields):
    """A cloud desktop.

    Obtain one from :class:`mandala_computer.Client` — ``client.computers.create()``,
    ``.get()``, or ``.list()`` — rather than constructing it directly.
    """

    def __init__(self, transport: Transport, data: Mapping[str, Any]) -> None:
        self._t = transport
        self._data = dict(data)
        self._note_clone_answer(data)
        self._note_secrets()
        self._operation_id = operation_id_of(data)
        #: Whether this client's API key expires, once ``GET whoami`` has said.
        self._key_expiry: bool | None = None

    # --- lifecycle ------------------------------------------------------

    def refresh(self) -> Computer:
        """Re-read this computer's state from the API.

        Also how a computer from :meth:`Computers.list` acquires a :attr:`vnc`
        connect surface, which the list deliberately omits.
        """
        return self._refresh()

    def _refresh(self, *, timeout_cap: float | None = None) -> Computer:
        """Refresh with an optional cap used by deadline-bound wait helpers."""
        # Guarded: assigned unchecked, an answer with no id would blank this
        # handle, and its next call would fail on the empty id instead of here.
        path = _api.computer(self.id)
        self._data = _api.computer_record(
            self._t.json_object("GET", path, timeout_cap=timeout_cap), "GET", path
        )
        self._bindings_read = self._bindings_read or bool(self._data.get("secrets"))
        self._note_secrets()
        return self

    def _refresh_after(self, action: str) -> Computer:
        """The read that follows a lifecycle call the platform has already accepted.

        A failure here is not the action's. Raised as is, a dropped connection
        on this GET would read as a :class:`~mandala_computer.ConnectionError`
        worth sending again, and resending a restart resets the computer twice.
        So it becomes a plain :class:`~mandala_computer.MandalaError` saying the
        action succeeded, with the read's own error as its cause.
        """
        try:
            return self.refresh()
        except MandalaError as cause:
            raise MandalaError(
                f"{action} succeeded, but refreshing {self.id} failed; this handle "
                "still has its previous state. Do not send the action again because "
                f"of this refresh failure: {cause}"
            ) from cause

    def _patch(self, action: str, body: Mapping[str, Any], idempotency_key: str | None) -> Computer:
        """One ``PATCH`` of this computer, and the handle brought up to date by it.

        :attr:`operation_id` is replaced by what the PATCH answer carried on
        every call, so one that starts no operation — a rename, an idle window,
        a proxy — leaves ``None`` rather than an earlier call's id that
        ``operations.wait`` would then wait on. An answer that names the
        computer is used as it is; one that does not (an acknowledgement such
        as ``{"ok": true}``) is followed by a read, as the lifecycle calls are,
        rather than leaving this handle holding a record with no id.
        """
        sent = _api.idempotency_headers(idempotency_key)
        start = _api.exchange_start()
        answer, headers = self._t.json_object_with_headers(
            "PATCH", _api.computer(self.id), json=body, headers=sent
        )
        self._patch_exchange = _api.exchange_end(start, headers)
        data = _api.computer_payload(answer)
        self._operation_id = operation_id_of(data)
        if _api.names_a_computer(data):
            self._data = data
            self._note_secrets()
            return self
        return self._refresh_after(action)

    def start(self, *, resume_only: bool = False, idempotency_key: str | None = None) -> Computer:
        """Start this computer, or resume it if its session was suspended.

        A suspended computer does not boot: its saved RAM is read back and the
        same processes and windows come up roughly a second later. An ordinary
        stopped computer boots as usual.

        With ``resume_only=True``, resume only if a saved session still exists.
        A stopped computer without one stays stopped even when the request
        succeeds. This method refreshes and returns the computer; inspect its
        state rather than treating success as proof that it is running.
        Do not chain a wait after a stopped no-op: ``wait_until_running()``
        can time out, and ``wait_for_guest()`` rejects the stopped state. Call
        ordinary ``start()`` first if you intend to boot it.

        Requires a platform version that supports ``resume_only``. Older
        servers may ignore the parameter and cold-boot a stopped computer.

        On a macOS computer this returns once the boot has started, not
        finished: follow with ``wait_until_running()``. ``resume_only=True`` on
        a suspended macOS computer is the exception: it answers only once the
        computer is running, which can take up to about four minutes, and raises
        :class:`~mandala_computer.ConflictError` if it does not come up. This
        call uses the client's own request timeout (60 seconds by default), so
        give the client a longer one, such as ``timeout=300``, for it. After a
        :class:`~mandala_computer.RequestTimeoutError` the resume may still be
        going on: read the computer before sending another start.
        """
        resp = self._t.request(
            "POST",
            _api.computer_action(self.id, "start"),
            params=_api.start_params(resume_only),
            headers=_api.idempotency_headers(idempotency_key),
        )
        self._start_sent(resp)
        self._operation_id = answered_operation_id(resp)
        return self._refresh_after("start")

    def stop(self, *, force: bool = False, idempotency_key: str | None = None) -> Computer:
        """Stop this computer, discarding a suspended session if it has one.

        Use :meth:`suspend` to keep it.

        The guest is asked to shut down and given time to do it. ``force=True``
        skips the asking and pulls the power — what to reach for when a guest
        will not come down on its own, at the cost of whatever it had not
        written to disk.
        This call widens finite read/write timeouts to at least 95 seconds.
        Larger or disabled timeouts remain unchanged; connect/pool limits do not change.
        """
        resp = self._t.request(
            "POST",
            _api.computer_action(self.id, "stop"),
            timeout=STOP_TIMEOUT,
            params=_api.stop_params(force),
            headers=_api.idempotency_headers(idempotency_key),
        )
        self._operation_id = answered_operation_id(resp)
        return self._refresh_after("stop")

    def suspend(self, *, idempotency_key: str | None = None) -> Computer:
        """Write this computer's RAM to disk and give the host its memory back.

        A pause rather than a stop: :meth:`start` afterwards resumes the same
        session — same processes, same open windows — in about a second instead
        of booting. :meth:`stop` discards it and leaves an ordinary stopped
        computer.

        The computer must be running; a stopped one is refused with
        :class:`~mandala_computer.ConflictError` and ``reason``
        ``unavailable``.

        NOT EVERY :class:`~mandala_computer.ConflictError` HERE CLEARS ON ITS
        OWN. Only ``reason`` ``contention`` does — a capture or a clone reading
        the disk, a migration in flight, somebody driving the guest at that
        moment, or secrets still on their way to it. ``unsupported`` does not:
        a session its secrets were never delivered to needs a :meth:`stop` and
        a :meth:`start` (or, when its host cannot read its process, a repair by
        support). A 409 with no ``reason`` is unclassified — for a computer
        holding secrets, its guest did not say whether they reached this boot
        — and waiting does not clear it either.

        A macOS computer with any secret bound cannot be suspended at all: it
        is refused with ``code`` ``secrets_bound`` and ``reason``
        ``unsupported``, nothing is paused or saved, and a stop and a start
        does not change that while a secret is bound. :meth:`stop` it instead,
        which ends its session, or remove every binding (``set_secrets([])``)
        and then :meth:`stop` and :meth:`start` it: one whose binding was
        removed or renamed while it ran is refused the same way until it boots
        again.

        A :class:`~mandala_computer.UnavailableError` (503) can be the host
        lacking the disk space to save this computer's memory while keeping its
        own reserve free. On a macOS computer the same shortage is an
        :class:`~mandala_computer.APIError` with status 507 and ``code``
        ``insufficient_storage``: nothing was paused or saved and the computer
        is still running. Try again later under a NEW idempotency key (the same
        one answers 409 ``idempotency_outcome_unknown``), or stop it. A macOS
        computer can also answer 503 with ``code`` ``suspend_failed``; when
        :func:`~mandala_computer.suspend_not_started` is true for it, nothing
        was paused or saved, and it too needs a new key.

        :func:`~mandala_computer.suspend_not_started` says whether a refusal
        (400, 409, 503 or 507) came before this call paused or saved anything:
        then suspend again later, under the same key except after a macOS 507
        ``insufficient_storage`` or 503 ``suspend_failed``, which need a new
        one. It says nothing about the computer's current state (one that was
        already suspended still holds its saved session). Whatever it says,
        :meth:`refresh` before :meth:`stop`, :meth:`restart` or any other
        destructive lifecycle action, because :meth:`stop` discards a saved
        session.

        This call answers once the memory is on disk: usually seconds, but
        minutes for a computer with a lot of memory, a busy disk or a macOS
        computer. It widens finite read/write timeouts to at least 1880 seconds.
        Larger or disabled timeouts remain unchanged; connect/pool limits do not
        change. Giving up on the call does not cancel the suspend: after a
        :class:`~mandala_computer.RequestTimeoutError` or another lost answer it
        may still be saving or may have finished, so :meth:`refresh` before
        :meth:`stop` or :meth:`restart`.
        """
        resp = self._t.request(
            "POST",
            _api.computer_action(self.id, "suspend"),
            timeout=SUSPEND_TIMEOUT,
            headers=_api.idempotency_headers(idempotency_key),
        )
        self._operation_id = answered_operation_id(resp)
        return self._refresh_after("suspend")

    def restart(self, *, idempotency_key: str | None = None) -> Computer:
        """Reset this computer.

        On a macOS computer this returns once the boot has started, not
        finished: follow with ``wait_until_running(timeout=300)``.

        Raises :class:`~mandala_computer.ConflictError` while a suspended session is
        saved, since a restart would have to guess whether you meant to resume
        that session or throw it away. Start it or stop it first.

        Desktop credentials do not survive this — see :attr:`vnc`.

        A macOS computer with secrets bound refuses this with a
        :class:`~mandala_computer.ConflictError`, ``reason`` ``unsupported``:
        stop it and start it instead.

        A Linux computer with secrets bound has them delivered again as it comes
        back, and reads ``running`` a few seconds before they land: a command
        run in between sees them unset. :meth:`wait_for_secrets` after this
        waits for them on a platform that reports that redelivery, as
        :attr:`secrets_delivering` true until they are applied. On one that does
        not, ``secrets_delivering`` may read false before they land, and the
        wait returns as soon as it does. On a platform that predates the field
        it is ``None``, and the wait instead compares the receipt's generation
        (:attr:`secrets_applied`) with :attr:`secrets_generation`, returning
        once the receipt has caught up. Either way the wait can return before
        the values land, so a command that must not run without its secrets
        checks for them itself.
        """
        resp = self._t.request(
            "POST",
            _api.computer_action(self.id, "restart"),
            headers=_api.idempotency_headers(idempotency_key),
        )
        self._start_sent(resp)
        self._operation_id = answered_operation_id(resp)
        return self._refresh_after("restart")

    def clone(self, name: str | None = None, *, idempotency_key: str | None = None) -> Computer:
        """Copy this computer into a new one. The source must be stopped or
        suspended; a running one raises :class:`~mandala_computer.ConflictError`.
        A macOS computer must be stopped with no saved session: a suspended one
        raises it too, with ``code`` ``suspended`` and ``reason``
        ``unsupported``. Stop it, which discards the session, or resume it and
        then stop it.

        Returns as soon as the new computer exists, which is before its disk
        does: copying a disk runs for minutes, so the clone comes back
        ``"building"`` and fills in behind you. Follow with
        :meth:`wait_until_built` before starting it.

        The copy keeps the source's size, ends its build stopped, and has no
        secrets bound. It does not take the source's other settings either: the
        idle-suspend override (a never-suspend ``0`` included), the snapshot
        schedule, the end time, the browser proxy and the egress proxy are all
        unset on it. Set the ones you need again on the copy, with
        :meth:`set_idle_suspend`, :meth:`set_schedule`, :meth:`set_end_time`,
        :meth:`set_browser_proxy` and :meth:`set_egress_proxy`. Until you set a
        schedule, no automatic snapshots are taken of it (a macOS computer
        cannot have one: use :meth:`snapshot`).
        """
        path = _api.computer_action(self.id, "clone")
        key = _api.idempotency_headers(idempotency_key)[_api.IDEMPOTENCY_KEY_HEADER]
        data = self._t.json_object(
            "POST",
            path,
            json=_api.name_body(name),
            headers={_api.IDEMPOTENCY_KEY_HEADER: key},
        )
        made = _api.replayed_computer_id(data, "POST", path, key)
        if made is not None:
            try:
                read = self._t.json_object("GET", _api.computer(made))
                return Computer(self._t, _api.computer_record(read, "GET", _api.computer(made)))
            except MandalaError as err:
                _api.replay_read_failed(err, key, made, data)
                raise
        return Computer(self._t, _api.computer_record(data, "POST", path))

    def rename(self, name: str, *, idempotency_key: str | None = None) -> Computer:
        """Give this computer a new name, and return it renamed.

        The name is a label. Nothing is derived from it — the id is what
        identifies a computer everywhere — so this moves no bytes and breaks no
        reference anything else is holding. Names need not be unique.

        The server trims surrounding whitespace and control characters and caps
        the result at 64 characters, so :attr:`name` afterwards may not be
        exactly what was passed in. Read it back rather than assuming.

        Snapshots already taken keep the name they were captured under. While
        this computer exists they are listed under its current name; once it is
        deleted they fall back to what it was called at the time, which is then
        all that is left of it.

        Refused on a macOS computer with a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``"unsupported_on_macos"``. That never clears, so do not retry it.
        Choose a macOS computer's name when you create it.
        """
        return self._patch("rename", _api.rename_body(name), idempotency_key)

    def move_to_workspace(self, workspace_id: str | None) -> Computer:
        """Move this computer to a workspace, or explicitly unassign it with ``None``.

        Requires a member or owner's account-wide credential. The platform
        refuses workspace-confined credentials, including a move to the same
        workspace. The destination must belong to this account.

        The computer must be stopped, with no saved session, snapshots, secret
        bindings or proxy credentials. This method performs no cleanup: resolve
        any refusal explicitly before trying again. An uncertain outcome should
        be checked with :meth:`refresh` before another move is attempted.

        Returns this same handle, updated only after a valid completed result.
        """
        body = _api.workspace_move_body(workspace_id)
        computer_id = self.id
        response = self._t.request("PUT", _api.computer_action(computer_id, "workspace"), json=body)
        data = _api.workspace_move_record(response, computer_id, body["workspace_id"])
        self._data = data
        self._note_secrets()
        self._operation_id = None
        return self

    def resize(
        self,
        *,
        cpu: int | None = None,
        ram_mb: int | None = None,
        disk_gb: int | None = None,
        idempotency_key: str | None = None,
    ) -> Computer:
        """Give this computer a new shape, and return it resized.

        The computer must not be running. A running one raises
        :class:`~mandala_computer.ConflictError` with ``reason`` ``"running"``:
        stop it and call again, because waiting or starting does not clear it.
        A SUSPENDED computer counts as stopped, so the resize is accepted, and
        its saved session cannot survive it: the open desktop and memory are
        discarded and the next start is a cold boot. Resume it and finish what
        is open first, or accept the loss deliberately. A memory snapshot taken
        before a resize cannot be restored afterwards either. Disks grow only.

        Its own method rather than keywords on :meth:`rename`, because the
        platform refuses a resize in combination with a rename or an idle window
        and is right to: those two do not need the computer stopped and this
        does, so one request could not honour both without applying half of it.

        Sizing is capped by the account's plan; exceeding a cap raises
        :class:`~mandala_computer.PlanLimitError` naming the limit. The screen is
        not part of this — see :attr:`resolution`, which is fixed at create.

        Refused on a macOS computer with a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``"unsupported_on_macos"``. That never clears, so do not retry it.
        Choose a macOS computer's CPU and memory when you create it; its disk
        is always its template's size.
        """
        return self._patch(
            "resize", _api.resize_body(cpu=cpu, ram_mb=ram_mb, disk_gb=disk_gb), idempotency_key
        )

    def relocate(
        self,
        *,
        ram_mb: int,
        cpu: int | None = None,
        disk_gb: int | None = None,
        idempotency_key: str | None = None,
    ) -> Move:
        """Move this computer to another host in its region, so a resize its
        current host cannot run becomes possible.

        THE SECOND HALF OF A REFUSED RESIZE, and only ever that. :meth:`resize`
        raises :class:`~mandala_computer.MoveRequiredError` when the size asked
        for is more RAM than the host this computer is on can run;
        ``move_possible`` on that exception says whether anywhere in the region
        can run it, and this is how you agree to go there. Calling it without
        having been refused first is an operation nobody needed: a size that fits
        where the computer already is is answered with a
        :class:`~mandala_computer.ConflictError` rather than a pointless
        multi-gigabyte copy.

        A separate method rather than a keyword on :meth:`resize`, and the
        platform draws the same line: this copies the computer's disk to
        different hardware, and a resize that relocated a machine without being
        asked is exactly what neither side will do.

        THE COMPUTER MUST BE STOPPED. Suspended is not stopped here, unlike a
        resize — a saved desktop only loads on the host that wrote it, so it
        cannot travel. Resume and stop it, or discard the session, first. Leave
        it stopped until the move ends: if it is started before the disk copy
        begins, the move ends ``failed`` with nothing moved. Stop it and call
        ``relocate()`` again.

        ANSWERS BEFORE IT FINISHES. The returned :class:`~mandala_computer.Move`
        is the operation as it stood the moment it was accepted, with ``live``
        True and the disk copy running behind it; :meth:`wait_for_move` is the
        other half, and takes it as ``move``. One move runs per account at a
        time.

        Everything is decided again at the moment this runs — the plan, the state
        of the computer, and which host it goes to — so it can still refuse even
        though the resize offered it.

        Not called ``move``, which on this class is the mouse pointer and has
        been since before there was anything else to move. The platform calls the
        operation a move and the record it returns is a
        :class:`~mandala_computer.Move`; the verb here is ``relocate`` because a
        ``move(x, y)`` that sometimes migrated a virtual machine between hosts
        would be the worst overload in this file. The TypeScript SDK made the
        same choice for the same reason.
        """
        return Move.from_api(
            self._t.json_object(
                "POST",
                _api.computer_action(self.id, "move"),
                json=_api.move_body(ram_mb=ram_mb, cpu=cpu, disk_gb=disk_gb),
                headers=_api.idempotency_headers(idempotency_key),
            )
        )

    def wait_for_move(
        self, timeout: float = 900.0, poll: float = 3.0, *, move: Move | None = None
    ) -> Move:
        """Block until this computer's move stops running, and answer what happened.

        Pass the :class:`~mandala_computer.Move` :meth:`relocate` returned as
        ``move``, so the wait follows THAT move::

            started = c.relocate(ram_mb=32768)
            outcome = c.wait_for_move(move=started)

        The platform keeps one move row per computer and a later move of the
        same computer REPLACES it, so once a move has finished, another caller
        can start a second one and the listing then describes the second. With
        ``move`` the wait matches only the row whose ``started_at`` equals the
        move's, and raises :class:`~mandala_computer.MandalaError` at once if
        this computer's row now carries a different one: the outcome of the move
        being waited on is no longer recorded, and that does not un-happen.
        Without ``move`` it answers whatever this computer's row says, which may
        be a later move's outcome. A ``move`` with no ``started_at`` raises
        :class:`~mandala_computer.MandalaError` before any request; anything
        other than a ``Move`` raises :class:`TypeError`.

        Polls the account's moves and picks out this computer's. It does NOT
        raise for a move that ended badly, and that is the decision worth
        knowing: the three failures are three different situations with three
        different remedies — see :attr:`~mandala_computer.Move.state` — and
        collapsing them into one exception is exactly how ``moved``, where the
        computer HAS changed hardware, gets read as "nothing happened". Read
        ``state``.

        Raises :class:`~mandala_computer.TimeoutError` if the move is still going
        when ``timeout`` runs out. The move is not stopped by that; only the
        waiting is, and there is no calling back a disk crossing between two
        hosts in any case.

        Raises :class:`~mandala_computer.MandalaError` if the move stops being
        listed, which happens when the computer is deleted — the platform reaps
        the row along with it.

        The default timeout is generous because the work is: a small overlay
        crosses in seconds and a full Windows disk takes minutes, plus minutes
        more when the target has to be sent the image this computer was built
        from first.
        """
        # Before the deadline is set: no request can repair a bad anchor, so
        # none is sent.
        anchor = self._move_anchor(move)
        check_wait_args(timeout, poll)
        deadline = time.monotonic() + timeout
        last: Move | None = None
        while True:
            # Capped to what is left, like every other wait that reads the
            # control plane. This was the one that never got it: the poll went
            # out with the client's own timeout — sixty seconds by default, and
            # NOTHING at all on a caller-supplied client built with
            # `timeout=None` — so `wait_for_move(timeout=5)` sat in a single GET
            # far past the deadline it documents, and against a client with no
            # ceiling the `TimeoutError` it promises never arrived
            # (adversarial review, OPL-4232). `Builds.wait` and `_events_url`
            # both carry the same cap for the same reason.
            #
            # The deadline is consulted BEFORE the poll, which is `Builds.wait`'s
            # shape too: an already-spent budget has no request worth making, and
            # sending one anyway would starve it to the 1ms floor `_cap_budget`
            # imposes and then report the timeout as a failed poll.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"{self.id} was still moving after {timeout:g}s "
                    f"(state {last.state if last else 'unknown'}; the move has not "
                    "stopped, only this wait has)"
                )
            try:
                listed = self._t.json_object("GET", _api.MOVES, timeout_cap=remaining)
            except MandalaError as err:
                # The poll reads the control plane's own table, and one edge
                # blip mid-move used to end the wait and report a move that was
                # still running as one that could not be watched (OPL-3724).
                time.sleep(_ride_out(err, deadline, poll))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"{self.id} was still moving after {timeout:g}s "
                        f"(state {last.state if last else 'unknown'}; the move has not "
                        "stopped, only this wait has)"
                    ) from err
                continue
            mine = self._my_move(listed, anchor)
            if mine is None:
                raise MandalaError(
                    f"{self.id} has no move any more; the platform reaps one "
                    "when its computer is deleted"
                )
            last = mine
            if not mine.live:
                return mine
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"{self.id} was still moving after {timeout:g}s (state {last.state}; "
                    "the move has not stopped, only this wait has)"
                )
            time.sleep(min(poll, remaining))

    def set_idle_suspend(
        self, minutes: int | None, *, idempotency_key: str | None = None
    ) -> Computer:
        """Set how long this computer may go untouched before it is suspended.

        ``None`` clears the override and returns it to its host's own sweep. See
        :attr:`idle_suspend_min` for why that is not the same as reading a
        number back. The most a host accepts is 10080 (a week); more is a 400
        from the host. A negative number raises :class:`ValueError` before
        anything is sent.

        ``0`` means never: no idle suspend, and no eviction under memory
        pressure either. It is capped per plan — Studio 1, Swarm 4, none on any
        other plan
        computers pinned this way at once — and pinning one past the cap raises
        :class:`~mandala_computer.PlanLimitError`. Choose a timeout on another
        computer, or change the plan, to pin this one.

        A suspend is a pause, not a stop — :meth:`start` resumes the same
        session in about a second — and input, exec and file transfers resume it
        automatically. Screenshots deliberately do not, so a loop that only
        polls the screen is the one thing this setting can surprise.

        Refused on a macOS computer with a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``"unsupported_on_macos"``. That never clears, so do not retry it.
        """
        return self._patch("set_idle_suspend", _api.idle_suspend_body(minutes), idempotency_key)

    def set_end_time(
        self,
        ends_at: datetime | str | None = None,
        *,
        ends_in_hours: float | None = None,
        idempotency_key: str | None = None,
    ) -> Computer:
        """Give this computer an end time, move it, or clear it.

        ``ends_at`` is an aware ``datetime`` or an RFC 3339 string with a time
        zone, and only has to be in the future; ``ends_in_hours`` is the same
        as hours from now (more than 0, fractions are fine). Send one or the
        other, not both; with neither, the end time is cleared and the computer
        runs until something else stops it.

        At its end time the host stops the computer, as :meth:`stop` would —
        the disk is kept — and clears the end time. It is one stop, not a
        schedule: starting the computer again does not bring it back. A host
        that cannot keep end times raises a
        :class:`~mandala_computer.ConflictError` with reason ``unsupported``.

        An answer that does not confirm the change — no end time after setting
        one, or one still there after clearing it, as from a server too old to
        know them — raises :class:`~mandala_computer.MandalaError` naming the
        computer. Nothing is stopped or deleted.

        Resent under the same ``idempotency_key``, the answer is the first
        call's, measured from whenever that was sent. For ``ends_in_hours`` it
        is then only confirmed to be no later than hours from now: an earlier
        end time from that first call is accepted as it is.

        Refused on a macOS computer with a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``"unsupported_on_macos"``. That never clears, so do not retry it.
        """
        body = _api.end_time_body(ends_at, ends_in_hours)
        updated = self._patch("set_end_time", body, idempotency_key)
        refusal = _api.end_time_refusal(
            self.id,
            body,
            self._data.get("ends_at"),
            self._patch_exchange or _api.exchange_end(_api.exchange_start(), {}),
        )
        if refusal is not None:
            raise refusal
        return updated

    def set_browser_proxy(
        self,
        proxy: BrowserProxyArgs | BrowserProxy | None,
        *,
        idempotency_key: str | None = None,
    ) -> Computer:
        """Send this computer's browsers through a proxy, or stop doing so.

        Replaces the setting whole; ``None`` removes it and takes its files out
        of the computer. A :class:`~mandala_computer.BrowserProxy` read off
        another computer can be passed as it is. The platform requires this to
        be the only change in its request, which is why it is a method of its
        own. Linux only: a macOS computer refuses it with a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``"unsupported_on_macos"``.

        A running computer has the change within seconds —
        :meth:`wait_for_browser_proxy` before starting a browser that must use
        it — and a stopped or suspended one is given it as it starts. Which
        proxies are accepted is the platform's rule: a value it refuses raises
        :class:`~mandala_computer.APIError` (400) carrying its sentence, and
        only the shape is checked here (:class:`ValueError`).
        """
        return self._patch(
            "set_browser_proxy", _api.browser_proxy_update_body(proxy), idempotency_key
        )

    def set_egress_proxy(
        self,
        proxy: EgressProxyArgs | EgressProxy | None,
        *,
        idempotency_key: str | None = None,
    ) -> Computer:
        """Send ALL of this computer's outbound TCP through a proxy, or stop doing so.

        Replaces the setting whole, credentials included; ``None`` removes it
        and the computer's traffic goes directly again. A
        :class:`~mandala_computer.EgressProxy` read off another computer can be
        passed as it is. The platform requires this to be the only change in
        its request, which is why it is a method of its own.

        A running computer has the change when the answer arrives, and the
        connections it had open through the proxy are closed; a stopped or
        suspended one is given it before it starts. One naming
        ``credentials_secret_id`` closes every connection until the host holds
        the value (:attr:`egress_proxy_pending`). Which proxies are accepted is
        the platform's rule: a value it refuses raises
        :class:`~mandala_computer.APIError` (400) carrying its sentence; a host
        that cannot take the setting — or an ``https://`` one, or credentials —
        answers 409 with reason ``unsupported``, and one that cannot put it into
        effect now 503. After any other 5xx, or no answer, it may or may not
        have taken effect: :meth:`refresh`, and send the setting again if it
        stays pending. Only the shape is checked here (:class:`ValueError`).

        Refused on a macOS computer with a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``"unsupported_on_macos"``. That never clears, so do not retry it.
        """
        return self._patch(
            "set_egress_proxy", _api.egress_proxy_update_body(proxy), idempotency_key
        )

    def create_browser_connection(
        self, *, session_policy: BrowserSessionPolicy | None = None
    ) -> BrowserConnection:
        """Mint a WSS capability; an explicit session_policy opts into renewable mode.

        The guest must be running. Attach with the capability's Bearer token,
        never the account API key. Without a policy, the legacy ten-minute
        lifetime applies. Raw connections must renew explicitly; auto_renew is
        used by the browser toolset, not this method.

        A 503 (:class:`~mandala_computer.UnavailableError`) with ``reason``
        ``contention`` was refused before anything reached the computer: no
        connection was opened and no token issued. It clears in about a
        second, and :func:`~mandala_computer.is_transient` answers ``True``
        for it, so sending the same request again after ``retry_after`` is
        safe.
        """
        path = _api.computer_action(self.id, "browser-connections")
        try:
            data = self._t.json_object(
                "POST", path, json={} if session_policy is None else session_policy.to_api()
            )
        except APIError as exc:
            # A busy 503 here opened nothing and issued no token: safe to resend.
            _mark_busy_resendable(exc)
            raise
        try:
            return BrowserConnection.from_api(data, self._t.base_url, path, session_policy)
        except MandalaError:
            # A grant this SDK refuses to hand over — an older server ignoring
            # the opt-in, or any answer that fails validation — is still live on
            # the server. Release it, briefly, without masking the parse error.
            ident = data.get("id")
            if isinstance(ident, str):
                self._release_refused_grant(path, ident)
            raise

    def _release_refused_grant(self, path: str, ident: str) -> None:
        # The request's own cap bounds each phase, not the whole exchange, so
        # it runs beside the caller, who waits no longer than the deadline. A
        # release that outlives it keeps its slot; with every slot taken, the
        # grant is left to its own server deadline rather than another thread.
        if not _RELEASE_SLOTS.acquire(blocking=False):
            return

        def release() -> None:
            try:
                self._t.json_object(
                    "DELETE",
                    f"{path}/{connection_id(ident)}",
                    timeout_cap=CLEANUP_REVOKE_TIMEOUT,
                )
            except Exception:  # noqa: BLE001, S110 - preserve parse error; never log a capability
                pass
            finally:
                _RELEASE_SLOTS.release()

        try:
            worker = threading.Thread(target=release, name="mandala-browser-release", daemon=True)
            worker.start()
        except BaseException:
            _RELEASE_SLOTS.release()
            raise
        worker.join(CLEANUP_REVOKE_TIMEOUT)

    def renew_browser_connection(self, ident: str) -> BrowserSessionLease:
        """Extend the same attached version 2 session using fresh account authorization."""
        return self._renew_browser_connection(ident)

    def _renew_browser_connection(
        self, ident: str, timeout: float | None = None
    ) -> BrowserSessionLease:
        # ``timeout`` caps the request's phases: the browser toolset bounds each
        # renewal attempt by it, so a retry never runs beside a stalled request.
        ident = connection_id(ident)
        path = _api.computer_action(self.id, "browser-connections")
        data = self._t.json_object("POST", f"{path}/{ident}/renew", json={}, timeout_cap=timeout)
        return BrowserSessionLease.from_api(data, ident)

    def revoke_browser_connection(self, ident: str) -> None:
        """Revoke a capability and close its attached socket, leaving Chromium running."""
        path = _api.computer_action(self.id, "browser-connections")
        self._t.json_object("DELETE", f"{path}/{connection_id(ident)}")

    def ssh_access(self) -> SshAccess:
        """Whether SSH is on for this computer, and whether it can work here.

        See :class:`~mandala_computer.SshAccess`. Any role may read it. The
        read asks the computer's host whether its SSH server is running, after
        retrying any pending key push, so it can take a few seconds when the
        host is slow; an unreachable host does not fail the read.
        """
        return SshAccess.from_api(self._t.json_object("GET", _api.computer_ssh(self.id)))

    def set_ssh_access(self, enabled: bool) -> SshAccess:
        """Switch SSH on or off for this computer, and answer the setting as stored.

        On, the computer runs an SSH server reachable only through the
        platform's jump host, and accepts the registered keys of the account's
        owners and members (:attr:`~mandala_computer.Client.ssh_keys`), except
        keys bound to another account; the keys of anyone whose invitation is
        not yet accepted, whose sign-in is suspended, or whose seat is
        suspended; no keys at all while the account is suspended; and, while
        the account requires two-factor authentication, the keys of any owner
        or member who has not set up a second factor (refused at every
        connection, so this applies as soon as the requirement is turned on).
        Viewers' keys never log in. Off, the server stops and open SSH sessions
        are closed. No restart either way.

        ``enabled`` must be a real ``bool``. A computer made from a template
        image that predates SSH stores the setting and answers
        ``available=False``: create a new computer to use SSH. A macOS computer
        does not support SSH: this raises
        :class:`~mandala_computer.ConflictError` with ``reason``
        ``"unsupported_on_macos"``, and nothing is stored. A host that cannot be
        reached answers ``pending=True``; the setting is delivered when it is
        back.
        """
        body = _api.ssh_access_body(enabled)
        data = self._t.json_object("PUT", _api.computer_ssh(self.id), json=body)
        return SshAccess.from_api(data)

    def guest_token_setting(self) -> GuestTokenSetting:
        """Whether programs on this computer may fetch a guest identity token.

        See :class:`~mandala_computer.GuestTokenSetting`. Any role may read it.
        A guest token lets a program inside the computer call this API as this
        computer, at no more than the member role and reaching only this
        computer, without an API key on its disk. It works for one hour, and a
        copy taken off the computer works from anywhere until then. On by
        default.

        A guest token may not run a command (``exec``), send input, or write a
        file or an upload to the computer, nor open a browser connection or
        change the computer's SSH setting: those calls raise
        :class:`~mandala_computer.PermissionDeniedError` (403), so use an API
        key for them.

        Besides expiring, a token can end early, for example when an API key,
        connected app or SSH key that could reach the computer is revoked or
        removed, or when a member of the account is removed, suspended or has
        their role changed, and then no new one is issued for ten minutes;
        :class:`~mandala_computer.GuestTokenSetting` lists every case.

        On a macOS computer this still answers, with ``enabled`` ``True`` by
        default, but its programs cannot fetch a token: a connection to
        ``token_url`` times out. Use an API key limited to that computer
        (``computer_ids``) there.
        """
        path = _api.computer_guest_token(self.id)
        data = self._t.json_object("GET", path)
        return GuestTokenSetting.from_api(data, f"GET {path}")

    def set_guest_token_enabled(self, enabled: bool) -> GuestTokenSettingChange:
        """Turn guest identity tokens on or off for this computer.

        Owners only, and not from a guest token. ``False`` stops programs on
        the computer fetching guest tokens and revokes every one it holds at
        once: they are refused (401) from their next request, and
        :attr:`~mandala_computer.GuestTokenSettingChange.revoked` says how many
        there were. ``True`` lets it fetch them again. On a macOS computer the
        setting is saved but has no effect, since its programs cannot fetch a
        guest token. ``enabled`` must be a real ``bool``.
        """
        body = _api.guest_token_body(enabled)
        path = _api.computer_guest_token(self.id)
        data = self._t.json_object("PUT", path, json=body)
        return GuestTokenSettingChange.from_api(data, f"PUT {path}")

    def public_urls(self) -> PublicUrls:
        """This computer's public URLs, and whether they can answer here.

        See :class:`~mandala_computer.PublicUrls`. Any role may read them, and
        they are listed whether or not they can answer: ``enabled`` is
        ``False``, with a ``reason``, where public URLs are off, the plan
        includes none, or the computer runs macOS, which does not support them.
        While a change of this computer's workspace is unsettled this raises
        :class:`~mandala_computer.ConflictError`.
        """
        path = _api.computer_public_urls(self.id)
        data = self._t.json_object("GET", path)
        return PublicUrls.from_api(data, f"GET {path}")

    def create_public_url(
        self,
        port: int,
        *,
        label: str | None = None,
        access: Literal["public", "private"] | None = None,
    ) -> PublicUrl:
        """Serve ``port`` inside this computer at ``https://<label>.<base_domain>``.

        The app must listen on ``0.0.0.0:<port>``, not ``127.0.0.1``. A stopped
        or suspended computer's URL answers 503 and traffic never resumes it,
        and any request still open after five minutes is ended, WebSockets
        included. Without a ``label`` the platform picks one like
        ``brave-otter-3f2a``. ``access`` is ``"public"`` (anyone with the link)
        or ``"private"``. Omitted access defaults to public on paid plans and
        private on trials; trials cannot request public access. Private URLs
        accept an account API key that does not expire (a workspace-scoped key
        only on that workspace's computers, a key limited to computers only on
        those; a key with an expiry or a guest token gets 401), or a browser
        signed in to the URL through the dashboard's Open button. The API key
        never reaches the app. Creating or changing a URL with a key that
        expires is refused with :class:`~mandala_computer.PermissionDeniedError`
        (403), since the URL would outlive the key.

        A port outside 1 to 65535, port 22, an empty label or another access
        raises :class:`ValueError` before any request. The platform's refusals
        keep its ``code`` (:attr:`~mandala_computer.APIError.code`):
        ``LABEL_TAKEN`` (taken, blocked, or once another account's) and
        ``PUBLIC_URL_LIMIT`` (the computer is at its plan's limit) as a
        :class:`~mandala_computer.ConflictError` that
        :func:`~mandala_computer.is_transient` calls final, ``INVALID_LABEL``
        (reserved, or reads as someone else's address), ``PLAN_REQUIRED``,
        ``PUBLIC_ACCESS_REQUIRES_PLAN`` (a 402: trials allow only private URLs),
        ``PUBLIC_URLS_BLOCKED`` (a 403: the platform turned them off for this
        computer or account), ``PUBLIC_URLS_DISABLED`` (a 404 that means public
        URLs are not enabled here, not that the computer is missing),
        ``UNSUPPORTED_ON_MACOS`` (a 409 that never clears: a macOS computer has
        no public URLs), and ``RATE_LIMITED`` (too many made by the account in
        24 hours, deleted ones included, with ``Retry-After``).
        """
        body = _api.public_url_body(port=port, label=label, access=access, create=True)
        path = _api.computer_public_urls(self.id)
        return PublicUrl.from_api(self._t.json_object("POST", path, json=body), f"POST {path}")

    def update_public_url(
        self,
        url_id: str,
        *,
        port: int | None = None,
        access: Literal["public", "private"] | None = None,
    ) -> PublicUrl:
        """Point a public URL at another port, change who may open it, or both.

        The label is the URL and never changes: delete the URL and make another
        for a new name. Naming neither ``port`` nor ``access`` raises
        :class:`ValueError` before any request, as does a value
        :meth:`create_public_url` would refuse. On a macOS computer this is
        refused with ``UNSUPPORTED_ON_MACOS``, as a create is.
        """
        body = _api.public_url_body(port=port, access=access, create=False)
        path = _api.computer_public_url(self.id, url_id)
        return PublicUrl.from_api(self._t.json_object("PATCH", path, json=body), f"PATCH {path}")

    def delete_public_url(self, url_id: str) -> None:
        """Remove a public URL. It stops answering at once; the app keeps running.

        Its label stays with this account: no other account can ever take it,
        and this account may use it again unless the platform has blocked it.
        Allowed at any time, an unsettled workspace change included.
        """
        self._t.json_object("DELETE", _api.computer_public_url(self.id, url_id))

    def credential_gateway_bindings(self) -> builtins.list[CredentialGatewayBinding]:
        """The secrets bound to HTTPS APIs for this computer's calls, oldest first.

        See :class:`~mandala_computer.CredentialGatewayBinding`. Policies and
        secret IDs only, never a value. Members and owners may read them.
        """
        path = _api.computer_credential_gateway(self.id)
        return credential_gateway_bindings_from_api(self._t.json_object("GET", path), f"GET {path}")

    def create_credential_gateway_binding(
        self,
        *,
        secret_id: str,
        origin: str,
        path_prefix: str,
        methods: Sequence[_api.CredentialGatewayMethod],
        auth_header: _api.CredentialGatewayAuthHeader | None = None,
    ) -> CredentialGatewayBinding:
        """Let this computer call one HTTPS API with a secret it never holds.

        Code inside the computer calls the binding's ``base_url`` followed by
        the provider's path, with the binding's ``placeholder`` as the API key
        (``Authorization: Bearer <placeholder>`` or ``x-api-key:
        <placeholder>``); the platform replaces it with the latest value of
        ``secret_id``, over verified TLS to exactly ``origin`` on port 443, for
        the listed ``methods`` on paths under ``path_prefix`` (at a ``/``
        boundary) only. Nothing is delivered to the computer, and nothing in it
        changes.

        ``auth_header`` says where the secret goes upstream: ``"authorization"``
        (the default; ``None`` sends nothing and gets it) as
        ``Authorization: Bearer <secret>``, or ``"x-api-key"`` as
        ``x-api-key: <secret>``, which Anthropic's API takes. For an Anthropic
        key, bind ``https://api.anthropic.com`` with ``path_prefix="/v1"`` and
        ``auth_header="x-api-key"``; Claude Code inside the computer then runs
        with ``ANTHROPIC_BASE_URL=<base_url>`` and
        ``ANTHROPIC_API_KEY=mandala-placeholder``.

        Owners only, at most eight bindings a computer, with a secret in the
        computer's workspace or account scope, on an account that can use
        secrets. A binding never changes: revoke it and make another. Only
        non-browser HTTP clients are supported; no redirects or WebSocket
        upgrades. Answers stream as the provider sends them, server-sent events
        included. A request is limited to 7 MiB, an answer to 64 MiB and a call
        to 10 minutes.

        A ``secret_id`` that is empty, an ``origin`` that is not an exact HTTPS
        origin (no path, query, fragment, user or port, and not an IP address),
        a ``path_prefix`` that is not a canonical absolute path, or ``methods``
        that are not one to six distinct ones of ``GET``, ``HEAD``, ``POST``,
        ``PUT``, ``PATCH`` and ``DELETE``, or an ``auth_header`` other than
        those two, raises :class:`ValueError` before any request. The platform
        answers 400 for a secret not in the computer's scope, 403 where the
        account cannot use the gateway (it needs an active account with a plan,
        a trial or pay as you go), 409 when the computer already has eight
        or is changing workspace or host (that one with ``reason:
        "contention"``: send it again) or when its host cannot send
        ``x-api-key`` yet (``reason: "unsupported"``), and 503 when the
        computer's host has no ready gateway.
        """
        body = _api.credential_gateway_body(
            secret_id=secret_id,
            origin=origin,
            path_prefix=path_prefix,
            methods=methods,
            auth_header=auth_header,
        )
        path = _api.computer_credential_gateway(self.id)
        return CredentialGatewayBinding.from_api(
            self._t.json_object("POST", path, json=body), f"POST {path}"
        )

    def delete_credential_gateway_binding(self, binding_id: str) -> None:
        """Revoke a credential gateway binding. Owners only.

        Calls not yet sent to the provider can no longer use it; one already
        sent may finish. An unknown ID raises
        :class:`~mandala_computer.NotFoundError`.
        """
        self._t.json_object("DELETE", _api.computer_credential_gateway_binding(self.id, binding_id))

    def secrets(self) -> SecretBindings:
        """The secrets this computer is bound to, and the ``version`` to send back.

        See :class:`~mandala_computer.SecretBindings`. Names and revisions only:
        no value is ever returned. An answer that is not a whole binding list
        with its version raises :class:`~mandala_computer.MandalaError`.
        """
        path = _api.computer_secrets(self.id)
        data = self._t.json_object("GET", path)
        return SecretBindings.from_api(data, f"GET {path}")

    def set_secrets(
        self, secrets: Sequence[SecretBindingArgs], *, version: int | None = None
    ) -> SecretBindings:
        """Replace the secrets this computer is bound to; ``[]`` removes every one.

        Each binding is a :class:`~mandala_computer.SecretBindingArgs`: a
        ``secret_id`` and exactly one of ``env`` and ``file``. The new values
        reach the desktop at the next start from stopped, or restart on Linux; a
        suspended computer resumes with the values it already held. On a running
        Linux computer whose image supports it, new shells and every ``exec``
        see changed environment variables within seconds. A binding that names
        the revision the computer holds now keeps it. Binding a computer for the
        first time needs it STOPPED. Pass the ``version`` a :meth:`secrets` read
        answered to change only that list: a
        :class:`~mandala_computer.ConflictError` if it has changed since.

        A binding removed or renamed is deleted from a running macOS computer at
        once, though programs already running keep what they read.

        A list the platform would refuse raises :class:`ValueError` before any
        request is made.
        """
        body = _api.secrets_body(secrets, version)
        path = _api.computer_secrets(self.id)
        data = self._t.json_object("PUT", path, json=body)
        return SecretBindings.from_api(data, f"PUT {path}")

    @overload
    def delete(
        self,
        *,
        purge_snapshots: bool | None = ...,
        delete_snapshots: bool | None = ...,
        expect: str | None = ...,
        detailed: Literal[False] = ...,
        idempotency_key: str | None = ...,
    ) -> int | None: ...

    @overload
    def delete(
        self,
        *,
        purge_snapshots: bool | None = ...,
        delete_snapshots: bool | None = ...,
        expect: str | None = ...,
        detailed: Literal[True],
        idempotency_key: str | None = ...,
    ) -> ComputerDeletion: ...

    def delete(
        self,
        *,
        purge_snapshots: bool | None = None,
        delete_snapshots: bool | None = None,
        expect: str | None = None,
        detailed: bool = False,
        idempotency_key: str | None = None,
    ) -> int | ComputerDeletion | None:
        """Destroy this computer and its disk.

        Snapshots taken from it **survive by default** and become orphans, which
        can still be cloned into a new computer but can no longer be restored —
        a restore puts the disk back on a source that no longer exists.

        ``delete_snapshots=True`` destroys them with it, and needs ``expect``: the
        fingerprint from :meth:`snapshot_holdings`, which binds the sweep to the
        set you were actually shown. Read the holdings, check the count and the
        size are what you meant to destroy, then pass the fingerprint you read::

            held = c.snapshot_holdings()
            if held.count == 2:
                c.delete(delete_snapshots=True, expect=held.fingerprint)

        Do not fetch the fingerprint on the line above the delete. That binds
        the purge to whatever the set is now rather than to what anyone agreed
        to, which is precisely the race the interlock exists for: a capture that
        finishes between the decision and the call, then gets destroyed by a
        confirmation that predates it. A fingerprint that has gone stale raises
        :class:`~mandala_computer.ConflictError` and destroys nothing.

        Returns how many snapshots went with it, or ``None`` when the platform
        did not say. ``None`` rather than ``0``: this is the one irreversible
        call on this object, and reporting "nothing was destroyed" because the
        server was quiet is the one wrong answer worth going out of the way to
        avoid.

        ``detailed=True`` returns the whole answer instead, as a
        :class:`~mandala_computer.ComputerDeletion`, and a purge wants it: the
        platform answers 202 when work remains queued, and reports
        ``computer_deleted`` and a per-copy ``purge`` tally that the count alone
        cannot carry. A purge partly refused is a
        :class:`~mandala_computer.ConflictError`; one whose outcome is unknown
        is a 503 :class:`~mandala_computer.UnavailableError`, which is not safe
        to send again blind — read :meth:`snapshot_holdings` first.

        ``delete_snapshots`` is the same switch under the name the other
        clients use, and the one to prefer; ``purge_snapshots`` is deprecated
        in its favour and still works. Passing both with different values
        raises :class:`TypeError`.
        """
        sweep = _snapshot_sweep(purge_snapshots, delete_snapshots)
        data = self._t.json_object_or_empty(
            "DELETE",
            _api.computer(self.id),
            params=_api.delete_params(purge_snapshots=sweep, expect=expect),
            headers=_api.idempotency_headers(idempotency_key),
        )
        # `None` is an empty body — a 204, or a 200 with nothing in it — which is
        # a real answer here and stays one. What no longer reaches this line is a
        # NON-empty body that is not an object: that used to arrive as `None` too,
        # so a proxy's HTML login page read as a successful delete (OPL-4232).
        if detailed:
            return ComputerDeletion.from_api(data)
        if data is None:
            return None
        return _snapshots_deleted(data)

    # --- readiness ------------------------------------------------------

    def wait_until_built(self, timeout: float = 900.0, poll: float = 5.0) -> Computer:
        """Block until this computer stops reading ``building``.

        That is a cloned computer's disk having been copied, or a macOS
        computer's boot having ended. On a macOS computer returning does not
        mean it booted: check that :attr:`status` is ``running``.

        Returns immediately for a computer that does not read ``building``, so
        it is safe to call on any computer. Raises
        :class:`~mandala_computer.MandalaError` if the copy failed, and
        :class:`~mandala_computer.TimeoutError` if it is still going when
        ``timeout`` runs out — the computer keeps building either way; only the
        waiting stops.

        The default timeout is generous because the work is: a compressed
        conversion of a 40 GB Windows disk takes several minutes on a busy host.
        """
        check_wait_args(timeout, poll)
        deadline = time.monotonic() + timeout
        while True:
            if self.build_failed:
                raise MandalaError(
                    f"{self.id} could not be built: {self.build_error or 'the disk copy failed'}"
                )
            if not self.is_building:
                return self
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"{self.id} was still building after {timeout:g}s "
                    "(it has not stopped; only this wait has)"
                )
            time.sleep(min(poll, remaining))
            remaining = deadline - time.monotonic()
            try:
                self._refresh(timeout_cap=remaining)
            except MandalaError as err:
                # The state read had no retry around it at all, so a hypervisor
                # briefly out of reach ended a fifteen-minute wait on a disk
                # copy that was still going perfectly well (OPL-3724).
                #
                # _ride_out is asked what to wait and then NOT slept on, unlike
                # every other caller, because this loop's sleep is at the top:
                # sleeping here as well spent two intervals on one failed poll
                # and delayed noticing the build had finished (Codex adversarial
                # review). What the answer is still good for is a 429, which
                # asks for longer than `poll` and would otherwise be retried on
                # this loop's own faster cadence.
                delay = _ride_out(err, deadline, poll)
                if delay > poll:
                    time.sleep(min(delay - poll, max(deadline - time.monotonic(), 0.0)))

    def wait_until_running(self, timeout: float | None = None, poll: float = 2.0) -> Computer:
        """Block until the machine is running.

        This is the *machine*, not the desktop: it returns as soon as the VM is
        up, while the guest OS is still booting. Use :meth:`wait_for_guest` when
        you need something inside the guest to be ready.

        Raises :class:`~mandala_computer.MandalaError` rather than waiting out
        the timeout for the states that will not become "running" on their own —
        a failed build, a suspended session nobody has resumed, a stopped
        computer nobody is starting, and a create whose machine was made and
        would not boot.

        "Nobody is" is the platform's word rather than an inference from
        :attr:`status`, which is read from the guest process: a start that has
        been admitted holds its memory before that process exists, and reads as
        stopped or suspended meanwhile. This waits for one of those. A host that
        does not report ``running_ram_mb`` at all is waited on too — see
        :meth:`_nothing_admitted`.

        A macOS computer reads ``building`` while it boots, which can take about
        five minutes, so ``timeout`` defaults to 300 seconds there and to 120 on
        any other computer. ``stopped`` or ``suspended`` after ``building``
        raises at once, because the boot failed or was stopped.
        """
        timeout = ready_timeout(timeout, self.os, 120.0)
        check_wait_args(timeout, poll)
        # BEFORE the first refresh, because the refresh is what destroys the
        # evidence. `start_error` rides on the create envelope and describes one
        # start attempt rather than the machine, so `refresh()` clears it — and
        # a stopped computer with no start_error is not `build_failed`, not
        # suspended and not building, which left this loop polling a machine
        # that was never going to move for the whole timeout and then reporting
        # it as "still 'stopped'". The reason was in hand before the first
        # request went out. `wait_for_guest` already reads the cached payload
        # this way; this is the sibling that did not (adversarial review,
        # OPL-4222).
        #
        # `start_error` ALONE, and not the rest of `_guest_wait_failure`: an
        # ordinary `stopped` is exactly what this wait is for, since a caller
        # who has just called `start()` holds a handle that still says so.
        if self.start_error:
            raise MandalaError(f"{self.id} did not start: {self.start_error}")
        deadline = time.monotonic() + timeout
        # Whether any refresh in THIS call answered. The cached-payload branch
        # below is written for an already-expired budget, where the snapshot the
        # caller passed in is all there is (OPL-4232) — but it is also reached
        # after a positive budget has been spent on refreshes that all failed,
        # and there the snapshot can be arbitrarily old.
        #
        # That mattered once `stopped` became refusable (Codex review of #81).
        # A handle cached at `running_ram_mb: 0`, a host answering 503 for the
        # whole wait, and another caller starting the machine in the meantime
        # produced "it is stopped, call start()" — a refusal built on a reading
        # from before the start, about a computer that is coming up. A timeout
        # is the honest answer there: nothing was learned.
        observed = False
        booting = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # A zero budget deliberately reads the cached state. With a
                # positive budget, success requires a fresh observation: failed
                # refreshes cannot establish that a formerly running VM is up.
                if self.status == "running":
                    if timeout == 0:
                        return self
                    raise TimeoutError(
                        f"{self.id} could not be confirmed running after {timeout:g}s"
                    )
                # And nor can they establish the opposite. The refusals below
                # are about what the platform is doing now; on a budget that was
                # spent without one landing, this call knows nothing new.
                if timeout != 0 and not observed:
                    raise TimeoutError(
                        f"{self.id} could not be read in {timeout:g}s; when it last answered it "
                        f"was {self.status!r}"
                    )
                failure = self._not_starting()
                if failure is not None:
                    raise failure
                raise TimeoutError(f"{self.id} was still {self.status!r} after {timeout:g}s")
            try:
                self._refresh(timeout_cap=remaining)
            except MandalaError as err:
                # Bare, like wait_until_built's was: one 503 during a boot ended
                # the wait and told the caller the machine had not come up, when
                # what had happened was a single poll not landing (OPL-3724).
                time.sleep(_ride_out(err, deadline, poll))
                continue
            observed = True
            # The FRESHLY READ state, judged by the same two questions the
            # expired-budget branch above asks of the cached one — written once
            # each so the two answers cannot drift.
            if self.status == "running":
                return self
            failure = (
                self._delivery_failure()
                or self._macos_boot_failure(booting)
                or self._not_starting()
            )
            if failure is not None:
                raise failure
            booting = self._macos_booting()
            remaining = deadline - time.monotonic()
            # Back to the top, which turns a spent budget into this wait's
            # timeout — reported against the state just read rather than a
            # stale one.
            if remaining <= 0:
                continue
            time.sleep(min(poll, remaining))

    def wait_for_guest(self, timeout: float | None = None, poll: float = 3.0) -> Computer:
        """Block until the guest OS answers, by running a trivial command in it.

        Works on Linux and Windows: the probe is ``exit 0``, a builtin of both
        bash and cmd.exe, so it needs nothing on the guest's PATH and nothing
        about which OS this is.

        What it establishes is that the *guest agent* answers, which is earlier
        than the desktop being usable — on Windows especially, since the agent
        runs in session 0 and replies well before anyone has logged in. When you
        need the desktop rather than the machine, poll :meth:`screenshot`.

        What it does not wait through is a refusal that will never clear: a revoked
        key, a computer that is not there, an account that is not allowed, a
        plan that does not cover this, or a TLS handshake the edge and the
        platform cannot agree on. Those are raised at once. Waiting on one of
        them costs the full timeout and then reports "the guest did not
        respond", which is both wrong and the least useful thing this method
        could say about a 401 — or, as measured, about an expired certificate
        that had already told the caller to report it rather than wait it out.

        A rate limit is waited out on the platform's own cadence: ``Retry-After``
        when the platform named an interval, and a short floor when it did not
        (OPL-3724).

        A stopped computer that the platform is holding nothing for is also
        refused immediately, including one carrying :attr:`start_error` from a
        failed boot — but one whose start has been admitted is waited for, since
        it reads as stopped for the whole of its load. A suspended computer is
        not refused either:
        running the probe counts as use and resumes its saved session.

        A macOS computer reads ``building`` while it boots, which can take about
        five minutes, so ``timeout`` defaults to 300 seconds there and to 180 on
        any other computer. ``stopped`` or ``suspended`` after ``building``
        raises at once, because the boot failed or was stopped.
        """
        timeout = ready_timeout(timeout, self.os, 180.0)
        check_wait_args(timeout, poll)
        deadline = time.monotonic() + timeout
        booting = False
        while True:
            # The caller's interval, unless a failure below asks for longer.
            delay = poll
            failure = self._guest_wait_failure()
            if failure is not None:
                raise failure
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"{self.id} guest did not respond within {timeout:g}s")
            try:
                probe_timeout = max(1, min(5, math.ceil(remaining)))
                if self._exec(
                    GUEST_PROBE,
                    probe_timeout,
                    timeout_cap=remaining,
                ).ok:
                    return self
            except MandalaError as err:
                # _is_transient_for_poll, plus the one status this probe knows
                # about and a predicate taking an error cannot: the GUEST routes
                # answer 400 while the machine is not running yet, which is a
                # moment, where a 400 from the control plane is a malformed
                # request and a defect. The status is identical and the meaning
                # is opposite, so the route decides — and only here, in the one
                # method that talks to the guest agent (OPL-3724).
                if not (
                    _is_transient_for_poll(err)
                    or _guest_not_running(err)
                    or _guest_probe_unavailable(err)
                ):
                    raise
                # A permanent refusal remains the cause even when its response
                # arrives at the deadline. Only a transient failure can become
                # this wait's timeout (OPL-4648).
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"{self.id} guest did not respond within {timeout:g}s"
                    ) from err
                # From here the failure is being waited out, so it gets to say
                # how long. A 429 carries the platform's own answer to that, and
                # ignoring it is how a short rate limit becomes a longer one —
                # which is exactly what kept RateLimitError in the old fatal set.
                delay = _poll_delay(err, poll)
                # A failed probe may also mean the cached lifecycle state is
                # stale. Re-read it before waiting the failure out — that read
                # is what turns "the guest is quiet" into "it is stopped; call
                # start()", which is the answer the caller can act on.
                try:
                    self._refresh(timeout_cap=remaining)
                except MandalaError as inner:
                    # A transient failure on the state read is no more final
                    # than one on the probe; retry while the budget remains.
                    if not _is_transient_for_poll(inner):
                        raise
                    # And it gets to ask for time on its own account. The probe
                    # set `delay` above, so a refresh answering 429 with a
                    # Retry-After was swallowed and then retried on the probe's
                    # cadence — which with poll=0 is immediately, against the
                    # rate limiter that just asked for twelve seconds (Codex
                    # adversarial review). The longer of the two wins: both
                    # failures have to have passed before the next probe is
                    # worth making.
                    delay = max(delay, _poll_delay(inner, poll))
                else:
                    failure = (
                        self._delivery_failure()
                        or self._macos_boot_failure(booting)
                        or self._guest_wait_failure()
                    )
                    if failure is not None:
                        raise failure
                    booting = self._macos_booting()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"{self.id} guest did not respond within {timeout:g}s")
            time.sleep(min(delay, remaining))

    def wait_for_desktop(self, timeout: float = 180.0, poll: float = 3.0) -> Computer:
        """Block until this computer's desktop session exists, by running a
        trivial command in it.

        :meth:`wait_for_guest` establishes that the *guest agent* answers, which
        is earlier than the desktop user being logged in: for a few seconds
        after it, ``exec(..., desktop=True)`` is refused with a
        :class:`ConflictError` saying no desktop session is active. That
        refusal carries no ``reason`` on purpose — the same sentence also
        describes a guest where nobody will ever log in — so only a caller that
        knows the computer has just booted can wait it out. This is that wait,
        and :meth:`Computers.launch` calls it for you.

        The probe is ``true``, run in the desktop session with no output.
        Refusals that describe the moment are polled through as the other waits
        poll them; one saying the computer is not running
        (``reason: "unavailable"``) and anything about the request itself are
        raised at once.

        Linux only. Returns at once, asking nothing, for a Windows guest, for a
        computer whose :attr:`os` was not reported, and for one whose
        ``desktop`` is an explicit empty string. An absent ``desktop`` IS waited
        on: the platform leaves it out for an X11 desktop.

        Like :meth:`wait_for_guest`, the probe resumes a suspended computer.

        Probes every 0.1s for the first ten "not yet" answers (about two
        seconds), then 0.25s later, doubling up to ``poll``, so a session that
        appears a moment after a probe is not a whole interval late. The
        reasonless no-session 409 counts as "not yet"; other transient failures
        wait ``poll`` (or their ``Retry-After``).
        """
        check_wait_args(timeout, poll)
        if _desktop_wait_skipped(self._data):
            return self
        deadline = time.monotonic() + timeout
        # Ordinary "not yet" answers so far, which pace the sleep (see
        # _desktop_delay); other transient failures set their own delay instead.
        not_yet = 0
        while True:
            delay: float | None = None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(_desktop_timeout(self.id, timeout))
            try:
                probe_timeout = max(1, min(5, math.ceil(remaining)))
                res = self._exec(DESKTOP_PROBE, probe_timeout, desktop=True, timeout_cap=remaining)
                # Only a `true` that FINISHED with 0 is evidence of a session. The
                # platform answers a missing session as a refusal, but only once
                # its in-guest lookup completes: a lookup still running at the
                # probe's timeout comes back as a result with ``timed_out`` set,
                # which says nothing either way, so it is polled through.
                if res.ok:
                    return self
            except MandalaError as err:
                if _desktop_wait_fatal(err):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(_desktop_timeout(self.id, timeout)) from err
                if not _desktop_not_yet(err):
                    delay = _poll_delay(err, poll)
            if delay is None:
                delay = _desktop_delay(not_yet, poll)
                not_yet += 1
            time.sleep(min(delay, max(deadline - time.monotonic(), 0)))

    def wait_for_secrets(
        self, timeout: float = 180.0, poll: float = 2.0, *, expect_secrets: bool = False
    ) -> Computer:
        """Block until no bound secret is on its way to this computer's desktop.

        A computer comes back ``running``, and its guest answers, a few seconds
        before its secrets land; a command run in between sees them unset. This
        polls until the platform says nothing is on its way
        (:attr:`secrets_delivering`), and returns at once for a computer with no
        secrets bound. :meth:`Computers.launch` calls it for you.

        Always reads the computer again before answering, so :meth:`start` or
        :meth:`restart` needs no :meth:`refresh` in between. On a platform that
        predates ``secrets_delivering`` it waits for the receipt (:attr:`secrets_applied`)
        to name the latest delivering start instead.

        Raises :class:`~mandala_computer.MandalaError` rather than waiting out
        the timeout when no delivery is coming: a delivery that failed (its host
        stops the computer, and the error carries :attr:`secrets_error`), a
        computer that is stopped or suspended while the platform says it has
        admitted no start, and a create's computer that is stopped because its
        first start failed (:attr:`start_error`). A host that does not say
        whether a start is under way is waited on.

        :meth:`start` delivers the secrets of a stopped computer, but only
        resumes a suspended one with the values it already held. Returning means
        the platform reports no delivery in progress, not that the latest values
        arrived. :attr:`secrets_pending` says whether a change is still waiting
        for a restart (on macOS, a stop and a start). After a restart this can
        return before the values land (see :meth:`restart`), so a command that
        must not run without its secrets checks for them itself.

        ``expect_secrets`` is for a caller that knows secrets are bound, such as
        one that just created the computer with them. A read that leaves the
        bindings out then counts as "cannot tell" and is waited past, rather
        than as "nothing bound", which would return before anything arrived.

        Reads again 0.25s after the first read, then doubling up to ``poll``,
        as :meth:`wait_for_browser_proxy` and :meth:`wait_for_egress_proxy` do:
        a delivery usually finishes a second or two in, and a flat interval made
        the caller wait out the rest of it.
        """
        return self._wait_for_state(
            timeout,
            poll,
            "delivered",
            lambda start_failed: self._secrets_state(expect_secrets, start_failed),
            lambda observed, fresh, state: _secrets_timeout(
                self.id, timeout, observed, fresh, state
            ),
        )

    def wait_for_browser_proxy(
        self, timeout: float = 180.0, poll: float = 2.0, *, expect_browser_proxy: bool = False
    ) -> Computer:
        """Block until this computer's browsers have its browser proxy.

        The setting reaches a running computer a few seconds after a create, a
        start or a change, and a browser started in between goes out directly.
        This polls until the platform says the guest has it
        (:attr:`browser_proxy_pending` is false on a running computer), and
        returns at once for a computer with no proxy and nothing left to
        remove. A computer with none whose start has been admitted but has not
        booted is waited on until it runs, since a proxy removed while it was
        stopped is only reported pending once it does.
        :meth:`Computers.launch` calls it for you when the create carried one.

        Always reads the computer again before answering, so it is safe
        straight after :meth:`set_browser_proxy`, :meth:`start` or a create.

        Raises :class:`~mandala_computer.MandalaError` rather than waiting out
        the timeout when nothing will apply it: a computer that is stopped or
        suspended while the platform says it has admitted no start — the proxy
        is applied as it starts, so :meth:`start` is the fix — a create's
        computer whose first start failed, and a failed build. A host that does
        not say whether a start is under way is waited on.

        ``expect_browser_proxy`` is for a caller that knows a proxy is set,
        such as one that just created the computer with it. A read that leaves
        the setting out then counts as "cannot tell" and is waited past, rather
        than as "none set", which would return before the guest had anything.

        Reads again 0.25s after the first read, then doubling up to ``poll``,
        as :meth:`wait_for_secrets` does; a read that failed and is polled
        through waits ``poll`` (or its ``Retry-After``).
        """
        return self._wait_for_state(
            timeout,
            poll,
            "applied",
            lambda start_failed: self._browser_proxy_state(expect_browser_proxy, start_failed),
            lambda observed, fresh, state: _browser_proxy_timeout(
                self.id, timeout, observed, fresh, state
            ),
        )

    def wait_for_egress_proxy(
        self, timeout: float = 180.0, poll: float = 2.0, *, expect_credentials: bool = False
    ) -> Computer:
        """Block until this computer's host holds its egress proxy's credentials.

        An :attr:`egress_proxy` naming ``credentials_secret_id`` closes every
        connection the computer opens until its host holds the value — just
        after a create, a start or a change (:attr:`egress_proxy_pending`).
        This polls until the platform says it is no longer pending on a running
        computer, and returns at once for a computer whose proxy names no
        credentials, or that has none. :meth:`Computers.launch` calls it for
        you when the create's proxy, or the computer's, names credentials.

        Always reads the computer again before answering, so it is safe
        straight after :meth:`set_egress_proxy`, :meth:`start` or a create.

        Raises :class:`~mandala_computer.MandalaError` rather than waiting out
        the timeout when nothing will deliver them: a computer that is stopped
        or suspended while the platform says it has admitted no start —
        :meth:`start` is the fix — a create's computer whose first start
        failed, and a failed build.

        ``expect_credentials`` is for a caller that knows the proxy names
        credentials, such as one that just created the computer with them: a
        read that leaves the setting out is then not taken for "none" while the
        computer is not running yet.

        Reads again 0.25s after the first read, then doubling up to ``poll``,
        as :meth:`wait_for_secrets` does; a read that failed and is polled
        through waits ``poll`` (or its ``Retry-After``).
        """
        return self._wait_for_state(
            timeout,
            poll,
            "applied",
            lambda start_failed: self._egress_proxy_state(expect_credentials, start_failed),
            lambda observed, fresh, state: _egress_proxy_timeout(
                self.id, timeout, observed, fresh, state
            ),
        )

    def _wait_for_state(
        self,
        timeout: float,
        poll: float,
        done: str,
        judge: Callable[[str], str | MandalaError],
        timed_out: Callable[[bool, bool, str], str],
    ) -> Computer:
        """The loop :meth:`wait_for_secrets`, :meth:`wait_for_browser_proxy` and
        :meth:`wait_for_egress_proxy` share: read the computer, ask ``judge`` where things are, and return on
        ``done``, raise the refusal ``judge`` hands back, or sleep and read
        again until the deadline, when ``timed_out`` words the TimeoutError.
        The sleep after a read that answered ramps (:func:`_ramp_delay`); after
        one that failed it is :func:`_ride_out`'s.

        No verdict on state read before this call, and the timeout sentence
        says whether the last read answered — wait_until_running's rules.

        A create's failed first start is kept past the refresh that clears it:
        the create's answer is the one response that carries both
        `start_error` and no `running_ram_mb`, and a stopped read with the pool
        left out is otherwise waited on to the end of the budget. Retired the
        moment a reservation is seen, since that is a start somebody made after
        the one that failed.
        """
        check_wait_args(timeout, poll)
        deadline = time.monotonic() + timeout
        observed = False
        fresh = False
        start_failed = self.start_error
        state = ""
        # Reads that answered "not yet", which ramp the sleep (see
        # _ramp_delay); a read that failed sets its own delay instead.
        not_yet = 0
        while True:
            remaining = deadline - time.monotonic()
            delay: float | None = None
            if remaining > 0:
                try:
                    self._refresh(timeout_cap=remaining)
                    observed = fresh = True
                    if self._start_admitted():
                        start_failed = ""
                except MandalaError as err:
                    delay = _ride_out(err, deadline, poll)
                    fresh = False
            if observed:
                verdict = judge(self.start_error or start_failed)
                if isinstance(verdict, MandalaError):
                    raise verdict
                state = verdict
                if state == done:
                    return self
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(timed_out(observed, fresh, state))
            if delay is None:
                delay = _ramp_delay(not_yet, poll)
                not_yet += 1
            time.sleep(min(delay, remaining))

    # --- observing ------------------------------------------------------

    def screenshot(
        self,
        width: int | None = None,
        *,
        fresh: bool = False,
        region: Sequence[int] | None = None,
        scale: float | None = None,
        format: str | None = None,
        quality: int | None = None,
        capture: str | None = None,
    ) -> bytes:
        """Capture the screen.

        Full-resolution PNG by default, from a running computer. Passing
        ``width`` returns a downscaled JPEG instead — much cheaper, and enough
        for a thumbnail or a quick "has anything changed" check.

        A SUSPENDED computer is not woken: it answers with the JPEG saved when
        it was suspended, at most 640 pixels wide, with or without ``width``
        (except a macOS one, which has no saved picture and raises; see below).
        The bytes cannot tell you which one you got — with ``width`` set a live
        capture is a JPEG too — so call :meth:`screenshot_info` when it
        matters: its :attr:`~mandala_computer.ScreenshotInfo.suspended` is the
        platform's own ``X-GC-Frame: suspended`` marker. ``fresh=True``,
        ``region``, ``scale``, ``quality`` or a PNG ``format`` is refused for
        one, since the saved picture cannot honour it.

        PASS ``fresh=True`` WHENEVER THE IMAGE IS FEEDING A DECISION. Without it
        the platform may answer from a frame up to 1.5 seconds old, which is
        fine for a thumbnail and wrong for a drive loop: a model shown the
        screen from before its own click concludes the click missed and clicks
        again, and the second one lands on whatever the first one opened.

        A screenshot is not *use* as far as the platform's idle sweep is
        concerned, and does not resume a suspended computer. A loop that only
        polls the screen can therefore watch its own machine be suspended out
        from under it after the host's idle window; anything that drives the
        desktop — :meth:`click`, :meth:`type`, :meth:`exec` — both counts as use
        and resumes it.

        **Shaping the picture.** ``region``, ``scale``, ``format`` and
        ``quality`` are a crop, a smaller image and a cheaper encoding, applied
        in that order to the same capture — the cheaper frame to hand a model::

            # The top-left quarter of a 1280x800 screen, halved, as a JPEG.
            c.screenshot(fresh=True, region=(0, 0, 640, 400), scale=0.5,
                         format="jpeg", quality=60)

        A cropped or scaled picture is in its OWN pixel space. To click on
        something in it, divide its position by the scale and add the region's
        ``x`` and ``y``: above, (100, 50) in the picture is (200, 100) on the
        screen. ``region`` is ``(x, y, width, height)`` in screen pixels, before
        any scaling, and has to lie inside the screen; ``scale`` is greater than
        0 and at most 1 and is not given with ``width``; ``format`` is ``png``
        or ``jpeg`` (``jpg`` too); ``quality`` is 1 to 100 and only for a JPEG.
        The value checks are made here and raise :class:`ValueError` before
        anything is sent; a region past the screen's edge is the platform's to
        refuse, with a 400 naming the screen size.

        On a macOS computer none of this shaping applies: ``width``, ``region``,
        ``scale``, ``format``, ``quality`` and ``capture`` are ignored and the
        answer is always a PNG of the whole screen, so do not divide by a
        requested scale or add a region offset. Check ``computer.os == "macos"``
        first. A suspended macOS computer has no saved picture: every screenshot
        of one, with or without arguments, raises
        :class:`~mandala_computer.ConflictError` with ``code``
        ``"not_running"`` and ``reason`` ``"unavailable"``. It is not transient,
        and the screenshot does not resume the computer; call :meth:`start`
        first.

        Any other suspended computer has only its saved picture, a JPEG, and
        cannot shape it: a crop, a scale, ``format="png"`` or a quality raises
        :class:`~mandala_computer.ConflictError` with ``reason`` set to
        ``"unavailable"`` — not transient; start the computer for a screen that
        can be shaped. ``width`` and ``format="jpeg"`` alone are still answered
        with the saved picture.

        **Cropping the capture you measured.** ``capture`` is the name of a
        capture an earlier screenshot was cut from —
        :attr:`~mandala_computer.ScreenshotInfo.capture`, from
        :meth:`screenshot_info` — and the answer is cut from that capture and no
        other, without taking a new one. That is what makes a crop worked out on
        one answer land on the same pixels: measure, then crop::

            seen = c.screenshot_info(64, fresh=True)  # small; the size is in the header
            if seen.capture is None or seen.capture_size is None:
                raise RuntimeError("this platform does not name its screenshot captures")
            width, height = seen.capture_size
            c.screenshot(capture=seen.capture, region=(0, 0, width // 2, height // 2))

        ``region`` is in the capture's own pixels,
        :attr:`~mandala_computer.ScreenshotInfo.capture_size`. The platform
        holds only the newest capture of a computer, so the next one replaces
        it — any screenshot 1.5 seconds later at the earliest, a fresh one at
        once — and a name it no longer holds raises
        :class:`~mandala_computer.ConflictError` with ``reason`` set to
        ``"stale_capture"``, never a crop of a different picture. Not
        transient: take a new screenshot and use the capture it names.
        ``capture`` is refused beside ``fresh=True``, and with a malformed name,
        with :class:`ValueError` before anything is sent. A suspended computer
        has no capture to name and answers ``capture`` with ``reason``
        ``"unavailable"``.
        """
        return self._t.binary(
            "GET",
            _api.computer_action(self.id, "screenshot"),
            params=_api.screenshot_params(
                width,
                fresh,
                region=region,
                scale=scale,
                format=format,
                quality=quality,
                capture=capture,
            ),
            accept="image/png, image/jpeg",
            content_types=("image/", "application/octet-stream"),
        )

    def screenshot_info(
        self,
        width: int | None = None,
        *,
        fresh: bool = False,
        region: Sequence[int] | None = None,
        scale: float | None = None,
        format: str | None = None,
        quality: int | None = None,
        capture: str | None = None,
    ) -> ScreenshotInfo:
        """:meth:`screenshot`, with what the response said about the picture.

        Takes the same arguments and makes the same request. What it adds is
        :attr:`~mandala_computer.ScreenshotInfo.suspended`: ``True`` when the
        computer is suspended and the platform answered with the JPEG saved when
        it was suspended (``X-GC-Frame: suspended``) rather than a capture of a
        live screen, which the bytes alone cannot show when ``width`` is set.
        :attr:`~mandala_computer.ScreenshotInfo.content_type` says whether the
        image is a PNG or a JPEG, and
        :attr:`~mandala_computer.ScreenshotInfo.capture` and
        :attr:`~mandala_computer.ScreenshotInfo.capture_size` name the capture a
        live picture was cut from, to crop it by ``capture=`` (see
        :meth:`screenshot`). Both are ``None`` on a macOS computer, where
        ``suspended`` is always ``False``: a suspended one has no saved picture
        and raises :class:`~mandala_computer.ConflictError` instead.
        """
        data, headers = self._t.binary_with_headers(
            "GET",
            _api.computer_action(self.id, "screenshot"),
            params=_api.screenshot_params(
                width,
                fresh,
                region=region,
                scale=scale,
                format=format,
                quality=quality,
                capture=capture,
            ),
            accept="image/png, image/jpeg",
            content_types=("image/", "application/octet-stream"),
        )
        return _screenshot_info(data, headers)

    # --- controlling ----------------------------------------------------

    def _input(
        self,
        body: dict[str, Any],
        *,
        timeout: float | None = None,
        params: dict[str, str] | None = None,
    ) -> Mapping[str, Any]:
        return self._t.json_object(
            "POST",
            _api.computer_action(self.id, "input"),
            json=body,
            params=params,
            timeout=timeout,
        )

    def _click(
        self,
        action: str,
        x: int | None,
        y: int | None,
        modifiers: tuple[str, ...],
        count: int | None,
        context: bool,
    ) -> InputContext | None:
        params = _api.input_params(context)
        return self._acted(_api.click_body(action, x, y, modifiers, count), params)

    def _acted(
        self,
        body: dict[str, Any],
        params: dict[str, str] | None,
        *,
        timeout: float | None = None,
    ) -> InputContext | None:
        """Send an input action, and answer the context after it when asked.

        ``params`` comes from :func:`_api.input_params`, which each caller runs
        before it builds ``body`` so that a malformed ``context`` is refused
        before anything is sent.
        """
        data = self._input(body, timeout=timeout, params=params)
        return _input_context(data) if params else None

    def move(self, x: int, y: int, *, context: bool = False) -> InputContext | None:
        """Move the pointer to ``(x, y)`` in this computer's screen space.

        Coordinates are in the computer's own :attr:`resolution`, which is a
        create-time choice — not a fixed 1280x800. Takes ``context`` as
        :meth:`click` does.
        """
        params = _api.input_params(context)
        return self._acted(_api.pointer_body("move", x, y), params)

    def click(
        self,
        x: int | None = None,
        y: int | None = None,
        *modifiers: str,
        count: int | None = None,
        context: bool = False,
    ) -> InputContext | None:
        """Click. With no coordinate, clicks wherever the pointer already is.

        On a macOS computer that is where the API last put the pointer, not where
        a person has since moved it on the desktop. While the cursor position is
        not known, as on a new computer, any click without a coordinate is refused
        with a 400 (``code`` ``"invalid_input"``): give one, or :meth:`move`
        first. The refusal comes when the action runs, so a suspended computer
        has been resumed first.

        ``modifiers`` are held down for the click, e.g.
        ``click(100, 200, "shift")`` to extend a selection.

        ``count=4`` presses the button four times (1 to 10), paced as a
        double-click is. A macOS computer ignores ``count`` and clicks once,
        without an error: use :meth:`double_click` or :meth:`triple_click`
        there. ``context=True`` returns the desktop's windows as they stand
        just after the click — see :class:`InputContext` — which saves listing
        them separately; without it this returns ``None``. Every other input
        action but :meth:`cursor_position` takes ``context`` too.
        """
        return self._click("left_click", x, y, modifiers, count, context)

    def right_click(
        self,
        x: int | None = None,
        y: int | None = None,
        *modifiers: str,
        count: int | None = None,
        context: bool = False,
    ) -> InputContext | None:
        """A right click. Takes ``count`` and ``context`` as :meth:`click` does.

        A macOS computer ignores ``count`` and clicks once.
        """
        return self._click("right_click", x, y, modifiers, count, context)

    def middle_click(
        self,
        x: int | None = None,
        y: int | None = None,
        *modifiers: str,
        count: int | None = None,
        context: bool = False,
    ) -> InputContext | None:
        """A middle click. Takes ``count`` and ``context`` as :meth:`click` does.

        A macOS computer ignores ``count`` and clicks once.
        """
        return self._click("middle_click", x, y, modifiers, count, context)

    def double_click(
        self, x: int | None = None, y: int | None = None, *modifiers: str, context: bool = False
    ) -> InputContext | None:
        """Two clicks. Takes ``context`` as :meth:`click` does."""
        return self._click("double_click", x, y, modifiers, None, context)

    def triple_click(
        self, x: int | None = None, y: int | None = None, *modifiers: str, context: bool = False
    ) -> InputContext | None:
        """Three clicks, which is how most editors select a whole line.

        Takes ``context`` as :meth:`click` does.
        """
        return self._click("triple_click", x, y, modifiers, None, context)

    def drag(
        self,
        to_x: int,
        to_y: int,
        *,
        from_x: int | None = None,
        from_y: int | None = None,
        modifiers: tuple[str, ...] = (),
        context: bool = False,
    ) -> InputContext | None:
        """Press, move, release — one gesture.

        The pointer passes through intermediate positions, which is what makes
        this a drag rather than two clicks: text selection, canvas tools and
        drag-and-drop all watch for the motion between the ends.

        Without ``from_x``/``from_y`` the drag starts wherever the pointer is.
        That is refused if nothing has moved it yet, rather than guessing at an
        origin and selecting the wrong thing.

        ``modifiers`` are held down for the whole drag, e.g.
        ``drag(400, 300, from_x=100, from_y=200, modifiers=("shift",))`` to
        extend a selection. They are pressed before the pointer moves and
        released after the button. Give a tuple of key names: a single string
        such as ``"shift"`` is refused with ``ValueError``. Takes ``context``
        as :meth:`click` does.
        """
        params = _api.input_params(context)
        return self._acted(_api.drag_body(from_x, from_y, to_x, to_y, modifiers), params)

    def mouse_down(
        self, x: int | None = None, y: int | None = None, *, context: bool = False
    ) -> InputContext | None:
        """Press the left button and leave it down.

        Pair with :meth:`mouse_up`. Between the two the desktop is mid-gesture,
        so a call that raises in between leaves the button held — wrap them in
        ``try``/``finally`` if that matters. Takes ``context`` as :meth:`click`
        does.
        """
        params = _api.input_params(context)
        return self._acted(_api.button_body("left_mouse_down", x, y), params)

    def mouse_up(
        self, x: int | None = None, y: int | None = None, *, context: bool = False
    ) -> InputContext | None:
        """Release the left button. Takes ``context`` as :meth:`click` does."""
        params = _api.input_params(context)
        return self._acted(_api.button_body("left_mouse_up", x, y), params)

    def scroll(
        self,
        x: int | None = None,
        y: int | None = None,
        *,
        direction: str = "down",
        amount: int = 3,
        modifiers: tuple[str, ...] = (),
        context: bool = False,
    ) -> InputContext | None:
        """Scroll the wheel, first moving to ``(x, y)`` when a point is given.

        With no coordinate it scrolls whatever is under the pointer, which is
        what a bare ``scroll()`` has always meant.

        On a macOS computer that is where the API last put the pointer, not where
        a person has since moved it on the desktop. While the cursor position is
        not known, as on a new computer, a scroll without a coordinate is refused
        with a 400 (``code`` ``"invalid_input"``): give one, or :meth:`move`
        first. The refusal comes when the action runs, so a suspended computer
        has been resumed first.

        ``direction`` is up, down, left or right. Horizontal scrolling needs a
        hypervisor running QEMU 7.1 or newer; an older one refuses it by name
        rather than scrolling the wrong way.

        ``modifiers`` are held down for the scroll, e.g. ``modifiers=("ctrl",)``.
        Give a tuple of key names: a single string such as ``"ctrl"`` is
        refused with ``ValueError``. Takes ``context`` as :meth:`click` does.
        """
        params = _api.input_params(context)
        return self._acted(_api.scroll_body(x, y, direction, amount, modifiers), params)

    @overload
    def type(self, text: str, *, context: Literal[False] = ...) -> str | None: ...

    @overload
    def type(self, text: str, *, context: Literal[True]) -> TypeResult: ...

    @overload
    def type(self, text: str, *, context: bool) -> str | TypeResult | None: ...

    def type(self, text: str, *, context: bool = False) -> str | TypeResult | None:
        """Type text as keystrokes, and say how it was typed.

        Plain ASCII is typed as US-layout key events. Text with any other
        character — accents, CJK, emoji — is typed whole, in order, by a guest
        helper using GTK Unicode composition, which works in supported GTK3
        applications (Chromium, the Xfce terminal) on Linux X11 and is refused
        elsewhere. At most 400 characters; bare CR and other control characters
        are refused. The platform checks all of this before it resumes a
        suspended computer or presses anything.

        Returns the platform's ``mechanism``: ``"physical"``, ``"unicode"`` or
        ``"mixed"``, always ``"vnc"`` on a macOS computer, or ``None`` from a
        platform that does not report one. Delivery is not acceptance: check
        the target received the exact text. For fast insertion of long or
        non-ASCII text on Linux and Windows, :meth:`paste` is the better tool.

        On a macOS computer only printable ASCII, newlines and tabs can be
        typed: any other character refuses the whole request with a 400 before
        anything is typed. :meth:`paste` is not available there either, so
        split long text over several calls.

        A Unicode request can take over a minute, so the request is given that
        long. A failure or a lost response part way through can leave partial
        text: look before typing again, and never replay one blind.

        ``context=True`` returns a :class:`TypeResult` instead, carrying the
        ``mechanism`` and the desktop just after the typing — see :meth:`click`.
        """
        params = _api.input_params(context)
        body = _api.type_body(text)
        timeout = None if body["text"].isascii() else UNICODE_TYPE_TIMEOUT
        data = self._input(body, timeout=timeout, params=params)
        if params:
            return TypeResult(mechanism=_mechanism(data), context=_input_context(data))
        return _mechanism(data)

    def paste(
        self, text: str, *, shift: bool = False, context: bool = False
    ) -> InputContext | None:
        """Put ``text`` on the desktop clipboard and press Ctrl+V.

        The fast way to insert text, Unicode included: 1 to 8192 bytes of UTF-8,
        no NUL. ``shift=True`` presses Ctrl+Shift+V, which terminals want.
        It writes the clipboard as :meth:`set_clipboard` does, so it has the same
        needs: a Linux guest without its desktop's clipboard tool refuses it,
        and a Windows guest is served through the signed-in desktop session
        (see :meth:`clipboard` for its two 409s).

        A macOS computer does not support this: it is refused with an
        :class:`~mandala_computer.APIError` (``status`` 422, ``reason``
        ``unsupported_on_macos``) and nothing is pasted. Sending it again does
        not help. Use :meth:`type` there, which takes ASCII only.

        The clipboard is replaced and left that way. Success means the write and
        the shortcut were delivered, not that the application inserted the
        text — a paste-disabled field ignores it. An interrupted request can
        still have pasted: look before sending it again, and do not fall back to
        :meth:`type` without looking. Takes ``context`` as :meth:`click` does.
        """
        params = _api.input_params(context)
        return self._acted(_api.paste_body(text, shift), params)

    def key(self, *keys: str, context: bool = False) -> InputContext | None:
        """Press a chord, e.g. ``key("ctrl", "c")`` or ``key("Return")``.

        Both this SDK's names and X11 keysyms are accepted, so the spellings a
        computer-use model produces — ``Page_Down``, ``BackSpace``, ``period`` —
        work without translation. An unknown key raises and names itself rather
        than being silently dropped from the chord. Takes ``context`` as
        :meth:`click` does.
        """
        params = _api.input_params(context)
        return self._acted(_api.key_body(keys), params)

    def hold_key(self, *keys: str, seconds: float, context: bool = False) -> InputContext | None:
        """Hold a chord down for ``seconds``, then release it.

        For the keys that mean something while held rather than when tapped — an
        arrow key that repeats, a modifier that changes what a UI shows. Takes
        ``context`` as :meth:`click` does, read after the chord is released.

        ``seconds`` is above 0 and at most 30, or at most 10 on a macOS
        computer. More than 30 raises ``ValueError`` before anything is sent; a
        hold of more than 10 seconds on a macOS computer is refused by the API
        with a 400, and no key is pressed.
        """
        params = _api.input_params(context)
        body = _api.hold_key_body(keys, seconds)
        return self._acted(body, params, timeout=seconds + DEADLINE_SLACK)

    def wait(self, seconds: float, *, context: bool = False) -> InputContext | None:
        """Pause, inside the platform, without holding this computer's monitor.

        Sleeping locally does the same thing for a script. This exists because a
        computer-use model emits ``wait`` as an action, and because it does not
        block the screenshot polls of anything else watching the desktop. Takes
        ``context`` as :meth:`click` does, read when the pause ends — the way to
        see what a slow action has opened by then.
        """
        params = _api.input_params(context)
        body = _api.wait_body(seconds)
        return self._acted(body, params, timeout=seconds + DEADLINE_SLACK)

    def input_batch(
        self,
        actions: Sequence[OpenAIComputerAction | OpenAIActionObject],
        *,
        context: bool = False,
        screenshot: bool | InputBatchScreenshot = False,
    ) -> InputBatchResult:
        """Run a batch of OpenAI computer actions, in order, as one request.

        What an OpenAI ``computer_call`` hands you, forwarded without
        translation: 1 to 32 actions in OpenAI's own vocabulary — ``click``,
        ``double_click``, ``move``, ``drag``, ``scroll``, ``keypress``,
        ``type``, ``wait`` and ``screenshot``. Each is a mapping such as
        ``{"type": "click", "x": 640, "y": 400, "button": "left"}``, or the
        ``openai`` package's own action object, taken as it is::

            done = c.input_batch(call.actions)
            print(f"{done.completed} actions")

        The whole batch is checked first, here for shape and then by the
        platform for its budgets, before a suspended computer is woken or
        anything is sent, and it runs on one input lane so no other API input
        interleaves. ``screenshot`` is a marker answered with ``ok`` (except on
        macOS, below): read the picture with :meth:`screenshot` afterwards.
        ``context=True`` adds the desktop after the batch, as :meth:`click`
        does.

        **Acting and looking in one call.** ``screenshot=True`` answers with
        the screen after the batch as ``result.screenshot`` (a
        :class:`~mandala_computer.ScreenshotInfo`): a fresh capture taken
        700 ms after the last action, so a loop that acts and then looks makes
        one request instead of two. A mapping shapes it as :meth:`screenshot`
        does — ``width``, ``scale``, ``format``, ``quality`` — and
        ``settle_ms`` (0 to 5000) changes the wait::

            done = c.input_batch(call.actions, screenshot={"settle_ms": 500, "scale": 0.5})
            png = done.screenshot.data if done.screenshot else None

        A batch that stops part-way carries its picture too, on
        ``InputBatchError.result.screenshot``. When the picture cannot be taken
        the batch is still answered, with ``screenshot_error`` saying why. It
        costs the account's rate limit what the batch and a screenshot cost
        apart. A macOS computer answers only the full-size PNG: a shape there
        is refused with a :class:`~mandala_computer.ConflictError` before
        anything runs.

        **On a macOS computer** remove ``screenshot`` actions before sending:
        one stops the batch there with an
        :class:`~mandala_computer.InputBatchError` (status 400) after the
        actions before it ran, and a suspended computer has been resumed by
        then. A ``wait_for`` check, a ``back`` or ``forward`` button, text that
        is not ASCII, or a coordinate or scroll distance that is not a whole
        number (outside a ``drag`` path) refuses the whole batch before
        anything runs. Coordinates outside the screen are not clamped there:
        they stop the batch when that action runs, after the earlier ones were
        applied.

        A batch may also hold checks (not on a macOS computer), which are this
        platform's rather than OpenAI's:
        ``{"type": "wait_for", "until": "screen_changed"}`` holds the batch
        until the screen differs from just before the previous action,
        ``"screen_stable"`` until it stops changing, and ``"window_title"``
        until the focused window's title contains ``contains`` (see
        :class:`~mandala_computer.InputWaitFor`). A passed check's result
        carries :attr:`~mandala_computer.InputBatchActionResult.waited_ms`. A
        check that fails stops the batch there, as
        :class:`~mandala_computer.InputBatchError` with status 400 whose
        ``result.error`` names the condition. That 400 is not final: look at a
        fresh screenshot and decide. Checks are only for batches, and a batch's
        check timeouts and waits together are at most 60 seconds.

        A batch REFUSED before any action ran — a malformed one, a computer
        that is not running, the input lane busy — raises the ordinary error
        for its status, and nothing happened. The exception is a 503
        (:class:`~mandala_computer.UnavailableError`): the platform also
        answers 503, in that same ordinary shape, when the batch was sent and
        its answer was lost, so a 503 may mean the batch ran, in whole or in
        part. Never resend it blindly; look at a fresh screenshot first.
        :func:`~mandala_computer.is_transient` answers ``False`` for it. One
        whose answer could not be
        read at all (interrupted, empty, a proxy's page) keeps its status's
        class but is not known to have run nothing, so
        :func:`~mandala_computer.is_transient` answers ``False`` for it too. A
        batch that STOPPED PART-WAY
        raises :class:`~mandala_computer.InputBatchError`: ``result.completed``
        actions ran, and the one at ``result.failed_index`` may have partly
        applied. **Never send the same batch again automatically** — that
        repeats what already ran. Look at a fresh screenshot first;
        :func:`~mandala_computer.is_transient` answers ``False`` for it.

        Sent with a deadline of at least 108 seconds, whatever the client's
        default: the platform's proxy allows the batch 93.
        """
        params = _api.input_batch_params(context, screenshot)
        asked = bool(_api.input_params(context))
        body = _api.input_batch_body(actions)
        path = _api.computer_action(self.id, "input")
        where = f"POST {path}"
        # The settle and the capture come on top of the batch's own allowance.
        timeout = INPUT_BATCH_TIMEOUT + (
            INPUT_BATCH_SCREENSHOT_EXTRA if params and "screenshot" in params else 0
        )
        try:
            data = self._t.json_object("POST", path, json=body, params=params, timeout=timeout)
        except APIError as exc:
            error = _input_batch_refusal(exc, where)
            if error is exc:
                raise
            raise error from None
        return _input_batch_outcome(data, len(body), where, asked)

    def cursor_position(self) -> tuple[int, int] | None:
        """Where the pointer is, or ``None`` if nothing has placed it yet.

        This is where the *platform* last put the pointer. The virtual pointing
        device accepts coordinates and reports none back, so there is nothing to
        read from the guest: after a fresh boot, before anything has moved it,
        the honest answer is that nobody knows — hence ``None`` rather than a
        confident ``(0, 0)``.
        """
        return _cursor(self._input(_api.cursor_body()))

    def exec(
        self,
        command: str,
        timeout: int = 30,
        *,
        desktop: bool = False,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        retain_output: bool | RetainOutputOptions = False,
    ) -> ExecResult:
        """Run a shell command inside the guest.

        Uses the guest's native shell — bash on Linux, cmd.exe on Windows. A
        non-zero exit is returned, not raised; check :attr:`ExecResult.ok`.

        ``retain_output=True`` (or a finite :class:`RetainOutputOptions` object)
        explicitly retains the completed response. Missing/False keeps the
        original behavior. A valid ``result_id`` confirms a committed version;
        its absence is unconfirmed retention, never a reason to replay work.

        By default the command runs in the system context: as ``root`` on Linux,
        with no display attached. Pass ``desktop=True`` to run it in the logged-in
        desktop session instead — as the desktop user, with ``DISPLAY``, ``HOME``
        and ``XAUTHORITY`` set — which is what anything with a window needs.

        A GUI program does not exit on its own, so launch it detached or the call
        blocks until ``timeout`` ends the wait, while the program may keep running::

            c.exec("nohup firefox-esr https://example.com >/dev/null 2>&1 &", desktop=True)

        The browser's name depends on the image (the Omarchy one has
        ``chromium`` and no Firefox); call :meth:`open` and let the SDK pick
        the one installed and write that line.

        ``cwd`` is an absolute path inside the guest and ``env`` is extra
        environment for this command alone. On a Linux computer, a command
        slower than a few seconds wants :meth:`start_exec` instead: hitting
        ``timeout`` means this call stopped waiting, not that the work was
        destroyed, and the output and the exit code are lost with the request.

        ``timeout`` must be a whole number of seconds from 1 through 600.
        Invalid values raise ``ValueError`` before sending a request; the
        platform also rejects waits above 600 seconds before execution.

        ``command`` is at most 65536 bytes (64 KiB) of UTF-8 on a Linux or
        Windows computer; a longer one is an
        :class:`~mandala_computer.APIError` (400) naming the limit, answered
        before a suspended computer is resumed. The guest's shell is handed the
        command with the names of your ``env`` entries, so very long ``env``
        names can push a command near the limit over it. On Windows the command
        runs through ``cmd.exe``, whose own limit of 8191 characters per command
        line applies first: a longer one passes this check and fails in the
        guest.
        A Windows command must also be a single line: one with a line break
        followed by more text is refused with a 400 and nothing runs. Join
        commands with ``&`` or ``&&``, or upload a batch file and run it. One
        that contains ``"``, ends in a backslash or is sent with ``env`` takes
        several seconds longer, typically 4 to 10.

        A foreground request sends nothing until the command ends or ``timeout``
        runs out, so a proxy between you and the platform may give up sooner,
        raised as :class:`~mandala_computer.GatewayTimeoutError`. The command can
        survive an abandoned request, so the next call may report the guest
        agent as busy. On a Linux computer, use :meth:`start_exec` and poll its
        handle for anything that may take more than a minute or two, or to
        retain its output and exit code.
        """
        return self._exec(
            command,
            timeout,
            desktop=desktop,
            cwd=cwd,
            env=env,
            retain_output=retain_output,
        )

    def _exec(
        self,
        command: str,
        timeout: int,
        *,
        desktop: bool = False,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        retain_output: bool | RetainOutputOptions = False,
        timeout_cap: float | None = None,
    ) -> ExecResult:
        """The exec request, with an optional per-phase cap for readiness probes."""
        path = _api.computer_action(self.id, "exec")
        response = self._t.request(
            "POST",
            path,
            json=_api.exec_body(
                command, timeout, desktop, cwd=cwd, env=env, retain_output=retain_output
            ),
            timeout=timeout + DEADLINE_SLACK,
            timeout_cap=timeout_cap,
            # Legacy/default calls retain the injected client's redirect policy.
            # Explicit capture still refuses redirects and never replays a POST.
            follow_redirects=None if retain_output is False else False,
        )
        result = replace(
            ExecResult.from_api(_retained_exec_object(response, path)),
            retained_output=retained_output(response),
            retained_output_reason=retained_output_reason(response),
        )
        if response.status_code != 200:
            return result
        return replace(
            result,
            result_id=_optional_result_id(
                result.raw, result.stdout, result.stderr, result.output_unreadable
            ),
        )

    def start_exec(
        self,
        command: str,
        *,
        desktop: bool = False,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> BackgroundCommand:
        """Start a command that outlives the request, and return a handle to it.

        For builds, installers, test suites and servers — anything slower than
        the request it would otherwise be waiting inside. Strictly better than
        backgrounding with ``&`` in :meth:`exec`, which throws away both the exit
        code and the output::

            job = c.start_exec("apt-get install -y build-essential")
            while True:
                status = job.poll()
                if status.output_unreadable:
                    raise RuntimeError("output was lost — this read consumed it")
                sys.stdout.buffer.write(status.stdout)
                if status.drained:
                    break
                if not status.more:
                    time.sleep(2)

        BYTES rather than :attr:`~mandala_computer.ExecStatus.stdout_text`, and
        that is not a style preference. A poll is cut at 1 MiB on a BYTE offset,
        so a multi-byte character lands across two reads — the exact corruption
        the base64 wire format exists to stop — and decoding each chunk on its
        own puts it straight back as two ``U+FFFD``. The bytes join; the text
        does not. Anything assembling a log wants ``log += status.stdout`` and
        one ``decode`` at the end. ``stdout_text`` is for a whole small output.

        :attr:`~mandala_computer.ExecStatus.output_unreadable` is checked
        because this read is consuming: a chunk this client could not decode has
        already advanced the daemon's cursor, and everything else about that
        status says a command that printed nothing.

        Legacy poll/kill address the guest pid. It survives this process — a later session
        can rebuild one with :meth:`background_command` — but not a restart of
        the computer, and only commands this API started can be read back.
        Newer servers also provide :attr:`BackgroundCommand.execution_id` for
        identity-bound :meth:`execution` and :meth:`execution_output` reads.

        A running background command keeps the computer awake for its first
        hour: the idle sweep leaves it alone and the host does not suspend it
        to make room for another computer. After that hour a computer held awake
        only by background commands takes one of the plan's never-suspend slots
        (the same ones ``idle_suspend_min=0`` uses, counted per host). Past the
        plan's limit it is treated like any other computer: suspended once
        nobody has used it for its idle window, or to make room for another
        computer. The command is not killed, but it makes no progress until the
        computer resumes.
        Pin the computer (:meth:`set_idle_suspend` with ``0``, within your plan)
        for a job that runs longer than an hour.

        ``command`` is at most 65536 bytes (64 KiB) of UTF-8; a longer one is an
        :class:`~mandala_computer.APIError` (400) naming the limit, answered
        before a suspended computer is resumed. The guest's shell is handed the
        command with the names of your ``env`` entries, so very long ``env``
        names can push a command near the limit over it.

        Linux computers only. A Windows computer refuses it with a 400
        (``reason`` ``unsupported``) and a macOS one with a 409 (``reason``
        ``unsupported_on_macos``); there, use :meth:`exec` with a ``timeout``
        that covers the work.
        """
        data = self._t.json_object(
            "POST",
            _api.computer_action(self.id, "exec"),
            json=_api.exec_body(command, 0, desktop, background=True, cwd=cwd, env=env),
        )
        _require_background_pid(data)
        return BackgroundCommand(self._t, self.id, data)

    def background_command(self, pid: int) -> BackgroundCommand:
        """A handle onto a command :meth:`start_exec` started earlier.

        For picking up a pid carried across a process boundary — a job id in a
        queue, a build started by the run before this one. Makes no request, so
        it does not verify the pid: the first :meth:`BackgroundCommand.poll`
        raises :class:`~mandala_computer.NotFoundError` if the daemon has no
        such handle.

        Existence is what is not verified. The pid itself still has to be a
        positive integer: ``True`` is an ``int`` subclass and would address
        ``exec/1``, and ``None`` would be a ``TypeError`` from ``int()`` rather
        than a sentence about the pid.
        """
        return BackgroundCommand(self._t, self.id, {"pid": _api.guest_pid(pid)})

    def execution(self, execution_id: str) -> ExecutionMetadata:
        """Read one execution's last observed metadata without guest I/O.

        The canonical ID comes from a background start, never a PID lookup.
        This makes one request by default; opt-in safe GET retries may repeat it.
        It never resumes or replays work.
        Malformed or mismatched evidence raises :class:`~mandala_computer.MandalaError`.

        A command already running when the service on the computer's host
        restarted answers with ``output_unavailable`` set, and for a few seconds
        after the restart raises :class:`~mandala_computer.ConflictError` with
        ``reason == "contention"``, which ``is_transient()`` calls worth
        retrying. A ``ConflictError`` with no ``reason`` is final.
        """
        identity = _api.execution_id(execution_id)
        computer_id = self.id
        data = self._t.json_object("GET", _api.execution(computer_id, identity))
        return decode_metadata(data, execution_id=identity, computer_id=computer_id)

    def execution_output(
        self,
        execution_id: str,
        *,
        stdout_offset: int,
        stderr_offset: int,
        limit: int = _api.EXECUTION_READ_DEFAULT,
    ) -> ExecutionOutput:
        """Read volatile guest output at this reader's independent byte positions.

        Both offsets are required; each stream is limited separately. Send the
        returned offsets on this reader's next call. Empty bytes and false
        ``more`` flags mean current EOF, not completion. Wrapper diagnostics
        repeat separately from guest stderr and do not consume legacy output.

        This performs guest I/O and belongs only in an explicit output flow.
        It makes one request by default; opt-in safe GET retries reuse the offsets.
        It never resumes, tails, or falls back to PID polling. Invalid
        arguments raise ``ValueError`` before I/O; malformed response evidence
        raises :class:`~mandala_computer.MandalaError` without moving a cursor.

        Output lost to a restart of the service on the computer's host raises a
        final :class:`~mandala_computer.ConflictError` with
        ``code == "output_unavailable"``; no retry changes it.
        """
        identity = _api.execution_id(execution_id)
        params = _api.execution_output_params(stdout_offset, stderr_offset, limit)
        data = self._t.json_object("GET", _api.execution_output(self.id, identity), params=params)
        return decode_output(data, execution_id=identity, **params)

    def retain_execution_output(
        self,
        execution_id: str,
        *,
        max_bytes_per_stream: int | None = None,
        retention_seconds: int | None = None,
    ) -> RetainedResult:
        """Explicitly capture a new immutable version of existing guest output.

        ``expires_at`` is the latest it is kept; it can be removed sooner when
        the shared store is full.

        One POST, no retry. A lost/invalid response leaves publication unconfirmed.
        The 90-second allowance widens read/write phases, not total elapsed time.
        """
        identity = _api.execution_id(execution_id)
        computer_id = self.id
        options = _api.retained_options(max_bytes_per_stream, retention_seconds)
        data = self._t.bounded_json_object(
            "POST",
            _api.execution(computer_id, identity) + "/retained-output",
            json=options,
            max_bytes=8192,
            status=201,
            timeout=90.0,
        )
        return decode_result(data, computer_id=computer_id, execution_id=identity)

    def result(self, result_id: str) -> RetainedResult:
        """Read finite retained metadata once, without guest I/O."""
        identity = _api.result_id(result_id)
        computer_id = self.id
        data = self._t.bounded_json_object(
            "GET", _api.retained_result(computer_id, identity), max_bytes=8192
        )
        return decode_result(data, computer_id=computer_id, result_id=identity)

    def result_output(
        self, result_id: str, *, stream: ResultStream, offset: int, limit: int = 65536
    ) -> ResultOutput:
        """Read one immutable byte page. EOF is for this retained prefix only.

        No implicit metadata read or shared cursor. Synchronous diagnostic is
        unavailable (409), never synthesized as empty successful output.
        """
        identity = _api.result_id(result_id)
        params = _api.result_output_params(stream, offset, limit)
        data, headers = self._t.bounded_binary(
            "GET",
            _api.retained_result(self.id, identity) + "/output",
            params=params,
            max_bytes=params["limit"],
        )
        return decode_result_output(data, headers, result_id=identity, **params)

    def results(self) -> RetainedResultListing:
        """This computer's published, unexpired retained results, oldest
        first, with how full the computer's and the account's retained quotas
        are. The way to find result ids to delete with :meth:`delete_result`
        once a full quota refuses a capture (a ``409``
        ``result_quota_exhausted``, which clears when objects expire or are
        deleted or, just after a failed capture or publish, by itself within a
        few seconds).

        Complete in one answer; no guest calls. A workspace-scoped credential
        sees only results recorded in its workspace. An account-wide one also
        sees results recorded before the computer moved workspace, each with
        the workspace it was recorded in: nobody may read those, and only an
        account owner may delete them. Captures in progress, captures and
        publishes that just failed, and deleted or expired objects awaiting
        cleanup are not listed but are charged in
        :attr:`~mandala_computer.RetainedResultListing.usage`. Cleanup usually
        takes seconds after a delete or a failure and about a minute after
        expiry, so when ``usage`` still counts one of those, wait a few seconds
        and send the capture again rather than deleting more. A host outage is
        an :class:`~mandala_computer.UnavailableError`, never an empty list.
        """
        data = self._t.bounded_json_object(
            "GET", _api.retained_results(self.id), max_bytes=_api.RETAINED_LISTING_MAX_BYTES
        )
        return decode_result_listing(data)

    def artifacts(self) -> ArtifactListing:
        """This computer's published, unexpired artifacts, oldest first, with
        how full the computer's and the account's retained quotas are: the way
        to find artifact ids to delete with :meth:`delete_artifact` once a full
        quota refuses a publication.

        Scoped and complete as :meth:`results` is; artifacts in progress, just
        failed, or deleted or expired and awaiting cleanup are charged in
        :attr:`~mandala_computer.ArtifactListing.usage` but not listed, and
        usually clear as described there.
        """
        data = self._t.bounded_json_object(
            "GET", _api.artifacts(self.id), max_bytes=_api.RETAINED_LISTING_MAX_BYTES
        )
        return decode_artifact_listing(data)

    def delete_result(self, result_id: str) -> None:
        """Delete one retained version. Repeated deletion remains a 404 error."""
        path = _api.retained_result(self.id, result_id)
        self._t.bounded_binary("DELETE", path, max_bytes=0, status=204, media=None, exact_bytes=0)

    def publish_artifact(
        self,
        path: str,
        *,
        expected_size: int,
        expected_sha256: str,
        execution_id: str | None = None,
        max_bytes: int | None = None,
        retention_seconds: int | None = None,
    ) -> Artifact:
        """Explicitly publish the exact guest file nominated by size and hash.

        ``expires_at`` is the latest it is kept; it can be removed sooner when
        the shared store is full.

        Does not discover, stat or hash guest files. One POST, never retried;
        a lost response does not establish whether publication committed.
        """
        body = _api.artifact_body(
            path,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
            association=execution_id,
            max_bytes=max_bytes,
            retention_seconds=retention_seconds,
        )
        computer_id = self.id
        data = self._t.bounded_json_object(
            "POST", _api.artifacts(computer_id), json=body, max_bytes=4096, status=201, timeout=90.0
        )
        return verify_nomination(decode_artifact(data, computer_id=computer_id), body)

    def artifact(self, artifact_id: str) -> Artifact:
        """Read one artifact's finite metadata without guest I/O."""
        identity = _api.artifact_id(artifact_id)
        computer_id = self.id
        data = self._t.bounded_json_object(
            "GET", _api.artifact(computer_id, identity), max_bytes=4096
        )
        return decode_artifact(data, computer_id=computer_id, artifact_id=identity)

    def download_artifact(self, artifact_id: str, *, max_bytes: int = 8388608) -> bytes:
        """Return the complete retained artifact after exact size/hash verification.

        One metadata GET and one whole download, without Range or resume.

        Opt-in transport retries may repeat an interrupted read from the beginning.
        max_bytes is an independent download cap (1..64 MiB, default 8 MiB),
        not a capture option. Phase timeouts are not total wall-clock deadlines.
        """
        identity = _api.artifact_id(artifact_id)
        maximum = _api.bounded_integer(max_bytes, "download max_bytes", 1, _api.ARTIFACT_MAX_BYTES)
        computer_id = self.id
        path = _api.artifact(computer_id, identity)
        data = self._t.bounded_json_object("GET", path, max_bytes=4096)
        artifact = decode_artifact(data, computer_id=computer_id, artifact_id=identity)
        if artifact.size > maximum:
            raise MandalaError(
                "artifact size exceeds the download max_bytes; no download was started"
            )
        content, _ = self._t.bounded_binary(
            "GET",
            path + "/download",
            max_bytes=artifact.size,
            exact_bytes=artifact.size,
            timeout=90.0,
        )
        return verify_download(artifact, content)

    def delete_artifact(self, artifact_id: str) -> None:
        """Delete one artifact. Repeated deletion remains a 404 error."""
        path = _api.artifact(self.id, artifact_id)
        self._t.bounded_binary("DELETE", path, max_bytes=0, status=204, media=None, exact_bytes=0)

    def open(self, url: str, *, timeout: int = 30) -> ExecResult:
        """Open a URL in the guest's browser, on the screen::

            c.open("https://example.com")

        Sugar over :meth:`exec` with ``desktop=True``: it picks the browser the
        image has installed — ``firefox-esr``, then ``firefox``, then
        ``chromium``, since the images do not share one — quotes the URL, and
        detaches the launch so the call returns in well under a second instead
        of blocking until ``timeout``.

        Raises :class:`~mandala_computer.MandalaError` when no browser was
        started — an image with none of the three (the command exits 127 and
        the message says so), or any other non-zero exit — and when the wait
        timed out, since then whether one started is unknown. A result that
        comes back describes the *launch*, not the page — the browser was
        started, not that the URL resolved or that the browser stayed up. Take a
        :meth:`screenshot` to see what actually loaded.

        Raises ``ValueError`` for an empty URL or one starting with ``-``, which
        a browser would read as a flag rather than an address. On Windows and
        macOS the API rejects it, the same as any ``desktop=True`` exec.
        """
        return _open_outcome(self.exec(_api.open_url_command(url), timeout, desktop=True))

    # --- files ----------------------------------------------------------

    def read_file(self, path: str, *, no_wake: bool = False) -> bytes:
        """Read one file out of the guest, as bytes.

        ``path`` is absolute, inside the guest — there is no shell and no
        working directory behind this, so a relative path is refused before the
        request is made. Works while the computer is running or suspended
        (a transfer resumes a suspended computer, like any other use, and a
        resume consumes running capacity). ``no_wake=True`` requires a running computer
        instead: one that is not is refused with a
        :class:`~mandala_computer.ComputerNotRunningError` rather than resumed.

        A macOS computer has no file transfer: this raises a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``unsupported_on_macos``, which never clears. Use :meth:`exec` there.

        The whole file crosses in one request, so a file past the 64 MiB that
        one request moves raises :class:`~mandala_computer.FileTooLargeError`.
        That is a limit on the request rather than on the file:
        :meth:`download_file` fetches one of any size by asking for it a window
        at a time, and :meth:`read_file_part` is the single window underneath.
        One read may take at most ten minutes; on a slow link use
        :meth:`download_file` with a smaller ``part_size``.
        """
        try:
            return self._t.binary(
                "GET",
                _api.files(self.id),
                params=_api.files_params(path, no_wake),
                timeout=FILE_TIMEOUT,
                accept="application/octet-stream",
                content_types=("application/octet-stream",),
            )
        except ConflictError as err:
            if not no_wake or _no_wake_refusal(err) is err:
                raise
            raise _no_wake_refusal(err) from None

    def read_text_file(self, path: str, *, no_wake: bool = False) -> str:
        """:meth:`read_file`, decoded as UTF-8, for a file you know is text.

        ``errors="replace"``, so this never raises on a file that turns out not
        to be text — the same bargain :attr:`~mandala_computer.ExecResult.stdout_text`
        makes, and for the same reason. The lossy reading is fine where the
        caller asked for text and the bytes are one call away; what was not fine
        was a wire format doing it before anything reached this SDK, with no way
        back (OPL-4544).

        ``read_file`` stays the primitive and stays bytes. A guest file is not
        promised to be text, and a ``str`` return as the only option would put
        U+FFFD rewriting at the SDK boundary for every caller — including the
        ones reading a tarball. This is the convenience on top, not a
        replacement: reach for it for a config file, a log, a ``/proc`` entry,
        and for anything whose type you are not sure of read the bytes and
        decide yourself.

        Every limit :meth:`read_file` has, this has: the whole file crosses in
        one request, so past 64 MiB it raises
        :class:`~mandala_computer.FileTooLargeError` and
        :meth:`download_file` is what fetches one of any size.
        """
        return self.read_file(path, no_wake=no_wake).decode("utf-8", "replace")

    def read_file_part(
        self,
        path: str,
        *,
        offset: int = 0,
        length: int | None = None,
        no_wake: bool = False,
    ) -> FilePart:
        """Read one window of a guest file, and where that window sits in it.

        The way anything larger than 64 MiB comes off a computer at all. The
        ceiling is on what one request moves, so applying it to a *window*
        leaves the file behind it any size you like::

            head = c.read_file_part("/home/user/out.tar", length=512)
            tail = c.read_file_part("/var/log/build.log", offset=-4096)

        Refused on a macOS computer, as :meth:`read_file` is.

        ``offset`` counts from the start of the file, or from its end when it is
        negative — the reading Python gives an index, and the one the ``Range``
        header's own tail form has. ``length`` is how many bytes to ask for, and
        ``None`` means to the end of the file. A tail takes no ``length``: it is
        already anchored at both the end it starts from and the end it stops at.

        **Asking for more than one request moves is not an error, and you may
        get fewer bytes than you asked for.** The platform trims the window
        instead of refusing it, precisely because a caller cannot know the
        ceiling before asking — so the returned
        :class:`~mandala_computer.FilePart` is the authority on what came back
        and where to ask from next, never the numbers passed in. Which end gets
        trimmed follows the end you anchored: a window counted from the start
        keeps its start, and a tail keeps its end, so an over-long tail is still
        the tail of the file rather than the middle of it.

        Raises :class:`~mandala_computer.RangeNotSatisfiableError` for a window
        naming no byte the file has — past the end, or any window at all of an
        empty file — carrying the file's real length so the next ask does not
        have to guess.

        :meth:`download_file` is this in a loop, and is what a whole large file
        wants. One window may take at most ten minutes: ask for smaller ones on
        a slow link. ``no_wake`` is :meth:`read_file`'s.
        """
        try:
            data, at, total, partial = self._t.binary_part(
                "GET",
                _api.files(self.id),
                params=_api.files_params(path, no_wake),
                headers=_api.files_range(offset, length),
                timeout=FILE_TIMEOUT,
                accept="application/octet-stream",
                content_types=("application/octet-stream",),
            )
        except ConflictError as err:
            if not no_wake or _no_wake_refusal(err) is err:
                raise
            raise _no_wake_refusal(err) from None
        return FilePart(data=data, offset=at, total=total, partial=partial)

    def download_file(
        self,
        path: str,
        dest: str | os.PathLike[str] | IO[bytes],
        *,
        part_size: int = FILE_PART_SIZE,
        no_wake: bool = False,
    ) -> int:
        """Fetch a whole guest file of any size, a window at a time::

            c.download_file("/home/user/out.tar", "out.tar")

        Refused on a macOS computer, as :meth:`read_file` is.

        Returns how many bytes were written. ``dest`` is a path to write, or an
        already-open binary file — a path is opened and closed here, a handle is
        written to and left as it was found. A path is not opened until the
        first window has arrived, so a download that is refused outright leaves
        nothing behind on this side.

        This is :meth:`read_file_part` in the loop its ``Content-Range`` is
        designed for, which is what makes it, and not :meth:`read_file`, the way
        to move a large file. Nothing is held in memory but one part, so
        ``part_size`` is the memory cost and also what a mid-transfer failure
        costs: a part that dies is re-fetched from its start. Asking for more
        than the platform moves in one request is allowed and simply gets
        trimmed, so the ceiling is not something this has to know.

        A file that **grows** while it is being read is followed: each
        answer carries the length as it is now, and the loop ends where the last
        one does. Appending leaves the windows already read where they were, so
        that is still one file.

        A file that **shrinks** is not, and raises. Getting shorter means it was
        rewritten or truncated, so the bytes already written came from something
        that is gone — and going on would hand back two files spliced at whatever
        offset the change landed on, under a byte count that looks perfectly
        reasonable. Either the next window falls off the new end, which is
        :class:`~mandala_computer.RangeNotSatisfiableError`, or it lands inside
        it and the length it reports has dropped, which is a
        :class:`~mandala_computer.MandalaError` naming both lengths.

        An empty file is not an error and writes nothing. ``no_wake`` is
        :meth:`read_file`'s, and applies to every window.
        """
        if part_size < 1:
            raise ValueError(f"part_size must be at least 1 byte, not {part_size}")
        # The whole of the first window — the request AND the check on what came
        # back — happens before anything local is opened, so a download that was
        # never going to happen leaves nothing in the place of the file it was
        # meant to become. Opening for write is destructive on its own: a
        # refusal that had already truncated somebody's file would be keeping the
        # letter of "nothing was written" and none of the point.
        first: FilePart | None
        try:
            first = self.read_file_part(path, offset=0, length=part_size, no_wake=no_wake)
        except RangeNotSatisfiableError as exc:
            if not _empty_guest_file(exc):
                raise
            first = None
        if first is not None:
            _continues(path, 0, first, None)
        written = 0
        with _download_sink(dest) as sink:
            part = first
            while part is not None:
                _write_all(sink, part.data)
                written += len(part.data)
                if part.at_end:
                    break
                # From where the answer ended, never from where the ask would
                # have: a window past what one request moves comes back trimmed,
                # and advancing by part_size would leave holes in the file with
                # nothing raised.
                asked, was = part.end, part.total
                part = self.read_file_part(path, offset=asked, length=part_size, no_wake=no_wake)
                _continues(path, asked, part, was)
        return written

    def write_file(
        self, path: str, data: bytes | str, *, overwrite: bool = True, no_wake: bool = False
    ) -> int | None:
        """Write ``data`` to one file inside the guest, creating it if needed.

        A ``str`` is written as UTF-8. The path rules are :meth:`read_file`'s.
        The bytes land exactly as given — this is how a credential reaches a
        guest ``.env`` without echoing it through a shell command line.
        Bodies over 64 MiB are refused before any request is made, with
        :class:`~mandala_computer.FileTooLargeError` (which is also a
        :class:`ValueError`, as this refusal was before).

        Keep one write under five minutes, with no 60-second stall: a slower one
        can be cut off, and repeating it at the same speed can fail the same way.
        On a slow link to a Linux computer use :meth:`upload_file`.

        ``overwrite=False`` makes the write create-only: the file is written
        only if nothing is at ``path`` yet. When something is, the platform
        refuses with :class:`~mandala_computer.FileExistsError` (a 409 whose
        ``reason`` is ``"exists"``) and this request writes nothing — the file
        already there is untouched. If an earlier attempt's outcome was unknown
        (its response was lost), that file may be the one it wrote: read it and
        compare before choosing another path or overwriting. A 409 with no
        usable reason (a body that could not be read, or JSON without a string
        ``reason``) is raised as
        :class:`~mandala_computer.CreateOnlyConflictError`, with ``reason``
        ``None`` and a message saying the reason is unknown: final, and not a
        claim that the path is taken. The default, ``True``, replaces whatever is at
        ``path``, as this method always has: it writes directly to it, so an
        existing file is truncated as the body starts, and a failed or cut-off
        write leaves only the bytes that arrived. Use ``overwrite=False`` or
        :meth:`upload_file` when a partial file must never appear there. Linux computers only: a Windows
        computer refuses ``overwrite=False`` with a 400. A host that cannot do
        create-only yet refuses it with a 409 whose ``reason`` is
        ``"unsupported"``, and one whose support could not be confirmed with a
        503; in both cases nothing was sent to the guest.

        Refused on a macOS computer, as :meth:`read_file` is.

        ``no_wake`` is :meth:`read_file`'s: refuse a computer that is not
        running rather than resume it.

        Returns how many bytes the platform says it wrote, or ``None`` if it
        did not say. Not defaulted to what was sent: that would turn "it did not
        say" into the claim that everything landed, which is the one thing a
        caller checks this number to find out.
        """
        body = _file_body(data)
        params = _api.upload_params(path, overwrite, no_wake)
        try:
            resp = self._t.request(
                "PUT",
                _api.files(self.id),
                params=params,
                content=body,
                timeout=FILE_TIMEOUT,
            )
        except ConflictError as err:
            refusal = _upload_refusal(err, overwrite=overwrite, no_wake=no_wake)
            if refusal is err:
                raise
            raise refusal from None
        return _bytes_written(resp)

    def write_file_chunk(
        self,
        path: str,
        data: bytes,
        *,
        upload_id: str,
        offset: int,
        size: int,
        overwrite: bool = True,
        no_wake: bool = False,
    ) -> FileUpload:
        """Linux only: stage up to 8 MiB of a file up to 2 GiB. Read status after errors.

        Keep path, upload_id, size, overwrite and source contents unchanged.
        The final chunk publishes atomically. No partial destination is exposed.
        Each chunk must arrive within two minutes, with no 60-second gap; send
        smaller chunks on a slow link.

        Refused on a macOS computer, as :meth:`read_file` is.

        Send one chunk per computer at a time. While another chunk for this
        computer is in flight, or the account already has its share of the
        host's upload buffers in use (two chunks, or one when only the last
        buffer is free), the chunk is refused with
        :class:`~mandala_computer.RateLimitError` (429, ``retry_after`` 5 s)
        and nothing is staged: wait, read :meth:`file_upload`, then resend from
        its offset. A 503 with no ``reason`` (the host's upload buffers are all
        in use by other uploads just then) or ``reason`` ``contention`` (its
        guest-agent reply pool is full; ``retry_after`` 1 s) usually means
        nothing was staged either, and has the same remedy after a short
        pause. A 503 with no ``reason`` can also mean the platform stopped
        waiting for the host after the chunk was sent, which may have staged
        (or published) it, so always read :meth:`file_upload` before
        resending (a 404 there means the first chunk never landed).
        A :class:`~mandala_computer.ConflictError` with ``reason``
        ``contention`` (and ``resume_required``) means the computer was
        suspended before the chunk began and nothing was staged: read
        :meth:`file_upload`, which resumes it, and resend from its offset.
        :meth:`upload_file` does all of this itself. A 409 without a reason is
        an offset or metadata conflict with the staged upload, whatever
        ``overwrite`` was sent: read :meth:`file_upload` and resend from its
        offset, or cancel and start again with a new ``upload_id``.
        """
        params = _api.file_chunk_params(path, upload_id, offset, size, data, overwrite, no_wake)
        try:
            result = self._t.json_object(
                "PUT", _api.file_uploads(self.id), params=params, content=data, timeout=FILE_TIMEOUT
            )
        except ConflictError as err:
            # A reasonless chunk 409 is an offset or metadata conflict, not a
            # create-only refusal or sleep: see _chunk_refusal.
            refusal = _chunk_refusal(err, no_wake=no_wake)
            if refusal is err:
                raise
            raise refusal from None
        progress = FileUpload.from_api(result, params["path"], params["upload_id"])
        if (
            progress.size != size
            or progress.offset != offset + len(data)
            or progress.complete != (progress.offset == size)
        ):
            raise MandalaError(
                "Upload progress does not confirm this chunk; read status before retrying"
            )
        return progress

    def file_upload(self, path: str, upload_id: str, *, no_wake: bool = False) -> FileUpload:
        """Read staged offset and completion, including after a lost reply.

        Refused on a macOS computer, as :meth:`read_file` is.
        """
        params = _api.file_upload_params(path, upload_id, no_wake)
        try:
            result = self._t.json_object(
                "GET", _api.file_uploads(self.id), params=params, timeout=FILE_TIMEOUT
            )
        except ConflictError as err:
            if no_wake and err.reason == "unavailable":
                raise _no_wake_refusal(err) from None
            raise
        return FileUpload.from_api(result, params["path"], params["upload_id"])

    def cancel_file_upload(self, path: str, upload_id: str, *, no_wake: bool = False) -> None:
        """Remove staging and its receipt; never deletes the published destination.

        Refused on a macOS computer, as :meth:`read_file` is.
        """
        params = _api.file_upload_params(path, upload_id, no_wake)
        try:
            self._t.json_object(
                "DELETE", _api.file_uploads(self.id), params=params, timeout=FILE_TIMEOUT
            )
        except ConflictError as err:
            if no_wake and err.reason == "unavailable":
                raise _no_wake_refusal(err) from None
            raise

    def upload_file(
        self,
        path: str,
        source: IO[bytes],
        *,
        size: int,
        upload_id: str | None = None,
        overwrite: bool = True,
        no_wake: bool = False,
    ) -> FileUpload:
        """Upload a seekable binary file in bounded chunks; retain the unchanged source.

        Supply an existing upload_id to resume; a missing receipt stays a 404.
        Chunks are 4 MiB and each has two minutes to arrive, so on a link slower
        than about 34 KiB/s call :meth:`write_file_chunk` yourself with smaller
        chunks.
        A chunk refused with 429 because other chunks for this computer or
        account are in flight, or with 503 because the host's upload buffers
        are all in use by other uploads or its guest-agent reply pool is full
        (no ``reason``, or ``contention``; never ``draining``), is waited out
        (``Retry-After``, else 5 s, at most 30 s), then the upload reads status
        and resends from the staged offset. A 503 with no ``reason`` can also
        be a lost answer for a chunk that was staged, so even on the first
        chunk the status is read; a 404 there resends from offset 0, and a
        complete receipt is returned. A status read refused while that
        chunk is still in flight (429, 409 ``contention`` or such a 503) is
        waited out the same way. A chunk refused with 409 ``contention``
        because the computer was suspended as it arrived staged nothing and is
        waited out the same way too; the status read that follows resumes the
        computer. After 12 such waits in a row the last refusal is raised. A
        chunk 409 with no reason (an offset or metadata conflict with what is
        staged) is raised to the caller, not retried.
        Typed API and validation errors keep their classes; other interruptions
        use UploadInterruptedError. Errors carry upload_id for status/cleanup.
        On success call cancel_file_upload to remove the receipt.
        Staging consumes guest disk until cancelled; there is no automatic expiry.
        Refused on a macOS computer, as :meth:`read_file` is.
        """
        identity = upload_id if upload_id is not None else uuid.uuid4().hex
        try:
            _api.file_upload_params(path, identity, no_wake)
            if type(size) is not int or not 0 <= size <= 2147483648:
                raise ValueError("File size must be between 0 and 2 GiB")
            progress = None
            if upload_id is not None:
                progress = self.file_upload(path, identity, no_wake=no_wake)
            if progress is not None and progress.size != size:
                raise ValueError(
                    "Source size differs from the staged upload; use the unchanged source or a new ID"
                )
            if progress is not None and progress.complete:
                return progress
            offset = progress.offset if progress is not None else 0
            waits = 0
            while True:
                length = min(4 * 1024 * 1024, size - offset)
                data = read_chunk(source, offset, length)
                try:
                    progress = self.write_file_chunk(
                        path,
                        data,
                        upload_id=identity,
                        offset=offset,
                        size=size,
                        overwrite=overwrite,
                        no_wake=no_wake,
                    )
                except APIError as busy:
                    # Another chunk for this computer or account is in flight
                    # (429), the host's upload buffers or guest-agent reply
                    # pool are full (503), or the computer was suspended as the
                    # chunk arrived (409 contention; the status read below
                    # resumes it). A 429 and that 409 staged nothing; a 503 with no
                    # reason may also be a lost answer for a chunk that was
                    # staged. Wait, read status, resend from there. Anything
                    # else answers None.
                    delay = chunk_busy_wait(busy, waits)
                    if delay is None:
                        raise
                    waits += 1
                    time.sleep(delay)
                    if reconcile_after_wait(busy, progress):
                        # The in-flight chunk can make the status read busy too.
                        while True:
                            try:
                                progress = self.file_upload(path, identity, no_wake=no_wake)
                                break
                            except APIError as status_busy:
                                if missing_first_receipt(status_busy, progress):
                                    break  # the first chunk never landed: resend it
                                delay = status_busy_wait(status_busy, waits)
                                if delay is None:
                                    raise
                                waits += 1
                                time.sleep(delay)
                        if progress is not None:
                            if progress.complete:
                                return progress
                            offset = resumed_offset(progress, size)
                    continue
                waits = 0
                if progress.complete:
                    return progress
                offset = progress.offset
        except BaseException as error:
            # Preserve typed refusals, validation and cancellation. Even a
            # cancelled task needs its generated ID to inspect/remove staging.
            attach_upload_id(error, identity)
            if isinstance(error, Exception) and not isinstance(error, (MandalaError, ValueError)):
                raise UploadInterruptedError(identity, error) from error
            raise

    def list_directory(self, path: str) -> GuestDirectory:
        """List one directory inside the guest: names, types and file sizes.

        ``path`` is an absolute directory. The computer must already be
        running: a listing never resumes one, and never extends its idle
        timer. Linux images with ``/usr/bin/python3`` only.
        Refused on a macOS computer, as :meth:`read_file` is.

        Bounded, and not a page: a large directory answers
        :attr:`~mandala_computer.GuestDirectory.truncated` with an unordered
        sample and no way to ask for the rest — list a narrower directory
        instead. Symbolic links are not followed, and a path whose last
        component is one is refused. Names that cannot be used by the file API
        are counted in :attr:`~mandala_computer.GuestDirectory.skipped`.
        """
        data = self._t.json_object(
            "GET", _api.files_list(self.id), params=_api.list_dir_params(path)
        )
        return GuestDirectory.from_api(data)

    # --- passive history ------------------------------------------------

    def signals(self, since: str | None = None, *, limit: int | None = None) -> SignalPage:
        """Read the passive platform signals for this computer.

        Facts its host observed — started, stopped, suspended, idle, a
        background process exited — read without touching the guest, waking it
        or capturing anything. With no ``since`` the answer is a baseline at the
        current head with no history; keep its
        :attr:`~mandala_computer.SignalPage.cursor` and pass it as ``since`` to
        read what happened after. A cursor that expired or whose host restarted
        or moved answers :attr:`~mandala_computer.SignalPage.gap` and a new
        head. ``limit`` is 1 to 100 events; the platform's default is 50.

        Ephemeral observations, not durable history or proof that a task
        succeeded. A host that does not produce signals answers 501; one that
        cannot be reached answers 503 — keep the checkpoint you had.
        """
        data = self._t.json_object(
            "GET",
            _api.computer_action(self.id, "signals"),
            params=_api.signals_params(since, limit),
        )
        return SignalPage.from_api(data)

    def activities(self, cursor: str | None = None, *, changes: bool = False) -> ActivityPage:
        """Read this computer's API activity history, newest first.

        Selected requests sent through the computer API, as safe metadata: no
        command, output, input text or error prose is kept. It does not
        identify an agent and does not show guest work. Works while the
        computer is stopped or suspended, without waking it.

        Pass a page's :attr:`~mandala_computer.ActivityPage.next_cursor` as
        ``cursor`` for older rows. ``changes=True`` with a page's
        :attr:`~mandala_computer.ActivityPage.changes_cursor` reads the rows
        added and finished since; a change page with
        :attr:`~mandala_computer.ActivityPage.gap` set means the cursor
        expired, and the history should be read again. An unavailable store is
        a 503, never an empty page.
        """
        data = self._t.json_object(
            "GET", _api.activities(self.id), params=_api.activities_params(cursor, changes)
        )
        return ActivityPage.from_api(data)

    def activity(self, activity_id: str) -> Activity:
        """One retained API activity. Missing, expired and out-of-scope rows
        all raise the same :class:`~mandala_computer.NotFoundError`."""
        return Activity.from_api(self._t.json_object("GET", _api.activity(self.id, activity_id)))

    def activity_results(self, activity_id: str) -> ActivityResults:
        """The retained results and artifacts one activity links to.

        References only — ids, availability, sizes and expiry, for at most the
        eight newest versions — and never content: read that with
        :meth:`result` or the artifact methods. Nothing here wakes the
        guest or reads its files.
        """
        data = self._t.json_object("GET", f"{_api.activity(self.id, activity_id)}/results")
        return ActivityResults.from_api(data)

    # --- windows --------------------------------------------------------

    def windows(self, *, include_all: bool = False) -> list[Window]:
        """What is on the desktop, as a list rather than a picture.

        A screenshot says what the desktop looks like; this says what any of it
        is — which is how a browser that failed to launch is told apart from one
        that has not painted yet, without asking a model to find it in a PNG.

        ``include_all`` keeps the desktop's own furniture: panels, docks and the
        wallpaper window. Off by default because a stock guest showing one
        terminal has five windows, four of which are not applications.

        Minimised windows are on this list too, so filter on ``w.visible``
        before treating a row's coordinates as somewhere to click: a minimised
        window keeps the coordinates it had and can still be the focused one.

        Linux only.
        """
        data = self._t.json_object(
            "GET",
            _api.computer_action(self.id, "windows"),
            params=_api.windows_params(include_all),
        )
        return _windows_from_response(data)

    def window_action(
        self,
        window_id: str,
        action: str,
        *,
        x: int | None = None,
        y: int | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> WindowResult:
        """Act on one window — focus, raise, minimize, maximize, unmaximize,
        close, move or resize.

        ``window_id`` comes from :meth:`windows`. ``x``/``y`` are for ``move``
        and ``width``/``height`` for ``resize``; each pair goes together or not
        at all.

        Prefer ``focus`` over ``raise``. Raising without focusing gives a window
        that is visibly in front and silently not receiving keystrokes, which
        looks in a screenshot exactly like one that is.

        The result is the window *as it now is* rather than an acknowledgement —
        see :class:`~mandala_computer.WindowResult`, and believe it rather than
        the request.

        ``close`` asks the application to close the window, as its close button
        does, so it may ask whether to save. ``gone`` is ``True`` once the
        window has closed. If ``window`` is still set, the window was still
        open: take a screenshot, as it may be showing a save prompt. A
        :class:`~mandala_computer.NotFoundError` saying the window is no longer
        on the desktop, after a ``close``, means it has closed.

        A 503 (:class:`~mandala_computer.UnavailableError`) with ``reason``
        ``contention`` means the action was not sent to the computer and
        nothing changed. It clears in about a second, and
        :func:`~mandala_computer.is_transient` answers ``True`` for it, so
        sending the same action again after ``retry_after`` is safe.
        """
        try:
            data = self._t.json_object(
                "POST",
                _api.window(self.id, window_id),
                json=_api.window_body(action, x=x, y=y, width=width, height=height),
            )
        except APIError as exc:
            # A busy 503 here was not sent to the computer: safe to resend.
            _mark_busy_resendable(exc)
            raise
        result = WindowResult.from_api(data)
        # A body that says the window is gone AND describes it says two things a
        # caller acts on differently, and this is the layer that has to choose
        # between them rather than leave the choice to whichever field the
        # caller read. The same split `wait()` makes over `build_contradiction`:
        # the reading is in _models, the raise is at the call site (OPL-4200).
        contradiction = window_contradiction(result)
        if contradiction is not None:
            raise MandalaError(contradiction)
        return result

    def clipboard(self) -> str:
        """What is on the desktop's clipboard.

        The X ``CLIPBOARD`` selection — what Ctrl-C writes and Ctrl-V pastes —
        not the ``PRIMARY`` selection that middle-click uses.

        Windows guests are served too, through the signed-in account's desktop
        session: one with nobody signed in to the desktop answers 409, and a
        session that does not run the request in time answers 409 with no
        ``reason`` (it may clear on a retry; bound yours). The image-tool
        requirement below is for Linux guests.

        Not available on a macOS computer: both this and :meth:`set_clipboard`
        raise :class:`~mandala_computer.ConflictError` with ``reason``
        ``unsupported_on_macos`` there. It never clears, so do not retry it;
        check ``computer.os == "macos"`` first. To put text into a Mac, use
        :meth:`type`, which takes printable ASCII, newlines and tabs there.

        This is the road that needs nothing of the HARDWARE — no cold boot, and
        no permission from a browser. The other road is RFB extended cut text
        over the desktop socket, which is live and needs a virtio-serial channel
        a computer only acquires on a cold boot — see
        :class:`~mandala_computer.VncConnect`.

        On Linux it does want one thing of the IMAGE, and unlike the socket's conditions
        it is stated in the answer rather than left to be inferred: the
        desktop's clipboard tool in the guest — ``xclip`` on an X11 image,
        ``wl-clipboard`` (``wl-paste``/``wl-copy``) on a Wayland one such as
        Omarchy; :attr:`desktop` says which. Every current image carries the
        tool its desktop needs, so in practice a computer without it was
        created from an older or custom image — and a computer keeps the image
        it was created from. The refusal is a **400** that names the tool, and
        it is permanent: install that tool in the guest, which you can do since
        you have root there, or create a new computer from an image that
        includes it. Do not retry it.

        A read, not a subscription. Nothing notices a Ctrl-C in the guest on its
        own, and this does NOT resume a suspended computer: what somebody copied
        is not worth waking a machine for, so a stopped or suspended one answers
        409 rather than starting. :meth:`set_clipboard` is the other way round.

        An empty clipboard is ``""`` and a failure raises, which is the
        distinction the ``exec`` recipe this replaces could not make.

        A clipboard past 128 KiB is refused rather than truncated — half a
        password is not less of an answer, it is a wrong one that looks
        completely normal — and it arrives as
        :class:`~mandala_computer.FileTooLargeError`, which is that class's
        third producer and the only one that is not a file. **The remedy
        attached to it everywhere else does not exist here**: there is no
        ``Range`` on a selection, so :meth:`read_file_part` and
        :meth:`download_file` have no equivalent. The text is either under the
        cap or out of reach.
        """
        data = self._t.json_object("GET", _api.computer_action(self.id, "clipboard"))
        return _clipboard_text(data)

    def set_clipboard(self, text: str) -> None:
        """Put ``text`` on the desktop's clipboard, ready to paste.

        This leaves the text on the clipboard and touches nothing on screen.
        Pair it with ``key("ctrl", "v")`` to get it into whatever has focus.

        Unlike :meth:`clipboard`, this DRIVES the computer: a suspended one is
        resumed to serve it, which is a start and consumes running capacity.

        At most 64 KiB of UTF-8 goes in — half what comes out, and the two are
        different bounds on different channels rather than one number rounded
        twice; see ``_api.MAX_CLIPBOARD_BYTES``. Empty text clears the clipboard.
        A NUL is refused here rather than on the wire.

        The platform confirms the write by reading the selection back before it
        answers, so this returning means the desktop is *holding* the text
        rather than that a command ran.

        NOT EVERY :class:`~mandala_computer.ConflictError` HERE IS WORTH
        RETRYING. Classified refusals carry :attr:`~mandala_computer.APIError.reason`:
        ``contention`` and ``starting`` clear on their own, while
        ``unavailable`` and ``unsupported`` require a different action and
        ``unsupported_on_macos`` never clears (a macOS computer has no
        clipboard access). :func:`~mandala_computer.is_transient` answers
        ``True`` for the first pair and ``False`` for the rest. If
        ``unavailable`` is returned, :meth:`start` the computer instead of
        retrying this request. An absent or unknown reason is unclassified, and
        ``is_transient`` answers ``False`` for it: read the computer's state
        before deciding to retry, and bound any retry of your own.

        And one 400 here never clears at all, which matters more on this method
        than on the read for exactly that reason: a Linux guest needs its
        desktop's clipboard tool in its image (``xclip`` on X11,
        ``wl-clipboard`` on Wayland; see :meth:`clipboard`), and the refusal
        names it.

        One 503 here is worth sending again: ``reason`` ``contention`` with a
        :attr:`~mandala_computer.APIError.retry_after`, when the host was
        already holding as much guest-agent output as it has room for and
        could not read the guest's answer. It clears in about a second. The
        text may already be on the clipboard, and sending the same text again
        after the wait is safe, so :func:`~mandala_computer.is_transient`
        answers ``True`` for it. Any other 503 to this write is an unknown
        outcome, as for every change.

        Windows guests are served through the signed-in account's desktop
        session, as :meth:`clipboard` describes, with the same two 409s. A
        macOS computer refuses this, as :meth:`clipboard` describes, and is not
        resumed for it.
        """
        try:
            self._t.json_object(
                "PUT",
                _api.computer_action(self.id, "clipboard"),
                json=_api.clipboard_body(text),
            )
        except APIError as exc:
            _mark_busy_resendable(exc)
            raise

    # --- snapshots ------------------------------------------------------

    def snapshot(
        self,
        *,
        memory: bool = False,
        name: str | None = None,
        wait: bool = True,
        timeout: float = SNAPSHOT_WAIT_TIMEOUT,
        poll: float = SNAPSHOT_POLL,
    ) -> Snapshot:
        """Capture a snapshot of this computer, and wait for it.

        On Linux and Windows, works while it is running. ``memory=True`` also
        captures live RAM and device state, so a restore or fork resumes exactly
        where it was instead of booting — the computer must be running for that.
        An omitted ``name`` asks the platform to generate one.

        A macOS computer must be stopped first, with no saved session, and only
        its disk is captured: otherwise this raises
        :class:`~mandala_computer.ConflictError` with ``code`` ``not_stopped``
        and no ``reason`` (the message says whether to stop it or try again in a
        moment). ``memory=True`` is refused with 422 there, and a ``name`` over
        64 characters with 400.

        THE REQUEST NO LONGER WAITS FOR THE CAPTURE; this method does. ``POST
        computers/:id/snapshots`` answers **202** the moment the capture is
        accepted, with a placeholder row in state ``capturing`` carrying the id
        the snapshot will keep (platform OPL-4562). A capture is minutes and
        scales with how much has been written to the disk, which is longer than
        one HTTP request should be held open (OPL-4561, OPL-4563).

        So this polls the account's snapshot listing for that id and returns
        when the row reaches ``pending``, which is the point the snapshot can be
        restored, cloned or deleted. It does not wait for ``durable`` — that is
        backup replication, it happens on its own, and nothing you can do with a
        snapshot is gated on it.

        RETURNING IS THE SNAPSHOT BEING USABLE, NOT THE COMPUTER BEING FREE.
        ``pending`` is the point a restore, a clone or a delete of the SNAPSHOT
        works, and that is what this waits for. The capture's claim on the
        COMPUTER outlives it: the platform releases it only after the push to
        backup storage, which is the step that makes the row ``durable``. So a
        second capture of the same computer, and a :meth:`delete` with
        ``purge_snapshots=True``, are still refused with
        :class:`~mandala_computer.ConflictError` until that push finishes —
        which is as long as the snapshot is large, not a fixed moment. Measured
        on the dev fleet: 131.5s to ``pending``, a clone taken there built
        clean, and a second capture refused until the 2.43 GB row read
        ``durable`` about ten seconds later.

        ``wait=False`` returns the placeholder instead, for a caller who would
        rather hold the id and poll on their own schedule::

            snap = c.snapshot(name="before-upgrade", wait=False)
            snap.is_capturing  # True; snap.id is already the final id

        EVERY REFUSAL IS STILL SYNCHRONOUS and still carries the status it did
        before — 404 for no such computer,
        :class:`~mandala_computer.ConflictError` for a capture already running or
        a disk still being copied,
        :class:`~mandala_computer.PlanLimitError` for an allowance that will not
        stretch, and :class:`~mandala_computer.ConflictError` with reason
        ``"unavailable"`` (409) for a memory snapshot of a computer that is not
        running, which is final: start the computer and ask again. A 202 means
        the capture started.

        And a 503, :class:`~mandala_computer.UnavailableError`, from admission.
        Manual captures on one account are admitted one at a time, so a capture
        asked for while another is still being admitted is refused with 503 —
        which is why several ``snapshot()`` calls at once (``asyncio.gather``,
        a thread pool) fail for all but one; take them one after another. The
        same 503 answers when admission cannot be confirmed, and in that case
        the capture may have started: before retrying, look in
        :meth:`snapshots` for a ``capturing`` row for this computer.

        Raises :class:`~mandala_computer.MandalaError` if the capture fails.
        There is no response left to carry that news by then, so the platform
        drops the ``capturing`` row and stores nothing; the row disappearing is
        the signal, and it is the one thing that tells a failed capture from a
        running one.

        Raises :class:`~mandala_computer.TimeoutError` if the capture is still
        going when ``timeout`` runs out. The capture is not stopped by that;
        only the waiting is, and the id in the message is the one to poll on.
        ``timeout`` and ``poll`` are checked before anything is captured, and
        whether or not ``wait`` is going to use them — see
        :func:`check_wait_args`.
        """
        # BEFORE the POST. Checked even under `wait=False`, where they are
        # unused: a number this refuses is a mistake in the call, and finding it
        # after a capture has been started is finding it too late to be worth
        # anything.
        check_wait_args(timeout, poll)
        data = self._t.json_object(
            "POST",
            _api.computer_action(self.id, "snapshots"),
            json=_api.snapshot_body(memory, name),
        )
        # Before decoding, which refuses a row with no id in its own words.
        if not isinstance(data.get("id"), str) or not data.get("id"):
            raise MandalaError(capture_accepted_without_id())
        snap = Snapshot.from_api(data)
        # A row that is not `capturing` is a stored snapshot, and there is
        # nothing to wait for. That is what a platform predating OPL-4562
        # answers — it did the whole capture inside the request — so this half
        # keeps working against one, and it is also the honest reading of any
        # future answer that arrives already landed.
        # BEFORE the `wait=False` return, not after it. An accepted capture with
        # no id is unusable to EITHER caller, and the one who asked not to wait
        # is the worse off: this half would raise, while that half was handed a
        # placeholder that looks like a handle, cannot be polled, and strands a
        # running capture with nobody holding its id — the OPL-4561 shape this
        # whole change exists to remove (Codex review, OPL-4568).
        if not wait or snap.state != CAPTURING:
            return snap
        return self._await_capture(snap.id, timeout, poll)

    def _await_capture(self, snapshot_id: str, timeout: float, poll: float) -> Snapshot:
        """Poll the account's snapshots until this capture lands, fails, or runs out.

        The listing rather than a per-capture route, because there is no
        per-capture route: ``GET /snapshots`` is where a capture in flight is
        visible, and the dashboard's own panel polls exactly this.
        """
        deadline = time.monotonic() + timeout
        # Whether any poll ever answered ABOUT THIS ID, which is what decides
        # between the two timeout messages. A short listing the row was missing
        # from says nothing either way; one it was present in says the capture
        # was running, and that is the sentence to end on.
        seen = False
        short = False
        while True:
            # The deadline before the poll, which is `wait_for_move`'s shape and
            # `Builds.wait`'s: an already-spent budget has no request worth
            # making, and one sent anyway is starved to the 1ms floor
            # `_cap_budget` imposes and then reported as a failed poll.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    capture_timed_out(snapshot_id, timeout, short=short and not seen)
                )
            try:
                rows, incomplete = self._t.listing(_api.SNAPSHOTS, timeout_cap=remaining)
            except MandalaError as err:
                # A capture is minutes of one host's disk, and a hypervisor
                # briefly out of reach during it is ordinary — the same reason
                # every other wait in this file rides one out rather than
                # ending on it (OPL-3724).
                time.sleep(_ride_out(err, deadline, poll))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        capture_timed_out(snapshot_id, timeout, short=short and not seen)
                    ) from err
                continue
            # ABSENT FROM AN ANSWER THAT WAS SHORT, which is the one reading
            # `_captured` must not make. `complete` is that question and not
            # "was this listing perfect": an informative matching row is a
            # fact whatever else the fleet could not account for. A placeholder
            # establishes only that the host could not answer about this id.
            observed = any(
                row.get("id") == snapshot_id and not is_unreachable_stub(row) for row in rows
            )
            short = not observed and (
                incomplete is not None or any(is_unreachable_stub(row) for row in rows)
            )
            seen = seen or observed
            landed = self._captured(rows, snapshot_id, complete=not short)
            if landed is not None:
                return landed
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    capture_timed_out(snapshot_id, timeout, short=short and not seen)
                )
            time.sleep(min(poll, remaining))

    def snapshots(
        self, *, include_unfinished: bool = False, allow_partial: bool = False
    ) -> Listing[Snapshot]:
        """This computer's snapshots, in the order the API returns them.

        One account-wide read and a filter, which is what listing one computer's
        snapshots has always been — ``GET /computers/{id}/snapshots`` is not a
        narrower version of this. It answers a count, a byte total and a
        fingerprint, and never the snapshots themselves; see
        :meth:`snapshot_holdings`.

        A CAPTURE IN FLIGHT APPEARS HERE, in state ``capturing`` and under the
        id the finished snapshot will keep — which is how a caller who passed
        ``wait=False`` to :meth:`snapshot` polls for their own capture, and how
        one who did not can watch somebody else's.

        ``allow_partial`` matters more here than it looks. Without it a short
        inventory is a 503, so this filter can never quietly narrow one; with
        it, a short list arrives as an ordinary 200 and the only thing saying so
        is the returned :class:`~mandala_computer.Listing`. Rows the platform
        could not read are kept rather than filtered out, even though they
        cannot be attributed to this computer — they are the markers that say
        something is missing, and dropping them would turn "some hosts did not
        answer" into a confident wrong number about one machine.
        """
        data, incomplete = self._t.listing(
            _api.SNAPSHOTS,
            params=_api.snapshot_listing_params(
                include_unfinished=include_unfinished, allow_partial=allow_partial
            ),
        )
        rows = [
            Snapshot.from_api(s)
            for s in data or []
            if s.get("computer_id") == self.id or is_unreachable_stub(s)
        ]
        return Listing.of(rows, incomplete)

    def snapshot_holdings(self) -> SnapshotHoldings:
        """How many snapshots this computer has, what they weigh, and their
        fingerprint.

        Not a listing — that is :meth:`snapshots`, and the two routes answer
        different shapes deliberately. Read this before an irreversible delete:
        the fingerprint is the only interlock on a purge, and it is not
        something a caller can compute from a listing. See :meth:`delete`.
        """
        data = self._t.json_object("GET", _api.computer_action(self.id, "snapshots"))
        return SnapshotHoldings.from_api(data)

    def schedule(self) -> Schedule:
        """The automatic daily snapshot schedule, as a :class:`~mandala_computer.Schedule`.

        This does not update :attr:`snapshot_schedule`, because it answers a
        computer with no schedule as a disabled 00:00 UTC window. Use
        :meth:`refresh` to update the property. An answer that is not a whole
        schedule raises :class:`~mandala_computer.MandalaError`.

        A macOS computer has no snapshot schedule: this raises a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``unsupported_on_macos``, which never clears. Take its snapshots with
        :meth:`snapshot` while it is stopped.
        """
        path = _api.computer_action(self.id, "schedule")
        return Schedule.from_api(self._t.json_object("GET", path), f"GET {path}")

    def set_schedule(
        self,
        *,
        enabled: bool,
        hour: int | None = None,
        minute: int | None = None,
        tz: str | None = None,
    ) -> Schedule:
        """Set the automatic daily snapshot window, in the given IANA timezone.

        The platform stores the window whole, so ``hour``, ``minute`` or ``tz``
        left out (``None``) keeps the current schedule's value: this reads
        the computer record first and sends its ``snapshot_schedule`` back,
        falling back to 04:00 UTC only for a computer with no schedule. The
        read leaves this handle as it was (only the PUT's answer is written
        to :attr:`snapshot_schedule`), so a create's :attr:`start_error`
        survives it. So ``set_schedule(enabled=False)``
        switches the schedule off and keeps its time, and
        ``set_schedule(enabled=True)`` switches it back on at that time. Pass
        all three to skip the read.

        A new or changed window starts from its next occurrence: a time already
        past today is first captured tomorrow. A computer that is not running is
        captured only if its disk has changed since its last automatic snapshot.
        A window missed because the host was down or busy is captured late, until
        that day ends in ``tz`` or up to 6 hours after it opened, whichever is
        later. A capture is skipped while the snapshot storage allowance is full.

        Returns the schedule as stored, out of the PUT's own answer, as a
        :class:`~mandala_computer.Schedule`. A follow-up
        GET would cost a second metered round trip to report a *re-read* rather
        than what this call stored — so a change that landed in between would
        come back looking like yours. :meth:`clear_schedule` reads its own
        answer for the same reason, as do :meth:`rename` and :meth:`resize`.
        An answer that is not a whole schedule raises
        :class:`~mandala_computer.MandalaError` and leaves
        :attr:`snapshot_schedule` as it was; the change may have been stored,
        so :meth:`refresh` to see it.

        A macOS computer has no snapshot schedule: this raises a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``unsupported_on_macos``, which never clears. Take its snapshots with
        :meth:`snapshot` while it is stopped.
        """
        if hour is None or minute is None or tz is None:
            _api.check_schedule_args(enabled=enabled, hour=hour, minute=minute, tz=tz)
            # The record, not GET .../schedule: see _schedule_window.
            record = _api.computer_payload(self._t.json_object("GET", _api.computer(self.id)))
            hour, minute, tz = _schedule_window(record.get("snapshot_schedule"), hour, minute, tz)
        path = _api.computer_action(self.id, "schedule")
        body = _api.schedule_body(enabled=enabled, hour=hour, minute=minute, tz=tz)
        stored = Schedule.from_api(self._t.json_object("PUT", path, json=body), f"PUT {path}")
        self._data["snapshot_schedule"] = dict(stored.raw)
        return stored

    def clear_schedule(self) -> Schedule:
        """Remove the schedule, as distinct from disabling it.

        ``set_schedule(enabled=False)`` keeps the chosen time — it reads the
        current window and sends it back — so ``set_schedule(enabled=True)``
        restores it. Clearing returns the computer to never having had a
        schedule. Returns the platform's answer, a disabled 00:00 UTC
        :class:`~mandala_computer.Schedule`, and :attr:`snapshot_schedule` reads
        ``None`` afterwards. An answer that is an object but not a whole
        schedule raises :class:`~mandala_computer.MandalaError` with
        :attr:`snapshot_schedule` already ``None``: the platform answered, so
        the schedule is gone. One that is not a JSON object at all raises
        before anything changes, because it may not be the platform's answer
        (a proxy's page, say) and so does not show the schedule was removed.

        A macOS computer has no snapshot schedule: this raises a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``unsupported_on_macos``, which never clears. Take its snapshots with
        :meth:`snapshot` while it is stopped.
        """
        path = _api.computer_action(self.id, "schedule")
        # Raises for a body that is not an object, leaving the handle alone.
        answer = self._t.json_object("DELETE", path)
        self._data["snapshot_schedule"] = None
        return Schedule.from_api(answer, f"DELETE {path}")

    # --- the agent loop -------------------------------------------------

    def agent_stream(
        self,
        prompt: str,
        *,
        model_key: str | None = None,
        system: str | None = None,
        max_steps: int | None = None,
        model: str | None = None,
        provider: AgentProvider | None = None,
        max_cost_usd: float | None = None,
        thread_id: str | None = None,
        store: bool | None = None,
        messages: Sequence[AgentMessage] | None = None,
    ) -> Iterator[AgentEvent]:
        """Have the platform drive this computer, reporting as it goes.

        Screenshot, decide, click, type, repeat — inside the platform. What it
        buys you is that ten clicks stop being ten images in your context.

        **Who pays for the model.** With ``model_key``, your own Anthropic or
        OpenAI key, sent on this one request and never stored: the provider
        bills you and no Mandala AI credits are spent. Without it, the run is
        FUNDED where the account is eligible — Anthropic only, on the platform's
        own system prompt and tools, with ``claude-sonnet-5-5`` by default and
        ``claude-opus-5-5`` the other choice — and spends the account's Mandala
        AI credits. Every step then reports the run's
        :attr:`~mandala_computer.AgentStep.cost_usd` so far, and the result its
        total. ``max_cost_usd`` (0.25 to 20 dollars; the platform's default is
        2) is the run's budget: each model call is sized to what is left of it,
        and a call that does not fit is not sent. The run then ends with
        ``stop`` ``"max_cost"``, before the first step when the prompt or
        history alone does not fit. A completed call is charged in full, so a
        run can still end over the budget, for example when a fallback model is
        billed too. Credits that run out part way, or do not cover the next call
        or a full answer, end a run with ``stop`` ``"credits_exhausted"``. With
        either stop the last answer may be cut short.

        A run whose prompt the credits cannot cover is refused with
        :class:`~mandala_computer.InsufficientCreditsError`, whose
        :attr:`~mandala_computer.InsufficientCreditsError.top_up_url` says where
        to add more. That check counts the prompt only: when the credits do not
        cover the conversation history (``messages`` or ``thread_id``) as well,
        the stream opens and the refusal is yielded as an
        :class:`~mandala_computer.AgentFailed` with ``status`` 402 and
        ``top_up_url``, with nothing spent. A history that does not fit under
        ``max_cost_usd`` ends the run with ``stop`` ``"max_cost"`` instead. An
        account that cannot run funded at all (no plan, an unsupported billing
        country, or funded runs not enabled) gets a 400 or a 403 saying to send
        a key. A custom ``system`` prompt, another model or
        ``provider="openai"`` need your own key.

        ``provider`` is ``"anthropic"`` or ``"openai"``, inferred from
        ``model`` when omitted (``claude-*`` is Anthropic, ``gpt-*`` and the
        o-series OpenAI) and Anthropic when neither is given; OpenAI defaults
        to ``gpt-6.1-sol``. A model name the platform does not recognise needs
        it. Anything else is refused before the request is sent.

        **A run is kept in a thread.** Unless ``store=False``, a run that acted
        on the desktop, or finished with an answer, is kept as one exchange in a
        thread on this computer, and the thread's id comes back as
        :attr:`~mandala_computer.AgentResult.thread_id` (on a failure,
        :attr:`~mandala_computer.MandalaError.thread_id`). Pass it as
        ``thread_id`` to continue the conversation: the model is given the
        thread's earlier turns, told they are done, and acts only on the new
        prompt. A thread of another computer, or a full one (100 turns), is a
        :class:`~mandala_computer.ConflictError`, and one this key cannot see a
        :class:`~mandala_computer.NotFoundError`. ``messages`` is the
        conversation so far for a caller that keeps its own — a list of
        :class:`~mandala_computer.AgentMessage`, oldest first, without this
        prompt — and a new thread starts with it. ``store=False`` keeps nothing.
        Neither can be sent with ``thread_id``, and a malformed one is refused
        before the request is sent. ``client.agent_threads`` lists, reads and
        deletes the threads.

        **During a platform update** new runs are refused for a few minutes:
        a :class:`~mandala_computer.UnavailableError` (503) with ``reason``
        ``"draining"`` and a :attr:`~mandala_computer.APIError.retry_after`,
        raised before the first event. Nothing ran and nothing was charged, and
        runs already going are not affected, so
        :func:`~mandala_computer.is_transient` answers ``True``. A client
        constructed with ``retries`` sends the same request again itself after
        that wait, within the same number of attempts and the same cap on one
        wait, before anything is yielded (OPL-6094).

        The computer must already be RUNNING. This route will not start one:
        starting consumes running capacity, and it is not a decision to make on somebody's
        behalf because they sent a prompt. A stopped or suspended computer is a
        :class:`~mandala_computer.ConflictError`, and so is a computer another
        run is already driving.

        Yielded rather than returned because a run is minutes of clicking, and
        something that says nothing until it is over cannot be told from a
        hang::

            for event in c.agent_stream("Turn on dark mode", model_key=key):
                match event:
                    case mc.AgentStepEvent(step):
                        print(f"{step.n}. {step.detail}")
                    case mc.AgentDone(result):
                        print(result.text)

        Every step spends your rate budget as well — the same budget your own
        calls draw on, at the same price, because a click through here costs
        what a click plus a screenshot costs anywhere. A run that exhausts it
        stops where it is and ends ``rate_limited`` rather than failing.

        Events this SDK does not model are skipped rather than raised on. To
        stop a run early, close the iterator explicitly; a bare ``break`` does
        not guarantee generator cleanup on every Python implementation. The
        standard :func:`contextlib.closing` helper makes that concise.
        """
        headers = _model_key_headers(
            model_key, self._t.client_headers if model_key is None else None
        )
        steps = 0
        with closing(
            self._t.sse(
                "POST",
                _api.computer_action(self.id, "agent"),
                json=_api.agent_body(
                    prompt,
                    stream=True,
                    system=system,
                    max_steps=max_steps,
                    model=model,
                    provider=provider,
                    max_cost_usd=max_cost_usd,
                    thread_id=thread_id,
                    store=store,
                    messages=messages,
                ),
                headers=headers,
                resend_draining=True,
            )
        ) as frames:
            try:
                for frame in frames:
                    event = to_agent_event(
                        frame.event, frame.data, steps, base_url=self._t.base_url
                    )
                    if event is None:
                        continue
                    if isinstance(event, AgentStepEvent):
                        steps += 1
                    yield event
            except APIError as exc:
                # A refusal before the stream opened answers with a status, and
                # the transport's table would call a 402 a PlanLimitError. On
                # this route it is the account's AI credits (see
                # :func:`_agent_route_error`).
                error = _agent_route_error(exc, funded=model_key is None, base_url=self._t.base_url)
                if error is exc:
                    raise
                raise error from None

    def agent(
        self,
        prompt: str,
        *,
        model_key: str | None = None,
        system: str | None = None,
        max_steps: int | None = None,
        model: str | None = None,
        provider: AgentProvider | None = None,
        max_cost_usd: float | None = None,
        thread_id: str | None = None,
        store: bool | None = None,
        messages: Sequence[AgentMessage] | None = None,
    ) -> AgentResult:
        """:meth:`agent_stream`, waited out — one call, one result.

        ::

            result = c.agent("Open the settings and turn on dark mode.", model_key=key)
            if not result.finished:
                print(f"did not finish: {result.stop}")

        Leave ``model_key`` out to run on the account's Mandala AI credits, as
        :meth:`agent_stream` describes; :attr:`~mandala_computer.AgentResult.cost_usd`
        is then what the run was charged. ``thread_id``, ``store`` and
        ``messages`` work as it describes too: the result's
        :attr:`~mandala_computer.AgentResult.thread_id` is the thread to
        continue.

        It does **not** raise when a run ends unfinished. ``time_limit``, ``max_steps``,
        ``rate_limited``, ``refusal``, ``max_cost`` and ``credits_exhausted``
        leave real work on the desktop, and raising would discard the only
        account of what was done to the machine — check
        :attr:`~mandala_computer.AgentResult.finished`. What it does raise is a
        failure the platform reported mid-run, as the class that status
        deserves, and a :class:`~mandala_computer.MandalaError` for a stream
        that ended without saying how the run came out. A 402 with
        ``top_up_url`` is a funded run the account's credits could not start,
        raised as :class:`~mandala_computer.InsufficientCreditsError`. One whose
        message starts with ``model API: `` is the model provider's billing
        refusal for the account behind ``model_key``, raised as
        :class:`~mandala_computer.ModelProviderError`; one with neither, on an
        OpenAI run, is your Mandala plan or pay-as-you-go balance refusing to
        resume a computer that was suspended during the run, raised as
        :class:`~mandala_computer.PlanLimitError`, and its message names the
        limit. Also a :class:`~mandala_computer.ModelProviderError` is a 404 or
        a 413 the model API answered (a model it does not know, a request it
        found too large). A funded run's provider failing is a plain
        :class:`~mandala_computer.APIError` saying ``Mandala AI is
        unavailable`` instead, whatever the provider's status: there is no key
        of yours behind it to blame. A 429 the model API answered is a
        :class:`~mandala_computer.RateLimitError` whose ``limit``,
        ``remaining`` and ``reset`` are ``None``: the Mandala budget did not
        refuse it. Once the run has taken a step,
        :func:`~mandala_computer.is_transient` answers ``False`` for any failure
        that ends it: running the prompt again would repeat the steps already on
        the desktop.

        This still streams underneath, and that is deliberate: it is the same
        request either way, and the streaming one is the request a proxy between
        you and the platform will not close for being quiet.
        """
        result: AgentResult | None = None
        failure: AgentFailed | None = None
        steps = 0
        try:
            for event in self.agent_stream(
                prompt,
                model_key=model_key,
                system=system,
                max_steps=max_steps,
                model=model,
                provider=provider,
                max_cost_usd=max_cost_usd,
                thread_id=thread_id,
                store=store,
                messages=messages,
            ):
                if isinstance(event, AgentDone):
                    result = event.result
                elif isinstance(event, AgentFailed):
                    failure = event
                elif isinstance(event, AgentStepEvent):
                    steps += 1
        except (TimeoutError, ConnectionError):
            # The SSE reader stops after a chunk that carried done/error, so a
            # trailing failure in that chunk can still override the result and
            # post-done keepalives cannot reset STREAM_IDLE_TIMEOUT forever.
            # Silence or a dropped connection after a terminal event must not
            # discard the result already sent. ConnectionInterruptedError — a
            # ConnectionError, not a TimeoutError — used to throw it away.
            if result is None and failure is None:
                raise
        return _agent_outcome(
            result,
            failure,
            steps_seen=steps,
            funded=model_key is None,
            base_url=self._t.base_url,
        )

    def agent_once(
        self,
        prompt: str,
        *,
        model_key: str | None = None,
        system: str | None = None,
        max_steps: int | None = None,
        model: str | None = None,
        provider: AgentProvider | None = None,
        max_cost_usd: float | None = None,
        thread_id: str | None = None,
        store: bool | None = None,
        messages: Sequence[AgentMessage] | None = None,
    ) -> AgentResult:
        """The agent loop as a single non-streaming request.

        Worse than :meth:`agent` for anything long, and here for the callers
        who cannot use a stream at all: nothing is reported until the whole run
        is over, and a reverse proxy between you and the platform is entitled to
        close a request held open for minutes with nothing crossing it. Prefer
        :meth:`agent`. ``model_key``, ``max_cost_usd``, ``thread_id``,
        ``store`` and ``messages`` work as :meth:`agent_stream` describes: leave
        the key out to run on the account's Mandala AI credits. So does the
        refusal during a platform update, a 503 with ``reason`` ``"draining"``:
        nothing ran, and a client constructed with ``retries`` sends the same
        request again itself after its ``Retry-After``.

        A proxy that answers instead of the platform raises here rather than
        coming back as a run of no steps that ended for no reason — the same
        check :meth:`agent` makes on the content type, made on the body.

        **A run can be refused part-way through.** The platform rechecks the
        credential, the role and the account's standing before each further
        model call and before each tool, so a key revoked, a role dropped or an
        account suspended mid-run ends the request with a 401 or a 403 carrying
        reason ``revoked``, after some steps have already run on the desktop and
        been billed. On an OpenAI run, a computer that was suspended during the
        run and that your Mandala plan or pay-as-you-go balance does not allow to
        resume ends it with a 402, raised as
        :class:`~mandala_computer.PlanLimitError`, whose message names the
        limit. A funded run the account's credits cannot start is a 402 carrying
        ``top_up_url``, raised as
        :class:`~mandala_computer.InsufficientCreditsError`. The model API can end
        the run as well, and its own status is relayed as it came, about the
        account behind ``model_key``, its message starting with ``model API: ``:
        402 ``billing_error`` (raised as
        :class:`~mandala_computer.ModelProviderError`, not
        :class:`~mandala_computer.PlanLimitError`), 404 ``not_found_error``
        and 413 ``request_too_large`` (both raised as
        :class:`~mandala_computer.ModelProviderError`, not
        :class:`~mandala_computer.NotFoundError` or
        :class:`~mandala_computer.FileTooLargeError`: an unknown model name,
        or a request the model provider found too large), 429
        ``rate_limit_error`` (a :class:`~mandala_computer.RateLimitError`
        whose ``retry_after`` is the model API's own wait when it named one,
        and whose ``limit``, ``remaining`` and ``reset`` are ``None``, because
        the Mandala budget did not refuse it), 504 ``timeout_error``
        (raised as a plain :class:`~mandala_computer.APIError`, not
        :class:`~mandala_computer.GatewayTimeoutError`: the platform answered,
        with the run's usage and steps), 529 ``overloaded_error``, and a 403
        without reason ``revoked`` may be its ``permission_error``. Where the refusal says how far it got, that
        account rides on the exception as
        :attr:`~mandala_computer.MandalaError.agent`, exactly as it does for
        :meth:`agent`. A ``revoked`` refusal or a 402 is not worth retrying
        unchanged: the credential, the role, the plan, the credits, or the model
        account's billing is what has to change first.
        :func:`~mandala_computer.is_transient` answers ``False`` for any failure
        that ends the run after it has taken a step, since running the prompt
        again would repeat the steps already on the desktop.

        **Nothing is sent until the run ends**, so your HTTP client or a proxy
        on the way may give up first (a proxy's 504 or 524 is raised as
        :class:`~mandala_computer.GatewayTimeoutError`). Unlike most gateway
        timeouts, the work does not carry on: the dropped connection stops the
        run where it was, and its usage and the steps it took are lost with the
        response, so there is nothing to attach as
        :attr:`~mandala_computer.MandalaError.agent`. Use :meth:`agent` or
        :meth:`agent_stream` for anything that may take more than a minute or
        two: a stream sends its headers at once and heartbeats every ten
        seconds.
        """
        headers = _model_key_headers(
            model_key, self._t.client_headers if model_key is None else None
        )
        try:
            data = self._t.json_object(
                "POST",
                _api.computer_action(self.id, "agent"),
                json=_api.agent_body(
                    prompt,
                    stream=False,
                    system=system,
                    max_steps=max_steps,
                    model=model,
                    provider=provider,
                    max_cost_usd=max_cost_usd,
                    thread_id=thread_id,
                    store=store,
                    messages=messages,
                ),
                headers=headers,
                timeout=NO_DEADLINE,
                resend_draining=True,
            )
        except APIError as exc:
            # A 402 here can be the account's AI credits or the model provider's
            # billing refusal rather than the plan's, and a relayed 404/413/429
            # is the model provider's too (see :func:`_agent_route_error`). A
            # refusal that arrived mid-run carries what the run had already
            # done; see :func:`_attach_agent_partial`.
            error = _agent_route_error(
                exc, once=True, funded=model_key is None, base_url=self._t.base_url
            )
            _attach_agent_partial(error, base_url=self._t.base_url)
            if error is exc:
                raise
            raise error from None
        return _agent_once_outcome(data, funded=model_key is None, base_url=self._t.base_url)

    def start_agent_run(
        self,
        prompt: str,
        *,
        model_key: str | None = None,
        system: str | None = None,
        max_steps: int | None = None,
        model: str | None = None,
        provider: AgentProvider | None = None,
        max_cost_usd: float | None = None,
        thread_id: str | None = None,
        messages: Sequence[AgentMessage] | None = None,
    ) -> AgentRun:
        """Start the agent loop on this computer and walk away: a background run.

        Accepts ``max_steps`` from 1 to 500 (default 20). All agent runs have
        a fixed 60-minute wall-clock limit, ending with ``stop="time_limit"``.
        A ``completed`` status means the loop ended; only ``end_turn`` is finished.

        The same loop as :meth:`agent`, with its arguments but ``store``, and
        nothing streams. This returns once the run holds the computer, with the
        :class:`~mandala_computer.AgentRun` as it stands (``status``
        ``"running"``), and the run goes on without the request: read it back
        with ``client.agent_runs.get``, wait for its end with
        ``client.agent_runs.wait``, or stop it with ``client.agent_runs.cancel``.
        It does not depend on the request staying open, unlike
        :meth:`agent_once`::

            run = c.start_agent_run("Rename every screenshot on the desktop.")
            run = client.agent_runs.wait(run)
            if not run.finished:
                print(run.status, run.error or run.result)

        What refuses a run before it holds the computer is raised here, as
        :meth:`agent` raises it: :class:`~mandala_computer.NotFoundError` for an
        unknown computer or thread, :class:`~mandala_computer.ConflictError` for
        a computer that is not running, is already driven or is changing
        workspace (the last two with ``reason`` ``"contention"``), and
        :class:`~mandala_computer.InsufficientCreditsError` for a funded run
        whose prompt the credits cannot cover. Everything after that, the model
        API's errors included, ends the run as ``failed`` with its
        :attr:`~mandala_computer.AgentRun.error`. That includes credits that
        cover the prompt but not the conversation history (``messages`` or
        ``thread_id``): the run starts, then ends ``failed`` with
        ``error.status`` 402 and ``error.top_up_url``, and nothing is spent. A
        history that does not fit under ``max_cost_usd`` ends it ``completed``
        with ``stop`` ``"max_cost"`` and no steps instead, even when the credits
        are also too low.

        A background run is always kept in a thread, so there is no ``store``:
        :attr:`~mandala_computer.AgentRun.thread_id` names the thread once it
        has something in it. ``model_key`` is held in memory for the run's life
        and never stored. The run uses the API key that started it, and deleting
        that key stops it at its next step.

        The screenshot each step returns is kept with the run for up to seven
        days (less when storage limits are reached), so the run can be replayed
        on the computer's Activities tab in the dashboard. It shows whatever was
        on the screen, so treat it as being as sensitive as the desktop. It is
        deleted with the run and with its computer.

        Not retried: a start whose answer was lost may have started a run, so
        list this computer's runs (``client.agent_runs.list(computer_id=...)``)
        before sending it again. The one exception is a refusal that says
        nothing started: while the platform is about to restart for an update,
        new runs are refused with :class:`~mandala_computer.UnavailableError`
        (503), ``reason`` ``"draining"`` and a
        :attr:`~mandala_computer.APIError.retry_after`, and
        :func:`~mandala_computer.is_transient` answers ``True``. A client
        constructed with ``retries`` sends the same start again itself after
        that wait, within the same number of attempts and the same cap on one
        wait; without ``retries`` it is raised (OPL-6094).
        """
        headers = _model_key_headers(
            model_key, self._t.client_headers if model_key is None else None
        )
        path = _api.computer_agent_runs(self.id)
        body = _api.agent_body(
            prompt,
            stream=None,
            system=system,
            max_steps=max_steps,
            model=model,
            provider=provider,
            max_cost_usd=max_cost_usd,
            thread_id=thread_id,
            messages=messages,
        )
        try:
            data = self._t.json_object(
                "POST", path, json=body, headers=headers, resend_draining=True
            )
        except APIError as exc:
            # The same refusals the agent route answers before it streams, and
            # the same reading of them: a 402 with a top-up link is the account's
            # AI credits, not the plan (see :func:`_agent_route_error`).
            error = _agent_route_error(exc, funded=model_key is None, base_url=self._t.base_url)
            if error is exc:
                raise
            raise error from None
        return AgentRun.from_api(data, f"POST {path}", base_url=self._t.base_url)

    # --- events ---------------------------------------------------------

    def events(
        self,
        *,
        since: str | None = None,
        watch: str | Sequence[str] | None = None,
        reconnect: bool = True,
        backoff: float = 0.5,
        max_backoff: float = 15.0,
        max_retries: int = 0,
        connect_timeout: float = 15.0,
        max_queue: int = DEFAULT_MAX_QUEUE,
        on_connect: Callable[[Hello], None] | None = None,
        timeout: float | None = None,
    ) -> EventStream:
        """What this computer is doing, as an iterator.

        The stream exists so that an agent stops paying for a screenshot to
        find out that nothing has happened. Windows opening, closing and taking
        focus; the clipboard changing hands; a background command exiting; the
        desktop becoming ready; every power transition::

            for ev in c.events():
                if ev.type == "process.exited" and ev.pid == job.pid:
                    break

        **It reconnects, and it keeps your place.** Every event carries an
        opaque cursor, and the position after the last event you actually
        CONSUMED is what a reconnect resumes from — so a socket that drops
        mid-loop does not lose the ``process.exited`` you were waiting for.
        Where the host can no longer replay that far you are handed a ``gap``
        event instead of silence: not an error and not swallowed, because it is
        the signal to reconcile against :meth:`windows` or
        :meth:`~mandala_computer.BackgroundCommand.poll` rather than to assume
        nothing happened.

        Three frames are not about the computer and arrive as events anyway,
        because a client cannot ignore what it was never handed: ``gap``,
        ``closed`` (the host ending the stream deliberately, with a sentence
        saying whether it is worth reopening) and ``capabilities`` (the
        vocabulary being revised under an open socket). Ignore a ``type`` you do
        not recognise; the vocabulary grows.

        ``computer.ready`` is the one with a trap in it, and this SDK takes it
        out. It fires once per desktop SESSION, so a machine that has been up
        for an hour will never send it again and a raw socket waiting for it
        waits forever. The opening frame carries the state instead, and a
        stream that joins an already-ready desktop yields a ``computer.ready``
        marked :attr:`~mandala_computer.ComputerEvent.synthesized` as its first
        event.

        Every connection re-reads this computer for a fresh ``events_url``,
        which also refreshes this handle's own fields — the credential in that
        URL is rotated by a restart, and a restart is one of the ordinary
        reasons the socket dropped in the first place.

        **Watching a directory.** ``file.changed`` is the one type that never
        arrives unasked; nominate a tree with ``watch=`` and this socket reports
        changes under it and nothing else::

            with closing(c.events(watch="/home/user/out")) as stream:
                for ev in stream:
                    if ev.type == "file.changed" and ev.path:
                        print(ev.kind, ev.path)

        Arming is not instant, and it is asynchronous in a way that makes
        silence ambiguous: until a tree is armed, "nothing has changed" and "not
        watching yet" look the same, and inotify reports changes rather than
        state, so whatever happened in that window is never reported.
        :attr:`~mandala_computer.EventStream.watching` is where that answer
        lives — the trees as the host normalised them, and whether each is live
        — because a tree somebody else nominated first is already armed and
        sends no event to say so.

        Refused with a ``409`` on a suspended computer — this is the one part of
        the API that does NOT resume one for you — and on a stopped one. A
        nomination is refused with a ``400`` for a path this host cannot honour,
        and with a ``409`` where the computer is already watching all the trees
        it can watch at once across every stream open on it. At most 8 event
        streams can be open on one computer at once, and one account can hold at
        most 128 across its computers that share a server; each ``events()``
        iteration or ``wait_for()`` call holds one while it runs. A stream past
        either limit is refused with a ``409`` too, and no open stream is closed
        to make room: close another one, or share one stream between the waits.
        None of these is retried, on the first connection or on a reconnect:
        each raises :class:`~mandala_computer.MandalaError` with the reason,
        because they are decisions rather than weather.

        :param since: resume from a cursor you kept, instead of joining at the
            head. What survives a process restart.
        :param watch: absolute directory paths in the GUEST to report
            ``file.changed`` under — one string, or up to four. This is the one
            event type that never arrives unasked, and it is an option on the
            CONNECTION rather than something to filter for afterwards: without
            a nomination no ``file.changed`` can reach this socket at all.
            The tree is watched all the way down, and nothing is announced about
            what is already in it. Read
            :attr:`~mandala_computer.EventStream.watching` for the host's
            normalised spelling of these paths and for whether each is live yet
            — a tree is not being watched the moment the nomination is accepted,
            and match a ``file.changed`` against what is reported there rather
            than against the string you passed here.
        :param reconnect: reopen the socket when it drops. On by default, and
            most of what this object is for. Turn it off and the iteration ends
            when the socket does, which is the right shape for a caller running
            their own supervision.
        :param backoff: first backoff step in seconds, doubling to
            ``max_backoff``.
        :param max_retries: give up after this many CONSECUTIVE failures to
            reopen; ``0`` never gives up. Consecutive, so a stream that has been
            up for a week and drops twice has not failed twice — one connection
            that delivers an event resets the count.
        :param connect_timeout: seconds allowed for getting a usable
            connection — the read that fetches a fresh ``events_url``, the
            handshake and the opening frame TOGETHER, not each.
        :param max_queue: frames the receive buffer may hold before the library
            stops reading from the socket. Real backpressure; see
            :data:`~mandala_computer._events.DEFAULT_MAX_QUEUE`.
        :param on_connect: called with each connection's opening frame before
            any of that connection's events are yielded, and again on every
            reconnect because the answer can change. What it is for is a wait
            that cannot end — :attr:`~mandala_computer.Hello.events` names the
            types THIS computer can emit, and that is the one place the answer
            is available before the first event.
        :param timeout: stop the stream after this many seconds. The iteration
            ENDS; it does not raise, which is what makes it composable with a
            loop that is looking for one thing.
        """
        return EventStream(
            self._events_url,
            self.id,
            since=since,
            watch=watch,
            reconnect=reconnect,
            backoff=backoff,
            max_backoff=max_backoff,
            max_retries=max_retries,
            connect_timeout=connect_timeout,
            max_queue=max_queue,
            on_connect=on_connect,
            timeout=timeout,
        )

    def wait_for(
        self,
        types: str | Sequence[str],
        *,
        timeout: float = 180.0,
        since: str | None = None,
        watch: str | Sequence[str] | None = None,
        reconnect: bool = True,
        backoff: float = 0.5,
        max_backoff: float = 15.0,
        max_retries: int = 0,
        connect_timeout: float = 15.0,
        max_queue: int = DEFAULT_MAX_QUEUE,
        on_connect: Callable[[Hello], None] | None = None,
    ) -> ComputerEvent:
        """Wait for one event, then stop.

        The call that replaces a polling loop::

            c.wait_for("computer.ready")                    # after a create

        ``process.exited`` events cover every command on the computer. To wait
        for a particular job and collect its output, poll that job until
        :attr:`~mandala_computer.ExecStatus.drained` is true. Event-based waits
        require matching its PID and a cursor established before starting it.

        Everything :meth:`events` does about cursors and reconnects applies, so
        this survives a socket that drops while it waits, and the socket is
        closed on the way out however this returns.

        Four things it refuses rather than waiting out:

        * an event type THIS computer cannot emit. The opening frame lists what
          it can — a Windows guest, or an image built without the X bindings the
          watcher needs, produces no ``window.*`` and no ``computer.ready`` — so
          waiting for one of those is waiting for something the platform has
          already said will not arrive. Checked again whenever a
          ``capabilities`` frame revises the list under an open socket.
        * a computer that is suspended or stopped, which is the ``409`` on the
          upgrade rather than anything about the wait.
        * a stream past the limit of 8 open on one computer, or 128 for one
          account across computers that share a server. Each ``wait_for()`` call
          holds one, so to wait for many things at once on one computer, pass
          several types or read one :meth:`events` stream.
        * ``file.changed`` with no ``watch=``. A computer advertises that type
          whenever it COULD report one, which is decided before anybody has said
          which directory they care about — so the vocabulary says yes to a
          wait that can never end. Pass the tree you are waiting on.

        Passing several types waits for whichever arrives first, and refuses
        only when NONE of them is possible — a caller waiting for
        ``process.exited`` or ``computer.ready`` on a guest with no watcher is
        still waiting for something reachable.

        ``file.changed`` ends this wait only where something actually CHANGED.
        Three shapes share that type and the other two are about the tree — it
        went live, or the picture of it is incomplete — so a wait matched on the
        name alone would come back with the arming marker on a fresh nomination
        and with a real change on a tree somebody else had already armed, which
        is the same call meaning two different things depending on who got there
        first. The markers still arrive on :meth:`events`, and
        :attr:`~mandala_computer.EventStream.watching` folds them into each
        tree's state; they simply do not answer this question. A timeout says
        which nominated tree never armed, because a watch that did not arm is
        silent in exactly the way a tree where nothing happened is.

        ``computer.ready`` returns at once on a desktop that is already up; see
        :meth:`events` and :attr:`~mandala_computer.ComputerEvent.synthesized`.
        """
        wanted = [types] if isinstance(types, str) else list(types)
        if not wanted:
            raise MandalaError("wait_for needs at least one event type to wait for")
        names = " or ".join(wanted)
        # An already-expired deadline, answered the way every sibling wait
        # answers one. `check_wait_args` takes `timeout=0` deliberately and says
        # why: the other waits raise the `TimeoutError` their callers are
        # catching, and going past that handler with a different class is the
        # failure it was avoiding. This wait routed its `timeout` straight into
        # `EventStream`, which requires a positive one and complains with a bare
        # `MandalaError` — so `except TimeoutError` around a computed remaining
        # budget caught three of these four waits (adversarial review,
        # OPL-4222). `timeout=-1` and `nan` were the same hole, still open after
        # the zero special case. `events()` keeps the stricter rule: a stream
        # with no time at all is a different request from a wait that has run
        # out of it.
        check_wait_for_timeout(timeout, self.id, names)
        # Whether this stream nominated a tree at all, which is the other way a
        # wait cannot end and the one the advertised vocabulary cannot express:
        # a computer offers `file.changed` whenever it could report one, and
        # this socket receives one only under a directory it asked about.
        nominated = bool(watch)
        # What the vocabulary said, when it said this wait cannot end. Kept
        # rather than raised from the hook: a hook that raises ends the stream
        # with its own traceback, and this wants to end it with a sentence
        # about the computer.
        impossible: MandalaError | None = None

        def hello_hook(hello: Hello) -> None:
            nonlocal impossible
            # Theirs first. `on_connect` is an ordinary option here, and a
            # caller's hook that never saw the connection it was promised
            # because this one closed the stream first would be a defect, not a
            # smaller version of one.
            if on_connect is not None:
                on_connect(hello)
            impossible = unreachable_types(self.id, wanted, hello.events, nominated=nominated)
            if impossible is not None:
                stream.close()

        stream = self.events(
            since=since,
            watch=watch,
            reconnect=reconnect,
            backoff=backoff,
            max_backoff=max_backoff,
            max_retries=max_retries,
            connect_timeout=connect_timeout,
            max_queue=max_queue,
            on_connect=hello_hook,
            timeout=timeout,
        )
        with closing(stream):
            for ev in stream:
                if answers_wait(ev, wanted):
                    return ev
                if ev.type == "capabilities" and ev.events is not None:
                    impossible = unreachable_types(self.id, wanted, ev.events, nominated=nominated)
                    if impossible is not None:
                        break
        if impossible is not None:
            raise impossible
        if stream.expired:
            # The trees that never went live, named. A watch that did not arm
            # is silent in exactly the way a tree where nothing happened is, and
            # without this the difference — which is the whole of what `armed`
            # is for — reaches a caller as an ordinary timeout with nothing in
            # it to explain the wait (Grok review).
            never = unarmed_trees(stream.watching)
            unarmed = (
                ""
                if not never
                else (
                    f" Its watch on {', '.join(never)} never armed, so nothing under it was "
                    "being reported."
                )
            )
            raise TimeoutError(f"{self.id} did not emit {names} within {timeout:g}s.{unarmed}")
        # Reached with `reconnect=False`, where the socket ending IS the
        # answer. Reported as what happened rather than as a deadline that has
        # not elapsed.
        raise MandalaError(f"{self.id}'s event stream ended before {names} arrived")

    def _key_expires(self, timeout_cap: float | None = None) -> bool:
        """Whether this client's API key has an expiry, from ``GET whoami``.

        What tells an answer with no ``vnc`` on it apart: a key with an expiry
        never gets one, and any other key misses one only while the host cannot
        be reached. Asked once, and only when that question comes up. A read
        that fails says nothing, so it is ``False`` and asked again next time.
        """
        if self._key_expiry is None:
            if timeout_cap is not None and timeout_cap <= 0:
                return False
            try:
                data = self._t.json_object("GET", _api.WHOAMI, timeout_cap=timeout_cap)
            except MandalaError:
                return False
            self._key_expiry = _api.key_expires(data)
        return self._key_expiry

    def _events_url(self, timeout_cap: float | None = None) -> SocketTarget:
        """A fresh ``events_url``, on every connection and every reconnect.

        Re-read rather than cached, because the credential in it is rotated by
        a restart — and a restart is one of the ordinary reasons the socket
        dropped. A reconnect over the old URL is a 401 that looks like a bug in
        the stream.

        ``timeout_cap`` is the stream's own connect budget, and this read is
        inside it. Without the cap the read ran on the transport's default
        minute whatever deadline the caller had set, so a
        ``wait_for(timeout=5)`` against an unresponsive control plane sat here
        for sixty seconds before anything looked at the five (Codex review).
        """
        started = time.monotonic()
        try:
            self._refresh(timeout_cap=timeout_cap)
        except MandalaError as err:
            # A read that will answer the same way forever ends the stream
            # rather than being retried behind it. Without this a deleted
            # computer or a revoked key is a reconnect loop with no
            # `max_retries` to stop it — the default is to never give up —
            # asking a question that has already been answered.
            if not _is_transient_for_poll(err):
                _settle(err)
            raise
        vnc = self.vnc
        if vnc is not None and vnc.events_url:
            # The flag rides with the URL it was read beside, so a reconnect
            # after the computer moved to a host that does not offer the
            # subprotocol form falls back to the URL form on its own.
            # The credential from its own field, not out of the URL, which is
            # not promised to keep carrying it.
            return SocketTarget(vnc.events_url, vnc.subprotocol_auth, vnc.token)
        if vnc is None:
            # An API key that expires is never given a connect surface, whatever
            # state the computer is in, so that answer is final.
            left = None if timeout_cap is None else timeout_cap - (time.monotonic() - started)
            if self._key_expires(left):
                raise _settle(MandalaError(_api.expiring_key_no_connection(self.id)))
            # Otherwise the platform could not reach the host holding this
            # computer, so it sent no connect surface at all. Weather, and the
            # stream's own backoff is the right response to it — deliberately
            # not settled.
            raise ConnectionError(
                f"the platform did not return a connect surface for {self.id}; "
                "its host may be unreachable"
            )
        if self.os == "windows":
            raise _settle(
                MandalaError(
                    f"{self.id} runs Windows, which has no event stream: there is nowhere in "
                    "the guest to run the watcher the guest half needs."
                )
            )
        if self.os == "macos":
            raise _settle(
                MandalaError(
                    f"{self.id} runs macOS, which has no event stream: a macOS computer's "
                    "connect surface carries no events_url, and the socket is refused with "
                    "409 unsupported_on_macos."
                )
            )
        raise _settle(
            MandalaError(
                f"{self.id} has no events_url. Its host may predate the event stream, or this "
                "credential may be a watch-only one, which is not given window titles."
            )
        )


class BackgroundCommandFields:
    """Read-only accessors over a background command's handle.

    Shared by the sync and async handles, for the reason
    :class:`ComputerFields` is: the field names are the API contract and two
    copies of them is two chances to disagree.
    """

    _data: dict[str, Any]

    @property
    def pid(self) -> int:
        """The guest pid used by the legacy poll and kill routes.

        `_require_background_pid` has already refused anything this cannot
        read, so the conversion here is the same one it made rather than a
        second, looser one: a fraction that reached this point would truncate
        into a handle addressing another process.
        """
        raw = self._data.get("pid", 0)
        return _require_whole(raw, "exec start answered without a positive pid")

    @property
    def execution_id(self) -> str | None:
        """The validated start-response identity, absent on older servers.

        Reconstructed PID handles have no stable ID. Poll and kill never fill
        this field: after PID reuse their responses may describe another job.
        An empty one is the platform saying it has none, and reads ``None``
        like an absent one; any other malformed identity raises
        :class:`~mandala_computer.MandalaError`.
        """
        if self._data.get("execution_id", "") == "":
            return None
        try:
            return _api.execution_id(self._data["execution_id"])
        except ValueError:
            raise MandalaError("background handle has invalid execution_id") from None

    @property
    def command(self) -> str:
        """The command line, echoed back by the platform."""
        return str(self._data.get("command") or "")

    @property
    def started_at(self) -> str:
        return str(self._data.get("started_at") or "")

    @property
    def raw(self) -> Mapping[str, Any]:
        """The handle response verbatim, from whichever call produced it."""
        return dict(self._data)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} pid={self.pid} {self.command!r}>"


class BackgroundCommand(BackgroundCommandFields):
    """A command running inside a guest, outliving the request that started it.

    Obtain one from :meth:`Computer.start_exec`, or rebuild one around a pid you
    already have with :meth:`Computer.background_command`.

    Reads are consuming — see :class:`~mandala_computer.ExecStatus` — so one
    handle per command, polled in one place. Two pollers on one pid split the
    output between them and neither sees all of it.
    """

    def __init__(self, transport: Transport, computer_id: str, data: Mapping[str, Any]) -> None:
        self._t = transport
        self._computer_id = computer_id
        self._data = dict(data)

    def poll(self) -> ExecStatus:
        """Read what it has printed since the last poll, and whether it is done.

        Each call advances the daemon's cursor, so what comes back is only the
        new bytes and dropping them drops them for good. Poll again immediately
        while :attr:`~mandala_computer.ExecStatus.more` is set; there is output
        waiting, and sleeping on it only makes the next read bigger.
        """
        data = self._t.json_object("GET", _api.exec_handle(self._computer_id, self.pid))
        return ExecStatus.from_api(data)

    def kill(self) -> ExecStatus:
        """Stop it, and everything it started.

        Answers with its final state, including whatever it printed that had not
        been read — so this is a way to end a command and collect its tail in
        one call, not only a way to abandon one.
        """
        data = self._t.json_object("DELETE", _api.exec_handle(self._computer_id, self.pid))
        return ExecStatus.from_api(data)
