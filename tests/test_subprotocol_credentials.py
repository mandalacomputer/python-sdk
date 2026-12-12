"""Socket credentials in ``Sec-WebSocket-Protocol`` (OPL-7236).

A computer whose ``vnc`` object says ``subprotocol_auth: true`` takes its
socket credential as a ``mandala.auth.<base64url>`` subprotocol entry, offered
beside the socket's own protocol, on a URL with ``token`` removed. Anything
else — the flag absent, false, or not a literal true — keeps the URL form
exactly as it was, with no subprotocols offered at all.

The credential comes from its field (``vnc.token``), not out of the URL
(OPL-7286), so a URL without ``token`` opens the same way as one with it.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
import traceback
from typing import Any

import httpx
import pytest
import respx
from websockets.exceptions import NegotiationError
from websockets.typing import Subprotocol

import mandala_computer as mc
from mandala_computer import _cli, _events
from mandala_computer._socket_auth import (
    SocketTarget,
    auth_entry,
    socket_offer,
    split_credential,
)

BASE = "https://api.test/api/v1"
TOKEN = "control-Tok_9"
ENTRY = "mandala.auth." + base64.urlsafe_b64encode(TOKEN.encode()).decode().rstrip("=")

VNC = {
    "url": f"wss://vnc.test/?token={TOKEN}",
    "view_url": "wss://vnc.test/?token=view-abc",
    "token": TOKEN,
    "view_token": "view-abc",
    "embed_url": "https://embed.test",
    "terminal_url": f"wss://term.test/terminal?token={TOKEN}",
    "events_url": f"wss://events.test/events?token={TOKEN}",
}

COMPUTER = {
    "id": "vm-1",
    "name": "dev",
    "status": "running",
    "os": "linux",
    "template": "base",
    "cpu": 2,
    "ram_mb": 2048,
    "disk_gb": 20,
    "created_at": "2026-07-31T00:00:00Z",
    "vnc": VNC,
}


def with_flag(flag: Any = True) -> dict[str, Any]:
    return {**COMPUTER, "vnc": {**VNC, "subprotocol_auth": flag}}


def without_url_token(flag: Any = True, in_url: str | None = None) -> dict[str, Any]:
    """A computer whose URLs carry no ``token`` (``in_url=None``), or a
    different one, while ``vnc.token`` holds the credential."""
    q = "" if in_url is None else f"?token={in_url}"
    vnc = {
        **VNC,
        "url": f"wss://vnc.test/{q}",
        "terminal_url": f"wss://term.test/terminal{q}",
        "events_url": f"wss://events.test/events{q}",
    }
    if flag != "absent":
        vnc["subprotocol_auth"] = flag
    return {**COMPUTER, "vnc": vnc}


def unpadded_b64url_decode(text: str) -> str:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode()


# --- the encoding -----------------------------------------------------------


def test_the_entry_is_unpadded_base64url() -> None:
    assert auth_entry("a") == "mandala.auth.YQ"
    assert auth_entry("ab") == "mandala.auth.YWI"
    assert auth_entry("abc") == "mandala.auth.YWJj"
    # The two characters standard base64 would spell `+` and `/`.
    assert auth_entry("\xfb\xff") == "mandala.auth." + base64.urlsafe_b64encode(
        "\xfb\xff".encode()
    ).decode().rstrip("=")
    assert "=" not in auth_entry("\xfb\xff")
    assert "+" not in auth_entry("\xfb\xff") and "/" not in auth_entry("\xfb\xff")


@pytest.mark.parametrize("token", ["view-0a1b2c3d4e5f", "view-x", "view-xy", "a.b~c_d-e"])
def test_a_token_round_trips(token: str) -> None:
    entry = auth_entry(token)
    assert entry.startswith("mandala.auth.")
    assert unpadded_b64url_decode(entry.removeprefix("mandala.auth.")) == token


# --- taking the URL apart ---------------------------------------------------


def test_only_the_token_leaves_the_url() -> None:
    url, credential = split_credential(
        "wss://h.test/p?session=two&token=abc&cols=80&since=c%2F1&watch=%2Ftmp#frag"
    )
    assert url == "wss://h.test/p?session=two&cols=80&since=c%2F1&watch=%2Ftmp#frag"
    assert credential == "abc"


def test_the_credential_is_decoded_as_a_query_value() -> None:
    url, credential = split_credential("wss://h.test/?token=a%2Bb%3D")
    assert url == "wss://h.test/"
    assert credential == "a+b="


def test_every_token_is_removed_and_the_first_one_is_used() -> None:
    url, credential = split_credential("wss://h.test/?token=one&x=1&token=two")
    assert url == "wss://h.test/?x=1"
    assert credential == "one"


def test_a_url_without_a_token_is_left_alone() -> None:
    assert split_credential("wss://h.test/?x=1") == ("wss://h.test/?x=1", None)
    assert split_credential("wss://h.test/") == ("wss://h.test/", None)
    assert socket_offer("wss://h.test/?x=1", "mandala.v1", subprotocol_auth=True) == (
        "wss://h.test/?x=1",
        None,
    )


def test_without_the_flag_nothing_changes() -> None:
    url = "wss://h.test/?token=abc&session=two"
    assert socket_offer(url, "mandala.v1", subprotocol_auth=False) == (url, None)


def test_with_the_flag_the_offer_is_exactly_two_protocols() -> None:
    assert socket_offer("wss://h.test/?token=a&cols=1", "binary", subprotocol_auth=True) == (
        "wss://h.test/?cols=1",
        ["binary", "mandala.auth.YQ"],
    )


def test_a_target_does_not_print_its_url() -> None:
    target = SocketTarget(f"wss://h.test/?token={TOKEN}", True)
    assert TOKEN not in repr(target)
    assert TOKEN not in str(target)


def test_a_target_does_not_print_its_credential() -> None:
    target = SocketTarget("wss://h.test/", True, TOKEN)
    assert TOKEN not in repr(target) and TOKEN not in str(target)
    assert "credential=<redacted>" in repr(target)
    assert mc.SocketTarget is SocketTarget


# --- the credential from its field ------------------------------------------


def test_a_url_without_a_token_opens_with_the_field() -> None:
    assert socket_offer(
        "wss://h.test/t?session=a%2Fb&cols=80",
        "mandala.v1",
        subprotocol_auth=True,
        credential=TOKEN,
    ) == ("wss://h.test/t?session=a%2Fb&cols=80", ["mandala.v1", ENTRY])
    assert socket_offer("wss://h.test/", "binary", subprotocol_auth=True, credential=TOKEN) == (
        "wss://h.test/",
        ["binary", ENTRY],
    )


def test_the_wire_is_the_same_whether_or_not_the_url_carries_the_token() -> None:
    with_token = socket_offer(
        f"wss://h.test/t?token={TOKEN}&session=x",
        "mandala.v1",
        subprotocol_auth=True,
        credential=TOKEN,
    )
    without = socket_offer(
        "wss://h.test/t?session=x", "mandala.v1", subprotocol_auth=True, credential=TOKEN
    )
    assert with_token == without == ("wss://h.test/t?session=x", ["mandala.v1", ENTRY])


@pytest.mark.parametrize(
    "url",
    [
        "wss://h.test/?token=stale&x=1",
        "wss://h.test/?token=a&x=1&token=b",
        "wss://h.test/?%74oken=stale&x=1",
        "wss://h.test/?token=&x=1",
    ],
)
def test_the_field_wins_over_a_different_url_token(url: str) -> None:
    # The platform reads a URL's `token` before the entry, so every one leaves.
    assert socket_offer(url, "mandala.v1", subprotocol_auth=True, credential=TOKEN) == (
        "wss://h.test/?x=1",
        ["mandala.v1", ENTRY],
    )


@pytest.mark.parametrize("url", ["wss://h.test/", f"wss://h.test/?token={TOKEN}"])
def test_without_the_flag_the_field_changes_nothing(url: str) -> None:
    assert socket_offer(url, "mandala.v1", subprotocol_auth=False, credential=TOKEN) == (url, None)


def test_without_a_field_the_url_token_is_still_read() -> None:
    assert socket_offer(
        "wss://h.test/?token=a", "mandala.v1", subprotocol_auth=True, credential=""
    ) == (
        "wss://h.test/",
        ["mandala.v1", "mandala.auth.YQ"],
    )


# --- the model --------------------------------------------------------------


def test_the_connect_surface_reads_the_flag() -> None:
    vnc = mc.VncConnect.from_api({**VNC, "subprotocol_auth": True})
    assert vnc is not None and vnc.subprotocol_auth is True
    assert "subprotocol_auth=True" in repr(vnc)
    assert TOKEN not in repr(vnc)


@pytest.mark.parametrize("wire", [None, False, "true", 1, "absent"])
def test_anything_but_a_literal_true_is_the_url_form(wire: Any) -> None:
    d = dict(VNC) if wire == "absent" else {**VNC, "subprotocol_auth": wire}
    vnc = mc.VncConnect.from_api(d)
    assert vnc is not None and vnc.subprotocol_auth is False


def test_the_flag_does_not_move_the_positional_slots() -> None:
    vnc = mc.VncConnect("u", "v", "t", "vt", "e", "term", {"raw": True})
    assert vnc.raw == {"raw": True}
    assert vnc.subprotocol_auth is False


# --- the event stream -------------------------------------------------------


def hello_frame() -> str:
    import json

    return json.dumps(
        {
            "type": "hello",
            "computer": "vm-1",
            "cursor": "c0",
            "ready": False,
            "events": ["computer.idle"],
        }
    )


def event_frame(cursor: str) -> str:
    import json

    return json.dumps(
        {"type": "computer.idle", "seq": 1, "cursor": cursor, "ts": "2026-07-31T00:00:00Z"}
    )


class Sock:
    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.closed = False

    def recv(self, timeout: float | None = None) -> Any:
        from websockets.exceptions import ConnectionClosedOK

        if self.closed or not self.script:
            raise ConnectionClosedOK(None, None)
        return self.script.pop(0)

    def close(self) -> None:
        self.closed = True


class ASock(Sock):
    async def recv(self) -> Any:  # type: ignore[override]
        from websockets.exceptions import ConnectionClosedOK

        if self.closed or not self.script:
            raise ConnectionClosedOK(None, None)
        return self.script.pop(0)

    async def close(self) -> None:  # type: ignore[override]
        self.closed = True


class Dialer:
    def __init__(self, *scripts: list[Any], cls: type[Sock] = Sock) -> None:
        self.scripts = list(scripts)
        self.cls = cls
        self.urls: list[str] = []
        self.protocols: list[Any] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> Dialer:
        def connect(url: str, **kw: Any) -> Sock:
            self.urls.append(url)
            self.protocols.append(kw.get("subprotocols"))
            return self.cls(self.scripts.pop(0))

        async def aconnect(url: str, **kw: Any) -> Sock:
            return connect(url, **kw)

        monkeypatch.setattr(_events, "_connect", connect)
        monkeypatch.setattr(_events, "_aconnect", aconnect)
        return self


@respx.mock
def test_the_stream_moves_the_credential_when_the_computer_offers_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    respx.get(f"{BASE}/computers/vm-1").mock(httpx.Response(200, json=with_flag()))
    dialer = Dialer(
        [hello_frame(), event_frame("c1")],
        [hello_frame(), event_frame("c2")],
    ).install(monkeypatch)
    c = mc.Client("gck_test", base_url=BASE).computers.get("vm-1")
    got = 0
    with c.events(backoff=0.001, since="c 0", watch="/tmp/out") as stream:
        for _ in stream:
            got += 1
            if got == 2:
                break
    assert dialer.urls == [
        "wss://events.test/events?since=c%200&watch=%2Ftmp%2Fout",
        "wss://events.test/events?since=c1&watch=%2Ftmp%2Fout",
    ]
    assert dialer.protocols == [["mandala.v1", ENTRY], ["mandala.v1", ENTRY]]


@respx.mock
@pytest.mark.parametrize("flag", ["absent", False, "true"])
def test_the_stream_keeps_the_url_form_without_the_flag(
    flag: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = COMPUTER if flag == "absent" else with_flag(flag)
    respx.get(f"{BASE}/computers/vm-1").mock(httpx.Response(200, json=body))
    dialer = Dialer([hello_frame(), event_frame("c1")]).install(monkeypatch)
    c = mc.Client("gck_test", base_url=BASE).computers.get("vm-1")
    with c.events(reconnect=False, since="c0") as stream:
        for _ in stream:
            break
    assert dialer.urls == [f"wss://events.test/events?token={TOKEN}&since=c0"]
    assert dialer.protocols == [None]


@respx.mock
def test_each_reconnect_follows_the_flag_it_was_read_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The flag is read from the same response as the URL, so a computer that
    lands somewhere not offering the form falls back on the next connect."""
    answers = [with_flag(), with_flag(), COMPUTER]
    respx.get(f"{BASE}/computers/vm-1").mock(
        side_effect=lambda request: httpx.Response(200, json=answers.pop(0))
    )
    dialer = Dialer(
        [hello_frame(), event_frame("c1")],
        [hello_frame(), event_frame("c2")],
    ).install(monkeypatch)
    c = mc.Client("gck_test", base_url=BASE).computers.get("vm-1")
    got = 0
    with c.events(backoff=0.001) as stream:
        for _ in stream:
            got += 1
            if got == 2:
                break
    assert dialer.urls == [
        "wss://events.test/events",
        f"wss://events.test/events?token={TOKEN}&since=c1",
    ]
    assert dialer.protocols == [["mandala.v1", ENTRY], None]


