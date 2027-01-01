"""The async Computer handle.

Mirrors :class:`mandala_computer.Computer` method for method. Field accessors come
from the shared ``ComputerFields``; paths, payloads, and validation come from
``_api``. What is left here is genuinely only the awaits.
"""

from __future__ import annotations

import asyncio
import builtins
import math
import os
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import replace
from datetime import datetime
from typing import IO, Any, Literal, overload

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
    FILE_TIMEOUT,
    NO_DEADLINE,
    SNAPSHOT_POLL,
    SNAPSHOT_WAIT_TIMEOUT,
    STOP_TIMEOUT,
    SUSPEND_TIMEOUT,
    AsyncTransport,
    _retained_exec_object,
    retained_output,
    retained_output_reason,
)
from ._computer import (
    CAPTURING,
    DESKTOP_PROBE,
    GUEST_PROBE,
    INPUT_BATCH_SCREENSHOT_EXTRA,
    INPUT_BATCH_TIMEOUT,
    UNICODE_TYPE_TIMEOUT,
    BackgroundCommandFields,
    ComputerFields,
    _agent_once_outcome,
    _agent_outcome,
    _agent_route_error,
    _attach_agent_partial,
    _browser_proxy_timeout,
    _bytes_written,
    _chunk_refusal,
    _clipboard_text,
    _continues,
    _cursor,
    _desktop_delay,
    _desktop_not_yet,
    _desktop_timeout,
    _desktop_wait_fatal,
    _desktop_wait_skipped,
    _download_sink,
    _egress_proxy_timeout,
    _empty_guest_file,
    _file_body,
    _guest_not_running,
    _guest_probe_unavailable,
    _input_batch_outcome,
    _input_batch_refusal,
    _input_context,
    _mechanism,
    _model_key_headers,
    _no_wake_refusal,
    _open_outcome,
    _poll_delay,
    _ramp_delay,
    _require_background_pid,
    _ride_out,
    _schedule_window,
    _screenshot_info,
    _secrets_timeout,
    _snapshot_sweep,
    _snapshots_deleted,
    _upload_refusal,
    _windows_from_response,
    _write_all,
    capture_accepted_without_id,
    capture_timed_out,
    check_wait_args,
    check_wait_for_timeout,
    ready_timeout,
)
from ._events import (
    DEFAULT_MAX_QUEUE,
    AsyncEventStream,
    ComputerEvent,
    Hello,
    _settle,
    answers_wait,
    unarmed_trees,
    unreachable_types,
)
from ._exceptions import (
    APIError,
    ConflictError,
    ConnectionError,
    MandalaError,
    RangeNotSatisfiableError,
    TimeoutError,
    _is_transient_for_poll,
    _mark_busy_resendable,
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
    ExecResult,
    ExecStatus,
    FilePart,
    GuestDirectory,
    GuestTokenSetting,
    GuestTokenSettingChange,
    InputBatchResult,
    InputBatchScreenshot,
    InputContext,
    Listing,
    Move,
    OpenAIActionObject,
    OpenAIComputerAction,
    PublicUrl,
    PublicUrls,
    Schedule,
    ScreenshotInfo,
    SecretBindingArgs,
    SecretBindings,
    SignalPage,
    Snapshot,
    SnapshotHoldings,
    SshAccess,
    TypeResult,
    Window,
    WindowResult,
    _optional_result_id,
    answered_operation_id,
    credential_gateway_bindings_from_api,
    is_unreachable_stub,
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
    read_chunk_async,
    reconcile_after_wait,
    resumed_offset,
    status_busy_wait,
)

__all__ = ["AsyncBackgroundCommand", "AsyncComputer"]


