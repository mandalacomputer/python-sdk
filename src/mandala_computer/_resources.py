"""Resource collections hanging off the sync client."""

from __future__ import annotations

import builtins
import math
import re
import time
import warnings
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from datetime import date, datetime
from enum import Enum, auto
from typing import Any, Literal
from urllib.parse import unquote

from . import _api
from ._agent import AgentMessage, AgentProvider
from ._agent_records import AgentRun, AgentRunPage, AgentRunStatus, AgentThread, AgentThreadPage
from ._client import SNAPSHOT_DELETE_TIMEOUT, SNAPSHOT_POLL, Transport, build_stream_error
from ._computer import (
    Computer,
    _agent_route_error,
    _model_key_headers,
    _poll_delay,
    _ride_out,
    check_wait_args,
    ready_timeout,
)
from ._exceptions import (
    _REASON_CLEARS,
    _REASON_PERMANENT,
    APIError,
    ConflictError,
    FileExistsError,
    MandalaError,
    NotFoundError,
    OperationFailedError,
    OutcomeUnknownError,
    TimeoutError,
    _is_transient_for_poll,
)
from ._models import (
    AccountClosure,
    AccountClosureCancelled,
    AccountPolicy,
    AccountQuota,
    ApiKey,
    ApiKeyCreated,
    ApiKeyRevoked,
    AuditLogExport,
    AuditLogPage,
    BrowserProxy,
    BrowserProxyArgs,
    BuildProgress,
    CredentialGatewayBinding,
    CreditReport,
    EgressProxy,
    EgressProxyArgs,
    LifecycleAck,
    Listing,
    Move,
    NoBrowserProxy,
    Operation,
    OperationPage,
    PublicUrl,
    PublicUrls,
    PublishedTemplate,
    Retention,
    RetiredTemplates,
    Secret,
    SecretBindingArgs,
    SecretList,
    Size,
    Snapshot,
    SshKey,
    SshKeyChallenge,
    Template,
    TemplateBuild,
    TemplateCheck,
    UsageReport,
    Webhook,
    WebhookCreated,
    WebhookDelivery,
    Whoami,
    Workspace,
    WorkspaceDeleted,
    WorkspaceMember,
    build_contradiction,
    credential_gateway_bindings_from_api,
    move_rows,
)
from ._sse import SSEEvent

__all__ = [
    "Account",
    "AgentRuns",
    "AgentThreads",
    "ApiKeys",
    "AuditLog",
    "Builds",
    "Computers",
    "CredentialGatewayResource",
    "Credits",
    "Moves",
    "Operations",
    "PublicUrlsResource",
    "Secrets",
    "Sizes",
    "Snapshots",
    "SshKeys",
    "Templates",
    "Usage",
    "Webhooks",
    "Workspaces",
]


def _cleanup(call: Callable[[], object]) -> bool:
    """Run a compensating call, best effort: ``False`` when it failed, which
    the error that follows says."""
    try:
        call()
    except Exception:  # noqa: BLE001 — best effort; the caller's error says it failed
        return False
    return True


class _LastPoll(Enum):
    """What became of the most recent poll, in three states rather than two.

    ``observed: bool`` forced a claim the SDK cannot make (adversarial review,
    OPL-3835). A timeout that is CONSISTENT with this wait's own cap is not
    proof it fired: a caller-supplied transport can raise ``ReadTimeout``
    itself, and httpcore maps a phase's ``socket.timeout`` — which IS the
    builtin ``TimeoutError`` — onto the same named class. Saying "was still
    running" there asserts the fleet is fine on the strength of a stopwatch.
    """

    #: It answered. Whatever it said is current.
    ANSWERED = auto()
    #: It demonstrably did not answer — a refusal, a dropped connection, or a
    #: timeout this wait's cap cannot have caused.
    FAILED = auto()
    #: A timeout consistent with this wait's own deadline and with a transport
    #: failure alike. Neither side can be blamed, so the message blames neither.
    UNRESOLVED = auto()


def classify_poll_failure(
    err: BaseException, started: float, budget: float, ceiling: float | None
) -> _LastPoll:
    """Whether a failed poll says anything about the PLATFORM.

    ``ceiling`` is the client's own limit for the phase that timed out, or
    ``None`` where the phase cannot be named: "tighter" is a question about ONE
    phase, and a connect stall measured against a read timeout got it wrong in
    both directions (adversarial review, OPL-3835).

    Three things have to hold before a timeout is even a CANDIDATE for this
    wait's own cap: the phase must be nameable, the cap must have been the
    tighter of the two for that phase, and the request must have spent
    substantially all of the budget it was given — a timeout arriving at once
    exhausted nothing. Even then the answer is UNRESOLVED rather than "ours",
    because none of it rules out a transport raising the same class itself.
    """
    if not isinstance(err, TimeoutError):
        return _LastPoll.FAILED
    if ceiling is None or budget >= ceiling:
        return _LastPoll.FAILED
    if time.monotonic() - started < budget * 0.9:
        return _LastPoll.FAILED
    return _LastPoll.UNRESOLVED


EPHEMERAL_DOC = """Provision a computer for the duration of the block, then destroy it.

``create()`` deliberately does not do this. Deleting a computer destroys its
disk, so tying that to a ``with`` block is only safe when the block is
unambiguously the machine's whole lifetime — which is exactly what this method
declares and ``create()`` does not.

Cleanup runs even if the block raises, and does not displace the exception that
was on its way out: if the delete itself fails while the block is already
raising, the computer is reported with a warning rather than a second exception,
so what you catch is still your own error. That warning means a machine outlived
its block and still consumes resources.

A cleanup delete answered :class:`~mandala_computer.NotFoundError` is not a
failure, on either path: the block deleted the computer itself, nothing is
left to clean up, and there is nothing to warn about.
"""


def _names_egress_credentials(proxy: object) -> bool:
    """Whether an egress proxy — create's argument or a computer's record —
    names ``credentials_secret_id``, which is what makes it pending until the
    host holds the value."""
    if isinstance(proxy, EgressProxy):
        return proxy.credentials_secret_id is not None
    return isinstance(proxy, Mapping) and bool(proxy.get("credentials_secret_id"))


def _launch_start_admitted(data: Mapping[str, Any]) -> bool:
    held = data.get("running_ram_mb")
    return (
        isinstance(held, (int, float))
        and not isinstance(held, bool)
        and math.isfinite(held)
        and held > 0
    )


