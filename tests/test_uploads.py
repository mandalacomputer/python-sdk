"""Resumable transfer contracts, including partial writes and ambiguous replies."""

import inspect
import io

import httpx
import pytest
import respx
from tests.test_workspace_move import BASE, computer

from mandala_computer import (
    ComputerNotRunningError,
    ConflictError,
    CreateOnlyConflictError,
    FileExistsError,
    MandalaError,
    NotFoundError,
    is_transient,
)

PATH = "/tmp/é & data"
UPLOAD = "a" * 32
ROUTE = f"{BASE}/computers/vm-1/files/uploads"


def receipt(offset, size):
    return {
        "path": PATH,
        "upload_id": UPLOAD,
        "offset": offset,
        "size": size,
        "complete": offset == size,
    }


async def result(call):
    return await call if inspect.isawaitable(call) else call


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_resume_partial_chunk_and_cleanup(asynchronous):
    size = 10 * 1024 * 1024
    offset = 123
    respx.get(ROUTE).mock(httpx.Response(200, json=receipt(offset, size)))

    def put(request):
        nonlocal offset
        assert int(request.url.params["offset"]) == offset
        assert len(request.content) <= 4 * 1024 * 1024
        assert request.url.params["overwrite"] == "false"
        offset += len(request.content)
        return httpx.Response(200, json=receipt(offset, size))

    chunks = respx.put(ROUTE).mock(side_effect=put)
    cleanup = respx.delete(ROUTE).mock(httpx.Response(200, json={"ok": True}))
    async with computer(asynchronous) as c:
        done = await result(
            c.upload_file(
                PATH, io.BytesIO(b"x" * size), size=size, upload_id=UPLOAD, overwrite=False
            )
        )
        assert done.complete and done.offset == size
        await result(c.cancel_file_upload(PATH, UPLOAD, no_wake=True))
    assert chunks.call_count == 3
    assert cleanup.calls.last.request.url.params["no_wake"] == "1"


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_lost_completion_is_not_republished(asynchronous):
    respx.get(ROUTE).mock(httpx.Response(200, json=receipt(3, 3)))
    async with computer(asynchronous) as c:
        assert (await result(c.upload_file(PATH, io.BytesIO(), size=3, upload_id=UPLOAD))).complete


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_short_source_retains_id_and_no_write(asynchronous):
    respx.get(ROUTE).mock(httpx.Response(200, json=receipt(1, 3)))
    async with computer(asynchronous) as c:
        with pytest.raises(ValueError) as error:
            await result(c.upload_file(PATH, io.BytesIO(b"x"), size=3, upload_id=UPLOAD))
        assert error.value.upload_id == UPLOAD
        with pytest.raises(ValueError):
            await result(c.write_file_chunk(PATH, b"abc", upload_id=UPLOAD, offset=2, size=3))


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_ambiguous_response_never_claims_completion(asynchronous):
    respx.put(ROUTE).mock(httpx.Response(200, json={"offset": 3}))
    async with computer(asynchronous) as c:
        with pytest.raises(MandalaError, match="invalid upload progress"):
            await result(c.write_file_chunk(PATH, b"abc", upload_id=UPLOAD, offset=0, size=3))


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "reason,kind",
    [
        ("exists", FileExistsError),
        # A reasonless chunk 409 is an offset or metadata conflict with what is
        # staged, whatever overwrite was sent: not a create-only refusal.
        (None, ConflictError),
        ("unavailable", ComputerNotRunningError),
    ],
)
@respx.mock
async def test_typed_refusals_keep_upload_id(asynchronous, reason, kind):
    respx.get(ROUTE).mock(httpx.Response(200, json=receipt(0, 3)))
    respx.put(ROUTE).mock(httpx.Response(409, json={"error": "refused", "reason": reason}))
    async with computer(asynchronous) as c:
        with pytest.raises(kind) as error:
            await result(
                c.upload_file(
                    PATH,
                    io.BytesIO(b"abc"),
                    size=3,
                    upload_id=UPLOAD,
                    overwrite=False,
                    no_wake=True,
                )
            )
        assert type(error.value) is kind
        assert error.value.upload_id == UPLOAD


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_missing_receipt_does_not_restart(asynchronous):
    status = respx.get(ROUTE).mock(httpx.Response(404, json={"error": "missing"}))
    async with computer(asynchronous) as c:
        with pytest.raises(NotFoundError):
            await result(c.upload_file(PATH, io.BytesIO(b"abc"), size=3, upload_id=UPLOAD))
    assert status.call_count == 1


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("reason", ["unavailable", None])
@respx.mock
async def test_status_cleanup_no_wake_is_not_offset_conflict(asynchronous, reason):
    respx.get(ROUTE).mock(httpx.Response(409, json={"error": "refused", "reason": reason}))
    respx.delete(ROUTE).mock(httpx.Response(409, json={"error": "refused", "reason": reason}))
    async with computer(asynchronous) as c:
        for method in (c.file_upload, c.cancel_file_upload):
            with pytest.raises(ConflictError) as error:
                await result(method(PATH, UPLOAD, no_wake=True))
            assert isinstance(error.value, ComputerNotRunningError) == (reason == "unavailable")


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_partial_source_reads_fill_chunk(asynchronous):
    class ShortReads(io.BytesIO):
        def read(self, n=-1):
            return super().read(min(n, 1))

    respx.get(ROUTE).mock(httpx.Response(200, json=receipt(0, 3)))
    chunks = respx.put(ROUTE).mock(httpx.Response(200, json=receipt(3, 3)))
    async with computer(asynchronous) as c:
        assert (
            await result(c.upload_file(PATH, ShortReads(b"abc"), size=3, upload_id=UPLOAD))
        ).complete
    assert chunks.calls.last.request.content == b"abc"


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_size_mismatch_remains_value_error(asynchronous):
    respx.get(ROUTE).mock(httpx.Response(200, json=receipt(0, 4)))
    async with computer(asynchronous) as c:
        with pytest.raises(ValueError, match="Source size differs"):
            await result(c.upload_file(PATH, io.BytesIO(b"abc"), size=3, upload_id=UPLOAD))


