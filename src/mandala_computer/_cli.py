"""The ``mandala-py`` command — a computer's shell and files from your own
terminal, and the account's webhooks.

Named ``mandala-py`` rather than ``mandala`` since OPL-4985. The npm package
``mandala-computer`` installs the full ``mandala`` CLI — every command below
plus ``login``, ``computers``, ``snapshots``, ``templates`` and a manifest —
and while both packages installed a ``mandala``, whichever came first on PATH
won and the other's docs described a command that was not there.
This one stays for a machine with Python and no Node; the commands and their
behaviour are unchanged, only the name.

Two subcommands address a computer by name or id:

``mandala-py terminal <computer>``
    An interactive shell in the guest, over the platform's terminal websocket —
    a PTY the platform keeps alive server-side. Disconnecting detaches the
    session rather than ending it; running the same command reattaches and
    replays the last 128 KiB of its output. ``--session`` names one of several.

``mandala-py scp <src> <dst>``
    Copy one file in or out, ``scp``-style: the side spelled
    ``<computer>:/path`` is the guest. Rides the files API, so it needs no
    shell in the guest at all. A download is paged, so a file larger than the
    64 MiB one request moves copies like any other; an upload is one request,
    and one over the limit is refused before it is read.
    ``--no-overwrite`` makes an upload create-only: a guest path that is
    already taken is refused and nothing is written.

``mandala-py webhooks <list|create|get|update|delete|rotate|test|deliveries>``
    The account's webhook subscriptions — the CRUD only. The CLI does not
    receive webhooks; a receiver is a server, and :func:`mandala_computer.verify`
    is what it calls. ``create`` and ``rotate`` print the secret ONCE.

``mandala-py secrets <list|get|set|rm>``
    The account's secret store. ``set NAME`` reads the value from stdin, or
    prompts for it without echo — never from the command line, where it would
    land in shell history and ``ps`` — and creates the secret or replaces its
    value; a NAME that looks like a value typed in its place is refused, with
    nothing sent, unless ``--no-value-check``. ``get`` reads one secret's
    metadata by name or id. No command ever prints a value: the platform
    returns none.

``mandala-py whoami`` / ``mandala-py api-keys <list|create|revoke>``
    Who the credential is, and the holder's own API keys. The ``api-keys``
    verbs need the calling key to be allowed to manage keys, which only a
    dashboard session turns on (the key's menu → Allow managing keys); without
    it the platform's own sentence is printed, and it says exactly that.
    ``create`` prints the new key ONCE.

``mandala-py workspaces <list|get|members|create|rename|rm|use|current>``
    The account's workspaces: their ids (what ``secrets --workspace`` and
    ``api-keys create --workspace`` take) and the account's accepted members,
    including their sign-in suspension and waiting-for-seat states.
    ``get`` and ``members`` take a name or an id. ``members`` needs an
    account-wide key; a key confined to a workspace is refused, since the list
    is the whole account's. ``create``, ``rename`` and
    ``rm`` need an owner's account-wide key; ``rename`` and ``rm`` take a name
    or an id. ``rm`` does nothing without ``--yes``, because deleting a
    workspace revokes every API key confined to it and deletes the webhook
    subscriptions confined to it, with their delivery records (it must hold no
    computers or active secrets).
    ``use`` saves a default workspace for a saved profile, in
    ``~/.mandala/defaults.json``, which ``secrets`` and ``api-keys create`` use
    when ``--workspace`` is not given (``use --clear`` removes it); ``current``
    says which workspace applies and why.

``mandala-py operations <list|get|wait>``
    The lifecycle operations this key's calls started, as ``mandala operations``
    reads them: ``list`` newest first (``--computer`` takes a name or an id),
    ``get`` one, and ``wait`` until one succeeds (exit 0) or fails (exit 1,
    ``operation_failed``). Succeeded is not a booted desktop.

``mandala-py move <computer> --ram-mb N [--cpu N] [--disk-gb N] [--wait]`` / ``mandala-py moves list``
    Move a stopped computer to another host in its region that can run a size
    its own host cannot — the step the platform offers when a resize is refused
    with ``move_required`` — and list the moves still running or finished in
    the last day. A top-level verb, as ``terminal`` and ``scp`` are: this
    command has no ``computers`` group. With ``--wait`` it exits 0 only when
    the move is ``done``.

``mandala-py move <computer> --workspace ID|unassigned``
    Change a computer's workspace using a member or owner's account-wide
    credential. The destination is required; a saved default is never used.
    The computer must be stopped, without a saved session, snapshots, secret
    bindings or proxy credentials. Refusals require explicit action; this
    command performs no cleanup. Host sizing, wait and idempotency options
    cannot be combined with this mode.

``mandala-py logout [--profile NAME]``
    Forget a profile saved in ``~/.mandala/credentials.json`` by
    ``mandala login``. The key it held stays valid until it is revoked. With no
    profile saved at all it says so and exits 0.

``mandala-py ssh <computer> [ssh-args…]``
    Real OpenSSH, through the platform's SSH gateway, with the gateway's host
    key pinned. ``--setup`` registers a public key and switches SSH on;
    ``ssh-key``, ``ssh-access`` and ``ssh-config`` manage the pieces. It never
    falls back to ``terminal``: a computer SSH cannot reach is an error that
    says what to do.

Authentication is the SDK's: ``MANDALA_API_KEY`` (and optionally
``MANDALA_BASE_URL``) in the environment.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import queue
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING, Any, NoReturn

import httpx

from . import _api, _credentials, _openssh, _schedules
from ._api import _JS_TRIM, looks_windows_guest_path
from ._client import FILE_SIZE_LIMIT, _retry_after, error_for_status
from ._computer import Computer
from ._credentials import CredentialError
from ._defaults import (
    DEFAULTS_PATH,
    DefaultsError,
    WorkspaceDefault,
    read_defaults,
    remove_workspace_default,
    save_workspace_default,
    saved_profile,
    workspace_default,
)
from ._exceptions import (
    APIError,
    AuthenticationError,
    ComputerNotRunningError,
    ConflictError,
    ConnectionError,
    ConnectionInterruptedError,
    CreateOnlyConflictError,
    FileExistsError,
    FileTooLargeError,
    GatewayTimeoutError,
    InsufficientBalanceError,
    MandalaError,
    MethodNotAllowedError,
    MoveRequiredError,
    NotFoundError,
    OperationFailedError,
    OriginResponseError,
    OriginTLSError,
    OriginUnreachableError,
    PermissionDeniedError,
    PlanLimitError,
    RangeNotSatisfiableError,
    RateLimitError,
    TimeoutError,
    UnavailableError,
)
from ._models import (
    AccountClosure,
    ApiKey,
    BrowserProxyArgs,
    EgressProxyArgs,
    GuestTokenSetting,
    GuestTokenSettingChange,
    Listing,
    Move,
    Operation,
    Secret,
    SshAccess,
    SshKey,
    Webhook,
    WebhookDelivery,
    Whoami,
    Workspace,
    WorkspaceMember,
)
from ._resources import OPERATION_WAIT_POLL, OPERATION_WAIT_TIMEOUT, _named_secret
from ._schedules import AgentSchedule
from ._socket_auth import TEXT_PROTOCOL, redact, redact_value, redacting_logger, socket_offer

if TYPE_CHECKING:
    from websockets.sync.client import ClientConnection

    from mandala_computer import Client

#: This command's name, in usage lines and in every message that tells a person
#: what to run next. ``mandala`` is the npm CLI's; see the module docstring.
PROG = "mandala-py"

#: The most one resumable upload carries: ``scp`` past 64 MiB.
UPLOAD_SIZE_LIMIT = 2 * 1024 * 1024 * 1024

# The whole guest-side scrollback is smaller than this; anything bigger in one
# frame is not the terminal protocol.
_MAX_FRAME = 1 << 22

# Captured once so path parsing and platform guards can be tested without
# mutating the process-wide ``os`` module.
LOCAL_WINDOWS = os.name == "nt"


#: The environment variables whose values are credentials: masked in
#: everything this CLI prints, as ``mandala`` masks them.
_KEY_VARIABLES = ("MANDALA_API_KEY", "MANDALA_MODEL_KEY")

#: The keys :func:`main` masks in everything it prints, longest first: those
#: the environment holds, registered before the command line is parsed, and
#: the key a command sends, registered when its client is built (OPL-7062).
_MASK: list[str] = []


def _env_keys() -> list[str]:
    return [os.environ.get(name, "") for name in _KEY_VARIABLES]


def _saved_keys() -> list[str]:
    """Every key the credential store holds, or none when it cannot be read.

    Read by :func:`_mask_saved` only when a failure is about to be reported,
    never for ``--help`` or a command that needs no store, and before the
    command line is known to name a profile. A store that cannot be read is
    the command's to report, if it needs one.
    """
    try:
        if not _credentials._supported():
            return []
        profiles = _credentials._parse_store(_credentials._read_store())["profiles"]
    except (CredentialError, OSError, ValueError, KeyError, TypeError):
        return []
    return [str(entry["api_key"]) for entry in profiles.values() if entry.get("api_key")]


def _mask_saved() -> None:
    """Add every saved profile's key to :data:`_MASK`, before a failure is
    reported: a usage error or a refusal raised before any client exists may
    repeat the key of a profile, as one typed where a value belongs."""
    _mask(_saved_keys())


def _mask(keys: Sequence[str]) -> None:
    """Add *keys*, each as given, trimmed as the credential resolver trims
    it (a byte order mark included), and as ``repr`` spells it (argparse
    quotes a value it refuses that way), to :data:`_MASK`."""
    forms = {k for key in keys for k in (key, key.strip(), _credentials._trim(key)) if k}
    found = {*_MASK, *forms, *(repr(k)[1:-1] for k in forms)}
    _MASK[:] = sorted(found, key=len, reverse=True)


def _redacted(value: Any, keys: Sequence[str]) -> Any:
    """``value`` with every key in *keys* masked, in each string it holds,
    a mapping's keys included."""
    if isinstance(value, str):
        for key in keys:
            value = value.replace(key, "[REDACTED]")
        return value
    if isinstance(value, Mapping):
        return {_redacted(k, keys): _redacted(v, keys) for k, v in value.items()}
    if isinstance(value, list):
        return [_redacted(v, keys) for v in value]
    return value


class _Masked:
    """A text stream that masks :data:`_MASK` in everything written to it.

    :func:`main` puts one over stdout and stderr, so no line this CLI prints —
    a usage error, a refusal, the platform's error text, or a name in a
    response — can repeat a key (OPL-7062). Everything else, the file
    descriptor and the binary buffer included, is the stream's own.
    """

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def write(self, text: str) -> int:
        self._stream.write(_redacted(text, _MASK) if _MASK and isinstance(text, str) else text)
        return len(text)

    def writelines(self, lines: Iterable[str]) -> None:
        for line in lines:
            self.write(line)

    @property
    def unmasked(self) -> Any:
        """The stream beneath, for a JSON document masked before it was
        encoded: masked again as text, a short key could match a number."""
        return self._stream

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def _unmasked(stream: Any) -> Any:
    """*stream* without the :class:`_Masked` over it, if it has one."""
    return stream.unmasked if isinstance(stream, _Masked) else stream


