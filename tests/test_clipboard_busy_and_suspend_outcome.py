"""Two refusals whose retry advice lives in the body.

A clipboard write the host could not confirm because its guest-agent reply pool
was full answers 503 with ``reason: "contention"`` and a ``Retry-After``; the
platform says sending the same text again is safe, so :func:`is_transient`
answers ``True`` for it — on that route only. A refused suspend carries
``suspend_outcome: "not_started"`` when nothing was paused or saved, which
:func:`suspend_not_started` reads. Sync and async both.
"""

from __future__ import annotations

import inspect
from typing import Any

import httpx
import pytest
import respx

import mandala_computer as mc

BASE = "https://api.test/api/v1"
CLIPBOARD = f"{BASE}/computers/vm-1/clipboard"
SUSPEND = f"{BASE}/computers/vm-1/suspend"
EXEC = f"{BASE}/computers/vm-1/exec"
COMPUTER = {"id": "vm-1", "name": "dev", "status": "running", "os": "linux", "cpu": 2}
BUSY: dict[str, Any] = {
    "error": "the host is holding as much guest agent output as it has room for; try again",
    "reason": "contention",
}


def client() -> mc.Client:
    return mc.Client("gck_test", base_url=BASE)


def aclient() -> mc.AsyncClient:
    return mc.AsyncClient("gck_test", base_url=BASE)


def busy(body: object = None) -> httpx.Response:
    return httpx.Response(503, json=BUSY if body is None else body, headers={"Retry-After": "1"})


# --- set_clipboard's busy 503 ---------------------------------------------------


@respx.mock
def test_a_busy_clipboard_write_is_transient_and_says_when() -> None:
    respx.put(CLIPBOARD).mock(busy())
    with pytest.raises(mc.UnavailableError) as info:
        mc.Computer(client()._t, COMPUTER).set_clipboard("hello")
    assert info.value.reason == "contention"
    assert info.value.retry_after == 1
    assert mc.is_transient(info.value) is True


@respx.mock
async def test_a_busy_async_clipboard_write_is_transient() -> None:
    respx.put(CLIPBOARD).mock(busy())
    async with aclient() as c:
        with pytest.raises(mc.UnavailableError) as info:
            await mc.AsyncComputer(c._t, COMPUTER).set_clipboard("hello")
    assert mc.is_transient(info.value) is True


@pytest.mark.parametrize(
    "body",
    [
        {"error": "the host could not be reached"},
        {"error": "busy", "reason": "draining-ish"},
        # Nested: whatever the envelope wraps, not this request's refusal.
        {"error": {"message": "busy", "reason": "contention"}},
        {"error": None, "reason": "contention"},
    ],
)
@respx.mock
def test_any_other_clipboard_write_503_stays_an_unknown_outcome(body: object) -> None:
    respx.put(CLIPBOARD).mock(busy(body))
    with pytest.raises(mc.APIError) as info:
        mc.Computer(client()._t, COMPUTER).set_clipboard("hello")
    assert mc.is_transient(info.value) is False


@respx.mock
def test_the_same_503_on_a_synchronous_command_is_not_transient() -> None:
    # Replaying a command runs it twice; only the clipboard write is marked.
    respx.post(EXEC).mock(busy())
    with pytest.raises(mc.UnavailableError) as info:
        mc.Computer(client()._t, COMPUTER).exec("true")
    assert info.value.reason == "contention"
    assert mc.is_transient(info.value) is False


def test_a_hand_built_busy_503_is_not_transient() -> None:
    err = mc.UnavailableError("busy", status=503, body=BUSY, method="PUT")
    assert mc.is_transient(err) is False


# --- suspend_not_started ----------------------------------------------------------


@pytest.mark.parametrize("status", [400, 409, 503, 507])
@respx.mock
def test_a_suspend_refused_before_saving_says_so(status: int) -> None:
    body = {"error": "no room", "suspend_outcome": "not_started"}
    respx.post(SUSPEND).mock(httpx.Response(status, json=body))
    with pytest.raises(mc.APIError) as info:
        mc.Computer(client()._t, COMPUTER).suspend()
    assert mc.suspend_not_started(info.value) is True


