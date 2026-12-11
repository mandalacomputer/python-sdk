"""``client.account.policy()`` and ``client.account.update_policy()``: the
account's policy switches. And ``trial_unavailable``, the predicate for a free
trial's create refused before anything was sent."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

import mandala_computer as mc

BASE = "https://api.test/api/v1"

POLICY = {
    "disable_agent": False,
    "disable_snapshot_schedules": True,
    "require_mfa": False,
    "locked_by_operator": ["disable_snapshot_schedules"],
    "pending": {"disable_snapshot_schedules": 2},
}

Handler = Callable[[httpx.Request], httpx.Response]


async def call(
    handle: Handler, asynchronous: bool, method: str, **kwargs: Any
) -> tuple[Any, list[httpx.Request]]:
    calls: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handle(request)

    transport = httpx.MockTransport(recording)
    options: dict[str, Any] = {"base_url": BASE, "retries": {"idempotent": 0}}
    if asynchronous:
        async with (
            httpx.AsyncClient(transport=transport) as http,
            mc.AsyncClient("com_test", http_client=http, **options) as client,
        ):
            result = await getattr(client.account, method)(**kwargs)
    else:
        with (
            httpx.Client(transport=transport) as http,
            mc.Client("com_test", http_client=http, **options) as client,
        ):
            result = getattr(client.account, method)(**kwargs)
    return result, calls


def answer(data: object, status: int = 200) -> Handler:
    return lambda _request: httpx.Response(status, json=data)


# --- the read -------------------------------------------------------------------


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_policy_sends_a_bare_get_and_decodes_every_field(asynchronous: bool) -> None:
    policy, calls = await call(answer({**POLICY, "a_later_switch": True}), asynchronous, "policy")
    assert [(c.method, str(c.url)) for c in calls] == [("GET", BASE + "/account/policy")]
    assert calls[0].content == b""
    assert isinstance(policy, mc.AccountPolicy)
    assert policy.disable_agent is False
    assert policy.disable_snapshot_schedules is True
    assert policy.require_mfa is False
    assert policy.locked_by_operator == ("disable_snapshot_schedules",)
    assert policy.pending == {"disable_snapshot_schedules": 2}
    # A switch this version does not know stays readable, not dropped.
    assert policy.raw["a_later_switch"] is True


@pytest.mark.parametrize(
    "body",
    [
        {k: v for k, v in POLICY.items() if k != "disable_agent"},
        {**POLICY, "require_mfa": "false"},
        {**POLICY, "disable_snapshot_schedules": 1},
        {**POLICY, "locked_by_operator": "disable_agent"},
        {**POLICY, "locked_by_operator": [1]},
        {k: v for k, v in POLICY.items() if k != "pending"},
        {**POLICY, "pending": []},
        {**POLICY, "pending": {"disable_snapshot_schedules": "2"}},
        {**POLICY, "pending": {"disable_snapshot_schedules": -1}},
        ["not", "an", "object"],
    ],
)
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_a_policy_this_client_cannot_read_is_refused_not_guessed(
    body: object, asynchronous: bool
) -> None:
    with pytest.raises(mc.MandalaError) as caught:
        await call(answer(body), asynchronous, "policy")
    assert "account/policy" in str(caught.value)


# --- the write ------------------------------------------------------------------


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_update_policy_sends_only_the_switches_named(asynchronous: bool) -> None:
    policy, calls = await call(
        answer({**POLICY, "disable_agent": True}),
        asynchronous,
        "update_policy",
        disable_agent=True,
        require_mfa=False,
    )
    assert [(c.method, str(c.url)) for c in calls] == [("PATCH", BASE + "/account/policy")]
    assert json.loads(calls[0].content) == {"disable_agent": True, "require_mfa": False}
    assert policy.disable_agent is True


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"disable_agent": "false"},
        {"require_mfa": 0},
        {"disable_snapshot_schedules": 1},
    ],
)
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_update_policy_refuses_nothing_or_a_non_bool_before_sending(
    kwargs: dict[str, Any], asynchronous: bool
) -> None:
    calls: list[httpx.Request] = []

    def never(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=POLICY)

    with pytest.raises(ValueError):
        await call(never, asynchronous, "update_policy", **kwargs)
    assert calls == []


@pytest.mark.parametrize("code", ["POLICY_LOCKED", "MFA_NOT_ENROLLED"])
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_update_policy_refusals_keep_their_class_and_code(
    code: str, asynchronous: bool
) -> None:
    with pytest.raises(mc.PermissionDeniedError) as caught:
        await call(
            answer({"error": "refused", "code": code}, 403),
            asynchronous,
            "update_policy",
            require_mfa=True,
        )
    assert caught.value.code == code
    assert mc.is_transient(caught.value) is False


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_an_unreadable_write_answer_names_the_patch(asynchronous: bool) -> None:
    with pytest.raises(mc.MandalaError) as caught:
        await call(
            answer({**POLICY, "pending": None}), asynchronous, "update_policy", disable_agent=True
        )
    assert "PATCH account/policy" in str(caught.value)


# --- trial_unavailable ----------------------------------------------------------


@pytest.mark.parametrize("code", ["TRIAL_FULL", "TRIAL_UNAVAILABLE"])
def test_trial_unavailable_reads_a_trial_refused_before_sending(code: str) -> None:
    err = mc.UnavailableError("full", status=503, body={"error": "full", "code": code})
    assert mc.trial_unavailable(err) is True
    # Still the caller's decision whether to send it again.
    assert mc.is_transient(err) is False


@pytest.mark.parametrize(
    "err",
    [
        # Another 503 code.
        mc.UnavailableError("x", status=503, body={"error": "x", "code": "OTHER"}),
        # A code that is not a string, even an unhashable one.
        mc.UnavailableError("x", status=503, body={"error": "u", "code": {}}),
        mc.UnavailableError("x", status=503, body={"error": "u", "code": []}),
        # No string error beside it.
        mc.UnavailableError("x", status=503, body={"error": {"m": "x"}, "code": "TRIAL_FULL"}),
        # Something was sent: the body names an operation.
        mc.UnavailableError(
            "x", status=503, body={"error": "x", "code": "TRIAL_FULL", "operation_id": "op-1"}
        ),
        # Not a 503 UnavailableError at all.
        mc.APIError("x", status=500, body={"error": "x", "code": "TRIAL_FULL"}),
        mc.PlanLimitError("x", status=402, body={"error": "x", "code": "TRIAL_UNAVAILABLE"}),
        ValueError("TRIAL_FULL"),
    ],
)
def test_trial_unavailable_is_false_for_anything_else(err: BaseException) -> None:
    assert mc.trial_unavailable(err) is False


def test_trial_unavailable_is_false_through_a_redirect() -> None:
    err = mc.UnavailableError("full", status=503, body={"error": "full", "code": "TRIAL_FULL"})
    err._redirected = True
    assert mc.trial_unavailable(err) is False


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_trial_unavailable_on_a_real_create_refusal(asynchronous: bool) -> None:
    body = {"error": "Every trial slot is in use.", "code": "TRIAL_FULL"}
    transport = httpx.MockTransport(lambda _r: httpx.Response(503, json=body))
    options: dict[str, Any] = {"base_url": BASE, "retries": {"idempotent": 0}}
    with pytest.raises(mc.UnavailableError) as caught:
        if asynchronous:
            async with (
                httpx.AsyncClient(transport=transport) as http,
                mc.AsyncClient("com_test", http_client=http, **options) as client,
            ):
                await client.computers.create()
        else:
            with (
                httpx.Client(transport=transport) as http,
                mc.Client("com_test", http_client=http, **options) as client,
            ):
                client.computers.create()
    assert mc.trial_unavailable(caught.value) is True