class _Failure(SystemExit):
    """A refusal of this CLI's own, carrying the ``error.code`` word ``--json`` reports.

    A ``SystemExit`` still, so everything that already exits on one — a test,
    a thread that ends the session — reads it exactly as before.

    ``message`` is what ``--json`` reports; ``shown``, when given, is the same
    sentence with each value from a response escaped, which is what the exit
    prints to a terminal. See :func:`_die`.
    """

    def __init__(
        self,
        message: str,
        reason: str,
        shown: str | None = None,
        ids: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(f"{PROG}: {message if shown is None else shown}")
        self.message = message
        self.reason = reason
        #: Ids ``--json`` reports beside ``code`` and ``message``, such as the
        #: ``upload_id`` of a refused resumable upload whose staging remains.
        self.ids = dict(ids or {})


#: How a message spells a value from a response: ``str`` for ``--json``'s
#: ``message``, or :func:`_shown` for the line printed to a terminal.
_Spell = Callable[[object], str]


def _shown(value: object) -> str:
    """``value`` as a terminal line quotes it: the keys in :data:`_MASK`
    masked, then escaped with :func:`_printable`. Masked here as well as over
    the streams: some lines go straight to the terminal (OPL-7062)."""
    return _printable(_redacted(str(value), _MASK))


def _die(
    message: str | Callable[[_Spell], str],
    code: str = "failed",
    ids: Mapping[str, str] | None = None,
) -> NoReturn:
    """Refuse with ``message``, under the ``--json`` ``error.code`` ``code``.

    A message that quotes a value from a response (a computer's name, a
    secret's id, the platform's error text) is given as a function of how to
    spell one. The terminal line spells each value with :func:`_shown`, so a
    name holding a newline, an escape sequence or a right-to-left override
    cannot forge a line or drive the terminal, while the message's own
    newlines (a listing of computers) stay real ones. ``--json`` reports the
    values as they are, as it reports every other answer: JSON escapes them.
    """
    if callable(message):
        raise _Failure(message(str), code, message(_shown), ids)
    raise _Failure(message, code, ids=ids)


#: The ``error.code`` an SDK failure is reported under with ``--json``: one
#: snake_case word naming the KIND of failure, the same words the ``mandala``
#: CLI uses. Never a class name — those differ between the two SDKs. Most
#: specific first: every conflict is a ``ConflictError``.
_API_CODES: tuple[tuple[type[APIError], str], ...] = (
    (FileExistsError, "exists"),
    (CreateOnlyConflictError, "conflict"),
    (MoveRequiredError, "move_required"),
    (ComputerNotRunningError, "not_running"),
    (ConflictError, "conflict"),
    (AuthenticationError, "unauthenticated"),
    (InsufficientBalanceError, "insufficient_balance"),
    (PlanLimitError, "plan_limit"),
    (PermissionDeniedError, "permission_denied"),
    (NotFoundError, "not_found"),
    (MethodNotAllowedError, "method_not_allowed"),
    (FileTooLargeError, "too_large"),
    (RangeNotSatisfiableError, "range_not_satisfiable"),
    (RateLimitError, "rate_limited"),
    (UnavailableError, "unavailable"),
    (GatewayTimeoutError, "gateway_timeout"),
    (OriginUnreachableError, "origin_unreachable"),
    (OriginTLSError, "origin_tls"),
    (OriginResponseError, "origin_error"),
)


def _with_ids(info: dict[str, Any], err: BaseException) -> dict[str, Any]:
    """``info`` with each id the failure carries that is not ``None``."""
    ids = {
        "request_id": getattr(err, "request_id", None),
        "idempotency_key": getattr(err, "idempotency_key", None),
        "operation_id": getattr(err, "operation_id", None),
        # A resumable upload's id: what resuming it, or removing its staging,
        # names (``scp --upload-id``).
        "upload_id": getattr(err, "upload_id", None),
    }
    info.update({key: value for key, value in ids.items() if value is not None})
    return info


def _recovery_line(err: BaseException, resendable: bool = False) -> str | None:
    """The text-mode line naming the ids a failure carries, or ``None``.

    Read from :func:`_with_ids`, so text and ``--json`` name the same ids.
    What a person needs to find out how a call whose answer was lost ended.
    Each value is escaped with :func:`_printable`: a request id is a response
    header, and an operation id comes from the response body.

    A key with no operation id is followed by the command that finds the
    operation it started, and, when the command that failed takes
    ``--idempotency-key`` (``resendable``), by the resend under it, as
    ``mandala`` says both.
    """
    ids = _with_ids({}, err)
    parts = [
        f"{label} {_printable(str(ids[key]))}"
        for key, label in (
            ("operation_id", "operation"),
            ("idempotency_key", "idempotency key"),
            ("upload_id", "upload id"),
            ("request_id", "request id"),
        )
        if key in ids
    ]
    if not parts:
        return None
    line = f"{PROG}: {'; '.join(parts)}"
    if "upload_id" in ids:
        line += (
            f" (resume it by sending the same scp again with --upload-id "
            f"{_printable(str(ids['upload_id']))} and the unchanged file)"
        )
    if "idempotency_key" in ids and "operation_id" not in ids:
        # The two commands are for pasting into a shell, and the key may be the
        # caller's own --idempotency-key: any printable ASCII but a space. So it
        # is shell-quoted (a `;` or `$` in it would otherwise start a second
        # command or expand), and one starting with `-` is joined with `=`,
        # since argparse reads a separate `-abc` as an option and refuses it.
        # The dash test is on the key itself: a quoted one starts with `'`,
        # yet the shell strips the quotes and argparse still sees the `-`.
        # A key of the SDK's own (hex) prints exactly as `mandala` prints it.
        raw = _printable(str(ids["idempotency_key"]))
        key = shlex.quote(raw)
        flag = f"--idempotency-key={key}" if raw.startswith("-") else f"--idempotency-key {key}"
        line += f" (find its operation with: {PROG} operations list {flag}"
        if resendable:
            line += (
                f"; or send the same command again with {flag}, "
                "which the platform does not carry out twice"
            )
        line += ")"
    return line


def _key_option(parser: argparse.ArgumentParser) -> None:
    """``--idempotency-key KEY`` on a command whose call is keyed: sent instead
    of a key of the command's own, so a command whose answer was lost, and
    whose error named its key, can be sent again under it and not be carried
    out twice."""
    parser.add_argument(
        "--idempotency-key",
        metavar="KEY",
        help="send this Idempotency-Key instead of a fresh one (1 to 255 printable "
        "ASCII characters, no space): the key a failed attempt named, to send it "
        "again without it being carried out twice",
    )
    parser.set_defaults(resendable=True)


def _sent_key(args: argparse.Namespace) -> str | None:
    """The ``--idempotency-key`` given, checked as ``mandala`` checks it,
    before any request; ``None`` when none was."""
    key: str | None = args.idempotency_key
    if key is None:
        return None
    try:
        return _api.idempotency_key(key, "--idempotency-key")
    except ValueError as e:
        _die(str(e), "invalid_arguments")


def _error_info(err: BaseException) -> dict[str, Any]:
    """The ``error`` object ``--json`` prints for a failure: ``code`` and
    ``message`` always; the HTTP ``status``, the platform's ``reason`` word and
    its own ``code`` (as ``api_code``) when there are any, and the
    ``request_id``, ``idempotency_key`` and ``operation_id`` a failure carries,
    which are what finding out how a call ended needs.

    ``code`` stays this CLI's word for the kind of failure, as ``mandala``
    keeps it; ``api_code`` is the platform's, beside it, because two refusals
    of one kind can want different fixes — a public URL label that is taken
    and a computer at its plan's limit are both a ``conflict`` — and a script
    should not have to read the sentence to tell them apart (OPL-5974)."""
    if isinstance(err, _Failure):
        return {"code": err.reason, "message": err.message, **err.ids}
    if isinstance(err, APIError):
        code = next((word for cls, word in _API_CODES if isinstance(err, cls)), "api_error")
        info: dict[str, Any] = {"code": code, "message": str(err), "status": err.status}
        if err.reason is not None:
            info["reason"] = err.reason
        if err.code is not None:
            info["api_code"] = err.code
        # How long the platform asked for before another attempt, from its
        # Retry-After, in milliseconds as ``mandala`` reports it: the one
        # number a script retrying a 429 or a 503 needs (OPL-6080).
        after = _retry_after_ms(err)
        if after is not None:
            info["retry_after_ms"] = after
        return _with_ids(info, err)
    if isinstance(err, ConnectionInterruptedError):
        return _with_ids({"code": "connection_interrupted", "message": str(err)}, err)
    if isinstance(err, ConnectionError):
        return _with_ids({"code": "connection_failed", "message": str(err)}, err)
    if isinstance(err, TimeoutError):
        return _with_ids({"code": "timeout", "message": str(err)}, err)
    # Before the branch below: the operation's own code (``start_failed``) is
    # not this CLI's error vocabulary, and is kept as a detail, as ``mandala``
    # keeps it.
    if isinstance(err, OperationFailedError):
        return {
            "code": "operation_failed",
            "message": str(err),
            "details": {"operation": dict(err.operation.raw)},
        }
    # A local credential refusal names its own stage (``missing_credentials``,
    # ``invalid_json``), as ``mandala`` names it, rather than the bare
    # ``failed`` of the branch below.
    if isinstance(err, CredentialError):
        return {"code": err.rule, "message": str(err)}
    if isinstance(err, MandalaError):
        return _with_ids({"code": "failed", "message": str(err)}, err)
    if isinstance(err, ValueError):
        # A resumable upload refused part way (its source changed under it)
        # still names the upload whose staging is on the guest.
        return _with_ids({"code": "invalid_arguments", "message": str(err)}, err)
    if isinstance(err, OSError):
        info = {"code": "io_error", "message": str(err)}
        if err.errno is not None:
            import errno

            info["details"] = {"errno": errno.errorcode.get(err.errno, str(err.errno))}
        return info
    return {"code": "failed", "message": str(err)}


#: The most ``retry_after_ms`` reports, as ``mandala`` caps it: about 24.8 days.
_RETRY_AFTER_MS_MAX = 2**31 - 1


def _retry_after_ms(err: APIError) -> int | None:
    """``err.retry_after`` in whole milliseconds, or ``None`` when none was sent.

    Capped, so a header of hundreds of digits (finite as seconds, infinite as
    milliseconds) cannot overflow the conversion inside the error report."""
    after = err.retry_after
    if after is None or not math.isfinite(after) or after < 0:
        return None
    if after >= _RETRY_AFTER_MS_MAX / 1000:
        return _RETRY_AFTER_MS_MAX
    return min(math.ceil(after * 1000), _RETRY_AFTER_MS_MAX)


def _retry_after_text(ms: int) -> str:
    """A Retry-After as a person reads it: ``12s``, ``2m 5s``, ``1h 30m``."""
    seconds = -(-ms // 1000)
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m {seconds % 60}s" if seconds % 60 else f"{minutes}m"
    hours = minutes // 60
    return f"{hours}h {minutes % 60}m" if minutes % 60 else f"{hours}h"


def _wait_line(err: APIError) -> str | None:
    """The text-mode line saying how long the platform asked to be left, if it did."""
    after = _retry_after_ms(err)
    if after is None:
        return None
    return f"{PROG}: the platform asked to wait {_retry_after_text(after)} before trying again"


def _with_status(err: APIError, message: str) -> str:
    """A text-mode failure's message with the status and the platform's code
    after it: ``... (HTTP 409, LABEL_TAKEN)``, or ``... (HTTP 404)`` when the
    platform sent no ``code``.

    The status and the code are what ``--json`` carries as ``status`` and
    ``api_code``, so a person reading the line has what a script reads
    (OPL-5974). A message that already ends with its status, as this SDK's own
    wording for an edge failure does, has that ending replaced rather than a
    second one added. The code comes from the response body and is escaped like
    the message.
    """
    ending = f"(HTTP {err.status})"
    base = message[: -len(ending)].rstrip() if message.endswith(ending) else message
    if err.code is not None:
        return f"{base} (HTTP {err.status}, {_printable(err.code)})"
    return f"{base} {ending}"


def _json_failure(info: dict[str, Any]) -> None:
    """A failure under ``--json``: its ``error`` object as ONE line on stderr.

    Not stdout. What this CLI prints there under ``--json`` is the result
    itself, with no envelope around it, so a failure leaves stdout empty and
    nothing a script reads there can be mistaken for an answer.
    """
    print(json.dumps({"error": _redacted(info, _MASK)}, sort_keys=True), file=_unmasked(sys.stderr))


#: What an option name looks like: ``-x`` or ``--some-name``.
_OPTION_NAME = re.compile(r"-[A-Za-z0-9]|--[A-Za-z][A-Za-z0-9-]{0,39}")


def _unknown_option(word: str) -> str:
    """The message for an option nobody declared, naming it only when it is
    shaped like an option name.

    Anything else that starts with a dash is as likely to be a value — a key
    or a token that happens to begin with one — as a mistyped flag.
    """
    if _OPTION_NAME.fullmatch(word):
        return f"unrecognized option {word}"
    return 'unrecognized option: an argument starts with "-" but is not an option name'


#: Why a diagnostic under ``secrets`` does not repeat what was typed.
_NOT_REPEATED = "not repeated here, as under secrets it may be a secret value"

#: The argparse diagnostics that quote nothing typed, only names this CLI
#: declared. Every other one (``ignored explicit argument 'VALUE'``, an
#: ambiguous abbreviation, an invalid choice) repeats a word from the command
#: line, and under ``secrets`` that word may be the secret.
_QUOTES_NOTHING = re.compile(
    r"the following arguments are required: [\w, /-]+|argument [\w/-]+: expected one argument"
)


def _command_end(words: Sequence[str], command: Sequence[str]) -> int:
    """Where in ``words`` the command's own arguments begin: just past the last
    word of its name (``secrets``, ``list``), or 0 when that name cannot be
    found in them. No parser above a command takes a value, so its name is the
    first run of non-option words, read in order."""
    found = 0
    for at, word in enumerate(words):
        if found < len(command) and word == command[found]:
            found += 1
            if found == len(command):
                return at + 1
    return 0


def _takes(known: Collection[str], word: str) -> bool:
    """Whether a command that declares ``known`` accepts ``word`` as one of its
    options: that exact spelling, or the unambiguous abbreviation argparse
    expands."""
    if word in known:
        return True
    return word.startswith("--") and sum(k.startswith(word) for k in known) == 1


def _subcommands(
    parser: argparse.ArgumentParser,
) -> argparse._SubParsersAction[argparse.ArgumentParser] | None:
    """The action that reads ``parser``'s subcommand, or None for a command."""
    return next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)


def _declared(parser: argparse.ArgumentParser) -> dict[str, bool]:
    """Every option name a command at or under ``parser`` declares, and whether
    it takes a value in every command that declares it. For a command itself,
    that is just its own options."""
    subcommands = _subcommands(parser)
    if subcommands is None:
        return {name: a.nargs != 0 for name, a in parser._option_string_actions.items()}
    declared: dict[str, bool] = {}
    for child in {id(p): p for p in subcommands.choices.values()}.values():
        for name, takes in _declared(child).items():
            declared[name] = declared.get(name, True) and takes
    return declared


def _early_option(declared: Mapping[str, bool], word: str) -> tuple[str, bool] | None:
    """The name of the option of ``declared`` that ``word`` spells, and whether
    a value is typed in that same word: ``--workspace=ws_1``,
    ``--workspace=a b``, ``-ss1``. An unambiguous abbreviation (``--work``)
    spells the whole name, as argparse reads it. None for a word that spells
    none of them, or joins a value to an option that takes none (``--json=1``).
    """
    if word.startswith("--"):
        typed, joined, _ = word.partition("=")
        names = [typed] if typed in declared else [n for n in declared if n.startswith(typed)]
        if len(names) != 1 or (joined and not declared[names[0]]):
            return None
        return names[0], bool(joined)
    if word in declared:
        return word, False
    if len(word) > 2 and declared.get(word[:2]):
        return word[:2], True
    return None


def _a_value(parser: argparse.ArgumentParser, word: str) -> bool:
    """Whether argparse reads ``word``, typed after an option that takes a
    value, as that value: a word that does not start with a dash, a lone
    ``-``, a negative number, or one with a space in it."""
    return (
        not word.startswith("-")
        or word == "-"
        or " " in word
        or bool(parser._negative_number_matcher.match(word))
    )


def _without_early_values(parser: argparse.ArgumentParser, words: Sequence[str]) -> list[str]:
    """``words`` with each option typed before the name of the command that
    declares it reduced to that option's name, its value dropped however it
    was typed: the next word (``--workspace ws_1 secrets list``), joined with
    ``=`` (``--workspace=ws_1``, ``--workspace='a b'``), or attached to a short
    option (``-ss1 terminal NAME``).

    No parser above a command declares that option, so argparse leaves it over
    and, depending on the spelling, reads its value as the command's name,
    failing on it as an invalid choice that quotes the value. With the value
    gone, the option's name alone is left over, and :func:`_unexpected` says it
    belongs after the command, naming nothing but the option. The option is
    still left over, so the command never runs on what remains.

    Whether an option takes a value is read off the command named, once its
    whole name has been read. When it cannot be (a verb left off or mistyped,
    ``--workspace ws_1 secrets lis``), it is read off every command the name
    typed so far could still lead to, all of which must agree; and a next word
    is then dropped as the value only when the next word after it that does
    not start with a dash continues the command's name, so a mistyped name is
    never taken for a value. A word that is a subcommand's name where it was
    typed is never dropped as a value.
    """
    cut = words.index("--") if "--" in words else len(words)
    level = parser
    # (an option no parser declares where it was typed, the names that could follow there)
    early: list[tuple[int, Collection[str]]] = []
    for at, word in enumerate(words[:cut]):
        subcommands = _subcommands(level)
        if subcommands is None:
            break
        known = level._option_string_actions
        if word in subcommands.choices:
            level = subcommands.choices[word]
        elif (
            word.startswith("-")
            and not _takes(known, word.partition("=")[0])
            and not (not word.startswith("--") and word[:2] in known)
        ):
            early.append((at, subcommands.choices))
    named = _subcommands(level) is None
    declared = _declared(level)
    out, dropped = list(words), set()
    for at, names in early:
        spelled = None if at in dropped else _early_option(declared, words[at])
        if spelled is None:
            continue
        name, joined = spelled
        out[at] = name
        value = at + 1
        if (
            joined
            or not declared[name]
            or value >= cut
            or words[value] in names
            or not _a_value(parser, words[value])
        ):
            continue
        after = next((w for w in words[value + 1 : cut] if not w.startswith("-")), None)
        if named or after in names:
            dropped.add(value)
    return [word for at, word in enumerate(out) if at not in dropped]


#: argparse's message for a word that is none of a subcommand's names. The
#: list it ends with is the declared names; argparse puts it after the word
#: typed, so a parenthesis in that word cannot stand in for it.
_INVALID_CHOICE = re.compile(
    r"argument \S+: invalid choice: .*\(choose from (?P<choices>[^()]*)\)", re.DOTALL
)


def _unexpected(
    extra: Sequence[str],
    words: Sequence[str],
    *,
    command: Sequence[str] = (),
    known: Collection[str] = (),
    quotes: bool = True,
    hint: str = "",
    prog: str = PROG,
) -> str:
    """The message for words no command took: options shaped like option names
    are named, and every other word is counted, never quoted.

    Most often such a word is a value typed where a prompt or stdin was meant
    to read it — ``mandala-py secrets set NAME "$TOKEN"`` — and printing it
    would copy the credential into whatever log captures stderr. Under
    ``secrets`` (``quotes`` false) not even an option is named: a secret can be
    shaped exactly like one, ``--sk-live-0123``.

    Which words are options is read off ``words``, everything that was typed,
    because argparse reports words from every part of it in one list, keeping a
    ``--`` in it on some paths and not others:

    - Before the ``command``'s name, only the parsers above it read, and none
      of them declares what the command does. An option the command ``known``
      declares, typed there, was simply typed too early — ``--json secrets
      list``, ``--workspace ws_1 secrets list`` — and is said so. Naming it
      quotes nothing but a declared name: :func:`_without_early_values` has
      already cut such an option down to its name, whether its value was the
      next word, joined with ``=`` or attached to a short option.
    - Between the name and the first ``--``, a spelling the command declares
      was taken by it, so one reported is not that word.
    - Past a bare ``--`` a word is an operand however it is spelled — that is
      how a value starting with a dash is passed — so it is counted.
    """
    cut = words.index("--") if "--" in words else len(words)
    start = _command_end(words[:cut], command)
    early, late = words[:start], words[start:cut]
    misplaced = Counter(w for w in early if w in known)
    options = Counter(w for w in early if _OPTION_NAME.fullmatch(w) and w not in known)
    options.update(w for w in late if _OPTION_NAME.fullmatch(w) and not _takes(known, w))
    rest = list(extra)
    if "--" in words and rest.count("--") == words.count("--"):
        rest.remove("--")  # the separator itself, not an operand
    early_words, named = [], []
    for word in rest:
        if misplaced[word]:
            misplaced[word] -= 1
            early_words.append(word)
        elif options[word]:
            options[word] -= 1
            named.append(word)
    others = len(rest) - len(named) - len(early_words)
    parts = []
    if early_words:
        parts.append(f"{' '.join(early_words)} must come after the command, {prog}")
    if named and quotes:
        parts.append(f"unrecognized option{'s' if len(named) > 1 else ''}: {' '.join(named)}")
    elif named:
        parts.append(
            f"{len(named)} unrecognized option{'s' if len(named) > 1 else ''}, {_NOT_REPEATED}"
            + (f"; {hint}" if hint else "")
        )
    if others:
        parts.append(
            f"{others} argument{'s' if others > 1 else ''} too many "
            "(quote a value that has spaces in it)"
        )
    return "; ".join(parts)


def _asks_for_json(words: Sequence[str]) -> bool:
    """Whether ``words`` spell ``--json``, in full or as the abbreviation
    argparse accepts for it (``--j``, ``--js``, ``--jso``: no other option
    begins that way). Read before parsing, for the usage errors parsing
    itself reports; past a bare ``--`` a word is an operand."""
    for word in words:
        if word == "--":
            return False
        if len(word) >= 3 and "--json".startswith(word):
            return True
    return False


class _Parser(argparse.ArgumentParser):
    """A parser whose usage errors print the command's whole help, not one line.

    ``json_errors`` is set by :func:`main` when ``--json`` was asked for, so a
    mistyped command is reported as the same ``error`` object as any other.
    """

    json_errors = False

    #: Whether this command's diagnostics may repeat what was typed. False for
    #: ``secrets`` and its verbs; see :func:`_unexpected`.
    quotes_input = True

    #: Said after an option this command could not name: where the value it
    #: may have been is read instead.
    unnamed_hint = ""

    def error(self, message: str) -> NoReturn:
        # argparse's own diagnostics, which quote what was typed freely.
        if not self.quotes_input and not _QUOTES_NOTHING.fullmatch(message):
            choices = _INVALID_CHOICE.fullmatch(message)
            message = (
                f"unknown command; choose from {choices['choices']} (the word typed is {_NOT_REPEATED})"
                if choices
                else f"an argument could not be read, and is {_NOT_REPEATED}"
            )
        self.usage_error(message)

    def usage_error(self, message: str) -> NoReturn:
        """Report ``message`` as it is, over the command's whole help."""
        _mask_saved()
        if _Parser.json_errors:
            _json_failure(
                {"code": "invalid_arguments", "message": message, "usage": self.format_help()}
            )
            self.exit(2)
        self.exit(2, f"{self.prog}: error: {message}\n\n{self.format_help()}")


def _leaf(parser: _Parser, args: argparse.Namespace) -> tuple[_Parser, list[str]]:
    """The parser of the command ``args`` names, following each subcommand
    chosen, and the words of that command's name (``["secrets", "list"]``)."""
    command: list[str] = []
    while True:
        subcommands = _subcommands(parser)
        name = (getattr(args, subcommands.dest, None) or "") if subcommands else ""
        chosen = subcommands.choices.get(name) if subcommands else None
        if not isinstance(chosen, _Parser):
            return parser, command
        command.append(name)
        parser = chosen


#: How long a write to stdout may hold the local terminal before it gives it back.
#:
#: A consumer that is only slow — a ``tee`` to a busy disk, a pager between
#: keystrokes — is not an error, and dropping guest output to escape one would
#: corrupt the stream, so the write itself still waits as long as it takes.
#: What stops waiting is the *terminal*: past this the tty comes out of raw
#: mode, so Ctrl-C is a signal again and the session can be ended from the
#: keyboard that opened it. Same length as :data:`_SENDER_JOIN_TIMEOUT`, for
#: the same reason — long enough that an ordinary hiccup passes unnoticed,
#: short enough that a wedged consumer is not a wedged terminal.
_STDOUT_STALL_GRACE = 2.0

#: What a guarded write is broken into.
#:
#: A blocking write larger than a pipe's atomic unit does not come back short
#: on Linux — it waits for the whole count — which would put the wait back
#: inside a single ``os.write``, where no timeout can see it.
_WRITE_CHUNK = getattr(select, "PIPE_BUF", 512)


def _writable(fd: int, timeout: float) -> bool:
    """Whether *fd* will take a byte now, as far as ``select`` can tell.

    An fd ``select`` cannot answer for — a regular file, an odd platform — is
    called ready, which is what it is: a write to a file does not stall on a
    reader that stopped reading.
    """
    try:
        _, ready, _ = select.select((), (fd,), (), timeout)
    except (OSError, ValueError):
        return True
    return bool(ready)


def _write_all(fd: int, data: bytes, on_stall: Callable[[], None] | None = None) -> None:
    """Write every byte, however many calls that takes.

    ``os.write`` is allowed to write less than it was given, and here it will:
    frames run to :data:`_MAX_FRAME` on a scrollback replay, against a pipe
    whose buffer is a few kilobytes, and a SIGWINCH landing mid-write ends it
    early with a short count rather than being retried. The unwritten tail is
    guest output, and dropping it silently corrupts the terminal.

    *on_stall*, if given, is called once when the fd has refused a byte for
    :data:`_STDOUT_STALL_GRACE`. The write still finishes afterwards: the
    caller uses this to stop paying for the stall with something it cares about
    more, not to give up on the output. Without it this loop is unbounded, and
    a consumer that read one pipe buffer and stopped —
    ``mandala terminal dev | head -c 1`` and then nothing — parked the recv pump
    here forever with the local terminal still raw and ``ISIG`` off, so Ctrl-C
    was a byte to a guest nobody was reading and recovery meant a ``kill`` from
    another window (OPL-4246).
    """
    view = memoryview(data)
    while view:
        chunk = view
        if on_stall is not None:
            chunk = view[:_WRITE_CHUNK]
            if not _writable(fd, _STDOUT_STALL_GRACE):
                on_stall()
                on_stall = None
                chunk = view
        written = os.write(fd, chunk)
        if written == 0:
            raise OSError("write made no progress")
        view = view[written:]


def _terminal_fd() -> int | None:
    """The fd to measure the local terminal on, or ``None`` if there is none.

    stdin first: it is the fd raw mode is set from, and its terminal is the one
    SIGWINCH reports on. stdout is not the right answer on its own —
    ``mandala terminal dev | tee session.log`` is still a session in whatever window
    the user is sitting in, and sizing it from the pipe left the guest PTY at
    the platform's 80x24 default for the whole session, with ``vim``, ``htop``
    and ``less`` wrong all the way through (OPL-4246). The other two are tried
    after it so a redirected stdin (``mandala terminal dev < script``) still reports
    the window its output is being drawn in.
    """
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        with suppress(AttributeError, ValueError, OSError):
            if stream is not None and stream.isatty():
                return stream.fileno()
    return None


def _terminal_size(fd: int) -> tuple[int, int]:
    """The local terminal's geometry, measured on *fd*.

    Not :func:`shutil.get_terminal_size`, which consults ``COLUMNS``/``LINES``
    and then ``sys.__stdout__``: with stdout piped that last one is not a
    terminal, so it answers with its own (80, 24) fallback and the guest is
    told the window is 80 columns however wide it is. Moving the call is
    therefore not the fix; the fd has to change too.

    The environment override is kept, because that is how a user tells a
    program a size no ioctl can report, and each half falls back on its own
    just as ``shutil`` does.
    """
    columns = rows = 0
    with suppress(KeyError, ValueError):
        columns = int(os.environ["COLUMNS"])
    with suppress(KeyError, ValueError):
        rows = int(os.environ["LINES"])
    if columns <= 0 or rows <= 0:
        try:
            size = os.get_terminal_size(fd)
        except (OSError, ValueError):
            size = os.terminal_size((80, 24))
        if columns <= 0:
            columns = size.columns
        if rows <= 0:
            rows = size.lines
    return columns, rows


def _client(profile: str | None = None) -> Client:
    # Imported at call time: the package's __init__ imports nothing from here,
    # so the cycle stays one-way.
    from mandala_computer import Client

    client = Client() if profile is None else Client(profile=profile)
    # Before any request: a refusal or a response may repeat the key it sends,
    # or another the store holds.
    _mask(_keys_in_use(client))
    _mask_saved()
    return client


#: The platform's computer id: ``vm-`` and twelve lowercase hex digits.
_COMPUTER_ID = re.compile(r"vm-[0-9a-f]{12}")


def _resolve(client: Client, target: str, computers: Listing[Computer] | None = None) -> Computer:
    """The computer ``target`` names — an exact id, or a unique name.

    *computers* is a listing the caller already holds, to save a second one.

    A target shaped like a computer id IS that id, and is never matched
    against names: one the listing does not hold is read from its own route,
    which finds a computer the listing omits and answers 404 for one that is
    gone. The platform lets a computer be named like another's id, so matching
    names sent a command meant for a deleted computer to a live computer named
    after it (OPL-5980).
    """
    # Resolution is not a fleet-wide consistency decision. One unreachable
    # hypervisor must not block a read (a status, an scp download) of a computer
    # on a healthy one, and the partial response still carries cached id-only
    # rows for unavailable hosts. A command that changes a computer or runs
    # commands on it (terminal, ssh) uses _resolve_to_change instead, which
    # matches a name only in a complete listing; an id still goes ahead.
    if computers is None:
        computers = client.computers.list(allow_partial=True)
    for c in computers:
        if c.id == target:
            return c
    if _COMPUTER_ID.fullmatch(target):
        found = client.computers.get(target)
        if found.id != target:
            _die(
                lambda s: f"the lookup of {s(target)} answered another computer, {s(found.id)}",
                "unexpected_computer",
            )
        return found
    named = [c for c in computers if c.name == target]
    if len(named) == 1:
        return named[0]
    if named:
        _die(
            lambda s: (
                f"{target!r} names {len(named)} computers — use an id: "
                + ", ".join(s(c.id) for c in named)
            ),
            "ambiguous_computer",
        )

    # One row per computer; the newlines between rows are the listing's own.
    def have(s: _Spell) -> str:
        return "\n".join(f"  {s(c.id)}  {s(c.name)}  {s(c.status)}" for c in computers)

    if not computers.is_complete:
        if computers:
            _die(
                lambda s: (
                    f"no computer named {target!r} in an incomplete fleet listing. "
                    f"Known computers:\n{have(s)}\nretry when every host is reachable"
                )
            )
        _die(
            f"no computer named {target!r} in an incomplete fleet listing; "
            "retry when every host is reachable"
        )
    if not computers:
        _die(f"no computer named {target!r}; the account has no computers", "not_found")
    _die(lambda s: f"no computer named {target!r}. You have:\n{have(s)}", "not_found")


def _resolve_to_change(client: Client, target: str) -> Computer:
    """:func:`_resolve`, for a command that changes the computer it finds.

    A name is matched only in a complete listing: one a host outage left
    partial may hide another computer of that name, or the one that now has
    it, and the change would land on the wrong computer. An id needs no
    listing to be sure of, so it is still taken.
    """
    if _COMPUTER_ID.fullmatch(target):
        # An id needs no listing: a failed one must not block a change to it.
        found = client.computers.get(target)
        if found.id != target:
            _die(
                lambda s: f"the lookup of {s(target)} answered another computer, {s(found.id)}",
                "unexpected_computer",
            )
        return found
    computers = client.computers.list(allow_partial=True)
    if (
        not computers.is_complete
        and not _COMPUTER_ID.fullmatch(target)
        and not any(c.id == target for c in computers)
    ):
        _die(
            lambda s: (
                f"{s(target)} is a name, and the fleet listing is incomplete, so another "
                "computer may have it; pass the computer's id, or retry when every host "
                "is reachable"
            ),
            "incomplete_listing",
        )
    return _resolve(client, target, computers)


# --- terminal --------------------------------------------------------------


def _cmd_terminal(args: argparse.Namespace) -> int:
    # Declared so that it is refused in the same words as ``mandala``'s, rather
    # than as an unknown option: a shell is not something a script can read.
    if args.json:
        _die(
            "Interactive terminal does not support --json; for machine-readable output "
            "run the command with `mandala computers exec` or the SDK's Computer.exec()",
            "unsupported_mode",
        )
    if LOCAL_WINDOWS:
        _die("interactive terminal requires a Unix-like local terminal")
    with _client() as client:
        # A shell runs commands: by name, only on a complete listing.
        c = _resolve_to_change(client, args.target).refresh()
        no_channel = c.vnc is None and c.os != "windows" and c.status in ("running", "suspended")
        if no_channel and c._key_expires():
            _die(lambda s: _api.expiring_key_no_connection(s(c.id)), "permission_denied")
    vnc = c.vnc
    if vnc is None or not vnc.terminal_url:
        if c.os == "windows":
            _die(
                lambda s: (
                    f"{s(c.name)} is a Windows computer, which has no terminal; "
                    f"run commands with `{PROG} computers exec` instead"
                )
            )
        if c.status not in ("running", "suspended"):
            _die(lambda s: f"{s(c.name)} is {s(c.status or 'not running')} — start it, then retry")
        if vnc is not None and vnc.view_url and not vnc.token:
            _die(
                lambda s: (
                    f"this credential is a viewer's, which can only watch {s(c.name)}; "
                    "a terminal needs a member's or owner's key"
                ),
                "permission_denied",
            )
        _die(lambda s: f"{s(c.name)} has no terminal endpoint (server too old?)")
    if c.status == "suspended":
        # Unlike the rest of the API, the terminal route does not resume a
        # suspended computer: it refuses with ``resume_required`` (OPL-6080).
        _die(lambda s: f"{s(c.name)} is {_SUSPENDED_TERMINAL}", "not_running")
    url = vnc.terminal_url
    params: list[tuple[str, str]] = []
    if args.session != "main":
        params.append(("session", args.session))
    # The broker sizes the PTY from the upgrade URL — `cols`/`rows`, defaulting
    # to 80x24 — and only honours a `resize` frame after that. A session opened
    # without them therefore draws its login prompt, its MOTD and any replayed
    # scrollback 80 columns wide before the first resize lands, however wide
    # the window is (OPL-4246). Measured on the terminal fd, not on stdout,
    # because a piped stdout is still a session someone is watching.
    tty_fd = _terminal_fd()
    if tty_fd is not None:
        cols, rows = _terminal_size(tty_fd)
        params += [("cols", str(cols)), ("rows", str(rows))]
    if params:
        from urllib.parse import quote, urlencode

        url += ("&" if "?" in url else "?") + urlencode(params, quote_via=quote)
    # On a computer that takes it, the credential — from its own field, not out
    # of the URL — goes in a subprotocol entry and any `token` leaves the URL;
    # the session and size stay where they are. Without the flag the URL is
    # opened exactly as before, which every platform accepts.
    url, protocols = socket_offer(
        url, TEXT_PROTOCOL, subprotocol_auth=vnc.subprotocol_auth, credential=vnc.token
    )
    return _interact(url, protocols)


#: What a suspended computer is told: the terminal does not resume it.
_SUSPENDED_TERMINAL = "suspended, and opening a terminal does not resume it — start it, then retry"

#: How many more times a terminal refused with ``contention`` is opened again.
#: The refusal says another terminal on the computer is part way through its
#: first-time setup, which takes a few seconds and clears by itself.
_TERMINAL_CONTENTION_RETRIES = 3


def _terminal_refusal(status: int, body: bytes, headers: Any) -> APIError:
    """The refusal of a terminal upgrade, as the SDK's error for its status.

    So the line printed is the platform's own sentence followed by ``(HTTP
    409)`` or ``(HTTP 409, CODE)``, and the request id after it, as every other
    command's failure is (OPL-6080).
    """
    try:
        parsed: object = json.loads(body) if body else None
    except ValueError:
        parsed = None
    # Every string redacted: a server or proxy that quotes the request back
    # would quote the credential with it, from the URL or the subprotocol entry.
    data = redact_value(parsed) if isinstance(parsed, dict) else {}
    text = data.get("error")
    message = text if isinstance(text, str) and text.strip() else "terminal refused"
    if "request_id" not in data:
        request_id = headers.get("X-Request-ID") if headers is not None else None
        if isinstance(request_id, str) and request_id:
            data = {**data, "request_id": request_id}
    return error_for_status(status, message, data or None, keep_reason=True)


#: The longest ``terminal`` waits before opening a refused terminal again. A
#: Retry-After longer than this is not shortened: the refusal is reported.
_TERMINAL_RETRY_WAIT_MAX = 10.0


def _terminal_retry_delay(after: float | None, attempt: int) -> float | None:
    """One second, then two, then three, or the platform's Retry-After when it
    asked for longer; ``None`` when it asked for more than this command waits."""
    base = float(attempt + 1)
    if after is not None:
        if not after <= _TERMINAL_RETRY_WAIT_MAX:
            return None
        base = max(base, after)
    return base


def _connect(url: str, protocols: list[str] | None = None) -> ClientConnection:
    from websockets.exceptions import InvalidStatus, WebSocketException
    from websockets.sync.client import connect
    from websockets.typing import Subprotocol

    offered = None if protocols is None else [Subprotocol(p) for p in protocols]
    attempt = 0
    while True:
        unreachable: str | None = None
        try:
            return connect(
                url,
                max_size=_MAX_FRAME,
                compression=None,
                subprotocols=offered,
                logger=redacting_logger(),
            )
        except InvalidStatus as e:
            response = e.response
            err = _terminal_refusal(response.status_code, bytes(response.body), response.headers)
            # Read as every other response's Retry-After is: seconds or an
            # HTTP date, and an overflow kept as infinity rather than lost.
            header = response.headers.get("Retry-After") if response.headers else None
            after = (
                None
                if header is None
                else _retry_after(
                    httpx.Response(503, headers={"retry-after": header}), for_retry=True
                )
            )
            if after is not None and math.isfinite(after):
                err.retry_after = after
        except OSError as e:
            unreachable = f"could not reach the terminal: {_printable(redact(str(e)))}"
        except WebSocketException:
            # Not ``str(e)``: ``InvalidURI`` includes the full URI, and
            # ``terminal_url`` carries a credential with no expiry; so does
            # the subprotocol entry, and a negotiation error quotes the
            # protocols a server answered with. The
            # ``InvalidStatus`` branch above prints only the platform's
            # sentence, which carries no token.
            unreachable = "could not open the terminal"
        if unreachable is not None:
            # Outside the handler, so the refusal carries no chained exception
            # whose text or traceback could quote the URL or the entry.
            _die(unreachable)
        body = err.body if isinstance(err.body, dict) else {}
        if err.status == 409 and body.get("resume_required") is True:
            _die(f"this computer is {_SUSPENDED_TERMINAL}", "not_running")
        if err.status == 409 and err.reason == "unavailable":
            _die("this computer is not running — start it, then retry", "not_running")
        clears = (err.status in (409, 503) and err.reason == "contention") or (
            err.status == 409 and err.reason == "starting"
        )
        delay = _terminal_retry_delay(after, attempt) if clears else None
        if delay is not None and attempt < _TERMINAL_CONTENTION_RETRIES:
            time.sleep(delay)
            attempt += 1
            continue
        # Everything else is the platform's own sentence and status: the
        # computer that predates the terminal channel (``unsupported``, which
        # says to stop and start it), the session or connection limits (a 409
        # with no word), a broker that could not be reached (502).
        raise err


#: What ``mandala terminal`` returns when it cannot report the command's status —
#: an exit frame it could not read a status out of, or a link that dropped
#: before one arrived. 255 is what ssh itself returns when it cannot report a remote
#: status, so a wrapper already written against ssh reads this correctly, and it
#: stays outside the 0-254 a guest command can plausibly answer with.
#:
#: The one ambiguity left is a daemon that reports a literal 255. POSIX statuses
#: are unsigned bytes and a shell returns 255 for "command not found" among
#: other things, so that collision is real but it is a collision between two
#: failures, not between a failure and a success — which is the trade this
#: constant exists to refuse (adversarial review, OPL-4479).
EXIT_STATUS_UNKNOWN = 255


def _unknown_status(why: str, report: Callable[[str], None] | None) -> int:
    """An ended session whose status is unknown, with the reason handed back.

    The reason is REPORTED rather than printed, because the only caller reads
    this while the terminal is in raw mode: ``tty.setraw`` clears ``OPOST``, so
    a bare newline goes out without a carriage return and the message
    staircases down the screen until ``restore_tty`` runs. Emitting the
    carriage return here would fix the terminal and put a stray one in a
    redirected stderr, so the pump holds the reason and prints it once the
    terminal is its own again (second review pass, OPL-4479).
    """
    if report is not None:
        report(f"{PROG}: {why}; reporting {EXIT_STATUS_UNKNOWN}")
    return EXIT_STATUS_UNKNOWN


def _control(message: str) -> dict[str, Any]:
    """A text frame as an object, or an empty one if it is anything else."""
    try:
        control = json.loads(message)
    except ValueError:
        return {}
    return control if isinstance(control, dict) else {}


#: The queries a terminal answers by typing: cursor position and status
#: reports, device attributes, mode, setting and capability requests, the
#: terminal's version and keyboard mode, window reports, colours and the
#: clipboard. Written as xterm documents them; a sequence that SETS any of
#: these is not here.
_TERMINAL_QUERY = re.compile(
    rb"\x1b(?:"
    rb"Z"
    rb"|\[(?:"
    rb"\??[0-9;]*n"
    rb"|[>=]?[0-9;]*c"
    rb"|\??[0-9;]*\$p"
    rb"|>[0-9;]*q"
    rb"|\?u"
    rb"|(?:1[1345689]|2[01])(?:;[0-9;]*)?t"
    rb")"
    rb"|P[$+]q[^\x1b]*\x1b\\"
    rb"|\](?:4|5|1[0-9]|52);[^?\x07\x1b]*\?[^\x07\x1b]*(?:\x07|\x1b\\)"
    rb")"
)

#: The end of a chunk that may be the start of one of those, the rest of it
#: still to come.
_TERMINAL_QUERY_START = re.compile(
    rb"\x1b(?:"
    rb"\[[?>=]?[0-9;]*\$?"
    rb"|P(?:[$+](?:q[^\x1b]*\x1b?)?)?"
    rb"|\](?:[0-9]{0,2}|(?:4|5|1[0-9]|52);[^\x07\x1b]*\x1b?)"
    rb")?\Z"
)


def _unfinished_from(data: bytes, at: int, end: int) -> int:
    """Where the unfinished sequences that ``data[at:end]`` ends with begin, or
    ``end`` when it ends with none."""
    while (esc := data.rfind(b"\x1b", at, end)) >= 0 and _TERMINAL_QUERY_START.match(
        data, esc, end
    ):
        end = esc
    return end


class _ReplayFilter:
    """Takes the terminal queries out of a session's replayed output.

    They were asked of an earlier display, so nothing is waiting for an answer
    now: the local terminal would answer them all the same, and the shell would
    read the answers as typed input. A sequence split across two frames is held
    until its end arrives; the rest of the output passes as it came.

    An unfinished sequence directly before a query goes with it. The query's own
    escape had cut it off, and left behind it would join the text after the
    query, perhaps into a new one.
    """

    def __init__(self) -> None:
        self._held = b""

    def feed(self, data: bytes) -> bytes:
        data = self._held + data
        shown: list[bytes] = []
        at = 0
        for query in _TERMINAL_QUERY.finditer(data):
            shown.append(data[at : _unfinished_from(data, at, query.start())])
            at = query.end()
        end = _unfinished_from(data, at, len(data))
        self._held = data[end:]
        return b"".join(shown) + data[at:end]

    def finish(self) -> bytes:
        """What is still held when the replay ends: the start of a sequence
        that the live output goes on to complete."""
        held, self._held = self._held, b""
        return held


def _exit_code(message: str, report: Callable[[str], None] | None = None) -> int | None:
    """The status carried by a text frame, or ``None`` if it carries none.

    Text frames are control, and the only one that carries a status is
    ``{"type": "exit", "code": N}``. The others that matter — an ``error``, a
    ``detached``, the marks around a replay — are read by :func:`_interact`; a
    frame of a type nobody here knows is ignored.

    Everything that is not that shape is junk, *including* valid JSON that is
    not an object: ``null``, a number and a list all parse cleanly and then
    have no ``.get``. That reached the pump as an ``AttributeError``, which
    ``main()`` does not catch, so a single stray frame ended an interactive
    session in a traceback.

    An exit frame this cannot read a status out of answers
    :data:`EXIT_STATUS_UNKNOWN`, not ``0``. It used to answer ``0`` on the
    argument that the frame's arrival is itself the news that the shell ended —
    true, but the frame's arrival says the session ENDED, not that the command
    SUCCEEDED, and ``0`` is the one value that claims the second. A caller
    gating a deploy on this command's status is asking about the COMMAND, and
    shipping on a status nobody could read is the failure this
    SDK refuses everywhere else — ``_models._exit_code`` exists for exactly
    this trade, "a failed command mistaken for a successful one, and there is
    no safe value to carry on with". Missing and malformed are not
    distinguished, because to that caller they are the same news: we do not
    know (adversarial review, OPL-4479).

    A decimal string is still read. That value crosses a process boundary the
    way ``guest_pid``'s does, and refusing it would be a tightening rather than
    a correction.
    """
    control = _control(message)
    if control.get("type") != "exit":
        return None
    code = control.get("code")
    if code is None:
        return _unknown_status("the shell ended without reporting a status", report)
    if isinstance(code, bool):
        return _unknown_status(f"the shell reported {code!r} where a status belongs", report)
    try:
        status = int(code)
    # `OverflowError` with the two obvious ones: `json.loads("1e309")` is `inf`,
    # and `int(inf)` raises neither of them. It escapes the pump's own handlers
    # and `main()`, so one stray frame ends an interactive session in a
    # traceback (/code-review, OPL-4232).
    except (OverflowError, TypeError, ValueError):
        return _unknown_status(f"the shell reported an unreadable status {code!r}", report)
    if isinstance(code, float) and status != code:
        return _unknown_status(f"the shell reported a fractional status {code!r}", report)
    if not 0 <= status <= 255:
        # A wait status is an unsigned byte. `SystemExit(256)` exits 0, so a
        # status outside the range would report a FAILURE AS A SUCCESS through
        # the same door this function was just taught to shut — and Go's
        # `ProcessState.ExitCode()` answers -1 for a process killed by a
        # signal, which is reachable rather than hypothetical.
        return _unknown_status(f"the shell reported an out-of-range status {code!r}", report)
    return status


# Cap on unread local keystrokes / piped stdin waiting to go out. A stalled
# websocket plus a firehose on stdin used to grow without bound; blocking the
# stdin pump here is the backpressure. Resize uses put_nowait so a signal
# handler never blocks.
_OUTBOUND_QUEUE_MAX = 256


def _outbound_queue() -> queue.Queue[bytes | str | object]:
    return queue.Queue(maxsize=_OUTBOUND_QUEUE_MAX)


#: How long shutdown waits for the sender before it stops being polite.
#:
#: Long enough that an ordinary drain finishes inside it, short enough that a
#: wedged session is not a wedged terminal. See :func:`_abort`.
_SENDER_JOIN_TIMEOUT = 2.0


def _stop_sender(outbound: queue.Queue[Any], sentinel: object) -> None:
    """Get the stop sentinel into the queue without waiting for room.

    A blocking ``put`` here is a second way to hang. The queue is bounded, and
    the case that fills it is exactly the case shutdown is running for: a peer
    that stopped reading, a sender parked in ``send()``, and a paste still
    draining behind it. Nothing will ever call ``get`` again, so the ``put``
    that ends the sender waits forever on the sender.

    Room is made by dropping what is queued, which costs nothing: ``closed`` is
    already set, and the sender skips every message it takes after that. The
    loop ends because stdin has already stopped and each pass either enqueues
    the sentinel or removes one item from a bounded queue.
    """
    while True:
        try:
            outbound.put_nowait(sentinel)
            return
        except queue.Full:
            with suppress(queue.Empty):
                outbound.get_nowait()


def _abort(ws: object) -> None:
    """Break a send that will never finish, so shutdown can.

    ``websockets``' sync ``send`` has no send timeout: it is ``sendall`` on a
    blocking socket, so a peer that stops reading blocks it until the peer comes
    back — which a peer that has just sent ``exit`` and closed its read side
    never does. Joining the sender then never returns, and ``close()`` is
    deliberately sequenced AFTER that join so a close frame cannot overlap a
    send, which means nothing was left that could break the deadlock. The
    terminal stayed raw, and Ctrl-C in raw mode is a byte to a reader that has
    already exited (adversarial review, OPL-4222).

    Shutting the socket down at the transport is what unblocks it. Reached only
    once the polite join has expired, so the ordinary path still closes the
    connection the ordinary way. Failures are ignored on purpose: this runs
    while something is already wrong, and every caller below it is cleanup.
    """
    sock = getattr(ws, "socket", None)
    if sock is None:
        return
    import socket as _socket

    with suppress(OSError, ValueError, AttributeError):
        sock.shutdown(_socket.SHUT_RDWR)


def _interact(url: str, protocols: list[str] | None = None) -> int:
    """Pump the local terminal into the websocket and back, until the shell ends.

    Binary frames are the terminal's bytes in both directions; text frames are
    control — resize out, exit in. The local TTY goes raw so every keystroke
    (including Ctrl-C) belongs to the remote shell.
    """
    from websockets.exceptions import ConnectionClosed, WebSocketException

    ws = _connect(url, protocols)
    stdin = sys.stdin.fileno()
    stdout = sys.stdout.fileno()
    stdout_is_tty = sys.stdout.isatty()
    tty_fd = _terminal_fd()
    closed = threading.Event()
    resize = object()
    stop_sender = object()
    outbound = _outbound_queue()
    pending_resize = threading.Event()
    stdin_wakeup_read: int | None = None
    stdin_wakeup_write: int | None = None

    def send_size(*_sig: object) -> None:
        # A Python signal handler must not touch the socket, and websockets
        # forbids overlapping sends. The sender owns both the terminal query
        # and every outbound frame; this handler does nothing but enqueue.
        try:
            outbound.put_nowait(resize)
        except queue.Full:
            # SIGWINCH is edge-triggered and nothing re-arms it, so a resize
            # dropped here is wrong for the rest of the session rather than
            # merely late: a window resized while a paste is draining would
            # leave the remote pty at the old geometry for good. The sender
            # reads the geometry itself, so one flag stands in for however many
            # resizes the queue could not take.
            pending_resize.set()

    def pump_stdin() -> None:
        assert stdin_wakeup_read is not None
        with suppress(OSError, ValueError):
            while not closed.is_set():
                ready, _, _ = select.select((stdin, stdin_wakeup_read), (), ())
                if stdin_wakeup_read in ready:
                    return
                data = os.read(stdin, 4096)
                if not data:
                    return  # piped stdin ran dry; the shell decides what's next
                # Bounded queue: a stall+firehose must not pin join() on put().
                while True:
                    try:
                        outbound.put(data, timeout=0.1)
                        break
                    except queue.Full:
                        if closed.is_set():
                            return

    def pump_outbound() -> None:
        def send(message: bytes | str) -> None:
            with suppress(ConnectionClosed, OSError, WebSocketException):
                ws.send(message)

        def resize_frame() -> str:
            # Cleared before the size is read, so a resize arriving during the
            # read is flagged again rather than swallowed by the clear.
            pending_resize.clear()
            cols, rows = _terminal_size(stdout if tty_fd is None else tty_fd)
            return json.dumps({"type": "resize", "cols": cols, "rows": rows})

        # Keep draining until the stop sentinel even after the socket dies, or a
        # full queue cannot accept that sentinel and shutdown deadlocks. Do not
        # send once closed: a peer that already exited may have stopped reading,
        # and flushing the backlog would delay or hang join().
        while True:
            message = outbound.get()
            if message is stop_sender:
                return
            if closed.is_set():
                continue
            if message is resize:
                message = resize_frame()
            assert isinstance(message, (bytes, str))
            send(message)
            # The flag is only ever set while the queue is full, so there is
            # always a later iteration to pick it up here.
            if pending_resize.is_set() and not closed.is_set():
                send(resize_frame())

    saved_tty = None
    saved_winch: Callable[[int, FrameType | None], Any] | int | signal.Handlers | None = (
        signal.SIG_DFL
    )
    winch_installed = False
    sigwinch: int | signal.Signals | None = getattr(signal, "SIGWINCH", None)
    saved_exit_handlers: dict[
        int, Callable[[int, FrameType | None], Any] | int | signal.Handlers
    ] = {}
    sender_thread: threading.Thread | None = None
    stdin_thread: threading.Thread | None = None
    exit_code: int | None = None
    unknown_reason: list[str] = []
    refused: dict[str, Any] | None = None
    detached_reason = ""
    input_lost = False
    replay: _ReplayFilter | None = None
    tty_raw = False

    def restore_tty() -> None:
        nonlocal tty_raw
        if saved_tty is None or not tty_raw:
            return
        import termios

        termios.tcsetattr(stdin, termios.TCSADRAIN, saved_tty)
        tty_raw = False

    def stdout_stalled() -> None:
        """Nothing is reading stdout. Give the terminal back and keep waiting.

        The output is not dropped — it is still the guest's, and the consumer
        may yet come back — but the user's terminal stops being collateral:
        out of raw mode ``ISIG`` is on again, so Ctrl-C is a signal that ends
        the session rather than a byte to a pipe nobody is reading.

        The notice goes out only on a terminal stderr. Anywhere else it is
        either unread or, under ``2>&1``, the very pipe that is stalled.
        """
        if not tty_raw:
            return
        restore_tty()
        with suppress(OSError, ValueError):
            if sys.stderr is not None and sys.stderr.isatty():
                print(
                    f"{PROG}: nothing is reading stdout — the terminal is no "
                    "longer raw; Ctrl-C ends the session",
                    file=sys.stderr,
                    flush=True,
                )

    def forward_exit_signal(signum: int, frame: FrameType | None) -> None:
        """Put the TTY back before preserving the process's prior signal behavior."""
        nonlocal tty_raw
        previous = saved_exit_handlers[signum]
        if previous == signal.SIG_IGN:
            return
        restore_tty()
        signal.signal(signum, previous)
        if callable(previous):
            previous(signum, frame)
            # A custom handler is allowed to return. If it does, the session is
            # still alive, so resume raw mode and keep protecting the terminal.
            import tty

            signal.signal(signum, forward_exit_signal)
            tty.setraw(stdin)
            tty_raw = True
            return
        os.kill(os.getpid(), signum)
        # A default terminating signal never returns. This is only a fallback
        # for an unusual runtime (or a test double) that did not deliver it.
        raise SystemExit(128 + signum)

    try:
        # Setup belongs under the same finally as restoration. In particular,
        # installing the resize handler can fail after raw mode has been set.
        if sys.stdin.isatty():
            import termios
            import tty

            saved_tty = termios.tcgetattr(stdin)
            # Install before raw mode, so there is no interval in which a
            # terminating signal can leave the terminal changed.
            for name in ("SIGTERM", "SIGHUP", "SIGQUIT"):
                signum = getattr(signal, name, None)
                if signum is None or int(signum) in saved_exit_handlers:
                    continue
                previous = signal.getsignal(signum)
                if previous is None:
                    previous = signal.SIG_DFL
                saved_exit_handlers[int(signum)] = previous
                try:
                    signal.signal(signum, forward_exit_signal)
                except Exception:
                    del saved_exit_handlers[int(signum)]
                    raise
            tty.setraw(stdin)
            tty_raw = True
        # Not `sys.stdout.isatty()`: raw mode above is set from stdin, and
        # sizing from stdout meant a piped session never resized at all
        # (OPL-4246).
        if tty_fd is not None:
            send_size()
            if sigwinch is not None:
                saved_winch = signal.getsignal(sigwinch)
                signal.signal(sigwinch, send_size)
                winch_installed = True

        stdin_wakeup_read, stdin_wakeup_write = os.pipe()
        sender_thread = threading.Thread(target=pump_outbound, daemon=True)
        sender_thread.start()
        stdin_thread = threading.Thread(target=pump_stdin, daemon=True)
        stdin_thread.start()
        while True:
            message = ws.recv()
            if isinstance(message, bytes):
                if replay is not None:
                    message = replay.feed(message)
                # Guard the write only when a stall would cost the terminal:
                # raw mode on, and a stdout that can stop being read. A tty
                # stdout only blocks under flow control the user asked for.
                guarded = tty_raw and not stdout_is_tty
                _write_all(stdout, message, stdout_stalled if guarded else None)
                continue
            control = _control(message)
            kind = control.get("type")
            if kind == "replaying":
                # Only a terminal on both ends can answer a query and have the
                # answer read as typing; a pipe gets the output untouched.
                if saved_tty is not None and stdout_is_tty:
                    replay = _ReplayFilter()
            elif kind == "replayed":
                if replay is not None:
                    _write_all(stdout, replay.finish())
                    replay = None
            elif kind == "error":
                refused = control
            elif kind == "detached":
                if isinstance(control.get("reason"), str):
                    detached_reason = control["reason"]
            elif kind == "exit":
                input_lost = control.get("input_lost") is True
                exit_code = _exit_code(message, unknown_reason.append)
                break
    except ConnectionClosed:
        pass
    except WebSocketException as e:
        # The text can carry the reason the far end closed with.
        failed = str(e)
        _die(lambda s: f"terminal connection failed: {s(failed)}")
    except KeyboardInterrupt:
        # Reachable with a non-tty stdin, and once a stalled stdout has handed
        # the terminal back; while raw, ^C is a byte to the guest.
        exit_code = 130
    finally:
        closed.set()
        if stdin_wakeup_write is not None:
            with suppress(OSError):
                os.write(stdin_wakeup_write, b"\0")
        if stdin_thread is not None:
            stdin_thread.join()
        # No producer can enqueue after the sentinel. Uninstall SIGWINCH first
        # so a resize cannot land after it. Joining makes the sender the sole
        # websocket writer all the way through its final frame; close() writes
        # a close frame and must not overlap send().
        if winch_installed and sigwinch is not None:
            # getsignal() answers None for a handler that was installed from C
            # rather than from Python — readline and ncurses both do that —
            # and signal() refuses None. Raising here would strand the terminal
            # in raw mode with every line below this one unrun.
            with suppress(TypeError, ValueError, OSError):
                signal.signal(sigwinch, saved_winch)
            winch_installed = False
        # BEFORE anything below that can block. The reader was joined two lines
        # up, so it still cannot take a keystroke meant for the parent shell —
        # and everything after this point talks to the websocket, not the
        # terminal. Left below the sender join, a send the peer had stopped
        # reading held the terminal in raw mode for as long as the process
        # lived (adversarial review, OPL-4222).
        restore_tty()
        _stop_sender(outbound, stop_sender)
        if sender_thread is not None:
            sender_thread.join(_SENDER_JOIN_TIMEOUT)
            if sender_thread.is_alive():
                # Parked in send(). Nothing else will ever end it: close() is
                # below this join by design, and the thread is a daemon that
                # would hold the process open through interpreter shutdown.
                _abort(ws)
                sender_thread.join(_SENDER_JOIN_TIMEOUT)
        for fd in (stdin_wakeup_read, stdin_wakeup_write):
            if fd is not None:
                with suppress(OSError):
                    os.close(fd)
        for signum, previous in saved_exit_handlers.items():
            signal.signal(signum, previous)
        with suppress(ConnectionClosed, OSError, WebSocketException):
            ws.close()
    # Printed only now that the terminal is its own again, and every word the
    # far end chose is escaped.
    for line in unknown_reason:
        print(line, file=sys.stderr)
    if input_lost:
        print(f"{PROG}: some pending input was not delivered to the shell", file=sys.stderr)
    if refused is not None:
        # The session was refused or closed, not dropped: "reattach" would send
        # somebody whose paste was cut short to paste it all again.
        said = refused.get("message")
        line = _shown(said) if isinstance(said, str) and said else "the terminal was refused"
        if refused.get("reason") == "input_overflow":
            line += (
                "; input already accepted may still run: check the shell before sending "
                "anything again"
            )
        if exit_code is None:
            exit_code = EXIT_STATUS_UNKNOWN
            line += f"; reporting {EXIT_STATUS_UNKNOWN}"
        print(f"{PROG}: {line}", file=sys.stderr)
    if exit_code is None:
        # The link dropped without the shell ending. The session IS still alive
        # server-side and saying so is what makes that a feature — but the
        # status is unknown, and 0 would claim the command succeeded. The
        # daemon sends its exit frame precisely "so a client can tell 'your
        # command exited' from a dropped network", and answering 0 here throws
        # away the distinction it went out of its way to draw. A script cannot reattach, and
        # a wrapper gating on this status must not ship on a build whose end
        # nobody saw (OPL-4479).
        why = f" ({_shown(detached_reason)})" if detached_reason else ""
        print(
            f"{PROG}: detached{why} — run the same command to reattach; "
            f"reporting {EXIT_STATUS_UNKNOWN}",
            file=sys.stderr,
        )
        return EXIT_STATUS_UNKNOWN
    return exit_code


# --- scp -------------------------------------------------------------------


def _remote_side(arg: str) -> tuple[str, str] | None:
    """``<computer>:<path>`` split apart, or ``None`` for a local path.

    scp's own rule: a colon marks the remote side unless a ``/`` comes before
    it, so ``./odd:name`` stays a local file.
    """
    head, sep, tail = arg.partition(":")
    if not sep or not head or "/" in head:
        return None
    if LOCAL_WINDOWS and len(head) == 1 and head.isascii() and head.isalpha():
        return None
    return head, tail


def _guest_basename(path: str) -> str:
    r"""The last component of a guest path, on the family the path is spelled in.

    Not :func:`os.path.basename`, which is the *local* machine's rule: on a
    POSIX host it does not know ``\`` is a separator, so a Windows guest's
    ``C:\Users\me\notes.txt`` comes back whole and lands in a local file
    named exactly that — one file with backslashes in its name, in the
    directory the user asked us to write into.

    But the Windows rules are just as wrong applied the other way: ``\`` and
    ``:`` are ordinary characters in a Linux filename, so reading every path as
    possibly-Windows would write ``/tmp/a:b.txt`` to a local file called
    ``b.txt`` and ``/tmp/back\slash.txt`` to one called ``slash.txt`` — the
    same silent wrong-filename outcome, on the far more common guest. So the
    path's own spelling picks the rule.
    """
    if not looks_windows_guest_path(path):
        return path.rstrip("/").rsplit("/", 1)[-1]
    tail = path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    # `C:notes.txt` is drive-relative on Windows: the drive is not part of the
    # name, and the daemon's own path rules accept the spelling.
    if len(tail) > 2 and tail[1] == ":" and tail[0].isascii() and tail[0].isalpha():
        tail = tail[2:]
    return tail


def _cmd_scp(args: argparse.Namespace) -> int:
    src, dst = _remote_side(args.src), _remote_side(args.dst)
    if (src is None) == (dst is None):
        _die("exactly one side must be a computer, spelled <computer>:/path", "invalid_arguments")
    # The flag is the platform's create-only upload. A download writes a LOCAL
    # file, which that option says nothing about, and quietly ignoring the flag
    # there would replace a file the caller asked to keep.
    if src is not None and args.no_overwrite:
        _die("--no-overwrite applies to an upload, not a download", "invalid_arguments")
    if src is not None and args.upload_id is not None:
        _die("--upload-id applies to an upload, not a download", "invalid_arguments")
    if args.upload_id is not None and not re.fullmatch(r"[a-f0-9]{32}", args.upload_id):
        _die("--upload-id must be 32 lowercase hexadecimal characters", "invalid_arguments")

    if src is not None:
        target, remote_path = src
        if not remote_path:
            _die(f"say which file: {target}:/absolute/path", "invalid_arguments")
        local = args.dst
        if os.path.isdir(local):
            basename = _guest_basename(remote_path)
            if not basename or basename in (".", "..") or os.path.basename(basename) != basename:
                _die(
                    f"{target}:{remote_path} does not name a downloadable file", "invalid_arguments"
                )
            local = os.path.join(local, basename)
        # Paged rather than read whole: the ceiling is on what one request
        # moves, so a whole-file read makes anything past 64 MiB uncopyable, and
        # a file that big is exactly what somebody reaches for scp to move.
        # download_file writes as each window lands and does not open the local
        # file until the first one has, so a refused copy still leaves whatever
        # was there alone.
        with _client() as client:
            written = _resolve(client, target).download_file(remote_path, local)
        if args.json:
            # ``confirmed``: the count is the bytes this copy wrote locally.
            _json(
                {
                    "source": f"{target}:{remote_path}",
                    "destination": local,
                    "bytes": written,
                    "confirmed": True,
                }
            )
        else:
            print(f"{target}:{remote_path} -> {local} ({written} bytes)", file=sys.stderr)
        return 0

    assert dst is not None
    target, remote_path = dst
    if not remote_path:
        _die(f"say where in the guest: {target}:/absolute/path", "invalid_arguments")
    # The guest's separator, not this machine's: `win:C:\Users\me\` names a
    # directory just as `box:/tmp/` does, and appending to a path that already
    # ends in a separator joins with whichever one the caller wrote.
    if remote_path.endswith("/") or (
        looks_windows_guest_path(remote_path) and remote_path.endswith("\\")
    ):
        remote_path += os.path.basename(args.src)
    with open(args.src, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        # Past what one request carries, or resuming one that was: the
        # resumable upload, in chunks, as ``mandala scp`` switches to it
        # (OPL-6080). Linux guests only, up to 2 GiB.
        resumable = size > FILE_SIZE_LIMIT or args.upload_id is not None
        data: bytes | None = None
        if resumable:
            if size > UPLOAD_SIZE_LIMIT:
                _die(f"{args.src} exceeds the 2 GiB upload limit", "too_large")
        else:
            # The bounded read also covers files that grow after fstat and
            # special files whose reported size is zero.
            data = f.read(FILE_SIZE_LIMIT + 1)
            if len(data) > FILE_SIZE_LIMIT:
                _die(f"{args.src} exceeds the 64 MiB file-transfer limit", "too_large")
        cleanup_upload_id: str | None = None
        with _client() as client:
            computer = _resolve_to_change(client, target)
            if resumable and (computer.os == "windows" or looks_windows_guest_path(remote_path)):
                if size > FILE_SIZE_LIMIT:
                    _die(
                        f"{args.src} exceeds the 64 MiB file-transfer limit; larger uploads "
                        "are Linux only",
                        "too_large",
                    )
                _die(
                    "--upload-id resumes a resumable upload, which is for Linux computers only; "
                    "leave it out to send this file in one request",
                    "invalid_arguments",
                )
            try:
                if data is None:
                    try:
                        progress = computer.upload_file(
                            remote_path,
                            f,
                            size=size,
                            upload_id=args.upload_id,
                            overwrite=not args.no_overwrite,
                        )
                    except KeyboardInterrupt as stopped:
                        # Ctrl-C is still 130, but the staged chunks outlive it
                        # and only their upload id reaches them again.
                        return _upload_interrupted(stopped, args.json)
                    sent = size
                    stored: int | None = progress.offset
                    # The receipt outlives the file it describes and holds
                    # nothing worth keeping once the file is published.
                    # Without waking a computer that slept since.
                    try:
                        computer.cancel_file_upload(remote_path, progress.upload_id, no_wake=True)
                    except MandalaError:
                        cleanup_upload_id = progress.upload_id
                    except KeyboardInterrupt:
                        return _cleanup_interrupted(progress.upload_id, args.json)
                else:
                    sent = len(data)
                    stored = computer.write_file(remote_path, data, overwrite=not args.no_overwrite)
            except FileExistsError as e:
                # Only THIS upload is known to have written nothing: an earlier
                # attempt whose answer was lost may have written the file itself.
                _die(
                    f"{target}:{remote_path} already exists; this upload wrote nothing. If an "
                    "earlier attempt's outcome was unknown, the file may be yours: read it and "
                    "compare before choosing another path or dropping --no-overwrite to replace "
                    f"it.{_staging_note(e)}",
                    "exists",
                    _upload_ids(e),
                )
            except CreateOnlyConflictError as e:
                # No usable reason, so nothing here says the path is taken, nor that
                # this upload wrote nothing: without the platform's word, a 409 (JSON
                # or not) may come from a hop that had already forwarded the write.
                _die(
                    f"{target}:{remote_path}: the create-only upload was refused as a conflict, "
                    "reason unknown; whether this upload wrote anything is unconfirmed. Do not "
                    "send the same upload again blind: read "
                    "the remote path to see what is there before choosing another path or "
                    f"dropping --no-overwrite.{_staging_note(e)}",
                    "conflict",
                    _upload_ids(e),
                )
    # A count that differs from what was sent means the guest holds something
    # other than this file: refused in both modes, as ``mandala scp`` refuses
    # it, so ``confirmed: true`` always means the platform counted every byte.
    if stored is not None and stored != sent:
        _die(
            f"upload was incomplete: sent {sent} bytes but the guest reported {stored}",
            "invalid_arguments",
        )
    if args.json:
        # ``bytes`` is what was sent; ``confirmed`` says whether the platform
        # reported a count of what it wrote (one that matched, as checked
        # above), as ``mandala scp --json`` says it. A platform that reports
        # none is not evidence that everything landed.
        result: dict[str, Any] = {
            "source": args.src,
            "destination": f"{target}:{remote_path}",
            "bytes": sent,
            "confirmed": stored is not None,
        }
        # The file is published; only its upload receipt was left behind.
        if cleanup_upload_id is not None:
            result["cleanup_upload_id"] = cleanup_upload_id
        _json(result)
    else:
        print(f"{args.src} -> {target}:{remote_path} ({sent} bytes)", file=sys.stderr)
        if cleanup_upload_id is not None:
            print(
                f"{PROG}: the file is in place, but its upload receipt "
                f"{cleanup_upload_id} could not be removed; it holds guest disk until "
                "it is cancelled",
                file=sys.stderr,
            )
    return 0


def _upload_interrupted(stopped: KeyboardInterrupt, as_json: bool) -> int:
    """Report a resumable upload stopped with Ctrl-C, naming its upload id; 130."""
    upload_id = getattr(stopped, "upload_id", None)
    message = "interrupted"
    if isinstance(upload_id, str):
        message = (
            f"upload {_printable(upload_id)} interrupted; resume it by sending the same scp "
            f"again with --upload-id {_printable(upload_id)} and the unchanged file"
        )
    if as_json:
        info: dict[str, Any] = {"code": "cancelled", "message": message}
        if isinstance(upload_id, str):
            info["upload_id"] = upload_id
        _json_failure(info)
    else:
        print(f"{PROG}: {message}", file=sys.stderr)
    return 130


def _cleanup_interrupted(upload_id: str, as_json: bool) -> int:
    """Ctrl-C while removing a published upload's receipt: the file is in place,
    and the receipt's id is reported so it can still be removed; 130."""
    message = (
        f"the file is in place, but removing its upload receipt {_printable(upload_id)} was "
        "interrupted; it holds guest disk until it is cancelled"
    )
    if as_json:
        _json_failure(
            {
                "code": "cancelled",
                "message": message,
                "upload_id": upload_id,
                "upload_complete": True,
            }
        )
    else:
        print(f"{PROG}: {message}", file=sys.stderr)
    return 130


def _upload_ids(err: BaseException) -> dict[str, str]:
    """``{"upload_id": ...}`` for a refused resumable upload, else nothing."""
    upload_id = getattr(err, "upload_id", None)
    return {"upload_id": upload_id} if isinstance(upload_id, str) else {}


def _staging_note(err: BaseException) -> str:
    """For a refused resumable upload: the id whose staging may need removing."""
    upload_id = getattr(err, "upload_id", None)
    if not isinstance(upload_id, str):
        return ""
    return f" Upload {_printable(upload_id)} may have staged data on the guest."


# --- entry -----------------------------------------------------------------


# --- webhooks --------------------------------------------------------------


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    """Columns padded to their widest cell, the last one unpadded.

    Two spaces between columns and no border, which is what every tool a
    person pipes into ``awk`` prints, and the last column left ragged so a long
    URL does not pad every other row out to its width.

    Every cell is escaped with :func:`_printable` before it is measured: each
    one is the platform's text (a name somebody chose, an id, a timestamp, a
    URL, an error), and a newline in one would forge a row, an escape sequence
    would drive the terminal and a right-to-left override would reverse the
    rest of the row. Escaping twice changes nothing, so a cell the caller
    already escaped is printed as it was.
    """
    table = [list(header), *[[_printable(cell) for cell in r] for r in rows]]
    widths = [max(len(row[i]) for row in table) for i in range(len(header))]
    lines = []
    for row in table:
        cells = [cell.ljust(widths[i]) for i, cell in enumerate(row[:-1])]
        lines.append("  ".join([*cells, row[-1]]).rstrip())
    return "\n".join(lines)


def _json(value: Any) -> None:
    # Masked before it is encoded, each string as a whole, and then written
    # past the mask over stdout: an escape JSON writes inside a string would
    # hide a key from it, and a short key could match a number.
    print(json.dumps(_redacted(value, _MASK), indent=2, sort_keys=True), file=_unmasked(sys.stdout))


def _webhook_rows(hooks: Sequence[Webhook]) -> str:
    rows = []
    for w in hooks:
        state = "on" if w.enabled else f"off ({w.disabled_reason or 'unknown'})"
        status = "-" if w.last_status is None else str(w.last_status)
        events = "*" if not w.events else ",".join(w.events)
        rows.append((w.id, state, status, events, w.url))
    return _table(("ID", "ENABLED", "LAST", "EVENTS", "URL"), rows)


def _delivery_rows(deliveries: Sequence[WebhookDelivery]) -> str:
    rows = []
    for d in deliveries:
        outcome = d.last_error or ("-" if d.last_status is None else f"status {d.last_status}")
        rows.append((d.id, d.state, str(d.attempts), d.event_type, d.computer or "-", outcome))
    return _table(("ID", "STATE", "TRIES", "EVENT", "COMPUTER", "OUTCOME"), rows)


def _secret_once(kind: str) -> None:
    print(
        f"{PROG}: the secret above is shown once — store it now. {kind} it is not "
        f"readable again; `{PROG} webhooks rotate` mints another.",
        file=sys.stderr,
    )


def _cmd_webhooks_list(args: argparse.Namespace) -> int:
    with _client() as client:
        hooks = client.webhooks.list()
    if args.json:
        _json([w.raw for w in hooks])
    elif hooks:
        print(_webhook_rows(hooks))
    else:
        print("no webhooks", file=sys.stderr)
    return 0


def _cmd_webhooks_create(args: argparse.Namespace) -> int:
    with _client() as client:
        created = client.webhooks.create(
            args.url,
            description=args.description,
            events=args.event,
            computers=args.computer,
            enabled=False if args.disabled else None,
        )
    _json(created.raw)
    _secret_once("After")
    return 0


def _cmd_webhooks_get(args: argparse.Namespace) -> int:
    with _client() as client:
        _json(client.webhooks.get(args.id).raw)
    return 0


def _cmd_webhooks_update(args: argparse.Namespace) -> int:
    # `[]` is how a filter is CLEARED — "every type", "every computer in
    # scope" — and a repeatable flag cannot spell an empty list, so each has a
    # word for it. Both together is a contradiction and argparse refuses it.
    events = [] if args.all_events else args.event
    computers = [] if args.all_computers else args.computer
    enabled = True if args.enable else (False if args.disable else None)
    with _client() as client:
        updated = client.webhooks.update(
            args.id,
            url=args.url,
            description=args.description,
            events=events,
            computers=computers,
            enabled=enabled,
        )
    _json(updated.raw)
    return 0


def _cmd_webhooks_delete(args: argparse.Namespace) -> int:
    with _client() as client:
        client.webhooks.delete(args.id)
    if args.json:
        _json({"id": args.id, "deleted": True})
    else:
        print(f"deleted {args.id}")
    return 0


def _cmd_webhooks_rotate(args: argparse.Namespace) -> int:
    with _client() as client:
        rotated = client.webhooks.rotate(args.id)
    _json(rotated.raw)
    _secret_once("The old secret is honoured for 24 hours;")
    return 0


def _cmd_webhooks_test(args: argparse.Namespace) -> int:
    with _client() as client:
        delivery = client.webhooks.test(args.id)
    _json(delivery.raw)
    print(
        f"{PROG}: queued, not finished — `{PROG} webhooks deliveries {args.id}` says what "
        "the endpoint answered.",
        file=sys.stderr,
    )
    return 0


def _cmd_webhooks_deliveries(args: argparse.Namespace) -> int:
    with _client() as client:
        deliveries = client.webhooks.deliveries(
            args.id, before=args.before, limit=args.limit, state=args.state
        )
    if args.json:
        _json([d.raw for d in deliveries])
    elif deliveries:
        print(_delivery_rows(deliveries))
    else:
        print("no deliveries", file=sys.stderr)
    return 0


def _secret_rows(secrets: Sequence[Secret]) -> str:
    rows = [
        (
            x.id,
            x.name,
            x.workspace_id or "account",
            x.revision_id,
            x.last_used_at or "never",
            x.updated_at,
        )
        for x in secrets
    ]
    return _table(("ID", "NAME", "SCOPE", "REVISION", "LAST USED", "UPDATED"), rows)


def _cmd_secrets_list(args: argparse.Namespace) -> int:
    with _client() as client:
        listed = client.secrets.list(workspace_id=_scope(args, mutating=False))
    if args.json:
        _json(listed.raw)
    elif listed.secrets:
        print(_secret_rows(listed.secrets))
    else:
        print("no secrets", file=sys.stderr)
    return 0


def _secret_value(keep_newline: bool) -> str:
    """The value to store: stdin when it is not a terminal, else a silent prompt.

    Never an argument. A value on the command line is in the shell's history
    and in every process listing for as long as the command runs.

    One trailing newline is taken off what stdin carried, because ``echo`` and
    a file saved by an editor both add one that is not part of the value;
    ``--keep-newline`` keeps it.
    """
    if sys.stdin is None or not sys.stdin.isatty():
        data = sys.stdin.buffer.read() if sys.stdin is not None else b""
        decoded: str | None = None
        try:
            decoded = data.decode("utf-8")
        except UnicodeDecodeError:
            pass
        if decoded is None:
            _die("the value on stdin is not UTF-8 text", "invalid_arguments")
        value = decoded
        if not keep_newline:
            # "\n" or "\r\n", and never a lone "\r": that one is part of the value.
            if value.endswith("\r\n"):
                value = value[:-2]
            elif value.endswith("\n"):
                value = value[:-1]
    else:
        import getpass

        value = getpass.getpass("value (not echoed): ")
    # Strict in both modes, and before any request: a prompt can hand back
    # undecodable bytes as lone surrogates, and those must be refused here
    # rather than stored as something the person did not type.
    valid = True
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        valid = False
    if not valid:
        _die("the value is not valid UTF-8 text", "invalid_arguments")
    if not value:
        _die("no value given — pipe it on stdin, or type it at the prompt", "invalid_arguments")
    return value


def _cmd_secrets_set(args: argparse.Namespace) -> int:
    """``secrets set NAME``: create the secret, or replace its value.

    A NAME that :func:`_looks_like_secret_value` flags — the value typed where
    the name goes, ``secrets set "$GITHUB_TOKEN"`` — is refused before the
    value is read and before any request, and never repeated: sent, it would be
    stored as a name every member of the scope can read, and printed back.
    ``--no-value-check`` sends a real name the check misreads.
    """
    if not args.no_value_check and _looks_like_secret_value(args.name.strip(_JS_TRIM)):
        _die(
            "the NAME given to secrets set looks like a secret's value, not a name; nothing was "
            "sent. Give the name as NAME and pipe the value on stdin or type it at the prompt; "
            "if it is a name after all, send it as typed with --no-value-check",
            "invalid_arguments",
        )
    value = _secret_value(args.keep_newline)
    workspace = _scope(args)
    with _client() as client:
        stored = client.secrets.set(args.name, value, workspace_id=workspace)
    if args.json:
        _json(stored.raw)
    else:
        print(
            f"stored {_shown(stored.name)}  {_shown(stored.id)}  "
            f"revision {_shown(stored.revision_id)}"
        )
    return 0


def _secret_to_remove(listed: Sequence[Secret], name: str) -> Secret | None:
    """The secret ``rm NAME`` means: an exact name first, and never a guess.

    An exact name wins outright. Otherwise the name matched ignoring ASCII case
    (how the platform keeps names unique) and a secret whose id is ``name`` are
    both candidates, and two different candidates are refused rather than one
    picked: a name can be spelled like another secret's id.
    """
    exact = next((x for x in listed if x.name == name.strip(_JS_TRIM)), None)
    if exact is not None:
        return exact
    by_name = _named_secret(listed, name)
    by_id = next((x for x in listed if x.id == name), None)
    if by_name is not None and by_id is not None and by_name.id != by_id.id:
        # Quoted only when safe to repeat: the operand may be the value itself.
        typed = _quoted_operand(name) or "that name or id"
        _die(
            lambda s: (
                f"{typed} is both a name ({s(by_name.name)}, {s(by_name.id)}) and another "
                "secret's id; give the exact name"
            ),
            "ambiguous_secret",
        )
    return by_name or by_id


_SECRET_ID = re.compile(r"csec-[0-9a-f]{16}")


#: How many times ``secrets rm`` reads a secret again when its revision moved
#: between the read and the delete (the TypeScript CLI's ``REVISION_ATTEMPTS``).
_REVISION_ATTEMPTS = 3

# --- whether a NAME is a secret's value typed where the name goes -------------
#
# A port of the TypeScript CLI's ``looksLikeSecretValue`` (src/cli-secrets.ts),
# rule for rule, so ``mandala secrets set "$GITHUB_TOKEN"`` and ``mandala-py
# secrets set "$GITHUB_TOKEN"`` refuse the same operands. The vectors its tests
# pin are copied into tests/test_cli_secrets.py; change both together. Every
# pattern is ASCII-only and spelled without ``re.IGNORECASE`` (which folds
# Unicode in Python and not in JavaScript), and ``\Z`` stands for JavaScript's
# ``$``, which without the ``m`` flag matches only at the very end.

#: The prefixes credential issuers put on their tokens: GitHub, OpenAI and
#: Stripe style ``sk-``/``sk_live_``, Slack, GitLab, Google, Hugging Face, npm,
#: PyPI, SendGrid, DigitalOcean, Shopify, xAI, Groq, Replicate, Linear, Square,
#: Perplexity, and a JWT's encoded header.
_TOKEN_PREFIX = re.compile(
    r"(?:gh[pousr]_|github_pat_|sk-|sk_(?:live|test)_|rk_(?:live|test)_|xox[abeprs]-|xapp-"
    r"|glpat-|AIza|hf_|npm_|pypi-|SG\.|dop_v1_|shp(?:at|ca|pa|ss)_|xai-|gsk_|r8_|lin_api_"
    r"|sq0(?:atp|csp)-|pplx-|eyJ)"
)

#: An AWS access key id, which is shaped exactly like a variable name.
_AWS_KEY_ID = re.compile(r"(?:AKIA|ASIA)[A-Z0-9]{16}")

#: A UUID, the whole of some providers' API keys, and a valid file name.
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")

#: Standard-alphabet base64 of twenty characters or more, padding and all.
#: URL-safe base64 reads as a name's separators, and a key under twenty
#: characters is too short to tell from a name, so neither is caught.
_BASE64 = re.compile(r"[A-Za-z0-9+/]{20,}={0,2}")

#: A camel-case run cut into its segments: an acronym's plural, a word with
#: or without its capital, or an acronym.
_CAMEL_SEGMENT = re.compile(r"[A-Z]{2,}s(?![a-z])|[A-Z]?[a-z]+|[A-Z]+(?![a-z])")

#: Two-letter words a camel-case name really holds (``Id``, ``Db``, the ``Ed``
#: of ``Ed25519``): the only pairs :func:`_word_segment` takes.
_SHORT_WORDS = frozenset(
    (  # noqa: SIM905 - one string reads as the list it is
        "ad ai an as at az be by ca cd cf ci db dc de do dr ec ed eu ex fr gc gh gl go hr id if "
        "in io ip is it jp js kv lb me ml mq ms mx my nd no of ok on or os pg pk pr py qa rb "
        "re ro rw rx sa sf so tf to ts tx ui uk up us ux vm vs we wg wp ws"
    ).split()
)

#: Words the spelling rules of :func:`_word_segment` would refuse: vowelless
#: abbreviations (``Http``, ``Ssl``) and names spelled against English.
_KNOWN_WORDS = frozenset(
    (  # noqa: SIM905 - one string reads as the list it is
        "acr aks alb bgp cdn cfg cmd cms cpp cpu crl crm crt csr csrf csv ctx dbt dkim dns dsn dst "
        "ecr ecs eks elb ftp gcp gcr gcs ghcr gke gpg gpt gpu grpc hsm html http https jwks jwt "
        "kdf kms ldap lfs llm mcp mfa mgmt mqtt msg mtls nfs nlb nlp npm ntp ocsp pbkdf pdf pfx "
        "pgp pkg pkcs pki png pnpm prd psk pwd rbac rds rpc rsa rtc scp sdk ses sftp smb sms smtp "
        "sns spf sql sqs src ssh ssl ssm sso stg sts svc svg svn tcp tls tmp tpm tpu ttl txt udp "
        "vcs vlan vpc vpn vxlan waf wss xml xsrf xss zfs "
        "etcd graphql groq jfrog mysql nginx pgbackrest pgbouncer qdrant rabbitmq"
    ).split()
)

#: The consonants that follow each consonant inside English words (``y``
#: counts as a vowel), and each one ahead of a plural ``s``.
_CONSONANT_PAIRS = frozenset(
    first + following
    for first, nexts in {
        "b": "bcdhjlmnprstv",
        "c": "chklnqrst",
        "d": "bcdfghjlmnprsvw",
        "f": "flrst",
        "g": "bdghlmnrstw",
        "h": "bdflmnprstw",
        "j": "s",
        "k": "bfhlmnrstw",
        "l": "bcdfghklmnprstvw",
        "m": "bflmnps",
        "n": "bcdfghjklmnpqrstvwz",
        "p": "bfhlmnprstw",
        "r": "bcdfghjklmnpqrstvw",
        "s": "bcdfghklmnpqrstw",
        "t": "bcdfghlmnprstwz",
        "v": "s",
        "w": "bdfhklmnrst",
        "x": "chpst",
        "z": "lsz",
    }.items()
    for following in nexts
)

#: The two consonants an English word opens with.
_ONSETS = frozenset(
    (  # noqa: SIM905 - one string reads as the list it is
        "bh bl br ch cl cn cr ct cz dh dr dw fl fr gh gl gn gr kh kl kn kr mn ph pl pn pr ps pt "
        "rh sc sh sk sl sm sn sp sq st sw th tr ts tw wh wr"
    ).split()
)


def _entropy(text: str) -> float:
    """Shannon entropy, in bits per character."""
    bits = 0.0
    for n in Counter(text).values():
        bits -= (n / len(text)) * math.log2(n / len(text))
    return bits


def _letter_share(run: str, words: Sequence[str]) -> float:
    """The share of ``run``'s letters that sit in ``words``, pieces of it."""
    letters = len(re.sub(r"[0-9]", "", run))
    return len("".join(words)) / letters if letters else 0


def _camel_words(run: str) -> bool:
    """Whether a run holding both cases reads as camel-case words rather than
    at random: 65% of its letters in words, or — once two capitalised words
    with a vowel hold 40% of them — 65% in words and acronyms together."""
    if _letter_share(run, re.findall(r"[A-Z]?[a-z]{2,}", run)) >= 0.65:
        return True
    words = [w for w in re.findall(r"[A-Z][a-z]{2,}", run) if re.search(r"[aeiou]", w)]
    return (
        len(words) >= 2
        and _letter_share(run, words) >= 0.4
        and _letter_share(
            run, re.findall(r"[A-Z]?[a-z]{2,}|[A-Z]{2,}(?=[A-Z][a-z]{2}|[0-9]|\Z)", run)
        )
        >= 0.65
    )


def _oddities(word: str) -> int:
    """How far a lowercased segment strays from English spelling."""
    count = 1 if re.match(r"[^aeiouy]{2}", word) and word[:2] not in _ONSETS else 0
    for run in re.findall(r"[^aeiouy]{2,}", word):
        for i in range(len(run) - 1):
            if run[i : i + 2] not in _CONSONANT_PAIRS:
                count += 1
    return count + len(re.findall(r"q(?![ul])", word))


def _word_segment(segment: str, last: bool) -> bool:
    """Whether one camel-case segment of a name reads as a word."""
    if len(segment) == 1:
        return bool(re.search(r"[AEIOUaeiou]", segment)) or (
            last and bool(re.search(r"[A-Z]", segment))
        )
    if re.search(r"^[A-Z]+\Z|^[A-Z]{2,}s\Z", segment):
        return True
    word = segment.lower()
    if word in _KNOWN_WORDS:
        return True
    if len(word) == 2:
        return word in _SHORT_WORDS
    if not re.search(r"[aeiouy]", word):
        return False
    return _oddities(word) <= (1 if len(word) >= 4 else 0)


def _prefixed_words(run: str) -> bool:
    """Whether a digit-free run after a known token prefix reads as camel-case
    words, every segment of it a word."""
    if not _camel_words(run):
        return False
    segments = _CAMEL_SEGMENT.findall(run)
    return all(_word_segment(s, i == len(segments) - 1) for i, s in enumerate(segments))


def _random_run(run: str) -> bool:
    """Whether one run of letters and digits reads as random rather than as words."""
    classes = sum(1 for c in (r"[a-z]", r"[A-Z]", r"[0-9]") if re.search(c, run))
    if len(run) < 20 or classes < 2 or _entropy(run) < 3:
        return False
    hexed = re.search(r"[0-9a-f]{20,}|[0-9A-F]{20,}", run)
    if hexed and re.search(r"[0-9]", hexed.group(0)) and re.search(r"[a-fA-F]", hexed.group(0)):
        return True
    if re.search(r"[a-z]", run) and re.search(r"[A-Z]", run):
        return not _camel_words(run)
    letters = len(re.sub(r"[0-9]", "", run))
    runs = re.findall(r"[a-z]+|[A-Z]+|[0-9]+", run)
    vowels = len(re.findall(r"[aeiouAEIOU]", run))
    return len(run) / len(runs) < 3.2 and vowels / letters < 0.3


def _name_piece(piece: str) -> bool:
    """Whether one piece of a base64-shaped string, between ``/`` and ``+``,
    reads as a name's."""
    if len(piece) <= 4 or re.fullmatch(r"[a-z0-9]+|[A-Z0-9]+", piece):
        return True
    if not re.search(r"[a-z]", piece) or not re.search(r"[A-Z]", piece):
        return False
    # A leading acronym (``APIKey``, ``HMACKey``) is one word, as a camel-case
    # name spells it, so it goes before the words are read.
    letters = re.sub(r"[0-9]+", "", piece)
    if _camel_words(re.sub(r"^[A-Z]+(?=[A-Z][a-z])", "", letters, count=1)):
        return True
    segments = [s for run in re.split(r"[0-9]+", piece) for s in _CAMEL_SEGMENT.findall(run)]
    # A two-letter word ahead of one acronym (``MySQLURL``) holds no word of
    # three letters, so it is taken by its shape alone.
    short_word_acronym = bool(re.fullmatch(r"[A-Z][a-z][A-Z]{3,}", piece))
    return (
        short_word_acronym or any(re.fullmatch(r"[A-Z]?[a-z]{2,}", s) for s in segments)
    ) and all(_word_segment(s, i == len(segments) - 1) for i, s in enumerate(segments))


def _base64_value(text: str) -> bool:
    """Whether a base64 string that ``/`` or ``+`` cut into short runs is random."""
    if not _BASE64.fullmatch(text) or not re.search(r"[+/]", text):
        return False
    if all(_name_piece(p) for p in re.split(r"[+/]", text)):
        return False
    return _random_run(re.sub(r"[+/=]", "", text))


def _looks_like_secret_value(text: str) -> bool:
    """Whether ``text`` looks like a secret's VALUE rather than a name: a known
    token prefix ahead of a token body, an AWS key id, a UUID, a random-looking
    run, or random base64 — bare, quoted, after ``Bearer `` or ``NAME=``.

    Best-effort, and erring toward names: a real name it misreads is sent with
    ``--no-value-check``.
    """
    prefix = _TOKEN_PREFIX.match(text)
    if prefix:

        def token_body(run: str) -> bool:
            if len(run) < 12:
                return False
            # Up to four digits closing it are a name's version or year.
            core = re.sub(r"[0-9]{1,4}\Z", "", run, count=1)
            return bool(re.search(r"[0-9]", core)) or (
                bool(re.search(r"[a-z]", core))
                and bool(re.search(r"[A-Z]", core))
                and not _prefixed_words(core)
            )

        if any(token_body(r) for r in re.split(r"[^A-Za-z0-9]+", text[prefix.end() :])):
            return True
    return (
        bool(_UUID.search(text))
        or any(_AWS_KEY_ID.fullmatch(r) or _random_run(r) for r in re.split(r"[^A-Za-z0-9]+", text))
        or any(_base64_value(p) for p in re.split(r"[^A-Za-z0-9+/=]+|=+(?=[A-Za-z0-9+/])", text))
    )


def _quoted_operand(typed: str) -> str | None:
    """A secret's name or id as typed, quoted for a message to repeat, or
    ``None`` when it may be a value typed where the name was meant: then the
    message says "that name or id" instead.

    Quoted only when it is shaped like an id, or when it is a name the platform
    would take that :func:`_looks_like_secret_value` does not flag. Quoted with
    :func:`repr`, as this CLI's messages always quoted it; a terminal line
    still escapes what it prints.
    """
    if _SECRET_ID.fullmatch(typed):
        return repr(typed)
    try:
        _api.secret_name(typed)
    except (TypeError, ValueError):
        return None
    if _looks_like_secret_value(typed.strip(_JS_TRIM)):
        return None
    return repr(typed)


def _cmd_secrets_get(args: argparse.Namespace) -> int:
    """``secrets get NAME``: one secret's metadata, found as ``rm`` finds one.

    By name or id in the scope's listing first, so a name works and a name that
    also spells another secret's id is refused rather than guessed; then read
    by id. An id the listing does not hold is read as typed, and the platform's
    404 says whether it is there. Never a value: the platform answers none.
    """
    workspace = _scope(args, mutating=False)
    with _client() as client:
        listed = client.secrets.list(workspace_id=workspace).secrets
        found = _secret_to_remove(listed, args.name)
        if found is None and not _SECRET_ID.fullmatch(args.name):
            # Not repeated: what was typed as the name may be the value itself.
            scope = f"workspace {workspace}" if workspace else "the account-wide scope"
            _die(f"no secret with that name or id in {scope}", "not_found")
        secret = client.secrets.get(
            found.id if found is not None else args.name, workspace_id=workspace
        )
    if args.json:
        _json(dict(secret.raw))
        return 0
    rows = [
        (
            secret.id,
            _printable(secret.name),
            secret.workspace_id or "account",
            secret.revision_id,
            secret.created_at,
            secret.updated_at,
            secret.last_used_at or "never",
        )
    ]
    print(_table(("ID", "NAME", "SCOPE", "REVISION", "CREATED", "UPDATED", "LAST USED"), rows))
    return 0


def _no_secret_named(typed: str, scope: str) -> NoReturn:
    """Refuse ``typed`` as not found in ``scope``, repeating it only when
    :func:`_quoted_operand` finds it safe to: it may be the value itself."""
    quoted = _quoted_operand(typed)
    if quoted is None:
        _die(f"no secret with that name or id in {scope}", "not_found")
    shown = quoted
    _die(lambda s: f"no secret named {s(shown)} in {scope}", "not_found")


def _secret_moved(typed: str, first: str, now: str) -> NoReturn:
    """Refuse a ``secrets rm`` retry whose ``typed`` now resolves to secret
    ``now`` rather than ``first``, the one the first read chose. ``typed`` is
    repeated only when :func:`_quoted_operand` finds it safe to."""
    shown = _quoted_operand(typed) or "that name or id"
    _die(
        lambda s: (
            f"{shown} changed while it was being removed: it named secret {s(first)} "
            f"and now names {s(now)}; nothing was deleted, run the command again"
        ),
        "conflict",
    )


def _cmd_secrets_rm(args: argparse.Namespace) -> int:
    """``secrets rm NAME``: delete a secret, by name or id, at the revision read.

    A revision that moved between the read and the delete (somebody replaced
    it first) is read again and the delete sent again, up to
    :data:`_REVISION_ATTEMPTS` times in all, as the TypeScript CLI does.

    A retry deletes only the secret the first read chose. If ``NAME`` now
    resolves to a different secret (somebody created one named like the
    chosen secret's id, say), nothing more is deleted and the command fails.
    """
    workspace = _scope(args)
    scope = f"workspace {workspace}" if workspace else "the account-wide scope"
    removed: Secret | None = None
    chosen: str | None = None
    with _client() as client:
        attempt = 0
        while removed is None:
            attempt += 1
            listed = client.secrets.list(workspace_id=workspace).secrets
            found = _secret_to_remove(listed, args.name)
            if found is None:
                _no_secret_named(args.name, scope)
            if chosen is None:
                chosen = found.id
            elif found.id != chosen:
                _secret_moved(args.name, chosen, found.id)
            try:
                client.secrets.delete(
                    found.id, revision_id=found.revision_id, workspace_id=workspace
                )
            except ConflictError:
                if attempt >= _REVISION_ATTEMPTS:
                    raise
                continue
            removed = found
    # A name that looks like a value (a token stored as a name by mistake, the
    # likeliest reason to delete it) is left out rather than printed whole, in
    # JSON too.
    safe = _quoted_operand(removed.name) is not None
    if args.json:
        _json(
            {"id": removed.id, "name": removed.name, "deleted": True}
            if safe
            else {"id": removed.id, "deleted": True}
        )
    elif not safe:
        print(f"deleted {_shown(removed.id)}")
    else:
        print(f"deleted {_shown(removed.name)}  {_shown(removed.id)}")
    return 0


def _secrets_parser(sub: Any) -> None:
    store = sub.add_parser("secrets", help="the account's secret store")
    verbs = store.add_subparsers(dest="verb", required=True)
    scope = (
        "the workspace (default: the saved profile's workspace from `workspaces use`, "
        "else the account-wide secrets)"
    )

    listing = verbs.add_parser("list", help="names, ids and revisions — never values")
    listing.add_argument("--workspace", metavar="ID", help=scope)
    listing.add_argument("--json", action="store_true", help="the listing as JSON")
    listing.set_defaults(fn=_cmd_secrets_list)

    put = verbs.add_parser(
        "set",
        help="create a secret, or replace its value; the value is read from stdin or a prompt",
    )
    put.add_argument("name", metavar="NAME")
    put.add_argument("--workspace", metavar="ID", help=scope)
    put.add_argument(
        "--keep-newline",
        action="store_true",
        help="keep a trailing newline on the value read from stdin",
    )
    put.add_argument(
        "--no-value-check",
        action="store_true",
        help="send NAME as typed, even one that looks like a secret's value rather than a name",
    )
    put.add_argument("--json", action="store_true", help="the stored secret as JSON")
    put.set_defaults(fn=_cmd_secrets_set)
    put.unnamed_hint = "secrets set reads the value from stdin or a prompt"

    get = verbs.add_parser(
        "get", help="one secret's metadata, by name or id: id, revision, dates — never its value"
    )
    get.add_argument("name", metavar="NAME")
    get.add_argument("--workspace", metavar="ID", help=scope)
    get.add_argument("--json", action="store_true", help="the secret as JSON")
    get.set_defaults(fn=_cmd_secrets_get)

    rm = verbs.add_parser(
        "rm",
        help="delete a secret, by name or id; suspended sessions and memory snapshots "
        "that hold it are lost",
        description="Delete a secret, by name or id. A suspended session or memory snapshot "
        "saved while the secret was bound can never be resumed or restored after the delete, "
        "even if the computer is unbound first. A computer whose egress proxy signs in with "
        "the secret has every new connection refused until its proxy is saved naming a secret "
        "that exists.",
    )
    rm.add_argument("name", metavar="NAME")
    rm.add_argument("--workspace", metavar="ID", help=scope)
    rm.add_argument(
        "--json", action="store_true", help="the result as JSON; a name like a value is left out"
    )
    rm.set_defaults(fn=_cmd_secrets_rm)
    for verb in (store, listing, put, get, rm):
        verb.quotes_input = False


# --- who you are, API keys, logout (platform OPL-5053) -----------------------


def _printable(s: str) -> str:
    """``s`` with each control character written out as a visible escape.

    C0, DEL, C1, the bidi marks, embeddings, overrides and isolates (U+061C,
    U+200E, U+200F, U+202A-U+202E, U+2066-U+2069) and the two Unicode line
    separators (U+2028, U+2029) each become a ``\\uXXXX`` escape with four
    lowercase hex digits (a newline prints as ``\\u000a``, ESC as ``\\u001b``,
    U+202E as ``\\u202e``), with no quotes around the result; anything else is
    left alone. That is the TypeScript CLI's set and spelling, plus the two
    line separators, which it leaves alone. For names somebody chose (a key, a
    workspace, a person, an account), printed to a terminal where a newline
    would forge a row, an escape sequence would drive the terminal and a
    right-to-left override would visually reverse the rest of the row. The
    escapes hold no control character, so escaping twice changes nothing.
    ``--json`` output needs none of this: JSON escapes them already.
    """
    return _CONTROL_CHARS.sub(lambda m: f"\\u{ord(m[0]):04x}", s)


_CONTROL_CHARS = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]"
)


