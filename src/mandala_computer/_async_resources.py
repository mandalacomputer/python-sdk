"""Resource collections hanging off the async client."""

from __future__ import annotations

import asyncio
import builtins
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import aclosing, asynccontextmanager
from datetime import date, datetime
from typing import Any, Literal

import anyio

from . import _api
from ._agent import AgentMessage, AgentProvider
from ._agent_records import AgentRun, AgentRunPage, AgentRunStatus, AgentThread, AgentThreadPage
from ._async_computer import AsyncComputer
from ._client import SNAPSHOT_DELETE_TIMEOUT, SNAPSHOT_POLL, AsyncTransport, build_stream_error
from ._exceptions import APIError, ConflictError, MandalaError, NotFoundError, TimeoutError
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

#: Every rewrite actually performed at import, as ``(sentence, occurrences)``.
#: RECORDED rather than restated: the first version of this guard was a
#: hand-maintained list beside the calls, and a third call added without a
#: matching entry silently did nothing while the whole suite stayed green
#: (adversarial review, OPL-3835). A list you have to remember to update is the
#: same class of bug as the one it was written to catch.
_REWRITES: list[tuple[str, int]] = []


def _reworded(doc: str | None, old: str, new: str) -> str:
    """One half's prose with one sentence rewritten for the other.

    A bare ``str.replace`` on a docstring silently does nothing when the sync
    wording changes, and the async doc is then wrong again with no test failing.
    It is not hypothetical: the first ephemeral correction replaced strings the
    doc did not contain and was dead code for a whole commit.

    IT DOES NOT RAISE. A version of this asserted at import time, which turned a
    one-word docstring edit into ``import mandala_computer`` failing outright —
    a worse trade than the no-op it replaced, and one that would strand every
    caller over a documentation change. What it does instead is RECORD what it
    found, so a test can fail loudly while the package still imports.
    """
    text = doc or ""
    _REWRITES.append((old, text.count(old)))
    return text.replace(old, new, 1)


from ._computer import (
    _agent_route_error,
    _model_key_headers,
    _poll_delay,
    _ride_out,
    check_wait_args,
    ready_timeout,
)
from ._exceptions import _is_transient_for_poll
from ._resources import (
    _AUDIT_EXPORT_TYPES,
    AGENT_RUN_WAIT_POLL,
    AGENT_RUN_WAIT_TIMEOUT,
    AUDIT_LOG_DOC,
    AUDIT_LOG_EXPORT_DOC,
    AUDIT_LOG_LIST_DOC,
    EPHEMERAL_DOC,
    OPERATION_WAIT_POLL,
    OPERATION_WAIT_TIMEOUT,
    RESTORE_WAIT_TIMEOUT,
    SECRET_SET_RETRIES,
    Account,
    AgentRuns,
    AgentThreads,
    ApiKeys,
    Builds,
    CredentialGatewayResource,
    Operations,
    PublicUrlsResource,
    Secrets,
    SshKeys,
    Templates,
    Webhooks,
    Workspaces,
    _agent_run_id_arg,
    _agent_run_timed_out,
    _audit_export,
    _audit_window,
    _keyed,
    _LastPoll,
    _launch_start_admitted,
    _mark_interrupted,
    _named,
    _named_secret,
    _names_egress_credentials,
    _operation_id_arg,
    _operation_settled,
    _operation_timed_out,
    _publish_refusal,
    _restore_operation_to_wait_on,
    _usage_window,
    _wait_timed_out,
    classify_poll_failure,
    deletion_timed_out,
    still_listed,
    warn_cleanup_failed,
)
from ._sse import SSEEvent

__all__ = [
    "AsyncAccount",
    "AsyncAgentRuns",
    "AsyncAgentThreads",
    "AsyncApiKeys",
    "AsyncAuditLog",
    "AsyncBuilds",
    "AsyncComputers",
    "AsyncCredentialGatewayResource",
    "AsyncCredits",
    "AsyncMoves",
    "AsyncOperations",
    "AsyncPublicUrlsResource",
    "AsyncSecrets",
    "AsyncSizes",
    "AsyncSnapshots",
    "AsyncSshKeys",
    "AsyncTemplates",
    "AsyncUsage",
    "AsyncWebhooks",
    "AsyncWorkspaces",
]


