"""``input_batch(..., screenshot=...)`` (OPL-7059): the batch answers with the
screen after it, so a loop that acts and then looks makes one request. Both
halves of the client."""

from __future__ import annotations

import base64
from typing import Any

import httpx
import pytest
import respx

import mandala_computer as mc

BASE = "https://api.test/api/v1"
INPUT = f"{BASE}/computers/vm-1/input"
COMPUTER = {"id": "vm-1", "name": "dev", "status": "running", "os": "linux"}
PNG = b"\x89PNG\r\n\x1a\n"
SHOT = {
    "media_type": "image/png",
    "data": base64.b64encode(PNG).decode(),
    "capture": "0123456789abcdef",
    "capture_size": "1280x800",
}


def done(**extra: Any) -> dict[str, Any]:
    return {"ok": True, "completed": 1, "results": [{"ok": True}], **extra}


@pytest.fixture
def computer() -> mc.Computer:
    return mc.Computer(mc.Client("gck_test", base_url=BASE)._t, COMPUTER)


@respx.mock
def test_asks_with_screenshot_1_and_decodes_the_picture(computer: mc.Computer) -> None:
    route = respx.post(INPUT).mock(httpx.Response(200, json=done(screenshot=SHOT)))
    result = computer.input_batch([{"type": "wait"}], screenshot=True)
    assert route.calls.last.request.url.params.multi_items() == [("screenshot", "1")]
    assert route.calls.last.request.extensions["timeout"]["read"] >= 128
    assert result.screenshot == mc.ScreenshotInfo(
        data=PNG,
        content_type="image/png",
        suspended=False,
        capture="0123456789abcdef",
        capture_size=(1280, 800),
    )
    assert result.screenshot_error is None


@respx.mock
def test_sends_the_settle_and_the_shape_beside_context(computer: mc.Computer) -> None:
    route = respx.post(INPUT).mock(
        httpx.Response(200, json=done(screenshot=SHOT, context={"windows": [], "focused": None}))
    )
    result = computer.input_batch(
        [{"type": "wait"}],
        context=True,
        screenshot={"settle_ms": 0, "scale": 0.5, "format": "jpeg", "quality": 60},
    )
    assert dict(route.calls.last.request.url.params.multi_items()) == {
        "context": "1",
        "screenshot": "1",
        "settle_ms": "0",
        "scale": "0.5",
        "format": "jpeg",
        "quality": "60",
    }
    assert result.context is not None
    computer.input_batch([{"type": "wait"}], screenshot={"width": 640})
    assert dict(route.calls.last.request.url.params.multi_items()) == {
        "screenshot": "1",
        "w": "640",
    }


@respx.mock
def test_screenshot_false_sends_nothing_extra(computer: mc.Computer) -> None:
    route = respx.post(INPUT).mock(httpx.Response(200, json=done()))
    result = computer.input_batch([{"type": "wait"}], screenshot=False)
    assert route.calls.last.request.url.params.multi_items() == []
    assert result.screenshot is None


@respx.mock
def test_a_picture_that_could_not_be_taken_leaves_the_batch(computer: mc.Computer) -> None:
    respx.post(INPUT).mock(httpx.Response(200, json=done(screenshot_error="busy")))
    result = computer.input_batch([{"type": "wait"}], screenshot=True)
    assert result.ok and result.screenshot is None and result.screenshot_error == "busy"


@respx.mock
def test_a_batch_that_stopped_carries_its_picture(computer: mc.Computer) -> None:
    respx.post(INPUT).mock(
        httpx.Response(
            409,
            json={
                "ok": False,
                "completed": 0,
                "failed_index": 0,
                "error": "batch stopped at action 0",
                "results": [],
                "screenshot": SHOT,
            },
        )
    )
    with pytest.raises(mc.InputBatchError) as stopped:
        computer.input_batch([{"type": "wait"}], screenshot=True)
    assert stopped.value.result.screenshot is not None
    assert stopped.value.result.screenshot.data == PNG


