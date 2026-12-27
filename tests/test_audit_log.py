"""The account audit log: paging, filters, strict decoding and the export, sync and async."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

import mandala_computer as mc

BASE = "https://api.test/api/v1"

ENTRY: dict[str, Any] = {
    "id": "aud_1042",
    "time": "2026-12-08T14:03:11.204Z",
    "action": "computer.start",
    "target": "vm-3f9a1c2e",
    "result": "ok",
    "actor": {
        "type": "user",
        "id": "usr-6b1e0c4d8a2f9e73",
        "email": "dev@example.com",
        "role": "member",
        "via": "api-key",
        "key_id": "key-8c2d4e6f0a1b",
        "operator": None,
        "ip": "203.0.113.24",
    },
    "detail": None,
}

PAGE: dict[str, Any] = {
    "entries": [ENTRY],
    "next_cursor": None,
    "complete": True,
    "gaps": [],
    "retention_days": 90,
}

CSV = (
    "id,time,action,target,result,actor_type,actor_id,actor_email,actor_role,via,key_id,"
    "operator,ip,detail\r\n"
    '"aud_1042","2026-12-08T14:03:11.204Z","computer.start","vm-3f9a1c2e","ok","user",'
    '"usr-6b1e0c4d8a2f9e73","dev@example.com","member","api-key","key-8c2d4e6f0a1b",,'
    '"203.0.113.24",\r\n'
)


def export_response(fmt: str | None, **headers: str) -> httpx.Response:
    jsonl = fmt == "jsonl"
    return httpx.Response(
        200,
        content=(json.dumps(ENTRY) + "\n").encode() if jsonl else CSV.encode(),
        headers={
            "content-type": "application/x-ndjson; charset=utf-8"
            if jsonl
            else "text/csv; charset=utf-8",
            "content-disposition": f'attachment; filename="audit-log.{"jsonl" if jsonl else "csv"}"',
            "x-audit-complete": "true",
            **headers,
        },
    )


Handler = Callable[[httpx.Request], httpx.Response]


async def call(
    handle: Handler, asynchronous: bool, method: str, **kwargs: Any
) -> tuple[Any, list[httpx.Request]]:
    calls: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handle(request)

    transport = httpx.MockTransport(recording)
    if asynchronous:
        async with (
            httpx.AsyncClient(transport=transport) as http,
            mc.AsyncClient("com_test", base_url=BASE, http_client=http) as client,
        ):
            assert isinstance(client.account.audit_log, mc.AsyncAuditLog)
            result = await getattr(client.account.audit_log, method)(**kwargs)
    else:
        with (
            httpx.Client(transport=transport) as http,
            mc.Client("com_test", base_url=BASE, http_client=http) as client,
        ):
            assert isinstance(client.account.audit_log, mc.AuditLog)
            result = getattr(client.account.audit_log, method)(**kwargs)
    return result, calls


def page(data: object) -> Handler:
    return lambda _request: httpx.Response(200, json=data)


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_list_sends_a_bare_get_and_decodes_the_page(asynchronous: bool) -> None:
    result, calls = await call(page(PAGE), asynchronous, "list")
    assert [(c.method, str(c.url)) for c in calls] == [("GET", BASE + "/account/audit")]
    assert isinstance(result, mc.AuditLogPage)
    assert result.complete is True
    assert result.next_cursor is None
    assert result.retention_days == 90
    assert result.gaps == []
    (entry,) = result.entries
    assert entry == mc.AuditEntry(
        id="aud_1042",
        time="2026-12-08T14:03:11.204Z",
        action="computer.start",
        target="vm-3f9a1c2e",
        result="ok",
        actor=mc.AuditActor(
            type="user",
            id="usr-6b1e0c4d8a2f9e73",
            email="dev@example.com",
            role="member",
            via="api-key",
            key_id="key-8c2d4e6f0a1b",
            operator=None,
            ip="203.0.113.24",
        ),
        detail=None,
    )
    assert entry.raw == ENTRY


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_list_sends_every_filter_in_its_wire_spelling(asynchronous: bool) -> None:
    _, calls = await call(
        page(PAGE),
        asynchronous,
        "list",
        since=datetime(2026, 12, 1, tzinfo=timezone.utc),
        until=date(2026, 12, 9),
        actor="op_7",
        action="computer.*",
        target="vm-1",
        cursor="abc",
        limit=200,
    )
    assert dict(calls[0].url.params) == {
        "from": "2026-12-01T00:00:00+00:00",
        "to": "2026-12-09",
        "actor": "op_7",
        "action": "computer.*",
        "target": "vm-1",
        "cursor": "abc",
        "limit": "200",
    }


async def test_list_takes_from_and_to_as_the_other_spelling() -> None:
    _, calls = await call(page(PAGE), False, "list", from_="2026-12-01", to="2026-12-02T00:00:00Z")
    assert dict(calls[0].url.params) == {"from": "2026-12-01", "to": "2026-12-02T00:00:00Z"}
    with pytest.raises(TypeError, match="since= or from_="):
        await call(page(PAGE), False, "list", since="2026-12-01", from_="2026-12-01")


async def test_an_incomplete_page_carries_its_gaps_and_cursor() -> None:
    data = {
        **PAGE,
        "next_cursor": "next-1",
        "complete": False,
        "gaps": [
            {
                "from": "2026-12-08T10:00:00.000Z",
                "to": "2026-12-08T10:05:00.000Z",
                "lost": None,
                "reason": "store-unavailable",
            },
            {
                "from": "2026-09-01T00:00:00Z",
                "to": "2026-09-02T00:00:00Z",
                "lost": 12,
                "reason": "row-limit",
            },
            {
                "from": "2026-09-01T00:00:00Z",
                "to": "2026-09-02T00:00:00Z",
                "lost": 3,
                "reason": "row-limit-sign-ins",
            },
        ],
    }
    result, _ = await call(page(data), False, "list")
    assert result.complete is False
    assert result.next_cursor == "next-1"
    assert result.gaps == [
        mc.AuditGap(
            from_="2026-12-08T10:00:00.000Z",
            to="2026-12-08T10:05:00.000Z",
            lost=None,
            reason="store-unavailable",
        ),
        mc.AuditGap(
            from_="2026-09-01T00:00:00Z", to="2026-09-02T00:00:00Z", lost=12, reason="row-limit"
        ),
        mc.AuditGap(
            from_="2026-09-01T00:00:00Z",
            to="2026-09-02T00:00:00Z",
            lost=3,
            reason="row-limit-sign-ins",
        ),
    ]


async def test_paging_follows_the_cursor_with_the_same_filters() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        first = "cursor" not in request.url.params
        return httpx.Response(200, json={**PAGE, "next_cursor": "p2" if first else None})

    calls: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handle(request)

    with (
        httpx.Client(transport=httpx.MockTransport(recording)) as http,
        mc.Client("com_test", base_url=BASE, http_client=http) as client,
    ):
        seen: list[str] = []
        cursor: str | None = None
        while True:
            result = client.account.audit_log.list(action="computer.*", cursor=cursor)
            seen += [e.id for e in result.entries]
            cursor = result.next_cursor
            if cursor is None:
                break
    assert seen == ["aud_1042", "aud_1042"]
    assert [dict(c.url.params) for c in calls] == [
        {"action": "computer.*"},
        {"action": "computer.*", "cursor": "p2"},
    ]


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"limit": 0}, "limit must be between 1 and 200"),
        ({"limit": 201}, "limit must be between 1 and 200"),
        ({"limit": True}, "limit"),
        ({"actor": ""}, "actor must be 1 to 254 printable characters"),
        ({"target": "x" * 255}, "target must be 1 to 254"),
        # Counted the way the platform counts: an emoji is two code units.
        ({"target": "\U0001f600" * 128}, "target must be 1 to 254"),
        ({"action": "computer.\nstart"}, "action must be 1 to 254 printable"),
        ({"actor": 7}, "actor must be a string"),
        ({"since": "2026-12-01T00:00:00"}, "RFC 3339 timestamp with a time zone"),
        ({"since": datetime(2026, 12, 1)}, "aware datetime"),  # noqa: DTZ001, RUF100 - naive input under test
        ({"until": "2026-02-30"}, "not a real date"),
        ({"cursor": ""}, "cursor must be the next_cursor"),
    ],
)
async def test_list_refuses_bad_arguments_before_sending(
    kwargs: dict[str, Any], message: str
) -> None:
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=PAGE)

    with pytest.raises(ValueError, match=message):
        await call(handle, False, "list", **kwargs)
    assert calls == []


def _without(d: dict[str, Any], key: str) -> dict[str, Any]:
    return {k: v for k, v in d.items() if k != key}


@pytest.mark.parametrize(
    "data,message",
    [
        (_without(PAGE, "complete"), "complete is not a boolean"),
        ({**PAGE, "complete": "true"}, "complete is not a boolean"),
        (_without(PAGE, "next_cursor"), "no next_cursor"),
        ({**PAGE, "next_cursor": 7}, "next_cursor is neither a string nor null"),
        ({**PAGE, "entries": {}}, "entries is not a list of objects"),
        ({**PAGE, "entries": [{**ENTRY, "time": "2026-12-08 14:03:11"}]}, "time is not an RFC"),
        ({**PAGE, "entries": [_without(ENTRY, "target")]}, "no target"),
        ({**PAGE, "entries": [{**ENTRY, "actor": None}]}, "actor is not an object"),
        (
            {**PAGE, "entries": [{**ENTRY, "actor": _without(ENTRY["actor"], "via")}]},
            "no usable via",
        ),
        (
            {
                **PAGE,
                "gaps": [{"from": ENTRY["time"], "to": ENTRY["time"], "lost": -1, "reason": "x"}],
            },
            "lost is not",
        ),
        ({**PAGE, "retention_days": 0}, "retention_days is not"),
    ],
)
async def test_a_page_that_cannot_be_read_is_refused(data: dict[str, Any], message: str) -> None:
    with pytest.raises(mc.MandalaError, match=message):
        await call(page(data), False, "list")


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_an_entry_the_platform_wrote_has_a_system_actor_and_no_person(
    asynchronous: bool,
) -> None:
    evicted = {
        "id": "aud_2001",
        "time": "2026-12-09T03:00:00.000Z",
        "action": "result.evicted",
        "target": None,
        "result": "ok",
        "actor": {
            "type": "system",
            "id": "result-store",
            "email": None,
            "role": None,
            "via": "system",
            "key_id": None,
            "operator": None,
            "ip": None,
        },
        "detail": "objects=3 (artifacts=1, results=2), bytes=4096",
    }
    result, _ = await call(
        page({**PAGE, "entries": [evicted]}), asynchronous, "list", action="result.evicted"
    )
    (entry,) = result.entries
    assert entry.action == "result.evicted"
    assert entry.target is None
    assert entry.actor == mc.AuditActor(
        type="system",
        id="result-store",
        email=None,
        role=None,
        via="system",
        key_id=None,
        operator=None,
        ip=None,
    )


async def test_open_set_values_are_kept() -> None:
    entry = copy.deepcopy(ENTRY)
    entry.update(action="thing.new_verb", result="later")
    entry["actor"].update(type="robot", via="carrier-pigeon")
    result, _ = await call(page({**PAGE, "entries": [entry]}), False, "list")
    (got,) = result.entries
    assert (got.action, got.result, got.actor.type, got.actor.via) == (
        "thing.new_verb",
        "later",
        "robot",
        "carrier-pigeon",
    )


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "status,error_type", [(403, mc.PermissionDeniedError), (503, mc.UnavailableError)]
)
async def test_refusals_map_to_their_errors(
    asynchronous: bool, status: int, error_type: type[mc.APIError]
) -> None:
    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": "The audit log cannot be read right now."})

    with pytest.raises(error_type):
        await call(handle, asynchronous, "list")


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_export_defaults_to_csv_and_reads_paging_and_completeness(
    asynchronous: bool,
) -> None:
    result, calls = await call(
        lambda r: export_response(None, **{"x-next-cursor": "more"}), asynchronous, "export"
    )
    assert [(c.method, str(c.url)) for c in calls] == [("GET", BASE + "/account/audit/export")]
    assert calls[0].headers["accept"] == "text/csv"
    assert isinstance(result, mc.AuditLogExport)
    assert result.format == "csv"
    assert result.content == CSV.encode()
    assert result.text == CSV
    assert result.content_type == "text/csv; charset=utf-8"
    assert result.next_cursor == "more"
    assert result.complete is True


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "disposition,filename",
    [
        ('attachment; filename="audit-log.csv"', "audit-log.csv"),
        ("attachment; filename*=UTF-8''audit%20log.csv", "audit log.csv"),
        ("attachment; filename*=UTF-8''100%.csv", "100%.csv"),
        ('attachment; filename="a;b.csv"', "a;b.csv"),
        ("attachment; filename=audit-log.jsonl", "audit-log.jsonl"),
        ('attachment; filename=""', None),
        ("attachment", None),
        (None, None),
    ],
)
async def test_export_reads_the_filename_the_platform_named(
    asynchronous: bool, disposition: str | None, filename: str | None
) -> None:
    headers = {"content-type": "text/csv"}
    if disposition is not None:
        headers["content-disposition"] = disposition
    result, _ = await call(
        lambda _r: httpx.Response(200, content=CSV.encode(), headers=headers),
        asynchronous,
        "export",
    )
    assert result.filename == filename


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_export_sends_every_filter_and_reads_json_lines(asynchronous: bool) -> None:
    result, calls = await call(
        lambda r: export_response(r.url.params.get("format")),
        asynchronous,
        "export",
        since="2026-12-01",
        until=datetime(2026, 12, 9, tzinfo=timezone(timedelta(hours=-6))),
        actor="usr-1",
        action="api_key.*",
        target="key-1",
        cursor="c",
        format="jsonl",
    )
    assert dict(calls[0].url.params) == {
        "from": "2026-12-01",
        "to": "2026-12-09T00:00:00-06:00",
        "actor": "usr-1",
        "action": "api_key.*",
        "target": "key-1",
        "cursor": "c",
        "format": "jsonl",
    }
    assert result.format == "jsonl"
    assert result.next_cursor is None
    assert [json.loads(line) for line in result.text.splitlines()] == [ENTRY]


@pytest.mark.parametrize("header,complete", [("false", False), ("TRUE", True), (None, False)])
async def test_only_an_explicit_true_is_complete(header: str | None, complete: bool) -> None:
    headers = {"content-type": "text/csv"}
    if header is not None:
        headers["x-audit-complete"] = header
    result, _ = await call(
        lambda _r: httpx.Response(200, content=CSV.encode(), headers=headers), False, "export"
    )
    assert result.complete is complete


@pytest.mark.parametrize(
    "content_type,fmt",
    [("text/html", None), (None, None), ("text/csv", "jsonl")],
)
async def test_export_refuses_a_body_of_the_wrong_type(
    content_type: str | None, fmt: str | None
) -> None:
    headers = {} if content_type is None else {"content-type": content_type}
    with pytest.raises(mc.MandalaError):
        await call(
            lambda _r: httpx.Response(200, content=b"<html>portal</html>", headers=headers),
            False,
            "export",
            **({} if fmt is None else {"format": fmt}),
        )


async def test_export_refuses_text_that_is_not_utf8() -> None:
    with pytest.raises(mc.MandalaError, match="not UTF-8"):
        await call(
            lambda _r: httpx.Response(
                200, content=b"\xff\xfe", headers={"content-type": "text/csv"}
            ),
            False,
            "export",
        )


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"format": "xlsx"}, "format must be csv or jsonl"),
        ({"target": ""}, "target must be 1 to 254"),
    ],
)
async def test_export_refuses_bad_arguments_before_sending(
    kwargs: dict[str, Any], message: str
) -> None:
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return export_response(None)

    with pytest.raises(ValueError, match=message):
        await call(handle, False, "export", **kwargs)
    assert calls == []


async def test_export_takes_no_limit_and_list_takes_no_format() -> None:
    with pytest.raises(TypeError):
        await call(page(PAGE), False, "export", limit=10)
    with pytest.raises(TypeError):
        await call(page(PAGE), False, "list", format="csv")
