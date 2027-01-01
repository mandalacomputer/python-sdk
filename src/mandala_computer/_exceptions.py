"""Exceptions raised by the SDK."""

from __future__ import annotations

import builtins
import math
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlsplit

if TYPE_CHECKING:
    from ._agent import AgentFailed
    from ._models import InputBatchResult, LifecycleAck, Operation

__all__ = [
    "APIError",
    "AuthenticationError",
    "ComputerNotRunningError",
    "ConflictError",
    "ConnectionError",
    "ConnectionInterruptedError",
    "CreateOnlyConflictError",
    "FileExistsError",
    "FileTooLargeError",
    "GatewayTimeoutError",
    "InputBatchError",
    "InsufficientBalanceError",
    "InsufficientCreditsError",
    "MandalaError",
    "MethodNotAllowedError",
    "ModelProviderError",
    "MoveRequiredError",
    "NotFoundError",
    "OperationFailedError",
    "OriginResponseError",
    "OriginTLSError",
    "OriginUnreachableError",
    "OutcomeUnknownError",
    "PermissionDeniedError",
    "PlanLimitError",
    "RangeNotSatisfiableError",
    "RateLimitError",
    "RequestTimeoutError",
    "TimeoutError",
    "UnavailableError",
    "is_transient",
    "suspend_not_started",
    "trial_unavailable",
]


class MandalaError(Exception):
    """Base class for every error this SDK raises."""

    #: Resumable upload ID on an upload failure; read status before resending.
    upload_id: str | None = None

    #: The failed agent run behind this error, or ``None`` — which is every
    #: error that did not come out of one.
    #:
    #: Set by :meth:`~mandala_computer.Computer.agent`, which has to raise: the
    #: platform reports a mid-run failure as an event rather than a status, and
    #: the class that status deserves is not one that can carry a run. Without
    #: it, collecting the stream would be the one way of running the agent that
    #: throws away what the run had already spent and already done — the
    #: :attr:`~mandala_computer.AgentFailed.usage` billed to your own model key,
    #: and the :attr:`~mandala_computer.AgentFailed.steps` that are still on the
    #: desktop. :meth:`~mandala_computer.Computer.agent_stream` hands the same
    #: record over as an event and never needs this.
    agent: AgentFailed | None = None

    #: The ``Idempotency-Key`` a lifecycle call was sent with, on an error that
    #: leaves its outcome unknown: a request that may have been received before
    #: the connection died or the deadline passed, a ``5xx``, or the platform's
    #: ``409``\ s saying the keyed call is still running or was never heard to
    #: end (platform OPL-5127). Also on an error that came after a keyed call
    #: was accepted: :class:`AcceptedUnconfirmedError`, a restore that failed
    #: while it was waited on, and a replayed create or clone whose computer
    #: could not be read. ``None`` on every other error.
    #:
    #: What resending with it gets depends on how the call failed. After a
    #: dropped connection, a timeout or ``idempotency_in_progress``, send the
    #: same call again with this key —
    #: ``computer.start(idempotency_key=err.idempotency_key)`` — to learn how it
    #: went without doing it twice: the first call's answer once it has
    #: finished. After ``idempotency_outcome_unknown``, or a ``5xx`` that names
    #: an :attr:`APIError.operation_id`, the key is spent and never gives the
    #: answer: every resend is a ``409`` ``idempotency_outcome_unknown`` —
    #: except a create or clone, whose key returns the computer once the
    #: platform has learnt which one the call made. Read the computer instead,
    #: or the operation (that id, or ``operations.list(idempotency_key=...)``),
    #: to see whether it took effect. A ``5xx`` that names no operation may have
    #: been refused before the call was sent anywhere, which releases the key,
    #: and a resend under it is carried out. So resending the same call under
    #: the same key is safe after any ``5xx``: it is never carried out twice.
    idempotency_key: str | None = None

    @property
    def thread_id(self) -> str | None:
        """The thread a failed agent run was kept in, or ``None``.

        :attr:`agent`'s :attr:`~mandala_computer.AgentFailed.thread_id`, read
        through: present when the run acted on the desktop before it failed, or
        when it was continuing a thread you named, so the next prompt can go on
        from the failure with ``thread_id=e.thread_id``. ``None`` on every
        error that did not come out of a run, and on a run refused before it
        did anything.
        """
        return self.agent.thread_id if self.agent is not None else None


#: The words the platform will put in a refusal's ``reason`` (OPL-3898, and
#: OPL-4801 for the fifth), split by what a retry loop should do about each. ``error`` beside it stays a
#: sentence for a person and stays free to be reworded; this is the part a
#: program is allowed to depend on.
#:
#: Kept as data rather than as four classes deliberately. The platform states
#: that a fifth word may be added and that a client must read one it does not
#: recognise as "no answer given" — an allow-list of types would instead make
#: the next word a breaking change, and the same word can arrive on more than
#: one status, so a subclass of one of them could not carry it. See
#: :func:`is_transient`.
_REASON_CLEARS = frozenset({"contention", "starting"})
#: The word on a ``503`` from a call that starts an agent run, while the
#: platform is about to restart for an update (OPL-6094): new runs are refused
#: for a few minutes, with a ``Retry-After``, and runs already going carry on.
#: The refusal comes before anything starts, so nothing ran, nothing was held
#: and nothing was charged, and the same request is safe to send again once the
#: wait is over.
#:
#: Not one of :data:`_REASON_CLEARS`, on purpose. Those two clear a 400 or a
#: 409; this one is read on a 503 alone, where every other answer to a change
#: is an outcome nobody knows. So it is a rule of its own — see
#: :func:`_refused_while_draining` — rather than a third word in a set whose
#: members would then make any status worth sending again.
_REASON_DRAINING = "draining"
#: The 409 ``code`` values that clear on their own where the body carries no
#: ``reason`` (OPL-5974). The platform's reference says a 409 without a
#: ``reason`` is unclassified and that treating 409 as uniformly transient
#: loops forever, so a ``code`` is the only other thing that can make one worth
#: sending again, and only these two are documented as passing:
#:
#: * ``idempotency_in_progress`` — the keyed call is still being carried out;
#:   sending it again with the same key returns its answer. The platform sends
#:   ``reason: "contention"`` beside it as well, so this is belt and
#:   braces.
#: * ``WORKSPACE_MOVING`` — the computer is being moved to another workspace,
#:   and the same request works once that move has finished. The platform puts
#:   ``contention`` on the move in progress and ``unsupported`` on a change that
#:   is not settled and needs the dashboard, and that word, when sent, is read
#:   first: ``unsupported`` stays permanent.
#:
#: Every other 409 code without a clearing ``reason`` is final: ``LABEL_TAKEN``
#: and ``PUBLIC_URL_LIMIT`` among them.
_CODE_CLEARS = frozenset({"idempotency_in_progress", "WORKSPACE_MOVING"})
#: ``revoked`` is the first of these about the CALLER rather than about a computer:
#: the authority the request arrived with no longer holds — suspended, demoted,
#: removed, or a session the platform has retired (OPL-4801). Permanent, and named
#: rather than left to fall through: a 401 or a 403 is none of the four transient
#: classes, so an unrecognised word already answered ``False`` and nothing changes
#: today. What changes is that a future status for this refusal cannot quietly make
#: it look replayable. The status still says what to do about it — 401 present a
#: credential again, 403 the role changed and signing in again will not help.
#:
#: ``exists`` is a create-only upload (``write_file(..., overwrite=False)``)
#: refused because something is already at the path (OPL-4994). Nothing was
#: written, and the same request answers the same way until whatever is there is
#: moved or the caller agrees to replace it — so it is permanent, and has to be
#: said: without it this would be an ordinary :class:`ConflictError`, which
#: :func:`is_transient` calls worth sending again. :class:`FileExistsError` is
#: the class it arrives as.
#:
#: ``running`` is a computer that IS running, asked for something only a stopped
#: one can have: a resize, today (OPL-5050). The mirror of ``unavailable``, and
#: kept apart from it for that reason: nothing clears either by waiting and both
#: are fixed by an action on the computer, but the action is the opposite one.
#: Stopping the computer is the fix. Without it here this would be an ordinary
#: :class:`ConflictError`, which :func:`is_transient` calls worth sending again,
#: and a caller looping on that would resend the same resize until it gave up.
#:
#: ``name_taken`` and ``stale_revision`` are the secret store's 409s: a secret
#: name the account already uses, and a write naming a ``revision_id`` that is
#: no longer the current one. Neither clears by waiting — pick another name, or
#: read the secret again and decide with its current revision — so both are
#: permanent, where an ordinary :class:`ConflictError` would read as worth
#: sending again.
#:
#: ``stale_capture`` is a screenshot asked to be cut from a capture the platform
#: no longer holds (OPL-5852): a newer capture of the computer replaced it, or
#: the computer moved or its host restarted since. The same request never works
#: again, however long it waits, because the pixels it named are gone — so it
#: is permanent, where an ordinary :class:`ConflictError` would read as worth
#: sending again. A new screenshot, and the capture it names, is the fix.
#:
#: ``unsupported_on_macos`` is a request a macOS computer cannot have, such as
#: SSH: a ``409`` with code ``UNSUPPORTED_ON_MACOS``. Nothing was stored, and
#: the same request is refused the same way for as long as the computer runs
#: macOS, so it is permanent.
#:
#: The "ordinary :class:`ConflictError`" each paragraph above warns about is
#: the one from before OPL-5974: an unclassified 409 now answers ``False`` as
#: well. The words still matter, because they are read before a ``code`` in
#: :data:`_CODE_CLEARS` — ``WORKSPACE_MOVING`` with ``unsupported`` is a change
#: that will not settle by waiting — and on the 400s that carry them.
_REASON_PERMANENT = frozenset(
    {
        "unavailable",
        "unsupported",
        "revoked",
        "exists",
        "running",
        "name_taken",
        "stale_revision",
        "stale_capture",
        "unsupported_on_macos",
    }
)


def _refusal_reason(body: object) -> str | None:
    """The platform's one-word classification of a refusal, or ``None``.

    Shape-checked in the manner of :func:`_move_offer`, and for the same
    reason: an unrecognised value has to read as "no answer given" and fall
    back to what this SDK did before the key existed, rather than as a
    permanent refusal. So a non-``dict`` body, a missing key and a ``reason``
    that is not a string all answer ``None``, and so does a word this version
    has never heard of — that last one is checked by the callers rather than
    here, because the set it is compared against is the contract.
    """
    if not isinstance(body, dict):
        return None
    reason = body.get("reason")
    if isinstance(reason, str):
        return reason
    error = body.get("error")
    nested = error.get("reason") if isinstance(error, dict) else None
    return nested if isinstance(nested, str) else None