def _key_scope(k: ApiKey) -> str:
    if k.workspace_id is None:
        return "account-wide"
    return f"workspace {_printable(k.workspace_name or '?')} ({_printable(k.workspace_id)})"


def _api_key_rows(keys: Sequence[ApiKey]) -> str:
    rows = [
        (
            k.id,
            _printable(k.name or "(unnamed)"),
            _printable(k.prefix),
            _key_scope(k),
            "yes" if k.manage_keys else "no",
            k.last_used_at or "never",
            _printable(k.minted_by_key_id) if k.minted_by_key_id else "-",
            _printable(k.expires_at) if k.expires_at else "never",
            ",".join(_printable(c) for c in k.computer_ids) if k.computer_ids else "all",
        )
        for k in keys
    ]
    headers = ("ID", "NAME", "PREFIX", "SCOPE", "MANAGES KEYS", "LAST USED", "MINTED BY")
    return _table((*headers, "EXPIRES", "COMPUTERS"), rows)


def _whoami_person_account(w: Whoami) -> list[str]:
    """The person and account lines of ``whoami``.

    The platform withholds the user's name and email and the account's name and
    plan from a workspace-scoped key (it is the credential handed to an end
    customer), so for one of those an empty field is left out and named at the
    end of its line rather than printed as ``<>``, ``(unnamed)`` or ``plan ,``.
    An unscoped answer prints exactly as it always has. The lines are raw:
    :func:`_whoami_lines` escapes each one whole.
    """
    user, account = w.user, w.account
    if w.workspace is None:
        # Never null for an unscoped key; "?" rather than "None" if it ever is.
        email = user.email or "?"
        who = f"{user.name} <{email}>" if user.name else f"<{email}>"
        return [
            f"{who} ({user.id})",
            (
                f"Account: {account.name or '(unnamed)'} ({account.id}), "
                f"plan {account.plan or '?'}, {account.status}"
            ),
        ]

    def withheld(fields: list[str]) -> str:
        return f" ({' and '.join(fields)} withheld from a workspace-scoped key)" if fields else ""

    if user.name or user.email:
        name = f"{user.name} " if user.name else ""
        email = f"<{user.email}> " if user.email else ""
        person = f"{name}{email}({user.id})"
    else:
        person = f"User {user.id}"
    acct = f"{account.name} ({account.id})" if account.name else account.id
    plan = f", plan {account.plan}" if account.plan else ""
    return [
        person + withheld([f for f, v in (("name", user.name), ("email", user.email)) if not v]),
        f"Account: {acct}{plan}, {account.status}"
        + withheld([f for f, v in (("name", account.name), ("plan", account.plan)) if not v]),
    ]


