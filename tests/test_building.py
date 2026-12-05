"""A computer that exists before its disk does.

Cloning — from a snapshot, or from another computer — returns as soon as the
computer record exists, which is minutes before the disk copy finishes. That is
deliberate on the server: the copy used to run under the daemon's map lock, so
one tenant's clone froze every other tenant's reads, and the caller got nothing
back until it was over.

What it means here is that a clone hands back a computer nobody can start yet,
and an SDK that did not know about the state would look like it had returned a
broken machine.
"""

from __future__ import annotations

import httpx
import pytest
import respx

import mandala_computer as mc

BASE = "https://api.test/api/v1"

BUILDING = {
    "id": "vm-new",
    "name": "from-snap",
    "status": "building",
    # A plain clone: nothing is reserved for it, so it will not start itself and
    # the caller is the one who has to (OPL-4629). A memory fork reports the
    # same status with a live reservation and is waited for instead.
    "running_ram_mb": 0,
    "os": "windows",
    "template": "windows",
    "cpu": 4,
    "ram_mb": 8192,
    "disk_gb": 40,
    "created_at": "2026-08-01T00:00:00Z",
    "build": {"started": "2026-08-01T00:00:00Z", "source": "snap-1"},
}
BUILT = {**BUILDING, "status": "stopped", "build": None}
FAILED = {
    **BUILDING,
    "status": "build-failed",
    "build": {**BUILDING["build"], "failed": "no space left on device"},
}


@pytest.fixture
def client() -> mc.Client:
    return mc.Client("gck_test", base_url=BASE)


# --- reading the state ------------------------------------------------------


def test_build_state_reads_off_the_payload() -> None:
    building = mc.Computer(None, BUILDING)  # type: ignore[arg-type]
    assert building.is_building
    assert not building.build_failed
    assert building.build_error == ""

    failed = mc.Computer(None, FAILED)  # type: ignore[arg-type]
    assert failed.build_failed
    assert not failed.is_building
    assert failed.build_error == "no space left on device"

    done = mc.Computer(None, BUILT)  # type: ignore[arg-type]
    assert not done.is_building
    assert not done.build_failed


def test_half_removed_reads_off_the_status() -> None:
    half = {**BUILT, "status": "half-removed"}
    assert mc.Computer(None, half).half_removed  # type: ignore[arg-type]
    assert mc.AsyncComputer(None, half).half_removed  # type: ignore[arg-type]
    for status in ("running", "stopped", "suspended", "building", "build-failed"):
        assert not mc.Computer(None, {**BUILT, "status": status}).half_removed  # type: ignore[arg-type]


def test_an_older_server_that_says_nothing_about_why() -> None:
    """build-failed with no detail must still read as failed, not as fine."""
    c = mc.Computer(None, {**BUILDING, "status": "build-failed", "build": None})  # type: ignore[arg-type]
    assert c.build_failed
    assert c.build_error == ""


# --- what a clone gives you -------------------------------------------------


@respx.mock
def test_cloning_a_snapshot_returns_a_computer_that_is_still_building(
    client: mc.Client,
) -> None:
    respx.post(f"{BASE}/snapshots/snap-1/clone").mock(
        return_value=httpx.Response(201, json=BUILDING)
    )
    computer = client.snapshots.clone("snap-1")
    assert computer.id == "vm-new"
    assert computer.is_building


@respx.mock
def test_wait_until_built_polls_until_the_disk_lands(client: mc.Client) -> None:
    respx.post(f"{BASE}/snapshots/snap-1/clone").mock(
        return_value=httpx.Response(201, json=BUILDING)
    )
    route = respx.get(f"{BASE}/computers/vm-new").mock(
        side_effect=[
            httpx.Response(200, json=BUILDING),
            httpx.Response(200, json=BUILT),
        ]
    )
    computer = client.snapshots.clone("snap-1").wait_until_built(timeout=5, poll=0)
    assert computer.status == "stopped"
    assert not computer.is_building
    assert route.call_count == 2


@respx.mock
def test_wait_until_built_returns_at_once_for_anything_not_building(
    client: mc.Client,
) -> None:
    """Safe to call on any computer, so a caller need not ask first."""
    route = respx.get(f"{BASE}/computers/vm-new").mock(return_value=httpx.Response(200, json=BUILT))
    mc.Computer(client._t, BUILT).wait_until_built(timeout=5, poll=0)
    assert route.call_count == 0


@respx.mock
def test_wait_until_built_raises_with_the_reason(client: mc.Client) -> None:
    respx.get(f"{BASE}/computers/vm-new").mock(
        side_effect=[
            httpx.Response(200, json=BUILDING),
            httpx.Response(200, json=FAILED),
        ]
    )
    with pytest.raises(mc.MandalaError, match="no space left on device"):
        mc.Computer(client._t, BUILDING).wait_until_built(timeout=5, poll=0)


@respx.mock
def test_wait_until_built_times_out_without_claiming_the_build_stopped(
    client: mc.Client,
) -> None:
    respx.get(f"{BASE}/computers/vm-new").mock(return_value=httpx.Response(200, json=BUILDING))
    with pytest.raises(mc.TimeoutError, match="only this wait has"):
        mc.Computer(client._t, BUILDING).wait_until_built(timeout=0, poll=0)