def _nonblank(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def top_up_link(value: object, base_url: str | None) -> str | None:
    """A funded run's ``top_up_url`` as a link a person can open, or ``None``.

    The platform sends the billing page's path, on the same origin as the API,
    so it is resolved against the client's base URL. Only an ``http`` or
    ``https`` result is kept: anything else — another scheme, or a path with no
    base to resolve it against — is ``None`` rather than a link nobody can
    follow. The TypeScript SDK's ``topUpLink`` reads it the same way.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        url = urljoin(base_url or "", value.strip())
        parts = urlsplit(url)
    except ValueError:
        return None
    return url if parts.scheme in ("http", "https") and parts.netloc else None


class APIError(MandalaError):
    """The API returned an unsuccessful response."""

    #: Set only by ``_agent_route_error`` in ``_computer``, on any failure that
    #: ended an agent run after that run had already taken a step on the desktop,
    #: or whose body, which would have said so, was cut short.
    #: :func:`is_transient` reads it and answers ``False``: sending the prompt
    #: again would repeat those steps. Private, and a mark rather than
    #: a second copy of the rule, so the route that knows the run and the
    #: predicate that answers for it cannot come to disagree (OPL-5446).
    _after_agent_steps: bool = False
    #: Set only by ``_input_batch_refusal`` in ``_computer``, on an OpenAI input
    #: batch refused with a status an execution failure can arrive with, whose
    #: body could not be read as an ordinary error: interrupted, empty, a
    #: proxy's page. Whether actions ran before it is unknown, so
    #: :func:`is_transient` answers ``False`` — the same reasoning as above.
    _batch_outcome_unknown: bool = False
    #: Set only by the transport, on an error whose status arrived but whose
    #: body was cut short — interrupted, or past its read deadline. A 409 is
    #: where that matters: its body carried the word that says what kind of
    #: conflict it is, or that a keyed call's outcome is unknown, and without
    #: it :func:`is_transient` answers ``False`` and a keyed call keeps its key.
    _body_lost: bool = False
    #: Set only by the transport, on an error whose response came at the end of
    #: one or more redirects: its status answers the request the last hop made,
    #: not the one that was sent, and a 303 after a POST says the POST was
    #: carried out. :func:`is_transient` reads it for the one 503 it would
    #: otherwise call safe to send again on a change (OPL-6094).
    _redirected: bool = False
    #: Set only by ``set_clipboard``, ``window_action`` and
    #: ``create_browser_connection``, on a ``503`` whose body says ``reason:
    #: "contention"`` at the top: the host's guest-agent reply pool was full.
    #: The window action was refused before it reached the computer, no
    #: connection was opened and no token issued, and the clipboard text is
    #: safe to send again. The platform documents that it clears in about a
    #: second, so :func:`is_transient` answers ``True`` for it. A mark set by
    #: the routes that know it, because an error does not carry the path it
    #: answered, and the same 503 on other routes (a synchronous exec) is not
    #: safe to send again.
    _busy_resendable: bool = False
    #: ``"unavailable"`` on an exec that asked for ``retain_output`` and failed
    #: with no retained result published. ``None`` on every other error.
    retained_output: str | None = None
    #: Beside :attr:`retained_output`, when a limit is why no retained result
    #: was published: ``"computer_quota"`` or ``"account_quota"`` (that retained
    #: quota is full, and it clears when objects expire or are deleted: list
    #: them with :meth:`~mandala_computer.Computer.results` and
    #: :meth:`~mandala_computer.Computer.artifacts`; just after a failed capture
    #: or publish, which no listing shows, it clears by itself within a few
    #: seconds) or ``"capacity"`` (shared store capacity was full: it frees as
    #: anyone's objects expire, but it is shared fairly, so an account holding
    #: more than an equal share is refused first, and for that account deleting
    #: its own objects is what helps). ``None`` for any other reason, and on
    #: every other error. An open set.
    retained_output_reason: str | None = None

    def __init__(
        self,
        message: str,
        *,
        status: int,
        body: object = None,
        retry_after: float | None = None,
        request_id: str | None = None,
        allow: str | None = None,
        www_authenticate: str | None = None,
        method: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        #: The HTTP method of the request this answered — ``"GET"``, ``"POST"``
        #: and so on — when the SDK sent it, and ``None`` on an error built by
        #: hand. :func:`is_transient` reads it: a 503 on a read can simply be
        #: read again, and a 503 on a change may or may not have happened.
        self.method = method.upper() if isinstance(method, str) and method else None
        self.body = body
        #: Seconds indicated by ``Retry-After``, or ``None`` if absent or malformed.
        #: A delay alone does not mean that replaying the request is safe.
        self.retry_after = retry_after
        #: The platform's own word for what kind of refusal this is, when it
        #: sent one: ``"contention"``, ``"starting"``, ``"draining"``,
        #: ``"unavailable"``, ``"unsupported"`` (OPL-3898), ``"revoked"``,
        #: ``"exists"``, ``"running"``, ``"name_taken"``, ``"stale_revision"``
        #: or ``"stale_capture"``. ``None``
        #: where it sent nothing, which is most errors and always will be — not
        #: every refusal has a word, and the platform is explicit that absent
        #: means unclassified rather than "none of them". An OPEN set: a word
        #: this version does not know is kept here as sent, and
        #: :func:`is_transient` reads it as no answer.
        #:
        #: Read on the base class rather than on the one 409 it was filed for,
        #: because the platform sends it as a property of the ERROR and not of
        #: the route: the same sentinel is reached from several endpoints, and
        #: ``unavailable`` in particular arrives as a 400 as well as a 409 —
        #: whoever loses the race to the running check hears the same fact the
        #: earlier caller heard.
        self.reason = _refusal_reason(body)
        #: Correlation for this response, when supplied; not an idempotency key.
        self.request_id = _nonblank(request_id) or _nonblank(
            body.get("request_id") if isinstance(body, dict) else None
        )
        #: The received Allow and WWW-Authenticate headers, when supplied.
        self.allow = allow
        self.www_authenticate = www_authenticate

    @property
    def code(self) -> str | None:
        """The body's ``code``, when the platform sent one: a word a program
        may branch on, such as ``idempotency_in_progress`` or
        ``idempotency_outcome_unknown`` on a :class:`ConflictError`. ``None``
        when there is none, which is most errors."""
        return _nonblank(self.body.get("code") if isinstance(self.body, dict) else None)

    @property
    def operation_id(self) -> str | None:
        """The body's ``operation_id``, when the platform sent one: the
        operation a keyed lifecycle call's ``5xx`` or ``409`` reserved, which
        :meth:`~mandala_computer.Operations.get` reads to see how it ended.
        ``None`` when there is none."""
        return _nonblank(self.body.get("operation_id") if isinstance(self.body, dict) else None)

    @property
    def computer_id(self) -> str | None:
        """The body's ``computer_id``, when the platform sent one: on a ``409``
        ``idempotency_in_progress`` to a keyed create or clone, the computer
        that call has already made. Read it with
        :meth:`~mandala_computer.Computers.get` rather than creating another.
        ``None`` when there is none."""
        return _nonblank(self.body.get("computer_id") if isinstance(self.body, dict) else None)


class AuthenticationError(APIError):
    """A credential was refused (401); reason/challenge may classify the refusal."""


class PermissionDeniedError(APIError):
    """Authenticated, but not allowed (403): the credential is valid but lacks
    the role, the workspace membership or the permission (such as a key's
    permission to manage keys) the request needs, or the account or person is
    suspended.

    :attr:`~APIError.code` ``MACOS_LICENCE_REQUIRED`` is a macOS computer
    asked to come up (a start, restart, restore or resume), or a clone of a
    computer or snapshot on a Mac, on an account that has not accepted Apple's
    macOS licence. An owner of the account accepts it on the Billing page; the
    same request then succeeds. Sending it again before that is refused the same
    way. A clone on a Mac no longer assigned to the account is refused with no
    ``code``; sending it again does not help.

    ``MACOS_PLAN_REQUIRED`` is a macOS computer asked to come up on an account
    whose plan is not one macOS runs on (pay as you go, or the Internal plan).
    It is final until the account's plan changes; sending it again does not
    help.

    The account's policy switches (:meth:`~mandala_computer.Account.policy`)
    refuse with a ``code`` too:

    - ``MFA_REQUIRED``: the account requires two-factor authentication and the
      person this credential acts for has not set it up. It applies to every
      API key and connected app of theirs on the account. They set it up in
      the dashboard, under Settings, Security; the same credential then works
      again. It carries :attr:`~APIError.reason` ``revoked``, yet no new
      credential is needed and no role changed.
    - ``AGENT_DISABLED_BY_POLICY``: the built-in agent is turned off for the
      account (``disable_agent``), so nothing was sent to a model provider.
    - ``SNAPSHOT_SCHEDULES_DISABLED_BY_POLICY``: snapshot schedules are turned
      off for the account (``disable_snapshot_schedules``). Manual snapshots
      still work, and a schedule can still be deleted.
    - ``POLICY_LOCKED``: from
      :meth:`~mandala_computer.Account.update_policy`, a switch Mandala set
      (``locked_by_operator``) that only Mandala support can turn off.
      Nothing in the request was applied.
    - ``MFA_NOT_ENROLLED``: from
      :meth:`~mandala_computer.Account.update_policy`, turning
      ``require_mfa`` on needs two-factor authentication set up for the person
      making the change first. Nothing was applied.

    The two ``_BY_POLICY`` refusals carry ``reason`` ``unsupported``: waiting
    does not change them. An owner can turn the switch off in Settings, under
    Policies, or with :meth:`~mandala_computer.Account.update_policy`, unless
    Mandala set it."""


class NotFoundError(APIError):
    """No such computer, snapshot, guest file, or route (404).

    Tenant scoping is enforced server-side, so another tenant's resource is
    reported as missing rather than forbidden — existence is not leaked.
    """


class PlanLimitError(APIError):
    """The account's plan does not cover this request (402).

    Raised for computer-count caps, per-computer size ceilings, account-wide RAM
    and storage pools, and OS entitlements. ``str(e)`` carries the API's
    explanation of which limit was hit, and :attr:`~APIError.code` the kind:
    ``PLAN_REQUIRED`` is an account with no plan, or a trial that has ended;
    ``TRIAL_LIMIT`` is something a trial does not allow; ``TRIAL_CREATES_USED``
    is a trial that has launched all it may; ``STORAGE_OVER_PLAN`` is an
    account storing more than its plan allows, refused a create, clone,
    start, restart, restore or resume (including any computer call that would
    wake a suspended computer) until what it stores fits the plan again:
    delete snapshots or computers, or choose a larger plan. None clears by
    sending it again.

    On the agent routes (:meth:`~mandala_computer.Computer.agent`,
    :meth:`~mandala_computer.Computer.agent_stream`,
    :meth:`~mandala_computer.Computer.agent_once`) this is raised only for
    an OpenAI run whose computer was suspended during the run, when your plan or
    pay-as-you-go balance does not allow it to resume. The account's AI credits
    running short for a funded run arrives as :class:`InsufficientCreditsError`,
    and the model provider's own billing refusal on your ``model_key``, whose
    message starts with ``model API: ``, as :class:`ModelProviderError`.
    """


class InsufficientBalanceError(PlanLimitError):
    """A pay-as-you-go account's credit balance is too low to start this (402).

    Raised for a create, start, restart, restore, resume, clone or build on an
    account that pays for computers from prepaid credits, where the platform
    answers ``code`` ``INSUFFICIENT_BALANCE``. A :class:`PlanLimitError`, so code
    that catches that keeps catching this. Starting anything needs a quarter of
    an hour of what it costs, and never less than $0.25.

    Not a retry: :func:`is_transient` answers ``False``, and the same request
    succeeds once credits are added in Billing.
    """

    @property
    def projected_micros(self) -> int | None:
        """What counted toward this, in USD micros, when it said: the spendable
        balance, or, once a balance has run out, only the credit added since."""
        return _safe_micros(self.body, "projected_micros")

    @property
    def required_micros(self) -> int | None:
        """What starting this needed, in USD micros, when it said."""
        return _safe_micros(self.body, "required_micros")


def _safe_micros(body: object, key: str) -> int | None:
    value = body.get(key) if isinstance(body, dict) else None
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and abs(value) <= 2**53 - 1
        else None
    )


class InsufficientCreditsError(APIError):
    """A funded agent run was refused for want of AI credits (402).

    Raised by :meth:`~mandala_computer.Computer.agent`,
    :meth:`~mandala_computer.Computer.agent_stream`,
    :meth:`~mandala_computer.Computer.agent_once` and
    :meth:`~mandala_computer.Computer.start_agent_run` (and their async twins)
    when the run was started without a ``model_key``, so it would have run on
    the account's Mandala AI credits, and the account did not have enough credit
    for the first model call: about $0.03 on ``claude-sonnet-5-5`` or $0.06 on
    ``claude-opus-5-5`` with a short prompt, more with a long prompt or
    conversation history. The platform says so with a 402 carrying
    :attr:`top_up_url`, which is what tells it apart from the model provider's
    own 402 on a run with your key (:class:`ModelProviderError`). Nothing ran
    and nothing was spent: the refusal comes before the first model call.

    The check made before a run starts counts the prompt only. When the credits
    do not cover the conversation history as well (``messages`` or
    ``thread_id``), or can no longer be held when the first model call is made,
    the same 402 arrives after the run has started.
    :meth:`~mandala_computer.Computer.agent` and
    :meth:`~mandala_computer.Computer.agent_once` still raise this.
    :meth:`~mandala_computer.Computer.agent_stream` yields an
    :class:`~mandala_computer.AgentFailed` with ``status`` 402 and
    ``top_up_url`` instead. A run started with
    :meth:`~mandala_computer.Computer.start_agent_run` ends ``failed`` with
    ``top_up_url`` on its ``error``. A history that does not fit under
    ``max_cost_usd`` ends the run with ``stop`` ``"max_cost"`` and no steps
    instead, even when the credits are also too low.

    Not a :class:`PlanLimitError`: the plan is not what to change. Top up, wait
    for the next grant (after a renewal it is issued once the invoice is paid,
    usually about an hour later), or pass your own ``model_key``;
    :func:`is_transient` answers ``False``. A funded run whose credits run out
    PART WAY THROUGH is not raised at all: it ends with ``stop``
    ``"credits_exhausted"`` on its result, because the steps it took are real.
    """

    #: Where to add credits: the platform's ``top_up_url`` as an absolute
    #: ``http(s)`` link. The platform sends the billing page's path
    #: (``/billing``), which lives on the API's own origin, so the agent methods
    #: resolve it against the client's base URL. ``None`` when what was sent
    #: cannot be made into such a link — a path on an error built by hand, with
    #: no base URL to resolve it against, included. The value as sent is still
    #: on :attr:`body`.
    top_up_url: str | None

    def __init__(
        self,
        message: str,
        *,
        status: int,
        body: object = None,
        retry_after: float | None = None,
        request_id: str | None = None,
        allow: str | None = None,
        www_authenticate: str | None = None,
        method: str | None = None,
        base_url: str | None = None,
    ) -> None:
        super().__init__(
            message,
            status=status,
            body=body,
            retry_after=retry_after,
            request_id=request_id,
            allow=allow,
            www_authenticate=www_authenticate,
            method=method,
        )
        self.top_up_url = top_up_link(
            body.get("top_up_url") if isinstance(body, dict) else None, base_url
        )

    @property
    def cost_usd(self) -> float | None:
        """What the funded run had been charged when it was refused, in USD —
        ``0`` for the refusal before its first model call. ``None`` when the
        body did not say."""
        value = self.body.get("cost_usd") if isinstance(self.body, dict) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        try:
            number = float(value)
        except OverflowError:
            return None
        return number if math.isfinite(number) and number >= 0 else None


class InputBatchError(APIError):
    """An OpenAI input batch that stopped part-way.

    Raised by :meth:`~mandala_computer.Computer.input_batch` when the platform
    answers with the batch as far as it went rather than with an ordinary
    error: :attr:`result` is that answer, ``ok`` ``False``, with
    ``result.completed`` actions carried out and the one at
    ``result.failed_index`` possibly partly applied. :attr:`status` is the
    status of what stopped it — 400, 409, 502 or 503, or 200 for an answer that
    contradicted itself — but the class is not that status's own: a
    :class:`ConflictError` or an :class:`UnavailableError` would call sending
    the batch again worth trying, and it is not.

    **Never send the same batch again automatically.** That repeats what
    already ran. Look at a fresh screenshot first; :func:`is_transient`
    answers ``False``. A batch refused BEFORE any action ran — malformed, a
    computer that is not running, the input lane busy — is the ordinary error
    for its status instead, and nothing happened.
    """

    #: The batch as far as it went: ``ok`` ``False``, ``completed``,
    #: ``failed_index``, ``error`` and one result per completed action.
    result: InputBatchResult

    def __init__(
        self,
        message: str,
        *,
        status: int,
        result: InputBatchResult,
        body: object = None,
        retry_after: float | None = None,
        request_id: str | None = None,
        allow: str | None = None,
        www_authenticate: str | None = None,
        method: str | None = None,
    ) -> None:
        super().__init__(
            message,
            status=status,
            body=body,
            retry_after=retry_after,
            request_id=request_id,
            allow=allow,
            www_authenticate=www_authenticate,
            method=method,
        )
        self.result = result


class ModelProviderError(APIError):
    """The model provider refused an agent run's model call (402, 404, 413).

    Raised by :meth:`~mandala_computer.Computer.agent` and
    :meth:`~mandala_computer.Computer.agent_once` (and their async twins) for a
    402 whose message starts with ``model API: ``: it is the model provider's
    billing refusal, and it means the account behind your ``model_key`` has a
    billing problem. A 402 that carries ``top_up_url`` is the account's AI
    credits for a funded run, and is :class:`InsufficientCreditsError` instead.
    A 402 with neither, on an OpenAI run, is your Mandala plan or pay-as-you-go
    balance refusing to resume a computer that was suspended during the run,
    and is :class:`PlanLimitError`.

    Raised as well for a 404 or a 413 the model API answered, which the platform
    relays with the same prefix. A 404 there is usually a
    ``model`` name the provider does not know, and a 413 a request the provider
    found too large; neither is a missing computer or a transfer to page. The
    platform's own 404 and 413 on these routes carry no prefix and stay
    :class:`NotFoundError` and :class:`FileTooLargeError`. :attr:`status` says
    which one this is.

    Only on a run with your own ``model_key``. A FUNDED run's provider failure
    arrives with the provider's status and the platform's own sentence
    ``Mandala AI is unavailable`` in place of the provider's words, and a 401,
    402, 403, 404 or 413 said that way is a plain :class:`APIError`: there is
    no model account of yours to fix, and the table's class would blame your
    API key, your role, the computer or the request.

    A subclass of :class:`APIError` and not of :class:`PlanLimitError`, so a
    handler written for the plan does not catch it and tell the caller to
    upgrade something that is not the problem. Fix the model account, the model
    name or the request, then run again; :func:`is_transient` answers ``False``.
    Whatever the run had already done rides on :attr:`~MandalaError.agent`, as
    on any other mid-run failure.
    """


class FileTooLargeError(APIError):
    """More than one request carries, in either direction (413).

    Named for the case it was written for and now raised by three routes, only
    two of which move a file. :meth:`~mandala_computer.Computer.clipboard` is
    the third: a selection past 128 KiB is refused rather than truncated, and
    **the paging remedy below does not apply to it** — there is no ``Range`` on
    a clipboard, so the text is either under the cap or out of reach. The name
    stays because renaming a public exception breaks every caller catching it;
    read the message, which names the limit that actually applied.

    The file case, which is the rest of this docstring:

    A guest transfer larger than the 64 MiB one request moves.

    The ceiling is on what a single *request* moves, not on the file. The bytes
    cross the guest agent's one connection in chunks and a transfer holds it for
    as long as it takes, so the limit has to fall somewhere — and asking for a
    whole file bigger than that is what earns this.

    Which makes it a signpost rather than a dead end, on the read side.
    :meth:`~mandala_computer.Computer.read_file_part` applies the same ceiling to
    the *window* you asked for, so the file behind it may be any size, and
    :meth:`~mandala_computer.Computer.download_file` is that loop already
    written. The platform's own refusal says so too — it carries
    ``Accept-Ranges: bytes`` and names the header, because this is the one answer
    a caller gets precisely when they have a file too big to fetch and no reason
    yet to think there is another way to ask.

    An upload raises it too, and there it really is a limit on the file: ``PUT``
    takes no range. :meth:`~mandala_computer.Computer.write_file` refuses an
    oversized body before the request is made, with this class too: ``status``
    is ``413`` as the platform's would be, and ``method``, ``body`` and
    ``request_id`` are ``None`` because nothing was sent. That local refusal is
    also a :class:`ValueError`, which is what it raised before, so an
    ``except ValueError`` written for it still catches it.
    """


class _UploadTooLargeError(FileTooLargeError, ValueError):
    """``write_file``'s own refusal of a body over the ceiling, before any request.

    A :class:`FileTooLargeError`, so it is caught the way the platform's 413 is,
    and a :class:`ValueError`, which is what this refusal raised before
    (the same dual inheritance :class:`FileExistsError` uses). Private: catch
    either public class, never this one.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, status=413)


