"""The platform's own agent loop, as types.

``POST computers/:id/agent`` is not a call to a hypervisor — it is many of them,
interleaved with calls to a model API, running for minutes. So it answers with a
stream of steps rather than a result, and this file is the shape of that stream.

It runs on **your** Anthropic or OpenAI key, which the platform never stores:
pass it as ``model_key`` and it travels on that one request as ``X-Model-Key``.
Leave ``model_key`` out and an eligible account's run is FUNDED instead: it
spends the account's Mandala AI credits, every step reports what the run has
cost so far, and ``max_cost_usd`` is its budget, which each model call is sized
to. A step is one ACTION on the desktop rather than one exchange with the model
— several can come out of a single reply, a paused turn costs tokens and no
step, and a ``bash`` call takes no screenshot — so ``max_steps`` bounds the loop
and bounds what it costs only loosely.

Everything here is built by :func:`to_agent_event` out of whatever a frame
carried, and never by asserting a shape. A frame this SDK does not model is
skipped rather than raised on: the platform is free to add event types, and a
client that fell over on the first unrecognised one would turn a
forward-compatible addition into an outage.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

from ._exceptions import top_up_link

__all__ = [
    "AgentDone",
    "AgentEvent",
    "AgentFailed",
    "AgentMessage",
    "AgentProvider",
    "AgentResult",
    "AgentStep",
    "AgentStepEvent",
    "AgentText",
    "AgentUsage",
]


#: Which model provider runs an agent loop: the ``provider=`` of
#: :meth:`~mandala_computer.Computer.agent` and its siblings. Inferred from
#: ``model`` when omitted — ``claude-*`` is Anthropic, ``gpt-*`` and the
#: o-series OpenAI — and Anthropic when neither is given; OpenAI defaults to
#: ``gpt-6.1-sol``. A model name the platform does not recognise needs it, and a
#: recognised model with the other provider is refused. OpenAI needs your own
#: ``model_key``.
AgentProvider = Literal["anthropic", "openai"]


class AgentMessage(TypedDict):
    """One earlier turn of a conversation the caller keeps itself: the
    ``messages=`` of :meth:`~mandala_computer.Computer.agent` and its siblings.

    ``role`` is ``"user"`` for a prompt and ``"assistant"`` for what the run
    answered, and ``content`` is its text. The list is oldest first and leaves
    out the prompt being sent now. The model is given these as earlier turns,
    told they are done, and acts only on the new prompt.
    """

    role: Literal["user", "assistant"]
    content: str


def _num(value: Any) -> int:
    """A count off the wire, or ``0``.

    Never raises, and the word is load-bearing: a malformed number in one field
    must not lose the run's result along with it — a step count that arrived as
    ``null`` is worth reporting as zero, and is not worth discarding the model's
    answer over.

    ``OverflowError`` is caught alongside the two obvious ones because JSON has
    no integer ceiling and Python's ``int`` has none either, so a 400-digit
    literal parses fine and only fails on the way to a ``float``. It is a
    malformed number like any other here.
    """
    try:
        n = float(value)
    except (OverflowError, TypeError, ValueError):
        return 0
    # NaN and the infinities parse as floats and are not counts. int(nan) raises
    # and int(inf) raises too, so this is the guard as much as the filter.
    return int(n) if math.isfinite(n) else 0


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _thread_id(value: Any) -> str | None:
    """A ``thread_id`` off the wire, or ``None`` where there is none to read.

    Absent is ordinary: a run sent with ``store=False`` keeps nothing, and one
    refused before it acted starts no thread. Anything that is not a non-empty
    string reads as absent too, by this module's rule that a malformed field
    never costs the run's result.
    """
    return str.__str__(value) if isinstance(value, str) and value else None


def _usd(value: Any, *, signed: bool = False) -> float | None:
    """A dollar figure off the wire, or ``None`` where there is none to read.

    ``None`` rather than :func:`_num`'s zero, because absence is the answer
    here: a run on your own key carries no charge figures at all, and a zero
    would claim it cost nothing on credits it never touched. Only a NUMBER the
    platform sent counts — a boolean (``float(True)`` is ``1.0``), a numeric
    string, NaN and the infinities are not coerced into one — and a charge is
    never negative; ``signed`` is for the one figure that can be, the balance
    left after an overrun. ``None`` rather than raised, because this runs
    inside a caller's loop over a live run, which must not end over a figure it
    could have done without. The TypeScript SDK's ``usd`` reads them the same
    way.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        n = float(value)
    except OverflowError:
        return None
    if not math.isfinite(n) or (n < 0 and not signed):
        return None
    return n


