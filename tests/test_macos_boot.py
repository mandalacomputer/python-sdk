"""A macOS computer reads ``building`` while it boots, and ``stopped`` or
``suspended`` after it means the boot is over without the computer running. It
reports no ``running_ram_mb``, so nothing else tells a wait to stop."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import pytest

import mandala_computer as mc

BASE = "https://app.mandala.computer/api/v1"


class Platform:
    """Answers each read with the next status, and repeats the last one. A
    booting or stopped guest refuses ``exec``."""

    def __init__(self, *statuses: str, os: str = "macos") -> None:
        self.statuses = list(statuses)
        self.os = os
        self.calls: list[str] = []

    def record(self) -> dict[str, Any]:
        status = self.statuses[0]
        if len(self.statuses) > 1:
            self.statuses.pop(0)
        return {"id": "vm-1", "name": "mac", "status": status, "os": self.os}

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/computers")
        self.calls.append(f"{request.method} {path}")
        if path == "/vm-1/exec":
            return httpx.Response(409, json={"error": "not running", "reason": "unavailable"})
        return httpx.Response(200, json=self.record())


def run(kind: str, platform: Platform, call: str, **kwargs: Any) -> None:
    """One wait, on the client ``kind`` names, from a handle that says stopped."""
    transport = httpx.MockTransport(platform.handle)
    known = {"id": "vm-1", "status": "stopped", "os": platform.os}
    if kind == "sync":
        with mc.Client("com_t", http_client=httpx.Client(transport=transport)) as client:
            target = client.computers if call == "launch" else mc.Computer(client._t, known)
            getattr(target, call)(poll=0, **kwargs)
        return

    async def go() -> None:
        http = httpx.AsyncClient(transport=transport)
        async with mc.AsyncClient("com_t", http_client=http) as client:
            target = client.computers if call == "launch" else mc.AsyncComputer(client._t, known)
            await getattr(target, call)(poll=0, **kwargs)

    asyncio.run(go())


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("ended", ["stopped", "suspended"])
@pytest.mark.parametrize("call", ["wait_until_running", "wait_for_guest", "launch"])
def test_a_macos_boot_that_ends_without_running_raises_at_once(
    kind: str, ended: str, call: str
) -> None:
    platform = Platform("building", "building", ended)
    with pytest.raises(mc.MandalaError, match="its macOS boot failed") as caught:
        run(kind, platform, call, timeout=5)
    assert not isinstance(caught.value, mc.TimeoutError)
    assert ended in str(caught.value)
    assert "POST /vm-1/start" not in platform.calls


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_a_macos_computer_not_seen_booting_is_still_waited_on(kind: str) -> None:
    """Nothing here says a boot ended: a start may be about to be sent."""
    platform = Platform("stopped", "stopped", "building", "running")
    run(kind, platform, "wait_until_running", timeout=5)
    assert platform.statuses == ["running"]


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_only_macos_reads_building_as_a_boot(kind: str) -> None:
    """On Linux it is a disk copy, and ``stopped`` is how one finishes."""
    platform = Platform("building", "stopped", "running", os="linux")
    run(kind, platform, "wait_until_running", timeout=5)
    assert platform.statuses == ["running"]


@pytest.mark.parametrize("says_so", [True, False])
def test_a_suspend_refused_for_disk_space_on_macos_was_not_started(says_so: bool) -> None:
    """Read off the field: without it the answer promises nothing."""
    body = {"error": "too little free disk", "code": "insufficient_storage"}
    if says_so:
        body["suspend_outcome"] = "not_started"

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(507, content=json.dumps(body).encode())

    transport = httpx.MockTransport(handle)
    with mc.Client("com_t", http_client=httpx.Client(transport=transport)) as client:
        computer = mc.Computer(client._t, {"id": "vm-1", "status": "running", "os": "macos"})
        with pytest.raises(mc.APIError) as caught:
            computer.suspend()
    assert caught.value.status == 507
    assert caught.value.code == "insufficient_storage"
    assert mc.suspend_not_started(caught.value) is says_so


class Clock:
    """Time that only a sleep moves, for both halves of the SDK."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 1000.0
        real_sleep = asyncio.sleep

        def sleep(seconds: float) -> None:
            self.now += seconds

        async def async_sleep(seconds: float) -> None:
            self.now += seconds
            await real_sleep(0)

        monkeypatch.setattr(time, "monotonic", lambda: self.now)
        monkeypatch.setattr(time, "sleep", sleep)
        monkeypatch.setattr(asyncio, "sleep", async_sleep)