class RangeNotSatisfiableError(APIError):
    """The window asked for named no byte the file has (416).

    :attr:`size` is the file's real length, taken from the ``Content-Range`` the
    refusal carries. That header is the point of this status: the caller asked
    about a file whose length they did not know, and the number is what lets
    them ask again instead of guessing.

    ``size`` is legitimately ``0``. An empty file has no byte at any position, so
    *every* range against one is refused — which is why
    :meth:`~mandala_computer.Computer.download_file` reads a zero at offset zero
    as an empty file rather than as a failure. It is ``None`` only when the
    header was absent or unreadable, which is a hop in front of the platform
    having dropped it rather than the platform declining to say.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int,
        body: object = None,
        size: int | None = None,
        retry_after: float | None = None,
        request_id: str | None = None,
        allow: str | None = None,
        www_authenticate: str | None = None,
        method: str | None = None,
    ) -> None:
        super().__init__(
            message,
            status=status,
            body=body,
            retry_after=retry_after,
            request_id=request_id,
            allow=allow,
            www_authenticate=www_authenticate,
            method=method,
        )
        #: The file's length in bytes, or ``None`` if the refusal did not carry it.
        self.size = size


class GatewayTimeoutError(APIError):
    """A deadline passed before an answer came (504, 524).

    Two sources share it. A 504 whose body carries the platform's error is the
    platform's own deadline: a window action the computer accepted but did not
    report on, or an artifact read, capture or delete, or a result capture, that
    ran past its time limit. It may already have happened, so check the current
    state before sending it again. A 524, or a 504 with no such body, is a proxy
    that gave up before the platform answered.

    The rest of this is about the proxy. What ended was one hop's willingness to
    hold the connection open with no response crossing it, so anything the
    request had already set going carries on without it.

    Usually that means the platform received the request and is still working on
    it, which is what a 524 is: the edge connected, sent it, and gave up waiting
    for the answer. It is a strong default rather than a guarantee. A 504 can be
    raised by a hop that never reached the platform at all, and a 524 can end an
    upload whose body had not finished arriving — so before retrying something
    that *creates* rather than reads, check whether the first attempt took
    effect.

    One route is the exception outright: :meth:`~mandala_computer.Computer.agent_once`.
    An agent run is tied to its request, so the dropped connection stops the run
    where it was, and its usage and steps are lost with the response. Use
    :meth:`~mandala_computer.Computer.agent` or
    :meth:`~mandala_computer.Computer.agent_stream` for a run that may be long.
    A 504 the platform itself reports on that route — the model API's own
    ``timeout_error``, relayed with the run's usage and steps — is not this
    class: it is raised as a plain :class:`APIError`, with the run on
    :attr:`~MandalaError.agent`.

    The ceiling this reports is not the SDK's and not ``timeout``\'s: it belongs
    to whatever sits between the caller and the platform, and a proxy's limit is
    its own. A foreground :meth:`~mandala_computer.Computer.exec` sends nothing
    until its command ends, so a slow one can meet it. On a Linux computer,
    :meth:`~mandala_computer.Computer.start_exec` is the way to run one: it
    answers as soon as the command has started and is polled afterwards, so no
    request is ever held open for the length of the work.

    Where the abandoned request was an ``exec``, the command keeps running, which
    is why the next call on that computer often raises :class:`ConflictError` —
    the guest agent is still busy with it. That is the earlier command, not a
    second failure. A read that met the ceiling started nothing and leaves
    nothing behind.

    ``str(e)`` is the platform's own message whenever it sent one. A gateway
    status usually arrives from an intermediary with an empty or HTML body, and
    that is what the SDK's own wording is for; a hop that answers in this
    surface's JSON has said something more specific than the SDK could, and it
    is kept.
    """


class OriginResponseError(APIError):
    """520 — the platform answered a proxy with something it could not read.

    Sits between the other two edge failures and must not be filed with either,
    because the question a caller is really asking is whether their work
    happened, and this is the one status whose honest answer is "unknown".

    A 524 means the request arrived and is still being worked on. 521-523 mean it
    almost certainly never arrived. A 520 means it **did** arrive and the
    exchange then broke on the way back: an empty or unreadable response, a
    connection dropped before headers, an origin that crashed part-way. So the
    work may have been carried out in full, in part, or not at all, and no
    answer may ever have been produced to lose.

    Which makes a blind retry the thing to be careful about. Re-sending a read
    costs nothing; re-sending a create can leave two computers where one was
    meant, both consuming resources, on the strength of a failure that said the
    first one never happened. Look before retrying anything that makes something.

    This one was filed with :class:`OriginUnreachableError` at first, on the
    reading that the whole 52x range is the edge failing to reach the platform.
    It is not, and the message that came with it — "the request never arrived, so
    nothing was started" — was exactly the kind of confident falsehood the rest
    of this work exists to remove, pointed the other way.
    """


class OriginUnreachableError(APIError):
    """521-523 — a proxy in front of the platform could not reach it.

    One of four classes for an edge failing rather than the platform refusing,
    and they are four because a caller asking *did my work happen* needs four
    answers. :class:`GatewayTimeoutError` is a hop that stopped waiting, usually
    on a request the platform has. :class:`OriginResponseError` is 520, where the
    platform was reached and the exchange broke coming back. :class:`OriginTLSError`
    is a certificate that will never agree. This one is an origin that is down or
    unreachable — what a platform restart looks like from outside, and it clears.

    Almost always the request was never sent, so nothing was started and there is
    nothing left running to account for. *Almost*, rather than never: a 522 is a
    connection that timed out, and the edge can give up after one was
    established, so bytes already on the wire are not unsent because no
    acknowledgement came back. Retry a read freely; look before retrying
    something that creates.

    Every ``wait_*`` helper waits one of these out, which is a change: only
    :meth:`~mandala_computer.Computer.wait_for_guest` used to.
    :meth:`~mandala_computer.Computer.wait_until_built`,
    :meth:`~mandala_computer.Computer.wait_until_running` and
    :meth:`~mandala_computer.Computer.wait_for_move` read the control plane with
    no retry around it at all, so one of these mid-poll ended the wait and
    reported a machine that was coming up as one that never did (OPL-3724).
    :class:`OriginTLSError` is the sibling that is still never waited out, which
    is the whole reason it stopped sharing this class.

    Not in :func:`is_transient`, though, and that is the other half of the same
    change: *almost* never sent is not never, so an application replaying a
    create through one of these can end up paying for two computers.
    """


class OriginTLSError(APIError):
    """525, 526 — a proxy and the platform could not agree on TLS.

    Split from :class:`OriginUnreachableError`, which it used to share, because
    the two need opposite answers to "should I try again". An unreachable origin
    is a passing outage; an expired or mismatched certificate fails identically
    on every retry, and is a deployment somebody has to go and fix.

    Being its own class is what lets the ``wait_*`` helpers act on that. Sharing
    one meant the fatal set could not name it, so
    :meth:`~mandala_computer.Computer.wait_for_guest` retried a certificate
    failure for its full 180 seconds and then reported "the guest did not
    respond" — losing the cause, the class and the three minutes, while this
    error's own message said to report it rather than wait it out.
    ``_is_transient_for_poll`` names it now, on behalf of all four waits.
    """


class RateLimitError(APIError):
    """Too many requests, too fast (429).

    Every route on this surface is metered, including the ones that go on to
    answer 404 — the meter runs before the allowlist, the role gate and the
    forward, so a burst of anything counts against the same budget. The budget
    is counted in cost units, not requests: a plain read costs 1, a listing or
    a call into a computer (``exec()``, ``screenshot()``, input) 5, a power
    change, a file transfer or ``account.read()`` 10, a snapshot 50, and a
    create, clone, restore, move, template build or agent start 100. These cost
    25: ``usage.read()`` and ``credits.read()``, reading or exporting the audit
    log, creating or updating a public URL, creating or revoking an API key,
    creating or updating an agent schedule (``pause()`` and ``resume()`` are
    updates), setting or clearing a computer's snapshot schedule, and creating,
    updating, rotating or testing a webhook. One API key gets half of the
    account's budget, and :attr:`limit` and :attr:`remaining` are in these
    units.

    Its own class rather than a bare :class:`APIError` because the remedy is to
    slow the request cadence:
    :attr:`retry_after` carries the ``Retry-After`` header in seconds. Sleeping
    that long and repeating the request is the whole remedy — except for a 429
    the model API answered an agent run with after the run had already taken
    steps, where repeating the request repeats those steps too;
    :func:`is_transient` answers ``False`` for that one.

    A 429 the platform's edge answers itself, before the request reaches the
    API (too many requests or connections from one address or, from inside a
    computer, from all the computers on its host together), carries no
    ``Retry-After``, no budget headers and no JSON body, so :attr:`retry_after`
    is ``None``. Nothing was done and resending is safe, but back off on your
    own, doubling the wait between retries.

    The platform's budget headers ride on it too: :attr:`limit`,
    :attr:`remaining` and :attr:`reset` are ``RateLimit-Limit``,
    ``RateLimit-Remaining`` and ``RateLimit-Reset``. The platform sends the same
    three on successful answers as well, and the SDK does not surface those; an
    ``httpx`` response event hook on the ``http_client`` you pass the client
    can read them (see the README's Errors section).

    Which is what the ``wait_*`` helpers do with it, and why this left the fatal
    set in OPL-3724. It was named there for a real reason — a rate limit clears
    only on the server's cadence, and a poll loop substituting its own faster
    one makes a short limit into a longer one — but honouring the header is the
    remedy for that, and failing a wait the caller asked for is not.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int,
        body: object = None,
        retry_after: float | None = None,
        request_id: str | None = None,
        allow: str | None = None,
        www_authenticate: str | None = None,
        method: str | None = None,
        limit: int | None = None,
        remaining: int | None = None,
        reset: int | None = None,
    ) -> None:
        super().__init__(
            message,
            status=status,
            body=body,
            retry_after=retry_after,
            request_id=request_id,
            allow=allow,
            www_authenticate=www_authenticate,
            method=method,
        )
        #: The budget binding on this request, from ``RateLimit-Limit``: the
        #: per-key half of the account's budget, or the account-wide figure when
        #: other keys have spent more of it. ``None`` when the header was absent
        #: or not a whole number, which includes every 429 reported from inside
        #: an agent stream. ``None`` too on a 429 the model API answered an agent
        #: run with, streaming or not (the platform prefixes its message
        #: ``model API: ``): that limit is the model provider's, on the account
        #: behind ``model_key``, and the Mandala budget these headers describe
        #: did not refuse the call. ``None`` too on every 429 the platform's edge
        #: answers itself.
        self.limit = limit
        #: What was left of that budget, from ``RateLimit-Remaining``; ``None``
        #: as for :attr:`limit`.
        self.remaining = remaining
        #: Seconds until that budget has refilled, from ``RateLimit-Reset``;
        #: ``None`` as for :attr:`limit`.
        self.reset = reset
        #: Seconds to wait before retrying, from ``Retry-After``.
        #:
        #: ``None`` where there was no usable header. Expect that in three
        #: cases: a 429 the platform's edge answered before the request reached
        #: the API (too many requests or connections from one address or, from
        #: inside a computer, from all the computers on its host together),
        #: which has no JSON body and no ``Retry-After`` or ``RateLimit-*``
        #: headers, so :attr:`limit`, :attr:`remaining`, :attr:`reset` and
        #: ``request_id`` are ``None`` too; a 429 the agent loop reported from
        #: inside a stream, where the response was a 200 and the refusal is an
        #: event in its body; a model provider's limit relayed without a wait.
        #: In all three, back off on your own, doubling the wait between
        #: retries; never pass this value to ``sleep`` unchecked.
        #:
        #: On a 429 the model API answered a non-streaming agent run with, this
        #: is the model API's own wait, which the platform forwards as
        #: ``Retry-After``; if the model API named none, it is ``None`` there too.
        self.retry_after = retry_after