@respx.mock
async def test_async_cancellation_preserves_exception_and_generated_id():
    import asyncio

    cancelled = asyncio.CancelledError()
    generated = None

    def put(request):
        nonlocal generated
        generated = request.url.params["upload_id"]
        raise cancelled

    respx.put(ROUTE).mock(side_effect=put)
    async with computer(True) as c:
        with pytest.raises(asyncio.CancelledError) as error:
            await c.upload_file(PATH, io.BytesIO(b"abc"), size=3)
        assert error.value is cancelled
        assert error.value.upload_id == generated


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_empty_resume_id_is_invalid_before_network(asynchronous):
    async with computer(asynchronous) as c:
        with pytest.raises(ValueError, match="upload_id"):
            await result(c.upload_file(PATH, io.BytesIO(b"abc"), size=3, upload_id=""))


@respx.mock
async def test_cancellation_waits_for_the_source_reader_before_returning():
    import asyncio
    import threading

    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    class BlockingSource(io.BytesIO):
        def read(self, n=-1):
            started.set()
            assert release.wait(5)
            try:
                return super().read(n)
            finally:
                finished.set()

    chunks = respx.put(ROUTE).mock(httpx.Response(200, json=receipt(3, 3)))
    async with computer(True) as c:
        source = BlockingSource(b"abc")
        captured = []

        async def upload():
            try:
                await c.upload_file(PATH, source, size=3)
            except asyncio.CancelledError as error:
                captured.append(error)
                raise

        task = asyncio.create_task(upload())
        try:
            assert await asyncio.to_thread(started.wait, 3)
            task.cancel("first cancellation")
            await asyncio.sleep(0.01)
            task.cancel("second cancellation")
            await asyncio.sleep(0.01)
            assert not task.done()
        finally:
            release.set()
        # Python 3.10 can replace CancelledError at the task boundary, losing
        # both its message and custom attributes. Inspect the SDK exception
        # inside its coroutine; cancellation still propagates to the awaiter.
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()
        assert len(captured) == 1
        assert captured[0].args == ("first cancellation",)
        assert len(captured[0].upload_id) == 32
        source.close()
    assert chunks.call_count == 0