@pytest.mark.parametrize(
    ("option", "said"),
    [
        ({"settle_ms": 5001}, "settle_ms"),
        ({"settle_ms": 1.5}, "settle_ms"),
        ({"settle_ms": True}, "settle_ms"),
        ({"width": 0}, "width"),
        ({"width": 10, "scale": 0.5}, "scale"),
        ({"quality": 50}, "quality"),
        ({"region": (0, 0, 1, 1)}, "region"),
        ("yes", "screenshot must be"),
    ],
)
@respx.mock
def test_refused_before_anything_is_sent(computer: mc.Computer, option: Any, said: str) -> None:
    with pytest.raises(ValueError, match=said):
        computer.input_batch([{"type": "wait"}], screenshot=option)
    assert not respx.calls


@pytest.mark.parametrize(
    "picture",
    [
        {"media_type": "image/png", "data": "no!"},
        {"media_type": "text/plain", "data": SHOT["data"]},
        {"media_type": "image/png"},
        "a picture",
    ],
)
@respx.mock
def test_a_picture_that_cannot_be_read_leaves_the_batch(
    computer: mc.Computer, picture: Any
) -> None:
    respx.post(INPUT).mock(httpx.Response(200, json=done(screenshot=picture)))
    result = computer.input_batch([{"type": "wait"}], screenshot=True)
    assert result.ok and result.completed == 1
    assert result.screenshot is None
    assert result.screenshot_error == "the screenshot in the answer could not be read"


@respx.mock
def test_a_stopped_batch_with_an_unreadable_picture_still_raises_input_batch_error(
    computer: mc.Computer,
) -> None:
    respx.post(INPUT).mock(
        httpx.Response(
            409,
            json={
                "ok": False,
                "completed": 1,
                "failed_index": 1,
                "error": "batch stopped at action 1",
                "results": [{"ok": True}],
                "screenshot": {"media_type": "image/png", "data": "no!"},
                "screenshot_error": 7,
            },
        )
    )
    with pytest.raises(mc.InputBatchError) as stopped:
        computer.input_batch([{"type": "wait"}, {"type": "wait"}], screenshot=True)
    assert stopped.value.result.completed == 1 and stopped.value.result.failed_index == 1
    assert stopped.value.result.screenshot is None
    assert stopped.value.result.screenshot_error == "the screenshot in the answer could not be read"


@respx.mock
def test_a_capture_name_is_kept_without_its_size(computer: mc.Computer) -> None:
    respx.post(INPUT).mock(
        httpx.Response(200, json=done(screenshot={**SHOT, "capture_size": None}))
    )
    shot = computer.input_batch([{"type": "wait"}], screenshot=True).screenshot
    assert shot is not None
    assert shot.capture == "0123456789abcdef" and shot.capture_size is None


@respx.mock
async def test_the_async_half_asks_and_reads_the_same_way() -> None:
    route = respx.post(INPUT).mock(httpx.Response(200, json=done(screenshot=SHOT)))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        result = await c.input_batch([{"type": "wait"}], screenshot={"settle_ms": 100})
    assert dict(route.calls.last.request.url.params.multi_items()) == {
        "screenshot": "1",
        "settle_ms": "100",
    }
    assert route.calls.last.request.extensions["timeout"]["read"] >= 128
    assert result.screenshot is not None and result.screenshot.data == PNG
    respx.post(INPUT).mock(
        httpx.Response(
            409,
            json={
                "ok": False,
                "completed": 0,
                "failed_index": 0,
                "error": "stopped",
                "results": [],
                "screenshot": {"media_type": "image/png", "data": "no!"},
            },
        )
    )
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        with pytest.raises(mc.InputBatchError) as stopped:
            await c.input_batch([{"type": "wait"}], screenshot=True)
    assert stopped.value.result.screenshot_error == "the screenshot in the answer could not be read"