class AsyncComputer(ComputerFields):
    """A cloud desktop, driven with ``await``.

    Obtain one from :class:`mandala_computer.AsyncClient` rather than constructing
    it directly.
    """

    def __init__(self, transport: AsyncTransport, data: Mapping[str, Any]) -> None:
        self._t = transport
        self._data = dict(data)
        self._note_clone_answer(data)
        self._note_secrets()
        self._operation_id = operation_id_of(data)
        #: Whether this client's API key expires, once ``GET whoami`` has said.
        self._key_expiry: bool | None = None

    # --- lifecycle ------------------------------------------------------

    async def refresh(self) -> AsyncComputer:
        """Re-read this computer's state from the API.

        Also how a computer from :meth:`AsyncComputers.list` acquires a
        :attr:`vnc` connect surface, which the list deliberately omits.
        """
        return await self._refresh()

    async def _refresh(self, *, timeout_cap: float | None = None) -> AsyncComputer:
        """Refresh with an optional cap used by deadline-bound wait helpers."""
        # Guarded: assigned unchecked, an answer with no id would blank this
        # handle, and its next call would fail on the empty id instead of here.
        path = _api.computer(self.id)
        self._data = _api.computer_record(
            await self._t.json_object("GET", path, timeout_cap=timeout_cap), "GET", path
        )
        self._bindings_read = self._bindings_read or bool(self._data.get("secrets"))
        self._note_secrets()
        return self

    async def _refresh_after(self, action: str) -> AsyncComputer:
        """The read that follows a lifecycle call the platform has already accepted.

        A failure here is not the action's. Raised as is, a dropped connection
        on this GET would read as a :class:`~mandala_computer.ConnectionError`
        worth sending again, and resending a restart resets the computer twice.
        So it becomes a plain :class:`~mandala_computer.MandalaError` saying the
        action succeeded, with the read's own error as its cause.
        """
        try:
            return await self.refresh()
        except MandalaError as cause:
            raise MandalaError(
                f"{action} succeeded, but refreshing {self.id} failed; this handle "
                "still has its previous state. Do not send the action again because "
                f"of this refresh failure: {cause}"
            ) from cause

    async def _patch(
        self, action: str, body: Mapping[str, Any], idempotency_key: str | None
    ) -> AsyncComputer:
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
        answer, headers = await self._t.json_object_with_headers(
            "PATCH", _api.computer(self.id), json=body, headers=sent
        )
        self._patch_exchange = _api.exchange_end(start, headers)
        data = _api.computer_payload(answer)
        self._operation_id = operation_id_of(data)
        if _api.names_a_computer(data):
            self._data = data
            self._note_secrets()
            return self
        return await self._refresh_after(action)

    async def start(
        self, *, resume_only: bool = False, idempotency_key: str | None = None
    ) -> AsyncComputer:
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
        # Before the request: the read that follows it may already show it failed.
        self._old_error = self._error_read
        resp = await self._t.request(
            "POST",
            _api.computer_action(self.id, "start"),
            params=_api.start_params(resume_only),
            headers=_api.idempotency_headers(idempotency_key),
        )
        self._operation_id = answered_operation_id(resp)
        return await self._refresh_after("start")

    async def stop(
        self, *, force: bool = False, idempotency_key: str | None = None
    ) -> AsyncComputer:
        """Stop this computer, discarding a suspended session if it has one.

        Use :meth:`suspend` to keep it.

        The guest is asked to shut down and given time to do it. ``force=True``
        skips the asking and pulls the power — what to reach for when a guest
        will not come down on its own, at the cost of whatever it had not
        written to disk.
        This call widens finite read/write timeouts to at least 95 seconds.
        Larger or disabled timeouts remain unchanged; connect/pool limits do not change.
        """
        resp = await self._t.request(
            "POST",
            _api.computer_action(self.id, "stop"),
            timeout=STOP_TIMEOUT,
            params=_api.stop_params(force),
            headers=_api.idempotency_headers(idempotency_key),
        )
        self._operation_id = answered_operation_id(resp)
        return await self._refresh_after("stop")

    async def suspend(self, *, idempotency_key: str | None = None) -> AsyncComputer:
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
        resp = await self._t.request(
            "POST",
            _api.computer_action(self.id, "suspend"),
            timeout=SUSPEND_TIMEOUT,
            headers=_api.idempotency_headers(idempotency_key),
        )
        self._operation_id = answered_operation_id(resp)
        return await self._refresh_after("suspend")

    async def restart(self, *, idempotency_key: str | None = None) -> AsyncComputer:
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
        # Before the request: the read that follows it may already show it failed.
        self._old_error = self._error_read
        resp = await self._t.request(
            "POST",
            _api.computer_action(self.id, "restart"),
            headers=_api.idempotency_headers(idempotency_key),
        )
        self._operation_id = answered_operation_id(resp)
        return await self._refresh_after("restart")

    async def clone(
        self, name: str | None = None, *, idempotency_key: str | None = None
    ) -> AsyncComputer:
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
        data = await self._t.json_object(
            "POST",
            path,
            json=_api.name_body(name),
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

    async def rename(self, name: str, *, idempotency_key: str | None = None) -> AsyncComputer:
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
        return await self._patch("rename", _api.rename_body(name), idempotency_key)

    async def move_to_workspace(self, workspace_id: str | None) -> AsyncComputer:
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
        response = await self._t.request(
            "PUT", _api.computer_action(computer_id, "workspace"), json=body
        )
        data = _api.workspace_move_record(response, computer_id, body["workspace_id"])
        self._data = data
        self._note_secrets()
        self._operation_id = None
        return self

    async def resize(
        self,
        *,
        cpu: int | None = None,
        ram_mb: int | None = None,
        disk_gb: int | None = None,
        idempotency_key: str | None = None,
    ) -> AsyncComputer:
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
        return await self._patch(
            "resize", _api.resize_body(cpu=cpu, ram_mb=ram_mb, disk_gb=disk_gb), idempotency_key
        )

    async def relocate(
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
            await self._t.json_object(
                "POST",
                _api.computer_action(self.id, "move"),
                json=_api.move_body(ram_mb=ram_mb, cpu=cpu, disk_gb=disk_gb),
                headers=_api.idempotency_headers(idempotency_key),
            )
        )

    async def wait_for_move(
        self, timeout: float = 900.0, poll: float = 3.0, *, move: Move | None = None
    ) -> Move:
        """Block until this computer's move stops running, and answer what happened.

        Pass the :class:`~mandala_computer.Move` :meth:`relocate` returned as
        ``move``, so the wait follows THAT move::

            started = await c.relocate(ram_mb=32768)
            outcome = await c.wait_for_move(move=started)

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
                listed = await self._t.json_object("GET", _api.MOVES, timeout_cap=remaining)
            except MandalaError as err:
                # One edge blip mid-move used to end the wait and report a move
                # that was still running as one that could not be watched.
                await asyncio.sleep(_ride_out(err, deadline, poll))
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
            await asyncio.sleep(min(poll, remaining))

    async def set_idle_suspend(
        self, minutes: int | None, *, idempotency_key: str | None = None
    ) -> AsyncComputer:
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
        return await self._patch(
            "set_idle_suspend", _api.idle_suspend_body(minutes), idempotency_key
        )

    async def set_end_time(
        self,
        ends_at: datetime | str | None = None,
        *,
        ends_in_hours: float | None = None,
        idempotency_key: str | None = None,
    ) -> AsyncComputer:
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
        updated = await self._patch("set_end_time", body, idempotency_key)
        refusal = _api.end_time_refusal(
            self.id,
            body,
            self._data.get("ends_at"),
            self._patch_exchange or _api.exchange_end(_api.exchange_start(), {}),
        )
        if refusal is not None:
            raise refusal
        return updated

    async def set_browser_proxy(
        self,
        proxy: BrowserProxyArgs | BrowserProxy | None,
        *,
        idempotency_key: str | None = None,
    ) -> AsyncComputer:
        """Send this computer's browsers through a proxy, or stop doing so.

        Replaces the setting whole; ``None`` removes it. See
        :meth:`Computer.set_browser_proxy`: this is its twin. Linux only: a
        macOS computer refuses it with a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``"unsupported_on_macos"``.
        """
        return await self._patch(
            "set_browser_proxy", _api.browser_proxy_update_body(proxy), idempotency_key
        )

    async def set_egress_proxy(
        self,
        proxy: EgressProxyArgs | EgressProxy | None,
        *,
        idempotency_key: str | None = None,
    ) -> AsyncComputer:
        """Send ALL of this computer's outbound TCP through a proxy, or stop doing so.

        Replaces the setting whole; ``None`` removes it. See
        :meth:`Computer.set_egress_proxy`: this is its twin.

        Refused on a macOS computer with a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``"unsupported_on_macos"``. That never clears, so do not retry it.
        """
        return await self._patch(
            "set_egress_proxy", _api.egress_proxy_update_body(proxy), idempotency_key
        )

    async def create_browser_connection(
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
            data = await self._t.json_object(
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
            try:
                ident = data.get("id")
                if not isinstance(ident, str):
                    raise TypeError("missing connection id")
                # The request's own cap bounds each phase, not the whole exchange.
                await asyncio.wait_for(
                    self._t.json_object(
                        "DELETE",
                        f"{path}/{connection_id(ident)}",
                        timeout_cap=CLEANUP_REVOKE_TIMEOUT,
                    ),
                    CLEANUP_REVOKE_TIMEOUT,
                )
            except Exception:  # noqa: BLE001, S110 - preserve parse error; never log a capability
                pass
            raise

    async def renew_browser_connection(self, ident: str) -> BrowserSessionLease:
        """Extend the same attached version 2 session using fresh account authorization."""
        return await self._renew_browser_connection(ident)

    async def _renew_browser_connection(
        self, ident: str, timeout: float | None = None
    ) -> BrowserSessionLease:
        # ``timeout`` caps the request's phases: the browser toolset bounds each
        # renewal attempt by it, so a retry never runs beside a stalled request.
        ident = connection_id(ident)
        path = _api.computer_action(self.id, "browser-connections")
        data = await self._t.json_object(
            "POST", f"{path}/{ident}/renew", json={}, timeout_cap=timeout
        )
        return BrowserSessionLease.from_api(data, ident)

    async def revoke_browser_connection(self, ident: str) -> None:
        """Revoke a capability and close its attached socket, leaving Chromium running."""
        path = _api.computer_action(self.id, "browser-connections")
        await self._t.json_object("DELETE", f"{path}/{connection_id(ident)}")

    async def ssh_access(self) -> SshAccess:
        """Whether SSH is on for this computer, and whether it can work here.

        See :class:`~mandala_computer.SshAccess`. Any role may read it. The
        read asks the computer's host whether its SSH server is running, after
        retrying any pending key push, so it can take a few seconds when the
        host is slow; an unreachable host does not fail the read.
        """
        return SshAccess.from_api(await self._t.json_object("GET", _api.computer_ssh(self.id)))

    async def set_ssh_access(self, enabled: bool) -> SshAccess:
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
        data = await self._t.json_object("PUT", _api.computer_ssh(self.id), json=body)
        return SshAccess.from_api(data)

    async def guest_token_setting(self) -> GuestTokenSetting:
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
        data = await self._t.json_object("GET", path)
        return GuestTokenSetting.from_api(data, f"GET {path}")

    async def set_guest_token_enabled(self, enabled: bool) -> GuestTokenSettingChange:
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
        data = await self._t.json_object("PUT", path, json=body)
        return GuestTokenSettingChange.from_api(data, f"PUT {path}")

    async def public_urls(self) -> PublicUrls:
        """This computer's public URLs, and whether they can answer here.

        See :class:`~mandala_computer.PublicUrls`. Any role may read them, and
        they are listed whether or not they can answer: ``enabled`` is
        ``False``, with a ``reason``, where public URLs are off, the plan
        includes none, or the computer runs macOS, which does not support them.
        While a change of this computer's workspace is unsettled this raises
        :class:`~mandala_computer.ConflictError`.
        """
        path = _api.computer_public_urls(self.id)
        data = await self._t.json_object("GET", path)
        return PublicUrls.from_api(data, f"GET {path}")

    async def create_public_url(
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
        data = await self._t.json_object("POST", path, json=body)
        return PublicUrl.from_api(data, f"POST {path}")

    async def update_public_url(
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
        data = await self._t.json_object("PATCH", path, json=body)
        return PublicUrl.from_api(data, f"PATCH {path}")

    async def delete_public_url(self, url_id: str) -> None:
        """Remove a public URL. It stops answering at once; the app keeps running.

        Its label stays with this account: no other account can ever take it,
        and this account may use it again unless the platform has blocked it.
        Allowed at any time, an unsettled workspace change included.
        """
        await self._t.json_object("DELETE", _api.computer_public_url(self.id, url_id))

    async def credential_gateway_bindings(self) -> builtins.list[CredentialGatewayBinding]:
        """The secrets bound to HTTPS APIs for this computer's calls, oldest first.

        See :class:`~mandala_computer.CredentialGatewayBinding`. Policies and
        secret IDs only, never a value. Members and owners may read them.
        """
        path = _api.computer_credential_gateway(self.id)
        data = await self._t.json_object("GET", path)
        return credential_gateway_bindings_from_api(data, f"GET {path}")

    async def create_credential_gateway_binding(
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
        data = await self._t.json_object("POST", path, json=body)
        return CredentialGatewayBinding.from_api(data, f"POST {path}")

    async def delete_credential_gateway_binding(self, binding_id: str) -> None:
        """Revoke a credential gateway binding. Owners only.

        Calls not yet sent to the provider can no longer use it; one already
        sent may finish. An unknown ID raises
        :class:`~mandala_computer.NotFoundError`.
        """
        await self._t.json_object(
            "DELETE", _api.computer_credential_gateway_binding(self.id, binding_id)
        )

    async def secrets(self) -> SecretBindings:
        """The secrets this computer is bound to, and the ``version`` to send back.

        See :class:`~mandala_computer.SecretBindings`. Names and revisions only:
        no value is ever returned. An answer that is not a whole binding list
        with its version raises :class:`~mandala_computer.MandalaError`.
        """
        path = _api.computer_secrets(self.id)
        data = await self._t.json_object("GET", path)
        return SecretBindings.from_api(data, f"GET {path}")

    async def set_secrets(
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
        data = await self._t.json_object("PUT", path, json=body)
        return SecretBindings.from_api(data, f"PUT {path}")

    @overload
    async def delete(
        self,
        *,
        purge_snapshots: bool | None = ...,
        delete_snapshots: bool | None = ...,
        expect: str | None = ...,
        detailed: Literal[False] = ...,
        idempotency_key: str | None = ...,
    ) -> int | None: ...

    @overload
    async def delete(
        self,
        *,
        purge_snapshots: bool | None = ...,
        delete_snapshots: bool | None = ...,
        expect: str | None = ...,
        detailed: Literal[True],
        idempotency_key: str | None = ...,
    ) -> ComputerDeletion: ...

    async def delete(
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

            held = await c.snapshot_holdings()
            if held.count == 2:
                await c.delete(delete_snapshots=True, expect=held.fingerprint)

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
        data = await self._t.json_object_or_empty(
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

    async def wait_until_built(self, timeout: float = 900.0, poll: float = 5.0) -> AsyncComputer:
        """Await until this computer stops reading ``building``.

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
            await asyncio.sleep(min(poll, remaining))
            remaining = deadline - time.monotonic()
            try:
                await self._refresh(timeout_cap=remaining)
            except MandalaError as err:
                # The sync twin carries the reasoning: this loop sleeps at the
                # TOP, so sleeping the full interval here as well spent two on
                # one failed poll. Only the excess a 429 asks for is waited.
                delay = _ride_out(err, deadline, poll)
                if delay > poll:
                    await asyncio.sleep(min(delay - poll, max(deadline - time.monotonic(), 0.0)))

    async def wait_until_running(
        self, timeout: float | None = None, poll: float = 2.0
    ) -> AsyncComputer:
        """Await until the machine is running.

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
        :meth:`Computer._nothing_admitted`.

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
        # The sync loop's flag, for its reason: a refusal built on a snapshot
        # from before this call is a claim about a machine nobody looked at.
        # See Computer.wait_until_running.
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
                # And nor can they establish the opposite.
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
                await self._refresh(timeout_cap=remaining)
            except MandalaError as err:
                # Bare, like wait_until_built's was: one 503 during a boot ended
                # the wait and told the caller the machine had not come up, when
                # what had happened was a single poll not landing (OPL-3724).
                await asyncio.sleep(_ride_out(err, deadline, poll))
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
            await asyncio.sleep(min(poll, remaining))

    async def wait_for_guest(
        self, timeout: float | None = None, poll: float = 3.0
    ) -> AsyncComputer:
        """Await until the guest OS answers, by running a trivial command in it.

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
                res = await self._exec(
                    GUEST_PROBE,
                    probe_timeout,
                    timeout_cap=remaining,
                )
                if res.ok:
                    return self
            except MandalaError as err:
                # The sync twin carries the reasoning: the guest routes answer
                # 400 for a moment where the control plane answers 400 for a
                # defect, so this one method names it and the shared predicate
                # does not (OPL-3724).
                if not (
                    _is_transient_for_poll(err)
                    or _guest_not_running(err)
                    or _guest_probe_unavailable(err)
                ):
                    raise
                # Preserve permanent refusals even at the deadline, as the
                # sync loop does; only transient failures become timeouts.
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"{self.id} guest did not respond within {timeout:g}s"
                    ) from err
                # The failure is being waited out, so it gets to say how long:
                # a 429 carries the platform's own answer to that.
                delay = _poll_delay(err, poll)
                try:
                    await self._refresh(timeout_cap=remaining)
                except MandalaError as inner:
                    if not _is_transient_for_poll(inner):
                        raise
                    # The refresh asks for time on its own account too; the
                    # longer of the two failures wins. See the sync twin.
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
            await asyncio.sleep(min(delay, remaining))

    async def wait_for_desktop(self, timeout: float = 180.0, poll: float = 3.0) -> AsyncComputer:
        """Await until this computer's desktop session exists, by running a
        trivial command in it.

        See :meth:`Computer.wait_for_desktop`: this is its twin, and
        :meth:`AsyncComputers.launch` calls it for you.
        """
        check_wait_args(timeout, poll)
        if _desktop_wait_skipped(self._data):
            return self
        deadline = time.monotonic() + timeout
        not_yet = 0
        while True:
            delay: float | None = None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(_desktop_timeout(self.id, timeout))
            try:
                probe_timeout = max(1, min(5, math.ceil(remaining)))
                res = await self._exec(
                    DESKTOP_PROBE, probe_timeout, desktop=True, timeout_cap=remaining
                )
                # Only a finished exit 0 is evidence of a session; a probe that
                # timed out in the guest is polled through (see Computer).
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
            await asyncio.sleep(min(delay, max(deadline - time.monotonic(), 0)))

    async def wait_for_secrets(
        self, timeout: float = 180.0, poll: float = 2.0, *, expect_secrets: bool = False
    ) -> AsyncComputer:
        """Await until no bound secret is on its way to this computer's desktop.

        A computer comes back ``running``, and its guest answers, a few seconds
        before its secrets land. See :meth:`Computer.wait_for_secrets`: this is
        its twin, and :meth:`AsyncComputers.launch` calls it for you.
        """
        return await self._wait_for_state(
            timeout,
            poll,
            "delivered",
            lambda start_failed: self._secrets_state(expect_secrets, start_failed),
            lambda observed, fresh, state: _secrets_timeout(
                self.id, timeout, observed, fresh, state
            ),
        )

    async def wait_for_browser_proxy(
        self, timeout: float = 180.0, poll: float = 2.0, *, expect_browser_proxy: bool = False
    ) -> AsyncComputer:
        """Await until this computer's browsers have its browser proxy.

        See :meth:`Computer.wait_for_browser_proxy`: this is its twin, and
        :meth:`AsyncComputers.launch` calls it for you when the create carried
        one.
        """
        return await self._wait_for_state(
            timeout,
            poll,
            "applied",
            lambda start_failed: self._browser_proxy_state(expect_browser_proxy, start_failed),
            lambda observed, fresh, state: _browser_proxy_timeout(
                self.id, timeout, observed, fresh, state
            ),
        )

    async def wait_for_egress_proxy(
        self, timeout: float = 180.0, poll: float = 2.0, *, expect_credentials: bool = False
    ) -> AsyncComputer:
        """Await until this computer's host holds its egress proxy's credentials.

        See :meth:`Computer.wait_for_egress_proxy`: this is its twin, and
        :meth:`AsyncComputers.launch` calls it for you when the create's proxy,
        or the computer's, names credentials.
        """
        return await self._wait_for_state(
            timeout,
            poll,
            "applied",
            lambda start_failed: self._egress_proxy_state(expect_credentials, start_failed),
            lambda observed, fresh, state: _egress_proxy_timeout(
                self.id, timeout, observed, fresh, state
            ),
        )

    async def _wait_for_state(
        self,
        timeout: float,
        poll: float,
        done: str,
        judge: Callable[[str], str | MandalaError],
        timed_out: Callable[[bool, bool, str], str],
    ) -> AsyncComputer:
        """The twin of :meth:`Computer._wait_for_state`, which says what it
        keeps and why."""
        check_wait_args(timeout, poll)
        deadline = time.monotonic() + timeout
        observed = False
        fresh = False
        start_failed = self.start_error
        state = ""
        not_yet = 0
        while True:
            remaining = deadline - time.monotonic()
            delay: float | None = None
            if remaining > 0:
                try:
                    await self._refresh(timeout_cap=remaining)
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
            await asyncio.sleep(min(delay, remaining))

    # --- observing ------------------------------------------------------

    async def screenshot(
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
            await c.screenshot(fresh=True, region=(0, 0, 640, 400), scale=0.5,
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

            seen = await c.screenshot_info(64, fresh=True)  # small; the size is in the header
            if seen.capture is None or seen.capture_size is None:
                raise RuntimeError("this platform does not name its screenshot captures")
            width, height = seen.capture_size
            await c.screenshot(capture=seen.capture, region=(0, 0, width // 2, height // 2))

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
        return await self._t.binary(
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

    async def screenshot_info(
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
        data, headers = await self._t.binary_with_headers(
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

    async def _input(
        self,
        body: dict[str, Any],
        *,
        timeout: float | None = None,
        params: dict[str, str] | None = None,
    ) -> Mapping[str, Any]:
        return await self._t.json_object(
            "POST",
            _api.computer_action(self.id, "input"),
            json=body,
            params=params,
            timeout=timeout,
        )

    async def _click(
        self,
        action: str,
        x: int | None,
        y: int | None,
        modifiers: tuple[str, ...],
        count: int | None,
        context: bool,
    ) -> InputContext | None:
        params = _api.input_params(context)
        return await self._acted(_api.click_body(action, x, y, modifiers, count), params)

    async def _acted(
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
        data = await self._input(body, timeout=timeout, params=params)
        return _input_context(data) if params else None

    async def move(self, x: int, y: int, *, context: bool = False) -> InputContext | None:
        """Move the pointer to ``(x, y)`` in this computer's screen space.

        Coordinates are in the computer's own :attr:`resolution`, which is a
        create-time choice — not a fixed 1280x800. Takes ``context`` as
        :meth:`click` does.
        """
        params = _api.input_params(context)
        return await self._acted(_api.pointer_body("move", x, y), params)

    async def click(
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
        ``await c.click(100, 200, "shift")`` to extend a selection.

        ``count=4`` presses the button four times (1 to 10), paced as a
        double-click is. A macOS computer ignores ``count`` and clicks once,
        without an error: use :meth:`double_click` or :meth:`triple_click`
        there. ``context=True`` returns the desktop's windows as they stand
        just after the click — see :class:`InputContext` — which saves listing
        them separately; without it this returns ``None``.
        """
        return await self._click("left_click", x, y, modifiers, count, context)

    async def right_click(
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
        return await self._click("right_click", x, y, modifiers, count, context)

    async def middle_click(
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
        return await self._click("middle_click", x, y, modifiers, count, context)

    async def double_click(
        self, x: int | None = None, y: int | None = None, *modifiers: str, context: bool = False
    ) -> InputContext | None:
        """Two clicks. Takes ``context`` as :meth:`click` does."""
        return await self._click("double_click", x, y, modifiers, None, context)

    async def triple_click(
        self, x: int | None = None, y: int | None = None, *modifiers: str, context: bool = False
    ) -> InputContext | None:
        """Three clicks, which is how most editors select a whole line.

        Takes ``context`` as :meth:`click` does.
        """
        return await self._click("triple_click", x, y, modifiers, None, context)

    async def drag(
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
        ``await c.drag(400, 300, from_x=100, from_y=200, modifiers=("shift",))`` to
        extend a selection. They are pressed before the pointer moves and
        released after the button. Give a tuple of key names: a single string
        such as ``"shift"`` is refused with ``ValueError``. Takes ``context``
        as :meth:`click` does.
        """
        params = _api.input_params(context)
        return await self._acted(_api.drag_body(from_x, from_y, to_x, to_y, modifiers), params)

    async def mouse_down(
        self, x: int | None = None, y: int | None = None, *, context: bool = False
    ) -> InputContext | None:
        """Press the left button and leave it down.

        Pair with :meth:`mouse_up`. Between the two the desktop is mid-gesture,
        so a call that raises in between leaves the button held — wrap them in
        ``try``/``finally`` if that matters. Takes ``context`` as :meth:`click`
        does.
        """
        params = _api.input_params(context)
        return await self._acted(_api.button_body("left_mouse_down", x, y), params)

    async def mouse_up(
        self, x: int | None = None, y: int | None = None, *, context: bool = False
    ) -> InputContext | None:
        """Release the left button. Takes ``context`` as :meth:`click` does."""
        params = _api.input_params(context)
        return await self._acted(_api.button_body("left_mouse_up", x, y), params)

    async def scroll(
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
        return await self._acted(_api.scroll_body(x, y, direction, amount, modifiers), params)

    @overload
    async def type(self, text: str, *, context: Literal[False] = ...) -> str | None: ...

    @overload
    async def type(self, text: str, *, context: Literal[True]) -> TypeResult: ...

    @overload
    async def type(self, text: str, *, context: bool) -> str | TypeResult | None: ...

    async def type(self, text: str, *, context: bool = False) -> str | TypeResult | None:
        """Type text as keystrokes, and say how it was typed.

        See :meth:`mandala_computer.Computer.type`.
        """
        params = _api.input_params(context)
        body = _api.type_body(text)
        timeout = None if body["text"].isascii() else UNICODE_TYPE_TIMEOUT
        data = await self._input(body, timeout=timeout, params=params)
        if params:
            return TypeResult(mechanism=_mechanism(data), context=_input_context(data))
        return _mechanism(data)

    async def paste(
        self, text: str, *, shift: bool = False, context: bool = False
    ) -> InputContext | None:
        """Put ``text`` on the desktop clipboard and press Ctrl+V.

        See :meth:`mandala_computer.Computer.paste`.
        """
        params = _api.input_params(context)
        return await self._acted(_api.paste_body(text, shift), params)

    async def key(self, *keys: str, context: bool = False) -> InputContext | None:
        """Press a chord, e.g. ``await key("ctrl", "c")``.

        Both this SDK's names and X11 keysyms are accepted, so the spellings a
        computer-use model produces — ``Page_Down``, ``BackSpace``, ``period`` —
        work without translation. An unknown key raises and names itself rather
        than being silently dropped from the chord. Takes ``context`` as
        :meth:`click` does.
        """
        params = _api.input_params(context)
        return await self._acted(_api.key_body(keys), params)

    async def hold_key(
        self, *keys: str, seconds: float, context: bool = False
    ) -> InputContext | None:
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
        return await self._acted(body, params, timeout=seconds + DEADLINE_SLACK)

    async def wait(self, seconds: float, *, context: bool = False) -> InputContext | None:
        """Pause, inside the platform, without holding this computer's monitor.

        Sleeping locally does the same thing for a script. This exists because a
        computer-use model emits ``wait`` as an action, and because it does not
        block the screenshot polls of anything else watching the desktop. Takes
        ``context`` as :meth:`click` does, read when the pause ends — the way to
        see what a slow action has opened by then.
        """
        params = _api.input_params(context)
        body = _api.wait_body(seconds)
        return await self._acted(body, params, timeout=seconds + DEADLINE_SLACK)

    async def input_batch(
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

            done = await c.input_batch(call.actions)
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
            data = await self._t.json_object(
                "POST", path, json=body, params=params, timeout=timeout
            )
        except APIError as exc:
            error = _input_batch_refusal(exc, where)
            if error is exc:
                raise
            raise error from None
        return _input_batch_outcome(data, len(body), where, asked)

    async def cursor_position(self) -> tuple[int, int] | None:
        """Where the pointer is, or ``None`` if nothing has placed it yet.

        This is where the *platform* last put the pointer. The virtual pointing
        device accepts coordinates and reports none back, so there is nothing to
        read from the guest: after a fresh boot, before anything has moved it,
        the honest answer is that nobody knows — hence ``None`` rather than a
        confident ``(0, 0)``.
        """
        return _cursor(await self._input(_api.cursor_body()))

    async def exec(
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

            await c.exec("nohup firefox-esr https://example.com >/dev/null 2>&1 &", desktop=True)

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
        return await self._exec(
            command,
            timeout,
            desktop=desktop,
            cwd=cwd,
            env=env,
            retain_output=retain_output,
        )

    async def _exec(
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
        response = await self._t.request(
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

    async def start_exec(
        self,
        command: str,
        *,
        desktop: bool = False,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> AsyncBackgroundCommand:
        """Start a command that outlives the request, and return a handle to it.

        For builds, installers, test suites and servers — anything slower than
        the request it would otherwise be waiting inside. Strictly better than
        backgrounding with ``&`` in :meth:`exec`, which throws away both the exit
        code and the output::

            job = await c.start_exec("apt-get install -y build-essential")
            while True:
                status = await job.poll()
                if status.output_unreadable:
                    raise RuntimeError("output was lost — this read consumed it")
                sys.stdout.buffer.write(status.stdout)
                if status.drained:
                    break
                if not status.more:
                    await asyncio.sleep(2)

        Bytes rather than :attr:`~mandala_computer.ExecStatus.stdout_text`, and
        the flag checked because the read is consuming — see
        :meth:`~mandala_computer.Computer.start_exec` for why both matter.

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
        data = await self._t.json_object(
            "POST",
            _api.computer_action(self.id, "exec"),
            json=_api.exec_body(command, 0, desktop, background=True, cwd=cwd, env=env),
        )
        _require_background_pid(data)
        return AsyncBackgroundCommand(self._t, self.id, data)

    def background_command(self, pid: int) -> AsyncBackgroundCommand:
        """A handle onto a command :meth:`start_exec` started earlier.

        For picking up a pid carried across a process boundary — a job id in a
        queue, a build started by the run before this one. Makes no request, so
        it does not verify the pid: the first :meth:`AsyncBackgroundCommand.poll`
        raises :class:`~mandala_computer.NotFoundError` if the daemon has no
        such handle.

        Existence is what is not verified. The pid itself still has to be a
        positive integer: ``True`` is an ``int`` subclass and would address
        ``exec/1``, and ``None`` would be a ``TypeError`` from ``int()`` rather
        than a sentence about the pid.
        """
        return AsyncBackgroundCommand(self._t, self.id, {"pid": _api.guest_pid(pid)})

    async def execution(self, execution_id: str) -> ExecutionMetadata:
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
        data = await self._t.json_object("GET", _api.execution(computer_id, identity))
        return decode_metadata(data, execution_id=identity, computer_id=computer_id)

    async def execution_output(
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
        data = await self._t.json_object(
            "GET", _api.execution_output(self.id, identity), params=params
        )
        return decode_output(data, execution_id=identity, **params)

    async def retain_execution_output(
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
        data = await self._t.bounded_json_object(
            "POST",
            _api.execution(computer_id, identity) + "/retained-output",
            json=options,
            max_bytes=8192,
            status=201,
            timeout=90.0,
        )
        return decode_result(data, computer_id=computer_id, execution_id=identity)

    async def result(self, result_id: str) -> RetainedResult:
        """Read finite retained metadata once, without guest I/O."""
        identity = _api.result_id(result_id)
        computer_id = self.id
        data = await self._t.bounded_json_object(
            "GET", _api.retained_result(computer_id, identity), max_bytes=8192
        )
        return decode_result(data, computer_id=computer_id, result_id=identity)

    async def result_output(
        self, result_id: str, *, stream: ResultStream, offset: int, limit: int = 65536
    ) -> ResultOutput:
        """Read one immutable byte page. EOF is for this retained prefix only.

        No implicit metadata read or shared cursor. Synchronous diagnostic is
        unavailable (409), never synthesized as empty successful output.
        """
        identity = _api.result_id(result_id)
        params = _api.result_output_params(stream, offset, limit)
        data, headers = await self._t.bounded_binary(
            "GET",
            _api.retained_result(self.id, identity) + "/output",
            params=params,
            max_bytes=params["limit"],
        )
        return decode_result_output(data, headers, result_id=identity, **params)

    async def results(self) -> RetainedResultListing:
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
        data = await self._t.bounded_json_object(
            "GET", _api.retained_results(self.id), max_bytes=_api.RETAINED_LISTING_MAX_BYTES
        )
        return decode_result_listing(data)

    async def artifacts(self) -> ArtifactListing:
        """This computer's published, unexpired artifacts, oldest first, with
        how full the computer's and the account's retained quotas are: the way
        to find artifact ids to delete with :meth:`delete_artifact` once a full
        quota refuses a publication.

        Scoped and complete as :meth:`results` is; artifacts in progress, just
        failed, or deleted or expired and awaiting cleanup are charged in
        :attr:`~mandala_computer.ArtifactListing.usage` but not listed, and
        usually clear as described there.
        """
        data = await self._t.bounded_json_object(
            "GET", _api.artifacts(self.id), max_bytes=_api.RETAINED_LISTING_MAX_BYTES
        )
        return decode_artifact_listing(data)

    async def delete_result(self, result_id: str) -> None:
        """Delete one retained version. Repeated deletion remains a 404 error."""
        path = _api.retained_result(self.id, result_id)
        await self._t.bounded_binary(
            "DELETE", path, max_bytes=0, status=204, media=None, exact_bytes=0
        )

    async def publish_artifact(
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
        data = await self._t.bounded_json_object(
            "POST", _api.artifacts(computer_id), json=body, max_bytes=4096, status=201, timeout=90.0
        )
        return verify_nomination(decode_artifact(data, computer_id=computer_id), body)

    async def artifact(self, artifact_id: str) -> Artifact:
        """Read one artifact's finite metadata without guest I/O."""
        identity = _api.artifact_id(artifact_id)
        computer_id = self.id
        data = await self._t.bounded_json_object(
            "GET", _api.artifact(computer_id, identity), max_bytes=4096
        )
        return decode_artifact(data, computer_id=computer_id, artifact_id=identity)

    async def download_artifact(self, artifact_id: str, *, max_bytes: int = 8388608) -> bytes:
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
        data = await self._t.bounded_json_object("GET", path, max_bytes=4096)
        artifact = decode_artifact(data, computer_id=computer_id, artifact_id=identity)
        if artifact.size > maximum:
            raise MandalaError(
                "artifact size exceeds the download max_bytes; no download was started"
            )
        content, _ = await self._t.bounded_binary(
            "GET",
            path + "/download",
            max_bytes=artifact.size,
            exact_bytes=artifact.size,
            timeout=90.0,
        )
        verified = verify_download(artifact, content)
        await asyncio.sleep(0)
        return verified

    async def delete_artifact(self, artifact_id: str) -> None:
        """Delete one artifact. Repeated deletion remains a 404 error."""
        path = _api.artifact(self.id, artifact_id)
        await self._t.bounded_binary(
            "DELETE", path, max_bytes=0, status=204, media=None, exact_bytes=0
        )

    async def open(self, url: str, *, timeout: int = 30) -> ExecResult:
        """Open a URL in the guest's browser, on the screen::

            await c.open("https://example.com")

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
        return _open_outcome(await self.exec(_api.open_url_command(url), timeout, desktop=True))

    # --- files ----------------------------------------------------------

    async def read_file(self, path: str, *, no_wake: bool = False) -> bytes:
        """Read one file out of the guest, as bytes.

        See :meth:`mandala_computer.Computer.read_file`.
        """
        try:
            return await self._t.binary(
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

    async def read_text_file(self, path: str, *, no_wake: bool = False) -> str:
        """:meth:`read_file`, decoded as UTF-8, for a file you know is text.

        See :meth:`mandala_computer.Computer.read_text_file`.
        """
        return (await self.read_file(path, no_wake=no_wake)).decode("utf-8", "replace")

    async def read_file_part(
        self,
        path: str,
        *,
        offset: int = 0,
        length: int | None = None,
        no_wake: bool = False,
    ) -> FilePart:
        """Read one window of a guest file, and where that window sits in it.

        See :meth:`mandala_computer.Computer.read_file_part`.
        """
        try:
            data, at, total, partial = await self._t.binary_part(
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

    async def download_file(
        self,
        path: str,
        dest: str | os.PathLike[str] | IO[bytes],
        *,
        part_size: int = FILE_PART_SIZE,
        no_wake: bool = False,
    ) -> int:
        """Fetch a whole guest file of any size, a window at a time.

        See :meth:`mandala_computer.Computer.download_file`.

        The writes are ordinary blocking writes, on this half as on the other.
        A part is in memory by the time one happens, so what it costs the event
        loop is a memcpy to the page cache rather than the transfer — and taking
        a filesystem dependency to move that off the loop would be a large
        answer to a small thing.
        """
        if part_size < 1:
            raise ValueError(f"part_size must be at least 1 byte, not {part_size}")
        first: FilePart | None
        try:
            first = await self.read_file_part(path, offset=0, length=part_size, no_wake=no_wake)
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
                asked, was = part.end, part.total
                part = await self.read_file_part(
                    path, offset=asked, length=part_size, no_wake=no_wake
                )
                _continues(path, asked, part, was)
        return written

    async def write_file(
        self, path: str, data: bytes | str, *, overwrite: bool = True, no_wake: bool = False
    ) -> int | None:
        """Write ``data`` to one file inside the guest, creating it if needed.

        See :meth:`mandala_computer.Computer.write_file`, including
        ``overwrite=False`` for a create-only write. Returns how many bytes the
        platform says it wrote, or ``None`` if it did not say.
        """
        body = _file_body(data)
        params = _api.upload_params(path, overwrite, no_wake)
        try:
            resp = await self._t.request(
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

    async def write_file_chunk(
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
            result = await self._t.json_object(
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

    async def file_upload(self, path: str, upload_id: str, *, no_wake: bool = False) -> FileUpload:
        """Read staged offset and completion, including after a lost reply."""
        params = _api.file_upload_params(path, upload_id, no_wake)
        try:
            result = await self._t.json_object(
                "GET", _api.file_uploads(self.id), params=params, timeout=FILE_TIMEOUT
            )
        except ConflictError as err:
            if no_wake and err.reason == "unavailable":
                raise _no_wake_refusal(err) from None
            raise
        return FileUpload.from_api(result, params["path"], params["upload_id"])

    async def cancel_file_upload(self, path: str, upload_id: str, *, no_wake: bool = False) -> None:
        """Remove staging and its receipt; never deletes the published destination."""
        params = _api.file_upload_params(path, upload_id, no_wake)
        try:
            await self._t.json_object(
                "DELETE", _api.file_uploads(self.id), params=params, timeout=FILE_TIMEOUT
            )
        except ConflictError as err:
            if no_wake and err.reason == "unavailable":
                raise _no_wake_refusal(err) from None
            raise

    async def upload_file(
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
        use UploadInterruptedError. The raised exception is tagged with upload_id;
        asyncio can replace cancellation exceptions across task boundaries,
        especially on Python 3.10. For guaranteed cancellation recovery, retain
        an ID and stage the first chunk with write_file_chunk before resuming here.
        On success call cancel_file_upload to remove the receipt.
        Staging consumes guest disk until cancelled; there is no automatic expiry.
        """
        identity = upload_id if upload_id is not None else uuid.uuid4().hex
        try:
            _api.file_upload_params(path, identity, no_wake)
            if type(size) is not int or not 0 <= size <= 2147483648:
                raise ValueError("File size must be between 0 and 2 GiB")
            progress = None
            if upload_id is not None:
                progress = await self.file_upload(path, identity, no_wake=no_wake)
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
                data = await read_chunk_async(source, offset, length)
                try:
                    progress = await self.write_file_chunk(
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
                    await asyncio.sleep(delay)
                    if reconcile_after_wait(busy, progress):
                        # The in-flight chunk can make the status read busy too.
                        while True:
                            try:
                                progress = await self.file_upload(path, identity, no_wake=no_wake)
                                break
                            except APIError as status_busy:
                                if missing_first_receipt(status_busy, progress):
                                    break  # the first chunk never landed: resend it
                                delay = status_busy_wait(status_busy, waits)
                                if delay is None:
                                    raise
                                waits += 1
                                await asyncio.sleep(delay)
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

    async def list_directory(self, path: str) -> GuestDirectory:
        """List one directory inside the guest: names, types and file sizes.

        See :meth:`mandala_computer.Computer.list_directory`.
        """
        data = await self._t.json_object(
            "GET", _api.files_list(self.id), params=_api.list_dir_params(path)
        )
        return GuestDirectory.from_api(data)

    # --- passive history ------------------------------------------------

    async def signals(self, since: str | None = None, *, limit: int | None = None) -> SignalPage:
        """Read the passive platform signals for this computer.

        See :meth:`mandala_computer.Computer.signals`.
        """
        data = await self._t.json_object(
            "GET",
            _api.computer_action(self.id, "signals"),
            params=_api.signals_params(since, limit),
        )
        return SignalPage.from_api(data)

    async def activities(self, cursor: str | None = None, *, changes: bool = False) -> ActivityPage:
        """Read this computer's API activity history, newest first.

        See :meth:`mandala_computer.Computer.activities`.
        """
        data = await self._t.json_object(
            "GET", _api.activities(self.id), params=_api.activities_params(cursor, changes)
        )
        return ActivityPage.from_api(data)

    async def activity(self, activity_id: str) -> Activity:
        """One retained API activity.

        See :meth:`mandala_computer.Computer.activity`.
        """
        data = await self._t.json_object("GET", _api.activity(self.id, activity_id))
        return Activity.from_api(data)

    async def activity_results(self, activity_id: str) -> ActivityResults:
        """The retained results and artifacts one activity links to.

        See :meth:`mandala_computer.Computer.activity_results`.
        """
        data = await self._t.json_object("GET", f"{_api.activity(self.id, activity_id)}/results")
        return ActivityResults.from_api(data)

    # --- windows --------------------------------------------------------

    async def windows(self, *, include_all: bool = False) -> list[Window]:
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
        data = await self._t.json_object(
            "GET",
            _api.computer_action(self.id, "windows"),
            params=_api.windows_params(include_all),
        )
        return _windows_from_response(data)

    async def window_action(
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
            data = await self._t.json_object(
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

    async def clipboard(self) -> str:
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
        data = await self._t.json_object("GET", _api.computer_action(self.id, "clipboard"))
        return _clipboard_text(data)

    async def set_clipboard(self, text: str) -> None:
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
            await self._t.json_object(
                "PUT",
                _api.computer_action(self.id, "clipboard"),
                json=_api.clipboard_body(text),
            )
        except APIError as exc:
            _mark_busy_resendable(exc)
            raise

    # --- snapshots ------------------------------------------------------

    async def snapshot(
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

            snap = await c.snapshot(name="before-upgrade", wait=False)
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
        whether or not ``wait`` is going to use them.
        """
        check_wait_args(timeout, poll)
        data = await self._t.json_object(
            "POST",
            _api.computer_action(self.id, "snapshots"),
            json=_api.snapshot_body(memory, name),
        )
        # Before decoding, which refuses a row with no id in its own words.
        if not isinstance(data.get("id"), str) or not data.get("id"):
            raise MandalaError(capture_accepted_without_id())
        snap = Snapshot.from_api(data)
        # A row that is not `capturing` is a stored snapshot, and there is
        # nothing to wait for — which is what a platform predating OPL-4562
        # answers, having done the whole capture inside the request.
        # BEFORE the `wait=False` return, for the reason the sync half gives:
        # the id is the whole content of a placeholder, and returning one
        # without it strands a running capture (Codex review, OPL-4568).
        if not wait or snap.state != CAPTURING:
            return snap
        return await self._await_capture(snap.id, timeout, poll)

    async def _await_capture(self, snapshot_id: str, timeout: float, poll: float) -> Snapshot:
        """Poll the account's snapshots until this capture lands, fails, or runs out.

        The listing rather than a per-capture route, because there is no
        per-capture route: ``GET /snapshots`` is where a capture in flight is
        visible.
        """
        deadline = time.monotonic() + timeout
        # See the sync half: whether any poll ever answered about this id is
        # what decides between the two timeout messages.
        seen = False
        short = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    capture_timed_out(snapshot_id, timeout, short=short and not seen)
                )
            try:
                rows, incomplete = await self._t.listing(_api.SNAPSHOTS, timeout_cap=remaining)
            except MandalaError as err:
                # A hypervisor briefly out of reach during a capture is ordinary,
                # and is what this loop is for (OPL-3724).
                await asyncio.sleep(_ride_out(err, deadline, poll))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        capture_timed_out(snapshot_id, timeout, short=short and not seen)
                    ) from err
                continue
            # See the sync half: absent from an answer that was short is the one
            # reading `_captured` must not make. A matching unreachable stub
            # also leaves this capture unresolved; only informative rows count.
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
            await asyncio.sleep(min(poll, remaining))

    async def snapshots(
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
        data, incomplete = await self._t.listing(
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

    async def snapshot_holdings(self) -> SnapshotHoldings:
        """How many snapshots this computer has, what they weigh, and their
        fingerprint.

        Not a listing — that is :meth:`snapshots`, and the two routes answer
        different shapes deliberately. Read this before an irreversible delete:
        the fingerprint is the only interlock on a purge, and it is not
        something a caller can compute from a listing. See :meth:`delete`.
        """
        data = await self._t.json_object("GET", _api.computer_action(self.id, "snapshots"))
        return SnapshotHoldings.from_api(data)

    async def schedule(self) -> Schedule:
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
        return Schedule.from_api(await self._t.json_object("GET", path), f"GET {path}")

    async def set_schedule(
        self,
        *,
        enabled: bool,
        hour: int | None = None,
        minute: int | None = None,
        tz: str | None = None,
    ) -> Schedule:
        """Set the automatic daily snapshot window, in the given IANA timezone.

        ``hour``, ``minute`` or ``tz`` left out (``None``) keeps the current
        schedule's value, read first from the computer record (without
        refreshing this handle, so a create's :attr:`start_error` survives);
        04:00 UTC only for a computer with no schedule. Returns the stored
        :class:`~mandala_computer.Schedule`, and an answer that is not a whole
        schedule raises :class:`~mandala_computer.MandalaError`, leaving
        :attr:`snapshot_schedule` as it was.
        See :meth:`mandala_computer.Computer.set_schedule`.

        A macOS computer has no snapshot schedule: this raises a
        :class:`~mandala_computer.ConflictError` whose ``reason`` is
        ``unsupported_on_macos``, which never clears. Take its snapshots with
        :meth:`snapshot` while it is stopped.
        """
        if hour is None or minute is None or tz is None:
            _api.check_schedule_args(enabled=enabled, hour=hour, minute=minute, tz=tz)
            # The record, not GET .../schedule: see _schedule_window.
            record = _api.computer_payload(await self._t.json_object("GET", _api.computer(self.id)))
            hour, minute, tz = _schedule_window(record.get("snapshot_schedule"), hour, minute, tz)
        path = _api.computer_action(self.id, "schedule")
        body = _api.schedule_body(enabled=enabled, hour=hour, minute=minute, tz=tz)
        answer = await self._t.json_object("PUT", path, json=body)
        stored = Schedule.from_api(answer, f"PUT {path}")
        self._data["snapshot_schedule"] = dict(stored.raw)
        return stored

    async def clear_schedule(self) -> Schedule:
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
        answer = await self._t.json_object("DELETE", path)
        self._data["snapshot_schedule"] = None
        return Schedule.from_api(answer, f"DELETE {path}")

    # --- the agent loop -------------------------------------------------

    async def agent_stream(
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
    ) -> AsyncIterator[AgentEvent]:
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

            async for event in c.agent_stream("Turn on dark mode", model_key=key):
                match event:
                    case mc.AgentStepEvent(step):
                        print(f"{step.n}. {step.detail}")
                    case mc.AgentDone(result):
                        print(result.text)

        Every step spends your rate budget as well — the same budget your own
        calls draw on, at the same price, because a click through here costs
        what a click plus a screenshot costs anywhere. A run that exhausts it
        stops where it is and ends ``rate_limited`` rather than failing.

        Events this SDK does not model are skipped rather than raised on. A bare
        ``break`` does not close an async iterator. To stop a run early, wrap
        this iterator in :func:`contextlib.aclosing`; leaving that context awaits
        cleanup of the HTTP stream before continuing.
        """
        headers = _model_key_headers(
            model_key, self._t.client_headers if model_key is None else None
        )
        steps = 0
        async with aclosing(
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
                async for frame in frames:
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

    async def agent(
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

            result = await c.agent("Open the settings and turn on dark mode.", model_key=key)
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
            async for event in self.agent_stream(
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
            # The sync twin carries the reasoning: the SSE reader stops after
            # a terminal chunk, and a dropped connection after a result must
            # not discard it.
            if result is None and failure is None:
                raise
        return _agent_outcome(
            result,
            failure,
            steps_seen=steps,
            funded=model_key is None,
            base_url=self._t.base_url,
        )

    async def agent_once(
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
            data = await self._t.json_object(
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

    async def start_agent_run(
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

            run = await c.start_agent_run("Rename every screenshot on the desktop.")
            run = await client.agent_runs.wait(run)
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
            data = await self._t.json_object(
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
    ) -> AsyncEventStream:
        """What this computer is doing, as an async iterator.

        The stream exists so that an agent stops paying for a screenshot to
        find out that nothing has happened. Windows opening, closing and taking
        focus; the clipboard changing hands; a background command exiting; the
        desktop becoming ready; every power transition::

            async for ev in c.events():
                if ev.type == "process.exited" and ev.pid == job.pid:
                    break

        **It reconnects, and it keeps your place.** Every event carries an
        opaque cursor, and the position after the last event you actually
        CONSUMED is what a reconnect resumes from — so a socket that drops
        mid-loop does not lose the ``process.exited`` you were waiting for.
        Where the host can no longer replay that far you are handed a ``gap``
        event instead of silence: not an error and not swallowed, because it is
        the signal to reconcile against :meth:`windows` or
        :meth:`~mandala_computer.AsyncBackgroundCommand.poll` rather than to
        assume nothing happened.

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

            async with c.events(watch="/home/user/out") as stream:
                async for ev in stream:
                    if ev.type == "file.changed" and ev.path:
                        print(ev.kind, ev.path)

        Arming is not instant, and it is asynchronous in a way that makes
        silence ambiguous: until a tree is armed, "nothing has changed" and "not
        watching yet" look the same, and inotify reports changes rather than
        state, so whatever happened in that window is never reported.
        :attr:`~mandala_computer.AsyncEventStream.watching` is where that answer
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

        Not a coroutine, because it makes no request: the socket is opened by
        the first step of the iteration, which is where an ``await`` belongs.
        The options are :meth:`Computer.events`'s, meaning for meaning.
        """
        return AsyncEventStream(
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

    async def wait_for(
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

            await c.wait_for("computer.ready")              # after a create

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
        impossible: MandalaError | None = None

        def hello_hook(hello: Hello) -> None:
            nonlocal impossible
            # Theirs first, for the reason the sync half gives.
            if on_connect is not None:
                on_connect(hello)
            impossible = unreachable_types(self.id, wanted, hello.events, nominated=nominated)
            if impossible is not None:
                # The non-awaiting stop: this runs inside the stream's own
                # machinery, which is not a place that can await a closing
                # handshake. The iteration's cleanup does the socket.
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
        try:
            async for ev in stream:
                if answers_wait(ev, wanted):
                    return ev
                if ev.type == "capabilities" and ev.events is not None:
                    impossible = unreachable_types(self.id, wanted, ev.events, nominated=nominated)
                    if impossible is not None:
                        break
        finally:
            await stream.aclose()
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

    async def _key_expires(self, timeout_cap: float | None = None) -> bool:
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
                data = await self._t.json_object("GET", _api.WHOAMI, timeout_cap=timeout_cap)
            except MandalaError:
                return False
            self._key_expiry = _api.key_expires(data)
        return self._key_expiry

    async def _events_url(self, timeout_cap: float | None = None) -> SocketTarget:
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
            await self._refresh(timeout_cap=timeout_cap)
        except MandalaError as err:
            # A read that will answer the same way forever ends the stream
            # rather than being retried behind it. Without this a deleted
            # computer or a revoked key is a reconnect loop with no
            # `max_retries` to stop it — the default is to never give up.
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
            if await self._key_expires(left):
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


class AsyncBackgroundCommand(BackgroundCommandFields):
    """A command running inside a guest, outliving the request that started it.

    Obtain one from :meth:`AsyncComputer.start_exec`, or rebuild one around a pid you
    already have with :meth:`AsyncComputer.background_command`.

    Reads are consuming — see :class:`~mandala_computer.ExecStatus` — so one
    handle per command, polled in one place. Two pollers on one pid split the
    output between them and neither sees all of it.
    """

    def __init__(
        self, transport: AsyncTransport, computer_id: str, data: Mapping[str, Any]
    ) -> None:
        self._t = transport
        self._computer_id = computer_id
        self._data = dict(data)

    async def poll(self) -> ExecStatus:
        """Read what it has printed since the last poll, and whether it is done.

        Each call advances the daemon's cursor, so what comes back is only the
        new bytes and dropping them drops them for good. Poll again immediately
        while :attr:`~mandala_computer.ExecStatus.more` is set; there is output
        waiting, and sleeping on it only makes the next read bigger.
        """
        data = await self._t.json_object("GET", _api.exec_handle(self._computer_id, self.pid))
        return ExecStatus.from_api(data)

    async def kill(self) -> ExecStatus:
        """Stop it, and everything it started.

        Answers with its final state, including whatever it printed that had not
        been read — so this is a way to end a command and collect its tail in
        one call, not only a way to abandon one.
        """
        data = await self._t.json_object("DELETE", _api.exec_handle(self._computer_id, self.pid))
        return ExecStatus.from_api(data)