def busy(retry_after="0"):
    return httpx.Response(
        429,
        headers={"Retry-After": retry_after},
        json={"error": "another chunk for this computer is still in flight"},
    )


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_busy_chunk_is_waited_out_then_resumed_from_status(asynchronous, monkeypatch):
    import mandala_computer._computer as sync_module

    sleeps = []
    if not asynchronous:
        monkeypatch.setattr(sync_module.time, "sleep", sleeps.append)
    size = 6 * 1024 * 1024
    staged = 0
    answers = []

    def put(request):
        nonlocal staged
        # The second chunk is refused twice, as while another one is in flight.
        if staged and len(answers) < 3:
            answers.append(429)
            # Sync sleeps are recorded, not slept; async ones really sleep.
            return busy("0" if asynchronous else "2")
        assert int(request.url.params["offset"]) == staged
        staged += len(request.content)
        answers.append(200)
        return httpx.Response(200, json=receipt(staged, size))

    status = respx.get(ROUTE).mock(
        side_effect=lambda request: httpx.Response(200, json=receipt(staged, size))
    )
    chunks = respx.put(ROUTE).mock(side_effect=put)
    async with computer(asynchronous) as c:
        done = await result(
            c.upload_file(PATH, io.BytesIO(b"x" * size), size=size, upload_id=UPLOAD)
        )
    assert done.complete and done.offset == size
    assert answers == [200, 429, 429, 200]
    assert chunks.call_count == 4
    assert status.call_count == 3  # the resume, then once after each wait
    if not asynchronous:
        assert sleeps == [2.0, 2.0]


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_busy_first_chunk_resends_without_a_receipt(asynchronous):
    calls = []

    def put(request):
        calls.append(int(request.url.params["offset"]))
        if len(calls) == 1:
            return busy("0")
        answer = {**receipt(3, 3), "upload_id": request.url.params["upload_id"]}
        return httpx.Response(200, json=answer)

    status = respx.get(ROUTE).mock(httpx.Response(404, json={"error": "missing"}))
    respx.put(ROUTE).mock(side_effect=put)
    async with computer(asynchronous) as c:
        done = await result(c.upload_file(PATH, io.BytesIO(b"abc"), size=3))
    assert done.complete
    assert calls == [0, 0]
    assert status.call_count == 0


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_busy_chunk_gives_up_after_bounded_waits(asynchronous):
    from mandala_computer import RateLimitError
    from mandala_computer._uploads import CHUNK_BUSY_WAITS

    chunks = respx.put(ROUTE).mock(return_value=busy("0"))
    async with computer(asynchronous) as c:
        with pytest.raises(RateLimitError) as error:
            await result(c.upload_file(PATH, io.BytesIO(b"abc"), size=3))
    assert chunks.call_count == CHUNK_BUSY_WAITS + 1
    assert isinstance(error.value.upload_id, str)


def test_busy_wait_honours_retry_after_within_bounds():
    from mandala_computer import RateLimitError
    from mandala_computer._uploads import CHUNK_BUSY_WAITS, chunk_busy_wait

    def err(retry_after):
        return RateLimitError("busy", status=429, retry_after=retry_after)

    assert chunk_busy_wait(err(5.0), 0) == 5.0
    assert chunk_busy_wait(err(None), 0) == 5.0
    assert chunk_busy_wait(err(float("nan")), 0) == 5.0
    assert chunk_busy_wait(err(3600.0), 0) == 30.0
    assert chunk_busy_wait(err(5.0), CHUNK_BUSY_WAITS) is None


def echo(request, offset, size):
    return {**receipt(offset, size), "upload_id": request.url.params["upload_id"]}


