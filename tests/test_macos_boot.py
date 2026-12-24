"""A macOS computer reads ``building`` while it boots, and ``stopped`` or
``suspended`` after it means the boot is over without the computer running. It
reports no ``running_ram_mb``, so nothing else tells a wait to stop."""

from __future__ import annotations

import asyncio
import json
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


def test_a_suspend_refused_for_disk_space_on_macos_carries_no_outcome() -> None:
    """The helper's ``True`` means the same keyed call may be sent again, which
    is not so here: the key is spent."""
    body = {"error": "too little free disk", "code": "insufficient_storage"}

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(507, content=json.dumps(body).encode())

    transport = httpx.MockTransport(handle)
    with mc.Client("com_t", http_client=httpx.Client(transport=transport)) as client:
        computer = mc.Computer(client._t, {"id": "vm-1", "status": "running", "os": "macos"})
        with pytest.raises(mc.APIError) as caught:
            computer.suspend()
    assert caught.value.status == 507
    assert caught.value.code == "insufficient_storage"
    assert mc.suspend_not_started(caught.value) is False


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