class Booting(Platform):
    """Reads ``building`` for ``seconds``, then ``running``, on ``clock``."""

    def __init__(self, clock: Clock, seconds: float, os: str) -> None:
        super().__init__("building", os=os)
        self.clock = clock
        self.ready = clock.now + seconds

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.clock.now >= self.ready:
            self.statuses = ["running"]
            if request.url.path.endswith("/exec"):
                guest = {"exit_code": 0, "stdout": "", "stderr": "", "timed_out": False}
                return httpx.Response(200, json=guest)
        return super().handle(request)


def wait(kind: str, platform: Platform, call: str, **kwargs: Any) -> None:
    """``call`` as a caller writes it, on a computer already seen booting."""
    transport = httpx.MockTransport(platform.handle)
    known = {"id": "vm-1", "status": "building", "os": platform.os}
    if kind == "sync":
        with mc.Client("com_t", http_client=httpx.Client(transport=transport)) as client:
            target = client.computers if call == "launch" else mc.Computer(client._t, known)
            getattr(target, call)(**kwargs)
        return

    async def go() -> None:
        http = httpx.AsyncClient(transport=transport)
        async with mc.AsyncClient("com_t", http_client=http) as client:
            target = client.computers if call == "launch" else mc.AsyncComputer(client._t, known)
            await getattr(target, call)(**kwargs)

    asyncio.run(go())