def contended():
    return httpx.Response(
        409,
        json={"error": "the guest agent is busy", "reason": "contention"},
    )


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_busy_status_read_after_a_busy_chunk_is_waited_out(asynchronous, monkeypatch):
    import mandala_computer._async_computer as async_module
    import mandala_computer._computer as sync_module

    sleeps = []

    async def fake_async_sleep(delay):
        sleeps.append(delay)

    if asynchronous:
        monkeypatch.setattr(async_module.asyncio, "sleep", fake_async_sleep)
    else:
        monkeypatch.setattr(sync_module.time, "sleep", sleeps.append)
    size = 6 * 1024 * 1024
    staged = 0
    puts = []

    def put(request):
        nonlocal staged
        if staged and len(puts) == 1:
            puts.append(429)
            return busy("2")
        assert int(request.url.params["offset"]) == staged
        staged += len(request.content)
        puts.append(200)
        return httpx.Response(200, json=echo(request, staged, size))

    reads = []

    def get(request):
        reads.append(len(reads))
        if len(reads) == 1:
            return contended()
        return httpx.Response(200, json=echo(request, staged, size))

    respx.get(ROUTE).mock(side_effect=get)
    respx.put(ROUTE).mock(side_effect=put)
    async with computer(asynchronous) as c:
        done = await result(c.upload_file(PATH, io.BytesIO(b"x" * size), size=size))
    assert done.complete and done.offset == size
    assert puts == [200, 429, 200]
    assert len(reads) == 2
    assert sleeps == [2.0, 5.0]


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_status_read_that_stays_contended_ends_within_the_budget(asynchronous, monkeypatch):
    import mandala_computer._async_computer as async_module
    import mandala_computer._computer as sync_module
    from mandala_computer._uploads import CHUNK_BUSY_WAITS

    sleeps = []

    async def fake_async_sleep(delay):
        sleeps.append(delay)

    if asynchronous:
        monkeypatch.setattr(async_module.asyncio, "sleep", fake_async_sleep)
    else:
        monkeypatch.setattr(sync_module.time, "sleep", sleeps.append)
    size = 6 * 1024 * 1024
    puts = []

    def put(request):
        puts.append(int(request.url.params["offset"]))
        if len(puts) == 1:
            return httpx.Response(200, json=echo(request, 4 * 1024 * 1024, size))
        return busy("0")

    status = respx.get(ROUTE).mock(return_value=contended())
    respx.put(ROUTE).mock(side_effect=put)
    async with computer(asynchronous) as c:
        with pytest.raises(ConflictError) as error:
            await result(c.upload_file(PATH, io.BytesIO(b"x" * size), size=size))
    assert error.value.reason == "contention"
    assert isinstance(error.value.upload_id, str) and len(error.value.upload_id) == 32
    assert len(puts) == 2
    assert status.call_count == CHUNK_BUSY_WAITS
    assert len(sleeps) == CHUNK_BUSY_WAITS


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_missing_receipt_during_busy_recovery_is_raised_at_once(asynchronous, monkeypatch):
    import mandala_computer._async_computer as async_module
    import mandala_computer._computer as sync_module

    sleeps = []

    async def fake_async_sleep(delay):
        sleeps.append(delay)

    if asynchronous:
        monkeypatch.setattr(async_module.asyncio, "sleep", fake_async_sleep)
    else:
        monkeypatch.setattr(sync_module.time, "sleep", sleeps.append)
    size = 6 * 1024 * 1024
    puts = []

    def put(request):
        puts.append(int(request.url.params["offset"]))
        if len(puts) == 1:
            return httpx.Response(200, json=echo(request, 4 * 1024 * 1024, size))
        return busy("0")

    status = respx.get(ROUTE).mock(httpx.Response(404, json={"error": "missing"}))
    respx.put(ROUTE).mock(side_effect=put)
    async with computer(asynchronous) as c:
        with pytest.raises(NotFoundError) as error:
            await result(c.upload_file(PATH, io.BytesIO(b"x" * size), size=size))
    assert isinstance(error.value.upload_id, str)
    assert status.call_count == 1
    assert len(sleeps) == 1


