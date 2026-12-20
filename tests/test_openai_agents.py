"""The OpenAI Agents SDK sandbox client (OPL-6048), against a stand-in API.

The stand-in (``tests/openai_agents_fake.py``) runs the "guest" on this
machine, so these exercise the real Agents SDK session machinery — its path
helper, manifest application, tar snapshots and the ``Runner`` — over the real
Mandala SDK's requests. What they cannot establish is how a real computer
behaves; that is the platform's own suite and a live run.
"""

from __future__ import annotations

import asyncio
import io
import json
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, Literal

import pytest
from agents import RunConfig, Runner
from agents.sandbox import Manifest, SandboxAgent, SandboxRunConfig, User
from agents.sandbox.capabilities import Capability, Shell, Skill, Skills
from agents.sandbox.entries import File, S3Mount
from agents.sandbox.entries.mounts.base import InContainerMountStrategy
from agents.sandbox.entries.mounts.patterns import RcloneMountPattern
from agents.sandbox.errors import (
    ConfigurationError,
    ExecTimeoutError,
    ExecTransportError,
    ExposedPortUnavailableError,
    InvalidManifestPathError,
    WorkspaceArchiveReadError,
    WorkspaceArchiveWriteError,
    WorkspaceReadNotFoundError,
    WorkspaceStartError,
)
from agents.sandbox.session import BaseSandboxClientOptions, SandboxSessionState
from agents.sandbox.snapshot import LocalSnapshot, LocalSnapshotSpec
from agents.testing import ScriptedModel, assistant_message, function_call
from tests.openai_agents_fake import LOG_NOT_OPENABLE, FakePlatform

import mandala_computer.openai_agents as oa
from mandala_computer import MandalaError
from mandala_computer.openai_agents import (
    MandalaSandboxClient,
    MandalaSandboxClientOptions,
    MandalaSandboxSession,
    MandalaSandboxSessionState,
)

#: The guarded delete, asked for explicitly; with a snapshot store the default stops.
DELETE = MandalaSandboxClientOptions(on_shutdown="delete")

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in guest is POSIX")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "workspace"


@pytest.fixture
def fake(root: Path) -> Iterator[FakePlatform]:
    platform = FakePlatform(wipe=[root])
    yield platform
    platform.close()


@pytest.fixture
async def client(fake: FakePlatform) -> AsyncIterator[MandalaSandboxClient]:
    async with MandalaSandboxClient(fake.client()) as sandbox_client:
        yield sandbox_client


def manifest(root: Path, **kw: object) -> Manifest:
    return Manifest(root=str(root), **kw)  # type: ignore[arg-type]


def inner(session: object) -> MandalaSandboxSession:
    found = session._inner  # type: ignore[attr-defined]
    assert isinstance(found, MandalaSandboxSession)
    return found


def sent_create(fake: FakePlatform) -> dict[str, object]:
    (request,) = fake.calls("POST", "/computers")
    body = json.loads(request.content)
    assert isinstance(body, dict)
    return body


# --- options ------------------------------------------------------------------


