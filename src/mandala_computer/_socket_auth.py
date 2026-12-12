"""Carrying a socket's credential in ``Sec-WebSocket-Protocol`` (OPL-7236).

Every websocket URL on a computer's connect surface carries its credential in
a ``token`` query parameter. A computer whose ``vnc`` object says
``subprotocol_auth: true`` also accepts that credential as a subprotocol
entry, which keeps it out of the request line: the part of a request that
proxies, access logs and error messages repeat.

The form the platform accepts: the URL with ``token`` removed and every other
parameter kept, offered two subprotocols — the socket's own, and
``mandala.auth.`` followed by the credential as unpadded base64url. The server
answers with the socket's own protocol and never echoes the entry.

Nothing here prints anything, and nothing here should: the entry IS the
credential, as surely as the URL it came out of.
"""

from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote_plus, urlsplit

#: The subprotocol the terminal and the event stream speak.
TEXT_PROTOCOL = "mandala.v1"

#: The prefix of the entry that carries the credential.
AUTH_PREFIX = "mandala.auth."


@dataclass(frozen=True)
class SocketTarget:
    """A socket URL as the platform returned it, and whether the computer it
    came from accepts the credential as a subprotocol.

    Read together from one response, so the flag always describes the URL it
    travels with. The repr says neither, because the URL carries a credential.
    """

    url: str = field(repr=False)
    subprotocol_auth: bool = False

    def __repr__(self) -> str:
        return f"SocketTarget(url=<redacted>, subprotocol_auth={self.subprotocol_auth!r})"


def auth_entry(credential: str) -> str:
    """``mandala.auth.`` and the credential as base64url without padding.

    RFC 4648 §5 over the UTF-8 bytes: the alphabet a subprotocol token may
    carry, where the credential itself might not be.
    """
    encoded = base64.urlsafe_b64encode(credential.encode("utf-8")).decode("ascii")
    return AUTH_PREFIX + encoded.rstrip("=")


def split_credential(url: str) -> tuple[str, str | None]:
    """The URL without its ``token`` parameter, and that parameter's value.

    Taken apart by hand rather than through :mod:`urllib.parse`, which would
    re-encode every parameter it parsed: the ones that stay — a session name,
    a resume cursor, the trees a stream watches — leave byte for byte as they
    came. The value is decoded the way a query parameter is read on the other
    end, so the entry carries the same credential the URL did.

    The first ``token`` wins, as it does for a reader of the URL; every one is
    removed, so none is left to take precedence over the entry. ``None`` when
    the URL carries none.
    """
    rest, hash_mark, fragment = url.partition("#")
    base, question, query = rest.partition("?")
    if not question:
        return url, None
    credential: str | None = None
    kept: list[str] = []
    for part in query.split("&"):
        name, _, value = part.partition("=")
        if unquote_plus(name) == "token":
            if credential is None:
                credential = unquote_plus(value)
            continue
        kept.append(part)
    if credential is None:
        return url, None
    stripped = base + ("?" + "&".join(kept) if kept else "")
    return stripped + (hash_mark + fragment if hash_mark else ""), credential


def socket_offer(url: str, own: str, *, subprotocol_auth: bool) -> tuple[str, list[str] | None]:
    """The URL to open and the subprotocols to offer with it.

    With ``subprotocol_auth`` and a ``token`` to move: the URL without it, and
    exactly ``[own, "mandala.auth.<credential>"]``. Otherwise the URL as it
    was and no subprotocols at all — the form every platform accepts, which is
    what a computer that does not advertise the flag is given.
    """
    if not subprotocol_auth:
        return url, None
    stripped, credential = split_credential(url)
    if not credential:
        return url, None
    return stripped, [own, auth_entry(credential)]


_ENTRY = re.compile(re.escape(AUTH_PREFIX) + r"[A-Za-z0-9_\-]*")
_QUERY_PARAM = re.compile(r"([?&])([^=&#\s]*)=([^&#\s]*)")


def _blank_token(match: re.Match[str]) -> str:
    # The name is decoded as :func:`split_credential` decodes it, so a
    # percent-encoded ``token`` is recognised here as it is there.
    if unquote_plus(match.group(2)) == "token":
        return f"{match.group(1)}{match.group(2)}=<redacted>"
    return match.group(0)


def redact(text: str) -> str:
    """``text`` with every subprotocol entry and ``token`` query value blanked."""
    text = _ENTRY.sub(AUTH_PREFIX + "<redacted>", text)
    return _QUERY_PARAM.sub(_blank_token, text)


class _RedactingLogger(logging.LoggerAdapter):  # type: ignore[type-arg]
    """``websockets``' own logger, with credentials taken out of what it logs.

    At ``DEBUG`` the library logs the request line and every request header of
    the handshake: the URL's ``token`` and the ``Sec-WebSocket-Protocol``
    header carrying the entry. The records still go to ``websockets.client``,
    so whatever a program configured for that logger keeps working.
    """

    def log(self, level: int, msg: object, *args: Any, **kwargs: Any) -> None:
        if not self.isEnabledFor(level):
            return
        clean = tuple(redact(a) if isinstance(a, str) else a for a in args)
        if isinstance(msg, str):
            msg = redact(msg)
        self.logger.log(level, msg, *clean, **kwargs)


def redacting_logger() -> logging.LoggerAdapter:  # type: ignore[type-arg]
    """The logger every socket this SDK opens hands to ``websockets``."""
    return _RedactingLogger(logging.getLogger("websockets.client"), {})


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or {"ws": 80, "wss": 443}.get(scheme)
    return scheme, (parts.hostname or "").lower(), port


def same_origin(old: str, new: str) -> bool:
    """Whether a redirect from ``old`` to ``new`` stays on the same origin."""
    return _origin(old) == _origin(new)


def redact_value(value: Any) -> Any:
    """:func:`redact` over every string in a decoded JSON value, at any depth."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {redact_value(k): redact_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(v) for v in value]
    return value
