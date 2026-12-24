"""The text frames ``mandala-py terminal`` acts on besides ``exit``.

``replaying`` and ``replayed`` mark a session's recent output, whose queries the
local terminal must not answer: the shell would read the answers as typing.
``error`` and ``detached`` say why a session ended, and an ``exit`` can say that
input never reached the shell.
"""

from __future__ import annotations

import json
import os
import termios
import tty

import pytest

from mandala_computer import _cli

REPLAYING = '{"type": "replaying"}'
REPLAYED = '{"type": "replayed"}'
EXIT = '{"type": "exit", "code": 0}'


class FakeFile:
    def __init__(self, fd: int, tty: bool) -> None:
        self.fd = fd
        self.tty = tty

    def fileno(self) -> int:
        return self.fd

    def isatty(self) -> bool:
        return self.tty


class Frames:
    """A session that sends each frame, then drops."""

    def __init__(self, *frames: str | bytes) -> None:
        self.frames = list(frames)

    def recv(self) -> str | bytes:
        from websockets.exceptions import ConnectionClosed

        if not self.frames:
            raise ConnectionClosed(None, None)
        return self.frames.pop(0)

    def send(self, message: object) -> None:
        pass

    def close(self) -> None:
        pass


def interact(
    monkeypatch: pytest.MonkeyPatch,
    *frames: str | bytes,
    stdin_tty: bool = True,
    stdout_tty: bool = True,
) -> tuple[int, list[bytes]]:
    """The exit status, and each write to the terminal."""
    written: list[bytes] = []
    # A real pipe nobody types into, so the reader waits as it would.
    stdin, typist = os.pipe()
    monkeypatch.setattr(_cli, "_connect", lambda url, protocols=None: Frames(*frames))
    monkeypatch.setattr(_cli, "_terminal_fd", lambda: None)
    monkeypatch.setattr(_cli.sys, "stdin", FakeFile(stdin, stdin_tty))
    monkeypatch.setattr(_cli.sys, "stdout", FakeFile(-1, stdout_tty))
    monkeypatch.setattr(_cli, "_write_all", lambda fd, data, stall=None: written.append(data))
    monkeypatch.setattr(termios, "tcgetattr", lambda fd: [])
    monkeypatch.setattr(termios, "tcsetattr", lambda fd, when, state: None)
    monkeypatch.setattr(tty, "setraw", lambda fd: None)
    try:
        return _cli._interact("wss://terminal.test"), written
    finally:
        os.close(stdin)
        os.close(typist)


# --- the replay ---------------------------------------------------------------


def test_a_query_in_the_replay_is_not_written_and_a_live_one_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, written = interact(
        monkeypatch, REPLAYING, b"$ vim\x1b[", b"6nfile", REPLAYED, b"\x1b[", b"6n", EXIT
    )
    assert code == 0
    assert written == [b"$ vim", b"file", b"", b"\x1b[", b"6n"]


@pytest.mark.parametrize(
    ("frames", "ttys"),
    [
        # No mark: an older session, whose output nothing here may hold back.
        ((b"\x1b[6n", EXIT), (True, True)),
        ((b"\x1b[6n", REPLAYED, EXIT), (True, True)),
        # Nothing on one side to answer, so the bytes are the caller's.
        ((REPLAYING, b"\x1b[6n", REPLAYED, EXIT), (False, True)),
        ((REPLAYING, b"\x1b[6n", REPLAYED, EXIT), (True, False)),
    ],
)
def test_output_that_no_terminal_answers_is_untouched(
    monkeypatch: pytest.MonkeyPatch, frames: tuple[str | bytes, ...], ttys: tuple[bool, bool]
) -> None:
    code, written = interact(monkeypatch, *frames, stdin_tty=ttys[0], stdout_tty=ttys[1])
    assert (code, written) == (0, [b"\x1b[6n"])


QUERIES = [
    b"\x1b[5n",
    b"\x1b[6n",
    b"\x1b[?6n",
    b"\x1b[?996n",
    b"\x1b[c",
    b"\x1b[0c",
    b"\x1b[>c",
    b"\x1b[>0c",
    b"\x1b[=c",
    b"\x1bZ",
    b"\x1b[?2026$p",
    b"\x1b[4$p",
    b"\x1b[>0q",
    b"\x1b[>q",
    b"\x1b[?u",
    b"\x1b[14t",
    b"\x1b[14;2t",
    b"\x1b[18t",
    b"\x1b[21t",
    b"\x1bP$qm\x1b\\",
    b"\x1bP+q544e;436f\x1b\\",
    b"\x1b]4;1;?\x07",
    b"\x1b]10;?\x07",
    b"\x1b]11;?\x1b\\",
    b"\x1b]12;?\x07",
    b"\x1b]52;c;?\x07",
]


@pytest.mark.parametrize("query", QUERIES)
def test_each_query_is_removed_however_it_is_split(query: bytes) -> None:
    for cut in range(len(query) + 1):
        f = _cli._ReplayFilter()
        shown = f.feed(b"a" + query[:cut]) + f.feed(query[cut:] + b"b")
        assert (shown, f.finish()) == (b"ab", b""), cut