def _whoami_lines(w: Whoami) -> list[str]:
    """The lines of ``whoami``, each escaped whole with :func:`_printable`.

    Every field comes from the platform's answer, the ids, status and role as
    much as the names a person chose: escaping the whole line, as the
    TypeScript CLI does, leaves no field to forget.
    """
    scope = (
        f"workspace {w.workspace.name} ({w.workspace.id})" if w.workspace else "the whole account"
    )
    lines = [
        *_whoami_person_account(w),
        f"Role: {w.role}",
        f"Scope: {scope}",
    ]
    if w.key is None:
        lines.append("Key: not reported")
    else:
        can = "can" if w.key.manage_keys else "cannot"
        lines.append(
            f"Key: {w.key.name or '(unnamed)'} ({w.key.id}, {w.key.prefix}); {can} manage API keys"
        )
    return [_printable(line) for line in lines]


def _cmd_whoami(args: argparse.Namespace) -> int:
    with _client() as client:
        who = client.account.whoami()
    if args.json:
        _json(who.raw)
    else:
        print("\n".join(_whoami_lines(who)))
    if who.account.status == "suspended":
        print(
            f"{PROG}: this account is suspended; other commands will be refused.", file=sys.stderr
        )
    return 0


def _closure_lines(c: AccountClosure) -> list[str]:
    """``closure get``: where the account's closure stands, in words."""
    if c.status == "none":
        return ["Account closure: none. The account is not scheduled to be closed."]
    by = f" by {c.requested_by}" if c.requested_by else ""
    requested = f"Requested: {c.requested_at or 'time not reported'}{by}"
    deletion = f"Deletion: {c.purge_at or 'time not reported'}"
    if c.status == "scheduled":
        lines = [
            (
                "Account closure: scheduled. The account and everything in it will be "
                "deleted unless an owner cancels first."
            ),
            requested,
            deletion,
            f"Cancel: {PROG} closure cancel, or the dashboard, until the deletion starts."
            if c.cancellable
            else "Cancel: not possible now.",
        ]
    elif c.status == "in_progress":
        lines = [
            "Account closure: in progress. The deletion has started and cannot be cancelled.",
            requested,
            deletion,
        ]
    else:
        # A status this CLI does not know is shown as sent, never as "none".
        how = f"{PROG} closure cancel, or the dashboard" if c.cancellable else "not possible now"
        lines = [f"Account closure: {c.status}", requested, deletion, f"Cancel: {how}."]
    # Each line escaped on its own: an address holding a newline must not start one.
    return [_printable(line) for line in lines]