def test_a_url_callable_that_answers_a_string_keeps_the_url_form(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dialer = Dialer([hello_frame(), event_frame("c1")]).install(monkeypatch)
    stream = mc.EventStream(
        lambda budget: f"wss://events.test/?token={TOKEN}", "vm-1", reconnect=False
    )
    with stream:
        for _ in stream:
            break
    assert dialer.urls == [f"wss://events.test/?token={TOKEN}"]
    assert dialer.protocols == [None]


@respx.mock
@pytest.mark.parametrize("in_url", [None, "stale"])
def test_the_stream_opens_a_url_without_a_token_from_the_field(
    in_url: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    respx.get(f"{BASE}/computers/vm-1").mock(
        httpx.Response(200, json=without_url_token(True, in_url))
    )
    dialer = Dialer([hello_frame(), event_frame("c1")]).install(monkeypatch)
    c = mc.Client("gck_test", base_url=BASE).computers.get("vm-1")
    with c.events(reconnect=False, since="c0") as stream:
        for _ in stream:
            break
    assert dialer.urls == ["wss://events.test/events?since=c0"]
    assert dialer.protocols == [["mandala.v1", ENTRY]]


@respx.mock
def test_the_stream_puts_the_same_on_the_wire_with_or_without_the_url_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = []
    for body in (with_flag(), without_url_token(True)):
        respx.get(f"{BASE}/computers/vm-1").mock(httpx.Response(200, json=body))
        dialer = Dialer([hello_frame(), event_frame("c1")]).install(monkeypatch)
        c = mc.Client("gck_test", base_url=BASE).computers.get("vm-1")
        with c.events(reconnect=False, since="c0") as stream:
            for _ in stream:
                break
        wire.append((dialer.urls, dialer.protocols))
    assert wire[0] == wire[1]


@respx.mock
def test_the_stream_opens_a_url_without_a_token_as_given_without_the_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    respx.get(f"{BASE}/computers/vm-1").mock(httpx.Response(200, json=without_url_token("absent")))
    dialer = Dialer([hello_frame(), event_frame("c1")]).install(monkeypatch)
    c = mc.Client("gck_test", base_url=BASE).computers.get("vm-1")
    with c.events(reconnect=False) as stream:
        for _ in stream:
            break
    assert dialer.urls == ["wss://events.test/events"]
    assert dialer.protocols == [None]


def test_a_url_callable_can_answer_a_target_with_the_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dialer = Dialer([hello_frame(), event_frame("c1")]).install(monkeypatch)
    stream = mc.EventStream(
        lambda budget: mc.SocketTarget("wss://events.test/", True, TOKEN),
        "vm-1",
        reconnect=False,
    )
    with stream:
        for _ in stream:
            break
    assert dialer.urls == ["wss://events.test/"]
    assert dialer.protocols == [["mandala.v1", ENTRY]]


@respx.mock
def test_the_async_stream_opens_a_url_without_a_token_from_the_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    respx.get(f"{BASE}/computers/vm-1").mock(httpx.Response(200, json=without_url_token(True)))
    dialer = Dialer([hello_frame(), event_frame("c1")], cls=ASock).install(monkeypatch)

    async def run() -> None:
        async with mc.AsyncClient("gck_test", base_url=BASE) as client:
            c = await client.computers.get("vm-1")
            async with c.events(reconnect=False) as stream:
                async for _ in stream:
                    break

    asyncio.run(run())
    assert dialer.urls == ["wss://events.test/events"]
    assert dialer.protocols == [["mandala.v1", ENTRY]]


@respx.mock
def test_the_async_stream_moves_the_credential_too(monkeypatch: pytest.MonkeyPatch) -> None:
    respx.get(f"{BASE}/computers/vm-1").mock(httpx.Response(200, json=with_flag()))
    dialer = Dialer([hello_frame(), event_frame("c1")], cls=ASock).install(monkeypatch)

    async def run() -> None:
        async with mc.AsyncClient("gck_test", base_url=BASE) as client:
            c = await client.computers.get("vm-1")
            async with c.events(reconnect=False, watch="/tmp") as stream:
                async for _ in stream:
                    break

    asyncio.run(run())
    assert dialer.urls == ["wss://events.test/events?watch=%2Ftmp"]
    assert dialer.protocols == [["mandala.v1", ENTRY]]


def test_the_sync_dialer_hands_the_protocols_to_websockets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import websockets.sync.client as ws

    seen: list[Any] = []

    def connect(url: str, **kw: Any) -> object:
        seen.append(kw.get("subprotocols"))
        return object()

    monkeypatch.setattr(ws, "connect", connect)
    _events._connect("wss://x.test/", open_timeout=1, max_queue=1, subprotocols=["a", "b"])
    _events._connect("wss://x.test/", open_timeout=1, max_queue=1)
    assert seen == [["a", "b"], None]


def test_a_failed_negotiation_does_not_print_the_entry() -> None:
    err = _events._connect_failed("vm-1", NegotiationError(f"unsupported subprotocol: {ENTRY}"))
    assert ENTRY not in str(err)
    assert TOKEN not in str(err)


# --- the terminal -----------------------------------------------------------


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANDALA_API_KEY", "com_test")
    monkeypatch.setenv("MANDALA_BASE_URL", BASE)
    monkeypatch.setattr(_cli, "_terminal_fd", lambda: 3)
    monkeypatch.setattr(_cli, "_terminal_size", lambda fd: (120, 40))
    monkeypatch.setattr(time, "sleep", lambda _s: None)


def terminal_computer(body: dict[str, Any]) -> None:
    row = {**body, "id": "vm-9", "name": "dev"}
    respx.get(f"{BASE}/computers").mock(return_value=httpx.Response(200, json=[row]))
    respx.get(f"{BASE}/computers/vm-9").mock(return_value=httpx.Response(200, json=row))


@respx.mock
@pytest.mark.usefixtures("cli_env")
def test_the_terminal_moves_the_credential_when_the_computer_offers_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    terminal_computer(with_flag())
    seen: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        _cli, "_interact", lambda url, protocols=None: seen.append((url, protocols)) or 0
    )
    assert _cli.main(["terminal", "dev", "--session", "two"]) == 0
    assert seen == [
        (
            "wss://term.test/terminal?session=two&cols=120&rows=40",
            ["mandala.v1", ENTRY],
        )
    ]


@respx.mock
@pytest.mark.usefixtures("cli_env")
@pytest.mark.parametrize("in_url", [None, "stale"])
def test_the_terminal_opens_a_url_without_a_token_from_the_field(
    in_url: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    terminal_computer(without_url_token(True, in_url))
    seen: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        _cli, "_interact", lambda url, protocols=None: seen.append((url, protocols)) or 0
    )
    assert _cli.main(["terminal", "dev", "--session", "two"]) == 0
    assert seen == [
        ("wss://term.test/terminal?session=two&cols=120&rows=40", ["mandala.v1", ENTRY])
    ]


@respx.mock
@pytest.mark.usefixtures("cli_env")
def test_the_terminal_keeps_the_url_form_without_the_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    terminal_computer(COMPUTER)
    seen: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        _cli, "_interact", lambda url, protocols=None: seen.append((url, protocols)) or 0
    )
    assert _cli.main(["terminal", "dev"]) == 0
    assert seen == [(f"wss://term.test/terminal?token={TOKEN}&cols=120&rows=40", None)]