class MethodNotAllowedError(APIError):
    """The path does not accept this method (405). See the received Allow header."""


class ConflictError(APIError):
    """The request was fine; the moment was not (409).

    WHETHER RETRYING HELPS IS IN THE BODY, NOT THE STATUS. Read
    :attr:`~APIError.reason` first: ``contention`` and ``starting`` clear on
    their own; ``unavailable`` means the computer is not running and only
    starting it helps; ``unsupported`` means this computer cannot do it at all;
    ``exists`` is a create-only upload whose path is taken. Absent, or a word
    this version does not know, means no classification was given.

    Many of these describe something in flight that this operation cannot run
    alongside, and clear by waiting:

    - the computer's disk is still being copied from a snapshot or another
      computer (see :meth:`Computer.wait_until_built`)
    - a snapshot of it is being taken, or one is already being taken
    - it is already being deleted
    - a snapshot being deleted is one another is chaining onto
    - the guest agent has not answered yet, in the first seconds of a start —
      so retrying is the remedy, and giving up here abandons a machine that was
      about to answer
    - another operation is holding that computer's guest agent
    - something is driving the guest at the moment a suspend was asked for, or
      a suspend has committed to the computer a request just arrived for — the
      retry resumes it, which is what the caller wanted

    A ``template_image_preparing`` body requires an explicit continuation:
    inspect ``body["preparation"]`` for state and error, then wait
    :attr:`retry_after` seconds and repeat the original create arguments,
    including the same template, with the returned ``template_transfer`` token
    when appropriate. Failed preparation needs diagnosis first. The token is
    not create idempotency; stop after success and do not replay lost responses.
    :func:`is_transient` returns ``False`` for this refusal.

    Distinct from :class:`PlanLimitError`, which will not clear on its own, and
    from a plain :class:`APIError`, which usually will not either. A guest agent
    that stays silent past its boot window stops being a conflict and becomes a
    502 :class:`APIError`, so a retry loop on this exception terminates rather
    than being told "still booting" forever.

    Not all of them, and the platform says so: a refusal that clears describes
    a passing state, and one that does not describes a decision about the
    request, or a state that only a different call will change. This docstring
    once said "every one" of them, which made a resize past what a host can run
    something to retry forever.

    - :class:`MoveRequiredError`, which has a class of its own.
    - :class:`FileExistsError` and :class:`CreateOnlyConflictError`, a
      create-only upload refused.
    - A refusal carrying ``unavailable`` — a guest route against a computer
      that is stopped or suspended — or ``unsupported``. Neither has a class of
      its own and neither needs one: :func:`is_transient` reads the word and
      answers ``False`` without a caller matching on the sentence (OPL-3898).
    - A seventeenth background command on one computer answers 409 with no
      ``reason``. The sixteen already running may be long-lived servers, so
      waiting does not necessarily help: stop one of the handles you hold.
    - A delete confirmed with ``expect`` against a set of snapshots that has
      since changed: read the holdings again and confirm the new fingerprint.
    - A restart of a suspended computer (start it to resume the session, or stop
      it to discard it), and a suspend of one that is not running (start it
      first).
    - Public URL refusals: ``LABEL_TAKEN`` (the label is taken, blocked, or
      was ever another account's) and ``PUBLIC_URL_LIMIT`` (the computer has as
      many as its plan allows). Webhooks at the account's subscription cap, a
      test of a disabled webhook, an SSH key already registered and the SSH key
      limit are the same kind: none carries a ``reason``.
    - ``code`` ``store_not_encrypted``: a new computer or a clone would have
      been placed on a host not verified right now as encrypting its storage,
      and the platform makes new computers only on verified hosts. Nothing was
      done. A create sent again (same idempotency key) may be placed on
      another host; a clone's source is unchanged, and a later retry may work
      once its host is verified again, or contact support. A build refused for
      the same reason answers 503 and raises :class:`UnavailableError`, not
      this class.

    :func:`is_transient` answers ``False`` for a 409 with no word, unless its
    ``code`` is ``idempotency_in_progress`` or ``WORKSPACE_MOVING``, which the
    platform documents as passing (OPL-5974). It answered ``True`` before, on
    the theory that most clear, and a retry loop built on it spun on every one
    of the refusals above until its deadline. A 409 that clears by waiting
    carries ``reason`` ``contention`` or ``starting`` (a computer whose disk is
    still being copied is one), which :func:`is_transient` already answers
    ``True`` for.

    Apart from the two codes above, a 409 with no word is normally not one
    that waiting fixes, so read its message for the step it names rather than
    looping. Three can still end without a change from you, and
    :func:`is_transient` answers ``False`` for them on purpose, because sending
    the same request in a loop is not the answer to any of them:

    - ``code`` ``TRIAL_CREATE_PENDING``: wait for that trial's computer to
      finish being created rather than creating again.
    - ``code`` ``store_not_encrypted``, described above: try a create once or
      twice, and a clone later.
    - A macOS create whose message begins ``The Mac assigned to this account``,
      with no ``code`` and no ``reason``. Nothing was created. When the message
      says that Mac is halted, draining or not answering, a create sent later
      can succeed once it is back in service; sent again at once it answers the
      same. When it says the Mac is no longer registered, or is not registered
      as a Mac, waiting does not help: contact support.
    """


