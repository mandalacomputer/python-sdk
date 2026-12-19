"""A busy 503 the platform says is safe to resend, on two more routes.

A window action or a browser-connection create refused with 503, a string
``error``, a top-level ``reason: "contention"`` and ``Retry-After: 1`` was
refused before anything reached the computer: no window action was carried
out, no connection opened and no token issued. :func:`is_transient` answers
``True`` for it, as it does for the same answer to ``set_clipboard``. Every
other 503 from those routes, and the same 503 from ``exec``, stays an unknown
outcome. Sync and async both.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

import mandala_computer as mc

BASE = "https://api.test/api/v1"
WINDOW = f"{BASE}/computers/vm-1/windows/0x3000003"
BROWSER = f"{BASE}/computers/vm-1/browser-connections"
EXEC = f"{BASE}/computers/vm-1/exec"
COMPUTER = {"id": "vm-1", "name": "dev", "status": "running", "os": "linux", "cpu": 2}
BUSY: dict[str, Any] = {
    "error": "the host is holding as much guest agent output as it has room for; try again",
    "reason": "contention",
}
OTHER_503S: list[object] = [
    {"error": "the host could not be reached"},
    {"error": "busy", "reason": "draining-ish"},
    {"error": {"message": "busy", "reason": "contention"}},
    {"error": None, "reason": "contention"},
]


def busy(body: object = None) -> httpx.Response:
    return httpx.Response(503, json=BUSY if body is None else body, headers={"Retry-After": "1"})


def computer() -> mc.Computer:
    return mc.Computer(mc.Client("gck_test", base_url=BASE)._t, COMPUTER)


@respx.mock
def test_a_busy_window_action_is_transient() -> None:
    respx.post(WINDOW).mock(busy())
    with pytest.raises(mc.UnavailableError) as info:
        computer().window_action("0x3000003", "focus")
    assert info.value.retry_after == 1
    assert mc.is_transient(info.value) is True


@respx.mock
def test_a_busy_browser_connection_create_is_transient() -> None:
    respx.post(BROWSER).mock(busy())
    with pytest.raises(mc.UnavailableError) as info:
        computer().create_browser_connection()
    assert mc.is_transient(info.value) is True


@respx.mock
async def test_a_busy_async_window_action_is_transient() -> None:
    respx.post(WINDOW).mock(busy())
    async with mc.AsyncClient("gck_test", base_url=BASE) as c:
        with pytest.raises(mc.UnavailableError) as info:
            await mc.AsyncComputer(c._t, COMPUTER).window_action("0x3000003", "focus")
    assert mc.is_transient(info.value) is True


@respx.mock
async def test_a_busy_async_browser_connection_create_is_transient() -> None:
    respx.post(BROWSER).mock(busy())
    async with mc.AsyncClient("gck_test", base_url=BASE) as c:
        with pytest.raises(mc.UnavailableError) as info:
            await mc.AsyncComputer(c._t, COMPUTER).create_browser_connection()
    assert mc.is_transient(info.value) is True


@pytest.mark.parametrize("body", OTHER_503S)
@respx.mock
def test_any_other_window_action_503_stays_an_unknown_outcome(body: object) -> None:
    respx.post(WINDOW).mock(busy(body))
    with pytest.raises(mc.APIError) as info:
        computer().window_action("0x3000003", "focus")
    assert mc.is_transient(info.value) is False


@pytest.mark.parametrize("body", OTHER_503S)
@respx.mock
def test_any_other_browser_connection_503_stays_an_unknown_outcome(body: object) -> None:
    respx.post(BROWSER).mock(busy(body))
    with pytest.raises(mc.APIError) as info:
        computer().create_browser_connection()
    assert mc.is_transient(info.value) is False


@respx.mock
def test_the_same_503_from_exec_is_not_transient() -> None:
    respx.post(EXEC).mock(busy())
    with pytest.raises(mc.APIError) as info:
        computer().exec("true")
    assert mc.is_transient(info.value) is False


def test_a_redirected_answer_is_not_marked() -> None:
    from mandala_computer._exceptions import _mark_busy_resendable

    redirected = mc.UnavailableError("busy", status=503, body=BUSY, method="POST")
    redirected._redirected = True
    _mark_busy_resendable(redirected)
    assert mc.is_transient(redirected) is False