def unavailable(reason=None, retry_after=None, **extra):
    body = {"error": "the host's upload buffers are all in use", **extra}
    if reason is not None:
        body["reason"] = reason
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return httpx.Response(503, headers=headers, json=body)


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "refusal,delay",
    [
        (lambda: unavailable(), 5.0),  # upload buffers busy: no reason, no Retry-After
        (lambda: unavailable("contention", "1"), 1.0),  # guest-agent reply pool full
    ],
)
@respx.mock
async def test_busy_503_chunk_is_waited_out_then_resumed_from_status(
    asynchronous, refusal, delay, monkeypatch
):
    import mandala_computer._async_computer as async_module
    import mandala_computer._computer as sync_module

    sleeps = []

    async def fake_async_sleep(delay):
        sleeps.append(delay)

    if asynchronous:
        monkeypatch.setattr(async_module.asyncio, "sleep", fake_async_sleep)
    else:
        monkeypatch.setattr(sync_module.time, "sleep", sleeps.append)
    size = 6 * 1024 * 1024
    staged = 0
    answers = []

    def put(request):
        nonlocal staged
        if staged and len(answers) == 1:
            answers.append(503)
            return refusal()
        assert int(request.url.params["offset"]) == staged
        staged += len(request.content)
        answers.append(200)
        return httpx.Response(200, json=echo(request, staged, size))

    status = respx.get(ROUTE).mock(
        side_effect=lambda request: httpx.Response(200, json=echo(request, staged, size))
    )
    respx.put(ROUTE).mock(side_effect=put)
    async with computer(asynchronous) as c:
        done = await result(c.upload_file(PATH, io.BytesIO(b"x" * size), size=size))
    assert done.complete and done.offset == size
    assert answers == [200, 503, 200]
    assert status.call_count == 1
    assert sleeps == [delay]


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "refusal",
    [
        lambda: unavailable("draining", "1"),
        lambda: unavailable(suspend_outcome="not_started"),
        lambda: unavailable("unavailable"),
    ],
)
@respx.mock
async def test_other_503s_on_a_chunk_end_the_upload_at_once(asynchronous, refusal, monkeypatch):
    import mandala_computer._async_computer as async_module
    import mandala_computer._computer as sync_module
    from mandala_computer import UnavailableError

    sleeps = []

    async def fake_async_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(async_module.asyncio, "sleep", fake_async_sleep)
    monkeypatch.setattr(sync_module.time, "sleep", sleeps.append)
    chunks = respx.put(ROUTE).mock(side_effect=lambda request: refusal())
    async with computer(asynchronous) as c:
        with pytest.raises(UnavailableError) as error:
            await result(c.upload_file(PATH, io.BytesIO(b"abc"), size=3))
    assert chunks.call_count == 1 and sleeps == []
    assert isinstance(error.value.upload_id, str)


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_busy_503_status_read_is_waited_out(asynchronous, monkeypatch):
    import mandala_computer._async_computer as async_module
    import mandala_computer._computer as sync_module

    sleeps = []

    async def fake_async_sleep(delay):
        sleeps.append(delay)

    if asynchronous:
        monkeypatch.setattr(async_module.asyncio, "sleep", fake_async_sleep)
    else:
        monkeypatch.setattr(sync_module.time, "sleep", sleeps.append)
    size = 6 * 1024 * 1024
    staged = 0
    puts = []

    def put(request):
        nonlocal staged
        if staged and len(puts) == 1:
            puts.append(429)
            return busy("2")
        staged += len(request.content)
        puts.append(200)
        return httpx.Response(200, json=echo(request, staged, size))

    reads = []

    def get(request):
        reads.append(len(reads))
        if len(reads) == 1:
            return unavailable("contention", "1")
        return httpx.Response(200, json=echo(request, staged, size))

    respx.get(ROUTE).mock(side_effect=get)
    respx.put(ROUTE).mock(side_effect=put)
    async with computer(asynchronous) as c:
        done = await result(c.upload_file(PATH, io.BytesIO(b"x" * size), size=size))
    assert done.complete and done.offset == size
    assert puts == [200, 429, 200]
    assert len(reads) == 2
    assert sleeps == [2.0, 1.0]


def lost_answer():
    return httpx.Response(
        503,
        json={
            "error": "The host did not answer in time. The request may still have been carried out"
        },
    )