#: ``closure cancel``: what became of the subscription's renewal, in words.
_CLOSURE_RENEWAL = {
    "restored": "Subscription: renewal is back on. The closure request had stopped it.",
    "pending": (
        "Subscription: renewal is being turned back on. The Billing page shows when it is done."
    ),
    "ended": (
        "Subscription: it ended while the closure was scheduled, so there was no renewal "
        "to turn back on. Choose a plan to continue."
    ),
    "unchanged": (
        "Subscription: unchanged. The closure request had not changed renewal, "
        "so billing is as it was."
    ),
}


def _cmd_closure_get(args: argparse.Namespace) -> int:
    with _client() as client:
        closure = client.account.closure()
    if args.json:
        _json(closure.raw)
    else:
        print("\n".join(_closure_lines(closure)))
    return 0


def _cmd_closure_cancel(args: argparse.Namespace) -> int:
    with _client() as client:
        cancelled = client.account.cancel_closure()
    if args.json:
        _json(cancelled.raw)
    else:
        print("Closure cancelled. The account is kept, and nothing in it was deleted.")
        print(
            _printable(
                _CLOSURE_RENEWAL.get(
                    cancelled.renewal, f"Subscription renewal: {cancelled.renewal}"
                )
            )
        )
    return 0


def _closure_parser(sub: Any) -> None:
    closure = sub.add_parser(
        "closure",
        help=(
            "whether the account is scheduled to be closed, and cancelling that; "
            "a closure is asked for in the dashboard only"
        ),
    )
    verbs = closure.add_subparsers(dest="verb", required=True)
    get = verbs.add_parser(
        "get",
        help=(
            "whether the account is scheduled to be closed, and when it would be deleted; "
            "needs an owner's account-wide key"
        ),
    )
    get.add_argument("--json", action="store_true", help="the closure as JSON")
    get.set_defaults(fn=_cmd_closure_get)
    cancel = verbs.add_parser(
        "cancel",
        help=(
            "cancel a scheduled closure, so the account is kept, and say what became of "
            "the subscription's renewal; needs an owner's account-wide key"
        ),
    )
    cancel.add_argument(
        "--json", action="store_true", help="the cancelled closure, with renewal, as JSON"
    )
    cancel.set_defaults(fn=_cmd_closure_cancel)


def _cmd_api_keys_list(args: argparse.Namespace) -> int:
    with _client() as client:
        keys = client.api_keys.list()
    if args.json:
        _json([k.raw for k in keys])
    elif keys:
        print(_api_key_rows(keys))
    else:
        print("no API keys this key can reach", file=sys.stderr)
    return 0


def _cmd_api_keys_create(args: argparse.Namespace) -> int:
    workspace = _scope(args)
    with _client() as client:
        created = client.api_keys.create(
            name=args.name,
            workspace_id=workspace,
            expires_at=args.expires_at,
            expires_in_hours=args.expires_in,
            computer_ids=args.computer,
        )
    # The key alone on stdout, so `KEY=$(mandala-py api-keys create)` captures
    # it and nothing else; what it is and the warning go to stderr.
    if args.json:
        _json(created.raw)
    else:
        print(created.key)
    print(
        f"{PROG}: created {_printable(created.id)} ({_printable(created.name or 'unnamed')}, "
        f"{_key_scope(created)}). "
        "Store the key now: it is shown once and cannot be read again.",
        file=sys.stderr,
    )
    return 0


def _cmd_api_keys_revoke(args: argparse.Namespace) -> int:
    # Checked before a client exists, so a pasted key is refused (without being
    # repeated) even where no credentials are configured.
    _api.not_a_raw_key(args.id)
    with _client() as client:
        revoked = client.api_keys.revoke(args.id)
    webhooks, public_urls = revoked.webhooks, revoked.public_urls
    if args.json:
        _json(
            {
                "id": args.id,
                "revoked": True,
                "webhooks": None if webhooks is None else [w.raw for w in webhooks],
                "public_urls": None if public_urls is None else [u.raw for u in public_urls],
            }
        )
        return 0
    print(f"revoked {args.id}")
    # The revoke leaves these delivering; saying so is the point of the list.
    # A disabled one sends nothing, so only the enabled ones are worth a line.
    for w in webhooks or []:
        if w.enabled:
            print(
                f"{PROG}: webhook {_shown(w.id)} ({_shown(w.url)}) was made through this key "
                f"and is still delivering; `{PROG} webhooks update {_shown(w.id)} --disable` "
                "or `webhooks delete` stops it",
                file=sys.stderr,
            )
    # Not the same as none, so it must not look like none.
    if public_urls is None:
        print(
            f"{PROG}: the answer did not say which public URLs were made through this key; "
            "check each computer's in the dashboard, or with "
            "client.public_urls.list(computer_id) in the SDK",
            file=sys.stderr,
        )
    # Only a public one is open to anyone with the link, so only those are named.
    for u in public_urls or []:
        if u.access == "public":
            print(
                f"{PROG}: public URL {_shown(u.url)} (port {u.port} of {_shown(u.computer_id)}) "
                "was made or changed through this key and is still open to anyone with the link; "
                "make it private or delete it in the dashboard, or with "
                'client.public_urls.update(..., access="private") or .delete(...) in the SDK',
                file=sys.stderr,
            )
    return 0


def _cmd_logout(args: argparse.Namespace) -> int:
    from ._credentials import CredentialError, remove_profile

    # Before the store loses it: what logout prints names the profile.
    _mask_saved()
    removed = remove_profile(args.profile)
    # Nothing saved at all: the store names a default whenever it holds a
    # profile, so a missing one here means there is nothing to be wrong about.
    # A profile missing while others are saved is still refused below.
    if not removed.removed and removed.default_profile is None:
        print(f"{PROG}: Not logged in; nothing to remove.", file=sys.stderr)
        if os.environ.get("MANDALA_API_KEY", "").strip():
            print(
                f"{PROG}: MANDALA_API_KEY is set in this environment, and it still "
                "authenticates every command.",
                file=sys.stderr,
            )
        if args.json:
            _json(
                {
                    "profile": removed.profile,
                    "removed": False,
                    "path": removed.path,
                    "key_id": None,
                    "default_profile": None,
                }
            )
        return 0
    if not removed.removed:
        also = (
            f" The default profile is {removed.default_profile}." if removed.default_profile else ""
        )
        _die(
            f"no saved profile named {removed.profile}; nothing was removed.{also}",
            "not_logged_in",
        )
    notes = [
        f"removed profile {removed.profile} from {removed.path}.",
        (
            f"Its key {removed.key_id} still works until it is revoked: revoke it under "
            f"Credentials in the dashboard, or run `{PROG} api-keys revoke {removed.key_id}` "
            "with a key that can manage keys."
        ),
    ]
    if removed.default_profile is not None and removed.default_profile != removed.profile:
        notes.append(f"The default profile is {removed.default_profile}.")
    if os.environ.get("MANDALA_API_KEY", "").strip():
        notes.append(
            "MANDALA_API_KEY is set in this environment, and it still authenticates every command."
        )
    # Best effort: the profile is gone whatever happens to its default.
    try:
        remove_workspace_default(removed.profile)
    except (DefaultsError, CredentialError) as e:
        why = e.reason if isinstance(e, DefaultsError) else str(e)
        notes.append(
            f"the profile was removed, but its default workspace in {DEFAULTS_PATH} was not: {why}"
        )
    for note in notes:
        print(f"{PROG}: {note}", file=sys.stderr)
    if args.json:
        _json(
            {
                "profile": removed.profile,
                "removed": True,
                "path": removed.path,
                "key_id": removed.key_id,
                "default_profile": removed.default_profile,
            }
        )
    return 0


def _keys_parsers(sub: Any) -> None:
    who = sub.add_parser("whoami", help="who the credential is: person, account, role, key")
    who.add_argument("--json", action="store_true", help="the platform's answer as JSON")
    who.set_defaults(fn=_cmd_whoami)

    keys = sub.add_parser(
        "api-keys",
        help=(
            "your API keys; the key must be allowed to manage keys "
            "(dashboard: the key's menu → Allow managing keys)"
        ),
        description=(
            "Your own API keys. Every verb needs the calling key to be allowed to "
            "manage keys, which only a dashboard session turns on: Settings → "
            "Credentials → API keys → the key's menu → Allow managing keys."
        ),
    )
    verbs = keys.add_subparsers(dest="verb", required=True)
    listing = verbs.add_parser("list", help="your keys this key can reach — never the keys")
    listing.add_argument("--json", action="store_true", help="the keys as JSON")
    listing.set_defaults(fn=_cmd_api_keys_list)
    create = verbs.add_parser(
        "create", help="mint a key and print it ONCE; the new key cannot manage keys"
    )
    create.add_argument(
        "--name",
        help=(
            "a label, up to 60 characters; control, bidirectional and invisible "
            "formatting characters are refused (ZWJ, ZWNJ and emoji variation "
            "selectors are allowed)"
        ),
    )
    create.add_argument(
        "--workspace",
        metavar="ID",
        help=(
            "confine the key to this workspace (default: the saved profile's workspace from "
            "`workspaces use`, else the calling key's own scope)"
        ),
    )
    expiry = create.add_mutually_exclusive_group()
    expiry.add_argument(
        "--expires-in",
        type=float,
        metavar="HOURS",
        help="expire the key this many hours from now (at most 8784, 366 days)",
    )
    expiry.add_argument(
        "--expires-at",
        metavar="TIME",
        help="expire the key at this RFC 3339 time, at most 366 days ahead",
    )
    create.add_argument(
        "--computer",
        action="append",
        metavar="ID",
        help="limit the key to this computer ID; repeat for more (up to 50)",
    )
    create.add_argument("--json", action="store_true", help="the new key as JSON, under raw")
    create.set_defaults(fn=_cmd_api_keys_create)
    revoke = verbs.add_parser("revoke", help="revoke a key by id")
    revoke.add_argument("id", metavar="ID")
    revoke.add_argument("--json", action="store_true", help="the result as JSON")
    revoke.set_defaults(fn=_cmd_api_keys_revoke)

    logout = sub.add_parser(
        "logout", help="forget a saved profile on this machine; its key stays valid"
    )
    logout.add_argument(
        "--profile",
        metavar="NAME",
        help="the profile to forget (default: MANDALA_PROFILE, then the saved default)",
    )
    logout.add_argument("--json", action="store_true", help="the result as JSON")
    logout.set_defaults(fn=_cmd_logout)


# --- operations (platform OPL-5055) ------------------------------------------


def _operation_rows(operations: Sequence[Operation]) -> str:
    rows = [
        (
            o.id,
            o.kind,
            o.state,
            o.computer_id or "-",
            o.created_at,
            o.error.code if o.error is not None and o.error.code else "-",
        )
        for o in operations
    ]
    return _table(("ID", "KIND", "STATE", "COMPUTER", "CREATED", "ERROR"), rows)


def _operations_computer(client: Client, target: str, listed: str = "operations") -> str:
    """``operations list`` and ``moves list --computer``: a computer by name or
    id, as ``mandala`` takes one.

    A target shaped like a computer id IS that id, used as given and never
    looked up: a deleted computer's id is absent from the listing, and matching
    it against names returned a live computer NAMED like that id, whose rows
    were listed instead (OPL-5976).

    Anything else is resolved as a name. One that is neither a listed
    computer's id nor its name is sent as typed, because an operation outlives
    its computer: a deleted one's id is how its operations are found. Said on
    stderr, so the empty page a mistyped name gets is not read as "no
    operations"."""
    if _COMPUTER_ID.fullmatch(target):
        return target
    computers = client.computers.list(allow_partial=True)
    if any(c.id == target for c in computers):
        return target
    named = [c for c in computers if c.name == target]
    if len(named) == 1:
        return named[0].id
    if named:
        _die(
            lambda s: (
                f"{target!r} names {len(named)} computers — use an id: "
                + ", ".join(s(c.id) for c in named)
            ),
            "ambiguous_computer",
        )
    print(
        f"{PROG}: no listed computer is named {_printable(target)} or has that id; "
        f"listing the {listed} recorded under the id {_printable(target)}",
        file=sys.stderr,
    )
    return target


def _cmd_operations_list(args: argparse.Namespace) -> int:
    with _client() as client:
        computer_id = None if args.computer is None else _operations_computer(client, args.computer)
        page = client.operations.list(
            computer_id=computer_id,
            idempotency_key=args.idempotency_key,
            limit=args.limit,
            cursor=args.cursor,
        )
    if args.json:
        _json(
            {
                "operations": [dict(o.raw) for o in page.operations],
                "next_cursor": page.next_cursor,
            }
        )
        return 0
    if page.operations:
        print(_operation_rows(page.operations))
    else:
        print("no operations", file=sys.stderr)
    if page.next_cursor is not None:
        print(f"{PROG}: more: --cursor {_printable(page.next_cursor)}", file=sys.stderr)
    return 0


def _print_operation(op: Operation, as_json: bool) -> None:
    if as_json:
        _json(dict(op.raw))
        return
    print(_operation_rows([op]))
    if op.error is not None and op.error.message:
        print(f"{PROG}: {_printable(op.error.message)}", file=sys.stderr)


def _cmd_operations_get(args: argparse.Namespace) -> int:
    with _client() as client:
        op = client.operations.get(args.id)
    _print_operation(op, args.json)
    return 0


def _milliseconds(name: str, value: int | None, default: float) -> float:
    if value is None:
        return default
    if value <= 0:
        raise ValueError(f"--{name} must be a positive number of milliseconds")
    return value / 1000


def _cmd_operations_wait(args: argparse.Namespace) -> int:
    timeout = _milliseconds("timeout-ms", args.timeout_ms, OPERATION_WAIT_TIMEOUT)
    poll = _milliseconds("poll-ms", args.poll_ms, OPERATION_WAIT_POLL)
    with _client() as client:
        op = client.operations.wait(args.id, timeout=timeout, poll=poll)
    _print_operation(op, args.json)
    return 0


def _operations_parser(sub: Any) -> None:
    ops = sub.add_parser("operations", help="the lifecycle operations this key's calls started")
    verbs = ops.add_subparsers(dest="verb", required=True)
    listing = verbs.add_parser(
        "list",
        help="lifecycle operations, newest first; pass the next cursor back as --cursor",
    )
    listing.add_argument(
        "--computer",
        metavar="COMPUTER",
        help="only this computer, by name or id (for a clone, the new computer); "
        "a deleted one by its id",
    )
    listing.add_argument(
        "--idempotency-key",
        metavar="KEY",
        help="only the operation a call sent with this Idempotency-Key started",
    )
    listing.add_argument("--limit", type=int, help="page size, 1 to 100 (default 20)")
    listing.add_argument("--cursor", help="the next_cursor of the page before")
    listing.add_argument("--json", action="store_true", help="the page as JSON")
    listing.set_defaults(fn=_cmd_operations_list)
    get = verbs.add_parser("get", help="one lifecycle operation")
    get.add_argument("id", metavar="ID")
    get.add_argument("--json", action="store_true", help="the operation as JSON")
    get.set_defaults(fn=_cmd_operations_get)
    wait = verbs.add_parser(
        "wait",
        help="wait until an operation succeeds (exit 0) or fails (operation_failed); "
        "succeeded is not a booted desktop",
    )
    wait.add_argument("id", metavar="ID")
    wait.add_argument("--timeout-ms", type=int, help="wait deadline in milliseconds")
    wait.add_argument("--poll-ms", type=int, help="poll interval in milliseconds")
    wait.add_argument("--json", action="store_true", help="the operation as JSON")
    wait.set_defaults(fn=_cmd_operations_wait)


# --- moves -------------------------------------------------------------------


def _move_rows(moves: Sequence[Move]) -> str:
    def size(v: int | None) -> str:
        return "-" if v is None else str(v)

    rows = [
        (
            m.computer_id,
            _printable(m.state),
            "yes" if m.live else "no",
            size(m.cpu),
            size(m.ram_mb),
            size(m.disk_gb),
            m.started_at or "-",
            m.finished_at or "-",
        )
        for m in moves
    ]
    return _table(
        ("COMPUTER", "STATE", "LIVE", "CPU", "RAM MB", "DISK GB", "STARTED", "FINISHED"), rows
    )


def _cmd_move(args: argparse.Namespace) -> int:
    """``move COMPUTER --ram-mb N``: the second half of a resize refused with
    ``move_required``. The body is checked before any request; with ``--wait``
    the command waits for the move and exits 0 only when it is ``done``."""
    if args.workspace is not None:
        if (
            args.ram_mb is not None
            or args.cpu is not None
            or args.disk_gb is not None
            or args.wait
            or args.timeout_ms is not None
            or args.poll_ms is not None
            or args.idempotency_key is not None
        ):
            _die(
                "--workspace cannot be combined with --ram-mb, --cpu, --disk-gb, --wait, "
                "--timeout-ms, --poll-ms or --idempotency-key",
                "invalid_arguments",
            )
        destination = None if args.workspace == "unassigned" else args.workspace
        _api.workspace_move_body(destination)
        with _client() as client:
            c = _resolve_to_change(client, args.target)
            c.move_to_workspace(destination)
        if args.json:
            _json(_computer_record(c))
        else:
            print(f"{_shown(c.id)} workspace: {_shown(c.workspace_id or 'unassigned')}")
        return 0
    _api.move_body(ram_mb=args.ram_mb, cpu=args.cpu, disk_gb=args.disk_gb)
    key = _sent_key(args)
    if not args.wait and (args.timeout_ms is not None or args.poll_ms is not None):
        _die("--timeout-ms and --poll-ms go with --wait", "invalid_arguments")
    timeout = _milliseconds("timeout-ms", args.timeout_ms, 900.0)
    poll = _milliseconds("poll-ms", args.poll_ms, 3.0)
    with _client() as client:
        c = _resolve_to_change(client, args.target)
        move = c.relocate(
            ram_mb=args.ram_mb, cpu=args.cpu, disk_gb=args.disk_gb, idempotency_key=key
        )
        if args.wait:
            move = c.wait_for_move(timeout=timeout, poll=poll, move=move)
    if args.json:
        _json(dict(move.raw))
    else:
        print(_move_rows([move]))
    if not args.wait or move.state == "done":
        return 0
    # The three ways a move ends other than `done` are three situations, and
    # none of them is the size that was asked for (see Move.state).
    detail = f": {_printable(move.detail)}" if move.detail else ""
    if move.state == "moved":
        note = (
            f"{_shown(c.id)} moved to another host at its OLD size; the resize did not "
            "apply there: resize it again"
        )
    elif move.state == "failed":
        note = f"the move of {_shown(c.id)} failed; the computer is where it was{detail}"
    else:
        note = (
            f"the move of {_shown(c.id)} ended {_shown(move.state)}; "
            f"read the computer to see where it is{detail}"
        )
    print(f"{PROG}: {note}", file=sys.stderr)
    return 1


def _cmd_moves_list(args: argparse.Namespace) -> int:
    with _client() as client:
        only = (
            None if args.computer is None else _operations_computer(client, args.computer, "moves")
        )
        moves = [m for m in client.moves.list() if only is None or m.computer_id == only]
    if args.json:
        _json({"moves": [dict(m.raw) for m in moves]})
    elif moves:
        print(_move_rows(moves))
    else:
        print("no moves", file=sys.stderr)
    return 0


def _moves_parsers(sub: Any) -> None:
    move = sub.add_parser(
        "move",
        help=("change a computer's workspace, or move it to another host for a refused resize"),
    )
    move.add_argument("target", metavar="computer", help="computer name or id")
    mode = move.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--ram-mb",
        type=int,
        help="RAM in MiB: the size that did not fit, more than the computer has now",
    )
    mode.add_argument(
        "--workspace",
        metavar="ID|unassigned",
        help="destination workspace ID, or unassigned; requires an account-wide member "
        "credential and a stopped computer without saved state, snapshots or bindings; "
        "never uses a saved default",
    )
    move.add_argument("--cpu", type=int, help="vCPU count to apply with the move")
    move.add_argument("--disk-gb", type=int, help="disk in GiB to apply with the move")
    move.add_argument(
        "--wait",
        action="store_true",
        help="wait for the move to finish; exit 0 only when it is done",
    )
    move.add_argument("--timeout-ms", type=int, help="wait deadline in milliseconds (15 min)")
    move.add_argument("--poll-ms", type=int, help="poll interval in milliseconds")
    _key_option(move)
    move.add_argument(
        "--json", action="store_true", help="the host move or updated computer as JSON"
    )
    move.set_defaults(fn=_cmd_move)
    moves = sub.add_parser("moves", help="the account's moves, running or finished in a day")
    verbs = moves.add_subparsers(dest="verb", required=True)
    listing = verbs.add_parser(
        "list", help="moves still running and those finished in the last day"
    )
    listing.add_argument("--computer", metavar="COMPUTER", help="only this computer, by name or id")
    listing.add_argument("--json", action="store_true", help="the moves as JSON")
    listing.set_defaults(fn=_cmd_moves_list)


# --- workspaces (platform OPL-5057) ------------------------------------------


def _workspace_rows(workspaces: Sequence[Workspace]) -> str:
    rows = [(w.id, _printable(w.name), w.created_at) for w in workspaces]
    return _table(("ID", "NAME", "CREATED"), rows)


def _member_rows(members: Sequence[WorkspaceMember]) -> str:
    rows = [
        (
            m.user_id,
            _printable(m.email),
            _printable(m.name) if m.name else "-",
            _printable(m.role),
            m.accepted_at,
            "yes" if m.suspended else "no",
            "-" if m.seat_suspended is None else "yes" if m.seat_suspended else "no",
        )
        for m in members
    ]
    return _table(
        ("USER ID", "EMAIL", "NAME", "ROLE", "ACCEPTED", "SUSPENDED", "WAITING FOR SEAT"), rows
    )


def _cmd_workspaces_list(args: argparse.Namespace) -> int:
    with _client() as client:
        workspaces = client.workspaces.list()
    if args.json:
        _json([w.raw for w in workspaces])
    elif workspaces:
        print(_workspace_rows(workspaces))
    else:
        print("no workspaces this key can reach", file=sys.stderr)
    return 0


def _cmd_workspaces_get(args: argparse.Namespace) -> int:
    with _client() as client:
        workspace = client.workspaces.get(_workspace_id(client, args.workspace))
    if args.json:
        _json(workspace.raw)
    else:
        print(_workspace_rows([workspace]))
    return 0


def _cmd_workspaces_members(args: argparse.Namespace) -> int:
    with _client() as client:
        members = client.workspaces.members(_workspace_id(client, args.workspace))
    if args.json:
        _json([m.raw for m in members])
    elif members:
        print(_member_rows(members))
    else:
        print("no members", file=sys.stderr)
    return 0


_WORKSPACE_ID = re.compile(r"wsp-[0-9a-f]{12}")


def _workspace_id(client: Client, target: str) -> str:
    """The workspace ``target`` names, by id or name, as ``mandala`` takes one.

    A target shaped like a workspace id (``wsp-`` and twelve lowercase hex) is
    that id and is never matched against names: otherwise a retried
    ``workspaces rm <id> --yes``, whose workspace the first attempt already
    deleted, would land on another workspace NAMED that id string and revoke
    its keys. Sent as the id, the retry is the platform's 404.

    Anything else is looked up in the listing, which is the whole of what this
    key can reach: a name that fits exactly one workspace becomes its id, and a
    name that fits more than one is refused with their ids. A name that fits
    none is sent as typed, and the platform's 404 says there is no such
    workspace.
    """
    _api.workspace(target)
    if _WORKSPACE_ID.fullmatch(target):
        return target
    listed = client.workspaces.list()
    if any(w.id == target for w in listed):
        return target
    named = [w for w in listed if w.name == target]
    if len(named) > 1:
        _die(
            lambda s: (
                f"{s(target)} names {len(named)} workspaces — use an id: "
                + ", ".join(s(w.id) for w in named)
            ),
            "ambiguous_workspace",
        )
    return named[0].id if named else target


def _cmd_workspaces_create(args: argparse.Namespace) -> int:
    _api.workspace_name_body(args.name)
    with _client() as client:
        made = client.workspaces.create(args.name)
    if args.json:
        _json(made.raw)
    else:
        print(_workspace_rows([made]))
    return 0


def _cmd_workspaces_rename(args: argparse.Namespace) -> int:
    _api.workspace_name_body(args.new_name)
    with _client() as client:
        renamed = client.workspaces.rename(_workspace_id(client, args.workspace), args.new_name)
    if args.json:
        _json(renamed.raw)
    else:
        print(_workspace_rows([renamed]))
    return 0


def _cmd_workspaces_rm(args: argparse.Namespace) -> int:
    if not args.yes:
        _die(
            lambda s: (
                f"deleting workspace {s(args.workspace)} revokes every API key confined to it "
                "and deletes the webhook subscriptions confined to it, with their pending "
                "deliveries (see `webhooks list`); "
                "a workspace that still holds computers or active secrets cannot be deleted. "
                "Move its computers with `move COMPUTER --workspace ID|unassigned` or delete them, "
                "and explicitly delete its active secrets first. "
                "Pass --yes to delete it"
            ),
            "confirmation_required",
        )
    with _client() as client:
        workspace_id = _workspace_id(client, args.workspace)
        gone = client.workspaces.delete(workspace_id)
    if args.json:
        _json(gone.raw)
    else:
        print(f"deleted {_shown(workspace_id)}; {gone.revoked_keys} API key(s) revoked")
    return 0


