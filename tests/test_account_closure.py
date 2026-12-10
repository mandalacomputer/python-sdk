"""``client.account.closure()`` and ``client.account.cancel_closure()``: whether
the account is scheduled to be closed, and the cancellation. And the
``mandala-py`` commands on top of them, ``closure get`` and ``closure cancel``."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

import mandala_computer as mc
from mandala_computer import _cli

BASE = "https://api.test/api/v1"

SCHEDULED = {
    "status": "scheduled",
    "requested_at": "2026-12-10T14:05:00.000Z",
    "requested_by": "owner@example.com",
    "purge_at": "2026-12-17T14:05:00.000Z",
    "cancellable": True,
}
NONE = {
    "status": "none",
    "requested_at": None,
    "requested_by": None,
    "purge_at": None,
    "cancellable": False,
}
CANCELLED = {**NONE, "renewal": "restored"}

Handler = Callable[[httpx.Request], httpx.Response]


async def call(
    handle: Handler, asynchronous: bool, method: str, retries: int = 0
) -> tuple[Any, list[httpx.Request]]:
    calls: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handle(request)

    transport = httpx.MockTransport(recording)
    options: dict[str, Any] = {"base_url": BASE, "retries": {"idempotent": retries}}
    if asynchronous:
        async with (
            httpx.AsyncClient(transport=transport) as http,
            mc.AsyncClient("com_test", http_client=http, **options) as client,
        ):
            result = await getattr(client.account, method)()
    else:
        with (
            httpx.Client(transport=transport) as http,
            mc.Client("com_test", http_client=http, **options) as client,
        ):
            result = getattr(client.account, method)()
    return result, calls


def answer(data: object, status: int = 200) -> Handler:
    return lambda _request: httpx.Response(status, json=data)


def without(body: dict[str, Any], key: str) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k != key}


# --- the read -------------------------------------------------------------------


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_closure_sends_a_bare_get_and_decodes_a_scheduled_closure(
    asynchronous: bool,
) -> None:
    result, calls = await call(answer(SCHEDULED), asynchronous, "closure")
    assert [(c.method, str(c.url)) for c in calls] == [("GET", BASE + "/account/closure")]
    assert result == mc.AccountClosure(
        status="scheduled",
        requested_at="2026-12-10T14:05:00.000Z",
        requested_by="owner@example.com",
        purge_at="2026-12-17T14:05:00.000Z",
        cancellable=True,
    )
    assert result.raw == SCHEDULED


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_closure_decodes_an_account_that_is_not_being_closed(asynchronous: bool) -> None:
    result, _ = await call(answer(NONE), asynchronous, "closure")
    assert result == mc.AccountClosure("none", None, None, None, False)


async def test_closure_keeps_a_status_it_does_not_know_and_later_fields_in_raw() -> None:
    result, _ = await call(
        answer({**SCHEDULED, "status": "paused", "note": "new"}), False, "closure"
    )
    assert result.status == "paused"
    assert result.raw["note"] == "new"


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "body,message",
    [
        (without(SCHEDULED, "status"), "no usable status"),
        ({**SCHEDULED, "status": ""}, "no usable status"),
        (without(SCHEDULED, "cancellable"), "cancellable is not a boolean"),
        ({**SCHEDULED, "cancellable": "true"}, "cancellable is not a boolean"),
        ({**SCHEDULED, "cancellable": 1}, "cancellable is not a boolean"),
        (
            {**SCHEDULED, "purge_at": "2026-12-17 14:05:00"},
            "purge_at is neither an RFC 3339 UTC timestamp nor null",
        ),
        (
            {**SCHEDULED, "purge_at": "2026-13-45T00:00:00Z"},
            "purge_at is neither an RFC 3339 UTC timestamp nor null",
        ),
        (without(SCHEDULED, "purge_at"), "no purge_at"),
        (
            {**SCHEDULED, "requested_at": 1765375500},
            "requested_at is neither an RFC 3339 UTC timestamp nor null",
        ),
        (without(SCHEDULED, "requested_by"), "no requested_by"),
        (
            {**SCHEDULED, "requested_by": {"email": "owner@example.com"}},
            "requested_by is neither a string nor null",
        ),
    ],
)
async def test_closure_refuses_an_answer_it_cannot_read_rather_than_guessing(
    asynchronous: bool, body: dict[str, Any], message: str
) -> None:
    with pytest.raises(mc.MandalaError, match=message) as caught:
        await call(answer(body), asynchronous, "closure")
    assert "GET account/closure" in str(caught.value)
    assert not isinstance(caught.value, mc.APIError)


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_closure_refuses_an_answer_that_is_not_an_object(asynchronous: bool) -> None:
    with pytest.raises(mc.MandalaError):
        await call(answer([]), asynchronous, "closure")


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_closure_is_permission_denied_for_a_member_or_a_confined_key(
    asynchronous: bool,
) -> None:
    with pytest.raises(mc.PermissionDeniedError):
        await call(answer({"error": "Owners only."}, 403), asynchronous, "closure")


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_closure_is_not_found_with_its_code_where_it_is_not_offered(
    asynchronous: bool,
) -> None:
    body = {"error": "Account closure is not enabled.", "code": "ACCOUNT_CLOSURE_DISABLED"}
    with pytest.raises(mc.NotFoundError) as caught:
        await call(answer(body, 404), asynchronous, "closure")
    assert caught.value.code == "ACCOUNT_CLOSURE_DISABLED"


# --- the cancel -----------------------------------------------------------------


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_cancel_sends_one_post_with_no_body_and_decodes_renewal(asynchronous: bool) -> None:
    result, calls = await call(answer(CANCELLED), asynchronous, "cancel_closure")
    assert [(c.method, str(c.url)) for c in calls] == [("POST", BASE + "/account/closure/cancel")]
    assert calls[0].content == b""
    assert result == mc.AccountClosureCancelled(
        status="none",
        requested_at=None,
        requested_by=None,
        purge_at=None,
        cancellable=False,
        renewal="restored",
    )
    assert result.raw == CANCELLED


@pytest.mark.parametrize("renewal", ["pending", "ended", "unchanged", "something-new"])
async def test_cancel_keeps_renewal_as_sent(renewal: str) -> None:
    result, _ = await call(answer({**CANCELLED, "renewal": renewal}), False, "cancel_closure")
    assert result.renewal == renewal


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "body,message",
    [
        ({**SCHEDULED, "renewal": "restored"}, "status is not none"),
        (NONE, "no usable renewal"),
        ({**CANCELLED, "renewal": 3}, "no usable renewal"),
        ({}, "cancellable is not a boolean"),
    ],
)
async def test_cancel_never_reports_a_cancellation_from_an_answer_it_cannot_read(
    asynchronous: bool, body: dict[str, Any], message: str
) -> None:
    with pytest.raises(mc.MandalaError, match=message) as caught:
        await call(answer(body), asynchronous, "cancel_closure")
    assert "POST account/closure/cancel" in str(caught.value)
    assert "Read the closure to see where it stands" in str(caught.value)


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "status,code,error_type",
    [
        (403, None, mc.PermissionDeniedError),
        (404, "ACCOUNT_CLOSURE_NOT_REQUESTED", mc.NotFoundError),
        (404, "ACCOUNT_CLOSURE_DISABLED", mc.NotFoundError),
        (409, "ACCOUNT_CLOSURE_IN_PROGRESS", mc.ConflictError),
        (503, None, mc.UnavailableError),
    ],
)
async def test_cancel_refusals_keep_their_class_and_code_and_are_sent_once(
    asynchronous: bool, status: int, code: str | None, error_type: type[mc.APIError]
) -> None:
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        body = {"error": "Refused."} if code is None else {"error": "Refused.", "code": code}
        return httpx.Response(status, json=body)

    with pytest.raises(error_type) as caught:
        await call(handle, asynchronous, "cancel_closure", retries=3)
    assert caught.value.code == code
    assert len(calls) == 1


# --- nothing asks for a closure -------------------------------------------------


def test_the_client_offers_the_read_and_the_cancel_and_nothing_that_starts_one() -> None:
    for kind in (mc.Account, mc.AsyncAccount):
        names = sorted(n for n in vars(kind) if "clos" in n.lower())
        assert names == ["cancel_closure", "closure"]


def test_the_readme_says_there_is_no_call_that_asks_for_a_closure() -> None:
    readme = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
    assert "There is no call that asks for a closure" in readme


# --- the CLI --------------------------------------------------------------------


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANDALA_API_KEY", "com_test")
    monkeypatch.setenv("MANDALA_BASE_URL", BASE)
    monkeypatch.delenv("MANDALA_PROFILE", raising=False)


@respx.mock
@pytest.mark.usefixtures("env")
def test_cli_closure_get_says_when_and_who_and_how_to_cancel(
    capsys: pytest.CaptureFixture[str],
) -> None:
    route = respx.get(f"{BASE}/account/closure").mock(
        return_value=httpx.Response(200, json=SCHEDULED)
    )
    assert _cli.main(["closure", "get"]) == 0
    assert route.call_count == 1
    assert capsys.readouterr().out.splitlines() == [
        (
            "Account closure: scheduled. The account and everything in it will be deleted "
            "unless an owner cancels first."
        ),
        "Requested: 2026-12-10T14:05:00.000Z by owner@example.com",
        "Deletion: 2026-12-17T14:05:00.000Z",
        "Cancel: mandala-py closure cancel, or the dashboard, until the deletion starts.",
    ]
    assert _cli.main(["closure", "get", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == SCHEDULED


@respx.mock
@pytest.mark.usefixtures("env")
def test_cli_closure_get_says_so_when_the_account_is_not_being_closed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    respx.get(f"{BASE}/account/closure").mock(return_value=httpx.Response(200, json=NONE))
    assert _cli.main(["closure", "get"]) == 0
    assert capsys.readouterr().out == (
        "Account closure: none. The account is not scheduled to be closed.\n"
    )


@respx.mock
@pytest.mark.usefixtures("env")
def test_cli_closure_get_says_a_started_deletion_cannot_be_cancelled(
    capsys: pytest.CaptureFixture[str],
) -> None:
    body = {**SCHEDULED, "status": "in_progress", "cancellable": False}
    respx.get(f"{BASE}/account/closure").mock(return_value=httpx.Response(200, json=body))
    assert _cli.main(["closure", "get"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == (
        "Account closure: in progress. The deletion has started and cannot be cancelled."
    )
    assert "closure cancel" not in out


@respx.mock
@pytest.mark.usefixtures("env")
def test_cli_closure_get_shows_a_status_it_does_not_know_as_sent(
    capsys: pytest.CaptureFixture[str],
) -> None:
    body = {**SCHEDULED, "status": "paused"}
    respx.get(f"{BASE}/account/closure").mock(return_value=httpx.Response(200, json=body))
    assert _cli.main(["closure", "get"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Account closure: paused"
    assert "Deletion: 2026-12-17T14:05:00.000Z" in lines


@respx.mock
@pytest.mark.usefixtures("env")
def test_cli_closure_get_does_not_let_an_address_write_to_the_terminal(
    capsys: pytest.CaptureFixture[str],
) -> None:
    body = {**SCHEDULED, "requested_by": "a@example.com\x1b[2J\nDeletion: never"}
    respx.get(f"{BASE}/account/closure").mock(return_value=httpx.Response(200, json=body))
    assert _cli.main(["closure", "get"]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert [line for line in out.splitlines() if line.startswith("Deletion:")] == [
        "Deletion: 2026-12-17T14:05:00.000Z"
    ]


@respx.mock
@pytest.mark.usefixtures("env")
@pytest.mark.parametrize(
    "renewal,sentence",
    [
        ("restored", "Subscription: renewal is back on. The closure request had stopped it."),
        (
            "pending",
            (
                "Subscription: renewal is being turned back on. "
                "The Billing page shows when it is done."
            ),
        ),
        (
            "ended",
            (
                "Subscription: it ended while the closure was scheduled, so there was no renewal "
                "to turn back on. Choose a plan to continue."
            ),
        ),
        (
            "unchanged",
            (
                "Subscription: unchanged. The closure request had not changed renewal, "
                "so billing is as it was."
            ),
        ),
        ("later", "Subscription renewal: later"),
    ],
)
def test_cli_closure_cancel_says_what_it_did_with_renewal_in_words(
    capsys: pytest.CaptureFixture[str], renewal: str, sentence: str
) -> None:
    route = respx.post(f"{BASE}/account/closure/cancel").mock(
        return_value=httpx.Response(200, json={**CANCELLED, "renewal": renewal})
    )
    assert _cli.main(["closure", "cancel"]) == 0
    assert route.call_count == 1
    assert capsys.readouterr().out.splitlines() == [
        "Closure cancelled. The account is kept, and nothing in it was deleted.",
        sentence,
    ]


@respx.mock
@pytest.mark.usefixtures("env")
def test_cli_closure_cancel_answers_the_record_with_renewal_under_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    respx.post(f"{BASE}/account/closure/cancel").mock(
        return_value=httpx.Response(200, json=CANCELLED)
    )
    assert _cli.main(["closure", "cancel", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == CANCELLED


@respx.mock
@pytest.mark.usefixtures("env")
@pytest.mark.parametrize(
    "status,code,sentence",
    [
        (404, "ACCOUNT_CLOSURE_NOT_REQUESTED", "The account is not scheduled to be closed."),
        (409, "ACCOUNT_CLOSURE_IN_PROGRESS", "The deletion has started and cannot be cancelled."),
        (503, None, "The cancellation could not be recorded."),
    ],
)
def test_cli_closure_cancel_reports_no_cancellation_on_a_refusal(
    capsys: pytest.CaptureFixture[str], status: int, code: str | None, sentence: str
) -> None:
    body = {"error": sentence} if code is None else {"error": sentence, "code": code}
    route = respx.post(f"{BASE}/account/closure/cancel").mock(
        return_value=httpx.Response(status, json=body)
    )
    assert _cli.main(["closure", "cancel"]) != 0
    assert route.call_count == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert sentence in captured.err
    assert "Closure cancelled" not in captured.err


@respx.mock
@pytest.mark.usefixtures("env")
def test_cli_closure_cancel_reports_no_cancellation_when_the_answer_still_says_scheduled(
    capsys: pytest.CaptureFixture[str],
) -> None:
    respx.post(f"{BASE}/account/closure/cancel").mock(
        return_value=httpx.Response(200, json={**SCHEDULED, "renewal": "restored"})
    )
    assert _cli.main(["closure", "cancel"]) != 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Read the closure to see where it stands" in captured.err


@respx.mock
@pytest.mark.usefixtures("env")
def test_cli_closure_has_a_read_and_a_cancel_and_no_command_that_asks_for_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as stopped:
        _cli.main(["closure", "request"])
    assert stopped.value.code == 2
    assert not respx.calls