def quiet_sleeps(asynchronous, monkeypatch):
    import mandala_computer._async_computer as async_module
    import mandala_computer._computer as sync_module

    sleeps = []

    async def fake_async_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(async_module.asyncio, "sleep", fake_async_sleep)
    monkeypatch.setattr(sync_module.time, "sleep", sleeps.append)
    return sleeps


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_lost_answer_on_a_published_first_chunk_returns_the_receipt(
    asynchronous, monkeypatch
):
    sleeps = quiet_sleeps(asynchronous, monkeypatch)
    staged = None
    calls = []

    def put(request):
        nonlocal staged
        offset = int(request.url.params["offset"])
        calls.append(offset)
        if staged is not None:
            # The host refuses a chunk whose offset is behind the staged one.
            return httpx.Response(409, json={"error": "upload offset or metadata conflicts"})
        staged = echo(request, 3, 3)
        return lost_answer()

    status = respx.get(ROUTE).mock(
        side_effect=lambda request: (
            httpx.Response(200, json=staged)
            if staged
            else httpx.Response(404, json={"error": "missing"})
        )
    )
    respx.put(ROUTE).mock(side_effect=put)
    async with computer(asynchronous) as c:
        done = await result(c.upload_file(PATH, io.BytesIO(b"abc"), size=3))
    assert done.complete and done.offset == 3
    assert calls == [0]
    assert status.call_count == 1
    assert sleeps == [5.0]


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_lost_answer_on_a_staged_first_chunk_resumes_from_status(asynchronous, monkeypatch):
    sleeps = quiet_sleeps(asynchronous, monkeypatch)
    size = 6 * 1024 * 1024
    staged = 0
    calls = []

    def put(request):
        nonlocal staged
        offset = int(request.url.params["offset"])
        calls.append(offset)
        if offset != staged:
            return httpx.Response(409, json={"error": "upload offset or metadata conflicts"})
        staged += len(request.content)
        if len(calls) == 1:
            return lost_answer()
        return httpx.Response(200, json=echo(request, staged, size))

    status = respx.get(ROUTE).mock(
        side_effect=lambda request: httpx.Response(200, json=echo(request, staged, size))
    )
    respx.put(ROUTE).mock(side_effect=put)
    async with computer(asynchronous) as c:
        done = await result(c.upload_file(PATH, io.BytesIO(b"x" * size), size=size))
    assert done.complete and done.offset == size
    assert calls == [0, 4 * 1024 * 1024]
    assert status.call_count == 1
    assert sleeps == [5.0]


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_busy_503_on_the_first_chunk_with_no_receipt_resends_from_zero(
    asynchronous, monkeypatch
):
    sleeps = quiet_sleeps(asynchronous, monkeypatch)
    calls = []

    def put(request):
        calls.append(int(request.url.params["offset"]))
        if len(calls) == 1:
            return unavailable()
        return httpx.Response(200, json=echo(request, 3, 3))

    status = respx.get(ROUTE).mock(httpx.Response(404, json={"error": "missing"}))
    respx.put(ROUTE).mock(side_effect=put)
    async with computer(asynchronous) as c:
        done = await result(c.upload_file(PATH, io.BytesIO(b"abc"), size=3))
    assert done.complete
    assert calls == [0, 0]
    assert status.call_count == 1
    assert sleeps == [5.0]


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_missing_receipt_after_a_busy_503_on_a_resumed_upload_is_raised(
    asynchronous, monkeypatch
):
    quiet_sleeps(asynchronous, monkeypatch)
    reads = []

    def get(request):
        reads.append(1)
        if len(reads) == 1:
            return httpx.Response(200, json=receipt(0, 3))
        return httpx.Response(404, json={"error": "missing"})

    respx.get(ROUTE).mock(side_effect=get)
    chunks = respx.put(ROUTE).mock(return_value=unavailable())
    async with computer(asynchronous) as c:
        with pytest.raises(NotFoundError) as error:
            await result(c.upload_file(PATH, io.BytesIO(b"abc"), size=3, upload_id=UPLOAD))
    assert error.value.upload_id == UPLOAD
    assert chunks.call_count == 1 and len(reads) == 2