class MoveRequiredError(ConflictError):
    """This resize needs the computer moved to another host first (409).

    Growing ``ram_mb`` past what the computer's current host can run is refused
    with an OFFER rather than an ending: the platform puts a ``move`` object on
    the body, because another host in the same region may be able to run that
    size and :meth:`~mandala_computer.Computer.relocate` is how you agree to go
    there.

    :attr:`move_possible` is the whole branch, read off the body here so that no
    caller has to: ``move.required`` is true either way, and it is the second
    field that says whether there is anything to do.

    - ``True`` — somewhere in the region can run it.
      :meth:`~mandala_computer.Computer.relocate` with the same sizing arguments
      moves the computer and applies the size on arrival. It copies the disk to
      different hardware, which is why it is a separate call rather than
      something a resize does to you quietly, and the computer has to be
      stopped.
    - ``False`` — nothing in the region can run that size at all. There is
      nowhere to move to; ask for less.

    NOT worth retrying either way, which is what earns it a class: it is a
    :class:`ConflictError` by status and the opposite of one by nature. The host
    cannot run that size and will not grow, so the same request answers the same
    way for as long as the computer is where it is.

    A subclass rather than a sibling, so that ``except ConflictError`` written
    before this existed still catches it. What changes is only what a caller
    should do about it.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int,
        body: object = None,
        move_possible: bool,
        retry_after: float | None = None,
        request_id: str | None = None,
        allow: str | None = None,
        www_authenticate: str | None = None,
        method: str | None = None,
    ) -> None:
        super().__init__(
            message,
            status=status,
            body=body,
            retry_after=retry_after,
            request_id=request_id,
            allow=allow,
            www_authenticate=www_authenticate,
            method=method,
        )
        #: Whether a host in this region could run the size that was asked for.
        self.move_possible = move_possible


class FileExistsError(ConflictError, builtins.FileExistsError):
    """A create-only upload found something already at the path (409).

    ``write_file(path, data, overwrite=False)`` asks the platform to create the
    file only if nothing is at ``path``. When something is, the answer is 409
    with ``reason`` ``"exists"`` and this request wrote NOTHING — the file that was
    there is untouched.

    Its own class for the reason :class:`MoveRequiredError` has one: it is a
    :class:`ConflictError` by status and the opposite of one by nature. A
    conflict clears by waiting; this clears only when the caller decides — pick
    another path, or send the write again without ``overwrite=False`` to replace
    the file on purpose. :func:`is_transient` says ``False`` to it.

    A subclass of :class:`ConflictError`, so ``except ConflictError`` written
    before this existed still catches it, and of Python's built-in
    :class:`FileExistsError`, so an ordinary handler for that catches it too —
    the same pairing :class:`ConnectionError` and :class:`TimeoutError` make
    with their built-ins.

    "Nothing was written" is about THIS request. A create-only upload whose
    earlier attempt lost its response may well have written the file itself, and
    the retry then meets its own file here. If an earlier attempt's outcome was
    unknown, read the file and compare it before choosing another path or
    overwriting.

    Raised only for the platform's explicit ``reason`` ``"exists"``, so the
    class is the claim: something is at the path. A create-only 409 whose
    reason could not be read is :class:`CreateOnlyConflictError` instead, which
    claims nothing about the path.
    """


class CreateOnlyConflictError(ConflictError):
    """A create-only single-request write refused with 409 whose reason could not be read.

    Raised by ``write_file`` only. A resumable-upload chunk's reasonless 409
    (``write_file_chunk`` and ``upload_file``) is an offset or metadata
    conflict with what is staged, and is raised as :class:`ConflictError`.

    ``write_file(path, data, overwrite=False)`` is answered 409 ``exists``
    (:class:`FileExistsError`) or 409 ``unsupported`` when it is refused. A 409
    can also arrive with no usable reason: the body interrupted in flight,
    empty, a proxy's page instead of the platform's JSON, or JSON whose
    ``reason`` is missing, not a string, or blank. That refusal is raised as
    this class, with :attr:`~APIError.reason` ``None`` and a message saying the
    reason is unknown. It does NOT say the path is taken, and it is NOT
    Python's built-in :class:`FileExistsError`, so a handler for that does not
    swallow it.

    Final, not transient: :func:`is_transient` says ``False`` to it. Sending the
    same create-only write again repeats a refusal that was not said to clear,
    and a delayed retry after the path is cleared could create the file when no
    one expected it. Read the path to find out what is there before deciding.
    The raw body stays on :attr:`~APIError.body` for diagnostics.
    """


class ComputerNotRunningError(ConflictError):
    """A ``no_wake`` transfer found the computer not running (409).

    ``read_file(..., no_wake=True)`` and its siblings ask the platform to refuse
    rather than resume a computer that is stopped or suspended, and it refuses
    with a 409. The reference documents that refusal as carrying no ``reason``,
    so without this class it would be an ordinary :class:`ConflictError`, which
    :func:`is_transient` called worth sending again before OPL-5974, while
    nothing but a start will change the answer.

    Raised for a no-wake request's 409 whose ``reason`` is missing or
    ``"unavailable"``. Final: :func:`is_transient` says ``False``. Start the
    computer, or send the transfer without ``no_wake`` to let it resume one.
    A subclass of :class:`ConflictError`, so existing handlers still catch it.
    """


class UnavailableError(APIError):
    """Something between the request and a hypervisor could not be reached (503).

    Universal on this surface rather than particular to listings, because every
    route on it ends at a hypervisor. Four things raise it:

    - **A listing would have been short.** ``GET /computers``, ``GET
      /snapshots`` and ``GET /builds`` fan out across every hypervisor holding
      something of yours, so one that cannot be reached makes the answer
      incomplete, and the platform fails closed rather than answering a short
      200. A short list is not a smaller truth — it reads exactly like the
      missing rows were deleted, and the obvious next thing a script does with a
      computer that has disappeared is tidy up after it. Pass
      ``allow_partial=True`` to take the short answer knowingly, which returns a
      :class:`~mandala_computer.Listing` whose
      :attr:`~mandala_computer.Listing.is_complete` is False. Three listings and
      not two since OPL-3840: the builds one always answered this way and
      documented no way out, which made it strictly less available than the
      other two.
    - **The host holding one named computer is unreachable.** Every route that
      names a computer answers this rather than a 404, on the same reasoning:
      the computer has not gone anywhere. So ``start()``, ``exec()``,
      ``screenshot()`` and the rest can all raise it, and none of them takes an
      ``allow_partial``, because there is no partial version of them.
    - **A create or a resize could not check the plan**, because the fan-out
      that counts what you already hold came back short.
    - **The host has no room for another guest**, which clears when something
      on it stops. Not so on a Mac: an account's macOS computers live on one
      Mac, which holds at most two, counting stopped, suspended and building
      ones, and keeps each one's memory aside until it is deleted. A macOS
      create or clone past that usually carries :attr:`~APIError.code`
      ``host_full``. Nothing was created, sending it again answers the same,
      and stopping or suspending a computer does not help: delete one of the
      account's macOS computers (never the one being cloned) or, for a create
      when there are fewer than two and memory is short, ask for less
      ``ram_mb``.

    ``builds.start()`` can also answer 503 with ``code``
    ``store_not_encrypted``: no builder verified as encrypting its storage is
    taking builds right now. Nothing was sent and no build was charged, so
    sending the same build again later is safe; unlike most 503s to a change,
    its outcome is known. :func:`is_transient` still answers ``False``: it
    does not clear in a moment, so do not resend it in a loop.

    None of these is a fault on the caller's side, which is why this is its own
    class rather than a bare :class:`APIError`. Unlike :class:`ConflictError`,
    which is about something in flight on your own resources, this is about
    something we have to clear.

    A READ answered this way can be sent again shortly. A CHANGE answered this
    way may or may not have happened — a failure after the request was sent is
    answered the same way, with or without a warning in the message — so read
    the current state before sending anything that is not safe to repeat, such
    as a create, a command or a delete. :attr:`~APIError.method` says which the
    request was, and :func:`is_transient` answers ``True`` only for a read.
    This SDK's own ``retries`` never replays a change, whatever it answered.

    One exception to both, and it says so in :attr:`~APIError.reason`. The
    calls that start an agent run —
    :meth:`~mandala_computer.Computer.agent`,
    :meth:`~mandala_computer.Computer.agent_stream`,
    :meth:`~mandala_computer.Computer.agent_once`,
    :meth:`~mandala_computer.Computer.start_agent_run` and
    ``agent_runs.start()`` — answer a 503 with ``reason`` ``"draining"`` and a
    :attr:`~APIError.retry_after` while the platform is about to restart for an
    update (OPL-6094). That refusal comes before anything starts: nothing ran,
    nothing was charged, and runs already going are not affected. So
    :func:`is_transient` answers ``True`` for it, and a client constructed with
    ``retries`` sends the same call again itself after the wait, within the
    same number of attempts and the same cap on how long one wait may be.
    """


class ConnectionError(MandalaError, builtins.ConnectionError):
    """The request never left. Nothing was dispatched, so anything may be replayed.

    A DNS failure, a refused connection, a TLS handshake that did not finish.
    Safe to retry without changing the request, which is what
    :func:`is_transient` says about it.

    **Narrower than it used to be**, and the narrowing is the point. This class
    once wrapped every ``httpx.RequestError``, which includes ``ReadError`` and
    ``RemoteProtocolError`` — failures that happen *after* the request reached
    the platform. Those wear the opposite outcome: the platform may well have
    acted, and the answer is what was lost. They now get
    :class:`ConnectionInterruptedError`, which is a subclass, so
    ``except ConnectionError`` still catches both.

    Its own class for :class:`TimeoutError`'s reason: ``httpx.RequestError`` is
    not a :class:`MandalaError`, so this used to leave here as a bare
    ``MandalaError`` — catchable by the SDK-wide handler and by nothing more
    specific. It is also both a :class:`MandalaError` and Python's built-in
    :class:`ConnectionError`, so either handler catches it.

    Named to match, and to be the same thing as, ``ConnectionError`` in
    mandala-computer-typescript and ``ConnectivityError`` in
    mandala-computer-mcp. All three now name it in the same retry predicate
    (OPL-3724), and until this class existed this SDK could not. A request
    timeout is one here as it is in the TypeScript SDK:
    :class:`RequestTimeoutError`, a :class:`ConnectionInterruptedError`, where
    that SDK raises its ``ConnectionInterruptedError``.
    """


class ConnectionInterruptedError(ConnectionError):
    """The request was dispatched and the answer was lost. Outcome unknown.

    A socket that resets while the response body is being read, a protocol
    error on the way back, a write that failed with part of the request already
    out. The shared property is the one that matters: the platform may have
    received the request and acted on it, and nothing in the error says whether
    it did.

    So this is **fatal** to :func:`is_transient` and transparent to
    ``_is_transient_for_poll``, and the split is the same one OPL-3724 made for
    502 and 504. Its reasoning applies here unchanged, and this case had escaped
    it only because it wears a class whose name says the request never left.
    ``computers.create()`` reaches the platform, the platform builds the
    computer, the socket dies mid-response: a caller asking
    :func:`is_transient` used to be told yes, replayed the create, and paid for
    two computers (OPL-3855).

    A **subclass** rather than a sibling, which is what keeps this from breaking
    anyone. ``except ConnectionError`` still catches it, and so does
    ``except builtins.ConnectionError``, so existing handlers and
    ``_is_transient_for_poll``'s floor need no change; only the one predicate
    that promises a blind replay had to learn the difference. It is the same
    shape :class:`MoveRequiredError` has under :class:`ConflictError`, for the
    same reason: a case that is genuinely a kind of its parent and genuinely
    answers one question the other way.

    httpx is what makes the split possible here, and it is the friendliest of
    the three transports for it — ``ConnectError`` and ``ConnectTimeout`` name
    the connect phase outright, where the TypeScript clients have to read
    undici's cause chain. See ``_request_failed`` in ``_client.py``.

    The poll predicate still rides it out, and that is not an oversight. The
    ``wait_*`` helpers replay reads — a computer read, an ``exit 0`` probe — and
    a read whose outcome was lost can simply be read again. Only a caller who
    might be replaying a **write** needs the distinction, which is exactly the
    caller :func:`is_transient` is exported for.

    A request that outran the client's timeout is one too, as
    :class:`RequestTimeoutError`: a deadline that fires says nothing about
    whether the request went out.
    """


class TimeoutError(MandalaError, builtins.TimeoutError):
    """The SDK stopped waiting.

    Two things raise it: a wait helper that gave up before the computer reached
    the expected state, and a request that outran the transport's budget for it.
    The second arrives as :class:`RequestTimeoutError`, which is also a
    :class:`ConnectionInterruptedError`; a wait helper raises this class itself.

    It is both a :class:`MandalaError` and Python's built-in
    :class:`TimeoutError`, so either the SDK-wide handler or an ordinary timeout
    handler catches it.

    Either way nothing has been cancelled — a command goes on running in the
    guest after the request carrying it is abandoned. What was lost is this
    call's view of the outcome, which is why, on a Linux computer, a command
    slower than its request wants :meth:`~mandala_computer.Computer.start_exec`
    rather than a longer deadline.
    """


class RequestTimeoutError(ConnectionInterruptedError, TimeoutError):
    """A request the client stopped waiting on: its deadline fired before the answer.

    The outcome is unknown, as for any :class:`ConnectionInterruptedError`:
    resend under ``err.idempotency_key``, which a keyed call's timeout carries,
    to learn how it went without doing it twice. Also a :class:`TimeoutError`,
    for code written before it existed, so ``except TimeoutError`` still
    catches it — and so does Python's built-in ``TimeoutError``.

    Matches ``ConnectionInterruptedError`` in mandala-computer-typescript, which
    raises that class for every request deadline. Not raised by the ``wait_*``
    helpers: a wait that gave up raises a plain :class:`TimeoutError`, because
    nothing about the request it was polling with is unknown.

    :func:`is_transient` answers ``False``, as it does for its parent, and the
    poll predicate rides it out, as it did when this was a plain
    :class:`TimeoutError`.
    """


class OperationFailedError(MandalaError):
    """A lifecycle operation :meth:`~mandala_computer.Operations.wait` was
    watching ended ``failed``.

    Not an :class:`APIError`: every request succeeded, and what failed is the
    step the platform was taking — a create that built a computer which would
    not boot, a clone whose disk copy did not finish, a move that went nowhere.
    So :func:`is_transient` says no to it, and waiting again answers the same.

    :attr:`code` is the part to act on, and one of them is not a failure of
    everything: ``resize_not_applied`` is a move that LANDED at the old size, so
    the computer is on another host and an ordinary resize finishes the job.
    """

    def __init__(self, operation: Operation) -> None:
        err = operation.error
        #: The platform's code, e.g. ``start_failed``; ``""`` if it named none.
        self.code: str = err.code if err is not None else ""
        #: The platform's sentence about it, for a person; ``""`` if it gave none.
        self.detail: str = err.message if err is not None else ""
        #: The operation as the last poll read it.
        self.operation = operation
        about = f" of {operation.computer_id}" if operation.computer_id else ""
        message = f"operation {operation.id} ({operation.kind}{about}) failed"
        if self.code:
            message += f": {self.code}"
        if self.detail:
            message += f" — {self.detail}"
        super().__init__(message)


class OutcomeUnknownError(MandalaError):
    """A call the platform accepted (``202``) whose end this SDK was asked to
    wait for and cannot: the answer named no operation to wait on (OPL-6761).

    Raised by :meth:`~mandala_computer.Snapshots.restore` with ``wait=True``
    when the platform accepted the restore but its answer carried no usable
    ``operation_id``. The restore may still be running, may have finished, or
    may have failed; nothing here says which. Read the computer (its
    ``status``) to see where it got to, or look the operation up with
    ``operations.list(idempotency_key=err.idempotency_key)``. Sending the same
    call again under :attr:`idempotency_key` does not start a second one.

    Not an :class:`APIError`: the request succeeded. So :func:`is_transient`
    says no to it.
    """

    def __init__(self, message: str, *, ack: LifecycleAck, idempotency_key: str) -> None:
        super().__init__(message)
        #: The platform's answer as it arrived; :attr:`LifecycleAck.raw` is its body.
        self.ack = ack
        self.idempotency_key = idempotency_key


def is_transient(err: BaseException) -> bool:
    """Whether an error is worth trying again without changing the request.

    The **public** answer, and the one this SDK did not have. Its caller is
    application code wrapping an arbitrary call in ``if is_transient(err):``
    — possibly a ``create`` — so it names only failures that both clear on
    their own *and* are safe to replay blind:

    * :class:`ConflictError` WHEN THE PLATFORM SAYS IT CLEARS — a ``reason`` of
      ``contention`` or ``starting``, or, on a body with no ``reason``, a
      ``code`` of ``idempotency_in_progress`` or ``WORKSPACE_MOVING``. Any other
      409 is ``False``: an absent ``reason`` means no classification, and many
      unclassified 409s are decisions about the request (a public URL label
      taken, a plan's limit reached, a duplicate SSH key) that answer the same
      way forever
    * :class:`RateLimitError` — a cadence, and the response usually says how long
    * :class:`UnavailableError` ON A READ — a hypervisor briefly out of reach.
      A 503 answering a CHANGE is not in the set: the platform documents that a
      change answered 503 may or may not have happened, since a failure after
      the request was sent is answered the same way. Read the current state
      before sending a create, a command, a delete or any other change again.
      An error whose request method is unknown (one built by hand, with no
      ``method``) is treated as a change.
    * :class:`UnavailableError` WITH ``reason`` ``draining``, whatever the
      method — a call that starts an agent run, refused while the platform is
      about to restart for an update (OPL-6094). The refusal comes before
      anything starts, so nothing ran and nothing was charged; send the same
      call again after :attr:`~APIError.retry_after`. Only the word at the top
      of the body counts, and not on an error that carries a run in
      :attr:`~MandalaError.agent` or a body that accounts for one (``usage``,
      ``steps``, ``steps_taken``, ``cost_usd``, ``thread_id``, ``agent``) —
      that run had started — nor on a body whose ``error`` is not a string, nor
      on an answer reached through a redirect, which answers another request
      than the one sent. The rule is read from the answer, not from the route:
      the platform sends ``draining`` only on the calls that start an agent
      run, and this relies on that, as it relies on ``contention`` and
      ``starting`` being meant.
    * :class:`UnavailableError` FROM ``set_clipboard``, ``window_action`` OR
      ``create_browser_connection`` WITH ``reason`` ``contention`` — the host
      could not hold the guest's answer just then. The window action was
      refused before it reached the computer, no connection was opened and no
      token issued, and the clipboard text is safe to send again even if the
      first write landed. The platform says it clears in about a second, to
      send it again after :attr:`~APIError.retry_after`. Only those calls: the
      same 503 on a synchronous command is not safe to send again, and the word
      must be at the top of the body, on an answer not reached through a
      redirect.
    * :class:`ConnectionError` — the request never left

    ``False`` whatever the status or ``reason`` for any failure that ends an
    agent run after it has taken a step: the steps are on the desktop, and
    sending the same prompt again repeats them. Read
    :attr:`~MandalaError.agent` before running again. The same failure before
    any step keeps its answer: nothing ran.

    One 409 used to escape that first bullet, and this predicate could not be
    made to see it: a clipboard read or write against a computer that is stopped
    or suspended does not clear on its own — ``start()`` is the fix, not another
    attempt — and nothing in the body told it apart from a conflict that is
    merely passing. The advice here was to read the message or bound the loop in
    attempts, which is prose-matching of exactly the kind OPL-3724 got three
    clients out of.

    The platform now says which kind it is. :attr:`APIError.reason` carries a
    word when one was sent — ``contention`` and ``starting`` clear on their
    own; ``unavailable`` (start the computer), ``unsupported``, ``exists`` and
    ``revoked`` never do — and it is consulted BEFORE the types below, because
    it is the more specific answer. Where it is absent, or is a word this
    version does not know, the platform is explicit that it means no answer
    given, which is what makes a new word safe to add later. On a 409 that is
    ``False`` unless the body's ``code`` is one of the two above: until
    OPL-5974 an unclassified 409 answered ``True``, which looped a caller's
    retry on a refusal that never clears. Every other type keeps its answer.

    ``starting`` is the two minutes after a start, a restart or a reboot from
    inside the guest, while its agent has not answered yet. A guest agent that
    is still silent after that is a 502, which is not in the set.

    That last line is now literally true, and it was not always. The class used
    to cover every ``httpx.RequestError``, a lost response body included, so
    this predicate told a caller replaying a create that the request had never
    completed when in fact it had been received and the *answer* was what went
    missing. :class:`ConnectionInterruptedError` carries that case now and is
    excluded below — the same decision as the paragraph after this one, applied
    to the one class it had missed (OPL-3855).

    Answered by TYPE, with no status numbers, and identical in all three clients
    as of OPL-3724. Before it, one question had three answers: this SDK named
    the *fatal* exceptions in ``_FATAL_WHILE_WAITING`` and retried the rest,
    mandala-computer-mcp matched classes plus a list of status numbers, and
    mandala-computer-typescript matched classes alone. Three mechanisms is how
    they drifted — and the numbers are what let it happen quietly, because a
    status can be added to a list without anyone saying which answer changed.

    Deliberately absent: 502, 504, 520-523, and :class:`TimeoutError`. Every one
    of them means the outcome is **unknown**, and "worth trying again" is not
    "the call definitely did not happen". Replaying a create through one is how
    one computer becomes two. The wait helpers still ride all of them out —
    they ask :func:`_is_transient_for_poll`, which can afford to, because it
    only ever replays a read.
    """
    if isinstance(err, MoveRequiredError):
        return False
    # A batch that stopped part-way: the actions before it ran, and sending it
    # again repeats them, whatever the status of what stopped it.
    if isinstance(err, InputBatchError):
        return False
    # A failure that ended an agent run which had already acted: replaying the
    # prompt repeats the steps it took, whatever the status or reason.
    if isinstance(err, APIError) and err._after_agent_steps:
        return False
    # An input batch refused with a body that could not be read: actions may
    # have run before it, and replaying would repeat them.
    if isinstance(err, APIError) and err._batch_outcome_unknown:
        return False
    # By class as well as by word: a create-only upload whose 409 carried no
    # usable reason has no ``reason`` at all, and is final whatever ``code`` its
    # body names, including one the ConflictError branch below would call
    # worth sending again.
    if isinstance(err, (FileExistsError, CreateOnlyConflictError, ComputerNotRunningError)):
        return False
    # A lost RESPONSE is not a request that never left, and only one of the two
    # is safe to replay blind. Same shape as the line above and the same reason:
    # a subclass of a branch below that would otherwise say yes (OPL-3855).
    if isinstance(err, ConnectionInterruptedError):
        return False
    # The platform's own word, where it sent one, ahead of the types below —
    # it is the more specific answer and it is the one that can tell the 409
    # that never clears from the two that do. Both memberships are tested
    # rather than one being inferred from the other, so a FIFTH word this
    # version has never heard of falls through to the type answer instead of
    # being read as permanent (on a 409, that is the code check at the end).
    # That fallback is the contract, not an oversight: the platform states that
    # a client must treat an unrecognised value as no answer given.
    # Only APIError owns the platform's shape-checked refusal classification.
    # Arbitrary exceptions may also happen to expose ``reason`` — including an
    # unhashable value — but that is neither this protocol nor retry advice.
    if isinstance(err, APIError):
        if err.status in (401, 402, 403, 404, 405):
            return False
        if isinstance(err.body, dict) and err.body.get("code") == "template_image_preparing":
            # Continuation requires the returned token and original create arguments.
            # The same code can also describe failed preparation; inspect its body.
            return False
        if err.status == 409 and err._body_lost:
            # Whatever the lost body said — a conflict that clears, one that
            # never will, or a keyed call never heard to end — is unknown, and
            # only the last is safe to guess against.
            return False
        if (
            err.status == 409
            and isinstance(err.body, dict)
            and err.body.get("code") == "idempotency_outcome_unknown"
        ):
            # A keyed call the platform never heard end (OPL-5127). A 409 with no
            # ``reason``, so the ConflictError branch below would call it worth
            # sending again — and the same key answers the same thing forever:
            # the computer is what says whether it happened. Its sibling
            # ``idempotency_in_progress`` carries ``reason: "contention"`` and IS
            # worth sending again: that is the wait for the first call's answer.
            return False
        reason = err.reason
        # The platform puts these words on the 409 that will clear (a guest
        # agent busy, a computer still booting) and on the 400 that says the
        # same thing to whoever lost the race to the running check. They are
        # not retry advice on a 401, a 402, a 403 or a 404, even if the body
        # happens to carry the word — this predicate is the public "safe to
        # replay, including a create" answer.
        # Nested run errors can describe completed work; a clearing reason
        # there remains diagnostic and cannot grant permission to replay it.
        if reason in _REASON_CLEARS and not (
            isinstance(err.body, dict) and isinstance(err.body.get("reason"), str)
        ):
            return False
        if reason in _REASON_CLEARS and (
            isinstance(err, ConflictError) or err.status in (400, 409)
        ):
            return True
        if reason in _REASON_PERMANENT:
            return False
    # The one 503 a change may be sent again after: a call that starts an
    # agent run, refused during a platform update before anything started
    # (OPL-6094). Ahead of the rule below, which would call a POST's 503 an
    # unknown outcome — which this one, by the platform's own word, is not.
    if _refused_while_draining(err):
        return True
    # A busy 503 the platform says is safe to resend: a clipboard write, a
    # window action or a browser-connection create (see _mark_busy_resendable).
    if isinstance(err, APIError) and err._busy_resendable:
        return True
    if isinstance(err, UnavailableError):
        # A 503 on a change is an UNKNOWN outcome, not a refusal: the platform
        # answers a failure after the request was sent the same way. Only a
        # read can be replayed blind.
        return err.method in _READ_METHODS
    if isinstance(err, ConflictError):
        # A 409 with no clearing word (handled above) is unclassified, and the
        # platform says so: absent means no classification, and treating 409 as
        # uniformly transient loops forever on the half that describe a decision
        # (a label taken, a plan's limit, a duplicate key). Only a code the
        # reference documents as passing makes one worth sending again
        # (OPL-5974).
        return err.code in _CODE_CLEARS
    return isinstance(err, (RateLimitError, ConnectionError))


#: The methods whose 503 :func:`is_transient` calls worth sending again.
_READ_METHODS = frozenset({"GET", "HEAD"})


#: The fields a body uses to account for an agent run: what it spent, the steps
#: it took, the thread it was kept in. The refusal while the platform updates
#: carries none of them, so a body that does is not that refusal — whatever
#: value a field holds, ``null`` and ``[]`` included.
_RUN_ACCOUNT_FIELDS = ("usage", "steps", "steps_taken", "cost_usd", "thread_id", "agent")


def _refused_while_draining(err: BaseException) -> bool:
    """Whether ``err`` is a call that starts an agent run, refused while the
    platform is about to restart for an update (OPL-6094).

    A ``503`` whose body says ``reason: "draining"`` at the top. The platform
    answers it before anything starts — nothing held, run, charged or
    recorded — so the same request is safe to send again after its
    ``Retry-After``, whatever the method. :func:`is_transient` answers ``True``
    for it, and the transport's ``retries`` resends it on the calls that ask.

    What it is not, read narrowly on purpose, because each of these would
    replay a request whose first sending may have done something:

    * a word nested under ``error``, which :attr:`APIError.reason` also reads.
      The top-level word is the platform refusing the request; a nested one
      belongs to whatever the envelope wraps, as :func:`is_transient` already
      says of ``contention`` and ``starting``. Nor a body whose ``error`` is
      anything but a string: the refusal's is a sentence, and an object there
      is some other envelope, which may carry a run's account inside it.
    * an error that carries a run in :attr:`~MandalaError.agent`. The refusal
      comes before the stream opens; a failure reported from inside a run that
      had begun is about a run that started, whatever word it carries, and
      sending the prompt again would start another.
    * a body that accounts for a run — any of :data:`_RUN_ACCOUNT_FIELDS`,
      ``agent`` among them. The refusal carries none of them, since nothing ran. A body that does is
      about a run that started, and it is read off the body rather than off
      :attr:`~MandalaError.agent` because the transport decides whether to
      resend before ``agent_once`` attaches that account to the error.
    * a response reached through a redirect (:attr:`APIError._redirected`):
      it answers the request the last hop made, not the one that was sent.

    Read from the answer alone, not from the route or the method — an error
    does not carry the path it answered. That is safe because the platform
    sends ``draining`` only on the calls that start an agent run, and this
    relies on it.
    """
    if not isinstance(err, APIError) or err.status != 503:
        return False
    if err.agent is not None or err._redirected:
        return False
    body = err.body
    if not isinstance(body, dict) or body.get("reason") != _REASON_DRAINING:
        return False
    if not isinstance(body.get("error"), str):
        return False
    return not any(field in body for field in _RUN_ACCOUNT_FIELDS)


def _mark_busy_resendable(err: APIError) -> None:
    """Mark a busy refusal the platform says to send again.

    A ``503`` whose body says ``reason: "contention"`` at the top, beside a
    string ``error``, on an answer not reached through a redirect: the host
    was already holding as much guest-agent output as it has room for. Called
    only by ``set_clipboard`` (the write's confirmation could not be read, and
    the same text is safe to send again), ``window_action`` (the action was
    not sent to the computer) and ``create_browser_connection`` (no
    connection was opened and no token issued), because nothing on the error
    names the route, and the same answer from a synchronous command is not
    safe to replay.
    """
    if err.status != 503 or err._redirected:
        return
    body = err.body
    if not isinstance(body, dict) or body.get("reason") != "contention":
        return
    if not isinstance(body.get("error"), str):
        return
    err._busy_resendable = True


#: The one value of a suspend refusal's ``suspend_outcome`` this version knows.
_SUSPEND_NOT_STARTED = "not_started"


def suspend_not_started(err: BaseException) -> bool:
    """Whether a refused ``suspend()`` was refused before it began saving.

    The platform puts ``suspend_outcome: "not_started"`` on a suspend refusal
    (a ``400``, ``409``, ``503`` or, on macOS, ``507``) made before this
    suspend attempt paused or saved anything: suspend again once whatever
    refused it has cleared (a shortage of disk space, for example, after a
    while). The same idempotency key can be used again, except after two macOS
    refusals, a ``507`` with ``code`` ``insufficient_storage`` and a ``503``
    with ``code`` ``suspend_failed``: their key is spent (it answers 409
    ``idempotency_outcome_unknown``), so send a new one. A call without
    ``idempotency_key`` always sends a new one. It says nothing about the
    computer's current state: a computer that was already suspended keeps its
    saved session even when a later suspend is refused this way.

    ``False`` for a refused suspend means the field is absent, and then this
    call may have saved a session. Whatever this returns, read the computer
    (:meth:`~mandala_computer.Computer.refresh`) before
    :meth:`~mandala_computer.Computer.stop`,
    :meth:`~mandala_computer.Computer.restart` or any other destructive
    lifecycle action: a stop discards a saved session. The status alone does
    not say whether saving began.

    Read from the top of the body only, and never on an answer reached
    through a redirect, which answers another request than the one sent.
    :func:`is_transient` is unchanged by it: it still answers ``False`` for a
    ``503`` to a change, and whether to send the suspend again is the
    caller's decision.
    """
    if not isinstance(err, APIError) or err.status not in (400, 409, 503, 507):
        return False
    if err._redirected:
        return False
    body = err.body
    return isinstance(body, dict) and body.get("suspend_outcome") == _SUSPEND_NOT_STARTED


#: The ``code`` values of a free trial's create, start or restart refused
#: before it was sent anywhere.
_TRIAL_UNAVAILABLE_CODES = frozenset({"TRIAL_FULL", "TRIAL_UNAVAILABLE"})


def trial_unavailable(err: BaseException) -> bool:
    """Whether this is a free trial's create, start or restart refused before
    it was sent anywhere.

    An :class:`UnavailableError` (503) whose ``code`` is ``TRIAL_FULL`` (every
    trial slot is in use; :attr:`~APIError.retry_after` says when to ask
    again) or ``TRIAL_UNAVAILABLE`` (trials are paused). Nothing happened and
    nothing was used up, unlike every other ``503`` answered to a change,
    whose outcome is unknown, so there is nothing to look for or clean up.

    :func:`is_transient` still answers ``False``: only one of the two clears
    in seconds, and sending a create again is the caller's decision. Read
    from the top of the body only, and never on an answer reached through a
    redirect, which answers another request than the one sent. A body that
    names an ``operation_id`` is evidence something was sent, and is not
    this; nor is one without a string ``error``.
    """
    if not isinstance(err, UnavailableError) or err.status != 503 or err._redirected:
        return False
    body = err.body
    if not isinstance(body, dict):
        return False
    code = body.get("code")
    if not isinstance(code, str) or code not in _TRIAL_UNAVAILABLE_CODES:
        return False
    if not isinstance(body.get("error"), str):
        return False
    return body.get("operation_id") is None


#: The 409 ``code`` values a wait gives up on at once, whatever else the body
#: says: a keyed call the platform never heard end (the computer, not another
#: poll, says whether it happened), and a template image still being prepared
#: (continuing needs the token and the create's own arguments).
_CODE_FINAL_TO_A_WAIT = frozenset({"idempotency_outcome_unknown", "template_image_preparing"})


def _poll_409_clears(err: APIError, settles: bool) -> bool:
    """Whether a 409 met by a poll is worth polling through.

    The platform's word decides where it sent one: a permanent word, or a code
    that is always final, ends the wait with that error; ``contention`` and
    ``starting`` (top-level only, as :func:`is_transient` reads them), or a
    code documented as passing, keep it polling. A 409 with neither is
    unclassified, and only a wait whose polled route documents a reasonless 409
    as the state it is waiting out (``settles``) keeps polling through one;
    every other wait ends on it, rather than spending the caller's deadline on
    a refusal that may never clear (OPL-6080).
    """
    body = err.body if isinstance(err.body, dict) else {}
    # The shape-checked code: a body's ``code`` that is not a string (``{}``)
    # is no code, rather than a TypeError out of the membership tests.
    code = err.code
    if code in _CODE_FINAL_TO_A_WAIT:
        return False
    if err.reason in _REASON_PERMANENT:
        return False
    top = body.get("reason")
    if isinstance(top, str) and top in _REASON_CLEARS:
        return True
    if code in _CODE_CLEARS:
        return True
    return settles


def _is_transient_for_poll(err: BaseException, *, settling_409: bool = False) -> bool:
    """The same words, a different question: whether a poll is worth making again.

    Asked only by the ``wait_*`` helpers, and deliberately private. They replay
    a computer read, a moves listing, a build read or an ``exit 0`` guest probe
    — idempotent, every one, and every one under a deadline the caller set.
    That pair of properties is a fact about what those calls *do* rather than
    about the error, which is why it cannot be published as the same ``True``.

    A deny-list, where :func:`is_transient` is an allow-list, and this SDK had
    the polarity right before either of the others: ``_FATAL_WHILE_WAITING``
    named what to give up on and waited out the rest. What it lacked was the
    second predicate beside it, so the same generosity could not be published,
    and three of the four ``wait_*`` helpers had no transience handling at all.

    The polarity follows from who pays for a wrong answer. Retrying something
    unretryable costs one poll interval and at worst the deadline the caller
    chose. *Not* retrying something that would have cleared costs a wait that
    reports a machine as unreachable while it was coming up — and under an
    allow-list every status the edge invents next lands there, silently, until
    somebody adds a class.

    The line is REQUEST versus MOMENT. A failure describing the request answers
    the same way forever and is fatal here; a failure describing the moment is
    what a poll exists to outlast. Fatal, therefore:

    * anything that is not a failed request. Only :class:`APIError`,
      :class:`ConnectionError` and :class:`TimeoutError` describe an exchange
      with the platform that did not work. A ``ValueError`` from a bug in this
      file is not a hypervisor being slow, and riding one out spends the
      caller's deadline before reporting the wrong cause; a bare
      :class:`MandalaError` is a verdict this SDK reached about a poll that
      *succeeded*, and polling through a verdict is a loop with a deadline on
      it. :class:`TimeoutError` is in the set for the transport's own give-up,
      which the next poll may well survive. That give-up arrives as
      :class:`RequestTimeoutError`, which is a :class:`ConnectionError` too —
      the class the TypeScript SDK raises for the same failure — so the
      clients no longer differ in how they spell it.
    * :class:`MoveRequiredError` — a decision about the size that was asked for.
    * :class:`OriginTLSError` (525, 526) — a certificate the edge and the
      platform cannot agree on fails identically on every retry, so waiting one
      out spends the whole deadline to report the wrong cause.
    * 524 — reached only by holding a request open past the edge's ceiling, so
      an identical retry reproduces it at the same place. It shares
      :class:`GatewayTimeoutError` with 504, which *is* worth another poll, and
      that is the one status still matched by NUMBER: a type cannot separate two
      statuses that share it.
    * anything below 500 that is not named. A 4xx is a request the platform
      refused on its merits — a bad body, a revoked key, a plan limit, a deleted
      id, an offset past the end of a file — and repeating it unchanged cannot
      change the answer. Three are named because they describe the moment
      instead: 409 (something in flight), 429 (a cadence) and 408, which RFC 9110
      defines as a request the client may repeat unchanged and which the edge in
      front of this surface does emit. A 409 polls through only when it says so
      — see :func:`_poll_409_clears`: a permanent word or an always-final code
      ends the wait, and a 409 with no word ends it unless ``settling_409`` says
      the polled route documents that 409 as the state being waited out.

      A 3xx goes with the 4xx, which is why the rule is ``>= 500`` rather than
      "not a 4xx": httpx is left on its default of not following redirects and
      every non-2xx is an error here, so a base URL missing its trailing path
      answered 301 and got polled until the deadline — half an hour ending in a
      timeout that named nothing about the redirect (adversarial review,
      OPL-3835, on the build wait this rule came from).

    Everything at 5xx polls through, 502 and 520-523 included: they mean the
    outcome is unknown, and a read whose outcome is unknown can simply be read
    again. 5xx has an UPPER bound as well as a lower one, and it is not
    decoration: httpx accepts any three-digit status, so a broken or hostile
    origin can answer 700 — which ``>= 500`` alone called a passing moment and
    polled until the caller's deadline (Codex adversarial review, OPL-3724).

    What the floor costs, said plainly: ``_not_an_object`` raises a bare
    :class:`MandalaError` for a proxy answering HTML where the platform's JSON
    should be, and that used to be waited out. It is now fatal to a poll, in all
    three clients. That is the better answer anyway — "answered text/html, not a
    JSON object" names the cause on the first poll, where riding it out spends
    the deadline to report a timeout that names nothing.

    :class:`RateLimitError` is the one entry that moved *out* of the old fatal
    set. It was there for a real reason — a rate limit clears only on the
    server's cadence, and a helper replacing that with its own faster poll makes
    a short limit into a longer one — but the fix for that is to honour
    ``retry_after``, which the poll loops now do, rather than to fail the wait.
    """
    if not isinstance(err, (APIError, ConnectionError, TimeoutError)):
        return False
    if isinstance(
        err,
        (
            MoveRequiredError,
            FileExistsError,
            CreateOnlyConflictError,
            ComputerNotRunningError,
            OriginTLSError,
        ),
    ):
        return False
    if isinstance(err, APIError):
        if err.status == 524:
            return False
        if err.status == 409:
            return _poll_409_clears(err, settling_409)
        if err.status in (408, 429):
            return True
        return 500 <= err.status < 600
    return True