class Computers:
    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(
        self,
        *,
        allow_partial: bool = False,
        state: str | None = None,
        workspace_id: str | None = None,
    ) -> Listing[Computer]:
        """Every computer on the account, or every one in the key's workspace.

        No ``vnc`` on these rows — fetch one computer to get its desktop
        credentials, or call :meth:`Computer.refresh` on a listed one.

        ``allow_partial`` accepts a listing the platform knows is short. Without
        it a hypervisor that cannot be reached makes this raise
        :class:`~mandala_computer.UnavailableError` rather than answering short,
        because a short list is not a smaller truth: it reads exactly like the
        missing computers were deleted, and the obvious next thing a script does
        with a computer that has disappeared is tidy up after it. With it, the
        returned :class:`~mandala_computer.Listing` says so —
        ``is_complete`` — and the rows that could not be read carry
        :attr:`Computer.unreachable` and the identity the platform has on
        record, with nothing on them their host alone would know.

        ``state`` narrows to one :attr:`Computer.state`. Without it the listing
        is every computer that exists or may exist — ``live``, ``unreachable``
        and ``deleting``. ``deleted`` and ``lost`` are terminal, are answered
        from the platform's record alone since no host has them to list, and
        this is the ONLY way they are ever shown: a delete that was answered and
        a computer written off with its host are both invisible to the plain
        listing, which is why "it is not in the list" has never been the same
        statement as "it was deleted".

        ``state="unreachable"`` still needs ``allow_partial=True`` beside it.
        The platform marks any listing holding one of those rows short, and this
        method fails closed on that mark whatever was asked for — so the one
        narrowing that looks like it should not need the flag is the one that
        cannot do without it. The two terminal states need nothing: they are
        answered from the record alone and no host was asked, so there is no
        outage to acknowledge.

        ``workspace_id`` narrows the listing to one workspace (an id from
        :attr:`Client.workspaces`), or with ``"unassigned"`` to the computers in
        none, and combines with ``state``. A workspace the key cannot reach —
        another account's, one that does not exist, or any but its own for a
        key confined to a workspace — raises
        :class:`~mandala_computer.NotFoundError`, and so does ``"unassigned"``
        from a confined key.
        """
        data, incomplete = self._t.listing(
            _api.COMPUTERS,
            params=_api.computer_listing_params(
                allow_partial=allow_partial, state=state, workspace_id=workspace_id
            ),
        )
        return Listing.of(
            [
                Computer(self._t, c)
                for c in _api.computer_records(data or [], "GET", _api.COMPUTERS)
            ],
            incomplete,
        )

    def get(self, computer_id: str) -> Computer:
        path = _api.computer(computer_id)
        data = self._t.json_object("GET", path)
        return Computer(self._t, _api.computer_record(data, "GET", path))

    def create(
        self,
        *,
        name: str | None = None,
        size: str | None = None,
        template: str | None = None,
        template_transfer: str | None = None,
        cpu: int | None = None,
        ram_mb: int | None = None,
        disk_gb: int | None = None,
        start: bool = True,
        resolution: str | None = None,
        secrets: Sequence[SecretBindingArgs] | None = None,
        browser_proxy: BrowserProxyArgs | BrowserProxy | NoBrowserProxy | None = None,
        egress_proxy: EgressProxyArgs | EgressProxy | None = None,
        workspace_id: str | None = None,
        ends_at: datetime | str | None = None,
        ends_in_hours: float | None = None,
        idempotency_key: str | None = None,
    ) -> Computer:
        """Provision a computer.

        When a ``template_image_preparing`` refusal supplies a token, inspect
        ``error.body["preparation"]`` for its state and error first. After the
        returned ``error.retry_after`` delay (seconds), repeat every original
        create argument, including the same ``template``, and add the opaque
        ``template_transfer`` token from the body. A failed preparation needs
        diagnosis before any deliberate retry. Missing or malformed delay
        metadata is ``None``; it does not authorize an immediate retry.

        The token must be a nonempty string, requires a nonempty ``template``,
        and cannot be combined with ``size``. Its contents are sent unchanged.
        It preserves the selected build; it is not a create idempotency key.
        Stop after success and never blindly replay an ambiguous or lost
        response. ``is_transient`` returns ``False`` for this refusal because
        continuation requires an explicit decision and the returned token.

        Every create sends an ``Idempotency-Key`` (platform OPL-5127): a fresh
        one per call, or ``idempotency_key`` if you pass it. An error that
        leaves the outcome unknown — a dropped connection or timeout after the
        request went out, a ``5xx`` — carries the key it was sent with as
        :attr:`~mandala_computer.MandalaError.idempotency_key`. After a dropped
        connection or a timeout, calling ``create`` again with the same
        arguments and that key answers the first call's result instead of
        building a second computer, or a
        :class:`~mandala_computer.ConflictError` with
        :attr:`~mandala_computer.APIError.code` ``idempotency_in_progress``
        while it is still running (send it again later). After a ``5xx`` that
        names an :attr:`~mandala_computer.APIError.operation_id`, a resend under
        the key builds nothing: it raises a ``ConflictError``
        (``idempotency_in_progress`` or ``idempotency_outcome_unknown``) until
        the platform learns which computer the first call made, and then returns
        that computer. If that operation (:attr:`Client.operations`) ends
        ``failed`` with code ``lost``, no computer has been found for it. Read
        the operation rather than sending the create again under a new key,
        which may build a second computer. A ``5xx`` that names no operation may
        have been refused before the call was sent anywhere, which releases the
        key, and a resend under it is carried out. Resending under the same key
        is safe after any ``5xx``; a new key is what is not. Keys last 24 hours,
        and a key sent with different arguments raises an ``APIError`` (422).

        Anything omitted falls back to the template's defaults. Sizing is capped
        by the account's plan; exceeding a cap raises
        :class:`~mandala_computer.PlanLimitError` naming the limit.

        ``size`` is a named size from :meth:`Client.sizes` — a template and a
        CPU/RAM/disk shape together, and the shapes the platform keeps
        pre-booted, so naming one is the likeliest way to get a computer in
        about a second rather than a cold boot. It cannot be combined with
        ``template``, ``template_transfer``, ``cpu``, ``ram_mb`` or ``disk_gb``;
        sending both raises
        :class:`ValueError` before any request is made.

        ``resolution`` is ``"WIDTHxHEIGHT"`` or ``"WIDTHxHEIGHTxDEPTH"`` and
        defaults to ``"1280x800x24"``. It is a create-time choice and only a
        create-time choice: the screen is part of the machine QEMU builds, so
        changing it needs a new one, and there is no method that resizes a
        computer's display. Pick it deliberately if a model is going to drive
        this desktop — computer-use accuracy is resolution-sensitive, and every
        coordinate the model produces is in this space. On a macOS computer the
        screen size is fixed: leave ``resolution`` out (a plain size is ignored,
        one with a depth is a 400), and read :attr:`Computer.resolution` once it
        is running, because the create answer carries a placeholder.

        ``secrets`` binds secrets from the account (Settings → Credentials →
        Secrets), each a :class:`~mandala_computer.SecretBindingArgs` delivered
        into the desktop session each time the computer starts: as an
        environment variable (``env``) or as a file (``file``) under
        ``/run/mandala-secrets/user/files``, or on macOS
        ``/var/run/mandala-secrets/files``. Linux and macOS only (a Windows
        computer is refused with a 400 before anything is created), and only on
        a template whose image can receive them. On macOS the values arrive once
        the desktop is up, in every new zsh shell and ``exec``. At most 32, at
        most 8 of them as files, and no secret, variable or file name twice; a
        list the platform would refuse raises :class:`ValueError` before any
        request is made. Omitted, no ``secrets`` key is sent.

        ``browser_proxy`` sends the computer's browsers — Chromium, Chrome and
        Firefox, nothing else on it — through a proxy, a
        :class:`~mandala_computer.BrowserProxyArgs`. Linux only. A create
        carrying one is always a cold boot; wait with
        :meth:`Computer.wait_for_browser_proxy` before starting a browser that
        must use it. Which proxies are accepted is the platform's rule, and a
        value it refuses is its 400; only the shape is checked here. A template
        you published can carry a default proxy (``spec.browser_proxy``), and a
        create that leaves ``browser_proxy`` out (``None``) inherits it, exactly
        as if it had been sent: a cold boot. Pass
        :data:`~mandala_computer.NO_BROWSER_PROXY` to create the computer with
        none instead. A create from such a template, whatever it sends here,
        answers 409 with reason ``unsupported`` if its host cannot launch a
        proxy yet.

        ``workspace_id`` creates the computer in that workspace (an id from
        :attr:`Client.workspaces`) rather than the key's own, and names its
        ``secrets`` and an egress proxy's ``credentials_secret_id`` from that
        workspace's scope: its own secrets and the account-wide ones. Omitted,
        it goes in the key's workspace, or in none for an account-wide key. A
        workspace the key cannot reach — another account's, one that does not
        exist, or any but its own for a key confined to a workspace — raises
        :class:`~mandala_computer.NotFoundError`, and nothing is created.

        ``egress_proxy`` sends ALL of the computer's outbound TCP — ``exec``,
        terminals, package managers and browsers alike — through a proxy, an
        :class:`~mandala_computer.EgressProxyArgs`, taken on its host so nothing
        inside the computer can opt out. It fails closed (proxy down or
        refusing, or its credentials not on the host yet: the connection fails,
        nothing goes direct), drops UDP to the internet and ICMP, and leaves DNS
        lookups to the platform's resolver. Its ``credentials_secret_id`` names
        a secret holding ``user:password`` that is not bound to the computer and
        never reaches it. A create carrying one is never answered from the warm
        pool, and a clone does not inherit it. A host that cannot take one — or an
        ``https://`` one, or one naming credentials — answers 409 with reason
        ``unsupported``.

        ``ends_at`` gives the computer an end time: an aware ``datetime`` or an
        RFC 3339 string with a time zone, at least 10 minutes and at most 366
        days ahead. ``ends_in_hours`` says the same thing as hours from now
        (fractions are fine); send one or the other, not both. At that moment
        its host stops the computer, as :meth:`Computer.stop` would — the disk
        and everything on it are kept, and it starts again like any stopped
        computer. It happens once and is then cleared:
        :attr:`Computer.ends_at` reads it, and :meth:`Computer.set_end_time`
        changes or clears it. A host that cannot keep end times answers 409
        with reason ``unsupported``. An answer without the end time asked for —
        from a server too old to know them — raises
        :class:`~mandala_computer.MandalaError` naming the computer, which is
        left as it is, not deleted or stopped. A create resent under an
        idempotency key after its end time has passed answers the first call's
        computer, now stopped with no end time, and raises the same way. A
        replayed ``ends_in_hours`` answer was measured from the first call,
        whenever that was sent, so it is only confirmed to be no later than
        hours from now.

        Returns as soon as the API does — the machine is starting, not ready.
        Follow with :meth:`Computer.wait_for_guest`, with ``timeout=300`` for a
        macOS computer, whose boot can take about five minutes.

        A create that builds a computer which then will not boot is *not* an
        error: it returns the computer, stopped, with
        :attr:`Computer.start_error` saying what went wrong. The machine exists
        and consumes resources either way, so it comes back rather than being thrown
        away with the exception — check ``start_error`` if it matters, and
        :meth:`Computer.start` may work on a second attempt.

        On a macOS computer, read :attr:`Computer.status` instead. The answer
        comes once the boot has begun, with status ``building``, and
        ``stopped`` after that means the boot failed. Without secrets,
        ``stopped`` on the answer means the start was refused, and
        ``start_error`` is never set. With secrets, a start that was refused or
        could not be confirmed sets ``start_error``; ``stopped`` without one
        may be a boot that has just begun, so wait for it. A boot that fails
        later is never in ``start_error``; :attr:`Computer.secrets_error` says
        why when its secrets could not be delivered. When the answer reads ``building``,
        ``wait_until_running()`` waits for the boot, up to 300 seconds, and
        raises if it fails.
        """
        body = _api.create_body(
            name=name,
            template=template,
            template_transfer=template_transfer,
            cpu=cpu,
            ram_mb=ram_mb,
            disk_gb=disk_gb,
            start=start,
            resolution=resolution,
            secrets=secrets,
            browser_proxy=browser_proxy,
            egress_proxy=egress_proxy,
            size=size,
            workspace_id=workspace_id,
            ends_at=ends_at,
            ends_in_hours=ends_in_hours,
        )
        computer, ex, _ = self._create(body, idempotency_key)
        refusal = _api.end_time_refusal(computer.id, body, computer.raw.get("ends_at"), ex)
        if refusal is not None:
            raise refusal
        return computer

    def _create(
        self, body: Mapping[str, Any], idempotency_key: str | None
    ) -> tuple[Computer, _api.Exchange, bool]:
        """:meth:`create`, also saying how the request went: when, by
        which clocks, and whether the answer replayed an earlier call's; and
        whether the computer was read just now, through the operation a replay
        named, rather than taken from the answer."""
        sent = _api.idempotency_headers(idempotency_key)
        start = _api.exchange_start()
        data, headers = self._t.json_object_with_headers(
            "POST", _api.COMPUTERS, json=body, headers=sent
        )
        key = sent[_api.IDEMPOTENCY_KEY_HEADER]
        made = _api.replayed_computer_id(data, "POST", _api.COMPUTERS, key)
        if made is not None:
            try:
                read = self._t.json_object("GET", _api.computer(made))
                record = _api.computer_record(read, "GET", _api.computer(made))
            except MandalaError as err:
                _api.replay_read_failed(err, key, made, data)
                raise
        else:
            record = _api.computer_record(data, "POST", _api.COMPUTERS)
        return Computer(self._t, record), _api.exchange_end(start, headers), made is not None

    def launch(
        self,
        *,
        name: str | None = None,
        size: str | None = None,
        template: str | None = None,
        template_transfer: str | None = None,
        cpu: int | None = None,
        ram_mb: int | None = None,
        disk_gb: int | None = None,
        start: bool = True,
        resolution: str | None = None,
        secrets: Sequence[SecretBindingArgs] | None = None,
        browser_proxy: BrowserProxyArgs | BrowserProxy | NoBrowserProxy | None = None,
        egress_proxy: EgressProxyArgs | EgressProxy | None = None,
        workspace_id: str | None = None,
        ends_at: datetime | str | None = None,
        ends_in_hours: float | None = None,
        timeout: float | None = None,
        poll: float = 3.0,
        idempotency_key: str | None = None,
    ) -> Computer:
        """Create, start if needed, and wait for the guest agent to answer.

        Every create argument is preserved. ``start=False`` defers starting
        until the disk is built; launch still starts it before returning.
        An admitted start is waited on, and a failed start is not retried
        within one call; a launch resent under its key reads the computer
        afresh and starts it again.

        With ``secrets`` bound it also waits until they have reached the
        desktop (:meth:`Computer.wait_for_secrets`), so a command run on the
        returned computer sees them; a delivery that failed raises, naming why.
        With ``browser_proxy`` (or a template's default one) it also waits
        until the guest has it (:meth:`Computer.wait_for_browser_proxy`), so a
        browser opened on the returned computer uses it. With an
        ``egress_proxy`` naming ``credentials_secret_id`` it also waits until
        the computer's host holds them (:meth:`Computer.wait_for_egress_proxy`):
        until then every connection the computer opens is closed. A Linux computer is
        waited on until its desktop session exists
        (:meth:`Computer.wait_for_desktop`), so ``exec(..., desktop=True)`` on the
        returned computer is not refused as having no desktop session.

        ``timeout`` is one readiness budget in seconds, beginning after create
        returns. Disk, running, guest, secrets, browser proxy, egress proxy
        and desktop waits share the remaining time, and
        elapsed start work consumes it too. Create and start retain their usual
        transport deadlines: this is not a total wall-clock limit on launch.
        A macOS computer's create answers once its boot has started, and the
        boot can take about five minutes, so ``timeout`` defaults to 300 seconds
        there and to 180 on any other computer.
        ``poll`` is the delay in seconds between polls in every stage, and the
        ceiling for the secrets, browser proxy, egress proxy and desktop stages,
        which poll 0.25s after their first read and double from there (the
        desktop probes every 0.1s for its first ten answers first): an answer
        that lands just after a read is noticed within moments rather than a
        whole interval later.

        The computer is persistent and is never deleted on failure. SDK errors
        after creation retain their type and include its id. Interruption
        propagates unchanged. Use ``ephemeral`` for scoped cleanup.

        ``idempotency_key`` is sent on the create only (see :meth:`create`),
        and one is made when none is given. An error from the create itself is
        the create's, and follows :meth:`create`'s rules: after a dropped
        connection or a timeout, calling ``launch`` again with the same
        arguments and ``idempotency_key=err.idempotency_key`` answers the first
        create's computer, and launch then carries on waiting for it.

        An error raised AFTER the create returned (its message starts
        ``launch of <id> failed:``) that carries an ``idempotency_key`` carries
        the CREATE's key, even when the stage that failed was a later start. So
        resending ``launch(..., idempotency_key=err.idempotency_key)`` with the
        same arguments returns the same computer and runs the rest again; the
        start's own key is never handed out, because sent on a create it would
        build a second computer. When such an error names an
        :attr:`~mandala_computer.APIError.operation_id`, that one is the failed
        stage's own.

        Such an error whose ``idempotency_key`` is ``None`` (a readiness wait
        that ran out of time, say, or a start that succeeded but whose refresh
        failed) also came after a successful create: the computer exists and
        consumes resources. Recover through the id its message names
        (``computers.get`` or a ``wait_*`` method), or delete it. Do not launch
        again without a key: ``idempotency_key=None`` makes a fresh key, and
        that launch creates a second computer.

        A replayed create answer (``Idempotent-Replayed: true``) is the first
        attempt's, up to 24 hours old, so launch reads the computer afresh
        before acting on it: a start that attempt reported failed is sent
        again rather than raised again, and a computer stopped or suspended
        since is started — except when launch was asked for an end time: a
        computer created with one is never started by launch once found
        stopped or suspended (its end time may be what stopped it), and
        :class:`~mandala_computer.MandalaError` names it instead. Call
        ``start()`` on it if you still want it running. That includes
        ``start=False`` with an end time.

        A macOS computer that launch reads as ``building`` and then ``stopped`` or
        ``suspended`` has failed to boot: that raises, and launch does not start
        it again. So does one created without secrets whose create answers
        ``stopped``, unless that answer is a replay. With ``start=False``,
        ``building`` can be the disk still being copied, so launch does start it.
        """
        # Before anything is created. Which default applies is known only once the
        # create has answered, because that answer says which OS this is.
        check_wait_args(180.0 if timeout is None else timeout, poll)
        body = _api.create_body(
            name=name,
            template=template,
            template_transfer=template_transfer,
            cpu=cpu,
            ram_mb=ram_mb,
            disk_gb=disk_gb,
            start=start,
            resolution=resolution,
            secrets=secrets,
            browser_proxy=browser_proxy,
            egress_proxy=egress_proxy,
            size=size,
            workspace_id=workspace_id,
            ends_at=ends_at,
            ends_in_hours=ends_in_hours,
        )
        # Settled here rather than in create, so an error from a later stage
        # can be handed back with the key that replays THIS create.
        launch_key = _api.idempotency_headers(idempotency_key)[_api.IDEMPOTENCY_KEY_HEADER]
        computer, ex, read_afresh = self._create(body, launch_key)
        replayed = ex.replayed
        # A replayed answer is the first call's, and says nothing of the end
        # time now; that is checked below, once the computer has been read.
        refusal = (
            None
            if replayed
            else _api.end_time_refusal(
                computer.id, body, computer.raw.get("ends_at"), ex, launching=True
            )
        )
        if refusal is not None:
            raise refusal
        computer_id = computer.id
        budget = ready_timeout(timeout, computer.os, 180.0)
        deadline = time.monotonic() + budget

        def remaining() -> float:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"readiness budget of {budget:g}s expired")
            return left

        try:
            # A replayed create is the FIRST call's answer, up to 24 hours old:
            # its start_error, status and held RAM describe that attempt, not
            # now. A computer it said was running may have been stopped since,
            # and a start it said failed may be worth sending again. So nothing
            # is read from it until the computer has been read afresh.
            stale = replayed
            start_admitted = not stale and _launch_start_admitted(computer.raw)
            # Whether this launch has read a macOS computer as booting. A replayed
            # body saying so does not count: that is the first call's answer.
            booting = read_afresh and computer._macos_booting()
            # A computer this call has just made has had no other start, so any
            # failed delivery on it is this one's. On a replay it is news only
            # where this launch saw the boot it ended.
            fresh = not (replayed or read_afresh)
            told = None if fresh else computer.secrets_error
            # Later reads can leave a binding out that the create's answer named.
            bound = bool(secrets) or (fresh and bool(computer.raw.get("secrets")))
            # A macOS create without secrets answers ``stopped`` only when its start
            # was refused, and nothing else will start it. One with secrets says so
            # in ``start_error``: without that, its ``stopped`` can be older than a
            # start that was accepted, so it is waited on.
            if (
                start
                and computer.os == "macos"
                and fresh
                and not (bound or start_admitted)
                and not computer.start_error
            ):
                refused = computer._macos_boot_failure(True)
                if refused is not None:
                    raise refused
            delay = 0.0
            while True:
                # A stale answer goes straight to the refresh below, which clears it.
                if not stale:
                    if computer.build_failed:
                        computer.wait_until_built(timeout=0, poll=poll)
                    if computer.start_error:
                        raise MandalaError(f"did not start: {computer.start_error}")
                    half = computer._half_removed()
                    if half is not None:
                        raise half
                    if fresh or booting:
                        undelivered = computer._delivery_failure(told)
                        if undelivered is not None:
                            raise undelivered
                    status = computer.raw.get("status")
                    if isinstance(status, str) and status in ("running", "stopped", "suspended"):
                        break
                    booting = booting or computer._macos_booting()
                    told = computer.secrets_error
                if delay > 0:
                    time.sleep(min(delay, remaining()))
                try:
                    computer._refresh(timeout_cap=remaining())
                    stale = False
                    # A later stopped row must not erase an earlier admitted attempt.
                    start_admitted = start_admitted or _launch_start_admitted(computer.raw)
                    delay = poll
                except MandalaError as err:
                    if not _is_transient_for_poll(err):
                        raise
                    remaining()
                    delay = _poll_delay(err, poll)
            computer.wait_until_built(timeout=remaining(), poll=poll)
            if computer.start_error:
                raise MandalaError(f"did not start: {computer.start_error}")
            # Asked for an end time and read without one: it has passed — the
            # host stopped the computer and cleared it, and this is a replay —
            # or it never took. Either way starting it would leave it running
            # with no end time, so it is left as it is.
            refusal = _api.end_time_refusal(
                computer.id,
                body,
                computer.raw.get("ends_at"),
                ex,
                launching=True,
            )
            if refusal is not None:
                raise refusal
            # A macOS computer reports no held RAM, so what tells a boot that has
            # just failed from a computer that was already down is whether this
            # launch saw it booting. With start=False it may be the disk copy that
            # read as building, so that one is started.
            if (
                not start_admitted
                and computer.status in ("stopped", "suspended")
                and (
                    computer._nothing_admitted()
                    or (
                        "running_ram_mb" not in computer.raw
                        and (not start or (computer.os == "macos" and replayed and not booting))
                    )
                )
            ):
                # A computer asked to end at a time is never started here: found
                # stopped, its end time may be what stopped it, and a start
                # would leave it running past the moment it was meant to end.
                if _api.wants_end_time(body):
                    raise _api.end_time_not_started(computer.id, computer.status)
                remaining()
                computer.start()
            elif start:
                # The loop above read this boot, so the waits below cannot tell
                # that it ended.
                failure = computer._macos_boot_failure(booting)
                if failure is not None:
                    raise failure
            computer.wait_until_running(timeout=remaining(), poll=poll)
            computer.wait_for_guest(timeout=remaining(), poll=poll)
            # A bound computer's guest answers seconds before its secrets land,
            # and a command run in between sees them unset. Asked of the record
            # as well as the arguments, so a binding it reports is waited on too.
            if bound or computer.raw.get("secrets"):
                # Told they are bound, so a read that leaves them out is not
                # taken for "nothing bound" and returned on before they arrived.
                computer.wait_for_secrets(timeout=remaining(), poll=poll, expect_secrets=True)
            # The same gap for a browser proxy: the guest answers before the
            # policy is on disk, and a browser opened in between goes out
            # directly.
            if (
                browser_proxy is not None and browser_proxy is not NoBrowserProxy.NO_BROWSER_PROXY
            ) or computer.raw.get("browser_proxy") is not None:
                # Told one is set, as the secrets wait is, so a read that leaves
                # the setting out is not taken for "none" and returned on.
                computer.wait_for_browser_proxy(
                    timeout=remaining(), poll=poll, expect_browser_proxy=True
                )
            # And for an egress proxy naming credentials: until its host holds
            # them every connection the computer opens is closed, so a command
            # run on the returned computer would find no network.
            if _names_egress_credentials(egress_proxy) or _names_egress_credentials(
                computer.raw.get("egress_proxy")
            ):
                computer.wait_for_egress_proxy(
                    timeout=remaining(), poll=poll, expect_credentials=True
                )
            # The guest agent answers, and the secrets land, seconds before the
            # desktop user is logged in, and a desktop command run in between is
            # refused with a 409 that cannot say "still booting". Last, so every
            # wait above has had that time too. Returns at once for a computer
            # that is not reported as Linux.
            computer.wait_for_desktop(timeout=remaining(), poll=poll)
            return computer
        except MandalaError as err:
            # Preserve the error object, API attributes and original cause.
            err.args = (f"launch of {computer_id} failed: {err}",)
            # Every error here came after the create. One carrying a key
            # carries the start's, and a launch resent under it would create a
            # second computer; the create's replays this one.
            if err.idempotency_key is not None:
                err.idempotency_key = launch_key
            raise

    @contextmanager
    def ephemeral(self, **kwargs: Any) -> Iterator[Computer]:
        computer = self.create(**kwargs)
        try:
            yield computer
        except BaseException:
            # Not a bare `finally`. A delete that fails here would replace the
            # exception on its way out, and the caller would see a
            # ConflictError about a snapshot in flight instead of the error
            # their own code raised. The machine consumes resources until it goes, so
            # a failed cleanup is still news — it is warned about rather than
            # raised, which says it without taking the exception's place.
            try:
                computer.delete()
            except NotFoundError:
                # The block deleted it itself: nothing is left to clean up.
                pass
            except Exception as cleanup_failed:  # noqa: BLE001
                # Every failure, not just MandalaError: a caller-supplied
                # transport or an unexpected local failure can still raise its
                # own exception. Nothing here is worth more than the exception
                # already going out, so nothing here may displace it.
                warn_cleanup_failed(computer.id, cleanup_failed)
            raise
        else:
            try:
                computer.delete()
            except NotFoundError:
                # The block deleted it itself, which is the outcome asked for.
                pass

    ephemeral.__doc__ = EPHEMERAL_DOC


def warn_cleanup_failed(computer_id: str, error: Exception) -> None:
    """Report an ``ephemeral`` cleanup that did not happen, without raising.

    Shared by both halves. This runs only while another exception is already on
    its way out, so raising would take that exception's place — but a computer
    that outlived its block still consumes resources, and silence about it is worse than a
    warning nobody reads.
    """
    warnings.warn(
        f"ephemeral: could not delete {computer_id}: {error}. "
        "It is still running and still consuming resources.",
        # warn_cleanup_failed -> generator context manager -> contextlib -> user.
        stacklevel=4,
    )


#: The state a deletion writes onto the row once it has detached the dependents.
#:
#: Left out of a bare listing, because a half-deleted snapshot is not one
#: anything can be restored or cloned from — which is the whole reason the wait
#: for a deletion polls with ``include=unfinished`` and the wait for a capture
#: does not. A poll that asked the plain listing would read a row that had got
#: this far as a row that had gone, and call a stalled deletion a finished one.
DELETING = "deleting"


def still_listed(rows: Sequence[Mapping[str, Any]], snapshot_id: str) -> Snapshot | None:
    """The row of the snapshot being deleted, while there still is one.

    ``None`` is the answer the wait is looking for: THE DELETION HAS NO STATE
    THAT MEANS DELETED, so the row leaving the listing is the deletion having
    finished, and that is the only thing that says so (platform OPL-4572).

    The exact opposite reading to :meth:`ComputerFields._captured`, on the same
    listing and the same id, which is why the two are written separately rather
    than shared: a capture that fails drops its row, so an absence there is a
    failure, and a deletion that succeeds drops its row, so an absence here is
    the success. Getting one of those backwards is silent in both directions.

    A SHORT LISTING MUST NEVER REACH THIS. A row missing because nobody could
    look is indistinguishable here from a row that has gone, so the caller is
    the one that decides: the poll asks without ``allow_partial``, which buys a
    503 it rides out, AND it refuses to read an absence off any answer carrying
    ``X-GC-Incomplete``. The second half is not redundant — the first is a
    promise the public API makes, the transport reads that header off any 200 it
    is handed, and the platform's own rule is that a reader tests for its
    presence (Codex adversarial review, OPL-4576).
    """
    for row in rows:
        if row.get("id") == snapshot_id:
            return Snapshot.from_api(row)
    return None


def deletion_timed_out(
    snapshot_id: str, timeout: float, state: str | None, *, short: bool = False
) -> str:
    """A row that outlasted the wait, said as the different things it can be.

    None of them is "the deletion timed out": nothing about the deletion stops
    when this wait does, and the remedy differs by which state the row was left
    in — which is why the state is in the sentence rather than only the id.

    ``state`` is the LAST STATE A POLL ANSWERED WITH, and the message says so
    rather than asserting what the row reads now: the poll that ended this wait
    may have been one that failed, and a state carried over from before it is
    evidence rather than a current fact — the distinction ``Builds.wait`` needed
    three states of its own to make (OPL-3835).

    It is ``None`` when no poll ever answered, which a ``timeout`` too small to
    make one request in produces. Saying nothing about how far the deletion got
    is the honest answer there; guessing a state would put a remedy in front of
    a caller that this wait has no evidence for.

    ``short`` is the same admission about a different failure: the last listing
    came back MARKED INCOMPLETE, so that poll was not able to ask its question
    at all — see :func:`still_listed`. It is neither of the two stalls, and it
    is not evidence that anything is stuck.

    IT ONLY WINS WHEN THERE IS NOTHING BETTER. ``short`` is the last poll,
    ``state`` is every poll: a wait that saw the row in ``deleting`` and then
    lost the fleet knows more than its final answer does, and letting the short
    sentence win there drops both the observation and the remedy that goes with
    it — "the platform retries about every fifteen minutes" — in favour of
    saying nobody looked (/code-review, OPL-4576).
    """
    if short and state is None:
        return (
            f"{snapshot_id} could not be confirmed deleted within {timeout:g}s: the "
            "snapshot listing came back marked incomplete — a hypervisor could not be "
            "reached — and a short listing cannot say a row is gone, only that nobody "
            "looked. Nothing here says the deletion failed; retry once the fleet "
            "answers whole"
        )
    if state is None:
        return (
            f"{snapshot_id} was still being deleted after {timeout:g}s, and this wait "
            "ended without reading the listing, so it cannot say how far the deletion "
            "got. It has not stopped — only this wait has. Poll "
            "snapshots.list(include_unfinished=True) for the id: it is deleted when "
            "the row is gone"
        )
    if state == DELETING:
        return (
            f"{snapshot_id} was still listed after {timeout:g}s, last seen in state "
            "'deleting' (the dependents are detached and the stored objects are still going; "
            "the deletion has not stopped, only this wait has). The platform "
            "retries a deletion that stalled about every fifteen minutes, and "
            "deleting the id again asks for the same work by hand — a stalled "
            "deletion is picked up rather than refused"
        )
    return (
        f"{snapshot_id} was still listed after {timeout:g}s, last seen in state "
        f"{state or 'unknown'!r} — the state it had before the delete, so the deletion "
        "never reached the point where it marks the row: it is either still detaching "
        "dependent snapshots or it stopped before it could, which is what a dependent "
        "that is ITSELF being deleted does to it. The snapshot is intact either way, "
        "and this stall is not on the platform's own sweep, which looks for 'deleting' "
        "— so delete the id again, once any dependent's deletion has finished"
    )


