"""A computer's guest-token setting: reading it, and the owner's switch."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

import mandala_computer as mc

BASE = "https://api.test/api/v1"
URL = f"{BASE}/computers/vm-9/guest-token"
TOKEN_URL = "http://10.100.0.1:17842/identity/token"
ON = {"enabled": True, "active_tokens": 2, "token_url": TOKEN_URL}
OFF_CHANGE = {"enabled": False, "active_tokens": 0, "token_url": TOKEN_URL, "revoked": 2}


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANDALA_API_KEY", "com_test")
    monkeypatch.setenv("MANDALA_BASE_URL", BASE)


@respx.mock
def test_reads_the_setting() -> None:
    get = respx.get(URL).mock(return_value=httpx.Response(200, json=ON))
    with mc.Client() as client:
        setting = mc.Computer(client._t, {"id": "vm-9"}).guest_token_setting()
    assert get.called
    assert setting == mc.GuestTokenSetting(enabled=True, active_tokens=2, token_url=TOKEN_URL)
    assert setting.raw == ON


@respx.mock
def test_turning_it_off_sends_the_flag_and_answers_the_revoked_count() -> None:
    put = respx.put(URL).mock(return_value=httpx.Response(200, json=OFF_CHANGE))
    with mc.Client() as client:
        change = mc.Computer(client._t, {"id": "vm-9"}).set_guest_token_enabled(False)
    assert json.loads(put.calls.last.request.content) == {"enabled": False}
    assert change.enabled is False
    assert change.active_tokens == 0
    assert change.revoked == 2
    assert change.token_url == TOKEN_URL


@respx.mock
async def test_async_reads_and_switches() -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json=ON))
    put = respx.put(URL).mock(return_value=httpx.Response(200, json=OFF_CHANGE))
    async with mc.AsyncClient() as client:
        computer = mc.AsyncComputer(client._t, {"id": "vm-9"})
        assert (await computer.guest_token_setting()).active_tokens == 2
        change = await computer.set_guest_token_enabled(False)
    assert json.loads(put.calls.last.request.content) == {"enabled": False}
    assert change.revoked == 2


def test_a_flag_that_is_not_a_bool_is_refused_before_a_request() -> None:
    with mc.Client() as client:
        computer = mc.Computer(client._t, {"id": "vm-9"})
        with pytest.raises(ValueError, match="True or False"):
            computer.set_guest_token_enabled("false")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "answer",
    [
        {k: v for k, v in ON.items() if k != "enabled"},
        {**ON, "enabled": "maybe"},
        {**ON, "active_tokens": -1},
        {**ON, "active_tokens": True},
        {k: v for k, v in ON.items() if k != "token_url"},
    ],
)
def test_an_unreadable_setting_is_refused_rather_than_read_as_off(answer: dict[str, Any]) -> None:
    with pytest.raises(mc.MandalaError):
        mc.GuestTokenSetting.from_api(answer)


@pytest.mark.parametrize("model", [mc.GuestTokenSetting, mc.GuestTokenSettingChange])
@pytest.mark.parametrize("enabled", ["false", "0", "true", "1", " FALSE ", 0, 1, 0.0, None])
def test_enabled_must_be_a_json_boolean(model: Any, enabled: Any) -> None:
    with pytest.raises(mc.MandalaError, match="enabled is missing or not a boolean"):
        model.from_api({**OFF_CHANGE, "enabled": enabled})


def test_a_change_without_its_revoked_count_is_refused() -> None:
    with pytest.raises(mc.MandalaError, match="revoked"):
        mc.GuestTokenSettingChange.from_api({k: v for k, v in OFF_CHANGE.items() if k != "revoked"})


@respx.mock
def test_a_refusal_maps_to_the_usual_error() -> None:
    respx.put(URL).mock(return_value=httpx.Response(403, json={"error": "owners only"}))
    with mc.Client() as client, pytest.raises(mc.PermissionDeniedError):
        mc.Computer(client._t, {"id": "vm-9"}).set_guest_token_enabled(False)
