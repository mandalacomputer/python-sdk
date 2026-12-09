"""``disk_encrypted``: true, false, and unknown kept apart — sync and async."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

import mandala_computer as mc

BASE = "https://api.test/api/v1"
COMPUTER: dict[str, Any] = {"id": "vm-1", "name": "demo", "status": "stopped", "os": "linux"}


@pytest.mark.parametrize(
    ("extra", "want"),
    [
        ({"disk_encrypted": True}, True),
        ({"disk_encrypted": False}, False),
        ({}, None),
        ({"disk_encrypted": None}, None),
    ],
)
@respx.mock
def test_disk_encrypted(extra: dict[str, Any], want: bool | None) -> None:
    respx.get(f"{BASE}/computers/vm-1").mock(
        return_value=httpx.Response(200, json={**COMPUTER, **extra})
    )
    c = mc.Client("com_test", base_url=BASE).computers.get("vm-1")
    assert c.disk_encrypted is want


@respx.mock
async def test_disk_encrypted_async() -> None:
    respx.get(f"{BASE}/computers/vm-1").mock(
        return_value=httpx.Response(200, json={**COMPUTER, "disk_encrypted": True})
    )
    c = await mc.AsyncClient("com_test", base_url=BASE).computers.get("vm-1")
    assert c.disk_encrypted is True