#: How long :meth:`Operations.wait` waits by default: the length of a long clone.
OPERATION_WAIT_TIMEOUT = 900.0
#: Seconds between its polls by default.
OPERATION_WAIT_POLL = 2.0
#: How long :meth:`Snapshots.restore` waits for an accepted restore to end by
#: default. A restore of a large snapshot or a long chain can take tens of
#: minutes, so this is longer than :data:`OPERATION_WAIT_TIMEOUT`.
RESTORE_WAIT_TIMEOUT = 2700.0


def _restore_operation_to_wait_on(ack: LifecycleAck, snapshot_id: str, key: str) -> str:
    """The operation an accepted restore is waited on through, or the
    :class:`OutcomeUnknownError` that says there is none to wait on.

    An id that cannot name an operation's URL (``..``, say) is no more
    waitable than a missing one, and is answered the same way rather than
    with the bare ``ValueError`` the wait would raise for it."""
    op_id = ack.operation_id
    if op_id is not None:
        try:
            _api.operation(op_id)
        except ValueError:
            op_id = None
    if op_id is not None:
        return op_id
    named = "no" if ack.operation_id is None else "an unusable"
    raise OutcomeUnknownError(
        f"the platform accepted the restore of snapshot {snapshot_id} but named {named} "
        "operation to wait on, so whether it has finished is unknown; read the "
        f"computer's status, or resend with idempotency_key={key!r} for its answer",
        ack=ack,
        idempotency_key=key,
    )


def _keyed(err: MandalaError, key: str) -> None:
    """Give an error raised while waiting on a keyed call that call's key,
    unless it already carries one, so the caller retries under the same key."""
    if err.idempotency_key is None:
        err.idempotency_key = key


def _mark_interrupted(err: BaseException, ack: LifecycleAck | None, key: str) -> None:
    """Note a restore's key, answer and operation on an interruption of it
    (``KeyboardInterrupt``, or a cancelled task), which is then re-raised as it
    is. The restore goes on running; these say how to find it again. ``ack`` is
    ``None`` when no answer had come, and then only the key is noted.

    Attributes are only added, never overwritten, and an exception that
    refuses them is left alone: the interruption matters more than the note.
    """
    notes: dict[str, object] = {"idempotency_key": key}
    if ack is not None:
        notes |= {"operation_id": ack.operation_id, "ack": ack}
    for name, value in notes.items():
        if getattr(err, name, None) is None:
            try:
                setattr(err, name, value)
            except (AttributeError, TypeError):
                pass


class Snapshots:
    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(
        self, *, include_unfinished: bool = False, allow_partial: bool = False
    ) -> Listing[Snapshot]:
        """Every snapshot on the account that you can act on.

        Snapshots outlive the computers they came from, so this routinely
        contains rows whose :attr:`Snapshot.computer_id` resolves to nothing —
        those carry :attr:`Snapshot.orphaned`, and :meth:`clone` is the
        operation that still works on them.

        ``include_unfinished`` widens it to deletions that began and did not
        finish. Nothing can be restored or cloned from one, but they still hold
        objects and still count against storage, so it is the flag for a question about
        storage rather than about what can be used.

        CAPTURES IN FLIGHT ARE LISTED TOO, and they are not snapshots yet: a
        row in state ``capturing`` is a placeholder that restore, clone and
        delete all 404 on. On a macOS computer they answer a 409
        ConflictError instead, with reason ``contention`` (``capturing`` on a
        delete, ``not_ready`` on a restore or clone), until the capture lands.
        Its id is nonetheless the id the snapshot will keep,
        which is what makes this listing the thing to poll after
        :meth:`Computer.snapshot` — see :attr:`Snapshot.is_capturing`. Check
        ``state`` on every row rather than on the newest one: this is one answer
        per host concatenated in a fixed host order, so it carries no
        account-wide ordering to read anything from.

        ``allow_partial`` is :meth:`Computers.list`'s, with the same warning.
        """
        data, incomplete = self._t.listing(
            _api.SNAPSHOTS,
            params=_api.snapshot_listing_params(
                include_unfinished=include_unfinished, allow_partial=allow_partial
            ),
        )
        return Listing.of([Snapshot.from_api(s) for s in data or []], incomplete)

    def restore(
        self,
        snapshot_id: str,
        *,
        idempotency_key: str | None = None,
        wait: bool = True,
        timeout: float = RESTORE_WAIT_TIMEOUT,
        poll: float = OPERATION_WAIT_POLL,
    ) -> LifecycleAck:
        """Roll a computer back to a snapshot, replacing its current disk.

        DONE WHEN THIS RETURNS, with the default ``wait=True``, EXCEPT ON A
        macOS COMPUTER (see below). The request
        asks the platform to answer as soon as the restore is accepted
        (``Prefer: respond-async``, OPL-6761), since a restore of a large
        snapshot or a long chain can run for tens of minutes, longer than one
        HTTP request should be held open. When it does (``202``), this waits on
        the restore's operation with :meth:`Operations.wait` and returns once
        it has ``succeeded``, raising
        :class:`~mandala_computer.OperationFailedError` if it ``failed`` — its
        ``code`` is, for example, ``restore_failed`` (the restore did not
        finish; the sentence says what was left) or ``lost`` (how it ended is
        no longer known: read the computer) — and
        :class:`~mandala_computer.TimeoutError` if it is still running after
        ``timeout`` seconds (default :data:`RESTORE_WAIT_TIMEOUT`, 45 minutes;
        the restore is not stopped by that, only the waiting is). ``poll`` is
        the seconds between reads (default :data:`OPERATION_WAIT_POLL`).

        A platform that cannot answer early, or that predates the early answer,
        answers ``200`` with the restore already finished (on Linux and
        Windows); this returns at once, polling nothing, exactly as before. So
        does the restore of a DISK snapshot onto a Linux computer that holds
        secrets: the request is held open until the restore has finished. With
        ``wait=True`` the request is given ``timeout`` seconds too. With
        ``wait=False`` it can outlast the client's own timeout and raise
        :class:`~mandala_computer.RequestTimeoutError` while the restore
        carries on. After that error, retry only with
        ``idempotency_key=err.idempotency_key``.

        On a macOS computer the platform answers ``200`` once the restored disk
        is in place and its boot has been started, not finished. The computer
        still reads ``building`` and the boot can still fail. Before relying on
        it, poll the computer while its status is ``building``, allowing about
        five minutes, for example
        ``client.computers.get(id).wait_until_running(timeout=300)``.
        ``stopped`` or ``suspended`` means the boot failed. Because
        a boot that failed and could not be powered off can still read
        ``running``, confirm with a short ``exec``. The restore's operation
        reading ``succeeded`` does not prove the Mac is ready either.

        ``wait=False`` returns the platform's answer as soon as it lands. Its
        :attr:`~mandala_computer.LifecycleAck.accepted` is ``True`` when the
        restore was still running at the answer — wait on it with
        ``client.operations.wait(ack.operation_id)`` — and ``False`` when it
        had already finished::

            ack = client.snapshots.restore(snap.id, wait=False)
            if ack.accepted and ack.operation_id:
                client.operations.wait(ack.operation_id, timeout=2700)

        The returned ack's ``operation_id`` names the operation the platform
        recorded for the restore. It is ``None`` where none could be recorded:
        on a ``200`` the restore happened either way. On a ``202`` (rare) there
        is nothing to wait on, so with ``wait=True`` this raises
        :class:`~mandala_computer.OutcomeUnknownError`, carrying the answer and
        the idempotency key: the restore may still be running, so read the
        computer's ``status`` before acting on it. ``wait=False`` returns that
        ack as it is.

        AN ERROR FROM THE WAIT CARRIES THE RESTORE'S KEY. A
        :class:`~mandala_computer.TimeoutError`,
        :class:`~mandala_computer.OperationFailedError` or a failed read while
        waiting keeps its class, with ``err.idempotency_key`` set to the key
        the restore was sent under. Retry with
        ``restore(snapshot_id, idempotency_key=err.idempotency_key)``: the
        platform answers it with the first restore's answer rather than
        starting a second one. A retry under a new key starts a new restore.

        AN INTERRUPTED WAIT DOES NOT STOP THE RESTORE. A ``KeyboardInterrupt``
        during the wait (or, on the async client, the task being cancelled) is
        re-raised as it is, after this notes on it ``idempotency_key``,
        ``operation_id`` and ``ack`` (the platform's answer), so whoever
        catches it can find the restore again. One that comes before the
        platform has answered, whatever ``wait`` is, carries only
        ``idempotency_key``: look for the restore with
        ``client.operations.list(idempotency_key=err.idempotency_key)``. An
        ``operation_id`` the platform answered that cannot name an operation
        counts as none.

        Every refusal is raised from the request itself, as before. A second
        restore of the same computer while one is running is a
        :class:`~mandala_computer.ConflictError` (transient: retry later).
        ``timeout`` and ``poll`` are checked before anything is sent, whether
        or not ``wait`` is going to use them.
        """
        check_wait_args(timeout, poll)
        sent = _api.restore_headers(idempotency_key)
        key = sent[_api.IDEMPOTENCY_KEY_HEADER]
        try:
            answer = self._t.request(
                "POST",
                _api.snapshot_action(snapshot_id, "restore"),
                headers=sent,
                # Some restores are answered only once they have finished.
                timeout=timeout if wait else None,
            )
        except KeyboardInterrupt as err:
            _mark_interrupted(err, None, key)
            raise
        ack = LifecycleAck.from_response(answer)
        if not (wait and ack.accepted):
            return ack
        op_id = _restore_operation_to_wait_on(ack, snapshot_id, key)
        try:
            Operations(self._t).wait(op_id, timeout=timeout, poll=poll)
        except MandalaError as err:
            _keyed(err, key)
            raise
        except KeyboardInterrupt as err:
            _mark_interrupted(err, ack, key)
            raise
        return ack

    def clone(
        self,
        snapshot_id: str,
        name: str | None = None,
        *,
        memory: bool | None = None,
        inherit_secrets: bool = False,
        idempotency_key: str | None = None,
    ) -> Computer:
        """Create a new computer from a snapshot.

        Cloning a memory snapshot forks it: the new machine resumes from the
        captured RAM rather than booting, with the original's session. Before
        its network comes up it is given an identity of its own — its own MAC
        and address, its name as hostname, a new machine ID and SSH host keys,
        and its own desktop password — so it runs beside its source. If that
        cannot be done the copy is left stopped rather than running as its
        source; starting it boots its disk fresh.

        Returns as soon as the computer exists, which is before its disk does.
        A snapshot has to be copied out — and a snapshot taken incrementally is
        collapsed out of its whole chain — which runs for minutes, so the
        computer comes back ``"building"``. Until that lands there is nothing to
        boot and starting it raises :class:`~mandala_computer.ConflictError`; wait
        with :meth:`Computer.wait_until_built`.

        ``memory=False`` clones a memory snapshot from its disk alone: a fresh
        boot with its own network identity, the way out when the saved session
        is what is broken. A memory snapshot of a computer that held secrets is
        resumed only with ``inherit_secrets=True`` — the copy then holds the
        SAME credentials, bound to the same secrets, and lands in the source's
        workspace. Otherwise it too is built from
        the disk, and the returned computer's :attr:`memory_dropped` says so;
        check it before assuming the session came across.

        A clone built from a disk ends its build stopped, so start it after
        :meth:`Computer.wait_until_built`; a resumed memory fork runs by itself.

        The new computer does not take the settings of the computer the snapshot
        was taken of, on a memory fork too: the idle-suspend override (a
        never-suspend ``0`` included), the snapshot schedule, the end time, the
        browser proxy and the egress proxy are all unset. Set the ones you need
        again on the copy. A memory fork resumes without its source's proxies,
        so its traffic goes out directly until you set them; pass
        ``memory=False`` to get a stopped copy you can configure before it runs.
        No automatic snapshots are taken of it until you call
        :meth:`Computer.set_schedule` (a macOS computer cannot have a schedule).
        """
        path = _api.snapshot_action(snapshot_id, "clone")
        key = _api.idempotency_headers(idempotency_key)[_api.IDEMPOTENCY_KEY_HEADER]
        data = self._t.json_object(
            "POST",
            path,
            json=_api.snapshot_clone_body(name, memory, inherit_secrets),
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

    def delete(
        self,
        snapshot_id: str,
        *,
        wait: bool = True,
        timeout: float = SNAPSHOT_DELETE_TIMEOUT,
        poll: float = SNAPSHOT_POLL,
    ) -> None:
        """Destroy a snapshot, and wait for it to be gone.

        Later snapshots in the same chain are unaffected: a deletion detaches
        every dependent from this one before anything is removed, so deleting a
        link does not cost you the snapshots that were built on it.

        THE REQUEST NO LONGER WAITS FOR THE DELETION; this method does. ``DELETE
        snapshots/:id`` answers **202** with the snapshot's row the moment the
        deletion is accepted and destroys it afterwards (platform OPL-4572).
        Detaching those dependents, committing the index and walking both the
        local files and the bucket objects scales with the chain and with how
        much is stored — the same length that took the capture off its request
        in OPL-4562, and longer than one HTTP request should be held open.

        WHAT IS POLLED IS THE ROW'S ABSENCE. There is no state that means
        deleted: the snapshot no longer being listed is the deletion having
        finished, and that is the only thing that says so. The listing is read
        with ``include=unfinished``, because a deletion that has detached the
        dependents marks the row ``deleting`` and a bare listing leaves those
        out — polling without it would read a stalled deletion as a finished
        one.

        A ROW THAT STAYS IS ONE THAT STALLED, which is the opposite polarity to
        a capture: a capture that fails leaves no row at all, and a deletion
        that succeeds is what removes one. So this raises
        :class:`~mandala_computer.TimeoutError` naming the state the row was
        left in, rather than reporting a deletion that failed — the platform
        retries a ``deleting`` row on its own sweep, about every fifteen
        minutes, and sending the delete again picks one up by hand.

        ``wait=False`` returns as soon as the 202 lands, for a caller who would
        rather hold the id and poll on their own schedule — the shape
        :meth:`Computer.snapshot` has::

            client.snapshots.delete(snap.id, wait=False)
            listed = client.snapshots.list(include_unfinished=True)
            # `is_complete` first: an absence read off a short listing is a row
            # nobody could look for, not a row that has gone.
            gone = listed.is_complete and not any(s.id == snap.id for s in listed)

        EVERY REFUSAL IS STILL SYNCHRONOUS and still carries the status it did
        before — 404 for no such snapshot,
        :class:`~mandala_computer.ConflictError` for a capture reading through
        it, for a clone or a migration holding it, and for a deletion of this id
        already running. And :class:`~mandala_computer.UnavailableError` (503)
        when a host that holds, or may hold, a copy of the snapshot does not
        answer: nothing was deleted, so send it again shortly. Repeating a
        snapshot delete is safe, though ``is_transient()`` answers ``False``
        here as for any 503 on a change. A 202 means the deletion started.

        ONE CONFLICT ARRIVES AFTER THE 202 and cannot be raised here: a
        dependent that is itself being deleted cannot be detached, so a delete
        that meets one fails once the work starts, having destroyed nothing.
        That is a row left in its ordinary state, which is what the timeout
        message distinguishes. Deleting a chain one link at a time — waiting for
        each row to go before starting the next, which is what this method does
        by default — never meets it.

        A SECOND DELETE IS NOT FATAL. While the first is working it is a
        ``ConflictError`` saying the snapshot is already being deleted, which is
        an answer about progress rather than a fault; against a row whose
        deletion stalled it is accepted and finishes the job.

        ``timeout`` and ``poll`` are checked before anything is deleted, and
        whether or not ``wait`` is going to use them — see
        :func:`check_wait_args`.

        Returns nothing under either ``wait``. The 202 carries the row, and the
        row is the thing that is on its way out: handing it back would be
        offering a record of a snapshot as the answer to destroying it, and the
        id it holds is the one that was passed in.
        """
        # BEFORE the DELETE, for the reason the capture gives: a number this
        # refuses is a mistake in the call, and finding it after a deletion has
        # started is finding it too late to be worth anything.
        check_wait_args(timeout, poll)
        self._t.request("DELETE", _api.snapshot(snapshot_id))
        if not wait:
            return
        self._await_deletion(snapshot_id, timeout, poll)

    def _await_deletion(self, snapshot_id: str, timeout: float, poll: float) -> None:
        """Poll the account's snapshots until this id stops being listed.

        The listing rather than a read of the snapshot, because a read is the
        one thing that cannot answer this: ``GET /snapshots/:id`` hides a row
        marked ``deleting``, so it would report the deletion as finished at the
        moment it committed its intent rather than at the moment it finished the
        work.

        A platform predating the 202 needs nothing special here, unlike the
        capture: it did the whole deletion inside the request, so the first poll
        finds no row and this returns after one listing.
        """
        deadline = time.monotonic() + timeout
        last: str | None = None
        short = False
        while True:
            # The deadline before the poll, which is `_await_capture`'s shape
            # and `Builds.wait`'s: an already-spent budget has no request worth
            # making.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(deletion_timed_out(snapshot_id, timeout, last, short=short))
            try:
                rows, incomplete = self._t.listing(
                    _api.SNAPSHOTS,
                    params=_api.snapshot_listing_params(
                        include_unfinished=True, allow_partial=False
                    ),
                    timeout_cap=remaining,
                )
            except MandalaError as err:
                # A deletion is minutes of one host's storage, and a hypervisor
                # briefly out of reach during it is ordinary (OPL-3724). It
                # matters more here than in any other wait: this is the loop
                # where a failure to read is one keystroke away from being read
                # as the row having gone.
                time.sleep(_ride_out(err, deadline, poll))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        deletion_timed_out(snapshot_id, timeout, last, short=short)
                    ) from err
                continue
            # THE MARK, not the flag that asks for one. `allow_partial=False`
            # buys the 503 the public API answers a short listing with, and that
            # is a promise made by one deployment rather than a property of this
            # loop: the transport reads `X-GC-Incomplete` off any 200 it is
            # handed, the platform's own rule is that a reader tests for the
            # header's PRESENCE, and a listing that carried it would be read
            # here as the row having gone — the one wrong answer this wait must
            # never give (Codex adversarial review, OPL-4576).
            row = still_listed(rows, snapshot_id)
            # Only the ABSENCE is unreadable. A row that is there is a fact
            # whatever else the answer was short by, so `short` is exactly "this
            # poll could not answer the question" rather than "this listing was
            # imperfect".
            short = row is None and incomplete is not None
            if row is None and not short:
                return
            # Carried out of the loop so the timeout can say which of the two
            # stalls this was, and read from the LAST poll rather than the
            # first: the row starts in the state it had and moves to `deleting`
            # once the dependents are off it.
            if row is not None:
                last = row.state
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(deletion_timed_out(snapshot_id, timeout, last, short=short))
            time.sleep(min(poll, remaining))

    def retention(self) -> Retention:
        """How long the automatic ones are kept — your plan's retention window.

        The other half of :meth:`~mandala_computer.Computer.set_schedule`, which
        decides when snapshots are TAKEN and deliberately has no field for how
        long they survive. Without this a caller setting a daily schedule had to
        hardcode a number per plan tier or infer one by watching ``auto``
        snapshots disappear.

        On this collection rather than on a :class:`~mandala_computer.Computer`
        because the window belongs to the ACCOUNT — every computer you own is
        aged out on the same one, though each keeps its own set, so two
        computers on ``7/4/12`` keep up to twenty-three snapshots each rather
        than twenty-three between them.

        Read-only, and there is no write anywhere: the plan owns retention, so
        setting it would be granting yourself history you have not paid for. It
        changes when the subscription does. See :class:`Retention` for what the
        three numbers select.
        """
        return Retention.from_api(self._t.json_object("GET", _api.RETENTION))


