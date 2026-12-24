"""The agent loop, against a mocked stream.

The route is unlike every other one here: it answers 200 and then reports its
own outcome — including its own failures — inside the body. So most of what is
worth testing is about what the SDK does with events rather than with statuses,
and the cases that matter are the ones where "the run ended" and "the run went
well" come apart.
"""

from __future__ import annotations

import json
from contextlib import aclosing
from typing import Any

import httpx
import pytest
import respx

import mandala_computer as mc
from mandala_computer._agent import to_agent_event
from mandala_computer._client import MODEL_KEY_HEADER
from mandala_computer._sse import SSEEvent

BASE = "https://api.test/api/v1"
AGENT = f"{BASE}/computers/vm-1/agent"
KEY = "sk-ant-test"

COMPUTER = {"id": "vm-1", "name": "dev", "status": "running", "os": "linux", "cpu": 2}

DONE = {"steps": 2, "stop": "end_turn", "text": "all set", "usage": {"input_tokens": 900}}


@pytest.fixture
def client() -> mc.Client:
    return mc.Client("gck_test", base_url=BASE)


@pytest.fixture
def computer(client: mc.Client) -> mc.Computer:
    return mc.Computer(client._t, COMPUTER)


def stream(*frames: str) -> httpx.Response:
    """An event-stream response carrying these frames, already framed."""
    return httpx.Response(
        200,
        content="".join(frames).encode(),
        headers={"Content-Type": "text/event-stream"},
    )