def _environment_key() -> bool:
    """Whether MANDALA_API_KEY supplies the key, as it does before any profile."""
    from ._credentials import _trim

    return bool(_trim(os.environ.get("MANDALA_API_KEY", "")))


def _defaults_or_note(note: Callable[[str], None]) -> dict[str, WorkspaceDefault]:
    """``defaults.json`` for a command that only reads it: one that cannot be
    used is reported in a line and read as holding nothing."""
    try:
        return read_defaults()
    except DefaultsError as e:
        note(f"{PROG}: ignoring {DEFAULTS_PATH}: {e.reason}")
        return {}


def _defaults_or_refuse() -> dict[str, WorkspaceDefault]:
    """``defaults.json`` for a command that writes: one that cannot be used
    fails the command before any request. Read as holding nothing, it would
    send a create, a replace or a delete account-wide when the profile's
    default says a workspace, and with ``--json`` not even a note would say so."""
    try:
        return read_defaults()
    except DefaultsError as e:
        _die(
            f"{DEFAULTS_PATH} cannot be read ({e.reason}), so this command was not sent: "
            "without the profile's default workspace it would act account-wide. "
            "Pass --workspace, or fix or delete the file.",
            "defaults_unreadable",
        )


def _saved_profile(profile: str | None) -> tuple[str, dict[str, Any]]:
    """:func:`saved_profile`, every saved key registered for masking before anything
    from the profile (a workspace's name) is printed (OPL-7062)."""
    name, entry = saved_profile(profile)
    # This profile's key from the read shown, and then every other saved key.
    if isinstance(entry.get("api_key"), str):
        _mask([entry["api_key"]])
    _mask_saved()
    return name, entry


def _scope(args: argparse.Namespace, *, mutating: bool = True) -> str | None:
    """``secrets`` and ``api-keys create``: ``--workspace``, else the saved
    profile's default from ``workspaces use`` — when the key is account-wide and
    the default was saved for the account the profile is logged in to now.
    Otherwise None, and the command goes on as it always has. A command that
    writes (``mutating``) is refused, not widened, when ``defaults.json``
    cannot be read; only ``secrets list`` reads past it."""
    if args.workspace is not None:
        return str(args.workspace)
    if _environment_key():
        return None
    name, entry = _saved_profile(None)
    if entry["scope"]["type"] != "account":
        return None
    quiet = bool(getattr(args, "json", False))

    def note(line: str) -> None:
        if not quiet:
            print(line, file=sys.stderr)

    defaults = _defaults_or_refuse() if mutating else _defaults_or_note(note)
    found, _ignored = workspace_default(defaults, name, entry["account"]["id"])
    if found is None:
        return None
    note(
        f"(workspace {_printable(found.workspace_name)} from `workspaces use`; "
        "`workspaces use --clear` for account-wide)"
    )
    return found.workspace_id


def _workspace_text(workspace_id: str, name: str) -> str:
    return f"workspace {_printable(name)} ({_printable(workspace_id)})"


def _cmd_workspaces_use(args: argparse.Namespace) -> int:
    if args.clear and args.workspace is not None:
        _die("give a workspace or --clear, not both", "invalid_arguments")
    if not args.clear and args.workspace is None:
        _die(
            "say which workspace, by name or ID, or --clear to go back to account-wide",
            "invalid_arguments",
        )
    if _environment_key():
        _die(
            "workspaces use saves a default in a saved profile; MANDALA_API_KEY is set, "
            "so there is no profile to save it in.",
            "no_saved_profile",
        )
    name, entry = _saved_profile(args.profile)
    if args.clear:
        removed = remove_workspace_default(name)
        if args.json:
            _json({"profile": name, "workspace": None, "removed": removed})
        elif removed:
            print(
                f"Profile {name} no longer has a default workspace; "
                "secrets and api-keys create use the key's own scope."
            )
        else:
            print(f"Profile {name} has no default workspace; nothing to clear.")
        return 0
    scope = entry["scope"]
    if scope["type"] == "workspace":
        own_id, own_name = str(scope["workspace_id"]), str(scope["workspace_name"])
        if args.workspace not in (own_id, own_name):
            _die(
                lambda s: (
                    f"This profile's key is confined to workspace {s(own_name)} ({s(own_id)}); "
                    "it cannot use another workspace. Log in again without --workspace for an "
                    "account-wide key."
                ),
                "workspace_confined",
            )
        if args.json:
            _json({"profile": name, "workspace": {"id": own_id, "name": own_name}, "source": "key"})
        else:
            print(
                f"Profile {name}'s key is already confined to "
                f"{_workspace_text(own_id, own_name)}; nothing was saved."
            )
        return 0
    with _client(name) as client:
        found = client.workspaces.get(_workspace_id(client, args.workspace))
    save_workspace_default(
        name, WorkspaceDefault(str(entry["account"]["id"]), found.id, found.name)
    )
    if args.json:
        _json(
            {
                "profile": name,
                "workspace": {"id": found.id, "name": found.name},
                "source": "profile",
            }
        )
    else:
        print(
            f"Profile {name} now uses {_workspace_text(found.id, found.name)} by default "
            "for secrets and api-keys create."
        )
    return 0


def _cmd_workspaces_current(args: argparse.Namespace) -> int:
    if _environment_key():
        if args.json:
            _json({"profile": None, "workspace": None, "source": "none"})
        else:
            print(
                "none: MANDALA_API_KEY is set, so no saved default applies; commands use that "
                f"key's own scope (`{PROG} whoami` shows it)."
            )
        return 0
    name, entry = _saved_profile(args.profile)
    scope = entry["scope"]
    if scope["type"] == "workspace":
        own_id, own_name = str(scope["workspace_id"]), str(scope["workspace_name"])
        if args.json:
            _json({"profile": name, "workspace": {"id": own_id, "name": own_name}, "source": "key"})
        else:
            print(f"{_workspace_text(own_id, own_name)}: profile {name}'s key is confined to it.")
        return 0

    def note(line: str) -> None:
        print(line, file=sys.stderr)

    found, ignored = workspace_default(_defaults_or_note(note), name, entry["account"]["id"])
    if ignored is not None:
        note(
            f"{PROG}: The default "
            f"{_workspace_text(ignored.workspace_id, ignored.workspace_name)} saved for profile "
            f"{name} is ignored: it was saved for account {_printable(ignored.account_id)}, and "
            f"the profile is now logged in to {_printable(entry['account']['id'])}. Run "
            "workspaces use again, or workspaces use --clear."
        )
    if args.json:
        _json(
            {
                "profile": name,
                "workspace": (
                    None
                    if found is None
                    else {"id": found.workspace_id, "name": found.workspace_name}
                ),
                "source": "none" if found is None else "profile",
            }
        )
    elif found is not None:
        print(
            f"{_workspace_text(found.workspace_id, found.workspace_name)}: profile {name}'s "
            "default from workspaces use (workspaces use --clear for account-wide)."
        )
    else:
        print(
            f"none: account-wide (profile {name} has no default workspace; "
            "set one with workspaces use)."
        )
    return 0


def _workspaces_parser(sub: Any) -> None:
    spaces = sub.add_parser("workspaces", help="the account's workspaces")
    verbs = spaces.add_subparsers(dest="verb", required=True)
    listing = verbs.add_parser("list", help="the workspaces this key can reach")
    listing.add_argument("--json", action="store_true", help="the rows as JSON")
    listing.set_defaults(fn=_cmd_workspaces_list)
    get = verbs.add_parser(
        "get", help="one workspace, by name or id; one this key cannot see is not found"
    )
    get.add_argument("workspace", metavar="WORKSPACE")
    get.add_argument("--json", action="store_true", help="the workspace as JSON")
    get.set_defaults(fn=_cmd_workspaces_get)
    members = verbs.add_parser(
        "members", help="the account's accepted members, by workspace (needs an account-wide key)"
    )
    members.add_argument("workspace", metavar="WORKSPACE")
    members.add_argument("--json", action="store_true", help="the rows as JSON")
    members.set_defaults(fn=_cmd_workspaces_members)
    owner = "needs an owner's key that is not confined to a workspace"
    create = verbs.add_parser("create", help=f"make a workspace ({owner})")
    create.add_argument("name", metavar="NAME")
    create.add_argument("--json", action="store_true", help="the workspace as JSON")
    create.set_defaults(fn=_cmd_workspaces_create)
    rename = verbs.add_parser(
        "rename",
        help=f"rename a workspace, by name or id; its id, keys and computers stay ({owner})",
    )
    rename.add_argument("workspace", metavar="WORKSPACE")
    rename.add_argument("new_name", metavar="NEW_NAME")
    rename.add_argument("--json", action="store_true", help="the workspace as JSON")
    rename.set_defaults(fn=_cmd_workspaces_rename)
    rm = verbs.add_parser(
        "rm",
        help=(
            "delete a workspace, by name or id, REVOKING every API key confined to it "
            "and DELETING its webhook subscriptions "
            f"(it must hold no computers or active secrets; {owner})"
        ),
    )
    rm.add_argument("workspace", metavar="WORKSPACE")
    rm.add_argument(
        "--yes",
        action="store_true",
        help="confirm the deletion, the key revocation and the webhook deletion (required)",
    )
    rm.add_argument("--json", action="store_true", help="the answer as JSON")
    rm.set_defaults(fn=_cmd_workspaces_rm)
    profile_help = "the saved profile (default: MANDALA_PROFILE, then the saved default)"
    use = verbs.add_parser(
        "use",
        help=(
            "save a default workspace, by name or id, in a saved profile for secrets and "
            "api-keys create (an explicit --workspace still wins); never changes the key"
        ),
    )
    use.add_argument("workspace", metavar="WORKSPACE", nargs="?")
    use.add_argument("--clear", action="store_true", help="remove the profile's default workspace")
    use.add_argument("--profile", metavar="NAME", help=profile_help)
    use.add_argument("--json", action="store_true", help="the result as JSON")
    use.set_defaults(fn=_cmd_workspaces_use)
    current = verbs.add_parser(
        "current",
        help=(
            "the workspace secrets and api-keys create use, and why: the key's own, the "
            "profile's default, or none (account-wide); needs no network"
        ),
    )
    current.add_argument("--profile", metavar="NAME", help=profile_help)
    current.add_argument("--json", action="store_true", help="the result as JSON")
    current.set_defaults(fn=_cmd_workspaces_current)


#: The help of a ``--json`` on a command that prints JSON with or without it:
#: accepted on every command, as ``mandala`` accepts it, so a script that
#: passes it everywhere is not refused here.
_ALREADY_JSON = "accepted for parity; the record is printed as JSON either way"

# --- agent schedules and guest tokens ---------------------------------------


#: The shortest start of a key masked where a text ends: a shorter one is no secret.
_CUT_KEY_MIN = 4


def _mask_errors(client: Client) -> list[str]:
    """The keys in use, registered for :func:`main` to mask in everything it
    prints. :func:`_client` has registered them already; this returns them."""
    _mask(_keys_in_use(client))
    return _MASK


def _keys_in_use(client: Client) -> list[str]:
    """The API key this command sends, and the keys its environment holds."""
    bearer = str(getattr(client._t, "_headers", {}).get("Authorization", ""))
    return [bearer.removeprefix("Bearer "), *_env_keys()]


def _schedule_state(s: AgentSchedule) -> str:
    """``active``, or ``paused`` and why, as the listing and a read show it."""
    if not s.paused:
        return "active"
    return f"paused ({s.paused_reason})" if s.paused_reason else "paused"


def _schedule_lines(s: AgentSchedule) -> list[str]:
    """A schedule for a person: what it runs, when, and its latest fires."""
    lines = [
        f"{s.id} on {s.computer_id}{f' ({s.name})' if s.name else ''}: {_schedule_state(s)}",
        f"cron: {s.cron} ({s.timezone})",
        f"next fire: {s.next_fire_at or '-'}; last fire: {s.last_fire_at or '-'}"
        + (f" (run {s.last_run_id})" if s.last_run_id else ""),
        f"model: {s.model}; max steps: {s.max_steps}; max cost: ${s.max_cost_usd}",
        f"thread: {s.thread_id or 'none (each fire starts afresh)'}",
        f"prompt: {s.prompt}",
    ]
    if s.recent_fires:
        lines.append("recent fires:")
        for f in s.recent_fires:
            run = f" run {f.run_id}" if f.run_id else ""
            why = f": {f.error}" if f.error else ""
            lines.append(f"  {f.scheduled_for} {f.outcome}{run}{why}")
    return [_printable(line) for line in lines]


def _cut_redacted(text: str, keys: Sequence[str]) -> str:
    """*text* redacted, and its end masked too where a key begins there.

    The platform keeps only the start of a long prompt, so a key typed across
    that cut is kept in part, and a part no longer matches the whole key. The
    TypeScript CLI masks a schedule's prompt the same way.
    """
    text = str(_redacted(text, keys))
    for key in keys:
        for n in range(min(len(key) - 1, len(text)), _CUT_KEY_MIN - 1, -1):
            if text.endswith(key[:n]):
                return text[:-n] + "[REDACTED]"
    return text


def _safe_schedule(s: AgentSchedule, keys: Sequence[str]) -> AgentSchedule:
    """*s* with the keys in use masked wherever they appear, and a key cut off
    at the end of its prompt masked too."""
    raw = _redacted(dict(s.raw), keys)
    if isinstance(raw.get("prompt"), str):
        raw["prompt"] = _cut_redacted(raw["prompt"], keys)
    return AgentSchedule.from_api(raw)


def _print_schedule(args: argparse.Namespace, s: AgentSchedule, keys: Sequence[str]) -> int:
    s = _safe_schedule(s, keys)
    if args.json:
        _json(dict(s.raw))
    else:
        print("\n".join(_schedule_lines(s)))
    return 0


def _schedule_checked(**fields: Any) -> None:
    """Refuse what the SDK would refuse, before any request: a computer lookup
    that failed first would hide the real mistake."""
    unset = _schedules._UNSET
    try:
        _schedules._body(
            **{
                key: fields.get(key, unset)
                for key in (
                    "cron",
                    "prompt",
                    "timezone",
                    "model",
                    "provider",
                    "max_steps",
                    "max_cost_usd",
                    "thread_id",
                    "name",
                    "paused",
                )
            }
        )
    except ValueError as e:
        _die(f"agent schedules: {e}", "invalid_arguments")
    cost = fields.get("max_cost_usd")
    if isinstance(cost, float) and not math.isfinite(cost):
        _die("agent schedules: --max-cost-usd must be a finite number", "invalid_arguments")


def _cmd_agent_schedules_create(args: argparse.Namespace) -> int:
    _schedule_checked(
        **{
            key: value
            for key, value in (
                ("cron", args.cron),
                ("prompt", args.prompt),
                ("timezone", args.timezone),
                ("model", args.model),
                ("max_steps", args.max_steps),
                ("max_cost_usd", args.max_cost_usd),
                ("thread_id", args.thread),
                ("name", args.name),
            )
            if value is not None
        }
    )
    with _client() as client:
        keys = _mask_errors(client)
        computer = _resolve_to_change(client, args.computer)
        created = client.agent_schedules.create(
            computer.id,
            args.cron,
            args.prompt,
            timezone=args.timezone,
            model=args.model,
            max_steps=args.max_steps,
            max_cost_usd=args.max_cost_usd,
            thread_id=args.thread,
            name=args.name,
            paused=True if args.paused else None,
        )
    return _print_schedule(args, created, keys)


def _cmd_agent_schedules_list(args: argparse.Namespace) -> int:
    try:
        _api.agent_page_params(None, args.limit, args.before)
    except ValueError as e:
        _die(f"agent schedules list: {e}", "invalid_arguments")
    with _client() as client:
        keys = _mask_errors(client)
        computer_id = None if args.computer is None else _resolve(client, args.computer).id
        page = client.agent_schedules.list(
            computer_id=computer_id, limit=args.limit, before=args.before
        )
    schedules = [_safe_schedule(s, keys) for s in page.schedules]
    if args.json:
        _json(
            {
                "schedules": [dict(s.raw) for s in schedules],
                "has_more": page.has_more,
                "next_before": page.next_before,
            }
        )
        return 0
    if schedules:
        print(
            _table(
                ["ID", "STATE", "COMPUTER", "CRON", "TIMEZONE", "NEXT FIRE", "NAME", "PROMPT"],
                [
                    [
                        s.id,
                        _schedule_state(s),
                        s.computer_id,
                        s.cron,
                        s.timezone,
                        s.next_fire_at or "-",
                        s.name or "-",
                        s.prompt if len(s.prompt) <= 60 else s.prompt[:59] + "\u2026",
                    ]
                    for s in schedules
                ],
            )
        )
    else:
        print("no agent schedules on this page", file=sys.stderr)
    if page.next_before:
        print(
            f"{PROG}: more schedules: pass --before {page.next_before} for the next page",
            file=sys.stderr,
        )
    return 0


def _cmd_agent_schedules_get(args: argparse.Namespace) -> int:
    with _client() as client:
        keys = _mask_errors(client)
        schedule = client.agent_schedules.get(args.schedule)
    return _print_schedule(args, schedule, keys)


def _cmd_agent_schedules_update(args: argparse.Namespace) -> int:
    changes: dict[str, Any] = {
        key: value
        for key, value in (
            ("cron", args.cron),
            ("prompt", args.prompt),
            ("timezone", args.timezone),
            ("model", args.model),
            ("max_steps", args.max_steps),
            ("max_cost_usd", args.max_cost_usd),
            ("thread_id", args.thread),
            ("name", args.name),
        )
        if value is not None
    }
    if args.no_thread:
        changes["thread_id"] = None
    if args.no_name:
        changes["name"] = None
    if not changes:
        _die(
            "agent schedules update needs something to change: --cron, --prompt, --timezone, "
            "--model, --max-steps, --max-cost-usd, --thread, --no-thread, --name or --no-name",
            "invalid_arguments",
        )
    _schedule_checked(**changes)
    with _client() as client:
        keys = _mask_errors(client)
        updated = client.agent_schedules.update(args.schedule, **changes)
    return _print_schedule(args, updated, keys)


def _cmd_agent_schedules_pause(args: argparse.Namespace) -> int:
    with _client() as client:
        keys = _mask_errors(client)
        changed = (
            client.agent_schedules.pause(args.schedule)
            if args.verb2 == "pause"
            else client.agent_schedules.resume(args.schedule)
        )
    return _print_schedule(args, changed, keys)


def _cmd_agent_schedules_delete(args: argparse.Namespace) -> int:
    with _client() as client:
        # Keys registered first: the refusal quotes the argument, which may be
        # a pasted key. Building the client sends nothing.
        _mask_errors(client)
        if not args.yes:
            _die(
                lambda s: (
                    f"deleting schedule {s(args.schedule)} stops it firing for good; runs it "
                    "already started are untouched. Pass --yes to delete it"
                ),
                "confirmation_required",
            )
        client.agent_schedules.delete(args.schedule)
    if args.json:
        _json({"id": args.schedule, "deleted": True})
    else:
        print(f"deleted {_shown(args.schedule)}")
    return 0


def _schedule_fields(p: argparse.ArgumentParser) -> None:
    p.add_argument("--timezone", help="the IANA time zone the cron is read in (default UTC)")
    p.add_argument("--model", help="the model each run uses")
    p.add_argument("--max-steps", type=int, metavar="N", help="the step cap of each run, 1 to 500")
    p.add_argument(
        "--max-cost-usd",
        type=float,
        metavar="USD",
        help="the AI-credit budget of each run, 0.25 to 20 (2 if never set); "
        "the last model call can go over it",
    )


def _agent_parser(sub: Any) -> None:
    agent = sub.add_parser("agent", help="the computer agent's schedules")
    groups = agent.add_subparsers(dest="verb", required=True)
    schedules = groups.add_parser(
        "schedules", help="background agent runs started on a timetable, on the account's credits"
    )
    verbs = schedules.add_subparsers(dest="verb2", required=True)

    create = verbs.add_parser("create", help="make a schedule on a computer")
    create.add_argument("prompt", metavar="PROMPT", help="what each run is asked to do")
    create.add_argument("--computer", required=True, help="computer name or id")
    create.add_argument(
        "--cron",
        required=True,
        help="five fields: minute hour day-of-month month day-of-week; at most every 5 minutes",
    )
    _schedule_fields(create)
    create.add_argument(
        "--thread", metavar="ID", help="a thread of the computer's for every fire to continue"
    )
    create.add_argument("--name", help="a label of your choosing")
    create.add_argument("--paused", action="store_true", help="make it paused")
    create.add_argument("--json", action="store_true", help="the schedule as JSON")
    create.set_defaults(fn=_cmd_agent_schedules_create)

    listing = verbs.add_parser("list", help="schedules, newest first, a page at a time")
    listing.add_argument("--computer", help="only this computer's schedules, by name or id")
    listing.add_argument("--limit", type=int, help="page size, 1 to 100 (default 20)")
    listing.add_argument("--before", metavar="ID", help="the next_before of the page before")
    listing.add_argument("--json", action="store_true", help="the page as JSON")
    listing.set_defaults(fn=_cmd_agent_schedules_list)

    get = verbs.add_parser("get", help="one schedule: when it next fires, and its 20 latest fires")
    get.add_argument("schedule", metavar="SCHEDULE")
    get.add_argument("--json", action="store_true", help="the schedule as JSON")
    get.set_defaults(fn=_cmd_agent_schedules_get)

    update = verbs.add_parser("update", help="change a schedule's fields; what is not given stays")
    update.add_argument("schedule", metavar="SCHEDULE")
    update.add_argument("--cron", help="when to run: five fields")
    update.add_argument("--prompt", help="what each run is asked to do")
    _schedule_fields(update)
    thread = update.add_mutually_exclusive_group()
    thread.add_argument("--thread", metavar="ID", help="a thread for every fire to continue")
    thread.add_argument(
        "--no-thread", action="store_true", help="each fire starts afresh and keeps no thread"
    )
    name = update.add_mutually_exclusive_group()
    name.add_argument("--name", help="a label of your choosing")
    name.add_argument("--no-name", action="store_true", help="remove its label")
    update.add_argument("--json", action="store_true", help="the schedule as JSON")
    update.set_defaults(fn=_cmd_agent_schedules_update)

    for verb, text in (
        ("pause", "pause a schedule: it does not fire until resumed"),
        ("resume", "resume a schedule, whatever paused it"),
    ):
        switch = verbs.add_parser(verb, help=text)
        switch.add_argument("schedule", metavar="SCHEDULE")
        switch.add_argument("--json", action="store_true", help="the schedule as JSON")
        switch.set_defaults(fn=_cmd_agent_schedules_pause)

    delete = verbs.add_parser("delete", help="delete a schedule; runs it started are untouched")
    delete.add_argument("schedule", metavar="SCHEDULE")
    delete.add_argument("--yes", action="store_true", help="confirm the deletion (required)")
    delete.add_argument("--json", action="store_true", help="the result as JSON")
    delete.set_defaults(fn=_cmd_agent_schedules_delete)


def _cmd_guest_token(args: argparse.Namespace) -> int:
    with _client() as client:
        # Before resolution: its refusals quote the target, which may be a key.
        _mask_errors(client)
        c = (
            _resolve(client, args.target)
            if args.state is None
            else _resolve_to_change(client, args.target)
        )
        setting: GuestTokenSetting | GuestTokenSettingChange
        if args.state is None:
            setting = c.guest_token_setting()
            revoked = 0
        else:
            change = c.set_guest_token_enabled(args.state == "on")
            setting, revoked = change, change.revoked
    if args.json:
        _json(dict(setting.raw))
        return 0
    tail = f"; revoked {revoked} token{'' if revoked == 1 else 's'}" if revoked else ""
    print(
        f"{_shown(c.name or c.id)}: guest tokens {'on' if setting.enabled else 'off'} "
        f"({setting.active_tokens} active{tail})"
    )
    if c.os == "macos":
        print(
            "no effect on macOS: programs on this computer cannot fetch a guest token; "
            "use an API key limited to it"
        )
        return 0
    print(
        "fetch from inside the computer: GET "
        f"{_shown(setting.token_url)} with the header Mandala-Metadata: true"
    )
    return 0


def _guest_token_parser(sub: Any) -> None:
    token = sub.add_parser(
        "guest-token",
        help="show, or switch, whether programs on a computer may fetch guest tokens",
    )
    token.add_argument("target", metavar="computer", help="computer name or id")
    token.add_argument(
        "state", nargs="?", choices=("on", "off"), help="omit to show; off revokes every token"
    )
    token.add_argument("--json", action="store_true", help="the setting as JSON")
    token.set_defaults(fn=_cmd_guest_token)


def _webhooks_parser(sub: Any) -> None:
    hooks = sub.add_parser("webhooks", help="the account's webhook subscriptions")
    verbs = hooks.add_subparsers(dest="verb", required=True)

    listing = verbs.add_parser("list", help="every subscription, with its health")
    listing.add_argument("--json", action="store_true", help="the rows as JSON")
    listing.set_defaults(fn=_cmd_webhooks_list)

    create = verbs.add_parser(
        "create", help="subscribe an https:// endpoint; prints the secret ONCE"
    )
    create.add_argument("url", metavar="URL", help="where to POST; https:// and a public address")
    create.add_argument("--description", help="free text for the listing")
    create.add_argument(
        "--event",
        action="append",
        metavar="TYPE",
        help="an event type to deliver; repeat for several. Omit for every type. Windows "
        "computers never send window.*, clipboard.changed, computer.ready or process.exited",
    )
    create.add_argument(
        "--computer",
        action="append",
        metavar="ID",
        help="a computer id to deliver for; repeat for several. Omit for every computer. "
        "macOS computers send no webhook events",
    )
    create.add_argument("--disabled", action="store_true", help="create it switched off")
    create.add_argument("--json", action="store_true", help=_ALREADY_JSON)
    create.set_defaults(fn=_cmd_webhooks_create)

    get = verbs.add_parser("get", help="one subscription, with its health")
    get.add_argument("id", metavar="ID")
    get.add_argument("--json", action="store_true", help=_ALREADY_JSON)
    get.set_defaults(fn=_cmd_webhooks_get)

    update = verbs.add_parser("update", help="change the endpoint, filters, or enabled")
    update.add_argument("id", metavar="ID")
    update.add_argument("--url", help="a new endpoint, checked as on create")
    update.add_argument("--description")
    events = update.add_mutually_exclusive_group()
    events.add_argument("--event", action="append", metavar="TYPE", help="replace the type filter")
    events.add_argument("--all-events", action="store_true", help="clear the type filter")
    computers = update.add_mutually_exclusive_group()
    computers.add_argument(
        "--computer", action="append", metavar="ID", help="replace the computer filter"
    )
    computers.add_argument("--all-computers", action="store_true", help="clear the computer filter")
    switch = update.add_mutually_exclusive_group()
    switch.add_argument("--enable", action="store_true", help="resume deliveries")
    switch.add_argument("--disable", action="store_true", help="stop deliveries")
    update.add_argument("--json", action="store_true", help=_ALREADY_JSON)
    update.set_defaults(fn=_cmd_webhooks_update)

    delete = verbs.add_parser("delete", help="remove it, and every delivery record it holds")
    delete.add_argument("id", metavar="ID")
    delete.add_argument("--json", action="store_true", help="the result as JSON")
    delete.set_defaults(fn=_cmd_webhooks_delete)

    rotate = verbs.add_parser("rotate", help="mint a new secret; prints it ONCE")
    rotate.add_argument("id", metavar="ID")
    rotate.add_argument("--json", action="store_true", help=_ALREADY_JSON)
    rotate.set_defaults(fn=_cmd_webhooks_rotate)

    test = verbs.add_parser("test", help="queue one signed delivery of a synthetic event")
    test.add_argument("id", metavar="ID")
    test.add_argument("--json", action="store_true", help=_ALREADY_JSON)
    test.set_defaults(fn=_cmd_webhooks_test)

    deliveries = verbs.add_parser(
        "deliveries", help="one page of deliveries, newest first (the newest hundred by default)"
    )
    deliveries.add_argument("id", metavar="ID")
    deliveries.add_argument(
        "--before",
        metavar="DELIVERY",
        help="the page before this delivery id: the last of the previous page",
    )
    deliveries.add_argument("--limit", type=int, help="how many, 1 to 100 (default 100)")
    deliveries.add_argument(
        "--state", choices=_api.DELIVERY_STATES, help="only deliveries in this state"
    )
    deliveries.add_argument("--json", action="store_true", help="the rows as JSON")
    deliveries.set_defaults(fn=_cmd_webhooks_deliveries)