CALLS = [("wait_until_running", 120), ("wait_for_guest", 180), ("launch", 180)]


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize(("call", "_default"), CALLS)
def test_a_macos_boot_of_four_minutes_is_waited_for_by_default(
    kind: str, call: str, _default: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock(monkeypatch)
    wait(kind, Booting(clock, 240, "macos"), call)
    assert 1240 <= clock.now < 1250


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("os", ["macos", "linux"])
@pytest.mark.parametrize(("call", "default"), CALLS)
def test_a_wait_without_a_timeout_ends_at_the_default_of_its_os(
    kind: str, os: str, call: str, default: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock(monkeypatch)
    budget = 300 if os == "macos" else default
    with pytest.raises(mc.TimeoutError, match=f"{budget}s"):
        wait(kind, Booting(clock, 3600, os), call)
    assert clock.now == 1000 + budget


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("timeout", [0, 10])
@pytest.mark.parametrize(("call", "_default"), CALLS)
def test_a_timeout_the_caller_passes_is_used_on_macos_too(
    kind: str, timeout: int, call: str, _default: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock(monkeypatch)
    with pytest.raises(mc.TimeoutError):
        wait(kind, Booting(clock, 240, "macos"), call, timeout=timeout)
    assert clock.now == 1000 + timeout


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("bad", [{"timeout": -1}, {"timeout": float("nan")}, {"poll": -1}])
def test_a_launch_with_a_bad_wait_creates_nothing(kind: str, bad: dict[str, float]) -> None:
    platform = Platform("building")
    with pytest.raises(ValueError):
        wait(kind, platform, "launch", **bad)
    assert platform.calls == []


class Resent(Platform):
    """A create resent under its key: answered with the first call's computer,
    or, with ``operation``, the operation that made it. A start brings it up."""

    def __init__(self, *statuses: str, operation: bool = False) -> None:
        super().__init__(*statuses)
        self.operation = operation

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/computers")
        if path == "/vm-1/start":
            self.calls.append("POST /vm-1/start")
            self.statuses = ["running"]
            return httpx.Response(200, json={"ok": True})
        if path == "/vm-1/exec" and self.statuses == ["running"]:
            guest = {"exit_code": 0, "stdout": "", "stderr": "", "timed_out": False}
            return httpx.Response(200, json=guest)
        if request.method == "POST" and path == "":
            record: dict[str, Any] = {"id": "vm-1", "name": "mac", "status": "building"}
            body = {**record, "os": "macos"}
            if self.operation:
                body = {"operation_id": "op-1", "operation": {"id": "op-1", "computer_id": "vm-1"}}
            return httpx.Response(200, json=body, headers={"Idempotent-Replayed": "true"})
        return super().handle(request)


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("operation", [False, True])
@pytest.mark.parametrize("now", ["stopped", "suspended"])
def test_a_resent_launch_starts_a_macos_computer_that_is_down(
    kind: str, operation: bool, now: str
) -> None:
    platform = Resent(now, operation=operation)
    run(kind, platform, "launch", timeout=5, idempotency_key="k")
    assert platform.calls.count("POST /vm-1/start") == 1


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("operation", [False, True])
def test_a_resent_launch_does_not_start_again_a_boot_it_saw_fail(
    kind: str, operation: bool
) -> None:
    platform = Resent("building", "stopped", operation=operation)
    with pytest.raises(mc.MandalaError, match="its macOS boot failed") as caught:
        run(kind, platform, "launch", timeout=5, idempotency_key="k")
    assert not isinstance(caught.value, mc.TimeoutError)
    assert "POST /vm-1/start" not in platform.calls


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_a_resent_launch_starts_one_created_with_start_false(kind: str) -> None:
    """There ``building`` can be the disk still being copied, not a boot."""
    platform = Resent("building", "stopped")
    run(kind, platform, "launch", timeout=5, start=False, idempotency_key="k")
    assert platform.calls.count("POST /vm-1/start") == 1


class Refused(Platform):
    """A create answered ``stopped``, with ``extra`` on that answer. Without
    secrets, its start was refused; the statuses say what later reads find."""

    def __init__(self, *statuses: str, os: str = "macos", **extra: Any) -> None:
        super().__init__(*statuses, os=os)
        self.extra = extra

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/computers"):
            self.calls.append("POST ")
            record = {"id": "vm-1", "name": "mac", "status": "stopped", "os": self.os}
            return httpx.Response(200, json={**record, **self.extra})
        return super().handle(request)


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_a_launch_whose_macos_start_was_refused_raises_at_once(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock(monkeypatch)
    platform = Refused("stopped")
    with pytest.raises(mc.MandalaError, match="launch of vm-1 failed: vm-1 is stopped") as caught:
        wait(kind, platform, "launch")
    assert not isinstance(caught.value, mc.TimeoutError)
    assert clock.now == 1000
    assert platform.calls == ["POST "]


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_a_linux_launch_answered_stopped_is_still_waited_on(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """There ``stopped`` is also how a start that was admitted reads at first."""
    clock = Clock(monkeypatch)
    platform = Refused("stopped", "running", os="linux")
    with pytest.raises(mc.TimeoutError):
        wait(kind, platform, "launch", timeout=60)
    assert clock.now == pytest.approx(1060)
    assert "GET /vm-1" in platform.calls


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_a_refused_macos_start_is_reported_with_no_time_to_wait(kind: str) -> None:
    platform = Refused("stopped")
    with pytest.raises(mc.MandalaError, match="launch of vm-1 failed: vm-1 is stopped") as caught:
        run(kind, platform, "launch", timeout=0)
    assert not isinstance(caught.value, mc.TimeoutError)
    assert platform.calls == ["POST "]


SECRET = {"secret_id": "sec-1", "env": "TOKEN"}


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("asked", [True, False], ids=["argument", "record"])
def test_a_macos_launch_with_secrets_answered_stopped_is_waited_on(
    kind: str, asked: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused start would be in ``start_error``, so this one may be booting.
    The binding is known from the argument, or from the answer alone."""
    clock = Clock(monkeypatch)
    kwargs: dict[str, Any] = {"secrets": [SECRET]} if asked else {}
    platform = Refused("building", "running", **({} if asked else {"secrets": [SECRET]}))
    with pytest.raises(mc.TimeoutError):  # this guest never answers
        wait(kind, platform, "launch", timeout=60, **kwargs)
    assert clock.now == pytest.approx(1060)
    assert platform.statuses == ["running"]
    assert "GET /vm-1" in platform.calls
    assert "POST /vm-1/exec" in platform.calls
    assert "POST /vm-1/start" not in platform.calls


class SaysWhy(Refused):
    """The refusal a create does give a reason for."""

    def handle(self, request: httpx.Request) -> httpx.Response:
        answer = super().handle(request)
        if request.method != "POST":
            return answer
        return httpx.Response(200, json={"computer": answer.json(), "start_error": "no room"})


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("secrets", [None, [SECRET]])
def test_a_macos_launch_reports_the_reason_its_start_was_refused(
    kind: str, secrets: list[dict[str, str]] | None
) -> None:
    platform = SaysWhy("stopped")
    with pytest.raises(mc.MandalaError, match="launch of vm-1 failed: did not start: no room"):
        run(kind, platform, "launch", timeout=5, secrets=secrets)
    assert platform.calls == ["POST "]


WHY = "the computer did not take its secrets"


class Delivery(Platform):
    """Answers each read with the next of ``rows``, then the last one again, and
    a create with ``answer``. A running guest answers every command."""

    def __init__(self, *rows: dict[str, Any], answer: dict[str, Any] | None = None) -> None:
        super().__init__("stopped")
        self.rows = list(rows)
        self.answer = answer or {"status": "stopped"}
        self.status = "stopped"

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/computers")
        self.calls.append(f"{request.method} {path}")
        if path == "/vm-1/exec":
            if self.status != "running":
                return httpx.Response(409, json={"error": "not running", "reason": "unavailable"})
            guest = {"exit_code": 0, "stdout": "", "stderr": "", "timed_out": False}
            return httpx.Response(200, json=guest)
        row = self.answer if request.method == "POST" else self.rows[0]
        if request.method == "GET" and len(self.rows) > 1:
            self.rows.pop(0)
        self.status = row["status"]
        return httpx.Response(200, json={"id": "vm-1", "name": "mac", "os": "macos", **row})


FAILED = {"status": "stopped", "secrets": [SECRET], "secrets_error": WHY}


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("seen_booting", [True, False])
@pytest.mark.parametrize("call", ["wait_until_running", "wait_for_guest", "launch"])
def test_a_macos_boot_stopped_for_its_secrets_says_why(
    kind: str, call: str, seen_booting: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    Clock(monkeypatch)
    rows = [{"status": "building", "secrets": [SECRET]}] if seen_booting else []
    platform = Delivery(*rows, FAILED)
    kwargs = {"secrets": [SECRET]} if call == "launch" else {}
    with pytest.raises(mc.MandalaError, match=f"secrets were not delivered: {WHY}") as caught:
        wait(kind, platform, call, timeout=60, **kwargs)
    assert not isinstance(caught.value, mc.TimeoutError)
    assert "POST /vm-1/start" not in platform.calls


def after_a_start(kind: str, platform: Platform, before: dict[str, Any], call: str) -> None:
    """``start()`` on a computer that reads ``before``, then ``call``."""
    transport = httpx.MockTransport(platform.handle)
    known = {"id": "vm-1", "os": "macos", **before}
    if kind == "sync":
        with mc.Client("com_t", http_client=httpx.Client(transport=transport)) as client:
            computer = mc.Computer(client._t, known)
            computer.start()
            getattr(computer, call)(timeout=60)
        return

    async def go() -> None:
        http = httpx.AsyncClient(transport=transport)
        async with mc.AsyncClient("com_t", http_client=http) as client:
            computer = mc.AsyncComputer(client._t, known)
            await computer.start()
            await getattr(computer, call)(timeout=60)

    asyncio.run(go())


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_an_old_secrets_error_is_not_taken_for_the_start_just_sent(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    Clock(monkeypatch)
    booting = {"status": "building", "secrets": [SECRET]}
    platform = Delivery(FAILED, FAILED, booting, {**booting, "status": "running"})
    after_a_start(kind, platform, FAILED, "wait_until_running")
    assert platform.status == "running"


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_the_same_secrets_error_after_a_new_boot_is_reported(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sentence is a fixed one, so the same words can be news."""
    Clock(monkeypatch)
    platform = Delivery(FAILED, {"status": "building", "secrets": [SECRET]}, FAILED)
    with pytest.raises(mc.MandalaError, match=f"secrets were not delivered: {WHY}"):
        after_a_start(kind, platform, FAILED, "wait_until_running")


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_a_binding_only_the_create_answer_named_is_waited_for(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    Clock(monkeypatch)
    quiet = {"status": "running"}
    landed = {**quiet, "secrets": [SECRET], "secrets_delivering": False}
    platform = Delivery(quiet, quiet, landed, answer={"status": "building", "secrets": [SECRET]})
    wait(kind, platform, "launch", timeout=60)
    assert platform.calls.count("GET /vm-1") == 3  # the last one found them landed


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("call", ["wait_until_running", "wait_for_guest"])
def test_a_read_that_leaves_the_secrets_out_does_not_make_an_old_error_new(
    kind: str, call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    Clock(monkeypatch)
    booting = {"status": "building", "secrets": [SECRET]}
    running = {**booting, "status": "running"}
    platform = Delivery(FAILED, {"status": "stopped"}, FAILED, booting, running)
    after_a_start(kind, platform, FAILED, call)
    assert platform.status == "running"


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_a_later_generation_makes_the_same_error_new(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No read saw the boot between the two failures."""
    Clock(monkeypatch)
    first, second = ({**FAILED, "secrets_generation": n} for n in (1, 2))
    platform = Delivery(first, first, second)
    with pytest.raises(mc.MandalaError, match=f"secrets were not delivered: {WHY}"):
        after_a_start(kind, platform, first, "wait_until_running")


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_a_binding_an_early_read_named_is_waited_for(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    Clock(monkeypatch)
    quiet = {"status": "running"}
    named = {**quiet, "secrets": [SECRET], "secrets_delivering": True}
    landed = {**named, "secrets_delivering": False}
    platform = Delivery(named, quiet, quiet, landed, answer={"status": "building"})
    wait(kind, platform, "launch", timeout=60)
    assert platform.calls.count("GET /vm-1") == 4


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("call", ["wait_until_running", "wait_for_guest"])
def test_the_read_after_a_start_is_judged_against_the_one_before_it(
    kind: str, call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    Clock(monkeypatch)
    first, second = ({**FAILED, "secrets_generation": n} for n in (1, 2))
    with pytest.raises(mc.MandalaError, match=f"secrets were not delivered: {WHY}"):
        after_a_start(kind, Delivery(second), first, call)
    booting = {"status": "building", "secrets": [SECRET], "secrets_generation": 2}
    running = {**booting, "status": "running"}
    platform = Delivery({"status": "stopped"}, first, booting, running)
    after_a_start(kind, platform, first, call)
    assert platform.status == "running"


class ResentByOperation(Delivery):
    """A create resent under its key and answered with its operation."""

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/computers"):
            body = {"operation_id": "op-1", "operation": {"id": "op-1", "computer_id": "vm-1"}}
            return httpx.Response(200, json=body, headers={"Idempotent-Replayed": "true"})
        return super().handle(request)


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_a_binding_the_read_after_a_resent_create_named_is_waited_for(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    Clock(monkeypatch)
    quiet = {"status": "running"}
    named = {**quiet, "secrets": [SECRET], "secrets_delivering": True}
    platform = ResentByOperation(named, quiet, quiet, {**named, "secrets_delivering": False})
    wait(kind, platform, "launch", timeout=60, idempotency_key="k")
    assert platform.calls.count("GET /vm-1") == 4


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("call", ["wait_until_running", "wait_for_guest"])
def test_a_boot_only_the_read_after_a_start_saw_makes_the_same_error_new(
    kind: str, call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    Clock(monkeypatch)
    platform = Delivery({"status": "building", "secrets": [SECRET]}, FAILED)
    with pytest.raises(mc.MandalaError, match=f"secrets were not delivered: {WHY}"):
        after_a_start(kind, platform, FAILED, call)


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("call", ["wait_until_running", "wait_for_guest"])
def test_a_failure_already_on_the_handle_is_reported_when_no_start_was_sent(
    kind: str, call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock(monkeypatch)
    platform = Delivery(FAILED)
    transport = httpx.MockTransport(platform.handle)

    def sync() -> None:
        with mc.Client("com_t", http_client=httpx.Client(transport=transport)) as client:
            getattr(client.computers.get("vm-1"), call)(timeout=60)

    async def go() -> None:
        http = httpx.AsyncClient(transport=transport)
        async with mc.AsyncClient("com_t", http_client=http) as client:
            await getattr(await client.computers.get("vm-1"), call)(timeout=60)

    with pytest.raises(mc.MandalaError, match=f"secrets were not delivered: {WHY}"):
        sync() if kind == "sync" else asyncio.run(go())
    assert clock.now < 1010


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_a_resent_launch_remembers_an_old_error_past_a_read_without_it(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    Clock(monkeypatch)
    first = {**FAILED, "secrets_generation": 1}
    booting = {"status": "building", "secrets": [SECRET], "secrets_generation": 2}
    landed = {**booting, "status": "running", "secrets_delivering": False}
    platform = ResentByOperation(first, {"status": "stopped"}, first, first, booting, landed)
    wait(kind, platform, "launch", timeout=60, idempotency_key="k")
    assert platform.calls.count("POST /vm-1/start") == 1
    assert platform.status == "running"


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("call", ["wait_until_running", "wait_for_guest"])
@pytest.mark.parametrize("why", ["replayed", "refused", "bad key"])
def test_a_start_that_began_nothing_leaves_the_failure_to_report(
    kind: str, call: str, why: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock(monkeypatch)
    platform = Delivery(FAILED)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/start"):
            if why == "refused":
                return httpx.Response(402, json={"error": "over the plan"})
            return httpx.Response(200, json={"ok": True}, headers={"Idempotent-Replayed": "true"})
        return platform.handle(request)

    transport = httpx.MockTransport(handle)
    known = {"id": "vm-1", "os": "macos", **FAILED}
    key = "" if why == "bad key" else "k"

    def sync() -> None:
        with mc.Client("com_t", http_client=httpx.Client(transport=transport)) as client:
            computer = mc.Computer(client._t, known)
            try:
                computer.start(idempotency_key=key)
            except (mc.APIError, ValueError):
                assert why != "replayed"
            getattr(computer, call)(timeout=60)

    async def go() -> None:
        http = httpx.AsyncClient(transport=transport)
        async with mc.AsyncClient("com_t", http_client=http) as client:
            computer = mc.AsyncComputer(client._t, known)
            try:
                await computer.start(idempotency_key=key)
            except (mc.APIError, ValueError):
                assert why != "replayed"
            await getattr(computer, call)(timeout=60)

    with pytest.raises(mc.MandalaError, match=f"secrets were not delivered: {WHY}"):
        sync() if kind == "sync" else asyncio.run(go())
    assert clock.now < 1010