@respx.mock
def test_wait_until_built_clamps_its_last_sleep(
    client: mc.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    respx.get(f"{BASE}/computers/vm-new").mock(httpx.Response(200, json=BUILT))
    now = iter((0.0, 0.75, 0.75))
    sleeps: list[float] = []
    monkeypatch.setattr(mc._computer.time, "monotonic", lambda: next(now))
    monkeypatch.setattr(mc._computer.time, "sleep", sleeps.append)

    mc.Computer(client._t, BUILDING).wait_until_built(timeout=1, poll=5)
    assert sleeps == [0.25]


@respx.mock
def test_wait_until_built_refreshes_after_the_timeout_boundary(
    client: mc.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build that lands during the final sleep must not be reported timed out."""
    route = respx.get(f"{BASE}/computers/vm-new").mock(httpx.Response(200, json=BUILT))
    now = iter((0.0, 0.0, 1.0))
    monkeypatch.setattr(mc._computer.time, "monotonic", lambda: next(now))
    monkeypatch.setattr(mc._computer.time, "sleep", lambda seconds: None)

    computer = mc.Computer(client._t, BUILDING).wait_until_built(timeout=1, poll=5)
    assert computer.status == "stopped" and route.call_count == 1


@respx.mock
def test_wait_until_built_caps_refresh_to_its_remaining_budget(client: mc.Client) -> None:
    route = respx.get(f"{BASE}/computers/vm-new").mock(httpx.Response(200, json=BUILT))
    mc.Computer(client._t, BUILDING).wait_until_built(timeout=2, poll=0)
    assert max(route.calls.last.request.extensions["timeout"].values()) <= 2


@respx.mock
def test_wait_until_running_gives_up_on_a_computer_with_no_disk(
    client: mc.Client,
) -> None:
    """It will never start, and waiting out the full timeout to say so is no help."""
    respx.get(f"{BASE}/computers/vm-new").mock(return_value=httpx.Response(200, json=FAILED))
    with pytest.raises(mc.MandalaError, match="no space left on device"):
        mc.Computer(client._t, FAILED).wait_until_running(timeout=30, poll=0)


@respx.mock
def test_wait_until_running_points_building_computers_at_the_build_wait(
    client: mc.Client,
) -> None:
    respx.get(f"{BASE}/computers/vm-new").mock(httpx.Response(200, json=BUILDING))
    with pytest.raises(mc.MandalaError, match=r"wait_until_built\(\).+start\(\)"):
        mc.Computer(client._t, BUILDING).wait_until_running(timeout=30, poll=0)


def test_wait_for_guest_gives_up_on_a_computer_with_no_disk(client: mc.Client) -> None:
    """A failed clone cannot grow a guest agent by waiting."""
    with pytest.raises(mc.MandalaError, match="no space left on device"):
        mc.Computer(client._t, FAILED).wait_for_guest(timeout=30, poll=0)


@respx.mock
def test_wait_for_guest_discovers_a_build_that_failed_while_waiting(
    client: mc.Client,
) -> None:
    respx.post(f"{BASE}/computers/vm-new/exec").mock(
        httpx.Response(409, json={"error": "still being copied", "reason": "contention"})
    )
    refresh = respx.get(f"{BASE}/computers/vm-new").mock(httpx.Response(200, json=FAILED))
    with pytest.raises(mc.MandalaError, match="no space left on device"):
        mc.Computer(client._t, BUILDING).wait_for_guest(timeout=30, poll=0)
    assert refresh.call_count == 1


# --- the refusal ------------------------------------------------------------


@respx.mock
def test_starting_a_computer_that_is_still_building_raises_conflict(
    client: mc.Client,
) -> None:
    respx.post(f"{BASE}/computers/vm-new/start").mock(
        return_value=httpx.Response(
            409,
            json={
                "error": "this computer's disk is still being copied; "
                "try again once it has finished building"
            },
        )
    )
    with pytest.raises(mc.ConflictError, match="still being copied") as e:
        mc.Computer(client._t, BUILDING).start()
    assert e.value.status == 409


@respx.mock
def test_conflict_is_distinct_from_a_plan_limit_and_a_plain_error(
    client: mc.Client,
) -> None:
    """The two mean opposite things: come back later, versus do not."""
    respx.post(f"{BASE}/computers/vm-1/start").mock(
        return_value=httpx.Response(409, json={"error": "a snapshot is being taken"})
    )
    respx.post(f"{BASE}/computers/vm-2/start").mock(
        return_value=httpx.Response(402, json={"error": "your plan allows 2 computers"})
    )
    with pytest.raises(mc.ConflictError):
        mc.Computer(client._t, {"id": "vm-1"}).start()
    with pytest.raises(mc.PlanLimitError):
        mc.Computer(client._t, {"id": "vm-2"}).start()
    # And a ConflictError is not mistaken for one by an except clause upstream.
    assert not issubclass(mc.ConflictError, mc.PlanLimitError)
    assert issubclass(mc.ConflictError, mc.APIError)


@respx.mock
def test_wait_until_running_waits_for_a_memory_fork_that_resumes_itself(
    client: mc.Client,
) -> None:
    """A memory-snapshot fork reserves its RAM at the START of its disk
    copy and resumes itself at the end of it, reporting `building` throughout.
    So a fork mid-copy is this state with a live reservation, and "call
    wait_until_built(), then start()" named a call the platform was already
    making.
    """
    fork = {**BUILDING, "running_ram_mb": BUILDING["ram_mb"]}
    reads = {"n": 0}

    def read(request: httpx.Request) -> httpx.Response:
        reads["n"] += 1
        if reads["n"] < 3:
            return httpx.Response(200, json=fork)
        return httpx.Response(200, json={**fork, "status": "running"})

    respx.get(f"{BASE}/computers/vm-new").mock(side_effect=read)
    assert mc.Computer(client._t, fork).wait_until_running(timeout=30, poll=0).status == "running"