def _publish_refusal(err: ConflictError) -> ConflictError:
    """A template publish's 409, never left looking like a passing conflict.

    The platform's four publish refusals — a different document under a
    published ref, a retired ref, and the two per-account ceilings — do not
    clear by waiting, and they have been sent with no ``reason``, which
    :func:`~mandala_computer.is_transient` read as a conflict worth sending
    again before OPL-5974. The request's own context decides here what the body
    did not: a
    reason this version knows as permanent is kept, a clearing word is kept as
    the platform's explicit advice, and anything else — none, blank, or a word
    this version does not know — becomes ``"exists"``.

    Returned as a plain :class:`ConflictError` in every case. A body that did
    carry ``exists`` arrives from the transport as
    :class:`~mandala_computer.FileExistsError`, whose meaning is a create-only
    upload's taken path, which is not what happened here.
    """
    reason = err.reason
    if reason in _REASON_CLEARS:
        return err
    if type(err) is ConflictError and reason in _REASON_PERMANENT:
        return err
    if type(err) not in (ConflictError, FileExistsError):
        # A subclass with a meaning of its own, which publishing never sends.
        return err
    refusal = ConflictError(
        str(err),
        status=err.status,
        body=err.body,
        retry_after=err.retry_after,
        request_id=err.request_id,
        allow=err.allow,
        www_authenticate=err.www_authenticate,
        method=err.method,
    )
    refusal.reason = reason if reason in _REASON_PERMANENT else "exists"
    return refusal


class Templates:
    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(self) -> Listing[Template]:
        """The launch catalogue, with completeness metadata.

        A host outage can return a partial catalogue with HTTP 200. Check
        ``is_complete`` before treating an absent template as unavailable;
        ``incomplete=0`` still means partial. No ``allow_partial`` is needed.
        """
        data, incomplete = self._t.listing(_api.TEMPLATES)
        return Listing.of([Template.from_api(t) for t in data], incomplete)

    def schema(self) -> Mapping[str, Any]:
        """The JSON Schema for a ``mandala/v1`` document.

        Returned as it arrives rather than wrapped in a type, because it is a
        schema: what a caller does with it is point an editor or a validator at
        it, and a shape of our own over the top would be a second, worse
        description of the same thing. The URL it came from needs an API key,
        which an editor fetching it will not send, so save it to a file
        (``json.dump``) and point the editor at the file.
        """
        return self._t.json_object("GET", _api.TEMPLATE_SCHEMA)

    def validate(self, document: str) -> TemplateCheck:
        """Check a document without publishing it.

        Side-effect free and claims no ref, so it is safe on a draft and safe to
        call repeatedly. Worth doing while iterating: a document that is wrong
        comes back with EVERY problem one pass can reach, at once — the same
        list :meth:`publish`'s 400 carries in the error body's ``problems``,
        without claiming a ref.

        Does not raise for an invalid document. That is not leniency — an
        invalid document is the answer to the question this method asks, and the
        platform says so with a 200. Read
        :attr:`~mandala_computer.TemplateCheck.valid`.

        The document goes as raw bytes, JSON or YAML, exactly as written. There
        is no envelope to build and none to get wrong.

        On a valid document, read
        :attr:`~mandala_computer.TemplateCheck.build_digest_needs` whenever
        :attr:`~mandala_computer.TemplateCheck.build_digest` is ``None``: the
        platform sends the two as alternatives, and a document naming a parent
        gets the sentence rather than the digest.
        """
        data = self._t.json_object(
            "POST", _api.TEMPLATE_VALIDATE, content=_api.template_document(document)
        )
        return TemplateCheck.from_api(data)

    def publish(self, document: str) -> PublishedTemplate:
        """Store a document under a ref of your own, so a create can launch it.

        NEEDS AN ACCOUNT-WIDE KEY. Templates are the account's catalogue, not a
        workspace's: an API key confined to a workspace is refused this with a
        :class:`~mandala_computer.PermissionDeniedError` (403) whatever it
        sends, as it is :meth:`get` on the account's own namespace and
        :meth:`retire`. Such a key can still :meth:`list` templates and launch
        a computer from one by its ref.

        THE NAMESPACE IS YOUR ACCOUNT. ``metadata.namespace`` has to be your
        account id — anything else is a
        :class:`~mandala_computer.PermissionDeniedError`, ``system`` included —
        and this SDK does not rewrite it, because silently relocating somebody's
        document would publish a ref that is not the one in the file they
        submitted.

        A REF IS IMMUTABLE. Publishing the identical document again succeeds and
        changes nothing, so a pipeline that republishes on every commit is safe.
        Publishing a DIFFERENT document under the same ref is a
        :class:`~mandala_computer.ConflictError`, and the fix is to bump
        ``metadata.version``. What counts as different is the digest, so a
        changed label is a change.

        A ref you have RETIRED stays spoken for and cannot be republished,
        identical bytes included. See :meth:`retire`.

        NONE OF ITS 409s IS WORTH RETRYING UNCHANGED: a different document under
        a published ref, a retired ref, and the two per-account ceilings (the
        templates stored, and the refs ever claimed) all answer the same until
        something else changes. So a :class:`~mandala_computer.ConflictError`
        from here carries a permanent :attr:`~mandala_computer.APIError.reason`
        — the platform's own permanent word, or ``"exists"`` where it sent none
        or sent a word this version does not recognise — and
        :func:`~mandala_computer.is_transient` answers ``False`` for it. Bump
        ``metadata.version`` (or retire a template, for the first ceiling) and
        publish again. The one exception is a clearing word (``contention`` or
        ``starting``): that is the platform's explicit advice to wait, so it is
        kept as sent and ``is_transient`` answers ``True`` for it.

        An invalid document is refused with an
        :class:`~mandala_computer.APIError` (400) whose ``body["problems"]``
        lists every problem, as :meth:`validate` reports them.
        """
        try:
            data = self._t.json_object(
                "POST", _api.TEMPLATES, content=_api.template_document(document)
            )
        except ConflictError as exc:
            refusal = _publish_refusal(exc)
            if refusal is exc:
                raise
            raise refusal from None
        return PublishedTemplate.from_api(data)

    def get(self, namespace: str, name: str, *, version: str | None = None) -> PublishedTemplate:
        """Read one template back, as the document it was written as.

        Works for your own namespace and for ``system``, so you can see what you
        are layering onto. Another account's namespace is a
        :class:`~mandala_computer.NotFoundError`, the same answer a name that
        does not exist gets.

        Your account's own namespace needs an account-wide key: an API key
        confined to a workspace is a
        :class:`~mandala_computer.PermissionDeniedError` (403) there, because
        the document is the account's and may carry its build steps and
        scripts. It can still read ``system`` templates.

        Reading any template document, a ``system`` one included, needs the
        member role or higher; a viewer gets a
        :class:`~mandala_computer.PermissionDeniedError` (403) but can still
        :meth:`list` the catalogue.

        Without ``version`` this is the newest published version of that name —
        which is also what a create naming the unpinned ``namespace/name``
        resolves to. :attr:`~mandala_computer.PublishedTemplate.versions` lists
        the rest.

        A ref you retired is a :class:`~mandala_computer.NotFoundError` whose
        message names the date it went, rather than claiming the template never
        existed. Read the message before concluding you mistyped something.
        """
        data = self._t.json_object(
            "GET",
            _api.template_ref(namespace, name),
            params=_api.template_version_params(version),
        )
        return PublishedTemplate.from_api(data)

    def retire(self, namespace: str, name: str, *, version: str | None = None) -> RetiredTemplates:
        """Retire a template you published, so it stops resolving and stops
        counting against your ceiling.

        WITH ``version`` this retires that one version. WITHOUT it, this retires
        EVERY version of the name — which is what "retire this template" means,
        and is deliberately not :meth:`get`'s "the newest": a delete that
        quietly took the latest one would let a loop walk backwards through a
        history it never asked about. An empty string is refused here rather
        than sent, for the same reason.

        COMPUTERS ARE NOT AFFECTED. A computer is built from the IMAGE the ref
        resolved to and holds no reference to the document, so anything already
        running, stopped or suspended is untouched. What a retire breaks is
        resolution: a NEW create naming the ref is refused.

        THE REF IS STILL SPOKEN FOR, AND STILL COUNTS ONCE. Publishing it again
        afterwards is a :class:`~mandala_computer.ConflictError`, identical
        bytes included, and
        :attr:`~mandala_computer.RetiredTemplates.refs_claimed` does not go
        down. Publish the next version instead.

        Retiring is for an account-wide key: an API key confined to a workspace
        is a :class:`~mandala_computer.PermissionDeniedError` (403) whatever it
        names.
        """
        data = self._t.json_object(
            "DELETE",
            _api.template_ref(namespace, name),
            params=_api.template_version_params(version),
        )
        return RetiredTemplates.from_api(data)


def _wait_timed_out(
    build_id: str, timeout: float, last: BuildProgress | None, poll: _LastPoll
) -> str:
    """What a build wait says when it gives up.

    Four sentences rather than one, because the situations differ in what the
    caller should do next: a build seen running, a wait whose last poll cannot
    be attributed to either side, a build that stopped answering, and one that
    never answered at all. Shared by the sync and async waits so they cannot
    word it differently.

    The middle one is the correction (adversarial review, OPL-3835). It used to
    be folded into the first, which asserted the fleet was fine on the strength
    of a stopwatch — a timeout consistent with this wait's own cap is not proof
    that the cap is what fired.
    """
    if last is not None and poll is _LastPoll.ANSWERED:
        return (
            f"build {build_id} was still running after {timeout:g}s "
            f"(phase {last.phase}, step {last.step} of {last.of}; "
            "the build has not stopped, only this wait has)"
        )
    if last is not None and poll is _LastPoll.UNRESOLVED:
        return (
            f"the {timeout:g}s wait on build {build_id} ran out with its last poll still "
            f"outstanding, so whether the fleet was answering cannot be told from here; "
            f"when it last answered it was in phase {last.phase}, step {last.step} of "
            f"{last.of}. The build has not stopped, only this wait has — read progress() "
            "for where it got to."
        )
    if last is not None:
        return (
            f"build {build_id} could not be reached for the last part of {timeout:g}s; "
            f"when it last answered it was in phase {last.phase}, step {last.step} of "
            f"{last.of}. The build has not stopped, only this wait has — read progress() "
            "for where it got to."
        )
    return f"build {build_id} could not be observed within {timeout:g}s: every poll failed"


class Builds:
    """Compiling template documents into images.

    Its own collection rather than methods on :class:`Templates`, because a
    build is not a property of a published template: ``POST /builds`` takes a
    DOCUMENT, not a ref, and the job it answers with outlives the request and is
    read back by its own id. Publishing and building are separate acts with very
    different costs, and the platform keeps them apart for that reason.

    ACCOUNT-WIDE KEYS ONLY. Builds are the account's, like the templates they
    build: an API key confined to a workspace is refused every method here with
    a :class:`~mandala_computer.PermissionDeniedError` (403) — starting,
    listing, reading, polling, streaming and waiting alike. Such a key launches
    a computer from a published template by its ref instead.

    The member role or higher is needed too, reads included: a viewer is refused
    every method here with the same error, and a role lowered to viewer while
    :meth:`events` is open or :meth:`wait` is polling ends it.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def start(self, document: str, *, no_reuse: bool = False) -> TemplateBuild:
        """Compile a document into a golden image, and return with a job.

        A build takes minutes — an agent image is roughly fifteen — so this
        never blocks. :meth:`wait` is what watches one, :meth:`progress` is the
        poll and :meth:`events` is the stream.

        THE NAMESPACE AND THE FAMILY BOTH HAVE TO BE YOURS, and either one is a
        :class:`~mandala_computer.PermissionDeniedError`. ``spec.family`` is what
        the built image is CALLED on a hypervisor, in a directory shared with
        every computer on that machine, so a build may only write into
        ``golden-<your account id>`` or that and a ``-`` and a name of your
        choosing.

        ``spec.from`` has to name a ``system/...`` template; anything else is a
        400. A document that declares ``spec.build`` steps or ``spec.env`` is
        one that has to be built.

        BUILD SECRETS. ``spec.secrets`` lets build steps read secrets you
        stored, each named by its id and the environment name it is read as
        (``{id: csec-…, as: NAME}``), never by value. They are resolved among
        the account-wide secrets when the build is submitted, and the revision
        each one had then is the one the build reads, even if it is replaced
        later.
        A document may name at most 32; :meth:`Templates.validate` does not
        check that limit, so a longer list first fails here.

        Which refusals are worth retrying:

        - A malformed reference is a 400 that says what is wrong, and a
          reference that does not resolve among the account-wide secrets —
          deleted, never there, a workspace's, or another account's — is a 400
          with one sentence for all of them.
          Neither clears by retrying; fix the document.
        - A secret the document names that cannot be delivered (its value
          cannot be read, is not text an environment variable can carry, or
          the secret was deleted or left the account-wide scope while the
          build was admitted) is a :class:`~mandala_computer.ConflictError`
          with ``reason`` ``"unsupported"``. It is final until the secret is
          replaced or another is named. A platform with no secrets keyring is
          an :class:`~mandala_computer.UnavailableError` (503), which is worth
          retrying.
        - Any other :class:`~mandala_computer.ConflictError` is told apart by
          ``reason``. ``"contention"`` means every builder is busy with another
          build or has no room for one. Nothing is wrong with the document,
          and it is worth retrying; a build can hold a builder for up to about
          45 minutes. ``"unsupported"`` means the builders that answered need
          operator recovery or hold no image of the ``spec.from`` parent.
          Waiting does not clear it. Use
          :func:`~mandala_computer.is_transient` (or ``reason``), not the
          exception class, to decide whether to retry.
        - A :class:`~mandala_computer.PlanLimitError` (402) can mean the storage
          pool has no room. Each build the account keeps counts its template's
          ``disk_gb`` against the pool its computers' disks use; retire template
          versions you no longer launch (:meth:`Templates.retire`) to free
          theirs.
        - A :class:`~mandala_computer.RateLimitError` (429) means another of the
          account's builds is running, or the plan's builds for a rolling day
          are used up; the message says which.

        ``no_reuse`` builds again even when an image already carries this
        document's build digest. Identical documents normally share an image,
        which is what makes a repeated build cheap.
        """
        data = self._t.json_object(
            "POST",
            _api.BUILDS,
            content=_api.template_document(document),
            params=_api.build_params(no_reuse),
        )
        return TemplateBuild.from_api(data)

    def list(self, *, allow_partial: bool = False) -> Listing[TemplateBuild]:
        """Every build the fleet still holds a record of, newest first.

        A build lives on the hypervisor that ran it, so this is a fan-out — and
        like every other fan-out on this surface it FAILS CLOSED. A response
        carrying ``X-GC-Incomplete`` becomes a 503, so a hypervisor that may
        hold one of this account's builds being away (or one that answers with
        rows that cannot be read) arrives as an
        :class:`~mandala_computer.UnavailableError` rather than as a short list.
        For an account created after 2026-11-12, an unreachable hypervisor that
        was never sent one of its builds does not fail the listing; for an older
        account, any hypervisor being away does.

        ``allow_partial`` is the way through, and it is
        :meth:`Computers.list`'s with one difference that matters. The platform
        honoured it here all along and did not DOCUMENT it until OPL-3840, which
        is why this method did not send it and why the text here used to say
        there was no way through at all — a build listing was strictly less
        available than a computer listing for no reason anybody decided.

        The difference is what a short answer LOOKS like. A short build listing
        appends nothing at all. The platform knows which hypervisors may hold
        this account's builds, but not which builds each one still holds, so the
        missing builds are simply absent and ``incomplete`` is ``0`` rather than
        a count. The :class:`~mandala_computer.Listing` saying ``is_complete``
        is false is the only evidence there is.

        A short computer listing can include marked rows, and a short snapshot
        listing can for an account-wide key; a build listing never has any.
        Check ``is_complete`` for all three, including when no marked row is
        present.
        """
        data, incomplete = self._t.listing(_api.BUILDS, params=_api.partial_params(allow_partial))
        return Listing.of([TemplateBuild.from_api(b) for b in data or []], incomplete)

    def get(self, build_id: str) -> TemplateBuild:
        """What became of one build. ``error`` says why a failed one failed.

        The build's output inside ``error`` is kept for 90 days after it
        finished.
        """
        return TemplateBuild.from_api(self._t.json_object("GET", _api.build(build_id)))

    def cancel(self, build_id: str) -> TemplateBuild:
        """Stop one of your builds that is still running, and return it as it
        stands — still ``"running"``: the build is stopped on its hypervisor,
        usually within seconds, and its record says what became of it once it
        has ended. :meth:`get` or :meth:`wait` reads that. A cancelled build is
        ``"failed"``, its ``error`` says it was cancelled, and nothing is
        published.

        While another of the account's builds is running, :meth:`start` is
        refused with a :class:`~mandala_computer.RateLimitError`; this is the
        way out. A cancelled build still counts as the running build until it
        has ended, and against the daily build allowance like any build that
        failed, unless it was stopped before its hypervisor began copying its
        base image.

        A build that has already finished, or is finishing, is a
        :class:`~mandala_computer.ConflictError`: there is nothing to stop, so
        read it for its outcome. One that finished publishing before the stop
        reached it stays ``"succeeded"``.
        """
        data = self._t.json_object("POST", _api.build_action(build_id, "cancel"))
        return TemplateBuild.from_api(data)

    def progress(self, build_id: str, *, timeout_cap: float | None = None) -> BuildProgress:
        """What a build is DOING, as against what became of it.

        The polling half; :meth:`events` is the same record as a stream. Use
        this for anything that reconnects, restarts, or cannot hold a socket
        open. It stays readable after the build has finished, so a program that
        was not attached at the time can still see which step failed. The
        build's output is kept for 90 days after it finished.
        """
        data = self._t.json_object(
            "GET", _api.build_action(build_id, "progress"), timeout_cap=timeout_cap
        )
        return BuildProgress.from_api(data)

    def events(self, build_id: str) -> Iterator[BuildProgress]:
        """The same record as :meth:`progress`, as an event stream.

        Yields every ``progress`` and the final ``done``. A ``progress`` is sent
        only when something actually moved, so every one of them is news; the
        ``done`` is the last event of a build that finished, INCLUDING one that
        failed — a failed build is a ``done`` whose ``status`` says ``failed``,
        not an ``error`` event.

        An ``error`` event means the STREAM could not go on and says nothing
        about the build; it is raised, because a caller who kept reading would be
        told nothing more and a build they still care about needs
        :meth:`progress`. Attaching to a build that has already finished is not
        an error — one ``progress`` and one ``done`` arrive immediately.

        An account may hold eight of these open at once; the ninth is a
        :class:`~mandala_computer.RateLimitError`.


        TO STOP READING EARLY, CLOSE THE ITERATOR. A bare ``break`` leaves this
        generator suspended at its yield, and nothing inside it unwinds until it
        is closed or collected — so the stream stays checked out, and an account
        holds only eight at once (adversarial review, OPL-3835). The ``closing``
        wrapper inside cannot help with that: it runs when this generator ends,
        which a ``break`` does not do. :func:`contextlib.closing` around the call
        makes it concise, the same way :meth:`Computer.agent_stream` says::

            with closing(client.builds.events(build_id)) as stream:
                for progress in stream:
                    if progress.step == 3:
                        break

        A ``done`` that disagrees with itself — the event that ends the stream,
        carrying a payload that says the build is still running — is a truncated
        stream and raises rather than ending the iteration. See
        :attr:`~mandala_computer.BuildProgress.done`.
        """
        # Closed explicitly, the way `Computer.agent_stream` closes its own
        # stream and for the same reason (/code-review, OPL-3835). Every exit
        # from this loop abandons the inner generator rather than finishing it:
        # the NORMAL one is a `return` on the done event, and the three failures
        # are raises. Left bare, the `with self._http.stream(...)` inside
        # Transport.sse unwinds whenever the collector reaches it, and an
        # account may hold only eight of these open at once — the ninth is a
        # RateLimitError. A leaked stream costs a real slot.
        with closing(self._t.sse("GET", _api.build_action(build_id, "events"))) as stream:
            yield from self._events(build_id, stream)

    def _events(self, build_id: str, stream: Iterator[SSEEvent]) -> Iterator[BuildProgress]:
        for event in stream:
            if event.event == "error":
                raise build_stream_error(build_id, event.data)
            if event.event not in ("progress", "done"):
                continue
            if not isinstance(event.data, Mapping):
                # A malformed ``done`` is the end of the stream with the answer
                # missing, and skipping it left this waiting on a connection the
                # platform had finished with. A malformed ``progress`` is
                # different — it is news rather than an answer, so it is skipped
                # and the next one is read.
                if event.event == "done":
                    raise MandalaError(_api.build_stream_truncated(build_id, malformed=True))
                continue
            progress = BuildProgress.from_api(event.data)
            contradiction = build_contradiction(progress)
            if contradiction is not None:
                # A record that disagrees with itself, on either event. Raised
                # rather than yielded: a caller cannot act on a build that is
                # both finished and running, and the TypeScript SDK refuses the
                # same shape (OPL-3835).
                raise MandalaError(contradiction)
            if event.event == "done" and not progress.done:
                # A ``done`` whose payload says the build is still running is the
                # malformed case too — see BuildProgress.done. Raised BEFORE the
                # yield, so a caller cannot act on it as progress and then be
                # told the stream was never valid.
                raise MandalaError(_api.build_stream_truncated(build_id, malformed=True))
            yield progress
            if event.event == "done":
                return
        # The stream ended without saying so. Returning here is indistinguishable
        # from finishing, so a caller looping over this would report a build it
        # stopped watching as a build that ended.
        raise MandalaError(_api.build_stream_truncated(build_id, malformed=False))

    def wait(self, build_id: str, timeout: float = 1800.0, poll: float = 5.0) -> BuildProgress:
        """Block until a build stops running, and answer where it got to.

        Polls :meth:`progress` rather than holding the stream open, because a
        wait is the case the stream is worst at: it reconnects badly, it is
        bounded to eight per account, and a caller who only wants the outcome
        has no use for the events in between.

        It does NOT raise for a build that failed. ``succeeded`` and ``failed``
        are two situations with two remedies — one has an image and the other
        has a step to fix — and an exception flattens them into "something went
        wrong", which is the mistake the move work established the rule about.
        Read ``status``, ``error``, and ``steps`` to see which step stopped it.

        Raises :class:`~mandala_computer.TimeoutError` if the build is still
        going when ``timeout`` runs out. The build is not stopped by that; only
        the waiting is. ``timeout`` and ``poll`` must both be finite and
        non-negative — a ``ValueError`` before the first request otherwise, in
        both halves, for the reasons :func:`check_wait_args` gives.

        The default timeout is generous because the work is: most of a build is
        copying a multi-gigabyte base image before a single step of the document
        runs, and an agent image is roughly fifteen minutes in total.
        """
        check_wait_args(timeout, poll)
        deadline = time.monotonic() + timeout
        last: BuildProgress | None = None
        # Whether the MOST RECENT poll answered, as against whether any ever did.
        # Without it the timeout quotes a stale ``last`` and says the build "was
        # still running" — a claim about the present tense, made from a reading
        # that may be half an hour old and followed by nothing but failures.
        poll_state = _LastPoll.FAILED
        while True:
            # Reset every iteration, so a Retry-After raises THIS sleep and not
            # every later one. Left assigned to `poll` it ratcheted: one 429 with
            # Retry-After: 30 turned a five-second poll into a thirty-second one
            # for the rest of the wait (/code-review, OPL-3835). The TypeScript
            # twin keeps `pollMs` immutable for the same reason.
            delay = poll
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(_wait_timed_out(build_id, timeout, last, poll_state))
            started = time.monotonic()
            try:
                # The poll carries what is left of the wait, not the client's own
                # timeout. Without the cap a ``wait(timeout=1)`` could sit in one
                # request for the default sixty seconds — and for ever against a
                # caller-supplied client with no timeout at all. The same cap
                # Computer.wait_until_built passes to its refresh.
                last = self.progress(build_id, timeout_cap=remaining)
                poll_state = _LastPoll.ANSWERED
                # ``done`` and not a comparison against a list of statuses: the
                # platform derives it from the JOB rather than from the phase,
                # and the phase is read out of a log the document's own steps
                # write into.
                if last.done:
                    return last
            except MandalaError as err:
                # A hypervisor briefly away during a fifteen-minute build is
                # ordinary, and is what this loop is for. A 4xx other than
                # 408/409/429 is a request the platform refused on its merits,
                # and propagates now rather than in half an hour.
                #
                # This module had its own copy of that rule, arrived at over two
                # reviews, and its docstring called itself "the second front of
                # OPL-3724" because it no longer matched the TypeScript SDK. It
                # is now _is_transient_for_poll, which every wait in this package
                # and both sibling clients ask — and which took this copy's two
                # corrections with it: 408 is retryable per RFC 9110, and the
                # range test is `>= 500` rather than "not a 4xx" so that a 301
                # from a misconfigured base URL is not polled for half an hour.
                if not _is_transient_for_poll(err):
                    raise
                # What the MOST RECENT poll said about the platform, in three
                # states. A poll cut short by this wait's own cap did not fail
                # to answer — it was never given time to — but a timeout merely
                # CONSISTENT with that cap is not proof it fired, so the third
                # state exists and the message declines to blame either side
                # (adversarial review, OPL-3835).
                poll_state = classify_poll_failure(
                    err, started, remaining, self._t.phase_ceiling(err)
                )
                delay = _poll_delay(err, poll)
            if poll_state is _LastPoll.ANSWERED and last is not None:
                # OUTSIDE the handler above, which treats a bare MandalaError as
                # transient by design — raised inside it, this was swallowed and
                # retried until the deadline (OPL-3835).
                contradiction = build_contradiction(last)
                if contradiction is not None:
                    raise MandalaError(contradiction)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(_wait_timed_out(build_id, timeout, last, poll_state))
            time.sleep(min(delay, remaining))


class Moves:
    """The moves on this account, live and recently finished.

    Its own collection because ``GET /moves`` is its own route, account-scoped
    rather than hanging off a computer — which is the platform's decision and the
    right one: a move is a fact about a computer that is currently on one host
    and about to be on another, and during the window that matters that is
    exactly what nobody can say.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(self) -> builtins.list[Move]:
        """Every move worth reading: the ones still running, and the ones that
        finished within the last day and have not been dismissed.

        Two things to get from a listing rather than a per-computer read. A move
        you started is found by its ``computer_id`` —
        :meth:`~mandala_computer.Computer.wait_for_move` does exactly that. And a
        move you did NOT start is what the "another computer on this account is
        being moved right now" refusal is about: one runs per account at a time,
        and this is where you find out which and how far along.

        A finished move stays here for a day so that an outcome is still readable
        by somebody who went away while it ran. Read ``live``, not the row's
        absence.

        An API key issued against a workspace sees the moves of computers in that
        workspace only.
        """
        # The platform answers ``{"moves": [...]}``; a caller gets the list. The
        # envelope exists because the route is account-scoped and could grow a
        # sibling field, and unwrapping it here is what keeps that from being
        # every caller's problem. ``move_rows`` is the row-shape check every
        # other listing gets from ``json_array``.
        return [Move.from_api(m) for m in move_rows(self._t.json_object("GET", _api.MOVES))]