@dataclass(frozen=True)
class AgentStep:
    """One action the loop took."""

    #: Which step this was, counting from 1.
    n: int
    #: The tool the model reached for, e.g. ``"computer"`` or ``"bash"``.
    tool: str = ""
    #: The action within it, e.g. ``"left_click"``. Empty for bash.
    action: str = ""
    #: What the platform did with it, in one line.
    detail: str = ""
    #: Set when the action failed or was refused. On an Anthropic run the model
    #: is told and the loop goes on, so this is a step that did not work rather
    #: than a run that failed. On an OpenAI run a failed input batch or ``bash``
    #: call ends the run as a failure, after the actions the desktop
    #: acknowledged; the input is not replayed.
    error: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)
    #: What the funded run has been charged so far, in USD, cumulative — NOT
    #: this step's own cost. Several actions out of one model reply repeat the
    #: same total, so never sum these. ``None`` on a run with your own
    #: ``model_key``, whose bill is the provider's.
    cost_usd: float | None = field(default=None, kw_only=True)
    #: The account's available AI credits in USD after the model call behind
    #: this step. May be negative after an overrun. ``None`` on a run with your
    #: own key, and on a funded step where the platform could not read the
    #: balance back.
    credits_remaining_usd: float | None = field(default=None, kw_only=True)

    @classmethod
    def from_api(cls, d: Any, fallback_n: int) -> AgentStep:
        """This step, with ``fallback_n`` standing in for a number it did not give.

        "Did not give" is any unusable number, not only a missing key: steps
        count from 1, so a ``null``, a string, or a zero all mean the same thing
        — nothing to number this step by — and reading one as ``0`` would put
        the "0." in a caller's progress line that the fallback exists to
        prevent.
        """
        r = d if isinstance(d, Mapping) else {}
        n = _num(r.get("n"))
        return cls(
            n=n if n > 0 else fallback_n,
            tool=_text(r.get("tool")),
            action=_text(r.get("action")),
            detail=_text(r.get("detail")),
            error=_text(r.get("error")),
            raw=dict(r),
            cost_usd=_usd(r.get("cost_usd")),
            credits_remaining_usd=_usd(r.get("credits_remaining_usd"), signed=True),
        )