class AsyncComputers:
    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(
        self,
        *,
        allow_partial: bool = False,
        state: str | None = None,
        workspace_id: str | None = None,
    ) -> Listing[AsyncComputer]:
        """Every computer on the account, or every one in the key's workspace.

        No ``vnc`` on these rows — fetch one computer to get its desktop
        credentials, or call :meth:`AsyncComputer.refresh` on a listed one.

        ``allow_partial`` accepts a listing the platform knows is short. Without
        it a hypervisor that cannot be reached makes this raise
        :class:`~mandala_computer.UnavailableError` rather than answering short,
        because a short list is not a smaller truth: it reads exactly like the
        missing computers were deleted, and the obvious next thing a script does
        with a computer that has disappeared is tidy up after it. With it, the
        returned :class:`~mandala_computer.Listing` says so —
        ``is_complete`` — and the rows that could not be read carry
        :attr:`AsyncComputer.unreachable` and the identity the platform has on
        record, with nothing on them their host alone would know.

        ``state`` narrows to one :attr:`AsyncComputer.state`. Without it the
        listing is every computer that exists or may exist — ``live``,
        ``unreachable`` and ``deleting``. ``deleted`` and ``lost`` are terminal,
        are answered from the platform's record alone since no host has them to
        list, and this is the ONLY way they are ever shown: a delete that was
        answered and a computer written off with its host are both invisible to
        the plain listing, which is why "it is not in the list" has never been
        the same statement as "it was deleted".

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
        data, incomplete = await self._t.listing(
            _api.COMPUTERS,
            params=_api.computer_listing_params(
                allow_partial=allow_partial, state=state, workspace_id=workspace_id
            ),
        )
        return Listing.of(
            [
                AsyncComputer(self._t, c)
                for c in _api.computer_records(data or [], "GET", _api.COMPUTERS)
            ],
            incomplete,
        )

    async def get(self, computer_id: str) -> AsyncComputer:
        path = _api.computer(computer_id)
        data = await self._t.json_object("GET", path)
        return AsyncComputer(self._t, _api.computer_record(data, "GET", path))

    async def create(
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
    ) -> AsyncComputer:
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
        its host stops the computer, as :meth:`AsyncComputer.stop` would — the disk
        and everything on it are kept, and it starts again like any stopped
        computer. It happens once and is then cleared:
        :attr:`AsyncComputer.ends_at` reads it, and :meth:`AsyncComputer.set_end_time`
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
        Follow with :meth:`AsyncComputer.wait_for_guest`, with ``timeout=300``
        for a macOS computer, whose boot can take about five minutes.

        A create that builds a computer which then will not boot is *not* an
        error: it returns the computer, stopped, with
        :attr:`AsyncComputer.start_error` saying what went wrong. The machine
        exists and consumes resources either way, so it comes back rather than being
        thrown away with the exception — check ``start_error`` if it matters,
        and :meth:`AsyncComputer.start` may work on a second attempt.

        On a macOS computer, read :attr:`AsyncComputer.status` instead. The
        answer comes once the boot has begun, with status ``building``, and
        ``stopped`` after that means the boot failed. Without secrets,
        ``stopped`` on the answer means the start was refused, and
        ``start_error`` is never set. With secrets, a start that was refused or
        could not be confirmed sets ``start_error``; ``stopped`` without one
        may be a boot that has just begun, so wait for it. A boot that fails
        later is never in ``start_error``; :attr:`AsyncComputer.secrets_error`
        says why when its secrets could not be delivered. When the answer reads ``building``,
        ``await wait_until_running()`` waits for the boot, up to 300 seconds,
        and raises if it fails.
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
        computer, ex, _ = await self._create(body, idempotency_key)
        refusal = _api.end_time_refusal(computer.id, body, computer.raw.get("ends_at"), ex)
        if refusal is not None:
            raise refusal
        return computer

    async def _create(
        self, body: Mapping[str, Any], idempotency_key: str | None
    ) -> tuple[AsyncComputer, _api.Exchange, bool]:
        """:meth:`create`, also saying how the request went: when, by
        which clocks, and whether the answer replayed an earlier call's; and
        whether the computer was read just now, through the operation a replay
        named, rather than taken from the answer."""
        sent = _api.idempotency_headers(idempotency_key)
        start = _api.exchange_start()
        data, headers = await self._t.json_object_with_headers(
            "POST", _api.COMPUTERS, json=body, headers=sent
        )
        key = sent[_api.IDEMPOTENCY_KEY_HEADER]
        made = _api.replayed_computer_id(data, "POST", _api.COMPUTERS, key)
        if made is not None:
            try:
                read = await self._t.json_object("GET", _api.computer(made))
                record = _api.computer_record(read, "GET", _api.computer(made))
            except MandalaError as err:
                _api.replay_read_failed(err, key, made, data)
                raise
        else:
            record = _api.computer_record(data, "POST", _api.COMPUTERS)
        return AsyncComputer(self._t, record), _api.exchange_end(start, headers), made is not None

    async def launch(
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
    ) -> AsyncComputer:
        """Create, start if needed, and wait for the guest agent to answer.

        Every create argument is preserved. ``start=False`` defers starting
        until the disk is built; launch still starts it before returning.
        An admitted start is waited on, and a failed start is not retried
        within one call; a launch resent under its key reads the computer
        afresh and starts it again.

        With ``secrets`` bound it also waits until they have reached the
        desktop (:meth:`AsyncComputer.wait_for_secrets`), so a command run on
        the returned computer sees them; a delivery that failed raises, naming
        why. With ``browser_proxy`` (or a template's default one) it also
        waits until the guest has it
        (:meth:`AsyncComputer.wait_for_browser_proxy`). With an ``egress_proxy``
        naming ``credentials_secret_id`` it also waits until the computer's
        host holds them (:meth:`AsyncComputer.wait_for_egress_proxy`): until
        then every connection the computer opens is closed. A Linux computer is
        waited on until its desktop session exists
        (:meth:`AsyncComputer.wait_for_desktop`), so ``exec(..., desktop=True)`` on the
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
        after creation retain their type and include its id. Task cancellation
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
        # See the sync twin: the create's key, settled before the create.
        launch_key = _api.idempotency_headers(idempotency_key)[_api.IDEMPOTENCY_KEY_HEADER]
        computer, ex, read_afresh = await self._create(body, launch_key)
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
            # See the sync twin: a replayed create's body is the first
            # attempt's, so nothing is read from it until a fresh read.
            stale = replayed
            start_admitted = not stale and _launch_start_admitted(computer.raw)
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
                if not stale:
                    if computer.build_failed:
                        await computer.wait_until_built(timeout=0, poll=poll)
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
                # Immediate transports may never yield; zero-delay polls must still do so.
                await asyncio.sleep(min(delay, remaining()))
                try:
                    await computer._refresh(timeout_cap=remaining())
                    stale = False
                    # A later stopped row must not erase an earlier admitted attempt.
                    start_admitted = start_admitted or _launch_start_admitted(computer.raw)
                    delay = poll
                except MandalaError as err:
                    if not _is_transient_for_poll(err):
                        raise
                    remaining()
                    delay = _poll_delay(err, poll)
            await computer.wait_until_built(timeout=remaining(), poll=poll)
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
                await computer.start()
            elif start:
                # The loop above read this boot, so the waits below cannot tell
                # that it ended.
                failure = computer._macos_boot_failure(booting)
                if failure is not None:
                    raise failure
            await computer.wait_until_running(timeout=remaining(), poll=poll)
            await computer.wait_for_guest(timeout=remaining(), poll=poll)
            # The sync twin says why: a bound computer's guest answers seconds
            # before its secrets land.
            if bound or computer.raw.get("secrets"):
                # Told they are bound, so a read that leaves them out is not
                # taken for "nothing bound" and returned on before they arrived.
                await computer.wait_for_secrets(timeout=remaining(), poll=poll, expect_secrets=True)
            # The same gap for a browser proxy: the guest answers before the
            # policy is on disk, and a browser opened in between goes out
            # directly.
            if (
                browser_proxy is not None and browser_proxy is not NoBrowserProxy.NO_BROWSER_PROXY
            ) or computer.raw.get("browser_proxy") is not None:
                # Told one is set, as the secrets wait is: see the sync twin.
                await computer.wait_for_browser_proxy(
                    timeout=remaining(), poll=poll, expect_browser_proxy=True
                )
            # And for an egress proxy naming credentials: see the sync twin.
            if _names_egress_credentials(egress_proxy) or _names_egress_credentials(
                computer.raw.get("egress_proxy")
            ):
                await computer.wait_for_egress_proxy(
                    timeout=remaining(), poll=poll, expect_credentials=True
                )
            # And the desktop session: see the sync twin.
            await computer.wait_for_desktop(timeout=remaining(), poll=poll)
            return computer
        except MandalaError as err:
            # Preserve the error object, API attributes and original cause.
            err.args = (f"launch of {computer_id} failed: {err}",)
            # See the sync twin: the create's key, never a later stage's.
            if err.idempotency_key is not None:
                err.idempotency_key = launch_key
            raise

    @asynccontextmanager
    async def ephemeral(self, **kwargs: Any) -> AsyncIterator[AsyncComputer]:
        computer = await self.create(**kwargs)
        try:
            yield computer
        except BaseException:
            # See the sync half: a failing delete must not displace the
            # caller's exception.
            try:
                await computer.delete()
            except NotFoundError:
                # See the sync half: the block deleted it itself.
                pass
            except Exception as cleanup_failed:  # noqa: BLE001
                # See the sync half: every failure, transport errors included.
                warn_cleanup_failed(computer.id, cleanup_failed)
            raise
        else:
            try:
                await computer.delete()
            except NotFoundError:
                # See the sync half: the block deleted it itself.
                pass

    # Rewriting the sentence that names the keyword, not appending a note to
    # the end of it. The first attempt replaced strings the doc does not contain
    # — there is no code example in it and its one mention is the backticked
    # ``with`` — so the correction was dead code and the doc still taught the
    # sync form (/code-review, OPL-3835). The note it did append was indented
    # four spaces under a doc at column zero, which renders as a block quote.
    ephemeral.__doc__ = _reworded(
        EPHEMERAL_DOC,
        "tying that to a ``with`` block",
        "tying that to an ``async with`` block — and it is ``async with`` here, "
        "since the plain form raises ``TypeError`` on an async context manager —",
    )


class AsyncSnapshots:
    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(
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
        :meth:`AsyncComputer.snapshot` — see :attr:`Snapshot.is_capturing`.
        Check ``state`` on every row rather than on the newest one: this is one
        answer per host concatenated in a fixed host order, so it carries no
        account-wide ordering to read anything from.

        ``allow_partial`` is :meth:`AsyncComputers.list`'s, with the same warning.
        """
        data, incomplete = await self._t.listing(
            _api.SNAPSHOTS,
            params=_api.snapshot_listing_params(
                include_unfinished=include_unfinished, allow_partial=allow_partial
            ),
        )
        return Listing.of([Snapshot.from_api(s) for s in data or []], incomplete)

    async def restore(
        self,
        snapshot_id: str,
        *,
        idempotency_key: str | None = None,
        wait: bool = True,
        timeout: float = RESTORE_WAIT_TIMEOUT,
        poll: float = OPERATION_WAIT_POLL,
    ) -> LifecycleAck:
        """Roll a computer back to a snapshot, replacing its current disk.

        The async twin of :meth:`~mandala_computer.Snapshots.restore`, with the
        same rules: done when this returns with the default ``wait=True`` (on
        a macOS computer, once its boot has started, not finished: poll its
        status while ``building``, about five minutes; an
        accepted ``202`` is waited on with :meth:`AsyncOperations.wait`,
        raising :class:`~mandala_computer.OperationFailedError` if the restore
        failed), and a ``200`` returned at once. A DISK snapshot restored onto
        a Linux computer that holds secrets is answered only once the restore
        has finished, which with ``wait=False`` can raise
        :class:`~mandala_computer.RequestTimeoutError` while the restore
        carries on. ``wait=False`` returns the answer as soon as it lands; its
        :attr:`~mandala_computer.LifecycleAck.accepted` says whether the
        restore was still running then, for
        ``await client.operations.wait(ack.operation_id)``. A ``202`` with no
        ``operation_id`` has nothing to wait on: ``wait=True`` raises
        :class:`~mandala_computer.OutcomeUnknownError` and ``wait=False``
        returns it as it is. An error raised while waiting keeps its class and
        carries the restore's ``idempotency_key``; retry under that key, not a
        new one. A cancellation of the wait (``asyncio.CancelledError``) or a
        ``KeyboardInterrupt`` is re-raised unchanged, with
        ``idempotency_key``, ``operation_id`` and ``ack`` noted on it: the
        restore itself goes on running. Before the platform has answered,
        whatever ``wait`` is, only ``idempotency_key`` is noted: look for the
        restore with
        ``await client.operations.list(idempotency_key=err.idempotency_key)``.
        """
        check_wait_args(timeout, poll)
        sent = _api.restore_headers(idempotency_key)
        key = sent[_api.IDEMPOTENCY_KEY_HEADER]
        try:
            answer = await self._t.request(
                "POST",
                _api.snapshot_action(snapshot_id, "restore"),
                headers=sent,
                # Some restores are answered only once they have finished.
                timeout=timeout if wait else None,
            )
        except (asyncio.CancelledError, KeyboardInterrupt) as err:
            _mark_interrupted(err, None, key)
            raise
        ack = LifecycleAck.from_response(answer)
        if not (wait and ack.accepted):
            return ack
        op_id = _restore_operation_to_wait_on(ack, snapshot_id, key)
        try:
            await AsyncOperations(self._t).wait(op_id, timeout=timeout, poll=poll)
        except MandalaError as err:
            _keyed(err, key)
            raise
        except (asyncio.CancelledError, KeyboardInterrupt) as err:
            _mark_interrupted(err, ack, key)
            raise
        return ack

    async def clone(
        self,
        snapshot_id: str,
        name: str | None = None,
        *,
        memory: bool | None = None,
        inherit_secrets: bool = False,
        idempotency_key: str | None = None,
    ) -> AsyncComputer:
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
        with :meth:`AsyncComputer.wait_until_built`.

        ``memory=False`` clones a memory snapshot from its disk alone: a fresh
        boot with its own network identity, the way out when the saved session
        is what is broken. A memory snapshot of a computer that held secrets is
        resumed only with ``inherit_secrets=True`` — the copy then holds the
        SAME credentials, bound to the same secrets, and lands in the source's
        workspace. Otherwise it too is built from
        the disk, and the returned computer's :attr:`memory_dropped` says so;
        check it before assuming the session came across.

        A clone built from a disk ends its build stopped, so start it after
        :meth:`AsyncComputer.wait_until_built`; a resumed memory fork runs by
        itself.

        The new computer does not take the settings of the computer the snapshot
        was taken of, on a memory fork too: the idle-suspend override (a
        never-suspend ``0`` included), the snapshot schedule, the end time, the
        browser proxy and the egress proxy are all unset. Set the ones you need
        again on the copy. A memory fork resumes without its source's proxies,
        so its traffic goes out directly until you set them; pass
        ``memory=False`` to get a stopped copy you can configure before it runs.
        No automatic snapshots are taken of it until you call
        :meth:`AsyncComputer.set_schedule` (a macOS computer cannot have a
        schedule).
        """
        path = _api.snapshot_action(snapshot_id, "clone")
        key = _api.idempotency_headers(idempotency_key)[_api.IDEMPOTENCY_KEY_HEADER]
        data = await self._t.json_object(
            "POST",
            path,
            json=_api.snapshot_clone_body(name, memory, inherit_secrets),
            headers={_api.IDEMPOTENCY_KEY_HEADER: key},
        )
        made = _api.replayed_computer_id(data, "POST", path, key)
        if made is not None:
            try:
                read = await self._t.json_object("GET", _api.computer(made))
                return AsyncComputer(
                    self._t, _api.computer_record(read, "GET", _api.computer(made))
                )
            except MandalaError as err:
                _api.replay_read_failed(err, key, made, data)
                raise
        return AsyncComputer(self._t, _api.computer_record(data, "POST", path))

    async def delete(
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
        :meth:`AsyncComputer.snapshot` has::

            await client.snapshots.delete(snap.id, wait=False)
            listed = await client.snapshots.list(include_unfinished=True)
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
        await self._t.request("DELETE", _api.snapshot(snapshot_id))
        if not wait:
            return
        await self._await_deletion(snapshot_id, timeout, poll)

    async def _await_deletion(self, snapshot_id: str, timeout: float, poll: float) -> None:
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
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(deletion_timed_out(snapshot_id, timeout, last, short=short))
            try:
                rows, incomplete = await self._t.listing(
                    _api.SNAPSHOTS,
                    params=_api.snapshot_listing_params(
                        include_unfinished=True, allow_partial=False
                    ),
                    timeout_cap=remaining,
                )
            except MandalaError as err:
                # See the sync half: a host briefly out of reach is ordinary,
                # and this is the loop where mistaking one for an answer would
                # report a snapshot as destroyed.
                await asyncio.sleep(_ride_out(err, deadline, poll))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        deletion_timed_out(snapshot_id, timeout, last, short=short)
                    ) from err
                continue
            # See the sync half: an answer marked `X-GC-Incomplete` cannot say a
            # row is gone, only that nobody looked, and `allow_partial=False` is
            # a promise about one deployment rather than a property of this loop
            # (Codex adversarial review, OPL-4576).
            row = still_listed(rows, snapshot_id)
            short = row is None and incomplete is not None
            if row is None and not short:
                return
            if row is not None:
                last = row.state
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(deletion_timed_out(snapshot_id, timeout, last, short=short))
            await asyncio.sleep(min(poll, remaining))

    async def retention(self) -> Retention:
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
        return Retention.from_api(await self._t.json_object("GET", _api.RETENTION))


class AsyncTemplates:
    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(self) -> Listing[Template]:
        """The launch catalogue, with completeness metadata.

        A host outage can return a partial catalogue with HTTP 200. Check
        ``is_complete`` before treating an absent template as unavailable;
        ``incomplete=0`` still means partial. No ``allow_partial`` is needed.
        """
        data, incomplete = await self._t.listing(_api.TEMPLATES)
        return Listing.of([Template.from_api(t) for t in data], incomplete)

    async def schema(self) -> Mapping[str, Any]:
        return await self._t.json_object("GET", _api.TEMPLATE_SCHEMA)

    async def validate(self, document: str) -> TemplateCheck:
        data = await self._t.json_object(
            "POST", _api.TEMPLATE_VALIDATE, content=_api.template_document(document)
        )
        return TemplateCheck.from_api(data)

    async def publish(self, document: str) -> PublishedTemplate:
        try:
            data = await self._t.json_object(
                "POST", _api.TEMPLATES, content=_api.template_document(document)
            )
        except ConflictError as exc:
            refusal = _publish_refusal(exc)
            if refusal is exc:
                raise
            raise refusal from None
        return PublishedTemplate.from_api(data)

    async def get(
        self, namespace: str, name: str, *, version: str | None = None
    ) -> PublishedTemplate:
        data = await self._t.json_object(
            "GET",
            _api.template_ref(namespace, name),
            params=_api.template_version_params(version),
        )
        return PublishedTemplate.from_api(data)

    async def retire(
        self, namespace: str, name: str, *, version: str | None = None
    ) -> RetiredTemplates:
        data = await self._t.json_object(
            "DELETE",
            _api.template_ref(namespace, name),
            params=_api.template_version_params(version),
        )
        return RetiredTemplates.from_api(data)

    # Taken from the sync twin rather than written again. These are long — the
    # retire's alone is three paragraphs about what a retire does and does not
    # cost — and two copies of a paragraph is two paragraphs to keep true. The
    # parity test compares signatures; nothing compares prose, which is exactly
    # why prose is the half that drifts.
    schema.__doc__ = Templates.schema.__doc__
    validate.__doc__ = Templates.validate.__doc__
    publish.__doc__ = Templates.publish.__doc__
    get.__doc__ = Templates.get.__doc__
    retire.__doc__ = Templates.retire.__doc__


class AsyncBuilds:
    __doc__ = _reworded(Builds.__doc__, ":class:`Templates`", ":class:`AsyncTemplates`")

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def start(self, document: str, *, no_reuse: bool = False) -> TemplateBuild:
        data = await self._t.json_object(
            "POST",
            _api.BUILDS,
            content=_api.template_document(document),
            params=_api.build_params(no_reuse),
        )
        return TemplateBuild.from_api(data)

    async def list(self, *, allow_partial: bool = False) -> Listing[TemplateBuild]:
        data, incomplete = await self._t.listing(
            _api.BUILDS, params=_api.partial_params(allow_partial)
        )
        return Listing.of([TemplateBuild.from_api(b) for b in data or []], incomplete)

    async def get(self, build_id: str) -> TemplateBuild:
        return TemplateBuild.from_api(await self._t.json_object("GET", _api.build(build_id)))

    async def cancel(self, build_id: str) -> TemplateBuild:
        data = await self._t.json_object("POST", _api.build_action(build_id, "cancel"))
        return TemplateBuild.from_api(data)

    async def progress(self, build_id: str, *, timeout_cap: float | None = None) -> BuildProgress:
        data = await self._t.json_object(
            "GET", _api.build_action(build_id, "progress"), timeout_cap=timeout_cap
        )
        return BuildProgress.from_api(data)

    async def events(self, build_id: str) -> AsyncIterator[BuildProgress]:
        """The same record as :meth:`progress`, as an event stream.

        :meth:`Builds.events` for what the stream carries and what an ``error``
        event means; only the closing idiom differs, which is why this half does
        not share that docstring (/code-review, OPL-3835). Copied verbatim it
        told :class:`~mandala_computer.AsyncClient` callers to write ``with
        closing(...)`` and ``for ... in`` over an ASYNC generator — a
        ``TypeError`` from the loop and an ``AttributeError`` from
        ``closing.__exit__``, which has no ``close`` to call.

        TO STOP READING EARLY, CLOSE THE ITERATOR, with
        :func:`contextlib.aclosing`. A bare ``break`` leaves this generator
        suspended at its yield and the stream checked out, and an account holds
        only eight at once::

            async with aclosing(client.builds.events(build_id)) as stream:
                async for progress in stream:
                    if progress.step == 3:
                        break
        """
        # aclosing rather than a bare `async for`, for the reasons the sync half
        # gives: an implementation that does not refcount, and parity with
        # `AsyncComputer.agent_stream`. It does NOT rescue a caller's `break` —
        # this generator is then suspended at its yield and the `async with`
        # never unwinds — and an earlier version of this comment claimed it did
        # (/code-review, OPL-3835). The docstring above carries the requirement.
        async with aclosing(self._t.sse("GET", _api.build_action(build_id, "events"))) as stream:
            async for progress in self._events(build_id, stream):
                yield progress

    async def _events(
        self, build_id: str, stream: AsyncIterator[SSEEvent]
    ) -> AsyncIterator[BuildProgress]:
        async for event in stream:
            if event.event == "error":
                raise build_stream_error(build_id, event.data)
            if event.event not in ("progress", "done"):
                continue
            if not isinstance(event.data, Mapping):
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
                raise MandalaError(_api.build_stream_truncated(build_id, malformed=True))
            yield progress
            if event.event == "done":
                return
        raise MandalaError(_api.build_stream_truncated(build_id, malformed=False))

    async def wait(
        self, build_id: str, timeout: float = 1800.0, poll: float = 5.0
    ) -> BuildProgress:
        check_wait_args(timeout, poll)
        deadline = time.monotonic() + timeout
        last: BuildProgress | None = None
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
                last = await self.progress(build_id, timeout_cap=remaining)
                poll_state = _LastPoll.ANSWERED
                if last.done:
                    return last
            except MandalaError as err:
                if not _is_transient_for_poll(err):
                    raise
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
            # asyncio.sleep, not time.sleep: this is the one line where the two
            # halves genuinely differ, and blocking the event loop for five
            # seconds a poll across a fifteen-minute build is what the async
            # client exists not to do.
            await asyncio.sleep(min(delay, remaining))

    start.__doc__ = Builds.start.__doc__
    # Through _reworded, not a bare assignment: the shared text cross-references
    # :meth:`Computers.list`, and handing that to an async reader points them at
    # the blocking class. AsyncSnapshots.list writes its copy out by hand for
    # the same reason; this half shares its prose, so it rewrites instead.
    list.__doc__ = _reworded(
        Builds.list.__doc__, ":meth:`Computers.list`", ":meth:`AsyncComputers.list`"
    )
    get.__doc__ = Builds.get.__doc__
    cancel.__doc__ = Builds.cancel.__doc__
    progress.__doc__ = Builds.progress.__doc__
    wait.__doc__ = Builds.wait.__doc__


class AsyncMoves:
    """The moves on this account, live and recently finished.

    Its own collection because ``GET /moves`` is its own route, account-scoped
    rather than hanging off a computer — which is the platform's decision and the
    right one: a move is a fact about a computer that is currently on one host
    and about to be on another, and during the window that matters that is
    exactly what nobody can say.
    """

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(self) -> builtins.list[Move]:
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
        data = await self._t.json_object("GET", _api.MOVES)
        return [Move.from_api(m) for m in move_rows(data)]


class AsyncSizes:
    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(self) -> builtins.list[Size]:
        data = await self._t.json_array("GET", _api.SIZES)
        return [Size.from_api(s) for s in data]


class AsyncAuditLog:
    __doc__ = AUDIT_LOG_DOC

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(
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
        return AuditLogPage.from_api(
            await self._t.json_object("GET", _api.ACCOUNT_AUDIT, params=params)
        )

    list.__doc__ = AUDIT_LOG_LIST_DOC

    async def export(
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
        content, headers = await self._t.binary_with_headers(
            "GET",
            _api.ACCOUNT_AUDIT_EXPORT,
            accept=_AUDIT_EXPORT_TYPES[fmt],
            content_types=(_AUDIT_EXPORT_TYPES[fmt],),
            params=params,
        )
        return _audit_export(fmt, content, headers)

    export.__doc__ = AUDIT_LOG_EXPORT_DOC


class AsyncAccount:
    """Instantaneous account-wide quota, who the credential is, whether the
    account is scheduled to be closed, and its policy switches; historical
    metering is on Usage. The audit log is :attr:`audit_log`."""

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport
        #: The account's audit log. Owners only.
        self.audit_log = AsyncAuditLog(transport)

    async def read(self) -> AccountQuota:
        """Read current plan ceilings and observed consumption.

        Check each ``complete`` group before using remaining headroom; unknowns
        stay None. This advisory observation reserves nothing and can become
        stale immediately. Snapshot headroom excludes in-flight reservations.
        """
        return AccountQuota.from_api(await self._t.json_object("GET", _api.ACCOUNT))

    async def whoami(self) -> Whoami:
        return Whoami.from_api(await self._t.json_object("GET", _api.WHOAMI))

    whoami.__doc__ = Account.whoami.__doc__

    async def closure(self) -> AccountClosure:
        return AccountClosure.from_api(await self._t.json_object("GET", _api.ACCOUNT_CLOSURE))

    closure.__doc__ = Account.closure.__doc__

    async def cancel_closure(self) -> AccountClosureCancelled:
        return AccountClosureCancelled.from_api(
            await self._t.json_object("POST", _api.ACCOUNT_CLOSURE_CANCEL)
        )

    cancel_closure.__doc__ = Account.cancel_closure.__doc__

    async def policy(self) -> AccountPolicy:
        return AccountPolicy.from_api(await self._t.json_object("GET", _api.ACCOUNT_POLICY))

    policy.__doc__ = Account.policy.__doc__

    async def update_policy(
        self,
        *,
        disable_agent: bool | None = None,
        disable_snapshot_schedules: bool | None = None,
        require_mfa: bool | None = None,
    ) -> AccountPolicy:
        body = _api.account_policy_body(
            disable_agent=disable_agent,
            disable_snapshot_schedules=disable_snapshot_schedules,
            require_mfa=require_mfa,
        )
        data = await self._t.json_object("PATCH", _api.ACCOUNT_POLICY, json=body)
        return AccountPolicy.from_api(data, "PATCH account/policy")

    update_policy.__doc__ = Account.update_policy.__doc__


class AsyncCredits:
    """The account's Mandala AI credits: what funded agent runs spend.

    An agent run started without a ``model_key`` runs on these (see
    :meth:`~mandala_computer.Computer.agent_stream`). Its own collection because
    ``GET /credits`` is its own route, account-wide like ``GET /usage``: a key
    confined to a workspace is refused with
    :class:`~mandala_computer.PermissionDeniedError`, because the ledger belongs
    to the whole account. Every role can read it, and so can an account with no
    plan or a suspended one.
    """

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def read(self, *, before: int | None = None, limit: int | None = None) -> CreditReport:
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
        data = await self._t.json_object(
            "GET", _api.CREDITS, params=_api.credits_params(before, limit)
        )
        return CreditReport.from_api(data)


class AsyncUsage:
    """What this account has used.

    Its own collection because ``GET /usage`` is its own route, account-scoped
    like ``GET /moves`` rather than hanging off a computer — which it could not
    be: the figures include computers that have since been deleted, and those are
    exactly the ones an unexpected usage total belongs to.
    """

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def read(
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
        data = await self._t.json_object("GET", _api.USAGE, params=_api.usage_params(since, until))
        return UsageReport.from_api(data)


class AsyncWebhooks:
    __doc__ = Webhooks.__doc__

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(self) -> builtins.list[Webhook]:
        rows = await self._t.json_array("GET", _api.WEBHOOKS)
        return [Webhook.from_api(w, f"GET webhooks: webhook {i}") for i, w in enumerate(rows)]

    async def create(
        self,
        url: str,
        *,
        description: str | None = None,
        events: Sequence[str] | None = None,
        computers: Sequence[str] | None = None,
        enabled: bool | None = None,
    ) -> WebhookCreated:
        body = _api.webhook_body(
            create=True,
            url=url,
            **_named(description=description, events=events, computers=computers, enabled=enabled),
        )
        return WebhookCreated.from_api(await self._t.json_object("POST", _api.WEBHOOKS, json=body))

    async def get(self, webhook_id: str) -> Webhook:
        return Webhook.from_api(await self._t.json_object("GET", _api.webhook(webhook_id)))

    async def update(
        self,
        webhook_id: str,
        *,
        url: str | None = None,
        description: str | None = None,
        events: Sequence[str] | None = None,
        computers: Sequence[str] | None = None,
        enabled: bool | None = None,
    ) -> Webhook:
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
        data = await self._t.json_object("PATCH", _api.webhook(webhook_id), json=body)
        return Webhook.from_api(data)

    async def delete(self, webhook_id: str) -> None:
        await self._t.request("DELETE", _api.webhook(webhook_id))

    async def rotate(self, webhook_id: str) -> WebhookCreated:
        data = await self._t.json_object("POST", _api.webhook_action(webhook_id, "rotate"))
        return WebhookCreated.from_api(data)

    async def test(self, webhook_id: str) -> WebhookDelivery:
        data = await self._t.json_object("POST", _api.webhook_action(webhook_id, "test"))
        return WebhookDelivery.from_api(data)

    async def deliveries(
        self,
        webhook_id: str,
        *,
        before: str | None = None,
        limit: int | None = None,
        state: str | None = None,
    ) -> builtins.list[WebhookDelivery]:
        data = await self._t.json_array(
            "GET",
            _api.webhook_action(webhook_id, "deliveries"),
            params=_api.delivery_params(before, limit, state),
        )
        return [
            WebhookDelivery.from_api(d, f"GET webhooks/:id/deliveries: delivery {i}")
            for i, d in enumerate(data)
        ]

    list.__doc__ = Webhooks.list.__doc__
    create.__doc__ = Webhooks.create.__doc__
    get.__doc__ = Webhooks.get.__doc__
    update.__doc__ = Webhooks.update.__doc__
    delete.__doc__ = Webhooks.delete.__doc__
    rotate.__doc__ = Webhooks.rotate.__doc__
    test.__doc__ = Webhooks.test.__doc__
    deliveries.__doc__ = Webhooks.deliveries.__doc__


class AsyncSecrets:
    __doc__ = Secrets.__doc__

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(self, *, workspace_id: str | None = None) -> SecretList:
        data = await self._t.json_object(
            "GET", _api.SECRETS, params=_api.secret_scope_params(workspace_id)
        )
        return SecretList.from_api(data)

    async def get(self, secret_id: str, *, workspace_id: str | None = None) -> Secret:
        data = await self._t.json_object(
            "GET", _api.secret(secret_id), params=_api.secret_scope_params(workspace_id)
        )
        return Secret.from_api(data, "GET secrets/:id")

    async def create(self, name: str, value: str, *, workspace_id: str | None = None) -> Secret:
        body = _api.secret_create_body(name, value, workspace_id)
        data = await _api.asealed(lambda: self._t.json_object("POST", _api.SECRETS, json=body))
        return Secret.from_api(data, "POST secrets")

    async def replace(
        self,
        secret_id: str,
        value: str,
        *,
        revision_id: str,
        workspace_id: str | None = None,
    ) -> Secret:
        body = _api.secret_replace_body(value, revision_id, workspace_id)
        path = _api.secret(secret_id)
        data = await _api.asealed(lambda: self._t.json_object("PUT", path, json=body))
        return Secret.from_api(data, "PUT secrets/:id")

    async def delete(
        self, secret_id: str, *, revision_id: str, workspace_id: str | None = None
    ) -> None:
        await self._t.request(
            "DELETE",
            _api.secret(secret_id),
            params=_api.secret_delete_params(revision_id, workspace_id),
        )

    async def set(self, name: str, value: str, *, workspace_id: str | None = None) -> Secret:
        # See Secrets.set: checked first, and the name normalized.
        name = _api.secret_create_body(name, value, workspace_id)["name"]
        for attempt in range(SECRET_SET_RETRIES + 1):
            listed = await self.list(workspace_id=workspace_id)
            found = _named_secret(listed.secrets, name)
            try:
                if found is None:
                    return await self.create(name, value, workspace_id=workspace_id)
                return await self.replace(
                    found.id, value, revision_id=found.revision_id, workspace_id=workspace_id
                )
            except ConflictError:
                if attempt == SECRET_SET_RETRIES:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    list.__doc__ = Secrets.list.__doc__
    get.__doc__ = Secrets.get.__doc__
    create.__doc__ = Secrets.create.__doc__
    replace.__doc__ = Secrets.replace.__doc__
    delete.__doc__ = Secrets.delete.__doc__
    set.__doc__ = Secrets.set.__doc__


class AsyncPublicUrlsResource:
    __doc__ = PublicUrlsResource.__doc__

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(self, computer_id: str) -> PublicUrls:
        path = _api.computer_public_urls(computer_id)
        data = await self._t.json_object("GET", path)
        return PublicUrls.from_api(data, f"GET {path}")

    async def create(
        self,
        computer_id: str,
        port: int,
        *,
        label: str | None = None,
        access: Literal["public", "private"] | None = None,
    ) -> PublicUrl:
        body = _api.public_url_body(port=port, label=label, access=access, create=True)
        path = _api.computer_public_urls(computer_id)
        data = await self._t.json_object("POST", path, json=body)
        return PublicUrl.from_api(data, f"POST {path}")

    async def update(
        self,
        computer_id: str,
        url_id: str,
        *,
        port: int | None = None,
        access: Literal["public", "private"] | None = None,
    ) -> PublicUrl:
        body = _api.public_url_body(port=port, access=access, create=False)
        path = _api.computer_public_url(computer_id, url_id)
        data = await self._t.json_object("PATCH", path, json=body)
        return PublicUrl.from_api(data, f"PATCH {path}")

    async def delete(self, computer_id: str, url_id: str) -> None:
        await self._t.json_object("DELETE", _api.computer_public_url(computer_id, url_id))

    list.__doc__ = PublicUrlsResource.list.__doc__
    create.__doc__ = PublicUrlsResource.create.__doc__
    update.__doc__ = PublicUrlsResource.update.__doc__
    delete.__doc__ = PublicUrlsResource.delete.__doc__


class AsyncCredentialGatewayResource:
    __doc__ = CredentialGatewayResource.__doc__

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(self, computer_id: str) -> builtins.list[CredentialGatewayBinding]:
        path = _api.computer_credential_gateway(computer_id)
        data = await self._t.json_object("GET", path)
        return credential_gateway_bindings_from_api(data, f"GET {path}")

    async def create(
        self,
        computer_id: str,
        *,
        secret_id: str,
        origin: str,
        path_prefix: str,
        methods: Sequence[_api.CredentialGatewayMethod],
        auth_header: _api.CredentialGatewayAuthHeader | None = None,
    ) -> CredentialGatewayBinding:
        body = _api.credential_gateway_body(
            secret_id=secret_id,
            origin=origin,
            path_prefix=path_prefix,
            methods=methods,
            auth_header=auth_header,
        )
        path = _api.computer_credential_gateway(computer_id)
        data = await self._t.json_object("POST", path, json=body)
        return CredentialGatewayBinding.from_api(data, f"POST {path}")

    async def delete(self, computer_id: str, binding_id: str) -> None:
        await self._t.json_object(
            "DELETE", _api.computer_credential_gateway_binding(computer_id, binding_id)
        )

    list.__doc__ = CredentialGatewayResource.list.__doc__
    create.__doc__ = CredentialGatewayResource.create.__doc__
    delete.__doc__ = CredentialGatewayResource.delete.__doc__


class AsyncSshKeys:
    __doc__ = SshKeys.__doc__

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(self) -> builtins.list[SshKey]:
        rows = await self._t.json_array("GET", _api.SSH_KEYS)
        return [SshKey.from_api(k, f"GET ssh-keys: key {i}") for i, k in enumerate(rows)]

    async def challenge(self) -> SshKeyChallenge:
        data = await self._t.json_object("POST", _api.SSH_KEY_CHALLENGE)
        return SshKeyChallenge.from_api(data)

    async def add(
        self,
        public_key: str,
        *,
        name: str | None = None,
        challenge: str | None = None,
        signature: str | None = None,
        replaces: str | None = _api._OMITTED,
    ) -> SshKey:
        body = _api.ssh_key_body(public_key, name, challenge, signature, replaces)
        return SshKey.from_api(await self._t.json_object("POST", _api.SSH_KEYS, json=body))

    async def remove(self, key_id: str) -> None:
        await self._t.request("DELETE", _api.ssh_key(key_id))

    list.__doc__ = SshKeys.list.__doc__
    challenge.__doc__ = SshKeys.challenge.__doc__
    add.__doc__ = SshKeys.add.__doc__
    remove.__doc__ = SshKeys.remove.__doc__


class AsyncApiKeys:
    __doc__ = ApiKeys.__doc__

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(self) -> builtins.list[ApiKey]:
        rows = await self._t.json_array("GET", _api.API_KEYS)
        return [ApiKey.from_api(k, f"API key {i}") for i, k in enumerate(rows)]

    async def create(
        self,
        *,
        name: str | None = None,
        workspace_id: str | None = None,
        expires_at: datetime | str | None = None,
        expires_in_hours: float | None = None,
        computer_ids: Sequence[str] | None = None,
    ) -> ApiKeyCreated:
        body = _api.api_key_body(
            name,
            workspace_id,
            expires_at=expires_at,
            expires_in_hours=expires_in_hours,
            computer_ids=computer_ids,
        )
        start = _api.exchange_start()
        data, headers = await self._t.json_object_with_headers("POST", _api.API_KEYS, json=body)
        created, key_id, problem = _api.minted_key(body, data, _api.exchange_end(start, headers))
        if created is not None:
            return created
        revoked: bool | None = None
        if key_id is not None:
            revoked = await self._revoke_to_the_end(key_id)
        raise _api.key_limits_refusal(key_id, problem or "", revoked)

    async def _revoke_to_the_end(self, key_id: str) -> bool:
        """Revoke a key minted without its limits, whatever happens to the caller.

        In this task, not a detached one: a task left to finish on its own is
        cancelled with the rest when the loop shuts down — ``asyncio.run``
        returning, say — and the key it was revoking keeps working. So a
        cancellation is held until the revoke is done (an interrupted DELETE
        is sent again, and a 404 then means the first one landed), within a
        budget of its own, and raised after. ``False`` when it failed.
        """
        deadline = time.monotonic() + _api.CLEANUP_TIMEOUT_SECONDS
        held: asyncio.CancelledError | None = None
        revoked = False
        # Shielded from AnyIO cancellation too: a cancelled scope around the
        # caller would otherwise cancel every await in here, again and again,
        # until the budget ran out with the key still working.
        with anyio.CancelScope(shield=True):
            while (left := deadline - time.monotonic()) > 0:
                try:
                    await self._t.request(
                        "DELETE", _api.api_key(key_id), timeout=left, timeout_cap=left
                    )
                except asyncio.CancelledError as cancelled:
                    held = held or cancelled
                    continue
                except NotFoundError:
                    revoked = held is not None
                except Exception:  # noqa: BLE001 — best effort; the caller's error says it failed
                    revoked = False
                else:
                    revoked = True
                break
        if held is not None:
            raise held
        return revoked

    async def revoke(self, key_id: str) -> ApiKeyRevoked:
        resp = await self._t.request("DELETE", _api.api_key(key_id))
        return ApiKeyRevoked.from_api(_api.json_or_none(resp))

    list.__doc__ = ApiKeys.list.__doc__
    create.__doc__ = ApiKeys.create.__doc__
    revoke.__doc__ = ApiKeys.revoke.__doc__


class AsyncWorkspaces:
    __doc__ = Workspaces.__doc__

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(self) -> builtins.list[Workspace]:
        rows = await self._t.json_array("GET", _api.WORKSPACES)
        return [Workspace.from_api(w, f"workspace {i}") for i, w in enumerate(rows)]

    async def get(self, workspace_id: str) -> Workspace:
        return Workspace.from_api(await self._t.json_object("GET", _api.workspace(workspace_id)))

    async def members(self, workspace_id: str) -> builtins.list[WorkspaceMember]:
        rows = await self._t.json_array("GET", _api.workspace_members(workspace_id))
        return [WorkspaceMember.from_api(m, f"workspace member {i}") for i, m in enumerate(rows)]

    async def create(self, name: str) -> Workspace:
        body = _api.workspace_name_body(name)
        return Workspace.from_api(await self._t.json_object("POST", _api.WORKSPACES, json=body))

    async def rename(self, workspace_id: str, name: str) -> Workspace:
        path = _api.workspace(workspace_id)
        body = _api.workspace_name_body(name)
        return Workspace.from_api(await self._t.json_object("PATCH", path, json=body))

    async def delete(self, workspace_id: str) -> WorkspaceDeleted:
        path = _api.workspace(workspace_id)
        return WorkspaceDeleted.from_api(await self._t.json_object("DELETE", path))

    list.__doc__ = Workspaces.list.__doc__
    get.__doc__ = Workspaces.get.__doc__
    members.__doc__ = Workspaces.members.__doc__
    create.__doc__ = Workspaces.create.__doc__
    rename.__doc__ = Workspaces.rename.__doc__
    delete.__doc__ = Workspaces.delete.__doc__


class AsyncOperations:
    __doc__ = Operations.__doc__

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def get(self, operation_id: str, *, timeout_cap: float | None = None) -> Operation:
        path = _api.operation(operation_id)
        data = await self._t.json_object("GET", path, timeout_cap=timeout_cap)
        return Operation.from_api(data, f"GET {path}")

    async def list(
        self,
        *,
        computer_id: str | None = None,
        idempotency_key: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> OperationPage:
        params = _api.operations_params(computer_id, limit, cursor, idempotency_key)
        data = await self._t.json_object("GET", _api.OPERATIONS, params=params)
        return OperationPage.from_api(data)

    list.__doc__ = Operations.list.__doc__

    async def wait(
        self,
        operation: Operation | str,
        timeout: float = OPERATION_WAIT_TIMEOUT,
        poll: float = OPERATION_WAIT_POLL,
    ) -> Operation:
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
                last = await self.get(op_id, timeout_cap=remaining)
                answered = True
            except MandalaError as err:
                answered = False
                delay = _ride_out(err, deadline, poll)
            if answered and last is not None and _operation_settled(last):
                return last
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(_operation_timed_out(op_id, timeout, last, answered))
            await asyncio.sleep(min(delay, remaining))

    get.__doc__ = Operations.get.__doc__
    list.__doc__ = Operations.list.__doc__
    wait.__doc__ = Operations.wait.__doc__


class AsyncAgentThreads:
    __doc__ = AgentThreads.__doc__

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def list(
        self,
        *,
        computer_id: str | None = None,
        limit: int | None = None,
        before: str | None = None,
    ) -> AgentThreadPage:
        params = _api.agent_page_params(computer_id, limit, before)
        data = await self._t.json_object("GET", _api.AGENT_THREADS, params=params)
        return AgentThreadPage.from_api(data)

    async def get(self, thread_id: str) -> AgentThread:
        path = _api.agent_thread(thread_id)
        return AgentThread.from_api(await self._t.json_object("GET", path), f"GET {path}")

    async def delete(self, thread_id: str) -> None:
        await self._t.json_object("DELETE", _api.agent_thread(thread_id))

    list.__doc__ = AgentThreads.list.__doc__
    get.__doc__ = AgentThreads.get.__doc__
    delete.__doc__ = AgentThreads.delete.__doc__


class AsyncAgentRuns:
    __doc__ = AgentRuns.__doc__

    def __init__(self, transport: AsyncTransport) -> None:
        self._t = transport

    async def start(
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
            data = await self._t.json_object(
                "POST", path, json=body, headers=headers, resend_draining=True
            )
        except APIError as exc:
            error = _agent_route_error(exc, funded=model_key is None, base_url=self._t.base_url)
            if error is exc:
                raise
            raise error from None
        return AgentRun.from_api(data, f"POST {path}", base_url=self._t.base_url)

    async def get(self, run_id: str) -> AgentRun:
        return await self._read(run_id, None)

    async def _read(self, run_id: str, timeout_cap: float | None) -> AgentRun:
        path = _api.agent_run(run_id)
        data = await self._t.json_object("GET", path, timeout_cap=timeout_cap)
        return AgentRun.from_api(data, f"GET {path}", base_url=self._t.base_url)

    async def list(
        self,
        *,
        computer_id: str | None = None,
        status: AgentRunStatus | None = None,
        limit: int | None = None,
        before: str | None = None,
    ) -> AgentRunPage:
        params = _api.agent_page_params(computer_id, limit, before, status)
        data = await self._t.json_object("GET", _api.AGENT_RUNS, params=params)
        return AgentRunPage.from_api(data, base_url=self._t.base_url)

    async def cancel(self, run_id: str) -> AgentRun:
        path = _api.agent_run_cancel(run_id)
        data = await self._t.json_object("POST", path)
        return AgentRun.from_api(data, f"POST {path}", base_url=self._t.base_url)

    async def wait(
        self,
        run: AgentRun | str,
        timeout: float = AGENT_RUN_WAIT_TIMEOUT,
        poll: float = AGENT_RUN_WAIT_POLL,
    ) -> AgentRun:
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
                last = await self._read(run_id, remaining)
                answered = True
            except MandalaError as err:
                answered = False
                delay = _ride_out(err, deadline, poll)
            if answered and last is not None and last.ended:
                return last
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(_agent_run_timed_out(run_id, timeout, last, answered))
            await asyncio.sleep(min(delay, remaining))

    start.__doc__ = AgentRuns.start.__doc__
    get.__doc__ = AgentRuns.get.__doc__
    list.__doc__ = AgentRuns.list.__doc__
    cancel.__doc__ = AgentRuns.cancel.__doc__
    wait.__doc__ = AgentRuns.wait.__doc__