class Sizes:
    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(self) -> builtins.list[Size]:
        data = self._t.json_array("GET", _api.SIZES)
        return [Size.from_api(s) for s in data]


AUDIT_LOG_DOC = """The account's audit log: who did what on the account, newest first.

    Sign-ins, a member's password and two-factor changes (``password.*``,
    ``two_factor.*``), members, API keys and OAuth apps, SSH keys, desktop
    credentials reissued after a leak (``desktop_credentials.rotated``),
    secrets, workspaces, webhooks, public URLs, computer lifecycle, snapshots,
    schedules, plan changes, account policy changes, an account closure being
    requested, cancelled or started (``account.closure_requested``,
    ``account.closure_cancelled``, ``account.closure_started``), artifacts and
    retained results the platform removed early from a full store
    (``result.evicted``), what else the platform did on its own, such as
    suspending, stopping or deleting a computer because the account was over
    its plan or out of credit, and the actions Mandala staff take on the
    account, kept for :attr:`~mandala_computer.AuditLogPage.retention_days`
    days.

    An entry for something a person did names them. Its actor's ``ip`` is
    recorded, when it was known, only on the account they were working in, and
    is ``None`` on their other accounts. An entry the platform wrote on its
    own, such as ``result.evicted`` or ``account.closure_started``, names no
    person: its actor's ``type`` is ``system`` and its ``email`` is ``None``.

    OWNERS ONLY, WITH AN ACCOUNT-WIDE CREDENTIAL. A member or viewer is refused
    with :class:`~mandala_computer.PermissionDeniedError`, and so is a key
    confined to a workspace or to computers, even an owner's. While the log
    cannot be read the platform answers 503
    (:class:`~mandala_computer.UnavailableError`) rather than an empty page.

    Entries never hold content: what a computer was asked to do interactively
    (input, exec, windows, clipboard, files) is in its activity history, not
    here.
    """

AUDIT_LOG_LIST_DOC = """One page of entries, newest first.

        Filter by ``since``/``until`` (or ``from_``/``to``: an aware
        ``datetime``, an RFC 3339 timestamp with a zone, a ``date`` or a
        ``YYYY-MM-DD`` string), ``actor`` (a user id, email, key id or
        ``op_…`` label), ``action`` (exact, or a prefix ending in ``.*`` such
        as ``computer.*``) and ``target``. ``limit`` is 1 to 200 (the
        platform's default is 50). Pass the page's ``next_cursor`` back as
        ``cursor``, WITH THE SAME FILTERS, for the next, older page; it is
        ``None`` on the last.

        READ :attr:`~mandala_computer.AuditLogPage.complete` BEFORE RELYING ON
        AN ABSENCE: when the platform knows entries are missing in the window,
        it is ``False`` and :attr:`~mandala_computer.AuditLogPage.gaps` says
        when. Arguments are checked before anything is sent.
        """

AUDIT_LOG_EXPORT_DOC = """The same entries as :meth:`list`, with the same filters, as
        CSV (the default) or JSON Lines (``format="jsonl"``), up to 10,000 per
        call, newest first.

        When there are more, :attr:`~mandala_computer.AuditLogExport.next_cursor`
        is the ``cursor`` for the next call, with the same filters.
        :attr:`~mandala_computer.AuditLogExport.complete` is ``False`` when
        entries are known to be missing in the window (or the platform did not
        say); read the gaps from :meth:`list`. CSV cells that would start a
        spreadsheet formula arrive prefixed with an apostrophe. The export is
        itself recorded on the log, as ``audit_log.export``.
        """

_AUDIT_EXPORT_TYPES = {"csv": "text/csv", "jsonl": "application/x-ndjson"}


def _audit_window(since: object, until: object, from_: object, to: object) -> tuple[object, object]:
    """The audit window, from whichever spelling of each bound was used."""
    if since is not None and from_ is not None:
        raise TypeError("audit_log takes since= or from_=, not both")
    if until is not None and to is not None:
        raise TypeError("audit_log takes until= or to=, not both")
    return (since if since is not None else from_), (until if until is not None else to)


def _filename_from(disposition: str | None) -> str | None:
    """The filename a Content-Disposition header names, if it names one.

    ``filename*=UTF-8''...`` first, percent-decoded; one that does not decode
    is kept as sent rather than failing an export whose body arrived intact.
    Then the quoted form up to its closing quote (a semicolon is legal inside
    it; an empty name is no name), then a bare or unterminated one.
    """
    if not disposition:
        return None
    star = re.search(r"filename\*=UTF-8''([^;]+)", disposition, re.IGNORECASE)
    if star:
        try:
            return unquote(star.group(1), errors="strict")
        except UnicodeDecodeError:
            return star.group(1)
    quoted = re.search(r'filename="([^"]*)"', disposition, re.IGNORECASE)
    if quoted:
        return quoted.group(1) or None
    plain = re.search(r'filename="?([^";\s]+)', disposition, re.IGNORECASE)
    return plain.group(1) if plain else None


def _audit_export(fmt: str, content: bytes, headers: Mapping[str, str]) -> AuditLogExport:
    """An export's body and the two headers that say where it stands.

    The Content-Type must be the format asked for: a proxy's HTML page handed
    back as a CSV would be written to disk as an audit record. Only an explicit
    ``X-Audit-Complete: true`` counts as whole, since a missing header is not
    evidence.
    """
    expected = _AUDIT_EXPORT_TYPES[fmt]
    content_type = headers.get("content-type", "")
    if content_type.partition(";")[0].strip().lower() != expected:
        raise MandalaError(
            f"GET {_api.ACCOUNT_AUDIT_EXPORT} answered {content_type or 'no Content-Type'}, "
            f"not {expected}"
        )
    try:
        content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MandalaError(
            f"GET {_api.ACCOUNT_AUDIT_EXPORT} answered text that is not UTF-8"
        ) from exc
    nxt = (headers.get("x-next-cursor") or "").strip()
    return AuditLogExport(
        format=fmt,
        content=content,
        content_type=content_type,
        next_cursor=nxt or None,
        complete=(headers.get("x-audit-complete") or "").strip().lower() == "true",
        filename=_filename_from(headers.get("content-disposition")),
    )


