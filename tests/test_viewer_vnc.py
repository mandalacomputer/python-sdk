"""A viewer-role caller's connect surface: the watch-only half only.

The platform sends a viewer ``view_url``, ``view_token``, ``embed_url`` and
``clipboard: false``, with no ``token``, ``url``, ``terminal_url`` or
``events_url``. That is a connect surface, not a missing one, and nothing here
may open a controlling socket from it.
"""

from __future__ import annotations

import httpx
import pytest
import respx

import mandala_computer as mc
from mandala_computer import _cli

BASE = "https://api.test/api/v1"
VIEWER = {
    "view_url": "wss://host.test/vnc?token=watch",
    "view_token": "watch",
    "embed_url": "https://app.test/embed#watch",
    "subprotocol_auth": True,
    "clipboard": False,
}
COMPUTER = {"id": "vm-1", "name": "dev", "status": "running", "os": "linux", "vnc": VIEWER}


def test_a_watch_only_surface_decodes() -> None:
    vnc = mc.VncConnect.from_api(VIEWER)
    assert vnc is not None
    assert vnc.view_token == "watch"
    assert vnc.view_url == "wss://host.test/vnc?token=watch"
    assert vnc.embed_url == "https://app.test/embed#watch"
    assert vnc.token == ""
    assert vnc.url == ""
    assert vnc.terminal_url == ""
    assert vnc.events_url == ""
    assert vnc.clipboard is False
    assert "watch" not in repr(vnc)


def test_no_view_token_is_still_no_surface() -> None:
    assert mc.VncConnect.from_api({**VIEWER, "view_token": ""}) is None
    assert mc.VncConnect.from_api({"token": "a", "url": "wss://h/v"}) is None
    assert mc.VncConnect.from_api(None) is None


@respx.mock
def test_a_viewer_handle_has_its_watch_only_vnc() -> None:
    respx.get(f"{BASE}/computers/vm-1").mock(httpx.Response(200, json=COMPUTER))
    with mc.Client("gck_test", base_url=BASE) as client:
        vnc = client.computers.get("vm-1").vnc
    assert vnc is not None and vnc.token == "" and vnc.view_token == "watch"


@respx.mock
def test_a_viewer_events_wait_ends_without_opening_a_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No controlling credential, so no stream: a settled answer naming the
    watch-only credential, and never a connect with an empty token."""
    import mandala_computer._events as events

    respx.get(f"{BASE}/computers/vm-1").mock(httpx.Response(200, json=COMPUTER))

    def no_connect(*_a: object, **_k: object) -> None:
        raise AssertionError("a socket was opened")

    monkeypatch.setattr(events, "_connect", no_connect, raising=False)
    with mc.Client("gck_test", base_url=BASE) as client:
        c = client.computers.get("vm-1")
        with pytest.raises(mc.MandalaError, match="watch-only"):
            list(c.events(backoff=0.001, max_retries=1))


@pytest.mark.parametrize("os_name", ["linux", "macos"])
@respx.mock
def test_terminal_tells_a_viewer_it_is_the_role(
    monkeypatch: pytest.MonkeyPatch, os_name: str
) -> None:
    monkeypatch.setenv("MANDALA_API_KEY", "com_test")
    monkeypatch.setenv("MANDALA_BASE_URL", BASE)
    monkeypatch.setattr(_cli, "_interact", lambda *a: pytest.fail("must not open a terminal"))
    row = {**COMPUTER, "id": "vm-9", "os": os_name}
    respx.get(f"{BASE}/computers").mock(return_value=httpx.Response(200, json=[row]))
    respx.get(f"{BASE}/computers/vm-9").mock(return_value=httpx.Response(200, json=row))
    with pytest.raises(SystemExit) as caught:
        _cli.main(["terminal", "dev"])
    assert str(caught.value.code) == (
        "mandala-py: this credential is a viewer's, which can only watch dev; "
        "a terminal needs a member's or owner's key"
    )
