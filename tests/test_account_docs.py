"""What a caller reads before an account, secret, webhook or public URL call.

Several of these rules have no other warning: a webhook subscription that names
a macOS computer is accepted and stays silent, and deleting a secret loses saved
memory for good. The async twins of these docstrings are written by hand, so
each rule is checked on both classes.
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest

import mandala_computer as mc
from mandala_computer import _cli
from mandala_computer._async_resources import AsyncComputers, AsyncSecrets, AsyncUsage
from mandala_computer._resources import Computers, Secrets, Usage


def _doc(member: Any) -> str:
    return " ".join((inspect.getdoc(member) or "").split())


@pytest.mark.parametrize(
    ("sync", "twin", "says"),
    [
        (
            mc.Computer.restart,
            mc.AsyncComputer.restart,
            "A macOS computer with secrets bound refuses this",
        ),
        (
            mc.Computer.set_secrets,
            mc.AsyncComputer.set_secrets,
            "a suspended computer resumes with the values it already held",
        ),
        (
            Secrets.replace,
            AsyncSecrets.replace,
            "starting a suspended computer resumes it with the values it already held",
        ),
        (
            Secrets.delete,
            AsyncSecrets.delete,
            "Nothing does the same for a memory snapshot: keep the secret",
        ),
        (
            Secrets.delete,
            AsyncSecrets.delete,
            "resume a suspended computer and save the open work, then bind the new secret",
        ),
        (
            Secrets.delete,
            AsyncSecrets.delete,
            "The restart ends the programs that were running: resuming only gives you the chance",
        ),
        (mc.Computer.public_urls, mc.AsyncComputer.public_urls, "the computer runs macOS"),
        (
            mc.Computer.create_public_url,
            mc.AsyncComputer.create_public_url,
            "``UNSUPPORTED_ON_MACOS``",
        ),
        (
            mc.Computer.create_public_url,
            mc.AsyncComputer.create_public_url,
            "traffic never resumes it",
        ),
        (
            mc.Computer.update_public_url,
            mc.AsyncComputer.update_public_url,
            "``UNSUPPORTED_ON_MACOS``",
        ),
        (Usage.read, AsyncUsage.read, "macOS computers are not in these figures"),
        (Usage.read, AsyncUsage.read, "capped at its most recent 62 days"),
        (Computers.create, AsyncComputers.create, "and then returns that computer"),
    ],
)
def test_both_clients_state_the_rule(sync: Any, twin: Any, says: str) -> None:
    assert says in _doc(sync)
    assert says in _doc(twin)


def test_a_suspended_computers_work_is_saved_before_the_restart() -> None:
    # Resuming and restarting saves nothing by itself: the restart is a reset.
    says = "resume it, save the work to disk, and only then restart it"
    assert says in _doc(mc.SecretBindingArgs)


def test_wait_for_secrets_does_not_promise_the_values_after_a_restart() -> None:
    printed = _doc(mc.Computer.wait_for_secrets)
    assert "After a restart this can return before the values land" in printed
    assert "a command that must not run without its secrets checks for them itself" in printed


def _help(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as stop:
        _cli._parser().parse_args([*argv, "--help"])
    assert stop.value.code == 0
    return " ".join(capsys.readouterr().out.split())


def test_secrets_help_says_what_a_delete_loses(capsys: pytest.CaptureFixture[str]) -> None:
    printed = _help(["secrets"], capsys)
    assert "suspended sessions and memory snapshots that hold it are lost" in printed
    # argparse prints a verb's ``help`` in its parent's listing only.
    printed = _help(["secrets", "rm"], capsys)
    assert "can never be resumed or restored after the delete" in printed
    assert "even if the computer is unbound first" in printed
    assert "egress proxy signs in with the secret has every new connection refused" in printed


def test_webhooks_create_help_names_the_computers_that_stay_silent(
    capsys: pytest.CaptureFixture[str],
) -> None:
    printed = _help(["webhooks", "create"], capsys)
    assert "macOS computers send no webhook events" in printed
    assert "Windows computers never send window.*" in printed