@pytest.mark.parametrize(
    ("output", "shown"),
    [
        (b"\x1b[\x1b[6n6n", b"6n"),
        (b"\x1b[\x1b[\x1b[6n6n", b"6n"),
        (b"\x1b[\x1b[6n\x1b[5n6n", b"6n"),
        (b"\x1b\x1b[6n[6n", b"[6n"),
        (b"\x1b]11;\x1b[6n?\x07", b"?\x07"),
        (b"\x1b]11;?\x1b\x1b[6n\\", b"\\"),
        (b"\x1bP+q54\x1b[6n4e\x1b\\", b"4e\x1b\\"),
        (b"\x1b[31m\x1b[6n6n", b"\x1b[31m6n"),  # finished: it stays
    ],
)
def test_removing_a_query_does_not_make_another(output: bytes, shown: bytes) -> None:
    for cut in range(len(output) + 1):
        f = _cli._ReplayFilter()
        assert f.feed(output[:cut]) + f.feed(output[cut:]) + f.finish() == shown, cut


@pytest.mark.parametrize(
    "output",
    [
        b"\x1b[31mred\x1b[0m",
        b"\x1b[?1049h\x1b[2J\x1b[H",
        b"\x1b[2 q",  # cursor shape
        b"\x1b[u",  # restore the cursor
        b"\x1b[>1u",  # set the keyboard mode
        b"\x1b[>4;1m",
        b"\x1b[8;24;80t",  # resize
        b"\x1b[22;0t",  # save the title
        b"\x1b]0;what?\x07",  # a title, not a query
        b"\x1b]11;#000000\x07",
        b"\x1b]4;1;rgb:ff/00/00\x1b\\",
        b"\x1b]52;c;aGk=\x07",
        b"\x1b]8;;https://x.test/?a=6n\x1b\\link\x1b]8;;\x1b\\",
        b"\x1bPq#0;2;0;0;0~-\x1b\\",  # sixel
        "naïve? 東京".encode(),
    ],
)
def test_everything_else_arrives_whole_however_it_is_split(output: bytes) -> None:
    for cut in range(len(output) + 1):
        f = _cli._ReplayFilter()
        assert f.feed(output[:cut]) + f.feed(output[cut:]) + f.finish() == output, cut


def test_a_sequence_the_replay_cut_short_is_handed_over_at_its_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, written = interact(monkeypatch, REPLAYING, b"x\x1b[", REPLAYED, b"31m", EXIT)
    assert (code, b"".join(written)) == (0, b"x\x1b[31m")


# --- why a session ended ------------------------------------------------------


def error(**fields: object) -> str:
    return json.dumps({"type": "error", **fields})


def test_an_error_frame_is_reported_and_not_called_a_detach(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _ = interact(monkeypatch, error(message="too many \x1b[2Jsessions"))
    assert code == _cli.EXIT_STATUS_UNKNOWN
    assert capsys.readouterr().err == ("mandala-py: too many \\u001b[2Jsessions; reporting 255\n")


def test_rejected_input_warns_before_anything_is_sent_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _ = interact(monkeypatch, error(reason="input_overflow", message="the queue is full"))
    assert code == _cli.EXIT_STATUS_UNKNOWN
    assert capsys.readouterr().err == (
        "mandala-py: the queue is full; input already accepted may still run: check the "
        "shell before sending anything again; reporting 255\n"
    )


@pytest.mark.parametrize("message", [None, "", 7])
def test_an_error_frame_without_words_is_still_not_a_detach(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], message: object
) -> None:
    code, _ = interact(monkeypatch, error(message=message))
    assert code == _cli.EXIT_STATUS_UNKNOWN
    assert capsys.readouterr().err == "mandala-py: the terminal was refused; reporting 255\n"


@pytest.mark.parametrize(
    ("frame", "why"),
    [
        (
            '{"type": "detached", "reason": "another connection\\u202e attached"}',
            " (another connection\\u202e attached)",
        ),
        ('{"type": "detached"}', ""),
        ('{"type": "detached", "reason": 7}', ""),
        ('{"type": "something new"}', ""),
    ],
)
def test_a_takeover_says_why(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], frame: str, why: str
) -> None:
    code, _ = interact(monkeypatch, frame)
    assert code == _cli.EXIT_STATUS_UNKNOWN
    assert capsys.readouterr().err == (
        f"mandala-py: detached{why} — run the same command to reattach; reporting 255\n"
    )


@pytest.mark.parametrize(("lost", "said"), [(True, True), (False, False), ("yes", False)])
def test_lost_input_is_reported_beside_the_real_status(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    lost: object,
    said: bool,
) -> None:
    code, _ = interact(monkeypatch, json.dumps({"type": "exit", "code": 3, "input_lost": lost}))
    assert code == 3
    line = "mandala-py: some pending input was not delivered to the shell\n"
    assert capsys.readouterr().err == (line if said else "")