class AuditLog:
    __doc__ = AUDIT_LOG_DOC

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(
        self,
        *,
        since: datetime | date | str | None = None,
        until: datetime | date | str | None = None,
        from_: datetime | date | str | None = None,
        to: datetime | date | str | None = None,
        actor: str | None = None,
        action: str | None = None,
        target: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> AuditLogPage:
        lo, hi = _audit_window(since, until, from_, to)
        params = _api.audit_log_params(lo, hi, actor, action, target, cursor, limit=limit)
        return AuditLogPage.from_api(self._t.json_object("GET", _api.ACCOUNT_AUDIT, params=params))

    list.__doc__ = AUDIT_LOG_LIST_DOC

    def export(
        self,
        *,
        since: datetime | date | str | None = None,
        until: datetime | date | str | None = None,
        from_: datetime | date | str | None = None,
        to: datetime | date | str | None = None,
        actor: str | None = None,
        action: str | None = None,
        target: str | None = None,
        cursor: str | None = None,
        format: Literal["csv", "jsonl"] | None = None,
    ) -> AuditLogExport:
        lo, hi = _audit_window(since, until, from_, to)
        params = _api.audit_log_params(
            lo, hi, actor, action, target, cursor, format=format, exporting=True
        )
        fmt = params.get("format", "csv") if params else "csv"
        content, headers = self._t.binary_with_headers(
            "GET",
            _api.ACCOUNT_AUDIT_EXPORT,
            accept=_AUDIT_EXPORT_TYPES[fmt],
            content_types=(_AUDIT_EXPORT_TYPES[fmt],),
            params=params,
        )
        return _audit_export(fmt, content, headers)

    export.__doc__ = AUDIT_LOG_EXPORT_DOC


class Account:
    """Instantaneous account-wide quota, who the credential is, whether the
    account is scheduled to be closed, and its policy switches; historical
    metering is on Usage. The audit log is :attr:`audit_log`."""

    def __init__(self, transport: Transport) -> None:
        self._t = transport
        #: The account's audit log. Owners only.
        self.audit_log = AuditLog(transport)

    def read(self) -> AccountQuota:
        """Read current plan ceilings and observed consumption.

        Check each ``complete`` group before using remaining headroom; unknowns
        stay None. This advisory observation reserves nothing and can become
        stale immediately. Snapshot headroom excludes in-flight reservations.
        """
        return AccountQuota.from_api(self._t.json_object("GET", _api.ACCOUNT))

    def whoami(self) -> Whoami:
        """Who this client's credential is: the person it was issued to, the
        account and role it acts with (the role as it is now), the workspace it
        is confined to, and the key itself — whether it can manage keys
        included.

        Needs no permission and any role, and a suspended account can ask it:
        ``account.status`` is how such a caller finds out why nothing else
        works.
        """
        return Whoami.from_api(self._t.json_object("GET", _api.WHOAMI))

    def closure(self) -> AccountClosure:
        """Whether an owner has asked for the account to be closed, and when it
        will be deleted. ``status`` is ``none`` when it is not being closed.

        A closure is asked for in the dashboard, by an owner who signs in and
        proves who they are again. THERE IS NO CALL THAT ASKS FOR ONE, on
        purpose: an API key cannot start the deletion of an account. From the
        request the account has seven days, in which it works as usual except
        that nothing new can be bought for it, and any owner can cancel
        (:meth:`cancel_closure`). At ``purge_at`` everything in the account is
        deleted.

        OWNERS ONLY, WITH AN ACCOUNT-WIDE CREDENTIAL. A member or viewer is
        refused with :class:`~mandala_computer.PermissionDeniedError`, and so
        is a key confined to a workspace or to computers, even an owner's.
        Where closing an account from the dashboard is not offered, this is a
        :class:`~mandala_computer.NotFoundError` whose ``code`` is
        ``ACCOUNT_CLOSURE_DISABLED``: no closure can be scheduled there.
        """
        return AccountClosure.from_api(self._t.json_object("GET", _api.ACCOUNT_CLOSURE))

    def cancel_closure(self) -> AccountClosureCancelled:
        """Cancel a scheduled closure, so the account is kept. Nothing in the
        account was deleted, and nothing is. Every owner is emailed that it
        was cancelled, and by whom, and the cancellation is recorded on the
        audit log.

        ``renewal`` in the answer says what became of the subscription's
        renewal: ``restored`` when the closure request had stopped it and it is
        back on, ``pending`` while it is being turned back on, ``ended`` when
        the subscription ended in the meantime (choose a plan to continue),
        ``unchanged`` when the request had not changed it.

        Owners only, with an account-wide credential, as :meth:`closure` is.
        The refusals, told apart by the error's ``code``:

        - :class:`~mandala_computer.NotFoundError`
          ``ACCOUNT_CLOSURE_NOT_REQUESTED``: the account is not scheduled to be
          closed, so there is nothing to cancel.
        - :class:`~mandala_computer.NotFoundError` ``ACCOUNT_CLOSURE_DISABLED``:
          closing an account from the dashboard is not offered here.
        - :class:`~mandala_computer.ConflictError`
          ``ACCOUNT_CLOSURE_IN_PROGRESS``: the deletion has started and can no
          longer be cancelled. Waiting does not change that.
        - :class:`~mandala_computer.UnavailableError` (503): the cancellation
          could not be recorded, so nothing was changed and the closure is
          still scheduled. Send it again.

        It is not retried for you. After any other failure, read
        :meth:`closure` before deciding the account is kept.
        """
        return AccountClosureCancelled.from_api(
            self._t.json_object("POST", _api.ACCOUNT_CLOSURE_CANCEL)
        )

    def policy(self) -> AccountPolicy:
        """The account's policy switches: restrictions an owner turns on for
        everyone on the account, every API key and every connected app
        (``disable_agent``, ``disable_snapshot_schedules``, ``require_mfa``).

        Any role can read them, so a member whose call was refused can see why.
        A switch in ``locked_by_operator`` was set by Mandala and only Mandala
        support can turn it off. ``pending`` names a switch the hosts have not
        all confirmed yet, with how many have not.
        """
        return AccountPolicy.from_api(self._t.json_object("GET", _api.ACCOUNT_POLICY))

    def update_policy(
        self,
        *,
        disable_agent: bool | None = None,
        disable_snapshot_schedules: bool | None = None,
        require_mfa: bool | None = None,
    ) -> AccountPolicy:
        """Turn policy switches on (``True``) or off (``False``), and answer the
        switches after the change.

        Only the switches you name are sent; the rest are left as they are.
        Naming none, or a value that is not a real ``bool``, is a
        ``ValueError`` before anything is sent.

        OWNERS ONLY, WITH AN ACCOUNT-WIDE CREDENTIAL. A member or viewer is
        refused with :class:`~mandala_computer.PermissionDeniedError`, and so
        is a key confined to a workspace or to computers (403, no ``code``).
        The other refusals, told apart by the error's ``code``, change nothing
        in the request:

        - :class:`~mandala_computer.PermissionDeniedError` ``POLICY_LOCKED``:
          the switch was set by Mandala (``locked_by_operator``), so only
          Mandala support can turn it off.
        - :class:`~mandala_computer.PermissionDeniedError`
          ``MFA_NOT_ENROLLED``: turning ``require_mfa`` on needs two-factor
          authentication set up for the person making the change first.
        - :class:`~mandala_computer.UnavailableError` (503): the change could
          not be written to the audit trail, so nothing was applied. Send it
          again.

        Turning ``disable_agent`` on stops a run that is already going at its
        next model call. Turning ``disable_snapshot_schedules`` on stops the
        schedules already set from taking snapshots; until every host running
        one of the account's computers has confirmed, the answer's ``pending``
        names the switch with how many have not (the same when turning it
        off). Read :meth:`policy` again to see it clear.

        Turning ``require_mfa`` on while anyone on the account has no
        two-factor authentication REISSUES THE DESKTOP CREDENTIALS OF EVERY
        COMPUTER on the account (``vnc.token`` and ``vnc.view_token``): saved
        desktop and terminal URLs and every ``embed_url`` you have published
        stop working at once, and a desktop or terminal already open closes
        when its computer is reissued. Read each computer again
        (``computers.get(id)``) for fresh ones. Guest tokens already issued on
        the account end too, and no new one is issued for ten minutes. The same
        happens later, while the switch is on, if somebody on the account turns
        their two-factor authentication off or has it removed. Nothing is
        reissued when everyone already has it. The SSH keys of a person without
        it are refused on the account's computers until they set it up.

        Every change is recorded on the audit log as a ``policy.changed``
        entry, one per switch that moved.
        """
        body = _api.account_policy_body(
            disable_agent=disable_agent,
            disable_snapshot_schedules=disable_snapshot_schedules,
            require_mfa=require_mfa,
        )
        return AccountPolicy.from_api(
            self._t.json_object("PATCH", _api.ACCOUNT_POLICY, json=body), "PATCH account/policy"
        )


class Credits:
    """The account's Mandala AI credits: what funded agent runs spend.

    An agent run started without a ``model_key`` runs on these (see
    :meth:`~mandala_computer.Computer.agent_stream`). Its own collection because
    ``GET /credits`` is its own route, account-wide like ``GET /usage``: a key
    confined to a workspace is refused with
    :class:`~mandala_computer.PermissionDeniedError`, because the ledger belongs
    to the whole account. Every role can read it, and so can an account with no
    plan or a suspended one.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def read(self, *, before: int | None = None, limit: int | None = None) -> CreditReport:
        """The balance, the live lots, this period's plan grant, and one page of
        the journal, newest first.

        Follow :attr:`~mandala_computer.CreditReport.next_before` as ``before=``
        until it is ``None`` to walk older entries; entries recorded after the
        first page do not shift the pages behind it. ``limit`` is entries per
        page, 1 to 100 (the platform's default is 50). The balances and lots
        are current on every page, not pinned to the first. Reading never issues
        or expires credits.

        After a plan renews, the last period's allowance has expired and the new
        one is issued only once the renewal invoice is paid, usually about an
        hour later. Until then, and for as long as the payment is declined,
        ``grant.granted_micros`` is 0 and only other credit, such as a top-up,
        funds an agent run.

        Amounts are integer micros (1,000,000 = $1), markup included.
        """
        data = self._t.json_object("GET", _api.CREDITS, params=_api.credits_params(before, limit))
        return CreditReport.from_api(data)


def _usage_window(
    since: datetime | str | None,
    until: datetime | str | None,
    from_: datetime | str | None,
    to: datetime | str | None,
) -> tuple[datetime | str | None, datetime | str | None]:
    """``usage.read``'s window, from whichever spelling of each bound was used."""
    if since is not None and from_ is not None:
        raise TypeError("usage.read() takes since= or from_=, not both")
    if until is not None and to is not None:
        raise TypeError("usage.read() takes until= or to=, not both")
    return (since if since is not None else from_), (until if until is not None else to)


class Usage:
    """What this account has used.

    Its own collection because ``GET /usage`` is its own route, account-scoped
    like ``GET /moves`` rather than hanging off a computer — which it could not
    be: the figures include computers that have since been deleted, and those are
    exactly the ones an unexpected usage total belongs to.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def read(
        self,
        *,
        since: datetime | str | None = None,
        until: datetime | str | None = None,
        from_: datetime | str | None = None,
        to: datetime | str | None = None,
    ) -> UsageReport:
        """Running hours weighted by cores and memory, the storage held, and
        the per-computer breakdown behind the totals.

        Use this to monitor resource use. On a subscription these measurements
        add no usage charge; AI-credit usage is separate. On pay as you go they
        are what compute and disk are priced from, and ``credits.read()`` is the
        record of what was charged.

        With no arguments the window is the account's current billing period so
        far, capped at its most recent 62 days; ``period`` still describes the
        whole period, so compare ``from_`` with ``period.start``. Name
        ``since``/``until`` for a window that has closed. Both take an aware
        ``datetime`` or an RFC 3339 string with a zone; a naive datetime is
        refused rather than guessed at, because the zone that would have to be
        assumed is not necessarily yours. They are sent as ``from``/``to``,
        which ``from`` being a keyword is the whole reason for the other
        spelling.

        ``from_`` and ``to`` are the same two bounds under the names the wire
        and the other clients use: ``from_=`` is ``since=`` and ``to=`` is
        ``until=``. Naming one bound both ways raises :class:`TypeError`, even
        with the same value.

        Check :attr:`~mandala_computer.UsageReport.degraded` and
        :attr:`~mandala_computer.UsageReport.unmetered` on the way out. Each
        figure is a sum across the fleet, so a hypervisor that did not answer
        leaves a total that is quietly short rather than an obviously missing
        row, and those two flags are the only thing that says so.

        macOS computers are not in these figures: their hours, disk and snapshots
        are left out of every total and of ``usage.computers``, and neither flag
        is set for it. Where a Mac is charged for on pay as you go, it is by the
        UTC day, as a ``compute`` entry in ``client.credits.read()``.
        """
        since, until = _usage_window(since, until, from_, to)
        data = self._t.json_object("GET", _api.USAGE, params=_api.usage_params(since, until))
        return UsageReport.from_api(data)


class Webhooks:
    """Account webhooks: signed POSTs of this account's events, to an endpoint
    you chose (platform OPL-3923, OPL-4300).

    The second transport for events, beside the socket. The socket is for a
    caller that is attached and waiting; a webhook is for one that wants to be
    WOKEN — CI, a queue worker, anything that would otherwise poll. What
    arrives is the event object exactly as the socket frames it, under three
    Standard Webhooks headers that :func:`mandala_computer.verify` checks.

    A subscription is a standing instruction to make the platform send HTTP to
    an address you chose, which is why there are ten per account on every paid
    plan and none without one, and why the endpoint must be ``https://`` and
    resolve to a public address. The secret is answered ONCE, on
    :meth:`create` and :meth:`rotate`, and is never readable again.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(self) -> builtins.list[Webhook]:
        """Every subscription on the account, oldest first, with its health.

        No secret is ever in this list. An API key issued against a workspace
        sees the subscriptions confined to that workspace only.
        """
        rows = self._t.json_array("GET", _api.WEBHOOKS)
        return [Webhook.from_api(w, f"GET webhooks: webhook {i}") for i, w in enumerate(rows)]

    def create(
        self,
        url: str,
        *,
        description: str | None = None,
        events: Sequence[str] | None = None,
        computers: Sequence[str] | None = None,
        enabled: bool | None = None,
    ) -> WebhookCreated:
        """Subscribe an HTTPS endpoint to this account's events.

        THE ANSWER CARRIES THE SECRET, ONCE. Read
        :attr:`~mandala_computer.WebhookCreated.secret` off the return value
        and store it; it is not readable again, and :meth:`rotate` is how you
        get a new one.

        ``events`` narrows to some types — the socket's vocabulary less
        ``file.changed``; an unknown one is a 400 that lists them — and
        ``computers`` to some machines, up to 64, which need not exist yet.
        Omit either, or pass ``[]``, for everything. Both take a LIST: a bare
        string is refused rather than read as its letters. ``enabled=False``
        creates it switched off, to enable later.

        macOS computers send no webhook events at all: a subscription that names
        one is accepted and receives nothing for it, so poll the computer
        instead. Windows computers never send ``window.*``,
        ``clipboard.changed``, ``computer.ready`` or ``process.exited``; they do
        send the other ``computer.*`` types. Events reported from inside the
        computer (``source`` ``"guest"``) reach webhooks at a limited rate per
        computer, and one whose ``data`` is over 16 KiB is not sent; both still
        reach the stream.

        The endpoint is checked upstream at create — ``https://``, no
        credentials in it, a public address behind the name — and a 400 names
        the rule it broke. The eleventh subscription on an account is a
        :class:`~mandala_computer.ConflictError` naming the cap. Until your
        email address is verified this is a
        :class:`~mandala_computer.PermissionDeniedError` whose message begins
        ``Verify your email before``, as are an :meth:`update` to a different
        ``url`` or with ``enabled=True`` on a disabled subscription, and a
        :meth:`rotate`; verifying the address in the dashboard clears it.
        """
        body = _api.webhook_body(
            create=True,
            url=url,
            **_named(description=description, events=events, computers=computers, enabled=enabled),
        )
        return WebhookCreated.from_api(self._t.json_object("POST", _api.WEBHOOKS, json=body))

    def get(self, webhook_id: str) -> Webhook:
        """One subscription, with its health: when the endpoint last accepted a
        delivery, when one last failed, the status of the newest attempt, and
        whether the platform has disabled it. Never the secret."""
        return Webhook.from_api(self._t.json_object("GET", _api.webhook(webhook_id)))

    def update(
        self,
        webhook_id: str,
        *,
        url: str | None = None,
        description: str | None = None,
        events: Sequence[str] | None = None,
        computers: Sequence[str] | None = None,
        enabled: bool | None = None,
    ) -> Webhook:
        """Change the endpoint, the description, the filters, or ``enabled``.

        Only what you name is sent; the rest is left as it is. Naming nothing
        is refused here, because an update that changes nothing is never what
        a caller meant. ``events=[]`` or ``computers=[]`` CLEARS that filter
        back to everything — an empty list is sent, not dropped.

        ``enabled=True`` clears a ``failing`` disable and starts fresh;
        ``enabled=False`` stops deliveries and records that you chose to. A new
        ``url`` is checked exactly as on create.

        Until your email address is verified, a different ``url``, or
        ``enabled=True`` on a disabled subscription, is a
        :class:`~mandala_computer.PermissionDeniedError` whose message begins
        ``Verify your email before``. A change to the description or filters,
        ``enabled=False``, or the same ``url`` again is not refused.
        """
        body = _api.webhook_body(
            create=False,
            **_named(
                url=url,
                description=description,
                events=events,
                computers=computers,
                enabled=enabled,
            ),
        )
        return Webhook.from_api(self._t.json_object("PATCH", _api.webhook(webhook_id), json=body))

    def delete(self, webhook_id: str) -> None:
        """Remove the subscription and every delivery record it holds, pending
        ones included. Nothing more is sent to the endpoint."""
        self._t.request("DELETE", _api.webhook(webhook_id))

    def rotate(self, webhook_id: str) -> WebhookCreated:
        """Mint a new secret and answer it — once, like a create.

        The old one goes on being honoured for 24 hours: every delivery in
        that window carries two signatures on the one header, new first, and
        :func:`mandala_computer.verify` accepts either, so a receiver can be
        moved to the new secret at any point in the window without refusing a
        delivery. Rotating again inside the window replaces the previous secret
        rather than keeping three.

        Until your email address is verified this is a
        :class:`~mandala_computer.PermissionDeniedError` whose message begins
        ``Verify your email before``.
        """
        data = self._t.json_object("POST", _api.webhook_action(webhook_id, "rotate"))
        return WebhookCreated.from_api(data)

    def test(self, webhook_id: str) -> WebhookDelivery:
        """Queue one signed delivery of a synthetic ``webhook.test`` event.

        Through the ordinary path, so it is signed, retried and recorded
        exactly as a real one. The answer is the delivery ACCEPTED, not
        finished: what the endpoint said comes from :meth:`deliveries`, once
        :attr:`~mandala_computer.WebhookDelivery.is_finished`. A disabled
        subscription is a :class:`~mandala_computer.ConflictError`; enable it
        first.

        A test sent while the subscription's queue is full (10,000 unfinished
        deliveries) is answered with a delivery that is already ``dropped``,
        with :attr:`~mandala_computer.WebhookDelivery.last_error` starting
        ``queue full``, and is never sent: check
        :attr:`~mandala_computer.WebhookDelivery.state` before waiting on it.
        """
        data = self._t.json_object("POST", _api.webhook_action(webhook_id, "test"))
        return WebhookDelivery.from_api(data)

    def deliveries(
        self,
        webhook_id: str,
        *,
        before: str | None = None,
        limit: int | None = None,
        state: str | None = None,
    ) -> builtins.list[WebhookDelivery]:
        """One page of deliveries, newest first by when they were queued, each
        with its state, its attempt count and the status or one-line error of
        its newest attempt: the newest hundred, unless ``limit`` (1 to 100)
        says fewer.

        Finished deliveries are kept until seven days after they were queued,
        and at most the newest 200 in each finished state (``delivered``,
        ``exhausted``, ``dropped``), so on a busy subscription one can go within
        minutes; pending ones are kept until they finish. Events dropped while
        the queue is full are one ``dropped`` delivery per stretch, for the
        first of them, whose ``last_error`` counts them (``queue full: N events
        dropped``). This is where an ``exhausted`` delivery shows up — nothing
        is dropped silently while the account is active, except the events from
        inside a computer that :meth:`create` describes. A delivery exhausts
        about fourteen hours after it was queued, so on a busy subscription it
        is far from the newest: pass ``state="exhausted"`` (or ``"pending"``,
        ``"in_flight"``, ``"delivered"``, ``"dropped"``), or page back with
        ``before``, the :attr:`~mandala_computer.WebhookDelivery.id` of the last
        delivery of the previous page. A page shorter than ``limit`` is the last
        one. A ``before`` that is not a delivery to this subscription, or one
        pruned since (under either limit), is an
        :class:`~mandala_computer.APIError` (400): start again from the newest
        page. A ``limit`` outside 1 to 100, or a ``state`` not among those five,
        is a ``ValueError`` before anything is sent.
        """
        data = self._t.json_array(
            "GET",
            _api.webhook_action(webhook_id, "deliveries"),
            params=_api.delivery_params(before, limit, state),
        )
        return [
            WebhookDelivery.from_api(d, f"GET webhooks/:id/deliveries: delivery {i}")
            for i, d in enumerate(data)
        ]


class PublicUrlsResource:
    """Manage public URLs by computer ID, without reading the computer first.

    Available as ``client.public_urls``. These calls do not need the computer's
    host to answer. List and delete also work for a computer marked ``lost``;
    create and update still require a computer the platform can use again.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(self, computer_id: str) -> PublicUrls:
        """List URLs and their availability, including when the host is unavailable.

        Returns the same :class:`~mandala_computer.PublicUrls` as
        :meth:`~mandala_computer.Computer.public_urls`.
        """
        path = _api.computer_public_urls(computer_id)
        data = self._t.json_object("GET", path)
        return PublicUrls.from_api(data, f"GET {path}")

    def create(
        self,
        computer_id: str,
        port: int,
        *,
        label: str | None = None,
        access: Literal["public", "private"] | None = None,
    ) -> PublicUrl:
        """Serve a port at a new URL; default access is public on paid plans, private on trials.

        The app must listen on ``0.0.0.0:<port>``. Uses the same validation,
        defaults and errors as :meth:`~mandala_computer.Computer.create_public_url`.
        """
        body = _api.public_url_body(port=port, label=label, access=access, create=True)
        path = _api.computer_public_urls(computer_id)
        data = self._t.json_object("POST", path, json=body)
        return PublicUrl.from_api(data, f"POST {path}")

    def update(
        self,
        computer_id: str,
        url_id: str,
        *,
        port: int | None = None,
        access: Literal["public", "private"] | None = None,
    ) -> PublicUrl:
        """Change a URL's port, access, or both; its label cannot change.

        Uses the same validation and errors as
        :meth:`~mandala_computer.Computer.update_public_url`.
        """
        body = _api.public_url_body(port=port, access=access, create=False)
        path = _api.computer_public_url(computer_id, url_id)
        data = self._t.json_object("PATCH", path, json=body)
        return PublicUrl.from_api(data, f"PATCH {path}")

    def delete(self, computer_id: str, url_id: str) -> None:
        """Remove a URL, including from a computer marked lost.

        The app is unaffected and the label stays with the account. See
        :meth:`~mandala_computer.Computer.delete_public_url`.
        """
        self._t.json_object("DELETE", _api.computer_public_url(computer_id, url_id))


class CredentialGatewayResource:
    """Manage a computer's credential gateway bindings by its ID.

    Available as ``client.credential_gateway``. A binding lets code inside the
    computer call one HTTPS API with a secret the computer never holds: the
    platform adds the secret on the way out. These calls are answered without
    the computer's host, except that a create first checks the host's gateway
    is ready. Reading needs a member or owner; creating and revoking need an
    owner.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(self, computer_id: str) -> builtins.list[CredentialGatewayBinding]:
        """The computer's bindings, oldest first: policies and secret IDs, never values.

        See :meth:`~mandala_computer.Computer.credential_gateway_bindings`.
        """
        path = _api.computer_credential_gateway(computer_id)
        data = self._t.json_object("GET", path)
        return credential_gateway_bindings_from_api(data, f"GET {path}")

    def create(
        self,
        computer_id: str,
        *,
        secret_id: str,
        origin: str,
        path_prefix: str,
        methods: Sequence[_api.CredentialGatewayMethod],
        auth_header: _api.CredentialGatewayAuthHeader | None = None,
    ) -> CredentialGatewayBinding:
        """Bind a secret to an HTTPS API for this computer's calls.

        Uses the same validation and errors as
        :meth:`~mandala_computer.Computer.create_credential_gateway_binding`.
        """
        body = _api.credential_gateway_body(
            secret_id=secret_id,
            origin=origin,
            path_prefix=path_prefix,
            methods=methods,
            auth_header=auth_header,
        )
        path = _api.computer_credential_gateway(computer_id)
        data = self._t.json_object("POST", path, json=body)
        return CredentialGatewayBinding.from_api(data, f"POST {path}")

    def delete(self, computer_id: str, binding_id: str) -> None:
        """Revoke a binding. See
        :meth:`~mandala_computer.Computer.delete_credential_gateway_binding`.
        """
        self._t.json_object(
            "DELETE", _api.computer_credential_gateway_binding(computer_id, binding_id)
        )


class SshKeys:
    """Your SSH public keys: the ones the platform's jump host and your
    computers accept when you connect with OpenSSH.

    A key belongs to a PERSON, not to an account, and this is the same list
    whichever account the API key acts on. A key added here, with an API key or
    a connected app, is bound to the account that credential acts on and to
    the credential itself: it reaches that account's computers only, and is
    removed when the credential is revoked. A key added from the dashboard
    instead reaches the computers of every account where you are an owner or
    member. Each listed key's :attr:`~mandala_computer.SshKey.reach` says which
    of those it is, from the account the API key acts on. Whether a given
    computer accepts logins at all is its own setting:
    :meth:`~mandala_computer.Computer.set_ssh_access`.

    An API key confined to a workspace cannot add or remove keys: the platform
    answers :class:`~mandala_computer.PermissionDeniedError`, because a key
    reaches further than that workspace. Any other API key or connected app
    removes only keys whose reach is ``"this_account"``; any other key is a
    :class:`~mandala_computer.NotFoundError` to :meth:`remove`, and is removed
    from the dashboard.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(self) -> builtins.list[SshKey]:
        """Your keys, oldest first."""
        rows = self._t.json_array("GET", _api.SSH_KEYS)
        return [SshKey.from_api(k, f"GET ssh-keys: key {i}") for i, k in enumerate(rows)]

    def challenge(self) -> SshKeyChallenge:
        """A challenge to sign with the private half of a key you are about to
        add, so that :meth:`add` registers it ``"proven"``.

        Sign :attr:`~mandala_computer.SshKeyChallenge.challenge` exactly as it
        is, in its :attr:`~mandala_computer.SshKeyChallenge.namespace`, and pass
        both to :meth:`add`. A challenge is yours alone, works once, and
        expires after a few minutes; asking for more than eight at once drops
        the oldest. Refused where adding a key is, with a
        :class:`~mandala_computer.PermissionDeniedError` (403): an API key
        confined to a workspace, one that expires or is limited to computers,
        or a holder who has not verified their email address.
        """
        data = self._t.json_object("POST", _api.SSH_KEY_CHALLENGE)
        return SshKeyChallenge.from_api(data)

    def add(
        self,
        public_key: str,
        *,
        name: str | None = None,
        challenge: str | None = None,
        signature: str | None = None,
        replaces: str | None = _api._OMITTED,
    ) -> SshKey:
        """Register one public key: a line from a ``.pub`` file, as read. It
        is bound to the account this client's API key acts on, and removed
        when that key is revoked.

        ``name`` is a label, up to 60 characters; without one the platform uses
        the comment on the line. Accepted: Ed25519, ECDSA, their security-key
        forms, and RSA of at least 3072 bits. Anything else is an
        :class:`~mandala_computer.APIError` (400) that names the rule, and so
        is a key whose ``<type> <base64>`` (the line less its comment) is over
        8127 characters, or a security key whose application string is over
        256 characters.

        A key already registered — to you or to anybody — is a
        :class:`~mandala_computer.ConflictError`, and so is a ninth key: each
        person holds eight. Neither clears by waiting.

        A fingerprint in :meth:`list` proves only that a key is registered to
        you, not that this account accepts it: a key whose
        :attr:`~mandala_computer.SshKey.reach` is ``"another_account"`` is
        refused here. Adding it again is a conflict and this client cannot
        remove it, so to use that key on every account remove it and add it
        again from the dashboard; otherwise add a separate key here.

        PROOF THAT THE KEY IS YOURS. Without ``challenge`` and ``signature`` the
        key is registered ``"unproven"``
        (:attr:`~mandala_computer.SshKey.possession`): it connects to a
        computer named by its id, and one named by its name is refused. To
        register it ``"proven"``, get a challenge from :meth:`challenge`, sign
        it with the key's private half
        (``printf '%s' '<challenge>' | ssh-keygen -Y sign -n <namespace> -f <key file>``)
        and pass the challenge and the armored signature that prints. With a
        valid signature, a key already registered without one, to you or to
        anybody, is replaced rather than a conflict. A signature that does not
        verify, or a challenge not issued to you, used or expired, is an
        :class:`~mandala_computer.APIError` (400). Passing only one of the two
        is a ``ValueError`` before anything is sent.

        ONLY IF NOTHING CHANGED. ``replaces`` makes the add conditional on the
        registration you last saw in :meth:`list`: the
        :attr:`~mandala_computer.SshKey.id` of yours that the add may replace,
        or ``None`` when you hold none. If yours is anything else by the time
        the add runs (registered meanwhile, say through another of your
        accounts, or removed), it is a :class:`~mandala_computer.ConflictError`
        whose ``code`` is ``"registration_changed"``, nothing changes, and the
        challenge stays usable. Leave it out for an unconditional add. Mainly
        for a signed add, which replaces an unproven registration.
        """
        body = _api.ssh_key_body(public_key, name, challenge, signature, replaces)
        return SshKey.from_api(self._t.json_object("POST", _api.SSH_KEYS, json=body))

    def remove(self, key_id: str) -> None:
        """Remove one of your keys. New connections with it are refused at once,
        and a session opened with it is closed once each computer receives the
        new key list (within moments). Guest tokens end at once on every
        computer the key could log in to, and none is issued there for ten
        minutes after. An unknown id is a
        :class:`~mandala_computer.NotFoundError`. So is any key whose
        :attr:`~mandala_computer.SshKey.reach` is not ``"this_account"``: an API
        key or connected app removes only a key bound to the account it acts
        on, not one added from the dashboard (or through the API before keys
        were bound to an account), whose reach is ``"everywhere"``, nor one
        bound to a different account, ``"another_account"``. Remove those from
        the dashboard."""
        self._t.request("DELETE", _api.ssh_key(key_id))


class Secrets:
    """The account's secret store: values stored encrypted, for binding to
    computers (OPL-4984).

    A secret is a name and a value in a scope — account-wide by default, or one
    workspace's with ``workspace_id``. Values are WRITE-ONLY: no route returns
    one, so what comes back here is always a :class:`~mandala_computer.Secret`
    without it. A value reaches a computer only through a binding —
    :meth:`~mandala_computer.Computer.set_secrets`, or ``secrets=`` at create.

    Every change is guarded by the secret's ``revision_id``: a replace or a
    delete sends the one a read answered, and a
    :class:`~mandala_computer.ConflictError` means it has moved since and
    nothing changed. Read again and decide.

    Owners and members may read; only owners may change. An API key confined
    to a workspace works in that workspace, and naming any other scope is a
    :class:`~mandala_computer.PermissionDeniedError`. A platform with the store
    switched off answers every call with a 503.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(self, *, workspace_id: str | None = None) -> SecretList:
        """The secrets in one scope, with the store's limits and whether
        delivery into computers is available on this platform."""
        data = self._t.json_object(
            "GET", _api.SECRETS, params=_api.secret_scope_params(workspace_id)
        )
        return SecretList.from_api(data)

    def get(self, secret_id: str, *, workspace_id: str | None = None) -> Secret:
        """One secret's name, scope and current ``revision_id``, never its value.

        A secret in a workspace is found only with that ``workspace_id``; for
        any other it is a :class:`~mandala_computer.NotFoundError`.
        """
        data = self._t.json_object(
            "GET", _api.secret(secret_id), params=_api.secret_scope_params(workspace_id)
        )
        return Secret.from_api(data, "GET secrets/:id")

    def create(self, name: str, value: str, *, workspace_id: str | None = None) -> Secret:
        """Store ``value`` under ``name``. Owners only.

        ``name`` is up to 60 characters with no control characters, unique in
        its scope — a name already taken is a
        :class:`~mandala_computer.ConflictError`. ``value`` is 1 to 4096 bytes
        of UTF-8. The account may hold 100 secrets at once, and 1000 counting
        deleted ones still kept; past either is a 400. A deleted secret nothing
        uses frees its place under the 1000 at once; one a computer, credential
        gateway or egress proxy still uses keeps counting until nothing uses
        it, so at that limit remove deleted secrets from whatever still names
        them.

        Not safe to send again blind if it answers 503: it may have been
        stored. Read the list before retrying.
        """
        body = _api.secret_create_body(name, value, workspace_id)
        data = _api.sealed(lambda: self._t.json_object("POST", _api.SECRETS, json=body))
        return Secret.from_api(data, "POST secrets")

    def replace(
        self,
        secret_id: str,
        value: str,
        *,
        revision_id: str,
        workspace_id: str | None = None,
    ) -> Secret:
        """Replace the value, and move ``revision_id``. Owners only.

        ``revision_id`` is the one a read answered: if it has moved since, this
        raises :class:`~mandala_computer.ConflictError` and nothing changed.

        A Linux computer bound to it as a FILE is sent the new value while it
        runs; one bound as an environment variable gets it at its next start
        from stopped or restart, and — on an image that supports it — in new
        shells and in every ``exec``, plain or ``desktop=True``, at once. Both
        are sent asynchronously and best-effort;
        :attr:`~mandala_computer.Computer.secrets_pending` says whether one
        landed. A start from stopped, or a restart on Linux, always delivers the
        latest; starting a suspended computer resumes it with the values it
        already held. A running macOS computer is sent nothing: stop it and start
        it to deliver the latest.
        """
        body = _api.secret_replace_body(value, revision_id, workspace_id)
        path = _api.secret(secret_id)
        data = _api.sealed(lambda: self._t.json_object("PUT", path, json=body))
        return Secret.from_api(data, "PUT secrets/:id")

    def delete(self, secret_id: str, *, revision_id: str, workspace_id: str | None = None) -> None:
        """Delete a secret. ``revision_id`` is required; a stale one raises
        :class:`~mandala_computer.ConflictError` with nothing deleted. Owners only.

        Deleting does not recall a value already delivered, and is not refused
        while computers are bound to it. But nothing more is delivered after it,
        so a computer still bound cannot be given its secrets again: its next
        start is refused, and a restart or a reboot inside it stops it. Unbind it
        with :meth:`~mandala_computer.Computer.set_secrets` first — or on the
        stopped computer afterwards — to start it again.

        Unbinding first does not save memory: a suspended session or memory
        snapshot saved while the secret was bound can never be resumed or
        restored after the delete. So before the delete, resume a suspended
        computer and save the open work, then bind the new secret and restart it
        (on macOS, stop it and start it). The restart ends the programs that were
        running: resuming only gives you the chance to save. Nothing does the
        same for a memory snapshot: keep the secret for as long as you may want
        to restore it. A computer whose egress proxy signs in with it has every
        new connection refused until its proxy is saved naming a secret that
        exists.
        """
        self._t.request(
            "DELETE",
            _api.secret(secret_id),
            params=_api.secret_delete_params(revision_id, workspace_id),
        )

    def set(self, name: str, value: str, *, workspace_id: str | None = None) -> Secret:
        """Create ``name`` in the scope, or replace its value if it exists.

        The one call to reach for when the caller means "this name should hold
        this value" and does not care which. It reads the scope, then creates
        or replaces with the ``revision_id`` it read. Names are trimmed as the
        platform trims them, and match the way it keeps them unique: ignoring
        ASCII case.

        If the name is created, or its revision moves, between the read and the
        write — a :class:`~mandala_computer.ConflictError` — it reads again and
        tries again, up to :data:`SECRET_SET_RETRIES` times, and then raises. So
        a concurrent writer is overwritten, never silently lost track of. Any
        other failure is raised at once; in particular a 503, whose outcome is
        unknown, is never sent again.
        """
        # Everything checked before the first request, the read included, and
        # the name normalized the way the platform stores it, so a padded name
        # finds the secret it created last time.
        name = _api.secret_create_body(name, value, workspace_id)["name"]
        for attempt in range(SECRET_SET_RETRIES + 1):
            found = _named_secret(self.list(workspace_id=workspace_id).secrets, name)
            try:
                if found is None:
                    return self.create(name, value, workspace_id=workspace_id)
                return self.replace(
                    found.id, value, revision_id=found.revision_id, workspace_id=workspace_id
                )
            except ConflictError:
                if attempt == SECRET_SET_RETRIES:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover


#: How many times :meth:`Secrets.set` reads again after a conflict.
SECRET_SET_RETRIES = 3


def _ascii_fold(text: str) -> str:
    """``text`` with A-Z lowered and nothing else: the platform's name collation."""
    return text.translate(_ASCII_LOWER)


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _named_secret(secrets: Sequence[Secret], name: str) -> Secret | None:
    """The secret called ``name`` in a listing of one scope, or ``None``.

    Ignoring ASCII case, because that is how the platform keeps names unique in
    a scope: ``openai_api_key`` is taken when ``OPENAI_API_KEY`` exists.
    """
    wanted = _ascii_fold(_api.secret_name(name))
    return next((s for s in secrets if _ascii_fold(s.name) == wanted), None)


def _named(**fields: Any) -> dict[str, Any]:
    """The keyword arguments a caller actually gave, ``None`` meaning omitted.

    ``None`` is the omission marker on every optional here because none of the
    five fields can mean anything by it: a filter is cleared with ``[]``, a
    description with ``""``, and ``enabled`` is a bool. Dropping them before
    :func:`_api.webhook_body` is what lets that builder tell "not mentioned"
    from a value, and refuse an update that mentions nothing.
    """
    return {name: value for name, value in fields.items() if value is not None}


class ApiKeys:
    """The API keys of the person this key belongs to (platform OPL-5053).

    EVERY CALL HERE NEEDS THE KEY TO BE ALLOWED TO MANAGE KEYS. That is off for
    every key until its holder turns it on from a signed-in dashboard session
    (Settings → Credentials → API keys → the key's menu → Allow managing keys),
    and nothing a key can call turns it on — without it each method raises
    :class:`~mandala_computer.PermissionDeniedError` whose message says so. A
    key minted here never has the permission, so a leaked key that manages keys
    cannot pass the permission on — but the plain keys it minted survive its
    revocation (see :meth:`revoke`).

    Reach: the holder's own keys on the account this key acts on — never
    another person's, which answer like an id that does not exist. A key
    confined to a workspace sees, mints and revokes only keys confined to that
    same workspace. Listing needs the viewer role; minting and revoking need
    member. A key limited to computers is refused here with
    :class:`~mandala_computer.PermissionDeniedError`.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(self) -> builtins.list[ApiKey]:
        """The keys this key may reach, newest first. Never a raw key."""
        rows = self._t.json_array("GET", _api.API_KEYS)
        return [ApiKey.from_api(k, f"API key {i}") for i, k in enumerate(rows)]

    def create(
        self,
        *,
        name: str | None = None,
        workspace_id: str | None = None,
        expires_at: datetime | str | None = None,
        expires_in_hours: float | None = None,
        computer_ids: Sequence[str] | None = None,
    ) -> ApiKeyCreated:
        """Mint a key. The answer carries it ONCE, as
        :attr:`~mandala_computer.ApiKeyCreated.key`: store it before doing
        anything else.

        ``workspace_id`` omitted mints into the caller's own scope — the whole
        account, or the workspace the caller is confined to; a workspace-scoped
        caller naming another is refused. Not retried on a 503: a mint that may
        already have happened is a key nobody holds, so list and revoke rather
        than send it again. An account holds at most 1000 keys.

        A ``name`` containing a control, bidirectional or invisible formatting
        character (U+200B, U+2060 or U+202E, for example) is refused with a
        400. The joiners ZWJ and ZWNJ and the emoji variation selectors are
        allowed, so emoji sequences and scripts that need them work.

        ``expires_at`` makes a key that stops working at that moment: an aware
        ``datetime`` or an RFC 3339 string with a time zone, in the future and
        at most 366 days ahead. ``expires_in_hours`` says the same as hours from
        now (more than 0, at most 8784); send one or the other, not both.
        Omitted, the key does not expire, unless the calling API key itself
        expires: then the new key gets the calling key's expiry, as the
        answer's ``expires_at`` shows. An expiry later than the calling key's
        own is refused with a :class:`~mandala_computer.PermissionDeniedError`
        (403) and nothing is minted. An expired key is refused with an
        :class:`~mandala_computer.AuthenticationError` (401, ``API key
        expired``).

        ``computer_ids`` confines the key to those computers (1 to 50 ids).
        Omitted, the key reaches every computer in its scope. The answer, and
        every listing, carries both settings as
        :attr:`~mandala_computer.ApiKey.expires_at` and
        :attr:`~mandala_computer.ApiKey.computer_ids`.

        A server that answers without confirming the limits asked for — no
        expiry, a later one, or no confinement or a wider one, as a server too
        old to know them would — is not trusted with the key it minted: the key
        is revoked, never returned, and a :class:`~mandala_computer.MandalaError`
        says so, and whether the revoke succeeded.
        """
        body = _api.api_key_body(
            name,
            workspace_id,
            expires_at=expires_at,
            expires_in_hours=expires_in_hours,
            computer_ids=computer_ids,
        )
        start = _api.exchange_start()
        data, headers = self._t.json_object_with_headers("POST", _api.API_KEYS, json=body)
        created, key_id, problem = _api.minted_key(body, data, _api.exchange_end(start, headers))
        if created is not None:
            return created
        revoked: bool | None = None
        if key_id is not None:
            revoked = _cleanup(
                lambda: self._t.request(
                    "DELETE",
                    _api.api_key(key_id),
                    timeout=_api.CLEANUP_TIMEOUT_SECONDS,
                    timeout_cap=_api.CLEANUP_TIMEOUT_SECONDS,
                )
            )
        raise _api.key_limits_refusal(key_id, problem or "", revoked)

    def revoke(self, key_id: str) -> ApiKeyRevoked:
        """Revoke one key; it is refused from its next request. A key may revoke
        itself, and the call that does so is the last it makes. An id out of
        this key's reach is a :class:`~mandala_computer.NotFoundError`, the same
        as one that does not exist. An API key itself (``com_...``) is refused
        with a ``ValueError`` before any request, so it never reaches a URL.

        The SSH keys added through this key are removed with it, so new SSH
        connections with them are refused; add them again with another key, or
        from the dashboard, if you still need them.

        Revoking a key does NOT revoke the keys it minted: they keep working.
        Each carries the minter's id in
        :attr:`~mandala_computer.ApiKey.minted_by_key_id`, so find them in
        :meth:`list` and revoke them too.

        Nor does it disable the webhook subscriptions made through the key: they
        keep delivering. The answer's
        :attr:`~mandala_computer.ApiKeyRevoked.webhooks` names them, so disable
        or delete any you no longer want. Nor does it change the public URLs
        made through the key, or that it last made public or moved to another
        port: they keep serving. The answer's
        :attr:`~mandala_computer.ApiKeyRevoked.public_urls` names them, so make
        private or delete any you no longer want.

        Two more things stop, and the answer lists neither. Guest tokens end at
        once on every computer the key could reach (its computers for a key
        limited to computers, its workspace for a workspace-scoped key, else the
        whole account), and none is issued there for ten minutes after. For a
        key that had already expired, both count from its expiry: revoking it
        later does not end the tokens issued since. Agent schedules that act as
        the key, because it created them or was the last to change them, are
        paused with ``paused_reason`` ``"credential"``; resume those with
        ``client.agent_schedules.resume(schedule_id)`` on a client using another
        key, which they then act as. One that was already paused keeps its own
        reason. To rotate a key without pausing them, change each schedule with
        the new key before revoking the old one: any
        ``client.agent_schedules.update(...)`` moves it to the calling key, even
        one that sends a value it already has. Read the schedules just before
        (``client.agent_schedules.list()``): the update writes the value you
        send over any newer edit. The new key must not expire or be limited to
        computers."""
        resp = self._t.request("DELETE", _api.api_key(key_id))
        return ApiKeyRevoked.from_api(_api.json_or_none(resp))


class Workspaces:
    """The account's workspaces (platform OPL-5057).

    A workspace partitions the account's computers; a key confined to one
    reaches that workspace's computers only.

    :meth:`create`, :meth:`rename` and :meth:`delete` (platform OPL-5473) need
    an owner's ACCOUNT-WIDE key: any key confined to a workspace is refused
    them with :class:`~mandala_computer.PermissionDeniedError`, and so is a
    member or viewer.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(self) -> builtins.list[Workspace]:
        """The account's workspaces, oldest first. A key confined to a
        workspace lists that one and no other; an account-wide key sees them
        all, whatever its holder's role."""
        rows = self._t.json_array("GET", _api.WORKSPACES)
        return [Workspace.from_api(w, f"workspace {i}") for i, w in enumerate(rows)]

    def get(self, workspace_id: str) -> Workspace:
        """One workspace. An id this key cannot see raises
        :class:`~mandala_computer.NotFoundError`, the same as one that does not
        exist: another account's, any but its own for a key confined to a
        workspace, and a deleted workspace a computer's ``workspace_id`` still
        names."""
        return Workspace.from_api(self._t.json_object("GET", _api.workspace(workspace_id)))

    def members(self, workspace_id: str) -> builtins.list[WorkspaceMember]:
        """The account's accepted members, oldest member first. Their account
        roles apply to every workspace; inclusion in the roster does not
        guarantee access. ``suspended`` means a global sign-in suspension,
        while ``seat_suspended`` means the member is waiting for a plan seat
        and cannot use the account. The flags are independent; an older server
        that omits ``seat_suspended`` leaves it ``None`` (unknown).

        A key confined to a workspace cannot list them: it raises
        :class:`~mandala_computer.PermissionDeniedError` (403), because the list
        is the whole account's. Use an account-wide key.
        """
        rows = self._t.json_array("GET", _api.workspace_members(workspace_id))
        return [WorkspaceMember.from_api(m, f"workspace member {i}") for i, m in enumerate(rows)]

    def create(self, name: str) -> Workspace:
        """Make a workspace. The platform trims the name, which must be 1 to 40
        characters and one the account does not already use; an account holds
        at most 500. Each of those is an
        :class:`~mandala_computer.APIError` with status 400.

        Not retried: a create whose answer was lost may have happened, so list
        before sending it again."""
        body = _api.workspace_name_body(name)
        return Workspace.from_api(self._t.json_object("POST", _api.WORKSPACES, json=body))

    def rename(self, workspace_id: str, name: str) -> Workspace:
        """Rename a workspace. Its id does not change, so the keys confined to it
        and the computers in it are untouched. The name follows :meth:`create`'s
        rules; an id this key cannot see is a
        :class:`~mandala_computer.NotFoundError`."""
        path = _api.workspace(workspace_id)
        body = _api.workspace_name_body(name)
        return Workspace.from_api(self._t.json_object("PATCH", path, json=body))

    def delete(self, workspace_id: str) -> WorkspaceDeleted:
        """Delete a workspace. Only an empty workspace can be deleted: one that
        still holds computers or active secrets is refused with a
        :class:`~mandala_computer.ConflictError` (409) saying how many, and
        nothing is deleted or revoked. Move the computers to another workspace
        with :meth:`~mandala_computer.Computer.move_to_workspace` or delete
        them, and explicitly delete the active secrets before retrying. An active-secret refusal has
        ``reason="unsupported"`` and is not retried automatically.
        Deleted secrets do not block workspace deletion; one that a computer,
        credential gateway or egress proxy still uses keeps counting toward the
        account's limit of 1000 secrets until nothing uses it. If the platform cannot
        confirm the workspace is empty, the answer is an
        :class:`~mandala_computer.UnavailableError` (503), also with nothing
        deleted; try again shortly. On success every API key confined to the
        workspace is REVOKED in the same step, whoever holds it, and
        ``revoked_keys`` says how many. Webhook subscriptions confined to the
        workspace (those created with a key scoped to it) are deleted in the
        same step, with every delivery record they hold, pending ones
        included; the answer does not count them, and account-wide
        subscriptions are not affected. A refused delete removes none of them.
        List them first with :meth:`Webhooks.list` under a key scoped to the
        workspace if they need to be kept or recreated."""
        path = _api.workspace(workspace_id)
        return WorkspaceDeleted.from_api(self._t.json_object("DELETE", path))


def _operation_id_arg(operation: Operation | str) -> str:
    """The id to wait on, refused with a sentence when there is none.

    The usual way to pass nothing is ``wait(computer.operation_id)`` on an
    answer that carried none, which is not the caller's typo and deserves a
    sentence that says what happened.
    """
    op_id = operation.id if isinstance(operation, Operation) else operation
    if not isinstance(op_id, str) or not op_id:
        raise ValueError(
            "operation id must be a non-empty string; a lifecycle call whose answer "
            "carried no operation_id has no operation to wait on"
        )
    _api.operation(op_id)
    return op_id


def _operation_settled(op: Operation) -> bool:
    """Whether a wait ends on this reading: ``True`` on ``succeeded``, a raise
    on ``failed``, ``False`` while it is live.

    A state this version does not know, on an operation the platform says has
    FINISHED, is a final state added after this client was written. Polling it
    would run to the deadline and then report it as still live, and neither
    returning it nor raising it as a failure would be true.
    """
    if op.state == "succeeded":
        return True
    if op.state == "failed":
        raise OperationFailedError(op)
    if op.finished_at is not None and op.state not in ("pending", "running"):
        raise MandalaError(
            f"operation {op.id} finished in state {op.state!r}, which this version "
            "does not know; read operations.get for it"
        )
    return False


def _operation_timed_out(op_id: str, timeout: float, last: Operation | None, answered: bool) -> str:
    if last is not None and answered:
        return (
            f"operation {op_id} ({last.kind}) was still {last.state} after {timeout}s; "
            "the operation has not stopped, only this wait has"
        )
    if last is not None:
        return (
            f"operation {op_id} could not be read for the last part of {timeout}s; when it "
            f"last answered it was {last.state}. Read operations.get for where it got to."
        )
    return f"operation {op_id} could not be read within {timeout}s"


class Operations:
    """The lifecycle operations started on this account, from the API or the
    dashboard (platform OPL-5055).

    Every accepted create, clone, start, stop, suspend, restart, snapshot
    restore, resize, move and delete records one and answers its id: as
    :attr:`~mandala_computer.Computer.operation_id`,
    :attr:`~mandala_computer.LifecycleAck.operation_id`,
    :attr:`~mandala_computer.Move.operation_id` or
    :attr:`~mandala_computer.ComputerDeletion.operation_id`. A refused call records
    nothing, since its error is its outcome, and calls made from the dashboard
    are recorded and listed too, on the same terms, except a move. Operations
    are kept for a limited time, after which a read is a
    :class:`~mandala_computer.NotFoundError`.

    An API key confined to a workspace sees the operations of computers in
    that workspace only; any other id is a
    :class:`~mandala_computer.NotFoundError`, the same as one that never
    existed.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def get(self, operation_id: str, *, timeout_cap: float | None = None) -> Operation:
        """One operation, brought up to date by the platform as it is read."""
        path = _api.operation(operation_id)
        data = self._t.json_object("GET", path, timeout_cap=timeout_cap)
        return Operation.from_api(data, f"GET {path}")

    def list(
        self,
        *,
        computer_id: str | None = None,
        idempotency_key: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> OperationPage:
        """One page of operations, newest first. Pass the page's
        ``next_cursor`` back as ``cursor`` for the next; it is ``None`` on the
        last page.

        ``computer_id`` keeps one computer's (for a clone, the NEW computer's);
        ``idempotency_key`` keeps the one a lifecycle call sent with that key
        recorded — found even when its answer was lost — within the key's 24
        hours; ``limit`` is 1 to 100, and the platform's default is 20.

        Keys are kept per credential scope, so ``idempotency_key`` finds only
        an operation that a credential of the same scope as this client's
        reserved. The same key sent by another workspace's key, or by a
        workspace's key when this client's is account-wide, is a different key
        and is not found by it, even when the unfiltered listing shows that
        operation.
        """
        params = _api.operations_params(computer_id, limit, cursor, idempotency_key)
        data = self._t.json_object("GET", _api.OPERATIONS, params=params)
        return OperationPage.from_api(data)

    def wait(
        self,
        operation: Operation | str,
        timeout: float = OPERATION_WAIT_TIMEOUT,
        poll: float = OPERATION_WAIT_POLL,
    ) -> Operation:
        """Poll an operation until it is final, and answer it.

        Returns on ``succeeded``, and raises
        :class:`~mandala_computer.OperationFailedError` on ``failed``, carrying
        the platform's ``code`` and sentence (``detail``). ``pending``,
        ``running``, and a state this version does not know while the operation
        is still live, are polled through.

        ``succeeded`` IS NOT A BOOTED DESKTOP. It means the platform finished
        its step: a create or a start that succeeded has a guest that was
        started, not one that is ready. Follow with
        :meth:`~mandala_computer.Computer.wait_for_guest` for that — the two
        waits answer different questions and neither stands in for the other.

        Raises :class:`~mandala_computer.TimeoutError` if it is still live when
        ``timeout`` (seconds; default 15 minutes, the length of a long clone)
        runs out; the operation is not stopped by that, only the waiting is. A
        transient failure of a poll is ridden out, as every wait in this package
        does; an id this credential cannot see, or one that has expired, is a
        :class:`~mandala_computer.NotFoundError` at once.
        """
        check_wait_args(timeout, poll)
        op_id = _operation_id_arg(operation)
        deadline = time.monotonic() + timeout
        last: Operation | None = None
        answered = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(_operation_timed_out(op_id, timeout, last, answered))
            delay = poll
            try:
                last = self.get(op_id, timeout_cap=remaining)
                answered = True
            except MandalaError as err:
                answered = False
                delay = _ride_out(err, deadline, poll)
            # Outside the handler, which rides out a bare MandalaError: the
            # verdict on a reading that succeeded is not a failed poll.
            if answered and last is not None and _operation_settled(last):
                return last
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(_operation_timed_out(op_id, timeout, last, answered))
            time.sleep(min(delay, remaining))


# --- agent threads and background runs ----------------------------------------


class AgentThreads:
    """The conversations agent runs have kept (``client.agent_threads``).

    A run on :meth:`~mandala_computer.Computer.agent` (or its siblings, or a
    background run) is kept as one exchange in a thread on its computer unless
    it was sent with ``store=False``, and its
    :attr:`~mandala_computer.AgentResult.thread_id` continues it. Threads are
    deleted with their computer, follow it to another workspace, and an account
    keeps 1000: a new one replaces the least recently used that this key could
    delete, never one a schedule continues, and when there is none the run is
    not kept and has no ``thread_id``, so delete threads you no longer need.

    Members and owners may read and delete them; a viewer is refused with
    :class:`~mandala_computer.PermissionDeniedError`, since a prompt is where
    private text ends up. A key confined to a workspace sees that workspace's
    threads only, and any other id is a
    :class:`~mandala_computer.NotFoundError`.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def list(
        self,
        *,
        computer_id: str | None = None,
        limit: int | None = None,
        before: str | None = None,
    ) -> AgentThreadPage:
        """One page of threads, most recently used first.

        ``computer_id`` keeps one computer's; ``limit`` is 1 to 100, and the
        platform's default is 20. For the next page pass the page's
        :attr:`~mandala_computer.AgentThreadPage.next_before` as ``before`` —
        the last thread's id — until it is ``None``. A ``before`` this key
        cannot see is an :class:`~mandala_computer.APIError` with status 400.
        """
        params = _api.agent_page_params(computer_id, limit, before)
        data = self._t.json_object("GET", _api.AGENT_THREADS, params=params)
        return AgentThreadPage.from_api(data)

    def get(self, thread_id: str) -> AgentThread:
        """One thread and every turn in it, oldest first: each ``user`` turn a
        prompt, each ``assistant`` turn how the run answered it."""
        path = _api.agent_thread(thread_id)
        return AgentThread.from_api(self._t.json_object("GET", path), f"GET {path}")

    def delete(self, thread_id: str) -> None:
        """Delete a thread and its turns. Its id can no longer be continued;
        what its runs did to the desktop stands."""
        self._t.json_object("DELETE", _api.agent_thread(thread_id))


#: How long :meth:`AgentRuns.wait` waits locally by default: five minutes past
#: the platform's run limit, so a default wait sees even a full-length run end.
AGENT_RUN_WAIT_TIMEOUT = float(_api.MAX_AGENT_RUN_SECONDS + 300)
#: Seconds between its polls by default. A step takes at least that long.
AGENT_RUN_WAIT_POLL = 3.0


def _agent_run_id_arg(run: AgentRun | str) -> str:
    """The id to wait on, refused with a sentence when there is none."""
    run_id = run.id if isinstance(run, AgentRun) else run
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("run must be an AgentRun or a run id (run_...), not empty")
    _api.agent_run(run_id)
    return run_id


def _agent_run_timed_out(run_id: str, timeout: float, last: AgentRun | None, answered: bool) -> str:
    if last is not None and answered:
        return (
            f"agent run {run_id} was still {last.status} after {timeout}s, at step "
            f"{last.steps}; the run has not stopped, only this wait has"
        )
    if last is not None:
        return (
            f"agent run {run_id} could not be read for the last part of {timeout}s; when it "
            f"last answered it was {last.status}. Read agent_runs.get for where it got to."
        )
    return f"agent run {run_id} could not be read within {timeout}s"


class AgentRuns:
    """Background agent runs (``client.agent_runs``): give a computer a job and
    walk away.

    :meth:`start` answers once the run holds the computer, and the run goes on
    without the request. :meth:`get` reads it as it stands, :meth:`wait` polls
    it to its end, and :meth:`cancel` stops it. An account keeps its 1000 newest
    runs that have ended, and every run still going. The screenshot each step
    returned is kept with its run for up to seven days, for replay in the
    dashboard; see :meth:`~mandala_computer.Computer.start_agent_run`.

    Members and owners may start and read them; a viewer is refused with
    :class:`~mandala_computer.PermissionDeniedError`. A key confined to a
    workspace sees that workspace's runs only, and any other id is a
    :class:`~mandala_computer.NotFoundError`. A run the platform was executing
    when it restarted is marked ``interrupted`` and is not resumed.
    """

    def __init__(self, transport: Transport) -> None:
        self._t = transport

    def start(
        self,
        computer_id: str,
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
        """Start a background run on a computer by its id.

        :meth:`~mandala_computer.Computer.start_agent_run`, without a handle:
        the same arguments, the same refusals, the same answer.
        """
        headers = _model_key_headers(
            model_key, self._t.client_headers if model_key is None else None
        )
        path = _api.computer_agent_runs(computer_id)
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
            error = _agent_route_error(exc, funded=model_key is None, base_url=self._t.base_url)
            if error is exc:
                raise
            raise error from None
        return AgentRun.from_api(data, f"POST {path}", base_url=self._t.base_url)

    def get(self, run_id: str) -> AgentRun:
        """The run as it stands: its status, every step so far, its cost on a
        funded run, and once it has ended its
        :attr:`~mandala_computer.AgentRun.result` (``completed``) or
        :attr:`~mandala_computer.AgentRun.error` (``failed``,
        ``interrupted``)."""
        return self._read(run_id, None)

    def _read(self, run_id: str, timeout_cap: float | None) -> AgentRun:
        path = _api.agent_run(run_id)
        data = self._t.json_object("GET", path, timeout_cap=timeout_cap)
        return AgentRun.from_api(data, f"GET {path}", base_url=self._t.base_url)

    def list(
        self,
        *,
        computer_id: str | None = None,
        status: AgentRunStatus | None = None,
        limit: int | None = None,
        before: str | None = None,
    ) -> AgentRunPage:
        """One page of runs, newest first, each without its
        :attr:`~mandala_computer.AgentRun.steps_taken` (read one for them).

        ``computer_id`` keeps one computer's and ``status`` the runs in one
        status; ``limit`` is 1 to 100, and the platform's default is 20. For
        the next page pass the page's
        :attr:`~mandala_computer.AgentRunPage.next_before` as ``before`` until
        it is ``None``.
        """
        params = _api.agent_page_params(computer_id, limit, before, status)
        data = self._t.json_object("GET", _api.AGENT_RUNS, params=params)
        return AgentRunPage.from_api(data, base_url=self._t.base_url)

    def cancel(self, run_id: str) -> AgentRun:
        """Stop a running run where it is: no further action is taken. A model
        call on your own key is abandoned. A funded call already in flight is
        left to finish and is charged, so ``cost_usd`` can change after this
        answers: read the run again for the final cost. What it already did to
        the desktop stands, and so does what it cost. Answers the run,
        ``cancelled``; a run that had already ended is answered as it is,
        unchanged."""
        path = _api.agent_run_cancel(run_id)
        data = self._t.json_object("POST", path)
        return AgentRun.from_api(data, f"POST {path}", base_url=self._t.base_url)

    def wait(
        self,
        run: AgentRun | str,
        timeout: float = AGENT_RUN_WAIT_TIMEOUT,
        poll: float = AGENT_RUN_WAIT_POLL,
    ) -> AgentRun:
        """Poll a run until it has ended, and answer it.

        Returns the run in whichever status it ended — ``completed``,
        ``failed``, ``cancelled`` or ``interrupted`` (or one added after this
        version, on a run the platform says has ended) — and does not raise for
        any of them: every ending leaves real work on the desktop, and the run
        is the account of it. Check :attr:`~mandala_computer.AgentRun.finished`,
        which only a ``completed`` run that ended ``end_turn`` is.

        Raises :class:`~mandala_computer.TimeoutError` if it is still running
        when ``timeout`` (seconds; default 65 minutes) runs out; the run is not
        stopped by that, only the waiting is — :meth:`cancel` stops it. A
        transient failure of a poll is ridden out, as every wait in this
        package does; an id this key cannot see is a
        :class:`~mandala_computer.NotFoundError` at once.
        """
        check_wait_args(timeout, poll)
        run_id = _agent_run_id_arg(run)
        deadline = time.monotonic() + timeout
        last: AgentRun | None = None
        answered = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(_agent_run_timed_out(run_id, timeout, last, answered))
            delay = poll
            try:
                last = self._read(run_id, remaining)
                answered = True
            except MandalaError as err:
                answered = False
                delay = _ride_out(err, deadline, poll)
            if answered and last is not None and last.ended:
                return last
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(_agent_run_timed_out(run_id, timeout, last, answered))
            time.sleep(min(delay, remaining))