def test_options_parse_by_type_and_refuse_unknown_fields() -> None:
    parsed = BaseSandboxClientOptions.parse({"type": "mandala", "size": "small"})
    assert isinstance(parsed, MandalaSandboxClientOptions)
    assert parsed.size == "small" and parsed.ends_in_hours == 24.0
    assert parsed.on_shutdown == "delete"
    with pytest.raises(ValueError):
        MandalaSandboxClientOptions(image="python:3.14")  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "kw",
    [
        {"size": "small", "template": "base"},
        {"size": "small", "cpu": 2},
        {"exposed_ports": (22,)},
        {"exposed_ports": (0,)},
        {"ends_in_hours": 0},
        {"ends_in_hours": 9000},
        {"on_shutdown": "kill"},
    ],
)
def test_options_refuse_what_the_platform_would(kw: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        MandalaSandboxClientOptions(**kw)  # type: ignore[arg-type]


# --- create -------------------------------------------------------------------


async def test_create_sends_the_options_and_waits_for_the_guest(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(size="small", name="agent", ends_in_hours=2),
    )
    # The end time travels in the create itself.
    assert sent_create(fake) == {
        "name": "agent",
        "size": "small",
        "start": True,
        "ends_in_hours": 2,
    }
    assert not fake.calls("PATCH")
    # The readiness probe ran before create returned.
    probe = json.loads(fake.calls("POST", "/exec")[0].content)
    assert probe["command"] == "exit 0" and "background" not in probe
    assert inner(session).computer_id == "vm-1"
    assert session.state.computer_id == "vm-1"  # type: ignore[attr-defined]


async def test_create_without_options_uses_the_defaults(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    await client.create(manifest=manifest(root))
    body = sent_create(fake)
    # Unnamed, the computer is named after the session, so a leak is traceable.
    assert str(body.pop("name")).startswith("agents-")
    assert body == {"start": True, "ends_in_hours": 24.0}


async def test_no_end_time_when_none_is_asked_for(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(ends_in_hours=None)
    )
    assert "ends_in_hours" not in sent_create(fake)


async def test_a_platform_without_end_times_fails_the_create_and_cleans_up(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    # The answer comes back without the end time asked for: the SDK refuses
    # it, and the computer it made is found by the session's name and deleted.
    fake.ignore_end_time = True
    with pytest.raises(WorkspaceStartError) as caught:
        await client.create(manifest=manifest(root))
    assert caught.value.context["stage"] == "create"
    assert fake.computers == {}
    assert fake.calls("DELETE", "/vm-1")


async def test_a_refused_answer_for_a_named_computer_is_reported_not_deleted(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fake.ignore_end_time = True
    with pytest.raises(WorkspaceStartError):
        await client.create(
            manifest=manifest(root), options=MandalaSandboxClientOptions(name="mine")
        )
    assert "mine" in caplog.text
    assert list(fake.computers) == ["vm-1"]


async def test_a_computer_that_does_not_come_up_is_deleted(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.create_status = "build-failed"
    with pytest.raises(WorkspaceStartError) as caught:
        await client.create(
            manifest=manifest(root), options=MandalaSandboxClientOptions(launch_timeout_s=1)
        )
    assert caught.value.context["computer_id"] == "vm-1"
    assert fake.computers == {}


async def test_a_refused_create_keeps_the_platform_code(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.fail[("POST", "computers")] = (402, {"error": "plan limit", "code": "PLAN_REQUIRED"})
    with pytest.raises(WorkspaceStartError) as caught:
        await client.create(manifest=manifest(root))
    error = caught.value
    assert error.retryable is False
    assert error.context["status"] == 402 and error.context["code"] == "PLAN_REQUIRED"
    assert error.context["provider_error"] == "PlanLimitError"


# --- refusals -------------------------------------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        {"users": [User(name="sandbox")]},
        {
            "entries": {
                "data": S3Mount(
                    bucket="b",
                    mount_strategy=InContainerMountStrategy(pattern=RcloneMountPattern()),
                )
            }
        },
    ],
)
async def test_unsupported_manifests_are_refused_before_anything_is_made(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, extra: dict[str, object]
) -> None:
    with pytest.raises(ConfigurationError):
        await client.create(manifest=manifest(root, **extra))
    assert fake.requests == []


async def test_other_users_and_pty_are_refused(client: MandalaSandboxClient, root: Path) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    with pytest.raises(ConfigurationError):
        await session.exec("id", user="sandbox")
    with pytest.raises(ConfigurationError):
        await session.read(Path("x"), user=User(name="sandbox"))
    with pytest.raises(ConfigurationError):
        await session.write(Path("x"), io.BytesIO(b""), user="sandbox")
    # The default identity is not a refusal.
    assert (await session.exec("id -u", user="root")).ok()
    assert not session.supports_pty()
    with pytest.raises(NotImplementedError):
        await session.pty_exec_start("sh")
    await session.aclose()


# --- commands and files ---------------------------------------------------------


async def test_exec_runs_in_the_workspace_with_the_manifest_environment(
    client: MandalaSandboxClient, root: Path
) -> None:
    from agents.sandbox.manifest import Environment

    session = await client.create(
        manifest=manifest(root, environment=Environment(value={"GREETING": "hello"}))
    )
    await session.start()
    result = await session.exec("printf '%s:' \"$GREETING\"; pwd; echo oops >&2; exit 3")
    assert result.exit_code == 3
    assert result.stdout.decode() == f"hello:{root.resolve()}\n" or result.stdout.decode() == (
        f"hello:{root}\n"
    )
    assert result.stderr == b"oops\n"
    await session.aclose()


async def test_a_timed_out_command_is_stopped(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    with pytest.raises(ExecTimeoutError):
        await session.exec("sleep 30", timeout=0.3)
    killed = [job for job in fake.jobs.values() if job.killed]
    assert len(killed) == 1 and "sleep 30" in killed[0].command
    await session.aclose()


async def test_a_failed_read_is_a_transport_error_and_stops_the_command(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    next_pid = 1000 + len(fake.jobs)
    fake.fail[("GET", "output")] = (500, {"error": "boom"})
    with pytest.raises(ExecTransportError) as caught:
        await session.exec("sleep 30")
    assert caught.value.context["status"] == 500
    assert fake.jobs[next_pid].killed
    fake.fail.clear()
    await session.aclose()


async def test_a_transient_read_failure_is_asked_again_at_the_same_offsets(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    fake.fail_once[("GET", "output")] = (
        409,
        {"error": "the host's service is restarting", "reason": "contention"},
    )
    before = len(fake.calls("GET", "/output"))
    result = await session.exec("printf ok")
    assert result.ok() and result.stdout == b"ok"
    reads = [r.url.params for r in fake.calls("GET", "/output")[before:]]
    # The failed read and its retry asked for the same bytes.
    assert reads[0]["stdout_offset"] == reads[1]["stdout_offset"] == "0"
    await session.aclose()


async def test_a_running_commands_log_not_created_yet_is_waited_for(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    fake.log_missing = 2
    before = len(fake.calls("GET", "/output"))
    result = await session.exec("sleep 0.5; printf ok; exit 2")
    assert result.exit_code == 2 and result.stdout == b"ok"
    reads = [r.url.params for r in fake.calls("GET", "/output")[before:]]
    # The two refused reads and the first served one asked for the same bytes.
    assert [r["stdout_offset"] for r in reads[:3]] == ["0", "0", "0"]
    await session.aclose()


async def test_output_lost_for_good_is_not_waited_for(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    fake.fail[("GET", "output")] = (
        409,
        {**LOG_NOT_OPENABLE, "output_unavailable": "restarted"},
    )
    before = len(fake.calls("GET", "/output"))
    with pytest.raises(ExecTransportError) as caught:
        await session.exec("sleep 30")
    assert caught.value.context["code"] == "output_unavailable"
    assert len(fake.calls("GET", "/output")) - before == 1
    fake.fail.clear()
    await session.aclose()


async def test_a_missing_log_after_the_command_exited_is_not_waited_for(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    fake.settle_before_state = True
    fake.log_missing = -1
    before = len(fake.calls("GET", "/output"))
    with pytest.raises(ExecTransportError) as caught:
        await session.exec("printf ok")
    assert caught.value.context["code"] == "output_unavailable"
    assert len(fake.calls("GET", "/output")) - before == 1
    fake.log_missing = 0
    fake.settle_before_state = False
    await session.aclose()


async def test_a_log_never_created_ends_at_the_commands_timeout(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    next_pid = 1000 + len(fake.jobs)
    fake.log_missing = -1
    started = asyncio.get_running_loop().time()
    with pytest.raises(ExecTimeoutError):
        await session.exec("sleep 30", timeout=0.5)
    assert asyncio.get_running_loop().time() - started < 5
    assert fake.jobs[next_pid].killed
    fake.log_missing = 0
    await session.aclose()


async def test_a_log_never_created_fails_after_the_wait_without_a_timeout(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_LOG_WAIT", 0.3)
    session = await client.create(manifest=manifest(root))
    await session.start()
    next_pid = 1000 + len(fake.jobs)
    fake.log_missing = -1
    with pytest.raises(ExecTransportError) as caught:
        await session.exec("sleep 30")
    assert caught.value.context["code"] == "output_unavailable"
    assert len(fake.calls("GET", "/output")) > 1
    assert fake.jobs[next_pid].killed
    fake.log_missing = 0
    await session.aclose()


async def test_the_wait_for_a_missing_log_never_pauses_past_its_cap(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Durations exact in binary, so the arithmetic does not depend on where
    # simulated time starts: a first pause shorter than the cap, and a doubled
    # one (0.5) that would pass it.
    monkeypatch.setattr(oa, "_LOG_WAIT", 0.375)
    monkeypatch.setattr(oa, "_POLL_FIRST", 0.25)
    session = await client.create(manifest=manifest(root))
    await session.start()
    fake.log_missing = -1

    # Time is simulated for the command: it stands still except where a sleep
    # moves it on by exactly what was asked, so a late wakeup cannot change
    # what is measured. It starts from a fixed value, not the host's clock.
    loop = asyncio.get_running_loop()
    now = 0.0
    pauses: list[float] = []
    real_sleep = asyncio.sleep

    def simulated_time() -> float:
        return now

    async def simulated_sleep(delay: float, *args: Any) -> Any:
        nonlocal now
        if sys._getframe(1).f_code.co_name == "pause":
            pauses.append(delay)
            # Fail at once rather than spin if the wait stops making progress.
            assert len(pauses) <= 5, pauses
        before = now
        now += max(delay, 0.0)
        assert delay <= 0 or now > before, delay
        # Still yield, so the fake platform's own work goes on.
        return await real_sleep(0, *args)

    monkeypatch.setattr(oa.asyncio, "sleep", simulated_sleep)
    loop.time = simulated_time  # type: ignore[method-assign]
    try:
        with pytest.raises(ExecTransportError) as caught:
            await session.exec("sleep 30")
    finally:
        del loop.time
        monkeypatch.setattr(oa.asyncio, "sleep", real_sleep)
    assert caught.value.context["code"] == "output_unavailable"
    # The first pause, then only what is left of the wait (not a doubled 0.5).
    assert pauses == pytest.approx([0.25, 0.125])
    assert sum(pauses) <= 0.375
    fake.log_missing = 0
    await session.aclose()


async def test_a_log_that_cannot_be_opened_after_a_page_was_read_fails_in_that_round(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_READ_LIMIT", 2)
    session = await client.create(manifest=manifest(root))
    await session.start()

    def state_reads() -> int:
        return sum(
            1
            for r in fake.calls("GET")
            if "/executions/" in r.url.path and not r.url.path.endswith("/output")
        )

    states, outputs = state_reads(), len(fake.calls("GET", "/output"))
    # The first page is served with more to read; the next cannot be opened.
    fake.output_waits_for = 6
    fake.log_missing_past = 0
    with pytest.raises(ExecTransportError) as caught:
        await session.exec("printf abcdef; sleep 30")
    assert caught.value.context["code"] == "output_unavailable"
    # One round: one state read, the served page and the refused one.
    assert state_reads() - states == 1
    assert len(fake.calls("GET", "/output")) - outputs == 2
    fake.output_waits_for = 0
    fake.log_missing_past = None
    await session.aclose()


async def test_a_log_that_was_read_and_then_cannot_be_opened_is_not_waited_for(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    before = len(fake.calls("GET", "/output"))
    task = asyncio.ensure_future(session.exec("printf early; sleep 30"))
    while len(fake.calls("GET", "/output")) - before < 1:
        await asyncio.sleep(0.01)
    fake.log_missing = -1
    refused_from = len(fake.calls("GET", "/output"))
    with pytest.raises(ExecTransportError) as caught:
        await task
    assert caught.value.context["code"] == "output_unavailable"
    # Refused once, and not asked again.
    assert len(fake.calls("GET", "/output")) - refused_from == 1
    fake.log_missing = 0
    await session.aclose()


async def test_without_execution_ids_a_lost_poll_fails_rather_than_drops_output(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.legacy_exec = True
    session = await client.create(manifest=manifest(root))
    await session.start()
    next_pid = 1000 + len(fake.jobs)
    fake.lose_poll.add(next_pid)
    with pytest.raises(ExecTransportError):
        await session.exec("printf 'early output'; sleep 1")
    assert len(fake.calls("GET", f"/exec/{next_pid}")) == 1  # not asked again
    await session.aclose()


async def test_without_execution_ids_an_offset_gap_is_refused(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.legacy_exec = True
    session = await client.create(manifest=manifest(root))
    await session.start()
    next_pid = 1000 + len(fake.jobs)
    fake.skip_output.add(next_pid)
    with pytest.raises(ExecTransportError) as caught:
        await session.exec("printf abcdef; sleep 0.2")
    assert caught.value.context["reason"] == "output_lost"
    await session.aclose()


async def test_without_execution_ids_commands_still_run(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.legacy_exec = True
    session = await client.create(manifest=manifest(root))
    await session.start()
    result = await session.exec("seq 1 5000; exit 4")
    assert result.exit_code == 4
    assert result.stdout.decode().split() == [str(n) for n in range(1, 5001)]
    await session.aclose()


async def test_cancelling_during_a_slow_start_stops_the_command(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    fake.start_delay = 0.5
    task = asyncio.ensure_future(session.exec("sleep 30"))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    (job,) = [j for j in fake.jobs.values() if "sleep 30" in j.command]
    assert job.killed
    fake.start_delay = 0.0
    await session.aclose()


async def test_a_start_slower_than_the_timeout_times_out_and_is_stopped(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_SUBMIT_FLOOR", 0.1)
    session = await client.create(manifest=manifest(root))
    await session.start()
    fake.start_delay = 0.5
    with pytest.raises(ExecTimeoutError):
        await session.exec("sleep 30", timeout=0.1)
    (job,) = [j for j in fake.jobs.values() if "sleep 30" in j.command]
    assert job.killed
    fake.start_delay = 0.0
    await session.aclose()


async def test_write_read_and_bounded_read(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    await session.write(Path("notes/today.txt"), io.BytesIO(b"hello world"))
    assert (root / "notes" / "today.txt").read_bytes() == b"hello world"
    assert (await session.read(Path("notes/today.txt"))).read() == b"hello world"
    assert await session.read_bounded(Path("notes/today.txt"), max_bytes=5) == b"hello"
    await session.write(Path("empty"), io.BytesIO(b""))
    assert (await session.read(Path("empty"))).read() == b""
    assert await session.read_bounded(Path("empty"), max_bytes=5) == b""
    with pytest.raises(WorkspaceReadNotFoundError):
        await session.read(Path("missing.txt"))
    await session.aclose()


async def test_a_write_past_one_request_goes_in_chunks(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "FILE_SIZE_LIMIT", 4)
    session = await client.create(manifest=manifest(root))
    await session.start()
    await session.write(Path("big.bin"), io.BytesIO(b"0123456789"))
    assert (root / "big.bin").read_bytes() == b"0123456789"
    assert fake.calls("PUT", "/files/uploads") and fake.calls("DELETE", "/files/uploads")
    assert fake.uploads == {}
    await session.aclose()


async def test_paths_outside_the_workspace_are_refused(
    client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    (tmp_path / "secret").write_text("no")
    session = await client.create(manifest=manifest(root))
    await session.start()
    with pytest.raises(InvalidManifestPathError):
        await session.read(Path("../secret"))
    # A symlink inside the workspace that points out of it is resolved in the
    # guest and refused too.
    (root / "link").symlink_to(tmp_path / "secret")
    with pytest.raises(InvalidManifestPathError):
        await session.read(Path("link"))
    with pytest.raises(InvalidManifestPathError):
        await session.write(Path("link"), io.BytesIO(b"overwritten"))
    assert (tmp_path / "secret").read_text() == "no"
    await session.aclose()


# --- exposed ports --------------------------------------------------------------


async def test_an_exposed_port_is_served_through_a_public_url(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), public_url_access="private"),
    )
    await session.start()
    endpoint = await session.resolve_exposed_port(8080)
    sent = json.loads(fake.calls("POST", "/public-urls")[0].content)
    # Labelled for this session, so a URL whose answer is lost is known as its.
    label = sent.pop("label")
    assert label.startswith(f"agents-{inner(session).state.session_id.hex[:12]}-8080-")
    assert sent == {"port": 8080, "access": "private"}
    assert (endpoint.host, endpoint.port, endpoint.tls) == (f"{label}.mandala.dev", 443, True)
    assert endpoint.url_for("http") == f"https://{label}.mandala.dev/"
    # Resolved again, the same URL is reused rather than another made.
    assert (await session.resolve_exposed_port(8080)).host == endpoint.host
    assert len(fake.calls("POST", "/public-urls")) == 1
    with pytest.raises(ExposedPortUnavailableError) as caught:
        await session.resolve_exposed_port(9000)
    assert caught.value.context["reason"] == "not_configured"
    await session.aclose()


async def test_an_exposed_port_where_public_urls_are_off(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.public_urls_enabled = False
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(exposed_ports=(8080,))
    )
    with pytest.raises(ExposedPortUnavailableError) as caught:
        await session.resolve_exposed_port(8080)
    assert caught.value.retryable is False
    assert caught.value.context["detail"] == "Public URLs are off here."
    await session.aclose()


async def test_a_refused_public_url_keeps_its_code(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.fail[("POST", "public-urls")] = (409, {"error": "limit", "code": "PUBLIC_URL_LIMIT"})
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(exposed_ports=(8080,))
    )
    with pytest.raises(ExposedPortUnavailableError) as caught:
        await session.resolve_exposed_port(8080)
    assert caught.value.context["code"] == "PUBLIC_URL_LIMIT"
    assert caught.value.retryable is False
    fake.fail.clear()
    await session.aclose()


# --- shutdown -------------------------------------------------------------------


@pytest.mark.parametrize(("mode", "status"), [("stop", "stopped"), ("suspend", "suspended")])
async def test_shutdown_keeps_the_computer_when_asked(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, mode: str, status: str
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(on_shutdown=mode, exposed_ports=(8080,)),  # type: ignore[arg-type]
    )
    await session.start()
    await session.resolve_exposed_port(8080)
    await session.aclose()
    await client.delete(session)  # what the runner calls next; nothing more happens
    assert fake.computers["vm-1"]["status"] == status
    # The public URL this session made is removed; the computer is kept.
    assert fake.public_urls["vm-1"] == []
    assert not fake.calls("DELETE", "/vm-1")


async def test_a_refused_suspend_falls_back_to_stop(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="suspend")
    )
    fake.fail[("POST", "suspend")] = (409, {"error": "busy", "reason": "contention"})
    await session.aclose()
    assert fake.computers["vm-1"]["status"] == "stopped"


async def test_shutdown_deletes_by_default_and_tolerates_repeats(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    await session.aclose()
    await session.aclose()
    await client.delete(session)
    assert fake.computers == {}
    assert len(fake.calls("DELETE", "/vm-1")) == 1


async def test_a_failed_delete_does_not_mask_the_run(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    session = await client.create(manifest=manifest(root))
    fake.fail[("DELETE", "vm-1")] = (500, {"error": "boom"})
    await session.aclose()
    assert "vm-1" in caplog.text


# --- state and resume -----------------------------------------------------------


async def test_state_round_trips_without_the_api_key(
    client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(template="dev", on_shutdown="stop"),
    )
    payload = client.serialize_session_state(session.state)
    text = json.dumps(payload)
    assert "gck_secret_test_key" not in text
    assert payload["type"] == "mandala" and payload["computer_id"] == "vm-1"
    restored = client.deserialize_session_state(json.loads(text))
    assert isinstance(restored, MandalaSandboxSessionState)
    assert restored.computer_id == "vm-1" and restored.template == "dev"
    assert restored.on_shutdown == "stop"
    # The SDK's own registry picks the type out of a bare payload too.
    assert isinstance(SandboxSessionState.parse(json.loads(text)), MandalaSandboxSessionState)
    await session.aclose()


async def test_resume_reattaches_a_running_computer(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    await session.write(Path("kept.txt"), io.BytesIO(b"still here"))
    payload = client.serialize_session_state(session.state)

    resumed = await client.resume(client.deserialize_session_state(payload))
    await resumed.start()
    assert inner(resumed).computer_id == "vm-1"
    assert (await resumed.read(Path("kept.txt"))).read() == b"still here"
    assert len(fake.calls("POST", "/computers")) == 1
    assert not fake.calls("POST", "/start")
    await resumed.aclose()


async def test_resume_starts_a_stopped_computer_and_renews_its_end_time(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(on_shutdown="stop", ends_in_hours=3),
    )
    await session.start()
    await session.write(Path("kept.txt"), io.BytesIO(b"on disk"))
    await session.aclose()
    assert fake.computers["vm-1"]["status"] == "stopped"

    payload = client.serialize_session_state(session.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    await resumed.start()
    assert fake.computers["vm-1"]["status"] == "running"
    assert len(fake.calls("POST", "/vm-1/start")) == 1
    # Sent with the create, and set again when the resume started it.
    assert sent_create(fake)["ends_in_hours"] == 3
    patches = [json.loads(r.content) for r in fake.calls("PATCH", "/vm-1")]
    assert patches == [{"ends_in_hours": 3}]
    assert (await resumed.read(Path("kept.txt"))).read() == b"on disk"
    await resumed.aclose()


async def test_resume_replaces_a_missing_computer_from_the_snapshot(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    session = await client.create(
        manifest=manifest(root),
        snapshot=LocalSnapshotSpec(base_path=snapshots),
        options=MandalaSandboxClientOptions(on_shutdown="delete", template="dev"),
    )
    await session.start()
    await session.write(Path("src/app.py"), io.BytesIO(b"print('hi')\n"))
    await session.exec("mkdir -p data && printf x > data/blob")
    await session.aclose()  # persists the workspace, then deletes the computer
    assert fake.computers == {} and not root.exists()

    payload = client.serialize_session_state(session.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    assert inner(resumed).computer_id == "vm-2"
    assert json.loads(fake.calls("POST", "/computers")[1].content)["template"] == "dev"
    await resumed.start()
    assert (root / "src" / "app.py").read_bytes() == b"print('hi')\n"
    assert (await resumed.read(Path("data/blob"))).read() == b"x"
    await resumed.aclose()


async def test_persist_and_hydrate_round_trip(
    client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    staged_before = set(Path("/tmp").glob("mandala-agents-*"))
    session = await client.create(manifest=manifest(root))
    await session.start()
    await session.write(Path("a/b/c.txt"), io.BytesIO(b"deep"))
    await session.exec("ln -s a/b/c.txt shortcut")
    archive = (await session.persist_workspace()).read()
    await session.exec("rm -rf a shortcut")
    await session.hydrate_workspace(io.BytesIO(archive))
    assert (root / "a" / "b" / "c.txt").read_bytes() == b"deep"
    assert (root / "shortcut").is_symlink()
    # Nothing staged is left in the guest's temporary directory.
    assert set(Path("/tmp").glob("mandala-agents-*")) <= staged_before
    await session.aclose()


async def test_hydrate_refuses_an_archive_that_escapes(
    client: MandalaSandboxClient, root: Path
) -> None:
    import tarfile

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        member = tarfile.TarInfo("../escape.txt")
        member.size = 1
        tar.addfile(member, io.BytesIO(b"x"))
    session = await client.create(manifest=manifest(root))
    await session.start()
    with pytest.raises(WorkspaceArchiveWriteError):
        await session.hydrate_workspace(io.BytesIO(raw.getvalue()))
    await session.aclose()


async def test_resume_raises_when_the_platform_cannot_be_read(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    payload = client.serialize_session_state(session.state)
    fake.fail[("GET", "vm-1")] = (403, {"error": "forbidden"})
    with pytest.raises(WorkspaceStartError) as caught:
        await client.resume(client.deserialize_session_state(payload))
    assert caught.value.context["status"] == 403
    # It did not make a second computer on the strength of an unreadable one.
    assert len(fake.calls("POST", "/computers")) == 1
    fake.fail.clear()
    await session.aclose()


# --- the Runner -----------------------------------------------------------------


async def test_a_runner_drives_the_session_end_to_end(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    model = ScriptedModel(
        [
            [
                function_call(
                    "exec_command",
                    {"cmd": "printf 'mandala works\\n' > note.txt && cat note.txt"},
                    call_id="call-1",
                )
            ],
            [assistant_message("done")],
        ]
    )
    agent = SandboxAgent(
        name="mandala",
        model=model,
        capabilities=[Shell()],
        default_manifest=manifest(root),
    )
    result = await Runner.run(
        agent,
        "Write a note.",
        run_config=RunConfig(
            tracing_disabled=True,
            # Options as a payload are parsed by the SDK into this client's type.
            sandbox=SandboxRunConfig(client=client, options={"type": "mandala", "size": "small"}),
        ),
    )
    model.assert_complete()
    outputs = [item.output for item in result.new_items if item.type == "tool_call_output_item"]
    assert any("mandala works" in str(output) for output in outputs), outputs
    body = sent_create(fake)
    assert str(body.pop("name")).startswith("agents-")
    assert body == {"size": "small", "start": True, "ends_in_hours": 24.0}
    # The runner owned the session and saved it, so the computer is gone.
    assert fake.computers == {}


# --- packaging ------------------------------------------------------------------


def test_the_package_imports_without_openai_agents() -> None:
    script = (
        "import builtins\n"
        "real = builtins.__import__\n"
        "def guard(name, *args, **kwargs):\n"
        "    if name == 'agents' or name.startswith('agents.'):\n"
        "        raise ImportError(name)\n"
        "    return real(name, *args, **kwargs)\n"
        "builtins.__import__ = guard\n"
        "import mandala_computer\n"
        "try:\n"
        "    import mandala_computer.openai_agents\n"
        "except ImportError as e:\n"
        "    print('refused:', e)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    ).stdout
    assert "refused: mandala_computer.openai_agents needs the openai-agents package" in out
    assert "pip install 'mandala-computer[openai-agents]'" in out


def test_importing_the_package_does_not_import_the_agents_sdk() -> None:
    script = "import sys, mandala_computer\nprint('agents' in sys.modules)\n"
    out = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    ).stdout
    assert out.strip() == "False"


async def test_cancelling_a_command_stops_it(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    task = asyncio.ensure_future(session.exec("sleep 30"))
    await asyncio.sleep(0.3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert any(job.killed for job in fake.jobs.values() if "sleep 30" in job.command)
    await session.aclose()


# --- review round 1 -------------------------------------------------------------


async def test_a_noisy_command_still_times_out_and_is_stopped(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    with pytest.raises(ExecTimeoutError):
        await asyncio.wait_for(
            session.exec("while true; do echo noise; done", timeout=0.5), timeout=20
        )
    noisy = [job for job in fake.jobs.values() if "noise" in job.command]
    assert len(noisy) == 1 and noisy[0].killed
    await session.aclose()


async def test_a_long_output_is_read_to_the_end(client: MandalaSandboxClient, root: Path) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    result = await session.exec("seq 1 20000")
    assert result.ok()
    assert result.stdout.decode().split() == [str(n) for n in range(1, 20001)]
    await session.aclose()


async def test_links_in_the_workspace_survive_a_snapshot(
    client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    await session.exec(
        "mkdir -p .venv/bin && printf 'interp' > .venv/bin/python3.12"
        " && ln -s python3.12 .venv/bin/python"
        f" && ln -s {root}/.venv/bin/python3.12 .venv/bin/python3"
        " && printf 'shared' > data.txt && ln data.txt data-link.txt"
    )
    archive = (await session.persist_workspace()).read()
    await session.exec("rm -rf .venv data.txt data-link.txt")
    await session.hydrate_workspace(io.BytesIO(archive))
    assert (root / ".venv" / "bin" / "python").is_symlink()
    assert (root / ".venv" / "bin" / "python").read_bytes() == b"interp"
    # The absolute link inside the workspace comes back relative.
    python3 = root / ".venv" / "bin" / "python3"
    assert python3.is_symlink() and not str(python3.readlink()).startswith("/")
    assert python3.read_bytes() == b"interp"
    # The hard link comes back as a file with the same bytes.
    assert (root / "data-link.txt").read_bytes() == b"shared"
    assert not (root / "data-link.txt").is_symlink()
    await session.aclose()


async def test_an_unrestorable_snapshot_fails_and_the_computer_is_kept(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=snapshots)
    )
    await session.start()
    await session.exec("ln -s /etc/hosts outside")
    with pytest.raises(WorkspaceArchiveReadError) as caught:
        await session.persist_workspace()
    assert caught.value.context["reason"] == "unrestorable_member"
    assert "outside" in str(caught.value.context["member"])
    # The runner's cleanup persists again, fails again, and shuts down anyway:
    # the computer holding the only copy is stopped, not deleted.
    with pytest.raises(WorkspaceArchiveReadError):
        await session.stop()
    await session.shutdown()
    await client.delete(session)
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")
    assert not list(snapshots.iterdir())


async def test_a_resume_that_fails_after_starting_stops_the_computer(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.aclose()
    assert fake.computers["vm-1"]["status"] == "stopped"
    payload = client.serialize_session_state(session.state)
    fake.fail[("PATCH", "vm-1")] = (500, {"error": "boom"})
    with pytest.raises(WorkspaceStartError):
        await client.resume(client.deserialize_session_state(payload))
    assert len(fake.calls("POST", "/vm-1/start")) == 1
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert len(fake.calls("POST", "/vm-1/stop")) == 2
    fake.fail.clear()


async def test_a_resume_that_fails_on_a_running_computer_leaves_it_running(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    payload = client.serialize_session_state(session.state)
    fake.fail[("POST", "exec")] = (500, {"error": "boom"})
    with pytest.raises(WorkspaceStartError):
        await client.resume(
            client.deserialize_session_state(
                {**payload, "launch_timeout_s": 1}  # type: ignore[dict-item]
            )
        )
    # It was running before the resume touched it, so it is not stopped.
    assert fake.computers["vm-1"]["status"] == "running"
    assert not fake.calls("POST", "/vm-1/stop")
    fake.fail.clear()
    await session.aclose()


# --- review round 2 -------------------------------------------------------------


async def test_a_failing_snapshot_store_keeps_the_computer(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    # The store's directory sits under a regular file, so saving to it fails
    # after the archive itself was made without trouble.
    (tmp_path / "a-file").write_text("not a directory")
    session = await client.create(
        manifest=manifest(root),
        snapshot=LocalSnapshotSpec(base_path=tmp_path / "a-file" / "store"),
    )
    await session.start()
    await session.write(Path("work.txt"), io.BytesIO(b"only copy"))
    with pytest.raises(Exception):  # noqa: B017 - whatever the store raises
        await session.stop()
    await session.shutdown()
    await client.delete(session)
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")


async def test_a_confirmed_snapshot_lets_shutdown_delete(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path), options=DELETE
    )
    await session.start()
    await session.stop()
    await session.shutdown()
    assert fake.computers == {}


async def test_a_snapshot_store_never_reached_keeps_the_computer(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path)
    )
    await session.start()
    await session.shutdown()  # no persist ran
    assert fake.computers["vm-1"]["status"] == "stopped"


async def test_an_absolute_symlink_with_dot_dot_is_refused(
    client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    await session.exec(
        "mkdir -p sub/target && printf d > data && ln -s sub/target alias"
        f" && ln -s {root}/alias/../data tricky"
    )
    with pytest.raises(WorkspaceArchiveReadError) as caught:
        await session.persist_workspace()
    assert caught.value.context["reason"] == "unrestorable_member"
    assert "tricky" in str(caught.value.context["member"])
    await session.exec("rm tricky")
    assert (await session.persist_workspace()).read()
    await session.aclose()


async def test_a_reused_public_url_is_given_the_access_asked_for(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), public_url_access="private"),
    )
    fake.public_urls["vm-1"] = [
        {
            "id": "pu-existing",
            "url": "https://mine.mandala.dev",
            "hostname": "mine.mandala.dev",
            "label": "mine",
            "port": 8080,
            "access": "public",
            "disabled": False,
            "created_at": "2026-10-29T00:00:00.000Z",
            "updated_at": "2026-10-29T00:00:00.000Z",
        }
    ]
    endpoint = await session.resolve_exposed_port(8080)
    assert endpoint.host == "mine.mandala.dev"
    assert fake.public_urls["vm-1"][0]["access"] == "private"
    assert json.loads(fake.calls("PATCH", "/public-urls/pu-existing")[0].content) == {
        "access": "private"
    }
    assert not fake.calls("POST", "/public-urls")
    await session.aclose()


async def test_a_reused_public_url_that_will_not_change_access_is_refused(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), public_url_access="private"),
    )
    fake.public_urls["vm-1"] = [
        {
            "id": "pu-existing",
            "url": "https://mine.mandala.dev",
            "hostname": "mine.mandala.dev",
            "label": "mine",
            "port": 8080,
            "access": "public",
            "disabled": False,
            "created_at": "2026-10-29T00:00:00.000Z",
            "updated_at": "2026-10-29T00:00:00.000Z",
        }
    ]
    fake.fail[("PATCH", "pu-existing")] = (403, {"error": "no", "code": "PUBLIC_URLS_BLOCKED"})
    with pytest.raises(ExposedPortUnavailableError) as caught:
        await session.resolve_exposed_port(8080)
    assert caught.value.context["code"] == "PUBLIC_URLS_BLOCKED"
    fake.fail.clear()
    await session.aclose()


# --- review round 3 -------------------------------------------------------------


async def test_a_resume_after_a_failed_save_keeps_the_newer_disk(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=store), options=DELETE
    )
    await session.start()
    await session.write(Path("notes.txt"), io.BytesIO(b"first"))
    await session.stop()  # saved
    await session.write(Path("notes.txt"), io.BytesIO(b"second, unsaved"))
    store.chmod(0o500)  # the store now refuses writes
    try:
        with pytest.raises(Exception):  # noqa: B017 - whatever the store raises
            await session.stop()
        await session.shutdown()
    finally:
        store.chmod(0o700)
    assert fake.computers["vm-1"]["status"] == "stopped"
    payload = client.serialize_session_state(session.state)

    resumed = await client.resume(client.deserialize_session_state(payload))
    await resumed.start()
    # The older snapshot was not restored over the newer disk.
    assert (await resumed.read(Path("notes.txt"))).read() == b"second, unsaved"
    await resumed.stop()  # saved this time
    await resumed.shutdown()
    assert fake.computers == {}


async def test_a_resume_onto_a_stopped_computer_keeps_a_disk_newer_than_the_snapshot(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        snapshot=LocalSnapshotSpec(base_path=tmp_path),
        options=MandalaSandboxClientOptions(on_shutdown="stop"),
    )
    await session.start()
    await session.write(Path("notes.txt"), io.BytesIO(b"saved"))
    await session.aclose()
    (root / "notes.txt").write_bytes(b"changed behind the session's back")
    payload = client.serialize_session_state(session.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    await resumed.start()
    # Disk wins: the computer still exists, so its disk is the truth.
    assert (await resumed.read(Path("notes.txt"))).read() == (b"changed behind the session's back")
    await resumed.aclose()


# --- review round 4 -------------------------------------------------------------


async def test_a_change_after_a_save_keeps_the_computer_and_the_change(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path), options=DELETE
    )
    await session.start()
    await session.write(Path("notes.txt"), io.BytesIO(b"saved"))
    await session.stop()
    await session.write(Path("notes.txt"), io.BytesIO(b"newer than the snapshot"))
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")

    payload = client.serialize_session_state(session.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    await resumed.start()
    assert (await resumed.read(Path("notes.txt"))).read() == b"newer than the snapshot"
    await resumed.aclose()
    assert fake.computers == {}


async def test_cancelling_during_a_slow_create_deletes_the_computer(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.create_delay = 0.4
    task = asyncio.ensure_future(client.create(manifest=manifest(root)))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(fake.calls("POST", "/computers")) == 1
    assert fake.computers == {}
    assert fake.calls("DELETE", "/vm-1")


async def test_an_unknown_create_outcome_is_sent_again_under_its_key(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.fail_once[("POST", "computers")] = (503, {"error": "try again"})
    session = await client.create(manifest=manifest(root))
    first, second = fake.calls("POST", "/computers")
    assert first.headers["idempotency-key"] == second.headers["idempotency-key"]
    assert list(fake.computers) == [inner(session).computer_id]
    await session.aclose()


async def test_a_start_answering_after_the_cleanup_wait_is_still_stopped(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(manifest=manifest(root))
    await session.start()
    fake.start_delay = 0.6
    task = asyncio.ensure_future(session.exec("sleep 30"))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The cleanup gave up waiting before the start answered; the client's
    # own cleanup still stops the command once it does.
    await sandbox_client._reaper.aclose(5)  # the pending cleanup, alone
    (job,) = [j for j in fake.jobs.values() if "sleep 30" in j.command]
    assert job.killed
    fake.start_delay = 0.0
    await session.aclose()


# --- review round 5 -------------------------------------------------------------

#: Held by PausedSnapshot.persist until released, so a test can act mid-upload.
_UPLOAD_REACHED = asyncio.Event()
_UPLOAD_RELEASE = asyncio.Event()


class PausedSnapshot(LocalSnapshot):
    """A local snapshot store whose save waits partway through its upload."""

    type: Literal["paused_local"] = "paused_local"  # type: ignore[assignment]

    async def persist(self, data: io.IOBase, *, dependencies: Any = None) -> None:
        _UPLOAD_REACHED.set()
        await _UPLOAD_RELEASE.wait()
        await super().persist(data, dependencies=dependencies)


async def test_a_write_during_a_save_still_counts_as_a_change(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    # Made here, on this test's loop.
    global _UPLOAD_REACHED, _UPLOAD_RELEASE
    _UPLOAD_REACHED, _UPLOAD_RELEASE = asyncio.Event(), asyncio.Event()
    session = await client.create(
        manifest=manifest(root),
        snapshot=PausedSnapshot(id="paused", base_path=tmp_path),
    )
    await session.start()
    await session.write(Path("notes.txt"), io.BytesIO(b"in the snapshot"))
    saving = asyncio.ensure_future(session.stop())
    await asyncio.wait_for(_UPLOAD_REACHED.wait(), 10)
    # Another task writes while the save is uploading the older archive.
    await session.write(Path("notes.txt"), io.BytesIO(b"written during the save"))
    _UPLOAD_RELEASE.set()
    await saving
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")

    payload = client.serialize_session_state(session.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    await resumed.start()
    assert (await resumed.read(Path("notes.txt"))).read() == b"written during the save"
    await resumed.aclose()


async def test_a_cancelled_create_whose_answer_was_lost_is_recovered_and_deleted(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.create_delay = 0.3
    fake.lose_create = True
    task = asyncio.ensure_future(client.create(manifest=manifest(root)))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    first, second = fake.calls("POST", "/computers")
    # Sent again under the same key, which answered with the first computer...
    assert first.headers["idempotency-key"] == second.headers["idempotency-key"]
    # ...and that computer was deleted.
    assert fake.computers == {}
    assert len(fake.calls("DELETE", "/vm-1")) == 1


# --- review round 6 -------------------------------------------------------------


async def test_a_failed_restore_never_overwrites_the_snapshot(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=store), options=DELETE
    )
    await session.start()
    await session.write(Path("good.txt"), io.BytesIO(b"the good snapshot"))
    await session.aclose()  # saved, then deleted
    saved = {p.name: p.read_bytes() for p in store.iterdir()}
    assert saved and fake.computers == {}

    payload = client.serialize_session_state(session.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    fake.fail_once[("PUT", "files")] = (500, {"error": "boom"})  # the restore's upload
    with pytest.raises(Exception):  # noqa: B017 - the SDK's start error
        await resumed.start()
    # What the runner's cleanup does next.
    with pytest.raises(WorkspaceArchiveReadError) as caught:
        await resumed.stop()
    assert caught.value.context["reason"] == "workspace_not_ready"
    await resumed.shutdown()
    await client.delete(resumed)
    assert {p.name: p.read_bytes() for p in store.iterdir()} == saved
    # The replacement held nothing, so it was deleted.
    assert "vm-2" not in fake.computers

    # Resumed again, onto another replacement that restores, the save keeps
    # the good workspace.
    payload = client.serialize_session_state(resumed.state)
    again = await client.resume(client.deserialize_session_state(payload))
    await again.start()
    assert (await again.read(Path("good.txt"))).read() == b"the good snapshot"
    await again.aclose()
    assert fake.computers == {}


async def test_a_write_in_flight_when_the_save_captures_is_not_counted_saved(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path)
    )
    await session.start()
    fake.put_delay["late.txt"] = 1.0
    writing = asyncio.ensure_future(session.write(Path("late.txt"), io.BytesIO(b"late")))
    while not fake.calls("PUT", "/files"):
        await asyncio.sleep(0.01)  # the write is under way and has not landed
    await session.stop()  # captures and saves without it
    await writing
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")

    payload = client.serialize_session_state(session.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    await resumed.start()
    assert (await resumed.read(Path("late.txt"))).read() == b"late"
    await resumed.aclose()


# --- disk wins ------------------------------------------------------------------


async def test_a_refresh_failure_raises_and_never_restores_over_writes(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path)
    )
    await session.start()
    await session.write(Path("notes.txt"), io.BytesIO(b"older"))
    await session.stop()  # the snapshot now holds "older"
    await session.write(Path("notes.txt"), io.BytesIO(b"newer"))
    fake.fail_once[("GET", "vm-1")] = (503, {"error": "a blip"})
    with pytest.raises(MandalaError):
        await session.running()
    # What the runner does after a "not running": start again. It must not
    # restore the snapshot over the disk.
    await session.start()
    assert (await session.read(Path("notes.txt"))).read() == b"newer"
    await session.aclose()


# --- review round 8 -------------------------------------------------------------


async def test_overlapping_saves_never_confirm_a_write_still_in_flight(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path)
    )
    await session.start()
    fake.put_delay["late.txt"] = 2.0
    writing = asyncio.ensure_future(session.write(Path("late.txt"), io.BytesIO(b"late")))
    while not fake.calls("PUT", "/files"):
        await asyncio.sleep(0.01)
    # Two saves at once: they run one after the other, each judged on its own.
    await asyncio.gather(session.stop(), session.stop())
    assert not writing.done()
    await writing
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")


async def test_a_lost_command_start_means_no_save_is_trusted(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path)
    )
    await session.start()
    fake.lose_start = True
    with pytest.raises(ExecTransportError) as caught:
        await session.exec("sleep 0.1")
    assert caught.value.retryable is False
    # The session stays usable...
    assert (await session.exec("printf ok")).stdout == b"ok"
    # ...but its saves are not trusted as complete, so shutdown keeps the computer.
    await session.stop()
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")


# --- review round 9 -------------------------------------------------------------


async def test_a_save_before_deferred_cleanup_finishes_does_not_delete(
    fake: FakePlatform, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path)
    )
    await session.start()
    fake.start_delay = 1.0
    task = asyncio.ensure_future(session.exec("sleep 30"))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    fake.start_delay = 0.0
    # The stop of that command is still pending in the client's cleanup.
    await session.stop()
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")
    await sandbox_client.aclose()
    (job,) = [j for j in fake.jobs.values() if "sleep 30" in j.command]
    assert job.killed


async def test_a_command_that_could_not_be_stopped_keeps_the_computer(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path)
    )
    await session.start()
    next_pid = 1000 + len(fake.jobs)
    fake.fail[("DELETE", str(next_pid))] = (500, {"error": "could not stop it"})
    with pytest.raises(ExecTimeoutError):
        await session.exec("sleep 30", timeout=0.3)
    fake.fail.clear()
    await session.stop()
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")


# --- review round 10 ------------------------------------------------------------


async def test_an_uncertain_write_keeps_the_computer(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path)
    )
    await session.start()
    fake.fail_once[("PUT", "files")] = (504, {"error": "gateway timeout"})
    with pytest.raises(WorkspaceArchiveWriteError):
        await session.write(Path("maybe.txt"), io.BytesIO(b"may land later"))
    await session.stop()
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")


async def test_a_cleanly_refused_write_does_not(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path), options=DELETE
    )
    await session.start()
    fake.fail_once[("PUT", "files")] = (403, {"error": "no"})
    with pytest.raises(WorkspaceArchiveWriteError):
        await session.write(Path("refused.txt"), io.BytesIO(b"never"))
    await session.stop()
    await session.shutdown()
    assert fake.computers == {}


async def test_an_archive_too_large_to_restore_is_not_saved(
    fake: FakePlatform,
    client: MandalaSandboxClient,
    root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    monkeypatch.setattr(oa, "_ARCHIVE_LIMIT", 4096)
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=store)
    )
    await session.start()
    await session.write(Path("big.bin"), io.BytesIO(b"x" * 20000))
    with pytest.raises(WorkspaceArchiveReadError) as caught:
        await session.stop()
    assert caught.value.context["reason"] == "archive_too_large"
    assert not list(store.iterdir())
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"


async def test_a_kill_that_does_not_confirm_the_stop_keeps_the_computer(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path)
    )
    await session.start()
    fake.kill_noop.add(1000 + len(fake.jobs))
    with pytest.raises(ExecTimeoutError):
        await session.exec("sleep 30", timeout=0.3)
    await session.stop()
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")


# --- review round 11 ------------------------------------------------------------


async def test_a_public_url_whose_answer_was_lost_is_still_removed(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), on_shutdown="stop"),
    )
    fake.lose_public_url = True
    with pytest.raises(ExposedPortUnavailableError):
        await session.resolve_exposed_port(8080)
    assert len(fake.public_urls["vm-1"]) == 1  # it was made
    await session.aclose()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert fake.public_urls["vm-1"] == []


async def test_hard_links_expanding_past_the_limit_are_refused(
    fake: FakePlatform,
    client: MandalaSandboxClient,
    root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=store)
    )
    await session.start()
    await session.exec(
        "head -c 3000 /dev/zero > data && for n in 1 2 3 4 5; do ln data link$n; done"
    )
    # The tar on the computer fits (one copy of the data, padded to a record);
    # the rewrite, with a copy per hard link, does not.
    monkeypatch.setattr(oa, "_ARCHIVE_LIMIT", 12288)
    with pytest.raises(WorkspaceArchiveReadError) as caught:
        await session.stop()
    assert caught.value.context["reason"] == "archive_too_large"
    # Refused in the rewrite: the archive itself was small enough to fetch.
    assert fake.calls("GET", "/files")
    assert not list(store.iterdir())
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"


# --- review round 12 ------------------------------------------------------------


@pytest.mark.parametrize("with_store", [False, True])
async def test_a_second_start_keeps_an_edited_manifest_file(
    client: MandalaSandboxClient, root: Path, tmp_path: Path, with_store: bool
) -> None:
    from agents.sandbox.entries import File

    snapshot = LocalSnapshotSpec(base_path=tmp_path) if with_store else None
    session = await client.create(
        manifest=manifest(root, entries={"config.txt": File(content=b"from the manifest")}),
        snapshot=snapshot,
    )
    await session.start()
    assert (root / "config.txt").read_bytes() == b"from the manifest"
    if with_store:
        await session.stop()  # a save, which the edit below then outdates
    await session.write(Path("config.txt"), io.BytesIO(b"edited by the agent"))
    # What the runner does after an idle suspend, or a failed health check.
    await session.start()
    assert (root / "config.txt").read_bytes() == b"edited by the agent"
    await session.aclose()


@pytest.mark.parametrize("closing", ["aclose", "async with"])
async def test_a_failed_save_at_close_still_shuts_down(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path, closing: str
) -> None:
    (tmp_path / "a-file").write_text("not a directory")
    session = await client.create(
        manifest=manifest(root),
        snapshot=LocalSnapshotSpec(base_path=tmp_path / "a-file" / "store"),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,)),
    )
    with pytest.raises(Exception) as caught:
        if closing == "aclose":
            await session.start()
            await session.resolve_exposed_port(8080)
            await session.aclose()
        else:
            async with session:
                await session.resolve_exposed_port(8080)
    assert not isinstance(caught.value, ExposedPortUnavailableError)
    # Not deleted (the save failed), but stopped, with its URL removed.
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert fake.public_urls["vm-1"] == []
    assert not fake.calls("DELETE", "/vm-1")
    # And a later shutdown finds it done.
    stops = len(fake.calls("POST", "/vm-1/stop"))
    await session.shutdown()
    assert len(fake.calls("POST", "/vm-1/stop")) == stops


# --- review round 13 ------------------------------------------------------------


async def test_an_uncertain_session_stays_uncertain_across_a_resume(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        snapshot=LocalSnapshotSpec(base_path=tmp_path),
        options=MandalaSandboxClientOptions(on_shutdown="stop"),
    )
    await session.start()
    fake.lose_start = True
    with pytest.raises(ExecTransportError):
        await session.exec("sleep 0.1")
    payload = client.serialize_session_state(session.state)
    assert payload["uncertain"] is True
    await session.aclose()

    # Back onto the same computer: still uncertain, so it is not deleted.
    resumed = await client.resume(client.deserialize_session_state(dict(payload)))
    await resumed.start()
    await resumed.stop()
    resumed.state.on_shutdown = "delete"  # type: ignore[attr-defined]
    await resumed.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")

    # A replacement computer starts clean.
    del fake.computers["vm-1"]
    replaced = await client.resume(client.deserialize_session_state(dict(payload)))
    assert replaced.state.uncertain is False  # type: ignore[attr-defined]
    await replaced.start()
    await replaced.aclose()


async def test_a_change_in_flight_when_state_is_saved_is_uncertain(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    fake.put_delay["slow.txt"] = 0.5
    writing = asyncio.ensure_future(session.write(Path("slow.txt"), io.BytesIO(b"x")))
    while not fake.calls("PUT", "/files"):
        await asyncio.sleep(0.01)
    assert client.serialize_session_state(session.state)["uncertain"] is True
    await writing
    assert client.serialize_session_state(session.state)["uncertain"] is False
    await session.aclose()


async def test_overlapping_resolutions_of_a_port_make_one_url(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), on_shutdown="stop"),
    )
    first, second = await asyncio.gather(
        session.resolve_exposed_port(8080), session.resolve_exposed_port(8080)
    )
    assert first.host == second.host
    assert len(fake.calls("POST", "/public-urls")) == 1
    await session.aclose()
    assert fake.public_urls["vm-1"] == []


# --- review round 14 ------------------------------------------------------------

#: How many saves DestructiveSnapshot has taken.
_DESTRUCTIVE_SAVES = [0]


class DestructiveSnapshot(LocalSnapshot):
    """A store whose second save overwrites the first, then fails."""

    type: Literal["destructive_local"] = "destructive_local"  # type: ignore[assignment]

    async def persist(self, data: io.IOBase, *, dependencies: Any = None) -> None:
        _DESTRUCTIVE_SAVES[0] += 1
        if _DESTRUCTIVE_SAVES[0] == 1:
            await super().persist(data, dependencies=dependencies)
            return
        for old in self.base_path.iterdir():
            old.write_bytes(b"half written")
        raise OSError("the store failed partway through")


async def test_a_failed_save_after_a_good_one_is_not_confirmed(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    _DESTRUCTIVE_SAVES[0] = 0
    session = await client.create(
        manifest=manifest(root),
        snapshot=DestructiveSnapshot(id="destructive", base_path=tmp_path),
    )
    await session.start()
    await session.stop()  # good
    with pytest.raises(OSError):
        await session.stop()  # overwrites the good one, then fails
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")


async def test_a_public_url_made_after_its_request_was_abandoned_is_removed(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), on_shutdown="stop"),
    )
    fake.url_delay = 0.5  # made only when it answers, after the cleanup gave up
    task = asyncio.ensure_future(session.resolve_exposed_port(8080))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Asked again meanwhile: one URL for the port.
    endpoint = await session.resolve_exposed_port(8080)
    await sandbox_client._reaper.aclose(
        5
    )  # the pending cleanup, alone  # the late URL lands, and is removed
    assert len(fake.calls("POST", "/public-urls")) == 2
    assert (
        len([r for r in fake.requests if r.method == "DELETE" and "public-urls" in r.url.path]) == 1
    )
    assert [u["hostname"] for u in fake.public_urls["vm-1"]] == [endpoint.host]
    await session.aclose()
    assert fake.public_urls["vm-1"] == []


# --- the guarded default ---------------------------------------------------------


@pytest.mark.parametrize(
    ("with_store", "saved", "deleted"),
    [
        (True, True, True),  # a store and a confirmed save: deleted
        (True, False, False),  # a store, no confirmed save: stopped
        (False, False, True),  # no store: deleted
    ],
)
async def test_the_default_deletes_only_after_a_confirmed_save(
    fake: FakePlatform,
    client: MandalaSandboxClient,
    root: Path,
    tmp_path: Path,
    with_store: bool,
    saved: bool,
    deleted: bool,
) -> None:
    session = await client.create(
        manifest=manifest(root),
        snapshot=LocalSnapshotSpec(base_path=tmp_path) if with_store else None,
    )
    await session.start()
    await session.write(Path("work.txt"), io.BytesIO(b"done"))
    if saved:
        await session.stop()
    await session.shutdown()
    if deleted:
        assert fake.computers == {}
    else:
        assert fake.computers["vm-1"]["status"] == "stopped"


async def test_a_url_still_being_made_at_shutdown_is_not_left_behind(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), on_shutdown="stop"),
    )
    fake.url_delay = 0.3
    resolving = asyncio.ensure_future(session.resolve_exposed_port(8080))
    await asyncio.sleep(0.05)
    await session.aclose()  # overlaps the slow create
    # It landed while the session was closing, so it removed its own URL.
    with pytest.raises(ExposedPortUnavailableError):
        await resolving
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert fake.public_urls["vm-1"] == []
    with pytest.raises(ExposedPortUnavailableError) as caught:
        await session.resolve_exposed_port(8080)
    assert caught.value.context["detail"] == "session_shutting_down"


# --- review round 16 ------------------------------------------------------------


async def test_an_abandoned_url_create_whose_late_answer_is_lost_is_swept(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), on_shutdown="stop"),
    )
    fake.url_delay = 0.4  # made after the cleanup gave up waiting...
    fake.lose_public_url = True  # ...and its answer lost
    task = asyncio.ensure_future(session.resolve_exposed_port(8080))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await session.aclose()  # shut down before the create settles
    await sandbox_client.aclose()  # the client's cleanup finds it and removes it
    assert fake.public_urls["vm-1"] == []
    assert session.state.public_url_ids == {}  # type: ignore[attr-defined]
    assert fake.computers["vm-1"]["status"] == "stopped"


# --- review round 17 ------------------------------------------------------------


async def test_a_half_restored_computer_that_survived_is_restored_again(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=store), options=DELETE
    )
    await session.start()
    await session.write(Path("good.txt"), io.BytesIO(b"the good snapshot"))
    await session.aclose()  # saved, then deleted
    saved = {p.name: p.read_bytes() for p in store.iterdir()}
    payload = client.serialize_session_state(session.state)

    # A replacement whose restore fails, and whose own deletion fails too.
    resumed = await client.resume(client.deserialize_session_state(dict(payload)))
    fake.fail_once[("PUT", "files")] = (500, {"error": "boom"})
    fake.fail[("DELETE", "vm-2")] = (500, {"error": "cannot delete"})
    with pytest.raises(Exception):  # noqa: B017 - the SDK's start error
        await resumed.start()
    fake.fail.clear()
    assert "vm-2" in fake.computers  # it survived (stopped, the delete having failed)
    (root / "partial.txt").write_bytes(b"half restored")
    payload = client.serialize_session_state(resumed.state)
    assert payload["initialized"] is False

    # Retried onto that same computer: restored again, not trusted as it is.
    again = await client.resume(client.deserialize_session_state(dict(payload)))
    assert inner(again).computer_id == "vm-2"
    await again.start()
    assert (await again.read(Path("good.txt"))).read() == b"the good snapshot"
    assert not (root / "partial.txt").exists()
    assert {p.name: p.read_bytes() for p in store.iterdir()} == saved  # untouched so far
    assert again.state.initialized is True  # type: ignore[attr-defined]
    await again.aclose()


# --- review round 18 ------------------------------------------------------------


async def test_a_url_that_lands_after_shutdown_stopped_waiting_is_removed(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), on_shutdown="stop"),
    )
    fake.url_delay = 0.4
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 1.0)  # the cancelled create's own wait
    task = asyncio.ensure_future(session.resolve_exposed_port(8080))
    await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.sleep(0.05)  # its cleanup is now waiting for the answer
    # Shutdown's wait for that port gives up before the answer comes.
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.05)
    await session.aclose()
    with pytest.raises(asyncio.CancelledError):
        await task  # the create answered, after shutdown had cleaned up
    await sandbox_client.aclose()
    assert fake.public_urls["vm-1"] == []
    assert session.state.public_url_ids == {}  # type: ignore[attr-defined]


# --- review round 19 ------------------------------------------------------------


async def test_an_interrupted_chunked_upload_removes_its_staging(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "FILE_SIZE_LIMIT", 4)
    session = await client.create(manifest=manifest(root))
    await session.start()
    fake.fail_chunk_at = 1  # the first 4 MiB chunk lands, the second fails
    with pytest.raises(WorkspaceArchiveWriteError):
        await session.write(Path("big.bin"), io.BytesIO(b"z" * (5 * 1024 * 1024)))
    assert len(fake.calls("PUT", "/files/uploads")) == 2
    assert fake.calls("DELETE", "/files/uploads")
    assert fake.uploads == {}
    await session.aclose()


async def test_a_late_answer_does_not_remove_a_url_a_retry_took(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), on_shutdown="stop"),
    )
    fake.url_delay = 0.5
    fake.url_publish_first = True  # the URL exists at once; its answer is slow
    task = asyncio.ensure_future(session.resolve_exposed_port(8080))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    endpoint = await session.resolve_exposed_port(8080)  # finds it, takes it
    await asyncio.sleep(0.6)  # the late answer arrives
    assert [u["hostname"] for u in fake.public_urls["vm-1"]] == [endpoint.host]
    await session.aclose()
    await sandbox_client.aclose()
    assert fake.public_urls["vm-1"] == []


# --- review round 20 ------------------------------------------------------------


async def test_a_write_during_shutdown_is_refused(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    fake.delete_delay = 0.4
    closing = asyncio.ensure_future(session.shutdown())
    while not fake.calls("DELETE", "/vm-1"):
        await asyncio.sleep(0.01)  # the delete is under way
    with pytest.raises(WorkspaceArchiveWriteError) as caught:
        await session.write(Path("late.txt"), io.BytesIO(b"too late"))
    assert caught.value.context["reason"] == "session_shutting_down"
    with pytest.raises(ExecTransportError):
        await session.exec("true")
    await closing
    assert fake.computers == {}


async def test_shutdown_waits_for_a_write_under_way_and_then_keeps_it(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=tmp_path)
    )
    await session.start()
    await session.stop()  # a confirmed save
    fake.put_delay["late.txt"] = 0.4
    writing = asyncio.ensure_future(session.write(Path("late.txt"), io.BytesIO(b"landed")))
    while not fake.calls("PUT", "/files"):
        await asyncio.sleep(0.01)
    await session.shutdown()  # waits for the write, which outdates the save
    await writing
    assert (root / "late.txt").read_bytes() == b"landed"
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert not fake.calls("DELETE", "/vm-1")


async def test_a_change_that_outlasts_the_drain_wait_keeps_the_computer(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_DRAIN_WAIT", 0.1)
    session = await client.create(manifest=manifest(root))  # no store: would delete
    await session.start()
    fake.put_delay["slow.txt"] = 0.5
    writing = asyncio.ensure_future(session.write(Path("slow.txt"), io.BytesIO(b"x")))
    while not fake.calls("PUT", "/files"):
        await asyncio.sleep(0.01)
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    await writing


# --- review round 21 ------------------------------------------------------------


async def test_a_save_during_a_pending_delete_is_refused(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    _DESTRUCTIVE_SAVES[0] = 0
    store = tmp_path / "store"
    store.mkdir()
    session = await client.create(
        manifest=manifest(root),
        snapshot=DestructiveSnapshot(id="destructive", base_path=store),
    )
    await session.start()
    await session.stop()  # the good, confirmed save
    saved = {p.name: p.read_bytes() for p in store.iterdir()}
    fake.delete_delay = 0.4
    closing = asyncio.ensure_future(session.shutdown())
    while not fake.calls("DELETE", "/vm-1"):
        await asyncio.sleep(0.01)
    with pytest.raises(WorkspaceArchiveReadError) as caught:
        await session.stop()  # would overwrite the snapshot, then fail
    assert caught.value.context["reason"] == "session_shutting_down"
    await closing
    assert _DESTRUCTIVE_SAVES[0] == 1  # the store was never touched again
    assert {p.name: p.read_bytes() for p in store.iterdir()} == saved
    assert fake.computers == {}


async def test_a_cancelled_shutdown_still_finishes_and_later_calls_wait_for_it(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), on_shutdown="stop"),
    )
    await session.start()
    await session.resolve_exposed_port(8080)
    fake.put_delay["slow.txt"] = 0.5
    writing = asyncio.ensure_future(session.write(Path("slow.txt"), io.BytesIO(b"x")))
    while not fake.calls("PUT", "/files"):
        await asyncio.sleep(0.01)
    first = asyncio.ensure_future(session.shutdown())
    await asyncio.sleep(0.1)  # it is waiting for the write
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert fake.computers["vm-1"]["status"] == "running"
    await session.shutdown()  # waits for the same shutdown to finish
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert fake.public_urls["vm-1"] == []
    await writing
    await client.delete(session)  # and so does this
    assert len(fake.calls("POST", "/vm-1/stop")) == 1


# --- review round 22 ------------------------------------------------------------


async def test_a_failed_delete_falls_back_to_removing_urls_and_stopping(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(exposed_ports=(8080,))
    )
    await session.start()
    await session.resolve_exposed_port(8080)
    fake.fail[("DELETE", "vm-1")] = (500, {"error": "cannot delete"})
    await session.aclose()
    fake.fail.clear()
    assert fake.public_urls["vm-1"] == []
    assert fake.calls("POST", "/vm-1/stop")
    assert fake.computers["vm-1"]["status"] == "stopped"


# --- review round 23 ------------------------------------------------------------


async def test_a_chunked_upload_past_the_drain_stops_and_does_not_wake(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "FILE_SIZE_LIMIT", 4)
    monkeypatch.setattr(oa, "_DRAIN_WAIT", 0.1)
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="suspend")
    )
    await session.start()
    fake.chunk_delay = 0.3
    writing = asyncio.ensure_future(
        session.write(Path("big.bin"), io.BytesIO(b"z" * (9 * 1024 * 1024)))  # three chunks
    )
    while not fake.calls("PUT", "/files/uploads"):
        await asyncio.sleep(0.01)
    await session.shutdown()  # the upload outlasts the drain
    with pytest.raises(WorkspaceArchiveWriteError):
        await writing  # it stopped at the next chunk
    fake.chunk_delay = 0.0
    # Stopped rather than suspended, so a late chunk could not have been waking it,
    # and no chunk was sent after shutdown began.
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert len(fake.calls("PUT", "/files/uploads")) == 1
    (cancel,) = fake.calls("DELETE", "/files/uploads")
    assert cancel.url.params.get("no_wake") == "1"
    assert fake.uploads == {}


# --- review round 24 ------------------------------------------------------------


async def test_a_download_overlapping_shutdown_asks_for_no_more_ranges(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_READ_PART", 10)
    monkeypatch.setattr(oa, "_DRAIN_WAIT", 0.1)
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="suspend")
    )
    await session.start()
    await session.write(Path("long.txt"), io.BytesIO(b"x" * 30))  # three ranges
    fake.range_delay = 0.3
    reading = asyncio.ensure_future(session.read(Path("long.txt")))
    while not fake.calls("GET", "/files"):
        await asyncio.sleep(0.01)
    await session.shutdown()  # the download outlasts the drain
    with pytest.raises(WorkspaceArchiveReadError) as caught:
        await reading
    assert caught.value.context["reason"] == "session_shutting_down"
    fake.range_delay = 0.0
    assert len(fake.calls("GET", "/files")) == 1  # no range after shutdown
    assert fake.computers["vm-1"]["status"] == "stopped"
    # And nothing new reaches it now.
    with pytest.raises(WorkspaceArchiveReadError):
        await session.read(Path("long.txt"))
    with pytest.raises(WorkspaceArchiveReadError):
        await session.read_bounded(Path("long.txt"), max_bytes=5)


async def test_a_command_being_read_at_shutdown_reads_no_further(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_DRAIN_WAIT", 0.1)
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="suspend")
    )
    await session.start()
    running = asyncio.ensure_future(session.exec("sleep 2"))
    while not fake.calls("GET", "/output"):
        await asyncio.sleep(0.01)
    await session.shutdown()
    with pytest.raises(ExecTransportError):
        await running
    reads = len(fake.calls("GET", "/output")) + len(fake.calls("GET", "/executions"))
    await asyncio.sleep(0.3)
    assert len(fake.calls("GET", "/output")) + len(fake.calls("GET", "/executions")) == reads
    # The read stops at once, so the drain completes and the suspend goes ahead.
    assert fake.computers["vm-1"]["status"] == "suspended"


# --- review round 25 ------------------------------------------------------------


async def test_cancelling_during_session_entry_leaves_no_running_computer(
    fake: FakePlatform, root: Path
) -> None:
    async with MandalaSandboxClient(fake.client()) as sandbox_client:
        session = await sandbox_client.create(manifest=manifest(root))
        fake.start_delay = 0.5  # workspace setup is slow

        async def enter() -> None:
            async with session:
                await asyncio.sleep(10)

        task = asyncio.ensure_future(enter())
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        fake.start_delay = 0.0
    assert fake.computers == {}  # a new computer that never finished starting


async def test_a_resumed_computer_cancelled_during_entry_is_stopped(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    await session.aclose()
    payload = client.serialize_session_state(session.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    fake.start_delay = 0.5
    task = asyncio.ensure_future(resumed.start())
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    fake.start_delay = 0.0
    assert fake.computers["vm-1"]["status"] == "stopped"  # kept, not running


async def test_a_session_never_closed_is_shut_down_by_the_client(
    fake: FakePlatform, root: Path
) -> None:
    async with MandalaSandboxClient(fake.client()) as sandbox_client:
        session = await sandbox_client.create(
            manifest=manifest(root),
            options=MandalaSandboxClientOptions(on_shutdown="stop", exposed_ports=(8080,)),
        )
        await session.start()
        await session.resolve_exposed_port(8080)
        # ...and the caller forgets to close it.
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert fake.public_urls["vm-1"] == []


# --- review round 26 ------------------------------------------------------------


async def test_client_close_stops_the_computer_before_slow_url_cleanup(
    fake: FakePlatform,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(oa, "_CLOSE_WAIT", 0.3)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(on_shutdown="stop", exposed_ports=(8080,)),
    )
    await session.start()
    await session.resolve_exposed_port(8080)
    fake.url_delete_delay = 2.0  # slower than the close budget
    await sandbox_client.aclose()
    # The computer was stopped first, before the budget ran out...
    assert fake.computers["vm-1"]["status"] == "stopped"
    # ...and the shutdown still removing URLs was not left running.
    task = inner(session)._shutdown_task
    assert task is not None and task.done()
    assert "vm-1" in caplog.text


# --- review round 27 ------------------------------------------------------------


async def test_a_start_landing_after_a_cancelled_resume_is_stopped_again(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    await session.aclose()
    payload = sandbox_client.serialize_session_state(session.state)

    fake.power_on_delay = 0.5  # takes effect after the cleanup's first stop
    task = asyncio.ensure_future(
        sandbox_client.resume(sandbox_client.deserialize_session_state(payload))
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.computers["vm-1"]["status"] == "stopped"  # the first stop
    await asyncio.sleep(0.6)  # the start lands, and is stopped again
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert len(fake.calls("POST", "/vm-1/stop")) >= 3  # close, cleanup, after the start
    await sandbox_client.aclose()
    assert fake.computers["vm-1"]["status"] == "stopped"


# --- review round 28 ------------------------------------------------------------


async def test_a_resume_overlapping_client_close_leaves_nothing_running(
    fake: FakePlatform, root: Path
) -> None:
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    await session.aclose()
    payload = sandbox_client.serialize_session_state(session.state)
    fake.power_on_delay = 0.4
    resuming = asyncio.ensure_future(
        sandbox_client.resume(sandbox_client.deserialize_session_state(payload))
    )
    await asyncio.sleep(0.05)  # the start is in flight
    await sandbox_client.aclose()
    with pytest.raises(WorkspaceStartError) as caught:
        await resuming
    assert caught.value.context["reason"] == "client_closing"
    assert fake.computers["vm-1"]["status"] == "stopped"
    with pytest.raises(WorkspaceStartError):
        await sandbox_client.resume(sandbox_client.deserialize_session_state(payload))


async def test_a_create_overlapping_client_close_is_deleted(fake: FakePlatform, root: Path) -> None:
    sandbox_client = MandalaSandboxClient(fake.client())
    fake.create_delay = 0.3
    creating = asyncio.ensure_future(sandbox_client.create(manifest=manifest(root)))
    await asyncio.sleep(0.05)
    await sandbox_client.aclose()
    with pytest.raises(WorkspaceStartError):
        await creating
    assert fake.computers == {}
    with pytest.raises(WorkspaceStartError):
        await sandbox_client.create(manifest=manifest(root))


# --- review round 29 ------------------------------------------------------------


async def test_a_command_start_landing_after_a_suspend_shutdown_leaves_it_stopped(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="suspend")
    )
    await session.start()
    fake.start_late_effect = 0.5
    running = asyncio.ensure_future(session.exec("sleep 30"))
    await asyncio.sleep(0.05)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running  # its start is now the client's to finish
    await session.shutdown()
    # Something may still reach it, so it was stopped rather than suspended.
    assert fake.computers["vm-1"]["status"] == "stopped"
    await asyncio.sleep(0.6)  # the start lands, waking it; the cleanup stops it again
    await sandbox_client._reaper.aclose(5)
    assert fake.computers["vm-1"]["status"] == "stopped"
    (job,) = [j for j in fake.jobs.values() if "sleep 30" in j.command]
    assert job.killed
    await sandbox_client.aclose()


# --- review round 30 ------------------------------------------------------------


async def test_a_start_landing_while_urls_are_still_coming_down_is_stopped_again(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(on_shutdown="suspend", exposed_ports=(8080,)),
    )
    await session.start()
    await session.resolve_exposed_port(8080)
    fake.start_late_effect = 0.4
    running = asyncio.ensure_future(session.exec("sleep 30"))
    await asyncio.sleep(0.05)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    fake.url_delete_delay = 1.0  # URL removal outlasts the late start
    closing = asyncio.ensure_future(session.shutdown())
    await asyncio.sleep(0.6)  # stopped, then woken by the start, URLs still pending
    assert not closing.done()
    await sandbox_client._reaper.aclose(5)
    await closing
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert len(fake.calls("POST", "/vm-1/stop")) >= 2
    await sandbox_client.aclose()


# --- review round 31 ------------------------------------------------------------


async def test_a_command_start_outlasting_the_drain_is_killed_and_stopped_again(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_DRAIN_WAIT", 0.1)
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="suspend")
    )
    await session.start()
    fake.start_late_effect = 0.5  # lands after shutdown has stopped the computer
    running = asyncio.ensure_future(session.exec("sleep 30"))
    await asyncio.sleep(0.05)
    await session.shutdown()  # the drain gives up; it stops the computer
    assert fake.computers["vm-1"]["status"] == "stopped"
    with pytest.raises(ExecTransportError):
        await running  # the start lands, waking the computer
    (job,) = [j for j in fake.jobs.values() if "sleep 30" in j.command]
    assert job.killed
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert len(fake.calls("POST", "/vm-1/stop")) >= 2


# --- review round 32 ------------------------------------------------------------


async def test_late_work_after_a_delete_that_fell_back_to_stop_is_stopped_again(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(manifest=manifest(root))  # delete by default
    await session.start()
    fake.start_late_effect = 0.5
    running = asyncio.ensure_future(session.exec("sleep 30"))
    await asyncio.sleep(0.05)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running  # its start is the client's to finish
    fake.fail[("DELETE", "vm-1")] = (500, {"error": "cannot delete"})
    await session.shutdown()  # the delete fails; it is stopped instead
    fake.fail.clear()
    assert fake.computers["vm-1"]["status"] == "stopped"
    await asyncio.sleep(0.6)  # the start lands and wakes it
    await sandbox_client._reaper.aclose(5)
    (job,) = [j for j in fake.jobs.values() if "sleep 30" in j.command]
    assert job.killed
    assert fake.computers["vm-1"]["status"] == "stopped"
    await sandbox_client.aclose()


# --- review round 33 ------------------------------------------------------------


async def test_work_landing_while_the_stop_is_in_flight_is_stopped_again(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    fake.start_late_effect = 0.3
    running = asyncio.ensure_future(session.exec("sleep 30"))
    await asyncio.sleep(0.05)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    # The stop takes effect at once, but its read back is slow: the start
    # lands, waking the computer, while the stop call is still in flight.
    fake.slow_refresh_after_stop = 0.6
    await session.shutdown()
    await sandbox_client._reaper.aclose(5)
    assert fake.computers["vm-1"]["status"] == "stopped"
    (job,) = [j for j in fake.jobs.values() if "sleep 30" in j.command]
    assert job.killed
    await sandbox_client.aclose()


async def test_a_cancelled_start_on_a_kept_computer_is_tracked_like_a_shutdown(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    await session.aclose()
    payload = sandbox_client.serialize_session_state(session.state)
    resumed = await sandbox_client.resume(sandbox_client.deserialize_session_state(payload))
    fake.start_late_effect = 0.5  # the start's first command lands late
    starting = asyncio.ensure_future(resumed.start())
    await asyncio.sleep(0.05)
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting
    assert fake.computers["vm-1"]["status"] == "stopped"  # the first stop
    await asyncio.sleep(0.6)  # the command lands, waking it
    await sandbox_client._reaper.aclose(5)
    assert fake.computers["vm-1"]["status"] == "stopped"
    await sandbox_client.aclose()


# --- review round 34 ------------------------------------------------------------


async def test_a_failed_status_read_does_not_skip_the_stop(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    fake.fail_once[("GET", "vm-1")] = (503, {"error": "a blip"})
    await session.shutdown()
    assert fake.calls("POST", "/vm-1/stop")
    assert fake.computers["vm-1"]["status"] == "stopped"


async def test_someone_elses_url_on_the_same_port_is_never_taken_or_removed(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), on_shutdown="stop"),
    )
    fake.lose_public_url = True  # ours is made, its answer lost...
    fake.foreign_url = True  # ...as another caller makes one on the same port
    with pytest.raises(ExposedPortUnavailableError):
        await session.resolve_exposed_port(8080)
    owned = inner(session).state.public_url_ids[8080]
    assert len(owned) == 1 and not owned[0].endswith("-foreign")
    await session.aclose()
    assert [u["label"] for u in fake.public_urls["vm-1"]] == ["someone-else"]


# --- review round 35 ------------------------------------------------------------


async def test_a_failed_start_that_was_admitted_anyway_is_stopped_when_it_lands(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    await session.aclose()
    assert fake.computers["vm-1"]["running_ram_mb"] == 0
    payload = client.serialize_session_state(session.state)
    fake.admitted_start_fails = 0.4  # the request fails; the start lands later
    with pytest.raises(WorkspaceStartError):
        await client.resume(client.deserialize_session_state(payload))
    # The resume watched the admitted start take effect, then stopped it.
    record = fake.computers["vm-1"]
    assert "admitting" not in record  # it did land
    assert record["status"] == "stopped" and record["running_ram_mb"] == 0
    await asyncio.sleep(0.3)
    assert fake.computers["vm-1"]["status"] == "stopped"


# --- review round 36 ------------------------------------------------------------


async def test_an_accepted_stop_whose_read_back_failed_still_guards_late_work(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    fake.start_late_effect = 0.5
    running = asyncio.ensure_future(session.exec("sleep 30"))
    await asyncio.sleep(0.05)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    fake.fail_refresh_after_stop = True  # the stop lands; reading it back fails
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    await asyncio.sleep(0.6)  # the start lands after shutdown returned
    await sandbox_client._reaper.aclose(5)
    (job,) = [j for j in fake.jobs.values() if "sleep 30" in j.command]
    assert job.killed
    assert fake.computers["vm-1"]["status"] == "stopped"
    await sandbox_client.aclose()


# --- review round 37 ------------------------------------------------------------


async def test_an_unreported_memory_hold_is_never_taken_for_settled(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.2)
    monkeypatch.setattr(oa, "_ADMITTED_WATCH", 1.0)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    await session.aclose()
    payload = sandbox_client.serialize_session_state(session.state)
    fake.omit_ram = True  # reads no longer say whether a start is admitted
    fake.admitted_start_fails = 0.5  # lands after the resume's own watch ends
    with pytest.raises(WorkspaceStartError):
        await sandbox_client.resume(sandbox_client.deserialize_session_state(payload))
    await sandbox_client.aclose()  # the background watch sees it land, and stops it
    record = fake.computers["vm-1"]
    assert "admitting" not in record  # it did land
    assert record["status"] == "stopped"


# --- review round 38 ------------------------------------------------------------


async def test_a_resume_over_its_launch_budget_raises_and_stops_the_computer(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    await session.aclose()
    payload = client.serialize_session_state(session.state)
    payload["launch_timeout_s"] = 0.01
    fake.power_on_delay = 0.15  # longer than the whole budget
    with pytest.raises(WorkspaceStartError) as caught:
        await client.resume(client.deserialize_session_state(payload))
    assert caught.value.context["reason"] == "timeout"
    await asyncio.sleep(0.3)  # the start lands, and is stopped again
    await client._reaper.aclose(5)
    assert fake.computers["vm-1"]["status"] == "stopped"


async def test_a_create_over_its_launch_budget_raises_and_deletes_the_computer(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.create_delay = 0.15
    with pytest.raises(WorkspaceStartError) as caught:
        await client.create(
            manifest=manifest(root), options=MandalaSandboxClientOptions(launch_timeout_s=0.01)
        )
    assert caught.value.context["reason"] == "timeout"
    assert fake.computers == {}


@pytest.mark.parametrize("suffix", ["/", "/."])
async def test_absolute_links_with_a_directory_suffix_are_refused(
    client: MandalaSandboxClient, root: Path, suffix: str
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    await session.exec(f"printf x > file && ln -s {root}/file{suffix} dirlink")
    with pytest.raises(WorkspaceArchiveReadError) as caught:
        await session.persist_workspace()
    assert caught.value.context["reason"] == "unrestorable_member"
    await session.aclose()


# --- review round 39 ------------------------------------------------------------


async def test_a_computer_whose_end_time_passed_while_building_is_not_started(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.create_status = "building"
    fake.end_time_in_build = True
    with pytest.raises(WorkspaceStartError) as caught:
        await client.create(manifest=manifest(root))  # 24-hour end time by default
    assert caught.value.context["reason"] == "end_time_passed"
    assert not fake.calls("POST", "/vm-1/start")
    assert fake.computers == {}


async def test_a_computer_created_without_an_end_time_is_started_from_stopped(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    fake.create_status = "stopped"
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(ends_in_hours=None)
    )
    assert fake.calls("POST", "/vm-1/start")
    await session.aclose()


# --- review round 40 ------------------------------------------------------------


async def test_a_failed_entry_after_resume_started_the_computer_stops_it(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    await session.aclose()
    payload = client.serialize_session_state(session.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    assert fake.computers["vm-1"]["status"] == "running"  # the resume started it
    fake.fail[("POST", "exec")] = (500, {"error": "boom"})  # workspace setup fails
    with pytest.raises(Exception):  # noqa: B017 - the SDK's start error
        async with resumed:
            pass
    fake.fail.clear()
    assert fake.computers["vm-1"]["status"] == "stopped"


async def test_a_failed_entry_leaves_a_computer_that_was_already_running(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    payload = client.serialize_session_state(session.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    fake.fail[("POST", "exec")] = (500, {"error": "boom"})
    with pytest.raises(Exception):  # noqa: B017 - the SDK's start error
        await resumed.start()
    fake.fail.clear()
    assert fake.computers["vm-1"]["status"] == "running"
    await session.aclose()


async def test_a_lost_url_is_found_by_its_label_even_after_a_resume(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), on_shutdown="stop"),
    )
    fake.lose_public_url = True  # made, its answer lost...
    fake.unlistable_after_loss = True  # ...and the listing to recover it fails
    with pytest.raises(ExposedPortUnavailableError):
        await session.resolve_exposed_port(8080)
    assert inner(session).state.public_url_ids == {}  # ownership not established
    payload = client.serialize_session_state(session.state)
    payload = json.loads(json.dumps(payload))  # as it would be stored
    (label,) = payload["public_url_labels"]["8080"]
    assert fake.public_urls["vm-1"][0]["label"] == label

    resumed = await client.resume(client.deserialize_session_state(payload))
    await resumed.aclose()  # a healthy shutdown finds it by its label
    assert fake.public_urls["vm-1"] == []
    assert resumed.state.public_url_labels == {}  # type: ignore[attr-defined]


# --- review round 41 ------------------------------------------------------------


async def _stopped_session_payload(client: MandalaSandboxClient, root: Path) -> dict[str, object]:
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    await session.aclose()
    return client.serialize_session_state(session.state)


async def test_cancelling_a_resume_during_url_reconciliation_rolls_it_back(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    payload = await _stopped_session_payload(client, root)
    payload["public_url_labels"] = {8080: ["agents-earlier-8080-abcdef"]}
    fake.list_delay = 0.5  # the reconciliation listing is slow
    resuming = asyncio.ensure_future(client.resume(client.deserialize_session_state(payload)))
    while not fake.calls("GET", "/public-urls"):
        await asyncio.sleep(0.01)
    resuming.cancel()
    with pytest.raises(asyncio.CancelledError):
        await resuming
    assert fake.computers["vm-1"]["status"] == "stopped"


async def test_an_end_time_renewal_past_the_budget_times_out_and_rolls_back(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    payload = await _stopped_session_payload(client, root)
    payload["launch_timeout_s"] = 0.3
    fake.patch_delay = 0.6  # the end time is renewed after the budget
    with pytest.raises(WorkspaceStartError) as caught:
        await client.resume(client.deserialize_session_state(payload))
    assert caught.value.context["reason"] == "timeout"
    assert fake.computers["vm-1"]["status"] == "stopped"


# --- review round 42 ------------------------------------------------------------


async def test_a_create_still_in_progress_past_the_budget_is_deleted_at_client_close(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)  # the caller does not wait it out
    sandbox_client = MandalaSandboxClient(fake.client())
    fake.lose_create = True  # the first answer is lost...
    fake.create_in_progress_for = 0.8  # ...and the resend says "in progress" for a while
    with pytest.raises(WorkspaceStartError) as caught:
        await sandbox_client.create(
            manifest=manifest(root), options=MandalaSandboxClientOptions(launch_timeout_s=0.3)
        )
    assert caught.value.context["reason"] == "timeout"
    assert "vm-1" in fake.computers  # it exists, and nothing has it yet
    await sandbox_client.aclose()  # the background create finishes, and deletes it
    assert fake.computers == {}
    statuses = [r for r in fake.calls("POST", "/computers")]
    assert len({r.headers["idempotency-key"] for r in statuses}) == 1


# --- review round 43 ------------------------------------------------------------


async def test_a_lost_command_start_makes_a_suspend_shutdown_stop(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="suspend")
    )
    await session.start()
    fake.lose_start = True  # a 504: the command may still take effect
    with pytest.raises(ExecTransportError):
        await session.exec("sleep 0.1")
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"


async def test_an_inherited_uncertainty_makes_a_suspend_shutdown_stop(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="suspend")
    )
    await session.start()
    payload = client.serialize_session_state(session.state)
    payload["uncertain"] = True
    resumed = await client.resume(client.deserialize_session_state(payload))
    await resumed.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"
    await session.aclose()


# --- review round 44 ------------------------------------------------------------


async def test_snapshot_exclusions_are_paths_not_patterns(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    session = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=store), options=DELETE
    )
    await session.start()
    await session.write(Path("cache[1]/scratch"), io.BytesIO(b"ephemeral"))
    await session.write(Path("cache1/kept"), io.BytesIO(b"durable"))
    session.register_persist_workspace_skip_path("cache[1]")
    await session.aclose()  # saved, then deleted
    assert fake.computers == {}

    payload = client.serialize_session_state(session.state)
    rebuilt = await client.resume(client.deserialize_session_state(payload))
    await rebuilt.start()
    assert (await rebuilt.read(Path("cache1/kept"))).read() == b"durable"
    assert not (root / "cache[1]").exists()
    await rebuilt.aclose()


# --- review round 45 ------------------------------------------------------------


async def test_an_export_overlapping_a_suspend_shutdown_asks_for_no_more_ranges(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_READ_PART", 1024)  # many ranges
    monkeypatch.setattr(oa, "_DRAIN_WAIT", 0.1)
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="suspend")
    )
    await session.start()
    await session.write(Path("data.bin"), io.BytesIO(b"d" * 8000))
    fake.range_delay = 0.2
    exporting = asyncio.ensure_future(session.persist_workspace())
    while not fake.calls("GET", "/files"):
        await asyncio.sleep(0.01)
    await session.shutdown()
    with pytest.raises(WorkspaceArchiveReadError):
        await exporting
    asked = len(fake.calls("GET", "/files"))
    await asyncio.sleep(0.5)
    fake.range_delay = 0.0
    assert len(fake.calls("GET", "/files")) == asked  # nothing after closing
    assert fake.computers["vm-1"]["status"] == "stopped"


async def test_a_cancelled_read_makes_a_suspend_shutdown_stop(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="suspend")
    )
    await session.start()
    await session.write(Path("note.txt"), io.BytesIO(b"x" * 100))
    fake.range_delay = 0.4
    reading = asyncio.ensure_future(session.read(Path("note.txt")))
    while not fake.calls("GET", "/files"):
        await asyncio.sleep(0.01)
    reading.cancel()  # its request is out, and may still be served
    with pytest.raises(asyncio.CancelledError):
        await reading
    fake.range_delay = 0.0
    await session.shutdown()
    assert fake.computers["vm-1"]["status"] == "stopped"


# --- review round 46 ------------------------------------------------------------


async def _resumable_with_a_url(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> dict[str, object]:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,), on_shutdown="stop"),
    )
    await session.start()
    fake.lose_public_url = True  # made, answer lost...
    fake.unlistable_after_loss = True  # ...and not recovered: only its label knows it
    with pytest.raises(ExposedPortUnavailableError):
        await session.resolve_exposed_port(8080)
    payload = client.serialize_session_state(session.state)
    # Put down without its own shutdown, so the URL is still up.
    fake.computers["vm-1"]["status"] = "stopped"
    fake.computers["vm-1"]["running_ram_mb"] = 0
    inner(session)._live.discard(inner(session))
    assert len(fake.public_urls["vm-1"]) == 1
    return payload


async def test_a_resume_rolled_back_after_a_failed_start_removes_owned_urls(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    payload = await _resumable_with_a_url(fake, client, root)
    resumed = await client.resume(client.deserialize_session_state(payload))
    fake.fail[("POST", "exec")] = (500, {"error": "boom"})
    with pytest.raises(Exception):  # noqa: B017 - the SDK's start error
        await resumed.start()
    fake.fail.clear()
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert fake.public_urls["vm-1"] == []


async def test_a_resume_rolled_back_during_readiness_removes_owned_urls(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    payload = await _resumable_with_a_url(fake, client, root)
    payload["launch_timeout_s"] = 0.3
    fake.patch_delay = 0.6  # the end-time renewal outlasts the budget
    with pytest.raises(WorkspaceStartError):
        await client.resume(client.deserialize_session_state(payload))
    assert fake.computers["vm-1"]["status"] == "stopped"
    assert fake.public_urls["vm-1"] == []
    await client.aclose()
    assert fake.public_urls["vm-1"] == []


# --- review round 47 ------------------------------------------------------------


async def test_client_close_during_a_stalled_save_still_stops_and_removes_urls(
    fake: FakePlatform, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_DRAIN_WAIT", 0.2)
    global _UPLOAD_REACHED, _UPLOAD_RELEASE
    _UPLOAD_REACHED, _UPLOAD_RELEASE = asyncio.Event(), asyncio.Event()
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root),
        snapshot=PausedSnapshot(id="paused", base_path=tmp_path),
        options=MandalaSandboxClientOptions(exposed_ports=(8080,)),
    )
    await session.start()
    await session.resolve_exposed_port(8080)
    saving = asyncio.ensure_future(session.stop())
    await asyncio.wait_for(_UPLOAD_REACHED.wait(), 10)  # the upload stalls here
    await sandbox_client.aclose()
    assert fake.computers["vm-1"]["status"] == "stopped"  # not deleted, not running
    assert fake.public_urls["vm-1"] == []
    _UPLOAD_RELEASE.set()
    await saving  # finishing late changes nothing
    assert fake.computers["vm-1"]["status"] == "stopped"


async def test_late_cleanup_leaves_alone_a_computer_a_new_session_has_taken(
    fake: FakePlatform, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_ANSWER_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await session.start()
    fake.start_late_effect = 0.6
    running = asyncio.ensure_future(session.exec("sleep 30"))
    await asyncio.sleep(0.05)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running  # its start is the client's to finish
    await session.shutdown()
    payload = sandbox_client.serialize_session_state(session.state)
    resumed = await sandbox_client.resume(sandbox_client.deserialize_session_state(payload))
    await resumed.start()  # a new session runs the computer now
    await asyncio.sleep(0.7)  # the old command start lands
    await sandbox_client._reaper.aclose(5)
    (job,) = [j for j in fake.jobs.values() if "sleep 30" in j.command]
    assert job.killed  # the old run's command is still killed...
    assert fake.computers["vm-1"]["status"] == "running"  # ...but not the new run's computer
    await resumed.aclose()
    await sandbox_client.aclose()


# --- review round 48 ------------------------------------------------------------


async def test_a_save_command_outlasting_shutdown_is_followed_up(
    fake: FakePlatform, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oa, "_DRAIN_WAIT", 0.1)
    sandbox_client = MandalaSandboxClient(fake.client())
    session = await sandbox_client.create(
        manifest=manifest(root),
        snapshot=LocalSnapshotSpec(base_path=tmp_path),
        options=MandalaSandboxClientOptions(on_shutdown="suspend"),
    )
    await session.start()
    fake.start_late_effect = 0.5  # the save's first command lands late, waking it
    saving = asyncio.ensure_future(session.stop())
    await asyncio.sleep(0.05)
    await session.shutdown()  # gives up waiting on the save; stops the computer
    assert fake.computers["vm-1"]["status"] == "stopped"
    with pytest.raises(Exception):  # noqa: B017 - the save fails, the session closing
        await saving
    await sandbox_client.aclose()
    assert fake.computers["vm-1"]["status"] == "stopped"


async def test_a_resume_waits_for_the_previous_shutdown_to_finish(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(root),
        options=MandalaSandboxClientOptions(on_shutdown="stop", exposed_ports=(8080,)),
    )
    await session.start()
    await session.resolve_exposed_port(8080)
    payload = client.serialize_session_state(session.state)
    fake.url_delete_delay = 0.5  # the old shutdown is still removing URLs...
    closing = asyncio.ensure_future(session.shutdown())
    while fake.computers["vm-1"]["status"] != "stopped":
        await asyncio.sleep(0.01)
    resumed = await client.resume(client.deserialize_session_state(payload))  # ...meanwhile
    assert closing.done()  # it waited for that shutdown
    await asyncio.sleep(0.3)
    assert fake.computers["vm-1"]["status"] == "running"
    await resumed.aclose()


# --- injected sessions ----------------------------------------------------------


async def _run_injected_command(
    session: Any, command: str, *, capabilities: list[Capability] | None = None
) -> str:
    model = ScriptedModel(
        [
            [function_call("exec_command", {"cmd": command}, call_id="injected-command")],
            [assistant_message("done")],
        ]
    )
    result = await Runner.run(
        SandboxAgent(name="injected", model=model, capabilities=[Shell(), *(capabilities or [])]),
        "Run the workspace command.",
        run_config=RunConfig(tracing_disabled=True, sandbox=SandboxRunConfig(session=session)),
    )
    model.assert_complete()
    return "\n".join(
        str(item.output) for item in result.new_items if item.type == "tool_call_output_item"
    )


async def test_a_fresh_injected_session_prepares_its_manifest_and_saves_at_caller_close(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    store = tmp_path / "snapshots"
    store.mkdir()
    session = await client.create(
        manifest=manifest(root, entries={"task.md": File(content=b"from the manifest")}),
        snapshot=LocalSnapshotSpec(base_path=store),
    )
    output = await _run_injected_command(
        session, "pwd; cat task.md; printf 'saved by run' > result.txt"
    )
    assert str(root) in output and "from the manifest" in output
    assert inner(session).state.initialized
    assert (root / "result.txt").read_bytes() == b"saved by run"
    # Injection leaves cleanup to the caller; the run has not saved or closed it.
    assert fake.computers["vm-1"]["status"] == "running"
    assert not list(store.iterdir())
    await session.aclose()
    assert list(store.iterdir())
    assert fake.computers == {}


async def test_an_injected_replacement_session_restores_its_snapshot_before_tools(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path
) -> None:
    store = tmp_path / "snapshots"
    store.mkdir()
    original = await client.create(
        manifest=manifest(root), snapshot=LocalSnapshotSpec(base_path=store)
    )
    await original.start()
    await original.write(Path("kept.txt"), io.BytesIO(b"restored workspace"))
    await original.aclose()
    payload = client.serialize_session_state(original.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    assert inner(resumed).computer_id == "vm-2"
    assert not inner(resumed).state.initialized
    output = await _run_injected_command(resumed, "pwd; cat kept.txt")
    assert str(root) in output and "restored workspace" in output
    assert inner(resumed).state.initialized
    assert fake.computers["vm-2"]["status"] == "running"
    await resumed.aclose()
    assert fake.computers == {}


async def test_an_initialized_injected_session_keeps_its_edited_manifest_file(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path
) -> None:
    session = await client.create(
        manifest=manifest(
            root, entries={"task.md": File(content=b"from the manifest", ephemeral=True)}
        )
    )
    await session.start()
    await session.write(Path("task.md"), io.BytesIO(b"edited before the run"))
    output = await _run_injected_command(session, "pwd; cat task.md")
    assert str(root) in output and "edited before the run" in output
    assert "from the manifest" not in output
    assert (root / "task.md").read_bytes() == b"edited before the run"
    assert fake.computers["vm-1"]["status"] == "running"
    await session.aclose()
    assert fake.computers == {}


@pytest.mark.parametrize("replace_computer", [False, True])
async def test_resumed_injected_skills_require_start_before_manifest_changes(
    fake: FakePlatform,
    client: MandalaSandboxClient,
    root: Path,
    tmp_path: Path,
    replace_computer: bool,
) -> None:
    store = tmp_path / "snapshots"
    store.mkdir()
    original = await client.create(
        manifest=manifest(root, entries={"notes.txt": File(content=b"initial notes")}),
        snapshot=LocalSnapshotSpec(base_path=store),
        options=MandalaSandboxClientOptions(on_shutdown="delete" if replace_computer else "stop"),
    )
    await original.start()
    await original.write(Path("notes.txt"), io.BytesIO(b"edited notes"))
    await original.aclose()
    payload = client.serialize_session_state(original.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    assert inner(resumed).computer_id == ("vm-2" if replace_computer else "vm-1")
    before = resumed.state.manifest.model_copy(deep=True)
    skills = Skills(skills=[Skill(name="review", description="Review notes", content="skill body")])
    with pytest.raises(ConfigurationError, match=r"await session\.start\(\)") as caught:
        await _run_injected_command(resumed, "cat .agents/review/SKILL.md", capabilities=[skills])
    assert caught.value.context["reason"] == "manifest_change_requires_start"
    assert resumed.state.manifest == before  # refusal must not record unapplied entries
    assert not (root / ".agents" / "review" / "SKILL.md").exists()
    assert not inner(resumed)._shut_down

    # Following the error's advice restores/keeps the old workspace first;
    # the SDK's live-session diff then installs the new non-ephemeral skill.
    await resumed.start()
    output = await _run_injected_command(
        resumed, "cat .agents/review/SKILL.md; cat notes.txt", capabilities=[skills]
    )
    assert "skill body" in output and "edited notes" in output
    assert (root / ".agents" / "review" / "SKILL.md").read_text() == "skill body"
    assert fake.computers[inner(resumed).computer_id]["status"] == "running"
    await resumed.aclose()


class _ChangeInjectedRoot(Capability):
    type: Literal["test-change-root"] = "test-change-root"
    new_root: str

    def process_manifest(self, manifest: Manifest) -> Manifest:
        return manifest.model_copy(update={"root": self.new_root})


async def test_an_unstarted_resumed_session_refuses_capability_root_changes(
    client: MandalaSandboxClient, root: Path
) -> None:
    original = await client.create(
        manifest=manifest(root), options=MandalaSandboxClientOptions(on_shutdown="stop")
    )
    await original.start()
    await original.aclose()
    payload = client.serialize_session_state(original.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    changed_root = root.parent / "changed-root"
    capability = _ChangeInjectedRoot(new_root=str(changed_root))
    with pytest.raises(ConfigurationError, match=r"await session\.start\(\)"):
        await _run_injected_command(resumed, "pwd", capabilities=[capability])
    assert resumed.state.manifest.root == str(root)
    assert not changed_root.exists()
    await resumed.start()
    # Explicit startup enables the upstream restrictions too: a live workspace
    # still cannot be redirected by a capability.
    with pytest.raises(ValueError, match=r"manifest.root"):
        await _run_injected_command(resumed, "pwd", capabilities=[capability])
    assert resumed.state.manifest.root == str(root)
    await resumed.aclose()


async def test_a_resumed_injected_session_with_unchanged_manifest_starts_normally(
    client: MandalaSandboxClient, root: Path
) -> None:
    original = await client.create(
        manifest=manifest(root, entries={"notes.txt": File(content=b"initial notes")}),
        options=MandalaSandboxClientOptions(on_shutdown="stop"),
    )
    await original.start()
    await original.write(Path("notes.txt"), io.BytesIO(b"edited notes"))
    await original.aclose()
    payload = client.serialize_session_state(original.state)
    resumed = await client.resume(client.deserialize_session_state(payload))
    output = await _run_injected_command(resumed, "pwd; cat notes.txt")
    assert str(root) in output and "edited notes" in output
    assert inner(resumed)._workspace_ready
    await resumed.aclose()


async def test_an_idle_suspended_session_requires_start_before_new_skills(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await client.create(manifest=manifest(root))
    await session.start()
    await inner(session).computer.suspend()
    assert inner(session)._workspace_ready
    assert fake.computers["vm-1"]["status"] == "suspended"
    before = session.state.manifest.model_copy(deep=True)
    skills = Skills(skills=[Skill(name="review", description="Review notes", content="skill body")])

    # The real platform wakes an idle-suspended computer when a guest command
    # is admitted. The fake normally omits that behavior; model it here to
    # verify that the recommended start() actually sends the waking command.
    execute = fake._exec
    waking_commands: list[str] = []

    def wake_on_exec(request: Any, rest: list[str], record: dict[str, Any]) -> Any:
        if request.method == "POST" and not rest and record["status"] == "suspended":
            waking_commands.append(json.loads(request.content)["command"])
            record.update(status="running", running_ram_mb=1024)
        return execute(request, rest, record)

    monkeypatch.setattr(fake, "_exec", wake_on_exec)
    with pytest.raises(ConfigurationError, match=r"await session\.start\(\)"):
        await _run_injected_command(session, "cat .agents/review/SKILL.md", capabilities=[skills])
    assert session.state.manifest == before
    assert not waking_commands
    assert not (root / ".agents" / "review" / "SKILL.md").exists()

    await session.start()
    assert waking_commands  # even an empty ephemeral manifest issues guest work
    assert await session.running()
    output = await _run_injected_command(
        session, "cat .agents/review/SKILL.md", capabilities=[skills]
    )
    assert "skill body" in output
    assert (root / ".agents" / "review" / "SKILL.md").read_text() == "skill body"
    await session.aclose()


@pytest.mark.parametrize("restorable", [False, True])
async def test_fresh_injected_skills_follow_snapshot_startup_rules(
    fake: FakePlatform, client: MandalaSandboxClient, root: Path, tmp_path: Path, restorable: bool
) -> None:
    store = tmp_path / "snapshots"
    store.mkdir()
    snapshot: LocalSnapshotSpec | LocalSnapshot = LocalSnapshotSpec(base_path=store)
    if restorable:
        original = await client.create(manifest=manifest(root), snapshot=snapshot)
        await original.start()
        await original.write(Path("saved.txt"), io.BytesIO(b"saved workspace"))
        await original.aclose()
        assert isinstance(original.state.snapshot, LocalSnapshot)
        snapshot = original.state.snapshot

    # This is create(), including when it is given an existing snapshot; no
    # resume flag should be needed to distinguish full apply from restoration.
    session = await client.create(manifest=manifest(root), snapshot=snapshot)
    skills = Skills(skills=[Skill(name="review", description="Review notes", content="skill body")])
    if restorable:
        before = session.state.manifest.model_copy(deep=True)
        with pytest.raises(ConfigurationError, match=r"await session\.start\(\)"):
            await _run_injected_command(
                session, "cat .agents/review/SKILL.md", capabilities=[skills]
            )
        assert session.state.manifest == before
        await session.start()
        assert (root / "saved.txt").read_bytes() == b"saved workspace"
    output = await _run_injected_command(
        session, "cat .agents/review/SKILL.md", capabilities=[skills]
    )
    assert "skill body" in output
    assert (root / ".agents" / "review" / "SKILL.md").read_text() == "skill body"
    await session.aclose()
    assert fake.computers == {}