def suspended(reason="contention"):
    body = {
        "error": "The computer was suspended before this chunk could begin.",
        "resume_required": True,
    }
    if reason is not None:
        body["reason"] = reason
    return httpx.Response(409, json=body)


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_chunk_refused_by_a_suspend_resumes_from_the_reported_offset(
    asynchronous, monkeypatch
):
    """A 409 contention on a chunk staged nothing: wait, read status (which
    resumes the computer) and resend from the offset it reports."""
    sleeps = quiet_sleeps(asynchronous, monkeypatch)
    size = 6 * 1024 * 1024
    chunk = 4 * 1024 * 1024
    staged = 0
    calls = []

    def put(request):
        nonlocal staged
        offset = int(request.url.params["offset"])
        calls.append(offset)
        if offset == chunk and calls.count(chunk) == 1:
            return suspended()
        staged = offset + len(request.content)
        return httpx.Response(200, json=echo(request, staged, size))

    status = respx.get(ROUTE).mock(
        side_effect=lambda request: httpx.Response(200, json=echo(request, staged, size))
    )
    respx.put(ROUTE).mock(side_effect=put)
    async with computer(asynchronous) as c:
        done = await result(
            c.upload_file(PATH, io.BytesIO(b"x" * size), size=size, overwrite=False)
        )
    assert done.complete and done.offset == size
    assert calls == [0, chunk, chunk]
    assert status.call_count == 1
    assert sleeps == [5.0]


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_first_chunk_refused_by_a_suspend_resends_from_zero(asynchronous, monkeypatch):
    sleeps = quiet_sleeps(asynchronous, monkeypatch)
    calls = []

    def put(request):
        calls.append(int(request.url.params["offset"]))
        if len(calls) == 1:
            return suspended()
        return httpx.Response(200, json=echo(request, 3, 3))

    status = respx.get(ROUTE).mock(httpx.Response(404, json={"error": "missing"}))
    respx.put(ROUTE).mock(side_effect=put)
    async with computer(asynchronous) as c:
        done = await result(c.upload_file(PATH, io.BytesIO(b"abc"), size=3))
    assert done.complete
    assert calls == [0, 0]
    assert status.call_count == 1
    assert sleeps == [5.0]


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_reasonless_chunk_409_still_ends_the_upload(asynchronous, monkeypatch):
    sleeps = quiet_sleeps(asynchronous, monkeypatch)
    respx.get(ROUTE).mock(httpx.Response(200, json=receipt(0, 3)))
    chunks = respx.put(ROUTE).mock(return_value=suspended(None))
    async with computer(asynchronous) as c:
        with pytest.raises(ConflictError) as error:
            await result(c.upload_file(PATH, io.BytesIO(b"abc"), size=3, upload_id=UPLOAD))
    assert error.value.upload_id == UPLOAD
    assert chunks.call_count == 1
    assert sleeps == []


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_a_single_chunk_refused_by_a_suspend_is_not_retried(asynchronous):
    chunks = respx.put(ROUTE).mock(return_value=suspended())
    async with computer(asynchronous) as c:
        with pytest.raises(ConflictError) as error:
            await result(c.write_file_chunk(PATH, b"abc", upload_id=UPLOAD, offset=0, size=3))
    assert error.value.reason == "contention"
    assert chunks.call_count == 1


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_create_only_chunk_offset_conflict_keeps_the_platform_message(asynchronous):
    """A reasonless chunk 409 is an offset or metadata conflict, not a claim
    about the destination, so its own text survives and it is no
    CreateOnlyConflictError."""
    respx.put(ROUTE).mock(
        httpx.Response(409, json={"error": "upload offset or metadata conflicts"})
    )
    async with computer(asynchronous) as c:
        with pytest.raises(ConflictError) as error:
            await result(
                c.write_file_chunk(
                    PATH, b"abc", upload_id=UPLOAD, offset=0, size=3, overwrite=False
                )
            )
    assert not isinstance(error.value, CreateOnlyConflictError)
    assert "upload offset or metadata conflicts" in str(error.value)
    assert not is_transient(error.value)


@pytest.mark.parametrize("asynchronous", [False, True])
@respx.mock
async def test_create_only_chunk_409_with_no_readable_body_is_neutral(asynchronous):
    respx.put(ROUTE).mock(httpx.Response(409, text="<html>proxy</html>"))
    async with computer(asynchronous) as c:
        with pytest.raises(ConflictError) as error:
            await result(
                c.write_file_chunk(
                    PATH, b"abc", upload_id=UPLOAD, offset=0, size=3, overwrite=False
                )
            )
    assert not isinstance(error.value, CreateOnlyConflictError)
    assert "read file_upload()" in str(error.value)
    assert not is_transient(error.value)