# --- ssh -------------------------------------------------------------------

SSH_USAGE = """\
usage: mandala-py ssh <computer> [ssh-args ...]
       mandala-py ssh --setup <computer> [--key PATH] [--no-proof] [--json]

Real OpenSSH to a computer, through the platform's SSH gateway, as `user`.
Everything after the computer goes to ssh unchanged:

  mandala-py ssh dev
  mandala-py ssh dev -L 8080:localhost:8080
  mandala-py ssh dev -- uname -a

--setup registers your public key (--key PATH, or the first of
~/.ssh/id_ed25519.pub, id_ecdsa.pub, id_rsa.pub) unless it already is, and
switches SSH on for the computer. Run it once per computer. It proves the key
is yours by signing a challenge with `ssh-keygen -Y sign` (through ssh-agent,
or the private key beside the .pub, which may ask for its passphrase), so the
key also reaches a computer by its name; --no-proof skips that.

mandala-py ssh never falls back to `mandala-py terminal`, which needs no key.

environment:
  MANDALA_SSH_GATEWAY               gateway host[:port] (default ssh.mandala.computer:2222)
  MANDALA_SSH_GATEWAY_KNOWN_HOSTS   known_hosts line, or file, pinning that gateway's key
"""


def _ssh_usage_error(message: str, *, as_json: bool = False) -> int:
    if as_json:
        _json_failure({"code": "invalid_arguments", "message": message, "usage": SSH_USAGE})
        return 2
    print(SSH_USAGE.split("\n\n", 1)[0], file=sys.stderr)
    print(f"{PROG} ssh: error: {message}", file=sys.stderr)
    return 2


def _terminal_hint(target: str) -> str:
    return f'or use "{PROG} terminal {shlex.quote(target)}" for a shell without a key'


def _ssh_binary() -> str:
    """The ``ssh`` on PATH, or exit 127 — the shell's status for a missing command."""
    found = shutil.which("ssh")
    if found is None:
        print(
            f"{PROG}: no ssh command found on PATH; install OpenSSH, "
            f'or use "{PROG} terminal <computer>" for a shell without it',
            file=sys.stderr,
        )
        raise SystemExit(127)
    return found


def _exec(argv: list[str]) -> int:
    """Become ``ssh``, or on Windows run it and hand back its status."""
    sys.stdout.flush()
    sys.stderr.flush()
    if LOCAL_WINDOWS:
        return subprocess.call(argv)
    os.execv(argv[0], argv)
    raise AssertionError("unreachable")  # pragma: no cover


class _SshWords:
    """``mandala ssh``'s own options, the computer, what goes to ssh, and the
    first usage error in them, if any."""

    def __init__(self) -> None:
        self.setup = False
        self.key: str | None = None
        self.no_proof = False
        self.json = False
        self.help = False
        self.target: str | None = None
        self.rest: list[str] = []
        self.error: str | None = None

    @property
    def as_json(self) -> bool:
        """Whether a failure is reported as JSON: ``--json`` read as OUR flag.
        :func:`_parse_ssh` sets it only when it is ours — before the computer,
        or after it with ``--setup``. After the computer of a plain ``ssh`` it
        is the remote command's, is left in :attr:`rest`, and says nothing
        about ours."""
        return self.json

    def fail(self, message: str) -> None:
        if self.error is None:
            self.error = message


def _parse_ssh(words: list[str]) -> _SshWords:
    """``mandala ssh``'s own options, the computer, and what goes to ssh.

    Our options come before the computer; everything after it is ssh's. With
    ``--setup`` nothing goes to ssh, so ``--key``, ``--no-proof`` and ``--json`` may follow the
    computer too.

    A usage error is recorded and the reading goes on, so whether it is reported
    as JSON follows every flag given — a ``--json`` after the mistake included.
    """
    parsed = _SshWords()
    i = 0
    while i < len(words):
        word = words[i]
        if parsed.target is not None and not parsed.setup:
            parsed.rest = words[i:]
            break
        if word in ("-h", "--help"):
            parsed.help = True
        elif word == "--setup":
            parsed.setup = True
        elif word == "--json":
            parsed.json = True
        elif word == "--no-proof":
            parsed.no_proof = True
        elif word == "--key":
            if i + 1 >= len(words):
                parsed.fail("--key needs a PATH")
            else:
                parsed.key = words[i + 1]
                i += 1
        elif word.startswith("--key="):
            parsed.key = word.removeprefix("--key=")
        elif word.startswith("-"):
            where = "with --setup" if parsed.target is not None else "before the computer"
            parsed.fail(f"{_unknown_option(word)} {where}; ssh's own options go after the computer")
        elif parsed.target is None:
            parsed.target = word
        else:
            # Counted, not quoted: see _unexpected.
            parsed.fail("--setup takes one computer and nothing more")
        i += 1
    return parsed


def _cmd_ssh(parsed: _SshWords) -> int:
    if parsed.error is not None:
        return _ssh_usage_error(parsed.error, as_json=parsed.as_json)
    if parsed.help:
        print(SSH_USAGE, end="")
        return 0
    target = parsed.target
    if target is None:
        return _ssh_usage_error("name a computer", as_json=parsed.as_json)
    if parsed.setup:
        return _ssh_setup(target, parsed.key, as_json=parsed.json, no_proof=parsed.no_proof)
    if parsed.json:
        # ``mandala``'s word and exit status for it: the mode is refused, not
        # the words, so not ``invalid_arguments``.
        _json_failure(
            {"code": "unsupported_mode", "message": "ssh is interactive and has no --json output"}
        )
        return 2
    if parsed.key is not None:
        return _ssh_usage_error(
            "--key goes with --setup; to connect with a particular key, pass -i PATH "
            "after the computer"
        )
    if parsed.no_proof:
        return _ssh_usage_error("--no-proof goes with --setup")
    return _ssh_connect(target, parsed.rest)


#: A computer id OpenSSH can be handed: its destination, its ``HostKeyAlias``
#: and a ``~/.ssh/config`` ``Host`` / ``HostName``. Every id the platform mints
#: matches; anything else (a newline, a space, a leading ``-``) would be read by
#: ssh as another directive or option, so it is refused, not escaped.
_SSH_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _ssh_id(c: Computer) -> str:
    """``c``'s id, refused unless it is one OpenSSH reads as a single host."""
    if not _SSH_ID.fullmatch(c.id):
        _die(
            lambda s: f"the platform returned a computer id SSH cannot use: {s(c.id)}",
            "invalid_response",
        )
    return c.id


def _no_ssh(label: str, os_name: str) -> str:
    """Why a computer whose SSH is not available cannot run it. ``label`` is
    already spelled for where it goes."""
    if os_name == "macos":
        return f"{label} runs macOS, which does not support SSH"
    return f"{label} was made from a template that predates SSH; create a new computer to use SSH"


def _ssh_connect(target: str, extra: list[str]) -> int:
    ssh = _ssh_binary()
    gw = _openssh.gateway()
    quoted = shlex.quote(target)
    with _client() as client:
        # A session runs commands: by name, only on a complete listing.
        c = _resolve_to_change(client, target)
        computer_id = _ssh_id(c)
        label = c.name or c.id
        access = c.ssh_access()
        if access.available is False:
            _die(lambda s: f"{_no_ssh(s(label), c.os)}, {_terminal_hint(target)}")
        if not access.enabled:
            _die(
                lambda s: (
                    f'SSH is off for {s(label)}; run "{PROG} ssh --setup {quoted}" to turn it '
                    f"on, {_terminal_hint(target)}"
                )
            )
        keys = client.ssh_keys.list()
        if not keys:
            _die(
                f'you have no SSH keys registered; run "{PROG} ssh --setup {quoted}" to add '
                f"one, {_terminal_hint(target)}"
            )
        # Listed is not accepted: a key bound to another account is refused by
        # this account's computers, so holding only those keys would end in an
        # authentication failure inside ssh. A reach the platform did not
        # report counts as usable.
        if not any(k.reach != "another_account" for k in keys):
            _die(
                "every SSH key you hold is bound to another account, so this account's "
                f'computers refuse it; run "{PROG} ssh --setup {quoted} --key PATH" with a '
                "separate key, or re-add it from the dashboard",
                "ssh_key_elsewhere",
            )
    known_hosts = _openssh.known_hosts_path()
    _openssh.ensure_known_hosts(gw, known_hosts)
    return _exec(_openssh.ssh_argv(ssh, computer_id, gw, known_hosts, extra, windows=LOCAL_WINDOWS))


def _key_path(given: str | None) -> Path:
    if given is not None:
        return Path(given).expanduser()
    found = _openssh.find_default_key()
    if found is None:
        _die(_openssh.no_key_message())
    return found


#: ``(challenge, signature)``: what proves a key is the caller's.
_Proof = tuple[str, str]


def _prove(client: Client, public_key: Path, *, as_json: bool = False) -> _Proof | str:
    """``(challenge, signature)`` proving ``public_key`` is the caller's, or why
    not. Nothing is asked of the platform when there is no ``ssh-keygen`` to
    sign with."""
    keygen = shutil.which("ssh-keygen")
    if keygen is None:
        return "no ssh-keygen on PATH to sign with"
    try:
        issued = client.ssh_keys.challenge()
    except NotFoundError:
        return "this platform does not issue challenges"
    # Checked before ssh-keygen runs: the endpoint is only as trusted as the
    # base URL, and a signature is the private key vouching for these bytes.
    if issued.namespace != _openssh.SIGNING_NAMESPACE:
        _die(
            lambda s: (
                f"refusing to sign: the challenge names the signature namespace "
                f"{s(issued.namespace)}, not {_openssh.SIGNING_NAMESPACE}"
            ),
            "unexpected_challenge",
        )
    if not _openssh.CHALLENGE_SHAPE.fullmatch(issued.challenge):
        _die(
            lambda s: (
                f"refusing to sign: {s(issued.challenge)} is not a key registration challenge"
            ),
            "unexpected_challenge",
        )
    # Under --json, stderr is kept for the one error object: what ssh-keygen
    # says goes to the terminal instead.
    signature, reason = _openssh.sign_challenge(
        keygen,
        public_key,
        issued.namespace,
        issued.challenge,
        # Spelled terminal-safe: a line ssh-keygen prints can quote a path or
        # a key comment, which could hold an escape sequence.
        echo=lambda line: (_openssh.echo_terminal if as_json else _openssh.echo_stderr)(
            _shown(line)
        ),
    )
    if signature is None:
        return reason
    return issued.challenge, signature


def _signed_add(
    client: Client, line: str, proof: _Proof | str | None, replaces: str | None = None, **kw: Any
) -> SshKey:
    """Add ``line``, with ``proof`` when it is one. A signed add names the
    registration of the caller's it may replace (``replaces``, ``None`` for
    none), so one made since the last listing is refused, not replaced."""
    if isinstance(proof, tuple):
        return client.ssh_keys.add(
            line, challenge=proof[0], signature=proof[1], replaces=replaces, **kw
        )
    return client.ssh_keys.add(line, **kw)


def _registration_changed(err: ConflictError) -> bool:
    """A signed add refused because the key's registration changed under it."""
    return err.code == "registration_changed"


def _report_registration_changed(client: Client, line: str, *, as_json: bool) -> None:
    """Listed again after a ``registration_changed`` refusal, so the hint says
    what the key is registered as now."""
    if as_json:
        return
    try:
        now = _own_key(client, _openssh.fingerprint(line))
    except APIError:
        now = None
    _registration_changed_hint(now, as_json=as_json)


def _registration_changed_hint(now: SshKey | None, *, as_json: bool) -> None:
    """After a ``registration_changed`` refusal: nothing was replaced, and what
    the key is registered as now. Nothing is retried: whatever changed it may
    have meant to."""
    if as_json:
        return
    if now is None:
        state = "you hold no registration of it now"
    else:
        state = (
            f"it is now {_shown(now.id)} ({_shown(now.possession or 'possession unknown')}, "
            f"reach {_reach_label(now.reach)})"
        )
    print(
        f"{PROG}: this key was registered or removed elsewhere while it was being signed, so "
        f'nothing was replaced; {state}. Check "{PROG} ssh-key list" and run the command again',
        file=sys.stderr,
    )


def _conflict_hint(proof: _Proof | str | None, *, as_json: bool) -> None:
    """Before the platform's refusal of an add that carried no proof: what a
    proof would have changed. A signed add's conflict is left as it is, and so
    is one sent unsigned on purpose (``proof`` is ``""``); under ``--json`` the
    refusal stays the one line on stderr."""
    if isinstance(proof, tuple) or proof == "" or as_json:
        return
    why = "--no-proof" if proof is None else proof
    print(
        f"{PROG}: if somebody else registered this key without proving it is theirs, "
        f"adding it with proof replaces that registration; this add carried none "
        f"({_shown(why)})",
        file=sys.stderr,
    )


def _provable_here(key: SshKey) -> bool:
    """Whether a signed add of ``key``, already held, may replace its
    registration from here. A signed add binds the key to this credential's
    account alone: a key that reaches other accounts would lose them, and one
    bound to another account would move rather than be refused."""
    return key.possession == "unproven" and key.reach == "this_account"


def _how_to_prove(key: SshKey, *, held: bool = False) -> str:
    """The end of what is said about an unproven key. ``held``: ``--setup``,
    which leaves a key it finds as it is."""
    if key.reach not in (None, "this_account"):
        return "to prove it, remove it and add it again from the dashboard"
    if held:
        return (
            f"to prove it, run {PROG} ssh-key add for it where ssh-keygen can use the private "
            "key; that binds it to the API key it runs with"
        )
    return f"`{PROG} ssh-key challenge` says how to prove it is yours"


def _ssh_setup(target: str, key: str | None, *, as_json: bool, no_proof: bool = False) -> int:
    path = _key_path(key)
    line = _openssh.read_public_key(path)
    fingerprint = _openssh.fingerprint(line)
    gw = _openssh.gateway()
    with _client() as client:
        c = _resolve_to_change(client, target)
        # Before anything is registered or switched: an id ssh cannot be
        # handed, or a computer that cannot run SSH, should cost the caller
        # nothing but this read.
        _ssh_id(c)
        if c.ssh_access().available is False:
            _die(lambda s: _no_ssh(s(c.name or c.id), c.os))
        existing = _own_key(client, fingerprint)
        unproven_why = "--no-proof" if no_proof else ""
        if existing is None:
            proof = None if no_proof else _prove(client, path, as_json=as_json)
            if isinstance(proof, str):
                unproven_why = proof
            # Signing can wait on a passphrase or a touch: a key registered
            # meanwhile is kept as it is, not replaced by a signed add.
            held = _own_key(client, fingerprint) if isinstance(proof, tuple) else None
            try:
                if held is not None:
                    existing = registered = held
                else:
                    # Signed on condition that it is still not ours: one
                    # registered after that listing is refused, not replaced.
                    registered = _signed_add(client, line, proof, replaces=None)
            except ConflictError as err:
                # Registered between the listing and the add — by another
                # `--setup` of our own, or by somebody else. Only the first is
                # ours to carry on with; the second keeps the platform's refusal.
                existing = _own_key(client, fingerprint)
                if existing is None:
                    if _registration_changed(err):
                        _registration_changed_hint(None, as_json=as_json)
                    else:
                        _conflict_hint(proof, as_json=as_json)
                    raise
                registered = existing
        else:
            # A key already held is left as it is, and nothing is signed: a
            # signed add would bind it to the credential running this, so
            # revoking that credential would remove it, and a credential that
            # may not add keys would fail a setup that needs no add.
            registered = existing
            unproven_why = ""
        # Listed is not accepted (platform OPL-5617): a key bound to another
        # of the person's accounts is refused here, so SSH is not switched on
        # for it and nothing reads as success.
        if registered.reach == "another_account":
            _die(lambda s: _key_elsewhere(registered, target, s), "ssh_key_elsewhere")
        access = c.set_ssh_access(True)
    label = c.name or c.id
    # Checked before anything is printed: a setup that cannot work must not
    # say "SSH is on" or hand a script a success object first.
    if access.available is False:
        _die(lambda s: _no_ssh(s(label), c.os))
    if access.error:
        _die(
            lambda s: f"the computer's host refused the SSH setting: {s(access.error)}",
            "ssh_refused",
        )
    _openssh.ensure_known_hosts(gw, _openssh.known_hosts_path())
    command = f"{PROG} ssh {shlex.quote(target)}"
    if as_json:
        _json(
            {
                "computer": c.id,
                "name": c.name,
                "key": dict(registered.raw),
                "key_added": existing is None,
                "ssh": dict(access.raw),
                "command": command,
            }
        )
    else:
        state = "already registered" if existing is not None else "registered"
        print(f"key {_shown(registered.fingerprint)} ({_shown(registered.name)}) {state}")
        print(f"SSH is on for {_shown(label)}")
        print(f"connect with: {command}")
    if access.pending:
        print(
            f"{PROG}: {_shown(label)} has not received the setting yet; it is sent again "
            "automatically, and connecting sends it first",
            file=sys.stderr,
        )
    if registered.possession == "unproven":
        why = f" ({_shown(unproven_why)})" if unproven_why else ""
        print(
            f"{PROG}: key {_shown(registered.fingerprint)} is unproven{why}: {command} "
            "connects by the computer's id, so it works, but ssh to the computer by its "
            f"name is refused; {_how_to_prove(registered, held=existing is not None)}",
            file=sys.stderr,
        )
    return 0


def _key_elsewhere(key: SshKey, target: str | None, spell: _Spell) -> str:
    """Why ``--setup`` stops for a key this account refuses: it is registered
    to the caller, bound to another of their accounts. Adding it again is a
    conflict, since a key is registered once, and an API key cannot remove a
    key bound elsewhere; the dashboard can, and a key added there works
    everywhere. ``ssh-key list``, which names no computer, passes ``None``."""
    computer = "<computer>" if target is None else shlex.quote(target)
    return (
        f"key {spell(key.fingerprint)} ({spell(key.name)}) is registered for another of your "
        "accounts, so this account's computers refuse it. To use it on every account, remove "
        "it and add it again from the dashboard (a computer's Settings, SSH tab); or use a "
        f"separate key: {PROG} ssh --setup {computer} --key PATH"
    )


def _reach_label(reach: str | None) -> str:
    """A key's reach as ``ssh-key list`` shows it, in the MCP server's words:
    whether this account's computers accept the key, and so whether this
    credential can remove it (only a ``this_account`` key). A word this CLI
    does not know is shown as sent; a platform that does not report reach
    shows ``-``."""
    labels = {
        "everywhere": "every account",
        "this_account": "this account",
        "another_account": "another account (refused here)",
    }
    return labels.get(reach or "", reach or "-")


def _own_key(client: Client, fingerprint: str) -> SshKey | None:
    return next((k for k in client.ssh_keys.list() if k.fingerprint == fingerprint), None)


def _key_rows(keys: Sequence[SshKey]) -> str:
    rows = [
        (k.id, k.key_type, k.fingerprint, k.last_used_at or "never", _reach_label(k.reach), k.name)
        for k in keys
    ]
    return _table(("ID", "TYPE", "FINGERPRINT", "LAST USED", "REACH", "NAME"), rows)


def _cmd_ssh_key_list(args: argparse.Namespace) -> int:
    with _client() as client:
        keys = client.ssh_keys.list()
    if args.json:
        _json([k.raw for k in keys])
    elif keys:
        print(_key_rows(keys))
    else:
        print("no SSH keys", file=sys.stderr)
    if not args.json:
        # What to do about a key this account refuses, after the table, on
        # stderr so the table still pipes clean.
        for k in keys:
            if k.reach == "another_account":
                print(f"{PROG}: {_key_elsewhere(k, None, _shown)}", file=sys.stderr)
    return 0


def _cmd_ssh_key_challenge(args: argparse.Namespace) -> int:
    with _client() as client:
        issued = client.ssh_keys.challenge()
    if args.json:
        _json(issued.raw)
        return 0
    print(f"challenge   {_shown(issued.challenge)}")
    print(f"namespace   {_shown(issued.namespace)}")
    print(f"expires at  {_shown(issued.expires_at)}")
    print(f"sign with   {_shown(issued.sign_command)}")
    print(
        f"{PROG}: replace the key file in that command with yours, save what it prints, then "
        f"`{PROG} ssh-key add <.pub> --challenge <challenge> --signature-file <file>`",
        file=sys.stderr,
    )
    return 0


def _signature(path: str) -> str:
    """The armored signature in a file, or on standard input for ``-``."""
    if path == "-":
        return sys.stdin.read()
    try:
        return Path(path).expanduser().read_text()
    except (OSError, UnicodeDecodeError) as err:
        raise ValueError(f"cannot read the signature in {path}: {err}") from None


def _cmd_ssh_key_add(args: argparse.Namespace) -> int:
    if (args.challenge is None) != (args.signature_file is None):
        raise ValueError("--challenge and --signature-file go together: pass both or neither")
    if args.no_proof and args.challenge is not None:
        raise ValueError("--no-proof goes without --challenge and --signature-file")
    path = _key_path(args.path)
    line = _openssh.read_public_key(path)
    why = ""
    with _client() as client:
        if args.challenge is not None:
            signature = _signature(args.signature_file)
            # A signed add replaces an unproven registration: it names the one
            # held now (or none), so one made after this listing is refused
            # rather than replaced. Which key may be signed for is the
            # caller's call here, as it always was: the signature is theirs.
            held = _own_key(client, _openssh.fingerprint(line))
            try:
                key = client.ssh_keys.add(
                    line,
                    name=args.name,
                    challenge=args.challenge,
                    signature=signature,
                    replaces=held.id if held is not None else None,
                )
            except ConflictError as err:
                if _registration_changed(err):
                    _report_registration_changed(client, line, as_json=args.json)
                raise
        else:
            held = None
            if not args.no_proof and shutil.which("ssh-keygen") is not None:
                held = _own_key(client, _openssh.fingerprint(line))
            if held is not None and not _provable_here(held):
                # Already held where a signed add would narrow or move it:
                # added unsigned, so it is refused as a duplicate as before.
                key = client.ssh_keys.add(line, name=args.name)
            else:
                proof = None if args.no_proof else _prove(client, path, as_json=args.json)
                why = "--no-proof" if proof is None else proof if isinstance(proof, str) else ""
                replaces: str | None = None
                if isinstance(proof, tuple):
                    # Signing can wait on a passphrase or a touch: a key held
                    # by now where a signed add would narrow or move it is
                    # sent unsigned, and refused as a duplicate. Otherwise the
                    # add names what it saw (the unproven key, or none), so a
                    # registration made after this listing is not replaced.
                    held = _own_key(client, _openssh.fingerprint(line))
                    if held is not None and not _provable_here(held):
                        proof = ""
                    replaces = held.id if held is not None else None
                try:
                    key = _signed_add(client, line, proof, replaces=replaces, name=args.name)
                except ConflictError as err:
                    if _registration_changed(err):
                        _report_registration_changed(client, line, as_json=args.json)
                    else:
                        _conflict_hint(proof, as_json=args.json)
                    raise
    if args.json:
        _json(key.raw)
    else:
        print(f"added {_shown(key.id)}  {_shown(key.fingerprint)}  {_shown(key.name)}")
        if key.possession == "unproven":
            shown = f" ({_shown(why)})" if why else ""
            print(
                f"{PROG}: this key is unproven{shown}, so it connects to a computer named by "
                f"its id only; {_how_to_prove(key)}",
                file=sys.stderr,
            )
    return 0


def _cmd_ssh_key_rm(args: argparse.Namespace) -> int:
    with _client() as client:
        try:
            client.ssh_keys.remove(args.id)
        except NotFoundError as err:
            # The platform answers 404 both for an id it does not know and for
            # a key this credential may not remove (reach ``everywhere`` or
            # ``another_account``). Same class, status and ids, so ``--json``
            # and the exit status are as they were; only the sentence names
            # both causes and where the second is fixed.
            raise NotFoundError(
                f"no SSH key {args.id} that this API key can remove: a key added from the "
                "dashboard (reach every account) or bound to another account (reach another "
                "account) is removed from the dashboard; `ssh-key list` shows each key's reach",
                status=err.status,
                body=err.body,
                retry_after=err.retry_after,
                request_id=err.request_id,
                allow=err.allow,
                www_authenticate=err.www_authenticate,
                method=err.method,
            ) from err
    if args.json:
        _json({"id": args.id, "removed": True})
    else:
        print(f"removed {args.id}")
    return 0


def _access_lines(label: str, os_name: str, access: SshAccess) -> list[str]:
    """The lines of ``ssh-access``; ``label`` and the host's error are escaped."""
    label = _shown(label)
    lines = [f"SSH is {'on' if access.enabled else 'off'} for {label}"]
    if access.available is False:
        lines.append(f"  {_no_ssh(label, os_name)}")
    elif access.available is None:
        lines.append(
            f"  whether {label} can run SSH is not known yet; it is checked at its next start"
        )
    if access.enabled:
        lines.append(f"  keys: {access.keys_pushed} of {access.key_count} delivered")
    if access.pending:
        lines.append("  pending: the computer's host has not received the current setting yet")
    # On macOS the error only repeats that SSH is not supported there.
    if access.error and not (access.available is False and os_name == "macos"):
        lines.append(f"  error: {_shown(access.error)}")
    return lines


def _cmd_ssh_access(args: argparse.Namespace) -> int:
    with _client() as client:
        # Only a change needs a complete listing to match a name in.
        c = (
            _resolve(client, args.target)
            if args.state is None
            else _resolve_to_change(client, args.target)
        )
        if args.state is None:
            access = c.ssh_access()
        else:
            access = c.set_ssh_access(args.state == "on")
    if args.json:
        _json(access.raw)
    else:
        print("\n".join(_access_lines(c.name or c.id, c.os, access)))
    return 0


def _reads_as_ipv4(text: str) -> bool:
    """Whether some resolver may read *text* as an IPv4 address.

    One to four dot-separated parts, each digits or ``0x`` and hex digits.
    That takes in every form ``inet_aton`` reads (decimal, ``0x`` hex,
    leading-``0`` octal, the last part filling the bytes the others leave, so
    ``10.5`` is 10.0.0.5 and ``167772165`` is too) and the looser ones macOS
    reads as well: ``08.0.0.1`` is 8.0.0.1 there, ``192.168.1.09`` an address
    and ``0x.1`` 0.0.0.1. No range check either: refusing a name no resolver
    would take costs only the name, missing one some resolver takes lets a
    block capture that address. Pure: no DNS.
    """
    parts = text.split(".")
    return len(parts) <= 4 and all(
        re.fullmatch(r"0[xX][0-9a-fA-F]*|[0-9]+", part) for part in parts
    )


def _names_another_destination(name: str, computers: Collection[Computer]) -> bool:
    """Whether ssh would also read ``name``, as a ``Host``, as some other place.

    OpenSSH matches ``Host`` patterns without regard to case, so these are
    compared lowercased: the gateway's own alias, ``localhost``, a bare number
    (``ssh 167772165`` is 10.0.0.5), any IPv4 address in the forms a resolver
    reads (``10.5`` is 10.0.0.5 too; see :func:`_reads_as_ipv4`), a dotted
    name shaped like a hostname (its last label empty, as in ``github.com.``,
    all letters like a top-level domain, or an ``xn--`` one), and any listed
    computer's id, which is that computer's Host when its own name cannot be
    one. A dotted name whose last label has a digit, such as ``ubuntu-24.04``,
    names no other place: no top-level domain has one.
    """
    folded = name.lower()
    if folded in (_openssh.GATEWAY_ALIAS, "localhost"):
        return True
    if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", folded):
        return True
    if "." in folded:
        if _reads_as_ipv4(folded):
            return True
        last = folded.rsplit(".", 1)[1]
        if not last or re.fullmatch(r"[a-z]+", last) or last.startswith("xn--"):
            return True
    return any(o.id.lower() == folded for o in computers)


def _other_written_blocks(
    path: Path, computer_id: str
) -> tuple[str, list[_openssh.WrittenBlock], bool]:
    """The blocks in the ssh config at *path* written for computers other
    than *computer_id*, as :func:`_openssh.written_blocks` reads them, the
    text they stand in, and whether that text is not the file's own (see
    below). A file that is missing or cannot be read holds none.

    The file is decoded as :func:`_openssh.write_config` reads it, so a block
    moved from this text is written back with the bytes it had. Only when that
    decode fails is it decoded as UTF-8 with any byte that is not UTF-8
    replaced, so one stray byte (a Latin-1 comment, say) does not hide every
    block in it; its line endings are made ``\\n`` as :meth:`Path.read_text`
    makes them, and the third value is true. ``--write`` still reads the file
    strictly, so it fails on such a file without changing it, as it did
    before; the gateway's known_hosts file has been refreshed by then.
    """
    undecodable = False
    try:
        text = path.read_text()
    except UnicodeDecodeError:
        try:
            raw = path.read_bytes()
        except OSError:
            return "", [], False
        text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
        undecodable = True
    except OSError:
        return "", [], False
    return text, [b for b in _openssh.written_blocks(text) if b.id != computer_id], undecodable