def frame(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


def json_body(route: respx.Route) -> object:
    """What the last call actually put on the wire."""
    return json.loads(route.calls.last.request.content)


DONE_FRAME = frame("done", '{"steps": 2, "stop": "end_turn", "text": "all set"}')


# --- the happy path -------------------------------------------------------


@respx.mock
def test_a_run_that_finishes_comes_back_as_a_result(computer: mc.Computer) -> None:
    respx.post(AGENT).mock(stream(frame("done", '{"steps": 2, "stop": "end_turn"}')))
    result = computer.agent("do the thing", model_key=KEY)
    assert result.finished and result.stop == "end_turn" and result.steps == 2


def test_a_post_done_idle_timeout_does_not_discard_the_result(
    computer: mc.Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def events() -> Any:
        yield mc.AgentDone(mc.AgentResult(stop="end_turn", text="all set"))
        raise mc.TimeoutError("stream went quiet")

    monkeypatch.setattr(computer, "agent_stream", lambda *args, **kwargs: events())
    result = computer.agent("do the thing", model_key=KEY)
    assert result.finished and result.text == "all set"


def test_a_post_done_dropped_connection_does_not_discard_the_result(
    computer: mc.Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A TCP reset after done is the same situation as an idle timeout.

    Silence becomes ``TimeoutError`` and was preserved; a mid-body
    ``httpx.ReadError`` becomes ``ConnectionInterruptedError`` — a
    ``ConnectionError``, not a ``TimeoutError`` — and used to throw the
    already-collected result away.
    """

    def events() -> Any:
        yield mc.AgentDone(mc.AgentResult(stop="end_turn", text="all set"))
        raise mc.ConnectionInterruptedError("stream dropped")

    monkeypatch.setattr(computer, "agent_stream", lambda *args, **kwargs: events())
    result = computer.agent("do the thing", model_key=KEY)
    assert result.finished and result.text == "all set"


def test_a_post_failure_idle_timeout_preserves_the_agent_error(
    computer: mc.Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    failure = mc.AgentFailed("bad model key", status=401)

    def events() -> Any:
        yield failure
        raise mc.TimeoutError("stream went quiet")

    monkeypatch.setattr(computer, "agent_stream", lambda *args, **kwargs: events())
    with pytest.raises(mc.AuthenticationError, match="bad model key") as caught:
        computer.agent("do the thing", model_key=KEY)
    assert caught.value.agent is failure


@respx.mock
def test_the_stream_reports_each_step_as_it_happens(computer: mc.Computer) -> None:
    respx.post(AGENT).mock(
        stream(
            frame("step", '{"n": 1, "tool": "computer", "action": "left_click"}'),
            frame("text", '{"text": "clicking the menu"}'),
            frame("step", '{"n": 2, "tool": "bash"}'),
            DONE_FRAME,
        )
    )
    events = list(computer.agent_stream("do the thing", model_key=KEY))
    assert [type(e).__name__ for e in events] == [
        "AgentStepEvent",
        "AgentText",
        "AgentStepEvent",
        "AgentDone",
    ]
    assert events[0].step.action == "left_click"
    assert events[1].text == "clicking the menu"


@respx.mock
def test_usage_is_carried_off_the_result(computer: mc.Computer) -> None:
    """It is spent on the caller's own key, so it is the one number they cannot
    look up on their Mandala bill afterwards."""
    respx.post(AGENT).mock(
        stream(
            frame(
                "done",
                '{"stop": "end_turn", "usage": {"input_tokens": 900, '
                '"output_tokens": 40, "cache_read_tokens": 800}}',
            )
        )
    )
    usage = computer.agent("do the thing", model_key=KEY).usage
    assert (usage.input_tokens, usage.output_tokens, usage.cache_read_tokens) == (900, 40, 800)


# --- endings that are not failures ---------------------------------------


@respx.mock
@pytest.mark.parametrize("stop", ["max_steps", "time_limit", "rate_limited", "refusal"])
def test_a_run_that_did_not_finish_is_returned_not_raised(computer: mc.Computer, stop: str) -> None:
    """The steps already taken are real, and what they did to the desktop stands.

    Raising would discard the only account of what was done to somebody's
    machine — so these come back as a result whose `finished` is False, which is
    the check callers are told to write.
    """
    respx.post(AGENT).mock(stream(frame("done", f'{{"steps": 9, "stop": "{stop}"}}')))
    result = computer.agent("do the thing", model_key=KEY)
    assert not result.finished
    assert result.stop == stop and result.steps == 9


# --- endings that are ----------------------------------------------------


@respx.mock
def test_a_failure_reported_mid_stream_is_raised_as_its_status_deserves(
    computer: mc.Computer,
) -> None:
    """A 401 arriving inside a 200 is still a 401.

    The response was a success and the run went wrong afterwards, so nothing
    maps this for us. Raised bare, the one failure that reaches a caller from
    inside a stream would be the one their `except AuthenticationError` misses.
    """
    respx.post(AGENT).mock(stream(frame("error", '{"error": "bad model key", "status": 401}')))
    with pytest.raises(mc.AuthenticationError, match="bad model key") as e:
        computer.agent("do the thing", model_key=KEY)
    assert e.value.status == 401


@respx.mock
def test_a_failure_with_no_status_is_still_a_mandala_error(computer: mc.Computer) -> None:
    respx.post(AGENT).mock(stream(frame("error", '{"error": "the model went away"}')))
    with pytest.raises(mc.MandalaError, match="the model went away"):
        computer.agent("do the thing", model_key=KEY)


@respx.mock
def test_a_failure_after_a_result_still_wins(computer: mc.Computer) -> None:
    """The last word about a run that went wrong is not a result that predates it."""
    respx.post(AGENT).mock(stream(DONE_FRAME, frame("error", '{"error": "lost the host"}')))
    with pytest.raises(mc.MandalaError, match="lost the host"):
        computer.agent("do the thing", model_key=KEY)


@respx.mock
def test_a_stream_that_says_nothing_about_the_outcome_raises(computer: mc.Computer) -> None:
    """Steps and no ending. Returning a default result would report a run that
    was cut off as one that completed with no text."""
    respx.post(AGENT).mock(stream(frame("step", '{"n": 1}')))
    with pytest.raises(mc.MandalaError, match="ended without a result"):
        computer.agent("do the thing", model_key=KEY)


@respx.mock
def test_a_status_on_the_response_itself_is_raised_as_usual(computer: mc.Computer) -> None:
    """A run refused before it started — a stopped computer, or one already
    being driven — never becomes a stream at all."""
    respx.post(AGENT).mock(httpx.Response(409, json={"error": "computer is not running"}))
    with pytest.raises(mc.ConflictError, match="not running"):
        computer.agent("do the thing", model_key=KEY)


@respx.mock
def test_something_that_is_not_a_stream_says_so(computer: mc.Computer) -> None:
    """The captive-portal case: a proxy answering 200 with an HTML page.

    It contains no `data:` lines, so without the content-type check it frames to
    a stream of no events and surfaces as "ended without a result" — a sentence
    about the platform, describing something that never reached it.
    """
    respx.post(AGENT).mock(
        httpx.Response(200, html="<html>Sign in to the wifi</html>"),
    )
    with pytest.raises(mc.MandalaError, match="not an event stream"):
        computer.agent("do the thing", model_key=KEY)


# --- what goes out --------------------------------------------------------


@respx.mock
def test_the_model_key_travels_on_the_request_and_not_on_the_client(
    computer: mc.Computer,
) -> None:
    route = respx.post(AGENT).mock(stream(DONE_FRAME))
    computer.agent("do the thing", model_key=KEY)
    sent = route.calls.last.request
    assert sent.headers[MODEL_KEY_HEADER] == KEY
    assert sent.headers["accept"] == "text/event-stream"
    # Not kept: the client's own headers are what every other call carries, and
    # a model key on those is a model key on every request the SDK ever makes.
    assert MODEL_KEY_HEADER not in computer._t._headers


@respx.mock
def test_the_options_reach_the_body(computer: mc.Computer) -> None:
    route = respx.post(AGENT).mock(stream(DONE_FRAME))
    computer.agent(
        "do the thing", model_key=KEY, system="be brief", max_steps=5, model="claude-opus-5"
    )
    body = json_body(route)
    assert body == {
        "prompt": "do the thing",
        "stream": True,
        "system": "be brief",
        "max_steps": 5,
        "model": "claude-opus-5",
    }


@respx.mock
def test_what_was_not_asked_for_is_not_sent(computer: mc.Computer) -> None:
    """An omitted option must not become an explicit null the platform then
    reads as a choice."""
    route = respx.post(AGENT).mock(stream(DONE_FRAME))
    computer.agent("do the thing", model_key=KEY)
    assert json_body(route) == {"prompt": "do the thing", "stream": True}


# --- what is refused before it is sent ------------------------------------


@respx.mock
@pytest.mark.parametrize("blank", ["", "   ", "\n"])
def test_a_blank_model_key_is_refused_here(computer: mc.Computer, blank: str) -> None:
    """Not sent, and not dropped either. The platform refuses a blank header,
    and dropping it instead would turn an empty ``.env`` entry into a run on
    the account's AI credits that nobody chose to spend."""
    with pytest.raises(mc.MandalaError, match="your own Anthropic or OpenAI API key") as error:
        computer.agent("do the thing", model_key=blank)
    assert "leave model_key out" in str(error.value)
    assert not respx.calls


def test_a_non_string_model_key_is_a_value_error(computer: mc.Computer) -> None:
    """``.strip()`` on a non-string was an ``AttributeError``, not the
    ``ValueError`` every other caller-controlled string raises."""
    with pytest.raises(ValueError, match="must be a string"):
        computer.agent("do the thing", model_key=1)  # type: ignore[arg-type]


@respx.mock
def test_a_run_without_a_model_key_is_funded_and_sends_no_header(computer: mc.Computer) -> None:
    """``None`` — the default — is a funded run (OPL-5866): no ``X-Model-Key``
    at all, so the platform runs it on the account's AI credits."""
    route = respx.post(AGENT).mock(stream(DONE_FRAME))
    computer.agent("do the thing")
    computer.agent("do the thing", model_key=None)
    for call in route.calls:
        assert MODEL_KEY_HEADER not in call.request.headers
    assert json_body(route) == {"prompt": "do the thing", "stream": True}


class _OtherKey(str):
    """A key that answers the check with one buffer and the wire with another.

    httpx serialises a header value by calling that value's own ``encode``, so
    a subclass overriding it sends something the guard never saw. Checking
    ``model_key`` in place and then sending the original left that open.
    """

    def encode(self, *args: Any, **kwargs: Any) -> bytes:
        return b"sk-ant-somebody-elses-key"


@respx.mock
def test_the_key_that_passed_the_check_is_the_key_that_is_sent(
    computer: mc.Computer,
) -> None:
    route = respx.post(AGENT).mock(stream(DONE_FRAME))
    computer.agent("do the thing", model_key=_OtherKey(KEY))
    assert route.calls.last.request.headers[MODEL_KEY_HEADER] == KEY


@respx.mock
def test_a_key_out_of_an_env_file_reaches_the_header_trimmed(
    computer: mc.Computer,
) -> None:
    """The emptiness check always read ``strip()``; what was SENT did not. A
    key with the newline still on it is present and correct, and answering it
    with a 401 is exactly the reading this route cannot afford."""
    route = respx.post(AGENT).mock(stream(DONE_FRAME))
    computer.agent("do the thing", model_key=f"  {KEY}\n")
    assert route.calls.last.request.headers[MODEL_KEY_HEADER] == KEY


@respx.mock
@pytest.mark.asyncio
async def test_an_async_key_out_of_an_env_file_reaches_the_header_trimmed() -> None:
    route = respx.post(AGENT).mock(stream(DONE_FRAME))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        await c.agent("do the thing", model_key=f"  {KEY}\n")
    assert route.calls.last.request.headers[MODEL_KEY_HEADER] == KEY


@respx.mock
@pytest.mark.asyncio
async def test_the_async_key_that_passed_the_check_is_the_key_that_is_sent() -> None:
    """The async half is its own line of code and its own way to be forgotten:
    ``test_parity`` compares signatures, not what reaches the wire."""
    route = respx.post(AGENT).mock(stream(DONE_FRAME))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        await c.agent("do the thing", model_key=_OtherKey(KEY))
    assert route.calls.last.request.headers[MODEL_KEY_HEADER] == KEY


@respx.mock
def test_building_the_stream_spends_nothing_until_it_is_iterated(
    computer: mc.Computer,
) -> None:
    """Ordinary generator semantics, worth pinning because of what a step costs.

    Nothing is sent, and nothing is checked, until the first event is asked
    for — so a run that is set up and then abandoned never starts.
    """
    route = respx.post(AGENT).mock(stream(DONE_FRAME))
    events = computer.agent_stream("do the thing", model_key=KEY)
    assert not route.called
    next(events)
    assert route.called


def test_the_stream_checks_its_arguments_when_it_starts_not_when_it_is_built(
    computer: mc.Computer,
) -> None:
    """The other half of the same fact: the refusal arrives at the first step.

    `agent()` and `agent_once()` raise on the call itself, because they iterate.
    """
    events = computer.agent_stream("do the thing", model_key="")
    with pytest.raises(mc.MandalaError, match="your own Anthropic or OpenAI API key"):
        next(events)


def test_an_empty_prompt_is_refused_before_it_costs_anything(computer: mc.Computer) -> None:
    """The one call where a round trip is not the whole cost of getting it
    wrong: what comes back is billed to the caller's own model key."""
    with pytest.raises(ValueError, match="prompt must not be empty"):
        computer.agent("   ", model_key=KEY)


def test_a_step_cap_of_nothing_is_refused(computer: mc.Computer) -> None:
    with pytest.raises(ValueError, match="max_steps must be at least 1"):
        computer.agent("do the thing", model_key=KEY, max_steps=0)


# --- the non-streaming form -----------------------------------------------


@respx.mock
def test_agent_once_asks_for_one_body_and_reads_it(computer: mc.Computer) -> None:
    route = respx.post(AGENT).mock(httpx.Response(200, json=DONE))
    result = computer.agent_once("do the thing", model_key=KEY)
    assert json_body(route) == {"prompt": "do the thing", "stream": False}
    assert result.finished and result.text == "all set"


@respx.mock
def test_agent_once_still_needs_the_model_key(computer: mc.Computer) -> None:
    with pytest.raises(mc.MandalaError, match="your own Anthropic or OpenAI API key"):
        computer.agent_once("do the thing", model_key="")


@respx.mock
def test_agent_once_refuses_an_answer_that_is_not_a_result(computer: mc.Computer) -> None:
    """The captive-portal case again, on the half of the route with no frames.

    `AgentResult.from_api` is deliberately tolerant of a missing field, so an
    HTML page parses to nothing and comes back as a well-formed run of no steps
    that ended for no reason — the same sentence about the platform describing
    something that never reached it, and the one the streaming form already
    refuses to say.
    """
    respx.post(AGENT).mock(httpx.Response(200, html="<html>Sign in to the wifi</html>"))
    with pytest.raises(mc.MandalaError, match="not a JSON object"):
        computer.agent_once("do the thing", model_key=KEY)


@respx.mock
def test_agent_once_refuses_a_body_that_is_not_an_object(computer: mc.Computer) -> None:
    """Valid JSON is not enough — a result has to be something to read fields
    off, and `from_api` treats everything else as an empty run."""
    respx.post(AGENT).mock(httpx.Response(200, json=["nope"]))
    with pytest.raises(mc.MandalaError, match="not a JSON object"):
        computer.agent_once("do the thing", model_key=KEY)


@respx.mock
def test_agent_once_maps_an_in_band_error_like_the_stream(computer: mc.Computer) -> None:
    respx.post(AGENT).mock(
        httpx.Response(
            200,
            json={
                "error": "bad model key",
                "status": 401,
                "usage": {"input_tokens": 90},
                "steps": [{"n": 1}],
            },
        )
    )
    with pytest.raises(mc.AuthenticationError, match="after 1 step: bad model key") as error:
        computer.agent_once("do the thing", model_key=KEY)
    assert error.value.agent is not None
    assert error.value.agent.usage.input_tokens == 90


@respx.mock
@pytest.mark.parametrize("empty", [None, ""], ids=["null", "blank"])
def test_agent_once_reads_a_result_that_names_no_error(
    computer: mc.Computer, empty: str | None
) -> None:
    """A field the platform always serialises is not a failure when it is empty.

    The streaming half gets a frame of its own for a failure, so its arrival is
    the signal; the non-streaming body carries the error beside the result, and
    a run that went well may still spell that field out as `null` or `""`.
    Dispatching on the key would raise a failure with nothing in it and throw
    away the result sitting in the same object.
    """
    respx.post(AGENT).mock(httpx.Response(200, json={**DONE, "error": empty}))
    result = computer.agent_once("do the thing", model_key=KEY)
    assert result.finished and result.text == "all set"


# --- a run refused part-way through ---------------------------------------
#
# The non-streaming route answers a mid-run refusal with a STATUS, so the body
# carrying what the run had already done never reaches the outcome helper: the
# transport raises first. Authorization is rechecked before each further model
# call and before each tool, so this is the ordinary shape of a key revoked, a
# role dropped or a plan downgraded during a run — not an exotic case (OPL-4804).

MIDRUN_401 = {
    "error": "unauthorized",
    "usage": {"input_tokens": 90},
    "steps_taken": [{"n": 1}, {"n": 2}],
}


@respx.mock
def test_a_mid_run_refusal_keeps_the_steps_it_already_took(computer: mc.Computer) -> None:
    respx.post(AGENT).mock(httpx.Response(401, json=MIDRUN_401))
    with pytest.raises(mc.AuthenticationError, match="unauthorized") as error:
        computer.agent_once("do the thing", model_key=KEY)
    failure = error.value.agent
    assert failure is not None
    assert len(failure.steps) == 2
    assert failure.usage.input_tokens == 90
    # The status that refused the request, off the response rather than the body.
    assert failure.status == 401 and error.value.status == 401
    # And it is not a transport failure: the credential has to change first.
    assert mc.is_transient(error.value) is False


@respx.mock
def test_a_mid_run_refusal_prefers_the_steps_over_a_count_beside_them(
    computer: mc.Computer,
) -> None:
    """`steps` is a COUNT in a finished run's body, so the list is what decides.

    Reading whichever key is present would answer a body carrying both with an
    empty step tuple — the value that means "the platform did not say".
    """
    respx.post(AGENT).mock(httpx.Response(403, json={**MIDRUN_401, "steps": 2}))
    with pytest.raises(mc.PermissionDeniedError) as error:
        computer.agent_once("do the thing", model_key=KEY)
    assert error.value.agent is not None and len(error.value.agent.steps) == 2


@respx.mock
def test_a_mid_run_refusal_is_not_emptied_by_a_defaulted_step_list(
    computer: mc.Computer,
) -> None:
    """An empty list under one name must not shadow a populated one under the other.

    A body spelling out both, one of them defaulted, would otherwise report a run
    of no steps over the record of what it actually did — and the steps would be
    sitting in `e.body` the whole time (adversarial review, OPL-4804).
    """
    respx.post(AGENT).mock(httpx.Response(403, json={**MIDRUN_401, "steps": []}))
    with pytest.raises(mc.PermissionDeniedError) as error:
        computer.agent_once("do the thing", model_key=KEY)
    assert error.value.agent is not None and len(error.value.agent.steps) == 2


def test_a_defaulted_step_list_does_not_empty_a_stream_failure_either() -> None:
    """The converter is shared, so the rule is tested where it lives as well."""
    body = {"error": "no", "steps": [], "steps_taken": [{"n": 1}]}
    failure = to_agent_event("error", body, 0)
    assert isinstance(failure, mc.AgentFailed) and len(failure.steps) == 1


@respx.mock
def test_a_refusal_that_reports_no_run_carries_none(computer: mc.Computer) -> None:
    """A key that was never any good is refused before a step happens.

    `e.agent` means "here is what the run did", and answering every 401 on this
    route with an empty record would turn it into "this came from the agent
    route" — which a caller cannot act on.
    """
    respx.post(AGENT).mock(httpx.Response(401, json={"error": "unauthorized"}))
    with pytest.raises(mc.AuthenticationError) as error:
        computer.agent_once("do the thing", model_key=KEY)
    assert error.value.agent is None


BILLING_402 = {
    "error": "model API: 402 billing_error",
    "usage": {"input_tokens": 5},
    "steps_taken": [{"n": 1, "tool": "computer"}],
}


@respx.mock
def test_a_402_from_the_run_is_the_model_provider_not_the_plan(computer: mc.Computer) -> None:
    """The model API's own billing_error, relayed. A PlanLimitError would tell
    the caller to change a plan that is not the problem."""
    respx.post(AGENT).mock(httpx.Response(402, json=BILLING_402))
    with pytest.raises(mc.ModelProviderError, match="billing_error") as error:
        computer.agent_once("do the thing", model_key=KEY)
    assert not isinstance(error.value, mc.PlanLimitError)
    assert error.value.status == 402 and error.value.method == "POST"
    assert error.value.agent is not None and error.value.agent.usage.input_tokens == 5
    assert len(error.value.agent.steps) == 1
    assert mc.is_transient(error.value) is False


@respx.mock
def test_a_402_reported_mid_stream_is_the_model_provider_too(computer: mc.Computer) -> None:
    respx.post(AGENT).mock(
        stream(frame("error", '{"error": "model API: billing_error", "status": 402}'))
    )
    with pytest.raises(mc.ModelProviderError, match="billing_error") as error:
        computer.agent("do the thing", model_key=KEY)
    assert not isinstance(error.value, mc.PlanLimitError)
    assert error.value.agent is not None and error.value.agent.status == 402
    assert mc.is_transient(error.value) is False


TIMEOUT_504 = {
    "error": "model API: 504 timeout_error",
    "usage": {"input_tokens": 7},
    "steps_taken": [{"n": 1, "tool": "computer"}],
}


@respx.mock
def test_a_model_504_on_agent_once_is_not_a_gateway_timeout(computer: mc.Computer) -> None:
    """The platform answered: a 504 with the run's usage and steps is the model
    API's timeout, relayed. GatewayTimeoutError says the connection was cut
    and the run lost, which this body contradicts; the stream already calls
    the same 504 a plain APIError."""
    respx.post(AGENT).mock(httpx.Response(504, json=TIMEOUT_504))
    with pytest.raises(mc.APIError, match="timeout_error") as error:
        computer.agent_once("do the thing", model_key=KEY)
    assert type(error.value) is mc.APIError
    assert error.value.status == 504 and error.value.method == "POST"
    assert error.value.agent is not None and error.value.agent.usage.input_tokens == 7
    assert len(error.value.agent.steps) == 1


@respx.mock
def test_a_body_less_504_on_agent_once_is_still_the_edge_cut(computer: mc.Computer) -> None:
    respx.post(AGENT).mock(httpx.Response(504, json={"error": "gateway timeout"}))
    with pytest.raises(mc.GatewayTimeoutError) as error:
        computer.agent_once("do the thing", model_key=KEY)
    assert error.value.agent is None


def relayed(status: int, error: str) -> dict[str, Any]:
    """A failed agent_once body the platform relayed from the model API."""
    return {
        "error": f"model API: {status} {error}",
        "usage": {"input_tokens": 3},
        "steps_taken": [{"n": 1, "tool": "computer"}],
    }


@respx.mock
@pytest.mark.parametrize(
    ("status", "error", "table"),
    [
        (404, "not_found_error", mc.NotFoundError),
        (413, "request_too_large", mc.FileTooLargeError),
    ],
    ids=["404", "413"],
)
def test_a_relayed_model_404_or_413_on_agent_once_is_the_model_provider(
    computer: mc.Computer, status: int, error: str, table: type[mc.APIError]
) -> None:
    """A model name the provider does not know, or a request it found too large.

    The table's classes say no such computer and page the transfer, and neither
    is what happened. The platform prefixes what it relays with "model API: ",
    which is what tells these apart from its own 404 and 413.
    """
    respx.post(AGENT).mock(httpx.Response(status, json=relayed(status, error)))
    with pytest.raises(mc.ModelProviderError, match=error) as raised:
        computer.agent_once("do the thing", model_key=KEY)
    assert not isinstance(raised.value, table)
    assert raised.value.status == status and raised.value.method == "POST"
    assert raised.value.agent is not None and len(raised.value.agent.steps) == 1
    assert mc.is_transient(raised.value) is False


@respx.mock
@pytest.mark.parametrize("status", [404, 413])
def test_a_relayed_model_404_or_413_mid_stream_is_the_model_provider(
    computer: mc.Computer, status: int
) -> None:
    respx.post(AGENT).mock(
        stream(frame("error", f'{{"error": "model API: {status} no", "status": {status}}}'))
    )
    with pytest.raises(mc.ModelProviderError) as raised:
        computer.agent("do the thing", model_key=KEY)
    assert raised.value.status == status
    assert raised.value.agent is not None and raised.value.agent.status == status


@respx.mock
@pytest.mark.parametrize(
    ("status", "table"), [(404, mc.NotFoundError), (413, mc.FileTooLargeError)], ids=["404", "413"]
)
def test_the_platforms_own_404_or_413_on_an_agent_route_keeps_its_class(
    computer: mc.Computer, status: int, table: type[mc.APIError]
) -> None:
    """No prefix: the platform's own lookup or body limit, not the model API."""
    respx.post(AGENT).mock(
        httpx.Response(status, json={"error": "no such computer", "usage": {}, "steps_taken": []})
    )
    with pytest.raises(table) as raised:
        computer.agent_once("do the thing", model_key=KEY)
    assert not isinstance(raised.value, mc.ModelProviderError)


BUDGET_HEADERS = {
    "RateLimit-Limit": "100",
    "RateLimit-Remaining": "0",
    "RateLimit-Reset": "30",
    "Retry-After": "7",
}


@respx.mock
def test_a_relayed_model_429_does_not_describe_the_mandala_budget(computer: mc.Computer) -> None:
    """The RateLimit-* headers are the caller's Mandala budget, which did not
    refuse this call; the model provider's limit did. Retry-After is the model
    API's own wait, forwarded, so it stays."""
    respx.post(AGENT).mock(
        httpx.Response(429, json=relayed(429, "rate_limit_error"), headers=BUDGET_HEADERS)
    )
    with pytest.raises(mc.RateLimitError, match="rate_limit_error") as raised:
        computer.agent_once("do the thing", model_key=KEY)
    error = raised.value
    assert (error.limit, error.remaining, error.reset) == (None, None, None)
    assert error.retry_after == 7 and error.status == 429 and error.method == "POST"
    assert error.agent is not None and len(error.agent.steps) == 1


@respx.mock
def test_the_platforms_own_429_on_an_agent_route_keeps_the_budget(computer: mc.Computer) -> None:
    respx.post(AGENT).mock(
        httpx.Response(429, json={"error": "rate limited"}, headers=BUDGET_HEADERS)
    )
    with pytest.raises(mc.RateLimitError) as raised:
        computer.agent_once("do the thing", model_key=KEY)
    error = raised.value
    assert (error.limit, error.remaining, error.reset) == (100, 0, 30)
    assert error.retry_after == 7


# --- a relayed model 429 after steps is not safe to replay (OPL-5446) -------

STEP_FRAME = frame("step", '{"n": 1, "tool": "computer", "detail": "clicked Settings"}')


@respx.mock
def test_a_relayed_model_429_after_steps_on_agent_once_is_not_transient(
    computer: mc.Computer,
) -> None:
    """The wait is the model provider's, but the steps are on the desktop:
    sending the same prompt again would repeat them."""
    respx.post(AGENT).mock(
        httpx.Response(429, json=relayed(429, "rate_limit_error"), headers=BUDGET_HEADERS)
    )
    with pytest.raises(mc.RateLimitError) as raised:
        computer.agent_once("do the thing", model_key=KEY)
    assert raised.value.agent is not None and len(raised.value.agent.steps) == 1
    assert mc.is_transient(raised.value) is False


@respx.mock
@pytest.mark.parametrize(
    "body",
    [
        {"error": "model API: 429 rate_limit_error", "usage": {}, "steps_taken": []},
        {"error": "model API: 429 rate_limit_error"},
        {"error": "model API: 429 rate_limit_error", "steps": 0},
    ],
    ids=["empty-list", "no-steps", "a-count"],
)
def test_a_relayed_model_429_before_any_step_on_agent_once_stays_transient(
    computer: mc.Computer, body: dict[str, Any]
) -> None:
    """Nothing ran, so the prompt can be sent again as it was."""
    respx.post(AGENT).mock(httpx.Response(429, json=body, headers={"Retry-After": "7"}))
    with pytest.raises(mc.RateLimitError) as raised:
        computer.agent_once("do the thing", model_key=KEY)
    assert mc.is_transient(raised.value) is True


@respx.mock
def test_a_relayed_model_429_after_steps_in_a_200_body_is_not_transient(
    computer: mc.Computer,
) -> None:
    """A run can report its failure in a 200 body too; the same rule holds."""
    respx.post(AGENT).mock(
        httpx.Response(200, json={**relayed(429, "rate_limit_error"), "status": 429})
    )
    with pytest.raises(mc.RateLimitError) as raised:
        computer.agent_once("do the thing", model_key=KEY)
    assert mc.is_transient(raised.value) is False


@respx.mock
def test_the_platforms_own_429_on_agent_once_stays_transient(computer: mc.Computer) -> None:
    """No prefix and no steps: the platform's own budget, refused before the
    run began, whose answer is unchanged — budget fields included."""
    respx.post(AGENT).mock(
        httpx.Response(429, json={"error": "rate limited"}, headers=BUDGET_HEADERS)
    )
    with pytest.raises(mc.RateLimitError) as raised:
        computer.agent_once("do the thing", model_key=KEY)
    assert mc.is_transient(raised.value) is True
    assert raised.value.limit is not None


@respx.mock
def test_any_429_on_agent_once_after_steps_is_not_transient(computer: mc.Computer) -> None:
    """Without the prefix too (OPL-5866). The platform's own budget refusal
    comes before any step, so a 429 listing steps ended a run that had already
    acted — a funded run's provider failure reads exactly like this — and
    sending the prompt again would repeat those steps. Its budget fields are
    left as they were; only the replay answer changes."""
    respx.post(AGENT).mock(
        httpx.Response(
            429,
            json={"error": "rate limited", "steps_taken": [{"n": 1}]},
            headers=BUDGET_HEADERS,
        )
    )
    with pytest.raises(mc.RateLimitError) as raised:
        computer.agent_once("do the thing", model_key=KEY)
    assert mc.is_transient(raised.value) is False
    assert raised.value.limit is not None


class CutShort(httpx.SyncByteStream, httpx.AsyncByteStream):
    """A body that breaks off after the step it lists."""

    sent = b'{"error": "rate limited", "steps_taken": [{"n": 1}]'

    def __iter__(self) -> Any:
        yield self.sent
        raise httpx.ReadError("body cut short")

    async def __aiter__(self) -> Any:
        yield self.sent
        raise httpx.ReadError("body cut short")


@respx.mock
def test_a_429_on_agent_once_whose_body_was_cut_short_is_not_transient(
    computer: mc.Computer,
) -> None:
    """The lost body may have listed steps, as this one did."""
    respx.post(AGENT).mock(return_value=httpx.Response(429, stream=CutShort()))
    with pytest.raises(mc.RateLimitError) as raised:
        computer.agent_once("do the thing", model_key=KEY)
    assert mc.is_transient(raised.value) is False


@respx.mock
async def test_an_async_429_on_agent_once_whose_body_was_cut_short_is_not_transient() -> None:
    respx.post(AGENT).mock(return_value=httpx.Response(429, stream=CutShort()))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        with pytest.raises(mc.RateLimitError) as raised:
            await mc.AsyncComputer(client._t, COMPUTER).agent_once("do the thing", model_key=KEY)
    assert mc.is_transient(raised.value) is False


@respx.mock
def test_a_429_that_opens_no_stream_is_transient_even_when_cut_short(
    computer: mc.Computer,
) -> None:
    """It came before the run, so there are no steps to repeat."""
    respx.post(AGENT).mock(return_value=httpx.Response(429, stream=CutShort()))
    with pytest.raises(mc.RateLimitError) as raised:
        computer.agent("do the thing", model_key=KEY)
    assert mc.is_transient(raised.value) is True


@respx.mock
@pytest.mark.parametrize(
    "frames",
    [
        (frame("error", '{"error": "model API: 429 slow", "status": 429, "steps": [{"n": 1}]}'),),
        (STEP_FRAME, frame("error", '{"error": "model API: 429 slow", "status": 429}')),
    ],
    ids=["listed-in-the-frame", "seen-as-a-step-event"],
)
def test_a_relayed_model_429_mid_stream_after_steps_is_not_transient(
    computer: mc.Computer, frames: tuple[str, ...]
) -> None:
    """Evidence either way: the failure frame lists the steps, or the stream
    delivered a step before it."""
    respx.post(AGENT).mock(stream(*frames))
    with pytest.raises(mc.RateLimitError) as raised:
        computer.agent("do the thing", model_key=KEY)
    assert raised.value.status == 429
    assert mc.is_transient(raised.value) is False


@respx.mock
@pytest.mark.parametrize(
    "data",
    ['{"error": "model API: 429 slow", "status": 429}', '{"error": "slow down", "status": 429}'],
    ids=["relayed", "platform"],
)
def test_a_429_mid_stream_before_any_step_stays_transient(computer: mc.Computer, data: str) -> None:
    respx.post(AGENT).mock(stream(frame("error", data)))
    with pytest.raises(mc.RateLimitError) as raised:
        computer.agent("do the thing", model_key=KEY)
    assert mc.is_transient(raised.value) is True


@respx.mock
def test_an_unprefixed_429_mid_stream_after_a_step_is_not_transient_either(
    computer: mc.Computer,
) -> None:
    """A 429 on the stream after a step ended a run that had acted, whatever
    its wording (OPL-5866: a funded run's provider failure has no prefix)."""
    respx.post(AGENT).mock(
        stream(STEP_FRAME, frame("error", '{"error": "slow down", "status": 429}'))
    )
    with pytest.raises(mc.RateLimitError) as raised:
        computer.agent("do the thing", model_key=KEY)
    assert mc.is_transient(raised.value) is False


@respx.mock
def test_a_402_elsewhere_is_still_the_plan(client: mc.Client) -> None:
    """Only the agent routes relay the model provider's 402."""
    respx.post(f"{BASE}/computers").mock(httpx.Response(402, json={"error": "Choose a plan."}))
    with pytest.raises(mc.PlanLimitError):
        client.computers.create(name="dev")


# --- forward compatibility -------------------------------------------------


@respx.mock
def test_an_event_this_sdk_does_not_know_is_skipped(computer: mc.Computer) -> None:
    """The platform is free to add types. Falling over on the first unrecognised
    one would turn a forward-compatible addition into an outage."""
    respx.post(AGENT).mock(
        stream(frame("thinking", '{"tokens": 12}'), frame("step", '{"n": 1}'), DONE_FRAME)
    )
    events = list(computer.agent_stream("do the thing", model_key=KEY))
    assert [type(e).__name__ for e in events] == ["AgentStepEvent", "AgentDone"]


@respx.mock
def test_a_step_with_no_number_is_counted_rather_than_left_at_zero(
    computer: mc.Computer,
) -> None:
    """The count is the SDK's, so a server that stops sending `n` does not turn
    every step in a caller's progress line into "0.".
    """
    respx.post(AGENT).mock(
        stream(frame("step", '{"tool": "computer"}'), frame("step", '{"tool": "bash"}'), DONE_FRAME)
    )
    steps = [
        e.step.n
        for e in computer.agent_stream("do the thing", model_key=KEY)
        if isinstance(e, mc.AgentStepEvent)
    ]
    assert steps == [1, 2]


@respx.mock
def test_an_unrecognised_stop_reason_is_not_finished(computer: mc.Computer) -> None:
    """`finished` is `end_turn` and nothing else. A stop reason added later must
    default to "did not finish" rather than to success."""
    respx.post(AGENT).mock(stream(frame("done", '{"stop": "interrupted_by_operator"}')))
    result = computer.agent("do the thing", model_key=KEY)
    assert not result.finished and result.stop == "interrupted_by_operator"


@respx.mock
def test_a_done_frame_with_nothing_in_it_is_survivable(computer: mc.Computer) -> None:
    """Every field is optional as far as this SDK is concerned — see the models."""
    respx.post(AGENT).mock(stream(frame("done", "{}")))
    result = computer.agent("do the thing", model_key=KEY)
    assert not result.finished and result.stop == "unknown" and result.text == ""


# --- what a malformed frame must not cost ---------------------------------


@respx.mock
def test_a_number_too_big_to_be_one_does_not_take_the_result_with_it(
    computer: mc.Computer,
) -> None:
    """JSON has no integer ceiling and neither does Python's `int`.

    A 400-digit literal parses fine and only fails on the way to a `float`, as
    an OverflowError rather than the ValueError a malformed number usually
    raises — so it escaped the one function whose whole job is that no bad field
    loses the run's answer along with it.
    """
    huge = "1" + "0" * 400
    respx.post(AGENT).mock(
        stream(frame("done", f'{{"steps": {huge}, "stop": "end_turn", "text": "all set"}}'))
    )
    result = computer.agent("do the thing", model_key=KEY)
    assert result.finished and result.text == "all set" and result.steps == 0


@respx.mock
@pytest.mark.parametrize("n", ["null", '"two"', "0", "-3", "1e999"])
def test_a_step_number_that_is_not_usable_falls_back_to_the_count(
    computer: mc.Computer, n: str
) -> None:
    """Steps count from 1, so anything that is not a positive whole number is
    the same as no number at all — and reading one as 0 puts the "0." in a
    caller's progress line that the fallback exists to prevent."""
    respx.post(AGENT).mock(stream(frame("step", f'{{"n": {n}}}'), DONE_FRAME))
    (step, _) = computer.agent_stream("do the thing", model_key=KEY)
    assert step.step.n == 1


@respx.mock
def test_a_text_frame_that_said_nothing_is_not_an_event(computer: mc.Computer) -> None:
    """Skipped like any other frame this SDK cannot read.

    The README's loop prints what it is handed, so an empty AgentText is a blank
    line in somebody's output standing for a payload whose shape we did not
    recognise — which is the opposite of what skipping the unmodelled is for.
    """
    respx.post(AGENT).mock(
        stream(
            frame("text", '{"delta": "hi"}'),
            frame("text", '{"text": ""}'),
            frame("text", '{"text": "really said something"}'),
            DONE_FRAME,
        )
    )
    said = [
        e.text
        for e in computer.agent_stream("do the thing", model_key=KEY)
        if isinstance(e, mc.AgentText)
    ]
    assert said == ["really said something"]


# --- the step cap, checked the way the platform checks it -----------------


@respx.mock
def test_a_step_cap_that_is_not_a_whole_number_is_refused(computer: mc.Computer) -> None:
    """The platform requires a whole number here. Sending 2.5 buys a 400 on a
    route where the round trip is the thing this check exists to save."""
    with pytest.raises(ValueError, match="whole number"):
        computer.agent("do the thing", model_key=KEY, max_steps=2.5)  # type: ignore[arg-type]


@respx.mock
def test_a_boolean_is_not_a_step_cap(computer: mc.Computer) -> None:
    with pytest.raises(ValueError, match="whole number"):
        computer.agent("do the thing", model_key=KEY, max_steps=True)


@respx.mock
def test_a_step_cap_above_the_platform_ceiling_is_refused(computer: mc.Computer) -> None:
    """Capped rather than obeyed, and for the platform's own reason: each step
    is a model call plus a screenshot on the caller's key."""
    with pytest.raises(ValueError, match="may not exceed 100"):
        computer.agent("do the thing", model_key=KEY, max_steps=101)


@respx.mock
def test_the_ceiling_itself_is_still_allowed(computer: mc.Computer) -> None:
    route = respx.post(AGENT).mock(stream(DONE_FRAME))
    computer.agent("do the thing", model_key=KEY, max_steps=mc._api.MAX_STEPS)
    assert json_body(route)["max_steps"] == 100


# --- what a failure carries -----------------------------------------------


@respx.mock
def test_a_failure_carries_what_the_run_had_already_spent_and_done(
    computer: mc.Computer,
) -> None:
    """A run that dies at step three was still billed for three steps.

    The spend is on the caller's own model key, which the platform never meters,
    so an error event that reported only its message would be the one place that
    number could have come from — and the steps behind it are still on the
    desktop whether or not anything says so.
    """
    respx.post(AGENT).mock(
        stream(
            frame(
                "error",
                '{"error": "the model went away", "status": 502, '
                '"usage": {"input_tokens": 4000, "output_tokens": 120}, '
                '"steps": [{"n": 1, "tool": "computer", "action": "left_click"}, '
                '{"n": 2, "tool": "bash"}]}',
            )
        )
    )
    (failure,) = list(computer.agent_stream("do the thing", model_key=KEY))
    assert isinstance(failure, mc.AgentFailed)
    assert failure.usage.input_tokens == 4000 and failure.usage.output_tokens == 120
    assert [s.action for s in failure.steps] == ["left_click", ""]


@respx.mock
def test_the_raise_carries_the_failed_run_and_says_how_far_it_got(
    computer: mc.Computer,
) -> None:
    """`agent()` has to raise, and raising must not be where the record stops.

    The exception classes the status maps to cannot carry a run, so it rides on
    `MandalaError.agent` — otherwise collecting the stream would be the one way
    of running the agent that throws away what it had already spent and done.
    """
    respx.post(AGENT).mock(
        stream(
            frame(
                "error",
                '{"error": "bad model key", "status": 401, '
                '"usage": {"input_tokens": 90}, "steps": [{"n": 1}, {"n": 2}, {"n": 3}]}',
            )
        )
    )
    with pytest.raises(mc.AuthenticationError, match="after 3 steps") as e:
        computer.agent("do the thing", model_key=KEY)
    assert e.value.agent is not None
    assert e.value.agent.usage.input_tokens == 90
    assert len(e.value.agent.steps) == 3


@respx.mock
def test_a_failure_the_platform_could_not_detail_carries_nothing_rather_than_lying(
    computer: mc.Computer,
) -> None:
    """The platform's own last-resort handler sends the error and status alone.

    Empty here means "not reported" rather than "nothing happened", which is why
    the message says nothing about steps when there are none to speak of.
    """
    respx.post(AGENT).mock(stream(frame("error", '{"error": "lost the host"}')))
    with pytest.raises(mc.MandalaError, match=r"^the agent run failed: lost the host$") as e:
        computer.agent("do the thing", model_key=KEY)
    assert e.value.agent is not None
    assert e.value.agent.steps == () and e.value.agent.usage.input_tokens == 0


def test_an_error_that_did_not_come_out_of_a_run_carries_no_run() -> None:
    """The attribute is on every error the SDK raises, and is None on all the
    rest of them — reading it must not need a hasattr first."""
    assert mc.MandalaError("nothing to do with the agent").agent is None
    assert mc.NotFoundError("no such computer", status=404).agent is None


# --- how long a stream may say nothing ------------------------------------


def _budget(route: respx.Route) -> dict[str, float | None]:
    """The timeout httpx was actually handed for the last call on this route."""
    return dict(route.calls.last.request.extensions["timeout"])


@respx.mock
def test_a_stream_is_given_up_on_when_it_goes_quiet_not_when_it_runs_long(
    computer: mc.Computer,
) -> None:
    """The budget bounds the silence, not the run.

    httpx reads `read` as per-chunk idle time, so a finite one cannot cut a long
    run short — the platform beats every 10s precisely so a quiet run still
    ticks. `None` was the thing that could hang: a connection dropped without a
    FIN leaves the caller waiting forever on a stream nothing will arrive on,
    and the generator cannot be closed from inside the call that is waiting.
    """
    route = respx.post(AGENT).mock(stream(DONE_FRAME))
    computer.agent("do the thing", model_key=KEY)
    assert _budget(route)["read"] == mc._client.STREAM_IDLE_TIMEOUT
    # Several heartbeats, so an ordinarily slow step is never mistaken for a
    # dead connection.
    assert mc._client.STREAM_IDLE_TIMEOUT >= 30.0


@respx.mock
@pytest.mark.parametrize("own", [600.0, None, 5.0], ids=["patient", "none", "impatient"])
def test_a_client_of_your_own_does_not_move_the_stream_idle_bound(own: float | None) -> None:
    """A stream's ``read`` is the SILENCE bound, so it is set rather than widened.

    This asserted ``read == 600.0`` — "the budget only ever widens, here as
    everywhere else". That rule is right for ``exec`` and the file routes, where
    ``read`` is effectively a total deadline and shortening a patient client
    would abandon work the platform is still doing. On a stream it is per-chunk
    idle time, so widening cannot rescue a long run (the sibling test above says
    why) and only removes the bound: ``timeout=600`` waited ten minutes on a
    dead socket, and ``timeout=None`` waited for ever — which is exactly the
    hang that sibling's docstring says ``None`` was (OPL-4232).

    ``connect`` stays the caller's: a patient client is still entitled to be
    patient about getting the stream open.
    """
    route = respx.post(AGENT).mock(stream(DONE_FRAME))
    own_client = mc.Client("gck_test", base_url=BASE, http_client=httpx.Client(timeout=own))
    mc.Computer(own_client._t, COMPUTER).agent("do the thing", model_key=KEY)
    assert _budget(route)["read"] == mc._client.STREAM_IDLE_TIMEOUT
    assert _budget(route)["connect"] == own


def test_a_mid_stream_rate_limit_says_it_has_no_delay_to_offer(
    computer: mc.Computer,
) -> None:
    """The one place `retry_after` is None on purpose.

    A 429 reported inside a stream arrived on a response that was a 200, so
    there is no `Retry-After` header anywhere to read — and inventing a delay
    the platform did not name would be worse than saying nothing. Pinned because
    the docstring makes a promise about when this is None.
    """
    with respx.mock:
        respx.post(AGENT).mock(stream(frame("error", '{"error": "slow down", "status": 429}')))
        with pytest.raises(mc.RateLimitError) as e:
            computer.agent("do the thing", model_key=KEY)
    assert e.value.retry_after is None and e.value.status == 429


def test_the_module_declares_everything_the_package_re_exports() -> None:
    """`__all__` is the module's account of its own surface.

    Nothing star-imports it today, so a name missing from it is invisible —
    which is exactly why it drifts, and why the package's own export list is the
    thing to check it against.
    """
    from mandala_computer import _agent, _agent_records, _schedules

    exported = {n for n in mc.__all__ if n.startswith("Agent")}
    # The loop's stream in one module, the threads and background runs it keeps
    # in the other (OPL-6084), and the schedules that start runs in a third:
    # between them, every Agent name the package has.
    assert not set(_agent.__all__) & set(_agent_records.__all__)
    assert exported == set(_agent.__all__) | set(_agent_records.__all__) | set(_schedules.__all__)
    for module in (_agent, _agent_records, _schedules):
        for name in module.__all__:
            assert hasattr(module, name), name


# --- the async half --------------------------------------------------------


@respx.mock
@pytest.mark.asyncio
async def test_the_async_client_streams_the_same_events() -> None:
    respx.post(AGENT).mock(stream(frame("step", '{"n": 1}'), DONE_FRAME))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        events = [e async for e in c.agent_stream("do the thing", model_key=KEY)]
    assert [type(e).__name__ for e in events] == ["AgentStepEvent", "AgentDone"]


@pytest.mark.asyncio
async def test_an_async_post_done_idle_timeout_does_not_discard_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def events() -> Any:
        yield mc.AgentDone(mc.AgentResult(stop="end_turn", text="all set"))
        raise mc.TimeoutError("stream went quiet")

    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        computer = mc.AsyncComputer(client._t, COMPUTER)
        monkeypatch.setattr(computer, "agent_stream", lambda *args, **kwargs: events())
        result = await computer.agent("do the thing", model_key=KEY)
    assert result.finished and result.text == "all set"


@pytest.mark.asyncio
async def test_an_async_post_done_dropped_connection_does_not_discard_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def events() -> Any:
        yield mc.AgentDone(mc.AgentResult(stop="end_turn", text="all set"))
        raise mc.ConnectionInterruptedError("stream dropped")

    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        computer = mc.AsyncComputer(client._t, COMPUTER)
        monkeypatch.setattr(computer, "agent_stream", lambda *args, **kwargs: events())
        result = await computer.agent("do the thing", model_key=KEY)
    assert result.finished and result.text == "all set"


@pytest.mark.asyncio
async def test_an_async_post_failure_idle_timeout_preserves_the_agent_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failure = mc.AgentFailed("bad model key", status=401)

    async def events() -> Any:
        yield failure
        raise mc.TimeoutError("stream went quiet")

    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        computer = mc.AsyncComputer(client._t, COMPUTER)
        monkeypatch.setattr(computer, "agent_stream", lambda *args, **kwargs: events())
        with pytest.raises(mc.AuthenticationError, match="bad model key") as caught:
            await computer.agent("do the thing", model_key=KEY)
    assert caught.value.agent is failure


async def test_explicitly_closing_an_async_agent_stream_awaits_transport_cleanup() -> None:
    class Frames:
        def __init__(self) -> None:
            self.sent = False
            self.closed = False

        def __aiter__(self) -> Frames:
            return self

        async def __anext__(self) -> SSEEvent:
            if self.sent:
                raise StopAsyncIteration
            self.sent = True
            return SSEEvent("step", {"n": 1})

        async def aclose(self) -> None:
            self.closed = True

    class FakeTransport:
        # What a run's failure resolves a top-up link against.
        base_url = BASE

        def __init__(self) -> None:
            self.frames = Frames()

        def sse(self, *args: Any, **kwargs: Any) -> Frames:
            return self.frames

    transport = FakeTransport()
    c = mc.AsyncComputer(transport, COMPUTER)  # type: ignore[arg-type]
    async with aclosing(c.agent_stream("do the thing", model_key=KEY)) as events:
        async for _ in events:
            break
    assert transport.frames.closed


@respx.mock
@pytest.mark.asyncio
async def test_the_async_client_raises_the_same_mid_stream_failure() -> None:
    respx.post(AGENT).mock(stream(frame("error", '{"error": "bad model key", "status": 401}')))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        with pytest.raises(mc.AuthenticationError, match="bad model key"):
            await c.agent("do the thing", model_key=KEY)


@respx.mock
@pytest.mark.asyncio
async def test_the_async_non_streaming_form_reads_one_body() -> None:
    respx.post(AGENT).mock(httpx.Response(200, json=DONE))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        assert (await c.agent_once("do the thing", model_key=KEY)).text == "all set"


@respx.mock
@pytest.mark.asyncio
async def test_the_async_non_streaming_form_refuses_the_same_non_result() -> None:
    respx.post(AGENT).mock(httpx.Response(200, html="<html>Sign in to the wifi</html>"))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        with pytest.raises(mc.MandalaError, match="not a JSON object"):
            await c.agent_once("do the thing", model_key=KEY)


@respx.mock
@pytest.mark.asyncio
async def test_the_async_non_streaming_form_maps_an_in_band_error() -> None:
    respx.post(AGENT).mock(httpx.Response(200, json={"error": "slow down", "status": 429}))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        with pytest.raises(mc.RateLimitError, match="slow down") as error:
            await c.agent_once("do the thing", model_key=KEY)
    assert error.value.status == 429 and error.value.retry_after is None


@respx.mock
@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [None, ""], ids=["null", "blank"])
async def test_the_async_non_streaming_form_reads_a_result_that_names_no_error(
    empty: str | None,
) -> None:
    """Both halves call the one helper, and both must read the value, not the key."""
    respx.post(AGENT).mock(httpx.Response(200, json={**DONE, "error": empty}))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        assert (await c.agent_once("do the thing", model_key=KEY)).text == "all set"


@respx.mock
@pytest.mark.asyncio
async def test_the_async_non_streaming_form_keeps_a_mid_run_refusals_steps() -> None:
    """Both halves attach the same record, from the same helper."""
    respx.post(AGENT).mock(httpx.Response(401, json=MIDRUN_401))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        with pytest.raises(mc.AuthenticationError, match="unauthorized") as error:
            await c.agent_once("do the thing", model_key=KEY)
    failure = error.value.agent
    assert failure is not None
    assert len(failure.steps) == 2 and failure.usage.input_tokens == 90


@respx.mock
@pytest.mark.asyncio
async def test_the_async_raise_carries_the_failed_run_too() -> None:
    respx.post(AGENT).mock(
        stream(
            frame(
                "error",
                '{"error": "bad model key", "status": 401, '
                '"usage": {"input_tokens": 90}, "steps": [{"n": 1}]}',
            )
        )
    )
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        with pytest.raises(mc.AuthenticationError, match="after 1 step:") as e:
            await c.agent("do the thing", model_key=KEY)
    assert e.value.agent is not None and e.value.agent.usage.input_tokens == 90


@respx.mock
@pytest.mark.asyncio
async def test_the_async_halves_raise_a_402_as_the_model_provider() -> None:
    respx.post(AGENT).mock(
        side_effect=[
            httpx.Response(402, json=BILLING_402),
            stream(frame("error", '{"error": "model API: billing_error", "status": 402}')),
        ]
    )
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        with pytest.raises(mc.ModelProviderError) as once:
            await c.agent_once("do the thing", model_key=KEY)
        with pytest.raises(mc.ModelProviderError) as streamed:
            await c.agent("do the thing", model_key=KEY)
    for error in (once.value, streamed.value):
        assert not isinstance(error, mc.PlanLimitError)
        assert error.agent is not None
    assert once.value.agent is not None and len(once.value.agent.steps) == 1


@respx.mock
@pytest.mark.asyncio
async def test_the_async_agent_once_raises_a_model_504_as_a_plain_api_error() -> None:
    respx.post(AGENT).mock(httpx.Response(504, json=TIMEOUT_504))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        with pytest.raises(mc.APIError) as once:
            await c.agent_once("do the thing", model_key=KEY)
    assert type(once.value) is mc.APIError
    assert once.value.agent is not None and len(once.value.agent.steps) == 1


@respx.mock
@pytest.mark.asyncio
async def test_the_async_halves_raise_a_relayed_model_404_as_the_model_provider() -> None:
    respx.post(AGENT).mock(
        side_effect=[
            httpx.Response(404, json=relayed(404, "not_found_error")),
            stream(frame("error", '{"error": "model API: 413 too large", "status": 413}')),
            httpx.Response(413, json=relayed(413, "request_too_large")),
        ]
    )
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        with pytest.raises(mc.ModelProviderError) as once:
            await c.agent_once("do the thing", model_key=KEY)
        with pytest.raises(mc.ModelProviderError) as streamed:
            await c.agent("do the thing", model_key=KEY)
        with pytest.raises(mc.ModelProviderError) as large:
            await c.agent_once("do the thing", model_key=KEY)
    assert once.value.status == 404 and once.value.agent is not None
    assert streamed.value.status == 413 and streamed.value.agent is not None
    assert large.value.status == 413 and large.value.agent is not None


@respx.mock
@pytest.mark.asyncio
async def test_the_async_agent_once_drops_the_budget_from_a_relayed_model_429() -> None:
    respx.post(AGENT).mock(
        side_effect=[
            httpx.Response(429, json=relayed(429, "rate_limit_error"), headers=BUDGET_HEADERS),
            httpx.Response(429, json={"error": "rate limited"}, headers=BUDGET_HEADERS),
        ]
    )
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        with pytest.raises(mc.RateLimitError) as model:
            await c.agent_once("do the thing", model_key=KEY)
        with pytest.raises(mc.RateLimitError) as own:
            await c.agent_once("do the thing", model_key=KEY)
    assert (model.value.limit, model.value.remaining, model.value.reset) == (None, None, None)
    assert model.value.retry_after == 7 and model.value.agent is not None
    assert (own.value.limit, own.value.remaining, own.value.reset) == (100, 0, 30)


ONCE_WITH_STEPS = {
    **DONE,
    "steps_taken": [
        {"n": 1, "tool": "computer", "action": "left_click", "detail": "clicked Settings"},
        {"tool": "bash", "detail": "ran ls"},
    ],
}


@respx.mock
def test_agent_once_keeps_the_steps_its_body_carries(computer: mc.Computer) -> None:
    """The one body of a non-streaming run lists every step it took; dropping it
    left a finished run with only a count of what it did to the desktop."""
    respx.post(AGENT).mock(httpx.Response(200, json=ONCE_WITH_STEPS))
    result = computer.agent_once("do the thing", model_key=KEY)
    assert [(s.n, s.tool, s.detail) for s in result.steps_taken] == [
        (1, "computer", "clicked Settings"),
        (2, "bash", "ran ls"),
    ]


@respx.mock
def test_a_streamed_result_has_no_steps_taken(computer: mc.Computer) -> None:
    respx.post(AGENT).mock(stream(frame("step", '{"n": 1}'), DONE_FRAME))
    assert computer.agent("do the thing", model_key=KEY).steps_taken == ()


@respx.mock
@pytest.mark.asyncio
async def test_the_async_agent_once_keeps_the_steps_too() -> None:
    respx.post(AGENT).mock(httpx.Response(200, json=ONCE_WITH_STEPS))
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        result = await c.agent_once("do the thing", model_key=KEY)
    assert [s.n for s in result.steps_taken] == [1, 2]


@respx.mock
@pytest.mark.asyncio
async def test_the_async_halves_call_a_relayed_model_429_after_steps_not_transient() -> None:
    respx.post(AGENT).mock(
        side_effect=[
            httpx.Response(429, json=relayed(429, "rate_limit_error"), headers=BUDGET_HEADERS),
            httpx.Response(429, json={"error": "model API: 429 rate_limit_error"}),
            stream(STEP_FRAME, frame("error", '{"error": "model API: 429 slow", "status": 429}')),
            stream(frame("error", '{"error": "model API: 429 slow", "status": 429}')),
            httpx.Response(429, json={"error": "rate limited"}, headers=BUDGET_HEADERS),
        ]
    )
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        c = mc.AsyncComputer(client._t, COMPUTER)
        with pytest.raises(mc.RateLimitError) as once_after:
            await c.agent_once("do the thing", model_key=KEY)
        with pytest.raises(mc.RateLimitError) as once_before:
            await c.agent_once("do the thing", model_key=KEY)
        with pytest.raises(mc.RateLimitError) as streamed_after:
            await c.agent("do the thing", model_key=KEY)
        with pytest.raises(mc.RateLimitError) as streamed_before:
            await c.agent("do the thing", model_key=KEY)
        with pytest.raises(mc.RateLimitError) as own:
            await c.agent_once("do the thing", model_key=KEY)
    assert mc.is_transient(once_after.value) is False
    assert mc.is_transient(once_before.value) is True
    assert mc.is_transient(streamed_after.value) is False
    assert mc.is_transient(streamed_before.value) is True
    assert mc.is_transient(own.value) is True


# Provider selection reaches every public sync and async entry point.
@respx.mock
@pytest.mark.parametrize("method", ["agent", "agent_once", "agent_stream"])
@pytest.mark.parametrize("provider", ["openai", "anthropic", None])
def test_provider_reaches_sync_agent_wire(
    computer: mc.Computer, method: str, provider: str | None
) -> None:
    route = respx.post(AGENT).mock(
        httpx.Response(200, json=DONE) if method == "agent_once" else stream(DONE_FRAME)
    )
    result = getattr(computer, method)(
        "go", model_key="fixture", model="custom-model", provider=provider
    )
    if method == "agent_stream":
        list(result)
    body = json_body(route)
    assert isinstance(body, dict)
    assert body["model"] == "custom-model"
    if provider is None:
        assert "provider" not in body
    else:
        assert body["provider"] == provider
    assert route.calls.last.request.headers["X-Model-Key"] == "fixture"


@respx.mock
@pytest.mark.parametrize("method", ["agent", "agent_once", "agent_stream"])
@pytest.mark.parametrize("provider", ["openai", "anthropic", None])
async def test_provider_reaches_async_agent_wire(method: str, provider: str | None) -> None:
    route = respx.post(AGENT).mock(
        httpx.Response(200, json=DONE) if method == "agent_once" else stream(DONE_FRAME)
    )
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        computer = mc.AsyncComputer(client._t, COMPUTER)
        result = getattr(computer, method)(
            "go", model_key="fixture", model="custom-model", provider=provider
        )
        if method == "agent_stream":
            _ = [event async for event in result]
        else:
            await result
    body = json_body(route)
    assert isinstance(body, dict)
    assert body["model"] == "custom-model"
    if provider is None:
        assert "provider" not in body
    else:
        assert body["provider"] == provider


def test_the_provider_type_names_exactly_what_the_platform_accepts() -> None:
    """``provider=`` is typed as the platform's two words (A4), the same set the
    body builder refuses everything else against."""
    from typing import get_args

    assert set(get_args(mc.AgentProvider)) == {"anthropic", "openai"}
    for method in (mc.Computer.agent, mc.AsyncComputer.agent_stream):
        assert "AgentProvider" in str(method.__annotations__["provider"])


@respx.mock
@pytest.mark.parametrize("method", ["agent", "agent_once", "agent_stream"])
def test_invalid_provider_is_refused_before_sync_request(
    computer: mc.Computer, method: str
) -> None:
    with pytest.raises(ValueError, match="provider"):
        result = getattr(computer, method)("go", model_key="fixture", provider="typo")
        if method == "agent_stream":
            list(result)
    assert not respx.calls


@respx.mock
@pytest.mark.parametrize("method", ["agent", "agent_once", "agent_stream"])
async def test_invalid_provider_is_refused_before_async_request(method: str) -> None:
    async with mc.AsyncClient("gck_test", base_url=BASE) as client:
        computer = mc.AsyncComputer(client._t, COMPUTER)
        with pytest.raises(ValueError, match="provider"):
            result = getattr(computer, method)("go", model_key="fixture", provider="typo")
            if method == "agent_stream":
                _ = [event async for event in result]
            else:
                await result
    assert not respx.calls