@pytest.mark.usefixtures("cli_env")
def test_the_terminal_connect_offers_exactly_what_it_was_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import websockets.sync.client as ws

    seen: list[Any] = []
    sock = object()

    def connect(url: str, **kw: Any) -> object:
        seen.append((url, kw.get("subprotocols")))
        return sock

    monkeypatch.setattr(ws, "connect", connect)
    assert _cli._connect("wss://term.test/", ["mandala.v1", ENTRY]) is sock
    assert _cli._connect(f"wss://term.test/?token={TOKEN}") is sock
    assert seen == [
        ("wss://term.test/", ["mandala.v1", ENTRY]),
        (f"wss://term.test/?token={TOKEN}", None),
    ]


@pytest.mark.usefixtures("cli_env")
def test_the_terminal_never_prints_the_entry(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import websockets.sync.client as ws

    def connect(url: str, **kw: Any) -> object:
        raise NegotiationError(f"unsupported subprotocol: {ENTRY}")

    monkeypatch.setattr(ws, "connect", connect)
    with pytest.raises(SystemExit) as caught:
        _cli._connect("wss://term.test/", ["mandala.v1", ENTRY])
    out = capsys.readouterr()
    for text in (str(caught.value.code), out.out, out.err):
        assert ENTRY not in text
        assert TOKEN not in text


# --- against a real handshake -----------------------------------------------
#
# The checks above stand in for the library. These run the real `websockets`
# client against a local server, because what is being guarded — a redirect
# the asyncio client follows on its own, and the headers it logs at DEBUG —
# happens inside the library.


class Server:
    """A local websocket server recording what each handshake offered."""

    def __init__(self, redirect: Any = None) -> None:
        self.redirect = redirect
        self.offered: list[str | None] = []

    def __enter__(self) -> Server:  # noqa: PYI034
        import threading
        from http import HTTPStatus

        from websockets.sync.server import serve

        def process_request(connection: Any, request: Any) -> Any:
            self.offered.append(request.headers.get("Sec-WebSocket-Protocol"))
            if self.redirect is not None and request.path.startswith("/go"):
                response = connection.respond(HTTPStatus.FOUND, "")
                response.headers["Location"] = self.redirect(self)
                return response
            return None

        def handler(connection: Any) -> None:
            connection.send(hello_frame())

        self._server = serve(
            handler,
            "127.0.0.1",
            0,
            process_request=process_request,
            # The socket's own protocol when offered, and none when nothing is
            # offered: the URL form offers nothing.
            select_subprotocol=lambda connection, offered: (
                Subprotocol("mandala.v1") if "mandala.v1" in offered else None
            ),
        )
        self.port = self._server.socket.getsockname()[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._thread.join(5)


def test_the_async_dialer_refuses_a_cross_origin_redirect_with_the_entry() -> None:
    from websockets.exceptions import SecurityError

    with Server() as other, Server(redirect=lambda s: f"ws://127.0.0.1:{other.port}/") as first:

        async def run() -> None:
            await _events._aconnect(
                f"ws://127.0.0.1:{first.port}/go",
                open_timeout=5,
                max_queue=1,
                subprotocols=["mandala.v1", ENTRY],
            )

        with pytest.raises(SecurityError) as caught:
            asyncio.run(run())
        assert ENTRY not in str(caught.value)
        assert other.offered == []


def test_the_async_dialer_still_follows_a_same_origin_redirect() -> None:
    with Server(redirect=lambda s: f"ws://127.0.0.1:{s.port}/there") as server:

        async def run() -> str | None:
            sock = await _events._aconnect(
                f"ws://127.0.0.1:{server.port}/go",
                open_timeout=5,
                max_queue=1,
                subprotocols=["mandala.v1", ENTRY],
            )
            try:
                return sock.subprotocol  # type: ignore[no-any-return]
            finally:
                await sock.close()

        assert asyncio.run(run()) == "mandala.v1"
        assert server.offered == [f"mandala.v1, {ENTRY}", f"mandala.v1, {ENTRY}"]


def test_the_url_form_follows_a_cross_origin_redirect_as_before() -> None:
    with Server() as other, Server(redirect=lambda s: f"ws://127.0.0.1:{other.port}/") as first:

        async def run() -> None:
            sock = await _events._aconnect(
                f"ws://127.0.0.1:{first.port}/go?token={TOKEN}", open_timeout=5, max_queue=1
            )
            await sock.close()

        asyncio.run(run())
        assert other.offered == [None]


@pytest.mark.parametrize("dial", ["events", "aevents", "terminal"])
def test_debug_logging_shows_neither_the_entry_nor_the_token(
    dial: str, caplog: pytest.LogCaptureFixture
) -> None:
    # The client's logger only: the local server here logs what it received,
    # which is the server's business and not something this SDK runs.
    caplog.set_level(logging.DEBUG, logger="websockets.client")
    with Server() as server:
        url = f"ws://127.0.0.1:{server.port}/events?session=a&token={TOKEN}"
        stripped, protocols = socket_offer(url, "mandala.v1", subprotocol_auth=True)
        if dial == "events":
            _events._connect(stripped, open_timeout=5, max_queue=1, subprotocols=protocols).close()
            _events._connect(url, open_timeout=5, max_queue=1).close()
        elif dial == "aevents":

            async def run() -> None:
                for u, p in ((stripped, protocols), (url, None)):
                    sock = await _events._aconnect(u, open_timeout=5, max_queue=1, subprotocols=p)
                    await sock.close()

            asyncio.run(run())
        else:
            _cli._connect(stripped, protocols).close()
            _cli._connect(url).close()
    client_lines = "\n".join(
        r.getMessage() for r in caplog.records if r.name.startswith("websockets.client")
    )
    assert "Sec-WebSocket-Protocol" in client_lines
    assert "mandala.auth.<redacted>" in client_lines
    assert "token=<redacted>" in client_lines
    assert ENTRY not in client_lines and TOKEN not in client_lines
    assert server.offered == [f"mandala.v1, {ENTRY}", None]


@pytest.mark.usefixtures("cli_env")
def test_a_terminal_failure_carries_no_chained_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import websockets.sync.client as ws

    def connect(url: str, **kw: Any) -> object:
        raise NegotiationError(f"unsupported subprotocol: {ENTRY}")

    monkeypatch.setattr(ws, "connect", connect)
    with pytest.raises(SystemExit) as caught:
        _cli._connect(f"wss://term.test/?token={TOKEN}", ["mandala.v1", ENTRY])
    rendered = "".join(traceback.format_exception(caught.value))
    assert ENTRY not in rendered
    assert TOKEN not in rendered


# --- refusals that quote the request back -----------------------------------


def reflected(status: int) -> Any:
    import json

    from websockets.datastructures import Headers
    from websockets.exceptions import InvalidStatus
    from websockets.http11 import Response

    body = json.dumps(
        {
            "error": f"refused {ENTRY} for /events?token={TOKEN}",
            "detail": f"offered mandala.v1, {ENTRY}",
            "headers": {"Sec-WebSocket-Protocol": f"mandala.v1, {ENTRY}", ENTRY: 1},
            "seen": [f"/events?token={TOKEN}", {"deeper": [ENTRY]}, 7, None, True],
        }
    ).encode()
    return InvalidStatus(Response(status, "refused", Headers(), body))


@pytest.mark.parametrize("status", [400, 401, 409, 502])
def test_an_event_refusal_that_quotes_the_credential_does_not_repeat_it(status: int) -> None:
    for watching in (False, True):
        err = _events._connect_failed("vm-1", reflected(status), watching=watching)
        assert ENTRY not in str(err) and TOKEN not in str(err)
        assert "mandala.auth.<redacted>" in str(err)


@respx.mock
@pytest.mark.parametrize("cls", [Sock, ASock])
def test_both_streams_redact_a_quoted_credential(
    cls: type[Sock], monkeypatch: pytest.MonkeyPatch
) -> None:
    respx.get(f"{BASE}/computers/vm-1").mock(httpx.Response(200, json=with_flag()))

    def connect(url: str, **kw: Any) -> Sock:
        raise reflected(401)

    async def aconnect(url: str, **kw: Any) -> Sock:
        raise reflected(401)

    monkeypatch.setattr(_events, "_connect", connect)
    monkeypatch.setattr(_events, "_aconnect", aconnect)
    if cls is Sock:
        c = mc.Client("gck_test", base_url=BASE).computers.get("vm-1")
        with pytest.raises(mc.MandalaError) as caught, c.events(reconnect=False) as stream:
            list(stream)
    else:

        async def run() -> None:
            async with mc.AsyncClient("gck_test", base_url=BASE) as client:
                ac = await client.computers.get("vm-1")
                async with ac.events(reconnect=False) as astream:
                    async for _ in astream:
                        pass

        with pytest.raises(mc.MandalaError) as caught:
            asyncio.run(run())
    rendered = "".join(traceback.format_exception(caught.value))
    assert ENTRY not in rendered and TOKEN not in rendered


@pytest.mark.usefixtures("cli_env")
def test_a_terminal_refusal_that_quotes_the_credential_does_not_repeat_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import websockets.sync.client as ws

    def connect(url: str, **kw: Any) -> object:
        raise reflected(401)

    monkeypatch.setattr(ws, "connect", connect)
    with pytest.raises(mc.APIError) as caught:
        _cli._connect("wss://term.test/", ["mandala.v1", ENTRY])
    rendered = "".join(traceback.format_exception(caught.value)) + repr(caught.value.body)
    assert ENTRY not in rendered and TOKEN not in rendered
    body = caught.value.body
    assert isinstance(body, dict)
    assert body["seen"][2:] == [7, None, True]
    assert body["headers"]["Sec-WebSocket-Protocol"] == "mandala.v1, mandala.auth.<redacted>"
    assert "mandala.auth.<redacted>" in str(caught.value)


@pytest.mark.parametrize(
    ("text", "want"),
    [
        (f"/e?%74oken={TOKEN}&a=1", "/e?%74oken=<redacted>&a=1"),
        (f"/e?a=1&to%6Ben={TOKEN}", "/e?a=1&to%6Ben=<redacted>"),
        (f"/e?token={TOKEN}#f", "/e?token=<redacted>#f"),
        ("/e?tokens=keep&mytoken=keep", "/e?tokens=keep&mytoken=keep"),
        (f"x {ENTRY}, y", "x mandala.auth.<redacted>, y"),
    ],
)
def test_redaction_reads_parameter_names_as_a_url_reader_does(text: str, want: str) -> None:
    from mandala_computer._socket_auth import redact

    assert redact(text) == want


@pytest.mark.parametrize("dial", ["events", "aevents", "terminal"])
def test_debug_logging_hides_a_percent_encoded_token_name(
    dial: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="websockets.client")
    with Server() as server:
        url = f"ws://127.0.0.1:{server.port}/events?%74oken={TOKEN}"
        if dial == "events":
            _events._connect(url, open_timeout=5, max_queue=1).close()
        elif dial == "aevents":

            async def run() -> None:
                sock = await _events._aconnect(url, open_timeout=5, max_queue=1)
                await sock.close()

            asyncio.run(run())
        else:
            _cli._connect(url).close()
    lines = "\n".join(r.getMessage() for r in caplog.records if r.name == "websockets.client")
    assert "%74oken=<redacted>" in lines
    assert TOKEN not in lines