def _uses_host(block: _openssh.WrittenBlock, host: str) -> bool:
    """Whether *block* has *host* among its ``Host`` aliases, compared without regard to case."""
    return any(h.lower() == host.lower() for h in block.hosts)


def _cmd_ssh_config(args: argparse.Namespace) -> int:
    gw = _openssh.gateway()
    with _client() as client:
        computers = client.computers.list(allow_partial=True)
        c = _resolve(client, args.target, computers)
    # Before a byte of the block is printed or written: the id is its HostName
    # and HostKeyAlias, and its Host when the name cannot be one.
    computer_id = _ssh_id(c)
    # A name two computers share would give two blocks one Host, and ssh would
    # only ever use the first; the id is unique.
    # A listing that may not hold every computer cannot prove the name is
    # unique, so the id is used then too.
    unchecked = not computers.is_complete
    shared = bool(c.name) and any(o.name == c.name and o.id != c.id for o in computers)
    # A name is also refused as the Host when ssh would read it as some other
    # destination: a block written under it would take over every connection
    # the user makes there, so a teammate naming a computer "github.com" could
    # send the user's pushes through the gateway to their own guest.
    taken = bool(c.name) and _names_another_destination(c.name, computers)
    host = computer_id if unchecked or shared or taken else _openssh.host_alias(c.name, computer_id)
    # The listing holds only this key's account, so the blocks already in
    # ~/.ssh/config count too: one written for another computer, from another
    # account say, under this name (or with it as its id) would get
    # `ssh <name>` whenever it came first. This computer's own block is the
    # one --write replaces, so it never counts.
    path = Path.home() / ".ssh" / "config"
    config, others, undecodable = _other_written_blocks(path, computer_id)
    folded = host.lower()
    clashes = host != computer_id and any(
        folded == b.id.lower() or _uses_host(b, folded) for b in others
    )
    if clashes:
        host = computer_id
    # The id is the last Host there is. When another computer's block already
    # has it among its Host aliases (one named after this computer's id, say),
    # a second block under it would never be reached: `ssh <id>` would go to
    # that other computer. Refused, whatever put the id here, before anything
    # is written. Aliases are compared as written: a wildcard pattern such as
    # `vm-*` is not expanded.
    holders = [b for b in others if _uses_host(b, host)]
    moved: _openssh.WrittenBlock | None = None
    if holders:
        holder = holders[0]
        # One shape has a way out: the two computers are named after each
        # other's ids (they are in different accounts, so neither listing
        # shows the other). The holder is under this computer's id, which is
        # its name, and this computer's name is the holder's id. Whichever
        # block is written second falls back to its id, which the first holds,
        # so removing a block and running again only swaps which one refuses.
        # The one state where neither refuses is both under their ids, so
        # --write moves the holder's block there too: only its single Host
        # line, which must be the one alias the CLI writes, and only when no
        # other block holds the holder's id and that id can be a Host. Print
        # and --json write nothing, so they refuse and say how to get there.
        mutual = (
            len(holders) == 1
            and host == computer_id
            and (c.name or "").lower() == holder.id.lower()
            and holder.id.lower() != computer_id.lower()
            and len(holder.host_lines) == 1
            and len(holder.host_lines[0]) == 1
            and _SSH_ID.fullmatch(holder.id) is not None
            and not any(
                b is not holder and (b.id == holder.id or _uses_host(b, holder.id)) for b in others
            )
        )
        if mutual and undecodable:
            # --write reads the file strictly and fails on it, so pointing
            # there would only fail; the byte has to go first.
            _die(
                lambda spell: (
                    f"a block in ~/.ssh/config for computer {spell(holder.id)} already uses "
                    f"Host {spell(host)}, and ~/.ssh/config holds a byte that is not valid "
                    "in the system's text encoding; fix that byte, then run again"
                ),
                "conflict",
            )
        if not mutual:
            _die(
                lambda spell: (
                    f"a block in ~/.ssh/config for computer {spell(holder.id)} already uses "
                    f"Host {spell(host)}; remove that block, then run again"
                ),
                "conflict",
            )
        if not args.write:
            _die(
                lambda spell: (
                    f"a block in ~/.ssh/config for computer {spell(holder.id)} already uses "
                    f"Host {spell(host)}, and the two computers are named after each other's "
                    f"ids; run this command with --write to move both to their ids "
                    f"(Host {spell(holder.id)} and Host {spell(computer_id)})"
                ),
                "conflict",
            )
        moved = holder
    known_hosts = _openssh.known_hosts_path()
    _openssh.ensure_known_hosts(gw, known_hosts)
    if unchecked:
        print(
            f"{PROG}: could not check other computers' names; using Host {_shown(c.id)} instead",
            file=sys.stderr,
        )
    elif shared and host != c.name:
        print(
            f"{PROG}: another computer is also named {_shown(c.name)}; "
            f"using Host {_shown(c.id)} instead",
            file=sys.stderr,
        )
    elif taken and host != c.name:
        print(
            f"{PROG}: the name {_shown(c.name)} cannot be a Host, since ssh would also "
            f"use it for another destination; using Host {_shown(c.id)} instead",
            file=sys.stderr,
        )
    elif clashes:
        print(
            f"{PROG}: a block in ~/.ssh/config already uses the name {_shown(c.name)} "
            f"for another computer; using Host {_shown(c.id)} instead",
            file=sys.stderr,
        )
    snippet = _openssh.config_snippet(host, computer_id, gw, known_hosts)
    # The moved block rides along with this computer's, so the one merge
    # replaces both where they stand; the printed and --json config stay this
    # computer's own.
    written = snippet + _openssh.under_its_id(config, moved) + "\n" if moved else snippet
    changed = _openssh.write_config(path, written) if args.write else None
    if moved is not None:
        print(
            f"{PROG}: computer {_shown(moved.id)} is named after this computer's id; "
            f"moved its block to Host {_shown(moved.id)} as well",
            file=sys.stderr,
        )
    if args.json:
        _json(
            {
                "computer": c.id,
                "name": c.name,
                "host": host,
                "config": snippet,
                "path": str(path) if args.write else None,
                "changed": changed,
            }
        )
    elif args.write:
        verb = "wrote" if changed else "already up to date:"
        print(f"{verb} Host {_shown(host)} in {path}")
        print(f"connect with: ssh {_shown(host)}")
    else:
        print(snippet, end="")
    return 0


def _ssh_parsers(sub: Any) -> None:
    # Listed for --help only: `main` answers every `mandala ssh …` itself.
    sub.add_parser(
        "ssh",
        help=f"real OpenSSH to a computer, through the gateway ({PROG} ssh --help)",
        add_help=False,
    )

    keys = sub.add_parser("ssh-key", help="your SSH public keys")
    verbs = keys.add_subparsers(dest="verb", required=True)
    listing = verbs.add_parser("list", help="your registered keys")
    listing.add_argument("--json", action="store_true", help="the rows as JSON")
    listing.set_defaults(fn=_cmd_ssh_key_list)
    add = verbs.add_parser(
        "add",
        help="register a public key, proven yours by signing a challenge with ssh-keygen",
    )
    add.add_argument(
        "path",
        metavar="PATH",
        nargs="?",
        help="a .pub file (default: the first of ~/.ssh/id_ed25519.pub, id_ecdsa.pub, id_rsa.pub)",
    )
    add.add_argument("--name", help="a label (default: the key's comment)")
    add.add_argument(
        "--challenge", help="a challenge from `ssh-key challenge`, signed with this key"
    )
    add.add_argument(
        "--signature-file",
        metavar="FILE",
        help="the signature `ssh-keygen -Y sign` printed for --challenge (- for stdin)",
    )
    add.add_argument(
        "--no-proof",
        action="store_true",
        help="add it unproven, without running ssh-keygen: it reaches computers by id only",
    )
    add.add_argument("--json", action="store_true", help="the key as JSON")
    add.set_defaults(fn=_cmd_ssh_key_add)
    challenge = verbs.add_parser(
        "challenge", help="a challenge to sign, to add a key as proven to be yours"
    )
    challenge.add_argument("--json", action="store_true", help="the challenge as JSON")
    challenge.set_defaults(fn=_cmd_ssh_key_challenge)
    rm = verbs.add_parser("rm", help="remove a key")
    rm.add_argument("id", metavar="ID")
    rm.add_argument("--json", action="store_true", help="the result as JSON")
    rm.set_defaults(fn=_cmd_ssh_key_rm)

    access = sub.add_parser("ssh-access", help="show, or switch, SSH for a computer")
    access.add_argument("target", metavar="computer", help="computer name or id")
    access.add_argument("state", nargs="?", choices=("on", "off"), help="omit to show the status")
    access.add_argument("--json", action="store_true", help="the setting as JSON")
    access.set_defaults(fn=_cmd_ssh_access)

    config = sub.add_parser("ssh-config", help="a ~/.ssh/config block for a computer")
    config.add_argument("target", metavar="computer", help="computer name or id")
    config.add_argument(
        "--write", action="store_true", help="add it to ~/.ssh/config, replacing an earlier one"
    )
    config.add_argument("--json", action="store_true", help="the block as JSON")
    config.set_defaults(fn=_cmd_ssh_config)


# --- browser proxy ---------------------------------------------------------


def _bypass_list(values: Sequence[str] | None) -> list[str] | None:
    """A bypass list as typed: each value comma-separated and repeatable, so
    ``--bypass a.com,b.com`` and ``--bypass a.com --bypass b.com`` say the
    same thing. ``None`` when none was given, so the setting is sent without
    one. An empty entry is refused, as the SDK refuses one: ``--bypass ''``
    would otherwise send an empty list and look like it had said something.
    Nothing else is checked here: which entries are valid is the platform's
    rule, and its refusal names the entry."""
    if values is None:
        return None
    entries = [e.strip() for v in values for e in v.split(",")]
    if not all(entries):
        _die("--bypass has an empty entry; name each host, comma-separated", "invalid_arguments")
    return entries


#: How long ``--wait`` watches a computer that may be starting, and how often.
_PROXY_WAIT_SECONDS = 180.0
_PROXY_POLL_SECONDS = 2.0


def _wait_for_proxy(c: Computer, *, expect_browser_proxy: bool) -> None:
    """``--wait``: until the computer's browsers have the change.

    Every read is judged the same way, and the first comes after the change, so
    the answer is about the computer now and not the PATCH's reply. A running
    computer is done once nothing is pending. A stopped or suspended one with an
    explicit ``running_ram_mb`` of 0 has no start under way and runs no browser:
    the change is stored and it is given the setting as it starts, which is said
    rather than reported as a failure of a change that was made. An absent
    ``running_ram_mb`` is unknown and a positive one is a start admitted, so
    those are watched, and running out of time on them is a timeout. Any other
    state is one only the SDK's own wait reads.

    Reads are the SDK wait's: each bounded by the deadline, and one that failed
    is polled through if it may pass, after its ``Retry-After``.
    """

    def judge(start_failed: str) -> str | MandalaError:
        if c.status == "running":
            pending = c.browser_proxy_pending or (expect_browser_proxy and not c.browser_proxy)
            return "applying" if pending else "applied"
        if c.status not in ("stopped", "suspended"):
            return c._browser_proxy_state(expect_browser_proxy, start_failed)
        if not c._nothing_admitted():
            return "applying"
        print(
            f"{_shown(c.name or c.id)} is {_shown(c.status)}: "
            "the change is stored and applied as it starts",
            file=sys.stderr,
        )
        return "applied"

    def timed_out(observed: bool, fresh: bool, state: str) -> str:
        last = f"last read {_shown(c.status or 'unknown')}" if observed else "never read"
        return (
            f"{c.id} was not confirmed within {_PROXY_WAIT_SECONDS:g}s ({last}), so whether its "
            "browsers have this change is unknown; the change itself is saved"
        )

    c._wait_for_state(_PROXY_WAIT_SECONDS, _PROXY_POLL_SECONDS, "applied", judge, timed_out)


def _computer_record(c: Computer) -> dict[str, Any]:
    """The computer's own record, as ``--json`` prints it after a change: the
    API's answer verbatim, less ``vnc``.

    ``mandala`` prints the same record, with ``vnc`` left out the same way: its
    URLs carry the desktop's credentials, and a change's result is not where a
    script should be handed them."""
    return {key: value for key, value in c.raw.items() if key != "vnc"}


def _proxy_result(args: argparse.Namespace, c: Computer, *, record: bool = False) -> int:
    """What a ``browser-proxy`` verb prints. ``record``: ``set`` and ``clear``,
    whose ``--json`` is the computer's record, as ``mandala``'s is; ``get``'s
    is the setting alone, with the computer's id and name."""
    proxy = c.browser_proxy
    pending = c.browser_proxy_pending
    if args.json and record:
        _json(_computer_record(c))
        return 0
    if args.json:
        _json(
            {
                "id": c.id,
                "name": c.name,
                "browser_proxy": c.raw.get("browser_proxy"),
                "browser_proxy_pending": pending,
            }
        )
        return 0
    label = _shown(c.name or c.id)
    if proxy is None:
        print(f"{label}: no browser proxy; its browsers go out directly")
    else:
        print(f"{label}: browsers through {_shown(proxy.server)}")
        if proxy.bypass:
            print(f"  bypass: {', '.join(_shown(entry) for entry in proxy.bypass)}")
        if proxy.credentials_secret_id:
            print(f"  credentials: secret {_shown(proxy.credentials_secret_id)}")
    if pending:
        print("  pending: the computer's browsers do not have this setting yet")
    return 0


def _cmd_browser_proxy_get(args: argparse.Namespace) -> int:
    with _client() as client:
        c = _resolve(client, args.target).refresh()
    return _proxy_result(args, c)


def _same_proxy_server(a: str, b: str) -> bool:
    """Whether two proxy URLs name the same server: the scheme, host and port,
    compared without case, as the platform stores a server. A proxy's
    credentials are sent to its server on every request, so they are carried
    over only to the server they were set for; ``False`` when either will not
    parse, which refuses the carry rather than guessing."""

    def parts(value: str) -> tuple[str, str, int | None] | None:
        try:
            u = urllib.parse.urlsplit(value.strip())
            return (u.scheme.lower(), (u.hostname or "").lower(), u.port)
        except ValueError:
            return None

    left = parts(a)
    return left is not None and left[1] != "" and left == parts(b)


def _cmd_browser_proxy_set(args: argparse.Namespace) -> int:
    proxy: BrowserProxyArgs = {"server": args.url}
    bypass = _bypass_list(args.bypass)
    if bypass is not None:
        proxy["bypass"] = bypass
    if args.credentials is not None:
        proxy["credentials_secret_id"] = args.credentials
    # Checked before the computer is looked up, so a malformed value costs no
    # request. The platform's rules on the URL itself are its own to apply.
    _api.browser_proxy_body(proxy)
    key = _sent_key(args)
    with _client() as client:
        c = _resolve_to_change(client, args.target)
        if args.credentials is None and not args.no_credentials:
            # The setting is replaced whole, so a change that named no
            # credentials would remove the proxy's, and its upstream would then
            # answer every browser 407. Read fresh, not off the listing the name
            # was resolved from, and carry the id over, but only to the same
            # server: the credentials are sent to the proxy on every request.
            current = c.refresh().browser_proxy
            if current is not None and current.credentials_secret_id is not None:
                if not _same_proxy_server(current.server, args.url):
                    _die(
                        lambda s: (
                            f"the proxy's credentials ({s(current.credentials_secret_id)}) are for "
                            f"{s(current.server)}, not {args.url}; give --credentials SECRET_ID to "
                            "use credentials with the new server, or --no-credentials to set it "
                            "without any"
                        ),
                        "invalid_arguments",
                    )
                proxy["credentials_secret_id"] = current.credentials_secret_id
        c = c.set_browser_proxy(proxy, idempotency_key=key)
        if args.wait:
            _wait_for_proxy(c, expect_browser_proxy=True)
    return _proxy_result(args, c, record=True)


def _cmd_browser_proxy_clear(args: argparse.Namespace) -> int:
    key = _sent_key(args)
    with _client() as client:
        c = _resolve_to_change(client, args.target).set_browser_proxy(None, idempotency_key=key)
        if args.wait:
            _wait_for_proxy(c, expect_browser_proxy=False)
    return _proxy_result(args, c, record=True)


def _browser_proxy_parser(sub: Any) -> None:
    proxy = sub.add_parser("browser-proxy", help="a proxy for a computer's browsers")
    verbs = proxy.add_subparsers(dest="verb", required=True)
    get = verbs.add_parser("get", help="show a computer's browser proxy")
    get.add_argument("target", metavar="computer", help="computer name or id")
    get.add_argument(
        "--json", action="store_true", help="the setting as JSON, with the computer's id and name"
    )
    get.set_defaults(fn=_cmd_browser_proxy_get)
    put = verbs.add_parser(
        "set",
        help="send a computer's browsers through a proxy, replacing any it has; "
        "its credentials are kept when the server is unchanged",
    )
    put.add_argument("target", metavar="computer", help="computer name or id")
    put.add_argument("url", metavar="URL", help="the proxy, e.g. http://proxy.example.com:3128")
    put.add_argument(
        "--bypass",
        action="append",
        metavar="LIST",
        help="hosts the browsers reach directly, comma-separated; repeat for more",
    )
    creds = put.add_mutually_exclusive_group()
    creds.add_argument(
        "--credentials",
        metavar="SECRET_ID",
        help="the id of a secret holding user:password for the proxy, bound to the "
        "computer as a file (default: keep the proxy's current credentials when the "
        "server is unchanged)",
    )
    creds.add_argument(
        "--no-credentials",
        action="store_true",
        help="remove the proxy's credentials rather than keep them",
    )
    put.add_argument(
        "--wait",
        action="store_true",
        help="return once the computer's browsers have it (a stopped one gets it as it starts)",
    )
    _key_option(put)
    put.add_argument("--json", action="store_true", help="the computer's record as JSON")
    put.set_defaults(fn=_cmd_browser_proxy_set)
    clear = verbs.add_parser(
        "clear", help="remove a computer's browser proxy; its browsers go out directly"
    )
    clear.add_argument("target", metavar="computer", help="computer name or id")
    clear.add_argument(
        "--wait",
        action="store_true",
        help="return once the computer's browsers no longer use it (a stopped one: as it starts)",
    )
    _key_option(clear)
    clear.add_argument("--json", action="store_true", help="the computer's record as JSON")
    clear.set_defaults(fn=_cmd_browser_proxy_clear)


# --- egress proxy ----------------------------------------------------------


def _egress_proxy_result(args: argparse.Namespace, c: Computer, *, record: bool = False) -> int:
    """What an ``egress-proxy`` verb prints; ``record`` as in :func:`_proxy_result`."""
    proxy = c.egress_proxy
    pending = c.egress_proxy_pending
    if args.json and record:
        _json(_computer_record(c))
        return 0
    if args.json:
        _json(
            {
                "id": c.id,
                "name": c.name,
                "egress_proxy": c.raw.get("egress_proxy"),
                "egress_proxy_pending": pending,
            }
        )
        return 0
    label = _shown(c.name or c.id)
    if proxy is None:
        print(f"{label}: no egress proxy; its traffic goes out directly")
    else:
        print(f"{label}: all outbound TCP through {_shown(proxy.server)}")
        if proxy.credentials_secret_id:
            print(f"  credentials: secret {_shown(proxy.credentials_secret_id)}")
    if pending:
        print(
            "  pending: its host does not hold the proxy's credentials yet; "
            "connections are closed until it does"
        )
    return 0


def _cmd_egress_proxy_get(args: argparse.Namespace) -> int:
    with _client() as client:
        c = _resolve(client, args.target).refresh()
    return _egress_proxy_result(args, c)


def _cmd_egress_proxy_set(args: argparse.Namespace) -> int:
    proxy: EgressProxyArgs = {"server": args.url}
    if args.credentials is not None:
        proxy["credentials_secret_id"] = args.credentials
    # Checked before the computer is looked up, so a malformed value costs no
    # request. The platform's rules on the URL itself are its own to apply.
    _api.egress_proxy_body(proxy)
    key = _sent_key(args)
    with _client() as client:
        c = _resolve_to_change(client, args.target)
        if args.credentials is None and not args.no_credentials:
            # browser-proxy set's rule: the setting is replaced whole, so read
            # fresh and carry the current id over, but only to the same server,
            # since the proxy is signed in to with it.
            current = c.refresh().egress_proxy
            if current is not None and current.credentials_secret_id is not None:
                if not _same_proxy_server(current.server, args.url):
                    _die(
                        lambda s: (
                            f"the egress proxy's credentials "
                            f"({s(current.credentials_secret_id)}) are for "
                            f"{s(current.server)}, not {args.url}; give --credentials "
                            "SECRET_ID to use credentials with the new server, or "
                            "--no-credentials to set it without any"
                        ),
                        "invalid_arguments",
                    )
                proxy["credentials_secret_id"] = current.credentials_secret_id
        c = c.set_egress_proxy(proxy, idempotency_key=key)
    return _egress_proxy_result(args, c, record=True)


def _cmd_egress_proxy_clear(args: argparse.Namespace) -> int:
    key = _sent_key(args)
    with _client() as client:
        c = _resolve_to_change(client, args.target).set_egress_proxy(None, idempotency_key=key)
    return _egress_proxy_result(args, c, record=True)


def _egress_proxy_parser(sub: Any) -> None:
    proxy = sub.add_parser("egress-proxy", help="a proxy for ALL of a computer's outbound TCP")
    verbs = proxy.add_subparsers(dest="verb", required=True)
    get = verbs.add_parser("get", help="show a computer's egress proxy")
    get.add_argument("target", metavar="computer", help="computer name or id")
    get.add_argument(
        "--json", action="store_true", help="the setting as JSON, with the computer's id and name"
    )
    get.set_defaults(fn=_cmd_egress_proxy_get)
    put = verbs.add_parser(
        "set",
        help="send ALL of a computer's outbound TCP through a proxy, replacing any it has; "
        "its credentials are kept when the server is unchanged",
    )
    put.add_argument("target", metavar="computer", help="computer name or id")
    put.add_argument("url", metavar="URL", help="the proxy, e.g. https://proxy.example.com:3128")
    creds = put.add_mutually_exclusive_group()
    creds.add_argument(
        "--credentials",
        metavar="SECRET_ID",
        help="the id of a secret holding user:password for the proxy; not bound to the "
        "computer (default: keep the proxy's current credentials when the server is "
        "unchanged)",
    )
    creds.add_argument(
        "--no-credentials",
        action="store_true",
        help="remove the proxy's credentials rather than keep them",
    )
    _key_option(put)
    put.add_argument("--json", action="store_true", help="the computer's record as JSON")
    put.set_defaults(fn=_cmd_egress_proxy_set)
    clear = verbs.add_parser(
        "clear", help="remove a computer's egress proxy; its traffic goes out directly"
    )
    clear.add_argument("target", metavar="computer", help="computer name or id")
    _key_option(clear)
    clear.add_argument("--json", action="store_true", help="the computer's record as JSON")
    clear.set_defaults(fn=_cmd_egress_proxy_clear)


def _parser() -> _Parser:
    # _Parser throughout: add_subparsers makes every subcommand's parser the
    # same class as its parent's, so each one prints its own whole help.
    from mandala_computer import __version__

    parser = _Parser(
        prog=PROG,
        description="Your own terminal, against a Mandala computer.",
    )
    parser.add_argument("--version", action="version", version=f"{PROG} {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    terminal = sub.add_parser("terminal", help="an interactive shell in the guest")
    terminal.add_argument("target", metavar="computer", help="computer name or id")
    terminal.add_argument(
        "-s",
        "--session",
        default="main",
        help="named session to attach; sessions persist across disconnects (default: main)",
    )
    terminal.add_argument(
        "--json", action="store_true", help="refused (unsupported_mode): a shell has no JSON"
    )
    terminal.set_defaults(fn=_cmd_terminal)

    scp = sub.add_parser(
        "scp", help="copy one file in or out of the guest (not on macOS computers)"
    )
    scp.add_argument("src", metavar="SRC", help="local path, or <computer>:/path")
    scp.add_argument("dst", metavar="DST", help="local path, or <computer>:/path")
    scp.add_argument(
        "--no-overwrite",
        action="store_true",
        help="upload only: create the guest file, refusing if something is there",
    )
    scp.add_argument(
        "--upload-id",
        metavar="ID",
        help="upload only: resume the resumable upload with this 32-character lowercase hex "
        "ID (no dashes), from the unchanged source; uploads past 64 MiB use one already",
    )
    scp.add_argument(
        "--json", action="store_true", help="the copy as JSON: source, destination, bytes"
    )
    scp.set_defaults(fn=_cmd_scp)

    _ssh_parsers(sub)
    _browser_proxy_parser(sub)
    _egress_proxy_parser(sub)
    _webhooks_parser(sub)
    _secrets_parser(sub)
    _keys_parsers(sub)
    _closure_parser(sub)
    _operations_parser(sub)
    _moves_parsers(sub)
    _workspaces_parser(sub)
    _agent_parser(sub)
    _guest_token_parser(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    # The keys the environment holds are masked from the first line printed,
    # a usage error included: the command line may repeat one (OPL-7062).
    _MASK.clear()
    _mask(_env_keys())
    stdout, stderr = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = _Masked(stdout), _Masked(stderr)
    try:
        return _main(argv)
    except SystemExit as e:
        # Printed after this returns, past the masked streams: a refusal's
        # message, which may quote the command line or a response.
        if isinstance(e.code, str):
            _mask_saved()
            e.code = _redacted(e.code, _MASK)
        raise
    finally:
        sys.stdout, sys.stderr = stdout, stderr


def _main(argv: list[str] | None) -> int:
    words = list(sys.argv[1:] if argv is None else argv)
    as_json = False
    # Whether the command takes --idempotency-key, which the recovery line
    # then offers to resend under.
    resendable = False
    try:
        if words[:1] == ["ssh"]:
            # Parsed by hand: everything after the computer belongs to ssh,
            # verbatim, and argparse would read `-L` or `--` as its own. So
            # whether a failure is JSON is the parse's answer, not a scan of
            # words that may be the remote command's.
            ssh = _parse_ssh(words[1:])
            as_json = ssh.as_json
            return _cmd_ssh(ssh)
        # Whether a usage error is reported as JSON, before parsing can say.
        as_json = _asks_for_json(words)
        _Parser.json_errors = as_json
        parser = _parser()
        words = _without_early_values(parser, words)
        args, extra = parser.parse_known_args(words)
        # Past parsing, the command's own flag decides: one that has no --json
        # was never going to answer in JSON.
        as_json = bool(getattr(args, "json", False))
        resendable = bool(getattr(args, "resendable", False))
        if args.fn == _cmd_move and args.workspace is not None:
            resendable = False
        if extra:
            # parse_args reports these against the TOP parser, whose usage says
            # nothing about the command that was typed. Reported against that
            # command instead, with its whole help.
            leaf, command = _leaf(parser, args)
            leaf.usage_error(
                _unexpected(
                    extra,
                    words,
                    command=command,
                    known=leaf._option_string_actions,
                    quotes=leaf.quotes_input,
                    hint=leaf.unnamed_hint,
                    prog=leaf.prog,
                )
            )
        return int(args.fn(args))
    except _Failure as e:
        if not as_json:
            raise
        _mask_saved()
        _json_failure(_error_info(e))
        return 1
    except (MandalaError, ValueError, OSError) as e:
        _mask_saved()
        if as_json:
            _json_failure(_error_info(e))
        else:
            # The message can be the response's own text: escaped, so a
            # newline in it cannot forge a recovery line below it. Masked
            # before it is escaped, as the stream would miss a key an escape
            # broke up.
            message = _printable(_redacted(str(e), _MASK))
            if isinstance(e, APIError):
                message = _with_status(e, message)
            print(f"{PROG}: {message}", file=sys.stderr)
            wait = _wait_line(e) if isinstance(e, APIError) else None
            if wait is not None:
                print(wait, file=sys.stderr)
            recovery = (
                _recovery_line(e, resendable)
                if isinstance(e, MandalaError) or getattr(e, "upload_id", None) is not None
                else None
            )
            if recovery is not None:
                print(recovery, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        # Ctrl-C is how a person ends a transfer or a wait, not a fault, and
        # 130 is the shell's number for it — 128 plus SIGINT, which is what a
        # caller's `$?` and every wrapper script reads. `_interact` has
        # answered it that way on the `terminal` path since that path existed, so
        # the intent was already settled in-tree; `scp` and every `webhooks`
        # verb run outside that handler and ended in a traceback and a 1
        # instead (adversarial review, OPL-4479). A `BaseException`, so it
        # reaches this clause past the three above rather than through them.
        print(f"{PROG}: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