@pytest.mark.parametrize(
    ("status", "code"), [(503, None), (503, "suspend_failed"), (507, "insufficient_storage")]
)
@respx.mock
async def test_an_async_suspend_refused_before_saving_says_so(
    status: int, code: str | None
) -> None:
    body = {"error": "no room", "suspend_outcome": "not_started"}
    if code is not None:
        body["code"] = code
    respx.post(SUSPEND).mock(httpx.Response(status, json=body))
    async with aclient() as c:
        with pytest.raises(mc.APIError) as info:
            await mc.AsyncComputer(c._t, COMPUTER).suspend()
    assert mc.suspend_not_started(info.value) is True
    # Still the caller's decision: a 503 to a change is not blind-replayable.
    assert mc.is_transient(info.value) is False


@pytest.mark.parametrize(
    "body",
    [
        {"error": "failed"},
        {"error": "failed", "suspend_outcome": "started"},
        {"error": {"message": "failed", "suspend_outcome": "not_started"}},
        ["not", "an", "object"],
    ],
)
@respx.mock
def test_a_suspend_refusal_without_the_field_may_have_saved(body: object) -> None:
    respx.post(SUSPEND).mock(httpx.Response(503, json=body))
    with pytest.raises(mc.APIError) as info:
        mc.Computer(client()._t, COMPUTER).suspend()
    assert mc.suspend_not_started(info.value) is False


def test_suspend_not_started_ignores_other_errors() -> None:
    assert mc.suspend_not_started(ValueError("x")) is False
    body = {"error": "x", "suspend_outcome": "not_started"}
    assert mc.suspend_not_started(mc.APIError("x", status=500, body=body)) is False
    redirected = mc.APIError("x", status=503, body=body)
    redirected._redirected = True
    assert mc.suspend_not_started(redirected) is False


def test_both_suspends_say_the_same_things() -> None:
    sync_doc = inspect.getdoc(mc.Computer.suspend) or ""
    assert inspect.getdoc(mc.AsyncComputer.suspend) == sync_doc
    for fact in (
        "secrets_bound",
        "insufficient_storage",
        "suspend_failed",
        "idempotency_outcome_unknown",
        "1880 seconds",
    ):
        assert fact in sync_doc


# --- how long a suspend may take --------------------------------------------------

#: What the client is configured with, and the read and write a suspend then gets.
BUDGETS = [(5, 1880), (60, 1880), (3600, 3600), (None, None)]


def slow_save(seen: list[dict[str, float | None]]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen.append(request.extensions["timeout"])
        return httpx.Response(200, json={**COMPUTER, "status": "suspended"})

    return httpx.MockTransport(handle)


@pytest.mark.parametrize(("configured", "expected"), BUDGETS)
def test_a_suspend_is_given_as_long_as_the_save_may_take(
    configured: float | None, expected: float | None
) -> None:
    seen: list[dict[str, float | None]] = []
    timeout = httpx.Timeout(configured, connect=3, pool=4)
    http = httpx.Client(transport=slow_save(seen), timeout=timeout)
    with mc.Client("gck_test", base_url=BASE, http_client=http) as c:
        assert mc.Computer(c._t, COMPUTER).suspend().is_suspended
    assert seen == [{"connect": 3, "read": expected, "write": expected, "pool": 4}]


@pytest.mark.parametrize(("configured", "expected"), BUDGETS)
async def test_an_async_suspend_is_given_as_long_as_the_save_may_take(
    configured: float | None, expected: float | None
) -> None:
    seen: list[dict[str, float | None]] = []
    timeout = httpx.Timeout(configured, connect=3, pool=4)
    http = httpx.AsyncClient(transport=slow_save(seen), timeout=timeout)
    async with mc.AsyncClient("gck_test", base_url=BASE, http_client=http) as c:
        assert (await mc.AsyncComputer(c._t, COMPUTER).suspend()).is_suspended
    assert seen == [{"connect": 3, "read": expected, "write": expected, "pool": 4}]


def test_only_a_direct_503_is_marked() -> None:
    from mandala_computer._exceptions import _mark_busy_resendable

    redirected = mc.UnavailableError("busy", status=503, body=BUSY, method="PUT")
    redirected._redirected = True
    _mark_busy_resendable(redirected)
    assert mc.is_transient(redirected) is False
    gateway = mc.APIError("busy", status=502, body=BUSY, method="PUT")
    _mark_busy_resendable(gateway)
    assert mc.is_transient(gateway) is False
