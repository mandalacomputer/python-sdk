"""``mandala-py agent schedules`` and ``mandala-py guest-token`` (OPL-7054): the
TS CLI's ``mandala agent schedules`` and ``mandala computers guest-token``,
over ``client.agent_schedules`` and ``Computer.guest_token_setting()``."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

from mandala_computer import _cli

BASE = "https://api.test/api/v1"
SCHEDULE_ID = "sch_fedcba9876543210fedcba98"
ONE = f"{BASE}/agent/schedules/{SCHEDULE_ID}"
LIST = f"{BASE}/agent/schedules"
COMPUTERS = [{"id": "vm-1", "name": "dev", "status": "running", "os": "linux"}]
SCHEDULE: dict[str, Any] = {
    "id": SCHEDULE_ID,
    "computer_id": "vm-1",
    "thread_id": None,
    "name": "nightly",
    "cron": "0 9 * * MON-FRI",
    "timezone": "Europe/London",
    "prompt": "Check the overnight build",
    "model": "claude-sonnet-5-5",
    "max_steps": 30,
    "max_cost_usd": 1.5,
    "paused": False,
    "paused_reason": None,
    "next_fire_at": "2026-11-24T09:00:00.000Z",
    "last_fire_at": None,
    "last_run_id": None,
    "created_at": "2026-11-20T16:12:00.000Z",
    "updated_at": "2026-11-20T16:12:00.000Z",
    "recent_fires": [],
}
TOKEN_URL = "http://10.100.0.1:17842/identity/token"
ON = {"enabled": True, "active_tokens": 2, "token_url": TOKEN_URL}
OFF_CHANGE = {"enabled": False, "active_tokens": 0, "token_url": TOKEN_URL, "revoked": 2}


@pytest.mark.parametrize("verb", ["create", "update"])
def test_the_help_calls_the_cost_flag_a_budget(
    verb: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_:
        _cli.main(["agent", "schedules", verb, "--help"])
    assert exit_.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "the last model call can go over it" in out
    assert "the most each run may spend" not in out


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANDALA_API_KEY", "com_test")
    monkeypatch.setenv("MANDALA_BASE_URL", BASE)


def _computers() -> None:
    respx.get(f"{BASE}/computers").mock(return_value=httpx.Response(200, json=COMPUTERS))
    respx.get(f"{BASE}/computers/vm-1").mock(return_value=httpx.Response(200, json=COMPUTERS[0]))


@respx.mock
def test_create_resolves_the_computer_and_sends_the_flags(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _computers()
    made = respx.post(f"{BASE}/computers/vm-1/agent/schedules").mock(
        return_value=httpx.Response(201, json=SCHEDULE)
    )
    argv = ["agent", "schedules", "create", "Check the overnight build", "--computer", "dev"]
    argv += ["--cron", "0 9 * * MON-FRI", "--timezone", "Europe/London", "--max-steps", "30"]
    argv += ["--max-cost-usd", "1.5", "--name", "nightly", "--paused", "--json"]
    assert _cli.main(argv) == 0
    assert json.loads(made.calls.last.request.content) == {
        "cron": "0 9 * * MON-FRI",
        "prompt": "Check the overnight build",
        "timezone": "Europe/London",
        "max_steps": 30,
        "max_cost_usd": 1.5,
        "name": "nightly",
        "paused": True,
    }
    assert json.loads(capsys.readouterr().out) == SCHEDULE


@pytest.mark.parametrize("bad", [["--max-steps", "0"], ["--cron", " "]])
def test_create_refuses_a_bad_value_before_any_request(
    bad: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["agent", "schedules", "create", "p", "--computer", "dev", "--cron", "0 9 * * *"]
    with respx.mock(assert_all_called=False) as mock:
        assert _cli.main([*argv, *bad, "--json"]) == 1
        assert not mock.calls
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_arguments"


def test_create_needs_computer_and_cron() -> None:
    for argv in (
        ["agent", "schedules", "create", "p", "--cron", "0 9 * * *"],
        ["agent", "schedules", "create", "p", "--computer", "dev"],
    ):
        with pytest.raises(SystemExit) as exit_:
            _cli.main(argv)
        assert exit_.value.code == 2


@respx.mock
def test_list_prints_rows_and_the_next_page(capsys: pytest.CaptureFixture[str]) -> None:
    _computers()
    listed = respx.get(LIST).mock(
        return_value=httpx.Response(200, json={"schedules": [SCHEDULE], "has_more": True})
    )
    assert _cli.main(["agent", "schedules", "list", "--computer", "dev", "--limit", "1"]) == 0
    assert dict(listed.calls.last.request.url.params) == {"computer_id": "vm-1", "limit": "1"}
    out, err = capsys.readouterr()
    lines = out.splitlines()
    assert lines[0].split()[:4] == ["ID", "STATE", "COMPUTER", "CRON"]
    assert lines[1].split()[:3] == [SCHEDULE_ID, "active", "vm-1"]
    assert f"--before {SCHEDULE_ID}" in err


@respx.mock
def test_list_json_is_the_page(capsys: pytest.CaptureFixture[str]) -> None:
    respx.get(LIST).mock(
        return_value=httpx.Response(200, json={"schedules": [SCHEDULE], "has_more": False})
    )
    assert _cli.main(["agent", "schedules", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "schedules": [SCHEDULE],
        "has_more": False,
        "next_before": None,
    }


@respx.mock
def test_get_prints_the_schedule(capsys: pytest.CaptureFixture[str]) -> None:
    respx.get(ONE).mock(return_value=httpx.Response(200, json=SCHEDULE))
    assert _cli.main(["agent", "schedules", "get", SCHEDULE_ID]) == 0
    out = capsys.readouterr().out
    assert f"{SCHEDULE_ID} on vm-1 (nightly): active" in out
    assert "cron: 0 9 * * MON-FRI (Europe/London)" in out
    assert "thread: none (each fire starts afresh)" in out


@pytest.mark.parametrize("verb", ["get", "pause"])
@pytest.mark.parametrize("as_json", [True, False])
@respx.mock
def test_a_key_in_the_prompt_is_masked(
    verb: str, as_json: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    # Codex, round 1 on the Python PR: the TS CLI masked it, this one did not.
    leaky = {**SCHEDULE, "prompt": "log in with com_test then check", "name": "com_test"}
    respx.get(ONE).mock(return_value=httpx.Response(200, json=leaky))
    respx.patch(ONE).mock(return_value=httpx.Response(200, json=leaky))
    argv = ["agent", "schedules", verb, SCHEDULE_ID, *(["--json"] if as_json else [])]
    assert _cli.main(argv) == 0
    out = capsys.readouterr().out
    assert "com_test" not in out
    assert "[REDACTED]" in out


@respx.mock
def test_a_key_cut_off_at_the_end_of_a_listed_prompt_is_masked(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cut = {**SCHEDULE, "prompt": "use com_tes"}
    respx.get(LIST).mock(
        return_value=httpx.Response(200, json={"schedules": [cut], "has_more": False})
    )
    assert _cli.main(["agent", "schedules", "list", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["schedules"][0]["prompt"] == "use [REDACTED]"


@pytest.mark.parametrize("bad", [["--limit", "0"], ["--before", " "]])
def test_list_refuses_a_bad_page_before_looking_up_the_computer(
    bad: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with respx.mock(assert_all_called=False) as mock:
        argv = ["agent", "schedules", "list", "--computer", "missing", *bad, "--json"]
        assert _cli.main(argv) == 1
        assert not mock.calls
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_arguments"


@respx.mock
def test_update_sends_only_what_is_given_and_clears_on_request() -> None:
    patch = respx.patch(ONE).mock(return_value=httpx.Response(200, json=SCHEDULE))
    argv = ["agent", "schedules", "update", SCHEDULE_ID, "--cron", "30 8 * * *"]
    assert _cli.main([*argv, "--no-thread", "--no-name", "--json"]) == 0
    assert json.loads(patch.calls.last.request.content) == {
        "cron": "30 8 * * *",
        "thread_id": None,
        "name": None,
    }


def test_update_with_nothing_to_change_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with respx.mock(assert_all_called=False) as mock:
        assert _cli.main(["agent", "schedules", "update", SCHEDULE_ID, "--json"]) == 1
        assert not mock.calls
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_arguments"


def test_update_refuses_a_value_and_its_clearing_flag() -> None:
    with pytest.raises(SystemExit) as exit_:
        _cli.main(["agent", "schedules", "update", SCHEDULE_ID, "--name", "x", "--no-name"])
    assert exit_.value.code == 2


@pytest.mark.parametrize(("verb", "paused"), [("pause", True), ("resume", False)])
@respx.mock
def test_pause_and_resume_change_paused_alone(verb: str, paused: bool) -> None:
    patch = respx.patch(ONE).mock(return_value=httpx.Response(200, json=SCHEDULE))
    assert _cli.main(["agent", "schedules", verb, SCHEDULE_ID, "--json"]) == 0
    assert json.loads(patch.calls.last.request.content) == {"paused": paused}


def test_delete_needs_yes(capsys: pytest.CaptureFixture[str]) -> None:
    with respx.mock(assert_all_called=False) as mock:
        assert _cli.main(["agent", "schedules", "delete", SCHEDULE_ID, "--json"]) == 1
        assert not mock.calls
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "confirmation_required"


@respx.mock
def test_delete_with_yes(capsys: pytest.CaptureFixture[str]) -> None:
    gone = respx.delete(ONE).mock(return_value=httpx.Response(200, json={"ok": True}))
    assert _cli.main(["agent", "schedules", "delete", SCHEDULE_ID, "--yes", "--json"]) == 0
    assert gone.called
    assert json.loads(capsys.readouterr().out) == {"id": SCHEDULE_ID, "deleted": True}


@respx.mock
def test_guest_token_reads_the_setting(capsys: pytest.CaptureFixture[str]) -> None:
    _computers()
    respx.get(f"{BASE}/computers/vm-1/guest-token").mock(return_value=httpx.Response(200, json=ON))
    assert _cli.main(["guest-token", "dev", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == ON


@respx.mock
def test_guest_token_off_says_how_many_it_revoked(capsys: pytest.CaptureFixture[str]) -> None:
    _computers()
    put = respx.put(f"{BASE}/computers/vm-1/guest-token").mock(
        return_value=httpx.Response(200, json=OFF_CHANGE)
    )
    assert _cli.main(["guest-token", "dev", "off"]) == 0
    assert json.loads(put.calls.last.request.content) == {"enabled": False}
    out = capsys.readouterr().out
    assert "dev: guest tokens off (0 active; revoked 2 tokens)" in out
    assert TOKEN_URL in out
    assert "macOS" not in out


@pytest.mark.parametrize("state", [None, "on"])
@respx.mock
def test_guest_token_on_a_mac_says_the_setting_has_no_effect(
    state: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    mac = {**COMPUTERS[0], "os": "macos"}
    respx.get(f"{BASE}/computers").mock(return_value=httpx.Response(200, json=[mac]))
    respx.get(f"{BASE}/computers/vm-1").mock(return_value=httpx.Response(200, json=mac))
    path = f"{BASE}/computers/vm-1/guest-token"
    answer = {**ON, "revoked": 0}
    respx.get(path).mock(return_value=httpx.Response(200, json=ON))
    respx.put(path).mock(return_value=httpx.Response(200, json=answer))
    argv = ["guest-token", "dev", *([state] if state else [])]
    assert _cli.main(argv) == 0
    out = capsys.readouterr().out
    assert "dev: guest tokens on (2 active)" in out
    assert "no effect on macOS" in out
    assert "fetch from inside" not in out and TOKEN_URL not in out
    assert _cli.main([*argv, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == (answer if state else ON)


def test_guest_token_refuses_another_state() -> None:
    with pytest.raises(SystemExit) as exit_:
        _cli.main(["guest-token", "dev", "maybe"])
    assert exit_.value.code == 2


def _partial_listing(rows: list[dict[str, Any]]) -> None:
    respx.get(f"{BASE}/computers").mock(
        return_value=httpx.Response(200, json=rows, headers={"X-GC-Incomplete": "1"})
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["guest-token", "dev", "off", "--json"],
        ["guest-token", "dev", "on", "--json"],
        ["agent", "schedules", "create", "p", "--computer", "dev", "--cron", "0 9 * * *", "--json"],
    ],
)
def test_a_change_by_name_is_refused_on_an_incomplete_listing(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    # Codex, round 2 on the Python PR: the one "dev" an outage left visible
    # may not be the one meant, and the change would land on it.
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{BASE}/computers").mock(
            return_value=httpx.Response(200, json=COMPUTERS, headers={"X-GC-Incomplete": "1"})
        )
        put = mock.put(f"{BASE}/computers/vm-1/guest-token")
        post = mock.post(f"{BASE}/computers/vm-1/agent/schedules")
        assert _cli.main(argv) == 1
        assert not put.called and not post.called
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "incomplete_listing"


@respx.mock
def test_a_change_by_id_goes_ahead_on_an_incomplete_listing() -> None:
    _partial_listing([])
    respx.get(f"{BASE}/computers/vm-0123456789ab").mock(
        return_value=httpx.Response(200, json={**COMPUTERS[0], "id": "vm-0123456789ab"})
    )
    put = respx.put(f"{BASE}/computers/vm-0123456789ab/guest-token").mock(
        return_value=httpx.Response(200, json=OFF_CHANGE)
    )
    assert _cli.main(["guest-token", "vm-0123456789ab", "off", "--json"]) == 0
    assert put.called


@respx.mock
def test_reading_by_name_still_works_on_an_incomplete_listing() -> None:
    _partial_listing(COMPUTERS)
    respx.get(f"{BASE}/computers/vm-1/guest-token").mock(return_value=httpx.Response(200, json=ON))
    assert _cli.main(["guest-token", "dev", "--json"]) == 0


@pytest.mark.parametrize("cost", ["nan", "inf", "-inf", "1e309"])
def test_create_refuses_a_cost_that_is_not_finite_before_any_request(
    cost: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # Codex, round 3 on the Python PR.
    argv = ["agent", "schedules", "create", "p", "--computer", "dev", "--cron", "0 9 * * *"]
    with respx.mock(assert_all_called=False) as mock:
        assert _cli.main([*argv, f"--max-cost-usd={cost}", "--json"]) == 1
        assert not mock.calls
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_arguments"


@pytest.mark.parametrize("as_json", [True, False])
@respx.mock
def test_a_key_the_platform_quotes_back_in_a_refusal_is_masked(
    as_json: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    # Codex, round 3 on the Python PR: a 400 quoting the cron it refused.
    respx.patch(ONE).mock(
        return_value=httpx.Response(400, json={"error": "cron 'com_test * * * *' is not valid"})
    )
    argv = ["agent", "schedules", "update", SCHEDULE_ID, "--cron", "com_test * * * *"]
    assert _cli.main([*argv, *(["--json"] if as_json else [])]) == 1
    out, err = capsys.readouterr()
    assert "com_test" not in out + err
    assert "[REDACTED]" in err


@pytest.mark.parametrize("as_json", [True, False])
@respx.mock
def test_a_key_given_as_the_computer_is_masked_in_the_refusal(
    as_json: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    # Codex, round 4 on the Python PR: the human refusal was not masked.
    respx.get(f"{BASE}/computers").mock(return_value=httpx.Response(200, json=COMPUTERS))
    argv = ["agent", "schedules", "create", "p", "--computer", "com_test", "--cron", "0 9 * * *"]
    if as_json:
        assert _cli.main([*argv, "--json"]) == 1
        err = capsys.readouterr().err
    else:
        with pytest.raises(SystemExit) as exit_:
            _cli.main(argv)
        err = str(exit_.value.code)
    assert "com_test" not in err
    assert "[REDACTED]" in err


@respx.mock
def test_a_change_by_id_needs_no_fleet_listing() -> None:
    # Codex, round 5 on the Python PR: a failed listing blocked an id.
    listing = respx.get(f"{BASE}/computers").mock(return_value=httpx.Response(503))
    respx.get(f"{BASE}/computers/vm-0123456789ab").mock(
        return_value=httpx.Response(200, json={**COMPUTERS[0], "id": "vm-0123456789ab"})
    )
    put = respx.put(f"{BASE}/computers/vm-0123456789ab/guest-token").mock(
        return_value=httpx.Response(200, json=OFF_CHANGE)
    )
    assert _cli.main(["guest-token", "vm-0123456789ab", "off", "--json"]) == 0
    assert put.called and not listing.called


def _refusal(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    """What a refusal prints: --json reports on stderr and returns 1; text mode
    exits with the (masked) message as the exit code, as every refusal does."""
    if "--json" in argv:
        assert _cli.main(argv) == 1
        return capsys.readouterr().err
    with pytest.raises(SystemExit) as exit_:
        _cli.main(argv)
    return str(exit_.value.code)


@pytest.mark.parametrize("json_flag", [True, False])
def test_the_delete_refusal_masks_a_pasted_key(
    json_flag: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["agent", "schedules", "delete", "com_test"] + (["--json"] if json_flag else [])
    with respx.mock(assert_all_called=False) as mock:
        out = _refusal(argv, capsys)
        assert not mock.calls
    assert "com_test" not in out
    assert ("confirmation_required" if json_flag else "--yes") in out


@pytest.mark.parametrize("json_flag", [True, False])
@respx.mock
def test_the_guest_token_refusal_masks_a_pasted_key(
    json_flag: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    _partial_listing([{"id": "vm-9", "name": "com_test", "status": "running", "os": "linux"}])
    argv = ["guest-token", "com_test", "off"] + (["--json"] if json_flag else [])
    out = _refusal(argv, capsys)
    assert "com_test" not in out
    if json_flag:
        assert json.loads(out)["error"]["code"] == "incomplete_listing"
