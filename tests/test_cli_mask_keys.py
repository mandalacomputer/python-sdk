"""Keys are masked in everything ``mandala-py`` prints, and a change is never
matched by name in a listing an outage left incomplete (OPL-7062)."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest
import respx

from mandala_computer import _cli

BASE = "https://api.test/api/v1"
KEY = "com_test"
MODEL_KEY = "sk-model-0123456789"
ID = "vm-0123456789ab"
NAMED_AFTER_KEY = {"id": ID, "name": KEY, "status": "running", "os": "linux"}
DEV = {"id": ID, "name": "dev", "status": "running", "os": "linux"}


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANDALA_API_KEY", KEY)
    monkeypatch.setenv("MANDALA_MODEL_KEY", MODEL_KEY)
    monkeypatch.setenv("MANDALA_BASE_URL", BASE)


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int | str | None, str]:
    """Run ``argv``; its exit and everything it printed, the exit message included."""
    try:
        code: int | str | None = _cli.main(argv)
    except SystemExit as e:
        code = e.code
    out, err = capsys.readouterr()
    return code, out + err + (code if isinstance(code, str) else "")


def _masked(printed: str) -> None:
    assert KEY not in printed
    assert MODEL_KEY not in printed
    assert "[REDACTED]" in printed


@pytest.mark.parametrize("as_json", [True, False])
@pytest.mark.parametrize(
    "argv",
    [
        ["agent", "schedules", "list", "--limit", KEY],
        ["guest-token", "dev", KEY],
        ["ssh-access", "dev", MODEL_KEY],
        ["move", "dev", "--ram-mb", KEY],
    ],
)
def test_a_usage_error_masks_a_key_typed_as_a_value(
    argv: list[str], as_json: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    with respx.mock(assert_all_called=False) as mock:
        code, printed = _run([*argv, *(["--json"] if as_json else [])], capsys)
        assert not mock.calls
    assert code == 2
    _masked(printed)
    if as_json:
        assert json.loads(printed)["error"]["code"] == "invalid_arguments"


@pytest.mark.parametrize("as_json", [True, False])
def test_a_refusal_before_any_client_masks_the_key(
    as_json: bool, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # `scp` refuses a destination with no path before it builds a client.
    src = tmp_path / "f"
    src.write_bytes(b"x")
    with respx.mock(assert_all_called=False) as mock:
        code, printed = _run(["scp", str(src), f"{KEY}:", *(["--json"] if as_json else [])], capsys)
        assert not mock.calls
    assert code != 0
    _masked(printed)
    if as_json:
        assert json.loads(printed)["error"]["code"] == "invalid_arguments"


@pytest.mark.parametrize("as_json", [True, False])
@respx.mock
def test_the_platforms_error_text_is_masked(
    as_json: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    respx.get(f"{BASE}/computers").mock(return_value=httpx.Response(200, json=[]))
    respx.get(f"{BASE}/computers/{ID}").mock(
        return_value=httpx.Response(
            403, json={"error": f"key {KEY} may not read this; nor may {MODEL_KEY}"}
        )
    )
    code, printed = _run(["ssh-access", ID, *(["--json"] if as_json else [])], capsys)
    assert code == 1
    _masked(printed)
    if as_json:
        assert json.loads(printed)["error"]["status"] == 403


@pytest.mark.parametrize("as_json", [True, False])
@respx.mock
def test_a_computer_named_after_the_key_is_masked_in_success_output(
    as_json: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    respx.get(f"{BASE}/computers/{ID}").mock(return_value=httpx.Response(200, json=NAMED_AFTER_KEY))
    respx.put(f"{BASE}/computers/{ID}/workspace").mock(
        return_value=httpx.Response(
            200, json={"computer": {**NAMED_AFTER_KEY, "workspace_id": None}}
        )
    )
    code, printed = _run(
        ["move", ID, "--workspace", "unassigned", *(["--json"] if as_json else [])], capsys
    )
    assert code == 0
    assert KEY not in printed
    if as_json:
        record = json.loads(printed)
        assert record["id"] == ID
        assert record["name"] == "[REDACTED]"


@respx.mock
def test_the_key_a_saved_profile_sends_is_masked_once_the_client_exists(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # Not in the environment: registered when the client is built.
    fixture = json.loads((Path(__file__).parent / "fixtures/credentials-v1.json").read_bytes())
    saved = fixture["base_document"]["profiles"]["default"]
    store = tmp_path / ".mandala"
    store.mkdir(mode=0o700)
    (store / "credentials.json").write_text(json.dumps(fixture["base_document"]))
    (store / "credentials.json").chmod(0o600)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for name in ("MANDALA_API_KEY", "MANDALA_MODEL_KEY", "MANDALA_BASE_URL", "MANDALA_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    respx.get(f"{saved['base_url']}/computers").mock(return_value=httpx.Response(200, json=[]))
    respx.get(f"{saved['base_url']}/computers/{ID}").mock(
        return_value=httpx.Response(404, json={"error": f"no {saved['api_key']} here"})
    )
    for as_json in (True, False):
        code, printed = _run(["ssh-access", ID, *(["--json"] if as_json else [])], capsys)
        assert code == 1
        assert saved["api_key"] not in printed
        assert "[REDACTED]" in printed


def test_masking_ends_with_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    import sys

    before = sys.stdout, sys.stderr
    _run(["agent", "schedules", "list", "--limit", KEY], capsys)
    assert (sys.stdout, sys.stderr) == before


# --- a change by name on an incomplete listing -------------------------------


def _ed25519_pub(tmp_path: Path) -> Path:
    blob = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(range(32))
    path = tmp_path / "id_ed25519.pub"
    path.write_text(f"ssh-ed25519 {base64.b64encode(blob).decode()} me@test\n")
    return path


def _changes(tmp_path: Path) -> list[tuple[str, list[str], str, str]]:
    """Each mutating command, by the name ``dev``: (label, argv, method, path)."""
    src = tmp_path / "upload.txt"
    src.write_bytes(b"hello")
    return [
        ("ssh-access on", ["ssh-access", "dev", "on"], "PUT", "ssh"),
        ("ssh-access off", ["ssh-access", "dev", "off"], "PUT", "ssh"),
        ("move --ram-mb", ["move", "dev", "--ram-mb", "4096"], "POST", "move"),
        ("move --workspace", ["move", "dev", "--workspace", "unassigned"], "PUT", "workspace"),
        ("scp upload", ["scp", str(src), "dev:/tmp/upload.txt"], "PUT", "files"),
        (
            "browser-proxy set",
            ["browser-proxy", "set", "dev", "http://proxy.example.com:3128", "--no-credentials"],
            "PUT",
            "browser",
        ),
        ("browser-proxy clear", ["browser-proxy", "clear", "dev"], "PUT", "browser"),
        (
            "egress-proxy set",
            ["egress-proxy", "set", "dev", "https://proxy.example.com:3128", "--no-credentials"],
            "PUT",
            "egress",
        ),
        ("egress-proxy clear", ["egress-proxy", "clear", "dev"], "PUT", "egress"),
        ("ssh --setup", ["ssh", "--setup", "dev", "--key", str(_ed25519_pub(tmp_path))], "", ""),
    ]


CHANGE_LABELS = [
    "ssh-access on",
    "ssh-access off",
    "move --ram-mb",
    "move --workspace",
    "scp upload",
    "browser-proxy set",
    "browser-proxy clear",
    "egress-proxy set",
    "egress-proxy clear",
    "ssh --setup",
]


@pytest.mark.parametrize("label", CHANGE_LABELS)
def test_a_change_by_name_is_refused_on_an_incomplete_listing(
    label: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    argv = next(a for name, a, _, _ in _changes(tmp_path) if name == label)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{BASE}/computers").mock(
            return_value=httpx.Response(200, json=[DEV], headers={"X-GC-Incomplete": "1"})
        )
        mock.get(f"{BASE}/computers/{ID}").mock(return_value=httpx.Response(200, json=DEV))
        code, printed = _run([*argv, "--json"], capsys)
        # The listing, and nothing past it: no read of the computer, no change.
        assert [c.request.url.path for c in mock.calls] == ["/api/v1/computers"]
    assert code == 1
    assert json.loads(printed)["error"]["code"] == "incomplete_listing"


@respx.mock
def test_a_change_by_id_goes_ahead_on_an_incomplete_listing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    listing = respx.get(f"{BASE}/computers").mock(
        return_value=httpx.Response(200, json=[], headers={"X-GC-Incomplete": "1"})
    )
    respx.get(f"{BASE}/computers/{ID}").mock(return_value=httpx.Response(200, json=DEV))
    put = respx.put(f"{BASE}/computers/{ID}/workspace").mock(
        return_value=httpx.Response(200, json={"computer": {**DEV, "workspace_id": None}})
    )
    code, _ = _run(["move", ID, "--workspace", "unassigned", "--json"], capsys)
    assert code == 0
    assert put.called and not listing.called


@respx.mock
def test_reading_ssh_access_by_name_still_works_on_an_incomplete_listing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    respx.get(f"{BASE}/computers").mock(
        return_value=httpx.Response(200, json=[DEV], headers={"X-GC-Incomplete": "1"})
    )
    respx.get(f"{BASE}/computers/{ID}/ssh").mock(
        return_value=httpx.Response(200, json={"enabled": True, "available": True})
    )
    code, _ = _run(["ssh-access", "dev", "--json"], capsys)
    assert code == 0


@respx.mock
def test_json_stays_json_when_a_short_key_matches_a_number(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Masked string by string before it is encoded, never as text after.
    monkeypatch.setenv("MANDALA_MODEL_KEY", "2")
    moved = {**DEV, "name": "2", "ram_mb": 2048, "workspace_id": None}
    respx.get(f"{BASE}/computers/{ID}").mock(return_value=httpx.Response(200, json=DEV))
    respx.put(f"{BASE}/computers/{ID}/workspace").mock(
        return_value=httpx.Response(200, json={"computer": moved})
    )
    assert _cli.main(["move", ID, "--workspace", "unassigned", "--json"]) == 0
    record = json.loads(capsys.readouterr().out)
    assert record["name"] == "[REDACTED]"
    assert record["ram_mb"] == 2048


@pytest.mark.parametrize("as_json", [True, False])
def test_a_saved_profiles_key_is_masked_before_its_workspace_is_printed(
    as_json: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    # Codex, round 1: a profile's details are printed before any client exists.
    document = json.loads((Path(__file__).parent / "fixtures/credentials-v1.json").read_bytes())[
        "base_document"
    ]
    entry = document["profiles"]["Work"]
    entry["scope"]["workspace_name"] = f"team {entry['api_key']}"
    store = tmp_path / ".mandala"
    store.mkdir(mode=0o700)
    (store / "credentials.json").write_text(json.dumps(document))
    (store / "credentials.json").chmod(0o600)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for name in ("MANDALA_API_KEY", "MANDALA_MODEL_KEY", "MANDALA_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    with respx.mock(assert_all_called=False) as mock:
        argv = ["workspaces", "current", "--profile", "Work", *(["--json"] if as_json else [])]
        code, printed = _run(argv, capsys)
        assert not mock.calls
    assert code == 0
    assert entry["api_key"] not in printed
    assert "team [REDACTED]" in printed


def test_a_line_sent_straight_to_the_terminal_is_masked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Codex, round 1: ssh-keygen's lines under --json go to the terminal, past
    # the masked streams, spelled by _shown.
    monkeypatch.setattr(_cli, "_MASK", [])
    _cli._mask([KEY])
    assert (
        _cli._shown(f"signing with /home/{KEY}/id\x1b") == "signing with /home/[REDACTED]/id\\u001b"
    )


def _saved_store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    """A credential store under a fake home and no key in the environment;
    the default profile's key."""
    document = json.loads((Path(__file__).parent / "fixtures/credentials-v1.json").read_bytes())[
        "base_document"
    ]
    store = tmp_path / ".mandala"
    store.mkdir(mode=0o700)
    (store / "credentials.json").write_text(json.dumps(document))
    (store / "credentials.json").chmod(0o600)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for name in ("MANDALA_API_KEY", "MANDALA_MODEL_KEY", "MANDALA_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    return str(document["profiles"]["default"]["api_key"])


@pytest.mark.parametrize("as_json", [True, False])
@pytest.mark.parametrize("kind", ["usage", "refusal"])
def test_a_saved_key_is_masked_before_the_command_line_is_parsed(
    kind: str,
    as_json: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    # Codex, round 2: with no key in the environment, the profile's key was
    # registered only once a client was built, after these had printed.
    saved = _saved_store(monkeypatch, tmp_path)
    src = tmp_path / "f"
    src.write_bytes(b"x")
    argv = (
        ["agent", "schedules", "list", "--limit", saved]
        if kind == "usage"
        else ["scp", str(src), f"{saved}:"]
    )
    with respx.mock(assert_all_called=False) as mock:
        code, printed = _run([*argv, *(["--json"] if as_json else [])], capsys)
        assert not mock.calls
    assert code not in (0, None)
    assert saved not in printed
    assert "[REDACTED]" in printed


def test_help_works_with_a_store_that_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / ".mandala").mkdir(mode=0o700)
    (tmp_path / ".mandala" / "credentials.json").write_text("{not json")
    (tmp_path / ".mandala" / "credentials.json").chmod(0o600)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    code, printed = _run(["move", "--help"], capsys)
    assert code == 0
    assert "usage:" in printed


@pytest.mark.parametrize("as_json", [True, False])
def test_a_key_the_resolver_trims_a_byte_order_mark_from_is_masked(
    as_json: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Codex, round 3: the resolver strips U+FEFF as well as whitespace.
    monkeypatch.setenv("MANDALA_API_KEY", f"﻿{KEY}")
    with respx.mock(assert_all_called=False) as mock:
        code, printed = _run(["guest-token", "dev", KEY, *(["--json"] if as_json else [])], capsys)
        assert not mock.calls
    assert code == 2
    assert KEY not in printed


@pytest.mark.parametrize("as_json", [True, False])
def test_logout_masks_a_profile_named_after_its_key(
    as_json: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    # Codex, round 3: the profile is gone from the store by the time logout
    # prints its name.
    document = json.loads((Path(__file__).parent / "fixtures/credentials-v1.json").read_bytes())[
        "base_document"
    ]
    saved = "com_public_fixture_named_profile_88888888"
    document["profiles"] = {saved: {**document["profiles"]["default"], "api_key": saved}}
    document["default_profile"] = saved
    store = tmp_path / ".mandala"
    store.mkdir(mode=0o700)
    (store / "credentials.json").write_text(json.dumps(document))
    (store / "credentials.json").chmod(0o600)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for name in ("MANDALA_API_KEY", "MANDALA_MODEL_KEY", "MANDALA_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    code, printed = _run(["logout", "--profile", saved, *(["--json"] if as_json else [])], capsys)
    assert code == 0
    assert saved not in printed


@pytest.mark.parametrize("as_json", [True, False])
@respx.mock
def test_another_saved_profiles_key_is_masked_in_success_output(
    as_json: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    # Codex, round 3: the environment's key is in use; the store holds others.
    other = _saved_store(monkeypatch, tmp_path)
    monkeypatch.setenv("MANDALA_API_KEY", KEY)
    respx.get(f"{BASE}/computers/{ID}").mock(return_value=httpx.Response(200, json=DEV))
    respx.put(f"{BASE}/computers/{ID}/workspace").mock(
        return_value=httpx.Response(200, json={"computer": {**DEV, "name": other}})
    )
    argv = ["move", ID, "--workspace", "unassigned", *(["--json"] if as_json else [])]
    code, printed = _run(argv, capsys)
    assert code == 0
    assert other not in printed


@pytest.mark.parametrize("as_json", [True, False])
def test_a_key_argparse_quotes_with_escapes_is_masked(
    as_json: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Codex, round 4: argparse quotes a refused value with repr, which doubles
    # a backslash, so the key as given no longer matched.
    odd = "com_a\\b"
    monkeypatch.setenv("MANDALA_MODEL_KEY", odd)
    with respx.mock(assert_all_called=False):
        code, printed = _run(
            ["move", "dev", "--ram-mb", odd, *(["--json"] if as_json else [])], capsys
        )
    assert code == 2
    assert odd not in printed
    assert "com_a\\\\b" not in printed
    assert "[REDACTED]" in printed


@pytest.mark.parametrize("argv", [["terminal", "dev"], ["ssh", "dev"], ["ssh", "dev", "uptime"]])
def test_a_session_by_name_is_refused_on_an_incomplete_listing(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A shell or an ssh session runs commands, so it is a change: the one "dev"
    # an outage left visible may not be the one meant.
    monkeypatch.setattr(_cli, "_ssh_binary", lambda: "/usr/bin/ssh")
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{BASE}/computers").mock(
            return_value=httpx.Response(200, json=[DEV], headers={"X-GC-Incomplete": "1"})
        )
        mock.get(f"{BASE}/computers/{ID}").mock(return_value=httpx.Response(200, json=DEV))
        code, _ = _run(argv, capsys)
        assert [c.request.url.path for c in mock.calls] == ["/api/v1/computers"]
    assert isinstance(code, str)
    assert "the fleet listing is incomplete" in code
    assert "pass the computer's id" in code