@dataclass(frozen=True)
class AgentUsage:
    """The tokens a run used.

    On your own ``model_key`` this is what the provider bills you for; a funded
    run's charge in dollars is :attr:`AgentResult.cost_usd` instead.

    :attr:`input_tokens` includes the two cache halves, which are most of a long
    run — the rolling breakpoint means step ten's prompt is almost entirely
    cache reads. They are broken out as well, because they are priced
    differently and reconciling against an Anthropic bill needs to see them.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @classmethod
    def from_api(cls, d: Any) -> AgentUsage:
        r = d if isinstance(d, Mapping) else {}
        return cls(
            input_tokens=_num(r.get("input_tokens")),
            output_tokens=_num(r.get("output_tokens")),
            cache_read_tokens=_num(r.get("cache_read_tokens")),
            cache_write_tokens=_num(r.get("cache_write_tokens")),
        )


@dataclass(frozen=True)
class AgentResult:
    """How a run ended, and what it did."""

    #: How many steps it took.
    steps: int = 0
    #: Why it ended. ``end_turn`` is the model finishing, and the only one that
    #: means the task is done (:attr:`finished`). The others the platform
    #: documents:
    #:
    #: - ``max_steps`` — the run reached ``max_steps``.
    #: - ``time_limit`` — the run reached its fixed 60-minute wall-clock limit.
    #: - ``rate_limited`` — the account's API rate budget ran out mid-run.
    #: - ``refusal`` — the model declined.
    #: - ``pause_turn`` — the model kept pausing its turn.
    #: - ``credits_exhausted`` — a funded run's AI credits were unavailable, or did
    #:   not cover the next model call or a full answer (``text`` may be cut short).
    #: - ``max_cost`` — the same, for what is left under ``max_cost_usd``. A prompt
    #:   or history that does not fit under it ends the run before the first step.
    #: - ``incomplete`` — OpenAI left its response unfinished.
    #: - ``safety_check`` — OpenAI wants an action approved before it goes on.
    #:
    #: Or another stop reason the model itself gave, such as ``max_tokens`` —
    #: which is why this is a string and not an enum. None of them is a failure,
    #: and none is raised as one: the steps already taken are real, and what
    #: they did to the desktop stands.
    stop: str = ""
    #: The model's closing text — its answer, or why it could not get there. It
    #: may be cut short when ``stop`` is ``max_cost``, ``credits_exhausted`` or
    #: ``max_tokens``.
    text: str = ""
    usage: AgentUsage = field(default_factory=AgentUsage)
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)
    #: The steps the run took, on a result from
    #: :meth:`~mandala_computer.Computer.agent_once`, whose one body carries them
    #: as ``steps_taken``. Empty on a result from :meth:`~mandala_computer.Computer.agent`
    #: or a streamed :class:`AgentDone`: the stream's ``done`` frame does not
    #: carry them, because each one already arrived as an :class:`AgentStepEvent`.
    #: Keyword-only, so it changes no existing construction.
    steps_taken: tuple[AgentStep, ...] = field(default=(), kw_only=True)
    #: What a funded run was charged in all, in USD, already including the
    #: platform's markup. ``None`` on a run with your own ``model_key``, which
    #: spends no Mandala AI credits. Each model call is sized to what is left of
    #: ``max_cost_usd``, but a completed call is charged in full, so this can
    #: still exceed it, for example when a fallback model is billed too.
    cost_usd: float | None = field(default=None, kw_only=True)
    #: The thread this run's exchange was kept in: pass it as ``thread_id=`` on
    #: the next run on this computer to continue the conversation, or read it
    #: with ``client.agent_threads.get``. ``None`` when nothing was kept — a run
    #: sent with ``store=False``, an account with no thread it could replace.
    #: On a background run's :attr:`~mandala_computer.AgentRun.result` it is
    #: the run's own :attr:`~mandala_computer.AgentRun.thread_id`.
    thread_id: str | None = field(default=None, kw_only=True)

    @property
    def finished(self) -> bool:
        """True only for ``end_turn`` — the model deciding it was done.

        The check most callers actually want, and the reason it is here rather
        than left to everyone to write: treating every ending as success reports
        a run that hit its step cap as one that completed the task.
        """
        return self.stop == "end_turn"

    @classmethod
    def from_api(cls, d: Any) -> AgentResult:
        r = d if isinstance(d, Mapping) else {}
        taken = r.get("steps_taken")
        return cls(
            steps=_num(r.get("steps")),
            stop=_text(r.get("stop")) or "unknown",
            text=_text(r.get("text")),
            usage=AgentUsage.from_api(r.get("usage")),
            raw=dict(r),
            steps_taken=tuple(
                AgentStep.from_api(step, i + 1)
                for i, step in enumerate(taken if isinstance(taken, list) else ())
            ),
            cost_usd=_usd(r.get("cost_usd")),
            thread_id=_thread_id(r.get("thread_id")),
        )


@dataclass(frozen=True)
class AgentStepEvent:
    """The loop did something. Tell your user about it."""

    step: AgentStep


@dataclass(frozen=True)
class AgentText:
    """The model said something on its way through."""

    text: str


@dataclass(frozen=True)
class AgentDone:
    """The run ended, however it ended. Carries the result."""

    result: AgentResult


@dataclass(frozen=True)
class AgentFailed:
    """The run went wrong, mid-stream.

    Distinct from a run that ended unfinished: ``max_steps``, ``rate_limited``
    and every other stop reason on :attr:`AgentResult.stop` arrive as an
    :class:`AgentDone` carrying a result, because
    the steps already taken are real and what they did to the desktop stands.
    This is the platform saying the run itself could not continue.
    """

    error: str
    #: The HTTP status the failure would have had, or ``0`` where the platform
    #: did not name one. Carried so a 401 arriving mid-run can be raised as the
    #: same :class:`~mandala_computer.AuthenticationError` a 401 anywhere else
    #: raises, rather than as something a caller's handler cannot classify.
    status: int = 0
    #: What the run had already spent on your key when it went wrong. A failure
    #: at step eight has been billed for eight steps whether or not anything is
    #: told about it, and this is the only place that number is ever reported —
    #: the platform meters nothing on your model key, so there is no invoice to
    #: reconcile it against later.
    usage: AgentUsage = field(default_factory=AgentUsage)
    #: What the run had already done to the desktop. Those actions stand: the
    #: failure stopped the loop, it did not undo the clicks. Left empty where
    #: the platform could not say — its own last-resort handler reports the
    #: error and the status alone — so this being empty means "not reported"
    #: rather than "nothing happened".
    steps: tuple[AgentStep, ...] = ()
    #: The complete received error frame, including reason and request_id.
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)
    #: What a funded run had been charged when it failed, in USD. ``None`` on a
    #: run with your own ``model_key``.
    cost_usd: float | None = field(default=None, kw_only=True)
    #: Where to add AI credits, as an absolute ``http(s)`` link — present when
    #: a funded run was refused for want of them (status 402). The platform
    #: sends the billing page's path, which is resolved against the client's
    #: base URL; the value as sent is in :attr:`raw`.
    top_up_url: str | None = field(default=None, kw_only=True)
    #: The thread the failed run was kept in: present when it had acted on the
    #: desktop before it failed, or when it was continuing a thread you named.
    #: Its assistant turn records the failure, so the conversation can go on
    #: from there. ``None`` for a run refused before it did anything.
    thread_id: str | None = field(default=None, kw_only=True)


#: One event out of :meth:`~mandala_computer.Computer.agent_stream`. Match on it
#: with ``isinstance`` — the four are a closed set as far as this SDK models the
#: stream, and anything else the platform sends is skipped before it gets here.
AgentEvent = AgentStepEvent | AgentText | AgentDone | AgentFailed


def to_agent_event(
    event: str, data: Any, step_count: int, *, base_url: str | None = None
) -> AgentEvent | None:
    """One frame as an event, or ``None`` for a frame this SDK does not model.

    ``base_url`` is the client's, which a failure's ``top_up_url`` path is
    resolved against."""
    if event == "step":
        return AgentStepEvent(AgentStep.from_api(data, step_count + 1))
    if event == "text":
        text = _text(data.get("text") if isinstance(data, Mapping) else data)
        # A frame that said nothing is skipped like any other frame this SDK
        # cannot read. The README's loop prints what it is handed, and an empty
        # AgentText is a blank line in a caller's output standing for a payload
        # whose shape we did not recognise.
        return AgentText(text) if text else None
    if event == "done":
        return AgentDone(AgentResult.from_api(data))
    if event == "error":
        r = data if isinstance(data, Mapping) else {}
        # Two spellings, because two transports. A stream's error frame calls the
        # completed steps ``steps``; a non-streaming run that is refused mid-flight
        # answers with an HTTP status and calls them ``steps_taken``, because in
        # that body ``steps`` is the count a finished run reports.
        #
        # What is read is the first NON-EMPTY list under either name. Neither the
        # key's presence nor its position decides, and both halves of that matter:
        # a count under ``steps`` must not shadow the steps themselves, and
        # neither must an empty list beside a populated one — a body that spells
        # out both names, one of them defaulted, would otherwise report a run of
        # no steps over the record of what it actually did. Two populated lists
        # under the two names would be the platform contradicting itself; the
        # stream's own name is read first there, and nothing more is claimed
        # about a shape that has never been sent (OPL-4804).
        taken: Any = ()
        for name in ("steps", "steps_taken"):
            value = r.get(name)
            if isinstance(value, list) and value:
                taken = value
                break
        return AgentFailed(
            _text(r.get("error")) or "the run failed",
            _num(r.get("status")),
            AgentUsage.from_api(r.get("usage")),
            tuple(AgentStep.from_api(step, i + 1) for i, step in enumerate(taken)),
            raw=r,
            cost_usd=_usd(r.get("cost_usd")),
            top_up_url=top_up_link(r.get("top_up_url"), base_url),
            thread_id=_thread_id(r.get("thread_id")),
        )
    return None
